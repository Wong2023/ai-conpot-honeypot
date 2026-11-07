"""Frozen accuracy gates; one-step accuracy is not a qualification criterion."""

import numpy as np

from .data import valid_origins


def rmse(predictions, truth, axes):
    predictions = np.asarray(predictions, dtype=np.float64)
    truth = np.asarray(truth, dtype=np.float64)
    if predictions.shape != truth.shape or not np.isfinite(predictions).all() or not np.isfinite(truth).all():
        raise ValueError("Invalid predictions/target shape or non-finite values")
    return np.sqrt(np.mean(np.square(predictions - truth), axis=axes))


def score_predictions(arrays, y, y_std, config):
    indices = np.arange(config.history, len(y))
    if not np.array_equal(arrays["full_indices"], indices):
        raise ValueError("Full simulation must cover every sample after its single warm start")
    full_rmse = rmse(arrays["full_predictions"], y[indices], axes=0)
    nrmse = full_rmse / np.asarray(y_std, dtype=np.float64)
    if not np.isfinite(nrmse).all():
        raise ValueError("Invalid fitting-only normalization")
    metrics = {"full": {"rmse": full_rmse.tolist(), "nrmse": nrmse.tolist()}}
    gates = {"full_nrmse": (nrmse <= config.maximum_full_nrmse).tolist()}
    for horizon in config.horizons:
        starts = valid_origins(len(y), config.history, horizon, config.rolling_stride)
        if not np.array_equal(arrays[f"rolling_{horizon}_starts"], starts):
            raise ValueError("Rolling origins differ from the frozen contract")
        truth = y[starts[:, None] + np.arange(horizon)]
        held = np.broadcast_to(y[starts - 1, None, :], truth.shape)
        errors = rmse(arrays[f"rolling_{horizon}_predictions"], truth, axes=(0, 1))
        baseline = rmse(held, truth, axes=(0, 1))
        ratios = [float(a / b) if b > 0 else None for a, b in zip(errors, baseline)]
        metrics[f"rolling_{horizon}"] = {
            "rmse": errors.tolist(), "persistence_rmse": baseline.tolist(), "ratio": ratios,
            "origins": len(starts), "pooled_steps_per_tank": len(starts) * horizon,
        }
        gates[f"rolling_{horizon}"] = ((baseline > 0) & (errors <= config.maximum_persistence_ratio * baseline)).tolist()
    return {
        "metrics": metrics,
        "gates": gates,
        "passed": all(all(result) for result in gates.values()),
        "validation_score": float(nrmse.mean()),
    }
