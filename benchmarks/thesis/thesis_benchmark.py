"""Conpot 0.6 thesis benchmark companion. Python 3.10+, standard library only.

Reuses the project's benchmark_conpot.py without importing the honeypot.
Run --plan first. See THESIS_BENCHMARK_GUIDE.md for experiment limitations.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import importlib.util
import json
import math
import re
import socket
import struct
import subprocess
import sys
import time
import uuid
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from urllib.request import ProxyHandler, Request, build_opener

VERSION = "1.0.1"
PLAN = {
    "smoke": "Modbus FC4, S7 negotiation, HTTP, AI shared-state consistency, unsupported function rejection and recovery.",
    "performance": "Paired runner, concurrency 1/5/10, warm-up excluded, alternating variant order, raw samples and CSV.",
    "behaviour": "Opt-in AI coil writes: verify Modbus/S7/HMI, observe temperature direction, restore original coil.",
    "telemetry": "Unique AI unsupported-function requests matched in the journal and Elasticsearch.",
    "soak": "Paced Modbus reads of both variants; records failures and actual sample timing.",
}


def utc_now():
    return (
        datetime.now(timezone.utc)
        .isoformat(timespec="milliseconds")
        .replace("+00:00", "Z")
    )


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def load_runner(repo):
    source = (repo / "conpot" / "__init__.py").read_text(encoding="utf-8")
    match = re.search(r'__version__\s*=\s*[\'"]([^\'"]+)', source)
    if not match or not match[1].startswith("0.6."):
        raise ValueError(
            "Expected Conpot 0.6 source; refusing a different source version"
        )
    spec = importlib.util.spec_from_file_location(
        "conpot06_existing_benchmark", repo / "benchmark_conpot.py"
    )
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    previous = sys.dont_write_bytecode
    try:
        sys.dont_write_bytecode = True
        spec.loader.exec_module(module)
    finally:
        sys.dont_write_bytecode = previous
    for name in (
        "_recv_exact",
        "_one_request",
        "_one_s7_request",
        "_read_s7_db1_values",
        "_read_modbus_values",
    ):
        if not callable(getattr(module, name, None)):
            raise ValueError(f"Existing runner lacks {name}; check its version")
    return module, match[1]


def http_json(url, timeout=3, body=None):
    data = None if body is None else json.dumps(body).encode("utf-8")
    request = Request(url, data=data, headers={"Content-Type": "application/json"})
    with build_opener(ProxyHandler({})).open(request, timeout=timeout) as response:
        return json.load(response)


def http_status(url, timeout=3):
    with build_opener(ProxyHandler({})).open(url, timeout=timeout) as response:
        response.read(256)
        return response.status


def exchange(runner, target, pdu, timeout, unit=1, transaction=None):
    transaction = transaction if transaction is not None else uuid.uuid4().int & 0xFFFF
    request = struct.pack(">HHHB", transaction, 0, len(pdu) + 1, unit) + pdu
    with socket.create_connection((target.host, target.port), timeout=timeout) as sock:
        sock.settimeout(timeout)
        sock.sendall(request)
        header = runner._recv_exact(sock, 7)
        got_tid, protocol, length, got_unit = struct.unpack(">HHHB", header)
        if (
            got_tid != transaction
            or protocol != 0
            or got_unit != unit
            or not 2 <= length <= 254
        ):
            raise ValueError("Invalid Modbus MBAP header")
        reply = runner._recv_exact(sock, length - 1)
    if reply[0] not in (pdu[0], pdu[0] | 0x80):
        raise ValueError("Wrong response function code")
    return reply


def read_coil(runner, target, timeout):
    reply = exchange(runner, target, struct.pack(">BHH", 1, 0, 1), timeout)
    if len(reply) != 3 or reply[:2] != b"\x01\x01":
        raise ValueError("Invalid AI coil read response")
    return reply[2] & 1


def write_coil(runner, target, value, timeout):
    pdu = struct.pack(">BHH", 5, 0, 0xFF00 if value else 0)
    if exchange(runner, target, pdu, timeout) != pdu:
        raise ValueError("Coil write rejected or echo incorrect")


def shared_state(runner, targets, args):
    mb = runner._read_modbus_values(targets["ai"]["modbus"], args.timeout)
    s7 = runner._read_s7_db1_values(targets["ai"]["s7comm"], args.timeout)
    hmi = http_json(args.ai_http.rstrip("/") + "/api/state", args.timeout)
    values = tuple(float(hmi[k]) for k in ("temperature", "pressure", "water_level"))
    finite = all(math.isfinite(x) for x in (*s7[:3], *values))
    match = finite and all(
        abs(a - round(b)) <= args.modbus_tolerance for a, b in zip(mb, s7)
    )
    match = match and all(abs(a - b) <= args.hmi_tolerance for a, b in zip(s7, values))
    coils_match = bool(s7[3] & 1) == bool(hmi["cooling_pump"]) and bool(
        s7[3] & 2
    ) == bool(hmi["feed_pump"])
    # Non-finite values must fail, and must still be serializable as strict JSON.
    safe = lambda seq: [x if math.isfinite(x) else str(x) for x in seq]
    return bool(match and coils_match), {
        "modbus": mb,
        "s7": safe(s7),
        "hmi_sensors": safe(values),
        "hmi_coils": [hmi["cooling_pump"], hmi["feed_pump"]],
        "note": "Sequential reads: tolerance allows rounding and intervening updates, not proof of atomic snapshots.",
    }


class Recorder:
    def __init__(self, directory, run_id):
        self.directory, self.run_id, self.rows = directory, run_id, []

    def add(self, test, status, **details):
        row = {
            "timestamp": utc_now(),
            "run_id": self.run_id,
            "test": test,
            "status": status,
            **details,
        }
        encoded = json.dumps(row, allow_nan=False)
        self.rows.append(row)
        with (self.directory / "checks.ndjson").open("a", encoding="utf-8") as stream:
            stream.write(encoded + "\n")
        print(f"{status.upper():12} {test}", flush=True)
        return row

    def check(self, test, callback):
        try:
            passed, details = callback()
            return self.add(test, "pass" if passed else "fail", **details)
        except Exception as exc:
            return self.add(
                test, "fail", error_type=type(exc).__name__, error=str(exc)[:300]
            )


def smoke(runner, targets, args, record):
    for variant in ("original", "ai"):
        for protocol, request in (
            ("modbus", runner._one_request),
            ("s7comm", runner._one_s7_request),
        ):

            def probe():
                result = request(targets[variant][protocol], args.timeout, 173)
                return result.status == "success", {
                    "response_status": result.status,
                    "latency_ms": result.latency_ms,
                }

            record.check(f"{variant}.{protocol}.valid_response", probe)
        url = args.ai_http if variant == "ai" else args.original_http
        record.check(
            f"{variant}.http",
            lambda: (http_status(url, args.timeout) == 200, {"url": url}),
        )
        record.check(
            f"{variant}.unsupported_function",
            lambda: (
                exchange(runner, targets[variant]["modbus"], b"\x41", args.timeout)
                == b"\xc1\x01",
                {},
            ),
        )
        record.check(
            f"{variant}.read_after_error",
            lambda: (
                runner._one_request(
                    targets[variant]["modbus"], args.timeout, 174
                ).status
                == "success",
                {},
            ),
        )
    record.check(
        "ai.modbus_s7_hmi_consistency", lambda: shared_state(runner, targets, args)
    )


def trajectory_status(before, after, pump, minimum_change):
    # Directions/bounds are this fork's programmed behaviour, not a physical reference.
    if (pump and before <= 26) or (not pump and before >= 94):
        return "inconclusive"
    delta = after - before
    return (
        "pass"
        if (delta <= -minimum_change if pump else delta >= minimum_change)
        else "fail"
    )


def behaviour(runner, targets, args, record):
    if not args.allow_writes:
        record.add(
            "behaviour",
            "not_run",
            reason="Requires --allow-writes; temporarily changes the AI cooling coil",
        )
        return
    target = targets["ai"]["modbus"]
    original = read_coil(runner, target, args.timeout)
    try:
        for value in (0, 1):
            write_coil(runner, target, value, args.timeout)
            record.check(
                f"ai.coil_{value}.readback",
                lambda: (read_coil(runner, target, args.timeout) == value, {}),
            )
            record.check(
                f"ai.coil_{value}.cross_protocol",
                lambda: shared_state(runner, targets, args),
            )
            samples, start = [], time.monotonic()
            while True:
                state = http_json(args.ai_http.rstrip("/") + "/api/state", args.timeout)
                sample = {
                    "elapsed_s": time.monotonic() - start,
                    "temperature": float(state["temperature"]),
                    "cooling_pump": state["cooling_pump"],
                }
                if not math.isfinite(sample["temperature"]):
                    raise ValueError("Non-finite temperature")
                samples.append(sample)
                if sample["elapsed_s"] >= args.phase_seconds:
                    break
                time.sleep(min(args.interval, args.phase_seconds - sample["elapsed_s"]))
            status = trajectory_status(
                samples[0]["temperature"],
                samples[-1]["temperature"],
                value,
                args.minimum_change,
            )
            if any(int(s["cooling_pump"]) != value for s in samples):
                status = "fail"
            record.add(
                f"ai.coil_{value}.temperature_direction",
                status,
                samples=samples,
                delta=samples[-1]["temperature"] - samples[0]["temperature"],
                inference="Programmed state response only; does not isolate the LLM contribution.",
            )
    finally:

        def restore():
            write_coil(runner, target, original, args.timeout)
            return read_coil(runner, target, args.timeout) == original, {
                "original_coil": original
            }

        record.check("ai.restore_original_coil", restore)
        # Time/readings have advanced. Restoring the coil is not a complete reset.


def count_journal(path, offset, tokens):
    counts = Counter()
    if path.stat().st_size < offset:
        raise ValueError("Journal truncated during test; correlation is incomplete")
    with path.open("rb") as stream:
        stream.seek(offset)
        raw = stream.read()
    for line in raw.split(b"\n")[
        :-1
    ]:  # Retry a partially written last line on the next poll.
        try:
            event = json.loads(line)
        except (ValueError, UnicodeDecodeError):
            continue
        token = event.get("ics", {}).get("raw_pdu_hex")
        if event.get("event_type") == "ics_request" and token in tokens:
            counts[token] += 1
    return counts


def es_counts(args, tokens):
    query = {
        "size": 0,
        "query": {
            "bool": {
                "filter": [
                    {"terms": {"ics.raw_pdu_hex": tokens}},
                    {"term": {"event_type": "ics_request"}},
                ]
            }
        },
        "aggs": {
            "requests": {"terms": {"field": "ics.raw_pdu_hex", "size": len(tokens)}}
        },
    }
    result = http_json(
        args.es.rstrip("/") + "/logs-aiconpot.security-default/_search",
        args.timeout,
        query,
    )
    if result.get("timed_out") or result.get("_shards", {}).get("failed", 0):
        raise ValueError("Elasticsearch returned incomplete search results")
    return Counter(
        {
            item["key"]: item["doc_count"]
            for item in result["aggregations"]["requests"]["buckets"]
        }
    )


def telemetry(runner, targets, args, record):
    path = args.journal or args.repo / "data" / "conpot_events.json"
    offset = path.stat().st_size  # Require access before generating any traffic.
    tokens, submitted, first_seen, last_absent = [], {}, {}, {}
    for _ in range(args.telemetry_requests):
        pdu = (
            b"\x41" + uuid.uuid4().bytes
        )  # Unsupported FC65, UUID payload survives NAT.
        token = pdu.hex()
        tokens.append(token)
        submitted[token] = time.monotonic()
        last_absent[token] = 0.0
        record.check(
            "telemetry.exception_response",
            lambda: (
                exchange(runner, targets["ai"]["modbus"], pdu, args.timeout)
                == b"\xc1\x01",
                {"request_pdu": token},
            ),
        )
    deadline = time.monotonic() + args.telemetry_wait
    journal_counts, indexed_counts, search_error = Counter(), Counter(), None
    while True:
        journal_counts = count_journal(path, offset, set(tokens))
        poll_start = time.monotonic()
        try:
            indexed_counts = es_counts(args, tokens)
            poll_end = time.monotonic()
            search_error = None
            for token in tokens:
                if indexed_counts[token] and token not in first_seen:
                    first_seen[token] = {
                        "lower_s": last_absent[token],
                        "upper_s": poll_end - submitted[token],
                    }
                elif not indexed_counts[token] and token not in first_seen:
                    last_absent[token] = max(0, poll_start - submitted[token])
        except Exception as exc:
            search_error = type(exc).__name__
        if (
            time.monotonic() >= deadline
        ):  # Observe full window to catch late duplicates.
            break
        time.sleep(min(args.poll_seconds, max(0, deadline - time.monotonic())))
    for label, counts in (
        ("journal", journal_counts),
        ("elasticsearch", indexed_counts),
    ):
        missing = [token for token in tokens if counts[token] == 0]
        duplicates = sum(max(0, counts[token] - 1) for token in tokens)
        status = "pass" if not missing and not duplicates else "fail"
        if label == "elasticsearch" and search_error:
            status = "inconclusive"
        record.add(
            f"telemetry.{label}.request_delivery",
            status,
            expected=len(tokens),
            unique_received=len(tokens) - len(missing),
            duplicate_documents=duplicates,
            missing=missing,
            counts=dict(counts),
            search_error=search_error if label == "elasticsearch" else None,
            visibility_intervals_s=first_seen if label == "elasticsearch" else None,
            note="Unsupported-function requests only; not general event coverage or Kibana render latency.",
        )


def export_performance_csv(directory):
    path = directory / "benchmark_results.json"
    if not path.exists():
        return
    rows = [
        json.loads(line)
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    fields = [
        "experiment",
        "variant",
        "round",
        "protocol",
        "concurrency",
        "request_count",
        "successful_request_count",
        "success_rate",
        "latency_p50_ms",
        "latency_p95_ms",
        "latency_p99_ms",
        "successful_throughput_rps",
        "cpu_percent",
        "memory_mb",
        "resource_sample_count",
        "validation_status",
        "physics_status",
    ]
    with (directory / "performance.csv").open(
        "w", newline="", encoding="utf-8"
    ) as stream:
        writer = csv.DictWriter(stream, fieldnames=fields)
        writer.writeheader()
        for row in rows:
            writer.writerow(
                {
                    "experiment": row["experiment"]["id"],
                    "variant": row["deployment"]["variant"],
                    **{k: row["benchmark"].get(k) for k in fields[2:]},
                }
            )


def performance(runner, targets, args, record):
    for clients in args.clients:
        command = [
            sys.executable,
            str(args.repo / "benchmark_conpot.py"),
            "--requests",
            str(args.requests),
            "--concurrency",
            str(clients),
            "--warmup",
            str(args.warmup),
            "--rounds",
            str(args.rounds),
            "--timeout",
            str(args.timeout),
            "--settle-seconds",
            str(args.settle_seconds),
            "--protocols",
            "modbus,s7comm",
            "--ai-host",
            args.ai_host,
            "--original-host",
            args.original_host,
            "--ai-port",
            str(args.ai_port),
            "--original-port",
            str(args.original_port),
            "--ai-s7-port",
            str(args.ai_s7_port),
            "--original-s7-port",
            str(args.original_s7_port),
            "--ai-mode",
            args.ai_mode,
            "--ai-model",
            args.ai_model,
            "--minimum-success-rate",
            "100",
            "--experiment-id",
            f"{record.run_id}-c{clients}",
            "--name",
            "thesis paired performance",
            "--output",
            str(record.directory / "benchmark_results.json"),
            "--sample-output",
            str(record.directory / "benchmark_samples.json"),
        ]
        if args.no_resource_sampling:
            command.append("--no-resource-sampling")
        print(
            f"Paired performance: {clients} clients, {args.rounds} rounds. Progress in performance-c{clients}.log",
            flush=True,
        )
        with (record.directory / f"performance-c{clients}.log").open(
            "w", encoding="utf-8"
        ) as log:
            record.add(f"performance.c{clients}.invocation", "info", command=command)
            completed = subprocess.run(
                command,
                cwd=args.repo,
                stdout=log,
                stderr=subprocess.STDOUT,
                check=False,
            )
        record.add(
            f"performance.c{clients}",
            "pass" if completed.returncode == 0 else "fail",
            returncode=completed.returncode,
        )
        export_performance_csv(record.directory)


def soak(runner, targets, args, record):
    start, tick, counts, latency = (
        time.monotonic(),
        0,
        Counter(),
        {"ai": [], "original": []},
    )
    with (record.directory / "soak_samples.ndjson").open(
        "w", encoding="utf-8"
    ) as stream:
        while time.monotonic() - start < args.duration:
            cycle_start = time.monotonic()
            order = ("original", "ai") if tick % 2 == 0 else ("ai", "original")
            for variant in order:
                result = runner._one_request(
                    targets[variant]["modbus"], args.timeout, tick & 0xFFFF
                )
                counts[(variant, result.status)] += 1
                if result.status == "success":
                    latency[variant].append(result.latency_ms)
                stream.write(
                    json.dumps(
                        {
                            "timestamp": utc_now(),
                            "run_id": record.run_id,
                            "variant": variant,
                            "elapsed_s": time.monotonic() - start,
                            "status": result.status,
                            "latency_ms": result.latency_ms,
                        }
                    )
                    + "\n"
                )
                stream.flush()
            tick += 1
            remaining = cycle_start + args.interval - time.monotonic()
            if remaining > 0:
                time.sleep(
                    min(remaining, max(0, start + args.duration - time.monotonic()))
                )
    for variant in ("original", "ai"):
        attempted = sum(n for (v, status), n in counts.items() if v == variant)
        success = counts[(variant, "success")]
        record.add(
            f"soak.{variant}",
            "pass" if attempted and success == attempted else "fail",
            attempted=attempted,
            successful=success,
            elapsed_s=time.monotonic() - start,
            p95_ms=runner._percentile(latency[variant], 0.95),
            status_counts={s: n for (v, s), n in counts.items() if v == variant},
            note="Sequential alternating probes; failures reduce achieved sample rate. No availability interpolation.",
        )


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--repo",
        type=Path,
        default=Path.cwd(),
        help="Existing Conpot 0.6 repository root",
    )
    parser.add_argument("--suite", choices=PLAN, default="smoke")
    parser.add_argument(
        "--plan",
        action="store_true",
        help="Print plan only; no networking or file creation",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=Path(__file__).resolve().parent / "benchmark-runs",
    )
    parser.add_argument("--run-id", default=None)
    parser.add_argument("--ai-host", default="127.0.0.1")
    parser.add_argument("--original-host", default="127.0.0.1")
    parser.add_argument("--ai-port", type=int, default=5020)
    parser.add_argument("--original-port", type=int, default=5021)
    parser.add_argument("--ai-s7-port", type=int, default=102)
    parser.add_argument("--original-s7-port", type=int, default=1102)
    parser.add_argument("--ai-http", default="http://127.0.0.1:8080")
    parser.add_argument("--original-http", default="http://127.0.0.1:8081")
    parser.add_argument("--timeout", type=float, default=3)
    parser.add_argument(
        "--ai-mode",
        choices=("disabled", "local", "hosted", "unavailable", "unknown"),
        default="unknown",
    )
    parser.add_argument("--ai-model", default="unknown")
    parser.add_argument("--clients", type=int, nargs="+", default=[1, 5, 10])
    parser.add_argument("--requests", type=int, default=300)
    parser.add_argument("--warmup", type=int, default=20)
    parser.add_argument("--rounds", type=int, default=3)
    parser.add_argument("--settle-seconds", type=float, default=3)
    parser.add_argument("--no-resource-sampling", action="store_true")
    parser.add_argument("--allow-writes", action="store_true")
    parser.add_argument("--phase-seconds", type=float, default=30)
    parser.add_argument("--minimum-change", type=float, default=0.5)
    parser.add_argument("--interval", type=float, default=2)
    parser.add_argument("--duration", type=float, default=1800)
    parser.add_argument("--modbus-tolerance", type=float, default=1)
    parser.add_argument("--hmi-tolerance", type=float, default=0.75)
    parser.add_argument("--es", default="http://127.0.0.1:9200")
    parser.add_argument("--journal", type=Path)
    parser.add_argument("--telemetry-requests", type=int, default=10)
    parser.add_argument("--telemetry-wait", type=float, default=20)
    parser.add_argument("--poll-seconds", type=float, default=0.5)
    args = parser.parse_args(argv)
    for key in (
        "timeout",
        "phase_seconds",
        "minimum_change",
        "interval",
        "duration",
        "telemetry_wait",
        "poll_seconds",
    ):
        if not math.isfinite(getattr(args, key)) or getattr(args, key) <= 0:
            parser.error(f"--{key.replace('_', '-')} must be finite and positive")
    for key in ("settle_seconds", "modbus_tolerance", "hmi_tolerance"):
        if not math.isfinite(getattr(args, key)) or getattr(args, key) < 0:
            parser.error(f"--{key.replace('_', '-')} must be finite and nonnegative")
    if (
        args.requests < 1
        or args.rounds < 1
        or args.warmup < 0
        or not all(1 <= n <= 100 for n in args.clients)
    ):
        parser.error(
            "Positive requests/rounds, nonnegative warmup and 1-100 clients required"
        )
    if not 1 <= args.telemetry_requests <= 100:
        parser.error("--telemetry-requests must be 1-100")
    for key in ("ai_port", "original_port", "ai_s7_port", "original_s7_port"):
        if not 1 <= getattr(args, key) <= 65535:
            parser.error(f"Invalid port: {key}")
    if args.run_id and not re.fullmatch(r"[A-Za-z0-9_-]{1,100}", args.run_id):
        parser.error("--run-id must be 1-100 letters, digits, underscores or hyphens")
    args.repo = args.repo.resolve()
    return args


def main(argv=None):
    args = parse_args(argv)
    if args.plan:
        print(
            json.dumps(
                {
                    "version": VERSION,
                    "suites": PLAN,
                    "selected": args.suite,
                    "important": "AI mode labels do not change server configuration. --plan runs no live benchmark.",
                },
                indent=2,
            )
        )
        return 0
    run_id = (
        args.run_id
        or f"{args.suite}-{datetime.now(timezone.utc):%Y%m%dT%H%M%SZ}-{uuid.uuid4().hex[:8]}"
    )
    directory = args.output.resolve() / run_id
    directory.mkdir(parents=True, exist_ok=False)
    record = Recorder(directory, run_id)
    manifest = {
        "run_id": run_id,
        "started_utc": utc_now(),
        "kit_version": VERSION,
        "python": sys.version,
        "arguments": {
            k: str(v) if isinstance(v, Path) else v for k, v in vars(args).items()
        },
        "script_sha256": digest(Path(__file__)),
        "runtime_container_versions": "not_verified",
        "ai_mode_is_operator_label": True,
        "source_version_is_not_runtime_version": True,
    }
    exit_code = 2
    try:
        runner, version = load_runner(args.repo)
        manifest.update(
            source_conpot_version=version,
            runner_version=runner.RUNNER_VERSION,
            runner_sha256=digest(args.repo / "benchmark_conpot.py"),
        )
        targets = {
            variant: {
                protocol: runner.Target(
                    variant,
                    getattr(args, f"{variant}_host"),
                    getattr(
                        args,
                        (
                            f"{variant}_port"
                            if protocol == "modbus"
                            else f"{variant}_s7_port"
                        ),
                    ),
                    "aiconpot-honeypot" if variant == "ai" else "conpot-original",
                )
                for protocol in ("modbus", "s7comm")
            }
            for variant in ("original", "ai")
        }
        (directory / "manifest.json").write_text(
            json.dumps(manifest, indent=2), encoding="utf-8"
        )
        globals()[args.suite](runner, targets, args, record)
        statuses = {r["status"] for r in record.rows}
        exit_code = (
            1
            if "fail" in statuses
            else 2 if statuses & {"not_run", "inconclusive"} else 0
        )
    except KeyboardInterrupt:
        record.add(
            "run.interrupted",
            "inconclusive",
            reason="Interrupted; preserve partial evidence",
        )
    except Exception as exc:
        record.add(
            "run.error",
            "inconclusive",
            error_type=type(exc).__name__,
            error=str(exc)[:300],
        )
    finally:
        manifest.update(finished_utc=utc_now(), exit_code=exit_code)
        (directory / "manifest.json").write_text(
            json.dumps(manifest, indent=2), encoding="utf-8"
        )
        (directory / "summary.json").write_text(
            json.dumps(
                {"run_id": run_id, "exit_code": exit_code, "checks": record.rows},
                indent=2,
                allow_nan=False,
            ),
            encoding="utf-8",
        )
        print(f"Results: {directory}", flush=True)
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
