"""Independent contract checks for the isolated model qualification gate.

These fixtures are synthetic and are not qualification evaluation scenarios.
"""

import copy
import json
import math
import unittest

from qualification.contract import (
    Rejection,
    anchor_tolerance,
    assess,
    interpolate,
    output_schema,
    strict_json,
    validate,
)

ANCHOR = {"temperature": 64.0, "pressure": 4.0, "water_level": 50.0}


def proposal():
    return {
        "rows": [
            {
                "offset_s": offset,
                "temperature": temperature,
                "pressure": pressure,
                "water_level": level,
            }
            for offset, temperature, pressure, level in (
                (0, 64, 4, 50),
                (30, 58, 5, 55),
                (60, 70, 3, 45),
                (90, 64, 4, 50),
                (120, 76, 6, 60),
                (150, 70, 5, 55),
                (180, 64, 4, 50),
            )
        ],
        "episode_context": {
            "summary": "Synthetic contract fixture.",
            "history_ids": [],
        },
    }


class StrictJsonTests(unittest.TestCase):
    def test_accepts_one_json_document_with_whitespace(self):
        self.assertEqual(strict_json(' \n {"a": [1, 2]} \t'), {"a": [1, 2]})

    def test_malformed_truncated_or_extra_text_rejected(self):
        for text in (
            "",
            "{",
            '{"a":',
            '{"a": 1,}',
            "{} {}",
            "```json\n{}\n```",
            "{} explanation",
        ):
            with self.subTest(text=text), self.assertRaises(Rejection):
                strict_json(text)

    def test_duplicate_keys_rejected_at_every_depth(self):
        for text in ('{"rows": [], "rows": []}', '{"outer": {"x": 1, "x": 2}}'):
            with (
                self.subTest(text=text),
                self.assertRaisesRegex(Rejection, "duplicate_key"),
            ):
                strict_json(text)

    def test_nonfinite_json_constants_rejected(self):
        for value in ("NaN", "Infinity", "-Infinity"):
            with (
                self.subTest(value=value),
                self.assertRaisesRegex(Rejection, "non_finite"),
            ):
                strict_json('{"value": ' + value + "}")

    def test_excessive_nesting_wrong_schema_rejected_without_crashing(self):
        with self.assertRaises(Rejection):
            validate("[" * 2000 + "0" + "]" * 2000, ANCHOR)


