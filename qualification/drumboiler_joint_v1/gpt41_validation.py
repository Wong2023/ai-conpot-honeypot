"""Bounded GPT-4.1 experiment against the frozen drum profile; no deployment.

python -m qualification.drumboiler_joint_v1.gpt41_validation prepare|run|audit
"""

import argparse
import copy
import csv
import hashlib
import json
import math
import multiprocessing
import os
from pathlib import Path
import socket
import shutil
import statistics
import struct
import sys
import time
from types import SimpleNamespace
from urllib.request import urlopen

ROOT = Path(__file__).resolve().parent
WORKTREE = Path(r"C:\Users\minns\.codex\worktrees\conpot-1-api-release\Ai Honeypot")
DATASET = ROOT.parents[1] / "artifacts/drumboiler-dataset-20261104-v2"
DEFAULT_OUTPUT = ROOT / "runs/gpt41-20261104-02"
MODEL = "gpt-4.1"
LIMIT = 80
os.environ.setdefault("TIKTOKEN_CACHE_DIR", str(ROOT / "runs/tiktoken-cache"))
sys.path.insert(0, str(WORKTREE))

from conpot.core import drumboiler_contract as c
from conpot.core.drumboiler_runtime import DrumBoilerStore, configuration
from conpot.core.plant_simulation import SimulationRuntime
from migration import api_qualification as supervision
from .controller_audit import expected_control

# Screening tolerances, frozen before paid calls; not industrial safety limits.
SENSOR_LIMITS = dict(zip(c.SENSORS, (0.25, 0.5, 0.25, 1.0)))
CONTROL_LIMITS = dict(zip(c.ACTUATORS, (0.05, 0.05, 0.0001)))
MEMORY_ERROR_LIMIT = 0.001

REFERENCE_CONTEXT = """Reference specification for this experiment (not a learned model):
Use three independent sampled PI controllers, ordered feedwater, heat, valve.
Their feedback/setpoint keys are respectively water_volume_m3, pressure_bar,
steam_flow_kg_s. Kp=[10,2,0.0015], Ki=[0.08333333333333333,0.005,0.00002].
Bounds are [0,400], [200,440], [0.5,1]. Compute each new error from setpoint minus
REPORTED feedback. First update integral using the PREVIOUS error times Ki times
(start_seconds minus memory.last_decision_seconds), only when previous_auto was
true and the previous command was not saturated outward: upper limit with
positive previous error, or lower limit with negative previous error. If MANUAL,
copy manual_commands exactly and set integral=command-Kp*new_error. If AUTO after
MANUAL, set integral=prior_command-Kp*new_error for bumpless transfer. AUTO command
is clipped integral+Kp*new_error. Output previous_error=new_error,
previous_auto=current AUTO flags, last_decision_seconds=start_seconds. Output
memory is after this starting decision, not integrated to the interval end.

Physical reference: MSL 4.0.0 equilibrium drum boiler, saturated water/steam with
drum temperature equal to saturation temperature at its absolute pressure.
Volume=100m3; drum steel mass=300000kg; steel cp=500J/(kg.K), at drum temperature.
Feedwater enthalpy=500000J/kg, ideal commanded mass flow. Heat input=heat_MW*1e6 W.
Steam exits to a fixed 0.5bar sink through a linear valve: steam_flow_kg_s =
2*steam_valve_fraction*(pressure_bar-0.5), evaluated with END pressure and the
command applied at the START. Mass balance is feed minus steam outflow. Energy
balance is heat plus feed enthalpy flow minus outgoing steam enthalpy flow.
Use saturated liquid/vapor properties to couple pressure, liquid volume and
temperature. Overrides never replace actual state. At zero duration, preserve
temperature, pressure and volume exactly; steam flow may jump with the valve.
These facts specify the teacher but do not supply any target for this request.
"""


def dump(path, value):
    supervision.dump(path, value)


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def object_schema(properties):
    return {
        "type": "object",
        "properties": properties,
        "required": list(properties),
        "additionalProperties": False,
    }


