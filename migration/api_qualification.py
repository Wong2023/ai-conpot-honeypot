"""Bounded, hosted-only qualification of the exact Conpot F runtime path.

Run stages separately so development revisions can be reviewed before freezing
confirmation. One durable 160-attempt budget and two-hour deadline span all stages.
"""

import argparse
import copy
import hashlib
import importlib.metadata
import json
import math
import multiprocessing
import os
from pathlib import Path
import statistics
import sys
import threading
import time

import psutil

ROOT = Path(__file__).resolve().parents[1]
MODEL = "gpt-4o-mini"
VARIANT = "F"
LIMIT = 160
STAGE_LIMITS = {"development": 60, "confirmation": 80, "integration": 20}
SOURCE_FILES = (
    "conpot/core/plant_contract.py",
    "conpot/core/plant_models.py",
    "conpot/core/plant_prompts.py",
    "conpot/core/plant_simulation.py",
    "conpot/core/virtual_fs.py",
    "conpot/protocols/modbus/ai_honeypot.py",
    "conpot/protocols/modbus/slave.py",
    "conpot/protocols/modbus/modbus_server.py",
    "conpot/protocols/modbus/slave_db.py",
    "conpot/protocols/s7comm/s7.py",
    "conpot/protocols/s7comm/s7_server.py",
    "conpot/utils/asyncio_serve.py",
    "migration/api_cases.py",
    "migration/api_qualification.py",
    "migration/api_integration.py",
    "migration/api_protocol_scope.py",
    "pyproject.toml",
    "uv.lock",
)


