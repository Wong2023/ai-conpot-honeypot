"""Bounded matched evaluation. Invoke through run_process_comparison.ps1.

The caller owns unconditional Docker cleanup. Each inference has a separately
supervised process; uncertain termination aborts that provider's remaining run.
"""

import argparse
import hashlib
import json
import math
import multiprocessing as mp
import os
import statistics
import time
import zipfile
from urllib.parse import urlsplit
from pathlib import Path

import httpx

from conpot.core.plant_models import (
    AttemptBudget,
    OpenAIBackend,
    OllamaBackend,
    messages_for,
    prepare_request,
)
from conpot.core.plant_simulation import PlantStore
from migration.process_scenarios import scenarios, score

TOKENIZER_SHA = "6b9e4e7fb171f92fd137b777cc2714bf87d11576700a1dcd7a399e7bbe39537b"
ROOT = Path(__file__).resolve().parents[1]


def dump(path, value):
    path.write_text(
        json.dumps(value, indent=2, allow_nan=False) + "\n", encoding="utf-8"
    )


class TokenCounter:
    def __init__(self, path):
        from tokenizers import Tokenizer

        if hashlib.sha256(Path(path).read_bytes()).hexdigest() != TOKENIZER_SHA:
            raise ValueError("pinned tokenizer hash mismatch")
        self.tokenizer = Tokenizer.from_file(str(path))

    def __call__(self, messages):
        if [m["role"] for m in messages] != ["system", "user"]:
            raise ValueError("unsupported pinned message template")
        text = (
            "<|begin_of_text|>"
            + "".join(
                "<|start_header_id|>"
                + m["role"]
                + "<|end_header_id|>\n\n"
                + m["content"]
                + "<|eot_id|>"
                for m in messages
            )
            + "<|start_header_id|>assistant<|end_header_id|>\n\n"
        )
        return len(self.tokenizer.encode(text, add_special_tokens=False).ids)


def child_call(connection, provider, request, budget_path, url):
    backend = None
    started = time.perf_counter()
    try:
        if provider == "openai":
            from openai import OpenAI

            client = OpenAI(
                api_key=os.environ["OPENAI_API_KEY"],
                base_url=os.environ.get("AI_BASE_URL") or None,
                timeout=120,
                max_retries=0,
                http_client=httpx.Client(trust_env=False),
            )
            backend = OpenAIBackend(
                client, "gpt-4o-mini", AttemptBudget(budget_path, 20)
            )
        else:
            backend = OllamaBackend(url, "s7-honeypot-v2", timeout=120)
        result = backend.advance(request)
        connection.send(
            {
                "result": result,
                "metrics": backend.last_metrics,
                "raw": backend.last_raw,
                "latency_ms": (time.perf_counter() - started) * 1000,
            }
        )
    except Exception as error:
        connection.send(
            {
                "error": type(error).__name__,
                "http_status": getattr(error, "status_code", None),
                "raw": getattr(backend, "last_raw", None),
                "metrics": getattr(backend, "last_metrics", {}),
                "latency_ms": (time.perf_counter() - started) * 1000,
            }
        )
    finally:
        connection.close()


def supervised(provider, request, budget, url):
    context = mp.get_context("spawn")
    parent, child = context.Pipe(duplex=False)
    process = context.Process(
        target=child_call, args=(child, provider, request, str(budget), url)
    )
    started = time.perf_counter()
    process.start()
    child.close()
    try:
        if not parent.poll(120):
            process.terminate()
            process.join(5)
            return {
                "error": "SupervisedDeadline",
                "termination_uncertain": True,
                "latency_ms": (time.perf_counter() - started) * 1000,
            }
        value = parent.recv()
        value["supervised_latency_ms"] = (time.perf_counter() - started) * 1000
        process.join(5)
        return value
    except EOFError:
        return {
            "error": "WorkerExited",
            "termination_uncertain": True,
            "latency_ms": (time.perf_counter() - started) * 1000,
        }
    finally:
        parent.close()
        if process.is_alive():
            process.terminate()
            process.join(5)


