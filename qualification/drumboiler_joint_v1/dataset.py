"""Episode generation and independently checked, lossless CSV/JSONL export."""

import argparse
import copy
import csv
import json
import math
import random
import shutil
from pathlib import Path

from . import profile as p
from .controller_audit import expected_control
from .sequence_audit import adjacent
from .reference import ROOT, RUNS, WARMUP, configuration_at, decision_rows, run, sha256

CONDITIONING = 600.0
DURATION = 2400.0


def vector(row, prefix, keys):
    return {key: row[f"{prefix}[{i+1}]"] for i, key in enumerate(keys)}


def memory_from(row, basis=False):
    return {
        "integral": vector(row, "basisIntegral" if basis else "integral", p.ACTUATORS),
        "previous_error": vector(row, "basisError" if basis else "error", p.ACTUATORS),
        "previous_auto": {k: bool(v) for k, v in vector(row, "basisAuto" if basis else "autoMode", p.ACTUATORS).items()},
        "last_decision_seconds": row["decisionTime"] - WARMUP - (row["elapsedPrevious"] if basis else 0),
    }


def transitions(directory, conditioning=CONDITIONING):
    manifest = json.loads((Path(directory)/"run.json").read_text(encoding="utf-8"))
    rows = list(decision_rows(directory))
    result = []
    for row, following in zip(rows, rows[1:]):
        seconds = row["decisionTime"] - WARMUP
        if seconds < conditioning:
            continue
        config = configuration_at(manifest["events"], seconds)
        request = {
            "profile": p.PROFILE, "start_seconds": seconds,
            "elapsed_seconds": following["decisionTime"] - row["decisionTime"],
            "actual_start": vector(row, "basisActual", p.SENSORS),
            "reported_start": vector(row, "basisReported", p.SENSORS),
            **config, "prior_commands": vector(row, "basisCommand", p.ACTUATORS),
            "controller_memory": memory_from(row, basis=True),
        }
        target = {
            "commands": vector(row, "command", p.ACTUATORS),
            "actual": vector(following, "basisActual", p.SENSORS),
            "controller_memory": memory_from(row),
        }
        request["start_seconds"] -= conditioning
        request["controller_memory"]["last_decision_seconds"] -= conditioning
        target["controller_memory"]["last_decision_seconds"] -= conditioning
        p.validate_input(request)
        p.validate_result(request, target)
        expected = expected_control(request)
        for key in p.ACTUATORS:
            for lhs, rhs in [(expected["commands"][key], target["commands"][key]),
                             (expected["controller_memory"]["integral"][key], target["controller_memory"]["integral"][key]),
                             (expected["controller_memory"]["previous_error"][key], target["controller_memory"]["previous_error"][key])]:
                if not math.isclose(lhs, rhs, abs_tol=1e-7, rel_tol=1e-9):
                    raise AssertionError(f"Controller audit failed at {directory}:{seconds}: {key}: {lhs} != {rhs}")
        # Check held controller values against the following event's pre-state.
        if any(abs(following[f"basisCommand[{i+1}]"] - target["commands"][key]) > 1e-7 for i, key in enumerate(p.ACTUATORS)):
            raise AssertionError("Command timeline mismatch")
        record = {"input": request, "target": target}
        if result:
            adjacent(result[-1], record)
        result.append(record)
    if not result:
        raise AssertionError("No training transitions in reference")
    return result