def dump(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    with temporary.open("w", encoding="utf-8") as handle:
        json.dump(value, handle, indent=2, allow_nan=False)
        handle.write("\n")
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(temporary, path)


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


class Stopped(RuntimeError):
    pass


def configure(output, env_file=None, require_key=True):
    from migration.api_protocol_scope import activate

    activate()
    # Read only the requested key. Never copy arbitrary .env settings or print it.
    if env_file:
        for line in Path(env_file).read_text(encoding="utf-8-sig").splitlines():
            if line.strip().startswith("OPENAI_API_KEY="):
                os.environ["OPENAI_API_KEY"] = (
                    line.split("=", 1)[1].strip().strip("\"'")
                )
                break
    key = os.environ.get("OPENAI_API_KEY", "")
    if require_key and (not key or key.startswith(("YOUR_", "sk-test", "placeholder"))):
        raise Stopped("credential_unavailable")
    os.environ.update(
        {
            "AI_MODEL": MODEL,
            "AI_SIM_BACKEND": "openai",
            "AI_PROVIDER": "openai",
            "AI_SIM_PROMPT_VARIANT": VARIANT,
            "AI_BASE_URL": "https://api.openai.com/v1",
            "AI_REQUEST_TIMEOUT_SECONDS": "30",
            "AI_MAX_RETRIES": "0",
            "AI_SESSION_SUMMARIES": "0",
            "AI_SIM_AUTOSTART": "0",
            "CONPOT_DISABLE_PHYSICS_THREAD": "1",
            "STATE_FILE_PATH": str(Path(output) / "unused-facade-state.json"),
            "CONPOT_EVENTS_LOG_PATH": str(Path(output) / "events.private.ndjson"),
            "OMP_NUM_THREADS": "2",
            "MKL_NUM_THREADS": "2",
        }
    )


def _provider_worker(connection, request):
    """Use the real factory, response parsing and F validation in a fresh child."""
    from migration.api_protocol_scope import activate

    activate()
    from conpot.protocols.modbus.ai_honeypot import make_backend

    backend = None
    outcome = {}
    started = time.perf_counter()
    try:
        backend = make_backend()
        outcome["result"] = backend.advance(request)
    except Exception as error:
        outcome.update(
            error=type(error).__name__, http_status=getattr(error, "status_code", None)
        )
        if backend is None:
            outcome["stop_reason"] = "provider_factory_failed"
    finally:
        outcome.update(
            raw=getattr(backend, "last_raw", None),
            usage=getattr(backend, "last_metrics", {}),
            model=getattr(backend, "last_model", None),
            finish=getattr(backend, "last_finish", None),
            refusal=getattr(backend, "last_refusal", None),
            latency_ms=(time.perf_counter() - started) * 1000,
        )
        connection.send(outcome)
        connection.close()
        if backend is not None and backend.client is not None:
            backend.client.close()


class RunGuard:
    def __init__(self, directory, stage):
        self.directory, self.stage = Path(directory), stage
        self.directory.mkdir(parents=True, exist_ok=True)
        self.stop = threading.Event()
        self.low_count = 0
        self.sample = None
        self.reason = None
        self.sample_memory()
        self.thread = threading.Thread(target=self.monitor, daemon=True)
        self.thread.start()

    def sample_memory(self):
        available = psutil.virtual_memory().available
        self.low_count = self.low_count + 1 if available < 1024**3 else 0
        self.sample = {
            "time": time.time(),
            "available_bytes": available,
            "low_count": self.low_count,
        }
        with (self.directory / "host-memory.ndjson").open(
            "a", encoding="utf-8"
        ) as handle:
            handle.write(json.dumps(self.sample) + "\n")
        if self.low_count >= 2:
            self.reason = "host_memory_below_1GiB"

    def monitor(self):
        try:
            while not self.stop.wait(5):
                self.sample_memory()
        except Exception:
            self.reason = "host_memory_monitor_failed"

    def check(self):
        if (self.directory / "halt.json").exists():
            raise Stopped("run_previously_halted")
        if self.reason:
            raise Stopped(self.reason)
        if not self.sample or time.time() - self.sample["time"] > 20:
            raise Stopped("host_memory_monitor_stale")
        launch = self.directory / "launch.json"
        if (
            launch.exists()
            and time.time() >= json.loads(launch.read_text())["deadline_epoch"]
        ):
            raise Stopped("two_hour_deadline")

    def consume(self, request):
        from conpot.core.plant_models import AttemptBudget

        self.check()
        if self.sample["available_bytes"] < 1024**3:
            raise Stopped("host_memory_below_1GiB_at_admission")
        launch = self.directory / "launch.json"
        if not launch.exists():
            dump(
                launch,
                {
                    "first_attempt_epoch": time.time(),
                    "deadline_epoch": time.time() + 7200,
                },
            )
        allocations = self.directory / "allocations.json"
        counts = (
            json.loads(allocations.read_text())
            if allocations.exists()
            else {k: 0 for k in STAGE_LIMITS}
        )
        if counts[self.stage] >= STAGE_LIMITS[self.stage]:
            raise Stopped("stage_attempt_budget")
        # Consume the global budget first; interrupted accounting never restores it.
        number = AttemptBudget(self.directory / "budget.json", LIMIT).consume()
        counts[self.stage] += 1
        dump(allocations, counts)
        dump(
            self.directory / "attempts" / f"{number:03}.json",
            {
                "number": number,
                "stage": self.stage,
                "status": "dispatch_pending",
                "request": request,
            },
        )
        return number

    def invoke(self, request):
        number = self.consume(request)
        context = multiprocessing.get_context("spawn")
        reader, writer = context.Pipe(duplex=False)
        process = context.Process(target=_provider_worker, args=(writer, request))
        started = time.monotonic()
        outcome = None
        try:
            process.start()
            writer.close()
            while not reader.poll(0.25):
                self.check()
                if time.monotonic() - started >= 120:
                    raise Stopped("request_deadline_remote_completion_unknown")
                if not process.is_alive():
                    raise Stopped("provider_worker_exited")
            try:
                outcome = reader.recv()
            except EOFError:
                raise Stopped("provider_worker_closed_without_result") from None
            self.check()
            if outcome.get("http_status") in (401, 403, 429) or outcome.get(
                "error"
            ) in ("APITimeoutError", "ReadTimeout", "APIConnectionError"):
                outcome["stop_reason"] = "provider_unavailable"
            if outcome.get("model"):
                identity_path = self.directory / "model.json"
                if (
                    identity_path.exists()
                    and json.loads(identity_path.read_text())["model"]
                    != outcome["model"]
                ):
                    outcome["stop_reason"] = "model_identity_changed"
                elif not identity_path.exists():
                    dump(identity_path, {"model": outcome["model"]})
            if outcome.get("usage", {}).get("prompt_tokens", 0) > 3072:
                outcome["stop_reason"] = "provider_input_token_budget"
            return outcome
        except Stopped as error:
            outcome = outcome or {"raw": None, "usage": {}}
            outcome["stop_reason"] = str(error)
            return outcome
        except Exception as error:
            outcome = {
                "raw": None,
                "usage": {},
                "stop_reason": "supervisor_error:" + type(error).__name__,
            }
            return outcome
        finally:
            if process.pid is not None:
                if process.is_alive():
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
                    "stage": self.stage,
                    "request": request,
                    "outcome": outcome,
                    "status": "recorded",
                },
            )

    def close(self):
        self.stop.set()
        self.thread.join(timeout=6)


