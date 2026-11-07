"""Numerical fixtures exercise causal execution and actual qualification gates."""

from pathlib import Path
from types import SimpleNamespace
import json
import tempfile
import unittest
from unittest.mock import patch

import numpy as np

from qualification.modelica_subnet_v1.baselines import (
    LinearARX,
    fit_arx,
    fit_baselines,
    normalization_arrays,
    persistence_predict,
)
from qualification.modelica_subnet_v1.evaluation import (
    RolloutFailure,
    evaluate,
    first_peak_index,
    forecast_gates,
    paired_response,
    recovery_time,
    rollout_predictions,
)

NORM = {
    "u_mean": [360.0, 0.9],
    "u_std": [40.0, 0.1],
    "y_mean": [90.0, 67.0],
    "y_std": [10.0, 1.0],
}


def episode(name="fit_1", partition="fit", n=600, start=310):
    u = np.tile([360.0, 0.9], (n, 1))
    u[100:200, 0] = 400
    u[200:300, 0] = 320
    u[350:450, 1] = 1.0
    u[450:550, 1] = 0.8
    y = np.empty((n, 2))
    y[0] = [90.0, 67.0]
    for k in range(n - 1):
        y[k + 1] = y[k] + [(u[k, 0] - 360) * 0.0125, (u[k, 1] - 0.9) * 0.2]
    return SimpleNamespace(
        id=name,
        partition=partition,
        family="mixed",
        group=name,
        time=np.arange(n) * 2.0,
        u=u,
        y=y,
        score_start=start,
        metadata={"kind": "mixed"},
    )


def perfect_arx():
    weights = np.array([[1, 0], [0, 1], [0.05, 0], [0, 0.02], [0, 0]], dtype=float)
    return LinearARX(1, 0, weights, NORM)


def config(**overrides):
    values = dict(
        history=300,
        nx=4,
        dt=2.0,
        horizons=(30, 90),
        max_full_nrmse=0.30,
        max_rmse=(2.0, 0.5),
        persistence_ratio=0.8,
        persistence_floor=(0.05, 0.01),
        baseline_orders=(1,),
        ridge_penalties=(1e-8,),
        require_full_panel=False,
    )
    values.update(overrides)
    return SimpleNamespace(**values)


class ExactTorchProcess:
    """A fixed numerical fixture, not a trained model or boiler implementation."""

    def __init__(self):
        self.encoder_calls = 0
        self.transitions = 0

    def eval(self):
        return self

    def encoder(self, upast, ypast):
        import torch

        self.encoder_calls += 1
        delta = torch.stack(
            ((upast[:, -1, 0] - 360) * 0.0125, (upast[:, -1, 1] - 0.9) * 0.2), dim=1
        )
        return torch.cat(
            (ypast[:, -1] + delta, ypast.new_zeros((len(ypast), 2))), dim=1
        )

    def h(self, state):
        return state[:, :2]

    def f(self, state, command):
        import torch

        self.transitions += 1
        delta = torch.stack(
            ((command[:, 0] - 360) * 0.0125, (command[:, 1] - 0.9) * 0.2), dim=1
        )
        return state + torch.cat((delta, state.new_zeros((len(state), 2))), dim=1)


