#!/usr/bin/env python3
"""Seed deterministic, mock-only telemetry for the three Kibana dashboards.

The script never writes to a production-style index name. It uses versioned
``*-mock-*-v1`` indices, deterministic document IDs, and Elasticsearch's Bulk
API so rerunning it refreshes the demo timestamps without duplicating rows.
"""

import argparse
import copy
import json
import os
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
EVENT_INDEX = "conpot-events-mock-suite-v1"
BENCHMARK_INDEX = "conpot-benchmarks-mock-suite-v1"
BENCHMARK_SAMPLE_INDEX = "conpot-benchmarks-samples-mock-suite-v1"
SESSION_INDEX = "conpot-sessions-mock-suite-v1"
SOURCE_INDEX = "conpot-sources-mock-suite-v1"
EVENT_ALIAS = "aiconpot-mock-events-current"
BENCHMARK_ALIAS = "aiconpot-mock-benchmarks-current"
BENCHMARK_SAMPLE_ALIAS = "aiconpot-mock-benchmark-samples-current"
SESSION_ALIAS = "aiconpot-mock-sessions-current"
SOURCE_ALIAS = "aiconpot-mock-sources-current"

SESSION_MOCK_DEFINITION = {
    "settings": {"number_of_shards": 1, "number_of_replicas": 0},
    "mappings": {
        "properties": {
            "@timestamp": {"type": "date"},
            "session": {"properties": {"id": {"type": "keyword"}}},
            "deployment": {"properties": {"variant": {"type": "keyword"}}},
            "source": {
                "properties": {
                    "ip": {"type": "ip"},
                    "as": {
                        "properties": {
                            "number": {"type": "long"},
                            "organization": {
                                "properties": {"name": {"type": "keyword"}}
                            },
                        }
                    },
                }
            },
            "first_seen": {"type": "date"},
            "last_seen": {"type": "date"},
            "duration_ms": {"type": "double"},
            "event_count": {"type": "long"},
            "protocol_count": {"type": "long"},
            "request_count": {"properties": {"doc_count": {"type": "long"}}},
            "write_count": {"properties": {"doc_count": {"type": "long"}}},
            "error_count": {"properties": {"doc_count": {"type": "long"}}},
            "alarm_event_count": {"properties": {"doc_count": {"type": "long"}}},
        }
    },
    "aliases": {SESSION_ALIAS: {}},
}

SOURCE_MOCK_DEFINITION = {
    "settings": {"number_of_shards": 1, "number_of_replicas": 0},
    "mappings": {
        "properties": {
            "@timestamp": {"type": "date"},
            "source": {"properties": {"ip": {"type": "ip"}}},
            "deployment": {"properties": {"variant": {"type": "keyword"}}},
            "first_seen": {"type": "date"},
            "last_seen": {"type": "date"},
            "event_count": {"type": "long"},
            "session_count": {"type": "long"},
            "protocol_count": {"type": "long"},
            "write_count": {"properties": {"doc_count": {"type": "long"}}},
            "error_count": {"properties": {"doc_count": {"type": "long"}}},
        }
    },
    "aliases": {SOURCE_ALIAS: {}},
}

SOURCES = [
    ("192.0.2.10", "Finland", "FI", 60.1699, 24.9384, 24940, "Hetzner Online GmbH"),
    ("192.0.2.43", "Singapore", "SG", 1.3521, 103.8198, 13335, "Cloudflare, Inc."),
    ("198.51.100.21", "Germany", "DE", 52.5200, 13.4050, 8075, "Microsoft Corporation"),
    (
        "198.51.100.88",
        "United States",
        "US",
        37.7749,
        -122.4194,
        16509,
        "Amazon.com, Inc.",
    ),
    ("203.0.113.17", "Netherlands", "NL", 52.3676, 4.9041, 14061, "DigitalOcean, LLC"),
    (
        "203.0.113.91",
        "Japan",
        "JP",
        35.6762,
        139.6503,
        45102,
        "Alibaba (US) Technology Co., Ltd.",
    ),
]


def iso_timestamp(value):
    return (
        value.astimezone(timezone.utc)
        .isoformat(timespec="milliseconds")
        .replace("+00:00", "Z")
    )


