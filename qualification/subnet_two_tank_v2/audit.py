"""Independently audit saved two-tank predictions without importing a model.

The fitting archive must contain ONLY the actual fitting rows. Concatenating
separate fitting blocks is allowed here because they determine normalization and
empirical bounds only; this module never constructs training windows.

Saved predictions cannot prove how they were generated. Trace declarations and
the frozen evaluator source must therefore also be reviewed. This audit neither
runs inference nor establishes physical accuracy, speed, or protocol readiness.
"""

import argparse
import hashlib
import json
from pathlib import Path

import numpy as np


class AuditError(ValueError):
    """Evidence does not satisfy the declared qualification contract."""


DT = 0.1
HORIZONS = (300, 600)
STRIDE = 100
MAX_NRMSE = 0.30
MAX_PERSISTENCE_RATIO = 0.80
STABILITY_STEPS = 6000
STABILITY_SWITCH_STEPS = 300
STABILITY_MARGIN = 0.25
CASE_NAMES = tuple(f"constant_{v}" for v in (0, 25, 50, 75, 100)) + (
    "alternating_0_100",
)


def _require(condition, message):
    if not condition:
        raise AuditError(message)


def _sha256(path):
    digest = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _json_object(value, description):
    if isinstance(value, (str, Path)):
        def reject_constant(text):
            raise AuditError(f"{description}: nonstandard JSON number {text}")

        with Path(value).open(encoding="utf-8") as stream:
            value = json.load(stream, parse_constant=reject_constant)
    _require(isinstance(value, dict), f"{description}: expected an object")
    return value


def _arrays(path):
    with np.load(path, allow_pickle=False) as archive:
        return {key: archive[key] for key in archive.files}


def _number(value, description):
    _require(
        isinstance(value, (int, float)) and not isinstance(value, bool)
        and np.isfinite(value),
        f"{description}: expected a finite number",
    )
    return float(value)


def _integer(value, description):
    _require(
        isinstance(value, int) and not isinstance(value, bool) and value > 0,
        f"{description}: expected a positive integer",
    )
    return value


def _config(value):
    config = _json_object(value, "config")
    history = _integer(config.get("history"), "history")
    _require(_number(config.get("dt"), "dt") == DT, "cadence must remain 0.1 seconds")
    for key, expected in {
        "horizons": list(HORIZONS),
        "rolling_stride": STRIDE,
        "maximum_full_nrmse": MAX_NRMSE,
        "maximum_persistence_ratio": MAX_PERSISTENCE_RATIO,
        "stability_steps": STABILITY_STEPS,
        "stability_switch_steps": STABILITY_SWITCH_STEPS,
        "stability_domain_margin": STABILITY_MARGIN,
    }.items():
        if key in config:
            _require(config[key] == expected, f"config changes frozen {key}")
    return config, history


def _finite_array(value, shape, description):
    array = np.asarray(value)
    _require(array.dtype.kind in "fiu", f"{description}: nonnumeric data")
    _require(array.shape == shape, f"{description}: expected shape {shape}, got {array.shape}")
    _require(bool(np.isfinite(array).all()), f"{description}: nonfinite data")
    return array.astype(np.float64, copy=False)


def _indices(value, expected, description):
    array = np.asarray(value)
    _require(array.dtype.kind in "iu", f"{description}: indices must be integers")
    _require(np.array_equal(array, expected), f"{description}: coverage/origins changed")


def _fit(path):
    arrays = _arrays(path)
    y = np.asarray(arrays["y"])
    _require(y.ndim == 2 and y.shape[1] == 2 and len(y) > 1, "fit: expected two outputs")
    y = _finite_array(y, (len(y), 2), "fitting outputs")
    u = _finite_array(arrays["u"], (len(y), 1), "fitting controls")
    _require(bool(((u >= 0) & (u <= 100)).all()), "fitting controls outside 0..100")
    std = y.std(axis=0, ddof=0)
    _require(bool((std > 0).all()) and bool(np.isfinite(std).all()), "fit: zero/invalid variance")
    for name, expected in {
        "y_mean": y.mean(axis=0),
        "y_std": std,
        "u_mean": u.mean(axis=0),
        "u_std": u.std(axis=0, ddof=0),
    }.items():
        if name in arrays:
            supplied = _finite_array(arrays[name], expected.shape, f"fit {name}")
            _require(
                bool(np.allclose(supplied, expected, rtol=1e-10, atol=1e-12)),
                f"fit {name} does not match actual fitting rows",
            )
    return y, std


