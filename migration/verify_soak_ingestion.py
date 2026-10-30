"""Compare a bounded, isolated soak's three journals with indexed documents.

Run after producers stop and isolated Logstash drains. Supply a Logstash log
export covering the soak start through the drain; never use normal journals or
ports. This script only reads files and search APIs; it does not flush, index,
restart services or alter ingestion checkpoints. Timestamps compare at the
millisecond precision of the production date filter. No native event.id is
invented: source multiplicities and every preserved source field are checked.
"""

from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from copy import deepcopy
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
import urllib.parse
import urllib.request

STREAMS = {
    "conpot_events.json": "enhanced",
    "aiconpot_native.json": "ai_native",
    "original/original_conpot.json": "original",
}
INDICES = "logs-aiconpot.security-default,metrics-aiconpot.telemetry-default,logs-conpot.original-default"
REF = "c9245e6cb0fe7166298068dc983f273ad282f0de"
ERROR_PATTERN = re.compile(
    r"mapper_parsing_exception|document_parsing_exception|Could not index event|"
    r"_jsonparsefailure|_dateparsefailure|_rubyexception|mapping.*(?:reject|fail)|"
    r"(?:failed|failure).*dead.?letter|pipeline.*(?:terminated|failed)",
    re.IGNORECASE,
)


