"""Portable schema and prompt, shared by export and the opt-in Conpot profile."""

import json
import math

PROFILE = "drumboiler-joint-v1"
SENSORS = ("temperature_C", "pressure_bar", "water_volume_m3", "steam_flow_kg_s")
ACTUATORS = ("feedwater_kg_s", "heat_MW", "steam_valve_fraction")
TARGETS = ("water_volume_m3", "pressure_bar", "steam_flow_kg_s")
ACTUAL_BOUNDS = ((100.0, 360.0), (1.0, 200.0), (15.0, 90.0), (0.0, 400.0))
REPORTED_BOUNDS = ((20.0, 400.0), (0.0, 200.0), (0.0, 100.0), (0.0, 400.0))
COMMAND_BOUNDS = ((0.0, 400.0), (200.0, 440.0), (0.5, 1.0))
TARGET_BOUNDS = ((58.0, 76.0), (75.0, 110.0), (130.0, 190.0))
KP = (10.0, 2.0, 0.0015)
KI = (10.0 / 120.0, 0.005, 0.00002)
DECISION_PERIOD = 15.0
SYSTEM_PROMPT = """You control and simulate the specified synthetic drum boiler.
Return only one JSON object with exactly commands, actual, and controller_memory.
Use the reported feedback for AUTO decisions: water volume controls feedwater,
pressure controls heat, and steam flow controls valve opening. Temperature is
reporting-only. MANUAL uses the corresponding manual_commands value exactly.
Choose the effective commands at start_seconds, hold them for elapsed_seconds,
and predict actual readings at the interval end BEFORE any later command.
Evolve from actual_start, never replace actual values with sensor overrides.
The interval contains no internal control event. Report controller memory just
after this interval's starting decision, with last_decision_seconds=start_seconds.
Do not invent extra keys, explanations, resets, future events or missing values.
Numeric keys and units are those in the input. Use the learned sampled controller
and physical behavior; actuator limits are feedwater 0..400 kg/s, heat 200..440 MW,
valve 0.5..1. The next interval starts from your predicted state and memory."""


def finite(value, bounds=None):
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not math.isfinite(value)
    ):
        raise ValueError("expected a finite number")
    if bounds is not None and not bounds[0] <= value <= bounds[1]:
        raise ValueError("value outside profile bounds")
    return float(value)


def numeric_mapping(value, keys, bounds=None):
    if not isinstance(value, dict) or set(value) != set(keys):
        raise ValueError("incomplete or unknown numeric fields")
    return {
        key: finite(value[key], None if bounds is None else bounds[i])
        for i, key in enumerate(keys)
    }


def memory(value):
    if not isinstance(value, dict) or set(value) != {
        "integral",
        "previous_error",
        "previous_auto",
        "last_decision_seconds",
    }:
        raise ValueError("invalid controller memory")
    result = {
        "integral": numeric_mapping(value["integral"], ACTUATORS),
        "previous_error": numeric_mapping(value["previous_error"], ACTUATORS),
        "last_decision_seconds": finite(value["last_decision_seconds"]),
    }
    flags = value["previous_auto"]
    if (
        not isinstance(flags, dict)
        or set(flags) != set(ACTUATORS)
        or any(type(v) is not bool for v in flags.values())
    ):
        raise ValueError("invalid controller mode memory")
    if any(abs(v) > 10000 for v in result["integral"].values()) or any(
        abs(v) > 1000 for v in result["previous_error"].values()
    ):
        raise ValueError("controller memory outside supported envelope")
    result["previous_auto"] = dict(flags)
    return result


