"""Sequential, evidence-first model qualification. Run with python -m qualification.run.

A timed-out client cannot prove Ollama stopped: the run aborts and never retries.
Development and evaluation artifacts are separate, and evaluation requires a freeze.
"""

import argparse
import hashlib
import http.client
import json
import math
import os
from pathlib import Path
import subprocess
import sys
import time
from urllib.parse import urlsplit
from datetime import datetime, timezone

from .contract import (
    Rejection,
    assess,
    interpolate,
    output_schema,
    strict_json,
    validate,
)

ROOT = Path(__file__).resolve().parents[1]
HERE = Path(__file__).resolve().parent
SETTINGS = {
    "num_ctx": 4096,
    "temperature": 0.2,
    "num_predict": 768,
    "num_gpu": 0,
    "num_thread": 16,
}
SEEDS = [13, 17, 23]
TIMEOUT = 300
FROZEN_FILES = [
    "qualification/__init__.py",
    "qualification/contract.py",
    "qualification/run.py",
    "qualification/prompt.txt",
    "qualification/scenarios.json",
    "qualification/compose.yaml",
    "qualification/monitor_workload.py",
    "local-model/model.lock.json",
    "local-model/initialize.py",
    "Dockerfile.model-init",
    "Dockerfile.dashboard-importer",
    "elasticsearch/setup_resources.py",
    "kibana/import_dashboards.py",
    "qualification/capture_environment.ps1",
]
FROZEN_FILES += [
    str(path.relative_to(ROOT)).replace("\\", "/")
    for directory in (
        "logstash/pipeline",
        "logstash/config",
        "elasticsearch/templates",
        "kibana/dashboards",
    )
    for path in sorted((ROOT / directory).glob("*"))
    if path.is_file()
]


def utc():
    return datetime.now(timezone.utc).isoformat()


def digest(path):
    result = hashlib.sha256()
    with Path(path).open("rb") as source:
        for block in iter(lambda: source.read(1024 * 1024), b""):
            result.update(block)
    return result.hexdigest()


def save(path, value):
    path = Path(path)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(
        json.dumps(value, indent=2, allow_nan=False) + "\n", encoding="utf-8"
    )
    temporary.replace(path)


def load(path):
    return strict_json(Path(path).read_text(encoding="utf-8-sig"))


def selected_input_paths(dataset_path=None, prompt_path=None):
    """Resolve experiment inputs inside the read-only mounted worktree.

    Relative CLI paths are relative to the project root. Canonical repo paths
    distinguish identical content deliberately selected from different files.
    """
    paths = {}
    for kind, value, default in (
        ("dataset", dataset_path, HERE / "scenarios.json"),
        ("prompt", prompt_path, HERE / "prompt.txt"),
    ):
        candidate = Path(value) if value is not None else default
        if not candidate.is_absolute():
            candidate = ROOT / candidate
        candidate = candidate.resolve(strict=True)
        if not candidate.is_relative_to(ROOT.resolve()) or not candidate.is_file():
            raise ValueError("Selected " + kind + " must be a file inside the worktree")
        paths[kind] = candidate
    return paths


def input_selection(paths, contents=None):
    """Record exact input bytes and their real paths, without canonical aliases."""
    return {
        kind: {
            "path": str(path.relative_to(ROOT.resolve())).replace("\\", "/"),
            "sha256": (
                hashlib.sha256(contents[kind]).hexdigest()
                if contents is not None
                else digest(path)
            ),
        }
        for kind, path in paths.items()
    }


def fingerprint(dataset_path=None, prompt_path=None):
    paths = selected_input_paths(dataset_path, prompt_path)
    names = [
        name
        for name in FROZEN_FILES
        if name not in ("qualification/scenarios.json", "qualification/prompt.txt")
    ]
    names.extend(
        str(path.relative_to(ROOT.resolve())).replace("\\", "/")
        for path in paths.values()
    )
    return {name: digest(ROOT / name) for name in names}


