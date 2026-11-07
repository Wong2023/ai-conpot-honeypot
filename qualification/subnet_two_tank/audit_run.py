"""Audit a completed run without loading or executing any trained model.

Example: python -m qualification.subnet_two_tank.audit_run PATH_TO_RUN
Numerical evidence is recomputed from original workbook observations and raw
saved predictions. The trainer's metric functions are deliberately not imported.
"""

import argparse
import hashlib
import importlib.metadata
import json
from pathlib import Path

import numpy as np

from .audit_contract import (
    AuditError,
    require,
    score_predictions,
    score_stability,
    select_candidate,
    validate_series,
    validate_trace,
    validate_training,
)


EXPECTED_CONFIG = {
    "schema_version": 1,
    "dt": 0.1,
    "train_rows": 21000,
    "fit_rows": 16800,
    "test_rows": 3000,
    "history": 100,
    "nx": 4,
    "unroll": 200,
    "seeds": [0, 1, 2],
    "horizons": [300, 600],
    "rolling_stride": 100,
    "maximum_full_nrmse": 0.3,
    "maximum_persistence_ratio": 0.8,
    "selection_metric": "mean_full_validation_nrmse",
    "validation_interval": 200,
    "min_updates": 1000,
    "early_stop_patience": 5,
    "early_stop_relative_improvement": 0.001,
    "max_updates": 10000,
    "max_seconds": 7200,
    "feedthrough": False,
    "stability_steps": 6000,
    "stability_domain_margin": 0.25,
    "stability_switch_steps": 300,
}
CORE_FILES = {
    "__init__.py", "config.py", "data.py", "evidence.py", "model.py",
    "metrics.py", "run.py", "export.py", "stability.py",
}
EXPECTED_WORKBOOK_HASHES = {
    "training": "2c208062508a74c4887d8e34435cadf492830d3057b9de348a3a510b2e9f15b9",
    "testing": "8f55ea51c7cfd7551a7cdd10df4feaa911f89e6c267f95ce7f24a3f89b996fad",
}


def sha256(path):
    digest = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def read_json(path):
    def reject_constant(value):
        raise AuditError(f"{path}: nonstandard JSON numeric value {value}")

    with Path(path).open(encoding="utf-8") as stream:
        value = json.load(stream, parse_constant=reject_constant)
    require(isinstance(value, dict), f"{path}: expected JSON object")
    return value


def read_npz(path):
    # Object/pickle arrays are never executable evidence.
    with np.load(path, allow_pickle=False) as archive:
        return {key: archive[key] for key in archive.files}


def checked_hash(path, expected, description):
    require(isinstance(expected, str) and len(expected) == 64, f"{description}: missing SHA256")
    actual = sha256(path)
    require(actual == expected, f"{description}: SHA256 mismatch")
    return actual


def close_number(actual, expected, description):
    require(
        isinstance(actual, (int, float)) and not isinstance(actual, bool)
        and np.isfinite(actual)
        and bool(np.isclose(actual, expected, rtol=1e-5, atol=1e-7)),
        f"{description}: differs from independently recomputed result",
    )


def workbook_arrays(path, count):
    """Independently read original cells; do not import the training importer."""
    from openpyxl import load_workbook

    book = load_workbook(path, read_only=True, data_only=False)
    try:
        require(book.sheetnames == ["Sheet1"], "workbook: unexpected sheets")
        rows = book["Sheet1"].iter_rows(values_only=True)
        require(
            tuple(next(rows)) == (" - Time", " - Tank 1", " - Tank 2", " - Pump 1"),
            "workbook: unexpected column meaning or order",
        )
        records = []
        for row in rows:
            require(
                len(row) == 4 and all(
                    isinstance(value, (int, float)) and not isinstance(value, bool)
                    for value in row
                ),
                "workbook: missing, formula or nonnumeric observations",
            )
            records.append(row)
    finally:
        book.close()
    raw = np.asarray(records, dtype=np.float64)
    require(raw.shape == (count, 4), "workbook: wrong recording length")
    require(bool(np.isfinite(raw).all()), "workbook: nonfinite observations")
    require(
        bool(np.allclose(raw[:, 0], np.arange(count) * 0.1, atol=1e-8, rtol=0)),
        "workbook: unexpected time origin or cadence",
    )
    require(bool(((raw[:, 3] >= 0) & (raw[:, 3] <= 100)).all()), "workbook: pump range")
    return {"time": raw[:, 0], "u": raw[:, 3:4], "y": raw[:, 1:3]}


def compare_raw_arrays(original, saved, description):
    for key in ("time", "u", "y"):
        require(key in saved, f"{description}: missing {key}")
        require(
            np.array_equal(original[key], saved[key]),
            f"{description}: raw {key} differs from original workbook",
        )


