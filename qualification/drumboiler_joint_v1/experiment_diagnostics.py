"""Read-only supplemental analysis of the frozen experiment; no new thresholds."""

import argparse
import hashlib
import json
import math
from pathlib import Path


def validate_schema(value, schema):
    kind = schema["type"]
    if kind == "object":
        assert isinstance(value, dict) and set(value) == set(schema["required"])
        for key, field in schema["properties"].items():
            validate_schema(value[key], field)
    elif kind == "boolean":
        assert type(value) is bool
    elif kind == "number":
        assert type(value) in (int, float) and math.isfinite(value)
    else:
        raise AssertionError(kind)


def analyze(directory):
    directory = Path(directory)
    rows = json.loads((directory / "records.json").read_text())
    schema = json.loads((directory / "protocol.json").read_text())["schema"]
    valid = 0
    for row in rows:
        validate_schema(row["outcome"]["result"], schema)
        valid += 1
    result = {"complete_schema_valid_replies":valid, "records_sha256":hashlib.sha256((directory / "records.json").read_bytes()).hexdigest(), "rollout_endpoints":{}, "manual_command_errors":[], "positive_duration_independent":{}}
    for stage in ("canonical", "reference_informed"):
        part = [r for r in rows if r["stage"] == stage and r["input"]["elapsed_seconds"] > 0]
        result["positive_duration_independent"][stage] = {"attempted":len(part), "all_criteria_passed":sum(r["score"]["pass"] for r in part), "physics_passed":sum(r["score"].get("physics_within_screening_limits",False) for r in part)}
    for stage in ("ordinary_rollout", "spoof_recovery_rollout"):
        part = [r for r in rows if r["stage"] == stage]
        if part:
            last = part[-1]
            result["rollout_endpoints"][stage] = {"from_seconds":part[0]["input"]["start_seconds"], "to_seconds":last["input"]["start_seconds"] + last["input"]["elapsed_seconds"], "actual_prediction":last["outcome"]["result"]["actual"], "reference":last["reference_target"]["actual"], "absolute_error":last["score"]["sensor_absolute_error"], "committed":last["accepted"]}
    for row in rows:
        for key, mode in row["input"]["modes"].items():
            if mode == "MANUAL":
                error = abs(row["outcome"]["result"]["commands"][key] - row["input"]["manual_commands"][key])
                if error > 1e-7:
                    result["manual_command_errors"].append({"stage":row["stage"], "case":row["id"], "actuator":key, "absolute_error":error})
    (directory / "diagnostics.json").write_text(json.dumps(result,indent=2),encoding="utf-8")
    print(json.dumps(result,indent=2))


if __name__ == "__main__":
    parser=argparse.ArgumentParser(); parser.add_argument("directory")
    analyze(parser.parse_args().directory)
