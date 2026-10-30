"""Probe the actual hosted engine on a portable host, without protocol services.

This is component integration only: it does not run Conpot's Linux application,
open honeypot sockets, test Docker or clear the stock Original acceptance hold.
A live run can issue one plant completion and one summary completion. Offline
tests never invoke this live entry point.
"""

from __future__ import annotations

import argparse
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime, timezone
import hashlib
import importlib.metadata
import importlib.util
import json
import math
import os
from pathlib import Path
import re
import subprocess
import sys
import time
import types
from urllib.parse import urlsplit
import uuid

ROOT = Path(__file__).resolve().parents[1]
SENSORS = ("30001", "30002", "30003")


class ProbeFailure(RuntimeError):
    """Fixed diagnostic code without provider-controlled text."""


def require(condition, code):
    if not condition:
        raise ProbeFailure(code)


def utc_now():
    return datetime.now(timezone.utc).isoformat()


def approved_api_host(base_url):
    """Match the engine's empty-base default and allow only hosted HTTPS origins."""
    effective = base_url.strip() or "https://api.openai.com/v1"
    try:
        endpoint = urlsplit(effective)
        require(
            endpoint.scheme == "https"
            and endpoint.hostname
            in {"api.openai.com", "generativelanguage.googleapis.com"}
            and endpoint.port in (None, 443)
            and not endpoint.username
            and not endpoint.password
            and not endpoint.query
            and not endpoint.fragment,
            "unexpected_hosted_endpoint",
        )
    except ValueError as error:
        raise ProbeFailure("unexpected_hosted_endpoint") from error
    return endpoint.hostname


def read_private_config(path):
    """Read only the three engine settings; never return them in evidence."""
    values = {}
    for line in path.read_text(encoding="utf-8-sig").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        require("=" in line, "invalid_private_configuration")
        key, value = line.split("=", 1)
        key, value = key.strip(), value.strip()
        if key not in {"OPENAI_API_KEY", "AI_MODEL", "AI_BASE_URL"}:
            continue
        require(key not in values, "duplicate_private_configuration")
        if value.startswith(("'", '"')):
            require(
                len(value) >= 2 and value[-1] == value[0],
                "invalid_quoted_configuration",
            )
            value = value[1:-1]
        values[key] = value
    require(bool(values.get("OPENAI_API_KEY")), "missing_private_credential")
    require(
        not values["OPENAI_API_KEY"].startswith("YOUR_"),
        "placeholder_private_credential",
    )
    model = values.get("AI_MODEL", "")
    require(re.fullmatch(r"[A-Za-z0-9_.:/-]{1,120}", model), "invalid_private_model")
    # Explicitly clear any inherited endpoint when the file selects the default.
    values["AI_BASE_URL"] = values.get("AI_BASE_URL", "").strip()
    approved_api_host(values["AI_BASE_URL"])
    return values