def _recording(path, history):
    arrays = _arrays(path)
    y = np.asarray(arrays["y"])
    _require(y.ndim == 2 and y.shape[1] == 2, "recording: expected two outputs")
    _require(len(y) >= history + max(HORIZONS), "recording too short for every horizon")
    y = _finite_array(y, (len(y), 2), "recording outputs")
    u = _finite_array(arrays["u"], (len(y), 1), "recording controls")
    time = _finite_array(arrays["time"], (len(y),), "recording timestamps")
    _require(bool(((u >= 0) & (u <= 100)).all()), "recording controls outside 0..100")
    _require(
        bool(np.allclose(time - time[0], np.arange(len(y)) * DT, rtol=0, atol=1e-8)),
        "recording timestamps are not continuous at 0.1 seconds",
    )
    return y


def _trace(value, history, stability=False):
    trace = _json_object(value, "trace")
    _require(trace.get("history_start") == 0, "trace: history must begin at the recording start")
    _require(trace.get("history_end") == history, "trace: history differs from config")
    _require(_number(trace.get("dt"), "trace dt") == DT, "trace: incorrect cadence")
    for flag in ("teacher_forcing", "repairs", "clipping"):
        _require(trace.get(flag) is False, f"trace: {flag} must explicitly be false")
    encoder_key = "encoder_calls" if stability else "full_encoder_calls"
    reset_key = "state_resets" if stability else "full_state_resets"
    _require(type(trace.get(encoder_key)) is int and trace[encoder_key] == 1,
             "trace: exactly one initialization per full rollout is required")
    _require(type(trace.get(reset_key)) is int and trace[reset_key] == 0,
             "trace: full rollout must not reset state")
    if not stability:
        _require(trace.get("rolling_origins_are_separate_forecasts") is True,
                 "trace: rolling forecasts must be identified as separate forecasts")


def _rmse(predictions, truth, axes):
    with np.errstate(over="ignore", invalid="ignore"):
        value = np.sqrt(np.mean((predictions - truth) ** 2, axis=axes))
    _require(bool(np.isfinite(value).all()), "RMSE overflow/nonfinite result")
    return value


def _report(kind):
    return {
        "schema_version": 2,
        "audit_kind": kind,
        "integrity_passed": False,
        "passed": False,
        "issues": [],
        "limitations": [
            "Saved arrays and trace declarations do not alone prove causal execution; review the frozen evaluator source.",
            "No model is imported or executed; runtime performance and protocol integration are not qualified.",
            "A different warm-start history changes scored coverage and must be disclosed when comparing experiments.",
        ],
    }


def audit_saved_predictions(fit_npz, recording_npz, predictions_npz, config, trace):
    """Return independently recomputed accuracy metrics; never write evidence."""
    report = _report("accuracy")
    try:
        _config_data, history = _config(config)
        _trace(trace, history)
        fit_y, std = _fit(fit_npz)
        y = _recording(recording_npz, history)
        arrays = _arrays(predictions_npz)
        indices = np.arange(history, len(y), dtype=np.int64)
        _indices(arrays["full_indices"], indices, "full indices")
        full = _finite_array(arrays["full_predictions"], (len(indices), 2), "full predictions")
        if "full_latents" in arrays:
            latent = np.asarray(arrays["full_latents"])
            _require(latent.ndim == 2 and latent.shape[1] > 0, "full latents: invalid dimensions")
            _finite_array(latent, (len(indices) + 1, latent.shape[1]), "full latents")
        errors = _rmse(full, y[indices], 0)
        nrmse = errors / std
        _require(bool(np.isfinite(nrmse).all()), "NRMSE overflow/nonfinite result")
        metrics = {"full": {"rmse": errors.tolist(), "nrmse": nrmse.tolist()}}
        gates = {"full_nrmse": (nrmse <= MAX_NRMSE).tolist()}
        for horizon in HORIZONS:
            key = f"rolling_{horizon}"
            origins = np.arange(history, len(y) - horizon + 1, STRIDE, dtype=np.int64)
            _indices(arrays[key + "_starts"], origins, key + " origins")
            shape = (len(origins), horizon, 2)
            predicted = _finite_array(arrays[key + "_predictions"], shape, key)
            truth = y[origins[:, None] + np.arange(horizon)]
            held = np.broadcast_to(y[origins - 1, None, :], shape)
            errors = _rmse(predicted, truth, (0, 1))
            baseline = _rmse(held, truth, (0, 1))
            ratios = [float(a / b) if b > 0 else None for a, b in zip(errors, baseline)]
            _require(all(v is None or np.isfinite(v) for v in ratios), "persistence ratio overflow")
            metrics[key] = {
                "duration_seconds": horizon * DT,
                "rmse": errors.tolist(),
                "persistence_rmse": baseline.tolist(),
                "ratio": ratios,
                "origins": len(origins),
                "pooled_steps_per_tank": len(origins) * horizon,
            }
            gates[key] = ((baseline > 0) & (errors <= MAX_PERSISTENCE_RATIO * baseline)).tolist()
        report.update(
            integrity_passed=True,
            metrics=metrics,
            gates=gates,
            passed=all(all(values) for values in gates.values()),
            validation_score=float(nrmse.mean()),
            thresholds={"full_nrmse": MAX_NRMSE, "persistence_ratio": MAX_PERSISTENCE_RATIO},
            fitting_rows=len(fit_y),
            fitting_std=std.tolist(),
            history_samples=history,
            history_seconds=history * DT,
            scored_full_samples=len(indices),
            evidence_sha256={
                "fitting": _sha256(fit_npz), "recording": _sha256(recording_npz),
                "predictions": _sha256(predictions_npz),
            },
        )
    except (AuditError, OSError, ValueError, KeyError, TypeError) as error:
        report["issues"].append(str(error))
    return report