def freeze(path, dataset_path=None, prompt_path=None):
    if Path(path).exists():
        raise ValueError("A freeze cannot be overwritten; use a new explicit file")
    paths = selected_input_paths(dataset_path, prompt_path)
    validate_cases(load(paths["dataset"]), require_frozen=True)
    save(
        path,
        {
            "created_at": utc(),
            "files": fingerprint(paths["dataset"], paths["prompt"]),
            "selected_inputs": input_selection(paths),
            "settings": SETTINGS,
            "seeds": SEEDS,
            "hard_timeout_s": TIMEOUT,
            "playback_step_s": 2,
            "base_commit": "c860b98cb9072639f5aae19a234acf5424a406b3",
            "target_upstream_commit": "c9245e6cb0fe7166298068dc983f273ad282f0de",
        },
    )


def validate_cases(dataset, require_frozen=False):
    if require_frozen and dataset.get("freeze", {}).get("status") != "frozen":
        raise ValueError("Evaluation and freeze require dataset freeze.status = frozen")
    cases = dataset["scenarios"]
    if len(cases) != 30 or dataset["evaluation_seeds"] != SEEDS:
        raise ValueError(
            "Frozen evaluation must have 30 cases and the three recorded seeds"
        )
    if len({case["id"] for case in cases}) != 30:
        raise ValueError("Duplicate evaluation IDs")
    for case in cases + dataset["development_examples"]:
        if not case["expectations"]:
            raise ValueError("Every case needs predefined semantic rules")
        history = case["input"]["history"]
        if len(history) > 15 or len({item["id"] for item in history}) != len(history):
            raise ValueError("History must be bounded with unique IDs")
        offsets = [item["offset_s"] for item in history]
        if offsets != sorted(offsets) or any(value > 0 for value in offsets):
            raise ValueError("History must be ordered and precede the anchor")
        for rule in case["expectations"]:
            if (
                rule["rule"] not in ("range", "delta")
                or rule["sensor"] not in ("temperature", "pressure", "water_level")
                or rule["from_s"] not in range(0, 181, 30)
                or rule["to_s"] not in range(0, 181, 30)
                or rule["from_s"] > rule["to_s"]
                or rule["min"] > rule["max"]
            ):
                raise ValueError("Invalid frozen semantic rule")


def api(url, method, path, payload=None, timeout=15):
    parsed = urlsplit(url)
    if parsed.scheme != "http" or not parsed.hostname or parsed.path not in ("", "/"):
        raise ValueError("Use the isolated internal HTTP Ollama URL")
    connection = http.client.HTTPConnection(
        parsed.hostname, parsed.port or 80, timeout=timeout
    )
    try:
        connection.request(
            method,
            path,
            body=json.dumps(payload).encode() if payload else None,
            headers={"Content-Type": "application/json"},
        )
        response = connection.getresponse()
        raw = response.read(8 * 1024 * 1024 + 1)
        return response.status, raw
    finally:
        connection.close()


def api_json(url, method, path, payload=None):
    status, raw = api(url, method, path, payload)
    if status != 200:
        raise ValueError(f"Preflight {path}: HTTP {status}")
    return strict_json(raw.decode("utf-8"))


def request_worker(request_path, response_path):
    request = load(request_path)
    try:
        status, raw = api(request["url"], "POST", "/api/chat", request["body"], TIMEOUT)
        Path(response_path + ".raw").write_bytes(raw)
        save(
            response_path,
            {"http_status": status, "received_at": utc(), "body_bytes": len(raw)},
        )
        return 0
    except Exception as error:
        save(
            response_path,
            {
                "transport_error": f"{type(error).__name__}: {error}",
                "received_at": utc(),
                "server_termination_uncertain": True,
            },
        )
        return 2