class ValidationTests(unittest.TestCase):
    def assert_rejected(self, value, reason=None):
        if reason:
            with self.assertRaisesRegex(Rejection, reason):
                validate(json.dumps(value), ANCHOR)
        else:
            with self.assertRaises(Rejection):
                validate(json.dumps(value), ANCHOR)

    def test_valid_complete_plan(self):
        actual = validate(json.dumps(proposal()), ANCHOR)
        self.assertEqual(actual, proposal())

    def test_top_level_schema_is_exact(self):
        for value in (
            None,
            [],
            1,
            "plan",
            {"rows": []},
            dict(proposal(), cooling_pump=True),
        ):
            with self.subTest(value=value):
                self.assert_rejected(value, "top_level_schema")

    def test_seven_rows_are_required(self):
        for rows in (
            None,
            {},
            proposal()["rows"][:-1],
            proposal()["rows"] + [proposal()["rows"][-1]],
        ):
            candidate = proposal()
            candidate["rows"] = rows
            with self.subTest(rows=rows):
                self.assert_rejected(candidate, "row_count")

    def test_each_row_requires_only_sensor_values_and_offset(self):
        for row in (
            None,
            [0, 64, 4, 50],
            {"offset_s": 30},
            dict(proposal()["rows"][1], feed_pump=1),
        ):
            candidate = proposal()
            candidate["rows"][1] = row
            with self.subTest(row=row):
                self.assert_rejected(candidate, "row_schema")

    def test_offsets_must_be_exact_ordered_integers(self):
        for index, offset in ((0, False), (0, 0.0), (1, "30"), (1, 60), (6, 181)):
            candidate = proposal()
            candidate["rows"][index]["offset_s"] = offset
            with self.subTest(index=index, offset=offset):
                self.assert_rejected(candidate, "offset")

    def test_sensor_values_reject_bool_string_null_and_containers(self):
        for value in (True, False, "58", None, [], {}):
            candidate = proposal()
            candidate["rows"][1]["temperature"] = value
            with self.subTest(value=value):
                self.assert_rejected(candidate, "non_numeric")

    def test_nonfinite_sensor_values_rejected(self):
        for value in (float("nan"), float("inf"), -float("inf")):
            candidate = proposal()
            candidate["rows"][1]["pressure"] = value
            with self.subTest(value=value):
                self.assert_rejected(candidate)

    def test_exponent_overflow_rejected(self):
        raw = json.dumps(proposal()).replace('"pressure": 5', '"pressure": 1e999', 1)
        with self.assertRaises(Rejection):
            validate(raw, ANCHOR)

    def test_arbitrarily_large_json_integer_rejected_without_crashing(self):
        candidate = proposal()
        candidate["rows"][1]["temperature"] = 10**400
        self.assert_rejected(candidate)

    def test_all_sensor_bounds_are_inclusive(self):
        candidate = proposal()
        candidate["rows"][1].update(temperature=20, pressure=0, water_level=0)
        candidate["rows"][2].update(temperature=95, pressure=10, water_level=100)
        self.assertEqual(validate(json.dumps(candidate), ANCHOR), candidate)

    def test_values_just_outside_each_bound_reject_whole_plan(self):
        for sensor, low, high in (
            ("temperature", 20, 95),
            ("pressure", 0, 10),
            ("water_level", 0, 100),
        ):
            for value in (
                math.nextafter(low, -math.inf),
                math.nextafter(high, math.inf),
            ):
                candidate = proposal()
                candidate["rows"][-1][sensor] = value
                with self.subTest(sensor=sensor, value=value):
                    self.assert_rejected(candidate, "range")

    def test_context_keys_are_exact(self):
        for context in (
            None,
            "text",
            {},
            {"summary": "x", "history_ids": [], "controls": {}},
        ):
            candidate = proposal()
            candidate["episode_context"] = context
            with self.subTest(context=context):
                self.assert_rejected(candidate, "context_schema")

    def test_context_summary_length_and_type(self):
        for summary in ("", "x" * 301, None, 3, []):
            candidate = proposal()
            candidate["episode_context"]["summary"] = summary
            with self.subTest(summary=summary):
                self.assert_rejected(candidate, "context_summary_length")
        for summary in ("x", "x" * 300):
            candidate = proposal()
            candidate["episode_context"]["summary"] = summary
            self.assertEqual(validate(json.dumps(candidate), ANCHOR), candidate)

    def test_history_ids_bounds_and_types(self):
        for ids in (None, "a", [1], [True], [""], ["x" * 65], ["x"] * 16):
            candidate = proposal()
            candidate["episode_context"]["history_ids"] = ids
            with self.subTest(ids=ids):
                self.assert_rejected(candidate, "context_history_ids")
        candidate = proposal()
        candidate["episode_context"]["history_ids"] = ["x" * 64] * 15
        self.assertEqual(validate(json.dumps(candidate), ANCHOR), candidate)


