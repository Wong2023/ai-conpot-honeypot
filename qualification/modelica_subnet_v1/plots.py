"""Plot saved numerical evidence only; never calls a model or changes scores."""

from __future__ import annotations

import json
import os
from pathlib import Path

import numpy as np

from .data import sha256


def _pyplot(directory):
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    # Keep font-cache writes in the qualification artifact directory.
    os.environ["MPLCONFIGDIR"] = str(directory / ".mplconfig")
    import matplotlib

    matplotlib.use("Agg", force=True)
    import matplotlib.pyplot as plt

    return plt


def _write_manifest(directory, result):
    (Path(directory) / "plot_manifest.json").write_text(
        json.dumps(result, indent=2, allow_nan=False) + "\n", encoding="utf-8"
    )
    return result


def _trajectory(
    plt, episode, predicted, target, title, start=None, stop=None, prefix=False
):
    begin = int(episode.score_start)
    count = len(episode.y) - begin
    times = (episode.time[begin:] - episode.time[begin]) / 60
    actual = episode.y[begin:]
    lower = 0 if start is None else start
    upper = count if stop is None else stop
    fig, axes = plt.subplots(3, 1, figsize=(12, 8), sharex=True)
    units = ("Pressure (bar)", "Water volume (m³)")
    for output in range(2):
        axes[output].plot(
            times[lower:upper],
            actual[lower:upper, output],
            color="#1e40af",
            label="Modelica reference",
            linewidth=1.6,
        )
        model_stop = min(len(predicted), upper)
        if model_stop > lower:
            values = predicted[lower:model_stop, output]
            axes[output].plot(
                times[lower:model_stop],
                np.where(np.isfinite(values), values, np.nan),
                color="#c2410c",
                label=(
                    "SUBNET generated trajectory"
                    if not prefix
                    else "SUBNET saved prefix only"
                ),
                linewidth=1.1,
            )
        if prefix and len(predicted) < count:
            at = times[min(len(predicted), count - 1)]
            axes[output].axvline(
                at, color="#991b1b", linestyle=":", label="Rollout stopped"
            )
        axes[output].set_ylabel(units[output])
        axes[output].grid(alpha=0.2)
        axes[output].legend(loc="best", fontsize=8)
    inputs = episode.u[begin:]
    fuel = axes[2].step(
        times[lower:upper],
        inputs[lower:upper, 0],
        where="post",
        color="#166534",
        label="Fuel heat",
    )
    valve_axis = axes[2].twinx()
    valve = valve_axis.step(
        times[lower:upper],
        inputs[lower:upper, 1],
        where="post",
        color="#7e22ce",
        label="Steam valve",
    )
    axes[2].set_ylabel("Fuel heat (MW)")
    valve_axis.set_ylabel("Valve opening (fraction)")
    axes[2].set_xlabel("Minutes since scored episode start")
    axes[2].legend(
        fuel + valve,
        [line.get_label() for line in fuel + valve],
        loc="upper right",
        fontsize=8,
    )
    axes[2].grid(alpha=0.2)
    fig.suptitle(title + "\n" + episode.id, fontsize=12)
    fig.tight_layout(rect=(0, 0, 1, 0.94))
    fig.savefig(target, dpi=130)
    plt.close(fig)


