"""Prove v3 changes model bindings while preserving v2 qualification gates.

These checks use source comparisons, default settings and synthetic failure
paths only. They never open a recording, trained checkpoint, or model service.
"""

from dataclasses import asdict
from pathlib import Path
from unittest import mock

import pytest


ROOT = Path(__file__).resolve().parent
# This exhaustive allowlist is intentionally independent of the helper code.
# A changed threshold, evidence guard or evaluation path fails exact equality.
TRANSFORMATIONS = {
    "select_subnet_two_tank_v3.py": (
        ("from qualification.subnet_two_tank_v2.run import quality, sources",
         "from qualification.subnet_two_tank_v3.run import quality, sources"),
    ),
    "finalize_subnet_two_tank_v3.py": (
        ("python -m qualification.finalize_subnet_two_tank_v2",
         "python -m qualification.finalize_subnet_two_tank_v3"),
        ("outside the frozen v2\npackage", "outside the frozen v3\npackage"),
        ("from qualification.subnet_two_tank_v2.model import create_model, model_recipe",
         "from qualification.subnet_two_tank_v3.model import create_model, model_recipe"),
        ("from qualification.subnet_two_tank_v2.run import Settings, rollout, sources, trace",
         "from qualification.subnet_two_tank_v3.run import Settings, rollout, sources, trace"),
        ("from qualification.select_subnet_two_tank_v2 import verify_training_log",
         "from qualification.select_subnet_two_tank_v3 import verify_training_log"),
        ("with_name('select_subnet_two_tank_v2.py')", "with_name('select_subnet_two_tank_v3.py')"),
        ("not_the_v2_training_normalizer", "not_the_v3_training_normalizer"),
    ),
    "export_subnet_two_tank_v3.py": (
        ("fully qualified v2 candidate", "fully qualified v3 candidate"),
        ("from qualification import finalize_subnet_two_tank_v2 as finalizer",
         "from qualification import finalize_subnet_two_tank_v3 as finalizer"),
        ("from qualification.subnet_two_tank_v2.run import trace",
         "from qualification.subnet_two_tank_v3.run import trace"),
    ),
}


@pytest.mark.parametrize("name", TRANSFORMATIONS)
def test_only_allowlisted_family_bindings_and_provenance_labels_change(name):
    previous = (ROOT / name.replace("_v3.py", "_v2.py")).read_text(encoding="utf-8")
    expected = previous
    for old, new in TRANSFORMATIONS[name]:
        assert old in expected, "Allowlist no longer matches the reference helper"
        expected = expected.replace(old, new)
    assert (ROOT / name).read_text(encoding="utf-8") == expected


def test_model_and_evaluator_bindings_are_explicit_and_version_consistent():
    from qualification import select_subnet_two_tank_v3 as selector
    from qualification import finalize_subnet_two_tank_v3 as finalizer
    from qualification import export_subnet_two_tank_v3 as exporter
    from qualification.subnet_two_tank_v2 import audit, data
    from qualification.subnet_two_tank_v3 import model, run

    assert selector.sources is finalizer.sources is run.sources
    assert selector.quality is run.quality
    assert finalizer.Settings is run.Settings
    assert finalizer.create_model is model.create_model
    assert finalizer.model_recipe is model.model_recipe
    assert finalizer.rollout is run.rollout
    assert finalizer.trace is exporter.trace is run.trace
    assert finalizer.verify_training_log is selector.verify_training_log
    assert finalizer.audit_saved_predictions is selector.audit_saved_predictions is audit.audit_saved_predictions
    assert exporter.audit_saved_predictions is audit.audit_saved_predictions
    assert finalizer.audit_saved_stability is exporter.audit_saved_stability is audit.audit_saved_stability
    assert finalizer.read_training is data.read_training
    assert finalizer.development_folds is data.development_folds
    assert exporter.finalizer is finalizer


