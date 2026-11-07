"""Strict workbook import; original observations and split boundaries survive."""

from pathlib import Path

import numpy as np
from openpyxl import load_workbook

HEADERS = (" - Time", " - Tank 1", " - Tank 2", " - Pump 1")


def read_recording(path, expected_rows, dt=0.1):
    book = load_workbook(Path(path), read_only=True, data_only=False)
    try:
        if book.sheetnames != ["Sheet1"]:
            raise ValueError("Expected exactly the original Sheet1 recording")
        rows = book["Sheet1"].iter_rows(values_only=True)
        if tuple(next(rows)) != HEADERS:
            raise ValueError("Unexpected workbook columns or order")
        collected = []
        for row in rows:
            if len(row) != 4 or any(
                isinstance(value, bool) or not isinstance(value, (int, float))
                for value in row
            ):
                raise ValueError("Recording contains missing, formula or nonnumeric cells")
            collected.append(row)
    finally:
        book.close()
    array = np.asarray(collected, dtype=np.float64)
    if array.shape != (expected_rows, 4) or not np.isfinite(array).all():
        raise ValueError("Wrong recording length or non-finite observations")
    if not np.allclose(array[:, 0], np.arange(expected_rows) * dt, rtol=0, atol=1e-8):
        raise ValueError("Time must start at zero and remain continuous at the frozen dt")
    if np.any((array[:, 3] < 0) | (array[:, 3] > 100)):
        raise ValueError("Pump command outside the recorded 0..100 contract")
    return {"time": array[:, 0], "u": array[:, 3:4], "y": array[:, 1:3]}


def fit_normalization(data, fit_rows):
    result = {}
    for name in ("u", "y"):
        fitting = data[name][:fit_rows]
        result[name + "_mean"] = fitting.mean(axis=0)
        result[name + "_std"] = fitting.std(axis=0, ddof=0)
        if not np.isfinite(result[name + "_std"]).all() or np.any(result[name + "_std"] <= 0):
            raise ValueError("Fit partition must have finite positive variance")
    return result


def valid_origins(length, history, horizon, stride=1):
    if min(history, horizon, stride) <= 0 or length < history + horizon:
        raise ValueError("Insufficient contiguous history and future within this partition")
    return np.arange(history, length - horizon + 1, stride, dtype=np.int64)


def batch_windows(u, y, origins, history, horizon):
    """Every future target is strictly outside the encoder history."""
    origins = np.asarray(origins, dtype=np.int64)
    if origins.ndim != 1 or not len(origins):
        raise ValueError("Origins must be a nonempty vector")
    if np.any(origins < history) or np.any(origins + horizon > len(u)) or len(u) != len(y):
        raise ValueError("Window crosses a recording or partition boundary")
    past = origins[:, None] + np.arange(-history, 0)
    future = origins[:, None] + np.arange(horizon)
    return tuple(np.ascontiguousarray(a, dtype=np.float32) for a in (u[past], y[past], u[future], y[future]))
