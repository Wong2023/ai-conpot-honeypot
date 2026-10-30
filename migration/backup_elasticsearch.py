"""Private ELK evidence, explicit snapshots and read-only history verification.

No services are stopped by this helper. Capture while writers are stopped and
Logstash is drained; stop Kibana after its export. Snapshot mode requires an
explicit operator assertion plus unchanged counts and configured path.repo.
Never use a raw Elasticsearch volume copy as a restorable cluster backup.
"""

import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path, PurePosixPath
import re
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid

LOCATION = "/migration-snapshots/repository"
REPOSITORY = "aiconpot-migration-backup"


def now():
    return datetime.now(timezone.utc).isoformat()


def quote(value):
    return urllib.parse.quote(value, safe="")


class API:
    def __init__(self, endpoint):
        parsed = urllib.parse.urlsplit(endpoint)
        if (
            parsed.scheme not in {"http", "https"}
            or not parsed.hostname
            or parsed.username
            or parsed.password
            or parsed.query
            or parsed.fragment
        ):
            raise ValueError(
                "Use an explicit HTTP(S) endpoint without credentials/query"
            )
        self.base = endpoint.rstrip("/")
        self.opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def request(self, method, path, body=None, raw=False):
        request = urllib.request.Request(
            self.base + path,
            method=method,
            data=None if body is None else json.dumps(body).encode(),
            headers={
                "Content-Type": "application/json",
                "kbn-xsrf": "migration-backup",
            },
        )
        with self.opener.open(request, timeout=45) as response:
            payload = response.read()
        return payload if raw else json.loads(payload)


def save(path, value):
    # The output directory must be a new private location, outside tracked source.
    path.write_text(json.dumps(value, indent=2) + "\n", encoding="utf-8")


def complete(response):
    shards = response.get("_shards", {})
    if (
        response.get("timed_out")
        or shards.get("failed", 0)
        or not shards.get("total")
        or shards.get("successful") != shards.get("total")
    ):
        raise ValueError("An index query timed out or did not reach all shards")


def inspect_index(es, index, samples=3):
    result = es.request(
        "POST",
        "/" + quote(index) + "/_search",
        {
            "size": samples,
            "track_total_hits": True,
            "_source": False,
            "sort": ["_doc"],
            "query": {"match_all": {}},
        },
    )
    complete(result)
    total = result["hits"]["total"]
    if total.get("relation") != "eq":
        raise ValueError("An index count is not exact")
    hits = result["hits"]["hits"]
    if total["value"] and not hits:
        raise ValueError("Nonempty index did not return a known document ID")
    if any(hit.get("_index") != index for hit in hits):
        raise ValueError("Search resolved outside the expected physical index")
    return {
        "index": index,
        "count": total["value"],
        "known_ids": [hit["_id"] for hit in hits],
    }


def cluster(es):
    result = es.request("GET", "/")
    return {"uuid": result["cluster_uuid"], "version": result["version"]["number"]}


def capture(es, kibana, output):
    identity = cluster(es)
    indices = es.request(
        "GET", "/_cat/indices?format=json&expand_wildcards=all&h=index,uuid,status"
    )
    inventory = sorted(indices, key=lambda row: row["index"])
    # System contents are captured by snapshot feature states. Query all regular
    # indices, including hidden data-stream backing indices, for history evidence.
    data_indices = [
        row
        for row in inventory
        if not row["index"].startswith(".")
        or row["index"].startswith(".ds-")
        and not row["index"].startswith(".ds-.")
    ]
    if not data_indices:
        raise ValueError("No data indices were found")
    records = []
    for row in data_indices:
        if row["status"] != "open":
            raise ValueError("A data index is closed and cannot be checked")
        records.append({**inspect_index(es, row["index"]), "uuid": row["uuid"]})
    export = kibana.request(
        "POST",
        "/api/saved_objects/_export",
        {"type": "*", "includeReferencesDeep": True, "excludeExportDetails": False},
        raw=True,
    )
    lines = [
        json.loads(line) for line in export.decode("utf-8").splitlines() if line.strip()
    ]
    details = [row for row in lines if "exportedCount" in row]
    objects = [row for row in lines if "type" in row and "id" in row]
    if (
        len(details) != 1
        or details[0].get("missingRefCount") != 0
        or details[0].get("missingReferences", [])
        or details[0]["exportedCount"] != len(objects)
        or len(objects) != len(lines) - 1
    ):
        raise ValueError("Kibana export is incomplete or contains missing references")
    export_path = output / "kibana-saved-objects.ndjson"
    export_path.write_bytes(export)
    result = {
        "captured_at": now(),
        "elasticsearch": es.base,
        "kibana": kibana.base,
        "cluster": identity,
        "inventory": inventory,
        "indices": records,
        "kibana_export": {
            "file": export_path.name,
            "bytes": len(export),
            "sha256": hashlib.sha256(export).hexdigest(),
            "count": len(objects),
            "include_references_deep": True,
        },
        "read_only": True,
        "passed": True,
    }
    save(output / "history-baseline.json", result)
    return result


