"""Prepare and verify mixed-version fixtures in an explicitly isolated ELK stack.

This helper never starts/stops services or writes Elasticsearch. Point the isolated
Logstash input mount at --directory, bootstrap its templates using the existing
elasticsearch/setup_resources.py, then verify. After restarting that Logstash with
its SAME disposable checkpoint volume, verify again, append once, and verify again.
"""

from __future__ import annotations
import argparse
import json
from datetime import datetime, timezone
from pathlib import Path
import urllib.request
import uuid

REF = "c9245e6cb0fe7166298068dc983f273ad282f0de"
STAMP = "2026-10-25T09:00:03.125Z"
SESSION_STAMP = "2026-10-25T09:00:00.000Z"
MANIFEST = "migration_fixture_manifest.json"


def fixtures(marker):
    streams = {
        "original/original_conpot.json": [],
        "aiconpot_native.json": [],
        "conpot_events.json": [],
        "benchmark/benchmark_results.json": [],
        "benchmark/benchmark_samples.json": [],
    }
    expected = {}

    def add(path, name, record, fields, absent=()):
        record["sensorid"] = marker
        record["session_id"] = marker + "-" + name
        streams[path].append(record)
        expected[record["session_id"]] = {"fields": fields, "absent": list(absent)}

    for index, (request, response, data, error) in enumerate(
        [
            ("0400010003", "040600190001004b", {}, None),
            ({"function": 4}, [25, 1, 75], {"success": False}, "bad request"),
            (False, 0, ["diagnostic"], {"message": {"reason": "invalid"}, "code": [1]}),
        ]
    ):
        record = {
            "schema_version": 1,
            "conpot_version": "0.6.0",
            "event_time": STAMP,
            "session_time": SESSION_STAMP,
            "protocol": "modbus",
            "event_type": "READ",
            "src_ip": "127.0.0.2",
            "src_port": 31000 + index,
            "dst_ip": "127.0.0.1",
            "dst_port": 502,
            "request": request,
            "response": response,
            "data": data,
        }
        if error is not None:
            record["error"] = error
        fields = {
            "framework.version": "1.0.0",
            "framework.declared_version": "0.6.0",
            "framework.upstream_ref": REF,
            "conpot_version": "0.6.0",
            "@timestamp": STAMP,
            "event.start": SESSION_STAMP,
            "network.protocol": "modbus",
            "source.port": 31000 + index,
            "destination.port": 502,
            "deployment.variant": "original",
        }
        add(
            "original/original_conpot.json",
            "v1-original-" + str(index),
            record,
            fields,
            ("event.outcome", "request", "response", "data"),
        )
    add(
        "original/original_conpot.json",
        "legacy-original",
        {
            "timestamp": SESSION_STAMP,
            "id": marker + "-legacy-original",
            "data_type": "s7comm",
            "event_type": "NEW_CONNECTION",
            "src_ip": "127.0.0.2",
            "src_port": 32000,
        },
        {
            "framework.version": "0.6.0",
            "event.start": SESSION_STAMP,
            "network.protocol": "s7comm",
            "deployment.variant": "original",
        },
        ("event.outcome",),
    )
    # The legacy fixture uses id, not session_id, on disk.
    streams["original/original_conpot.json"][-1].pop("session_id")
    add(
        "aiconpot_native.json",
        "v1-ai-native",
        {
            "schema_version": 1,
            "conpot_version": "1.0.0",
            "event_time": STAMP,
            "session_time": SESSION_STAMP,
            "protocol": "s7comm",
            "event_type": "WRITE_VAR",
            "src_ip": "127.0.0.2",
            "src_port": 32001,
            "error": "invalid address",
            "data": {"success": False},
        },
        {
            "framework.version": "1.0.0",
            "deployment.variant": "ai",
            "@timestamp": STAMP,
            "error.message": "invalid address",
        },
        ("event.outcome",),
    )
    add(
        "conpot_events.json",
        "legacy-enhanced",
        {
            "@timestamp": STAMP,
            "event_type": "ics_request",
            "outcome": "failure",
            "network": {"protocol": "modbus"},
            "ics": {"request_type": "ERROR"},
            "error": "invalid range",
        },
        {
            "framework.version": "0.6.0",
            "event.outcome": "failure",
            "error.message": "invalid range",
            "@timestamp": STAMP,
        },
    )
    add(
        "conpot_events.json",
        "v1-enhanced",
        {
            "@timestamp": STAMP,
            "event_type": "ai_telemetry",
            "outcome": "success",
            "framework": {"name": "Conpot", "version": "1.0.0", "upstream_ref": REF},
            "ai": {"jitter_delta": {"30001": 0, "30002": 0.1, "30003": -0.2}},
        },
        {
            "framework.version": "1.0.0",
            "event.outcome": "success",
            "ai.temperature_delta": 0.0,
            "ai.pressure_delta": 0.1,
            "ai.water_level_delta": -0.2,
        },
        ("ai.jitter_delta",),
    )
    for version in ("0.6.0", "1.0.0"):
        provenance = {"runner_version": "2.1.0" if version == "0.6.0" else "3.0.0"}
        if version == "1.0.0":
            provenance.update(
                framework_version=version,
                framework_revision=REF,
                source_revision="fixture-only",
                framework_evidence="fixture",
            )
        add(
            "benchmark/benchmark_results.json",
            "benchmark-" + version,
            {
                "timestamp": STAMP,
                "event_type": "benchmark_result",
                "provenance": provenance,
                "experiment": {"id": marker},
                "benchmark": {
                    "validation_status": "pass",
                    "synthetic": True,
                    "request_count": 1,
                    "success_rate": 100,
                },
            },
            {"provenance.framework_version": version, "event.outcome": "success"},
        )
    return streams, expected


