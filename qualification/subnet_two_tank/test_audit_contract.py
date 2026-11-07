"""Synthetic evidence tests. Passing these does not qualify any trained model."""

import unittest

import numpy as np

from .audit_contract import (
    CONTRACT,
    STABILITY_CASES,
    AuditError,
    score_predictions,
    score_stability,
    select_candidate,
    validate_series,
    validate_trace,
    validate_training,
)


def series(count=5000):
    t = np.arange(count, dtype=float) * 0.1
    return {
        "time": t,
        "u": (2 + np.sin(t / 8))[:, None],
        "y": np.column_stack((10 + np.sin(t / 4), 20 + 2 * np.cos(t / 7))),
    }


def training_fixture():
    data = series()
    stop = 4000
    # An unmistakably different holdout catches fit-plus-validation scaling.
    data["y"][stop:] += 3
    for key in ("u", "y"):
        data[f"{key}_mean"] = data[key][:stop].mean(axis=0)
        data[f"{key}_std"] = data[key][:stop].std(axis=0)
    return data, {"fit": [0, stop], "validation": [stop, len(data["y"])]}


def predictions_fixture(y, error_fraction=0.0):
    """Controlled raw errors, with the contract's exact full/window coverage."""
    starts = np.arange(100, len(y))
    result = {
        "full_indices": starts,
        "full_predictions": y[starts].copy(),
        "full_latents": np.zeros((len(starts) + 1, 4)),
    }
    for horizon in (300, 600):
        origins = np.arange(100, len(y) - horizon + 1, 100)
        targets = np.stack([y[start : start + horizon] for start in origins])
        baseline = y[origins - 1, None, :]
        result[f"rolling_{horizon}_starts"] = origins
        result[f"rolling_{horizon}_predictions"] = (
            targets + error_fraction * (baseline - targets)
        )
    return result


