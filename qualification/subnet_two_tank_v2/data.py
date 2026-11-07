"""Training-only blocked development data for the second SUBNET study.

The official test recording is deliberately outside this module's API.  The
three validation folds are development evidence, not a fresh unseen test.
Statistics may combine fitting segments; temporal windows never do.
"""

from dataclasses import asdict, dataclass
from hashlib import sha256
from numbers import Integral
from pathlib import Path

import numpy as np
from openpyxl import load_workbook

TRAINING_SHA256 = "2c208062508a74c4887d8e34435cadf492830d3057b9de348a3a510b2e9f15b9"
TRAINING_ROWS = 21000
DT = 0.1
HEADERS = (" - Time", " - Tank 1", " - Tank 2", " - Pump 1")


@dataclass(frozen=True)
class Fold:
    name: str
    fit_segments: tuple
    validation: tuple
    excluded_segments: tuple

    def to_dict(self):
        return asdict(self)


def _integer(value, name, minimum=0):
    if isinstance(value, bool) or not isinstance(value, Integral) or value < minimum:
        raise ValueError(f"{name} must be an integer >= {minimum}")
    return int(value)


def _segments(segments, length=None):
    """Reject ambiguous, overlapping or out-of-order half-open intervals."""
    result = []
    for segment in segments:
        if len(segment) != 2:
            raise ValueError("Each segment must contain exactly start and end")
        start = _integer(segment[0], "segment start")
        end = _integer(segment[1], "segment end", 1)
        if start >= end or (length is not None and end > length):
            raise ValueError("Segment must be nonempty and inside the recording")
        if result and start < result[-1][1]:
            raise ValueError("Segments must be ordered and disjoint")
        result.append((start, end))
    if not result:
        raise ValueError("At least one nonempty segment is required")
    return tuple(result)


def _arrays(data):
    u = np.asarray(data["u"])
    y = np.asarray(data["y"])
    if u.ndim != 2 or u.shape[1] != 1 or y.shape != (len(u), 2):
        raise ValueError("Expected one command and two sensors on a shared timeline")
    if not np.isfinite(u).all() or not np.isfinite(y).all():
        raise ValueError("Commands and sensors must remain finite")
    return u, y


def _read_recording(path, expected_rows, dt=DT):
    """Strict parser, separated from provenance checks for small unit fixtures."""
    expected_rows = _integer(expected_rows, "expected_rows", 1)
    if not np.isfinite(dt) or dt <= 0:
        raise ValueError("Sample interval must be finite and positive")
    book = load_workbook(Path(path), read_only=True, data_only=False)
    try:
        if book.sheetnames != ["Sheet1"]:
            raise ValueError("Expected exactly the original Sheet1 recording")
        rows = book["Sheet1"].iter_rows(values_only=True)
        if tuple(next(rows, ())) != HEADERS:
            raise ValueError("Unexpected workbook columns or order")
        collected = []
        for row in rows:
            if len(row) != 4 or any(
                isinstance(value, bool) or not isinstance(value, (int, float))
                for value in row
            ):
                raise ValueError(
                    "Recording contains missing, formula or nonnumeric cells"
                )
            collected.append(row)
    finally:
        book.close()
    values = np.asarray(collected, dtype=np.float64)
    if values.shape != (expected_rows, 4) or not np.isfinite(values).all():
        raise ValueError("Wrong recording length or non-finite observations")
    if not np.allclose(values[:, 0], np.arange(expected_rows) * dt, rtol=0, atol=1e-8):
        raise ValueError(
            "Time must start at zero and remain continuous at the declared dt"
        )
    if np.any((values[:, 3] < 0) | (values[:, 3] > 100)):
        raise ValueError("Pump command outside the recorded 0..100 contract")
    return {"time": values[:, 0], "u": values[:, 3:4], "y": values[:, 1:3]}


def read_training(path):
    """Read only the known original training workbook, preserving raw readings."""
    path = Path(path)
    with path.open("rb") as stream:
        digest = sha256()
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    if digest.hexdigest() != TRAINING_SHA256:
        raise ValueError("Workbook does not match the frozen original training SHA256")
    return _read_recording(path, TRAINING_ROWS, DT)