def monitor_status(path, baseline=None):
    status = load(path)
    age = time.time() - status["updated_at"]
    if age < -5 or age > 20 or not status["healthy"] or status["last_error"]:
        raise ValueError("Monitoring workload is stale or unhealthy: " + str(status))
    if status["indexed_records"] < 1 or status["query_successes"] < 1:
        raise ValueError("Monitoring workload has not proven ingestion and queries")
    if baseline is not None:
        if status["run_id"] != baseline["run_id"]:
            raise ValueError("Monitoring workload restarted during evaluation")
        if status["unhealthy_samples"] != baseline["unhealthy_samples"]:
            raise ValueError(
                "Monitoring workload had an unhealthy sample during evaluation"
            )
        if status["query_samples"] < baseline["query_samples"]:
            raise ValueError("Monitoring counters moved backwards")
    return status


def provenance(url, model_dir, lock):
    """Verify imported model identity, configured context, and CPU-only execution."""
    import importlib.util

    files = {}
    for key in ("weights", "modelfile"):
        artifact = lock[key]
        if Path(artifact["filename"]).name != artifact["filename"]:
            raise ValueError("Pinned artifact filename must be a plain basename")
        path = Path(model_dir) / artifact["filename"]
        if (
            path.stat().st_size != artifact["size"]
            or digest(path) != artifact["sha256"]
        ):
            raise ValueError("Pinned artifact verification failed: " + key)
        files[key] = {"size": artifact["size"], "sha256": artifact["sha256"]}

    initializer_path = ROOT / "local-model/initialize.py"
    spec = importlib.util.spec_from_file_location(
        "qualification_pinned_initializer", initializer_path
    )
    initializer = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(initializer)
    expected_template, expected_parameters = initializer.parse_modelfile(
        (Path(model_dir) / lock["modelfile"]["filename"]).read_text(encoding="utf-8"),
        lock["weights"]["filename"],
    )
    expected_parameters["num_ctx"] = 4096
    marker = load(Path(model_dir) / "installed.json")
    expected_fingerprint = hashlib.sha256(
        json.dumps({"lock": lock, "context": 4096}, sort_keys=True).encode()
    ).hexdigest()
    if (
        marker.get("fingerprint") != expected_fingerprint
        or marker.get("model") != lock["model_name"]
        or marker.get("revision") != lock["revision"]
    ):
        raise ValueError(
            "Independent initializer marker does not match locked artifacts/context"
        )

    version = api_json(url, "GET", "/api/version")
    if version.get("version") != "0.40.8":
        raise ValueError("Qualification requires Ollama 0.40.8")
    tags = api_json(url, "GET", "/api/tags")
    model_names = (lock["model_name"], lock["model_name"] + ":latest")
    entries = [
        item for item in tags.get("models", []) if item.get("name") in model_names
    ]
    if len(entries) != 1 or entries[0].get("digest") != marker.get("digest"):
        raise ValueError(
            "Pinned model tag is missing, ambiguous, or differs from verified import"
        )
    show = api_json(url, "POST", "/api/show", {"model": lock["model_name"]})
    from_paths = [
        line.split(None, 1)[1].strip().strip('"')
        for line in show.get("modelfile", "").splitlines()
        if line.strip().upper().startswith("FROM ")
    ]
    expected_blob = "sha256-" + lock["weights"]["sha256"]
    if (
        len(from_paths) != 1
        or from_paths[0].replace("\\", "/").rsplit("/", 1)[-1] != expected_blob
    ):
        raise ValueError("Ollama's active FROM is not the locked weight blob")
    if show.get("template") != expected_template:
        raise ValueError(
            "Active prompt template differs from the pinned author's Modelfile"
        )

    actual_parameters = {}
    for line in show.get("parameters", "").splitlines():
        fields = line.split(None, 1)
        if len(fields) != 2:
            if line.strip():
                raise ValueError("Unrecognized active Ollama parameter format")
            continue
        key, raw_value = fields
        try:
            value = json.loads(raw_value)
        except ValueError:
            value = raw_value
        actual_parameters.setdefault(key, []).append(value)
    for key, expected in expected_parameters.items():
        wanted = expected if isinstance(expected, list) else [expected]
        if actual_parameters.get(key) != wanted:
            raise ValueError(
                "Active model parameter differs from locked import: " + key
            )

    active = api_json(url, "GET", "/api/ps")
    loaded = [
        item for item in active.get("models", []) if item.get("name") in model_names
    ]
    if len(loaded) != 1 or len(active.get("models", [])) != 1:
        raise ValueError("The single pinned model must already be warmed and loaded")
    if loaded[0].get("digest") != marker.get("digest"):
        raise ValueError("Loaded model digest differs from verified import")
    if loaded[0].get("size_vram") != 0:
        raise ValueError("Qualification requires explicit zero GPU-resident bytes")
    # Older /api/ps versions omit context_length; the verified import parameter
    # and every recorded request still fix num_ctx=4096.
    if "context_length" in loaded[0] and loaded[0]["context_length"] != 4096:
        raise ValueError("Loaded model context is not 4096")
    if (
        SETTINGS.get("num_thread") != 16
        or SETTINGS.get("num_gpu") != 0
        or SETTINGS.get("num_ctx") != 4096
    ):
        raise ValueError(
            "Qualification requires sixteen CPU inference threads and context 4096"
        )

    if not hasattr(os, "sched_getaffinity"):
        raise ValueError(
            "Qualification resource proof requires the isolated Linux runner"
        )
    affinity = sorted(os.sched_getaffinity(0))
    if affinity != list(range(22)):
        raise ValueError(
            "Qualification runner must share the intended laptop cpuset 0-21"
        )
    cpu_max = Path("/sys/fs/cgroup/cpu.max")
    if cpu_max.is_file():
        quota_text = cpu_max.read_text().strip()
        quota, period = quota_text.split()
        cpu_limit = float(quota) / float(period) if quota != "max" else None
    else:
        quota_file = Path("/sys/fs/cgroup/cpu/cpu.cfs_quota_us")
        period_file = Path("/sys/fs/cgroup/cpu/cpu.cfs_period_us")
        quota = quota_file.read_text().strip()
        period = period_file.read_text().strip()
        quota_text = quota + " " + period
        cpu_limit = float(quota) / float(period) if float(quota) > 0 else None
    if cpu_limit is not None:
        raise ValueError(
            "Qualification runner must have an no CPU quota within the laptop cpuset 0-21"
        )
    resources = {
        "runner_effective_affinity": affinity,
        "runner_cpu_quota": cpu_limit,
        "runner_cpu_max": quota_text,
        "request_num_thread": SETTINGS["num_thread"],
        "configured_cpuset": os.environ.get("QUALIFICATION_CPUSET"),
        "configured_cpus": os.environ.get("QUALIFICATION_CPUS"),
        "scope": "Runner cgroup only; also retain Docker inspect evidence for Ollama and ELK.",
    }
    return {
        "lock": lock,
        "artifacts": files,
        "initializer_marker": marker,
        "version": version,
        "models": entries,
        "show": show,
        "ps": active,
        "resources": resources,
        "context_proof": {
            "imported_num_ctx": expected_parameters["num_ctx"],
            "request_num_ctx": SETTINGS["num_ctx"],
            "loaded_context_length": loaded[0].get("context_length"),
        },
    }