def render_evaluation(episodes, normalization, report, output_dir):
    """Create best/worst, event, paired and failed-prefix plots from saved arrays."""
    output_dir = Path(output_dir)
    plot_dir = output_dir / "plots"
    result = {
        "scope": "Saved prediction/reference visualization only; no model calls or score changes",
        "files": [],
        "unavailable": [],
        "ranked_episodes": [],
    }
    try:
        plt = _pyplot(plot_dir)
    except ImportError as exc:
        plot_dir.mkdir(parents=True, exist_ok=True)
        result.update(status="unavailable", error=type(exc).__name__)
        return _write_manifest(plot_dir, result)
    source = output_dir / "predictions.npz"
    if not source.exists():
        result.update(status="unavailable", error="Saved predictions.npz is missing")
        return _write_manifest(plot_dir, result)
    observed = sha256(source)
    expected = report.get("prediction_artifact", {}).get("sha256")
    if expected is not None and observed != expected:
        raise ValueError("Saved predictions hash differs from the evaluation report")
    result["prediction_artifact_sha256"] = observed
    std = np.asarray(normalization["y_std"], dtype=np.float64)
    if std.shape != (2,) or not np.isfinite(std).all() or not (std > 0).all():
        raise ValueError("Invalid plot normalization")
    episodes = list(episodes)
    by_id = {episode.id: episode for episode in episodes}
    with np.load(source, allow_pickle=False) as archive:
        full, failures = {}, {}
        for episode in episodes:
            key = episode.id + "__full"
            prefix_key = episode.id + "__failed_prefix"
            count = len(episode.y) - episode.score_start
            if key in archive:
                predicted = np.asarray(archive[key], dtype=np.float64)
                if predicted.shape != (count, 2) or not np.isfinite(predicted).all():
                    raise ValueError("Malformed saved full trajectory")
                full[episode.id] = predicted
                nrmse = (
                    np.sqrt(
                        np.mean(
                            (predicted - episode.y[episode.score_start :]) ** 2, axis=0
                        )
                    )
                    / std
                )
                result["ranked_episodes"].append(
                    {
                        "id": episode.id,
                        "nrmse": nrmse.tolist(),
                        "rank": float(np.max(nrmse)),
                    }
                )
            elif prefix_key in archive:
                predicted = np.asarray(archive[prefix_key], dtype=np.float64)
                if (
                    predicted.ndim != 2
                    or predicted.shape[1] != 2
                    or len(predicted) > count
                ):
                    raise ValueError("Malformed saved failed prefix")
                failures[episode.id] = predicted
            else:
                result["unavailable"].append(
                    {
                        "id": episode.id,
                        "reason": report.get("episodes", {})
                        .get(episode.id, {})
                        .get("failure", "No full trajectory or saved prefix"),
                    }
                )
    ranked = sorted(result["ranked_episodes"], key=lambda row: (row["rank"], row["id"]))
    result["ranked_episodes"] = ranked
    for label, row in (("best", ranked[0]), ("worst", ranked[-1])) if ranked else []:
        filename = label + ".png"
        _trajectory(
            plt,
            by_id[row["id"]],
            full[row["id"]],
            plot_dir / filename,
            f"{label.title()} complete autonomous trajectory · max normalized RMSE {row['rank']:.4g}",
        )
        result["files"].append(filename)
    for episode in episodes:
        if episode.id in full and episode.metadata.get("kind") == "mixed":
            changes = (
                np.flatnonzero(
                    np.any(np.abs(np.diff(episode.u, axis=0)) > 1e-7, axis=1)
                )
                + 1
            )
            changes = changes[changes >= episode.score_start]
            if len(changes):
                event = int(changes[0] - episode.score_start)
                _trajectory(
                    plt,
                    episode,
                    full[episode.id],
                    plot_dir / "event.png",
                    "Control-event detail from the same autonomous rollout",
                    start=max(0, event - 30),
                    stop=min(len(full[episode.id]), event + 901),
                )
                result["files"].append("event.png")
                break
    groups = {}
    for episode in episodes:
        if episode.metadata.get("kind") == "paired":
            groups.setdefault(episode.group, {})[
                episode.metadata.get("branch")
            ] = episode
    for group, branches in sorted(groups.items()):
        if "unchanged" not in branches:
            continue
        base = branches["unchanged"]
        choices = [
            branch
            for branch in ("fuel_up", "valve_up")
            if branch in branches and branches[branch].id in full and base.id in full
        ]
        if not choices:
            continue
        fig, axes = plt.subplots(
            2, len(choices), figsize=(12, 6), squeeze=False, sharex="col"
        )
        for column, branch in enumerate(choices):
            episode = branches[branch]
            if len(full[episode.id]) != len(full[base.id]):
                raise ValueError("Paired saved trajectories have different lengths")
            reference = episode.y[episode.score_start :] - base.y[base.score_start :]
            predicted = full[episode.id] - full[base.id]
            times = (
                episode.time[episode.score_start :] - episode.time[episode.score_start]
            ) / 60
            for output, unit in enumerate(
                ("Pressure effect (bar)", "Volume effect (m³)")
            ):
                axis = axes[output, column]
                axis.plot(
                    times,
                    reference[:, output],
                    color="#1e40af",
                    label="Modelica changed − unchanged",
                )
                axis.plot(
                    times,
                    predicted[:, output],
                    color="#c2410c",
                    label="SUBNET changed − unchanged",
                )
                axis.axvline(
                    30, linestyle=":", color="#475569", label="Command returned"
                )
                axis.axhline(0, color="#94a3b8", linewidth=0.6)
                axis.set_ylabel(unit)
                axis.set_title(branch.replace("_", " ").title())
                axis.grid(alpha=0.2)
                if output == 0:
                    axis.legend(fontsize=7)
                if output == 1:
                    axis.set_xlabel("Minutes since intervention")
        fig.suptitle(
            "Paired effects from independently generated full trajectories\n" + group,
            fontsize=12,
        )
        fig.tight_layout(rect=(0, 0, 1, 0.92))
        fig.savefig(plot_dir / "paired_effects.png", dpi=130)
        plt.close(fig)
        result["files"].append("paired_effects.png")
        break
    if failures:
        identity = sorted(failures)[0]
        _trajectory(
            plt,
            by_id[identity],
            failures[identity],
            plot_dir / "failed_prefix.png",
            "Failed autonomous rollout · no continuation or reset",
            prefix=True,
        )
        result["files"].append("failed_prefix.png")
    result["failed_prefix_episodes"] = sorted(failures)
    result["file_sha256"] = {
        filename: sha256(plot_dir / filename) for filename in result["files"]
    }
    result["status"] = "created" if result["files"] else "no_plottable_predictions"
    return _write_manifest(plot_dir, result)