class AnchorTests(unittest.TestCase):
    def test_tolerance_floor_and_float32_spacing(self):
        self.assertEqual(anchor_tolerance(0), 1e-5)
        self.assertEqual(anchor_tolerance(4), 1e-5)
        self.assertEqual(anchor_tolerance(64), 2**-16)
        self.assertEqual(anchor_tolerance(95), 2**-16)

    def test_float32_tolerance_boundary_accepted_and_anchor_restored(self):
        for direction in (-1, 1):
            candidate = proposal()
            candidate["rows"][0]["temperature"] = 64 + direction * (2**-16)
            actual = validate(json.dumps(candidate), ANCHOR)
            self.assertEqual(actual["rows"][0]["temperature"], 64.0)
            self.assertEqual(actual["rows"][1:], candidate["rows"][1:])

    def test_float32_tolerance_just_exceeded_is_rejected(self):
        for direction in (-1, 1):
            boundary = 64 + direction * (2**-16)
            candidate = proposal()
            candidate["rows"][0]["temperature"] = math.nextafter(
                boundary, direction * math.inf
            )
            with (
                self.subTest(direction=direction),
                self.assertRaisesRegex(Rejection, "anchor:temperature"),
            ):
                validate(json.dumps(candidate), ANCHOR)

    def test_tolerance_floor_used_for_small_pressure(self):
        anchor = dict(ANCHOR, pressure=0.0)
        candidate = proposal()
        candidate["rows"][0]["pressure"] = 1e-5
        self.assertEqual(
            validate(json.dumps(candidate), anchor)["rows"][0]["pressure"], 0.0
        )
        candidate["rows"][0]["pressure"] = math.nextafter(1e-5, math.inf)
        with self.assertRaisesRegex(Rejection, "anchor:pressure"):
            validate(json.dumps(candidate), anchor)

    def test_exact_non_float32_anchor_retained_for_every_sensor(self):
        anchor = {
            "temperature": 64.123456789,
            "pressure": 4.123456789,
            "water_level": 50.123456789,
        }
        candidate = proposal()
        for sensor, value in anchor.items():
            candidate["rows"][0][sensor] = value + 0.000001
        original = copy.deepcopy(anchor)
        actual = validate(json.dumps(candidate), anchor)
        self.assertEqual(
            {sensor: actual["rows"][0][sensor] for sensor in anchor}, anchor
        )
        self.assertEqual(anchor, original)

    def test_later_invalid_row_does_not_mutate_supplied_anchor(self):
        original = copy.deepcopy(ANCHOR)
        candidate = proposal()
        candidate["rows"][0]["temperature"] += 0.000001
        candidate["rows"][-1]["water_level"] = 101
        with self.assertRaises(Rejection):
            validate(json.dumps(candidate), ANCHOR)
        self.assertEqual(ANCHOR, original)


