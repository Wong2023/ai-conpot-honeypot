"""Numerical contract tests for complete AI transitions (no physics fallback)."""

import unittest
from conpot.core.plant_models import validate_transition, strict_json
from conpot.tests.test_ai_process import transition


class TestPlantPrecision(unittest.TestCase):
    def test_fractional_values_are_retained_without_old_noise_clamp(self):
        result = validate_transition(
            transition(t=73.123456789, p=3.123456789, level=64.123456789)
        )
        self.assertEqual(result["actual"]["30001"], 73.123456789)
        self.assertEqual(result["actual"]["30003"], 64.123456789)

    def test_unknown_keys_missing_outputs_and_boolean_numbers_are_rejected(self):
        for value in (
            transition(t=True),
            {"actual": {}, "pumps": {}},
            {**transition(), "engineer_comment": "unsupported"},
        ):
            with self.subTest(value=value), self.assertRaises(ValueError):
                validate_transition(value)

    def test_nonfinite_duplicate_and_truncated_json_are_not_repaired(self):
        for text in ('{"actual":NaN}', '{"actual":{},"actual":{}}', '{"actual":'):
            with self.subTest(text=text), self.assertRaises(ValueError):
                strict_json(text)
