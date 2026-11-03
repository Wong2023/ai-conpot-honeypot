"""Isolated, immutable prompt study. Launch with run_prompt_comparison.ps1."""

import argparse
import copy
import hashlib
import json
import math
import multiprocessing as mp
import os
from pathlib import Path
import statistics
import time
import zipfile

import httpx

from conpot.core.plant_models import (
    AttemptBudget,
    OpenAIBackend,
    OllamaBackend,
    SYSTEM_PROMPT,
    messages_for,
    prepare_request,
)
from conpot.core.plant_prompts import (
    VARIANTS,
    TRANSITION_SCHEMA,
    system_prompt,
    teaching_examples,
)
from conpot.core.plant_simulation import PlantStore, initial_state, controls
from migration.compare_process_models import TokenCounter, TOKENIZER_SHA, check_model
from migration.prompt_cases import (
    development_cases,
    confirmation_cases,
    inspect_raw,
    critical,
)

ROOT = Path(__file__).resolve().parents[1]
SOURCE_FILES = (
    "conpot/core/plant_models.py",
    "conpot/core/plant_prompts.py",
    "conpot/core/plant_simulation.py",
    "migration/compare_process_models.py",
    "migration/process_scenarios.py",
    "migration/prompt_cases.py",
    "migration/compare_prompt_models.py",
    "migration/run_prompt_comparison.ps1",
    "migration/compose.prompt-comparison.yml",
    "migration/PROMPT_TUNING.md",
    "test_prompt_comparison.py",
    "local-model/model.lock.json",
)
SETTINGS = {
    "attempt_limit": 200,
    "probe_limit": 8,
    "development_steps": 80,
    "confirmation_steps": 112,
    "temperature": 0,
    "num_thread": 2,
    "num_gpu": 0,
    "num_ctx": 4096,
    "input_tokens": 3072,
    "output_tokens": 512,
    "request_seconds": 120,
    "total_seconds": 7200,
    "admission_bytes": 6 * 1024**3,
    "stop_bytes": 1024**3,
}