def mapping_schema(keys, kind="number"):
    return object_schema({key: {"type": kind} for key in keys})


SCHEMA = object_schema(
    {
        "commands": mapping_schema(c.ACTUATORS),
        "actual": mapping_schema(c.SENSORS),
        "controller_memory": object_schema(
            {
                "integral": mapping_schema(c.ACTUATORS),
                "previous_error": mapping_schema(c.ACTUATORS),
                "previous_auto": mapping_schema(c.ACTUATORS, "boolean"),
                "last_decision_seconds": {"type": "number"},
            }
        ),
    }
)


def messages(request, condition):
    result = []
    if condition == "reference_informed":
        result.append({"role": "system", "content": REFERENCE_CONTEXT})
    elif condition != "canonical":
        raise ValueError("unknown condition")
    result.append({"role": "user", "content": c.render_prompt(request)})
    return result


def load_rows():
    result = []
    with (DATASET / "handoff/validation.csv").open(
        newline="", encoding="utf-8"
    ) as source:
        for row in csv.DictReader(source):
            result.append(
                {
                    "id": row["episode_id"] + ":" + row["step"],
                    "episode_id": row["episode_id"],
                    "step": int(row["step"]),
                    "input": json.loads(row["input_json"]),
                    "target": json.loads(row["target_json"]),
                    "source": "validation.csv",
                }
            )
    return result


def select_plan(rows):
    selected, used = [], set()
    previous = {(r["episode_id"], r["step"] + 1): r for r in rows}

    def take(label, predicate):
        candidates = [r for r in rows if r["id"] not in used and predicate(r)]
        # Spread choices across episodes before reusing one.
        seen = {r["episode_id"] for r in selected}
        row = next(
            (r for r in candidates if r["episode_id"] not in seen),
            candidates[0] if candidates else None,
        )
        if row is None:
            raise ValueError("No case for " + label)
        row = copy.deepcopy(row)
        row["category"] = label
        selected.append(row)
        used.add(row["id"])
        return row

    def auto(r):
        return all(v == "AUTO" for v in r["input"]["modes"].values())

    for i in range(2):
        take(
            "ordinary_auto",
            lambda r: auto(r) and not r["input"]["overrides"] and r["step"] < 6,
        )
    for key in c.ACTUATORS:
        take(
            "manual_" + key,
            lambda r, k=key: r["input"]["modes"][k] == "MANUAL"
            and list(r["input"]["modes"].values()).count("MANUAL") == 1,
        )
    take(
        "all_manual",
        lambda r: all(v == "MANUAL" for v in r["input"]["modes"].values())
        and not r["input"]["overrides"],
    )
    for sensor in c.SENSORS:
        take(
            "spoof_" + sensor,
            lambda r, k=sensor: auto(r) and k in r["input"]["overrides"],
        )
    take(
        "manual_during_spoof",
        lambda r: bool(r["input"]["overrides"])
        and all(v == "MANUAL" for v in r["input"]["modes"].values()),
    )
    take(
        "release",
        lambda r: (r["episode_id"], r["step"]) in previous
        and bool(previous[r["episode_id"], r["step"]]["input"]["overrides"])
        and not r["input"]["overrides"],
    )
    take(
        "return_auto",
        lambda r: auto(r)
        and (r["episode_id"], r["step"]) in previous
        and "MANUAL" in previous[r["episode_id"], r["step"]]["input"]["modes"].values(),
    )
    take("short_interval", lambda r: abs(r["input"]["elapsed_seconds"] - 5) < 1e-5)
    for sensor in ("temperature_C", "water_volume_m3"):
        row = copy.deepcopy(selected[0])
        row.update(
            id="zero_" + sensor,
            category="zero_" + sensor,
            source="analytical zero-time contract, based on validation state",
        )
        request = row["input"]
        request["elapsed_seconds"] = 0
        request["overrides"] = {sensor: 40.0 if sensor == "temperature_C" else 75.0}
        request["reported_start"] = {
            k: request["overrides"].get(k, request["actual_start"][k])
            for k in c.SENSORS
        }
        expected = expected_control(request)
        actual = copy.deepcopy(request["actual_start"])
        actual["steam_flow_kg_s"] = (
            2
            * expected["commands"]["steam_valve_fraction"]
            * (actual["pressure_bar"] - 0.5)
        )
        row["target"] = {**expected, "actual": actual}
        selected.append(row)
    episode = sorted(set(r["episode_id"] for r in rows))[0]
    rollouts = {
        label: [
            copy.deepcopy(r)
            for r in rows
            if r["episode_id"] == episode
            and begin - 1e-6 <= r["input"]["start_seconds"] < end - 1e-6
        ]
        for label, begin, end in [
            ("ordinary_rollout", 0, 300),
            ("spoof_recovery_rollout", 300, 600),
        ]
    }
    planned = 2 * len(selected) + sum(len(v) for v in rollouts.values())
    if planned > LIMIT:
        raise AssertionError("Frozen case plan exceeds budget")
    return {"independent": selected, "rollouts": rollouts, "planned_calls": planned}