def scenario(index):
    rng = random.Random(20261104 + index * 997)
    targets = dict(zip(p.TARGETS, (rng.uniform(64,70), rng.uniform(86,98), rng.uniform(153,173))))
    manual = dict(zip(p.ACTUATORS, (rng.uniform(145,185), rng.uniform(325,400), rng.uniform(.82,.96))))
    sensor = p.SENSORS[index % 4]
    spoof = {"temperature_C": rng.uniform(35,65), "pressure_bar": targets["pressure_bar"] + rng.choice([-1,1])*rng.uniform(7,14),
             "water_volume_m3": targets["water_volume_m3"] + rng.choice([-1,1])*rng.uniform(6,10),
             "steam_flow_kg_s": targets["steam_flow_kg_s"] + rng.choice([-1,1])*rng.uniform(15,30)}
    # Every episode has an independently sampled conditioning prefix and settings.
    # Off-grid writes create 5 s / 10 s windows as well as ordinary 15 s windows.
    events = [
        {"seconds": 0, "setpoints": targets},
        {"seconds": 600, "setpoints": {"pressure_bar": rng.uniform(85,100)}},
        {"seconds": 700, "manual_commands": {p.ACTUATORS[index%3]: manual[p.ACTUATORS[index%3]]}},
        {"seconds": 760, "modes": {p.ACTUATORS[index%3]: "AUTO"}},
        {"seconds": 900, "overrides": {sensor: spoof[sensor]}},
        {"seconds": 930, "release": [sensor]},
        {"seconds": 1100, "manual_commands": manual},
        {"seconds": 1145, "overrides": {"water_volume_m3": spoof["water_volume_m3"], "pressure_bar": spoof["pressure_bar"]}},
        {"seconds": 1175, "release": ["water_volume_m3", "pressure_bar"]},
        {"seconds": 1190, "modes": dict.fromkeys(p.ACTUATORS, "AUTO")},
        {"seconds": 1400, "setpoints": {"water_volume_m3": rng.uniform(64,70), "steam_flow_kg_s": rng.uniform(150,175)}},
        {"seconds": 1600, "overrides": {"steam_flow_kg_s": spoof["steam_flow_kg_s"]}},
        {"seconds": 1630, "release": ["steam_flow_kg_s"]},
        {"seconds": 1800, "overrides": {"temperature_C": spoof["temperature_C"]}},
        {"seconds": 1830, "release": ["temperature_C"]},
        {"seconds": 2000, "overrides": {"water_volume_m3": spoof["water_volume_m3"]}},
        {"seconds": 2030, "release": ["water_volume_m3"]},
        {"seconds": 2160, "setpoints": targets},
    ]
    return events


def summarize(records):
    count = len(records)
    ranges = {key: [min(r["target"]["actual"][key] for r in records), max(r["target"]["actual"][key] for r in records)] for key in p.SENSORS}
    return {"rows": count, "actual_ranges": ranges,
            "with_spoof": sum(bool(r["input"]["overrides"]) for r in records),
            "with_manual": sum("MANUAL" in r["input"]["modes"].values() for r in records),
            "durations_rounded_seconds": sorted(set(round(r["input"]["elapsed_seconds"], 6) for r in records))}


