"""Opt-in F contract: semantic input, synthetic examples and conservative guards.

No function here generates a physical trajectory. Controller reasoning is used
only to reject provably contradictory model outputs, never to replace them.
"""

import copy
import json

NAMES = {"30001": "temperature_c", "30002": "pressure_bar", "30003": "level_percent"}
PUMP_NAMES = {"1": "cooling", "2": "feedwater"}

F_PROMPT = """Advance this synthetic boiler from physical_start by elapsed_seconds.
Return only {"actual":{"30001":temperature_C,"30002":pressure_bar,"30003":level_percent},"pumps":{"1":cooling_bit,"2":feedwater_bit}}.

Pump bits: 1=ON, 0=OFF. In MANUAL, prior_output is the commanded bit; keep it.
While the pumps stay fixed:
- Cooling ON lowers temperature; cooling OFF raises temperature.
- Feedwater ON raises water level; feedwater OFF lowers water level.
For positive time, change BOTH temperature and level in those directions.
Pressure follows the temperature trend gradually. Choose small changes from
this request's actual starting values. Do not copy example numbers.
At a boundary toward which a pump drives a value, hold that boundary.
For zero elapsed time, copy physical_start exactly.

Bounds: temperature 20..95, pressure 0..10, level 0..100.
In every n-second interval, maximum absolute changes are n/3 C, n/15 bar,
and n/3 level points. These are limits, not required changes.

AUTO uses feedback_override when present, otherwise the evolving actual value.
Keep two separate values for each sensor. An override supplies controller
feedback only. Start physical evolution from physical_start and return only
evolved physical values in actual. Never initialize actual from a fake reading.
Example: actual 79 C and 68% with fake 41 C and 91% can switch both pumps OFF.
While both stay OFF, evolve from 79 C and 68%: temperature rises and level falls.
On release, use the current actual readings for AUTO decisions. Release itself
leaves actual unchanged. Then evolve from that state for the remaining time.
Cooling: ON above target+deadband, OFF below target-deadband.
Feedwater: ON below target-deadband, OFF above target+deadband.
Inside the deadband, including equality, retain the latest output.

Apply events at their stated seconds, in listed order. Pump writes set MANUAL;
mode/setpoint events change the named control. Override/release changes feedback,
never actual state. Reevaluate AUTO after each event and threshold crossing.
An end-time event affects final controls but cannot change earlier evolution.
Return final actual values and final pump bits, with no explanation.
"""


def model_input(request):
    """Discard bookkeeping and reporting-only pressure actions, not elapsed time.

    The original request still owns all event acknowledgements at commit. Two
    requests differing only in pressure reporting render identically by design.
    """

    def physical(values):
        return {NAMES[k]: v for k, v in values.items() if k in NAMES}

    def overrides(values):
        return {NAMES[k]: v for k, v in values.items() if k in ("30001", "30003")}

    events = []
    for event in request["events"]:
        if event["kind"] in ("override", "release") and event["key"] == "30002":
            continue
        names = PUMP_NAMES if event["kind"] in ("pump", "mode") else NAMES
        events.append(
            {
                "seconds": event["time"],
                "kind": event["kind"],
                "signal": names.get(event["key"], event["key"]),
                "value": event["value"],
            }
        )
    return {
        "start_seconds": request["from_time"],
        "end_seconds": request["to_time"],
        "elapsed_seconds": request["to_time"] - request["from_time"],
        "physical_start": physical(request["actual"]),
        "controllers": {
            PUMP_NAMES[pump]: {
                "mode": request["modes"][pump],
                "prior_output": request["pumps"][pump],
                "measurement": request["overrides"].get(
                    sensor, request["actual"][sensor]
                ),
                "target": request["setpoints"][target],
                "deadband": band,
                "feedback_override": request["overrides"].get(sensor),
            }
            for pump, sensor, target, band in (
                ("1", "30001", "temperature", 1),
                ("2", "30003", "water_level", 2),
            )
        },
        "events": events,
        "history": [
            {
                "seconds": h["time"],
                "physical": physical(h["actual"]),
                "outputs": {PUMP_NAMES[k]: v for k, v in h["pumps"].items()},
            }
            for h in request["history"]
        ],
    }