def source_paths():
    paths = [Path(__file__), ROOT / "controller_audit.py", ROOT / "profile.py"]
    paths += [
        WORKTREE / p
        for p in [
            "conpot/core/drumboiler_contract.py",
            "conpot/core/drumboiler_runtime.py",
            "conpot/core/drumboiler_io.py",
            "conpot/core/plant_simulation.py",
            "conpot/protocols/modbus/ai_honeypot.py",
            "conpot/protocols/modbus/slave.py",
            "conpot/protocols/s7comm/s7.py",
            "migration/api_qualification.py",
            "migration/api_integration.py",
        ]
    ]
    paths += [
        DATASET / p
        for p in [
            "handoff/validation.csv",
            "drumboiler-training-handoff-v2.zip",
            "drumboiler-heldout-test-v2.zip",
        ]
    ]
    return paths


def prepare(directory):
    import tiktoken

    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=False)
    plan = select_plan(load_rows())
    encoding = tiktoken.encoding_for_model(MODEL)
    sizes = []
    for condition in ("canonical", "reference_informed"):
        for case in plan["independent"]:
            c.validate_result(case["input"], case["target"])
            encoded = json.dumps(
                {"messages": messages(case["input"], condition), "schema": SCHEMA}
            )
            sizes.append(len(encoding.encode(encoded)) + 32)
    if max(sizes) > 3072:
        raise AssertionError(f"Input admission estimate too large: {max(sizes)}")
    dump(directory / "cases.json", plan)
    dump(
        directory / "protocol.json",
        {
            "model": MODEL,
            "max_attempts": LIMIT,
            "deadline_seconds": 1800,
            "provider_retries": 0,
            "output_tokens": 1024,
            "input_token_cap": 3072,
            "sensor_screening_tolerances": SENSOR_LIMITS,
            "control_screening_tolerances": CONTROL_LIMITS,
            "memory_error_tolerance": MEMORY_ERROR_LIMIT,
            "maximum_preflight_estimated_tokens": max(sizes),
            "conditions": ["canonical", "reference_informed"],
            "reference_context": REFERENCE_CONTEXT,
            "schema": SCHEMA,
            "interpretation": "Exploratory numerical/behavioral screening, not physical safety or production qualification; GPT-4.1 is not fine-tuned on this dataset.",
        },
    )
    snapshot = directory / "source_snapshot"
    snapshot.mkdir()
    for index, path in enumerate(source_paths()):
        if path.suffix == ".py":
            shutil.copy2(path, snapshot / f"{index:02d}-{path.name}")
    frozen = (
        source_paths()
        + [directory / "cases.json", directory / "protocol.json"]
        + list(snapshot.iterdir())
    )
    dump(directory / "sources.json", {str(p): sha(p) for p in frozen})
    print(
        json.dumps(
            {
                "prepared": str(directory),
                "independent_cases": len(plan["independent"]),
                "rollout_steps": {k: len(v) for k, v in plan["rollouts"].items()},
                "maximum_calls": plan["planned_calls"],
                "max_input_estimate": max(sizes),
            }
        )
    )


