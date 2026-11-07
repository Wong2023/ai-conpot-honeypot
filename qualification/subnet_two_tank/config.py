"""The experiment contract, frozen before the first optimization update."""

from dataclasses import asdict, dataclass

DEEPSI_COMMIT = "3851ebda19144c658e0efc9beed25d3c916ed8d5"
DEEPSI_BLOBS = {
    "__init__.py": "9d253158b4151031d4f10309fe2f69d865772b99",
    "models.py": "c900c69172f5c7636be59cd84b16f2401a51b6df",
    "networks.py": "474d2d170c882ebe1e220f8ace0933815cb2ff8c",
    "normalization.py": "68e67c7316a8e111945cd776b5a99812cc3eef90",
    "fitting.py": "bb27c5373dc3d21d64f5264518858d999d260caa",
}


@dataclass(frozen=True)
class Config:
    schema_version: int = 1
    dt: float = 0.1
    train_rows: int = 21000
    fit_rows: int = 16800
    test_rows: int = 3000
    history: int = 100
    nx: int = 4
    hidden_layers: int = 2
    hidden_nodes: int = 64
    activation: str = "Tanh"
    feedthrough: bool = False
    unroll: int = 200
    batch_size: int = 64
    learning_rate: float = 0.001
    seeds: tuple = (0, 1, 2)
    cpu_threads: int = 2
    max_updates: int = 10000
    max_seconds: int = 7200
    validation_interval: int = 200
    min_updates: int = 1000
    early_stop_patience: int = 5
    early_stop_relative_improvement: float = 0.001
    horizons: tuple = (300, 600)
    rolling_stride: int = 100
    maximum_full_nrmse: float = 0.30
    maximum_persistence_ratio: float = 0.80
    stability_steps: int = 6000
    stability_domain_margin: float = 0.25
    stability_switch_steps: int = 300
    selection_metric: str = "mean_full_validation_nrmse"
    dtype: str = "float32"
    units: str = "native dataset units; calibration unverified"
    pump_range: tuple = (0.0, 100.0)

    def to_dict(self):
        return asdict(self)

    @classmethod
    def from_dict(cls, values):
        values = dict(values)
        for key in ("seeds", "horizons", "pump_range"):
            values[key] = tuple(values[key])
        config = cls(**values)
        if config != cls():
            raise ValueError("Configuration differs from the approved frozen contract")
        return config