def summarize(records, elapsed, cases, phase, abort_reason=None, workload_valid=True):
    structurally_valid = sum(record["structurally_valid"] for record in records)
    usable = sum(record["usable"] for record in records)
    latencies = sorted(record["request_to_validation_s"] for record in records)
    p95 = latencies[math.ceil(0.95 * len(latencies)) - 1] if latencies else None
    per_case = {
        case["id"]: sum(
            record["usable"]
            for record in records
            if record["scenario_id"] == case["id"]
        )
        for case in cases
    }
    coverage = usable * 180
    ratio = coverage / elapsed if elapsed > 0 else 0
    gates = {
        "complete_90": len(records) == 90 and not abort_reason,
        "structure_86_of_90": structurally_valid >= 86,
        "usable_81_of_90": usable >= 81,
        "every_mandatory_scenario": all(
            per_case[case["id"]] > 0 for case in cases if case.get("mandatory", True)
        ),
        "coverage_ratio_at_least_1_2": ratio >= 1.2,
        "p95_at_most_150s": p95 is not None and p95 <= 150,
        "monitoring_workload_valid": workload_valid,
    }
    passed = phase == "evaluate" and all(gates.values())
    return {
        "phase": phase,
        "status": (
            "passed"
            if passed
            else (
                "development_only"
                if phase == "develop"
                else "incomplete" if abort_reason else "failed"
            )
        ),
        "attempts": len(records),
        "structurally_valid": structurally_valid,
        "usable": usable,
        "usable_by_scenario": per_case,
        "accepted_generated_coverage_s": coverage,
        "sequential_evaluation_time_s": elapsed,
        "coverage_ratio": ratio,
        "request_to_validation_p95_s": p95,
        "p95_method": "nearest_rank",
        "gates": gates,
        "qualification_passed": passed,
        "abort_reason": abort_reason,
        "note": "All requests, failures, validation and inter-request evidence writes count in sequential time. No retry or output repair.",
    }


