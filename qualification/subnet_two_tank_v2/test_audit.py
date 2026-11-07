"""Independent audit checks using synthetic evidence, never a trained model."""

import ast
import copy
import json
import tempfile
import unittest
from pathlib import Path

import numpy as np

from . import audit


class SavedPredictionAuditTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.fit_path = self.root / "fit.npz"
        self.recording_path = self.root / "recording.npz"
        self.predictions_path = self.root / "predictions.npz"
        self.config = {
            "history": 100, "dt": 0.1, "horizons": [300, 600], "rolling_stride": 100,
            "maximum_full_nrmse": 0.3, "maximum_persistence_ratio": 0.8,
        }
        t = np.arange(1000) * 0.1
        self.y = np.column_stack((np.sin(t / 20) + t / 30, np.cos(t / 22) + t / 40))
        self.u = (np.arange(1000) % 101).astype(float)[:, None]
        self.fit = {"y": self.y[:700].copy(), "u": self.u[:700].copy()}
        self.recording = {"time": t, "y": self.y.copy(), "u": self.u.copy()}
        self.arrays = {
            "full_indices": np.arange(100, 1000),
            "full_predictions": self.y[100:].copy(),
            "full_latents": np.zeros((901, 4)),
        }
        for horizon in (300, 600):
            starts = np.arange(100, 1000 - horizon + 1, 100)
            self.arrays[f"rolling_{horizon}_starts"] = starts
            self.arrays[f"rolling_{horizon}_predictions"] = self.y[
                starts[:, None] + np.arange(horizon)
            ].copy()
        self.trace = {
            "history_start": 0, "history_end": 100, "dt": 0.1,
            "full_encoder_calls": 1, "full_state_resets": 0,
            "teacher_forcing": False, "repairs": False, "clipping": False,
            "rolling_origins_are_separate_forecasts": True,
        }

    def score(self):
        np.savez(self.fit_path, **self.fit)
        np.savez(self.recording_path, **self.recording)
        np.savez(self.predictions_path, **self.arrays)
        return audit.audit_saved_predictions(
            self.fit_path, self.recording_path, self.predictions_path, self.config, self.trace
        )

    def test_perfect_saved_outputs_pass_all_six_gates(self):
        result = self.score()
        self.assertTrue(result["integrity_passed"])
        self.assertTrue(result["passed"])
        self.assertEqual(result["metrics"]["full"]["nrmse"], [0.0, 0.0])
        self.assertEqual(result["fitting_rows"], 700)
        self.assertEqual(result["scored_full_samples"], 900)
        self.assertEqual(result["metrics"]["rolling_600"]["duration_seconds"], 60)
        self.assertEqual(result["metrics"]["rolling_300"]["origins"], 7)
        json.dumps(result, allow_nan=False)

    def test_fit_normalization_uses_only_supplied_fitting_rows(self):
        std = self.fit["y"].std(axis=0)
        self.arrays["full_predictions"][:, 0] += std[0] * 0.301
        result = self.score()
        self.assertTrue(result["integrity_passed"])
        self.assertFalse(result["passed"])
        self.assertEqual(result["gates"]["full_nrmse"], [False, True])
        self.assertAlmostEqual(result["metrics"]["full"]["nrmse"][0], 0.301)

    def test_each_rolling_output_must_beat_persistence_by_twenty_percent(self):
        starts = self.arrays["rolling_300_starts"]
        truth = self.arrays["rolling_300_predictions"].copy()
        baseline = np.sqrt(np.mean((truth - self.y[starts - 1, None, :]) ** 2, axis=(0, 1)))
        self.arrays["rolling_300_predictions"][:, :, 1] += baseline[1] * 0.81
        result = self.score()
        self.assertTrue(result["integrity_passed"])
        self.assertFalse(result["passed"])
        self.assertEqual(result["gates"]["rolling_300"], [True, False])
        self.assertAlmostEqual(result["metrics"]["rolling_300"]["ratio"][1], 0.81)

    def test_full_run_cannot_skip_bad_prefix_or_tail(self):
        self.arrays["full_indices"] = self.arrays["full_indices"][1:]
        self.arrays["full_predictions"] = self.arrays["full_predictions"][1:]
        result = self.score()
        self.assertFalse(result["integrity_passed"])
        self.assertIn("coverage", result["issues"][0])

    def test_rolling_forecasts_cannot_drop_origins(self):
        self.arrays["rolling_600_starts"] = self.arrays["rolling_600_starts"][1:]
        self.arrays["rolling_600_predictions"] = self.arrays["rolling_600_predictions"][1:]
        self.assertFalse(self.score()["integrity_passed"])

    def test_noninteger_indices_are_not_accepted(self):
        self.arrays["full_indices"] = self.arrays["full_indices"].astype(float)
        self.assertFalse(self.score()["integrity_passed"])

    def test_nonfinite_predictions_and_latents_fail(self):
        original = copy.deepcopy(self.arrays)
        for key in ("full_predictions", "full_latents", "rolling_600_predictions"):
            with self.subTest(key=key):
                self.arrays = copy.deepcopy(original)
                self.arrays[key].flat[0] = np.nan
                result = self.score()
                self.assertFalse(result["integrity_passed"])
                self.assertFalse(result["passed"])
                json.dumps(result, allow_nan=False)

    def test_missing_or_enabled_repairs_clipping_teacher_forcing_fail(self):
        original = self.trace.copy()
        for key in ("repairs", "clipping", "teacher_forcing"):
            for absent in (False, True):
                with self.subTest(key=key, absent=absent):
                    self.trace = original.copy()
                    if absent:
                        del self.trace[key]
                    else:
                        self.trace[key] = True
                    self.assertFalse(self.score()["integrity_passed"])

    def test_resets_and_multiple_full_initializations_fail(self):
        self.trace["full_state_resets"] = 1
        self.assertFalse(self.score()["integrity_passed"])
        self.trace["full_state_resets"] = 0
        self.trace["full_encoder_calls"] = 2
        self.assertFalse(self.score()["integrity_passed"])

    def test_history_mismatch_and_bool_call_counts_fail(self):
        self.trace["history_end"] = 99
        self.assertFalse(self.score()["integrity_passed"])
        self.trace["history_end"] = 100
        self.trace["full_encoder_calls"] = True
        self.assertFalse(self.score()["integrity_passed"])

    def test_changed_threshold_cadence_horizon_or_stride_is_rejected(self):
        original = self.config.copy()
        for key, value in {
            "maximum_full_nrmse": 0.4,
            "maximum_persistence_ratio": 0.9,
            "dt": 1.0,
            "horizons": [30, 60],
            "rolling_stride": 200,
        }.items():
            with self.subTest(key=key):
                self.config = dict(original, **{key: value})
                self.assertFalse(self.score()["integrity_passed"])

    def test_recording_gap_is_rejected(self):
        self.recording["time"][400:] += 0.1
        self.assertFalse(self.score()["integrity_passed"])

    def test_normalizer_from_other_rows_is_rejected(self):
        self.fit["y_std"] = self.y.std(axis=0)
        self.assertFalse(self.score()["integrity_passed"])

    def test_constant_truth_has_no_improvable_persistence_and_does_not_pass(self):
        self.recording["y"] = np.zeros_like(self.y)
        self.arrays["full_predictions"][:] = 0
        self.arrays["rolling_300_predictions"][:] = 0
        self.arrays["rolling_600_predictions"][:] = 0
        result = self.score()
        self.assertTrue(result["integrity_passed"])
        self.assertFalse(result["passed"])
        self.assertEqual(result["metrics"]["rolling_600"]["ratio"], [None, None])
        self.assertEqual(result["gates"]["rolling_600"], [False, False])

    def test_huge_finite_predictions_fail_without_nonstandard_json(self):
        self.arrays["full_predictions"][:] = 1e300
        result = self.score()
        self.assertFalse(result["integrity_passed"])
        json.dumps(result, allow_nan=False)

    def test_missing_file_is_a_failed_report(self):
        result = audit.audit_saved_predictions(
            self.fit_path, self.recording_path, self.predictions_path, self.config, self.trace
        )
        self.assertFalse(result["integrity_passed"])
        self.assertTrue(result["issues"])

    def test_report_creation_refuses_overwrite(self):
        result = self.score()
        path = self.root / "report.json"
        audit.write_report(result, path)
        before = path.read_bytes()
        with self.assertRaises(FileExistsError):
            audit.write_report({"passed": True}, path)
        self.assertEqual(path.read_bytes(), before)

    def test_invalid_json_report_does_not_create_a_partial_file(self):
        path = self.root / "report.json"
        with self.assertRaises(ValueError):
            audit.write_report({"x": float("nan")}, path)
        self.assertFalse(path.exists())

    def test_auditor_does_not_import_model_or_training_helpers(self):
        tree = ast.parse(Path(audit.__file__).read_text(encoding="utf-8"))
        modules = []
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                modules.extend(alias.name for alias in node.names)
            elif isinstance(node, ast.ImportFrom):
                modules.append(node.module or "")
        self.assertFalse(any(
            name.startswith(("torch", "deepSI", "onnxruntime")) or
            name.endswith((".model", ".metrics", ".run", ".data"))
            for name in modules
        ))


class StabilityAuditTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.fit_path = self.root / "fit.npz"
        self.stability_path = self.root / "stability.npz"
        self.config = {"history": 100, "dt": 0.1}
        self.fit = {
            "y": np.column_stack((np.linspace(0, 10, 200), np.linspace(-1, 20, 200))),
            "u": np.linspace(0, 100, 200)[:, None],
        }
        self.arrays = {"history_indices": np.arange(100)}
        self.trace = {"cases": {}}
        for name in audit.CASE_NAMES:
            if name.startswith("constant_"):
                commands = np.full((6000, 1), int(name.removeprefix("constant_")))
            else:
                commands = (((np.arange(6000) // 300) % 2) * 100)[:, None]
            self.arrays[f"commands_{name}"] = commands
            self.arrays[f"predictions_{name}"] = np.ones((6000, 2))
            self.arrays[f"latents_{name}"] = np.zeros((6001, 4))
            self.trace["cases"][name] = {
                "history_start": 0, "history_end": 100, "dt": 0.1,
                "encoder_calls": 1, "state_resets": 0, "teacher_forcing": False,
                "repairs": False, "clipping": False,
            }

    def score(self):
        np.savez(self.fit_path, **self.fit)
        np.savez(self.stability_path, **self.arrays)
        return audit.audit_saved_stability(
            self.fit_path, self.stability_path, self.config, self.trace
        )

    def test_all_six_complete_trials_pass_empirical_bounds_only(self):
        result = self.score()
        self.assertTrue(result["integrity_passed"])
        self.assertTrue(result["passed"])
        self.assertFalse(result["physical_accuracy_established"])
        self.assertEqual(result["bounds_low"], [-2.5, -6.25])
        self.assertEqual(result["bounds_high"], [12.5, 25.25])
        self.assertEqual(len(result["cases"]), 6)
        self.assertTrue(all(case["duration_seconds"] == 600 for case in result["cases"].values()))

    def test_one_out_of_bounds_output_fails_without_clipping(self):
        self.arrays["predictions_constant_100"][-1, 0] = 12.5001
        result = self.score()
        self.assertTrue(result["integrity_passed"])
        self.assertFalse(result["passed"])
        self.assertFalse(result["cases"]["constant_100"]["within_bounds"])

    def test_missing_or_truncated_trial_is_invalid(self):
        del self.arrays["commands_constant_25"]
        self.assertFalse(self.score()["integrity_passed"])
        self.arrays["commands_constant_25"] = np.full((5999, 1), 25)
        self.assertFalse(self.score()["integrity_passed"])

    def test_changed_switch_schedule_is_invalid(self):
        self.arrays["commands_alternating_0_100"][300] = 0
        self.assertFalse(self.score()["integrity_passed"])

    def test_nonfinite_latent_fails_even_when_outputs_look_bounded(self):
        self.arrays["latents_constant_50"][30, 0] = np.inf
        self.assertFalse(self.score()["integrity_passed"])

    def test_missing_case_trace_fails(self):
        del self.trace["cases"]["constant_0"]
        self.assertFalse(self.score()["integrity_passed"])

    def test_relaxing_empirical_margin_fails(self):
        self.config["stability_domain_margin"] = 1.0
        self.assertFalse(self.score()["integrity_passed"])

    def test_more_than_one_initialization_in_a_trial_fails(self):
        self.trace["cases"]["constant_75"]["encoder_calls"] = 2
        self.assertFalse(self.score()["integrity_passed"])


if __name__ == "__main__":
    unittest.main()
