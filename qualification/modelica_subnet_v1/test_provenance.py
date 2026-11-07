"""A final test cannot silently change its baseline, scales or learning data."""

from unittest.mock import patch

import pytest

from qualification.modelica_subnet_v1.contract import (
    Config,
    canonical_hash,
    sha256,
    write_json,
)
from qualification.modelica_subnet_v1.provenance import (
    verify_environment,
    verify_frozen_inputs,
)


def test_environment_checks_actual_cpu_build_and_cuda_absence():
    observed = verify_environment()
    assert observed["packages"]["torch"] == "2.11.0"
    assert observed["torch_runtime_version"] == "2.11.0+cpu"
    assert observed["torch_cuda_version"] is None
    with patch("torch.version.cuda", "12.0"):
        with pytest.raises(ValueError, match="verified PyTorch"):
            verify_environment()


@pytest.mark.parametrize(
    "changed",
    [
        "baselines/linear_baseline.json",
        "normalization.json",
        "episodes/fit_fixture/episode.npz",
    ],
)
def test_final_freeze_binds_comparison_inputs(tmp_path, changed):
    files = {
        "source_manifest.json": {},
        "selection.json": {"seed": 0},
        "corpus_manifest.json": {"schedule_sha256": "fixture"},
        "baselines/linear_baseline.json": {"order": 1},
        "config.json": Config().to_dict(),
        "normalization.json": {"y_std": [1, 1]},
        "episodes/fit_fixture/episode.json": {"partition": "fit"},
    }
    for name, value in files.items():
        write_json(tmp_path / name, value)
    (tmp_path / "episodes/fit_fixture/episode.npz").write_bytes(b"array fixture")
    checkpoint = tmp_path / "selected.pt"
    checkpoint.write_bytes(b"weight fixture")
    write_json(
        tmp_path / "learning_data_manifest.json",
        {
            "fit_fixture": {
                "array_sha256": sha256(tmp_path / "episodes/fit_fixture/episode.npz"),
                "manifest_sha256": sha256(
                    tmp_path / "episodes/fit_fixture/episode.json"
                ),
            }
        },
    )
    fields = {
        "source_manifest.json": "source_manifest_sha256",
        "selection.json": "selection_sha256",
        "corpus_manifest.json": "corpus_manifest_sha256",
        "learning_data_manifest.json": "learning_data_manifest_sha256",
        "baselines/linear_baseline.json": "linear_baseline_sha256",
    }
    frozen = {field: sha256(tmp_path / filename) for filename, field in fields.items()}
    frozen.update(
        checkpoint_path=str(checkpoint),
        checkpoint_sha256=sha256(checkpoint),
        contract_sha256=canonical_hash(Config().to_dict()),
        normalization_sha256=canonical_hash(files["normalization.json"]),
    )
    write_json(tmp_path / "freeze.json", frozen)
    with patch(
        "qualification.modelica_subnet_v1.provenance.freeze_sources"
    ) as source_check:
        assert verify_frozen_inputs(tmp_path) == frozen
        source_check.assert_called_once_with(tmp_path)
        if changed == "normalization.json":
            write_json(tmp_path / changed, {"y_std": [2, 1]})
        else:
            (tmp_path / changed).write_bytes(b"changed")
        with pytest.raises(ValueError, match="changed"):
            verify_frozen_inputs(tmp_path)
