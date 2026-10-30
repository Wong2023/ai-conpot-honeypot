"""Bounded hosted-provider smoke against the standalone localhost API stack.

This sends synthetic Modbus/S7 traffic and can incur provider charges for one
plant refresh and summaries when its two sessions close. It never reads API
credentials, changes services, or qualifies model accuracy. The stock Original
acceptance hold remains independent of this integration result.
"""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import ipaddress
import json
import math
from pathlib import Path
import re
import socket
import struct
import sys
import time
import uuid
from urllib.parse import urlsplit
from urllib.request import ProxyHandler, build_opener

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from benchmark_conpot import (
    Target,
    _pack_s7_job,
    _parse_s7_response,
    _recv_exact,
    _recv_tpkt,
    _s7_connect_and_negotiate,
)

ROOT = Path(__file__).resolve().parents[1]
SENSORS = ("30001", "30002", "30003")
HMI_FIELDS = ("temperature", "pressure", "water_level")


class CheckFailure(RuntimeError):
    """A fixed diagnostic code safe to include in public evidence."""


def require(condition, code):
    if not condition:
        raise CheckFailure(code)


def finite_number(value):
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(value)
    )


def load_state(directory):
    raw = json.loads((directory / "factory_state.json").read_text(encoding="utf-8"))
    values = [raw["analog_inputs"][key] for key in SENSORS]
    require(all(finite_number(value) for value in values), "invalid_state_sensors")
    require(finite_number(raw.get("last_physics_update")), "missing_physics_timestamp")
    return raw


class Journal:
    """Consume only complete new lines; never reuse a previous run's evidence."""

    def __init__(self, path):
        self.path = path
        status = path.stat()
        self.identity = (status.st_dev, status.st_ino)
        self.offset = status.st_size
        self.pending = b""

    def read_new(self):
        status = self.path.stat()
        require((status.st_dev, status.st_ino) == self.identity, "journal_replaced")
        require(status.st_size >= self.offset, "journal_truncated")
        require(
            status.st_size - self.offset <= 4 * 1024 * 1024,
            "journal_growth_exceeds_bound",
        )
        with self.path.open("rb") as handle:
            handle.seek(self.offset)
            chunk = handle.read()
            self.offset = handle.tell()
        lines = (self.pending + chunk).split(b"\n")
        self.pending = lines.pop()
        require(len(self.pending) <= 1024 * 1024, "journal_line_exceeds_bound")
        events = [json.loads(line) for line in lines if line.strip()]
        require(
            all(isinstance(event, dict) for event in events), "invalid_journal_event"
        )
        return events


class Wire:
    def __init__(self, args):
        self.args = args
        self.modbus_socket = None
        self.s7_socket = None
        self.transaction = 0
        self.opener = build_opener(ProxyHandler({}))

    def connect(self):
        self.modbus_socket = socket.create_connection(
            (self.args.host, self.args.modbus_port), timeout=self.args.socket_timeout
        )

    def exchange(self, pdu):
        self.transaction = (self.transaction + 1) & 0xFFFF
        self.modbus_socket.sendall(
            struct.pack(">HHHB", self.transaction, 0, len(pdu) + 1, 1) + pdu
        )
        header = _recv_exact(self.modbus_socket, 7)
        transaction, protocol, length, unit = struct.unpack(">HHHB", header)
        require(
            (transaction, protocol, unit) == (self.transaction, 0, 1)
            and 2 <= length <= 254,
            "invalid_modbus_header",
        )
        reply = _recv_exact(self.modbus_socket, length - 1)
        require(reply[0] == pdu[0], "modbus_exception_or_function_mismatch")
        return reply

    def coils(self):
        reply = self.exchange(bytes.fromhex("0100000002"))
        require(len(reply) == 3 and reply[:2] == b"\x01\x01", "invalid_coil_response")
        return reply[2] & 3

    def invalidate(self, coils):
        pdu = struct.pack(">BHH", 5, 0, 0xFF00 if coils & 1 else 0)
        require(self.exchange(pdu) == pdu, "unchanged_coil_write_failed")

    def modbus(self):
        reply = self.exchange(struct.pack(">BHH", 4, 30001, 3))
        require(len(reply) == 8 and reply[:2] == b"\x04\x06", "invalid_sensor_response")
        return list(struct.unpack(">3H", reply[2:]))

    def s7(self):
        if self.s7_socket is None:
            target = Target("ai", self.args.host, self.args.s7_port, "isolated-api")
            self.s7_socket = _s7_connect_and_negotiate(
                target, self.args.socket_timeout, 1
            )
        spec = bytes.fromhex("120a1002") + struct.pack(">HHB", 24, 1, 0x84) + bytes(3)
        self.s7_socket.sendall(_pack_s7_job(2, bytes((4, 1)) + spec))
        parameters, reply = _parse_s7_response(_recv_tpkt(self.s7_socket), 2)
        require(parameters == bytes((4, 1)), "invalid_s7_parameters")
        require(
            len(reply) == 28 and reply[:4] == bytes.fromhex("ff0400c0"),
            "invalid_s7_db1",
        )
        require(reply[17:] == bytes(11), "nonzero_reserved_s7_bytes")
        return list(struct.unpack(">3f", reply[4:16]))

    def hmi(self):
        url = f"http://{self.args.host}:{self.args.hmi_port}/api/state"
        with self.opener.open(url, timeout=self.args.socket_timeout) as response:
            raw = json.load(response)
        require(raw.get("status") == "success", "hmi_state_failed")
        return [raw[key] for key in HMI_FIELDS]

    def close(self):
        for connection in (self.modbus_socket, self.s7_socket):
            if connection is not None:
                connection.close()
        self.modbus_socket = self.s7_socket = None


