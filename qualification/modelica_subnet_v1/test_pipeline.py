"""Exercise admission, selection, time/resource and independent-audit boundaries."""

import copy
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np
import pytest

from qualification.modelica_subnet_v1.audit import audit_saved_predictions
from qualification.modelica_subnet_v1.contract import Config
from qualification.modelica_subnet_v1.evaluation import evaluate
from qualification.modelica_subnet_v1.resources import (
    BudgetExceeded,
    Deadline,
    ExperimentLock,
    ResourceGuard,
    ResourceLimitError,
)
from qualification.modelica_subnet_v1.run import (
    QualificationFailure,
    checked_run_path,
    execute,
    select_checkpoint,
    transient_report,
)


def seed_reports():
    return [
        {
            "status": "complete",
            "seed": seed,
            "completed_updates": 4000,
            "candidates": [
                {
                    "seed": seed,
                    "update": 3000,
                    "passed": True,
                    "checkpoint": "fixture.pt",
                    "checkpoint_sha256": "fixture",
                    "worst_gate_ratio": 0.5 + seed / 100,
                    "mean_nrmse": 0.1,
                }
            ],
        }
        for seed in range(3)
    ]


def test_selection_requires_three_complete_distinct_seeds_and_two_passes():
    reports = seed_reports()
    assert select_checkpoint(reports)["seed"] == 0
    for changed in (reports[:2], [reports[0], reports[0], reports[1]]):
        with pytest.raises(QualificationFailure):
            select_checkpoint(changed)
    reports[1]["candidates"][0]["passed"] = False
    reports[2]["candidates"][0]["passed"] = False
    with pytest.raises(QualificationFailure):
        select_checkpoint(reports)


def test_selection_rejects_early_or_incomplete_checkpoints():
    reports = seed_reports()
    reports[0]["status"] = "incomplete"
    with pytest.raises(QualificationFailure):
        select_checkpoint(reports)
    reports = seed_reports()
    for report in reports:
        report["candidates"][0]["update"] = 2000
    with pytest.raises(QualificationFailure):
        select_checkpoint(reports)


def test_contract_rejects_silent_recipe_changes():
    raw = Config().to_dict()
    assert Config.from_dict(raw) == Config()
    assert Config.from_dict(Config(batch_size=8).to_dict()).batch_size == 8
    for field, value in (("dt", 1), ("history", 600), ("nx", 8), ("batch_size", 32)):
        altered = dict(raw, **{field: value})
        with pytest.raises(ValueError):
            Config.from_dict(altered)


def test_deadline_has_no_renewal_on_checks():
    now = [0.0]
    deadline = Deadline(10, clock=lambda: now[0])
    now[0] = 9
    assert deadline.remaining_seconds == 1
    now[0] = 10
    with pytest.raises(BudgetExceeded):
        deadline.check()


def snapshot(available=7, rss=0.1):
    return {
        "available_bytes": available * 2**30,
        "process_tree_rss_bytes": rss * 2**30,
        "disk_free_bytes": 10 * 2**30,
    }


def test_start_gate_refuses_generation_without_six_gib(tmp_path):
    guard = ResourceGuard(tmp_path, Config())
    with patch.object(guard, "snapshot", return_value=snapshot(5.9)):
        with pytest.raises(ResourceLimitError, match="requires 6"):
            guard.start("test")
    assert not guard.started


def test_low_memory_requires_fifteen_continuous_seconds(tmp_path):
    now = [0.0]
    guard = ResourceGuard(tmp_path, Config(), clock=lambda: now[0])
    with patch.object(guard, "snapshot", return_value=snapshot(1.9)):
        guard.check(force=True)
        now[0] = 14.9
        guard.check(force=True)
        now[0] = 15
        with pytest.raises(ResourceLimitError, match="15 seconds"):
            guard.check(force=True)


def test_rss_and_artifact_limits_are_enforced(tmp_path):
    guard = ResourceGuard(tmp_path, Config())
    with patch.object(guard, "snapshot", return_value=snapshot(rss=4.1)):
        with pytest.raises(ResourceLimitError, match="RSS"):
            guard.check(force=True)
    (tmp_path / "large-fixture").write_bytes(b"x" * 100)
    guard = ResourceGuard(tmp_path, replace(Config(), max_artifact_gib=50 / 2**30))
    with patch.object(guard, "snapshot", return_value=snapshot()):
        with pytest.raises(ResourceLimitError, match="artifacts"):
            guard.check(force=True)


def test_exclusive_lock_releases_on_exception(tmp_path):
    with ExperimentLock(tmp_path):
        with pytest.raises(ResourceLimitError, match="exclusive"):
            with ExperimentLock(tmp_path):
                pass
    with ExperimentLock(tmp_path):
        pass


def test_run_rejects_paths_outside_ignored_experiment_root(tmp_path):
    with pytest.raises(ValueError):
        checked_run_path(tmp_path)


