"""Frozen offline numerical screening of the returned drum boiler adapter.

One model, one request at a time, no elapsed-time acceptance gate or timeout.
The final heldout set and Conpot services are not used.
"""
import argparse
import copy
import csv
from datetime import datetime, timezone
import gc
import hashlib
import importlib.metadata
import json
import math
import os
from pathlib import Path
import statistics
import sys
import time
import traceback

ROOT = Path(__file__).resolve().parent
PROJECT = ROOT.parent.parent
HANDOFF = PROJECT / "artifacts/drumboiler-dataset-20261104-v2/handoff"
PRIOR = PROJECT / "qualification/drumboiler_joint_v1/runs/gpt41-20261104-03"
BASE = ROOT / "base/406ad803b95ec6ea3e4242fab0e6b08147b025c8"
ADAPTER = PROJECT / "data/drumboiler-zip-inspection-20261106/oneypot-llama3B-drumboiler"
sys.path.insert(0, str(HANDOFF))
import drumboiler_contract as c
from controller_audit import expected_control

SENSOR_LIMITS = dict(zip(c.SENSORS, (0.25, 0.5, 0.25, 1.0)))
CONTROL_LIMITS = dict(zip(c.ACTUATORS, (0.05, 0.05, 0.0001)))
MEMORY_ERROR_LIMIT = 0.001