def verify_sources(directory):
    saved = json.loads((Path(directory) / "sources.json").read_text())
    for path, expected in saved.items():
        if sha(path) != expected:
            raise AssertionError("Frozen source/data changed: " + path)


def provider_worker(connection, request, condition):
    import httpx
    from openai import OpenAI

    outcome = {}
    start = time.perf_counter()
    try:
        with OpenAI(
            api_key=os.environ["OPENAI_API_KEY"],
            base_url="https://api.openai.com/v1",
            max_retries=0,
            timeout=30,
            http_client=httpx.Client(trust_env=False),
        ) as client:
            response = client.chat.completions.create(
                model=MODEL,
                messages=messages(request, condition),
                temperature=0,
                max_completion_tokens=1024,
                response_format={
                    "type": "json_schema",
                    "json_schema": {
                        "name": "drumboiler_joint_v1",
                        "strict": True,
                        "schema": SCHEMA,
                    },
                },
            )
        choice = response.choices[0]
        outcome.update(
            raw=choice.message.content,
            refusal=choice.message.refusal,
            finish=choice.finish_reason,
            model=response.model,
            usage=response.usage.model_dump() if response.usage else {},
            request_id=getattr(response, "_request_id", None),
        )
        if choice.finish_reason != "stop" or choice.message.refusal:
            outcome["error"] = "IncompleteOrRefused"
        else:
            outcome["result"] = json.loads(choice.message.content)
    except Exception as error:
        outcome.update(
            error=type(error).__name__, http_status=getattr(error, "status_code", None)
        )
    finally:
        outcome["latency_ms"] = (time.perf_counter() - start) * 1000
        connection.send(outcome)
        connection.close()


class Guard(supervision.RunGuard):
    def __init__(self, directory):
        supervision.LIMIT = LIMIT
        supervision.STAGE_LIMITS = {"drum": LIMIT}
        super().__init__(directory, "drum")
        self.identity = None

    def invoke_model(self, request, condition, case_id):
        import tiktoken

        self.check()
        estimated = (
            len(
                tiktoken.encoding_for_model(MODEL).encode(
                    json.dumps(
                        {"messages": messages(request, condition), "schema": SCHEMA}
                    )
                )
            )
            + 32
        )
        if estimated > 3072:
            raise supervision.Stopped("input_token_admission")
        number = self.consume(
            {"case": case_id, "condition": condition, "input": request}
        )
        ctx = multiprocessing.get_context("spawn")
        reader, writer = ctx.Pipe(duplex=False)
        process = ctx.Process(target=provider_worker, args=(writer, request, condition))
        started = time.monotonic()
        outcome = {}
        try:
            process.start()
            writer.close()
            while not reader.poll(0.25):
                self.check()
                if time.monotonic() - started > 120:
                    raise supervision.Stopped("provider_deadline_completion_unknown")
                if not process.is_alive():
                    raise supervision.Stopped("provider_worker_exited")
            outcome = reader.recv()
            if (outcome.get("http_status") or 0) >= 400 or outcome.get("error") in (
                "APITimeoutError",
                "APIConnectionError",
            ):
                outcome["stop_reason"] = "provider_unavailable"
            if outcome.get("model"):
                if outcome["model"] not in {"gpt-4.1", "gpt-4.1-2025-04-14"}:
                    outcome["stop_reason"] = "unexpected_model_identity"
                if self.identity is not None and self.identity != outcome["model"]:
                    outcome["stop_reason"] = "model_identity_changed"
                self.identity = outcome["model"]
            if outcome.get("usage", {}).get("prompt_tokens", 0) > 3072:
                outcome["stop_reason"] = "provider_token_cap"
        except Exception as error:
            outcome.update(
                error=type(error).__name__,
                stop_reason=(
                    str(error)
                    if isinstance(error, supervision.Stopped)
                    else "supervision_error"
                ),
            )
        finally:
            if process.pid is not None:
                process.join(timeout=2)
                if process.is_alive():
                    process.terminate()
                    process.join(timeout=5)
                if process.is_alive():
                    process.kill()
                    process.join(timeout=5)
            reader.close()
            writer.close()
            dump(
                self.directory / "attempts" / f"{number:03}.json",
                {
                    "number": number,
                    "case": case_id,
                    "condition": condition,
                    "input": request,
                    "messages": messages(request, condition),
                    "estimated_input_tokens": estimated,
                    "outcome": outcome,
                    "status": "recorded",
                },
            )
        return number, outcome