def audit_saved_stability(fit_npz, stability_npz, config, trace):
    """Audit six complete ten-minute trials against the unchanged domain guard."""
    report = _report("stability")
    try:
        _config_data, history = _config(config)
        fit_y, _std = _fit(fit_npz)
        arrays = _arrays(stability_npz)
        _indices(arrays["history_indices"], np.arange(history), "stability history")
        traces = _json_object(trace, "stability trace").get("cases")
        _require(isinstance(traces, dict) and set(traces) == set(CASE_NAMES),
                 "stability: all six declared trials are required")
        expected_keys = {"history_indices"}
        for name in CASE_NAMES:
            expected_keys.update(f"{prefix}_{name}" for prefix in ("commands", "predictions", "latents"))
        _require(set(arrays) == expected_keys, "stability: missing or unexpected trial arrays")
        low, high = fit_y.min(axis=0), fit_y.max(axis=0)
        margin = STABILITY_MARGIN * (high - low)
        low, high = low - margin, high + margin
        cases = {}
        for name in CASE_NAMES:
            _trace(traces[name], history, stability=True)
            if name.startswith("constant_"):
                expected = np.full((STABILITY_STEPS, 1), int(name.removeprefix("constant_")))
            else:
                expected = (((np.arange(STABILITY_STEPS) // STABILITY_SWITCH_STEPS) % 2) * 100)[:, None]
            commands = _finite_array(arrays[f"commands_{name}"], (STABILITY_STEPS, 1), f"{name} controls")
            _require(np.array_equal(commands, expected), f"{name}: command schedule changed")
            predicted = _finite_array(arrays[f"predictions_{name}"], (STABILITY_STEPS, 2), f"{name} predictions")
            latent = np.asarray(arrays[f"latents_{name}"])
            _require(latent.ndim == 2 and latent.shape[1] > 0, f"{name}: latent dimensions")
            _finite_array(latent, (STABILITY_STEPS + 1, latent.shape[1]), f"{name} latents")
            within = bool(((predicted >= low) & (predicted <= high)).all())
            cases[name] = {
                "passed": within, "complete": True, "finite": True, "within_bounds": within,
                "published_steps": len(predicted), "duration_seconds": STABILITY_STEPS * DT,
                "range_min": predicted.min(axis=0).tolist(), "range_max": predicted.max(axis=0).tolist(),
                "net_change": (predicted[-1] - predicted[0]).tolist(),
                "last_minute_change": (predicted[-1] - predicted[-601]).tolist(),
            }
        report.update(
            integrity_passed=True,
            passed=all(case["passed"] for case in cases.values()),
            cases=cases,
            bounds_low=low.tolist(),
            bounds_high=high.tolist(),
            bounds_meaning="Actual fitting-output min/max extended by 25% of fit range; empirical domain, not physical limits",
            physical_accuracy_established=False,
            evidence_sha256={"fitting": _sha256(fit_npz), "stability": _sha256(stability_npz)},
        )
    except (AuditError, OSError, ValueError, KeyError, TypeError) as error:
        report["issues"].append(str(error))
    return report


def write_report(report, output_path):
    """Create a new strict JSON report; never overwrite an earlier result."""
    text = json.dumps(report, indent=2, sort_keys=True, allow_nan=False) + "\n"
    with Path(output_path).open("x", encoding="utf-8") as stream:
        stream.write(text)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--fit", required=True, type=Path)
    parser.add_argument("--recording", type=Path)
    parser.add_argument("--predictions", required=True, type=Path)
    parser.add_argument("--config", required=True, type=Path)
    parser.add_argument("--trace", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--stability", action="store_true")
    args = parser.parse_args(argv)
    if args.output.exists():
        parser.error("Audit output must be a new path")
    if args.stability:
        report = audit_saved_stability(args.fit, args.predictions, args.config, args.trace)
    else:
        if args.recording is None:
            parser.error("--recording is required for accuracy")
        report = audit_saved_predictions(args.fit, args.recording, args.predictions, args.config, args.trace)
    write_report(report, args.output)
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