def run(args):
    paths = selected_input_paths(
        getattr(args, "dataset", None), getattr(args, "prompt", None)
    )
    contents = {kind: path.read_bytes() for kind, path in paths.items()}
    selected = input_selection(paths, contents)
    dataset = strict_json(contents["dataset"].decode("utf-8-sig"))
    validate_cases(dataset, require_frozen=args.phase == "evaluate")
    # Match text-mode universal newline behavior while archiving original bytes.
    prompt = (
        contents["prompt"].decode("utf-8-sig").replace("\r\n", "\n").replace("\r", "\n")
    )
    development_seeds = getattr(args, "development_seeds", "single")
    if development_seeds not in ("single", "all"):
        raise ValueError("Development seed mode must be single or all")
    attempt_seeds = (
        SEEDS if args.phase == "evaluate" or development_seeds == "all" else SEEDS[:1]
    )
    current_files = fingerprint(paths["dataset"], paths["prompt"])
    if args.phase == "evaluate":
        if not args.manifest:
            raise ValueError("Evaluation requires a previously frozen manifest")
        manifest = load(args.manifest)
        if "selected_inputs" in manifest:
            if manifest["selected_inputs"] != selected:
                raise ValueError(
                    "Selected dataset/prompt paths or bytes differ from the frozen selection"
                )
        elif paths != selected_input_paths():
            raise ValueError(
                "A legacy manifest only supports the original dataset and prompt"
            )
        if (
            manifest["files"] != current_files
            or manifest["settings"] != SETTINGS
            or manifest["seeds"] != SEEDS
            or manifest["hard_timeout_s"] != TIMEOUT
        ):
            raise ValueError(
                "Frozen files/settings changed: create a reviewed new freeze before evaluation"
            )
        if not args.monitor_status:
            raise ValueError("Evaluation requires the intended monitoring workload")
    else:
        manifest = {
            "files": current_files,
            "selected_inputs": selected,
            "settings": SETTINGS,
            "seeds": SEEDS,
            "attempt_seeds": attempt_seeds,
            "development_seed_mode": development_seeds,
        }
    output = Path(args.output)
    output.mkdir(parents=True, exist_ok=False)
    save(output / "manifest.json", manifest)
    lock = load(ROOT / "local-model/model.lock.json")
    verified = provenance(args.url, args.model_dir, lock)
    verified["selected_inputs"] = selected
    before_monitor = (
        monitor_status(args.monitor_status) if args.monitor_status else None
    )
    save(output / "provenance.json", verified)
    save(output / "monitor-before.json", before_monitor)
    cases = (
        dataset["scenarios"]
        if args.phase == "evaluate"
        else dataset["development_examples"]
    )
    save(output / "scenarios.json", cases)
    (output / "dataset.json").write_bytes(contents["dataset"])
    (output / "prompt.txt").write_bytes(contents["prompt"])
    records, abort_reason, workload_valid = [], None, True
    # Setup/hash verification/warmup is excluded explicitly. No inference warmup here.
    evaluation_start = time.monotonic()
    for case in cases:
        for seed in attempt_seeds:
            run_id = f"{case['id']}-seed-{seed}"
            body = {
                "model": lock["model_name"],
                "stream": False,
                "format": output_schema(case["input"]["anchor"]),
                "keep_alive": -1,
                "options": dict(SETTINGS, seed=seed),
                "messages": [
                    {"role": "system", "content": prompt},
                    {
                        "role": "user",
                        "content": json.dumps(
                            dict(
                                case["input"],
                                required_first_row=dict(
                                    offset_s=0, **case["input"]["anchor"]
                                ),
                            ),
                            separators=(",", ":"),
                        ),
                    },
                ],
            }
            request_path = output / (run_id + ".request.json")
            response_path = output / (run_id + ".response.json")
            save(request_path, {"url": args.url, "body": body})
            record = {
                "run_id": run_id,
                "scenario_id": case["id"],
                "seed": seed,
                "started_at": utc(),
                "structurally_valid": False,
                "usable": False,
                "rejection_reasons": [],
                "tokens": None,
            }
            started = time.monotonic()
            timed_out = False
            try:
                process = subprocess.run(
                    [
                        sys.executable,
                        "-m",
                        "qualification.run",
                        "--worker",
                        str(request_path),
                        str(response_path),
                    ],
                    timeout=TIMEOUT,
                    capture_output=True,
                    text=True,
                )
                record["worker_exit_code"] = process.returncode
                if process.stderr:
                    (output / (run_id + ".worker-stderr.txt")).write_text(
                        process.stderr, encoding="utf-8"
                    )
            except subprocess.TimeoutExpired:
                timed_out = True
                record["rejection_reasons"].append("hard_timeout_300s")
                record["server_termination_uncertain"] = True
                abort_reason = "Model unavailable: client timeout does not confirm server-side termination; no further request was launched."
            record["request_s"] = time.monotonic() - started
            if not timed_out:
                if process.returncode != 0:
                    abort_reason = "Model unavailable: worker failure leaves server-side termination uncertain."
                    record["server_termination_uncertain"] = True
                try:
                    try:
                        response_meta = load(response_path)
                        if not isinstance(response_meta, dict) or not (
                            "http_status" in response_meta
                            or "transport_error" in response_meta
                        ):
                            raise ValueError("Invalid worker response metadata")
                    except (ValueError, OSError, TypeError) as error:
                        abort_reason = "Model unavailable: missing or corrupt response metadata leaves server-side termination uncertain."
                        record["server_termination_uncertain"] = True
                        raise Rejection(str(error)) from error
                    if response_meta.get("transport_error"):
                        abort_reason = "Model unavailable: transport failure leaves server-side work uncertain."
                        record["server_termination_uncertain"] = True
                        raise Rejection(response_meta["transport_error"])
                    if response_meta["http_status"] != 200:
                        raise Rejection(
                            "http_status:" + str(response_meta["http_status"])
                        )
                    response = strict_json(
                        Path(str(response_path) + ".raw").read_text(encoding="utf-8")
                    )
                    if not isinstance(response, dict):
                        raise Rejection("response_envelope_not_object")
                    record["tokens"] = {
                        "input": response.get("prompt_eval_count"),
                        "output": response.get("eval_count"),
                    }
                    record["ollama_timings_ns"] = {
                        key: response.get(key)
                        for key in (
                            "total_duration",
                            "load_duration",
                            "prompt_eval_duration",
                            "eval_duration",
                        )
                    }
                    if (
                        response.get("done") is not True
                        or response.get("done_reason") != "stop"
                    ):
                        raise Rejection(
                            "truncated_or_incomplete_response:"
                            + str(response.get("done_reason"))
                        )
                    content = response["message"]["content"]
                    (output / (run_id + ".generated.txt")).write_text(
                        content, encoding="utf-8"
                    )
                    plan = validate(content, case["input"]["anchor"])
                    record["structurally_valid"] = True
                    record["rejection_reasons"] = assess(plan, case)
                    record["usable"] = not record["rejection_reasons"]
                    save(output / (run_id + ".validated-plan.json"), plan)
                    save(
                        output / (run_id + ".playback.json"),
                        [
                            dict(offset_s=t, **interpolate(plan, t))
                            for t in range(0, 181, 2)
                        ],
                    )
                except (ValueError, KeyError, TypeError, OSError) as error:
                    record["usable"] = False
                    record["rejection_reasons"].append(str(error))
                    if isinstance(error, OSError):
                        abort_reason = "Evidence I/O failed: " + str(error)
            record["request_to_validation_s"] = time.monotonic() - started
            record["validation_s"] = (
                record["request_to_validation_s"] - record["request_s"]
            )
            record["finished_at"] = utc()
            if args.monitor_status:
                try:
                    record["monitor_status"] = monitor_status(
                        args.monitor_status, before_monitor
                    )
                except (ValueError, OSError, KeyError) as error:
                    workload_valid = False
                    abort_reason = (
                        ((abort_reason + " ") if abort_reason else "")
                        + "Required monitoring workload failed: "
                        + str(error)
                    )
            records.append(record)
            save(output / (run_id + ".result.json"), record)
            with (output / "results.ndjson").open("a", encoding="utf-8") as journal:
                journal.write(json.dumps(record, allow_nan=False) + "\n")
            elapsed = time.monotonic() - evaluation_start
            save(
                output / "summary.json",
                summarize(
                    records, elapsed, cases, args.phase, abort_reason, workload_valid
                ),
            )
            print(
                json.dumps(
                    {
                        "completed": len(records),
                        "run_id": run_id,
                        "valid": record["structurally_valid"],
                        "usable": record["usable"],
                        "seconds": round(record["request_to_validation_s"], 2),
                        "reasons": record["rejection_reasons"],
                    }
                ),
                flush=True,
            )
            if abort_reason:
                break
        if abort_reason:
            break
    elapsed = time.monotonic() - evaluation_start
    summary = summarize(
        records, elapsed, cases, args.phase, abort_reason, workload_valid
    )
    save(output / "summary.json", summary)
    print(json.dumps(summary), flush=True)
    return (
        0
        if summary["qualification_passed"]
        or (args.phase == "develop" and not abort_reason)
        else 1
    )