def check_training_log(path, candidate, config, config_hash):
    """Check coverage, causal fitting-window bounds and best-checkpoint choice."""
    with Path(path).open(encoding="utf-8") as stream:
        entries = [json.loads(line) for line in stream if line.strip()]
    require(bool(entries) and entries[0].get("event") == "started", "training log: missing start")
    require(entries[0].get("seed") == candidate["seed"], "training log: wrong seed")
    require(entries[0].get("config_sha256") == config_hash, "training log: wrong config")
    updates = [entry for entry in entries if entry.get("event") == "update"]
    require(
        [entry.get("update") for entry in updates] == list(range(1, candidate["updates"] + 1)),
        "training log: missing, repeated or reordered optimization updates",
    )
    require(0 < candidate["updates"] <= config["max_updates"], "training log: update budget")
    for entry in updates:
        require(
            config["history"] <= entry["origin_min"] <= entry["origin_max"]
            <= config["fit_rows"] - config["unroll"],
            "training log: window crosses fit/history boundary",
        )
        require(np.isfinite(entry["loss"]) and entry["loss"] >= 0, "training log: invalid loss")
    validations = [entry for entry in entries if entry.get("event") == "validation"]
    require(bool(validations), "training log: no successful validation")
    for entry in validations:
        require(
            0 < entry["update"] <= candidate["updates"]
            and entry["update"] % config["validation_interval"] == 0,
            "training log: unexpected checkpoint schedule",
        )
        require(np.isfinite(entry["validation_score"]), "training log: nonfinite validation")
    best = min(validations, key=lambda entry: (entry["validation_score"], entry["update"]))
    require(candidate["best_update"] == best["update"], "training log: nonbest checkpoint selected")
    close_number(candidate["validation_score"], best["validation_score"], "training log best score")


def check_declared_metrics(report, computed, description):
    """A declared pass does not influence the independent qualification result."""
    declared = report.get("metrics")
    require(isinstance(declared, dict), f"{description}: missing metrics")
    for field, target in (("rmse", "rmse"), ("nrmse", "nrmse_fit_std")):
        values = declared.get("full", {}).get(field)
        require(isinstance(values, list) and len(values) == 2, f"{description}: full {field}")
        for sensor in range(2):
            close_number(values[sensor], computed["full"][target][sensor], f"{description}.full.{field}.{sensor}")
    for horizon in (300, 600):
        values = declared.get(f"rolling_{horizon}", {})
        independent = computed["rolling"][str(horizon)]
        for field in ("rmse", "persistence_rmse"):
            require(isinstance(values.get(field), list) and len(values[field]) == 2, f"{description}: rolling {field}")
            for sensor in range(2):
                close_number(values[field][sensor], independent[field][sensor], f"{description}.rolling_{horizon}.{field}.{sensor}")