def check_reading(kind, values, before, after):
    require(
        len(values) == 3 and all(finite_number(value) for value in values),
        "invalid_wire_sensors",
    )
    tolerance = {"modbus": 0.71, "s7": 0.201, "hmi": 0.206}[kind]
    for index, key in enumerate(SENSORS):
        low, high = sorted((before["analog_inputs"][key], after["analog_inputs"][key]))
        require(
            low - tolerance <= values[index] <= high + tolerance,
            f"{kind}_state_mismatch",
        )
    # Bracketing handles elapsed physics. The tolerance includes one bounded AI
    # adjustment and each interface's integer/REAL/two-decimal representation.


def ai_evidence(event):
    """Keep allowlisted diagnostics even when a response fails the gate."""
    ai = event.get("ai") or {}
    application = event.get("ai_application") or {}
    applied = application.get("applied_sensors")
    stale = application.get("stale_sensors")
    result = {
        "status": (
            ai.get("status") if ai.get("status") in ("success", "error") else "unknown"
        ),
        "cache_applied": application.get("applied") is True,
        "applied_sensors": [
            key for key in SENSORS if isinstance(applied, list) and key in applied
        ],
        "stale_sensors": [
            key for key in SENSORS if isinstance(stale, list) and key in stale
        ],
    }
    for key in ("latency_ms", "prompt_tokens", "completion_tokens", "total_tokens"):
        value = ai.get(key)
        if finite_number(value) and value >= 0:
            result[key] = value
    return result


def summarize_ai(event, args):
    ai = event.get("ai") or {}
    require(ai.get("model") == args.model, "unexpected_ai_model")
    endpoint = urlsplit(ai.get("base_url") or "")
    require(
        endpoint.scheme == "https"
        and endpoint.hostname == args.api_host
        and not endpoint.username
        and not endpoint.password,
        "unexpected_hosted_api_origin",
    )
    expected_status = "error" if args.expect_api_error else "success"
    require(ai.get("status") == expected_status, "unexpected_ai_status")
    application = event.get("ai_application") or {}
    applied = application.get("applied_sensors")
    if args.expect_api_error:
        require(application.get("applied") is not True, "failed_response_applied")
    else:
        require(
            application.get("applied") is True
            and isinstance(applied, list)
            and bool(applied)
            and all(key in SENSORS for key in applied),
            "no_explicit_model_sensor_applied",
        )
    return ai_evidence(event)