class BaselineTests(unittest.TestCase):
    def test_arx_uses_own_outputs_and_previous_applied_command(self):
        ep = episode()
        predicted = perfect_arx().predict(ep, 310, 250)
        np.testing.assert_allclose(predicted, ep.y[310:560], atol=1e-10)
        ep.y[310:] = [1.0, 1.0]
        np.testing.assert_array_equal(perfect_arx().predict(ep, 310, 250), predicted)

    def test_persistence_is_last_observation_not_forecast_origin(self):
        ep = episode()
        ep.y[310] = [1, 1]
        expected = ep.y[309].copy()
        np.testing.assert_array_equal(
            persistence_predict(ep, 310, 10), np.tile(expected, (10, 1))
        )

    def test_fit_refuses_development_and_test_leakage(self):
        for partition in ("dev", "final"):
            with self.assertRaises(ValueError):
                fit_arx([episode(partition=partition)], NORM, 1, 1e-6)

    def test_fitted_arx_learns_a_causal_linear_fixture(self):
        ep = episode()
        fitted = fit_arx([ep], NORM, 1, 1e-9)
        np.testing.assert_allclose(
            fitted.predict(ep, 310, 250), ep.y[310:560], atol=0.002
        )
        restored = LinearARX.from_dict(fitted.to_dict())
        np.testing.assert_array_equal(
            restored.predict(ep, 310, 250), fitted.predict(ep, 310, 250)
        )

    def test_selection_requires_held_out_development_groups(self):
        fit, dev = episode(), episode("dev_1", "dev")
        selected, report = fit_baselines([fit], [dev], NORM, config())
        self.assertTrue(report["available"])
        self.assertEqual(selected.order, 1)
        dev.group = fit.group
        with self.assertRaises(ValueError):
            fit_baselines([fit], [dev], NORM, config())

    def test_unstable_candidate_is_rejected_without_repairs(self):
        bad = perfect_arx()
        bad.coefficients[0, 0] = 2.0
        bad.coefficients[-1, 0] = 0.01
        with patch(
            "qualification.modelica_subnet_v1.baselines.fit_arx", return_value=bad
        ):
            selected, report = fit_baselines(
                [episode()], [episode("dev", "dev")], NORM, config()
            )
        self.assertIsNone(selected)
        self.assertFalse(report["available"])
        self.assertIn("reference domain", report["candidates"][0]["failure"])

    def test_bad_normalization_is_rejected(self):
        for key, value in (
            ("u_std", [0, 1]),
            ("y_mean", [1]),
            ("y_std", [1, float("nan")]),
        ):
            with self.assertRaises(ValueError):
                normalization_arrays({**NORM, key: value})


class QualificationMetricTests(unittest.TestCase):
    def test_zero_persistence_error_uses_absolute_gate_not_undefined_ratio(self):
        scored = forecast_gates([0.01, 0.001], [0, 0], [0.02, 0.002], config())
        self.assertTrue(scored["passed"])
        self.assertEqual(scored["ratio_eligible"], [False, False])
        self.assertEqual(scored["persistence_ratio"], [None, None])
        self.assertFalse(
            forecast_gates([0.06, 0.001], [0, 0], [0.1, 0.1], config())["passed"]
        )

    def test_linear_reference_remains_a_real_gate(self):
        scored = forecast_gates([0.01, 0.001], [1, 1], [0.001, 0.0001], config())
        self.assertTrue(all(scored["persistence_pass"]))
        self.assertFalse(any(scored["linear_pass"]))
        self.assertFalse(scored["passed"])

    def test_peak_tie_uses_earliest_99_percent_sample(self):
        self.assertEqual(first_peak_index([0, 0.99, 1, 1]), 1)
        self.assertEqual(first_peak_index([0, -0.99, -1]), 1)

    def test_recovery_requires_120_seconds_including_both_endpoints(self):
        self.assertIsNone(recovery_time(np.zeros(60), 0, 0.1, 2))
        self.assertEqual(recovery_time(np.zeros(61), 0, 0.1, 2), 0)
        value = np.r_[1.0, np.zeros(61)]
        self.assertEqual(recovery_time(value, 0, 0.1, 2), 2)

    def test_perfect_paired_response_passes_but_wrong_sign_fails(self):
        t = np.arange(1801) * 2.0
        effect = np.where(
            t < 600, t / 600, np.where(t < 1800, 1, np.exp(-(t - 1800) / 100))
        )
        reference = effect[:, None] * [2.0, 0.5]
        good = paired_response(reference, reference, 900)
        self.assertTrue(good["passed"])
        self.assertEqual(good["outputs"][0]["recovery_status"], "observed")
        self.assertFalse(paired_response(reference, -reference, 900)["passed"])
        delayed = np.roll(reference, 150, axis=0)
        delayed[:150] = 0
        self.assertFalse(paired_response(reference, delayed, 900)["passed"])

    def test_censored_reference_is_not_a_recovery_pass(self):
        reference = np.ones((1801, 2)) * [2.0, 0.5]
        predicted = reference.copy()
        predicted[900:] = 0
        scored = paired_response(reference, predicted, 900)
        self.assertFalse(scored["passed"])
        self.assertEqual(scored["outputs"][0]["recovery_status"], "reference_censored")
        self.assertFalse(scored["outputs"][0]["recovery_timing_pass"])

    def test_small_effect_absolute_gate_catches_hallucinated_later_transient(self):
        reference = np.zeros((1801, 2))
        predicted = reference.copy()
        predicted[300, 1] = 0.2
        scored = paired_response(reference, predicted, 900)
        self.assertFalse(scored["passed"])
        self.assertEqual(scored["outputs"][1]["effect_error_at_reference_peak"], 0)
        self.assertEqual(scored["outputs"][1]["effect_error_used_for_gate"], 0.2)


