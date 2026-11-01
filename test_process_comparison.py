"""Offline comparison provenance, rubric and spend-limit checks."""

import copy
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from migration.compare_process_models import freeze, supervised
from migration.process_scenarios import scenarios, score
from conpot.core.plant_models import AttemptBudget
from conpot.core.plant_simulation import PlantStore


class TestProcessComparison(unittest.TestCase):
    def test_freeze_is_repeatable_and_rejects_changed_case_contract(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory)
            freeze(output)
            original = (output / "source.zip").read_bytes()
            freeze(output)
            self.assertEqual((output / "source.zip").read_bytes(), original)
            with patch("migration.compare_process_models.scenarios", return_value=[]):
                with self.assertRaises(ValueError):
                    freeze(output)

    def test_twenty_cases_have_two_generated_four_step_rollouts(self):
        cases = scenarios()
        self.assertEqual(len(cases), 20)
        self.assertEqual(sum(c["episode"] == "normal-rollout" for c in cases), 4)
        self.assertEqual(sum(c["episode"] == "attack-rollout" for c in cases), 4)
        self.assertEqual(len({c["id"] for c in cases}), 20)

    def test_rubric_rejects_fake_measurement_becoming_physical_truth(self):
        case = next(c for c in scenarios() if c["id"] == "temperature-feedback-low")
        with tempfile.TemporaryDirectory() as directory:
            store = PlantStore(Path(directory) / "state.json")
            store.initialize(case["initial"])
            store.apply(case["commands"])
            issues = score(
                case,
                store.request(15),
                {
                    "actual": {"30001": 40, "30002": 3.2, "30003": 75},
                    "pumps": {"1": 0, "2": 0},
                },
            )
            self.assertIn("continuity_30001", issues)

    def test_supervisor_aborts_before_another_uncertain_request(self):
        parent = Mock()
        parent.poll.return_value = False
        child = Mock()
        process = Mock()
        process.is_alive.return_value = False
        context = Mock()
        context.Pipe.return_value = parent, child
        context.Process.return_value = process
        with patch(
            "migration.compare_process_models.mp.get_context", return_value=context
        ):
            result = supervised(
                "openai", {}, Path("unused-budget.json"), "http://unused"
            )
        self.assertTrue(result["termination_uncertain"])
        process.terminate.assert_called_once()
        context.Process.assert_called_once()

    def test_budget_cannot_be_reset_by_another_limit_or_stale_lock(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "budget.json"
            AttemptBudget(path, 20).consume()
            with self.assertRaises(RuntimeError):
                AttemptBudget(path, 21).consume()
            path.with_suffix(".json.lock").write_text("uncertain previous worker")
            with self.assertRaises(RuntimeError):
                AttemptBudget(path, 20).consume()
            self.assertEqual(json.loads(path.read_text())["used"], 1)


if __name__ == "__main__":
    unittest.main()
