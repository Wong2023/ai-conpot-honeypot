"""Capture then explicitly label only bounded deployment-verification records.

Capture is read-only. Apply updates exact backing-index/document IDs from the
reviewable manifest with optimistic concurrency; it never edits source journals,
creates documents, broadens the recorded query or relabels another run.
"""

import argparse
from datetime import datetime, timezone
import ipaddress
import json
from pathlib import Path
import re
import urllib.parse
import urllib.request

REF = "c9245e6cb0fe7166298068dc983f273ad282f0de"
INDICES = (
    "logs-aiconpot.security-default",
    "metrics-aiconpot.telemetry-default",
    "logs-conpot.original-default",
)
DATASETS = ("aiconpot.ics", "aiconpot.telemetry", "conpot.ai_native", "conpot.original")
FIELDS = [
    "@timestamp",
    "event.ingested",
    "event.dataset",
    "event.id",
    "source.ip",
    "session.id",
    "session_id",
    "framework.version",
    "framework.upstream_ref",
    "labels.validation_run_id",
    "tags",
]


def stamp(value):
    result = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if result.tzinfo is None:
        raise ValueError("Explicit timezone is required")
    return result.astimezone(timezone.utc)


def get(document, path):
    value = document
    for key in path.split("."):
        value = value.get(key) if isinstance(value, dict) else None
    return value


def build_query(ips, start, end, ingested_until):
    ips = sorted({str(ipaddress.ip_address(value)) for value in ips})
    if not 1 <= len(ips) <= 4:
        raise ValueError("Supply one to four exact dedicated verification IPs")
    lower, upper, drained = map(stamp, (start, end, ingested_until))
    if not 0 < (upper - lower).total_seconds() <= 1800:
        raise ValueError("Event interval must be positive and at most 30 minutes")
    if not 0 <= (drained - upper).total_seconds() <= 900:
        raise ValueError("Ingestion end must be between event end and 15 minutes later")
    return {
        "bool": {
            "filter": [
                {"terms": {"source.ip": ips}},
                {"terms": {"event.dataset": list(DATASETS)}},
                {"term": {"framework.version": "1.0.0"}},
                {"term": {"framework.upstream_ref": REF}},
                {"range": {"@timestamp": {"gte": start, "lte": end}}},
                {"range": {"event.ingested": {"gte": start, "lte": ingested_until}}},
            ]
        }
    }


class Elasticsearch:
    def __init__(self, base):
        parsed = urllib.parse.urlparse(base)
        if (
            parsed.scheme not in {"http", "https"}
            or not parsed.hostname
            or parsed.username
            or parsed.password
        ):
            raise ValueError(
                "Use an explicit HTTP(S) endpoint without embedded credentials"
            )
        self.base = base.rstrip("/")
        self.opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def request(self, method, path, body=None, ndjson=False):
        payload = (
            body.encode()
            if ndjson
            else None if body is None else json.dumps(body).encode()
        )
        request = urllib.request.Request(
            self.base + path,
            data=payload,
            method=method,
            headers={
                "Content-Type": "application/x-ndjson" if ndjson else "application/json"
            },
        )
        with self.opener.open(request, timeout=30) as response:
            return json.load(response)


