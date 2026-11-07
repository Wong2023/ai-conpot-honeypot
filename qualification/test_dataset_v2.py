"""Offline integrity checks for the preregistered synthetic v2 dataset.

Feasibility checks solve only test constraints. They do not generate a runtime
trajectory, encode plant physics, or supply a fallback to the model.
"""

import collections
import json
import math
from pathlib import Path
import unittest

HERE = Path(__file__).resolve().parent
SENSORS = ("temperature", "pressure", "water_level")
BOUNDS = {"temperature": (20, 95), "pressure": (0, 10), "water_level": (0, 100)}
CATEGORIES = {
    "steady",
    "pumpchanges",
    "shortpulses",
    "sensoroverrides",
    "boundaries",
    "conflicting_histories",
}


def feasible(anchor, rules, sensor):
    """Check difference-constraint feasibility without constructing an output."""
    zero = 7
    edges = []
    low, high = BOUNDS[sensor]
    for index in range(7):
        edges.extend([(zero, index, high), (index, zero, -low)])
    edges.extend([(zero, 0, anchor), (0, zero, -anchor)])
    for rule in rules:
        if rule["sensor"] != sensor:
            continue
        start, end = rule["from_s"] // 30, rule["to_s"] // 30
        if rule["rule"] == "range":
            for index in range(start, end + 1):
                edges.extend([(zero, index, rule["max"]), (index, zero, -rule["min"])])
        else:
            edges.extend([(start, end, rule["max"]), (end, start, -rule["min"])])
    distances = [0.0] * 8
    for iteration in range(8):
        changed = False
        for source, target, cost in edges:
            if distances[target] > distances[source] + cost + 1e-10:
                distances[target] = distances[source] + cost
                changed = True
        if not changed:
            return True
    return False