def stability_fixture(fitting_y):
    lower, upper = fitting_y.min(axis=0), fitting_y.max(axis=0)
    margin = 0.25 * (upper - lower)
    middle = (lower + upper) / 2
    arrays = {"history_indices": np.arange(100)}
    report = {"passed": True, "bounds_low": (lower - margin).tolist(), "bounds_high": (upper + margin).tolist(), "cases": {}}
    for case in STABILITY_CASES:
        command = float(case.split("_")[-1]) if case.startswith("constant_") else None
        arrays[f"commands_{case}"] = np.full((6000, 1), command) if command is not None else (((np.arange(6000) // 300) % 2) * 100.0)[:, None]
        arrays[f"predictions_{case}"] = np.tile(middle, (6000, 1))
        arrays[f"latents_{case}"] = np.zeros((6001, 4))
        report["cases"][case] = {"encoder_calls": 1, "history_start": 0, "history_end": 100, "teacher_forcing": False, "repairs": False, "complete": True, "finite": True, "within_bounds": True, "passed": True}
    return arrays, report


class AuditContractTests(unittest.TestCase):
    def setUp(self):
        self.raw = series(1000)
        self.y = self.raw["y"]
        self.std = np.array([1.0, 2.0])
        self.predictions = predictions_fixture(self.y)

    def test_complete_raw_evidence_passes(self):
        training, splits = training_fixture()
        stop, fitting_std = validate_training(training, splits)
        self.assertEqual(stop, 4000)
        np.testing.assert_allclose(fitting_std, training["y"][:4000].std(axis=0))
        validate_series(self.raw, "test")
        result = score_predictions(self.y, self.predictions, self.std)
        self.assertTrue(result["passed"])
        self.assertEqual(result["full"]["samples"], 900)
        self.assertEqual(result["rolling"]["300"]["windows"], 7)
        self.assertEqual(result["rolling"]["600"]["windows"], 4)

    def test_validation_information_cannot_enter_normalization(self):
        training, splits = training_fixture()
        training["y_std"] = training["y"].std(axis=0)
        with self.assertRaisesRegex(AuditError, "fitting data only"):
            validate_training(training, splits)

    def test_shifted_mean_is_rejected_even_with_correct_std(self):
        training, splits = training_fixture()
        training["y_mean"] = training["y"].mean(axis=0)
        with self.assertRaisesRegex(AuditError, "y_mean"):
            validate_training(training, splits)

    def test_random_or_overlapping_split_is_rejected(self):
        training, _ = training_fixture()
        for splits in (
            {"fit": [100, 4100], "validation": [4100, 5000]},
            {"fit": [0, 4000], "validation": [3900, 5000]},
        ):
            with self.subTest(splits=splits):
                with self.assertRaisesRegex(AuditError, "chronological"):
                    validate_training(training, splits)

    def test_missing_timestamp_or_nonfinite_raw_data_is_rejected(self):
        self.raw["time"][500] += 0.1
        with self.assertRaisesRegex(AuditError, "nonuniform"):
            validate_series(self.raw, "test")
        self.raw = series(1000)
        self.raw["u"][0] = np.nan
        with self.assertRaisesRegex(AuditError, "nonfinite"):
            validate_series(self.raw, "test")

    def test_full_rollout_cannot_omit_bad_tail_or_reorder(self):
        for indices in (
            self.predictions["full_indices"][:-1],
            self.predictions["full_indices"][::-1],
        ):
            self.predictions["full_indices"] = indices
            with self.assertRaisesRegex(AuditError, "full_indices"):
                score_predictions(self.y, self.predictions, self.std)

    def test_future_perfect_endpoint_does_not_hide_bad_horizon(self):
        horizon = 600
        values = self.predictions[f"rolling_{horizon}_predictions"]
        values[:, :-1, 0] += 10
        # The last sample of every forecast remains exact.
        result = score_predictions(self.y, self.predictions, self.std)
        self.assertFalse(result["passed"])
        self.assertEqual(result["rolling"]["600"]["passed_per_sensor"], [False, True])

    def test_rolling_cannot_select_only_favorable_windows(self):
        self.predictions["rolling_300_starts"] = np.array([100])
        with self.assertRaisesRegex(AuditError, "rolling_300_starts"):
            score_predictions(self.y, self.predictions, self.std)

    def test_each_sensor_must_pass_full_rollout(self):
        self.predictions["full_predictions"][:, 1] += 0.7
        result = score_predictions(self.y, self.predictions, self.std)
        self.assertFalse(result["passed"])
        np.testing.assert_allclose(result["full"]["nrmse_fit_std"], [0.0, 0.35])
        self.assertEqual(result["full"]["passed_per_sensor"], [True, False])

    def test_persistence_uses_value_before_forecast_origin(self):
        result = score_predictions(
            self.y, predictions_fixture(self.y, error_fraction=0.79), self.std
        )
        self.assertTrue(result["passed"])
        np.testing.assert_allclose(result["rolling"]["300"]["improvement"], [0.21, 0.21])
        origins = np.arange(100, 701, 100)
        expected = [
            np.sqrt(
                np.mean(
                    [
                        (self.y[t, sensor] - self.y[start - 1, sensor]) ** 2
                        for start in origins
                        for t in range(start, start + 300)
                    ]
                )
            )
            for sensor in (0, 1)
        ]
        np.testing.assert_allclose(result["rolling"]["300"]["persistence_rmse"], expected)

    def test_both_horizons_need_twenty_percent_improvement(self):
        weak = predictions_fixture(self.y, error_fraction=0.9)
        self.predictions["rolling_600_predictions"] = weak["rolling_600_predictions"]
        result = score_predictions(self.y, self.predictions, self.std)
        self.assertFalse(result["passed"])
        self.assertEqual(result["rolling"]["300"]["passed_per_sensor"], [True, True])
        self.assertEqual(result["rolling"]["600"]["passed_per_sensor"], [False, False])

    def test_zero_error_persistence_cannot_claim_improvement(self):
        constant = np.tile([10.0, 20.0], (1000, 1))
        result = score_predictions(constant, predictions_fixture(constant), self.std)
        self.assertFalse(result["passed"])
        self.assertEqual(result["rolling"]["300"]["improvement"], [None, None])

    def test_nonfinite_prediction_and_latent_are_never_repaired(self):
        for key in ("full_predictions", "full_latents", "rolling_300_predictions"):
            with self.subTest(key=key):
                predictions = predictions_fixture(self.y)
                predictions[key].flat[0] = np.inf
                with self.assertRaisesRegex(AuditError, "nonfinite"):
                    score_predictions(self.y, predictions, self.std)

    def test_validation_selection_uses_only_mean_full_nrmse(self):
        self.predictions["full_predictions"] += np.array([0.1, 0.4])
        weak = predictions_fixture(self.y, error_fraction=5)
        for horizon in (300, 600):
            self.predictions[f"rolling_{horizon}_predictions"] = weak[f"rolling_{horizon}_predictions"]
        result = score_predictions(self.y, self.predictions, self.std)
        self.assertAlmostEqual(result["validation_selection_score"], 0.15)

    def test_single_initialization_and_no_teacher_forcing_required(self):
        valid = {"full_encoder_calls": 1, "history_start": 0, "history_end": 100, "teacher_forcing": False, "repairs": False}
        validate_trace(valid)
        for key, value in (("full_encoder_calls", 2), ("history_start", 1), ("history_end", 101), ("teacher_forcing", True), ("repairs", True)):
            with self.subTest(key=key):
                bad = dict(valid, **{key: value})
                with self.assertRaises(AuditError):
                    validate_trace(bad)

    def test_seed_selection_cannot_prefer_test_score(self):
        candidates = [
            {"seed": 0, "status": "completed", "validation_score": 0.2, "test_score": 0.9},
            {"seed": 1, "status": "completed", "validation_score": 0.3, "test_score": 0.1},
            {"seed": 2, "status": "completed", "validation_score": 0.4, "test_score": 0.05},
        ]
        self.assertEqual(select_candidate(candidates, [0, 1, 2])["seed"], 0)
        candidates[2]["status"] = "incomplete"
        with self.assertRaisesRegex(AuditError, "unfinished"):
            select_candidate(candidates, [0, 1, 2])

    def test_training_and_evaluation_contract_are_fixed(self):
        self.assertEqual(CONTRACT.history, 100)
        self.assertEqual(CONTRACT.train_unroll, 200)
        self.assertEqual(CONTRACT.horizons, (300, 600))
        self.assertEqual(CONTRACT.rolling_stride, 100)

    def test_stability_covers_all_six_full_ten_minute_trials(self):
        arrays, report = stability_fixture(self.y)
        computed = score_stability(self.y, arrays, report)
        self.assertTrue(computed["passed"])
        self.assertEqual(len(computed["cases"]), 6)
        self.assertTrue(all(case["samples"] == 6000 for case in computed["cases"].values()))

    def test_stability_last_sample_cannot_escape_empirical_bounds(self):
        arrays, report = stability_fixture(self.y)
        arrays["predictions_constant_100"][-1, 1] = 1000
        report["cases"]["constant_100"].update(within_bounds=False, passed=False)
        report["passed"] = False
        computed = score_stability(self.y, arrays, report)
        self.assertFalse(computed["passed"])

    def test_stability_cannot_weaken_bound_or_omit_high_command(self):
        arrays, report = stability_fixture(self.y)
        report["bounds_high"][0] += 100
        with self.assertRaisesRegex(AuditError, "changed bounds_high"):
            score_stability(self.y, arrays, report)
        arrays, report = stability_fixture(self.y)
        del arrays["commands_constant_100"]
        with self.assertRaisesRegex(AuditError, "missing or unexpected"):
            score_stability(self.y, arrays, report)

    def test_stability_alternating_command_must_switch_every_thirty_seconds(self):
        arrays, report = stability_fixture(self.y)
        arrays["commands_alternating_0_100"][300] = 0
        with self.assertRaisesRegex(AuditError, "wrong command history"):
            score_stability(self.y, arrays, report)

    def test_stability_cannot_use_different_warm_start_or_nonfinite_latent(self):
        arrays, report = stability_fixture(self.y)
        arrays["latents_constant_50"][0, 0] = 1
        with self.assertRaisesRegex(AuditError, "different latent states"):
            score_stability(self.y, arrays, report)
        arrays, report = stability_fixture(self.y)
        arrays["latents_constant_75"][-1, 0] = np.nan
        with self.assertRaisesRegex(AuditError, "nonfinite"):
            score_stability(self.y, arrays, report)


if __name__ == "__main__":
    unittest.main()