def summarize_summary(event, args):
    summary = event.get("summary") or {}
    require(summary.get("model") == args.model, "unexpected_summary_model")
    expected_status = "error" if args.expect_api_error else "success"
    expected_origin = "fallback" if args.expect_api_error else "model"
    require(summary.get("status") == expected_status, "unexpected_summary_status")
    require(event.get("summary_origin") == expected_origin, "unproven_summary_origin")
    text = summary.get("text")
    require(isinstance(text, str) and bool(text.strip()), "missing_summary_text")
    return {
        "status": expected_status,
        "origin": expected_origin,
        "text_characters": len(text),
    }


def exercise(
    args,
    report,
    wire=None,
    journal=None,
    now=time.monotonic,
    sleep=time.sleep,
    state=None,
):
    wire = wire or Wire(args)
    journal = journal or Journal(args.runtime_directory / "conpot_events.json")
    state = state or (lambda: load_state(args.runtime_directory))
    events = []
    initial = state()
    started = now()
    deadline = started + args.timeout
    report["checks"] = {}
    readings = {}
    try:
        wire.connect()
        coils = wire.coils()
        wire.invalidate(
            coils
        )  # Same value: queues a refresh without changing the pump.
        for kind in ("modbus", "s7", "hmi"):
            before = state()
            read_started = now()
            values = getattr(wire, kind)()
            elapsed_ms = (now() - read_started) * 1000
            after = state()
            check_reading(kind, values, before, after)
            require(elapsed_ms <= args.max_cached_read_ms, "cached_read_too_slow")
            readings[kind] = {"values": values, "latency_ms": round(elapsed_ms, 3)}
        report["readings"] = readings
        session_id = None
        ai_event = None
        while now() < deadline:
            wire.coils()  # Keep sessions alive without triggering another AI refresh.
            events.extend(journal.read_new())
            refreshes = [
                event
                for event in events
                if event.get("event_type") == "cache_telemetry"
                and (event.get("cache") or {}).get("refresh_triggered") is True
            ]
            require(len(refreshes) <= 1, "multiple_logical_refreshes")
            if refreshes:
                session_id = refreshes[0].get("session_id")
                require(bool(session_id), "refresh_has_no_session")
                candidates = [
                    event
                    for event in events
                    if event.get("event_type") == "ai_telemetry"
                    and event.get("session_id") == session_id
                ]
                require(len(candidates) <= 1, "multiple_ai_completions")
                if candidates:
                    ai_event = candidates[0]
                    break
            sleep(min(0.25, max(0, deadline - now())))
        require(ai_event is not None, "hosted_refresh_timeout_or_missing_evidence")
        report["ai"] = ai_evidence(ai_event)
        report["ai"] = summarize_ai(ai_event, args)
        cache_hits = [
            event
            for event in events
            if event.get("event_type") == "cache_telemetry"
            and (event.get("cache") or {}).get("result") == "hit"
        ]
        require(bool(cache_hits), "missing_cached_read_evidence")
        report["checks"]["one_logical_refresh"] = True
        report["checks"]["cached_protocol_reads_consistent"] = True
        while (
            now() < deadline
            and state()["last_physics_update"] <= initial["last_physics_update"]
        ):
            wire.coils()
            sleep(min(0.25, max(0, deadline - now())))
        final = state()
        require(
            final["last_physics_update"] > initial["last_physics_update"],
            "physics_did_not_progress",
        )
        report["checks"]["physics_progress"] = True
        report["physics_time_before"] = initial["last_physics_update"]
        report["physics_time_after"] = final["last_physics_update"]
    finally:
        wire.close()  # Only these two sessions close; summaries may be billable.
    # Session ids remain in memory only. Evidence stores metadata, never prompts,
    # provider error bodies, engineer comments, or summary text.
    summary_event = None
    summary_deadline = now() + args.summary_timeout
    while now() < summary_deadline:
        events.extend(journal.read_new())
        summaries = [
            event
            for event in events
            if event.get("event_type") == "session_summary"
            and event.get("session_id") == session_id
        ]
        require(len(summaries) <= 1, "multiple_session_summaries")
        if summaries:
            summary_event = summaries[0]
            break
        sleep(min(0.25, max(0, summary_deadline - now())))
    require(summary_event is not None, "hosted_summary_timeout_or_missing_evidence")
    report["summary"] = summarize_summary(summary_event, args)
    report["checks"]["summary_origin_verified"] = True
    report["logical_refreshes"] = 1
    report["elapsed_seconds"] = round(now() - started, 3)
    report["passed"] = True


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--modbus-port", type=int, default=25020)
    parser.add_argument("--s7-port", type=int, default=2102)
    parser.add_argument("--hmi-port", type=int, default=28080)
    parser.add_argument(
        "--runtime-directory", type=Path, default=ROOT / "data/migration-api/runtime"
    )
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--image-id", required=True)
    parser.add_argument("--provider", required=True)
    parser.add_argument("--model", required=True)
    parser.add_argument("--api-host", default="api.openai.com")
    parser.add_argument("--timeout", type=float, default=120)
    parser.add_argument("--summary-timeout", type=float, default=120)
    parser.add_argument("--socket-timeout", type=float, default=3)
    parser.add_argument("--max-cached-read-ms", type=float, default=1000)
    parser.add_argument("--expect-api-error", action="store_true")
    args = parser.parse_args(argv)
    try:
        host = ipaddress.ip_address(args.host)
        require(host.version == 4 and host.is_loopback, "loopback_ipv4_required")
        require(
            (args.modbus_port, args.s7_port, args.hmi_port) == (25020, 2102, 28080),
            "standalone_api_ports_required",
        )
        require(
            args.runtime_directory.resolve()
            == (ROOT / "data/migration-api/runtime").resolve(),
            "standalone_api_runtime_required",
        )
        require(
            re.fullmatch(r"sha256:[0-9a-f]{64}", args.image_id),
            "exact_image_digest_required",
        )
        require(
            re.fullmatch(r"[A-Za-z0-9.-]{1,253}", args.api_host)
            and "." in args.api_host,
            "invalid_api_host",
        )
        require(
            all(
                re.fullmatch(r"[A-Za-z0-9_.:/-]{1,120}", item)
                for item in (args.provider, args.model)
            ),
            "invalid_provider_or_model_label",
        )
        require(
            all(
                math.isfinite(value) and 0 < value <= 180
                for value in (args.timeout, args.summary_timeout)
            ),
            "invalid_polling_deadline",
        )
        require(
            math.isfinite(args.socket_timeout) and 0 < args.socket_timeout <= 10,
            "invalid_socket_timeout",
        )
        require(
            math.isfinite(args.max_cached_read_ms)
            and 0 < args.max_cached_read_ms <= 1000,
            "invalid_cache_latency_gate",
        )
        require(not args.output.exists(), "evidence_already_exists")
    except (CheckFailure, ValueError) as error:
        parser.error(str(error) if isinstance(error, CheckFailure) else "invalid_host")
    return args


