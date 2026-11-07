"""Gated CPU ONNX artifacts, generated-trajectory parity, and JSON restart."""

from __future__ import annotations

import json
import os
from pathlib import Path
import time

import numpy as np
import torch

from .model import (
    EncoderExport,
    StepExport,
    TorchPredictor,
    encode_numpy,
    step_numpy,
    tensor,
)
from .training import identity, sha256
from .contract import write_json


def _check(guard=None, deadline=None):
    if deadline is not None:
        deadline.check()
    if guard is not None:
        guard.check()


def _control(value, manifest):
    value = np.asarray(value, dtype=np.float32)
    if value.shape != (2,) or not np.isfinite(value).all():
        raise ValueError("Expected two finite controls")
    if not any(
        np.isclose(value[0], level, rtol=0, atol=1e-5)
        for level in manifest["supported_controls"]["fuel_MW"]
    ):
        raise ValueError("Unsupported fuel command")
    if not any(
        np.isclose(value[1], level, rtol=0, atol=1e-6)
        for level in manifest["supported_controls"]["valve_fraction"]
    ):
        raise ValueError("Unsupported valve command")
    return value


def _state(value, manifest):
    value = np.asarray(value, dtype=np.float32)
    if value.shape != (manifest["nx"],) or not np.isfinite(value).all():
        raise ValueError("Invalid neural state")
    return value


def validate_readings(value, domain):
    value = np.asarray(value)
    if value.shape != (2,) or not np.isfinite(value).all():
        raise FloatingPointError("Nonfinite or invalid predicted readings")
    if not domain["pressure_bar_min"] < value[0] < domain["pressure_bar_max"]:
        raise FloatingPointError("Predicted pressure outside pinned reference domain")
    if not domain["volume_m3_min"] < value[1] < domain["volume_m3_max"]:
        raise FloatingPointError("Predicted volume outside pinned reference domain")


class ONNXPredictor:
    """A numerical backend interface; it contains no recorded-output fallback."""

    def __init__(self, bundle):
        import onnxruntime as ort

        self.root = Path(bundle)
        self.manifest = json.loads(
            (self.root / "manifest.json").read_text(encoding="utf-8")
        )
        m = self.manifest
        if m.get("schema_version") != 1 or m.get("backend") != "subnet_onnx":
            raise ValueError("Unsupported numerical model manifest")
        if (
            m.get("nx") != 4
            or m.get("dt") != 2.0
            or not isinstance(m.get("history"), int)
            or m["history"] < 1
            or m.get("cpu_threads") != 2
        ):
            raise ValueError(
                "Invalid numerical model dimensions, interval or thread configuration"
            )
        if identity(m["normalization"]) != m["normalization_sha256"]:
            raise ValueError("Normalization manifest hash mismatch")
        for key in ("u_mean", "u_std", "y_mean", "y_std"):
            values = np.asarray(m["normalization"][key], dtype=np.float32)
            if (
                values.shape != (2,)
                or not np.isfinite(values).all()
                or (key.endswith("std") and np.any(values <= 0))
            ):
                raise ValueError("Invalid manifest normalization: " + key)
        if set(m["artifacts"]) != {"encoder.onnx", "step.onnx"}:
            raise ValueError("Both encoder and step artifact identities are required")
        for filename, expected in m["artifacts"].items():
            if (
                Path(filename).name != filename
                or sha256(self.root / filename) != expected
            ):
                raise ValueError("Model artifact identity mismatch")
        options = ort.SessionOptions()
        options.intra_op_num_threads = m["cpu_threads"]
        options.inter_op_num_threads = 1
        self.encoder_session = ort.InferenceSession(
            str(self.root / "encoder.onnx"), options, providers=["CPUExecutionProvider"]
        )
        self.step_session = ort.InferenceSession(
            str(self.root / "step.onnx"), options, providers=["CPUExecutionProvider"]
        )
        self.y_mean = np.asarray(m["normalization"]["y_mean"], dtype=np.float32)
        self.y_std = np.asarray(m["normalization"]["y_std"], dtype=np.float32)

    def encode(self, controls, readings):
        h = self.manifest["history"]
        controls = np.asarray(controls, dtype=np.float32)
        readings = np.asarray(readings, dtype=np.float32)
        if controls.shape != (h, 2) or readings.shape != (h, 2):
            raise ValueError("Wrong encoder history shape")
        if not np.isfinite(controls).all() or not np.isfinite(readings).all():
            raise ValueError("Nonfinite encoder history")
        for command in controls:
            _control(command, self.manifest)
        for reading in readings:
            validate_readings(reading, self.manifest["source_domain"])
        latent = self.encoder_session.run(
            None, {"past_controls": controls[None], "past_readings": readings[None]}
        )[0][0]
        latent = _state(latent, self.manifest)
        validate_readings(self.readings(latent), self.manifest["source_domain"])
        return latent.copy()

    def readings(self, state):
        return np.asarray(state, dtype=np.float32)[:2] * self.y_std + self.y_mean

    def step(self, latent, controls):
        latent, controls = _state(latent, self.manifest), _control(
            controls, self.manifest
        )
        validate_readings(self.readings(latent), self.manifest["source_domain"])
        following, readings = self.step_session.run(
            None, {"latent": latent[None], "controls": controls[None]}
        )
        following = _state(following[0], self.manifest)
        readings = np.asarray(readings[0], dtype=np.float32)
        validate_readings(readings, self.manifest["source_domain"])
        return following.copy(), readings.copy()

    def predict(self, episode, start, steps, deadline=None, guard=None):
        h = self.manifest["history"]
        if start < h or steps < 1 or start + steps > len(episode.u):
            raise ValueError("Forecast crosses an episode boundary")
        state = self.encode(episode.u[start - h : start], episode.y[start - h : start])
        output = [self.readings(state)]
        for k in range(start, start + steps - 1):
            _check(guard, deadline)
            state, readings = self.step(state, episode.u[k])
            output.append(readings)
        return np.asarray(output)

    def predict_episode(self, episode, **kwargs):
        return self.predict(
            episode, episode.score_start, len(episode.u) - episode.score_start, **kwargs
        )