def seed_store(store, request):
    state = {
        "profile": c.PROFILE,
        "schema_version": 3,
        "actual": copy.deepcopy(request["actual_start"]),
        "prior_commands": copy.deepcopy(request["prior_commands"]),
        "commands": {
            k: (
                request["manual_commands"][k]
                if request["modes"][k] == "MANUAL"
                else request["prior_commands"][k]
            )
            for k in c.ACTUATORS
        },
        "controller_memory": copy.deepcopy(request["controller_memory"]),
        "basis": configuration(request),
        "live": configuration(request),
        "simulation_time": request["start_seconds"],
        "revision": 0,
        "generation": 0,
        "events": [],
        "status": "test_initial",
        "error": None,
        "last_attempt_at": None,
        "last_success_at": None,
        "sample_at": None,
    }
    store.initialize(state)


class Backend:
    def __init__(self, guard, condition, case_id):
        self.guard, self.condition, self.case_id = guard, condition, case_id
        self.last_metrics = {}
        self.outcome = {}
        self.request = None
        self.number = None

    def advance(self, request):
        self.request = copy.deepcopy(request["input"])
        self.number, self.outcome = self.guard.invoke_model(
            request["input"], self.condition, self.case_id
        )
        self.last_metrics = self.outcome.get("usage", {})
        if "result" not in self.outcome:
            raise ValueError("provider did not return a complete JSON result")
        return self.outcome["result"]


def score(request, target, outcome, closed_loop=False):
    result = outcome.get("result")
    report = {
        "runtime_contract_valid": False,
        "pass": False,
        "closed_loop_reference": closed_loop,
    }
    try:
        value = c.validate_result(request, result)
        report["runtime_contract_valid"] = True
    except (ValueError, TypeError, KeyError) as error:
        report["contract_error"] = str(error)
        try:
            value = {
                "actual": c.numeric_mapping(result["actual"], c.SENSORS),
                "commands": c.numeric_mapping(result["commands"], c.ACTUATORS),
                "controller_memory": c.memory(result["controller_memory"]),
            }
        except (ValueError, TypeError, KeyError):
            return report
    control = expected_control(request)
    report["sensor_absolute_error"] = {
        k: abs(value["actual"][k] - target["actual"][k]) for k in c.SENSORS
    }
    report["controller_absolute_error"] = {
        k: abs(value["commands"][k] - control["commands"][k]) for k in c.ACTUATORS
    }
    report["integral_absolute_error"] = {
        k: abs(
            value["controller_memory"]["integral"][k]
            - control["controller_memory"]["integral"][k]
        )
        for k in c.ACTUATORS
    }
    report["previous_error_absolute_error"] = {
        k: abs(
            value["controller_memory"]["previous_error"][k]
            - control["controller_memory"]["previous_error"][k]
        )
        for k in c.ACTUATORS
    }
    report["hold_state_absolute_error"] = {
        k: abs(request["actual_start"][k] - target["actual"][k]) for k in c.SENSORS
    }
    report["physics_within_screening_limits"] = all(
        report["sensor_absolute_error"][k] <= SENSOR_LIMITS[k] for k in c.SENSORS
    )
    report["controller_within_screening_limits"] = all(
        report["controller_absolute_error"][k] <= CONTROL_LIMITS[k] for k in c.ACTUATORS
    )
    report["memory_within_screening_limits"] = all(
        report["integral_absolute_error"][k] <= CONTROL_LIMITS[k]
        and report["previous_error_absolute_error"][k] <= MEMORY_ERROR_LIMIT
        for k in c.ACTUATORS
    )
    report["pass"] = all(
        report[k]
        for k in (
            "runtime_contract_valid",
            "physics_within_screening_limits",
            "controller_within_screening_limits",
            "memory_within_screening_limits",
        )
    )
    return report