def test_resource_preflight_cannot_dispatch_a_simulator(tmp_path):
    guard = ResourceGuard(tmp_path, Config())
    status = {}
    with patch(
        "qualification.modelica_subnet_v1.run.ResourceGuard", return_value=guard
    ), patch.object(guard, "snapshot", return_value=snapshot(1.5)), patch(
        "qualification.modelica_subnet_v1.generation.generate_partition"
    ) as generate:
        with pytest.raises(ResourceLimitError):
            execute(tmp_path, Config(), {"episodes": []}, status)
        generate.assert_not_called()
    assert status["stage"] == "resource_preflight"


def test_transient_quality_failure_does_not_stop_fixed_training_recipe(tmp_path):
    ep = SimpleNamespace(
        id="fixture",
        u=np.tile([360.0, 0.9], (700, 1)),
        y=np.tile([90.0, 67.0], (700, 1)),
        score_start=300,
    )
    ep.u[350:, 0] = 400
    with patch(
        "qualification.modelica_subnet_v1.evaluation.rollout_predictions",
        side_effect=ValueError("bad prediction"),
    ):
        report = transient_report(
            None,
            [ep],
            Config(),
            {"y_std": [1, 1]},
            tmp_path / "transient.json",
            None,
            None,
        )
    assert not report["windows"][0]["finite_domain"]
    with patch(
        "qualification.modelica_subnet_v1.evaluation.rollout_predictions",
        side_effect=ResourceLimitError("resource gate"),
    ):
        with pytest.raises(ResourceLimitError):
            transient_report(
                None,
                [ep],
                Config(),
                {"y_std": [1, 1]},
                tmp_path / "other.json",
                None,
                None,
            )


class ConstantFixture:
    """Causal fixed numerical fixture; not a trained or Modelica model."""

    def predict(self, ep, start, steps, deadline=None, guard=None):
        return np.tile(ep.y[start - 1], (steps, 1))


def audit_fixture(tmp_path):
    from qualification.modelica_subnet_v1.schedules import BRANCHES, PAIRS

    episodes = []
    for group in range(3):
        for branch, pair in BRANCHES.items():
            u = np.tile([360.0, 0.9], (1501, 1))
            u[300:1200] = pair
            episodes.append(
                SimpleNamespace(
                    id=f"fixture_p{group}_{branch}",
                    partition="final",
                    group=f"paired_{group}",
                    family="paired_hold" if branch == "unchanged" else branch,
                    time=np.arange(1501) * 2.0,
                    u=u,
                    y=np.tile([90.0, 67.0], (1501, 1)),
                    score_start=300,
                    metadata={"kind": "paired", "branch": branch, "return_index": 1200},
                )
            )
    for i, pair in enumerate(PAIRS):
        u = np.tile([360.0, 0.9], (1501, 1))
        u[300:] = pair
        episodes.append(
            SimpleNamespace(
                id=f"fixture_hold_{i}",
                partition="final",
                group=f"hold_{i}",
                family="hold",
                time=np.arange(1501) * 2.0,
                u=u,
                y=np.tile([90.0, 67.0], (1501, 1)),
                score_start=300,
                metadata={"kind": "hold"},
            )
        )
    norm = {
        "u_mean": [360.0, 0.9],
        "u_std": [40.0, 0.1],
        "y_mean": [90.0, 67.0],
        "y_std": [10.0, 1.0],
        "fitting_episode_ids": ["unrelated_fit"],
        "fitting_groups": ["unrelated_fit"],
    }
    report = evaluate(
        ConstantFixture(), episodes, norm, ConstantFixture(), Config(), tmp_path
    )
    assert report["passed"], report["failed_gates"]
    return episodes, norm, report


def test_saved_array_audit_reproduces_metrics_without_model_calls(tmp_path):
    episodes, norm, report = audit_fixture(tmp_path)
    audited = audit_saved_predictions(tmp_path, episodes, norm, report)
    assert audited["passed"], audited["issues"]
    damaged = copy.deepcopy(report)
    damaged["episodes"][episodes[0].id]["rmse"][0] = 1
    assert not audit_saved_predictions(tmp_path, episodes, norm, damaged)[
        "integrity_passed"
    ]


def test_saved_array_audit_detects_missing_pair_metrics_and_hash_tampering(tmp_path):
    episodes, norm, report = audit_fixture(tmp_path)
    damaged = copy.deepcopy(report)
    next(iter(damaged["paired"].values()))["outputs"].pop()
    assert not audit_saved_predictions(tmp_path, episodes, norm, damaged)["passed"]
    with (tmp_path / "predictions.npz").open("ab") as stream:
        stream.write(b"changed")
    assert not audit_saved_predictions(tmp_path, episodes, norm, report)[
        "integrity_passed"
    ]
