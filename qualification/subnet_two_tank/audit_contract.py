"""Independent, NumPy-only checks of saved SUBNET qualification evidence.

This module never loads a model or imports the trainer. Predictions are scored
exactly as saved. It performs no clipping, interpolation, repair or resampling.
Saved arrays alone cannot establish the absence of teacher forcing: review the
frozen evaluator source and its execution trace as well as these numeric checks.
"""

from dataclasses import dataclass

import numpy as np


class AuditError(ValueError):
    """Evidence is missing or violates the declared qualification contract."""


@dataclass(frozen=True)
class Contract:
    dt: float = 0.1
    history: int = 100
    train_unroll: int = 200
    fit_fraction: float = 0.8
    horizons: tuple = (300, 600)
    rolling_stride: int = 100
    latent_size: int = 4
    full_nrmse_limit: float = 0.3
    minimum_improvement: float = 0.2


CONTRACT = Contract()
STABILITY_CASES = (
    "constant_0", "constant_25", "constant_50", "constant_75", "constant_100",
    "alternating_0_100",
)


def require(condition, message):
    if not condition:
        raise AuditError(message)


def numeric_array(value, name, shape=None):
    """Reject nonnumeric, complex, malformed and nonfinite evidence."""
    value = np.asarray(value)
    require(value.dtype.kind in "fiu", f"{name}: expected real numeric array")
    if shape is not None:
        require(value.shape == shape, f"{name}: expected shape {shape}, got {value.shape}")
    value = value.astype(np.float64)
    require(bool(np.isfinite(value).all()), f"{name}: nonfinite values")
    return value


def integer_indices(value, expected, name):
    value = np.asarray(value)
    require(value.dtype.kind in "iu", f"{name}: indices must be integers")
    require(np.array_equal(value, expected), f"{name}: missing, reordered or extra indices")


def validate_series(arrays, name, contract=CONTRACT):
    """Validate the raw, regularly sampled one-input/two-output trajectories."""
    require(all(k in arrays for k in ("time", "u", "y")), f"{name}: missing raw arrays")
    time = numeric_array(arrays["time"], f"{name}.time")
    require(time.ndim == 1, f"{name}.time: must be one dimensional")
    count = len(time)
    require(count >= contract.history + max(contract.horizons), f"{name}: too short")
    numeric_array(arrays["u"], f"{name}.u", (count, 1))
    y = numeric_array(arrays["y"], f"{name}.y", (count, 2))
    require(
        bool(np.allclose(np.diff(time), contract.dt, atol=1e-7, rtol=1e-6)),
        f"{name}.time: missing, duplicated or nonuniform samples",
    )
    return y


def validate_training(training, splits, contract=CONTRACT):
    """Recompute all normalizers from the fitting prefix, never validation."""
    y = validate_series(training, "training", contract)
    count = len(y)
    stop = int(np.floor(count * contract.fit_fraction))
    require(
        splits == {"fit": [0, stop], "validation": [stop, count]},
        "splits: expected a contiguous chronological 80/20 partition",
    )
    require(stop >= contract.history + contract.train_unroll, "fit partition too short")
    require(count - stop >= contract.history + max(contract.horizons), "validation too short")
    for key, width in (("u", 1), ("y", 2)):
        fitting = numeric_array(training[key], key)[:stop]
        for statistic, expected in (
            ("mean", fitting.mean(axis=0)),
            ("std", fitting.std(axis=0, ddof=0)),
        ):
            name = f"{key}_{statistic}"
            require(name in training, f"normalization: missing {name}")
            actual = numeric_array(training[name], name, (width,))
            require(
                bool(np.allclose(actual, expected, rtol=2e-6, atol=1e-7)),
                f"normalization: {name} does not match fitting data only",
            )
            if statistic == "std":
                require(bool((actual > 1e-12).all()), f"normalization: degenerate {name}")
    # Recomputed float64 values, not the saved normalizer, determine the scores.
    return stop, y[:stop].std(axis=0, ddof=0)