def event_context(sequence, timestamp, variant, protocol, destination_port):
    source_ip, country, country_code, latitude, longitude, as_number, as_name = SOURCES[
        sequence % len(SOURCES)
    ]
    session_id = f"mock-{variant}-session-{sequence // 4:03d}"
    observer_name = "conpot-original" if variant == "original" else "ai-conpot"
    return {
        "@timestamp": iso_timestamp(timestamp),
        "timestamp": iso_timestamp(timestamp),
        "session_id": session_id,
        "session": {"id": session_id},
        "event": {
            "id": f"mock-event-{variant}-{sequence:03d}",
            "start": iso_timestamp(timestamp),
            "created": iso_timestamp(timestamp),
            "kind": "event",
            "category": ["network"],
            "type": ["access"],
            "action": "protocol_interaction",
            "outcome": "success",
            "dataset": "aiconpot.ics" if variant == "ai" else "conpot.original",
            "module": "conpot",
            "ingest_delay_ms": 75.0 + (sequence % 9) * 12.5,
        },
        "ecs": {"version": "8.17.0"},
        "network": {"protocol": protocol, "transport": "tcp"},
        "source": {
            "ip": source_ip,
            "port": 40000 + sequence,
            "geo": {
                "country_name": country,
                "country_iso_code": country_code,
                "location": {"lat": latitude, "lon": longitude},
            },
            "as": {"number": as_number, "organization": {"name": as_name}},
        },
        "destination": {"ip": "172.20.0.10", "port": destination_port},
        "observer": {
            "name": observer_name,
            "type": "honeypot",
            "vendor": "Conpot",
            "product": "AiConpot" if variant == "ai" else "Conpot",
        },
        "deployment": {"variant": variant},
        "service": {"name": observer_name},
        "sensorid": f"{observer_name}-mock",
    }


