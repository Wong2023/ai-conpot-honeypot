"""Strict, dependency-free trajectory contract shared by qualification and playback.

There are deliberately no plant equations or actuator predictions here.
"""

import json
import math
import struct

OFFSETS = (0, 30, 60, 90, 120, 150, 180)
BOUNDS = {"temperature": (20, 95), "pressure": (0, 10), "water_level": (0, 100)}
SENSORS = tuple(BOUNDS)


class Rejection(ValueError):
    pass


def _object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise Rejection("duplicate_key:" + key)
        result[key] = value
    return result


def _constant(value):
    raise Rejection("non_finite:" + value)


def strict_json(text):
    try:
        return json.loads(text, object_pairs_hook=_object, parse_constant=_constant)
    except (ValueError, TypeError, RecursionError) as error:
        raise Rejection(str(error)) from error


def anchor_tolerance(value):
    """Two upward float32 ULPs, including subnormal zero, with a 1e-5 floor."""
    absolute = abs(float(value))
    bits = struct.unpack("!I", struct.pack("!f", absolute))[0]
    rounded = struct.unpack("!f", struct.pack("!I", bits))[0]
    successor = struct.unpack("!f", struct.pack("!I", bits + 1))[0]
    return max(1e-5, 2 * (successor - rounded))


def validate(text, anchor):
    """Reject the whole proposal; only replace its anchor after full validation."""
    plan = strict_json(text)
    if not isinstance(plan, dict) or set(plan) != {"rows", "episode_context"}:
        raise Rejection("top_level_schema")
    rows = plan["rows"]
    if not isinstance(rows, list) or len(rows) != len(OFFSETS):
        raise Rejection("row_count")
    for index, row in enumerate(rows):
        if not isinstance(row, dict) or set(row) != {"offset_s", *SENSORS}:
            raise Rejection(f"row_schema:{index}")
        if type(row["offset_s"]) is not int or row["offset_s"] != OFFSETS[index]:
            raise Rejection(f"offset:{index}")
        for sensor, (lower, upper) in BOUNDS.items():
            value = row[sensor]
            if type(value) not in (int, float) or (
                type(value) is float and not math.isfinite(value)
            ):
                raise Rejection(f"non_numeric_or_non_finite:{index}:{sensor}")
            if not lower <= value <= upper:
                raise Rejection(f"range:{index}:{sensor}")
            if index == 0 and abs(value - anchor[sensor]) > anchor_tolerance(
                anchor[sensor]
            ):
                raise Rejection(f"anchor:{sensor}")
    context = plan["episode_context"]
    if not isinstance(context, dict) or set(context) != {"summary", "history_ids"}:
        raise Rejection("context_schema")
    if (
        not isinstance(context["summary"], str)
        or not 1 <= len(context["summary"]) <= 300
    ):
        raise Rejection("context_summary_length")
    ids = context["history_ids"]
    if (
        not isinstance(ids, list)
        or len(ids) > 15
        or any(not isinstance(value, str) or not 1 <= len(value) <= 64 for value in ids)
    ):
        raise Rejection("context_history_ids")
    for sensor in SENSORS:
        rows[0][sensor] = anchor[sensor]
    return plan


def assess(plan, scenario):
    """Frozen scenario-specific semantics, distinct from structural validity."""
    failures = []
    expected_ids = [entry["id"] for entry in scenario["input"]["history"]]
    if plan["episode_context"]["history_ids"] != expected_ids:
        failures.append("history_ids")
    by_time = {row["offset_s"]: row for row in plan["rows"]}
    for index, rule in enumerate(scenario["expectations"]):
        sensor = rule["sensor"]
        if rule["rule"] == "delta":
            values = [by_time[rule["to_s"]][sensor] - by_time[rule["from_s"]][sensor]]
        elif rule["rule"] == "range":
            values = [
                row[sensor]
                for row in plan["rows"]
                if rule["from_s"] <= row["offset_s"] <= rule["to_s"]
            ]
        else:
            raise ValueError("Unknown frozen rule: " + rule["rule"])
        if not values or any(
            not rule["min"] - 1e-6 <= value <= rule["max"] + 1e-6 for value in values
        ):
            failures.append(f"rule:{index}:{sensor}:{rule['rule']}")
    return failures


def interpolate(plan, elapsed_s):
    """Linear playback only, sampled every two seconds by a future engine tick.

    Expiry is explicit: a caller must hold, never silently extrapolate a trajectory.
    """
    if not math.isfinite(elapsed_s) or not 0 <= elapsed_s <= OFFSETS[-1]:
        raise Rejection("playback_outside_coverage")
    for left, right in zip(plan["rows"], plan["rows"][1:]):
        if elapsed_s <= right["offset_s"]:
            fraction = (elapsed_s - left["offset_s"]) / (
                right["offset_s"] - left["offset_s"]
            )
            return {
                sensor: left[sensor] + fraction * (right[sensor] - left[sensor])
                for sensor in SENSORS
            }
    raise Rejection("missing_playback_interval")


def output_schema(anchor):
    """Constrain generation syntax and exact anchor, never repair a response.

    Future sensor values remain model choices. The independent validator still
    enforces the full contract even if a decoder ignores schema keywords.
    """
    row_schemas = []
    for offset in OFFSETS:
        properties = {"offset_s": {"type": "integer", "const": offset}}
        for sensor, (lower, upper) in BOUNDS.items():
            properties[sensor] = {"type": "number", "minimum": lower, "maximum": upper}
            if offset == 0:
                properties[sensor]["const"] = anchor[sensor]
        row_schemas.append(
            {
                "type": "object",
                "properties": properties,
                "required": list(properties),
                "additionalProperties": False,
            }
        )
    return {
        "type": "object",
        "additionalProperties": False,
        "required": ["rows", "episode_context"],
        "properties": {
            "rows": {
                "type": "array",
                "prefixItems": row_schemas,
                "minItems": 7,
                "maxItems": 7,
            },
            "episode_context": {
                "type": "object",
                "additionalProperties": False,
                "required": ["summary", "history_ids"],
                "properties": {
                    "summary": {"type": "string", "minLength": 1, "maxLength": 300},
                    "history_ids": {
                        "type": "array",
                        "maxItems": 15,
                        "items": {"type": "string", "minLength": 1, "maxLength": 64},
                    },
                },
            },
        },
    }