def validate_trace(trace, contract=CONTRACT):
    """Check the declared trace; source review is additionally required."""
    require(isinstance(trace, dict), "trace: missing object")
    require(trace.get("full_encoder_calls") == 1, "trace: full rollout must initialize once")
    require(
        [trace.get("history_start"), trace.get("history_end")] == [0, contract.history],
        "trace: wrong initialization history",
    )
    require(trace.get("teacher_forcing") is False, "trace: teacher forcing is forbidden")
    require(trace.get("repairs") is False, "trace: output repair is forbidden")


def score_predictions(y, predictions, fitting_std, contract=CONTRACT):
    """Recompute free-run and complete-horizon rolling errors independently."""
    y = numeric_array(y, "targets")
    require(y.ndim == 2 and y.shape[1] == 2, "targets: expected two sensor columns")
    std = numeric_array(fitting_std, "fitting_std", (2,))
    require(bool((std > 1e-12).all()), "fitting_std: degenerate")
    count = len(y)
    expected_full = np.arange(contract.history, count)
    require(len(expected_full) > 0, "full rollout: empty")
    require("full_indices" in predictions, "full rollout: missing indices")
    integer_indices(predictions["full_indices"], expected_full, "full_indices")
    require("full_predictions" in predictions, "full rollout: missing predictions")
    full = numeric_array(
        predictions["full_predictions"], "full_predictions", (len(expected_full), 2)
    )
    require("full_latents" in predictions, "full rollout: missing latent trace")
    numeric_array(
        predictions["full_latents"],
        "full_latents",
        (len(expected_full) + 1, contract.latent_size),
    )
    full_rmse = np.sqrt(np.mean((full - y[expected_full]) ** 2, axis=0))
    full_nrmse = full_rmse / std
    full_pass = full_nrmse <= contract.full_nrmse_limit
    result = {
        "full": {
            "samples": int(len(expected_full)),
            "rmse": full_rmse.tolist(),
            "nrmse_fit_std": full_nrmse.tolist(),
            "passed_per_sensor": full_pass.tolist(),
        },
        "rolling": {},
    }
    # Freeze selection before test access: mean per-sensor full-validation NRMSE.
    all_pass = bool(full_pass.all())
    for horizon in contract.horizons:
        starts_key = f"rolling_{horizon}_starts"
        values_key = f"rolling_{horizon}_predictions"
        require(starts_key in predictions and values_key in predictions, f"rolling {horizon}: missing arrays")
        starts = np.arange(contract.history, count - horizon + 1, contract.rolling_stride)
        require(len(starts) > 0, f"rolling {horizon}: no complete windows")
        integer_indices(predictions[starts_key], starts, starts_key)
        forecast = numeric_array(
            predictions[values_key], values_key, (len(starts), horizon, 2)
        )
        # Compare every time step, not just the final step of the horizon.
        targets = np.stack([y[start : start + horizon] for start in starts])
        persistence = y[starts - 1, None, :]
        rmse = np.sqrt(np.mean((forecast - targets) ** 2, axis=(0, 1)))
        base_rmse = np.sqrt(np.mean((persistence - targets) ** 2, axis=(0, 1)))
        nrmse = rmse / std
        improvement = [
            float(1 - error / base) if base > 0 else None
            for error, base in zip(rmse, base_rmse)
        ]
        # Zero-error persistence cannot be improved by the required 20%.
        passed = (base_rmse > 0) & (
            rmse <= (1 - contract.minimum_improvement) * base_rmse
        )
        result["rolling"][str(horizon)] = {
            "seconds": float(horizon * contract.dt),
            "windows": int(len(starts)),
            "rmse": rmse.tolist(),
            "nrmse_fit_std": nrmse.tolist(),
            "persistence_rmse": base_rmse.tolist(),
            "improvement": improvement,
            "passed_per_sensor": passed.tolist(),
        }
        all_pass = all_pass and bool(passed.all())
    result["validation_selection_score"] = float(np.mean(full_nrmse))
    result["passed"] = all_pass
    return result


