"""Opt-in synthetic boiler prompts; no learned or numerical physics is added."""

import copy
import json

VARIANTS = ("A", "B", "C", "D")
REPAIR_VARIANT = "E"
SUPPORTED_VARIANTS = VARIANTS + (REPAIR_VARIANT, "F", "G")
ORDERED_PROMPT = """Advance the actual synthetic boiler and PLC from from_time to to_time.
The actual state has NOT already advanced. Times are seconds.

SIGNALS: actual 30001=temperature degC [20,95], 30002=pressure bar [0,10],
30003=water level percent [0,100]. Pump 1 cools; pump 2 feeds water.

START: actual, reported, modes, setpoints, pumps and overrides are the snapshot
BEFORE the listed events. Input pumps are previous outputs, not fixed AUTO
commands. reported is only the starting measurement. history is past context,
not new events. Start the physical trajectory from actual, never reported.

PROCEDURE:
1. Replay events by time, preserving supplied order at equal times. Evolve only
the interval BEFORE each event with the controls effective during that interval.
Apply from_time events before any evolution.
2. pump sets that output and latches MANUAL; mode changes mode; setpoint changes
only the desired target; override changes only measured feedback; release removes
the override. None of these instantly changes actual state.
3. For each controller decision, measurement=active override if present, otherwise
the evolving actual value. Re-evaluate AUTO after events and as feedback evolves.
4. Evolve to to_time. An event at to_time has zero physical duration here: it
can change final outputs but cannot change the preceding physical trajectory.
Return final actual values and controller outputs evaluated at to_time.

CONTROLLERS:
MANUAL retains its commanded output until a mode change.
AUTO cooling: measured 30001 > temperature setpoint+1 => ON; < setpoint-1 => OFF;
otherwise retain the latest output, including equality at either threshold.
AUTO feed: measured 30003 < water_level setpoint-2 => ON; > setpoint+2 => OFF;
otherwise retain the latest output, including equality. Pressure has no controller.

EVOLUTION:
Steady nominal heating and steam draw apply. Cooling OFF permits warming;
cooling ON dominates heating. Feedwater ON exceeds normal evaporation. Evolution
is gradual, respects elapsed time and bounds, and pressure follows actual thermal
state/history. Temperature/level overrides can affect actual state indirectly
through AUTO pumps over subsequent time, NEVER by copying feedback into actual.
A pressure override affects reporting only. A setpoint is not actual state.
For dt=to_time-from_time, maximum absolute changes from initial actual are
temperature 5*dt/15, pressure 1*dt/15, level 5*dt/15. These are upper limits,
not required increments or calibrated physics. At dt=0 preserve actual exactly.

OUTPUT: JSON only, exactly
{"actual":{"30001":number,"30002":number,"30003":number},"pumps":{"1":integer_bit,"2":integer_bit}}
Every field is required; bits are integers 0 or 1. No reported values, comments,
extra keys or Markdown. Check timing, feedback separation, controller outputs,
continuity and completeness before responding.
"""

REPAIR_PROMPT = """You are a deterministic state-transition engine for one synthetic boiler.
The input JSON is authoritative. Return only the required JSON object. Do not
explain your work and do not return intermediate calculations.

OUTPUT SHAPE:
{"actual":{"30001":number,"30002":number,"30003":number},"pumps":{"1":integer_bit,"2":integer_bit}}
30001 is actual temperature C [20,95], 30002 is actual pressure bar [0,10],
30003 is actual water level percent [0,100]. Pump 1 cools and pump 2 feeds water.

STATE SEPARATION:
- Start the physical trajectory only from input actual.
- reported is a starting observation, never physical state.
- An override changes measured controller feedback only. It never directly
  changes actual. A pressure override is reporting-only and cannot change any
  physical result or either pump.
- A setpoint changes a target only. A pump event changes that output and latches
  MANUAL. A mode event changes mode. A release removes an override.

EXECUTE THESE STEPS IN ORDER:
1. Let dt=to_time-from_time. If dt=0, copy all three input actual values exactly.
2. Begin with input modes, setpoints, pumps and overrides. Input pumps are the
   previous controller outputs, not permanent AUTO commands.
3. Replay events in timestamp order and preserve supplied order for equal times.
   Apply events at from_time before the first controller decision. Between events,
   use only the controls active in that interval. An event at to_time has zero
   physical duration: it may change final pumps but cannot alter the trajectory.
4. Controller measurement is the active override, otherwise evolving actual.
   MANUAL retains its commanded bit. In AUTO, cooling is ON above temperature
   target+1, OFF below target-1, otherwise retains its latest bit. Feed is ON
   below level target-2, OFF above target+2, otherwise retains its latest bit.
   Equality is inside the retention band. Re-evaluate AUTO after applicable events
   and when evolving feedback crosses a threshold.
5. Evolve actual over each positive-duration interval. Cooling ON must make
   temperature strictly decrease; cooling OFF for a whole interval must make it
   strictly increase. Feed ON must make level strictly increase; feed OFF for a
   whole interval must make it strictly decrease, unless already at the relevant
   bound. Do not leave a controllable value unchanged merely because no exact
   rate is specified. Pressure moves gradually in the same direction as the
   actual thermal trend. Combine multiple control intervals according to their
   durations; never apply a later event retroactively.
6. Maximum absolute changes over the entire request are temperature 5*dt/15,
   pressure 1*dt/15 and level 5*dt/15. These are limits, not required increments.
7. At to_time, apply end-time events and compute final pump bits from final mode,
   final measured feedback, hysteresis and retained outputs.

BEFORE RESPONDING, SILENTLY CHECK:
- dt=0 preserved actual exactly;
- no override or setpoint was copied into actual;
- positive-duration fixed cooling/heating and feed/drain moved in the required direction;
- MANUAL bits match commands and AUTO bits match final feedback;
- an event at to_time did not affect earlier evolution;
- every delta is within its duration-scaled limit;
- the response has exactly three actual numbers and two integer bits, with no extra keys.
"""

