"""Prepare, train, select and evaluate without touching a live honeypot.

Use ``python -m qualification.subnet_two_tank.run --help`` from the review tree.
"""

import argparse
import json
import os
import time
from pathlib import Path

import numpy as np
import torch

from .config import Config
from .data import batch_windows, fit_normalization, read_recording
from .evidence import append_log, environment, read_json, sha256, source_hashes, timestamp, verify_run, write_json, write_npz
from .metrics import score_predictions
from .model import configure_cpu, create_model, evaluation_trace, prediction_arrays, require_finite, tensor, verify_deepsi
from .stability import evaluate_stability

DATASET_HASHES = {
    "training": "2c208062508a74c4887d8e34435cadf492830d3057b9de348a3a510b2e9f15b9",
    "testing": "8f55ea51c7cfd7551a7cdd10df4feaa911f89e6c267f95ce7f24a3f89b996fad",
}


def arrays_from(path):
    with np.load(path, allow_pickle=False) as archive:
        return {key: archive[key] for key in archive.files}


def prepare(training, testing, output):
    config = Config()
    training, testing, output = Path(training).resolve(), Path(testing).resolve(), Path(output).resolve()
    for key, path in (("training", training), ("testing", testing)):
        if sha256(path) != DATASET_HASHES[key]:
            raise ValueError("Workbook does not match the inspected official InTaSet 2T release: " + key)
    # The test workbook is hashed, not parsed or used for normalization/selection.
    data = read_recording(training, config.train_rows, config.dt)
    normalization = fit_normalization(data, config.fit_rows)
    provenance = verify_deepsi()
    output.mkdir(parents=True, exist_ok=False)
    write_json(output / "config.json", config.to_dict())
    write_npz(output / "training.npz", **data, **normalization)
    manifest = {
        "created_at": timestamp(), "training_path": str(training), "testing_path": str(testing),
        "training_sha256": sha256(training), "testing_sha256": sha256(testing),
        "source_hashes": source_hashes(), "environment": environment(), "deepSI": provenance,
        "splits": {"fit": [0, config.fit_rows], "validation": [config.fit_rows, config.train_rows]},
        "normalization_fit_only": True, "normalization_ddof": 0,
        "test_opened_for_selection": False, "runtime_integration_authorized_by_this_run": False,
        "dataset_source": "https://zenodo.org/records/17652851",
        "units": config.units,
    }
    write_json(output / "manifest.json", manifest)
    write_json(output / "freeze.json", {"created_at": timestamp(), "files": {
        name: sha256(output / name) for name in ("config.json", "manifest.json", "training.npz")
    }})
    return {"run": str(output), "frozen": True, "manifest_sha256": sha256(output / "manifest.json")}


def save_checkpoint(path, model, **metadata):
    temporary = path.with_name(path.name + ".tmp")
    torch.save({"state_dict": model.state_dict(), **metadata}, temporary)
    os.replace(temporary, path)


def load_model(config, normalization, checkpoint, expected_hash):
    if sha256(checkpoint) != expected_hash:
        raise ValueError("Checkpoint bytes changed")
    model = create_model(config, normalization)
    saved = torch.load(checkpoint, map_location="cpu", weights_only=True)
    model.load_state_dict(saved["state_dict"], strict=True)
    model.eval()
    return model, saved