def plant_snapshot(sequence):
    temperature = 48.0 + (sequence % 35) * 1.1
    residual = 0.45 if sequence % 19 == 0 else 0.0
    pressure = round(temperature * 0.04 + residual, 2)
    water_level = 82.0 - (sequence % 28) * 1.7
    alarm_active = temperature >= 85.0 or water_level <= 10.0
    return {
        "temperature": round(temperature, 1),
        "pressure": pressure,
        "water_level": round(max(8.0, water_level), 1),
        "cooling_pump": bool(sequence % 2),
        "feed_pump": bool((sequence // 2) % 2),
        "alarm_active": alarm_active,
        "alarm_state": "ALARM" if alarm_active else "NORMAL",
        "active_alarms": ["temperature_high"] if alarm_active else [],
        "physics_residual": residual,
    }


def build_original_events(now=None):
    now = now or datetime.now(timezone.utc)
    protocols = [
        ("modbus", 5020),
        ("s7comm", 10201),
        ("http", 8800),
        ("snmp", 16100),
        ("bacnet", 47808),
        ("enip", 44818),
    ]
    lifecycle = [
        ("NEW_CONNECTION", "connection_start"),
        ("PROTOCOL_REQUEST", "protocol_interaction"),
        ("CONNECTION_QUIT", "connection_end"),
        ("CONNECTION_LOST", "connection_lost"),
    ]
    documents = []
    for sequence in range(96):
        protocol, destination_port = protocols[sequence % len(protocols)]
        event_type, event_action = lifecycle[sequence % len(lifecycle)]
        timestamp = now - timedelta(minutes=(95 - sequence) * 2)
        document = event_context(
            sequence, timestamp, "original", protocol, destination_port
        )
        document.update(
            {
                "event_type": event_type,
                "message": f"Synthetic stock Conpot {protocol} {event_action}",
                "conpot": {
                    "request_raw": f"mock-{protocol}-request-{sequence:03d}",
                    "response_raw": f"mock-{protocol}-response-{sequence:03d}",
                },
            }
        )
        document["event"]["action"] = event_action
        documents.append((f"mock-original-{sequence:03d}", document))
    return documents


def build_ai_events(now=None):
    now = now or datetime.now(timezone.utc)
    documents = []

    # Keep the suite at its documented 248 SOC documents while reserving a few
    # documents for the dashboard's Session Recaps table.  The recap events use
    # the same schema as the runtime logger, so the preview exercises the panel
    # without claiming that these synthetic sessions are recorded evidence.
    for sequence in range(56):
        protocol = "modbus" if sequence % 2 == 0 else "s7comm"
        destination_port = 5020 if protocol == "modbus" else 10201
        timestamp = now - timedelta(minutes=(127 - sequence) * 2)
        document = event_context(sequence, timestamp, "ai", protocol, destination_port)
        is_write = sequence % 4 in (0, 1)
        is_invalid = sequence % 13 == 0
        document.update(
            {
                "event_type": "ics_request",
                "message": f"Synthetic AiConpot {protocol} request",
                "plant_state": plant_snapshot(sequence),
                "ics": {
                    "protocol": protocol,
                    "function_code": 5 if is_write else 4,
                    "function_name": (
                        ("WRITE_SINGLE_COIL" if is_write else "READ_INPUT_REGISTERS")
                        if protocol == "modbus"
                        else ("WRITE_VAR" if is_write else "READ_VAR")
                    ),
                    "action": "write" if is_write else "read",
                    "request_type": (
                        "ERROR" if is_invalid else ("WRITE" if is_write else "READ")
                    ),
                    "write_accepted": (not is_invalid) if is_write else None,
                    "address_valid": not is_invalid,
                    "register_address": (
                        (
                            1 + (sequence // 4) % 2
                            if is_write
                            else 30001 + (sequence % 3)
                        )
                        if protocol == "modbus"
                        else None
                    ),
                    "register_count": 1,
                    "s7_db": 1 if protocol == "s7comm" else None,
                    "s7_offset": (sequence % 3) * 4 if protocol == "s7comm" else None,
                },
            }
        )
        document["event"]["action"] = "ics_write" if is_write else "ics_read"
        document["event"]["outcome"] = "failure" if is_invalid else "success"
        documents.append((f"mock-ai-request-{sequence:03d}", document))

    for offset in range(8):
        sequence = 24 + offset * 4
        timestamp = now - timedelta(minutes=(55 - offset) * 2)
        document = event_context(sequence, timestamp, "ai", "modbus", 5020)
        document.update(
            {
                "event_type": "session_summary",
                "message": "Synthetic AiConpot session recap",
                "summary": {
                    "text": (
                        "Synthetic session recap: the source inspected boiler "
                        "inputs and attempted a simulated control change."
                    ),
                    "reason": "session_closed",
                    "duration_sec": 75.0 + offset * 8.0,
                    "action_count": 1 + offset % 3,
                    "read_count": 3 + offset,
                    "write_count": 1 if offset % 2 else 0,
                    "protocols": ["modbus", "s7comm"] if offset % 2 else ["modbus"],
                    "model": "mock-openai-compatible",
                    "status": "success",
                },
                "plant_state": plant_snapshot(sequence),
            }
        )
        document["event"].update(
            {
                "id": f"mock-ai-session-summary-{offset:03d}",
                "kind": "event",
                "category": ["configuration"],
                "type": ["info"],
                "action": "session_summary",
                "outcome": "success",
            }
        )
        documents.append((f"mock-ai-session-summary-{offset:03d}", document))

    targets = ["cooling_pump", "feed_pump", "temperature", "water_level"]
    for offset in range(24):
        sequence = 64 + offset
        target = targets[offset % len(targets)]
        protocol = "modbus" if "pump" in target else "s7comm"
        destination_port = 5020 if protocol == "modbus" else 10201
        timestamp = now - timedelta(minutes=(63 - offset) * 2)
        document = event_context(sequence, timestamp, "ai", protocol, destination_port)
        document.update(
            {
                "event_type": "hacker_action",
                "message": f"Synthetic attacker changed {target}",
                "action": {
                    "target": target,
                    "old_value": "0",
                    "new_value": "1" if "pump" in target else str(70 + offset),
                    "details": "Synthetic dashboard demonstration only",
                },
                "ics": {
                    "protocol": protocol,
                    "function_code": 5,
                    "function_name": "Write",
                    "action": "write",
                    "register_address": (
                        (1 if target == "cooling_pump" else 2)
                        if protocol == "modbus"
                        else None
                    ),
                    "s7_db": 1 if protocol == "s7comm" else None,
                    "s7_offset": (
                        (0 if target == "temperature" else 8)
                        if protocol == "s7comm"
                        else None
                    ),
                },
                "plant_state": plant_snapshot(sequence),
            }
        )
        document["event"].update(
            {"kind": "alert", "category": ["intrusion"], "action": "ics_write"}
        )
        documents.append((f"mock-ai-action-{offset:03d}", document))

    for offset in range(20):
        sequence = 88 + offset
        timestamp = now - timedelta(minutes=(39 - offset) * 2)
        document = {
            "@timestamp": iso_timestamp(timestamp),
            "timestamp": iso_timestamp(timestamp),
            "session_id": None,
            "event_type": "ai_telemetry",
            "event": {
                "id": f"mock-ai-telemetry-{offset:03d}",
                "created": iso_timestamp(timestamp),
                "kind": "metric",
                "category": ["configuration"],
                "type": ["info"],
                "action": "ai_refresh",
                "outcome": "failure" if offset % 7 == 0 else "success",
                "dataset": "aiconpot.telemetry",
                "module": "conpot",
                "ingest_delay_ms": 120.0 + offset * 4.0,
            },
            "ecs": {"version": "8.17.0"},
            "network": {"protocol": "ai_engine", "transport": "internal"},
            "observer": {
                "name": "ai-conpot",
                "type": "honeypot",
                "vendor": "Conpot",
                "product": "AiConpot",
            },
            "deployment": {"variant": "ai"},
            "service": {"name": "ai-conpot"},
            "ai": {
                "invoked": True,
                "status": "error" if offset % 7 == 0 else "success",
                "model": "mock-openai-compatible",
                "latency_ms": 180.0 + offset * 13.5,
                "prompt_tokens": 120 + offset,
                "completion_tokens": 32 + offset,
                "total_tokens": 152 + offset * 2,
                "engineer_comment": "Synthetic AI telemetry for dashboard design",
            },
            "plant_state": plant_snapshot(sequence),
        }
        documents.append((f"mock-ai-telemetry-{offset:03d}", document))

    for offset in range(20):
        sequence = 108 + offset
        timestamp = now - timedelta(minutes=(19 - offset) * 2)
        outcome = "hit" if offset % 3 else "miss"
        document = {
            "@timestamp": iso_timestamp(timestamp),
            "timestamp": iso_timestamp(timestamp),
            "session_id": None,
            "event_type": "cache_telemetry",
            "event": {
                "id": f"mock-cache-telemetry-{offset:03d}",
                "created": iso_timestamp(timestamp),
                "kind": "metric",
                "category": ["configuration"],
                "type": ["info"],
                "action": "cache_lookup",
                "outcome": "success",
                "dataset": "aiconpot.telemetry",
                "module": "conpot",
                "ingest_delay_ms": 90.0 + offset * 3.0,
            },
            "ecs": {"version": "8.17.0"},
            "network": {"protocol": "ai_engine", "transport": "internal"},
            "observer": {
                "name": "ai-conpot",
                "type": "honeypot",
                "vendor": "Conpot",
                "product": "AiConpot",
            },
            "deployment": {"variant": "ai"},
            "service": {"name": "ai-conpot"},
            "cache": {
                "name": "plant-state-ai-refresh",
                "outcome": outcome,
                "age_ms": 800.0 + offset * 250.0,
                "cooldown_ms": 15000.0,
                "refresh_triggered": outcome == "miss",
                "ai_available": True,
                "ai_in_flight": False,
            },
            "plant_state": plant_snapshot(sequence),
        }
        documents.append((f"mock-cache-telemetry-{offset:03d}", document))

    for offset in range(24):
        sequence = 128 + offset
        timestamp = now - timedelta(minutes=(47 - offset) * 2)
        snapshot = plant_snapshot(sequence)
        document = {
            "@timestamp": iso_timestamp(timestamp),
            "timestamp": iso_timestamp(timestamp),
            "event_type": "plant_observation",
            "ecs": {"version": "8.17.0"},
            "event": {
                "id": f"mock-plant-observation-{offset:03d}",
                "created": iso_timestamp(timestamp),
                "kind": "metric",
                "category": ["process"],
                "type": ["info"],
                "action": "plant_observation",
                "outcome": "success",
                "dataset": "aiconpot.telemetry",
                "module": "conpot",
                "ingest_delay_ms": 60.0 + offset * 2.0,
            },
            "network": {"protocol": "physics_engine"},
            "observer": {
                "name": "ai-conpot",
                "type": "honeypot",
                "vendor": "Conpot",
                "product": "AiConpot",
            },
            "deployment": {"variant": "ai"},
            "service": {"name": "ai-conpot"},
            "plant_state": snapshot,
            "plant_observation": {
                "reason": (
                    "alarm_transition" if snapshot["alarm_active"] else "interval"
                ),
                "sequence": offset + 1,
                "interval_seconds": 30.0,
                "last_action": {
                    "event_id": f"mock-ai-action-{offset % 24:03d}",
                    "session_id": f"mock-ai-session-{(64 + offset) // 4:03d}",
                    "protocol": "modbus" if offset % 2 == 0 else "s7comm",
                    "target": "cooling_pump" if offset % 2 == 0 else "temperature",
                    "timestamp": iso_timestamp(timestamp - timedelta(seconds=8)),
                    "age_ms": 8000.0,
                },
            },
        }
        documents.append((f"mock-plant-observation-{offset:03d}", document))
    return documents


def build_benchmark_documents(now=None):
    now = now or datetime.now(timezone.utc)
    documents = []
    sequence = 0
    for protocol_index, protocol in enumerate(("modbus", "s7comm")):
        for concurrency in (1, 5, 10):
            for round_number in (1, 2):
                pair = {}
                original_first = (protocol_index + round_number) % 2 == 1
                order = ("original", "ai") if original_first else ("ai", "original")
                for execution_order, variant in enumerate(order, start=1):
                    load_factor = 1.0 + concurrency * 0.035
                    protocol_factor = 1.12 if protocol == "s7comm" else 1.0
                    variant_factor = 1.18 if variant == "ai" else 1.0
                    jitter = 1.0 + round_number * 0.015
                    p50 = 1.7 * load_factor * protocol_factor * variant_factor * jitter
                    p95 = p50 * 1.85
                    p99 = p50 * 2.65
                    throughput = 460.0 / (
                        load_factor * protocol_factor * variant_factor
                    )
                    failure_count = (
                        (3 if variant == "ai" else 2)
                        if concurrency == 10 and round_number == 2
                        else 0
                    )
                    success_count = 1000 - failure_count
                    timeout_count = 1 if failure_count and protocol == "s7comm" else 0
                    protocol_error_count = (
                        1 if failure_count and protocol == "modbus" else 0
                    )
                    timestamp = now - timedelta(minutes=(23 - sequence) * 8)
                    benchmark = {
                        "round": round_number,
                        "execution_order": execution_order,
                        "protocol": protocol,
                        "operation": (
                            "read_input_registers_30001_30003"
                            if protocol == "modbus"
                            else "connect_negotiate_pdu"
                        ),
                        "workload": (
                            "tcp_connect_read_close"
                            if protocol == "modbus"
                            else "iso_tcp_connect_negotiate_close"
                        ),
                        "concurrency": concurrency,
                        "request_count": 1000,
                        "successful_request_count": success_count,
                        "warmup_count": 25,
                        "timeout_seconds": 3.0,
                        "success_threshold": 100.0,
                        "duration_seconds": round(1000.0 / throughput, 3),
                        "latency_p50_ms": round(p50, 3),
                        "latency_p95_ms": round(p95, 3),
                        "latency_p99_ms": round(p99, 3),
                        "latency_max_ms": round(p99 * 1.22, 3),
                        "latency_sample_count": success_count,
                        "latency_mean_ms": round(p50 * 1.14, 3),
                        "latency_stddev_ms": round(p50 * 0.18, 3),
                        "latency_mad_ms": round(p50 * 0.11, 3),
                        "latency_ci95_low_ms": round(p50 * 1.14 - p50 * 0.011, 3),
                        "latency_ci95_high_ms": round(p50 * 1.14 + p50 * 0.011, 3),
                        "throughput_rps": round(throughput, 2),
                        "successful_throughput_rps": round(
                            throughput * (success_count / 1000.0), 2
                        ),
                        "success_rate": round(success_count / 10.0, 2),
                        "failure_rate": round(failure_count / 10.0, 2),
                        "error_count": failure_count,
                        "timeout_count": timeout_count,
                        "protocol_error_count": protocol_error_count,
                        "cpu_percent": round(
                            (10.5 if variant == "original" else 17.5)
                            + concurrency * 0.6,
                            2,
                        ),
                        "memory_mb": round(
                            (92.0 if variant == "original" else 132.0)
                            + concurrency * 1.4,
                            2,
                        ),
                        "resource_sample_count": 4,
                        "consistency_passed": failure_count == 0,
                        "validation_status": ("pass" if failure_count == 0 else "fail"),
                        "physics_status": (
                            "pass" if variant == "ai" else "not_applicable"
                        ),
                        "synthetic": True,
                        "notes": "Synthetic visualization data; not thesis evidence",
                    }
                    if variant == "ai":
                        benchmark["physics_coherence_passed"] = True
                    document = {
                        "@timestamp": iso_timestamp(timestamp),
                        "timestamp": iso_timestamp(timestamp),
                        "event_type": "benchmark_result",
                        "ecs": {"version": "8.17.0"},
                        "event": {
                            "id": f"mock-benchmark-event-{sequence:03d}",
                            "created": iso_timestamp(timestamp),
                            "kind": "metric",
                            "category": ["configuration"],
                            "type": ["info"],
                            "action": "benchmark_summary",
                            "outcome": "success" if failure_count == 0 else "failure",
                            "dataset": "conpot.benchmark",
                            "module": "benchmark_runner",
                        },
                        "experiment": {
                            "id": "mock-suite-v1",
                            "name": "Synthetic dashboard demonstration",
                        },
                        "deployment": {"variant": variant},
                        "service": {
                            "name": (
                                "conpot-original"
                                if variant == "original"
                                else "aiconpot-honeypot"
                            )
                        },
                        "benchmark": benchmark,
                        "provenance": {
                            "runner_version": "mock-2.0.0",
                            "container_name": (
                                "conpot-original"
                                if variant == "original"
                                else "aiconpot-honeypot"
                            ),
                            "git_commit": "synthetic",
                            "git_dirty": False,
                            "host_os": "SyntheticOS",
                            "host_release": "dashboard-preview",
                            "host_architecture": "x86_64",
                            "python_version": "3.12",
                            "image_reference": (
                                "conpot-original:mock"
                                if variant == "original"
                                else "aiconpot-honeypot:mock"
                            ),
                            "image_id": f"sha256:synthetic-{variant}",
                            "image_digest": f"sha256:synthetic-{variant}",
                            "upstream_ref": (
                                "32fc03bbdbbcbbb685c8d7e086210e0ecdcd7044"
                                if variant == "original"
                                else "synthetic"
                            ),
                            "ai_mode": (
                                "not_applicable"
                                if variant == "original"
                                else "disabled"
                            ),
                            "ai_model": (
                                "not_applicable"
                                if variant == "original"
                                else "synthetic-model"
                            ),
                        },
                    }
                    pair[variant] = document
                    sequence += 1
                original = pair["original"]["benchmark"]
                ai = pair["ai"]["benchmark"]
                pair["ai"]["comparison"] = {
                    "baseline_variant": "original",
                    "pair_complete": True,
                    "latency_p50_overhead_percent": round(
                        (ai["latency_p50_ms"] / original["latency_p50_ms"] - 1) * 100,
                        3,
                    ),
                    "latency_p95_overhead_percent": round(
                        (ai["latency_p95_ms"] / original["latency_p95_ms"] - 1) * 100,
                        3,
                    ),
                    "latency_p99_overhead_percent": round(
                        (ai["latency_p99_ms"] / original["latency_p99_ms"] - 1) * 100,
                        3,
                    ),
                    "latency_mean_overhead_percent": round(
                        (ai["latency_mean_ms"] / original["latency_mean_ms"] - 1) * 100,
                        3,
                    ),
                    "latency_cohens_d": 1.0,
                    "throughput_change_percent": round(
                        (ai["throughput_rps"] / original["throughput_rps"] - 1) * 100,
                        3,
                    ),
                    "cpu_overhead_percent": round(
                        (ai["cpu_percent"] / original["cpu_percent"] - 1) * 100,
                        3,
                    ),
                    "memory_overhead_percent": round(
                        (ai["memory_mb"] / original["memory_mb"] - 1) * 100,
                        3,
                    ),
                }
                for variant in order:
                    documents.append(
                        (f"mock-benchmark-{len(documents):03d}", pair[variant])
                    )
    return documents


def build_benchmark_sample_documents(now=None):
    """Build deterministic per-request mock evidence for latency panels."""
    documents = []
    for summary_index, (_summary_id, summary) in enumerate(
        build_benchmark_documents(now)
    ):
        benchmark = summary["benchmark"]
        base_timestamp = datetime.fromisoformat(
            summary["@timestamp"].replace("Z", "+00:00")
        )
        for sample_number in range(16):
            failed = sample_number >= 16 - min(benchmark["error_count"], 2)
            status = "success"
            if failed:
                status = "timeout" if benchmark["timeout_count"] else "error"
            multiplier = 0.76 + (sample_number % 8) * 0.085
            if sample_number == 15:
                multiplier = 1.65
            timestamp = base_timestamp + timedelta(milliseconds=sample_number * 25)
            event_id = f"mock-benchmark-sample-{summary_index:03d}-{sample_number:03d}"
            document = {
                "@timestamp": iso_timestamp(timestamp),
                "timestamp": iso_timestamp(timestamp),
                "event_type": "benchmark_sample",
                "ecs": {"version": "8.17.0"},
                "event": {
                    "id": event_id,
                    "created": iso_timestamp(timestamp),
                    "kind": "metric",
                    "category": ["configuration"],
                    "type": ["info"],
                    "action": "request_sample",
                    "outcome": "failure" if failed else "success",
                    "dataset": "conpot.benchmark_samples",
                    "module": "benchmark_runner",
                },
                "experiment": copy.deepcopy(summary["experiment"]),
                "deployment": copy.deepcopy(summary["deployment"]),
                "service": copy.deepcopy(summary["service"]),
                "benchmark_sample": {
                    "round": benchmark["round"],
                    "execution_order": benchmark["execution_order"],
                    "protocol": benchmark["protocol"],
                    "operation": benchmark["operation"],
                    "workload": benchmark["workload"],
                    "concurrency": benchmark["concurrency"],
                    "transaction_id": benchmark["warmup_count"] + sample_number + 1,
                    "status": status,
                    "latency_ms": round(benchmark["latency_p50_ms"] * multiplier, 6),
                    "synthetic": True,
                },
                "provenance": copy.deepcopy(summary["provenance"]),
            }
            documents.append((event_id, document))
    return documents


def build_documents(now=None):
    return build_original_events(now) + build_ai_events(now)


def build_entity_summary_documents(event_documents):
    """Create deterministic mock equivalents of the continuous transforms."""
    sessions = {}
    sources = {}
    for _document_id, event in event_documents:
        source = event.get("source") or {}
        deployment = event.get("deployment") or {}
        source_ip = source.get("ip")
        variant = deployment.get("variant")
        if not source_ip or not variant:
            continue
        timestamp = event["@timestamp"]
        protocol = (event.get("network") or {}).get("protocol")
        is_request = event.get("event_type") in {"ics_request", "PROTOCOL_REQUEST"}
        is_write = event.get("event_type") == "hacker_action" or bool(
            (event.get("ics") or {}).get("write_accepted")
        )
        is_failure = (event.get("event") or {}).get("outcome") == "failure"
        is_alarm = bool((event.get("plant_state") or {}).get("alarm_active"))
        source_key = (variant, source_ip)
        source_summary = sources.setdefault(
            source_key,
            {
                "first_seen": timestamp,
                "last_seen": timestamp,
                "event_count": 0,
                "sessions": set(),
                "protocols": set(),
                "write_count": 0,
                "error_count": 0,
                "source": copy.deepcopy(source),
            },
        )
        source_summary["first_seen"] = min(source_summary["first_seen"], timestamp)
        source_summary["last_seen"] = max(source_summary["last_seen"], timestamp)
        source_summary["event_count"] += 1
        if protocol:
            source_summary["protocols"].add(protocol)
        if is_write:
            source_summary["write_count"] += 1
        if is_failure:
            source_summary["error_count"] += 1

        session_id = (event.get("session") or {}).get("id") or event.get("session_id")
        if not session_id:
            continue
        source_summary["sessions"].add(session_id)
        session_key = (str(session_id), variant, source_ip)
        session_summary = sessions.setdefault(
            session_key,
            {
                "first_seen": timestamp,
                "last_seen": timestamp,
                "event_count": 0,
                "protocols": set(),
                "request_count": 0,
                "write_count": 0,
                "error_count": 0,
                "alarm_event_count": 0,
                "source": copy.deepcopy(source),
            },
        )
        session_summary["first_seen"] = min(session_summary["first_seen"], timestamp)
        session_summary["last_seen"] = max(session_summary["last_seen"], timestamp)
        session_summary["event_count"] += 1
        if protocol:
            session_summary["protocols"].add(protocol)
        if is_request:
            session_summary["request_count"] += 1
        if is_write:
            session_summary["write_count"] += 1
        if is_failure:
            session_summary["error_count"] += 1
        if is_alarm:
            session_summary["alarm_event_count"] += 1

    session_documents = []
    for sequence, ((session_id, variant, source_ip), summary) in enumerate(
        sorted(sessions.items())
    ):
        start = datetime.fromisoformat(summary["first_seen"].replace("Z", "+00:00"))
        end = datetime.fromisoformat(summary["last_seen"].replace("Z", "+00:00"))
        session_documents.append(
            (
                f"mock-session-{sequence:03d}",
                {
                    "@timestamp": summary["last_seen"],
                    "session": {"id": session_id},
                    "deployment": {"variant": variant},
                    "source": {"ip": source_ip, "as": summary["source"].get("as")},
                    "first_seen": summary["first_seen"],
                    "last_seen": summary["last_seen"],
                    "duration_ms": round((end - start).total_seconds() * 1000.0, 3),
                    "event_count": summary["event_count"],
                    "protocol_count": len(summary["protocols"]),
                    "request_count": {"doc_count": summary["request_count"]},
                    "write_count": {"doc_count": summary["write_count"]},
                    "error_count": {"doc_count": summary["error_count"]},
                    "alarm_event_count": {"doc_count": summary["alarm_event_count"]},
                },
            )
        )

    source_documents = []
    for sequence, ((variant, source_ip), summary) in enumerate(sorted(sources.items())):
        source_documents.append(
            (
                f"mock-source-{sequence:03d}",
                {
                    "@timestamp": summary["last_seen"],
                    "source": {"ip": source_ip},
                    "deployment": {"variant": variant},
                    "first_seen": summary["first_seen"],
                    "last_seen": summary["last_seen"],
                    "event_count": summary["event_count"],
                    "session_count": len(summary["sessions"]),
                    "protocol_count": len(summary["protocols"]),
                    "write_count": {"doc_count": summary["write_count"]},
                    "error_count": {"doc_count": summary["error_count"]},
                },
            )
        )
    return session_documents, source_documents


def validate_mock_target(index_name, prefix):
    if not index_name.startswith(prefix) or "-mock-" not in index_name:
        raise ValueError(f"Refusing non-mock Elasticsearch target: {index_name}")


def request_json(base_url, method, path, payload=None, content_type="application/json"):
    url = urllib.parse.urljoin(base_url.rstrip("/") + "/", path.lstrip("/"))
    data = None
    if payload is not None:
        data = (
            payload
            if isinstance(payload, bytes)
            else json.dumps(payload).encode("utf-8")
        )
    request = urllib.request.Request(url, data=data, method=method)
    if data is not None:
        request.add_header("Content-Type", content_type)
    with urllib.request.urlopen(request, timeout=30) as response:
        body = response.read()
        return json.loads(body.decode("utf-8")) if body else {}


def index_exists(base_url, index_name):
    try:
        request_json(base_url, "HEAD", f"/{index_name}")
        return True
    except urllib.error.HTTPError as error:
        if error.code == 404:
            return False
        raise


def load_index_definition(template_path, alias_name):
    with open(template_path, "r", encoding="utf-8") as handle:
        template = json.load(handle)
    definition = copy.deepcopy(template["template"])
    definition["aliases"] = {alias_name: {}}
    return definition


def ensure_index(base_url, index_name, template_path, alias_name):
    if not index_exists(base_url, index_name):
        request_json(
            base_url,
            "PUT",
            f"/{index_name}",
            load_index_definition(template_path, alias_name),
        )


def ensure_index_definition(base_url, index_name, definition):
    if not index_exists(base_url, index_name):
        request_json(base_url, "PUT", f"/{index_name}", definition)


def bulk_index(base_url, index_name, documents):
    lines = []
    for document_id, document in documents:
        lines.append(json.dumps({"index": {"_index": index_name, "_id": document_id}}))
        lines.append(json.dumps(document, separators=(",", ":"), ensure_ascii=False))
    body = ("\n".join(lines) + "\n").encode("utf-8")
    result = request_json(
        base_url,
        "POST",
        "/_bulk?refresh=wait_for",
        body,
        "application/x-ndjson",
    )
    if result.get("errors"):
        failures = [
            item
            for item in result.get("items", [])
            if next(iter(item.values())).get("error")
        ]
        raise RuntimeError(f"Bulk indexing failed for {len(failures)} documents")


def seed(base_url, dashboards_only=False):
    version = request_json(base_url, "GET", "/")["version"]["number"]
    if not version.startswith("8."):
        raise RuntimeError(f"Expected Elasticsearch 8.x, found {version}")

    validate_mock_target(EVENT_INDEX, "conpot-events-")
    validate_mock_target(BENCHMARK_INDEX, "conpot-benchmarks-")
    validate_mock_target(BENCHMARK_SAMPLE_INDEX, "conpot-benchmarks-samples-")
    validate_mock_target(SESSION_INDEX, "conpot-sessions-")
    validate_mock_target(SOURCE_INDEX, "conpot-sources-")
    event_template = os.path.join(
        PROJECT_ROOT, "elasticsearch", "templates", "conpot_events_template.json"
    )
    benchmark_template = os.path.join(
        PROJECT_ROOT, "elasticsearch", "templates", "conpot_benchmarks_template.json"
    )
    benchmark_sample_template = os.path.join(
        PROJECT_ROOT,
        "elasticsearch",
        "templates",
        "conpot_benchmark_samples_template.json",
    )
    ensure_index(base_url, EVENT_INDEX, event_template, EVENT_ALIAS)
    ensure_index(base_url, BENCHMARK_INDEX, benchmark_template, BENCHMARK_ALIAS)
    if dashboards_only:
        now = datetime.now(timezone.utc)
        event_documents = build_documents(now)
        benchmark_documents = build_benchmark_documents(now)
        bulk_index(base_url, EVENT_INDEX, event_documents)
        bulk_index(base_url, BENCHMARK_INDEX, benchmark_documents)
        return len(event_documents), len(benchmark_documents), 0, 0, 0
    ensure_index(
        base_url,
        BENCHMARK_SAMPLE_INDEX,
        benchmark_sample_template,
        BENCHMARK_SAMPLE_ALIAS,
    )
    ensure_index_definition(base_url, SESSION_INDEX, SESSION_MOCK_DEFINITION)
    ensure_index_definition(base_url, SOURCE_INDEX, SOURCE_MOCK_DEFINITION)

    now = datetime.now(timezone.utc)
    event_documents = build_documents(now)
    benchmark_documents = build_benchmark_documents(now)
    benchmark_sample_documents = build_benchmark_sample_documents(now)
    session_documents, source_documents = build_entity_summary_documents(
        event_documents
    )
    bulk_index(base_url, EVENT_INDEX, event_documents)
    bulk_index(base_url, BENCHMARK_INDEX, benchmark_documents)
    bulk_index(base_url, BENCHMARK_SAMPLE_INDEX, benchmark_sample_documents)
    bulk_index(base_url, SESSION_INDEX, session_documents)
    bulk_index(base_url, SOURCE_INDEX, source_documents)
    return (
        len(event_documents),
        len(benchmark_documents),
        len(benchmark_sample_documents),
        len(session_documents),
        len(source_documents),
    )


def parse_args(argv=None):
    parser = argparse.ArgumentParser(
        description="Seed mock-only AiConpot dashboard telemetry."
    )
    parser.add_argument(
        "--url",
        default=os.environ.get("ELASTICSEARCH_URL", "http://localhost:9200"),
        help="Elasticsearch base URL (default: http://localhost:9200)",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Build and validate the documents without writing to Elasticsearch.",
    )
    parser.add_argument(
        "--dashboards-only",
        action="store_true",
        help="Refresh only SOC events and benchmark summaries; do not create unused entity/sample demo indices.",
    )
    return parser.parse_args(argv)


def main(argv=None):
    args = parse_args(argv)
    if args.dry_run:
        session_documents, source_documents = build_entity_summary_documents(
            build_documents()
        )
        print(
            f"Validated {len(build_documents())} event documents and "
            f"{len(build_benchmark_documents())} benchmark summaries, "
            f"{len(build_benchmark_sample_documents())} request samples, "
            f"{len(session_documents)} session summaries, and "
            f"{len(source_documents)} source summaries."
        )
        return 0
    (
        event_count,
        benchmark_count,
        benchmark_sample_count,
        session_count,
        source_count,
    ) = seed(args.url, dashboards_only=args.dashboards_only)
    print(
        f"Seeded {event_count} event documents into {EVENT_INDEX} and "
        f"{benchmark_count} benchmark summaries into {BENCHMARK_INDEX}; "
        f"{benchmark_sample_count} request samples, {session_count} session summaries, "
        f"and {source_count} source summaries into mock-only indices."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