def network_check(ports, store):
    from migration.api_integration import recv_exact, s7_client

    begin = time.perf_counter()
    pdu = struct.pack(">BHH", 4, 30001, 8)
    with socket.create_connection(("127.0.0.1", ports["modbus"]), timeout=3) as sock:
        sock.sendall(struct.pack(">HHHB", 1, 0, len(pdu) + 1, 1) + pdu)
        header = recv_exact(sock, 7)
        mb = recv_exact(sock, struct.unpack(">HHHB", header)[2] - 1)
    plc = s7_client(ports["s7"])
    try:
        db = bytes(plc.db_read(1, 0, 64))
    finally:
        plc.disconnect()
        plc.destroy()
    with urlopen(f"http://127.0.0.1:{ports['hmi']}/api/state", timeout=3) as reply:
        hmi = json.load(reply)
    view = store.snapshot()
    if (
        mb[:2] != b"\x04\x10"
        or mb[2:] != db[:16]
        or hmi["reported"] != view["reported"]
    ):
        raise AssertionError("cross-protocol mismatch")
    if any(
        abs(v - view["reported"][k]) > 1e-4
        for v, k in zip(struct.unpack(">ffff", db[:16]), c.SENSORS)
    ):
        raise AssertionError("network value mismatch")
    if "actual" in hmi or "controller_memory" in hmi:
        raise AssertionError("private state leaked")
    return {
        "pass": True,
        "elapsed_ms": (time.perf_counter() - begin) * 1000,
        "simulation_time": view["simulation"]["time"],
    }


def apply_config(store, request):
    live = store.state["live"]
    changes = []
    for key in set(live["overrides"]) - set(request["overrides"]):
        changes.append(("release", key, None))
    for key, value in request["overrides"].items():
        if live["overrides"].get(key) != value:
            changes.append(("override", key, value))
    for key, value in request["setpoints"].items():
        if live["setpoints"][key] != value:
            changes.append(("setpoint", key, value))
    for key, value in request["manual_commands"].items():
        if live["manual_commands"][key] != value or (
            request["modes"][key] == "MANUAL" and live["modes"][key] != "MANUAL"
        ):
            changes.append(("command", key, value))
    for key, value in request["modes"].items():
        if live["modes"][key] != value:
            changes.append(("mode", key, value))
    if changes:
        store.apply(changes)
    return changes