class OutputSchemaTests(unittest.TestCase):
    def test_schema_requires_exact_seven_rows_and_fixed_offsets(self):
        schema = output_schema(ANCHOR)
        rows = schema["properties"]["rows"]
        self.assertEqual(rows["type"], "array")
        self.assertEqual(rows["minItems"], 7)
        self.assertEqual(rows["maxItems"], 7)
        self.assertNotIn("items", rows)
        self.assertEqual(len(rows["prefixItems"]), 7)
        offsets = [row["properties"]["offset_s"] for row in rows["prefixItems"]]
        self.assertEqual(
            offsets,
            [
                {"type": "integer", "const": offset}
                for offset in (0, 30, 60, 90, 120, 150, 180)
            ],
        )

    def test_anchor_constants_preserve_exact_input_precision(self):
        anchor = {
            "temperature": 64.123456789,
            "pressure": 4.123456789,
            "water_level": 50.123456789,
        }
        first = output_schema(anchor)["properties"]["rows"]["prefixItems"][0]
        for sensor, value in anchor.items():
            with self.subTest(sensor=sensor):
                self.assertEqual(first["properties"][sensor]["const"], value)
        self.assertEqual(anchor["temperature"], 64.123456789)

    def test_future_values_have_only_contract_bounds_and_are_not_constant(self):
        expected = {
            "temperature": (20, 95),
            "pressure": (0, 10),
            "water_level": (0, 100),
        }
        future = output_schema(ANCHOR)["properties"]["rows"]["prefixItems"][1:]
        for index, row in enumerate(future, 1):
            for sensor, (lower, upper) in expected.items():
                with self.subTest(row=index, sensor=sensor):
                    self.assertEqual(
                        row["properties"][sensor],
                        {"type": "number", "minimum": lower, "maximum": upper},
                    )

    def test_extra_fields_and_model_owned_pumps_are_excluded_everywhere(self):
        schema = output_schema(ANCHOR)
        self.assertEqual(set(schema["properties"]), {"rows", "episode_context"})
        self.assertEqual(set(schema["required"]), {"rows", "episode_context"})
        self.assertIs(schema["additionalProperties"], False)
        for row in schema["properties"]["rows"]["prefixItems"]:
            self.assertEqual(
                set(row["properties"]),
                {"offset_s", "temperature", "pressure", "water_level"},
            )
            self.assertEqual(set(row["required"]), set(row["properties"]))
            self.assertIs(row["additionalProperties"], False)
        context = schema["properties"]["episode_context"]
        self.assertEqual(set(context["properties"]), {"summary", "history_ids"})
        self.assertEqual(set(context["required"]), {"summary", "history_ids"})
        self.assertIs(context["additionalProperties"], False)

    def test_episode_context_is_bounded_without_supplying_history_answers(self):
        context = output_schema(ANCHOR)["properties"]["episode_context"]["properties"]
        self.assertEqual(
            context["summary"], {"type": "string", "minLength": 1, "maxLength": 300}
        )
        self.assertEqual(
            context["history_ids"],
            {
                "type": "array",
                "maxItems": 15,
                "items": {"type": "string", "minLength": 1, "maxLength": 64},
            },
        )

    def test_schema_uses_only_sensor_anchor_and_does_not_leak_expectations(self):
        ordinary = output_schema(ANCHOR)
        with_extra_metadata = dict(
            ANCHOR,
            expectations=[{"min": 42, "max": 43}],
            mandatory=True,
            history_ids=["hidden-evaluator-answer"],
        )
        self.assertEqual(output_schema(with_extra_metadata), ordinary)
        serialized = json.dumps(ordinary)
        self.assertNotIn("expectations", serialized)
        self.assertNotIn("hidden-evaluator-answer", serialized)
        self.assertNotIn("mandatory", serialized)

    def test_new_schema_instances_do_not_share_mutable_constraints(self):
        first = output_schema(ANCHOR)
        first["properties"]["rows"]["prefixItems"][1]["properties"]["pressure"][
            "minimum"
        ] = 9
        second = output_schema(ANCHOR)
        self.assertEqual(
            second["properties"]["rows"]["prefixItems"][1]["properties"]["pressure"][
                "minimum"
            ],
            0,
        )
        self.assertEqual(
            second["properties"]["rows"]["prefixItems"][2]["properties"]["pressure"][
                "minimum"
            ],
            0,
        )