def prepare(directory):
    directory.mkdir(parents=True, exist_ok=True)
    if any(directory.iterdir()):
        raise SystemExit(
            "Fixture directory must be new and empty; existing data is never overwritten"
        )
    marker = "migration-fixture-" + uuid.uuid4().hex
    streams, expected = fixtures(marker)
    for filename, rows in streams.items():
        path = directory / filename
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            "".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8"
        )
    manifest = {"marker": marker, "expected": expected, "appended": False}
    (directory / MANIFEST).write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    print(
        json.dumps(
            {
                "fixture_directory": str(directory.resolve()),
                "marker": marker,
                "expected_events": len(expected),
            }
        )
    )


def append(directory):
    path = directory / MANIFEST
    manifest = json.loads(path.read_text(encoding="utf-8"))
    if manifest["appended"]:
        raise SystemExit("Restart fixture was already appended")
    identity = manifest["marker"] + "-after-restart"
    record = {
        "schema_version": 1,
        "conpot_version": "0.6.0",
        "session_id": identity,
        "sensorid": manifest["marker"],
        "event_time": STAMP,
        "session_time": SESSION_STAMP,
        "protocol": "modbus",
        "event_type": "NEW_CONNECTION",
        "data": {},
    }
    with (directory / "original/original_conpot.json").open(
        "a", encoding="utf-8"
    ) as handle:
        handle.write(json.dumps(record) + "\n")
    manifest["expected"][identity] = {
        "fields": {"framework.version": "1.0.0", "@timestamp": STAMP},
        "absent": ["event.outcome"],
    }
    manifest["appended"] = True
    path.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    print(
        json.dumps({"expected_events": len(manifest["expected"]), "appended": identity})
    )


def field(record, dotted):
    value = record
    for part in dotted.split("."):
        if not isinstance(value, dict) or part not in value:
            return None
        value = value[part]
    return value


def verify(directory, url):
    manifest = json.loads((directory / MANIFEST).read_text(encoding="utf-8"))
    query = {
        "size": 100,
        "track_total_hits": True,
        "query": {
            "bool": {
                "should": [
                    {"term": {"sensorid": manifest["marker"]}},
                    {"term": {"experiment.id": manifest["marker"]}},
                ],
                "minimum_should_match": 1,
            }
        },
    }
    request = urllib.request.Request(
        url.rstrip("/") + "/logs-*,metrics-*/_search?ignore_unavailable=true",
        data=json.dumps(query).encode(),
        headers={"Content-Type": "application/json"},
    )
    with urllib.request.urlopen(request, timeout=30) as response:
        result = json.load(response)
    hits = result["hits"]["hits"]
    expected = manifest["expected"]
    if result["hits"]["total"]["value"] != len(expected):
        raise AssertionError(
            f"Expected exactly {len(expected)} events, got {result['hits']['total']['value']}; check ingestion or replay"
        )
    actual = {}
    for hit in hits:
        record = hit["_source"]
        identity = record.get("session_id")
        if identity in actual:
            raise AssertionError(
                f"Duplicate event after checkpoint restart: {identity}"
            )
        actual[identity] = record
    if set(actual) != set(expected):
        raise AssertionError(
            f"Fixture identities differ: {set(actual) ^ set(expected)}"
        )
    for identity, checks in expected.items():
        record = actual[identity]
        if any(
            tag in record.get("tags", [])
            for tag in (
                "_rubyexception",
                "_dateparsefailure",
                "_jsonparsefailure",
                "_mutate_error",
            )
        ):
            raise AssertionError(f"Filter failure: {identity}: {record.get('tags')}")
        for name, value in checks["fields"].items():
            observed = field(record, name)
            if name in ("@timestamp", "event.start"):
                observed = datetime.fromisoformat(observed.replace("Z", "+00:00"))
                value = datetime.fromisoformat(value.replace("Z", "+00:00"))
            if observed != value:
                raise AssertionError(
                    f"{identity} {name}: expected {value!r}, got {observed!r}"
                )
        for name in checks["absent"]:
            if field(record, name) is not None:
                raise AssertionError(f"Unexpected field {name} on {identity}")
        if field(record, "session.id") not in (None, identity):
            raise AssertionError(f"Session attribution mismatch: {identity}")
    print(
        json.dumps(
            {
                "status": "pass",
                "events": len(actual),
                "marker": manifest["marker"],
                "checkpoint_append_verified": manifest["appended"],
            }
        )
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--directory", type=Path, required=True)
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--prepare", action="store_true")
    group.add_argument("--append", action="store_true")
    group.add_argument("--verify", metavar="ISOLATED_ELASTICSEARCH_URL")
    args = parser.parse_args()
    if args.prepare:
        prepare(args.directory)
    elif args.append:
        append(args.directory)
    else:
        verify(args.directory, args.verify)


if __name__ == "__main__":
    main()