def summarize(directory, records, plan, stop_reason=None):
    groups = {}
    for stage in sorted(set(r["stage"] for r in records)):
        rows = [r for r in records if r["stage"] == stage]
        groups[stage] = {
            "attempted": len(rows),
            "runtime_accepted": sum(r["accepted"] for r in rows),
            "screening_passed": sum(r["score"]["pass"] for r in rows),
        }
        groups[stage]["planned"] = (
            len(plan["rollouts"][stage])
            if stage in plan["rollouts"]
            else len(plan["independent"])
        )
        for metric in (
            "physics_within_screening_limits",
            "controller_within_screening_limits",
            "memory_within_screening_limits",
        ):
            groups[stage][metric] = sum(r["score"].get(metric, False) for r in rows)
        if stage in plan["rollouts"]:
            groups[stage]["simulated_seconds"] = sum(
                r["input"]["elapsed_seconds"] for r in rows if r["accepted"]
            )
        valid = [r for r in rows if "sensor_absolute_error" in r["score"]]
        groups[stage]["numerical_error_samples"] = len(valid)
        if valid:
            groups[stage]["sensor_mae"] = {
                k: statistics.mean(
                    r["score"]["sensor_absolute_error"][k] for r in valid
                )
                for k in c.SENSORS
            }
            groups[stage]["hold_state_mae"] = {
                k: statistics.mean(
                    r["score"]["hold_state_absolute_error"][k] for r in valid
                )
                for k in c.SENSORS
            }
    attempts = [
        json.loads(p.read_text())
        for p in sorted((directory / "attempts").glob("*.json"))
    ]
    usage = {
        k: sum(r["outcome"].get("usage", {}).get(k, 0) for r in attempts)
        for k in ("prompt_tokens", "completion_tokens", "total_tokens")
    }
    latencies = sorted(r["outcome"].get("latency_ms", 0) for r in attempts)
    memories = [
        json.loads(line)["available_bytes"]
        for line in (directory / "host-memory.ndjson").read_text().splitlines()
    ]
    result = {
        "model_ids": sorted(
            set(r["outcome"].get("model", "unavailable") for r in attempts)
        ),
        "groups": groups,
        "planned_calls": plan["planned_calls"],
        "attempts": len(attempts),
        "usage": usage,
        "stop_reason": stop_reason,
        "minimum_available_ram_bytes": min(memories),
        "p95_latency_ms": (
            latencies[max(0, math.ceil(0.95 * len(latencies)) - 1)]
            if latencies
            else None
        ),
        "network_checks": sum("network" in r for r in records),
        "max_network_ms": max(
            (r.get("network", {}).get("elapsed_ms", 0) for r in records), default=0
        ),
        "screening_qualified": len(records) == plan["planned_calls"]
        and all(r["score"]["pass"] for r in records)
        and stop_reason is None,
        "production_qualified": False,
        "limitations": "Same validation event family, approximate screening limits, no trained Llama comparison or deployment; rollout errors combine controller and dynamics error.",
    }
    dump(directory / "summary.json", result)
    return result


