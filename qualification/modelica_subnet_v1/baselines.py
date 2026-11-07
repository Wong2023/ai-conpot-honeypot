"""Causal persistence and ridge ARX references for the frozen boiler experiment.

Neither baseline receives a future measured output. The ARX normal equations are
accumulated in bounded chunks instead of materializing a corpus-wide lag matrix.
"""

from __future__ import annotations

from dataclasses import dataclass
import json
from pathlib import Path

import numpy as np


def _check(deadline=None, guard=None, stage="baseline"):
    if deadline is not None:
        deadline.check()
    if guard is not None:
        guard.check(stage)


def normalization_arrays(normalization):
    result = {}
    for name in ("u_mean", "u_std", "y_mean", "y_std"):
        value = np.asarray(normalization[name], dtype=np.float64)
        if value.shape != (2,) or not np.isfinite(value).all():
            raise ValueError(f"{name} must contain two finite values")
        if name.endswith("std") and np.any(value <= 0):
            raise ValueError(f"{name} must be positive")
        result[name] = value
    return result


def persistence_predict(episode, start, steps):
    if start < 1 or steps < 1 or start + steps > len(episode.y):
        raise ValueError("Invalid persistence forecast interval")
    return np.repeat(
        np.asarray(episode.y[start - 1 : start], dtype=np.float64), steps, axis=0
    )


@dataclass
class LinearARX:
    order: int
    penalty: float
    coefficients: np.ndarray
    normalization: dict

    def __post_init__(self):
        if (
            not isinstance(self.order, int)
            or isinstance(self.order, bool)
            or self.order < 1
        ):
            raise ValueError("ARX order must be positive")
        if not np.isfinite(self.penalty) or self.penalty < 0:
            raise ValueError("Invalid ridge penalty")
        self.normalization = normalization_arrays(self.normalization)
        self.coefficients = np.asarray(self.coefficients, dtype=np.float64)
        if (
            self.coefficients.shape != (4 * self.order + 1, 2)
            or not np.isfinite(self.coefficients).all()
        ):
            raise ValueError("Invalid ARX coefficients")

    def predict(self, episode, start, steps, deadline=None, guard=None):
        """Predict y[start:start+steps] from history ending at start-1.

        y[k] uses predicted/measured y[k-1..k-p] and applied u[k-1..k-p].
        Current u[k] first affects y[k+1], matching the no-feedthrough contract.
        """
        if start < self.order or steps < 1 or start + steps > len(episode.y):
            raise ValueError("ARX forecast lacks history or exceeds the episode")
        norm = self.normalization
        controls = (np.asarray(episode.u, dtype=np.float64) - norm["u_mean"]) / norm[
            "u_std"
        ]
        history = (
            np.asarray(episode.y[start - self.order : start], dtype=np.float64)
            - norm["y_mean"]
        ) / norm["y_std"]
        generated = np.empty((self.order + steps, 2), dtype=np.float64)
        generated[: self.order] = history
        features = np.empty(4 * self.order + 1, dtype=np.float64)
        features[-1] = 1.0
        for offset in range(steps):
            if offset % 64 == 0:
                _check(deadline, guard, "linear_forecast")
            k = start + offset
            features[: 2 * self.order] = generated[offset : offset + self.order][
                ::-1
            ].reshape(-1)
            features[2 * self.order : -1] = controls[k - self.order : k][::-1].reshape(
                -1
            )
            with np.errstate(over="ignore", invalid="ignore"):
                generated[self.order + offset] = features @ self.coefficients
            if not np.isfinite(generated[self.order + offset]).all():
                raise FloatingPointError(f"ARX diverged at index {k}")
        return generated[self.order :] * norm["y_std"] + norm["y_mean"]

    def to_dict(self):
        return {
            "type": "ridge_arx",
            "version": 1,
            "order": self.order,
            "penalty": self.penalty,
            "coefficients": self.coefficients.tolist(),
            "normalization": {
                key: value.tolist() for key, value in self.normalization.items()
            },
            "index_convention": "y[k] from y/u[k-1..k-p]; no future measured output",
        }

    @classmethod
    def from_dict(cls, value):
        if value.get("type") != "ridge_arx" or value.get("version") != 1:
            raise ValueError("Unsupported linear baseline artifact")
        return cls(
            int(value["order"]),
            float(value["penalty"]),
            value["coefficients"],
            value["normalization"],
        )


def _normal_equations(episodes, norm, order, deadline=None, guard=None):
    """Accumulate each lag design once; ridge penalties reuse these statistics."""
    episodes = list(episodes)
    if not episodes or any(ep.partition != "fit" for ep in episodes):
        raise ValueError("ARX fitting accepts fitting episodes only")
    width = 4 * order + 1
    gram = np.zeros((width, width), dtype=np.float64)
    cross = np.zeros((width, 2), dtype=np.float64)
    count = 0
    lag = np.arange(1, order + 1)
    for ep in episodes:
        u = (np.asarray(ep.u, dtype=np.float64) - norm["u_mean"]) / norm["u_std"]
        y = (np.asarray(ep.y, dtype=np.float64) - norm["y_mean"]) / norm["y_std"]
        if (
            len(y) <= order
            or u.shape != y.shape
            or y.shape[1:] != (2,)
            or not np.isfinite(u).all()
            or not np.isfinite(y).all()
        ):
            raise ValueError("Invalid or insufficient fitting trajectory")
        for begin in range(order, len(y), 1024):
            _check(deadline, guard, "linear_fit")
            origins = np.arange(begin, min(begin + 1024, len(y)))
            indices = origins[:, None] - lag[None, :]
            features = np.concatenate(
                (
                    y[indices].reshape(len(origins), -1),
                    u[indices].reshape(len(origins), -1),
                    np.ones((len(origins), 1)),
                ),
                axis=1,
            )
            gram += features.T @ features
            cross += features.T @ y[origins]
            count += len(origins)
    if not count:
        raise ValueError("No usable fitting rows")
    gram /= count
    cross /= count
    return gram, cross


