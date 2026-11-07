"""Saved-array plots must not call models or hide failed trajectory prefixes."""

import json

import numpy as np
import pytest

from .data import Episode, sha256
from .plots import render_evaluation, render_training


def _episode(name="mixed_fixture", family="mixed", group=None, branch=None):
    time = np.arange(1001) * 2.0
    u = np.tile([360.0, 0.9], (len(time), 1))
    u[400:700, 0] = 400
    y = np.column_stack((90 + np.sin(time / 200), 67 + 0.1 * np.sin(time / 120)))
    metadata = {"kind": "mixed" if branch is None else "paired"}
    if branch:
        metadata["branch"] = branch
    return Episode(name, "dev", family, group or name, time, u, y, 300, metadata)


def test_saved_complete_and_failed_trajectories_create_honest_plots(tmp_path):
    pytest.importorskip("matplotlib")
    best, worst = _episode("best"), _episode("worst")
    failed = _episode("failed")
    base = _episode("base", "paired_hold", "paired_group", "unchanged")
    changed = _episode("changed", "fuel_up", "paired_group", "fuel_up")
    changed.y[300:, 0] += np.sin(np.arange(701) / 100) * 2
    episodes = [best, worst, failed, base, changed]
    arrays = {
        episode.id + "__full": episode.y[300:].copy()
        for episode in (best, worst, base, changed)
    }
    arrays["worst__full"][:, 0] += 1
    arrays["failed__failed_prefix"] = failed.y[300:350].copy()
    np.savez_compressed(tmp_path / "predictions.npz", **arrays)
    report = {
        "prediction_artifact": {"sha256": sha256(tmp_path / "predictions.npz")},
        "episodes": {},
    }
    result = render_evaluation(episodes, {"y_std": [10, 1]}, report, tmp_path)
    assert result["status"] == "created"
    assert {
        "best.png",
        "worst.png",
        "event.png",
        "paired_effects.png",
        "failed_prefix.png",
    } == set(result["files"])
    assert result["ranked_episodes"][-1]["id"] == "worst"
    assert result["failed_prefix_episodes"] == ["failed"]
    for filename in result["files"]:
        assert (tmp_path / "plots" / filename).read_bytes().startswith(b"\x89PNG")
    assert np.load(tmp_path / "predictions.npz", allow_pickle=False)[
        "failed__failed_prefix"
    ].shape == (50, 2)


def test_plotting_refuses_a_changed_prediction_artifact(tmp_path):
    pytest.importorskip("matplotlib")
    np.savez_compressed(tmp_path / "predictions.npz", fixture=np.zeros(1))
    with pytest.raises(ValueError, match="hash"):
        render_evaluation(
            [],
            {"y_std": [10, 1]},
            {"prediction_artifact": {"sha256": "incorrect"}},
            tmp_path,
        )


def test_training_plot_uses_saved_logs_and_reports_truncated_lines(tmp_path):
    pytest.importorskip("matplotlib")
    directory = tmp_path / "confirmation/seed-0"
    directory.mkdir(parents=True)
    log = directory / "training.ndjson"
    text = "\n".join(
        json.dumps({"update": index + 1, "loss": 1 / (index + 1)})
        for index in range(30)
    )
    log.write_text(text + "\n{truncated\n")
    before = sha256(log)
    result = render_training(tmp_path)
    assert result["status"] == "created"
    assert result["logs"][0]["updates"] == 30
    assert len(result["logs"][0]["issues"]) == 1
    assert sha256(log) == before