def validate_input(value):
    keys = {
        "profile",
        "start_seconds",
        "elapsed_seconds",
        "actual_start",
        "reported_start",
        "overrides",
        "modes",
        "setpoints",
        "manual_commands",
        "prior_commands",
        "controller_memory",
    }
    if not isinstance(value, dict) or set(value) != keys or value["profile"] != PROFILE:
        raise ValueError("invalid drum boiler request schema")
    start = finite(value["start_seconds"], (0, 1e12))
    duration = finite(value["elapsed_seconds"], (0, DECISION_PERIOD + 1e-6))
    actual = numeric_mapping(value["actual_start"], SENSORS, ACTUAL_BOUNDS)
    reported = numeric_mapping(value["reported_start"], SENSORS, REPORTED_BOUNDS)
    modes = value["modes"]
    if (
        not isinstance(modes, dict)
        or set(modes) != set(ACTUATORS)
        or any(v not in {"AUTO", "MANUAL"} for v in modes.values())
    ):
        raise ValueError("invalid actuator modes")
    overrides = value["overrides"]
    if not isinstance(overrides, dict) or set(overrides) - set(SENSORS):
        raise ValueError("invalid measurement overrides")
    for key, number in overrides.items():
        finite(number, REPORTED_BOUNDS[SENSORS.index(key)])
    if any(abs(reported[k] - overrides.get(k, actual[k])) > 1e-7 for k in SENSORS):
        raise ValueError("reported measurements disagree with overrides")
    numeric_mapping(value["setpoints"], TARGETS, TARGET_BOUNDS)
    numeric_mapping(value["manual_commands"], ACTUATORS, COMMAND_BOUNDS)
    numeric_mapping(value["prior_commands"], ACTUATORS, COMMAND_BOUNDS)
    state = memory(value["controller_memory"])
    if not 0 <= start - state["last_decision_seconds"] <= DECISION_PERIOD + 1e-6:
        raise ValueError("controller memory time is inconsistent")
    return value


def validate_result(request, value):
    validate_input(request)
    if not isinstance(value, dict) or set(value) != {
        "commands",
        "actual",
        "controller_memory",
    }:
        raise ValueError("invalid joint model output schema")
    commands = numeric_mapping(value["commands"], ACTUATORS, COMMAND_BOUNDS)
    actual = numeric_mapping(value["actual"], SENSORS, ACTUAL_BOUNDS)
    state = memory(value["controller_memory"])
    if abs(state["last_decision_seconds"] - request["start_seconds"]) > 1e-7:
        raise ValueError("incorrect output memory time")
    for key in ACTUATORS:
        if state["previous_auto"][key] != (request["modes"][key] == "AUTO"):
            raise ValueError("incorrect output mode memory")
        if (
            request["modes"][key] == "MANUAL"
            and abs(commands[key] - request["manual_commands"][key]) > 1e-7
        ):
            raise ValueError("model contradicted MANUAL command")
    if request["elapsed_seconds"] == 0:
        for key in SENSORS[:3]:
            if abs(actual[key] - request["actual_start"][key]) > 1e-7:
                raise ValueError("instantaneous continuous physical change")
    return {"commands": commands, "actual": actual, "controller_memory": state}


def compact(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)


def render_prompt(value):
    validate_input(value)
    return SYSTEM_PROMPT + "\n\nINPUT_JSON\n" + compact(value) + "\n\nOUTPUT_JSON\n"


def profile_document():
    return {
        "profile": PROFILE,
        "sensors": {
            key: {
                "unit": ("degC", "bar", "m3", "kg/s")[i],
                "actual_bounds": ACTUAL_BOUNDS[i],
                "reported_bounds": REPORTED_BOUNDS[i],
            }
            for i, key in enumerate(SENSORS)
        },
        "actuators": {
            key: {
                "bounds": COMMAND_BOUNDS[i],
                "feedback": TARGETS[i],
                "kp": KP[i],
                "ki": KI[i],
            }
            for i, key in enumerate(ACTUATORS)
        },
        "setpoint_bounds": dict(zip(TARGETS, TARGET_BOUNDS)),
        "nominal_interval_seconds": DECISION_PERIOD,
        "temperature_meaning": "evaporator.T minus 273.15, not stock steam-port T_S",
        "temperature_feedback": "reporting-only",
        "controller": "PI with previous-error integration, conditional anti-windup, and bumpless MANUAL-to-AUTO transfer",
        "memory_time": "output memory is immediately after the start decision; integrate the held previous error at the following decision",
        "output_time": "actual is at interval end before the next command; steam flow is algebraic",
        "physics": "MSL 4.0.0 EquilibriumDrumBoiler, V_t=100m3, m_D=300000kg, cp_D=500J/kg/K; feed h=500000J/kg, sink p=50000Pa",
        "status": "candidate until reference qualification report passes",
    }