def fit_arx(
    episodes,
    normalization,
    order,
    penalty,
    deadline=None,
    guard=None,
    *,
    _equations=None,
):
    """Fit one candidate from fitting episodes only, with an unpenalized bias."""
    episodes = list(episodes)
    if not episodes or any(ep.partition != "fit" for ep in episodes):
        raise ValueError("ARX fitting accepts fitting episodes only")
    norm = normalization_arrays(normalization)
    gram, cross = (
        _normal_equations(episodes, norm, order, deadline, guard)
        if _equations is None
        else _equations
    )
    width = 4 * order + 1
    if (
        gram.shape != (width, width)
        or cross.shape != (width, 2)
        or not np.isfinite(gram).all()
        or not np.isfinite(cross).all()
    ):
        raise ValueError("Invalid fitting sufficient statistics")
    gram = gram.copy()
    diagonal = np.arange(width - 1)
    gram[diagonal, diagonal] += penalty
    _check(deadline, guard, "linear_solve")
    try:
        coefficients = np.linalg.solve(gram, cross)
    except np.linalg.LinAlgError as exc:
        raise ValueError("Singular ARX candidate") from exc
    _check(deadline, guard, "linear_solve_complete")
    return LinearARX(int(order), float(penalty), coefficients, norm)


def _domain_ok(predictions, episode):
    domain = episode.metadata.get("source_domain", {})
    lo = np.array(
        [domain.get("pressure_bar_min", 0.0), domain.get("volume_m3_min", 0.0)]
    )
    hi = np.array(
        [domain.get("pressure_bar_max", 220.64), domain.get("volume_m3_max", 100.0)]
    )
    return bool(
        np.isfinite(predictions).all()
        and np.all(predictions > lo)
        and np.all(predictions < hi)
    )


def fit_baselines(
    fit_episodes,
    dev_episodes,
    normalization,
    config,
    output_dir=None,
    deadline=None,
    guard=None,
):
    """Select linear settings on development full autonomous predictions only."""
    fit_episodes, dev_episodes = list(fit_episodes), list(dev_episodes)
    if not dev_episodes or any(ep.partition != "dev" for ep in dev_episodes):
        raise ValueError("Baseline selection requires development episodes only")
    if {ep.id for ep in fit_episodes} & {ep.id for ep in dev_episodes} or {
        ep.group for ep in fit_episodes
    } & {ep.group for ep in dev_episodes}:
        raise ValueError("Fitting/development episode or group overlap")
    orders = getattr(config, "baseline_orders", (1, 10, 60, 300))
    penalties = getattr(config, "ridge_penalties", (1e-6, 1e-3, 1.0, 100.0))
    std = normalization_arrays(normalization)["y_std"]
    results, selected, selected_key = [], None, None
    for order in orders:
        equations = _normal_equations(
            fit_episodes, normalization_arrays(normalization), order, deadline, guard
        )
        for penalty in penalties:
            _check(deadline, guard, "baseline_candidate")
            row = {"order": order, "penalty": penalty, "valid": False}
            try:
                candidate = fit_arx(
                    fit_episodes,
                    normalization,
                    order,
                    penalty,
                    deadline,
                    guard,
                    _equations=equations,
                )
                errors = []
                per_episode = {}
                for ep in dev_episodes:
                    predicted = candidate.predict(
                        ep, ep.score_start, len(ep.y) - ep.score_start, deadline, guard
                    )
                    if not _domain_ok(predicted, ep):
                        raise FloatingPointError(f"ARX left reference domain: {ep.id}")
                    error = (
                        np.sqrt(
                            np.mean((predicted - ep.y[ep.score_start :]) ** 2, axis=0)
                        )
                        / std
                    )
                    if not np.isfinite(error).all():
                        raise FloatingPointError("ARX error normalization is nonfinite")
                    errors.extend(error.tolist())
                    per_episode[ep.id] = error.tolist()
                key = (max(errors), float(np.mean(errors)), int(order), float(penalty))
                row.update(
                    valid=True,
                    worst_nrmse=key[0],
                    mean_nrmse=key[1],
                    episode_nrmse=per_episode,
                )
                if selected_key is None or key < selected_key:
                    selected, selected_key = candidate, key
            except (ValueError, FloatingPointError, np.linalg.LinAlgError) as exc:
                row["failure"] = str(exc)
            results.append(row)
    report = {
        "selection": "development full autonomous worst NRMSE, mean, order, penalty",
        "candidates": results,
        "available": selected is not None,
    }
    if selected is not None:
        report["selected"] = {
            "order": selected.order,
            "penalty": selected.penalty,
            "worst_nrmse": selected_key[0],
            "mean_nrmse": selected_key[1],
        }
    if output_dir is not None:
        path = Path(output_dir)
        path.mkdir(parents=True, exist_ok=True)
        (path / "baseline_selection.json").write_text(
            json.dumps(report, indent=2, allow_nan=False) + "\n", encoding="utf-8"
        )
        if selected is not None:
            (path / "linear_baseline.json").write_text(
                json.dumps(selected.to_dict(), indent=2, allow_nan=False) + "\n",
                encoding="utf-8",
            )
    return selected, report