def main(argv=None):
    args = parse_args(argv)
    report = {
        "run_id": "hosted-api-" + str(uuid.uuid4()),
        "started_at": datetime.now(timezone.utc).isoformat(),
        "traffic_class": "migration_validation",
        "validation_scope": "hosted_integration",
        "model_quality_evaluated": False,
        "original_acceptance_hold": True,
        "runtime_image_id": args.image_id,
        "image_id_source": "operator_supplied; capture docker inspect separately",
        "sdk_requests_can_outlive_polling_deadline": True,
        "provider": args.provider,
        "model": args.model,
        "api_host": args.api_host,
        "scenario": "api_error" if args.expect_api_error else "provider_success",
        "limits": {
            "plant_timeout_seconds": args.timeout,
            "summary_timeout_seconds": args.summary_timeout,
            "socket_timeout_seconds": args.socket_timeout,
            "cached_read_max_ms": args.max_cached_read_ms,
        },
        "passed": False,
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with args.output.open("x", encoding="utf-8") as handle:
        try:
            exercise(args, report)
        except Exception as error:
            report["failure"] = {"type": type(error).__name__}
            if isinstance(error, CheckFailure):
                report["failure"]["code"] = str(error)
        finally:
            report["finished_at"] = datetime.now(timezone.utc).isoformat()
            json.dump(report, handle, indent=2, allow_nan=False)
            handle.write("\n")
    print(json.dumps({"passed": report["passed"], "scenario": report["scenario"]}))
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