def run_experiment(directory, env_file):
    directory = Path(directory)
    verify_sources(directory)
    if (directory / "budget.json").exists():
        raise FileExistsError("Refusing to repeat a paid run")
    supervision.configure(directory, env_file)
    os.environ.update(
        AI_MODEL=MODEL,
        AI_PLANT_PROFILE=c.PROFILE,
        AI_SIM_AUTOSTART="0",
        AI_SESSION_SUMMARIES="0",
    )
    from migration.api_integration import instance

    plan = json.loads((directory / "cases.json").read_text())
    dump(
        directory / "launch.json",
        {"first_attempt_epoch": time.time(), "deadline_epoch": time.time() + 1800},
    )
    guard = Guard(directory)
    records = []
    reason = None
    clock = [0.0]
    store = DrumBoilerStore(directory / "state.private.json", clock=lambda: clock[0])

    def step(case, condition, stage, ports=None, closed_loop=False):
        from conpot.protocols.modbus import ai_honeypot as plant

        backend = Backend(guard, condition, case["id"])
        runtime = SimulationRuntime(store, backend, on_update=plant._on_update)
        end = case["input"]["start_seconds"] + case["input"]["elapsed_seconds"]
        accepted = runtime.step(end)
        if backend.request is None:
            raise RuntimeError("Runtime failed before dispatch")
        record = {
            "id": case["id"],
            "category": case.get("category", stage),
            "stage": stage,
            "attempt": backend.number,
            "input": backend.request,
            "reference_target": case["target"],
            "outcome": backend.outcome,
            "accepted": accepted,
            "score": score(
                backend.request, case["target"], backend.outcome, closed_loop
            ),
        }
        if ports:
            record["network"] = network_check(ports, store)
        records.append(record)
        dump(directory / "records.json", records)
        print(
            json.dumps(
                {
                    "stage": stage,
                    "case": case["id"],
                    "attempt": backend.number,
                    "accepted": accepted,
                    "screening_pass": record["score"]["pass"],
                }
            ),
            flush=True,
        )
        if backend.outcome.get("stop_reason"):
            raise supervision.Stopped(backend.outcome["stop_reason"])
        return accepted

    try:
        with instance(store) as ports:
            for condition in ("canonical", "reference_informed"):
                for case in plan["independent"]:
                    clock[0] = case["input"]["start_seconds"]
                    seed_store(store, case["input"])
                    step(
                        case,
                        condition,
                        condition,
                        ports if condition == "reference_informed" else None,
                    )
            for label, rows in plan["rollouts"].items():
                clock[0] = rows[0]["input"]["start_seconds"]
                seed_store(store, rows[0]["input"])
                for case in rows:
                    clock[0] = case["input"]["start_seconds"]
                    changes = apply_config(store, case["input"])
                    if not step(case, "reference_informed", label, ports, True):
                        dump(
                            directory / (label + "-stopped.json"),
                            {
                                "reason": "runtime_rejected_generated_history",
                                "at": case["id"],
                                "attempted": sum(r["stage"] == label for r in records),
                                "planned": len(rows),
                            },
                        )
                        break
    except Exception as error:
        reason = (
            str(error)
            if isinstance(error, supervision.Stopped)
            else type(error).__name__
        )
        dump(directory / "halt.json", {"reason": reason})
    finally:
        guard.close()
        verify_sources(directory)
        summary = summarize(directory, records, plan, reason)
        print(json.dumps(summary, indent=2), flush=True)


def audit(directory):
    directory = Path(directory)
    verify_sources(directory)
    plan = json.loads((directory / "cases.json").read_text())
    rows = json.loads((directory / "records.json").read_text())
    attempts = [
        json.loads(p.read_text())
        for p in sorted((directory / "attempts").glob("*.json"))
    ]
    budget = json.loads((directory / "budget.json").read_text())
    assert budget["used"] == len(attempts) <= LIMIT
    assert [r["number"] for r in attempts] == list(range(1, len(attempts) + 1))
    assert len(rows) == len(attempts)
    for row, attempt in zip(rows, attempts):
        assert row["input"] == attempt["input"] and row["outcome"] == attempt["outcome"]
        assert row["score"] == score(
            row["input"],
            row["reference_target"],
            row["outcome"],
            row["score"]["closed_loop_reference"],
        )
        assert attempt["messages"] == messages(row["input"], attempt["condition"])
    for label in plan["rollouts"]:
        episode = [r for r in rows if r["stage"] == label]
        for previous, following in zip(episode, episode[1:]):
            assert previous["accepted"]
            assert (
                following["input"]["actual_start"]
                == previous["outcome"]["result"]["actual"]
            )
            assert (
                following["input"]["controller_memory"]
                == previous["outcome"]["result"]["controller_memory"]
            )
            assert (
                following["input"]["prior_commands"]
                == previous["outcome"]["result"]["commands"]
            )
    result = {
        "status": "passed",
        "attempts": len(attempts),
        "source_and_dataset_hashes": "unchanged",
        "request_reply_and_score_replay": "passed",
        "generated_history_audit": "passed",
    }
    dump(directory / "audit.json", result)
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=["prepare", "run", "audit"])
    parser.add_argument("--output", default=str(DEFAULT_OUTPUT))
    parser.add_argument("--env-file", default=str(WORKTREE / ".env.api"))
    args = parser.parse_args()
    if args.action == "prepare":
        prepare(args.output)
    elif args.action == "run":
        run_experiment(args.output, args.env_file)
    else:
        audit(args.output)