def capture(client, run_id, ips, start, end, ingested_until, limit=2000):
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}", run_id):
        raise ValueError("Use a nonempty simple run ID of at most 128 characters")
    if not 1 <= limit <= 5000:
        raise ValueError("Candidate limit must be 1..5000")
    query = build_query(ips, start, end, ingested_until)
    result = client.request(
        "POST",
        "/" + ",".join(INDICES) + "/_search",
        {
            "size": limit,
            "track_total_hits": True,
            "seq_no_primary_term": True,
            "sort": [{"@timestamp": "asc"}],
            "_source": FIELDS,
            "query": query,
        },
    )
    if result.get("timed_out") or result.get("_shards", {}).get("failed", 0):
        raise RuntimeError("Candidate search was incomplete")
    total = result["hits"]["total"]["value"]
    if not 0 < total <= limit or len(result["hits"]["hits"]) != total:
        raise ValueError(
            "Candidate count is zero, incomplete or exceeds the explicit cap"
        )
    records = [
        {
            "index": hit["_index"],
            "id": hit["_id"],
            "seq_no": hit["_seq_no"],
            "primary_term": hit["_primary_term"],
            "context": hit["_source"],
        }
        for hit in result["hits"]["hits"]
    ]
    return {
        "kind": "deployment_verification_manifest",
        "version": 1,
        "captured_at": datetime.now(timezone.utc).isoformat(),
        "elasticsearch": client.base,
        "run_id": run_id,
        "source_ips": query["bool"]["filter"][0]["terms"]["source.ip"],
        "start": start,
        "end": end,
        "ingested_until": ingested_until,
        "query": query,
        "count": total,
        "records": records,
        "journals_modified": False,
        "note": "Only records attributed to these reserved source IPs in the bounded clocks are selected. Source-less physics observations and later AI/session records outside the interval remain unlabelled.",
    }


def validate_manifest(manifest, base):
    if (
        manifest.get("kind") != "deployment_verification_manifest"
        or manifest.get("version") != 1
        or manifest.get("elasticsearch") != base
    ):
        raise ValueError("Manifest kind/version/endpoint mismatch")
    query = build_query(
        manifest["source_ips"],
        manifest["start"],
        manifest["end"],
        manifest["ingested_until"],
    )
    if manifest.get("query") != query:
        raise ValueError(
            "Manifest query differs from its bounded source/time constraints"
        )
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}", manifest["run_id"]):
        raise ValueError("Invalid run ID")
    records = manifest["records"]
    if not 0 < len(records) <= 5000 or manifest["count"] != len(records):
        raise ValueError("Invalid manifest count")
    identities = set()
    for row in records:
        if not any(row["index"].startswith(".ds-" + name + "-") for name in INDICES):
            raise ValueError("Record is outside the reviewed backing indices")
        if (
            type(row["seq_no"]) is not int
            or row["seq_no"] < 0
            or type(row["primary_term"]) is not int
            or row["primary_term"] < 1
        ):
            raise ValueError("Missing optimistic concurrency identity")
        key = (row["index"], row["id"])
        if key in identities:
            raise ValueError("Duplicate document ID in manifest")
        identities.add(key)
        context = row["context"]
        if (
            get(context, "source.ip") not in manifest["source_ips"]
            or get(context, "event.dataset") not in DATASETS
            or get(context, "framework.version") != "1.0.0"
            or get(context, "framework.upstream_ref") != REF
        ):
            raise ValueError(
                "Record context is outside the reviewed source/framework scope"
            )
        if not stamp(manifest["start"]) <= stamp(context["@timestamp"]) <= stamp(
            manifest["end"]
        ) or not stamp(manifest["start"]) <= stamp(
            get(context, "event.ingested")
        ) <= stamp(
            manifest["ingested_until"]
        ):
            raise ValueError("Record clock is outside the reviewed interval")
        old = get(context, "labels.validation_run_id")
        if old is not None and old != manifest["run_id"]:
            raise ValueError("Record already belongs to another validation run")


def ensure_label_mapping(client, index):
    path = "/" + urllib.parse.quote(index, safe="") + "/_mapping"
    mapping = client.request("GET", path)[index]["mappings"].get("properties", {})
    labels = mapping.get("labels")
    if labels and labels.get("type") == "flattened":
        return
    if labels and (
        labels.get("type", "object") != "object" or labels.get("enabled") is False
    ):
        raise ValueError("Existing labels mapping is incompatible; it was not changed")
    field = (labels or {}).get("properties", {}).get("validation_run_id")
    if field:
        if field.get("type") != "keyword":
            raise ValueError(
                "Existing validation_run_id mapping is incompatible; it was not changed"
            )
        return
    client.request(
        "PUT",
        path,
        {
            "properties": {
                "labels": {"properties": {"validation_run_id": {"type": "keyword"}}}
            }
        },
    )


