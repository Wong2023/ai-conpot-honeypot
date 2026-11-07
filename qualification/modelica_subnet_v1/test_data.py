"""Numerical fixtures for episode provenance, boundaries and sampling policy."""

import json
from pathlib import Path

import numpy as np
import pytest

from .data import Episode, fit_normalization, load_episode, save_episode, valid_origins
from .generation import (
    _assert_frozen_selection,
    _environment,
    _run_native,
    cadence_check,
    load_auditor,
    prepare_manifest,
    reference_domain,
)
from .schedules import PAIRS, build_specs, canonical_hash, validate_specs


def fixture_episode(partition="fit", name="fixture", offset=0.0):
    t = np.arange(902, dtype=np.float64) * 2
    u = np.array([PAIRS[index % 9] for index in range(len(t))])
    y = np.column_stack(
        (90 + offset + np.arange(len(t)) * 0.001, 67 + np.sin(t / 100) * 0.1)
    )
    return Episode(name, partition, "mixed", name, t, u, y, 300)


def test_frozen_schedules_cover_partitioned_independent_episodes():
    specs = build_specs()
    assert len(specs) == 112
    assert specs == build_specs()
    assert len({spec["id"] for spec in specs}) == 112
    assert [
        sum(spec["partition"] == partition for spec in specs)
        for partition in ("fit", "dev", "final")
    ] == [48, 32, 32]
    for spec in specs:
        if spec["kind"] == "mixed":
            scored = [row for row in spec["schedule"] if row[0] >= spec["score_start"]]
            assert {tuple(row[1:]) for row in scored[:9]} == set(PAIRS)
            assert [scored[index + 1][0] - scored[index][0] for index in range(8)] == [
                300
            ] * 8
            assert spec["stop"] == 18000


def test_related_paired_branches_share_preconditioning():
    groups = {}
    for spec in build_specs():
        if spec["kind"] == "paired":
            groups.setdefault(spec["group"], []).append(spec)
    assert len(groups) == 9
    for specs in groups.values():
        assert {spec["branch"] for spec in specs} == {
            "unchanged",
            "fuel_up",
            "fuel_down",
            "valve_up",
            "valve_down",
        }
        histories = [
            [row for row in spec["schedule"] if row[0] < 10800] for spec in specs
        ]
        assert all(history == histories[0] for history in histories)
        assert histories[0][-1] == [10500, 360.0, 0.9]


def test_prepare_manifest_is_idempotent_and_rejects_drift(tmp_path, monkeypatch):
    from . import generation

    monkeypatch.setattr(
        generation,
        "verify_sources",
        lambda root: {"scope": "identity fixture; no native execution"},
    )
    first = prepare_manifest(tmp_path)
    second = prepare_manifest(tmp_path)
    assert first == second
    assert len(first["episodes"]) == 112
    assert not (tmp_path / "episodes").exists()
    path = tmp_path / "corpus_manifest.json"
    changed = json.loads(path.read_text())
    changed["episodes"][0]["stop"] += 2
    path.write_text(json.dumps(changed))
    with pytest.raises(ValueError, match="differs"):
        prepare_manifest(tmp_path)


def test_cross_partition_groups_and_unsafe_paths_are_rejected():
    specs = build_specs()
    specs[48]["group"] = specs[0]["group"]
    with pytest.raises(ValueError, match="crosses"):
        validate_specs(specs)
    specs = build_specs()
    specs[0]["id"] = "../outside"
    with pytest.raises(ValueError, match="identifier"):
        validate_specs(specs)


def test_array_roundtrip_hash_and_no_overwrite(tmp_path):
    episode = fixture_episode()
    save_episode(episode, tmp_path)
    restored = load_episode(tmp_path)
    np.testing.assert_array_equal(restored.u, episode.u)
    np.testing.assert_array_equal(restored.y, episode.y)
    assert restored.score_start == 300
    with pytest.raises(FileExistsError):
        save_episode(episode, tmp_path)
    with (tmp_path / "episode.npz").open("ab") as stream:
        stream.write(b"tampered")
    with pytest.raises(ValueError, match="hash"):
        load_episode(tmp_path)


def test_signal_order_and_raw_hash_are_checked(tmp_path):
    save_episode(fixture_episode(), tmp_path)
    path = tmp_path / "episode.json"
    manifest = json.loads(path.read_text())
    manifest["outputs"].reverse()
    path.write_text(json.dumps(manifest))
    with pytest.raises(ValueError, match="signal ordering"):
        load_episode(tmp_path)