def audit_run(run, source_dir=None):
    run = Path(run)
    source_dir = Path(source_dir) if source_dir is not None else Path(__file__).parent
    result = {
        "schema_version": 1,
        "integrity_passed": False,
        "passed": False,
        "issues": [],
        "limitations": [
            "Saved arrays and trace declarations do not alone prove causal execution; review the frozen evaluator source.",
            "This audit executes no model and does not qualify runtime speed, arbitrary controls or protocol integration.",
        ],
    }
    try:
        config = read_json(run / "config.json")
        for key, expected in EXPECTED_CONFIG.items():
            require(config.get(key) == expected, f"config: changed approved {key}")
        freeze = read_json(run / "freeze.json")
        files = freeze.get("files", {})
        require({"config.json", "manifest.json", "training.npz"} <= set(files), "freeze: missing immutable inputs")
        for name, digest in files.items():
            path = (run / name).resolve()
            require(path.is_relative_to(run.resolve()), "freeze: path leaves run directory")
            checked_hash(path, digest, f"freeze {name}")
        manifest = read_json(run / "manifest.json")
        hashes = manifest.get("source_hashes", {})
        require(set(hashes) == CORE_FILES, "manifest: incomplete frozen source set")
        for name, digest in hashes.items():
            checked_hash(source_dir / name, digest, f"source {name}")
        environment = manifest.get("environment", {})
        require(isinstance(environment.get("packages"), dict), "manifest: missing package provenance")
        # Metadata lookup does not import Torch or allocate model memory.
        for package, version in environment["packages"].items():
            require(importlib.metadata.version(package) == version, f"environment: changed {package}")
        training_path = Path(manifest["training_path"])
        testing_path = Path(manifest["testing_path"])
        require(training_path.resolve() != testing_path.resolve(), "provenance: same train/test source")
        for name, digest in EXPECTED_WORKBOOK_HASHES.items():
            require(manifest.get(name + "_sha256") == digest, f"provenance: wrong official {name} recording")
        checked_hash(training_path, manifest.get("training_sha256"), "training workbook")
        checked_hash(testing_path, manifest.get("testing_sha256"), "testing workbook")
        training = read_npz(run / "training.npz")
        compare_raw_arrays(workbook_arrays(training_path, 21000), training, "training")
        stop, fitting_std = validate_training(training, manifest.get("splits"))
        validation_y = training["y"][stop:]
        selection = read_json(run / "selection.json")
        require(selection.get("metric") == "mean_full_validation_nrmse", "selection: wrong objective")
        checked_hash(run / "manifest.json", selection.get("manifest_sha256"), "selection manifest")
        candidates = []
        raw_results = []
        for seed in (0, 1, 2):
            directory = run / f"seed-{seed}"
            candidate = read_json(directory / "result.json")
            require(candidate.get("seed") == seed, "candidate: seed identity mismatch")
            require(candidate.get("status") == "completed", "candidate: unfinished or failed seed")
            checked_hash(run / "manifest.json", candidate.get("manifest_sha256"), f"seed {seed} manifest")
            check_training_log(directory / "train.jsonl", candidate, config, sha256(run / "config.json"))
            checked_hash(directory / "best.pt", candidate.get("weights_sha256"), f"seed {seed} weights")
            checked_hash(directory / "validation_predictions.npz", candidate.get("validation_predictions_sha256"), f"seed {seed} predictions")
            checked_hash(directory / "best_validation.json", candidate.get("validation_report_sha256"), f"seed {seed} validation report")
            report = read_json(directory / "best_validation.json")
            require(report.get("seed") == seed and report.get("update") == candidate["best_update"], "validation: checkpoint identity mismatch")
            checked_hash(directory / "best.pt", report.get("weights_sha256"), "validation checkpoint")
            checked_hash(directory / "validation_predictions.npz", report.get("predictions_sha256"), "validation predictions")
            validate_trace(report.get("trace"))
            computed = score_predictions(validation_y, read_npz(directory / "validation_predictions.npz"), fitting_std)
            score = computed["validation_selection_score"]
            close_number(candidate.get("validation_score"), score, f"seed {seed} validation_score")
            close_number(report.get("validation_score"), score, f"seed {seed} best_validation score")
            check_declared_metrics(report, computed, f"seed {seed}")
            candidates.append({"seed": seed, "status": "completed", "validation_score": score})
            raw_results.append(candidate)
        require(selection.get("candidates") == raw_results, "selection: candidate evidence changed")
        winner = select_candidate(candidates, [0, 1, 2])
        selected_seed = winner["seed"]
        require(selection.get("selected_seed") == selected_seed, "selection: not the best validation seed")
        chosen = run / f"seed-{selected_seed}" / "best.pt"
        checked_hash(chosen, selection.get("selected_weights_sha256"), "selected checkpoint")
        evaluation = run / "evaluation"
        report = read_json(evaluation / "report.json")
        require(report.get("selected_seed") == selected_seed, "evaluation: wrong seed")
        for path, key in (
            (run / "selection.json", "selection_sha256"),
            (run / "manifest.json", "manifest_sha256"),
            (chosen, "checkpoint_sha256"),
            (evaluation / "test.npz", "test_npz_sha256"),
            (evaluation / "predictions.npz", "predictions_sha256"),
        ):
            checked_hash(path, report.get(key), f"evaluation {key}")
        testing = read_npz(evaluation / "test.npz")
        compare_raw_arrays(workbook_arrays(testing_path, 3000), testing, "test")
        test_y = validate_series(testing, "test")
        validate_trace(report.get("trace"))
        computed = score_predictions(test_y, read_npz(evaluation / "predictions.npz"), fitting_std)
        check_declared_metrics(report, computed, "test")
        require(report.get("accuracy_passed") is computed["passed"], "evaluation: claimed accuracy differs from raw predictions")
        if computed["passed"]:
            checked_hash(evaluation / "stability.npz", report.get("stability_sha256"), "stability evidence")
            stability = score_stability(training["y"][:stop], read_npz(evaluation / "stability.npz"), report.get("stability"))
            passed = stability["passed"]
        else:
            stability = report.get("stability", {})
            require(stability.get("skipped") is True and stability.get("reason") == "accuracy_gate_failed" and stability.get("passed") is False, "stability: missing explicit accuracy-failure skip")
            passed = False
        require(report.get("passed") is passed, "evaluation: claimed combined gate differs from raw predictions")
        result.update(
            integrity_passed=True,
            passed=passed,
            report_sha256=sha256(evaluation / "report.json"),
            selection_sha256=sha256(run / "selection.json"),
            predictions_sha256=sha256(evaluation / "predictions.npz"),
            auditor_source_hashes={
                name: sha256(Path(__file__).with_name(name))
                for name in ("audit_contract.py", "audit_run.py")
            },
            selected_seed=selected_seed,
            validation_candidates=candidates,
            fitting_std=fitting_std.tolist(),
            metrics=computed,
            stability=stability,
        )
    except (AuditError, OSError, ValueError, KeyError, TypeError, StopIteration, importlib.metadata.PackageNotFoundError) as error:
        result["issues"].append(str(error))
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run", type=Path)
    parser.add_argument("--output", type=Path, help="Optional new audit report; existing files are never overwritten")
    args = parser.parse_args(argv)
    result = audit_run(args.run)
    rendered = json.dumps(result, indent=2, sort_keys=True, allow_nan=False) + "\n"
    if args.output is not None:
        with args.output.open("x", encoding="utf-8", newline="\n") as stream:
            stream.write(rendered)
    print(rendered, end="")
    return 0 if result["integrity_passed"] and result["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
