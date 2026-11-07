"""Export a passed checkpoint without adding PyTorch to the honeypot runtime."""

from pathlib import Path

import numpy as np
import torch

from .evidence import read_json, sha256, timestamp, verify_run, write_json, write_npz
from .model import EncoderExport, StepExport, configure_cpu, tensor


def export_networks(model, data, config, destination):
    """Pure export helper; caller is responsible for the qualification gate."""
    import onnx

    destination = Path(destination)
    past_u = tensor(data["u"][None, :config.history])
    past_y = tensor(data["y"][None, :config.history])
    encoder = EncoderExport(model).eval()
    step = StepExport(model).eval()
    with torch.no_grad():
        state, _ = encoder(past_u, past_y)
    torch.onnx.export(
        encoder, (past_u, past_y), str(destination / "encoder.onnx"),
        input_names=["past_commands", "past_readings"], output_names=["state", "readings"],
        opset_version=17, dynamo=False,
    )
    torch.onnx.export(
        step, (state, tensor(data["u"][config.history:config.history + 1])),
        str(destination / "step.onnx"), input_names=["state", "command"],
        output_names=["next_state", "next_readings"], opset_version=17, dynamo=False,
    )
    for name in ("encoder.onnx", "step.onnx"):
        onnx.checker.check_model(onnx.load(str(destination / name)))


def verify_export(destination, data, reference, config):
    """One ONNX rollout with state carry; compare every official test output."""
    import onnxruntime as ort

    options = ort.SessionOptions()
    options.intra_op_num_threads = config.cpu_threads
    options.inter_op_num_threads = 1
    encoder = ort.InferenceSession(str(destination / "encoder.onnx"), options, providers=["CPUExecutionProvider"])
    step = ort.InferenceSession(str(destination / "step.onnx"), options, providers=["CPUExecutionProvider"])
    state, readings = encoder.run(None, {
        "past_commands": np.ascontiguousarray(data["u"][None, :config.history], dtype=np.float32),
        "past_readings": np.ascontiguousarray(data["y"][None, :config.history], dtype=np.float32),
    })
    results = []
    states = [state[0].copy()]
    for index in range(config.history, len(data["u"])):
        if not np.isfinite(readings).all() or not np.isfinite(state).all():
            raise FloatingPointError("Non-finite ONNX rollout; no repair applied")
        results.append(readings[0].copy())
        state, readings = step.run(None, {
            "state": state,
            "command": np.ascontiguousarray(data["u"][index:index + 1], dtype=np.float32),
        })
        states.append(state[0].copy())
    predictions = np.asarray(results)
    latents = np.asarray(states)
    if not np.isfinite(latents).all() or not np.isfinite(readings).all():
        raise FloatingPointError("Non-finite final ONNX state")
    np.testing.assert_allclose(predictions, reference["full_predictions"], rtol=1e-4, atol=1e-4)
    np.testing.assert_allclose(latents, reference["full_latents"], rtol=1e-4, atol=1e-4)
    return predictions, latents


def export_qualified(run):
    from .metrics import score_predictions
    from .run import arrays_from, load_model

    run = Path(run)
    config, manifest = verify_run(run)
    report_path = run / "evaluation" / "report.json"
    report = read_json(report_path)
    if report.get("passed") is not True:
        raise ValueError("Model qualification failed; export and runtime integration remain blocked")
    selection = read_json(run / "selection.json")
    for name, expected in (
        ("selection.json", report["selection_sha256"]),
        ("evaluation/predictions.npz", report["predictions_sha256"]),
        ("evaluation/test.npz", report["test_npz_sha256"]),
        ("evaluation/stability.npz", report["stability_sha256"]),
        ("manifest.json", report["manifest_sha256"]),
    ):
        if sha256(run / name) != expected:
            raise ValueError("Qualification evidence changed: " + name)
    data = arrays_from(run / "training.npz")
    test = arrays_from(run / "evaluation" / "test.npz")
    reference = arrays_from(run / "evaluation" / "predictions.npz")
    recomputed = score_predictions(reference, test["y"], data["y_std"], config)
    if not recomputed["passed"]:
        raise ValueError("Saved predictions do not satisfy the frozen accuracy gates")
    # The independent auditor rechecks raw workbook identity, splits, seed
    # selection and metrics. It is required separately from this implementation.
    from .audit_run import audit_run
    independent = audit_run(run)
    if (independent.get("passed") is not True
            or independent.get("integrity_passed") is not True
            or independent.get("report_sha256") != sha256(report_path)):
        raise ValueError("Independent evidence audit failed; export blocked")
    destination = run / "export"
    destination.mkdir(exist_ok=False)
    write_json(destination / "audit.json", independent)
    seed = selection["selected_seed"]
    configure_cpu(config, seed)
    model, _ = load_model(config, data, run / f"seed-{seed}" / "best.pt", selection["selected_weights_sha256"])
    try:
        export_networks(model, test, config, destination)
        predictions, latents = verify_export(destination, test, reference, config)
        # Rounding differences must not move a marginal model across a gate.
        onnx_arrays = dict(reference)
        onnx_arrays["full_predictions"] = predictions
        onnx_arrays["full_latents"] = latents
        onnx_report = score_predictions(onnx_arrays, test["y"], data["y_std"], config)
        if not all(onnx_report["gates"]["full_nrmse"]):
            raise ValueError("ONNX full-rollout accuracy failed the qualification threshold")
        write_npz(destination / "verified_rollout.npz", full_predictions=predictions, full_latents=latents)
        write_npz(destination / "startup_history.npz", u=data["u"][:config.history], y=data["y"][:config.history])
        bundle = {
            "schema_version": 1, "created_at": timestamp(), "passed": True,
            "selected_seed": seed, "checkpoint_sha256": selection["selected_weights_sha256"],
            "qualification_report_sha256": sha256(report_path), "dataset": manifest["dataset_source"],
            "dt": config.dt, "history": config.history, "latent_dimensions": config.nx,
            "input": "one pump command in original dataset units, range 0..100",
            "outputs": ["Tank 1 in native dataset units", "Tank 2 in native dataset units"],
            "units": config.units,
            "empirical_domain_guard": {
                "low": report["stability"]["bounds_low"], "high": report["stability"]["bounds_high"],
                "meaning": "fit min/max plus25% fit range; empirical domain, not physical limits",
            },
            "encoder_contract": "100 past samples ending at k-1 -> x[k], y[k]",
            "step_contract": "x[k],u[k] -> x[k+1],y[k+1]; carry state, never re-encode every tick",
            "runtime_performance_qualified": False,
            "files": {name: sha256(destination / name) for name in (
                "encoder.onnx", "step.onnx", "startup_history.npz", "verified_rollout.npz", "audit.json")},
            "onnx_full_nrmse": onnx_report["metrics"]["full"]["nrmse"],
            "stability_report_sha256": report["stability_sha256"],
        }
        write_json(destination / "bundle.json", bundle)
        return bundle
    except Exception as error:
        write_json(destination / "failed.json", {"passed": False, "error": type(error).__name__ + ": " + str(error)})
        raise
