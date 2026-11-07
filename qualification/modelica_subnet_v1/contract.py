"""The user-approved, fixed first experiment and reproducibility identities."""

from dataclasses import asdict, dataclass
import hashlib
import json
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]
PILOT_ROOT = PROJECT_ROOT / "qualification/modelica_boiler_20261030"
RUN_ROOT = PROJECT_ROOT / "data/modelica-subnet-v1"
DEEPSI_COMMIT = "3851ebda19144c658e0efc9beed25d3c916ed8d5"
DEEPSI_BLOBS = {
    "__init__.py": "9d253158b4151031d4f10309fe2f69d865772b99",
    "models.py": "c900c69172f5c7636be59cd84b16f2401a51b6df",
    "networks.py": "474d2d170c882ebe1e220f8ace0933815cb2ff8c",
    "normalization.py": "68e67c7316a8e111945cd776b5a99812cc3eef90",
    "fitting.py": "bb27c5373dc3d21d64f5264518858d999d260caa",
}
MSL_COMMIT = "6626538a236a34a390655b55d5e8c906bfe31772"
MSL_BOILER_SHA256 = "9946b49905fe4f2ff8ebbe1dc423a4906dc21afbba7e377cdf7d65d726f573c3"
MSL_ARCHIVE_SHA256 = "998dfd6f891d934541e058c95a42ff9877a120a7a39c18646ffa2ff90f152bac"
OM_VERSION = "1.27.1"


@dataclass(frozen=True)
class Config:
    schema_version: int = 1
    dt: float = 2.0
    history: int = 300
    nx: int = 4
    nu: int = 2
    ny: int = 2
    hidden_layers: int = 2
    hidden_nodes: int = 64
    batch_size: int = 16
    learning_rate: float = 0.001
    gradient_clip: float = 10.0
    encoder_correction_scale: float = 0.05
    cpu_threads: int = 2
    seeds: tuple = (0, 1, 2)
    development_seconds: int = 7200
    seed_seconds: int = 7200
    max_updates: int = 4000
    validation_interval: int = 250
    horizons: tuple = (30, 90, 300)
    baseline_orders: tuple = (1, 10, 60, 300)
    ridge_penalties: tuple = (1e-6, 1e-3, 1.0, 100.0)
    maximum_full_nrmse: float = 0.30
    max_rmse: tuple = (2.0, 0.5)
    persistence_ratio: float = 0.80
    persistence_floor: tuple = (0.05, 0.01)
    min_available_gib: float = 6.0
    max_rss_gib: float = 4.0
    low_available_gib: float = 2.0
    low_memory_seconds: float = 15.0
    max_artifact_gib: float = 2.0
    timing_warmups: int = 100
    timing_steps: int = 10000
    timing_p99_ms: float = 50.0
    timing_max_ms: float = 200.0
    input_names: tuple = ("fuel_MW", "valve_fraction")
    output_names: tuple = ("pressure_bar", "water_volume_m3")
    fuel_levels: tuple = (320.0, 360.0, 400.0)
    valve_levels: tuple = (0.8, 0.9, 1.0)
    normalized_step_atol: float = 1e-5
    normalized_step_rtol: float = 1e-5
    normalized_trajectory_atol: float = 1e-3

    @property
    def max_full_nrmse(self):
        return self.maximum_full_nrmse

    def to_dict(self):
        return asdict(self)

    @classmethod
    def from_dict(cls, values):
        values = dict(values)
        for key, default in asdict(cls()).items():
            if isinstance(default, tuple) and key in values:
                values[key] = tuple(values[key])
        result = cls(**values)
        # The memory-selected batch is the only automatic recipe adjustment.
        if result.batch_size not in (4, 8, 16):
            raise ValueError("unsupported batch size")
        expected = asdict(cls(batch_size=result.batch_size))
        if asdict(result) != expected:
            raise ValueError("configuration differs from the approved fixed experiment")
        return result


def canonical_hash(value):
    payload = json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def sha256(path):
    digest = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def write_json(path, value):
    """Atomically replace only an explicitly selected qualification artifact."""
    import os

    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(
        json.dumps(value, indent=2, allow_nan=False) + "\n", encoding="utf-8"
    )
    os.replace(temporary, path)