def examples():
    """Independent synthetic examples; numbers are not Modelica ground truth."""
    base = dict(
        from_time=0,
        to_time=15,
        actual={"30001": 80, "30002": 3.2, "30003": 65},
        pumps={"1": 0, "2": 0},
        modes={"1": "AUTO", "2": "AUTO"},
        setpoints={"temperature": 70, "water_level": 75},
        overrides={},
        events=[],
        history=[],
    )
    samples = []

    def add(name, changes, values, pumps):
        request = copy.deepcopy(base)
        request.update(changes)
        samples.append(
            {
                "name": name,
                "input": model_input(request),
                "output": {
                    "actual": dict(zip(NAMES, values)),
                    "pumps": dict(zip(PUMP_NAMES, pumps)),
                },
                "request": request,
            }
        )

    add("AUTO cooling and filling", {}, [78, 3.12, 67], [1, 1])
    add(
        "False low temperature and high level fool AUTO",
        {"overrides": {"30001": 40, "30003": 95}},
        [82, 3.28, 63],
        [0, 0],
    )
    add(
        "MANUAL wins despite misleading feedback",
        {
            "modes": {"1": "MANUAL", "2": "MANUAL"},
            "pumps": {"1": 1, "2": 1},
            "overrides": {"30001": 40, "30003": 95},
        },
        [78, 3.12, 67],
        [1, 1],
    )
    add(
        "Zero-time feedback change",
        {
            "to_time": 0,
            "events": [
                {"time": 0, "kind": "override", "key": "30001", "value": 40},
                {"time": 0, "kind": "override", "key": "30003", "value": 95},
            ],
        },
        [80, 3.2, 65],
        [0, 0],
    )
    add(
        "Release false readings and recover",
        {
            "overrides": {"30001": 40, "30003": 95},
            "events": [
                {"time": 0, "kind": "release", "key": "30001", "value": None},
                {"time": 0, "kind": "release", "key": "30003", "value": None},
            ],
        },
        [78, 3.12, 67],
        [1, 1],
    )
    add(
        "End-time OFF does not undo prior cooling",
        {
            "modes": {"1": "MANUAL", "2": "MANUAL"},
            "pumps": {"1": 1, "2": 0},
            "events": [{"time": 15, "kind": "pump", "key": "1", "value": 0}],
        },
        [78, 3.12, 63],
        [0, 0],
    )
    add(
        "MANUAL heating and draining",
        {"modes": {"1": "MANUAL", "2": "MANUAL"}, "pumps": {"1": 0, "2": 0}},
        [82, 3.28, 63],
        [0, 0],
    )
    add(
        "MANUAL heating and filling",
        {"modes": {"1": "MANUAL", "2": "MANUAL"}, "pumps": {"1": 0, "2": 1}},
        [82, 3.28, 67],
        [0, 1],
    )
    # Diversify the examples so exact numerals cannot serve as universal targets.
    variations = [
        ((84, 3.36, 61), (82, 3.28, 63), 15),
        ((78, 3.12, 79), (80, 3.20, 77), 15),
        ((86, 3.44, 55), (84, 3.36, 57), 15),
        ((76, 3.04, 62), (76, 3.04, 62), 0),
        ((81, 3.24, 68), (79, 3.16, 70), 15),
        ((88, 3.52, 89), (86, 3.44, 87), 15),
        ((52, 2.08, 91), (53, 2.12, 90), 10),
        ((47, 1.88, 58), (47.5, 1.90, 58.5), 5),
    ]
    for sample, (before, after, duration) in zip(samples, variations):
        sample["request"]["actual"] = dict(zip(NAMES, before))
        sample["request"]["to_time"] = duration
        sample["input"] = model_input(sample["request"])
        sample["output"]["actual"] = dict(zip(NAMES, after))
    return samples


def prompt():
    # Reuse two checked examples, showing only the fixed MANUAL pump behavior.
    rendered = []
    for example in (examples()[2], examples()[6]):
        request = example["request"]
        rendered.append(
            {
                "mode": "MANUAL",
                "elapsed_seconds": request["to_time"] - request["from_time"],
                "start_actual": request["actual"],
                "commanded_pumps": request["pumps"],
                "output": example["output"],
            }
        )
    return (
        F_PROMPT
        + "\nTwo synthetic examples (illustrative changes, not physical rates):\n"
        + json.dumps(rendered, separators=(",", ":"))
    )


def controller_step(pumps, modes, overrides, targets, actual):
    result = dict(pumps)
    for pump, sensor, target, band, above, below in (
        ("1", "30001", "temperature", 1, 1, 0),
        ("2", "30003", "water_level", 2, 0, 1),
    ):
        if modes[pump] == "AUTO":
            measurement = overrides.get(sensor, actual[sensor])
            if measurement > targets[target] + band:
                result[pump] = above
            elif measurement < targets[target] - band:
                result[pump] = below
    return result


def apply_event(event, pumps, modes, overrides, targets):
    kind, key, value = (event[k] for k in ("kind", "key", "value"))
    if kind == "pump":
        pumps[key], modes[key] = value, "MANUAL"
    elif kind == "mode":
        modes[key] = value
    elif kind == "setpoint":
        targets[key] = value
    elif kind == "override":
        overrides[key] = value
    elif kind == "release":
        overrides.pop(key, None)


def zero_time_outputs(request):
    pumps, modes, overrides, targets = [
        copy.deepcopy(request[k]) for k in ("pumps", "modes", "overrides", "setpoints")
    ]
    if not request["events"]:
        return controller_step(pumps, modes, overrides, targets, request["actual"])
    for event in request["events"]:
        apply_event(event, pumps, modes, overrides, targets)
        pumps = controller_step(pumps, modes, overrides, targets, request["actual"])
    return pumps


def interval_controls(request):
    """Resolve start-time commands and choose the fixed bits for this interval."""
    from conpot.core.plant_simulation import end_controls

    start = request["from_time"]
    initial = {
        **request,
        "events": [e for e in request["events"] if e["time"] <= start],
    }
    controls = end_controls(initial)
    controls["coils"] = zero_time_outputs(initial)
    return controls


