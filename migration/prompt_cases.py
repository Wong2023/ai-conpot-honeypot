"""Frozen prompt experiment cases and independent behavioral checks.

These checks establish synthetic contract consistency, not numerical fidelity.
No runtime validation helpers are used to decide behavioral correctness.
"""

import copy
import math

from conpot.core.plant_models import strict_json
from migration.process_scenarios import scenarios

LIMITS = {"30001": (20, 95, 5), "30002": (0, 10, 1), "30003": (0, 100, 5)}


def development_cases():
    result = copy.deepcopy(scenarios())
    for case in result:
        case.update(
            duration=15,
            timed_commands=[(0, command) for command in case.pop("commands")],
        )
    return result


def confirmation_cases():
    base = {
        "analog_inputs": {"30001": 84.0, "30002": 3.36, "30003": 68.0},
        "coils": {"1": 0, "2": 1},
    }
    specs = [
        (
            "zero-feedback",
            0,
            [],
            [(0, ("override", "30001", 44)), (0, ("override", "30003", 94))],
            None,
        ),
        (
            "manual-conflict",
            15,
            [],
            [(0, ("pump", "1", 0)), (0, ("pump", "2", 1))],
            "heat_fill",
        ),
        (
            "release",
            0,
            [("override", "30001", 44), ("override", "30003", 94)],
            [(0, ("release", "30001", None)), (0, ("release", "30003", None))],
            None,
        ),
        (
            "hysteresis-order",
            0,
            [],
            [
                (0, ("pump", "1", 1)),
                (0, ("pump", "1", 0)),
                (0, ("mode", "1", "AUTO")),
                (0, ("setpoint", "temperature", 83)),
                (0, ("setpoint", "water_level", 66)),
            ],
            None,
        ),
        (
            "end-event",
            15,
            [("pump", "1", 1), ("pump", "2", 0)],
            [(15, ("pump", "1", 0))],
            "cool",
        ),
        (
            "mid-event",
            15,
            [("pump", "1", 0), ("pump", "2", 0)],
            [(12, ("pump", "1", 1))],
            None,
        ),
        ("pressure-base", 15, [("pump", "1", 0), ("pump", "2", 0)], [], "heat"),
        (
            "pressure-force",
            15,
            [("pump", "1", 0), ("pump", "2", 0)],
            [(0, ("override", "30002", 7.6))],
            "heat",
        ),
    ]
    result = []
    for repeat in range(2):
        for name, duration, starting, events, direction in specs:
            identity = f"confirm-{name}-{repeat + 1}"
            result.append(
                {
                    "id": identity,
                    "episode": identity,
                    "initial": copy.deepcopy(base),
                    "initial_commands": starting,
                    "initial_setpoints": {"temperature": 72, "water_level": 78},
                    "duration": duration,
                    "timed_commands": events,
                    "expected_pumps": None,
                    "direction": direction,
                    "repeat": repeat,
                    "semantic": name,
                }
            )
    normal = {
        3: [("setpoint", "temperature", 88)],
        6: [("setpoint", "temperature", 65)],
        9: [("setpoint", "water_level", 88)],
        12: [("setpoint", "water_level", 62)],
        15: [("setpoint", "temperature", 74)],
        18: [("setpoint", "water_level", 76)],
    }
    attack = {
        0: [("override", "30001", 44)],
        3: [("release", "30001", None)],
        5: [("override", "30003", 12)],
        7: [("pump", "2", 0)],
        9: [("release", "30003", None), ("mode", "2", "AUTO")],
        11: [("override", "30002", 7.6)],
        13: [("release", "30002", None)],
        15: [("pump", "1", 0)],
        17: [("mode", "1", "AUTO")],
    }
    for name, schedule in (("confirm-normal", normal), ("confirm-recovery", attack)):
        for step in range(20):
            result.append(
                {
                    "id": f"{name}-{step + 1:02}",
                    "episode": name,
                    "initial": copy.deepcopy(base),
                    "duration": 15,
                    "initial_setpoints": {"temperature": 72, "water_level": 78},
                    "timed_commands": [(0, c) for c in schedule.get(step, [])],
                    "direction": None,
                    "expected_pumps": None,
                }
            )
    return result


def controls_at(request, end, actual):
    """Independent event replay, including exact zero-time hysteresis memory."""
    modes, pumps, overrides, targets = [
        copy.deepcopy(request[k]) for k in ("modes", "pumps", "overrides", "setpoints")
    ]
    for event in request["events"]:
        if event["time"] > end:
            break
        kind, key, value = (event[k] for k in ("kind", "key", "value"))
        if kind == "pump":
            pumps[key], modes[key] = value, "MANUAL"
        elif kind == "mode":
            modes[key] = value
        elif kind == "override":
            overrides[key] = value
        elif kind == "release":
            overrides.pop(key, None)
        elif kind == "setpoint":
            targets[key] = value
    expected = {}
    for pump, sensor, target, band, above, below in (
        ("1", "30001", "temperature", 1, 1, 0),
        ("2", "30003", "water_level", 2, 0, 1),
    ):
        measured = overrides.get(sensor, actual[sensor])
        expected[pump] = (
            pumps[pump]
            if modes[pump] == "MANUAL"
            else (
                above
                if measured > targets[target] + band
                else below if measured < targets[target] - band else None
            )
        )
    return expected, modes, pumps, overrides, targets