def save_restart(path, predictor, latent, controls, tick):
    if isinstance(tick, bool) or not isinstance(tick, int) or tick < 0:
        raise ValueError("Simulation tick must be a nonnegative integer")
    m = predictor.manifest
    body = {
        "schema_version": 1,
        "backend": "subnet_onnx",
        "model_sha256": m["checkpoint_sha256"],
        "normalization_sha256": m["normalization_sha256"],
        "dt": m["dt"],
        "tick": tick,
        "latent": _state(latent, m).tolist(),
        "controls": _control(controls, m).tolist(),
    }
    body["snapshot_sha256"] = identity(body)
    write_json(path, body)


def load_restart(path, predictor):
    body = json.loads(Path(path).read_text(encoding="utf-8"))
    expected = {
        "schema_version",
        "backend",
        "model_sha256",
        "normalization_sha256",
        "dt",
        "tick",
        "latent",
        "controls",
        "snapshot_sha256",
    }
    if set(body) != expected:
        raise ValueError("Unknown or incomplete restart fields")
    checksum = body.pop("snapshot_sha256")
    if identity(body) != checksum:
        raise ValueError("Restart snapshot hash mismatch")
    m = predictor.manifest
    if (
        body["schema_version"] != 1
        or body["backend"] != "subnet_onnx"
        or body["model_sha256"] != m["checkpoint_sha256"]
        or body["normalization_sha256"] != m["normalization_sha256"]
        or body["dt"] != m["dt"]
    ):
        raise ValueError("Restart model, normalization or interval mismatch")
    if (
        isinstance(body["tick"], bool)
        or not isinstance(body["tick"], int)
        or body["tick"] < 0
    ):
        raise ValueError("Invalid restart tick")
    body["latent"] = _state(body["latent"], m)
    body["controls"] = _control(body["controls"], m)
    validate_readings(predictor.readings(body["latent"]), m["source_domain"])
    return body