def strict_json(text):
    def invalid(token):
        raise ValueError(f"Non-finite JSON value: {token}")

    def unique(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("Duplicate JSON key")
            result[key] = value
        return result

    return json.loads(text, parse_constant=invalid, object_pairs_hook=unique)


def milliseconds(value):
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return int(value * 1000)
    stamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if stamp.tzinfo is None:
        raise ValueError("Timestamp has no timezone")
    stamp = stamp.astimezone(timezone.utc)
    epoch = datetime(1970, 1, 1, tzinfo=timezone.utc)
    delta = stamp - epoch
    return (delta.days * 86400 + delta.seconds) * 1000 + delta.microseconds // 1000


def get(document, path):
    value = document
    for key in path.split("."):
        if not isinstance(value, dict):
            return None
        value = value.get(key)
    return value


def put(document, path, value):
    keys = path.split(".")
    for key in keys[:-1]:
        document = document.setdefault(key, {})
    document[keys[-1]] = value


def dataset(row, stream):
    if stream == "original":
        return "conpot.original"
    if stream == "ai_native":
        return "conpot.ai_native"
    if row.get("event_type") in {
        "ai_telemetry",
        "cache_telemetry",
        "plant_observation",
    }:
        return "aiconpot.telemetry"
    return "aiconpot.ics"


def expected_document(row, stream):
    """Project source fields through the documented production transformations."""
    result = deepcopy(row)
    native = stream != "enhanced"
    raw_json = {}
    stamp = result.pop("event_time", None) if native else None
    stamp = stamp or result.pop("timestamp", None) or result.get("@timestamp")
    result["@timestamp"] = milliseconds(stamp)
    if native:
        if row.get("schema_version") != 1:
            raise ValueError("Soak native events must use schema 1 with event_time")
        if result.get("session_time"):
            put(result, "event.start", milliseconds(result.pop("session_time")))
        if not result.get("event_type"):
            result["event_type"] = (
                "protocol_interaction" if result.get("request") else "session_event"
            )
        for field in ("request", "response", "data", "error"):
            value = result.pop(field, None)
            if value is None:
                continue
            if isinstance(value, str):
                put(result, f"conpot.{field}_raw", value)
            else:
                raw_json[field + "_raw"] = value
            if field == "error":
                # Exact structured error remains checked through error_raw.
                message = value.get("message") if isinstance(value, dict) else value
                if isinstance(message, str):
                    result["error"] = {"message": message}
        result["framework"] = {
            "name": "Conpot",
            "version": "1.0.0",
            "upstream_ref": REF,
            "declared_version": str(row["conpot_version"]),
        }
    for old, new in (
        ("src_ip", "source.ip"),
        ("src_port", "source.port"),
        ("dst_ip", "destination.ip"),
        ("dst_port", "destination.port"),
        ("protocol", "network.protocol"),
        ("data_type", "network.protocol"),
    ):
        if old in result:
            value = result.pop(old)
            if value is not None:
                put(result, new, value)
    if result.get("session_id"):
        put(result, "session.id", result["session_id"])
    put(result, "event.dataset", dataset(row, stream))
    put(result, "deployment.variant", "original" if stream == "original" else "ai")
    jitter = get(result, "ai.jitter_delta")
    if isinstance(jitter, dict):
        del result["ai"]["jitter_delta"]
        for sensor, name in (
            ("30001", "temperature_delta"),
            ("30002", "pressure_delta"),
            ("30003", "water_level_delta"),
        ):
            if sensor in jitter:
                put(result, "ai." + name, jitter[sensor])
    action_stamp = get(result, "plant_observation.last_action.timestamp")
    if action_stamp is not None:
        put(
            result,
            "plant_observation.last_action.timestamp",
            milliseconds(action_stamp),
        )
    if result.get("error") is not None and not isinstance(result["error"], dict):
        result["error"] = {"message": str(result["error"])}
    if stream == "enhanced" and result.get("outcome") in {
        "success",
        "failure",
        "unknown",
    }:
        put(result, "event.outcome", result["outcome"])
    return result, raw_json


def normalize_document(document):
    result = deepcopy(document)
    for path in (
        "@timestamp",
        "event.start",
        "plant_observation.last_action.timestamp",
    ):
        value = get(result, path)
        if value is not None:
            put(result, path, milliseconds(value))
    return result


def identity(document):
    return tuple(
        get(document, key)
        for key in ("@timestamp", "event.dataset", "session.id", "event_type")
    )


def subset_matches(expected, actual):
    if isinstance(expected, dict):
        return isinstance(actual, dict) and all(
            key in actual and subset_matches(value, actual[key])
            for key, value in expected.items()
        )
    if isinstance(expected, list):
        return (
            isinstance(actual, list)
            and len(expected) == len(actual)
            and all(
                subset_matches(left, right) for left, right in zip(expected, actual)
            )
        )
    if isinstance(expected, bool):
        return type(actual) is bool and expected == actual
    return expected == actual


def payload_matches(expected, raw_json, actual):
    if not subset_matches(expected, actual):
        return False
    for key, value in raw_json.items():
        try:
            decoded = strict_json(get(actual, "conpot." + key))
        except (ValueError, TypeError):
            return False
        if not subset_matches(value, decoded) or not subset_matches(decoded, value):
            return False
    return True


def field_errors(document):
    errors = []
    for field in ("@timestamp", "event.ingested"):
        try:
            milliseconds(get(document, field))
        except (ValueError, TypeError, AttributeError):
            errors.append("invalid " + field)
    for field in ("source.port", "destination.port"):
        value = get(document, field)
        if value is not None and (type(value) is not int or not 0 <= value <= 65535):
            errors.append("invalid " + field)
    for field in ("session.id", "session_id", "network.protocol", "event.dataset"):
        value = get(document, field)
        if value is not None and not isinstance(value, str):
            errors.append("invalid " + field)
    for field in ("data_raw", "request_raw", "response_raw", "error_raw"):
        value = get(document, "conpot." + field)
        if value is not None and not isinstance(value, str):
            errors.append("invalid conpot." + field)
    error = document.get("error")
    if error is not None and (
        not isinstance(error, dict) or not isinstance(error.get("message"), str)
    ):
        errors.append("invalid error.message")
    if (
        get(document, "framework.version") != "1.0.0"
        or get(document, "framework.upstream_ref") != REF
    ):
        errors.append("incorrect framework provenance")
    if (
        get(document, "event.dataset") in {"conpot.original", "conpot.ai_native"}
        and get(document, "event.outcome") is not None
    ):
        errors.append("inferred native outcome")
    tags = document.get("tags", [])
    if any(
        tag in tags
        for tag in ("_jsonparsefailure", "_dateparsefailure", "_rubyexception")
    ):
        errors.append("pipeline failure tag")
    return errors


def read_journals(directory, start, end):
    expected = defaultdict(list)
    reports = {}
    problems = []
    for filename, stream in STREAMS.items():
        path = directory / filename
        digest = hashlib.sha256()
        report = {"records": 0, "interval_records": 0, "bytes": path.stat().st_size}
        remaining = report["bytes"]
        with path.open("rb") as handle:
            line_number = 0
            while remaining:
                line = handle.readline(remaining)
                remaining -= len(line)
                if not line:
                    break
                line_number += 1
                digest.update(line)
                try:
                    if not line.endswith(b"\n"):
                        raise ValueError(
                            "Incomplete journal line; stop producers before verifying"
                        )
                    row = strict_json(line)
                    if not isinstance(row, dict):
                        raise ValueError("Journal record is not an object")
                    report["records"] += 1
                    stamp = (
                        row.get("event_time")
                        or row.get("@timestamp")
                        or row.get("timestamp")
                    )
                    if not start <= milliseconds(stamp) <= end:
                        continue
                    doc, raw = expected_document(row, stream)
                    expected[identity(doc)].append((doc, raw))
                    report["interval_records"] += 1
                except (ValueError, TypeError, AttributeError, KeyError):
                    problems.append(
                        {
                            "file": filename,
                            "line": line_number,
                            "error": "Invalid JSON, timestamp or source schema",
                        }
                    )
        report["sha256"] = digest.hexdigest()
        if not report["interval_records"]:
            problems.append({"file": filename, "error": "No events in interval"})
        reports[filename] = report
    return expected, reports, problems


def search_documents(url, start, end):
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def request(path, body, method="POST"):
        req = urllib.request.Request(
            url.rstrip("/") + path,
            data=json.dumps(body).encode(),
            headers={"Content-Type": "application/json"},
            method=method,
        )
        with opener.open(req, timeout=30) as response:
            return strict_json(response.read())

    body = {
        "size": 1000,
        "sort": ["_doc"],
        "track_total_hits": True,
        "query": {
            "range": {
                "@timestamp": {"gte": start, "lte": end, "format": "epoch_millis"}
            }
        },
    }
    scroll_id = None
    try:
        page = request("/" + INDICES + "/_search?scroll=1m", body)
        while True:
            scroll_id = page.get("_scroll_id", scroll_id)
            if page.get("timed_out") or page.get("_shards", {}).get("failed", 0):
                raise RuntimeError("Incomplete Elasticsearch search")
            hits = page["hits"]["hits"]
            if not hits:
                break
            for hit in hits:
                yield hit["_source"]
            page = request("/_search/scroll", {"scroll": "1m", "scroll_id": scroll_id})
    finally:
        if scroll_id:
            request("/_search/scroll", {"scroll_id": [scroll_id]}, "DELETE")


def compare(expected, documents):
    groups = defaultdict(list)
    errors = Counter()
    actual_counts = Counter()
    for document in documents:
        errors.update(field_errors(document))
        actual_counts[get(document, "event.dataset")] += 1
        try:
            doc = normalize_document(document)
            groups[identity(doc)].append(doc)
        except (ValueError, TypeError, AttributeError):
            errors["unusable indexed identity"] += 1
    missing = extra = mismatched = 0
    for key in expected.keys() | groups.keys():
        wanted = expected.get(key, [])
        actual = groups.get(key, [])
        missing += max(len(wanted) - len(actual), 0)
        extra += max(len(actual) - len(wanted), 0)
        # Match richer source records first when multiple records share a clock.
        for doc, raw in sorted(
            wanted, key=lambda item: len(json.dumps(item)), reverse=True
        ):
            match = next(
                (
                    index
                    for index, candidate in enumerate(actual)
                    if payload_matches(doc, raw, candidate)
                ),
                None,
            )
            if match is None:
                mismatched += 1
            else:
                actual.pop(match)
    return {
        "missing": missing,
        "extra": extra,
        "unmatched_source_records": mismatched,
        "field_errors": dict(errors),
        "indexed_by_dataset": dict(actual_counts),
    }


def verify_logs(path):
    data = path.read_bytes()
    matches = [
        number
        for number, line in enumerate(
            data.decode("utf-8", errors="replace").splitlines(), 1
        )
        if ERROR_PATTERN.search(line)
    ]
    return {
        "bytes": len(data),
        "sha256": hashlib.sha256(data).hexdigest(),
        "failure_line_numbers": matches,
        "scope": "Operator-supplied log export must cover soak start through ingestion drain",
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--directory", type=Path, required=True)
    parser.add_argument("--summary", type=Path, required=True)
    parser.add_argument("--elasticsearch", required=True)
    parser.add_argument("--logstash-log", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    target = urllib.parse.urlparse(args.elasticsearch)
    if (
        target.username
        or target.password
        or target.port == 9200
        and target.hostname in {"localhost", "127.0.0.1", "::1"}
    ):
        parser.error(
            "Use the isolated service URL or private 19200 endpoint; normal localhost:9200 is prohibited"
        )
    summary = strict_json(args.summary.read_bytes())
    start, end = milliseconds(summary["started_at"]), milliseconds(
        summary["finished_at"]
    )
    if start >= end:
        parser.error("Soak summary must contain an increasing, bounded interval")
    expected, journals, problems = read_journals(args.directory, start, end)
    result = {
        "checked_at": datetime.now(timezone.utc).isoformat(),
        "run_id": summary["run_id"],
        "started_at": summary["started_at"],
        "finished_at": summary["finished_at"],
        "timestamp_precision": "milliseconds, inclusive bounds",
        "journals": journals,
        "journal_errors": problems,
    }
    try:
        result.update(
            compare(expected, search_documents(args.elasticsearch, start, end))
        )
    except (OSError, ValueError, KeyError, RuntimeError) as exc:
        result["query_error"] = type(exc).__name__
        result.update(
            {
                "missing": None,
                "extra": None,
                "unmatched_source_records": None,
                "field_errors": {},
                "indexed_by_dataset": {},
            }
        )
    result["logstash"] = verify_logs(args.logstash_log)
    result["passed"] = not any(
        (
            problems,
            result.get("query_error"),
            result["missing"],
            result["extra"],
            result["unmatched_source_records"],
            result["field_errors"],
            result["logstash"]["failure_line_numbers"],
        )
    )
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(result, indent=2))
    return 0 if result["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