class SupervisedBackend:
    """Supervision only: same prepared request and real provider factory in child."""

    def __init__(self, guard):
        from conpot.protocols.modbus.ai_honeypot import make_backend

        self.preparer = make_backend()
        self.guard = guard
        self.last_metrics = {}
        self.outcome = None
        self.request = None

    def prepare(self, request):
        self.request = self.preparer.prepare(request)
        return self.request

    def advance(self, request):
        try:
            self.outcome = self.guard.invoke(request)
        except Stopped as error:
            self.outcome = {"stop_reason": str(error), "raw": None, "usage": {}}
        self.last_metrics = self.outcome.get("usage", {})
        if "result" not in self.outcome or self.outcome.get("stop_reason"):
            raise ValueError("qualified backend request failed")
        return self.outcome["result"]

    def close(self):
        if self.preparer.client is not None:
            self.preparer.client.close()


class Clock:
    def __init__(self):
        self.value = 0

    def __call__(self):
        return self.value


def make_store(path, request):
    from conpot.core.plant_simulation import PlantStore, initial_state, controls

    clock = Clock()
    store = PlantStore(path, clock=clock)
    state = initial_state()
    for key in ("actual", "modes", "setpoints", "overrides"):
        state[key] = copy.deepcopy(request[key])
    state["coils"] = copy.deepcopy(request["pumps"])
    state["basis_controls"] = controls(state)
    store.initialize(state)
    for event in request["events"]:
        clock.value = event["time"]
        store.apply([(event["kind"], event["key"], event["value"])])
    clock.value = request["to_time"]
    return store, clock


def score(backend, store, accepted):
    from migration.api_cases import inspect_raw
    from conpot.core.plant_models import messages_for

    outcome = backend.outcome or {}
    request = backend.request
    raw = (
        inspect_raw(request, outcome.get("raw"))
        if request
        else {"issues": ["prepare_failed"], "schema_valid": False}
    )
    view = store.snapshot()
    return {
        "request": request,
        "messages": messages_for(request, VARIANT) if request else None,
        "estimated_input_tokens": (
            backend.preparer.token_counter(messages_for(request, VARIANT))
            if request
            else None
        ),
        "outcome": outcome,
        "raw_score": raw,
        "runtime_accepted": bool(accepted),
        "passed": bool(
            accepted and not raw["issues"] and not outcome.get("stop_reason")
        ),
        "simulation_time": view["simulation"]["simulation_time"],
        "sample_age_seconds": view["simulation"]["age_seconds"],
    }


def evaluate_case(case, directory, guard):
    from conpot.core.plant_simulation import SimulationRuntime

    store, clock = make_store(directory / "state.json", case["request"])
    backend = SupervisedBackend(guard)
    try:
        accepted = SimulationRuntime(store, backend).step(target=clock.value)
        record = score(backend, store, accepted)
        record["id"] = case["id"]
        dump(directory / "result.json", record)
        return record
    finally:
        backend.close()


def evaluate_rollout(name, directory, guard):
    from conpot.core.plant_simulation import SimulationRuntime
    from migration.api_cases import independent_cases, rollout_commands

    seed = independent_cases("confirmation")[4]["request"]
    seed["to_time"] = 0
    store, clock = make_store(directory / "state.json", seed)
    backend = SupervisedBackend(guard)
    runtime = SimulationRuntime(store, backend)
    records = []
    try:
        for step in range(20):
            commands = rollout_commands(name, step)
            if commands:
                store.apply(commands)
            clock.value += 15
            backend.outcome = None
            accepted = runtime.step(target=clock.value)
            record = score(backend, store, accepted)
            record.update(id=f"{name}-{step:02}", step=step)
            records.append(record)
            dump(directory / f"step-{step:02}.json", record)
            if not record["passed"]:
                break
        return records
    finally:
        backend.close()


