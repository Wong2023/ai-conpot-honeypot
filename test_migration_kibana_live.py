"""Read-only verification of imported migration dashboards and their data views."""

import argparse
import json
from pathlib import Path
import urllib.request

ROOT = Path(__file__).resolve().parent


def request(base, path, body=None):
    req = urllib.request.Request(
        base.rstrip("/") + path,
        data=None if body is None else json.dumps(body).encode(),
        headers={
            "Content-Type": "application/json",
            "kbn-xsrf": "migration-validation",
        },
    )
    with urllib.request.urlopen(req, timeout=30) as response:
        return json.load(response)


def verify(kibana, elasticsearch):
    objects = [
        json.loads(line)
        for path in (ROOT / "kibana/dashboards").glob("*.ndjson")
        for line in path.read_text(encoding="utf-8").splitlines()
        if line
    ]
    views = []
    dashboards = []
    for expected in objects:
        obj = request(
            kibana, "/api/saved_objects/" + expected["type"] + "/" + expected["id"]
        )
        if (
            obj["id"] != expected["id"]
            or obj["attributes"]["title"] != expected["attributes"]["title"]
        ):
            raise AssertionError(
                "Imported object identity/title differs: " + expected["id"]
            )
        if obj["type"] == "dashboard":
            dashboards.append({"id": obj["id"], "title": obj["attributes"]["title"]})
        if obj["type"] != "index-pattern":
            continue
        attributes = obj["attributes"]
        runtime = json.loads(attributes.get("runtimeFieldMap", "{}"))
        query = {
            "size": 3,
            "track_total_hits": True,
            "runtime_mappings": runtime,
            "fields": list(runtime),
            "_source": False,
            "sort": [{"@timestamp": {"order": "desc", "unmapped_type": "date"}}],
        }
        if "benchmark.framework_release" in runtime:
            query["aggs"] = {
                "releases": {"terms": {"field": "benchmark.framework_release"}}
            }
        response = request(
            elasticsearch,
            "/" + attributes["title"] + "/_search?ignore_unavailable=true",
            query,
        )
        if response.get("timed_out") or response["_shards"]["failed"]:
            raise AssertionError("Data-view query failed: " + obj["id"])
        result = {
            "id": obj["id"],
            "documents": response["hits"]["total"]["value"],
            "runtime_fields": list(runtime),
            "failed_shards": response["_shards"]["failed"],
        }
        if "aggregations" in response:
            releases = [
                row["key"] for row in response["aggregations"]["releases"]["buckets"]
            ]
            if not {"0.6.0", "1.0.0"}.issubset(releases):
                raise AssertionError(
                    "Mixed fixture framework versions are not separately queryable"
                )
            result["framework_releases"] = releases
        views.append(result)
    return {
        "status": "pass",
        "saved_objects": len(objects),
        "dashboards": dashboards,
        "data_views": views,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--kibana", required=True)
    parser.add_argument("--elasticsearch", required=True)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    result = verify(args.kibana, args.elasticsearch)
    payload = json.dumps(result, indent=2)
    if args.output:
        args.output.write_text(payload + "\n", encoding="utf-8")
    print(payload)
