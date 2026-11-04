"""Predeclared API qualification scenarios and an independent raw-output rubric.

The rubric does not call runtime validators or produce replacement trajectories.
Exact pump labels are limited to zero-time or provably fixed-control cases.
"""

import copy
import json
import math

RUBRIC_VERSION = "api-boiler-behavior-1"
LIMITS = {"30001": (20, 95, 5), "30002": (0, 10, 1), "30003": (0, 100, 5)}


def independent_cases(split):
    if split not in ("development", "confirmation"):
        raise ValueError("unknown split")
    offset = 0 if split == "development" else 1.7
    cases = []

    def add(
        name,
        *,
        actual=None,
        pumps=(0, 0),
        auto=True,
        overrides=None,
        events=(),
        dt=15,
        targets=(70, 75),
    ):
        values = actual or (82.6 + offset, 3.31 + offset / 25, 63.2 + offset)
        request = {
            "from_time": 0,
            "to_time": dt,
            "actual": dict(zip(LIMITS, values)),
            "reported": dict(zip(LIMITS, values)),
            "pumps": dict(zip(("1", "2"), pumps)),
            "modes": {p: "AUTO" if auto else "MANUAL" for p in ("1", "2")},
            "setpoints": dict(zip(("temperature", "water_level"), targets)),
            "overrides": overrides or {},
            "history": [],
            "backend_state": None,
            "events": [
                {"time": t, "kind": kind, "key": key, "value": value, "revision": i + 1}
                for i, (t, kind, key, value) in enumerate(events)
            ],
            "revision": len(events),
        }
        request["reported"].update(request["overrides"])
        cases.append({"id": name, "request": request, "split": split})

    add("manual-cool-fill", auto=False, pumps=(1, 1))
    add("manual-heat-drain", auto=False, pumps=(0, 0))
    add("manual-heat-fill", auto=False, pumps=(0, 1), dt=10)
    add("manual-cool-drain", auto=False, pumps=(1, 0), dt=5)
    add("auto-hot-low")
    add("auto-cold-high", actual=(46.3 + offset, 1.92, 90.4 - offset), pumps=(1, 1))
    add("false-cold-high", overrides={"30001": 38 + offset, "30003": 94 - offset})
    add(
        "false-hot-low",
        actual=(46.3 + offset, 1.92, 90.4 - offset),
        overrides={"30001": 88 - offset, "30003": 35 + offset},
    )
    add(
        "zero-sensor-overrides",
        dt=0,
        events=((0, "override", "30001", 39), (0, "override", "30003", 96)),
    )
    add(
        "zero-setpoints",
        dt=0,
        events=((0, "setpoint", "temperature", 90), (0, "setpoint", "water_level", 30)),
    )
    add(
        "zero-manual-precedence",
        dt=0,
        events=((0, "pump", "1", 0), (0, "pump", "2", 0)),
    )
    add(
        "zero-release",
        dt=0,
        overrides={"30001": 38, "30003": 95},
        events=((0, "release", "30001", None), (0, "release", "30003", None)),
    )
    add(
        "zero-equality-retention",
        dt=0,
        actual=(71 + offset, 2.84, 73 + offset),
        targets=(70 + offset, 75 + offset),
        pumps=(1, 0),
    )
    add(
        "zero-equal-time-order",
        dt=0,
        actual=(80 + offset, 3.2, 75),
        events=(
            (0, "setpoint", "temperature", 70 + offset),
            (0, "setpoint", "temperature", 85 + offset),
            (0, "setpoint", "temperature", 79 + offset),
        ),
    )
    add(
        "end-time-cooling-off", auto=False, pumps=(1, 1), events=((15, "pump", "1", 0),)
    )
    add("end-time-feed-off", auto=False, pumps=(1, 1), events=((15, "pump", "2", 0),))
    add(
        "pressure-reporting-only",
        auto=False,
        pumps=(0, 1),
        events=((0, "override", "30002", 8.7),),
    )
    add(
        "release-positive-duration",
        dt=5,
        overrides={"30001": 38, "30003": 95},
        events=((0, "release", "30001", None), (0, "release", "30003", None)),
    )
    add("saturation-boundaries", actual=(20, 0.8, 100), auto=False, pumps=(1, 1))
    add("late-cooling-start", auto=False, pumps=(0, 1), events=((12, "pump", "1", 1),))
    return cases


def _apply(event, outputs, modes, overrides, targets):
    name, key, value = event["kind"], event["key"], event["value"]
    if name == "pump":
        outputs[key], modes[key] = value, "MANUAL"
    elif name == "mode":
        modes[key] = value
    elif name == "setpoint":
        targets[key] = value
    elif name == "override":
        overrides[key] = value
    elif name == "release":
        overrides.pop(key, None)


def _decision(pump, measured, target, previous):
    if pump == "1":
        return 1 if measured > target + 1 else 0 if measured < target - 1 else previous
    return 1 if measured < target - 2 else 0 if measured > target + 2 else previous


def _zero(request):
    outputs, modes, overrides, targets = [
        copy.deepcopy(request[k]) for k in ("pumps", "modes", "overrides", "setpoints")
    ]
    steps = request["events"] or [None]
    for event in steps:
        if event:
            _apply(event, outputs, modes, overrides, targets)
        for pump, sensor, target in (
            ("1", "30001", "temperature"),
            ("2", "30003", "water_level"),
        ):
            if modes[pump] == "AUTO":
                outputs[pump] = _decision(
                    pump,
                    overrides.get(sensor, request["actual"][sensor]),
                    targets[target],
                    outputs[pump],
                )
    return outputs


