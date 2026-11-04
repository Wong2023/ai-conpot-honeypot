"""Read-only independent reconciliation of frozen API qualification evidence."""

import argparse
from collections import Counter
import hashlib
import importlib.util
import json
import math
from pathlib import Path


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)


def load_module(path, name):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def audit(directory):
    issues = []
    freeze = json.loads((directory / "freeze.json").read_text())
    for name, expected in freeze.items():
        if digest(directory / name) != expected:
            issues.append("changed frozen artifact:" + name)
    policy = json.loads((directory / "policy.json").read_text())
    budget = json.loads((directory / "budget.json").read_text())
    attempts = [
        json.loads(p.read_text())
        for p in sorted((directory / "attempts").glob("*.json"))
    ]
    if (
        len(attempts) != budget["used"]
        or budget["used"] > 160
        or budget["limit"] != 160
    ):
        issues.append("global attempt reconciliation")
    if [a["number"] for a in attempts] != list(range(1, budget["used"] + 1)):
        issues.append("attempt sequence")
    by_stage = Counter(a["stage"] for a in attempts)
    allocations = json.loads((directory / "allocations.json").read_text())
    if any(
        allocations.get(k, 0) != by_stage[k] or by_stage[k] > cap
        for k, cap in policy["stage_attempt_limits"].items()
    ):
        issues.append("stage budget reconciliation")
    observed = Counter()
    reports = {}
    for folder in sorted(p.parent for p in directory.glob("*/report.json")):
        source = json.loads((folder / "source.json").read_text())
        for name, expected in source.items():
            if digest(folder / "source" / name) != expected:
                issues.append(folder.name + ": source archive mismatch " + name)
        rubric = load_module(folder / "source/migration/api_cases.py", "frozen_rubric")
        contract = load_module(
            folder / "source/conpot/core/plant_contract.py", "frozen_contract"
        )
        prompt = (folder / "prompt.txt").read_text(encoding="utf-8")
        if prompt != contract.prompt():
            issues.append(folder.name + ": prompt archive mismatch")
        records = json.loads((folder / "records.json").read_text())
        report = json.loads((folder / "report.json").read_text())
        reports[folder.name] = report
        for record in records:
            expected = rubric.inspect_raw(
                record["request"], record["outcome"].get("raw")
            )
            if expected != record["raw_score"]:
                issues.append(record["id"] + ": independent raw score mismatch")
            if record["messages"][0]["content"] != prompt or json.loads(
                record["messages"][1]["content"]
            ) != contract.model_input(record["request"]):
                issues.append(record["id"] + ": request/message mismatch")
            passed = bool(
                record["runtime_accepted"]
                and not expected["issues"]
                and not record["outcome"].get("stop_reason")
            )
            if folder.name == "integration":
                passed = passed and record["protocol_checks_passed"]
            if passed != record["passed"]:
                issues.append(record["id"] + ": pass mismatch")
            observed[
                canonical(
                    {
                        "stage": report["stage"],
                        "request": record["request"],
                        "outcome": record["outcome"],
                    }
                )
            ] += 1
        count = sum(r["passed"] for r in records)
        latencies = sorted(
            r["outcome"]["latency_ms"] for r in records if "latency_ms" in r["outcome"]
        )
        p95 = latencies[math.ceil(len(latencies) * 0.95) - 1] if latencies else None
        qualified = (
            len(records) == report["planned"]
            and count == report["planned"]
            and p95 is not None
            and p95 < 15000
            and not report["stop_reason"]
        )
        if (
            report["passed"] != count
            or report["evaluated"] != len(records)
            or report["skipped"] != report["planned"] - len(records)
            or report["p95_ms"] != p95
            or report["qualified"] != qualified
        ):
            issues.append(folder.name + ": report reconciliation")
        if folder.name == "confirmation":
            for name in ("normal", "attack"):
                steps = [r for r in records if r["id"].startswith(name + "-")]
                for previous, current in zip(steps, steps[1:]):
                    if (
                        not previous["passed"]
                        or current["request"]["actual"]
                        != previous["outcome"]["result"]["actual"]
                        or current["request"]["from_time"]
                        != previous["request"]["to_time"]
                    ):
                        issues.append(
                            name
                            + ": rollout history substituted or continued after rejection"
                        )
    dispatched = Counter(
        canonical(
            {"stage": a["stage"], "request": a["request"], "outcome": a.get("outcome")}
        )
        for a in attempts
    )
    if dispatched != observed:
        issues.append("attempts and scored records differ")
    final = json.loads((directory / "qualification.json").read_text())
    qualified = all(
        name in reports and reports[name]["qualified"]
        for name in ("confirmation", "integration")
    )
    if final["qualified"] != qualified:
        issues.append("final qualification mismatch")
    memory = [
        json.loads(line)
        for line in (directory / "host-memory.ndjson").read_text().splitlines()
    ]
    models = sorted(
        {
            a.get("outcome", {}).get("model")
            for a in attempts
            if a.get("outcome", {}).get("model")
        }
    )
    if len(models) > 1:
        issues.append("multiple model identities")
    return {
        "issues": issues,
        "qualified": qualified,
        "attempts": len(attempts),
        "stage_attempts": dict(by_stage),
        "model_identities": models,
        "minimum_available_bytes": min(s["available_bytes"] for s in memory),
        "prompt_tokens": sum(
            a.get("outcome", {}).get("usage", {}).get("prompt_tokens", 0)
            for a in attempts
        ),
        "completion_tokens": sum(
            a.get("outcome", {}).get("usage", {}).get("completion_tokens", 0)
            for a in attempts
        ),
        "limits": "Artifact integrity and recorded behavior audit; not independent real-plant validation",
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run_dir", type=Path)
    args = parser.parse_args()
    result = audit(args.run_dir)
    print(json.dumps(result, indent=2))
    raise SystemExit(bool(result["issues"]))