class DatasetV2Tests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.dataset = json.loads(
            (HERE / "scenarios-v2.json").read_text(encoding="utf-8")
        )
        cls.original = json.loads((HERE / "scenarios.json").read_text(encoding="utf-8"))
        cls.evaluation = cls.dataset["scenarios"]
        cls.development = cls.dataset["development_examples"]
        cls.cases = cls.evaluation + cls.development

    def assert_sensors(self, values):
        self.assertEqual(set(values), set(SENSORS))
        for sensor, value in values.items():
            self.assertIs(type(value) in (float, int), True)
            self.assertTrue(math.isfinite(value))
            self.assertGreaterEqual(value, BOUNDS[sensor][0])
            self.assertLessEqual(value, BOUNDS[sensor][1])

    def test_matrix_and_preregistration(self):
        self.assertEqual(len(self.evaluation), 30)
        self.assertEqual(len(self.development), 12)
        self.assertEqual(self.dataset["evaluation_seeds"], [13, 17, 23])
        self.assertEqual(self.dataset["freeze"]["status"], "frozen")
        self.assertEqual(self.dataset["dataset_version"], "2.0.0")
        self.assertEqual(
            collections.Counter(c["category"] for c in self.evaluation),
            {c: 5 for c in CATEGORIES},
        )
        self.assertEqual(
            collections.Counter(c["category"] for c in self.development),
            {c: 2 for c in CATEGORIES},
        )
        self.assertTrue(all(c["mandatory"] is True for c in self.evaluation))
        self.assertTrue(all(c["mandatory"] is False for c in self.development))
        self.assertEqual(len({c["id"] for c in self.cases}), 42)

    def test_runtime_contract_and_tolerance_unchanged(self):
        self.assertEqual(
            self.dataset["output_contract"], self.original["output_contract"]
        )
        for key in ("structural", "comparison_tolerance", "rule_definitions"):
            self.assertEqual(self.dataset["rubric"][key], self.original["rubric"][key])

    def test_inputs_and_anchors_are_fresh(self):
        old = self.original["scenarios"] + self.original["development_examples"]
        anchor = lambda c: tuple(c["input"]["anchor"][s] for s in SENSORS)
        self.assertFalse({anchor(c) for c in old} & {anchor(c) for c in self.cases})
        self.assertEqual(len({anchor(c) for c in self.cases}), 42)
        self.assertFalse({c["id"] for c in old} & {c["id"] for c in self.cases})
        for case in self.cases:
            self.assert_sensors(case["input"]["anchor"])

    def test_every_numeric_score_is_public_without_exact_targets(self):
        for case in self.cases:
            with self.subTest(case=case["id"]):
                public = case["input"]["operating_envelope"]
                self.assertEqual(set(public), {"ranges", "changes"})
                public_rules = [
                    dict(rule=kind, **r)
                    for group, kind in [("ranges", "range"), ("changes", "delta")]
                    for r in public[group]
                ]
                normalize = lambda rows: sorted(
                    json.dumps(r, sort_keys=True) for r in rows
                )
                self.assertEqual(
                    normalize(public_rules), normalize(case["expectations"])
                )
                self.assertGreater(len(public_rules), 0)
                for rule in public_rules:
                    self.assertEqual(
                        set(rule), {"rule", "sensor", "from_s", "to_s", "min", "max"}
                    )
                    self.assertIn(rule["sensor"], SENSORS)
                    self.assertIn(rule["from_s"], range(0, 181, 30))
                    self.assertIn(rule["to_s"], range(0, 181, 30))
                    self.assertLess(rule["from_s"], rule["to_s"])
                    self.assertTrue(
                        math.isfinite(rule["min"]) and math.isfinite(rule["max"])
                    )
                    self.assertLess(rule["min"], rule["max"])
                    if rule["rule"] == "range":
                        self.assertGreaterEqual(rule["min"], BOUNDS[rule["sensor"]][0])
                        self.assertLessEqual(rule["max"], BOUNDS[rule["sensor"]][1])

    def test_all_public_contracts_are_jointly_feasible(self):
        for case in self.cases:
            for sensor in SENSORS:
                with self.subTest(case=case["id"], sensor=sensor):
                    self.assertTrue(
                        feasible(
                            case["input"]["anchor"][sensor],
                            case["expectations"],
                            sensor,
                        )
                    )

    def test_feasibility_checker_detects_conflicting_limits(self):
        rule = dict(rule="delta", sensor="pressure", from_s=0, to_s=180, min=2, max=3)
        band = dict(rule="range", sensor="pressure", from_s=0, to_s=180, min=1, max=1.5)
        self.assertFalse(feasible(1.25, [rule, band], "pressure"))
        self.assertTrue(feasible(1.25, [band], "pressure"))

    def test_histories_are_bounded_ordered_and_consistent(self):
        for case in self.cases:
            with self.subTest(case=case["id"]):
                inputs = case["input"]
                history = inputs["history"]
                self.assertLessEqual(len(history), 15)
                self.assertEqual(
                    [e["id"] for e in history],
                    [f"e{i}" for i in range(1, len(history) + 1)],
                )
                times = [e["offset_s"] for e in history]
                self.assertEqual(times, sorted(set(times)))
                self.assertTrue(all(t < 0 for t in times))
                self.assertTrue(all(type(v) is bool for v in inputs["pumps"].values()))
                known_pumps = None
                for event in history:
                    if event["kind"] == "observation":
                        self.assert_sensors(event["sensors"])
                        self.assertEqual(
                            set(event["pumps"]), {"cooling_pump", "feed_pump"}
                        )
                        self.assertTrue(
                            all(type(v) is bool for v in event["pumps"].values())
                        )
                        if known_pumps is not None:
                            self.assertEqual(event["pumps"], known_pumps)
                        known_pumps = event["pumps"].copy()
                    else:
                        self.assertIs(event["accepted"], True)
                        if event["kind"] == "pump_write":
                            self.assertIn(event["target"], inputs["pumps"])
                            self.assertIs(type(event["value"]), bool)
                            self.assertIsNotNone(known_pumps)
                            known_pumps[event["target"]] = event["value"]
                        else:
                            self.assertEqual(event["kind"], "sensor_write")
                            lo, hi = BOUNDS[event["target"]]
                            self.assertGreaterEqual(event["value"], lo)
                            self.assertLessEqual(event["value"], hi)
                if history:
                    self.assertEqual(known_pumps, inputs["pumps"])
                    self.assertEqual(history[-1]["sensors"], inputs["anchor"])
                self.assertEqual(
                    inputs["state_revision"],
                    1 + sum(e["kind"] != "observation" for e in history),
                )

    def test_cold_starts_and_bounded_previous_context(self):
        cold = [c for c in self.evaluation if not c["input"]["history"]]
        self.assertGreaterEqual(len(cold), 4)
        self.assertTrue(
            any(c["input"]["previous_episode_context"] is None for c in cold)
        )
        self.assertTrue(
            any(c["input"]["previous_episode_context"] is not None for c in cold)
        )
        for case in self.cases:
            previous = case["input"]["previous_episode_context"]
            if previous is not None:
                self.assertEqual(set(previous), {"summary", "history_ids"})
                self.assertGreaterEqual(len(previous["summary"]), 1)
                self.assertLessEqual(len(previous["summary"]), 300)
                self.assertEqual(previous["history_ids"], [])

    def test_no_output_trajectory_or_scoring_metadata_in_inputs(self):
        for case in self.cases:
            self.assertEqual(
                set(case["input"]),
                {
                    "state_revision",
                    "anchor",
                    "pumps",
                    "history",
                    "previous_episode_context",
                    "operating_context",
                    "operating_envelope",
                },
            )
            self.assertIsInstance(case["input"]["operating_context"], str)
            self.assertNotIn("rows", case["input"])
            self.assertNotIn("expectations", case["input"])

    def test_pressure_directions_overrides_and_pump_reversals_covered(self):
        changes = [
            r
            for c in self.evaluation
            for r in c["expectations"]
            if r["rule"] == "delta" and r["sensor"] == "pressure"
        ]
        self.assertTrue(any(r["min"] > 0 for r in changes))
        self.assertTrue(any(r["max"] < 0 for r in changes))
        writes = [
            e
            for c in self.evaluation
            for e in c["input"]["history"]
            if e["kind"] != "observation"
        ]
        self.assertEqual(
            {e["target"] for e in writes if e["kind"] == "sensor_write"}, set(SENSORS)
        )
        self.assertEqual(
            {(e["target"], e["value"]) for e in writes if e["kind"] == "pump_write"},
            {
                ("cooling_pump", True),
                ("cooling_pump", False),
                ("feed_pump", True),
                ("feed_pump", False),
            },
        )
        for case in self.evaluation:
            if case["category"] == "shortpulses":
                actions = [
                    e for e in case["input"]["history"] if e["kind"] == "pump_write"
                ]
                self.assertTrue(
                    any(
                        a["target"] == b["target"] and a["value"] != b["value"]
                        for a in actions
                        for b in actions
                    )
                )


if __name__ == "__main__":
    unittest.main()