def summarize(records, planned):
    latencies = sorted(
        r["outcome"]["latency_ms"]
        for r in records
        if "latency_ms" in r.get("outcome", {})
    )
    p95 = latencies[math.ceil(len(latencies) * 0.95) - 1] if latencies else None
    issue_counts = {}
    for record in records:
        for issue in record["raw_score"]["issues"]:
            issue_counts[issue] = issue_counts.get(issue, 0) + 1
    return {
        "planned": planned,
        "evaluated": len(records),
        "skipped": planned - len(records),
        "passed": sum(r["passed"] for r in records),
        "schema_valid": sum(r["raw_score"]["schema_valid"] for r in records),
        "runtime_accepted": sum(r["runtime_accepted"] for r in records),
        "p50_ms": statistics.median(latencies) if latencies else None,
        "p95_ms": p95,
        "raw_issue_counts": issue_counts,
        "prompt_tokens": sum(
            r.get("outcome", {}).get("usage", {}).get("prompt_tokens", 0)
            for r in records
        ),
        "completion_tokens": sum(
            r.get("outcome", {}).get("usage", {}).get("completion_tokens", 0)
            for r in records
        ),
        "qualified": len(records) == planned
        and all(r["passed"] for r in records)
        and p95 is not None
        and p95 < 15000,
    }


def source_snapshot(directory):
    from conpot.core.plant_models import SYSTEM_PROMPT
    from conpot.core.plant_prompts import system_prompt

    hashes = {}
    for name in SOURCE_FILES:
        source = ROOT / name
        target = directory / "source" / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(source.read_bytes())
        hashes[name] = sha(source)
    (directory / "prompt.txt").write_text(
        system_prompt("F", SYSTEM_PROMPT), encoding="utf-8"
    )
    dump(directory / "source.json", hashes)
    return hashes


def verify_sources(directory):
    hashes = json.loads((directory / "source.json").read_text())
    if any(sha(ROOT / name) != expected for name, expected in hashes.items()):
        raise Stopped("source_changed_since_freeze")


def prepare(output):
    from migration.api_cases import independent_cases, RUBRIC_VERSION, rollout_commands

    if (output / "policy.json").exists():
        raise Stopped("run_already_prepared")
    dump(
        output / "policy.json",
        {
            "model": MODEL,
            "variant": VARIANT,
            "attempt_limit": LIMIT,
            "stage_attempt_limits": STAGE_LIMITS,
            "live_seconds": 7200,
            "request_supervisor_seconds": 120,
            "request_operation_seconds": 30,
            "input_estimate_limit": 3072,
            "output_limit": 512,
            "temperature": 0,
            "retries": 0,
            "p95_limit_ms": 15000,
            "rubric": RUBRIC_VERSION,
            "qualification": "All 80 confirmation and 20 integration checks pass; two complete generated-history rollouts; p95 < 15s",
            "scope": "Synthetic behavioral contract; no Modelica accuracy or engagement claim",
        },
    )
    dump(
        output / "cases.json",
        {split: independent_cases(split) for split in ("development", "confirmation")},
    )
    dump(
        output / "rollout-schedule.json",
        {
            name: [rollout_commands(name, i) for i in range(20)]
            for name in ("normal", "attack")
        },
    )
    dump(
        output / "environment.json",
        {
            "python": sys.version,
            "executable": sys.executable,
            "packages": {
                d.metadata["Name"]: d.version
                for d in importlib.metadata.distributions()
            },
        },
    )
    source_snapshot(output / "prepared")
    dump(
        output / "freeze.json",
        {
            name: sha(output / name)
            for name in ("policy.json", "cases.json", "rollout-schedule.json")
        },
    )


