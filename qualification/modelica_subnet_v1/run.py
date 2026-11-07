"""Execute the approved staged offline experiment, stopping at every failed gate."""

import argparse
from dataclasses import replace
from datetime import datetime, timezone
import json
import math
import os
from pathlib import Path
import sys
import time

from .contract import Config, PILOT_ROOT, RUN_ROOT, canonical_hash, sha256, write_json
from .resources import (
    BudgetExceeded,
    Deadline,
    ExperimentLock,
    ResourceGuard,
    ResourceLimitError,
)


class QualificationFailure(RuntimeError):
    pass


class IncompleteStage(RuntimeError):
    pass


def checked_run_path(value):
    root = RUN_ROOT.resolve()
    path = (
        Path(value).resolve()
        if value
        else root / datetime.now(timezone.utc).strftime("run-%Y%m%dT%H%M%S-%fZ")
    )
    if path == root or not path.is_relative_to(root):
        raise ValueError("Run must be a new child directory of " + str(root))
    return path


def prepare(run_dir, config):
    from .generation import prepare_manifest
    from .provenance import freeze_sources, preservation_inventory, verify_environment

    run_dir.mkdir(parents=True, exist_ok=True)
    environment = verify_environment()
    write_json(run_dir / "environment.json", environment)
    freeze_sources(run_dir)
    if not (run_dir / "config.json").exists():
        write_json(run_dir / "config.json", config.to_dict())
    else:
        config = Config.from_dict(json.loads((run_dir / "config.json").read_text()))
    manifest = prepare_manifest(run_dir, PILOT_ROOT)
    if not (run_dir / "preservation_before.json").exists():
        write_json(run_dir / "preservation_before.json", preservation_inventory())
    write_json(
        run_dir / "approved_scope.json",
        {
            "offline_only": True,
            "model": "fresh Modelica SUBNET",
            "fixed_interval_seconds": 2,
            "history_seconds": 600,
            "controller": "unchanged reference internal feedwater PI",
            "maximum_training_seconds": 28800,
            "final_data_requires_frozen_selection": True,
            "no_future_sensor_feedback": True,
            "no_output_repairs": True,
            "no_conpot_integration": True,
        },
    )
    return config, manifest


def select_checkpoint(seed_reports):
    if (
        len(seed_reports) != 3
        or {r.get("seed") for r in seed_reports} != {0, 1, 2}
        or any(
            r.get("status") != "complete" or r.get("completed_updates") != 4000
            for r in seed_reports
        )
    ):
        raise QualificationFailure(
            "All three confirmation seeds must complete 4,000 updates"
        )
    candidates = [
        item
        for report in seed_reports
        for item in report["candidates"]
        if item.get("passed")
        and item["update"] in (3000, 4000)
        and item["seed"] == report["seed"]
        and math.isfinite(item["worst_gate_ratio"])
        and math.isfinite(item["mean_nrmse"])
    ]
    if len({item["seed"] for item in candidates}) < 2:
        raise QualificationFailure("Fewer than two seeds passed all development gates")
    return min(
        candidates,
        key=lambda item: (
            item["worst_gate_ratio"],
            item["mean_nrmse"],
            item["seed"],
            item["update"],
        ),
    )


def require_complete(report, stage):
    if not report.get("passed"):
        if report.get("status") == "incomplete":
            error = (
                stage
                + " incomplete: "
                + report.get("error_type", "")
                + ": "
                + report.get("error", "see retained stage report")
            )
            if report.get("error_type") == "ResourceLimitError":
                raise ResourceLimitError(error)
            if report.get("error_type") == "BudgetExceeded":
                raise BudgetExceeded(error)
            raise IncompleteStage(error)
        raise QualificationFailure(stage + " failed; see retained stage report")


def transient_report(model, episodes, config, normalization, output, deadline, guard):
    import numpy as np
    from .evaluation import rollout_predictions

    rows = []
    for episode in episodes[:2]:
        events = np.flatnonzero(np.any(np.diff(episode.u, axis=0) != 0, axis=1)) + 1
        origins = events[
            (events >= episode.score_start) & (events + 301 <= len(episode.u))
        ][:4]
        for origin in origins:
            row = {"episode": episode.id, "origin": int(origin)}
            try:
                prediction = rollout_predictions(
                    model,
                    episode,
                    int(origin),
                    301,
                    config,
                    deadline=deadline,
                    guard=guard,
                )
                actual = episode.y[origin : origin + 301]
                nrmse = np.sqrt(
                    np.mean((prediction - actual) ** 2, axis=0)
                ) / np.asarray(normalization["y_std"])
                row.update(nrmse=nrmse.tolist(), finite_domain=True)
            except (ValueError, FloatingPointError) as error:
                # Prediction quality is diagnostic here; it must not shorten the
                # declared optimization recipe. Resource/time errors propagate.
                row.update(
                    finite_domain=False,
                    error_type=type(error).__name__,
                    error=str(error),
                )
            rows.append(row)
    result = {"scope": "fixed development transient diagnostics only", "windows": rows}
    write_json(output, result)
    return result