def train(run, seed):
    run = Path(run)
    config, _ = verify_run(run)
    if seed not in config.seeds:
        raise ValueError("Only the three frozen seeds are allowed")
    if (run / "selection.json").exists() or (run / "evaluation").exists():
        raise ValueError("Training is closed after selection/test access")
    directory = run / f"seed-{seed}"
    directory.mkdir(exist_ok=False)
    start = time.monotonic()
    configure_cpu(config, seed)
    data = arrays_from(run / "training.npz")
    model = create_model(config, data)
    optimizer = torch.optim.Adam(model.parameters(), lr=config.learning_rate)
    generator = np.random.default_rng(seed)
    sigma = tensor(data["y_std"])
    fit_u, fit_y = data["u"][:config.fit_rows], data["y"][:config.fit_rows]
    val_u, val_y = data["u"][config.fit_rows:], data["y"][config.fit_rows:]
    best_score = float("inf")
    significant_score = float("inf")
    best_update = None
    patience = 0
    updates = 0
    stop_reason = "max_updates"
    status = "completed"
    log = directory / "train.jsonl"
    append_log(log, {"event": "started", "seed": seed, "config_sha256": sha256(run / "config.json"),
                     "parameter_count": sum(parameter.numel() for parameter in model.parameters()),
                     "device": "cpu", "threads": torch.get_num_threads()})

    def validate(update):
        nonlocal best_score, best_update, significant_score, patience
        try:
            arrays = prediction_arrays(model, val_u, val_y, config, deadline=start + config.max_seconds)
            report = score_predictions(arrays, val_y, data["y_std"], config)
        except TimeoutError as error:
            append_log(log, {"event": "validation_budget_exhausted", "update": update, "reason": str(error)})
            return
        except (FloatingPointError, ValueError) as error:
            patience += 1
            append_log(log, {"event": "validation_failed", "update": update, "reason": str(error),
                             "elapsed_seconds": time.monotonic() - start})
            return
        score = report["validation_score"]
        if score < significant_score * (1.0 - config.early_stop_relative_improvement):
            significant_score, patience = score, 0
        else:
            patience += 1
        improved = score < best_score
        append_log(log, {"event": "validation", "update": update, "validation_score": score,
                         "best": improved, "patience": patience, "metrics": report["metrics"],
                         "elapsed_seconds": time.monotonic() - start})
        if improved:
            best_score, best_update = score, update
            save_checkpoint(directory / "best.pt", model, seed=seed, update=update,
                            manifest_sha256=sha256(run / "manifest.json"))
            write_npz(directory / "validation_predictions.npz", **arrays)
            write_json(directory / "best_validation.json", {
                **report, "trace": evaluation_trace(config), "seed": seed, "update": update,
                "weights_sha256": sha256(directory / "best.pt"),
                "predictions_sha256": sha256(directory / "validation_predictions.npz"),
            })

    try:
        for update in range(1, config.max_updates + 1):
            if time.monotonic() - start >= config.max_seconds:
                stop_reason = "time_budget"
                break
            model.train()
            origins = generator.integers(config.history, config.fit_rows - config.unroll + 1, size=config.batch_size)
            upast, ypast, ufuture, yfuture = batch_windows(fit_u, fit_y, origins, config.history, config.unroll)
            optimizer.zero_grad(set_to_none=True)
            predictions = model(tensor(upast), tensor(ypast), tensor(ufuture))
            loss = torch.mean(torch.square((predictions - tensor(yfuture)) / sigma))
            require_finite(loss, "training loss")
            loss.backward()
            for parameter in model.parameters():
                if parameter.grad is not None:
                    require_finite(parameter.grad, "gradient")
            optimizer.step()
            updates = update
            append_log(log, {"event": "update", "update": update, "loss": float(loss.detach()),
                             "elapsed_seconds": time.monotonic() - start,
                             "origin_min": int(origins.min()), "origin_max": int(origins.max())})
            due = update % config.validation_interval == 0 or update == config.max_updates
            if due:
                validate(update)
                if time.monotonic() - start >= config.max_seconds:
                    stop_reason = "time_budget"
                    break
                if update >= config.min_updates and patience >= config.early_stop_patience:
                    stop_reason = "early_stop"
                    break
        # A budget does not authorize an unbounded final optimization or validation.
        if best_update is None:
            raise RuntimeError("No finite validation checkpoint was obtained within the budget")
    except Exception as error:
        status, stop_reason = "failed", type(error).__name__ + ": " + str(error)
        append_log(log, {"event": "failed", "reason": stop_reason, "update": updates})
    result = {
        "seed": seed, "status": status, "stop_reason": stop_reason,
        "updates": updates, "elapsed_seconds": time.monotonic() - start,
        "best_update": best_update, "validation_score": best_score if np.isfinite(best_score) else None,
        "manifest_sha256": sha256(run / "manifest.json"),
    }
    if best_update is not None:
        result.update({
            "weights_sha256": sha256(directory / "best.pt"),
            "validation_predictions_sha256": sha256(directory / "validation_predictions.npz"),
            "validation_report_sha256": sha256(directory / "best_validation.json"),
        })
    write_json(directory / "result.json", result)
    return result


