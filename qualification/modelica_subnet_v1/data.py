"""Strict two-control/two-output episodes and fitting-only normalization."""

from __future__ import annotations

from dataclasses import dataclass, field
import hashlib
import json
from pathlib import Path

import numpy as np

from .schedules import PAIRS


def sha256(path):
    digest = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


@dataclass
class Episode:
    id: str
    partition: str
    family: str
    group: str
    time: np.ndarray
    u: np.ndarray
    y: np.ndarray
    score_start: int
    metadata: dict = field(default_factory=dict)

    def validate(self):
        self.time = np.asarray(self.time, dtype=np.float64)
        self.u = np.asarray(self.u, dtype=np.float64)
        self.y = np.asarray(self.y, dtype=np.float64)
        size = len(self.time)
        if (
            self.time.ndim != 1
            or size < 2
            or self.u.shape != (size, 2)
            or self.y.shape != (size, 2)
        ):
            raise ValueError("Expected time[N], controls[N,2] and readings[N,2]")
        if any(not np.isfinite(array).all() for array in (self.time, self.u, self.y)):
            raise ValueError("Episode contains nonfinite values")
        if not np.allclose(np.diff(self.time), 2.0, rtol=0, atol=1e-9):
            raise ValueError("Episode is not a contiguous two-second grid")
        if (
            isinstance(self.score_start, bool)
            or not isinstance(self.score_start, (int, np.integer))
            or not 0 <= self.score_start < size
        ):
            raise ValueError("Invalid scored boundary")
        pairs = np.asarray(PAIRS)
        qualified = (
            np.isclose(self.u[:, None, :], pairs[None, :, :], rtol=0, atol=1e-7)
            .all(axis=2)
            .any(axis=1)
        )
        if not qualified.all():
            raise ValueError("Episode contains unsupported controls")
        if (
            np.any(self.y[:, 0] <= 0)
            or np.any(self.y[:, 1] <= 0)
            or np.any(self.y[:, 1] >= 100)
        ):
            raise ValueError(
                "Episode readings violate the source pressure/volume domain"
            )
        domain = self.metadata.get("source_domain", {})
        if domain and (
            np.any(self.y[:, 0] <= domain["pressure_bar_min"])
            or np.any(self.y[:, 0] >= domain["pressure_bar_max"])
        ):
            raise ValueError("Episode pressure violates pinned source limits")
        if (
            self.partition not in ("fit", "dev", "final")
            or not self.id
            or not self.group
        ):
            raise ValueError("Missing episode identity or partition")
        return self

    @property
    def scored_slice(self):
        return slice(self.score_start, len(self.time))


def save_episode(episode, directory):
    episode.validate()
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    target = directory / "episode.npz"
    sidecar = directory / "episode.json"
    if target.exists() or sidecar.exists():
        raise FileExistsError("Refusing to overwrite an exported episode")
    np.savez_compressed(target, time=episode.time, u=episode.u, y=episode.y)
    manifest = {
        "schema_version": 1,
        "id": episode.id,
        "partition": episode.partition,
        "family": episode.family,
        "group": episode.group,
        "score_start": int(episode.score_start),
        "metadata": episode.metadata,
        "sha256": sha256(target),
        "inputs": ["fuel_MW", "valve_fraction"],
        "outputs": ["pressure_bar", "water_volume_m3"],
        "dt": 2.0,
    }
    sidecar.write_text(
        json.dumps(manifest, indent=2, allow_nan=False) + "\n", encoding="utf-8"
    )
    return directory


def load_episode(directory):
    directory = Path(directory)
    manifest = json.loads((directory / "episode.json").read_text(encoding="utf-8"))
    if manifest.get("schema_version") != 1 or manifest.get("dt") != 2.0:
        raise ValueError("Incompatible episode schema/cadence")
    if manifest.get("inputs") != ["fuel_MW", "valve_fraction"] or manifest.get(
        "outputs"
    ) != ["pressure_bar", "water_volume_m3"]:
        raise ValueError("Incompatible signal ordering")
    path = directory / "episode.npz"
    if sha256(path) != manifest["sha256"]:
        raise ValueError("Episode array hash mismatch")
    for kind in ("nominal", "refined"):
        expected = manifest.get("metadata", {}).get(kind + "_csv_sha256")
        if expected is not None and sha256(directory / kind / "result.csv") != expected:
            raise ValueError("Retained raw reference hash mismatch")
    with np.load(path, allow_pickle=False) as arrays:
        if set(arrays.files) != {"time", "u", "y"}:
            raise ValueError("Unknown episode arrays")
        episode = Episode(
            manifest["id"],
            manifest["partition"],
            manifest["family"],
            manifest["group"],
            arrays["time"],
            arrays["u"],
            arrays["y"],
            manifest["score_start"],
            manifest.get("metadata", {}),
        )
    return episode.validate()


def load_partition(run_dir, partition):
    if partition not in ("fit", "dev", "final"):
        raise ValueError("Unknown partition")
    manifest = json.loads(
        (Path(run_dir) / "corpus_manifest.json").read_text(encoding="utf-8")
    )
    episodes = []
    for spec in manifest["episodes"]:
        directory = Path(run_dir) / "episodes" / spec["id"]
        if spec["partition"] == partition and (directory / "episode.json").exists():
            episode = load_episode(directory)
            if (
                episode.partition != partition
                or episode.id != spec["id"]
                or episode.group != spec["group"]
            ):
                raise ValueError(
                    "Episode identity differs from frozen schedule manifest"
                )
            episodes.append(episode)
    return episodes


def fit_normalization(episodes):
    if not episodes or any(episode.partition != "fit" for episode in episodes):
        raise ValueError("Normalization requires fitting episodes only")
    seen, groups = set(), set()
    counts, sums, squares = {"u": 0, "y": 0}, {}, {}
    for episode in episodes:
        episode.validate()
        if episode.id in seen:
            raise ValueError("Duplicate episode in fitting normalization")
        seen.add(episode.id)
        groups.add(episode.group)
        for key in ("u", "y"):
            values = getattr(episode, key)
            counts[key] += len(values)
            sums[key] = sums.get(key, np.zeros(2)) + values.sum(axis=0)
            squares[key] = squares.get(key, np.zeros(2)) + (values * values).sum(axis=0)
    result = {}
    for key in ("u", "y"):
        mean = sums[key] / counts[key]
        variance = squares[key] / counts[key] - mean * mean
        if np.any(variance <= 0) or not np.isfinite(variance).all():
            raise ValueError("Fitting normalization has zero/invalid variance")
        result[key + "_mean"] = mean.tolist()
        result[key + "_std"] = np.sqrt(variance).tolist()
    result["fitting_episode_ids"] = sorted(seen)
    result["fitting_groups"] = sorted(groups)
    result["sampling_time"] = 2.0
    return result


def valid_origins(episode, history, steps):
    episode.validate()
    if (
        isinstance(history, bool)
        or isinstance(steps, bool)
        or not isinstance(history, int)
        or not isinstance(steps, int)
        or min(history, steps) < 1
    ):
        raise ValueError("History and rollout must be positive integer lengths")
    return np.arange(history, len(episode.time) - steps + 1, dtype=np.int64)