def sha(path):
    with Path(path).open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def dump(path, value):
    path = Path(path)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(value, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    for attempt in range(6):
        try:
            temporary.replace(path)
            return
        except OSError as exc:
            if getattr(exc, "winerror", None) not in (5, 32, 33) or attempt == 5:
                raise
            time.sleep(0.01 * 2**attempt)


def load(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def numerical_score(request, target, response, closed_loop=False):
    report = {"json_valid": False, "numeric_fields_valid": False,
              "runtime_contract_valid": False, "pass": False,
              "physics_within_screening_limits": False,
              "controller_within_screening_limits": False,
              "memory_within_screening_limits": False,
              "closed_loop_reference": closed_loop}
    try:
        result = json.loads(response) if isinstance(response, str) else response
        report["json_valid"] = True
    except (ValueError, TypeError):
        report["contract_error"] = "Invalid JSON"
        return report
    try:
        c.validate_result(request, result)
        report["runtime_contract_valid"] = True
    except (ValueError, KeyError, TypeError) as exc:
        report["contract_error"] = str(exc)
    # Keep numerical errors for finite replies that violate authority/ranges.
    # They must not disappear into a valid-only average.
    try:
        actual = c.numeric_mapping(result["actual"], c.SENSORS)
        commands = c.numeric_mapping(result["commands"], c.ACTUATORS)
        raw_memory = result["controller_memory"]
        memory = {"integral": c.numeric_mapping(raw_memory["integral"], c.ACTUATORS),
                  "previous_error": c.numeric_mapping(raw_memory["previous_error"], c.ACTUATORS),
                  "last_decision_seconds": c.finite(raw_memory["last_decision_seconds"]),
                  "previous_auto": raw_memory["previous_auto"]}
        assert set(memory["previous_auto"]) == set(c.ACTUATORS)
        assert all(type(v) is bool for v in memory["previous_auto"].values())
    except (ValueError, KeyError, TypeError, AssertionError):
        return report
    report["numeric_fields_valid"] = True
    control = expected_control(request)
    report["expected_control"] = control
    report["sensor_absolute_error"] = {k: abs(actual[k] - target["actual"][k]) for k in c.SENSORS}
    report["controller_absolute_error"] = {k: abs(commands[k] - control["commands"][k]) for k in c.ACTUATORS}
    report["integral_absolute_error"] = {
        k: abs(memory["integral"][k] - control["controller_memory"]["integral"][k]) for k in c.ACTUATORS}
    report["previous_error_absolute_error"] = {
        k: abs(memory["previous_error"][k] - control["controller_memory"]["previous_error"][k]) for k in c.ACTUATORS}
    report["memory_time_absolute_error"] = abs(memory["last_decision_seconds"] - request["start_seconds"])
    report["memory_mode_match"] = {
        k: memory["previous_auto"][k] == (request["modes"][k] == "AUTO") for k in c.ACTUATORS}
    report["manual_absolute_error"] = {
        k: abs(commands[k] - request["manual_commands"][k]) for k in c.ACTUATORS if request["modes"][k] == "MANUAL"}
    report["hold_state_absolute_error"] = {
        k: abs(request["actual_start"][k] - target["actual"][k]) for k in c.SENSORS}
    report["steam_valve_consistency_error_kg_s"] = abs(
        actual["steam_flow_kg_s"] - 2 * commands["steam_valve_fraction"] * (actual["pressure_bar"] - 0.5))
    report["physics_within_screening_limits"] = all(
        report["sensor_absolute_error"][k] <= SENSOR_LIMITS[k] for k in c.SENSORS)
    report["controller_within_screening_limits"] = all(
        report["controller_absolute_error"][k] <= CONTROL_LIMITS[k] for k in c.ACTUATORS)
    report["memory_numeric_within_screening_limits"] = all(
        report["integral_absolute_error"][k] <= CONTROL_LIMITS[k]
        and report["previous_error_absolute_error"][k] <= MEMORY_ERROR_LIMIT for k in c.ACTUATORS)
    report["memory_within_screening_limits"] = (report["memory_numeric_within_screening_limits"]
        and all(report["memory_mode_match"].values()) and report["memory_time_absolute_error"] <= 1e-7)
    report["pass"] = all(report[k] for k in (
        "runtime_contract_valid", "physics_within_screening_limits",
        "controller_within_screening_limits", "memory_within_screening_limits"))
    return report


def generated_request(reference, previous):
    request = copy.deepcopy(reference)
    if previous is not None:
        request["actual_start"] = copy.deepcopy(previous["actual"])
        request["prior_commands"] = copy.deepcopy(previous["commands"])
        request["controller_memory"] = copy.deepcopy(previous["controller_memory"])
        request["reported_start"] = {k: request["overrides"].get(k, request["actual_start"][k]) for k in c.SENSORS}
    c.validate_input(request)
    return request


def frozen_paths():
    return [Path(__file__), ROOT / "cpu_numerical_backend.py", ROOT / "test_numerical_suite.py", HANDOFF / "drumboiler_contract.py",
            HANDOFF / "controller_audit.py", HANDOFF / "validation.csv", HANDOFF / "validation.jsonl",
            ROOT / "base_manifest.json", BASE / "config.json", BASE / "model.safetensors",
            ADAPTER / "adapter_config.json", ADAPTER / "adapter_model.safetensors", ADAPTER / "tokenizer.json"]


def prepare(directory):
    directory.mkdir(parents=True, exist_ok=False)
    plan = load(PRIOR / "cases.json")
    plan["planned_calls"] = len(plan["independent"]) + sum(len(v) for v in plan["rollouts"].values())
    assert plan["planned_calls"] == 62
    reference = {}
    with (HANDOFF / "validation.csv").open(newline="", encoding="utf-8") as handle, (HANDOFF / "validation.jsonl").open(encoding="utf-8") as raw:
        for row, line in zip(csv.DictReader(handle), raw, strict=True):
            request, target = json.loads(row["input_json"]), json.loads(row["target_json"])
            raw_row = json.loads(line)
            assert raw_row["prompt"] == c.render_prompt(request)
            assert json.loads(raw_row["completion"]) == target
            reference[(row["episode_id"], int(row["step"]))] = (request, target)
    all_cases = plan["independent"] + [case for values in plan["rollouts"].values() for case in values]
    for case in all_cases:
        c.validate_result(case["input"], case["target"])
        expected = expected_control(case["input"])
        for key in c.ACTUATORS:
            assert abs(case["target"]["commands"][key]-expected["commands"][key]) <= 1e-7
            for section in ["integral", "previous_error"]:
                assert abs(case["target"]["controller_memory"][section][key]-expected["controller_memory"][section][key]) <= 1e-7
            assert case["target"]["controller_memory"]["previous_auto"][key] == expected["controller_memory"]["previous_auto"][key]
        assert case["target"]["controller_memory"]["last_decision_seconds"] == expected["controller_memory"]["last_decision_seconds"]
        if not case["id"].startswith("zero_"):
            request, target = reference[(case["episode_id"], case["step"])]
            assert case["input"] == request and case["target"] == target, case["id"]
        else:
            assert case["input"]["elapsed_seconds"] == 0
            assert all(case["target"]["actual"][k] == case["input"]["actual_start"][k] for k in c.SENSORS[:3])
    settings = {
        "purpose": "Numerical validation screening; prior observed validation cases, not blind final heldout",
        "base_revision": BASE.name, "training_base_revision_confirmed": False,
        "threads": 8, "base_nonquantized_dtype": "float32", "nf4_compute_dtype": "float32",
        "do_sample": False, "seed": 0, "context_tokens": 4096, "max_new_tokens": 1024,
        "time_limit_seconds": None, "latency_is_acceptance_gate": False,
        "minimum_free_mib": 512, "minimum_free_samples": 3,
        "startup_minimum_free_gib": 5, "parallel_model_requests": 1,
        "sensor_screening_tolerances": SENSOR_LIMITS, "control_screening_tolerances": CONTROL_LIMITS,
        "previous_error_tolerance": MEMORY_ERROR_LIMIT,
        "integral_tolerances": CONTROL_LIMITS,
        "manual_time_and_mode_checks": "Exact contract, 1e-7 numerical equality",
        "prompt": "Exact v2 raw prompt; no chat wrapper, added reference context, JSON repair or grammar constraints",
        "rollout_policy": "Seed once per sequence, propagate generated actual/commands/full memory; retain external schedule only. Stop a sequence on invalid output; no teacher resets.",
        "rollout_physics_interpretation": "Closed-loop drift against the frozen teacher trajectory, combining controller and dynamics error; not a conditional one-step teacher solve on generated states.",
        "heldout_accessed": False, "production_qualified": False,
    }
    dump(directory / "cases.json", plan)
    dump(directory / "settings.json", settings)
    snapshot = directory / "source_snapshot"
    snapshot.mkdir()
    for path in frozen_paths():
        if path.suffix == ".py":
            (snapshot / path.name).write_bytes(path.read_bytes())
    paths = frozen_paths() + [directory / "cases.json", directory / "settings.json"] + list(snapshot.iterdir())
    dump(directory / "sources.json", {str(p.resolve()): sha(p) for p in paths})
    dump(directory / "status.json", {"state": "prepared", "planned_calls": plan["planned_calls"]})
    print("PREPARED", directory, plan["planned_calls"], flush=True)


def verify_sources(directory):
    for name, expected in load(directory / "sources.json").items():
        if sha(name) != expected:
            raise RuntimeError("Frozen file changed: " + name)


def summary(directory, records, plan, state, stops=None):
    stages = {}
    for stage in ["independent"] + list(plan["rollouts"]):
        selected = [r for r in records if r["stage"] == stage]
        planned = len(plan["independent"]) if stage == "independent" else len(plan["rollouts"][stage])
        counts = {key: sum(bool(r["score"].get(key)) for r in selected) for key in [
            "json_valid", "numeric_fields_valid", "runtime_contract_valid", "physics_within_screening_limits",
            "controller_within_screening_limits", "memory_within_screening_limits", "pass"]}
        stats = {}
        for section in ["sensor_absolute_error", "controller_absolute_error", "integral_absolute_error", "previous_error_absolute_error"]:
            keys = c.SENSORS if section == "sensor_absolute_error" else c.ACTUATORS
            stats[section] = {}
            for key in keys:
                values = [r["score"][section][key] for r in selected if section in r["score"]]
                if values:
                    stats[section][key] = {"n": len(values), "mae": statistics.mean(values),
                                          "rmse": math.sqrt(statistics.mean(v*v for v in values)), "max": max(values)}
        manual = [v for r in selected for v in r["score"].get("manual_absolute_error",{}).values()]
        stages[stage] = {"planned": planned, "attempted": len(selected), "counts": counts, "errors": stats,
                         "manual_items_scored": len(manual), "manual_items_exact": sum(v<=1e-7 for v in manual),
                         "last_simulated_end_seconds": (selected[-1]["input"]["start_seconds"] + selected[-1]["input"]["elapsed_seconds"]) if selected else None,
                         "last_sensor_errors": selected[-1]["score"].get("sensor_absolute_error") if selected else None}
    result = {"state": state, "planned_calls": plan["planned_calls"], "completed_calls": len(records),
              "stages": stages, "sequence_stops": stops or {}, "heldout_accessed": False,
              "production_qualified": False, "latency_is_acceptance_gate": False,
              "scope": "16 independent cases and two generated-history 300-second trajectories, subject to contract gates",
              "limitations": "Validation cases previously examined during dataset/GPT work; one original setup case observed before freezing this plan. Synthetic teacher and same event-order family. No live protocol tests. Closed-loop physical errors combine controller and dynamics drift."}
    dump(directory / "summary.json", result)
    return result


def run(directory):
    verify_sources(directory)
    if (directory / "launch.json").exists():
        raise FileExistsError("This frozen run has already started; no automatic retries")
    settings, plan = load(directory / "settings.json"), load(directory / "cases.json")
    dump(directory / "launch.json", {"started_utc": datetime.now(timezone.utc).isoformat(), "settings": settings})
    (directory / "attempts").mkdir()
    from cpu_numerical_backend import CPUBackend
    backend = None
    records, stops = [], {}
    state = "running"
    try:
        backend = CPUBackend(directory, settings)
        dump(directory / "environment.json", backend.environment)
        groups = [("independent", plan["independent"])] + list(plan["rollouts"].items())
        for stage, cases in groups:
            previous = None
            for ordinal, case in enumerate(cases):
                closed_loop = stage != "independent"
                request = generated_request(case["input"], previous if closed_loop else None)
                number = len(records) + 1
                path = directory / "attempts" / f"{number:03}.json"
                attempt = {"number": number, "stage": stage, "stage_index": ordinal,
                           "id": case["id"], "category": case.get("category", stage),
                           "input": request, "reference_target": case["target"],
                           "prompt": c.render_prompt(request), "state": "started"}
                dump(path, attempt)
                outcome = backend.generate(attempt["prompt"], number, stage, case["id"])
                attempt.update(state="recorded", outcome=outcome)
                attempt["score"] = numerical_score(request, case["target"], outcome["response"], closed_loop)
                dump(path, attempt)
                records.append(attempt)
                dump(directory / "records.json", records)
                summary(directory, records, plan, state, stops)
                print("CASE_DONE", number, stage, case["id"], json.dumps({k: v for k,v in attempt["score"].items() if isinstance(v,bool)}), flush=True)
                if outcome.get("resource_stop"):
                    raise RuntimeError("Model generation stopped for low available RAM")
                if closed_loop:
                    if not attempt["score"]["runtime_contract_valid"]:
                        stops[stage] = {"reason": "Generated output violates contract; sequence not reset",
                                        "at": case["id"], "attempted": ordinal + 1, "planned": len(cases)}
                        break
                    previous = json.loads(outcome["response"])
                gc.collect()
        state = "completed"
    except Exception as exc:
        state = "stopped"
        dump(directory / "halt.json", {"reason": f"{type(exc).__name__}: {exc}", "traceback": traceback.format_exc()})
        raise
    finally:
        if backend is not None:
            backend.close()
        summary(directory, records, plan, state, stops)
        dump(directory / "status.json", {"state": state, "completed_calls": len(records), "sequence_stops": stops})
        verify_sources(directory)


def audit(directory):
    verify_sources(directory)
    plan, records = load(directory / "cases.json"), load(directory / "records.json")
    from tokenizers import Tokenizer
    tokenizer=Tokenizer.from_file(str(ADAPTER/"tokenizer.json"))
    seen, previous = set(), {}
    for number, record in enumerate(records, 1):
        assert record["number"] == number
        assert load(directory / "attempts" / f"{number:03}.json") == record
        identity = (record["stage"], record["stage_index"])
        assert identity not in seen
        seen.add(identity)
        stage = record["stage"]
        case = (plan["independent"] if stage == "independent" else plan["rollouts"][stage])[record["stage_index"]]
        assert record["id"] == case["id"] and record["reference_target"] == case["target"]
        request = generated_request(case["input"], previous.get(stage) if stage != "independent" else None)
        assert record["input"] == request
        assert record["prompt"] == c.render_prompt(request)
        assert record["outcome"]["prompt_ids"] == tokenizer.encode(record["prompt"],add_special_tokens=True).ids
        assert record["outcome"]["response"] == tokenizer.decode(record["outcome"]["generated_ids"],skip_special_tokens=True)
        assert record["outcome"]["prompt_tokens"] == len(record["outcome"]["prompt_ids"])
        assert record["outcome"]["generated_tokens"] == len(record["outcome"]["generated_ids"])
        assert record["score"] == numerical_score(request, case["target"], record["outcome"]["response"], stage != "independent")
        if stage != "independent" and record["score"]["runtime_contract_valid"]:
            previous[stage] = json.loads(record["outcome"]["response"])
    assert len(list((directory/"attempts").glob("*.json"))) == len(records)
    dump(directory / "audit.json", {"verified": True, "records": len(records), "frozen_hashes": True,
                                     "score_replay": True, "generated_history_replay": True, "heldout_accessed": False})
    print("AUDIT_PASSED", len(records), flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["prepare", "run", "audit"])
    parser.add_argument("directory", type=Path)
    args = parser.parse_args()
    {"prepare": prepare, "run": run, "audit": audit}[args.action](args.directory.resolve())