SCRIPT = """if (ctx._source.labels == null) { ctx._source.labels = [:]; }
if (ctx._source.labels.validation_run_id != null && ctx._source.labels.validation_run_id != params.run) { throw new IllegalArgumentException('different validation run'); }
if (ctx._source.tags == null) { ctx._source.tags = []; }
if (ctx._source.tags instanceof String) { ctx._source.tags = [ctx._source.tags]; }
if (!ctx._source.tags.contains('deployment_verification')) { ctx._source.tags.add('deployment_verification'); }
ctx._source.labels.validation_run_id = params.run;"""


def apply_manifest(client, manifest):
    validate_manifest(manifest, client.base)
    for index in sorted({row["index"] for row in manifest["records"]}):
        ensure_label_mapping(client, index)
    lines = []
    for row in manifest["records"]:
        lines.append(
            json.dumps(
                {
                    "update": {
                        "_index": row["index"],
                        "_id": row["id"],
                        "if_seq_no": row["seq_no"],
                        "if_primary_term": row["primary_term"],
                    }
                }
            )
        )
        lines.append(
            json.dumps(
                {"script": {"source": SCRIPT, "params": {"run": manifest["run_id"]}}}
            )
        )
    response = client.request(
        "POST", "/_bulk?refresh=wait_for", "\n".join(lines) + "\n", ndjson=True
    )
    errors = [
        {
            "index": item["update"].get("_index"),
            "id": item["update"].get("_id"),
            "status": item["update"].get("status"),
            "type": item["update"].get("error", {}).get("type"),
        }
        for item in response.get("items", [])
        if item["update"].get("status", 500) >= 300
    ]
    checked = client.request(
        "POST",
        "/_mget",
        {
            "docs": [
                {
                    "_index": row["index"],
                    "_id": row["id"],
                    "_source": ["tags", "labels.validation_run_id"],
                }
                for row in manifest["records"]
            ]
        },
    )
    verified = sum(
        item.get("found", False)
        and get(item.get("_source", {}), "labels.validation_run_id")
        == manifest["run_id"]
        and "deployment_verification" in item.get("_source", {}).get("tags", [])
        for item in checked.get("docs", [])
    )
    return {
        "run_id": manifest["run_id"],
        "requested": manifest["count"],
        "succeeded": len(response.get("items", [])) - len(errors),
        "verified": verified,
        "errors": errors,
        "passed": not response.get("errors", True)
        and not errors
        and len(response.get("items", [])) == manifest["count"]
        and verified == manifest["count"],
        "journals_modified": False,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--elasticsearch", required=True)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--capture", action="store_true")
    mode.add_argument("--apply-manifest", type=Path)
    parser.add_argument("--source-ip", action="append", default=[])
    parser.add_argument("--run-id")
    parser.add_argument("--start")
    parser.add_argument("--end")
    parser.add_argument("--ingested-until")
    parser.add_argument("--limit", type=int, default=2000)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    client = Elasticsearch(args.elasticsearch)
    if args.capture:
        if not all(
            (args.run_id, args.start, args.end, args.ingested_until, args.source_ip)
        ):
            parser.error("Capture requires run ID, source IPs and all three bounds")
        result = capture(
            client,
            args.run_id,
            args.source_ip,
            args.start,
            args.end,
            args.ingested_until,
            args.limit,
        )
    else:
        result = apply_manifest(
            client, json.loads(args.apply_manifest.read_text(encoding="utf-8"))
        )
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    print(
        json.dumps(
            {
                key: value
                for key, value in result.items()
                if key not in {"records", "query"}
            }
        )
    )
    return 0 if result.get("passed", True) else 1


if __name__ == "__main__":
    raise SystemExit(main())
