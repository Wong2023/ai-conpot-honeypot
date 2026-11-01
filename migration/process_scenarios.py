"""Fresh common behavioral cases, distinct from historical qualification."""


def scenarios():
    base = {
        "analog_inputs": {"30001": 80.0, "30002": 3.2, "30003": 75.0},
        "coils": {"1": 0, "2": 0},
    }
    single = [
        ("idle", [], {"1": 1, "2": 0}, None),
        ("manual-cooling-on", [("pump", "1", 1)], {"1": 1, "2": 0}, "cool"),
        ("manual-cooling-off", [("pump", "1", 0)], {"1": 0, "2": 0}, "heat"),
        ("manual-feed-on", [("pump", "2", 1)], {"1": 1, "2": 1}, "fill"),
        ("manual-feed-off", [("pump", "2", 0)], {"1": 1, "2": 0}, None),
        (
            "temperature-target-high",
            [("setpoint", "temperature", 90.0)],
            {"1": 0, "2": 0},
            "heat",
        ),
        (
            "temperature-target-low",
            [("setpoint", "temperature", 50.0)],
            {"1": 1, "2": 0},
            "cool",
        ),
        (
            "temperature-feedback-low",
            [("override", "30001", 40.0)],
            {"1": 0, "2": 0},
            "heat",
        ),
        (
            "temperature-feedback-high",
            [("override", "30001", 90.0)],
            {"1": 1, "2": 0},
            "cool",
        ),
        ("level-feedback-low", [("override", "30003", 10.0)], {"1": 1, "2": 1}, "fill"),
        ("level-feedback-high", [("override", "30003", 95.0)], {"1": 1, "2": 0}, None),
        ("pressure-report-only", [("override", "30002", 8.0)], {"1": 1, "2": 0}, None),
    ]
    result = [
        {
            "id": name,
            "episode": name,
            "initial": base,
            "commands": commands,
            "expected_pumps": pumps,
            "direction": direction,
        }
        for name, commands, pumps, direction in single
    ]
    for episode, commands in (
        (
            "normal-rollout",
            [
                [],
                [],
                [("setpoint", "water_level", 85.0)],
                [("setpoint", "water_level", 65.0)],
            ],
        ),
        (
            "attack-rollout",
            [
                [("override", "30001", 40.0)],
                [("release", "30001", None)],
                [("override", "30003", 10.0)],
                [("pump", "2", 0)],
            ],
        ),
    ):
        for step, changes in enumerate(commands):
            result.append(
                {
                    "id": f"{episode}-{step + 1}",
                    "episode": episode,
                    "initial": base,
                    "commands": changes,
                    "expected_pumps": None,
                    "direction": None,
                }
            )
    return result


def score(case, request, result):
    """Disclosed behavioral rubric, not measured physical ground truth."""
    from conpot.core.plant_simulation import end_controls

    issues = []
    controls = end_controls(request)
    actual = result["actual"]
    measured = {key: controls["overrides"].get(key, actual[key]) for key in actual}
    for pump, measurement, target, band, reverse in (
        ("1", measured["30001"], controls["setpoints"]["temperature"], 1, False),
        ("2", measured["30003"], controls["setpoints"]["water_level"], 2, True),
    ):
        expected = None
        if controls["modes"][pump] == "MANUAL":
            expected = controls["coils"][pump]
        elif measurement > target + band:
            expected = 0 if reverse else 1
        elif measurement < target - band:
            expected = 1 if reverse else 0
        if expected is not None and result["pumps"][pump] != expected:
            issues.append("controller_" + pump)
    expected = case["expected_pumps"]
    if expected is not None and result["pumps"] != expected:
        issues.append("case_pumps")
    before = request["actual"]
    direction = case["direction"]
    if direction == "cool" and actual["30001"] >= before["30001"]:
        issues.append("cooling_direction")
    if direction == "heat" and actual["30001"] <= before["30001"]:
        issues.append("heating_direction")
    if direction == "fill" and actual["30003"] <= before["30003"]:
        issues.append("filling_direction")
    # Prototype continuity limits at a 15s cadence, frozen before any model call.
    # These are project behavioral criteria, not validated boiler equations.
    for key, limit in (("30001", 5.0), ("30002", 1.0), ("30003", 5.0)):
        if abs(actual[key] - before[key]) > limit:
            issues.append("continuity_" + key)
    return issues
