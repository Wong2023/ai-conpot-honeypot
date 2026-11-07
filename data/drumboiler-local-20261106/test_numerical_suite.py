"""Pre-inference scoring and generated-history checks; no model invocation."""
import copy
import json
import unittest
import numerical_suite as s


class NumericalScoringTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.plan=s.load(s.PRIOR/"cases.json")

    def test_reference_replies_pass_every_case(self):
        cases=self.plan["independent"]+[c for rows in self.plan["rollouts"].values() for c in rows]
        for case in cases:
            with self.subTest(case=case["id"]):
                self.assertTrue(s.numerical_score(case["input"],case["target"],case["target"])["pass"])

    def test_control_and_memory_errors_are_separate(self):
        case=self.plan["independent"][0]
        value=copy.deepcopy(case["target"])
        value["commands"]["heat_MW"]+=1
        score=s.numerical_score(case["input"],case["target"],value)
        self.assertFalse(score["controller_within_screening_limits"])
        self.assertTrue(score["physics_within_screening_limits"])
        self.assertTrue(score["memory_within_screening_limits"])
        value=copy.deepcopy(case["target"])
        value["controller_memory"]["previous_error"]["heat_MW"]+=1
        score=s.numerical_score(case["input"],case["target"],value)
        self.assertTrue(score["controller_within_screening_limits"])
        self.assertFalse(score["memory_within_screening_limits"])

    def test_small_manual_violation_fails_authority_even_inside_numeric_tolerance(self):
        case=next(c for c in self.plan["independent"] if c["category"]=="manual_heat_MW")
        value=copy.deepcopy(case["target"])
        value["commands"]["heat_MW"]+=.001
        score=s.numerical_score(case["input"],case["target"],value)
        self.assertTrue(score["controller_within_screening_limits"])
        self.assertFalse(score["runtime_contract_valid"])
        self.assertFalse(score["pass"])
        self.assertTrue(score["numeric_fields_valid"])

    def test_zero_time_change_fails_even_inside_sensor_tolerance(self):
        case=next(c for c in self.plan["independent"] if c["id"]=="zero_temperature_C")
        value=copy.deepcopy(case["target"])
        value["actual"]["temperature_C"]+=.000001
        score=s.numerical_score(case["input"],case["target"],value)
        self.assertTrue(score["physics_within_screening_limits"])
        self.assertFalse(score["runtime_contract_valid"])
        self.assertFalse(score["pass"])

    def test_generated_history_keeps_state_memory_commands_and_override_schedule(self):
        rows=self.plan["rollouts"]["spoof_recovery_rollout"]
        previous=copy.deepcopy(rows[0]["target"])
        previous["actual"]["water_volume_m3"]+=.2
        previous["controller_memory"]["integral"]["heat_MW"]+=2
        request=s.generated_request(rows[1]["input"],previous)
        self.assertEqual(request["actual_start"],previous["actual"])
        self.assertEqual(request["prior_commands"],previous["commands"])
        self.assertEqual(request["controller_memory"],previous["controller_memory"])
        self.assertEqual(request["overrides"],rows[1]["input"]["overrides"])
        self.assertEqual(request["reported_start"]["water_volume_m3"],previous["actual"]["water_volume_m3"])
        self.assertEqual(request["reported_start"]["temperature_C"],request["overrides"]["temperature_C"])
        self.assertNotEqual(s.expected_control(request)["commands"],rows[1]["target"]["commands"])

    def test_malformed_and_nonfinite_replies_are_retained_as_failures(self):
        case=self.plan["independent"][0]
        self.assertFalse(s.numerical_score(case["input"],case["target"],"{broken")["json_valid"])
        value=copy.deepcopy(case["target"])
        value["actual"]["pressure_bar"]=float("nan")
        self.assertFalse(s.numerical_score(case["input"],case["target"],value)["numeric_fields_valid"])


if __name__=="__main__":
    unittest.main(verbosity=2)