def main():
    if len(sys.argv) > 1 and sys.argv[1] == "--worker":
        return request_worker(sys.argv[2], sys.argv[3])
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--freeze", help="Write a new immutable evaluation manifest and exit"
    )
    parser.add_argument("--phase", choices=["develop", "evaluate"])
    parser.add_argument("--manifest")
    parser.add_argument(
        "--dataset",
        help="Dataset file inside the worktree; relative paths use the project root",
    )
    parser.add_argument(
        "--prompt",
        help="System prompt file inside the worktree; relative paths use the project root",
    )
    parser.add_argument(
        "--development-seeds",
        choices=("single", "all"),
        default="single",
        help="Develop with seed 13 only (default), or all frozen seeds 13/17/23",
    )
    parser.add_argument("--output")
    parser.add_argument(
        "--url", default=os.environ.get("OLLAMA_URL", "http://ollama:11434")
    )
    parser.add_argument("--model-dir", default="/models")
    parser.add_argument("--monitor-status", default=os.environ.get("MONITOR_STATUS"))
    args = parser.parse_args()
    try:
        if args.freeze:
            freeze(args.freeze, args.dataset, args.prompt)
            return 0
        if not args.phase or not args.output:
            parser.error("--phase and --output are required")
        return run(args)
    except (ValueError, OSError, KeyError, http.client.HTTPException) as error:
        print(f"Qualification preflight failed: {error}", file=sys.stderr, flush=True)
        return 2


if __name__ == "__main__":
    sys.exit(main())