def render_training(run_dir):
    """Render losses from retained seed logs, including incomplete attempts."""
    run_dir = Path(run_dir)
    directory = run_dir / "plots"
    logs = sorted((run_dir / "confirmation").glob("seed-*/training.ndjson"))
    result = {
        "scope": "Saved training logs only; no fitting or model calls",
        "files": [],
        "logs": [],
    }
    if not logs:
        result["status"] = "no_training_logs"
        directory.mkdir(parents=True, exist_ok=True)
        return _write_manifest(directory, result)
    try:
        plt = _pyplot(directory)
    except ImportError as exc:
        directory.mkdir(parents=True, exist_ok=True)
        result.update(status="unavailable", error=type(exc).__name__)
        return _write_manifest(directory, result)
    fig, axes = plt.subplots(
        len(logs), 1, figsize=(11, max(3, 2.8 * len(logs))), squeeze=False
    )
    for row, path in enumerate(logs):
        updates, losses = [], []
        issues = []
        for line_number, line in enumerate(path.read_text().splitlines(), 1):
            try:
                record = json.loads(line)
                update, loss = int(record["update"]), float(record["loss"])
                if not np.isfinite(loss) or loss < 0:
                    raise ValueError("Nonfinite or negative loss")
                updates.append(update)
                losses.append(loss)
            except (ValueError, KeyError, TypeError) as exc:
                issues.append({"line": line_number, "type": type(exc).__name__})
        axis = axes[row, 0]
        axis.plot(
            updates,
            losses,
            color="#64748b",
            alpha=0.5,
            linewidth=0.7,
            label="Recorded update loss",
        )
        if len(losses) >= 25:
            moving = np.convolve(losses, np.ones(25) / 25, mode="valid")
            axis.plot(
                updates[24:],
                moving,
                color="#1e40af",
                linewidth=1.5,
                label="25-update mean",
            )
        for boundary in (500, 2000):
            axis.axvline(boundary, color="#94a3b8", linestyle=":")
        if losses and min(losses) > 0:
            axis.set_yscale("log")
        axis.set_title(
            path.parent.name
            + (" · malformed log lines retained in metadata" if issues else "")
        )
        axis.set_ylabel("Normalized rollout MSE")
        axis.set_xlabel("Optimizer update")
        axis.grid(alpha=0.2)
        axis.legend(fontsize=8)
        result["logs"].append(
            {
                "path": str(path.resolve()),
                "sha256": sha256(path),
                "updates": len(updates),
                "issues": issues,
            }
        )
    fig.suptitle(
        "SUBNET confirmation training · rollout stages 60 / 300 / 900 seconds",
        fontsize=12,
    )
    fig.tight_layout(rect=(0, 0, 1, 0.96))
    target = directory / "training_curves.png"
    fig.savefig(target, dpi=130)
    plt.close(fig)
    result.update(status="created", files=[target.name], sha256=sha256(target))
    return _write_manifest(directory, result)