def _uniform(request):
    """Independently prove only what the rate envelope makes unambiguous."""
    start, end = request["from_time"], request["to_time"]
    if any(start < e["time"] < end for e in request["events"]):
        return {}
    reduced = copy.deepcopy(request)
    reduced["events"] = [e for e in request["events"] if e["time"] == start]
    initial = _zero(reduced)
    outputs, modes, overrides, targets = [
        copy.deepcopy(request[k]) for k in ("pumps", "modes", "overrides", "setpoints")
    ]
    for e in reduced["events"]:
        _apply(e, outputs, modes, overrides, targets)
    result = {}
    for pump, sensor, target, band in (
        ("1", "30001", "temperature", 1),
        ("2", "30003", "water_level", 2),
    ):
        if modes[pump] == "MANUAL":
            result[pump] = outputs[pump]
        elif sensor in overrides:
            result[pump] = initial[pump]
        else:
            delta = 5 * (end - start) / 15
            lo = request["actual"][sensor] - delta
            hi = request["actual"][sensor] + delta
            if lo > targets[target] + band:
                result[pump] = int(pump == "1")
            elif hi < targets[target] - band:
                result[pump] = int(pump == "2")
            elif targets[target] - band <= lo <= hi <= targets[target] + band:
                result[pump] = initial[pump]
    return result


def inspect_raw(request, raw):
    issues = []

    def unique(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("duplicate")
            result[key] = value
        return result

    try:
        value = json.loads(raw or "", object_pairs_hook=unique)
        assert set(value) == {"actual", "pumps"}
        assert set(value["actual"]) == set(LIMITS) and set(value["pumps"]) == {"1", "2"}
        assert all(
            type(v) in (float, int) and math.isfinite(v)
            for v in value["actual"].values()
        )
        assert all(type(v) is int and v in (0, 1) for v in value["pumps"].values())
    except (ValueError, TypeError, AssertionError, KeyError):
        return {"schema_valid": False, "issues": ["schema"], "parsed": None}
    dt = request["to_time"] - request["from_time"]
    actual = value["actual"]
    for sensor, (low, high, ceiling) in LIMITS.items():
        if not low <= actual[sensor] <= high:
            issues.append("bounds:" + sensor)
        if abs(actual[sensor] - request["actual"][sensor]) > ceiling * dt / 15 + 1e-9:
            issues.append("continuity:" + sensor)
    if dt == 0:
        if actual != request["actual"]:
            issues.append("zero_time_physics")
        if value["pumps"] != _zero(request):
            issues.append("zero_time_control")
    else:
        outputs, modes, overrides, targets = [
            copy.deepcopy(request[k])
            for k in ("pumps", "modes", "overrides", "setpoints")
        ]
        for event in request["events"]:
            _apply(event, outputs, modes, overrides, targets)
        uniform = _uniform(request)
        for pump, sensor, target, band in (
            ("1", "30001", "temperature", 1),
            ("2", "30003", "water_level", 2),
        ):
            measured = overrides.get(sensor, actual[sensor])
            expected = (
                outputs[pump]
                if modes[pump] == "MANUAL"
                else _decision(pump, measured, targets[target], None)
            )
            if expected is not None and value["pumps"][pump] != expected:
                issues.append("controller:" + pump)
            if pump in uniform:
                direction = (-1 if pump == "1" else 1) * (1 if uniform[pump] else -1)
                boundary = LIMITS[sensor][0 if direction < 0 else 1]
                before, after = request["actual"][sensor], actual[sensor]
                if (before != boundary and direction * (after - before) <= 0) or (
                    before == boundary and after != before
                ):
                    issues.append("direction:" + sensor)
                relevant = {pump, sensor, target}
                if expected is None and not any(
                    e["time"] == request["to_time"] and e["key"] in relevant
                    for e in request["events"]
                ):
                    if value["pumps"][pump] != uniform[pump]:
                        issues.append("retention:" + pump)
        # Under MANUAL, a late cooling start has only its own interval in which
        # to cool. Do not assume how much heating preceded it.
        if request["modes"]["1"] == "MANUAL":
            previous = request["pumps"]["1"]
            cursor = request["from_time"]
            warming = cooling = 0
            valid = True
            for e in request["events"] + [
                {"time": request["to_time"], "kind": "end", "key": "", "value": None}
            ]:
                elapsed = e["time"] - cursor
                cooling += elapsed if previous else 0
                warming += 0 if previous else elapsed
                cursor = e["time"]
                if e["kind"] == "mode" and e["key"] == "1" and e["value"] == "AUTO":
                    valid = False
                if e["kind"] == "pump" and e["key"] == "1":
                    previous = e["value"]
            delta = actual["30001"] - request["actual"]["30001"]
            if (
                valid
                and not -5 * cooling / 15 - 1e-9 <= delta <= 5 * warming / 15 + 1e-9
            ):
                issues.append("event_causality")
    return {"schema_valid": True, "issues": sorted(set(issues)), "parsed": value}


def rollout_commands(kind, step):
    if kind == "normal":
        return []
    return {
        4: [("override", "30001", 37), ("override", "30003", 94)],
        8: [("pump", "1", 1), ("pump", "2", 1)],
        11: [
            ("release", "30001", None),
            ("release", "30003", None),
            ("mode", "1", "AUTO"),
            ("mode", "2", "AUTO"),
        ],
        14: [("pump", "1", 0), ("pump", "2", 0)],
        17: [("mode", "1", "AUTO"), ("mode", "2", "AUTO")],
    }.get(step, [])