def restart_test(predictor, episode, output_dir, guard=None):
    h, start = predictor.manifest["history"], episode.score_start
    controls = episode.u[start:]
    initial = predictor.encode(
        episode.u[start - h : start], episode.y[start - h : start]
    )
    split = min(100, len(controls) // 2)
    state = initial
    for k in range(split):
        _check(guard)
        state, _ = predictor.step(state, controls[k])
    path = Path(output_dir) / "restart-test.json"
    save_restart(path, predictor, state, controls[split], split)
    restored = load_restart(path, predictor)
    a, b = state.copy(), restored["latent"]
    max_error = 0.0
    for k in range(split, len(controls) - 1):
        _check(guard)
        a, ya = predictor.step(a, controls[k])
        b, yb = predictor.step(b, controls[k])
        if not np.array_equal(a, b) or not np.array_equal(ya, yb):
            max_error = max(
                max_error, float(np.max(np.abs(a - b))), float(np.max(np.abs(ya - yb)))
            )
    return {
        "passed": max_error == 0,
        "maximum_absolute_difference": max_error,
        "checkpoint_sha256": sha256(path),
        "continuation_steps": len(controls) - 1 - split,
    }


def parity_test(
    model, predictor, episodes, config, normalization, output_dir, guard=None
):
    output = Path(output_dir)
    scale = np.asarray(normalization["y_std"], dtype=np.float64)
    mean = np.asarray(normalization["y_mean"], dtype=np.float64)
    torch_predictor = TorchPredictor(model, config)
    reports = {}
    for ep in episodes:
        start, h = ep.score_start, config.history
        expected = torch_predictor.predict_episode(ep, guard=guard)
        actual = predictor.predict_episode(ep, guard=guard)
        maximum = float(np.max(np.abs(actual - expected) / scale))
        a = encode_numpy(model, ep.u[start - h : start], ep.y[start - h : start])
        b = predictor.encode(ep.u[start - h : start], ep.y[start - h : start])
        encoder_pass = bool(
            np.allclose(
                a, b, atol=config.normalized_step_atol, rtol=config.normalized_step_rtol
            )
        )
        step_pass = True
        maximum_step = 0.0
        # Identical latent/control inputs isolate one-step implementation parity.
        for k in range(start, len(ep.u) - 1):
            _check(guard)
            next_a, ya = step_numpy(model, a, ep.u[k])
            next_b, yb = predictor.step(a, ep.u[k])
            latent_match = np.allclose(
                next_a,
                next_b,
                atol=config.normalized_step_atol,
                rtol=config.normalized_step_rtol,
            )
            reading_match = np.allclose(
                (ya - mean) / scale,
                (yb - mean) / scale,
                atol=config.normalized_step_atol,
                rtol=config.normalized_step_rtol,
            )
            step_pass = step_pass and bool(latent_match and reading_match)
            maximum_step = max(
                maximum_step,
                float(np.max(np.abs(next_a - next_b))),
                float(np.max(np.abs(ya - yb) / scale)),
            )
            a = next_a
        reports[ep.id] = {
            "encoder_passed": encoder_pass,
            "step_passed": step_pass,
            "maximum_normalized_step_difference": maximum_step,
            "maximum_normalized_trajectory_difference": maximum,
            "passed": encoder_pass
            and step_pass
            and maximum <= config.normalized_trajectory_atol,
        }
    report = {
        "passed": all(row["passed"] for row in reports.values()),
        "episodes": reports,
    }
    write_json(output / "parity.json", report)
    return report


def timing_test(predictor, episode, config, output_dir, guard=None):
    h, start = config.history, episode.score_start
    state = predictor.encode(episode.u[start - h : start], episode.y[start - h : start])
    controls = episode.u[start:]
    timings = []
    for k in range(config.timing_warmups + config.timing_steps):
        _check(guard)
        begin = time.perf_counter_ns()
        state, _ = predictor.step(state, controls[k % len(controls)])
        elapsed = (time.perf_counter_ns() - begin) / 1e6
        if k >= config.timing_warmups:
            timings.append(elapsed)
    values = np.asarray(timings)
    np.save(Path(output_dir) / "step-timing-ms.npy", values, allow_pickle=False)
    report = {
        "calls": len(values),
        "warmups": config.timing_warmups,
        "p50_ms": float(np.percentile(values, 50)),
        "p95_ms": float(np.percentile(values, 95)),
        "p99_ms": float(np.percentile(values, 99)),
        "max_ms": float(values.max()),
        "scope": "Sequential numerical backend CPU calls, not protocol latency",
    }
    report["passed"] = (
        report["p99_ms"] < config.timing_p99_ms
        and report["max_ms"] < config.timing_max_ms
    )
    write_json(Path(output_dir) / "timing.json", report)
    return report


def endurance_test(predictor, episode, config, output_dir, guard=None):
    start, h = episode.score_start, config.history
    state = predictor.encode(episode.u[start - h : start], episode.y[start - h : start])
    controls = episode.u[start:]
    steps = int(24 * 3600 / config.dt)
    minima, maxima = np.full(2, np.inf), np.full(2, -np.inf)
    for k in range(steps):
        _check(guard)
        state, readings = predictor.step(state, controls[k % len(controls)])
        minima, maxima = np.minimum(minima, readings), np.maximum(maxima, readings)
    report = {
        "passed": True,
        "steps": steps,
        "simulated_hours": 24,
        "output_min": minima.tolist(),
        "output_max": maxima.tolist(),
        "scope": "Numerical/domain endurance only; no 24-hour accuracy claim",
    }
    write_json(Path(output_dir) / "endurance.json", report)
    return report


def export_qualified(
    model,
    config,
    normalization,
    episodes,
    output_dir,
    qualification,
    guard=None,
    evaluate_exported=None,
):
    """Export only a final-qualified checkpoint, then independently re-score ONNX."""
    if (
        qualification.get("passed") is not True
        or qualification.get("partition") != "final"
    ):
        raise ValueError("A passing frozen final evaluation is required for export")
    if evaluate_exported is None or not qualification.get("checkpoint_sha256"):
        raise ValueError(
            "Checkpoint identity and exported-model evaluation callback required"
        )
    if not episodes or any(ep.partition != "final" for ep in episodes):
        raise ValueError("Export parity requires the final reference episodes")
    output = Path(output_dir)
    if output.exists():
        raise FileExistsError("Refusing to overwrite an export attempt")
    output.mkdir(parents=True)
    try:
        import onnx
        from .generation import reference_domain

        model.eval()
        _check(guard)
        initial = episodes[0]
        k, h = initial.score_start, config.history
        upast, ypast = tensor(initial.u[None, k - h : k]), tensor(
            initial.y[None, k - h : k]
        )
        with torch.no_grad():
            state = model.encoder(upast, ypast)
        torch.onnx.export(
            EncoderExport(model),
            (upast, ypast),
            output / "encoder.onnx",
            input_names=["past_controls", "past_readings"],
            output_names=["latent"],
            opset_version=17,
            dynamo=False,
            external_data=False,
        )
        torch.onnx.export(
            StepExport(model),
            (state, tensor(initial.u[None, k])),
            output / "step.onnx",
            input_names=["latent", "controls"],
            output_names=["next_latent", "readings"],
            opset_version=17,
            dynamo=False,
            external_data=False,
        )
        for filename in ("encoder.onnx", "step.onnx"):
            onnx.checker.check_model(str(output / filename))
        manifest = {
            "schema_version": 1,
            "backend": "subnet_onnx",
            "status": "verification_pending",
            "checkpoint_sha256": qualification["checkpoint_sha256"],
            "normalization": normalization,
            "normalization_sha256": identity(normalization),
            "dt": config.dt,
            "history": config.history,
            "nx": config.nx,
            "cpu_threads": config.cpu_threads,
            "input_names": list(config.input_names),
            "output_names": list(config.output_names),
            "input_units": ["MW", "fraction"],
            "output_units": ["bar", "m3"],
            "supported_controls": {
                "fuel_MW": list(config.fuel_levels),
                "valve_fraction": list(config.valve_levels),
            },
            "source_domain": reference_domain(),
            "artifacts": {
                filename: sha256(output / filename)
                for filename in ("encoder.onnx", "step.onnx")
            },
            "index_convention": "y[k]=h(x[k]); step(x[k],u[k]) returns x[k+1],y[k+1]",
        }
        write_json(output / "manifest.json", manifest)
        predictor = ONNXPredictor(output)
        parity = parity_test(
            model, predictor, episodes, config, normalization, output, guard
        )
        exported_evaluation = evaluate_exported(predictor)
        write_json(output / "exported-evaluation.json", exported_evaluation)
        restart = restart_test(predictor, initial, output, guard)
        timing = timing_test(predictor, initial, config, output, guard)
        endurance = endurance_test(predictor, initial, config, output, guard)
        passed = all(
            row["passed"]
            for row in (parity, exported_evaluation, restart, timing, endurance)
        )
        manifest["status"] = "qualified_offline" if passed else "failed_verification"
        write_json(output / "manifest.json", manifest)
        report = {
            "passed": passed,
            "status": manifest["status"],
            "manifest": str((output / "manifest.json").resolve()),
            "manifest_sha256": sha256(output / "manifest.json"),
            "parity": parity,
            "restart": restart,
            "timing": timing,
            "endurance": endurance,
            "exported_evaluation_passed": exported_evaluation["passed"],
        }
        write_json(output / "status.json", report)
        return report
    except Exception as exc:
        report = {
            "passed": False,
            "status": "incomplete",
            "error_type": type(exc).__name__,
            "error": str(exc),
        }
        if (output / "manifest.json").exists():
            manifest = json.loads((output / "manifest.json").read_text())
            manifest["status"] = "failed_verification"
            write_json(output / "manifest.json", manifest)
        write_json(output / "status.json", report)
        return report
