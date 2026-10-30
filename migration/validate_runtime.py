"""Repeatable validation against explicitly named isolated migration containers.

This generates labelled test traffic and writes only the two requested result
files. It never discovers deployments, changes Compose, or resets ingestion.
Run from a container attached only to the isolated validation network.
"""

from __future__ import annotations

import argparse
import collections
import concurrent.futures
import itertools
import json
import math
import socket
import statistics
import struct
import sys
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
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


class ContractFailure(AssertionError):
    pass


def require(condition, message):
    if not condition:
        raise ContractFailure(message)


def utc_now():
    return datetime.now(timezone.utc).isoformat()


def percentiles(values):
    ordered = sorted(values)

    def at(percent):
        if not ordered:
            return None
        index = (len(ordered) - 1) * percent
        lo, hi = math.floor(index), math.ceil(index)
        return round(ordered[lo] + (ordered[hi] - ordered[lo]) * (index - lo), 3)

    return {
        "count": len(ordered),
        "p50_ms": at(0.5),
        "p95_ms": at(0.95),
        "p99_ms": at(0.99),
        "max_ms": round(max(ordered), 3) if ordered else None,
    }


class Evidence:
    def __init__(self, path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.stream = path.open("x", encoding="utf-8")
        self.lock = threading.Lock()
        self.run_id = str(uuid.uuid4())
        self.counts = collections.Counter()
        self.latencies = collections.defaultdict(list)
        self.failures = []
        self.accepted_writes = 0

    def record(self, operation, variant, status, latency_ms, detail):
        event = {
            "timestamp": utc_now(),
            "run_id": self.run_id,
            "traffic_class": "migration_validation",
            "operation": operation,
            "variant": variant,
            "status": status,
            "latency_ms": round(latency_ms, 3),
            "detail": detail,
        }
        with self.lock:
            self.stream.write(json.dumps(event, allow_nan=False) + "\n")
            self.stream.flush()
            self.counts[status] += 1
            self.latencies[variant + "/" + operation].append(latency_ms)
            if status in {"correctness_failure", "request_failure"}:
                self.failures.append(event)
            if detail and isinstance(detail, dict) and detail.get("accepted_write"):
                self.accepted_writes += 1
        return event

    def call(self, operation, variant, fn):
        started = time.perf_counter()
        try:
            detail = fn()
            status = "success"
        except Exception as exc:
            detail = {"error_type": type(exc).__name__, "error": str(exc)}
            status = (
                "correctness_failure"
                if isinstance(exc, ContractFailure)
                else "request_failure"
            )
        self.record(
            operation, variant, status, (time.perf_counter() - started) * 1000, detail
        )
        return detail if status == "success" else None


class Runtime:
    def __init__(self, args, evidence):
        self.args, self.evidence = args, evidence
        self.ids = itertools.count(1)
        self.writer_lock = threading.Lock()
        self.opener = build_opener(ProxyHandler({}))

    def host(self, variant):
        return self.args.ai_host if variant == "ai" else self.args.original_host

    def modbus(self, variant, pdu, unit=1):
        transaction = next(self.ids) & 0xFFFF
        with socket.create_connection(
            (self.host(variant), self.args.modbus_port), timeout=self.args.timeout
        ) as sock:
            sock.sendall(struct.pack(">HHHB", transaction, 0, len(pdu) + 1, unit) + pdu)
            header = _recv_exact(sock, 7)
            tid, protocol, length, uid = struct.unpack(">HHHB", header)
            require(
                tid == transaction
                and protocol == 0
                and uid == unit
                and 2 <= length <= 254,
                "Invalid Modbus MBAP response",
            )
            return _recv_exact(sock, length - 1)

    def registers(self, variant):
        response = self.modbus(variant, struct.pack(">BHH", 4, 30001, 3), unit=2)
        require(len(response) == 8 and response[:2] == b"\x04\x06", "FC4 failed")
        values = struct.unpack(">3H", response[2:])
        if variant == "ai":
            require(
                24 <= values[0] <= 95 and 0 <= values[1] <= 5 and 0 <= values[2] <= 100,
                "Modbus plant values out of bounds: %r" % (values,),
            )
        return {"values": values}

    def coils(self):
        response = self.modbus("ai", bytes.fromhex("0100000002"))
        require(len(response) == 3 and response[:2] == b"\x01\x01", "FC1 failed")
        return response[2] & 3

    def s7(
        self, variant, function=None, offset=0, payload=None, count=24, db=1, bit=False
    ):
        request_id = next(self.ids) & 0xFFFF
        target = Target(variant, self.host(variant), self.args.s7_port, "isolated")
        with _s7_connect_and_negotiate(target, self.args.timeout, request_id) as sock:
            if function is None:
                return {"negotiated": True}
            count = len(payload) if payload is not None else count
            spec = (
                bytes((0x12, 0x0A, 0x10, 1 if bit else 2))
                + struct.pack(">HHB", count, db, 0x84)
                + (offset if bit else offset * 8).to_bytes(3, "big")
            )
            data = b""
            if payload is not None:
                data = (
                    struct.pack(">BBH", 0, 3 if bit else 4, count if bit else count * 8)
                    + payload
                )
            request_id = (request_id + 1) & 0xFFFF
            sock.sendall(_pack_s7_job(request_id, bytes((function, 1)) + spec, data))
            parameters, response = _parse_s7_response(_recv_tpkt(sock), request_id)
            require(
                parameters == bytes((function, 1)), "Unexpected S7 response parameters"
            )
            return response

    def plant(self):
        response = self.s7("ai", 4)
        require(
            len(response) == 28 and response[:4] == bytes.fromhex("ff0400c0"),
            "S7 DB1 read failed",
        )
        temperature, pressure, level = struct.unpack(">3f", response[4:16])
        require(
            all(math.isfinite(v) for v in (temperature, pressure, level)),
            "Nonfinite S7 values",
        )
        require(
            24 <= temperature <= 95 and 0 <= pressure <= 5 and 0 <= level <= 100,
            "S7 plant values out of bounds",
        )
        require(response[17:] == bytes(11), "Reserved S7 bytes are nonzero")
        return {
            "temperature": temperature,
            "pressure": pressure,
            "level": level,
            "pump_bits": response[16] & 3,
        }

    def hmi(self):
        with self.opener.open(
            "http://%s:%s/api/state" % (self.args.ai_host, self.args.hmi_port),
            timeout=self.args.timeout,
        ) as response:
            data = json.load(response)
        require(data.get("status") == "success", "HMI state failed")
        require(
            all(
                math.isfinite(data[field])
                for field in ("temperature", "pressure", "water_level")
            ),
            "Invalid HMI sensor data",
        )
        return {
            field: data[field]
            for field in ("temperature", "pressure", "water_level", "last_update")
        }

    def write_s7(self, offset, payload, sequence, bit=False):
        response = self.s7("ai", 5, offset=offset, payload=payload, bit=bit)
        require(response == b"\xff", "S7 write was rejected: %s" % response.hex())
        self.evidence.record(
            "accepted_s7_write",
            "ai",
            "success",
            0,
            {
                "accepted_write": True,
                "sequence": sequence,
                "offset": offset,
                "bit_addressing": bit,
                "payload_hex": payload.hex(),
            },
        )

    def write_cycle(self, sequence):
        with self.writer_lock:
            expected = sequence % 4
            for coil in range(2):
                value = (expected >> coil) & 1
                request = struct.pack(">BHH", 5, coil, 0xFF00 if value else 0)
                response = self.modbus("ai", request)
                require(response == request, "FC5 accepted-write echo mismatch")
                self.evidence.record(
                    "accepted_modbus_write",
                    "ai",
                    "success",
                    0,
                    {
                        "accepted_write": True,
                        "sequence": sequence,
                        "coil": coil,
                        "value": value,
                    },
                )
            actual = self.plant()["pump_bits"]
            require(
                actual == expected,
                "Lost Modbus pump write: expected %s got %s" % (expected, actual),
            )
            # A bit write must preserve the neighbouring pump bit.
            bit_value = 1 - (expected & 1)
            self.write_s7(96, bytes((bit_value,)), sequence, bit=True)
            expected = (expected & 2) | bit_value
            require(
                self.coils() == expected,
                "S7 BIT write not visible in Modbus or changed neighbouring bit",
            )
            # Byte writes update both pumps, matching the existing plant contract.
            expected ^= 3
            self.write_s7(12, bytes((expected,)), sequence)
            require(self.coils() == expected, "S7 BYTE write not visible in Modbus")
            if sequence % 6 == 0:
                start = time.monotonic()
                self.write_s7(0, struct.pack(">f", 70.5), sequence)
                image = self.plant()
                registers = self.registers("ai")["values"]
                tolerance = 0.6 + (time.monotonic() - start) * 0.12
                require(
                    abs(image["temperature"] - 70.5) <= tolerance,
                    "Sensor write not visible in S7 within physics/AI tolerance",
                )
                require(
                    abs(registers[0] - 70.5) <= 1 + tolerance,
                    "Sensor write not visible in Modbus within rounding/physics tolerance",
                )
            return {"sequence": sequence, "verified_pump_bits": expected}

    def invalid_cases(self):
        for request, expected in (
            ("0500000001", "8503"),
            ("0400000000", "8403"),
            ("0100800002", "8102"),
            ("0675310058", "8602"),
        ):
            before = self.coils()
            require(
                self.modbus("ai", bytes.fromhex(request)) == bytes.fromhex(expected),
                "Wrong Modbus exception",
            )
            require(self.coils() == before, "Rejected Modbus write changed pump state")
        response = self.s7("ai", 4, count=4, db=2)
        require(response[:1] == b"\x0a", "Unknown S7 DB2 was not refused")
        response = self.s7("ai", 4, offset=23, count=2)
        require(response[:1] != b"\xff", "Out-of-range S7 read accepted")
        # Reserved-byte writes are acknowledged but ignored.
        self.write_s7(13, bytes((0xFF,)) * 11, "reserved")
        self.plant()
        return {"modbus_rejections": 4, "s7_rejections": 2, "reserved_bytes": "zero"}

    def local_physics(self):
        self.write_s7(0, struct.pack(">3fB", 70, 2.8, 50, 0), "physics-baseline")
        before = self.plant()
        started = time.monotonic()
        time.sleep(6)
        after = self.plant()
        require(
            after["temperature"] > before["temperature"] + 0.05,
            "Boiler did not heat during six seconds with cooling off",
        )
        return {
            "elapsed_sec": round(time.monotonic() - started, 3),
            "before": before,
            "after": after,
        }

    def udp(self, variant, port, request):
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.settimeout(self.args.timeout)
            sock.sendto(request, (self.host(variant), port))
            return sock.recvfrom(65535)[0]

    def upstream_tftp_negative(self, variant):
        """Retain the stock missing-file defect without mislabelling positive smoke."""
        started = time.perf_counter()
        try:
            response = self.udp(
                variant,
                self.args.tftp_port,
                b"\x00\x01migration-nonexistent-file\x00octet\x00",
            )
            require(
                response[:4] == b"\x00\x05\x00\x01",
                "Unexpected TFTP missing-file response",
            )
            status, detail = "success", {
                "expected": "file-not-found response",
                "required_gate": False,
            }
        except TimeoutError:
            status, detail = "known_upstream_limitation", {
                "expected": "file-not-found response",
                "observed": "timeout",
                "required_gate": False,
                "explanation": "Pinned upstream tftp_handler lets fs.errors.ResourceNotFound escape; initial smoke and service logs preserve the failure evidence for both variants.",
            }
        except Exception as exc:
            status, detail = "request_failure", {
                "error_type": type(exc).__name__,
                "error": str(exc),
            }
        self.evidence.record(
            "diagnostic_tftp_missing_file",
            variant,
            status,
            (time.perf_counter() - started) * 1000,
            detail,
        )

    def protocol_smoke(self, variant, protocol):
        host = self.host(variant)
        if protocol == "modbus":
            return self.registers(variant)
        if protocol == "s7comm":
            return self.s7(variant)
        if protocol == "http":
            with self.opener.open(
                "http://%s:%s/index.html" % (host, self.args.http_port),
                timeout=self.args.timeout,
            ) as response:
                require(
                    response.status == 200 and len(response.read()) > 0,
                    "HTTP page unavailable",
                )
        elif protocol == "ftp":
            with socket.create_connection(
                (host, self.args.ftp_port), timeout=self.args.timeout
            ) as sock:
                require(sock.recv(1024).startswith(b"220"), "FTP banner unavailable")
                sock.sendall(b"QUIT\r\n")
                require(sock.recv(1024).startswith(b"221"), "FTP QUIT failed")
        elif protocol == "tftp":
            # Use the shipped positive fixture, and ACK the negotiated TID so
            # the transfer closes normally. Missing-file handling is a separate
            # diagnostic because stock upstream currently drops that request.
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
                sock.settimeout(self.args.timeout)
                sock.sendto(
                    b"\x00\x01tftp_data.txt\x00octet\x00", (host, self.args.tftp_port)
                )
                response, transfer_address = sock.recvfrom(1024)
                require(
                    response[:4] == b"\x00\x03\x00\x01",
                    "TFTP fixture DATA block unavailable",
                )
                require(
                    response[4:]
                    == b"This is just a test file for Conpot's TFTP server\n",
                    "TFTP fixture content mismatch",
                )
                sock.sendto(b"\x00\x04\x00\x01", transfer_address)
        elif protocol == "bacnet":
            request = struct.pack(
                ">BBH7BIBB",
                0x81,
                0x0A,
                17,
                1,
                4,
                0,
                5,
                1,
                12,
                12,
                0x023FFFFF,
                0x19,
                0x78,
            )
            response = self.udp(variant, self.args.bacnet_port, request)
            require(
                len(response) >= 19
                and response[0] == 0x81
                and response[6] & 0xF0 == 0x30,
                "BACnet vendor ReadProperty failed",
            )
        elif protocol == "ipmi":
            payload = bytes.fromhex("2018c88100388e04b5")
            request = (
                bytes.fromhex("0600ff07000000000000000000")
                + bytes((len(payload),))
                + payload
            )
            response = self.udp(variant, self.args.ipmi_port, request)
            require(
                len(response) >= 22
                and response[:4] == bytes.fromhex("0600ff07")
                and response[19] == 0x38
                and response[20] == 0,
                "IPMI channel capabilities failed",
            )
        elif protocol == "snmp":
            from pyasn1.codec.ber import decoder, encoder
            from pysnmp.proto.api import v2c

            pdu = v2c.GetRequestPDU()
            v2c.apiPDU.set_defaults(pdu)
            v2c.apiPDU.set_varbinds(pdu, (((1, 3, 6, 1, 2, 1, 1, 1, 0), v2c.Null("")),))
            message = v2c.Message()
            v2c.apiMessage.set_defaults(message)
            v2c.apiMessage.set_community(message, "public")
            v2c.apiMessage.set_pdu(message, pdu)
            response, rest = decoder.decode(
                self.udp(variant, self.args.snmp_port, encoder.encode(message)),
                asn1Spec=v2c.Message(),
            )
            result = v2c.apiMessage.get_pdu(response)
            require(
                not rest
                and int(v2c.apiPDU.get_error_status(result)) == 0
                and bool(v2c.apiPDU.get_varbinds(result)),
                "SNMP sysDescr GET failed",
            )
        elif protocol == "enip":
            with socket.create_connection(
                (host, self.args.enip_port), timeout=self.args.timeout
            ) as sock:
                sock.sendall(struct.pack("<HHII8sI", 0x63, 0, 0, 0, b"MIGRTEST", 0))
                header = _recv_exact(sock, 24)
                command, length, session, status, context, options = struct.unpack(
                    "<HHII8sI", header
                )
                body = _recv_exact(sock, length)
                require(
                    command == 0x63 and status == 0 and len(body) >= 2,
                    "ENIP ListIdentity failed",
                )
        return {"protocol": protocol, "responded": True}


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ai-host", required=True)
    parser.add_argument("--original-host", required=True)
    parser.add_argument(
        "--events",
        type=Path,
        required=True,
        help="New NDJSON evidence file (must not already exist)",
    )
    parser.add_argument("--summary", type=Path, required=True)
    parser.add_argument("--duration", type=float, default=3600)
    parser.add_argument("--timeout", type=float, default=5)
    parser.add_argument("--poll-interval", type=float, default=0.5)
    parser.add_argument("--write-interval", type=float, default=10)
    parser.add_argument("--skip-protocol-smoke", action="store_true")
    parser.add_argument(
        "--include-upstream-negatives",
        action="store_true",
        help="Record the known stock TFTP missing-file limitation separately from positive smoke gates",
    )
    for protocol, port in (
        ("modbus", 5020),
        ("s7", 10201),
        ("hmi", 9999),
        ("http", 8800),
        ("ftp", 2121),
        ("tftp", 6969),
        ("bacnet", 47808),
        ("ipmi", 6230),
        ("snmp", 16100),
        ("enip", 44818),
    ):
        parser.add_argument("--" + protocol + "-port", type=int, default=port)
    args = parser.parse_args(argv)
    if (
        args.duration <= 0
        or min(args.timeout, args.poll_interval, args.write_interval) <= 0
    ):
        parser.error("Duration, timeout and intervals must be positive")
    if args.summary.exists() or args.events.exists():
        parser.error(
            "Evidence paths must be new; existing results are never overwritten"
        )
    return args


def main(argv=None):
    args = parse_args(argv)
    evidence = Evidence(args.events)
    runtime = Runtime(args, evidence)
    started = time.monotonic()
    start_time = utc_now()
    interrupted = False
    stop = threading.Event()
    if not args.skip_protocol_smoke:
        for variant in ("ai", "original"):
            for protocol in (
                "modbus",
                "s7comm",
                "http",
                "ftp",
                "tftp",
                "bacnet",
                "ipmi",
                "snmp",
                "enip",
            ):
                evidence.call(
                    "smoke_" + protocol,
                    variant,
                    lambda v=variant, p=protocol: runtime.protocol_smoke(v, p),
                )
    if args.include_upstream_negatives:
        for variant in ("ai", "original"):
            runtime.upstream_tftp_negative(variant)
    evidence.call("invalid_requests", "ai", runtime.invalid_cases)
    evidence.call("local_physics_progress", "ai", runtime.local_physics)
    soak_start = time.monotonic()
    deadline = soak_start + args.duration

    def loop(operation, variant, fn, interval):
        while not stop.is_set() and time.monotonic() < deadline:
            evidence.call(operation, variant, fn)
            stop.wait(min(interval, max(0, deadline - time.monotonic())))

    sequence = itertools.count()
    jobs = [
        ("modbus_read", "ai", lambda: runtime.registers("ai"), args.poll_interval),
        (
            "modbus_read",
            "original",
            lambda: runtime.registers("original"),
            args.poll_interval,
        ),
        ("s7_read", "ai", runtime.plant, args.poll_interval),
        (
            "s7_negotiate",
            "original",
            lambda: runtime.s7("original"),
            args.poll_interval,
        ),
        ("hmi_read", "ai", runtime.hmi, 3),
        (
            "cross_protocol_write_cycle",
            "ai",
            lambda: runtime.write_cycle(next(sequence)),
            args.write_interval,
        ),
    ]
    with concurrent.futures.ThreadPoolExecutor(max_workers=len(jobs)) as executor:
        futures = [executor.submit(loop, *job) for job in jobs]
        try:
            for future in futures:
                future.result()
        except KeyboardInterrupt:
            interrupted = True
            stop.set()
    elapsed = time.monotonic() - soak_start
    result = {
        "run_id": evidence.run_id,
        "framework_version": "1.0.0",
        "upstream_commit": "c9245e6cb0fe7166298068dc983f273ad282f0de",
        "traffic_class": "migration_validation",
        "started_at": start_time,
        "finished_at": utc_now(),
        "requested_soak_seconds": args.duration,
        "actual_soak_seconds": round(elapsed, 3),
        "total_seconds": round(time.monotonic() - started, 3),
        "interrupted": interrupted,
        "passed": not evidence.failures
        and not interrupted
        and elapsed >= args.duration,
        "targets": {"ai": args.ai_host, "original": args.original_host},
        "counts": dict(evidence.counts),
        "accepted_writes": evidence.accepted_writes,
        "latencies": {
            key: percentiles(values) for key, values in evidence.latencies.items()
        },
        "failures": evidence.failures,
        "events_file": str(args.events),
        "limitations": [
            "Resource use is collected separately by the caller.",
            "Soak correctness does not establish AI physical realism.",
            "Stock upstream TFTP missing-file requests time out; successful fixture transfer is the required TFTP smoke gate. Initial failure evidence is retained separately.",
            "Pump writes are exact; sensor checks tolerate elapsed physics, bounded AI changes and Modbus rounding.",
        ],
    }
    args.summary.parent.mkdir(parents=True, exist_ok=True)
    with args.summary.open("x", encoding="utf-8") as stream:
        json.dump(result, stream, indent=2, allow_nan=False)
    evidence.stream.close()
    print(
        json.dumps(
            {
                key: result[key]
                for key in (
                    "run_id",
                    "passed",
                    "actual_soak_seconds",
                    "counts",
                    "accepted_writes",
                )
            }
        )
    )
    return 0 if result["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