def verify_history(es, baseline, exact=False):
    if es.base != baseline["elasticsearch"] or cluster(es) != baseline["cluster"]:
        raise ValueError("Baseline endpoint/cluster/version does not match")
    current = es.request(
        "GET", "/_cat/indices?format=json&expand_wildcards=all&h=index,uuid,status"
    )
    by_name = {row["index"]: row for row in current}
    rows = []
    problems = []
    for old in baseline["indices"]:
        name = old["index"]
        record = {"index": name, "baseline_count": old["count"]}
        if name not in by_name or by_name[name]["uuid"] != old["uuid"]:
            problems.append(
                {"index": name, "reason": "missing/replaced physical index"}
            )
            rows.append(record)
            continue
        present = inspect_index(es, name)
        record["current_count"] = present["count"]
        if (
            present["count"] < old["count"]
            or exact
            and present["count"] != old["count"]
        ):
            problems.append({"index": name, "reason": "document count changed"})
        ids = old["known_ids"]
        if ids:
            response = es.request(
                "POST", "/" + quote(name) + "/_mget?_source=false", {"ids": ids}
            )
            docs = response.get("docs", [])
            found = {
                doc.get("_id")
                for doc in docs
                if doc.get("found") and doc.get("_index") == name
            }
            record["known_ids_verified"] = len(found.intersection(ids))
            if len(docs) != len(ids) or not set(ids).issubset(found):
                problems.append(
                    {"index": name, "reason": "known document is unavailable"}
                )
        rows.append(record)
    return {
        "checked_at": now(),
        "exact_counts_required": exact,
        "indices": rows,
        "errors": problems,
        "read_only": True,
        "passed": not problems,
    }


def require_snapshot_config(es):
    response = es.request(
        "GET",
        "/_nodes/settings?filter_path=nodes.*.roles,nodes.*.settings.path.repo",
    )
    relevant = [
        node
        for node in response.get("nodes", {}).values()
        if any(
            role == "master" or role.startswith("data")
            for role in node.get("roles", [])
        )
    ]
    if not relevant:
        raise ValueError("No master/data node repository configuration was returned")
    for node in relevant:
        settings = node.get("settings", {})
        paths = settings.get("path.repo", settings.get("path", {}).get("repo", []))
        if isinstance(paths, str):
            paths = [paths]
        if not any(
            PurePosixPath(LOCATION).is_relative_to(PurePosixPath(path))
            for path in paths
        ):
            raise ValueError("path.repo does not permit the fixed snapshot location")


def snapshot_result(snapshot, baseline, expected_name):
    errors = []
    if snapshot.get("snapshot") != expected_name or snapshot.get("state") != "SUCCESS":
        errors.append("Snapshot name/state is not the requested SUCCESS result")
    shards = snapshot.get("shards", {})
    if (
        shards.get("failed") != 0
        or snapshot.get("failures")
        or shards.get("total", 0) != shards.get("successful", -1)
    ):
        errors.append("Snapshot has failed/incomplete shards")
    if snapshot.get("include_global_state") is not True:
        errors.append("Global state is absent")
    missing = sorted(
        {row["index"] for row in baseline["inventory"]}
        - set(snapshot.get("indices", []))
    )
    if missing:
        errors.append("Snapshot is missing baseline indices")
    if any(row["index"].startswith(".kibana") for row in baseline["inventory"]):
        if "kibana" not in {
            row["feature_name"] for row in snapshot.get("feature_states", [])
        }:
            errors.append("Kibana feature state is absent")
    return {
        "snapshot": snapshot,
        "missing_indices": missing,
        "errors": errors,
        "passed": not errors,
    }


def poll_snapshot(es, name, baseline, output, timeout=900):
    deadline = time.monotonic() + timeout
    while True:
        result = es.request("GET", f"/_snapshot/{REPOSITORY}/{quote(name)}")
        entries = result.get("snapshots", [])
        if len(entries) != 1:
            raise ValueError("Snapshot lookup did not return exactly one result")
        state = entries[0].get("state")
        save(output / "snapshot-progress.json", result)
        if state not in {"IN_PROGRESS", "STARTED"}:
            checked = snapshot_result(entries[0], baseline, name)
            checked.update(
                {"checked_at": now(), "repository": REPOSITORY, "location": LOCATION}
            )
            save(output / "snapshot-result.json", checked)
            return checked
        if time.monotonic() >= deadline:
            raise TimeoutError(
                "Snapshot continues; use --check-snapshot with the recorded name"
            )
        time.sleep(5)


