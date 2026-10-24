"""Real, synthetic-only ELK load for the isolated model qualification stack.

This never contacts a honeypot or generates model output. It appends clearly
labelled fixtures to the private Logstash inputs, verifies indexed progress,
and executes the same aggregation through Elasticsearch and Kibana's console
proxy. A fresh status heartbeat is required throughout model qualification.
"""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
import math
import os
from pathlib import Path
import shutil
import signal
import sys
import time
import threading
import urllib.parse
import urllib.request
import uuid

DATASETS = ("aiconpot.security", "aiconpot.telemetry", "conpot.original")
INDEX_PATTERNS = (
    "logs-aiconpot.security-*,metrics-aiconpot.telemetry-*,logs-conpot.original-*"
)
STOP = False


def utc_now():
    return datetime.now(timezone.utc).isoformat()


def request_json(url, payload=None, timeout=10):
    body = None if payload is None else json.dumps(payload).encode("utf-8")
    request = urllib.request.Request(
        url,
        data=body,
        headers={"Content-Type": "application/json", "kbn-xsrf": "qualification"},
    )
    # Internal services must never inherit workstation proxy credentials/settings.
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(request, timeout=timeout) as response:
        data = json.load(response)
    if not isinstance(data, dict):
        raise ValueError("Expected a JSON object from monitoring service")
    return data


def write_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(json.dumps(value, indent=2) + "\n", encoding="utf-8")
    temporary.replace(path)


def digest_matches(path, artifact):
    if not path.is_file() or path.stat().st_size != artifact["size"]:
        return False
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for block in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest() == artifact["sha256"]


def seed_model_cache(args):
    """Copy only verified immutable artifacts, never installation success markers."""
    lock = json.loads(args.lock.read_text(encoding="utf-8"))
    artifacts = (lock["weights"], lock["modelfile"])
    for artifact in artifacts:
        filename = artifact["filename"]
        if Path(filename).name != filename:
            raise ValueError("Locked artifact filename must be a plain basename")
        if not digest_matches(args.source / filename, artifact):
            raise ValueError(
                "Source cache failed locked size/hash verification: " + filename
            )
    args.destination.mkdir(parents=True, exist_ok=True)
    for artifact in artifacts:
        filename = artifact["filename"]
        target = args.destination / filename
        if digest_matches(target, artifact):
            continue
        temporary = target.with_name(target.name + ".seeding")
        shutil.copyfile(args.source / filename, temporary)
        if not digest_matches(temporary, artifact):
            temporary.unlink(missing_ok=True)
            raise ValueError("Copied artifact failed locked verification: " + filename)
        temporary.replace(target)
    print(
        json.dumps(
            {
                "seeded": [item["filename"] for item in artifacts],
                "revision": lock["revision"],
                "source_access": "read_only",
                "copied_installation_markers": False,
            }
        ),
        flush=True,
    )
    return 0