def test_fitting_only_normalization_and_window_boundaries():
    a, b = fixture_episode(name="a"), fixture_episode(name="b", offset=3)
    normalization = fit_normalization([a, b])
    np.testing.assert_allclose(
        normalization["y_mean"], np.concatenate((a.y, b.y)).mean(axis=0)
    )
    np.testing.assert_allclose(
        normalization["u_std"], np.concatenate((a.u, b.u)).std(axis=0)
    )
    assert normalization["fitting_episode_ids"] == ["a", "b"]
    with pytest.raises(ValueError, match="fitting episodes only"):
        fit_normalization([a, fixture_episode("dev")])
    with pytest.raises(ValueError, match="Duplicate"):
        fit_normalization([a, a])
    origins = valid_origins(a, history=300, steps=450)
    assert origins[0] == 300
    assert origins[-1] == len(a.time) - 450
    assert np.all(origins - 300 >= 0)
    assert np.all(origins + 450 <= len(a.time))


@pytest.mark.parametrize("mutation", ["gap", "nan", "control", "domain"])
def test_invalid_episode_data_is_not_repaired(mutation):
    episode = fixture_episode()
    if mutation == "gap":
        episode.time[20] += 1
    elif mutation == "nan":
        episode.y[10, 0] = np.nan
    elif mutation == "control":
        episode.u[10, 0] = 350
    else:
        episode.y[10, 1] = 100
    with pytest.raises(ValueError):
        episode.validate()


def test_two_second_diagnostic_preserves_original_rows():
    t = np.arange(101, dtype=np.float64)
    y = np.column_stack((90 + 0.01 * t, 67 + 0.0001 * t))
    before = y.copy()
    check = cadence_check(t, y)
    assert check["passed"]
    np.testing.assert_array_equal(y, before)
    spike = y.copy()
    spike[51, 0] += 0.1
    failed = cadence_check(t, spike)
    assert not failed["passed"]
    assert failed["max_reconstruction_error"][0] > 0.02


def test_command_change_off_model_grid_is_rejected():
    t = np.arange(101, dtype=np.float64)
    y = np.column_stack((90 + 0.01 * t, 67 + 0.0001 * t))
    u = np.tile([360.0, 0.9], (len(t), 1))
    u[51:] = [400.0, 0.9]
    with pytest.raises(ValueError, match="aligned"):
        cadence_check(t, y, u)


def test_one_microsecond_event_alignment_keeps_post_event_value():
    import pandas as pd

    audit = load_auditor()
    raw = pd.DataFrame({"time": [0, 1, 1.0000002, 2], "p_S": [90, 90, 91, 91]})
    grid, information = audit.post_event_grid(raw, 0, 2, 1e-6)
    assert grid.loc[1, "p_S"] == 91
    assert information["duplicate_integer_rows_resolved_last"] == 1
    assert raw.time.iloc[2] == 1.0000002


def test_source_domain_comes_from_pinned_library():
    bounds = reference_domain()
    assert bounds["pressure_bar_min"] > 0
    assert 200 < bounds["pressure_bar_max"] < 221
    assert bounds["volume_m3_max"] == 100


def test_final_sensor_generation_requires_an_intact_freeze(tmp_path):
    with pytest.raises(ValueError, match="requires"):
        _assert_frozen_selection(tmp_path, None)
    checkpoint, evaluator = tmp_path / "selected.pt", tmp_path / "evaluator.py"
    checkpoint.write_bytes(b"weights-fixture")
    evaluator.write_text("# frozen fixture")
    from .data import sha256

    config = {"dt": 2}
    corpus = {"schedule_sha256": "schedule-fixture"}
    (tmp_path / "config.json").write_text(json.dumps(config))
    (tmp_path / "corpus_manifest.json").write_text(json.dumps(corpus))
    freeze = {
        "checkpoint_path": str(checkpoint),
        "checkpoint_sha256": sha256(checkpoint),
        "evaluator_path": str(evaluator),
        "evaluator_sha256": sha256(evaluator),
        "contract_sha256": canonical_hash(config),
        "corpus_schedule_sha256": corpus["schedule_sha256"],
    }
    path = tmp_path / "freeze.json"
    path.write_text(json.dumps(freeze))
    assert _assert_frozen_selection(tmp_path, path) == freeze
    checkpoint.write_bytes(b"changed")
    with pytest.raises(ValueError, match="checkpoint"):
        _assert_frozen_selection(tmp_path, path)


def test_resource_start_failure_does_not_launch_or_write_a_simulation(tmp_path):
    class Guard:
        def start(self, stage):
            raise RuntimeError("insufficient RAM fixture")

        def supervise(self, *args, **kwargs):
            pytest.fail("A blocked simulation must not launch")

    directory = tmp_path / "not_started"
    with pytest.raises(RuntimeError, match="RAM"):
        _run_native(
            build_specs()[0], directory, Guard(), Path("unused"), tmp_path, False
        )
    assert not directory.exists()


def test_native_environment_writes_only_task_local_user_data(tmp_path):
    pilot = tmp_path / "read_only_pilot"
    env = _environment(pilot, tmp_path / "new_run")
    assert not pilot.exists()
    assert Path(env["APPDATA"]).is_relative_to(tmp_path / "new_run")