class AutonomousEvaluatorTests(unittest.TestCase):
    def test_rollout_initializes_once_and_never_reads_future_y(self):
        ep = episode()
        model = ExactTorchProcess()
        predicted = rollout_predictions(model, ep, 310, 200, config())
        self.assertEqual(model.encoder_calls, 1)
        self.assertEqual(model.transitions, 199)
        np.testing.assert_allclose(predicted, ep.y[310:510], atol=0.001)
        ep.y[310:] = [1, 1]
        np.testing.assert_array_equal(
            rollout_predictions(ExactTorchProcess(), ep, 310, 200, config()), predicted
        )

    def test_one_output_does_not_advance_the_state(self):
        model = ExactTorchProcess()
        rollout_predictions(model, episode(), 310, 1, config())
        self.assertEqual(model.transitions, 0)

    def test_domain_failure_returns_auditable_prefix_without_clipping(self):
        class Invalid(ExactTorchProcess):
            def h(self, state):
                return super().h(state) * 100

        with self.assertRaises(RolloutFailure) as caught:
            rollout_predictions(Invalid(), episode(), 310, 10, config())
        self.assertEqual(caught.exception.offset, 0)
        self.assertGreater(caught.exception.predictions[0, 0], 220)

    def test_saved_prediction_arrays_can_recompute_full_metrics(self):
        ep = episode("dev_1", "dev")
        with tempfile.TemporaryDirectory() as directory:
            scored = evaluate(
                ExactTorchProcess(),
                [ep],
                NORM,
                perfect_arx(),
                config(),
                output_dir=directory,
            )
            with np.load(
                Path(directory) / "predictions.npz", allow_pickle=False
            ) as arrays:
                predicted = arrays[ep.id + "__full"]
                indices = arrays[ep.id + "__indices"]
                error = np.sqrt(np.mean((predicted - ep.y[indices]) ** 2, axis=0))
            np.testing.assert_allclose(error, scored["episodes"][ep.id]["rmse"])
            self.assertEqual(scored["score_worst"], scored["worst_gate_ratio"])
            with self.assertRaises(FileExistsError):
                evaluate(
                    ExactTorchProcess(),
                    [ep],
                    NORM,
                    perfect_arx(),
                    config(),
                    output_dir=directory,
                )

    def test_missing_required_panel_cannot_qualify(self):
        scored = evaluate(
            ExactTorchProcess(),
            [episode("dev", "dev")],
            NORM,
            perfect_arx(),
            config(require_full_panel=True),
        )
        self.assertFalse(scored["passed"])
        self.assertFalse(scored["gates"]["paired_panel_coverage"])

    def test_evaluation_refuses_partition_mixing(self):
        with self.assertRaises(ValueError):
            evaluate(
                ExactTorchProcess(),
                [episode(), episode("final", "final")],
                NORM,
                perfect_arx(),
                config(),
            )

    def test_exported_predictor_receives_budget_and_resource_guards(self):
        class Expiring:
            def __init__(self):
                self.calls = 0

            def check(self):
                self.calls += 1
                if self.calls >= 2:
                    raise TimeoutError("fixture deadline")

        class Exported:
            def predict(self, ep, start, steps, deadline=None, guard=None):
                self.deadline, self.guard = deadline, guard
                deadline.check()
                return np.tile([90, 67], (steps, 1))

        deadline, exported = Expiring(), Exported()
        with self.assertRaises(TimeoutError):
            rollout_predictions(
                exported, episode(), 310, 10, config(), deadline=deadline
            )
        self.assertIs(exported.deadline, deadline)

    def test_all_failed_rollouts_save_explicit_failure_without_json_infinity(self):
        class Invalid(ExactTorchProcess):
            def h(self, state):
                return super().h(state) * 100

        ep = episode("dev_failed", "dev")
        with tempfile.TemporaryDirectory() as directory:
            scored = evaluate(
                Invalid(), [ep], NORM, perfect_arx(), config(), output_dir=directory
            )
            self.assertFalse(scored["passed"])
            self.assertIsNone(scored["mean_nrmse"])
            self.assertTrue(np.isfinite(scored["worst_gate_ratio"]))
            saved = json.loads((Path(directory) / "evaluation.json").read_text())
            self.assertIn("failure", saved["episodes"][ep.id])
            with np.load(
                Path(directory) / "predictions.npz", allow_pickle=False
            ) as arrays:
                self.assertGreater(arrays[ep.id + "__failed_prefix"][0, 0], 220)


if __name__ == "__main__":
    unittest.main()