def test_default_contract_retains_history_cadence_four_states_and_all_six_gates():
    from qualification import finalize_subnet_two_tank_v3 as finalizer
    from qualification.subnet_two_tank_v2.run import Settings as PreviousSettings
    from qualification.subnet_two_tank_v2 import audit

    config = finalizer.Settings()
    assert (config.history, config.dt, config.nx) == (100, .1, 4)
    assert config.initial_velocity_damping == .1
    previous = PreviousSettings()
    for field in ("history", "dt", "nx", "horizons", "rolling_stride",
                  "maximum_full_nrmse", "maximum_persistence_ratio", "stability_steps",
                  "stability_domain_margin", "stability_switch_steps", "cpu_threads"):
        assert getattr(config, field) == getattr(previous, field)
    assert tuple(config.horizons) == (300, 600)
    assert config.maximum_full_nrmse == audit.MAX_NRMSE == .30
    assert config.maximum_persistence_ratio == audit.MAX_PERSISTENCE_RATIO == .80
    assert config.stability_steps == audit.STABILITY_STEPS == 6000
    assert config.stability_switch_steps == audit.STABILITY_SWITCH_STEPS == 300
    assert config.stability_domain_margin == audit.STABILITY_MARGIN == .25
    assert len(audit.CASE_NAMES) == 6
    restored = finalizer._settings(finalizer.canonical(asdict(config)))
    assert finalizer.canonical(asdict(restored)) == finalizer.canonical(asdict(config))


@pytest.mark.parametrize("field,value", [
    ("history", 99), ("dt", .2), ("horizons", [300, 599]),
    ("rolling_stride", 101), ("maximum_full_nrmse", .31),
    ("maximum_persistence_ratio", .81), ("stability_steps", 5999),
    ("stability_domain_margin", .26), ("stability_switch_steps", 301),
])
def test_finalizer_rejects_relaxed_or_changed_qualification_contract(field, value):
    from qualification import finalize_subnet_two_tank_v3 as finalizer

    settings = finalizer.canonical(asdict(finalizer.Settings()))
    with pytest.raises(ValueError):
        finalizer._settings({**settings, field: value})


def test_preflight_failure_cannot_open_test_or_load_model(tmp_path, capsys):
    from qualification import finalize_subnet_two_tank_v3 as finalizer

    with mock.patch.object(finalizer, "preflight", side_effect=ValueError("synthetic failed gate")):
        with mock.patch.object(finalizer, "read_recording") as reader:
            with mock.patch.object(finalizer, "load_final_model") as loader:
                result = finalizer.finalize("unused", "unused", tmp_path / "new-output", "must-not-open.xlsx")
    reader.assert_not_called()
    loader.assert_not_called()
    assert result["passed"] is False
    assert result["official_test_opened"] is False
    assert result["preflight_passed"] is False
    assert result["runtime_modified"] is False
    assert result["onnx_exported"] is False
    assert result["status"] == "failed"


def test_export_parity_speed_and_reference_scale_contracts_are_unchanged():
    from qualification import export_subnet_two_tank_v3 as exporter
    from qualification import export_subnet_two_tank_v2 as previous

    assert exporter.thresholds() == previous.thresholds()
    assert (exporter.LOCAL_ATOL, exporter.LOCAL_RTOL) == (1e-5, 1e-5)
    assert (exporter.TRAJECTORY_ATOL, exporter.TRAJECTORY_RTOL) == (1e-3, 1e-4)
    assert (exporter.BENCHMARK_CALLS, exporter.BENCHMARK_WARMUP, exporter.BENCHMARK_P99_MS) == (10000, 100, 50.)
    assert exporter.finalizer.ORIGINAL_REFERENCE_ROWS == previous.finalizer.ORIGINAL_REFERENCE_ROWS == 16800
    assert exporter.finalizer.TESTING_SHA256 == previous.finalizer.TESTING_SHA256
    assert exporter.finalizer.TESTING_ROWS == previous.finalizer.TESTING_ROWS == 3000
