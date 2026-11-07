"""Autonomous, paired-response and causal forecast qualification.

The evaluator never repairs predictions or supplies future observations to a
continuing rollout. Forecast origins are independent, explicitly initialized
experiments; they are not used to reset a full episode.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
import re

import numpy as np

from .baselines import normalization_arrays, persistence_predict


class RolloutFailure(ValueError):
    def __init__(self, message, offset, predictions):
        super().__init__(message)
        self.offset = int(offset)
        self.predictions = np.asarray(predictions, dtype=np.float64).reshape(-1, 2)


def _check(deadline=None, guard=None, stage="evaluation"):
    if deadline is not None:
        deadline.check()
    if guard is not None:
        guard.check(stage)


def source_domain(episode):
    domain = episode.metadata.get("source_domain", {})
    low = np.asarray(
        [domain.get("pressure_bar_min", 0.0), domain.get("volume_m3_min", 0.0)],
        dtype=np.float64,
    )
    high = np.asarray(
        [domain.get("pressure_bar_max", 220.64), domain.get("volume_m3_max", 100.0)],
        dtype=np.float64,
    )
    if (
        not np.isfinite(low).all()
        or not np.isfinite(high).all()
        or not np.all(high > low)
    ):
        raise ValueError("Invalid reference-domain metadata")
    return low, high


def require_domain(values, episode):
    values = np.asarray(values, dtype=np.float64)
    low, high = source_domain(episode)
    if values.shape[-1:] != (2,) or not np.isfinite(values).all():
        raise ValueError("Nonfinite or malformed predicted readings")
    if not np.all(values > low) or not np.all(values < high):
        raise ValueError("Predicted readings left the pinned reference domain")


def rollout_predictions(
    model, episode, start, steps, config, deadline=None, guard=None
):
    """Return y[start:start+steps] after one causal history initialization."""
    history = int(config.history)
    if start < history or steps < 1 or start + steps > len(episode.y):
        raise ValueError("Invalid autonomous rollout interval")
    _check(deadline, guard)
    if hasattr(model, "predict") and not hasattr(model, "h"):
        # Qualified exported runtimes implement the same interface without torch.
        predicted = np.asarray(
            model.predict(episode, start, steps, deadline=deadline, guard=guard),
            dtype=np.float64,
        )
        if predicted.shape != (steps, 2):
            raise RolloutFailure("Exported prediction shape mismatch", 0, [])
        for offset, row in enumerate(predicted):
            if offset % 64 == 0:
                _check(deadline, guard)
            try:
                require_domain(row, episode)
            except ValueError as exc:
                raise RolloutFailure(str(exc), offset, predicted[: offset + 1]) from exc
        return predicted
    import torch

    model.eval()
    upast = torch.as_tensor(
        np.array(episode.u[start - history : start], dtype=np.float32, copy=True)[None]
    )
    ypast = torch.as_tensor(
        np.array(episode.y[start - history : start], dtype=np.float32, copy=True)[None]
    )
    result = []
    with torch.inference_mode():
        state = model.encoder(upast, ypast)
        for offset in range(steps):
            if offset % 64 == 0:
                _check(deadline, guard)
            if (
                state.shape != (1, int(config.nx))
                or not torch.isfinite(state).all().item()
            ):
                raise RolloutFailure("Invalid neural latent state", offset, result)
            row = model.h(state).detach().cpu().numpy().astype(np.float64)
            if row.shape != (1, 2):
                raise RolloutFailure("Neural output shape mismatch", offset, result)
            result.append(row[0].copy())
            try:
                require_domain(row[0], episode)
            except ValueError as exc:
                raise RolloutFailure(str(exc), offset, result) from exc
            if offset < steps - 1:
                command = torch.as_tensor(
                    np.array(episode.u[start + offset], dtype=np.float32, copy=True)[
                        None
                    ]
                )
                state = model.f(state, command)
    return np.asarray(result, dtype=np.float64)


def rmse(predicted, actual):
    predicted, actual = np.asarray(predicted, dtype=np.float64), np.asarray(
        actual, dtype=np.float64
    )
    if (
        predicted.shape != actual.shape
        or predicted.ndim != 2
        or predicted.shape[1] != 2
        or not len(predicted)
    ):
        raise ValueError("RMSE needs matching nonempty [N,2] arrays")
    if not np.isfinite(predicted).all() or not np.isfinite(actual).all():
        raise ValueError("RMSE cannot hide nonfinite values")
    return np.sqrt(np.mean((predicted - actual) ** 2, axis=0))


def event_origins(episode):
    """Control changes at/after the scored start, including its boundary."""
    changes = (
        np.flatnonzero(np.any(np.abs(np.diff(episode.u, axis=0)) > 1e-7, axis=1)) + 1
    )
    return changes[changes >= episode.score_start]


def forecast_gates(model_error, persistence_error, linear_error, config):
    """Avoid undefined ratios; an excluded ratio is never called a ratio pass."""
    model_error = np.asarray(model_error, dtype=np.float64)
    held = np.asarray(persistence_error, dtype=np.float64)
    linear = np.asarray(linear_error, dtype=np.float64)
    floor = np.asarray(
        getattr(config, "persistence_floor", (0.05, 0.01)), dtype=np.float64
    )
    ratio_limit = float(getattr(config, "persistence_ratio", 0.80))
    if any(
        value.shape != (2,) or not np.isfinite(value).all() or np.any(value < 0)
        for value in (model_error, held, linear)
    ):
        raise ValueError("Invalid forecast error arrays")
    eligible = held >= floor
    threshold = np.where(eligible, ratio_limit * held, floor)
    persistence_pass = model_error <= threshold
    linear_pass = model_error <= linear + 1e-12
    return {
        "model_rmse": model_error.tolist(),
        "persistence_rmse": held.tolist(),
        "linear_rmse": linear.tolist(),
        "ratio_eligible": eligible.tolist(),
        "persistence_ratio": [
            float(model_error[j] / held[j]) if eligible[j] else None for j in range(2)
        ],
        "absolute_limit_for_excluded_ratios": floor.tolist(),
        "persistence_pass": persistence_pass.tolist(),
        "linear_pass": linear_pass.tolist(),
        "passed": bool(persistence_pass.all() and linear_pass.all()),
        "gate_ratios": (
            np.r_[
                model_error / threshold, model_error / np.maximum(linear + 1e-12, 1e-12)
            ]
        ).tolist(),
    }


def first_peak_index(effect):
    """Earliest sample attaining 99% of the maximum absolute effect."""
    effect = np.asarray(effect, dtype=np.float64)
    if effect.ndim != 1 or not len(effect) or not np.isfinite(effect).all():
        raise ValueError("Invalid paired effect")
    peak = float(np.max(np.abs(effect)))
    return int(np.flatnonzero(np.abs(effect) >= 0.99 * peak)[0])


def recovery_time(effect, return_index, band, dt):
    """First post-return sample inside band continuously for 120 seconds.

    The inclusive endpoint is checked, so 120 s at a 2 s interval needs61 points.
    None denotes right-censoring; it is never replaced by the last timestamp.
    """
    effect = np.asarray(effect, dtype=np.float64)
    if (
        effect.ndim != 1
        or not np.isfinite(effect).all()
        or not 0 <= return_index < len(effect)
        or band <= 0
        or dt <= 0
    ):
        raise ValueError("Invalid recovery interval")
    sustained = int(round(120 / dt)) + 1
    for index in range(return_index, len(effect) - sustained + 1):
        if np.all(np.abs(effect[index : index + sustained]) <= band):
            return float((index - return_index) * dt)
    return None


def paired_response(reference_delta, predicted_delta, return_index, dt=2.0):
    """Score paired changed-minus-held trajectories; no state reinitialization."""
    reference_delta, predicted_delta = np.asarray(
        reference_delta, dtype=np.float64
    ), np.asarray(predicted_delta, dtype=np.float64)
    if (
        reference_delta.shape != predicted_delta.shape
        or reference_delta.ndim != 2
        or reference_delta.shape[1] != 2
    ):
        raise ValueError("Paired response shape mismatch")
    if (
        not 1 <= return_index < len(reference_delta)
        or not np.isfinite(reference_delta).all()
        or not np.isfinite(predicted_delta).all()
    ):
        raise ValueError("Invalid paired response interval")
    result, ratios = [], []
    meaningful_limits, effect_floors, recovery_floors = (
        (1.0, 0.25),
        (0.5, 0.1),
        (0.1, 0.02),
    )
    for j in range(2):
        reference, predicted = reference_delta[:, j], predicted_delta[:, j]
        peak_at = first_peak_index(reference[:return_index])
        predicted_peak_at = first_peak_index(predicted[:return_index])
        magnitude = float(np.max(np.abs(reference[:return_index])))
        meaningful = magnitude >= meaningful_limits[j]
        effect_limit = max(0.2 * magnitude, effect_floors[j])
        effect_error = float(abs(predicted[peak_at] - reference[peak_at]))
        absolute_effect_error = float(np.max(np.abs(predicted - reference)))
        scored_effect_error = effect_error if meaningful else absolute_effect_error
        signed_correct = bool(reference[peak_at] * predicted[peak_at] > 0)
        timing_error = abs(predicted_peak_at - peak_at) * dt
        timing_limit = max(10.0, 0.2 * peak_at * dt)
        band = max(0.05 * magnitude, recovery_floors[j])
        reference_recovery = recovery_time(reference, return_index, band, dt)
        predicted_recovery = recovery_time(predicted, return_index, band, dt)
        recovery_limit = (
            None if reference_recovery is None else max(30.0, 0.2 * reference_recovery)
        )
        recovery_error = (
            None
            if reference_recovery is None or predicted_recovery is None
            else abs(reference_recovery - predicted_recovery)
        )
        # Censored references are explicitly inconclusive, not successful timing.
        recovery_status = (
            "reference_censored"
            if reference_recovery is None
            else ("prediction_censored" if predicted_recovery is None else "observed")
        )
        recovery_pass = bool(
            recovery_error is not None and recovery_error <= recovery_limit
        )
        passed = bool(
            scored_effect_error <= effect_limit
            and (
                not meaningful
                or (signed_correct and timing_error <= timing_limit and recovery_pass)
            )
        )
        row = {
            "meaningful": meaningful,
            "reference_peak_magnitude": magnitude,
            "reference_peak_time_seconds": peak_at * dt,
            "predicted_peak_time_seconds": predicted_peak_at * dt,
            "signed_effect_correct": signed_correct,
            "effect_error_at_reference_peak": effect_error,
            "maximum_absolute_effect_error": absolute_effect_error,
            "effect_error_used_for_gate": scored_effect_error,
            "effect_limit": effect_limit,
            "peak_time_error_seconds": timing_error,
            "peak_time_limit_seconds": timing_limit,
            "recovery_band": band,
            "reference_recovery_seconds": reference_recovery,
            "predicted_recovery_seconds": predicted_recovery,
            "recovery_status": recovery_status,
            "recovery_timing_pass": recovery_pass if meaningful else None,
            "recovery_error_seconds": recovery_error,
            "recovery_limit_seconds": recovery_limit,
            "passed": passed,
        }
        local = [scored_effect_error / effect_limit]
        if meaningful:
            local.extend(
                [
                    0.0 if signed_correct else 2.0,
                    timing_error / timing_limit,
                    (
                        recovery_error / recovery_limit
                        if recovery_pass or recovery_error is not None
                        else 2.0
                    ),
                ]
            )
        ratios.extend(local)
        result.append(row)
    return {
        "outputs": result,
        "passed": all(row["passed"] for row in result),
        "gate_ratios": ratios,
    }


def _history_equal(left, right, history):
    a, b = left.score_start, right.score_start
    return bool(
        np.array_equal(left.time[a - history : a + 1], right.time[b - history : b + 1])
        and np.array_equal(left.u[a - history : a], right.u[b - history : b])
        and np.array_equal(left.y[a - history : a], right.y[b - history : b])
    )


def _episode_digest(episode):
    digest = hashlib.sha256()
    for value in (episode.time, episode.u, episode.y):
        array = np.ascontiguousarray(value, dtype=np.float64)
        digest.update(str(array.shape).encode("ascii"))
        digest.update(array.tobytes())
    return digest.hexdigest()


def evaluate(
    model,
    episodes,
    normalization,
    baseline,
    config,
    output_dir=None,
    deadline=None,
    guard=None,
):
    """Run all qualification gates with a fixed predictor and baseline.

    Exceptions from resource/deadline guards propagate and mark the run incomplete.
    Numerical prediction failures are retained as failed gates, not repaired.
    """
    episodes = list(episodes)
    if not episodes or len({ep.id for ep in episodes}) != len(episodes):
        raise ValueError("Evaluation needs nonempty, unique episodes")
    if len({ep.partition for ep in episodes}) != 1:
        raise ValueError(
            "Evaluation may not combine fitting/development/final partitions"
        )
    norm = normalization_arrays(normalization)
    std = norm["y_std"]
    max_nrmse = float(
        getattr(config, "max_full_nrmse", getattr(config, "maximum_full_nrmse", 0.30))
    )
    max_rmse = np.asarray(getattr(config, "max_rmse", (2.0, 0.5)), dtype=np.float64)
    horizons = tuple(int(value) for value in getattr(config, "horizons", (30, 90, 300)))
    report = {
        "schema_version": 1,
        "partition": episodes[0].partition,
        "trace_contract": {
            "full_encoder_calls_per_episode": 1,
            "measured_output_feedback_after_initialization": False,
            "full_episode_resets": 0,
            "repairs": False,
            "indexing": "y[k]=h(x[k]); x[k+1]=f(x[k],u[k]); history excludes k",
            "forecast_points": "H+1 outputs spanning exactly H transitions",
        },
        "episodes": {},
        "families": {},
        "forecasts": {},
        "paired": {},
        "gates": {},
    }
    arrays, predictions, gate_ratios, all_nrmse = {}, {}, [], []
    family_sums, forecast_sums = {}, {}
    full_ok = True
    for ep in episodes:
        _check(deadline, guard, "full_episode")
        if not re.fullmatch(r"[A-Za-z0-9_.-]+", ep.id):
            raise ValueError("Unsafe episode artifact identifier")
        begin, count = int(ep.score_start), len(ep.y) - int(ep.score_start)
        row = {
            "family": ep.family,
            "group": ep.group,
            "source_array_sha256": _episode_digest(ep),
            "scored_points": count,
            "score_start": begin,
        }
        try:
            predicted = rollout_predictions(
                model, ep, begin, count, config, deadline, guard
            )
            predictions[ep.id] = predicted
            truth = np.asarray(ep.y[begin:], dtype=np.float64)
            error = rmse(predicted, truth)
            normalized = error / std
            if not np.isfinite(normalized).all():
                raise ValueError("Normalization produced nonfinite trajectory error")
            passed = bool(np.all(error <= max_rmse) and np.all(normalized <= max_nrmse))
            row.update(
                rmse=error.tolist(),
                nrmse=normalized.tolist(),
                maximum_absolute_error=np.max(
                    np.abs(predicted - truth), axis=0
                ).tolist(),
                passed=passed,
            )
            gate_ratios.extend(np.r_[error / max_rmse, normalized / max_nrmse].tolist())
            all_nrmse.extend(normalized.tolist())
            sums, n = family_sums.get(ep.family, (np.zeros(2), 0))
            family_sums[ep.family] = (
                sums + np.sum((predicted - truth) ** 2, axis=0),
                n + count,
            )
            arrays[ep.id + "__full"] = predicted
            arrays[ep.id + "__indices"] = np.arange(begin, len(ep.y), dtype=np.int64)
        except RolloutFailure as exc:
            row.update(passed=False, failure=str(exc), failed_offset=exc.offset)
            arrays[ep.id + "__failed_prefix"] = exc.predictions
            gate_ratios.append(2.0)
        except (ValueError, FloatingPointError) as exc:
            row.update(passed=False, failure=str(exc))
            gate_ratios.append(2.0)
        full_ok &= row["passed"]
        report["episodes"][ep.id] = row
        if baseline is None:
            continue
        for horizon in horizons:
            steps = horizon + 1
            origins = [
                int(start)
                for start in event_origins(ep)
                if start >= config.history and start + steps <= len(ep.y)
            ]
            if not origins:
                continue
            predicted_windows, truth_windows, held_windows, linear_windows = (
                [],
                [],
                [],
                [],
            )
            try:
                for start in origins:
                    _check(deadline, guard, "event_forecast")
                    predicted_windows.append(
                        rollout_predictions(
                            model, ep, start, steps, config, deadline, guard
                        )
                    )
                    truth_windows.append(ep.y[start : start + steps])
                    held_windows.append(persistence_predict(ep, start, steps))
                    linear = baseline.predict(
                        ep, start, steps, deadline=deadline, guard=guard
                    )
                    require_domain(linear, ep)
                    linear_windows.append(linear)
                predicted_windows, truth_windows = np.asarray(
                    predicted_windows
                ), np.asarray(truth_windows)
                held_windows, linear_windows = np.asarray(held_windows), np.asarray(
                    linear_windows
                )
                model_ss = np.sum((predicted_windows - truth_windows) ** 2, axis=(0, 1))
                held_ss = np.sum((held_windows - truth_windows) ** 2, axis=(0, 1))
                linear_ss = np.sum((linear_windows - truth_windows) ** 2, axis=(0, 1))
                key = (ep.family, horizon)
                old = forecast_sums.get(key, (np.zeros(2), np.zeros(2), np.zeros(2), 0))
                forecast_sums[key] = tuple(
                    old[j] + value
                    for j, value in enumerate(
                        (model_ss, held_ss, linear_ss, len(origins) * steps)
                    )
                )
                prefix = ep.id + f"__forecast_{horizon}"
                arrays[prefix + "__origins"] = np.asarray(origins, dtype=np.int64)
                arrays[prefix + "__predictions"] = predicted_windows
                arrays[prefix + "__linear"] = linear_windows
            except (ValueError, FloatingPointError) as exc:
                report["forecasts"][ep.id + f"__{horizon}"] = {
                    "passed": False,
                    "failure": str(exc),
                }
                gate_ratios.append(2.0)
    for family, (sums, count) in sorted(family_sums.items()):
        error = np.sqrt(sums / count)
        normalized = error / std
        passed = bool(np.all(error <= max_rmse) and np.all(normalized <= max_nrmse))
        report["families"][family] = {
            "rmse": error.tolist(),
            "nrmse": normalized.tolist(),
            "scored_points": count,
            "passed": passed,
        }
        full_ok &= passed
    for (family, horizon), (model_ss, held_ss, linear_ss, count) in sorted(
        forecast_sums.items()
    ):
        row = forecast_gates(
            np.sqrt(model_ss / count),
            np.sqrt(held_ss / count),
            np.sqrt(linear_ss / count),
            config,
        )
        row.update(
            family=family,
            transition_count=horizon,
            horizon_seconds=horizon * config.dt,
            scored_points=count,
        )
        report["forecasts"][family + f"__{horizon}"] = row
        gate_ratios.extend(row["gate_ratios"])
    groups = {}
    for ep in episodes:
        if ep.metadata.get("kind") == "paired" or "branch" in ep.metadata:
            groups.setdefault(ep.group, {})[ep.metadata.get("branch", ep.family)] = ep
    directions = ("fuel_up", "fuel_down", "valve_up", "valve_down")
    complete_groups = 0
    for group, branches in sorted(groups.items()):
        if set(branches) != {"unchanged", *directions}:
            report["paired"][group] = {
                "passed": False,
                "failure": "Incomplete paired branches",
            }
            gate_ratios.append(2.0)
            continue
        complete_groups += 1
        base = branches["unchanged"]
        for direction in directions:
            ep = branches[direction]
            key = group + "__" + direction
            try:
                if not _history_equal(ep, base, config.history):
                    raise ValueError(
                        "Paired branches have different neural initialization histories"
                    )
                if ep.id not in predictions or base.id not in predictions:
                    raise ValueError("Paired full rollout failed")
                reference = ep.y[ep.score_start :] - base.y[base.score_start :]
                predicted = predictions[ep.id] - predictions[base.id]
                return_index = (
                    int(
                        ep.metadata.get(
                            "return_index", ep.score_start + int(1800 / config.dt)
                        )
                    )
                    - ep.score_start
                )
                report["paired"][key] = paired_response(
                    reference, predicted, return_index, config.dt
                )
                gate_ratios.extend(report["paired"][key]["gate_ratios"])
            except (ValueError, FloatingPointError) as exc:
                report["paired"][key] = {"passed": False, "failure": str(exc)}
                gate_ratios.append(2.0)
    holds = [ep for ep in episodes if ep.metadata.get("kind") == "hold"]
    held_pairs = {tuple(np.asarray(ep.u[ep.score_start], dtype=float)) for ep in holds}
    full_panel_required = bool(getattr(config, "require_full_panel", True))
    forecast_coverage = bool(
        baseline is not None
        and all(any(key[1] == horizon for key in forecast_sums) for horizon in horizons)
    )
    panel_coverage = complete_groups >= 3 and len(held_pairs) == 9
    report["gates"] = {
        "autonomous_accuracy_and_domain": bool(full_ok),
        "linear_baseline_available": baseline is not None,
        "forecast_coverage": forecast_coverage,
        "forecast_usefulness": bool(
            report["forecasts"]
            and all(row["passed"] for row in report["forecasts"].values())
        ),
        "paired_panel_coverage": panel_coverage if full_panel_required else True,
        "paired_response": (
            bool(
                report["paired"]
                and all(row["passed"] for row in report["paired"].values())
            )
            if full_panel_required
            else all(row["passed"] for row in report["paired"].values())
        ),
    }
    report["coverage"] = {
        "complete_paired_prehistories": complete_groups,
        "distinct_hold_pairs": len(held_pairs),
        "event_families": sorted({key[0] for key in forecast_sums}),
        "required_transition_counts": list(horizons),
    }
    failed_gates = [key for key, value in report["gates"].items() if not value]
    if failed_gates:
        gate_ratios.append(2.0)
    report.update(
        passed=not failed_gates,
        failed_gates=failed_gates,
        score_worst=max(gate_ratios, default=2.0),
        mean_nrmse=float(np.mean(all_nrmse)) if all_nrmse else None,
    )
    report["worst_gate_ratio"] = report["score_worst"]
    if output_dir is not None:
        output_dir = Path(output_dir)
        output_dir.mkdir(parents=True, exist_ok=True)
        target = output_dir / "predictions.npz"
        if target.exists() or (output_dir / "evaluation.json").exists():
            raise FileExistsError("Refusing to overwrite saved evaluation evidence")
        np.savez_compressed(target, **arrays)
        report["prediction_artifact"] = {
            "path": str(target.resolve()),
            "sha256": hashlib.sha256(target.read_bytes()).hexdigest(),
            "keys": sorted(arrays),
        }
        (output_dir / "evaluation.json").write_text(
            json.dumps(report, indent=2, allow_nan=False) + "\n", encoding="utf-8"
        )
    return report