def freeze(directory):
    paths = [
        Path("conpot/core/plant_simulation.py"),
        Path("conpot/core/plant_models.py"),
        Path("conpot/protocols/modbus/ai_honeypot.py"),
        Path("conpot/protocols/modbus/slave.py"),
        Path("conpot/protocols/s7comm/s7.py"),
        Path("migration/process_scenarios.py"),
        Path("migration/compare_process_models.py"),
        Path("local-model/model.lock.json"),
    ]
    manifest = {
        str(p): hashlib.sha256((ROOT / p).read_bytes()).hexdigest() for p in paths
    }
    value = {
        "files": manifest,
        "cases": scenarios(),
        "temperature": 0,
        "max_output_tokens": 512,
        "deadline_seconds": 120,
        "hosted_attempt_limit": 20,
        "context_tokens": 4096,
        "max_input_tokens": 3072,
    }
    value = json.loads(json.dumps(value))
    path = directory / "freeze.json"
    if path.exists():
        if json.loads(path.read_text()) != value:
            raise ValueError("frozen comparison sources changed")
    else:
        dump(path, value)
        with zipfile.ZipFile(
            directory / "source.zip", "x", zipfile.ZIP_DEFLATED
        ) as archive:
            for p in paths:
                archive.write(ROOT / p, str(p))


