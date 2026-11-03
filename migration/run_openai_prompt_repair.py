"""Focused hosted-only check for the failure-driven prompt revision.

This runner calls one fixed OpenAI model and one prompt revision. It performs no
model or provider comparison and has no local-model execution path.
"""

import argparse
import hashlib
import json
import os
from pathlib import Path
import statistics
import time

import httpx
from openai import OpenAI

from conpot.core.plant_models import AttemptBudget, OpenAIBackend, messages_for
from conpot.core.plant_prompts import REPAIR_VARIANT, system_prompt
from migration.compare_process_models import TokenCounter, TOKENIZER_SHA
from migration.compare_prompt_models import case_request, make_store, score_record
from migration.prompt_cases import confirmation_cases, critical, development_cases

MODEL = "gpt-4o-mini"
VARIANT = REPAIR_VARIANT
ATTEMPT_LIMIT = 32
INPUT_LIMIT = 3072


def dump(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(
        json.dumps(value, indent=2, allow_nan=False) + "\n", encoding="utf-8"
    )
    os.replace(temporary, path)


def repair_cases():
    """Use the independent cases that exposed the observed hosted failures."""
    development = [
        case for case in development_cases() if case["episode"] == case["id"]
    ]
    confirmation = [
        case
        for case in confirmation_cases()
        if case["episode"] == case["id"] and case.get("repeat") == 0
    ]
    return development + confirmation


def freeze(output, tokenizer, counter):
    source = Path(__file__).resolve().parents[1]
    files = (
        "conpot/core/plant_models.py",
        "conpot/core/plant_prompts.py",
        "conpot/core/plant_simulation.py",
        "migration/process_scenarios.py",
        "migration/prompt_cases.py",
        "migration/run_openai_prompt_repair.py",
    )
    cases = repair_cases()
    counts = []
    import tempfile

    with tempfile.TemporaryDirectory() as directory:
        for index, case in enumerate(cases):
            store, clock = make_store(Path(directory) / f"{index}.json", case)
            request = case_request(store, clock, case)
            count = counter(messages_for(request, VARIANT))
            if count > INPUT_LIMIT:
                raise ValueError("repair prompt exceeds input token limit")
            counts.append(count)
    value = {
        "purpose": "single-model OpenAI prompt repair; no model comparison",
        "model": MODEL,
        "variant": VARIANT,
        "attempt_limit": ATTEMPT_LIMIT,
        "input_limit": INPUT_LIMIT,
        "temperature": 0,
        "max_output_tokens": 512,
        "request_timeout_seconds": 120,
        "tokenizer_sha256": hashlib.sha256(Path(tokenizer).read_bytes()).hexdigest(),
        "source_sha256": {
            name: hashlib.sha256((source / name).read_bytes()).hexdigest()
            for name in files
        },
        "system_prompt": system_prompt(VARIANT, "unused"),
        "cases": cases,
        "input_tokens": counts,
    }
    if value["tokenizer_sha256"] != TOKENIZER_SHA:
        raise ValueError("pinned tokenizer mismatch")
    dump(output / "freeze.json", value)
    return cases, counts


def run(output, tokenizer):
    output = Path(output)
    if output.exists() and any(output.iterdir()):
        raise ValueError("refusing to reuse a prompt-repair run directory")
    output.mkdir(parents=True, exist_ok=True)
    counter = TokenCounter(Path(tokenizer))
    cases, frozen_counts = freeze(output, tokenizer, counter)
    budget = AttemptBudget(output / "openai-budget.json", ATTEMPT_LIMIT)
    client = OpenAI(
        api_key=os.environ["OPENAI_API_KEY"],
        base_url="https://api.openai.com/v1",
        timeout=120,
        max_retries=0,
        http_client=httpx.Client(trust_env=False),
    )
    records = []
    identity = None
    stop_reason = None
    started = time.time()
    for index, case in enumerate(cases):
        store, clock = make_store(output / "states" / f"{index:02}.json", case)
        request = case_request(store, clock, case)
        input_tokens = counter(messages_for(request, VARIANT))
        if input_tokens != frozen_counts[index] or input_tokens > INPUT_LIMIT:
            stop_reason = "input_identity_or_budget_changed"
            break
        backend = OpenAIBackend(
            client,
            MODEL,
            budget=budget,
            token_counter=counter,
            variant=VARIANT,
            strict_input=True,
        )
        call_started = time.perf_counter()
        try:
            result = backend.advance(request)
            outcome = {"result": result}
        except Exception as error:
            outcome = {
                "error": type(error).__name__,
                "http_status": getattr(error, "status_code", None),
            }
        outcome.update(
            raw=backend.last_raw,
            metrics=backend.last_metrics,
            finish=backend.last_finish,
            model=backend.last_model,
            refusal=backend.last_refusal,
            latency_ms=(time.perf_counter() - call_started) * 1000,
        )
        record = score_record(case, request, outcome, store)
        record.update(
            input_tokens=input_tokens, messages=messages_for(request, VARIANT)
        )
        records.append(record)
        dump(output / "cases" / f"{index + 1:02}-{case['id']}.json", record)
        if outcome.get("model"):
            identity = identity or outcome["model"]
            if outcome["model"] != identity:
                stop_reason = "model_identity_changed"
        if outcome.get("metrics", {}).get("prompt_tokens", 0) > INPUT_LIMIT:
            stop_reason = "provider_input_token_budget_exceeded"
        if outcome.get("http_status") in (401, 403, 429) or outcome.get("error") in (
            "APITimeoutError",
            "ReadTimeout",
        ):
            stop_reason = "provider_unavailable"
        if stop_reason:
            break
    latencies = sorted(
        record["latency_ms"] for record in records if "latency_ms" in record
    )
    issue_counts = {}
    for record in records:
        for issue in record.get("raw_issues", []):
            issue_counts[issue] = issue_counts.get(issue, 0) + 1
    used = json.loads((output / "openai-budget.json").read_text())["used"]
    report = {
        "purpose": "single-model OpenAI prompt repair; no model comparison",
        "status": (
            "complete"
            if len(records) == len(cases) and not stop_reason
            else "incomplete"
        ),
        "stop_reason": stop_reason,
        "model": identity,
        "variant": VARIANT,
        "planned": len(cases),
        "attempted": len(records),
        "passed": sum(record.get("passed", False) for record in records),
        "schema_valid": sum(record.get("schema_valid", False) for record in records),
        "runtime_accepted": sum(
            record.get("runtime_accepted", False) for record in records
        ),
        "critical_failures": sum(
            critical(record.get("raw_issues", [])) for record in records
        ),
        "issue_counts": dict(sorted(issue_counts.items())),
        "attempt_budget_used": used,
        "attempt_budget_limit": ATTEMPT_LIMIT,
        "prompt_tokens": sum(
            record.get("metrics", {}).get("prompt_tokens", 0) for record in records
        ),
        "completion_tokens": sum(
            record.get("metrics", {}).get("completion_tokens", 0) for record in records
        ),
        "p50_ms": statistics.median(latencies) if latencies else None,
        "p95_ms": (
            latencies[max(0, int(len(latencies) * 0.95 + 0.999999) - 1)]
            if latencies
            else None
        ),
        "elapsed_seconds": time.time() - started,
    }
    dump(output / "report.json", report)
    return report


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--tokenizer", type=Path, required=True)
    args = parser.parse_args()
    print(json.dumps(run(args.output, args.tokenizer), indent=2))


if __name__ == "__main__":
    main()
