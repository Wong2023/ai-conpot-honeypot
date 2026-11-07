"""Recompute saved-array metrics independently of the model/evaluator code."""

import hashlib
from pathlib import Path

import numpy as np

from .contract import Config, sha256


def _digest(episode):
    digest = hashlib.sha256()
    for value in (episode.time, episode.u, episode.y):
        array = np.ascontiguousarray(value, dtype=np.float64)
        digest.update(str(array.shape).encode("ascii"))
        digest.update(array.tobytes())
    return digest.hexdigest()


def _close(actual, expected):
    return bool(np.allclose(actual, expected, rtol=1e-9, atol=1e-10))


def _pair_outcome(reference, predicted, returned, dt):
    """Independent effect/timing/recovery recomputation, without evaluator imports."""
    rows = []
    for j in range(2):
        a, b = reference[:, j], predicted[:, j]
        magnitude = np.max(np.abs(a[:returned]))
        pa = next(
            i for i, value in enumerate(abs(a[:returned])) if value >= 0.99 * magnitude
        )
        mb = np.max(np.abs(b[:returned]))
        pb = next(i for i, value in enumerate(abs(b[:returned])) if value >= 0.99 * mb)
        meaningful = magnitude >= (1.0, 0.25)[j]
        error = abs(b[pa] - a[pa])
        limit = max(0.2 * magnitude, (0.5, 0.1)[j])
        band = max(0.05 * magnitude, (0.1, 0.02)[j])

        def recovery(series):
            n = round(120 / dt) + 1
            for i in range(returned, len(series) - n + 1):
                if all(abs(value) <= band for value in series[i : i + n]):
                    return (i - returned) * dt
            return None

        ra, rb = recovery(a), recovery(b)
        timing = abs(pb - pa) * dt
        recovery_ok = (
            ra is not None and rb is not None and abs(ra - rb) <= max(30.0, 0.2 * ra)
        )
        scored_error = error if meaningful else float(np.max(np.abs(b - a)))
        passed = scored_error <= limit and (
            not meaningful
            or (
                a[pa] * b[pa] > 0 and timing <= max(10.0, 0.2 * pa * dt) and recovery_ok
            )
        )
        rows.append(
            {
                "passed": bool(passed),
                "effect_error_at_reference_peak": float(error),
                "reference_peak_time_seconds": float(pa * dt),
                "predicted_peak_time_seconds": float(pb * dt),
                "reference_recovery_seconds": ra,
                "predicted_recovery_seconds": rb,
            }
        )
    return rows