def take_snapshot(es, baseline, output, writers_stopped):
    if not writers_stopped:
        raise ValueError("Snapshot requires the explicit --writers-stopped assertion")
    unchanged = verify_history(es, baseline, exact=True)
    save(output / "history-before-snapshot.json", unchanged)
    if not unchanged["passed"]:
        raise ValueError("Data changed since the stopped-writer baseline")
    require_snapshot_config(es)
    try:
        repository = es.request("GET", f"/_snapshot/{REPOSITORY}")
    except urllib.error.HTTPError as exc:
        if exc.code != 404:
            raise
        repository = None
    definition = {"type": "fs", "settings": {"location": LOCATION, "compress": True}}
    if repository is None:
        acknowledgement = es.request("PUT", f"/_snapshot/{REPOSITORY}", definition)
        if not acknowledgement.get("acknowledged"):
            raise ValueError("Repository registration was not acknowledged")
    else:
        existing = repository.get(REPOSITORY, {})
        settings = existing.get("settings", {})
        if (
            existing.get("type") != "fs"
            or settings.get("location") != LOCATION
            or str(settings.get("readonly", False)).lower() != "false"
        ):
            raise ValueError("Existing repository differs; it will not be overwritten")
    verified = es.request("POST", f"/_snapshot/{REPOSITORY}/_verify")
    if not verified.get("nodes"):
        raise ValueError("Repository verification returned no nodes")
    save(
        output / "repository.json",
        {"name": REPOSITORY, "definition": definition, "verification": verified},
    )
    name = (
        "pre-conpot1-"
        + datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
        + "-"
        + uuid.uuid4().hex[:8]
    )
    body = {
        "indices": [],
        "include_global_state": True,
        "ignore_unavailable": False,
        "partial": False,
        "metadata": {"purpose": "Conpot 1.0 migration rollback"},
    }
    # Omitted feature_states + include_global_state=true includes every feature.
    # Persist intent before submitting: an unknown HTTP outcome must not create a
    # replacement snapshot; --check-snapshot safely recovers the named result.
    save(
        output / "snapshot-request.json",
        {
            "created_at": now(),
            "repository": REPOSITORY,
            "snapshot": name,
            "location": LOCATION,
            "body": body,
            "operator_writers_stopped": True,
        },
    )
    accepted = es.request(
        "PUT", f"/_snapshot/{REPOSITORY}/{name}?wait_for_completion=false", body
    )
    if not accepted.get("accepted"):
        raise ValueError("Snapshot creation was not accepted")
    return poll_snapshot(es, name, baseline, output)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--elasticsearch", required=True)
    parser.add_argument("--kibana")
    actions = parser.add_mutually_exclusive_group(required=True)
    actions.add_argument("--capture", action="store_true")
    actions.add_argument("--snapshot", action="store_true")
    actions.add_argument("--verify-history", action="store_true")
    actions.add_argument("--check-snapshot", metavar="NAME")
    parser.add_argument("--baseline", type=Path)
    parser.add_argument("--writers-stopped", action="store_true")
    parser.add_argument("--output-directory", type=Path, required=True)
    args = parser.parse_args()
    if args.capture and not args.kibana or not args.capture and not args.baseline:
        parser.error("Capture requires --kibana; all other actions require --baseline")
    if args.check_snapshot and not re.fullmatch(
        r"pre-conpot1-[a-z0-9-]+", args.check_snapshot
    ):
        parser.error("Use the exact recorded migration snapshot name")
    args.output_directory.mkdir(parents=True, exist_ok=False)
    try:
        es = API(args.elasticsearch)
        if args.capture:
            result = capture(es, API(args.kibana), args.output_directory)
        else:
            baseline = json.loads(args.baseline.read_text(encoding="utf-8"))
            if not baseline.get("passed") or not baseline.get("indices"):
                raise ValueError("A completed, nonempty baseline is required")
            if args.snapshot:
                result = take_snapshot(
                    es, baseline, args.output_directory, args.writers_stopped
                )
            elif args.check_snapshot:
                if (
                    es.base != baseline["elasticsearch"]
                    or cluster(es) != baseline["cluster"]
                ):
                    raise ValueError(
                        "Snapshot check endpoint/cluster does not match baseline"
                    )
                result = poll_snapshot(
                    es, args.check_snapshot, baseline, args.output_directory
                )
            else:
                result = verify_history(es, baseline)
                save(args.output_directory / "history-verification.json", result)
        print(
            json.dumps(
                {
                    "passed": result["passed"],
                    "output_directory": str(args.output_directory),
                }
            )
        )
        return 0 if result["passed"] else 1
    except (OSError, ValueError, KeyError, TypeError) as exc:
        # Never echo a server response or exported object that could contain data.
        error = {"failed_at": now(), "passed": False, "error_type": type(exc).__name__}
        if isinstance(exc, urllib.error.HTTPError):
            error["http_status"] = exc.code
        elif isinstance(exc, ValueError):
            error["reason"] = str(exc)
        save(args.output_directory / "failure.json", error)
        print(json.dumps(error))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