def load_source_module(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    require(spec is not None and spec.loader is not None, "source_loader_unavailable")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    try:
        spec.loader.exec_module(module)
    except BaseException:
        sys.modules.pop(name, None)
        raise
    return module


def load_actual_components():
    """Bypass Linux package infrastructure, executing both actual source files."""
    require("conpot.core" not in sys.modules, "component_loader_requires_fresh_process")
    conpot = load_source_module("conpot", ROOT / "conpot/__init__.py")
    conpot.__path__ = [str(ROOT / "conpot")]
    for name, relative in (
        ("conpot.core", "conpot/core"),
        ("conpot.protocols", "conpot/protocols"),
        ("conpot.protocols.modbus", "conpot/protocols/modbus"),
    ):
        package = types.ModuleType(name)
        package.__path__ = [str(ROOT / relative)]
        sys.modules[name] = package
        parent, leaf = name.rsplit(".", 1)
        setattr(sys.modules[parent], leaf, package)
    logger = load_source_module(
        "conpot.core.unified_logger", ROOT / "conpot/core/unified_logger.py"
    )
    plant = load_source_module(
        "conpot.protocols.modbus.ai_honeypot",
        ROOT / "conpot/protocols/modbus/ai_honeypot.py",
    )
    return plant, logger


def safe_request_error(error):
    result = {"type": type(error).__name__}
    status = getattr(error, "status_code", None)
    if isinstance(status, int) and 100 <= status <= 599:
        result["http_status"] = status
    return result


def observe_sdk(client, observations, now=time.monotonic):
    """Observe the actual SDK method; arguments and responses pass unchanged."""
    original = client.chat.completions.create

    def create(*args, **kwargs):
        kind = "plant" if "response_format" in kwargs else "summary"
        record = {"kind": kind, "response_returned": False}
        observations.append(record)
        started = now()
        try:
            response = original(*args, **kwargs)
            record["response_returned"] = True
            return response
        except Exception as error:
            record["failure"] = safe_request_error(error)
            raise
        finally:
            record["elapsed_seconds"] = round(now() - started, 3)

    client.chat.completions.create = create


def select_events(logger, session_id, event_type):
    return [
        event
        for event in logger.unified_logger.get_recent_events(limit=200)
        if event.get("session_id") == session_id
        and event.get("event_type") == event_type
    ]


def safe_ai_evidence(event):
    ai = event.get("ai") or {}
    application = event.get("ai_application") or {}
    result = {
        "status": (
            ai.get("status") if ai.get("status") in {"success", "error"} else "unknown"
        ),
        "applied": application.get("applied") is True,
        "applied_sensors": [
            sensor
            for sensor in SENSORS
            if sensor in (application.get("applied_sensors") or [])
        ],
        "stale_sensors": [
            sensor
            for sensor in SENSORS
            if sensor in (application.get("stale_sensors") or [])
        ],
    }
    for key in ("latency_ms", "prompt_tokens", "completion_tokens", "total_tokens"):
        value = ai.get(key)
        if (
            isinstance(value, (int, float))
            and not isinstance(value, bool)
            and math.isfinite(value)
            and value >= 0
        ):
            result[key] = value
    return result


def safe_summary_evidence(event):
    summary = event.get("summary") or {}
    text = summary.get("text")
    return {
        "status": (
            summary.get("status")
            if summary.get("status") in {"success", "error"}
            else "unknown"
        ),
        "origin": (
            event.get("summary_origin")
            if event.get("summary_origin") in {"model", "fallback"}
            else "unknown"
        ),
        "text_characters": len(text) if isinstance(text, str) else 0,
    }


def evaluate(report):
    failures = []
    plant = report.get("plant") or {}
    summary = report.get("summary") or {}
    if plant.get("status") != "success":
        failures.append("plant_response_failed_or_missing")
    elif not plant.get("applied") or not plant.get("applied_sensors"):
        failures.append("plant_response_has_no_applied_model_sensor")
    if (
        summary.get("status") != "success"
        or summary.get("origin") != "model"
        or not summary.get("text_characters")
    ):
        failures.append("model_authored_summary_missing")
    if not report.get("physics_progress"):
        failures.append("physics_did_not_progress")
    counts = {
        kind: sum(item.get("kind") == kind for item in report.get("sdk_calls", []))
        for kind in ("plant", "summary")
    }
    report["sdk_call_counts"] = counts
    if counts != {"plant": 1, "summary": 1}:
        failures.append("expected_exactly_one_sdk_call_per_kind")
    if report.get("cached_engine_read_max_ms", math.inf) > 1000:
        failures.append("cached_engine_read_too_slow")
    report["failures"] = failures
    report["passed"] = not failures


def run_actual_probe(args, report):
    """Run only in the dedicated child; all journal and state paths are private."""
    config = read_private_config(args.env_file)
    os.environ.update(config)
    os.environ["STATE_FILE_PATH"] = str(args.worker_directory / "factory_state.json")
    os.environ["CONPOT_EVENTS_LOG_PATH"] = str(
        args.worker_directory / "conpot_events.json"
    )
    os.environ.pop("CONPOT_DISABLE_PHYSICS_THREAD", None)
    plant, logger = load_actual_components()
    require(plant.client is not None, "actual_sdk_client_unavailable")
    # Diagnostic deadlines/retries differ explicitly. Model, prompt, schema,
    # physics, stale protection, cooldown and bounded merge remain actual code.
    plant.client = plant.client.with_options(
        timeout=args.request_timeout, max_retries=0
    )
    sdk_calls = []
    observe_sdk(plant.client, sdk_calls)
    report.update(
        {
            "model": plant.AI_MODEL,
            "api_host": approved_api_host(plant.AI_BASE_URL),
            "sdk_version": importlib.metadata.version("openai"),
            "sdk_calls": sdk_calls,
            "source_sha256": {
                relative: hashlib.sha256((ROOT / relative).read_bytes()).hexdigest()
                for relative in (
                    "conpot/protocols/modbus/ai_honeypot.py",
                    "conpot/core/unified_logger.py",
                )
            },
        }
    )
    session_id = "component-diagnostic-" + str(uuid.uuid4())
    context = {
        "session_id": session_id,
        "src_ip": "192.0.2.50",
        "src_port": 45000,
        "dst_ip": "192.0.2.60",
        "dst_port": 5020,
        "protocol": "modbus",
    }
    initial = plant._normalize_state(None)
    plant.save_permanent_state(initial)
    latencies = []
    started = time.monotonic()
    try:
        plant.start_physics_engine()
        logger.log_ics_request(
            **{key: value for key, value in context.items() if key != "protocol"},
            protocol="modbus",
            function_code=4,
            function_name="Read Input Registers",
            request_type="READ",
            register_address=30001,
            register_count=3,
            outcome="success",
            extra={"traffic_class": "component_diagnostic", "synthetic_event": True},
        )
        for _ in range(1):
            before = time.perf_counter()
            plant.read_sensor_registers(SENSORS, session_context=context)
            latencies.append((time.perf_counter() - before) * 1000)
        report["cached_engine_read_count"] = len(latencies)
        report["cached_engine_read_max_ms"] = round(max(latencies), 3)
        deadline = time.monotonic() + args.request_timeout + 8
        while time.monotonic() < deadline:
            if not plant.AI_IN_FLIGHT and time.monotonic() - started >= 2.2:
                break
            time.sleep(0.05)
        report["plant_worker_finished"] = not plant.AI_IN_FLIGHT
        final = plant.load_permanent_state()
        before_physics = initial.get("last_physics_update")
        after_physics = final.get("last_physics_update")
        report["physics_progress"] = isinstance(after_physics, (int, float)) and (
            before_physics is None or after_physics > before_physics
        )
        events = select_events(logger, session_id, "ai_telemetry")
        report["plant_telemetry_count"] = len(events)
        if len(events) == 1:
            report["plant"] = safe_ai_evidence(events[0])
        if not plant.AI_IN_FLIGHT:
            plant.trigger_session_summary(
                context,
                reason="component_diagnostic",
                duration_sec=time.monotonic() - started,
            )
            deadline = time.monotonic() + args.request_timeout + 8
            while time.monotonic() < deadline:
                summaries = select_events(logger, session_id, "session_summary")
                if summaries:
                    report["summary_telemetry_count"] = len(summaries)
                    if len(summaries) == 1:
                        report["summary"] = safe_summary_evidence(summaries[0])
                    break
                time.sleep(0.05)
        report["elapsed_seconds"] = round(time.monotonic() - started, 3)
        evaluate(report)
    finally:
        plant.stop_background_workers(timeout=5)
        logger.unified_logger.close()
        plant.client.close()


def worker(args):
    result = {
        "started_at": utc_now(),
        "passed": False,
        "sdk_calls": [],
        "validation_scope": "actual_hosted_engine_component",
    }
    # Actual engine prints provider text/errors. Suppress them; the actual
    # sanitized journal is retained privately, and the report is allowlisted.
    with open(os.devnull, "w", encoding="utf-8") as sink:
        with redirect_stdout(sink), redirect_stderr(sink):
            try:
                run_actual_probe(args, result)
            except BaseException as error:
                result["passed"] = False
                result["failure"] = safe_request_error(error)
                if isinstance(error, ProbeFailure):
                    result["failure"]["code"] = str(error)
            finally:
                result["finished_at"] = utc_now()
                with (args.worker_directory / "component-result.json").open(
                    "x", encoding="utf-8"
                ) as handle:
                    json.dump(result, handle, indent=2, allow_nan=False)
                    handle.write("\n")
    return 0 if result["passed"] else 1


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--env-file", type=Path, default=ROOT / ".env.api")
    parser.add_argument("--output", type=Path)
    parser.add_argument("--request-timeout", type=float, default=30)
    parser.add_argument("--worker-directory", type=Path, help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    if not math.isfinite(args.request_timeout) or not 1 <= args.request_timeout <= 30:
        parser.error("request timeout must be between 1 and 30 seconds")
    if args.worker_directory is not None:
        directory = args.worker_directory.resolve()
        expected_parent = (ROOT / "data/migration-api/component").resolve()
        if (
            directory.parent != expected_parent
            or not re.fullmatch(r"[0-9a-f-]{36}", directory.name)
            or not directory.is_dir()
        ):
            parser.error("worker requires a new isolated component directory")
        if any(directory.iterdir()):
            parser.error(
                "worker directory must be empty; previous evidence is never reused"
            )
    elif args.output is None:
        parser.error("--output is required")
    elif args.output.exists():
        parser.error("evidence already exists; use a new output path")
    return args


def main(argv=None):
    args = parse_args(argv)
    if args.worker_directory is not None:
        return worker(args)
    report = {
        "run_id": "engine-component-" + str(uuid.uuid4()),
        "started_at": utc_now(),
        "validation_scope": "actual_hosted_engine_component",
        "linux_application_loaded": False,
        "wire_protocols_tested": False,
        "docker_tested": False,
        "model_quality_evaluated": False,
        "full_acceptance_passed": False,
        "original_acceptance_hold": True,
        "namespace_infrastructure_only": True,
        "request_timeout_seconds": args.request_timeout,
        "request_retries": 0,
        "passed": False,
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with args.output.open("x", encoding="utf-8") as handle:
        try:
            directory = ROOT / "data/migration-api/component" / str(uuid.uuid4())
            directory.mkdir(parents=True, exist_ok=False)
            report["private_runtime_relative_path"] = directory.relative_to(
                ROOT
            ).as_posix()
            command = [
                sys.executable,
                str(Path(__file__).resolve()),
                "--worker-directory",
                str(directory),
                "--env-file",
                str(args.env_file.resolve()),
                "--request-timeout",
                str(args.request_timeout),
            ]
            maximum = 2 * (args.request_timeout + 8) + 15
            report["child_process_deadline_seconds"] = maximum
            completed = subprocess.run(
                command,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=maximum,
                check=False,
            )
            report["child_exit_code"] = completed.returncode
            child_path = directory / "component-result.json"
            require(child_path.is_file(), "component_child_result_missing")
            report["component"] = json.loads(child_path.read_text(encoding="utf-8"))
            report["passed"] = (
                completed.returncode == 0 and report["component"].get("passed") is True
            )
        except Exception as error:
            report["failure"] = safe_request_error(error)
            if isinstance(error, ProbeFailure):
                report["failure"]["code"] = str(error)
        finally:
            report["finished_at"] = utc_now()
            json.dump(report, handle, indent=2, allow_nan=False)
            handle.write("\n")
    print(
        json.dumps(
            {"passed": report["passed"], "validation_scope": report["validation_scope"]}
        )
    )
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