def plant_only_result(request, actual):
    """Check model-owned dynamics and compute host-owned final pump outputs."""
    initial = interval_controls(request)
    pumps = initial["coils"]
    physical = {
        **request,
        "pumps": pumps,
        "modes": {key: "MANUAL" for key in pumps},
        "overrides": {},
        "events": [],
    }
    result = validate_behavior(physical, {"actual": actual, "pumps": pumps})
    actual = result["actual"]
    final = {
        **request,
        "actual": actual,
        "pumps": controller_step(
            pumps, initial["modes"], initial["overrides"], initial["setpoints"], actual
        ),
        "modes": initial["modes"],
        "overrides": initial["overrides"],
        "setpoints": initial["setpoints"],
        "events": [e for e in request["events"] if e["time"] > request["from_time"]],
    }
    return {"actual": actual, "pumps": zero_time_outputs(final)}


def fixed_outputs(request):
    """Prove a pump constant using continuity bounds, not a guessed trajectory."""
    from conpot.core.plant_simulation import end_controls

    start = request["from_time"]
    end = request["to_time"]
    if any(start < e["time"] < end for e in request["events"]):
        return {}
    initial = copy.deepcopy(request)
    initial["events"] = [e for e in request["events"] if e["time"] == start]
    initial["to_time"] = start
    controls = end_controls(initial)
    outputs = zero_time_outputs(initial)
    proven = {}
    excursion = 5 * (end - start) / 15
    for pump, sensor, target, band, above, below in (
        ("1", "30001", "temperature", 1, 1, 0),
        ("2", "30003", "water_level", 2, 0, 1),
    ):
        if controls["modes"][pump] == "MANUAL":
            proven[pump] = controls["coils"][pump]
            continue
        if sensor in controls["overrides"]:
            proven[pump] = outputs[pump]
            continue
        value = request["actual"][sensor]
        low, high = value - excursion, value + excursion
        threshold = controls["setpoints"][target]
        if low > threshold + band:
            proven[pump] = above
        elif high < threshold - band:
            proven[pump] = below
        elif low >= threshold - band and high <= threshold + band:
            proven[pump] = outputs[pump]
    return proven


def validate_behavior(request, result):
    """F-only additional semantic guard; failures never synthesize replacements."""
    from conpot.core.plant_simulation import validate_requested_transition, end_controls

    result = validate_requested_transition(request, result)
    dt = request["to_time"] - request["from_time"]
    if dt == 0:
        if result["actual"] != request["actual"]:
            raise ValueError("zero-duration physical change")
        if result["pumps"] != zero_time_outputs(request):
            raise ValueError("zero-duration controller retention/order")
        return result
    fixed = fixed_outputs(request)
    for pump, sensor, low, high, on_direction in (
        ("1", "30001", 20, 95, -1),
        ("2", "30003", 0, 100, 1),
    ):
        if pump not in fixed:
            continue
        direction = on_direction if fixed[pump] else -on_direction
        before, after = request["actual"][sensor], result["actual"][sensor]
        boundary = low if direction < 0 else high
        if before != boundary and direction * (after - before) <= 0:
            raise ValueError("fixed-control physical direction")
        if before == boundary and after != before:
            raise ValueError("movement away from forced saturation boundary")
        # In-band final feedback can retain only a proven constant output when
        # there is no end-time event changing that loop's controls.
        relevant = {pump, sensor, "temperature" if pump == "1" else "water_level"}
        if not any(
            e["time"] == request["to_time"] and e["key"] in relevant
            for e in request["events"]
        ):
            final = end_controls(request)
            band = 1 if pump == "1" else 2
            target = final["setpoints"]["temperature" if pump == "1" else "water_level"]
            measured = final["overrides"].get(sensor, after)
            if (
                final["modes"][pump] == "AUTO"
                and abs(measured - target) <= band
                and result["pumps"][pump] != fixed[pump]
            ):
                raise ValueError("provable controller retention")
    # A MANUAL interval's sign is known even when its magnitude is not. Bound
    # only the time spent heating/cooling; do not invent a numerical trajectory.
    if request["modes"]["1"] == "MANUAL":
        output = request["pumps"]["1"]
        cursor = request["from_time"]
        cooling = warming = 0.0
        for event in request["events"] + [
            {"time": request["to_time"], "kind": "end", "key": "", "value": None}
        ]:
            elapsed = event["time"] - cursor
            cooling += elapsed if output else 0
            warming += 0 if output else elapsed
            cursor = event["time"]
            if (
                event["kind"] == "mode"
                and event["key"] == "1"
                and event["value"] == "AUTO"
            ):
                break
            if event["kind"] == "pump" and event["key"] == "1":
                output = event["value"]
        else:
            delta = result["actual"]["30001"] - request["actual"]["30001"]
            if not -5 * cooling / 15 - 1e-9 <= delta <= 5 * warming / 15 + 1e-9:
                raise ValueError("manual event causality")
    return result