def select(run):
    run = Path(run)
    config, _ = verify_run(run)
    if (run / "selection.json").exists() or (run / "evaluation").exists():
        raise ValueError("Selection already frozen or test access already started")
    candidates = []
    for seed in config.seeds:
        directory = run / f"seed-{seed}"
        result = read_json(directory / "result.json")
        if result["seed"] != seed or result["status"] != "completed" or result["best_update"] is None:
            raise ValueError("Every approved seed needs a completed finite validation result")
        for key, name in (("weights_sha256", "best.pt"),
                          ("validation_predictions_sha256", "validation_predictions.npz"),
                          ("validation_report_sha256", "best_validation.json")):
            if sha256(directory / name) != result[key]:
                raise ValueError("Candidate evidence changed: " + str(directory / name))
        if not np.isfinite(result["validation_score"]):
            raise ValueError("Non-finite selection score")
        candidates.append(result)
    selected = min(candidates, key=lambda candidate: (candidate["validation_score"], candidate["seed"]))
    selection = {
        "created_at": timestamp(), "selected_seed": selected["seed"],
        "selected_weights_sha256": selected["weights_sha256"], "candidates": candidates,
        "metric": config.selection_metric, "manifest_sha256": sha256(run / "manifest.json"),
        "test_used": False,
    }
    write_json(run / "selection.json", selection)
    return selection


def evaluate(run):
    run = Path(run)
    config, manifest = verify_run(run)
    selection = read_json(run / "selection.json")
    if selection["manifest_sha256"] != sha256(run / "manifest.json"):
        raise ValueError("Selection belongs to another frozen experiment")
    directory = run / "evaluation"
    directory.mkdir(exist_ok=False)  # Test evaluation is single-use, including failures.
    write_json(directory / "started.json", {"created_at": timestamp(), "selection_sha256": sha256(run / "selection.json")})
    try:
        if sha256(manifest["testing_path"]) != manifest["testing_sha256"]:
            raise ValueError("Test workbook changed since the pre-training freeze")
        test = read_recording(manifest["testing_path"], config.test_rows, config.dt)
        write_npz(directory / "test.npz", **test)
        train_data = arrays_from(run / "training.npz")
        seed = selection["selected_seed"]
        configure_cpu(config, seed)
        model, _ = load_model(config, train_data, run / f"seed-{seed}" / "best.pt", selection["selected_weights_sha256"])
        arrays = prediction_arrays(model, test["u"], test["y"], config)
        write_npz(directory / "predictions.npz", **arrays)
        report = score_predictions(arrays, test["y"], train_data["y_std"], config)
        report["accuracy_passed"] = report["passed"]
        if report["accuracy_passed"]:
            stability_arrays, stability_report = evaluate_stability(model, train_data, config)
            write_npz(directory / "stability.npz", **stability_arrays)
            report["stability"] = stability_report
            report["stability_sha256"] = sha256(directory / "stability.npz")
            report["passed"] = stability_report["passed"]
        else:
            report["stability"] = {"passed": False, "skipped": True, "reason": "accuracy_gate_failed"}
        report.update({
            "created_at": timestamp(), "trace": evaluation_trace(config), "selected_seed": seed,
            "selection_sha256": sha256(run / "selection.json"),
            "predictions_sha256": sha256(directory / "predictions.npz"),
            "test_npz_sha256": sha256(directory / "test.npz"),
            "checkpoint_sha256": selection["selected_weights_sha256"],
            "manifest_sha256": sha256(run / "manifest.json"),
            "qualification_scope": "offline accuracy only; runtime integration and performance not qualified",
        })
    except Exception as error:
        report = {"passed": False, "error": type(error).__name__ + ": " + str(error),
                  "created_at": timestamp(), "selection_sha256": sha256(run / "selection.json")}
    write_json(directory / "report.json", report)
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    prepare_parser = commands.add_parser("prepare")
    prepare_parser.add_argument("--training", type=Path, required=True)
    prepare_parser.add_argument("--testing", type=Path, required=True)
    prepare_parser.add_argument("--output", type=Path, required=True)
    train_parser = commands.add_parser("train")
    train_parser.add_argument("--run", type=Path, required=True)
    train_parser.add_argument("--seed", type=int, choices=(0, 1, 2), required=True)
    for command in ("select", "evaluate", "export"):
        subparser = commands.add_parser(command)
        subparser.add_argument("--run", type=Path, required=True)
    args = parser.parse_args(argv)
    if args.command == "prepare":
        result = prepare(args.training, args.testing, args.output)
    elif args.command == "train":
        result = train(args.run, args.seed)
    elif args.command == "select":
        result = select(args.run)
    elif args.command == "evaluate":
        result = evaluate(args.run)
    else:
        from .export import export_qualified
        result = export_qualified(args.run)
    print(json.dumps(result, indent=2, allow_nan=False))
    return 1 if result.get("passed") is False or result.get("status") == "failed" else 0


if __name__ == "__main__":
    raise SystemExit(main())