def check_model(url, source):
    lock = json.loads((ROOT / "local-model/model.lock.json").read_text())
    verified = {}
    for name in ("weights", "modelfile"):
        artifact = lock[name]
        path = source / artifact["filename"]
        with path.open("rb") as handle:
            digest = hashlib.file_digest(handle, "sha256").hexdigest()
        if path.stat().st_size != artifact["size"] or digest != artifact["sha256"]:
            raise ValueError("cached model artifact mismatch")
        verified[name] = digest
    installation = json.loads((source / "installed.json").read_text())
    with httpx.Client(trust_env=False, timeout=15) as client:
        tags = client.get(url + "/api/tags").json()["models"]
        tag = next(m for m in tags if m["name"] == "s7-honeypot-v2:latest")
        if tag["digest"] != installation["digest"]:
            raise ValueError("installed Ollama model digest mismatch")
        response = client.post(url + "/api/show", json={"model": "s7-honeypot-v2"})
        response.raise_for_status()
        template = response.json()["template"]
        expected = (
            (source / "Modelfile")
            .read_text()
            .split('TEMPLATE """', 1)[1]
            .split('"""', 1)[0]
        )
        if template != expected:
            raise ValueError("installed model template mismatch")
    return {
        "verified_artifacts": verified,
        "digest": tag["digest"],
        "template_sha256": hashlib.sha256(template.encode()).hexdigest(),
        "revision": lock["revision"],
    }


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--provider", choices=("openai", "ollama", "preflight"), required=True
    )
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--tokenizer", type=Path, required=True)
    parser.add_argument("--model-source", type=Path, default=Path("/models"))
    parser.add_argument("--ollama-url", default="http://ollama:11434")
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    freeze(args.output)
    destination = args.output / args.provider
    destination.mkdir(exist_ok=False)
    counter = TokenCounter(args.tokenizer)
    if args.provider == "preflight":
        origin = urlsplit(os.environ.get("AI_BASE_URL") or "https://api.openai.com/v1")
        if (
            origin.scheme != "https"
            or origin.hostname != "api.openai.com"
            or not os.environ.get("OPENAI_API_KEY")
        ):
            raise ValueError(
                "comparison requires the existing official OpenAI configuration"
            )
        verification = check_model(args.ollama_url, args.model_source)
        counts = []
        for index, case in enumerate(scenarios()):
            store = PlantStore(destination / f"case-{index}.json")
            store.initialize(case["initial"])
            store.apply(case["commands"])
            request = prepare_request(store.request(15), counter)
            counts.append(counter(messages_for(request)))
        dump(
            destination / "verified.json",
            {
                "model": verification,
                "max_initial_input_tokens": max(counts),
                "tokenizer_sha256": TOKENIZER_SHA,
                "model_calls": 0,
            },
        )
        print(
            "Preflight passed: pinned weights/template/tokenizer verified; zero generation calls.",
            flush=True,
        )
        return
    if args.provider == "ollama":
        dump(
            destination / "model-verification.json",
            check_model(args.ollama_url, args.model_source),
        )
        with httpx.Client(trust_env=False, timeout=120) as client:
            started = time.perf_counter()
            response = client.post(
                args.ollama_url + "/api/generate",
                json={
                    "model": "s7-honeypot-v2",
                    "prompt": "Reply OK",
                    "stream": False,
                    "options": {
                        "num_predict": 1,
                        "num_ctx": 4096,
                        "num_thread": 16,
                        "num_gpu": 0,
                    },
                    "keep_alive": -1,
                },
            )
            response.raise_for_status()
            dump(
                destination / "warmup.json",
                {
                    "elapsed_seconds": time.perf_counter() - started,
                    "response": response.json(),
                },
            )
            loaded = client.get(args.ollama_url + "/api/ps")
            loaded.raise_for_status()
            residency = loaded.json()
            if any(model.get("size_vram", 0) for model in residency.get("models", [])):
                raise ValueError("comparison requires CPU-only model residency")
            dump(destination / "residency.json", residency)
    stores, records = {}, []
    for index, case in enumerate(scenarios()):
        episode = case["episode"]
        if episode not in stores:
            clock = type(
                "Clock", (), {"value": 0.0, "__call__": lambda self: self.value}
            )()
            store = PlantStore(destination / (episode + ".state.json"), clock=clock)
            store.initialize(case["initial"])
            stores[episode] = (store, clock)
        store, clock = stores[episode]
        if store.snapshot(True)["status"] == "error":
            records.append(
                {
                    "case": case["id"],
                    "error": "PriorRolloutFailure",
                    "issues": ["no_valid_preceding_state"],
                }
            )
            continue
        store.apply(case["commands"])
        clock.value += 15
        request = prepare_request(store.request(), counter)
        record = {
            "case": case["id"],
            "request": request,
            "messages": messages_for(request),
            "input_tokens": counter(messages_for(request)),
        }
        outcome = supervised(
            args.provider, request, args.output / "hosted-budget.json", args.ollama_url
        )
        record.update(outcome)
        record["issues"] = []
        if args.provider == "ollama" and outcome.get("metrics", {}).get(
            "prompt_eval_count"
        ) not in (None, record["input_tokens"]):
            record["issues"].append("tokenizer_template_count_mismatch")
        if "result" in outcome:
            try:
                store.commit(request, outcome["result"])
                record["issues"].extend(score(case, request, outcome["result"]))
            except ValueError:
                record["issues"] = ["transition_authority_rejected"]
                store.failure(ValueError())
        else:
            record["issues"] = [outcome["error"]]
            store.failure(RuntimeError())
        records.append(record)
        dump(destination / f"{index + 1:02d}-{case['id']}.json", record)
        print(
            f"{args.provider}: {case['id']} {'PASS' if not record['issues'] else 'FAIL'} {outcome.get('latency_ms', 0):.0f}ms",
            flush=True,
        )
        if (
            outcome.get("termination_uncertain")
            or "tokenizer_template_count_mismatch" in record["issues"]
        ):
            break
    times = sorted(r["latency_ms"] for r in records if "latency_ms" in r)
    summary = {
        "provider": args.provider,
        "evaluated_calls": len(times),
        "cases": len(records),
        "behavior_passes": sum(not r["issues"] for r in records),
        "valid_transitions": sum(
            "result" in r and "transition_authority_rejected" not in r["issues"]
            for r in records
        ),
        "p50_ms": statistics.median(times) if times else None,
        "p95_ms": times[math.ceil(len(times) * 0.95) - 1] if times else None,
        "missed_15_second_deadlines": sum(t > 15000 for t in times),
        "scope": "prototype behavior; not real-boiler fidelity",
        "issues": {r["case"]: r["issues"] for r in records if r["issues"]},
    }
    dump(destination / "summary.json", summary)
    print(json.dumps(summary), flush=True)


if __name__ == "__main__":
    main()
