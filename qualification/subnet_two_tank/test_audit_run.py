"""End-to-end evidence-integrity tests using fabricated observations, no model."""

import importlib.metadata
import json
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np
from openpyxl import Workbook

from . import audit_run as auditor
from .audit_contract import score_predictions
from .test_audit_contract import predictions_fixture, series, stability_fixture


def dump(path, value):
    Path(path).write_text(json.dumps(value, allow_nan=False), encoding="utf-8")


def declared(computed):
    metrics = {"full": {"rmse": computed["full"]["rmse"], "nrmse": computed["full"]["nrmse_fit_std"]}}
    for horizon in (300, 600):
        row = computed["rolling"][str(horizon)]
        metrics[f"rolling_{horizon}"] = {"rmse": row["rmse"], "persistence_rmse": row["persistence_rmse"]}
    return {"metrics": metrics, "validation_score": computed["validation_selection_score"], "passed": computed["passed"]}


def trace():
    return {"full_encoder_calls": 1, "history_start": 0, "history_end": 100, "teacher_forcing": False, "repairs": False}


def make_fixture(root):
    root.mkdir()
    source = root / "source"
    source.mkdir()
    for name in auditor.CORE_FILES:
        (source / name).write_text("# Synthetic hash-provenance fixture only.\n", encoding="utf-8")
    run = root / "run"
    run.mkdir()
    recordings = {}
    for name, count in (("training", 21000), ("testing", 3000)):
        path = root / (name + ".xlsx")
        data = series(count)
        book = Workbook(write_only=True)
        sheet = book.create_sheet("Sheet1")
        sheet.append([" - Time", " - Tank 1", " - Tank 2", " - Pump 1"])
        for t, y, u in zip(data["time"], data["y"], data["u"]):
            sheet.append([float(t), float(y[0]), float(y[1]), float(u[0])])
        book.save(path)
        recordings[name] = auditor.workbook_arrays(path, count)
    training = recordings["training"]
    for key in ("u", "y"):
        training[key + "_mean"] = training[key][:16800].mean(axis=0)
        training[key + "_std"] = training[key][:16800].std(axis=0)
    config = dict(auditor.EXPECTED_CONFIG)
    dump(run / "config.json", config)
    manifest = {
        "training_path": str(root / "training.xlsx"),
        "testing_path": str(root / "testing.xlsx"),
        "training_sha256": auditor.sha256(root / "training.xlsx"),
        "testing_sha256": auditor.sha256(root / "testing.xlsx"),
        "source_hashes": {name: auditor.sha256(source / name) for name in auditor.CORE_FILES},
        "environment": {"packages": {"numpy": importlib.metadata.version("numpy")}},
        "splits": {"fit": [0, 16800], "validation": [16800, 21000]},
    }
    dump(run / "manifest.json", manifest)
    np.savez_compressed(run / "training.npz", **training)
    dump(run / "freeze.json", {"files": {name: auditor.sha256(run / name) for name in ("config.json", "manifest.json", "training.npz")}})
    candidates = []
    for seed in (0, 1, 2):
        directory = run / f"seed-{seed}"
        directory.mkdir()
        (directory / "best.pt").write_bytes(b"Synthetic weight hash fixture, not a model " + str(seed).encode())
        y = training["y"][16800:]
        predictions = predictions_fixture(y)
        predictions["full_predictions"] += seed * 0.01
        np.savez_compressed(directory / "validation_predictions.npz", **predictions)
        computed = score_predictions(y, predictions, training["y_std"])
        report = {
            **declared(computed), "trace": trace(), "seed": seed, "update": 200,
            "weights_sha256": auditor.sha256(directory / "best.pt"),
            "predictions_sha256": auditor.sha256(directory / "validation_predictions.npz"),
        }
        dump(directory / "best_validation.json", report)
        candidate = {
            "seed": seed, "status": "completed", "updates": 200, "best_update": 200,
            "validation_score": computed["validation_selection_score"],
            "manifest_sha256": auditor.sha256(run / "manifest.json"),
            "weights_sha256": auditor.sha256(directory / "best.pt"),
            "validation_predictions_sha256": auditor.sha256(directory / "validation_predictions.npz"),
            "validation_report_sha256": auditor.sha256(directory / "best_validation.json"),
        }
        dump(directory / "result.json", candidate)
        candidates.append(candidate)
        entries = [{"event": "started", "seed": seed, "config_sha256": auditor.sha256(run / "config.json")}]
        entries.extend({"event": "update", "update": i, "loss": 0.1, "origin_min": 100, "origin_max": 16600} for i in range(1, 201))
        entries.append({"event": "validation", "update": 200, "validation_score": candidate["validation_score"]})
        (directory / "train.jsonl").write_text("\n".join(json.dumps(row) for row in entries) + "\n", encoding="utf-8")
    selection = {
        "metric": "mean_full_validation_nrmse", "selected_seed": 0,
        "selected_weights_sha256": candidates[0]["weights_sha256"], "candidates": candidates,
        "manifest_sha256": auditor.sha256(run / "manifest.json"),
    }
    dump(run / "selection.json", selection)
    evaluation = run / "evaluation"
    evaluation.mkdir()
    testing = recordings["testing"]
    np.savez_compressed(evaluation / "test.npz", **testing)
    predictions = predictions_fixture(testing["y"])
    np.savez_compressed(evaluation / "predictions.npz", **predictions)
    stability_arrays, stability_report = stability_fixture(training["y"][:16800])
    np.savez_compressed(evaluation / "stability.npz", **stability_arrays)
    report = {
        **declared(score_predictions(testing["y"], predictions, training["y_std"])),
        "trace": trace(), "selected_seed": 0,
        "selection_sha256": auditor.sha256(run / "selection.json"),
        "manifest_sha256": auditor.sha256(run / "manifest.json"),
        "checkpoint_sha256": candidates[0]["weights_sha256"],
        "test_npz_sha256": auditor.sha256(evaluation / "test.npz"),
        "predictions_sha256": auditor.sha256(evaluation / "predictions.npz"),
        "accuracy_passed": True,
        "stability": stability_report,
        "stability_sha256": auditor.sha256(evaluation / "stability.npz"),
    }
    dump(evaluation / "report.json", report)
    return root


class AuditBundleTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.storage = tempfile.TemporaryDirectory(prefix="subnet-audit-fixture-")
        cls.master = make_fixture(Path(cls.storage.name) / "master")

    @classmethod
    def tearDownClass(cls):
        cls.storage.cleanup()

    def setUp(self):
        self.location = Path(self.storage.name) / self._testMethodName
        shutil.copytree(self.master, self.location)
        self.run = self.location / "run"
        # The frozen paths intentionally reference the unmodified master XLSX.
        self.expected_hashes = {name: auditor.sha256(self.master / (name + ".xlsx")) for name in ("training", "testing")}

    def check(self):
        with patch.dict(auditor.EXPECTED_WORKBOOK_HASHES, self.expected_hashes):
            return auditor.audit_run(self.run, self.location / "source")

    def test_bundle_recomputes_scores_and_binds_audit_to_report(self):
        result = self.check()
        self.assertTrue(result["integrity_passed"], result["issues"])
        self.assertTrue(result["passed"])
        self.assertEqual(result["report_sha256"], auditor.sha256(self.run / "evaluation" / "report.json"))

    def test_changed_prediction_bytes_fail_hash_check(self):
        path = self.run / "evaluation" / "predictions.npz"
        with path.open("ab") as stream:
            stream.write(b"changed")
        result = self.check()
        self.assertFalse(result["integrity_passed"])
        self.assertIn("SHA256 mismatch", result["issues"][0])

    def test_raw_observations_cannot_be_repaired_even_with_new_hash(self):
        path = self.run / "evaluation" / "test.npz"
        arrays = auditor.read_npz(path)
        arrays["y"][200, 0] += 1
        np.savez_compressed(path, **arrays)
        report_path = self.run / "evaluation" / "report.json"
        report = auditor.read_json(report_path)
        report["test_npz_sha256"] = auditor.sha256(path)
        dump(report_path, report)
        result = self.check()
        self.assertFalse(result["integrity_passed"])
        self.assertIn("differs from original workbook", result["issues"][0])

    def test_declared_success_cannot_override_raw_errors(self):
        path = self.run / "evaluation" / "predictions.npz"
        arrays = auditor.read_npz(path)
        arrays["full_predictions"][:, 1] += 100
        np.savez_compressed(path, **arrays)
        report_path = self.run / "evaluation" / "report.json"
        report = auditor.read_json(report_path)
        report["predictions_sha256"] = auditor.sha256(path)
        dump(report_path, report)
        result = self.check()
        self.assertFalse(result["integrity_passed"])
        self.assertIn("independently recomputed", result["issues"][0])

    def test_training_windows_cannot_cross_into_validation(self):
        path = self.run / "seed-1" / "train.jsonl"
        entries = [json.loads(line) for line in path.read_text().splitlines()]
        entries[1]["origin_max"] = 16601
        path.write_text("\n".join(json.dumps(row) for row in entries), encoding="utf-8")
        result = self.check()
        self.assertFalse(result["integrity_passed"])
        self.assertIn("crosses fit/history boundary", result["issues"][0])


if __name__ == "__main__":
    unittest.main()