def dump(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(path.suffix + ".tmp")
    with temp.open("w", encoding="utf-8") as handle:
        json.dump(value, handle, indent=2, allow_nan=False)
        handle.write("\n")
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(temp, path)


class RunStopped(RuntimeError):
    pass


class Clock:
    value = 0.0

    def __call__(self):
        return self.value


def make_store(path, case):
    clock = Clock()
    store = PlantStore(path, clock=clock)
    state = initial_state(case["initial"])
    state["setpoints"].update(case.get("initial_setpoints", {}))
    for kind, key, value in case.get("initial_commands", []):
        if kind == "pump":
            state["coils"][key], state["modes"][key] = value, "MANUAL"
        elif kind == "override":
            state["overrides"][key] = value
        else:
            raise ValueError("unsupported fixture initialization")
    state["basis_controls"] = controls(state)
    store.initialize(state)
    return store, clock


def case_request(store, clock, case):
    start = store.snapshot(True)["simulation_time"]
    for offset, command in case["timed_commands"]:
        if not 0 <= offset <= case["duration"]:
            raise ValueError("fixture event outside interval")
        clock.value = start + offset
        store.apply([command])
    clock.value = start + case["duration"]
    request = store.request(clock.value)
    if request["to_time"] != clock.value:
        raise ValueError("runtime shortened experiment interval")
    return request


def freeze(output, tokenizer, model_source):
    manifest = {
        name: hashlib.sha256((ROOT / name).read_bytes()).hexdigest()
        for name in SOURCE_FILES
    }
    launch = json.loads((output / "launch.json").read_text())
    models = {"openai": "gpt-4o-mini", "ollama": {"status": "excluded"}}
    if "ollama" in launch.get("providers", ["openai", "ollama"]):
        model_lock = json.loads((ROOT / "local-model/model.lock.json").read_text())
        # Hosted-only runs never touch the local model cache.
        artifacts = {}
        for kind in ("weights", "modelfile"):
            item = model_lock[kind]
            path = model_source / item["filename"]
            with path.open("rb") as handle:
                digest = hashlib.file_digest(handle, "sha256").hexdigest()
            if path.stat().st_size != item["size"] or digest != item["sha256"]:
                raise ValueError("cached local artifact mismatch")
            artifacts[kind] = digest
        installed = json.loads((model_source / "installed.json").read_text())
        models.update(
            ollama=model_lock,
            installed_digest=installed["digest"],
            verified_artifacts=artifacts,
        )
    counter = TokenCounter(tokenizer)
    value = {
        "files": manifest,
        "settings": SETTINGS,
        "models": models,
        "tokenizer_sha256": TOKENIZER_SHA,
        "schema": TRANSITION_SCHEMA,
        "prompts": {v: system_prompt(v, SYSTEM_PROMPT) for v in VARIANTS},
        "examples": teaching_examples(),
        "development": development_cases(),
        "confirmation": confirmation_cases(),
        "launch": launch,
    }
    path = output / "freeze.json"
    if path.exists():
        if json.loads(path.read_text()) != json.loads(json.dumps(value)):
            raise ValueError("frozen experiment identity changed")
        return counter
    # Initial inputs are preflighted before any provider dispatch.
    counts = []
    import tempfile

    with tempfile.TemporaryDirectory() as directory:
        for i, case in enumerate(development_cases() + confirmation_cases()):
            store, clock = make_store(Path(directory) / f"{i}.json", case)
            request = case_request(store, clock, case)
            for variant in VARIANTS:
                prepare_request(request, counter, variant, True)
                counts.append(counter(messages_for(request, variant)))
        for example in teaching_examples():
            result = inspect_raw(json.dumps(example["output"]), example["input"], {})
            if result["issues"]:
                raise ValueError("incorrect teaching example")
    dump(path, value)
    with zipfile.ZipFile(output / "source.zip", "x", zipfile.ZIP_DEFLATED) as archive:
        for name in SOURCE_FILES:
            archive.write(ROOT / name, name)
    dump(
        output / "preflight.json",
        {
            "max_initial_tokens": max(counts),
            "model_calls": 0,
            "source_files": len(manifest),
            "examples_checked": 4,
        },
    )
    return counter


def check_host(output, require_admission=False):
    sample = json.loads((output / "host-memory.json").read_text())
    now = time.time()
    if not -5 <= now - sample["time"] <= 20:
        raise RunStopped("host_memory_monitor_stale")
    if sample["low_count"] >= 2:
        raise RunStopped("host_memory_below_1GiB")
    if require_admission and sample["available_bytes"] < SETTINGS["admission_bytes"]:
        raise RunStopped("local_admission_below_6GiB")
    launch = json.loads((output / "launch.json").read_text())
    if now >= launch["deadline_epoch"]:
        raise RunStopped("overall_deadline")
    return sample


def child_call(connection, provider, variant, request, tokenizer, url):
    backend = None
    started = time.perf_counter()
    try:
        counter = TokenCounter(Path(tokenizer))
        if provider == "openai":
            from openai import OpenAI

            client = OpenAI(
                api_key=os.environ["OPENAI_API_KEY"],
                base_url="https://api.openai.com/v1",
                timeout=120,
                max_retries=0,
                http_client=httpx.Client(trust_env=False),
            )
            backend = OpenAIBackend(
                client,
                "gpt-4o-mini",
                token_counter=counter,
                variant=variant,
                strict_input=True,
            )
        else:
            backend = OllamaBackend(
                url,
                "s7-honeypot-v2",
                timeout=120,
                token_counter=counter,
                variant=variant,
                strict_input=True,
                num_thread=2,
            )
        result = backend.advance(request)
        outcome = {"result": result}
    except Exception as error:
        outcome = {
            "error": type(error).__name__,
            "http_status": getattr(error, "status_code", None),
        }
    outcome.update(
        raw=getattr(backend, "last_raw", None),
        metrics=getattr(backend, "last_metrics", {}),
        finish=getattr(backend, "last_finish", None),
        model=getattr(backend, "last_model", None),
        refusal=getattr(backend, "last_refusal", None),
        latency_ms=(time.perf_counter() - started) * 1000,
    )
    try:
        connection.send(outcome)
    finally:
        connection.close()


def supervised(provider, variant, request, tokenizer, url, output):
    check_host(output)
    context = mp.get_context("spawn")
    parent, child = context.Pipe(duplex=False)
    process = context.Process(
        target=child_call, args=(child, provider, variant, request, str(tokenizer), url)
    )
    # Parent owns the single-flight ledger; failures after admission still consume.
    AttemptBudget(output / f"{provider}-budget.json", 200).consume()
    started = time.monotonic()
    process.start()
    child.close()
    try:
        while not parent.poll(0.25):
            check_host(output)
            if time.monotonic() - started >= 120:
                raise RunStopped("request_deadline_termination_uncertain")
            if not process.is_alive():
                raise RunStopped("worker_exit_termination_uncertain")
        value = parent.recv()
        process.join(5)
        if process.is_alive():
            raise RunStopped("worker_termination_uncertain")
        value["supervised_latency_ms"] = (time.monotonic() - started) * 1000
        return value
    except (EOFError, RunStopped) as error:
        return {
            "error": str(error) if isinstance(error, RunStopped) else "worker_eof",
            "abort": True,
            "termination_uncertain": True,
            "supervised_latency_ms": (time.monotonic() - started) * 1000,
        }
    finally:
        if process.is_alive():
            process.terminate()
            process.join(5)
            if process.is_alive():
                process.kill()
                process.join(5)
        parent.close()


def score_record(case, request, outcome, store):
    record = {
        "case": case["id"],
        "episode": case["episode"],
        "request": request,
        **outcome,
    }
    checked = inspect_raw(outcome.get("raw"), request, case)
    record.update(
        schema_valid=checked["schema_valid"],
        raw_issues=checked["issues"],
        runtime_accepted=False,
        rejection=None,
    )
    if outcome.get("error") or outcome.get("refusal"):
        record["raw_issues"] = sorted(
            set(record["raw_issues"] + ["generation_failure"])
        )
    if "result" in outcome:
        try:
            store.commit(request, outcome["result"])
            record["runtime_accepted"] = True
        except (ValueError, OSError) as error:
            record["rejection"] = type(error).__name__
    else:
        record["rejection"] = "no_usable_transition"
    record["passed"] = not record["raw_issues"] and record["runtime_accepted"]
    return record


def summary(records):
    times = sorted(r["latency_ms"] for r in records if "latency_ms" in r)
    independent = [r for r in records if r["episode"] == r["case"]]
    rollout = [r for r in records if r["episode"] != r["case"]]
    return {
        "planned": len(records),
        "attempted": sum(
            "raw" in r or r.get("termination_uncertain", False) for r in records
        ),
        "passed": sum(r.get("passed", False) for r in records),
        "raw_behavior_passes": sum(
            r.get("schema_valid", False) and not r.get("raw_issues") for r in records
        ),
        "schema_valid": sum(r.get("schema_valid", False) for r in records),
        "runtime_accepted": sum(r.get("runtime_accepted", False) for r in records),
        "critical_failures": sum(critical(r.get("raw_issues", [])) for r in records),
        "independent_passes": sum(r.get("passed", False) for r in independent),
        "rollout_passes": sum(r.get("passed", False) for r in rollout),
        "skipped": sum(bool(r.get("skipped")) for r in records),
        "p50_ms": statistics.median(times) if times else None,
        "p95_ms": times[math.ceil(len(times) * 0.95) - 1] if times else None,
        "missed_15s": sum(t >= 15000 for t in times),
    }


def select_candidate(development, prompt_lengths):
    return min(
        (v for v in ("B", "C", "D") if v in development),
        key=lambda v: (
            -development[v]["passed"],
            development[v]["critical_failures"],
            (
                development[v]["p50_ms"]
                if development[v]["p50_ms"] is not None
                else float("inf")
            ),
            prompt_lengths[v],
            v,
        ),
    )


def qualifies(development, candidate, baseline):
    return (
        development["passed"] >= 18
        and candidate["planned"] == 56
        and candidate["passed"] == 56
        and candidate["independent_passes"] == 16
        and candidate["rollout_passes"] == 40
        and candidate["critical_failures"] == 0
        and candidate["schema_valid"] == 56
        and candidate["passed"] > baseline["passed"]
    )


def evaluate(
    provider, variant, stage, cases, output, tokenizer, counter, url, identity
):
    destination = output / provider / stage / variant
    destination.mkdir(parents=True, exist_ok=False)
    stores, records, paired = {}, [], {}
    aborted = None
    for index, case in enumerate(cases):
        episode = case["episode"]
        path = destination / f"{index + 1:03}-{case['id']}.json"
        if aborted or (episode in stores and stores[episode][2]):
            record = {
                "case": case["id"],
                "episode": episode,
                "passed": False,
                "skipped": aborted or "prior_unusable_transition",
            }
        else:
            if episode not in stores:
                store, clock = make_store(
                    destination / "states" / f"{episode}.json", case
                )
                stores[episode] = [store, clock, False]
            store, clock, _ = stores[episode]
            request = case_request(store, clock, case)
            try:
                prepare_request(request, counter, variant, True)
                count = counter(messages_for(request, variant))
                outcome = supervised(provider, variant, request, tokenizer, url, output)
                record = score_record(case, request, outcome, store)
                record.update(
                    messages=messages_for(request, variant), input_tokens=count
                )
                reported_model = outcome.get("model")
                if outcome.get("metrics", {}).get("prompt_tokens", 0) > 3072:
                    aborted = "provider_input_token_budget_exceeded"
                if reported_model:
                    identity.setdefault("model", reported_model)
                    if reported_model != identity["model"]:
                        aborted = "provider_model_identity_changed"
                if provider == "ollama" and outcome.get("metrics", {}).get(
                    "prompt_eval_count"
                ) not in (None, count):
                    aborted = "tokenizer_template_count_mismatch"
                if outcome.get("abort"):
                    aborted = outcome["error"]
                if outcome.get("http_status") in (401, 403, 429) or outcome.get(
                    "error"
                ) in ("APITimeoutError", "ReadTimeout"):
                    aborted = "provider_unavailable_or_request_termination_uncertain"
                if case.get("semantic") == "pressure-base" and record["schema_valid"]:
                    paired[case["repeat"]] = inspect_raw(
                        outcome.get("raw"), request, case
                    )["parsed"]
                if case.get("semantic") == "pressure-force":
                    parsed = inspect_raw(outcome.get("raw"), request, case)["parsed"]
                    if case["repeat"] not in paired:
                        record["raw_issues"].append(
                            "causality_pressure_pair_unavailable"
                        )
                    elif parsed != paired[case["repeat"]]:
                        record["raw_issues"].append("causality_pressure_reporting")
                    record["passed"] = (
                        not record["raw_issues"] and record["runtime_accepted"]
                    )
                stores[episode][2] = not record["runtime_accepted"]
            except (RunStopped, ValueError, RuntimeError) as error:
                aborted = (
                    str(error)
                    if isinstance(error, RunStopped)
                    else type(error).__name__
                )
                record = {
                    "case": case["id"],
                    "episode": episode,
                    "request": request,
                    "passed": False,
                    "skipped": aborted,
                }
            if aborted:
                record["passed"] = False
                record["abort"] = aborted
        records.append(record)
        dump(path, record)
        print(
            f"{provider} {stage}/{variant} {index + 1}/{len(cases)} {case['id']} "
            f"{'PASS' if record.get('passed') else 'FAIL'}",
            flush=True,
        )
    result = summary(records)
    result["abort"] = aborted
    dump(destination / "summary.json", result)
    return result


def provider_run(args, counter):
    output, provider = args.output, args.provider
    destination = output / provider
    destination.mkdir(exist_ok=False)
    report = {
        "provider": provider,
        "status": "incomplete",
        "development": {},
        "confirmation": {},
        "qualified": False,
        "identity": {},
    }
    dump(destination / "report.json", report)
    try:
        check_host(output, require_admission=provider == "ollama")
        if provider == "ollama":
            identity = check_model(args.ollama_url, args.model_source)
            dump(destination / "model-verification.json", identity)
        elif not os.environ.get("OPENAI_API_KEY"):
            raise RunStopped("missing_api_credentials")
        probe = teaching_examples()[0]["input"]
        # Two generation probes per provider, charged to the same total ledger.
        for variant in ("A", "D"):
            outcome = supervised(
                provider, variant, probe, args.tokenizer, args.ollama_url, output
            )
            dump(destination / f"probe-{variant}.json", outcome)
            if outcome.get("abort"):
                raise RunStopped(outcome["error"])
            if (
                outcome.get("error")
                or not inspect_raw(outcome.get("raw"), probe, {})["schema_valid"]
            ):
                raise RunStopped("provider_format_probe_failed")
            report["identity"].setdefault("model", outcome.get("model"))
            if outcome.get("metrics", {}).get("prompt_tokens", 0) > 3072:
                raise RunStopped("provider_input_token_budget_exceeded")
            if outcome.get("model") != report["identity"]["model"]:
                raise RunStopped("provider_model_identity_changed")
            if provider == "ollama":
                if outcome["metrics"]["prompt_eval_count"] != counter(
                    messages_for(probe, variant)
                ):
                    raise RunStopped("tokenizer_template_count_mismatch")
                with httpx.Client(trust_env=False, timeout=15) as client:
                    loaded = client.get(args.ollama_url + "/api/ps").json()
                dump(destination / "residency.json", loaded)
                if any(m.get("size_vram", 0) for m in loaded.get("models", [])):
                    raise RunStopped("unexpected_gpu_residency")
        for variant in VARIANTS:
            result = evaluate(
                provider,
                variant,
                "development",
                development_cases(),
                output,
                args.tokenizer,
                counter,
                args.ollama_url,
                report["identity"],
            )
            report["development"][variant] = result
            dump(destination / "report.json", report)
            if result["abort"]:
                raise RunStopped(result["abort"])
        lengths = {v: counter(messages_for(probe, v)) for v in VARIANTS}
        selected = select_candidate(report["development"], lengths)
        report["selected"] = selected
        dump(
            destination / "selection.json",
            {
                "variant": selected,
                "development": report["development"],
                "prompt_tokens": lengths,
            },
        )
        for variant in ("A", selected):
            result = evaluate(
                provider,
                variant,
                "confirmation",
                confirmation_cases(),
                output,
                args.tokenizer,
                counter,
                args.ollama_url,
                report["identity"],
            )
            report["confirmation"][variant] = result
            dump(destination / "report.json", report)
            if result["abort"]:
                raise RunStopped(result["abort"])
        candidate = report["confirmation"][selected]
        report.update(
            status="complete",
            qualified=qualifies(
                report["development"][selected], candidate, report["confirmation"]["A"]
            ),
            latency_ready=candidate["p95_ms"] is not None
            and candidate["p95_ms"] < 15000,
        )
    except (RunStopped, ValueError, OSError, RuntimeError) as error:
        report["stop_reason"] = (
            str(error) if isinstance(error, RunStopped) else type(error).__name__
        )
    finally:
        budget = output / f"{provider}-budget.json"
        report["attempts"] = (
            json.loads(budget.read_text())["used"] if budget.exists() else 0
        )
        dump(destination / "report.json", report)
        render_report(output)
    return report


def render_report(output):
    lines = [
        "# Prompt comparison",
        "",
        "Synthetic contract evaluation; not physical qualification.",
        "",
    ]
    for provider in ("openai", "ollama"):
        path = output / provider / "report.json"
        if not path.exists():
            lines.extend([f"## {provider}", "", "Not evaluated.", ""])
            continue
        report = json.loads(path.read_text())
        lines.extend(
            [
                f"## {provider}",
                "",
                f"Status: {report['status']}. Attempts: {report.get('attempts', 0)}/200.",
                f"Stop reason: {report.get('stop_reason', 'none')}. Qualified: {report['qualified']}.",
                "",
                "| Stage | Variant | Passed/planned | Schema valid | Accepted | Skipped | p95 ms |",
                "| --- | --- | --- | --- | --- | --- | --- |",
            ]
        )
        for stage in ("development", "confirmation"):
            for variant, s in report.get(stage, {}).items():
                lines.append(
                    f"| {stage} | {variant} | {s['passed']}/{s['planned']} | {s['schema_valid']} | "
                    f"{s['runtime_accepted']} | {s['skipped']} | {s['p95_ms']} |"
                )
        lines.extend(
            [
                "",
                f"Provisional selection: {report.get('selected', 'none')}. "
                f"Latency ready: {report.get('latency_ready', False)}.",
                "",
            ]
        )
    lines.extend(
        [
            "No runtime promotion, training or physical-accuracy claim. Failed and skipped steps remain failures.",
            "Historical 3/20 results used an earlier guard version; compare these variants against the new A baseline.",
        ]
    )
    (output / "REPORT.md").write_text("\n".join(lines) + "\n", encoding="utf-8")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--tokenizer", type=Path, required=True)
    parser.add_argument("--model-source", type=Path, default=Path("/models"))
    parser.add_argument(
        "--provider", choices=("preflight", "openai", "ollama", "report"), required=True
    )
    parser.add_argument("--ollama-url", default="http://ollama:11434")
    args = parser.parse_args()
    if args.provider == "report":
        render_report(args.output)
        return
    launch = json.loads((args.output / "launch.json").read_text())
    if args.provider not in (
        "preflight",
        *launch.get("providers", ["openai", "ollama"]),
    ):
        raise ValueError("provider excluded from frozen experiment scope")
    counter = freeze(args.output, args.tokenizer, args.model_source)
    if args.provider == "preflight":
        print("Frozen preflight complete; zero generation calls.", flush=True)
    else:
        print(json.dumps(provider_run(args, counter)), flush=True)


if __name__ == "__main__":
    main()