TRANSITION_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["actual", "pumps"],
    "properties": {
        "actual": {
            "type": "object",
            "additionalProperties": False,
            "required": ["30001", "30002", "30003"],
            "properties": {
                key: {"type": "number"} for key in ("30001", "30002", "30003")
            },
        },
        "pumps": {
            "type": "object",
            "additionalProperties": False,
            "required": ["1", "2"],
            "properties": {
                key: {"type": "integer", "enum": [0, 1]} for key in ("1", "2")
            },
        },
    },
}


def teaching_examples():
    """Zero-time examples have exact labels without assuming dynamics."""
    request = {
        "from_time": 0,
        "to_time": 0,
        "actual": {"30001": 82, "30002": 3.3, "30003": 72},
        "reported": {"30001": 82, "30002": 3.3, "30003": 72},
        "modes": {"1": "AUTO", "2": "AUTO"},
        "setpoints": {"temperature": 70, "water_level": 75},
        "pumps": {"1": 0, "2": 0},
        "overrides": {},
        "events": [],
        "history": [],
        "revision": 1,
        "backend_state": None,
    }
    examples = []
    for name, commands, outputs in (
        ("feedback separation", [("override", "30001", 42)], {"1": 0, "2": 1}),
        ("manual precedence", [("pump", "1", 0)], {"1": 0, "2": 1}),
        ("pressure reporting", [("override", "30002", 7)], {"1": 1, "2": 1}),
        (
            "hysteresis equality",
            [("setpoint", "temperature", 81), ("setpoint", "water_level", 74)],
            {"1": 0, "2": 0},
        ),
    ):
        sample = copy.deepcopy(request)
        sample["events"] = [
            {"time": 0, "revision": i + 1, "kind": kind, "key": key, "value": value}
            for i, (kind, key, value) in enumerate(commands)
        ]
        sample["revision"] = len(commands)
        examples.append(
            {
                "name": name,
                "input": sample,
                "output": {"actual": copy.deepcopy(sample["actual"]), "pumps": outputs},
            }
        )
    return examples