class PlaybackTests(unittest.TestCase):
    def test_two_second_playback_covers_all_intervals_and_exact_knots(self):
        plan = validate(json.dumps(proposal()), ANCHOR)
        for elapsed in range(0, 181, 2):
            state = interpolate(plan, elapsed)
            # This oracle uses interval indexes and distances, not the production
            # scan/fraction implementation; the deliberately alternating rows
            # detect accidental extrapolation from the first interval.
            interval = min(elapsed // 30, 5)
            start = plan["rows"][interval]
            finish = plan["rows"][interval + 1]
            distance = elapsed - interval * 30
            for sensor in ("temperature", "pressure", "water_level"):
                expected = (
                    start[sensor] * (30 - distance) + finish[sensor] * distance
                ) / 30
                with self.subTest(elapsed=elapsed, sensor=sensor):
                    self.assertAlmostEqual(state[sensor], expected, places=12)
        for row in plan["rows"]:
            self.assertEqual(
                interpolate(plan, row["offset_s"]), {key: row[key] for key in ANCHOR}
            )

    def test_arbitrary_write_time_materialization_is_linear(self):
        self.assertEqual(
            interpolate(proposal(), 15),
            {"temperature": 61, "pressure": 4.5, "water_level": 52.5},
        )
        self.assertAlmostEqual(interpolate(proposal(), 0.5)["temperature"], 63.9)

    def test_no_extrapolation_or_nonfinite_playback(self):
        for elapsed in (-0.00001, 180.00001, -math.inf, math.inf, math.nan):
            with (
                self.subTest(elapsed=elapsed),
                self.assertRaisesRegex(Rejection, "outside_coverage"),
            ):
                interpolate(proposal(), elapsed)

    def test_playback_does_not_change_plan(self):
        plan = proposal()
        before = copy.deepcopy(plan)
        interpolate(plan, 79)
        self.assertEqual(plan, before)


class AssessmentTests(unittest.TestCase):
    def scenario(self, rules=(), ids=()):
        return {
            "input": {"history": [{"id": value} for value in ids]},
            "expectations": list(rules),
        }

    def test_exact_history_ids_are_required_in_order(self):
        scenario = self.scenario(ids=("write-1", "write-2"))
        for ids in (
            [],
            ["write-2", "write-1"],
            ["write-1"],
            ["write-1", "write-2", "invented"],
            ["write-1", "write-1"],
        ):
            plan = proposal()
            plan["episode_context"]["history_ids"] = ids
            with self.subTest(ids=ids):
                self.assertEqual(assess(plan, scenario), ["history_ids"])
        plan["episode_context"]["history_ids"] = ["write-1", "write-2"]
        self.assertEqual(assess(plan, scenario), [])

    def test_history_mismatch_is_semantic_not_structural(self):
        plan = validate(json.dumps(proposal()), ANCHOR)
        self.assertEqual(
            assess(plan, self.scenario(ids=("missing-action",))), ["history_ids"]
        )

    def test_delta_rules_use_requested_interval_and_inclusive_limits(self):
        rules = [
            {
                "rule": "delta",
                "sensor": "temperature",
                "from_s": 30,
                "to_s": 60,
                "min": 12,
                "max": 12,
            }
        ]
        self.assertEqual(assess(proposal(), self.scenario(rules)), [])
        rules[0]["max"] = 11.9
        self.assertEqual(
            assess(proposal(), self.scenario(rules)), ["rule:0:temperature:delta"]
        )

    def test_range_rule_checks_each_row_in_its_inclusive_window(self):
        rules = [
            {
                "rule": "range",
                "sensor": "pressure",
                "from_s": 30,
                "to_s": 90,
                "min": 3,
                "max": 5,
            }
        ]
        self.assertEqual(assess(proposal(), self.scenario(rules)), [])
        rules[0]["min"] = 3.1
        self.assertEqual(
            assess(proposal(), self.scenario(rules)), ["rule:0:pressure:range"]
        )
        rules[0].update(from_s=1, to_s=29)
        self.assertEqual(
            assess(proposal(), self.scenario(rules)), ["rule:0:pressure:range"]
        )

    def test_multiple_failures_retained_without_hiding_history_mismatch(self):
        rules = [
            {
                "rule": "delta",
                "sensor": "temperature",
                "from_s": 0,
                "to_s": 30,
                "min": 0,
                "max": 1,
            },
            {
                "rule": "range",
                "sensor": "water_level",
                "from_s": 0,
                "to_s": 180,
                "min": 49,
                "max": 51,
            },
        ]
        self.assertEqual(
            assess(proposal(), self.scenario(rules, ("a",))),
            ["history_ids", "rule:0:temperature:delta", "rule:1:water_level:range"],
        )

    def test_unknown_frozen_rule_is_configuration_error(self):
        rules = [{"rule": "unknown", "sensor": "pressure"}]
        with self.assertRaisesRegex(ValueError, "Unknown frozen rule"):
            assess(proposal(), self.scenario(rules))


if __name__ == "__main__":
    unittest.main()