def development_folds(length=TRAINING_ROWS, embargo=100):
    """Three contiguous validation thirds, each excluded from that fold's fit.

    The first validation rows supply its encoder history; fitting never borrows
    them.  Embargo rows belong to neither fitting nor validation in that fold.
    Samples can have different roles in other folds, as in cross-validation.
    """
    length = _integer(length, "length", 3)
    embargo = _integer(embargo, "embargo")
    boundaries = tuple(length * index // 3 for index in range(4))
    folds = []
    for index, (start, end) in enumerate(zip(boundaries[:-1], boundaries[1:])):
        left = max(0, start - embargo)
        right = min(length, end + embargo)
        fit = tuple(
            segment
            for segment in ((0, left), (right, length))
            if segment[0] < segment[1]
        )
        excluded = tuple(
            segment
            for segment in ((left, start), (end, right))
            if segment[0] < segment[1]
        )
        folds.append(
            Fold(f"fold-{index}", _segments(fit, length), (start, end), excluded)
        )
    return tuple(folds)


def fit_normalization(data, fit_segments):
    """Population statistics of fitting rows only, never validation or embargo."""
    u, y = _arrays(data)
    fit_segments = _segments(fit_segments, len(u))
    result = {}
    for name, values in (("u", u), ("y", y)):
        fitting = np.concatenate(
            [values[start:end] for start, end in fit_segments], axis=0
        )
        mean = fitting.mean(axis=0, dtype=np.float64)
        std = fitting.std(axis=0, ddof=0, dtype=np.float64)
        if (
            not np.isfinite(mean).all()
            or not np.isfinite(std).all()
            or np.any(std <= 0)
        ):
            raise ValueError("Fit segments must have finite positive variance")
        result[name + "_mean"] = mean
        result[name + "_std"] = std
    return result


def valid_origins(fit_segments, history, horizon, stride=1):
    """Global origins whose history and targets fit within one unbroken segment."""
    history = _integer(history, "history", 1)
    horizon = _integer(horizon, "horizon", 1)
    stride = _integer(stride, "stride", 1)
    segments = _segments(fit_segments)
    parts = [
        np.arange(start + history, end - horizon + 1, stride, dtype=np.int64)
        for start, end in segments
        if end - start >= history + horizon
    ]
    if not parts:
        raise ValueError("No fit segment contains a complete history and rollout")
    return np.concatenate(parts)


def batch_windows(u, y, origins, history, horizon, fit_segments):
    """Return raw history/targets; no observation after an origin enters history."""
    history = _integer(history, "history", 1)
    horizon = _integer(horizon, "horizon", 1)
    u, y = _arrays({"u": u, "y": y})
    segments = _segments(fit_segments, len(u))
    origins = np.asarray(origins)
    if origins.ndim != 1 or not len(origins) or origins.dtype.kind not in "iu":
        raise ValueError("Origins must be a nonempty integer vector")
    if np.any(origins < history) or np.any(origins > len(u) - horizon):
        raise ValueError("Window crosses the recording boundary")
    origins = origins.astype(np.int64)
    contained = np.zeros(len(origins), dtype=bool)
    for start, end in segments:
        contained |= (origins - history >= start) & (origins + horizon <= end)
    if not contained.all():
        raise ValueError("Window crosses a fit segment or enters validation/embargo")
    past = origins[:, None] + np.arange(-history, 0)
    future = origins[:, None] + np.arange(horizon)
    arrays = tuple(
        np.ascontiguousarray(array, dtype=np.float32)
        for array in (u[past], y[past], u[future], y[future])
    )
    if not all(np.isfinite(array).all() for array in arrays):
        raise ValueError("Window cannot be represented as finite float32 values")
    return arrays


def slice_recording(data, segment):
    """Copy one contiguous interval, retaining original timestamps and values."""
    u, _ = _arrays(data)
    ((start, end),) = _segments((segment,), len(u))
    time = np.asarray(data["time"])
    if time.shape != (len(u),) or not np.isfinite(time).all():
        raise ValueError("Expected one finite timestamp for each observation")
    return {
        name: np.asarray(data[name])[start:end].copy() for name in ("time", "u", "y")
    }