def execute(run_dir, config, manifest, status):
    """No model optimization or simulator invocation occurs before preflight."""
    from .generation import generate_partition

    guard = ResourceGuard(run_dir, config)
    status["stage"] = "resource_preflight"
    write_json(run_dir / "status.json", status)
    write_json(
        run_dir / "preflight.json",
        {
            "passed": False,
            "minimum_available_gib": config.min_available_gib,
            "scope": "snapshot immediately before resource admission",
            **guard.snapshot(),
        },
    )
    snapshot = guard.start("generation/training preflight")
    write_json(run_dir / "preflight.json", {"passed": True, **snapshot})
    specs = manifest["episodes"]
    status["stage"] = "pilot_reference_generation"
    write_json(run_dir / "status.json", status)
    fit_ids = [
        s["id"] for s in specs if s["partition"] == "fit" and s["kind"] == "mixed"
    ][:6]
    dev_ids = [
        s["id"] for s in specs if s["partition"] == "dev" and s["kind"] == "mixed"
    ][:2]
    pilot_fit = generate_partition(specs, "fit", run_dir, guard, ids=fit_ids)
    pilot_dev = generate_partition(specs, "dev", run_dir, guard, ids=dev_ids)

    from .data import fit_normalization
    from .training import capacity_check, profile_batches

    norm = fit_normalization(pilot_fit)
    development = Deadline(
        config.development_seconds,
        "all development optimization/validation/baseline fitting",
    )
    status["stage"] = "development_profile"
    write_json(run_dir / "status.json", status)
    profile = profile_batches(
        pilot_fit, config, norm, run_dir / "development/profile", guard, development
    )
    require_complete(profile, "CPU batch/horizon profile")
    config = replace(config, batch_size=profile["batch_size"])
    write_json(run_dir / "config.json", config.to_dict())
    guard.config = config
    status["stage"] = "development_capacity"
    write_json(run_dir / "status.json", status)
    capacity = capacity_check(
        pilot_fit[:2],
        config,
        norm,
        run_dir / "development/capacity",
        guard,
        development,
    )
    require_complete(capacity, "two-trajectory fitting capacity")
    development_remaining = development.remaining_seconds

    status["stage"] = "fitting_development_reference_generation"
    write_json(run_dir / "status.json", status)
    fit = generate_partition(specs, "fit", run_dir, guard)
    dev = generate_partition(specs, "dev", run_dir, guard)
    learning_data = {
        ep.id: {
            "array_sha256": sha256(run_dir / "episodes" / ep.id / "episode.npz"),
            "manifest_sha256": sha256(run_dir / "episodes" / ep.id / "episode.json"),
            "partition": ep.partition,
            "group": ep.group,
        }
        for ep in [*fit, *dev]
    }
    write_json(run_dir / "learning_data_manifest.json", learning_data)
    norm = fit_normalization(fit)
    write_json(run_dir / "normalization.json", norm)
    from .baselines import fit_baselines
    from .evaluation import evaluate
    from .training import train_seed, load_checkpoint
    from .model import configure_cpu

    # Reference generation does not consume the approved CPU training allowance.
    development = Deadline(
        max(1e-9, development_remaining), "remaining development budget"
    )
    status["stage"] = "linear_baseline_selection"
    write_json(run_dir / "status.json", status)
    configure_cpu(config, 0)
    guard.start("linear baseline fitting")
    baseline, baseline_report = fit_baselines(
        fit, dev, norm, config, run_dir / "baselines", development, guard
    )
    if baseline is None:
        raise QualificationFailure(
            "No finite/domain-valid linear baseline; baseline comparison unavailable"
        )
    write_json(
        run_dir / "development/budget.json",
        {
            "maximum_seconds": config.development_seconds,
            "remaining_seconds": development.remaining_seconds,
            "excludes_reference_generation": True,
        },
    )
    development.check()
    seed_reports = []
    for seed in config.seeds:
        status["stage"] = f"confirmation_seed_{seed}"
        write_json(run_dir / "status.json", status)
        output = run_dir / "confirmation" / f"seed-{seed}"
        seed_deadline = Deadline(
            config.seed_seconds, f"confirmation callbacks seed {seed}"
        )

        def evaluate_callback(model, update):
            report = evaluate(
                model,
                dev,
                norm,
                baseline,
                config,
                output / f"evaluation-{update}",
                seed_deadline,
                guard,
            )
            report["partition"] = "dev"
            if update in (3000, 4000):
                from .plots import render_evaluation

                report["plots"] = render_evaluation(
                    dev, norm, report, output / f"evaluation-{update}"
                )
                seed_deadline.check()
                guard.check("development plots")
            return report

        def transient_callback(model, update):
            return transient_report(
                model,
                pilot_dev,
                config,
                norm,
                output / f"transient-{update}.json",
                seed_deadline,
                guard,
            )

        seed_report = train_seed(
            fit,
            dev,
            config,
            norm,
            seed,
            output,
            guard,
            evaluate_callback,
            transient_callback,
        )
        seed_reports.append(seed_report)
        write_json(run_dir / "seed_outcomes.json", seed_reports)
        if seed_report.get("status") != "complete":
            raise IncompleteStage(
                f"Confirmation seed {seed} incomplete ({seed_report.get('error_type')}): {seed_report.get('error')}; no replacement run"
            )
    selected = select_checkpoint(seed_reports)
    write_json(run_dir / "selection.json", selected)
    if sha256(selected["checkpoint"]) != selected["checkpoint_sha256"]:
        raise ValueError("Selected checkpoint hash changed")
    evaluator = Path(__file__).with_name("evaluation.py").resolve()
    from .provenance import freeze_sources, verify_frozen_inputs

    freeze_sources(run_dir)
    frozen = {
        "checkpoint_path": selected["checkpoint"],
        "checkpoint_sha256": selected["checkpoint_sha256"],
        "evaluator_path": str(evaluator),
        "evaluator_sha256": sha256(evaluator),
        "contract_sha256": canonical_hash(config.to_dict()),
        "corpus_schedule_sha256": manifest["schedule_sha256"],
        "corpus_manifest_sha256": sha256(run_dir / "corpus_manifest.json"),
        "normalization_sha256": canonical_hash(norm),
        "source_manifest_sha256": sha256(run_dir / "source_manifest.json"),
        "learning_data_manifest_sha256": sha256(
            run_dir / "learning_data_manifest.json"
        ),
        "linear_baseline_sha256": sha256(run_dir / "baselines/linear_baseline.json"),
        "selection_sha256": sha256(run_dir / "selection.json"),
    }
    write_json(run_dir / "freeze.json", frozen)
    verify_frozen_inputs(run_dir)
    status["stage"] = "final_reference_generation"
    write_json(run_dir / "status.json", status)
    final = generate_partition(
        specs, "final", run_dir, guard, freeze_path=run_dir / "freeze.json"
    )
    status["stage"] = "final_model_evaluation"
    verify_frozen_inputs(run_dir)
    write_json(run_dir / "status.json", status)
    marker = run_dir / "final_test_started.json"
    if marker.exists():
        raise QualificationFailure(
            "Final test already exposed; refusing another selection/evaluation"
        )
    write_json(
        marker, {"checkpoint_sha256": selected["checkpoint_sha256"], "frozen": frozen}
    )
    model, checkpoint = load_checkpoint(selected["checkpoint"], config, norm)
    final_report = evaluate(
        model, final, norm, baseline, config, run_dir / "final_evaluation", guard=guard
    )
    final_report.update(
        partition="final", checkpoint_sha256=selected["checkpoint_sha256"]
    )
    from .plots import render_evaluation

    final_report["plots"] = render_evaluation(
        final, norm, final_report, run_dir / "final_evaluation"
    )
    guard.check("final plots")
    write_json(run_dir / "final_report.json", final_report)
    require_complete(final_report, "reserved final qualification")
    from .audit import audit_saved_predictions

    audit = audit_saved_predictions(
        run_dir / "final_evaluation", final, norm, final_report
    )
    write_json(run_dir / "independent_audit.json", audit)
    require_complete(audit, "independent saved-array audit")
    status["stage"] = "qualified_export_restart_timing"
    verify_frozen_inputs(run_dir)
    write_json(run_dir / "status.json", status)
    from .export import export_qualified

    def evaluate_exported(predictor):
        report = evaluate(
            predictor,
            final,
            norm,
            baseline,
            config,
            run_dir / "export_evaluation",
            guard=guard,
        )
        report.update(
            partition="final", checkpoint_sha256=selected["checkpoint_sha256"]
        )
        report["plots"] = render_evaluation(
            final, norm, report, run_dir / "export_evaluation"
        )
        write_json(run_dir / "export_qualification.json", report)
        return report

    exported = export_qualified(
        model,
        config,
        norm,
        final,
        run_dir / "export",
        final_report,
        guard=guard,
        evaluate_exported=evaluate_exported,
    )
    require_complete(
        exported, "export/restart/timing/endurance/trajectory qualification"
    )
    return {
        "status": "qualified_offline",
        "passed": True,
        "selected": selected,
        "final_report": "final_report.json",
        "export": "export/manifest.json",
        "conpot_integration": "deferred",
    }