def select_candidate(candidates, expected_seeds):
    """Choose solely by independently recomputed validation error, then seed."""
    require(len(expected_seeds) == 3 and len(set(expected_seeds)) == 3, "expected exactly three seeds")
    require(len(candidates) == 3, "selection: missing or extra candidates")
    require({c["seed"] for c in candidates} == set(expected_seeds), "selection: wrong seeds")
    for candidate in candidates:
        require(candidate.get("status") == "completed", "selection: unfinished candidate")
        score = candidate["validation_score"]
        require(np.isfinite(score) and score >= 0, "selection: invalid validation score")
    return min(candidates, key=lambda c: (c["validation_score"], c["seed"]))


def score_stability(fitting_y, arrays, declared, contract=CONTRACT):
    """Check six predeclared ten-minute free runs against an empirical guard.

    These bounds describe coverage of the fitting observations, not universal
    physical limits. No prediction is clipped or otherwise altered by this check.
    """
    fitting_y = numeric_array(fitting_y, "stability fitting observations")
    require(fitting_y.ndim == 2 and fitting_y.shape[1] == 2, "stability: expected two sensors")
    lower = fitting_y.min(axis=0)
    upper = fitting_y.max(axis=0)
    margin = 0.25 * (upper - lower)
    lower, upper = lower - margin, upper + margin
    count = int(round(600 / contract.dt))
    required = {"history_indices"} | {
        f"{kind}_{case}"
        for case in STABILITY_CASES for kind in ("commands", "predictions", "latents")
    }
    require(set(arrays) == required, "stability: missing or unexpected trial arrays")
    integer_indices(arrays["history_indices"], np.arange(contract.history), "stability history")
    require(isinstance(declared, dict), "stability: missing report")
    require(set(declared.get("cases", {})) == set(STABILITY_CASES), "stability: missing case reports")
    for field, expected in (("bounds_low", lower), ("bounds_high", upper)):
        actual = numeric_array(declared.get(field), f"stability {field}", (2,))
        require(bool(np.allclose(actual, expected, atol=1e-7, rtol=1e-6)), f"stability: changed {field}")
    results = {}
    initial_state = None
    initial_readings = None
    for case in STABILITY_CASES:
        if case.startswith("constant_"):
            expected = np.full((count, 1), float(case.split("_")[-1]))
        else:
            expected = (((np.arange(count) // 300) % 2) * 100.0)[:, None]
        commands = numeric_array(arrays[f"commands_{case}"], f"stability {case} commands", (count, 1))
        require(np.array_equal(commands, expected), f"stability {case}: wrong command history")
        predictions = numeric_array(arrays[f"predictions_{case}"], f"stability {case} predictions", (count, 2))
        latents = numeric_array(arrays[f"latents_{case}"], f"stability {case} latents", (count + 1, contract.latent_size))
        if initial_state is None:
            initial_state, initial_readings = latents[0], predictions[0]
        else:
            require(np.array_equal(latents[0], initial_state), "stability: cases start from different latent states")
            require(np.array_equal(predictions[0], initial_readings), "stability: cases start from different readings")
        trace = declared["cases"][case]
        require(trace.get("encoder_calls") == 1, f"stability {case}: repeated initialization")
        require(trace.get("history_start") == 0 and trace.get("history_end") == 100, f"stability {case}: wrong history")
        require(trace.get("teacher_forcing") is False and trace.get("repairs") is False, f"stability {case}: hidden correction")
        within = bool(((predictions >= lower) & (predictions <= upper)).all())
        for field, expected_flag in (("complete", True), ("finite", True), ("within_bounds", within), ("passed", within)):
            require(trace.get(field) is expected_flag, f"stability {case}: incorrect {field}")
        results[case] = {
            "samples": count,
            "range_min": predictions.min(axis=0).tolist(),
            "range_max": predictions.max(axis=0).tolist(),
            "within_bounds": within,
            "passed": within,
        }
    passed = all(case["passed"] for case in results.values())
    require(declared.get("passed") is passed, "stability: incorrect overall gate")
    return {"passed": passed, "bounds_low": lower.tolist(), "bounds_high": upper.tolist(), "cases": results}