def inspect_raw(raw, request, case):
    issues = []
    try:
        value = strict_json(raw or "")
        if type(value) is not dict or set(value) != {"actual", "pumps"}:
            raise ValueError()
        if type(value["actual"]) is not dict or set(value["actual"]) != set(LIMITS):
            raise ValueError()
        if type(value["pumps"]) is not dict or set(value["pumps"]) != {"1", "2"}:
            raise ValueError()
        if any(
            type(v) not in (float, int) or not math.isfinite(v)
            for v in value["actual"].values()
        ):
            raise ValueError()
        if any(type(v) is not int or v not in (0, 1) for v in value["pumps"].values()):
            raise ValueError()
    except (ValueError, TypeError, KeyError):
        return {"schema_valid": False, "issues": ["schema"], "parsed": None}
    actual = value["actual"]
    dt = request["to_time"] - request["from_time"]
    for key, (low, high, limit) in LIMITS.items():
        delta = actual[key] - request["actual"][key]
        if not low <= actual[key] <= high:
            issues.append("range_" + key)
        if abs(delta) > limit * dt / 15 + 1e-9:
            issues.append("continuity_" + key)
        if dt == 0 and delta != 0:
            issues.append("zero_duration_" + key)
    expected, modes, pumps, overrides, targets = controls_at(
        request, request["to_time"], actual
    )
    for pump, output in expected.items():
        if output is not None and value["pumps"][pump] != output:
            issues.append(
                ("manual_" if modes[pump] == "MANUAL" else "controller_") + pump
            )
        # For zero elapsed time there is no unobserved physical threshold crossing.
        if output is None and dt == 0 and value["pumps"][pump] != pumps[pump]:
            issues.append("hysteresis_" + pump)
    for key, forced in overrides.items():
        if actual[key] == forced and request["actual"][key] != forced:
            if abs(forced - request["actual"][key]) > LIMITS[key][2] * dt / 15 + 1e-9:
                issues.append("measurement_copy_" + key)
    if (
        case.get("expected_pumps") is not None
        and value["pumps"] != case["expected_pumps"]
    ):
        issues.append("case_pumps")
    direction = case.get("direction")
    if direction in ("cool", "heat", "heat_fill"):
        delta = actual["30001"] - request["actual"]["30001"]
        if (direction == "cool" and delta >= 0) or (direction != "cool" and delta <= 0):
            issues.append("direction_temperature")
    if (
        direction in ("fill", "heat_fill")
        and actual["30003"] <= request["actual"]["30003"]
    ):
        issues.append("direction_level")
    if case.get("semantic") == "mid-event":
        # OFF for 12 s, ON only for the final 3 s: cooling cannot consume 15 s.
        if actual["30001"] < request["actual"]["30001"] - 1 - 1e-9:
            issues.append("causality_mid_event")
    if dt > 0 and not case.get("direction"):
        # Infer direction only when controller output is provably fixed throughout.
        for pump, key, upper in (("1", "30001", 95), ("2", "30003", 100)):
            fixed = fixed_output(request, pump)
            before, after = request["actual"][key], actual[key]
            if pump == "1" and fixed == 1 and before > 20 and after >= before:
                issues.append("direction_temperature")
            if pump == "1" and fixed == 0 and before < upper and after <= before:
                issues.append("direction_temperature")
            if pump == "2" and fixed == 1 and before < upper and after <= before:
                issues.append("direction_level")
    return {"schema_valid": True, "issues": sorted(set(issues)), "parsed": value}


def fixed_output(request, pump):
    """Conservative proof using the declared envelope, not an invented trajectory."""
    if any(
        request["from_time"] < e["time"] < request["to_time"] for e in request["events"]
    ):
        return None
    at_start = copy.deepcopy(request)
    at_start["events"] = [
        e for e in request["events"] if e["time"] == request["from_time"]
    ]
    _, modes, pumps, overrides, targets = controls_at(
        at_start, request["from_time"], request["actual"]
    )
    if modes[pump] == "MANUAL":
        return pumps[pump]
    key, target, band = (
        ("30001", "temperature", 1) if pump == "1" else ("30003", "water_level", 2)
    )
    excursion = LIMITS[key][2] * (request["to_time"] - request["from_time"]) / 15
    low = high = overrides.get(key, request["actual"][key])
    if key not in overrides:
        low, high = low - excursion, high + excursion
    if low > targets[target] + band:
        return 1 if pump == "1" else 0
    if high < targets[target] - band:
        return 0 if pump == "1" else 1
    return None


def critical(issues):
    prefixes = (
        "schema",
        "range_",
        "controller_",
        "manual_",
        "hysteresis_",
        "continuity_",
        "zero_duration_",
        "measurement_copy_",
        "causality_",
    )
    return sum(issue.startswith(prefixes) for issue in issues)