def _run_arguments(parser, args):
    run_dir = checked_run_path(args.run_dir)
    previous = None
    if run_dir.exists() and any(run_dir.iterdir()):
        if not args.resume:
            parser.error(
                "Existing run: use --resume only for an eligible pre-generation stop"
            )
        path = run_dir / "status.json"
        if not path.exists():
            parser.error("Existing directory is not a prepared experiment")
        previous = json.loads(path.read_text())
        if previous.get("status") != "prepared" and not (
            previous.get("status") == "incomplete"
            and previous.get("stage") == "resource_preflight"
        ):
            parser.error(
                "This stopped/exposed experiment cannot be automatically retried"
            )
    elif args.resume:
        parser.error("Cannot resume a nonexistent experiment")
    status = {
        "status": "running",
        "passed": False,
        "stage": "prepare",
        "run_dir": str(run_dir),
        "started_utc": datetime.now(timezone.utc).isoformat(),
    }
    print(json.dumps({"run_dir": str(run_dir), "stage": "prepare"}), flush=True)
    try:
        config, manifest = prepare(run_dir, Config())
        if args.prepare_only:
            status.update(status="prepared", stage="prepared")
        else:
            status.update(execute(run_dir, config, manifest, status))
            status["stage"] = "finished"
    except (ResourceLimitError, BudgetExceeded, IncompleteStage) as error:
        status.update(
            status="incomplete",
            passed=False,
            error_type=type(error).__name__,
            error=str(error),
        )
    except Exception as error:
        import traceback

        run_dir.mkdir(parents=True, exist_ok=True)
        (run_dir / "failure_traceback.txt").write_text(
            traceback.format_exc(), encoding="utf-8"
        )
        status.update(
            status="failed",
            passed=False,
            error_type=type(error).__name__,
            error=str(error),
        )
    finally:
        from .provenance import verify_preservation

        if (run_dir / "confirmation").exists():
            if status["status"] == "incomplete":
                status["training_plots"] = (
                    "deferred after incomplete stage; raw logs retained"
                )
            else:
                try:
                    from .plots import render_training

                    status["training_plots"] = render_training(run_dir)
                except Exception as plot_error:
                    status["plot_error"] = (
                        type(plot_error).__name__ + ": " + str(plot_error)
                    )
        before = run_dir / "preservation_before.json"
        if before.exists():
            preservation = verify_preservation(json.loads(before.read_text()))
            write_json(run_dir / "preservation_after.json", preservation)
            if not preservation["passed"]:
                status.update(status="failed", passed=False, preservation_failure=True)
        write_json(run_dir / "status.json", status)
    print(json.dumps(status, indent=2), flush=True)
    return 0 if status["status"] in ("prepared", "qualified_offline") else 2


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run-dir", type=Path)
    parser.add_argument("--prepare-only", action="store_true")
    parser.add_argument(
        "--resume",
        action="store_true",
        help="Continue only a prepared run or a pre-generation resource stop",
    )
    args = parser.parse_args(argv)
    try:
        with ExperimentLock(RUN_ROOT):
            return _run_arguments(parser, args)
    except ResourceLimitError as error:
        print(
            json.dumps(
                {
                    "status": "incomplete",
                    "passed": False,
                    "error_type": type(error).__name__,
                    "error": str(error),
                }
            )
        )
        return 3


if __name__ == "__main__":
    os.environ["OMP_NUM_THREADS"] = "2"
    os.environ["MKL_NUM_THREADS"] = "2"
    sys.dont_write_bytecode = True
    raise SystemExit(main())