def synthetic_event(sequence, run_id):
    """Fixed fixture shapes, without importing the live plant or logger modules."""
    protocol = "modbus" if sequence % 2 else "s7comm"
    plant = {
        "temperature": 55.0,
        "pressure": 2.5,
        "water_level": 70.0,
        "cooling_pump": False,
        "feed_pump": True,
        "alarm_active": False,
        "alarm_state": "NORMAL",
    }
    event = {
        "@timestamp": utc_now(),
        "event_type": "ics_request",
        "outcome": "success",
        "session_id": run_id + "-session-" + str(sequence // 100),
        "source": {"ip": "203.0.113.10", "port": 41000 + sequence % 1000},
        "destination": {
            "ip": "192.0.2.20",
            "port": 5020 if protocol == "modbus" else 102,
        },
        "network": {"protocol": protocol, "transport": "tcp"},
        "plant_state": plant,
        "qualification": {"run_id": run_id, "sequence": sequence, "synthetic": True},
        "tags": ["qualification", "synthetic_fixture"],
        "ics": {
            "unit_id": 1,
            "function_code": 4,
            "function_name": (
                "READ_INPUT_REGISTERS" if protocol == "modbus" else "READ_VAR"
            ),
            "request_type": "READ",
            "register_address": 30001 if protocol == "modbus" else 0,
            "register_count": 3,
        },
    }
    kind = sequence % 8
    if kind == 1:
        event["event_type"] = "cache_telemetry"
        event["cache"] = {
            "result": "hit",
            "cache_age_ms": 100,
            "cooldown_ms": 15000,
            "ai_available": True,
            "ai_in_flight": False,
            "refresh_triggered": False,
        }
    elif kind == 2:
        event["event_type"] = "plant_observation"
        event["observation"] = {"reason": "qualification_fixture", "sequence": sequence}
    elif kind == 3:
        event["event_type"] = "ai_telemetry"
        event["ai"] = {
            "model": "synthetic-monitor-fixture",
            "status": "success",
            "latency_ms": 1.0,
            "prompt_tokens": 10,
            "completion_tokens": 10,
            "total_tokens": 20,
            "engineer_comment": "Synthetic ELK load; not a measured model inference.",
        }
    elif kind == 4:
        event["event_type"] = "session_summary"
        event["summary"] = {
            "text": "Synthetic fixture for isolated monitoring load.",
            "reason": "qualification_fixture",
            "duration_sec": 10,
            "read_count": 10,
            "write_count": 0,
            "action_count": 0,
            "protocols": [protocol],
            "model": "synthetic-monitor-fixture",
            "status": "success",
        }
    return event


def native_fixture(sequence, run_id):
    return {
        "timestamp": utc_now(),
        "sensorid": "qualification-original",
        "id": run_id + "-original-" + str(sequence // 100),
        "src_ip": "203.0.113.11",
        "src_port": 42000 + sequence % 1000,
        "dst_ip": "192.0.2.21",
        "dst_port": 5020,
        "data_type": "modbus",
        "request": "0475310003",
        "response": "0406003700020046",
        "event_type": "protocol_interaction",
        "qualification": {"run_id": run_id, "sequence": sequence, "synthetic": True},
        "tags": ["qualification", "synthetic_fixture"],
    }


def aggregation(run_id):
    return {
        "size": 0,
        "track_total_hits": True,
        "query": {"term": {"qualification.run_id.keyword": run_id}},
        "aggs": {
            "datasets": {
                "terms": {"field": "data_stream.dataset", "size": 10},
                "aggs": {"latest_time": {"max": {"field": "@timestamp"}}},
            },
            "event_types": {"terms": {"field": "event_type", "size": 20}},
            "latest_sequence": {"max": {"field": "qualification.sequence"}},
            "latest_time": {"max": {"field": "@timestamp"}},
        },
    }


def sample_monitoring(args, run_id):
    pipeline_stats = request_json(args.logstash_url + "/_node/stats/pipelines")
    pipeline = pipeline_stats.get("pipelines", {}).get("conpot_events")
    if not pipeline:
        raise ValueError("Logstash conpot_events pipeline is not active")
    events = pipeline.get("events", {})
    search_path = INDEX_PATTERNS + "/_search?allow_no_indices=true"
    query = aggregation(run_id)
    direct = request_json(args.elasticsearch_url + "/" + search_path, query)
    proxy_path = "/api/console/proxy?" + urllib.parse.urlencode(
        {"path": search_path, "method": "POST"}
    )
    through_kibana = request_json(args.kibana_url + proxy_path, query)
    dashboards = request_json(
        args.kibana_url + "/api/saved_objects/_find?type=dashboard&per_page=100"
    )
    if direct.get("timed_out") or through_kibana.get("timed_out"):
        raise ValueError("Monitoring aggregation timed out")
    if direct.get("_shards", {}).get("failed", 0):
        raise ValueError("Elasticsearch aggregation contains failed shards")
    if through_kibana.get("_shards", {}).get("failed", 0):
        raise ValueError("Kibana aggregation contains failed shards")
    aggs = direct.get("aggregations", {})
    counts = {
        bucket["key"]: bucket["doc_count"]
        for bucket in aggs.get("datasets", {}).get("buckets", [])
    }
    dataset_ages = {
        bucket["key"]: max(0.0, time.time() - bucket["latest_time"]["value"] / 1000)
        for bucket in aggs.get("datasets", {}).get("buckets", [])
        if bucket.get("latest_time", {}).get("value") is not None
    }
    latest_ms = aggs.get("latest_time", {}).get("value")
    latest_age = (
        max(0.0, time.time() - latest_ms / 1000) if latest_ms is not None else None
    )
    kibana_count = through_kibana.get("hits", {}).get("total", {})
    if isinstance(kibana_count, dict):
        kibana_count = kibana_count.get("value", 0)
    dashboard_count = int(dashboards.get("total", 0))
    healthy = (
        all(counts.get(dataset, 0) > 0 for dataset in DATASETS)
        and all(
            dataset_ages.get(dataset, float("inf")) <= args.max_ingest_lag
            for dataset in DATASETS
        )
        and latest_age is not None
        and latest_age <= args.max_ingest_lag
        and int(events.get("out", 0)) > 0
        and int(kibana_count) > 0
        and dashboard_count >= 3
    )
    return {
        "healthy": healthy,
        "checked_at": utc_now(),
        "logstash_events_in": int(events.get("in", 0)),
        "logstash_events_out": int(events.get("out", 0)),
        "indexed_documents_by_dataset": counts,
        "latest_indexed_age_by_dataset_seconds": dataset_ages,
        "latest_indexed_sequence": aggs.get("latest_sequence", {}).get("value"),
        "latest_indexed_age_seconds": latest_age,
        "kibana_search_hit_count": int(kibana_count),
        "kibana_dashboard_count": dashboard_count,
        "queries_per_sample": {"elasticsearch": 1, "kibana": 2, "logstash": 1},
    }


def stop_handler(_signum, _frame):
    global STOP
    STOP = True


def monitor(args):
    if not math.isfinite(args.events_per_second) or args.events_per_second <= 0:
        raise ValueError("--events-per-second must be positive and finite")
    if not math.isfinite(args.query_interval) or args.query_interval <= 0:
        raise ValueError("--query-interval must be positive and finite")
    for signum in (signal.SIGTERM, signal.SIGINT):
        signal.signal(signum, stop_handler)
    run_id = "qualification-" + str(uuid.uuid4())
    paths = (
        args.data_dir / "conpot_events.json",
        args.data_dir / "original/original_conpot.json",
    )
    for path in paths:
        path.parent.mkdir(parents=True, exist_ok=True)
    started = time.monotonic()
    started_at = time.time()
    query_samples = 0
    successful_samples = 0
    unhealthy_samples = 0
    errors = 0
    state = {"sequence": 0, "error": None}
    state_lock = threading.Lock()
    producer_stop = threading.Event()

    def produce():
        try:
            with (
                paths[0].open("a", encoding="utf-8", buffering=1) as ai_file,
                paths[1].open("a", encoding="utf-8", buffering=1) as original_file,
            ):
                while not producer_stop.is_set():
                    with state_lock:
                        sequence = state["sequence"] + 1
                    ai_file.write(json.dumps(synthetic_event(sequence, run_id)) + "\n")
                    if sequence % 2 == 0:
                        original_file.write(
                            json.dumps(native_fixture(sequence, run_id)) + "\n"
                        )
                    with state_lock:
                        state["sequence"] = sequence
                    producer_stop.wait(1.0 / args.events_per_second)
        except (OSError, ValueError) as error:
            with state_lock:
                state["error"] = str(error)

    producer = threading.Thread(target=produce, name="synthetic-elk-input")
    producer.start()
    status = {"healthy": False, "error": "Waiting for first indexed fixtures"}
    try:
        while not STOP and (
            args.duration <= 0 or time.monotonic() - started < args.duration
        ):
            query_samples += 1
            try:
                status = sample_monitoring(args, run_id)
                if status["healthy"]:
                    successful_samples += 1
            except (OSError, ValueError, KeyError, TypeError) as error:
                errors += 1
                status = {
                    "healthy": False,
                    "error": str(error),
                    "checked_at": utc_now(),
                }
            with state_lock:
                sequence = state["sequence"]
                producer_error = state["error"]
            if not status["healthy"] or producer_error:
                unhealthy_samples += 1
            elapsed = time.monotonic() - started
            if producer_error:
                status.update({"healthy": False, "producer_error": producer_error})
            status.update(
                {
                    "run_id": run_id,
                    "updated_at": time.time(),
                    "started_at": started_at,
                    "sent_records": sequence + sequence // 2,
                    "indexed_records": sum(
                        status.get("indexed_documents_by_dataset", {}).values()
                    ),
                    "query_successes": successful_samples,
                    "last_error": (
                        status.get("error")
                        or producer_error
                        or "Waiting for fresh indexed fixtures and dashboard queries"
                        if not status["healthy"]
                        else None
                    ),
                    "running": True,
                    "synthetic_only": True,
                    "ai_events_written": sequence,
                    "original_events_written": sequence // 2,
                    "target_ai_events_per_second": args.events_per_second,
                    "target_original_events_per_second": args.events_per_second / 2,
                    "actual_ai_events_per_second": round(
                        sequence / max(elapsed, 0.001), 3
                    ),
                    "actual_original_events_per_second": round(
                        (sequence // 2) / max(elapsed, 0.001), 3
                    ),
                    "elapsed_seconds": round(elapsed, 3),
                    "query_samples": query_samples,
                    "healthy_samples": successful_samples,
                    "unhealthy_samples": unhealthy_samples,
                    "request_errors": errors,
                }
            )
            write_json(args.status_path, status)
            with args.status_path.with_suffix(".ndjson").open(
                "a", encoding="utf-8"
            ) as history:
                history.write(json.dumps(status) + "\n")
            print(json.dumps(status), flush=True)
            until = time.monotonic() + args.query_interval
            while not STOP and time.monotonic() < until:
                time.sleep(0.1)
    finally:
        producer_stop.set()
        producer.join(timeout=5)
    status.update(
        {
            "healthy": False,
            "running": False,
            "checked_at": utc_now(),
            "updated_at": time.time(),
        }
    )
    write_json(args.status_path, status)
    return 0


def check_status(args):
    status = json.loads(args.status_path.read_text(encoding="utf-8"))
    checked_at = datetime.fromisoformat(status["checked_at"])
    age = (datetime.now(timezone.utc) - checked_at).total_seconds()
    if (
        not status.get("healthy")
        or not status.get("running")
        or not 0 <= age <= args.max_age
    ):
        raise ValueError("Monitoring workload is unhealthy or its heartbeat is stale")
    return 0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    seed = commands.add_parser("seed-model-cache")
    seed.add_argument("--source", type=Path, required=True)
    seed.add_argument("--destination", type=Path, required=True)
    seed.add_argument(
        "--lock", type=Path, default=Path("/workspace/local-model/model.lock.json")
    )
    seed.set_defaults(function=seed_model_cache)
    workload = commands.add_parser("monitor")
    workload.add_argument("--data-dir", type=Path, default=Path("/ingest"))
    workload.add_argument(
        "--status-path", type=Path, default=Path("/results/monitor-status.json")
    )
    workload.add_argument("--elasticsearch-url", default="http://elasticsearch:9200")
    workload.add_argument("--kibana-url", default="http://kibana:5601")
    workload.add_argument("--logstash-url", default="http://logstash:9600")
    workload.add_argument("--events-per-second", type=float, default=10.0)
    workload.add_argument("--query-interval", type=float, default=5.0)
    workload.add_argument("--max-ingest-lag", type=float, default=30.0)
    workload.add_argument(
        "--duration", type=float, default=0, help="0 runs until stopped"
    )
    workload.set_defaults(function=monitor)
    check = commands.add_parser("check")
    check.add_argument(
        "--status-path", type=Path, default=Path("/results/monitor-status.json")
    )
    check.add_argument("--max-age", type=float, default=30.0)
    check.set_defaults(function=check_status)
    args = parser.parse_args()
    try:
        return args.function(args)
    except (OSError, ValueError, KeyError, TypeError) as error:
        print(str(error), file=sys.stderr, flush=True)
        return 1


if __name__ == "__main__":
    sys.exit(main())