def audit_saved_predictions(evaluation_dir, episodes, normalization, report):
    issues = []
    episodes = list(episodes)
    config = Config()
    path = Path(evaluation_dir) / "predictions.npz"
    artifact = report.get("prediction_artifact", {})
    if not path.is_file() or sha256(path) != artifact.get("sha256"):
        return {
            "passed": False,
            "integrity_passed": False,
            "issues": ["Prediction artifact missing/hash mismatch"],
        }
    if set(report.get("episodes", {})) != {ep.id for ep in episodes}:
        issues.append("Episode identity/coverage differs from the evaluation inputs")
    if {ep.id for ep in episodes} & set(normalization.get("fitting_episode_ids", [])):
        issues.append("Evaluation episode entered fitting normalization")
    if {ep.group for ep in episodes} & set(normalization.get("fitting_groups", [])):
        issues.append("Related evaluation group entered fitting normalization")
    std = np.asarray(normalization["y_std"], dtype=np.float64)
    full, families, forecasts = {}, {}, {}
    accuracy = True
    paired_ok = True
    with np.load(path, allow_pickle=False) as saved:
        for ep in episodes:
            entry = report.get("episodes", {}).get(ep.id, {})
            if entry.get("source_array_sha256") != _digest(ep):
                issues.append("Source array digest mismatch: " + ep.id)
            key = ep.id + "__full"
            if key not in saved or ep.id + "__indices" not in saved:
                issues.append("Missing full generated trajectory: " + ep.id)
                accuracy = False
                continue
            indices = np.arange(ep.score_start, len(ep.y))
            prediction = saved[key]
            if (
                not np.array_equal(saved[ep.id + "__indices"], indices)
                or prediction.shape != (len(indices), 2)
                or not np.isfinite(prediction).all()
            ):
                issues.append(
                    "Full trajectory shape/index/finiteness mismatch: " + ep.id
                )
                accuracy = False
                continue
            full[ep.id] = prediction
            differences = prediction - ep.y[indices]
            squared = (differences**2).sum(axis=0)
            error = np.sqrt(squared / len(indices))
            nrmse = error / std
            domain = ep.metadata.get("source_domain", {})
            lo = [domain.get("pressure_bar_min", 0.0), domain.get("volume_m3_min", 0.0)]
            hi = [
                domain.get("pressure_bar_max", 220.64),
                domain.get("volume_m3_max", 100.0),
            ]
            valid = bool(
                np.all(error <= config.max_rmse)
                and np.all(nrmse <= 0.30)
                and np.all(prediction > lo)
                and np.all(prediction < hi)
            )
            accuracy &= valid
            if not (
                _close(error, entry.get("rmse", [np.nan] * 2))
                and _close(nrmse, entry.get("nrmse", [np.nan] * 2))
                and entry.get("passed") == valid
            ):
                issues.append("Full metric/flag mismatch: " + ep.id)
            old_ss, old_count = families.get(ep.family, (np.zeros(2), 0))
            families[ep.family] = old_ss + squared, old_count + len(indices)
            events = (
                np.flatnonzero(np.any(np.abs(np.diff(ep.u, axis=0)) > 1e-7, axis=1)) + 1
            )
            for horizon in config.horizons:
                origins = events[
                    (events >= ep.score_start)
                    & (events >= config.history)
                    & (events + horizon + 1 <= len(ep.y))
                ]
                if not len(origins):
                    continue
                prefix = ep.id + f"__forecast_{horizon}"
                if any(
                    prefix + ending not in saved
                    for ending in ("__origins", "__predictions", "__linear")
                ):
                    issues.append("Missing event forecast arrays: " + prefix)
                    continue
                if not np.array_equal(origins, saved[prefix + "__origins"]):
                    issues.append("Event origin coverage mismatch: " + prefix)
                    continue
                actual = np.stack([ep.y[i : i + horizon + 1] for i in origins])
                held = np.stack(
                    [np.tile(ep.y[i - 1], (horizon + 1, 1)) for i in origins]
                )
                model = saved[prefix + "__predictions"]
                linear = saved[prefix + "__linear"]
                if (
                    model.shape != actual.shape
                    or linear.shape != actual.shape
                    or not np.isfinite(model).all()
                    or not np.isfinite(linear).all()
                ):
                    issues.append("Invalid forecast shape/values: " + prefix)
                    continue
                totals = [
                    np.sum((values - actual) ** 2, axis=(0, 1))
                    for values in (model, held, linear)
                ]
                key = (ep.family, horizon)
                previous = forecasts.get(
                    key, (np.zeros(2), np.zeros(2), np.zeros(2), 0)
                )
                forecasts[key] = tuple(
                    previous[i] + value
                    for i, value in enumerate((*totals, len(origins) * (horizon + 1)))
                )
        for family, (squared, count) in families.items():
            expected = report.get("families", {}).get(family, {})
            error = np.sqrt(squared / count)
            valid = bool(
                np.all(error <= config.max_rmse) and np.all(error / std <= 0.30)
            )
            accuracy &= valid
            if (
                not _close(error, expected.get("rmse", [np.nan] * 2))
                or expected.get("passed") != valid
            ):
                issues.append("Family metric/flag mismatch: " + family)
        for (family, horizon), (
            model_ss,
            held_ss,
            linear_ss,
            count,
        ) in forecasts.items():
            model, held, linear = [
                np.sqrt(total / count) for total in (model_ss, held_ss, linear_ss)
            ]
            eligible = held >= config.persistence_floor
            limits = np.where(eligible, 0.80 * held, config.persistence_floor)
            valid = bool(np.all(model <= limits) and np.all(model <= linear + 1e-12))
            accuracy &= valid
            key = family + f"__{horizon}"
            expected = report.get("forecasts", {}).get(key, {})
            if (
                not all(
                    _close(value, expected.get(name, [np.nan] * 2))
                    for value, name in (
                        (model, "model_rmse"),
                        (held, "persistence_rmse"),
                        (linear, "linear_rmse"),
                    )
                )
                or expected.get("passed") != valid
            ):
                issues.append("Forecast metric/flag mismatch: " + key)
        groups = {}
        for ep in episodes:
            if ep.metadata.get("kind") == "paired":
                groups.setdefault(ep.group, {})[ep.metadata["branch"]] = ep
        for group, branches in groups.items():
            if set(branches) != {
                "unchanged",
                "fuel_up",
                "fuel_down",
                "valve_up",
                "valve_down",
            }:
                issues.append("Incomplete paired group: " + group)
                continue
            base = branches["unchanged"]
            for name, ep in branches.items():
                if name == "unchanged" or ep.id not in full or base.id not in full:
                    continue
                delta = ep.y[ep.score_start :] - base.y[base.score_start :]
                predicted = full[ep.id] - full[base.id]
                returned = ep.metadata["return_index"] - ep.score_start
                rows = _pair_outcome(delta, predicted, returned, 2.0)
                key = group + "__" + name
                recorded = report.get("paired", {}).get(key, {})
                if len(recorded.get("outputs", [])) != 2:
                    issues.append("Paired output metric count mismatch: " + key)
                accuracy &= all(row["passed"] for row in rows)
                paired_ok &= all(row["passed"] for row in rows)
                if recorded.get("passed") != all(row["passed"] for row in rows):
                    issues.append("Paired flag mismatch: " + key)
                for row, old in zip(rows, recorded.get("outputs", [])):
                    for field, value in row.items():
                        if value is None:
                            same = old.get(field) is None
                        elif isinstance(value, bool):
                            same = old.get(field) == value
                        else:
                            same = _close(value, old.get(field, np.nan))
                        if not same:
                            issues.append(
                                "Paired metric mismatch: " + key + "/" + field
                            )
    complete_groups = sum(
        set(branches) == {"unchanged", "fuel_up", "fuel_down", "valve_up", "valve_down"}
        for branches in groups.values()
    )
    hold_pairs = {
        tuple(ep.u[ep.score_start])
        for ep in episodes
        if ep.metadata.get("kind") == "hold"
    }
    coverage = (
        complete_groups >= 3
        and len(hold_pairs) == 9
        and all(
            any(key[1] == horizon for key in forecasts) for horizon in config.horizons
        )
    )
    if report.get("passed") and (
        not coverage or not all(report.get("gates", {}).values())
    ):
        issues.append(
            "Passing report lacks complete paired/hold/forecast gate coverage"
        )
    return {
        "passed": not issues and accuracy and report.get("passed") is True,
        "integrity_passed": not issues,
        "accuracy_recomputed_passed": bool(accuracy),
        "issues": issues,
        "episode_count": len(episodes),
        "prediction_sha256": sha256(path),
        "auditor_sha256": sha256(__file__),
        "limitations": [
            "Saved arrays do not alone establish causal execution; frozen model/evaluator source and causal fixtures supply that evidence.",
            "No model is loaded or executed by this auditor.",
        ],
    }