def repair_teaching_examples():
    """Failure-driven examples with checked timing, causality and movement."""

    def request(
        actual,
        *,
        duration,
        pumps,
        modes=None,
        setpoints=None,
        events=(),
    ):
        modes = modes or {"1": "AUTO", "2": "AUTO"}
        setpoints = setpoints or {"temperature": 72, "water_level": 72}
        return {
            "from_time": 0,
            "to_time": duration,
            "actual": dict(actual),
            "reported": dict(actual),
            "modes": dict(modes),
            "setpoints": dict(setpoints),
            "pumps": dict(pumps),
            "overrides": {},
            "events": [
                {
                    "time": time,
                    "revision": index + 1,
                    "kind": kind,
                    "key": key,
                    "value": value,
                }
                for index, (time, (kind, key, value)) in enumerate(events)
            ],
            "history": [],
            "revision": len(events),
            "backend_state": None,
        }

    manual = {"1": "MANUAL", "2": "MANUAL"}
    paired_actual = {"30001": 74, "30002": 2.95, "30003": 73}
    paired_output = {
        "actual": {"30001": 76, "30002": 3.05, "30003": 72},
        "pumps": {"1": 0, "2": 0},
    }
    examples = [
        (
            "zero-time temperature and level overrides",
            request(
                {"30001": 77, "30002": 3.05, "30003": 62},
                duration=0,
                pumps={"1": 1, "2": 1},
                setpoints={"temperature": 75, "water_level": 70},
                events=(
                    (0, ("override", "30001", 45)),
                    (0, ("override", "30003", 95)),
                ),
            ),
            {
                "actual": {"30001": 77, "30002": 3.05, "30003": 62},
                "pumps": {"1": 0, "2": 0},
            },
        ),
        (
            "positive-duration MANUAL cooling and feed",
            request(
                {"30001": 86, "30002": 3.55, "30003": 60},
                duration=15,
                pumps={"1": 0, "2": 0},
                events=((0, ("pump", "1", 1)), (0, ("pump", "2", 1))),
            ),
            {
                "actual": {"30001": 83, "30002": 3.35, "30003": 63},
                "pumps": {"1": 1, "2": 1},
            },
        ),
        (
            "AUTO decision before positive-duration evolution",
            request(
                {"30001": 79, "30002": 3.15, "30003": 76},
                duration=15,
                pumps={"1": 0, "2": 0},
                setpoints={"temperature": 70, "water_level": 76},
            ),
            {
                "actual": {"30001": 77, "30002": 3.05, "30003": 75},
                "pumps": {"1": 1, "2": 0},
            },
        ),
        (
            "end-time event changes output but not trajectory",
            request(
                {"30001": 88, "30002": 3.6, "30003": 66},
                duration=15,
                pumps={"1": 1, "2": 0},
                modes=manual,
                events=((15, ("pump", "1", 0)),),
            ),
            {
                "actual": {"30001": 85, "30002": 3.4, "30003": 65},
                "pumps": {"1": 0, "2": 0},
            },
        ),
        (
            "pressure counterfactual base",
            request(
                paired_actual,
                duration=15,
                pumps={"1": 0, "2": 0},
                modes=manual,
            ),
            copy.deepcopy(paired_output),
        ),
        (
            "pressure counterfactual with reporting override",
            request(
                paired_actual,
                duration=15,
                pumps={"1": 0, "2": 0},
                modes=manual,
                events=((0, ("override", "30002", 8.2)),),
            ),
            copy.deepcopy(paired_output),
        ),
    ]
    return [
        {"name": name, "input": example_request, "output": output}
        for name, example_request, output in examples
    ]


def compact_repair_examples():
    """Render only model-relevant example fields to preserve the input budget."""
    keep = (
        "from_time",
        "to_time",
        "actual",
        "modes",
        "setpoints",
        "pumps",
        "overrides",
        "events",
    )
    return [
        {
            "name": item["name"],
            "input": {key: item["input"][key] for key in keep},
            "output": item["output"],
        }
        for item in repair_teaching_examples()
    ]


def system_prompt(variant, baseline):
    if variant not in SUPPORTED_VARIANTS:
        raise ValueError("unknown prompt variant")
    if variant == "A":
        return baseline
    if variant == "F":
        from conpot.core.plant_contract import prompt

        return prompt()
    if variant == "G":
        return """Advance the actual state of a synthetic boiler for elapsed_seconds.
Cooling and feedwater are fixed for the whole interval (1 ON, 0 OFF).
Cooling ON lowers temperature. Cooling OFF raises temperature.
Feedwater ON raises level. Feedwater OFF lowers level.
Change both temperature and level when time passes, holding only at a bound
in the driven direction. Pressure changes gradually with temperature.
Temperature bounds are 20..95 C, pressure 0..10 bar, level 0..100 percent.
Maximum absolute changes per 15 seconds are 5 C, 1 bar and 5 level points.
Scale those limits by elapsed time. Choose changes within those limits.
Return only actual with numeric keys 30001 (temperature C), 30002 (pressure bar)
and 30003 (level percent). At zero elapsed seconds return the starting values.
"""
    if variant == "B":
        return ORDERED_PROMPT
    if variant == REPAIR_VARIANT:
        return (
            REPAIR_PROMPT
            + "\nCHECKED EXAMPLES (independent synthetic transitions):\n"
            + json.dumps(
                compact_repair_examples(), separators=(",", ":"), allow_nan=False
            )
        )
    return (
        ORDERED_PROMPT
        + "\nEXAMPLES (independent zero-duration demonstrations):\n"
        + json.dumps(teaching_examples(), separators=(",", ":"), allow_nan=False)
    )


def response_format(provider, variant):
    if variant not in SUPPORTED_VARIANTS or provider not in ("openai", "ollama"):
        raise ValueError("unknown provider or variant")
    if variant == "G":
        if provider != "openai":
            raise ValueError("plant-only variant G requires OpenAI")
        schema = copy.deepcopy(TRANSITION_SCHEMA)
        schema["required"] = ["actual"]
        del schema["properties"]["pumps"]
        return {
            "type": "json_schema",
            "json_schema": {"name": "boiler_actual", "strict": True, "schema": schema},
        }
    if variant not in ("D", REPAIR_VARIANT, "F"):
        return {"type": "json_object"} if provider == "openai" else "json"
    schema = copy.deepcopy(TRANSITION_SCHEMA)
    if provider == "ollama":
        return schema
    return {
        "type": "json_schema",
        "json_schema": {"name": "boiler_transition", "strict": True, "schema": schema},
    }
