"""Run controlled paired benchmarks against Original Conpot and AiConpot.

The runner uses only the Python standard library. It measures identical Modbus
FC4 and S7comm connection/PDU-negotiation workloads for both variants, validates
every response, records reproducibility metadata, and appends one NDJSON summary
per variant/workload/round for the bundled Logstash benchmark input.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import platform
import socket
import statistics
import struct
import subprocess
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Iterable

DEFAULT_OUTPUT = Path("data/benchmark/benchmark_results.json")
DEFAULT_SAMPLE_OUTPUT = Path("data/benchmark/benchmark_samples.json")
RUNNER_VERSION = "3.0.1"
FRAMEWORK_VERSION = "1.0.0"
ORIGINAL_UPSTREAM_REF = "c9245e6cb0fe7166298068dc983f273ad282f0de"
MODBUS_UNIT = 2
MODBUS_START_ADDRESS = 30001
MODBUS_REGISTER_COUNT = 3
S7_PDU_SIZE = 480
S7_DB1_READ_SIZE = 13


@dataclass(frozen=True)
class Target:
    variant: str
    host: str
    port: int
    container: str


@dataclass(frozen=True)
class VariantTarget:
    variant: str
    host: str
    modbus_port: int
    s7_port: int
    container: str

    def for_protocol(self, protocol: str) -> Target:
        port = self.modbus_port if protocol == "modbus" else self.s7_port
        return Target(self.variant, self.host, port, self.container)


@dataclass(frozen=True)
class RequestResult:
    status: str
    latency_ms: float
    observed_at: str | None = None
    error_type: str | None = None
    error_message: str | None = None


@dataclass(frozen=True)
class Workload:
    protocol: str
    operation: str
    name: str
    request: Callable[[Target, float, int], RequestResult]


def _utc_now() -> str:
    return (
        datetime.now(timezone.utc)
        .isoformat(timespec="milliseconds")
        .replace("+00:00", "Z")
    )


def _recv_exact(sock: socket.socket, size: int) -> bytes:
    chunks: list[bytes] = []
    remaining = size
    while remaining:
        chunk = sock.recv(remaining)
        if not chunk:
            raise ConnectionError("connection closed before the full response arrived")
        chunks.append(chunk)
        remaining -= len(chunk)
    return b"".join(chunks)


# ---- Modbus FC4 workload -------------------------------------------------


def _build_request(transaction_id: int) -> bytes:
    pdu = struct.pack(">BHH", 4, MODBUS_START_ADDRESS, MODBUS_REGISTER_COUNT)
    return (
        struct.pack(">HHHB", transaction_id & 0xFFFF, 0, len(pdu) + 1, MODBUS_UNIT)
        + pdu
    )


def _validate_response(header: bytes, pdu: bytes, expected_transaction_id: int) -> str:
    if len(header) != 7:
        return "error"
    transaction_id, protocol_id, length, unit_id = struct.unpack(">HHHB", header)
    if (
        transaction_id != (expected_transaction_id & 0xFFFF)
        or protocol_id != 0
        or unit_id != MODBUS_UNIT
        or length != len(pdu) + 1
    ):
        return "error"
    if not pdu:
        return "error"
    if pdu[0] & 0x80:
        return "protocol_error"
    expected_bytes = MODBUS_REGISTER_COUNT * 2
    if pdu[0] != 4 or len(pdu) != expected_bytes + 2 or pdu[1] != expected_bytes:
        return "error"
    return "success"


def _modbus_exchange(
    target: Target, timeout: float, transaction_id: int
) -> tuple[str, bytes]:
    with socket.create_connection((target.host, target.port), timeout=timeout) as sock:
        sock.settimeout(timeout)
        sock.sendall(_build_request(transaction_id))
        header = _recv_exact(sock, 7)
        response_length = struct.unpack(">H", header[4:6])[0]
        if response_length < 2 or response_length > 254:
            raise ValueError("invalid Modbus response length")
        pdu = _recv_exact(sock, response_length - 1)
    return _validate_response(header, pdu, transaction_id), pdu


def _one_request(target: Target, timeout: float, transaction_id: int) -> RequestResult:
    """Compatibility name for the Modbus request used by existing callers."""
    started = time.perf_counter()
    error_type = error_message = None
    try:
        status, _ = _modbus_exchange(target, timeout, transaction_id)
        if status != "success":
            error_type = "ResponseValidationError"
            error_message = f"Modbus response validation returned {status}"
    except (socket.timeout, TimeoutError) as error:
        status = "timeout"
        error_type, error_message = type(error).__name__, str(error)
    except (ConnectionError, OSError, ValueError, struct.error) as error:
        status = "error"
        error_type, error_message = type(error).__name__, str(error)
    return RequestResult(
        status,
        (time.perf_counter() - started) * 1000.0,
        _utc_now(),
        error_type,
        error_message,
    )


def _read_modbus_values(target: Target, timeout: float) -> tuple[int, int, int]:
    status, pdu = _modbus_exchange(target, timeout, 0x6A01)
    if status != "success":
        raise ValueError(f"Modbus validation read returned {status}")
    return struct.unpack(">HHH", pdu[2:8])


# ---- S7comm connection/PDU-negotiation workload -------------------------


def _pack_tpkt(payload: bytes) -> bytes:
    return struct.pack("!BBH", 3, 0, len(payload) + 4) + payload


def _recv_tpkt(sock: socket.socket) -> bytes:
    header = _recv_exact(sock, 4)
    version, reserved, length = struct.unpack("!BBH", header)
    if version != 3 or reserved != 0 or length < 7 or length > 8192:
        raise ValueError("invalid TPKT header")
    return _recv_exact(sock, length - 4)


def _pack_cotp_connection_request() -> bytes:
    return struct.pack(
        "!BBHHBBBHBBHBBB",
        17,
        0xE0,
        0,
        10,
        0,
        0xC1,
        2,
        0x0200,
        0xC2,
        2,
        0x0201,
        0xC0,
        1,
        0x0A,
    )


def _pack_s7_job(request_id: int, parameters: bytes, data: bytes = b"") -> bytes:
    s7 = (
        struct.pack(
            "!BBHHHH",
            0x32,
            0x01,
            0,
            request_id & 0xFFFF,
            len(parameters),
            len(data),
        )
        + parameters
        + data
    )
    return _pack_tpkt(b"\x02\xf0\x80" + s7)


def _parse_s7_response(payload: bytes, expected_request_id: int) -> tuple[bytes, bytes]:
    if len(payload) < 15 or payload[1] != 0xF0:
        raise ValueError("invalid COTP data response")
    cotp_header_length = payload[0] + 1
    s7 = payload[cotp_header_length:]
    if len(s7) < 12:
        raise ValueError("truncated S7 response")
    (
        magic,
        pdu_type,
        _reserved,
        request_id,
        parameter_length,
        data_length,
        result_info,
    ) = struct.unpack("!BBHHHHH", s7[:12])
    if (
        magic != 0x32
        or pdu_type != 0x03
        or request_id != (expected_request_id & 0xFFFF)
        or result_info != 0
        or len(s7) != 12 + parameter_length + data_length
    ):
        raise ValueError("invalid S7 Ack_Data response")
    parameters = s7[12 : 12 + parameter_length]
    data = s7[12 + parameter_length :]
    return parameters, data


def _s7_connect_and_negotiate(
    target: Target, timeout: float, request_id: int
) -> socket.socket:
    sock = socket.create_connection((target.host, target.port), timeout=timeout)
    try:
        sock.settimeout(timeout)
        sock.sendall(_pack_tpkt(_pack_cotp_connection_request()))
        connection_confirm = _recv_tpkt(sock)
        if (
            len(connection_confirm) < 7
            or connection_confirm[1] != 0xD0
            or connection_confirm[0] + 1 != len(connection_confirm)
        ):
            raise ValueError("invalid COTP connection confirm")

        negotiate = struct.pack("!BBHHH", 0xF0, 0, 1, 1, S7_PDU_SIZE)
        sock.sendall(_pack_s7_job(request_id, negotiate))
        parameters, data = _parse_s7_response(_recv_tpkt(sock), request_id)
        if data or len(parameters) != 8 or parameters[0] != 0xF0:
            raise ValueError("invalid S7 PDU negotiation response")
        _function, _reserved, _jobs_calling, _jobs_called, pdu_size = struct.unpack(
            "!BBHHH", parameters
        )
        if pdu_size < 240:
            raise ValueError("negotiated S7 PDU is unexpectedly small")
        return sock
    except Exception:
        sock.close()
        raise


def _one_s7_request(
    target: Target, timeout: float, transaction_id: int
) -> RequestResult:
    started = time.perf_counter()
    error_type = error_message = None
    try:
        sock = _s7_connect_and_negotiate(target, timeout, transaction_id)
        sock.close()
        status = "success"
    except (socket.timeout, TimeoutError) as error:
        status = "timeout"
        error_type, error_message = type(error).__name__, str(error)
    except (ConnectionError, OSError, ValueError, struct.error) as error:
        status = "error"
        error_type, error_message = type(error).__name__, str(error)
    return RequestResult(
        status,
        (time.perf_counter() - started) * 1000.0,
        _utc_now(),
        error_type,
        error_message,
    )


def _read_s7_db1_values(
    target: Target, timeout: float
) -> tuple[float, float, float, int]:
    request_id = 0x6A10
    sock = _s7_connect_and_negotiate(target, timeout, request_id)
    try:
        address_spec = (
            bytes([0x12, 0x0A, 0x10, 0x02])
            + struct.pack("!H", S7_DB1_READ_SIZE)
            + struct.pack("!H", 1)
            + bytes([0x84, 0, 0, 0])
        )
        parameters = bytes([0x04, 0x01]) + address_spec
        read_request_id = request_id + 1
        sock.sendall(_pack_s7_job(read_request_id, parameters))
        response_parameters, response_data = _parse_s7_response(
            _recv_tpkt(sock), read_request_id
        )
        if response_parameters != b"\x04\x01" or len(response_data) < 17:
            raise ValueError("invalid S7 DB1 Read Var response")
        return_code, transport, bit_length = struct.unpack("!BBH", response_data[:4])
        if (
            return_code != 0xFF
            or transport != 0x04
            or bit_length != S7_DB1_READ_SIZE * 8
        ):
            raise ValueError("S7 DB1 Read Var was rejected")
        image = response_data[4 : 4 + S7_DB1_READ_SIZE]
        temperature, pressure, water_level = struct.unpack(">fff", image[:12])
        return temperature, pressure, water_level, image[12]
    finally:
        sock.close()


WORKLOADS = {
    "modbus": Workload(
        "modbus",
        "read_input_registers_30001_30003",
        "tcp_connect_read_close",
        _one_request,
    ),
    "s7comm": Workload(
        "s7comm",
        "connect_negotiate_pdu",
        "iso_tcp_connect_negotiate_close",
        _one_s7_request,
    ),
}


def _percentile(values: Iterable[float], percentile: float) -> float | None:
    ordered = sorted(values)
    if not ordered:
        return None
    if len(ordered) == 1:
        return ordered[0]
    position = (len(ordered) - 1) * percentile
    lower = int(position)
    upper = min(lower + 1, len(ordered) - 1)
    fraction = position - lower
    return ordered[lower] + (ordered[upper] - ordered[lower]) * fraction


def _latency_statistics(values: Iterable[float]) -> dict[str, float | None]:
    samples = list(values)
    if not samples:
        return {
            "mean": None,
            "stddev": None,
            "mad": None,
            "ci95_low": None,
            "ci95_high": None,
        }
    mean = statistics.fmean(samples)
    stddev = statistics.stdev(samples) if len(samples) > 1 else 0.0
    median = statistics.median(samples)
    mad = statistics.median(abs(value - median) for value in samples)
    margin = 1.96 * stddev / math.sqrt(len(samples))
    return {
        "mean": mean,
        "stddev": stddev,
        "mad": mad,
        "ci95_low": mean - margin,
        "ci95_high": mean + margin,
    }


def _cohens_d(
    current_mean: float | None,
    current_stddev: float | None,
    current_count: int | None,
    baseline_mean: float | None,
    baseline_stddev: float | None,
    baseline_count: int | None,
) -> float | None:
    """Return the independent-sample standardized mean difference.

    Requests in an Original/Ai pair run sequentially, so this deliberately
    uses the pooled independent-sample form rather than claiming a paired
    effect size. ``None`` means the sample set is too small or has no spread.
    """
    if (
        current_mean is None
        or current_stddev is None
        or current_count is None
        or baseline_mean is None
        or baseline_stddev is None
        or baseline_count is None
        or current_count < 2
        or baseline_count < 2
    ):
        return None
    denominator_count = current_count + baseline_count - 2
    if denominator_count <= 0:
        return None
    pooled_variance = (
        ((current_count - 1) * current_stddev**2)
        + ((baseline_count - 1) * baseline_stddev**2)
    ) / denominator_count
    if pooled_variance <= 0:
        return None
    return (current_mean - baseline_mean) / math.sqrt(pooled_variance)


def _request_error_details(result: RequestResult) -> dict:
    return {
        key: value
        for key, value in (
            ("error_type", result.error_type),
            ("error_message", result.error_message),
        )
        if value is not None
    }


def _sample_event(
    *,
    result: RequestResult,
    target: Target,
    experiment_id: str,
    experiment_name: str,
    workload: Workload,
    round_number: int,
    execution_order: int,
    concurrency: int,
    transaction_id: int,
    provenance: dict,
) -> dict:
    """Build one append-only measured-request document for Elastic."""
    outcome = "success" if result.status == "success" else "failure"
    return {
        "timestamp": result.observed_at or _utc_now(),
        "event_type": "benchmark_sample",
        "ecs": {"version": "8.17.0"},
        "event": {
            "id": str(uuid.uuid4()),
            "kind": "metric",
            "category": ["configuration"],
            "type": ["info"],
            "action": "request_sample",
            "outcome": outcome,
            "dataset": "conpot.benchmark_samples",
            "module": "benchmark_runner",
        },
        "experiment": {"id": experiment_id, "name": experiment_name},
        "deployment": {"variant": target.variant},
        "service": {"name": target.container},
        "benchmark_sample": {
            "round": round_number,
            "execution_order": execution_order,
            "protocol": workload.protocol,
            "operation": workload.operation,
            "workload": workload.name,
            "concurrency": concurrency,
            "transaction_id": transaction_id,
            "status": result.status,
            "latency_ms": round(result.latency_ms, 6),
            **_request_error_details(result),
            "synthetic": False,
        },
        "provenance": provenance,
    }


def _memory_to_mib(value: str) -> float:
    token = value.strip().split()[0]
    units = {
        "B": 1 / (1024 * 1024),
        "kB": 1000 / (1024 * 1024),
        "KB": 1000 / (1024 * 1024),
        "KiB": 1 / 1024,
        "MB": 1_000_000 / (1024 * 1024),
        "MiB": 1.0,
        "GB": 1_000_000_000 / (1024 * 1024),
        "GiB": 1024.0,
    }
    for suffix in sorted(units, key=len, reverse=True):
        if token.endswith(suffix):
            return float(token[: -len(suffix)]) * units[suffix]
    raise ValueError(f"unsupported Docker memory value: {value}")


class DockerStatsSampler:
    """Collect lightweight CPU and memory samples from ``docker stats``."""

    def __init__(self, container: str, enabled: bool = True):
        self.container = container
        self.enabled = enabled
        self.cpu_samples: list[float] = []
        self.memory_samples: list[float] = []
        self._process: subprocess.Popen[str] | None = None
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        if not self.enabled:
            return
        try:
            self._process = subprocess.Popen(
                ["docker", "stats", "--format", "{{json .}}", self.container],
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                text=True,
                encoding="utf-8",
            )
        except OSError:
            self._process = None
            return
        self._thread = threading.Thread(target=self._read, daemon=True)
        self._thread.start()

    def _read(self) -> None:
        assert self._process is not None and self._process.stdout is not None
        for line in self._process.stdout:
            try:
                sample = json.loads(line)
                self.cpu_samples.append(float(sample["CPUPerc"].rstrip("%")))
                self.memory_samples.append(
                    _memory_to_mib(sample["MemUsage"].split("/")[0])
                )
            except (KeyError, TypeError, ValueError, json.JSONDecodeError):
                continue

    def stop(self) -> tuple[float | None, float | None, int]:
        if self._process is not None:
            self._process.terminate()
            try:
                self._process.wait(timeout=3)
            except subprocess.TimeoutExpired:
                self._process.kill()
            if self._thread is not None:
                self._thread.join(timeout=1)
        cpu = statistics.fmean(self.cpu_samples) if self.cpu_samples else None
        memory = statistics.fmean(self.memory_samples) if self.memory_samples else None
        return cpu, memory, len(self.cpu_samples)


def _rounded(value: float | None, digits: int = 3) -> float | None:
    return None if value is None else round(value, digits)


def _command_output(command: list[str]) -> str | None:
    try:
        result = subprocess.run(
            command,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=5,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    value = result.stdout.strip()
    return value if result.returncode == 0 and value else None


def _common_provenance() -> dict:
    git_commit = _command_output(["git", "rev-parse", "HEAD"])
    git_status = _command_output(["git", "status", "--porcelain"])
    return {
        "runner_version": RUNNER_VERSION,
        "git_commit": git_commit or "unknown",
        "git_dirty": bool(git_status) if git_commit else None,
        "host_os": platform.system(),
        "host_release": platform.release(),
        "host_architecture": platform.machine(),
        "python_version": platform.python_version(),
    }


def _target_provenance(
    target: VariantTarget,
    common: dict,
    *,
    ai_mode: str,
    ai_model: str,
    original_ref: str,
) -> dict:
    provenance = dict(common)
    provenance["container_name"] = target.container
    framework_ref = (
        original_ref if target.variant == "original" else ORIGINAL_UPSTREAM_REF
    )
    provenance.update(
        {
            "framework_version": (
                FRAMEWORK_VERSION
                if framework_ref == ORIGINAL_UPSTREAM_REF
                else "unknown"
            ),
            "framework_revision": framework_ref,
            "upstream_ref": framework_ref,
            "source_revision": (
                framework_ref
                if target.variant == "original"
                else common.get("git_commit", "unknown")
            ),
            "framework_evidence": "configured_build_ref",
        }
    )
    inspect_text = _command_output(["docker", "inspect", target.container])
    if inspect_text:
        try:
            inspected = json.loads(inspect_text)[0]
            image_id = inspected.get("Image")
            labels = inspected.get("Config", {}).get("Labels") or {}
            if labels.get("org.conpot.upstream-revision"):
                provenance["framework_revision"] = labels[
                    "org.conpot.upstream-revision"
                ]
                provenance["upstream_ref"] = labels["org.conpot.upstream-revision"]
                provenance["framework_version"] = labels.get(
                    "org.conpot.framework-version", "unknown"
                )
                provenance["framework_evidence"] = "image_labels"
            if labels.get("org.opencontainers.image.revision"):
                provenance["source_revision"] = labels[
                    "org.opencontainers.image.revision"
                ]
            provenance.update(
                {
                    "container_id": str(inspected.get("Id", ""))[:12],
                    "image_reference": inspected.get("Config", {}).get("Image"),
                    "image_id": image_id,
                }
            )
            image_text = (
                _command_output(["docker", "image", "inspect", image_id])
                if image_id
                else None
            )
            if image_text:
                image_info = json.loads(image_text)[0]
                repo_digests = image_info.get("RepoDigests") or []
                if repo_digests:
                    provenance["image_digest"] = repo_digests[0]
        except (IndexError, KeyError, TypeError, json.JSONDecodeError):
            pass
    if target.variant == "original":
        provenance["ai_mode"] = "not_applicable"
        provenance["ai_model"] = "not_applicable"
    else:
        provenance["ai_mode"] = ai_mode
        provenance["ai_model"] = ai_model
    return {key: value for key, value in provenance.items() if value is not None}


def _validate_ai_plant(target: VariantTarget, timeout: float) -> dict:
    """Read both protocol views and check shared-state/physics invariants."""
    try:
        modbus = _read_modbus_values(target.for_protocol("modbus"), timeout)
        s7 = _read_s7_db1_values(target.for_protocol("s7comm"), timeout)
        s7_sensors = s7[:3]
        consistency = all(
            abs(modbus_value - round(s7_value)) <= 1
            for modbus_value, s7_value in zip(modbus, s7_sensors)
        )
        temperature, pressure, water_level = s7_sensors
        physics = (
            20.0 <= temperature <= 95.0
            and 0.0 <= pressure <= 10.0
            and 0.0 <= water_level <= 100.0
            and abs(pressure - temperature * 0.04) <= 0.35
        )
        detail = (
            f"Modbus={modbus}; S7=({temperature:.3f}, {pressure:.3f}, "
            f"{water_level:.3f}); pump_byte={s7[3]}"
        )
        return {
            "consistency_passed": consistency,
            "physics_coherence_passed": physics,
            "detail": detail,
        }
    except (ConnectionError, OSError, ValueError, struct.error) as exc:
        return {
            "consistency_passed": False,
            "physics_coherence_passed": False,
            "detail": f"Validation failed: {type(exc).__name__}",
        }


def run_target(
    target: Target,
    *,
    experiment_id: str,
    experiment_name: str,
    round_number: int,
    execution_order: int,
    requests: int,
    concurrency: int,
    warmup: int,
    timeout: float,
    sample_resources: bool,
    workload: Workload | None = None,
    success_threshold: float = 100.0,
    provenance: dict | None = None,
    validation: dict | None = None,
    sample_sink: Callable[[dict], None] | None = None,
) -> dict:
    workload = workload or WORKLOADS["modbus"]
    warmup_results = [
        workload.request(target, timeout, transaction_id)
        for transaction_id in range(1, warmup + 1)
    ]
    warmup_counts = {
        status: sum(result.status == status for result in warmup_results)
        for status in ("success", "timeout", "protocol_error", "error")
    }
    warmup_request_results = [
        {
            "transaction_id": transaction_id,
            "status": result.status,
            "latency_ms": round(result.latency_ms, 6),
            "timestamp": result.observed_at,
            **_request_error_details(result),
        }
        for transaction_id, result in enumerate(warmup_results, start=1)
    ]
    warmup_failures = [
        result for result in warmup_request_results if result["status"] != "success"
    ]

    sampler = DockerStatsSampler(target.container, sample_resources)
    sampler.start()
    started = time.perf_counter()
    with ThreadPoolExecutor(max_workers=concurrency) as pool:
        results = list(
            pool.map(
                lambda transaction_id: workload.request(
                    target, timeout, transaction_id
                ),
                range(warmup + 1, warmup + requests + 1),
            )
        )
    duration = time.perf_counter() - started
    cpu_percent, memory_mb, sample_count = sampler.stop()

    success_latencies = [
        result.latency_ms for result in results if result.status == "success"
    ]
    latency_statistics = _latency_statistics(success_latencies)
    counts = {
        status: sum(result.status == status for result in results)
        for status in ("success", "timeout", "protocol_error", "error")
    }
    failures = requests - counts["success"]
    success_rate = (counts["success"] / requests) * 100.0
    traffic_valid = success_rate >= success_threshold
    consistency_passed = traffic_valid
    physics_status = "not_applicable"
    physics_passed = None
    validation_detail = "Protocol response validation only"
    if validation is not None and target.variant == "ai":
        consistency_passed = traffic_valid and validation["consistency_passed"]
        physics_passed = validation["physics_coherence_passed"]
        physics_status = "pass" if physics_passed else "fail"
        validation_detail = validation["detail"]
    validation_status = (
        "pass"
        if consistency_passed and physics_status != "fail" and not warmup_failures
        else "fail"
    )

    benchmark = {
        "round": round_number,
        "execution_order": execution_order,
        "protocol": workload.protocol,
        "operation": workload.operation,
        "workload": workload.name,
        "concurrency": concurrency,
        "request_count": requests,
        "successful_request_count": counts["success"],
        "warmup_count": warmup,
        "warmup_successful_request_count": warmup_counts["success"],
        "warmup_failure_count": len(warmup_failures),
        "warmup_status_counts": warmup_counts,
        "warmup_failures": warmup_failures,
        "warmup_request_results": warmup_request_results,
        "warmup_validation_status": "fail" if warmup_failures else "pass",
        "timeout_seconds": timeout,
        "success_threshold": success_threshold,
        "duration_seconds": round(duration, 6),
        "latency_p50_ms": _rounded(_percentile(success_latencies, 0.50)),
        "latency_p95_ms": _rounded(_percentile(success_latencies, 0.95)),
        "latency_p99_ms": _rounded(_percentile(success_latencies, 0.99)),
        "latency_max_ms": _rounded(max(success_latencies, default=None)),
        "latency_sample_count": len(success_latencies),
        "latency_mean_ms": _rounded(latency_statistics["mean"]),
        "latency_stddev_ms": _rounded(latency_statistics["stddev"]),
        "latency_mad_ms": _rounded(latency_statistics["mad"]),
        "latency_ci95_low_ms": _rounded(latency_statistics["ci95_low"]),
        "latency_ci95_high_ms": _rounded(latency_statistics["ci95_high"]),
        "throughput_rps": round(requests / duration, 3) if duration else 0.0,
        "successful_throughput_rps": (
            round(counts["success"] / duration, 3) if duration else 0.0
        ),
        "success_rate": round(success_rate, 4),
        "failure_rate": round(100.0 - success_rate, 4),
        "error_count": failures,
        "timeout_count": counts["timeout"],
        "protocol_error_count": counts["protocol_error"],
        "resource_sample_count": sample_count,
        "consistency_passed": consistency_passed,
        "validation_status": validation_status,
        "physics_status": physics_status,
        "synthetic": False,
        "notes": (
            f"Round {round_number}; order {execution_order}; {warmup} warm-up "
            f"requests excluded from measured metrics, {len(warmup_failures)} failed; "
            f"Docker resource samples={sample_count}; "
            f"{validation_detail}"
        ),
    }
    if physics_passed is not None:
        benchmark["physics_coherence_passed"] = physics_passed
    if cpu_percent is not None:
        benchmark["cpu_percent"] = round(cpu_percent, 3)
    if memory_mb is not None:
        benchmark["memory_mb"] = round(memory_mb, 3)

    result_provenance = provenance or {"runner_version": RUNNER_VERSION}
    if sample_sink is not None:
        for transaction_id, result in zip(
            range(warmup + 1, warmup + requests + 1), results
        ):
            sample_sink(
                _sample_event(
                    result=result,
                    target=target,
                    experiment_id=experiment_id,
                    experiment_name=experiment_name,
                    workload=workload,
                    round_number=round_number,
                    execution_order=execution_order,
                    concurrency=concurrency,
                    transaction_id=transaction_id,
                    provenance=result_provenance,
                )
            )

    return {
        "timestamp": _utc_now(),
        "event_type": "benchmark_result",
        "ecs": {"version": "8.17.0"},
        "event": {
            "id": str(uuid.uuid4()),
            "kind": "metric",
            "category": ["configuration"],
            "type": ["info"],
            "action": "benchmark_summary",
            "outcome": "success" if validation_status == "pass" else "failure",
            "dataset": "conpot.benchmark",
            "module": "benchmark_runner",
        },
        "experiment": {"id": experiment_id, "name": experiment_name},
        "deployment": {"variant": target.variant},
        "service": {"name": target.container},
        "benchmark": benchmark,
        "provenance": result_provenance,
    }


def _relative_change(current: float | None, baseline: float | None) -> float | None:
    if current is None or baseline in (None, 0):
        return None
    return round(((current - baseline) / baseline) * 100.0, 4)


def _attach_comparison(rows: list[dict]) -> None:
    by_variant = {row["deployment"]["variant"]: row for row in rows}
    if set(by_variant) != {"original", "ai"}:
        return
    original = by_variant["original"]["benchmark"]
    ai = by_variant["ai"]["benchmark"]
    comparison = {
        "baseline_variant": "original",
        "pair_complete": True,
        "latency_p50_overhead_percent": _relative_change(
            ai.get("latency_p50_ms"), original.get("latency_p50_ms")
        ),
        "latency_p95_overhead_percent": _relative_change(
            ai.get("latency_p95_ms"), original.get("latency_p95_ms")
        ),
        "latency_p99_overhead_percent": _relative_change(
            ai.get("latency_p99_ms"), original.get("latency_p99_ms")
        ),
        "latency_mean_overhead_percent": _relative_change(
            ai.get("latency_mean_ms"), original.get("latency_mean_ms")
        ),
        "latency_cohens_d": _rounded(
            _cohens_d(
                ai.get("latency_mean_ms"),
                ai.get("latency_stddev_ms"),
                ai.get("latency_sample_count"),
                original.get("latency_mean_ms"),
                original.get("latency_stddev_ms"),
                original.get("latency_sample_count"),
            ),
            4,
        ),
        "throughput_change_percent": _relative_change(
            ai.get("throughput_rps"), original.get("throughput_rps")
        ),
        "cpu_overhead_percent": _relative_change(
            ai.get("cpu_percent"), original.get("cpu_percent")
        ),
        "memory_overhead_percent": _relative_change(
            ai.get("memory_mb"), original.get("memory_mb")
        ),
    }
    by_variant["ai"]["comparison"] = {
        key: value for key, value in comparison.items() if value is not None
    }


def _write_result(path: Path, result: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8", newline="\n") as handle:
        handle.write(json.dumps(result, separators=(",", ":"), sort_keys=True))
        handle.write("\n")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            "Benchmark identical Modbus FC4 and S7 PDU-negotiation workloads "
            "against Original Conpot and AiConpot."
        )
    )
    parser.add_argument("--requests", type=int, default=1000)
    parser.add_argument("--concurrency", type=int, default=10)
    parser.add_argument("--warmup", type=int, default=25)
    parser.add_argument("--rounds", type=int, default=1)
    parser.add_argument("--timeout", type=float, default=3.0)
    parser.add_argument("--settle-seconds", type=float, default=2.0)
    parser.add_argument(
        "--protocols",
        default="modbus,s7comm",
        help="Comma-separated subset of: modbus,s7comm",
    )
    parser.add_argument("--minimum-success-rate", type=float, default=100.0)
    parser.add_argument("--original-host", default="127.0.0.1")
    parser.add_argument("--original-port", type=int, default=5021)
    parser.add_argument("--original-s7-port", type=int, default=1102)
    parser.add_argument("--ai-host", default="127.0.0.1")
    parser.add_argument("--ai-port", type=int, default=5020)
    parser.add_argument("--ai-s7-port", type=int, default=102)
    parser.add_argument("--experiment-id", default=None)
    parser.add_argument("--name", default="paired ICS protocol benchmark")
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument(
        "--sample-output",
        type=Path,
        default=DEFAULT_SAMPLE_OUTPUT,
        help="NDJSON destination for one measured-request record per request",
    )
    parser.add_argument(
        "--no-request-samples",
        action="store_true",
        help="Do not persist per-request latency evidence (summary rows still write)",
    )
    parser.add_argument("--no-resource-sampling", action="store_true")
    parser.add_argument("--skip-correctness-checks", action="store_true")
    parser.add_argument(
        "--ai-mode",
        choices=("disabled", "hosted", "local", "unavailable", "unknown"),
        default="unknown",
    )
    parser.add_argument("--ai-model", default=os.environ.get("AI_MODEL", "unknown"))
    parser.add_argument("--original-ref", default=ORIGINAL_UPSTREAM_REF)
    parser.add_argument("--original-container", default="conpot-original")
    parser.add_argument("--ai-container", default="aiconpot-honeypot")
    args = parser.parse_args()
    for field in ("requests", "concurrency", "rounds"):
        if getattr(args, field) < 1:
            parser.error(f"--{field.replace('_', '-')} must be at least 1")
    if args.warmup < 0 or args.timeout <= 0 or args.settle_seconds < 0:
        parser.error("warmup/settle must be non-negative and timeout must be positive")
    if not 0.0 <= args.minimum_success_rate <= 100.0:
        parser.error("--minimum-success-rate must be between 0 and 100")
    protocols = [
        item.strip().lower() for item in args.protocols.split(",") if item.strip()
    ]
    if not protocols or any(protocol not in WORKLOADS for protocol in protocols):
        parser.error("--protocols must contain only modbus and/or s7comm")
    args.protocols = list(dict.fromkeys(protocols))
    return args


def main() -> int:
    args = parse_args()
    experiment_id = args.experiment_id or f"conpot-{uuid.uuid4()}"
    targets = {
        "original": VariantTarget(
            "original",
            args.original_host,
            args.original_port,
            args.original_s7_port,
            args.original_container,
        ),
        "ai": VariantTarget(
            "ai", args.ai_host, args.ai_port, args.ai_s7_port, args.ai_container
        ),
    }
    common_provenance = _common_provenance()
    provenance = {
        variant: _target_provenance(
            target,
            common_provenance,
            ai_mode=args.ai_mode,
            ai_model=args.ai_model,
            original_ref=args.original_ref,
        )
        for variant, target in targets.items()
    }
    validation = (
        None
        if args.skip_correctness_checks
        else _validate_ai_plant(targets["ai"], args.timeout)
    )

    rows: list[dict] = []
    sample_rows: list[dict] = []
    print(f"Experiment {experiment_id}")
    for round_number in range(1, args.rounds + 1):
        for workload_index, protocol in enumerate(args.protocols):
            workload = WORKLOADS[protocol]
            original_first = (round_number + workload_index) % 2 == 1
            order = ["original", "ai"] if original_first else ["ai", "original"]
            pair: list[dict] = []
            for execution_order, variant in enumerate(order, start=1):
                result = run_target(
                    targets[variant].for_protocol(protocol),
                    experiment_id=experiment_id,
                    experiment_name=args.name,
                    round_number=round_number,
                    execution_order=execution_order,
                    requests=args.requests,
                    concurrency=args.concurrency,
                    warmup=args.warmup,
                    timeout=args.timeout,
                    sample_resources=not args.no_resource_sampling,
                    workload=workload,
                    success_threshold=args.minimum_success_rate,
                    provenance=provenance[variant],
                    validation=validation,
                    sample_sink=(
                        None if args.no_request_samples else sample_rows.append
                    ),
                )
                pair.append(result)
                metrics = result["benchmark"]
                print(
                    f"  round={round_number} protocol={protocol} variant={variant} "
                    f"success={metrics['success_rate']:.2f}% "
                    f"warmup_failures={metrics['warmup_failure_count']} "
                    f"p95={metrics['latency_p95_ms']}ms "
                    f"throughput={metrics['throughput_rps']}rps "
                    f"validation={metrics['validation_status']}"
                )
                if args.settle_seconds:
                    time.sleep(args.settle_seconds)
            _attach_comparison(pair)
            for result in pair:
                _write_result(args.output, result)
                rows.append(result)

    if not args.no_request_samples:
        for sample in sample_rows:
            _write_result(args.sample_output, sample)
        print(f"Appended {len(sample_rows)} request samples to {args.sample_output}")
    print(f"Appended {len(rows)} rows to {args.output}")
    return (
        0
        if all(
            row["benchmark"]["success_rate"] >= args.minimum_success_rate
            and row["benchmark"]["validation_status"] == "pass"
            for row in rows
        )
        else 1
    )


if __name__ == "__main__":
    raise SystemExit(main())