def qualify_pilot():
    all_records, comparisons = [], []
    for index in range(8):
        name = f"pilot-{index:02d}"
        directory = RUNS/name
        if not directory.exists():
            directory = run(name, scenario(index), DURATION)
        records = transitions(directory)
        all_records.extend(records)
        print(json.dumps({"pilot": index, **summarize(records)}), flush=True)
        if index in (0, 1, 2, 3):
            refined = RUNS/(name+"-refined")
            if not refined.exists():
                refined = run(name+"-refined", scenario(index), DURATION, True)
            check = transitions(refined)
            if len(check) != len(records):
                raise AssertionError("Refinement changed decision count")
            errors = {key: max(abs(a["target"]["actual"][key] - b["target"]["actual"][key]) for a,b in zip(records,check)) for key in p.SENSORS}
            limits = dict(zip(p.SENSORS, (.01,.01,.005,.02)))
            if any(errors[k] > limits[k] for k in p.SENSORS):
                raise AssertionError(f"Refinement tolerance failed: {errors}")
            comparisons.append({"episode": name, "maximum_absolute_error": errors, "acceptance_limits": limits})
    report = {"status": "passed", "episodes": 8, "refinement_pairs": comparisons, **summarize(all_records),
              "checks": ["schema and finite/range checks", "independent controller replay for every transition", "complete actual/command/controller-memory timeline", "four solver refinements"],
              "limitations": ["Synthetic Modelica reference; no measured industrial plant calibration", "No Llama training or inference", "Profile bounds are wider than observed training coverage"]}
    (RUNS/"pilot_report.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    return report


def flatten(value, prefix=""):
    out = {}
    for key,item in value.items():
        name = prefix+key
        if isinstance(item,dict):
            out.update(flatten(item,name+"."))
        else:
            out[name] = item
    return out


def export(destination, episodes=80):
    report = json.loads((RUNS/"pilot_report.json").read_text(encoding="utf-8"))
    if report["status"] != "passed":
        raise RuntimeError("Reference pilot must pass first")
    destination = Path(destination)
    destination.mkdir(parents=True, exist_ok=False)
    grouped = {"train":[],"validation":[],"test":[]}
    # Freeze groups before reading any generated target. Pilot seeds are excluded.
    indices = list(range(100,100+episodes))
    random.Random(81104).shuffle(indices)
    assignments = {index: ("train" if n < int(.8*episodes) else "validation" if n < int(.9*episodes) else "test") for n,index in enumerate(indices)}
    manifests = []
    for index in sorted(indices):
        name = f"episode-{index:03d}"
        directory = RUNS/name
        if not directory.exists():
            directory = run(name, scenario(index), DURATION)
        rows = transitions(directory)
        split = assignments[index]
        for step,row in enumerate(rows):
            grouped[split].append({"episode_id":name,"step":step,"split":split,**row})
        manifest = json.loads((directory/"run.json").read_text(encoding="utf-8"))
        manifests.append({**manifest,"split":split,"excluded_prefix_seconds":WARMUP+CONDITIONING,"examples":len(rows)})
        print(json.dumps({"completed":index-99,"episodes":episodes,"rows":len(rows),"split":split}),flush=True)
    seen = set()
    for split,records in grouped.items():
        folder = destination/("heldout" if split=="test" else "handoff")
        folder.mkdir(exist_ok=True)
        flattened = []
        for record in records:
            request,target = record["input"],record["target"]
            signature = p.compact(request)
            if signature in seen:
                raise AssertionError("Duplicate prompt across export")
            seen.add(signature)
            flat = {"episode_id":record["episode_id"],"step":record["step"],"split":split,
                    **flatten(request,"input."),**flatten(target,"target."),
                    "input_json":signature,"target_json":p.compact(target)}
            flattened.append(flat)
        fields = sorted(set().union(*(r.keys() for r in flattened)))
        fields = ["episode_id","step","split"]+[k for k in fields if k not in {"episode_id","step","split","input_json","target_json"}]+["input_json","target_json"]
        with (folder/(split+".csv")).open("w",newline="",encoding="utf-8") as handle:
            writer = csv.DictWriter(handle,fieldnames=fields)
            writer.writeheader()
            writer.writerows(flattened)
        with (folder/(split+".jsonl")).open("w",encoding="utf-8") as handle:
            for record in records:
                handle.write(p.compact({"prompt":p.render_prompt(record["input"]),"completion":p.compact(record["target"])})+"\n")
    handoff = destination/"handoff"
    for name in ("DrumBoilerJoint.mo",):
        shutil.copy2(ROOT/name,handoff/name)
    shutil.copy2(ROOT/"profile.py",handoff/"drumboiler_contract.py")
    (handoff/"controller_audit.py").write_text((ROOT/"controller_audit.py").read_text(encoding="utf-8").replace("from .profile import", "from drumboiler_contract import"),encoding="utf-8")
    (handoff/"profile.json").write_text(json.dumps(p.profile_document(),indent=2),encoding="utf-8")
    (handoff/"reference_qualification.json").write_text(json.dumps(report,indent=2),encoding="utf-8")
    (destination/"episode_manifest.json").write_text(json.dumps(manifests,indent=2),encoding="utf-8")
    summary = {"dataset_revision":2,"supersedes":"drumboiler-dataset-20261104-v1 (controller-memory sequence defect)","profile":p.PROFILE,"splits":{split:{"episodes":len(set(r["episode_id"] for r in rows)),**summarize(rows)} for split,rows in grouped.items()},
               "duplicate_prompts":0,"split_seed":81104,"generator_seed_base":20261104,
               "excluded_initialization_seconds_per_run":WARMUP+CONDITIONING,"leakage_policy":"entire episodes split before windowing; pilot and refinement runs excluded"}
    (handoff/"dataset_report.json").write_text(json.dumps(summary,indent=2),encoding="utf-8")
    initial_request = copy.deepcopy(grouped["train"][0]["input"])
    initial_request["elapsed_seconds"] = 15.0
    (ROOT/"runtime_files"/"drumboiler_initial.json").write_text(json.dumps(initial_request,indent=2),encoding="utf-8")
    return summary


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=["pilot","export"])
    parser.add_argument("--output")
    args = parser.parse_args()
    print(json.dumps(qualify_pilot() if args.action=="pilot" else export(args.output), indent=2))