def stage_run(output, stage, revision):
    frozen = json.loads((output / "freeze.json").read_text())
    if any(sha(output / name) != expected for name, expected in frozen.items()):
        raise Stopped("frozen_policy_or_cases_changed")
    directory = output / (
        f"development-{revision}" if stage == "development" else stage
    )
    if directory.exists():
        raise Stopped("refusing_stage_reuse")
    if stage == "development" and revision not in (1, 2, 3):
        raise Stopped("revision_outside_budget")
    directory.mkdir()
    if stage == "confirmation":
        candidates = [
            (json.loads(p.read_text()), p.parent)
            for p in output.glob("development-*/report.json")
        ]
        if not candidates:
            raise Stopped("development_missing")
        best, selected = min(
            candidates,
            key=lambda item: (
                -item[0]["passed"],
                item[0].get("p95_ms") or float("inf"),
                item[1].name,
            ),
        )
        verify_sources(selected)
        dump(
            output / "selection.json",
            {
                "directory": selected.name,
                "passed": best["passed"],
                "criterion": "most passes, lowest p95, earliest revision",
            },
        )
    elif stage == "integration":
        verify_sources(output / "confirmation")
    source_snapshot(directory)
    guard = RunGuard(output, stage)
    records = []
    planned = 20 if stage != "confirmation" else 80
    stop_reason = None
    try:
        if stage == "integration":
            from migration.api_integration import run_integration

            records = run_integration(directory, guard)
        else:
            cases = json.loads((output / "cases.json").read_text())[stage]
            for repeat in range(2 if stage == "confirmation" else 1):
                for case in cases:
                    verify_sources(directory)
                    record = evaluate_case(
                        case, directory / f"{repeat}-{case['id']}", guard
                    )
                    records.append(record)
                    if record["outcome"].get("stop_reason"):
                        raise Stopped(record["outcome"]["stop_reason"])
            if stage == "confirmation":
                for name in ("normal", "attack"):
                    records.extend(evaluate_rollout(name, directory / name, guard))
                    if records[-1]["outcome"].get("stop_reason"):
                        raise Stopped(records[-1]["outcome"]["stop_reason"])
        verify_sources(directory)
    except Stopped as error:
        stop_reason = str(error)
    except Exception as error:
        stop_reason = "stage_error:" + type(error).__name__
    finally:
        guard.close()
        report = summarize(records, planned)
        report.update(
            stage=stage,
            stop_reason=stop_reason,
            status="incomplete" if stop_reason else "complete",
        )
        if stop_reason:
            report["qualified"] = False
            dump(output / "halt.json", {"stage": stage, "reason": stop_reason})
        if stage == "confirmation":
            report["complete_passing_rollouts"] = sum(
                len(
                    [
                        r
                        for r in records
                        if r.get("id", "").startswith(name + "-") and r["passed"]
                    ]
                )
                == 20
                for name in ("normal", "attack")
            )
        dump(directory / "report.json", report)
        dump(directory / "records.json", records)
        reports = {
            name: json.loads((output / name / "report.json").read_text())
            for name in ("confirmation", "integration")
            if (output / name / "report.json").exists()
        }
        dump(
            output / "qualification.json",
            {
                "qualified": len(reports) == 2
                and all(r["qualified"] for r in reports.values()),
                "stages": reports,
            },
        )
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run-dir", type=Path, required=True)
    parser.add_argument(
        "--stage",
        choices=("prepare", "development", "confirmation", "integration"),
        required=True,
    )
    parser.add_argument("--revision", type=int, default=1)
    parser.add_argument("--env-file", type=Path)
    args = parser.parse_args()
    output = args.run_dir.resolve()
    output.mkdir(parents=True, exist_ok=True)
    lock = output / "runner.lock"
    try:
        descriptor = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    except FileExistsError:
        raise SystemExit(
            "Another runner owns this directory; refusing concurrent calls"
        ) from None
    try:
        configure(output, args.env_file, require_key=args.stage != "prepare")
        if args.stage == "prepare":
            prepare(output)
            print(json.dumps({"status": "prepared", "attempts": 0}))
        else:
            print(json.dumps(stage_run(output, args.stage, args.revision)))
    finally:
        os.close(descriptor)
        lock.unlink()


if __name__ == "__main__":
    main()
