"""Read-only API audit of the three dashboard bundles and their data views.

Writes an ignored local report; never changes Kibana objects or Elasticsearch data.
"""

import argparse
import json
from datetime import datetime, timezone
from pathlib import Path
from urllib.request import Request, urlopen

try:
    from .import_dashboards import (
        BUNDLED_DASHBOARD_FILENAMES,
        RETIRED_AICONPOT_V2_SAVED_OBJECTS,
    )
except ImportError:
    from import_dashboards import (
        BUNDLED_DASHBOARD_FILENAMES,
        RETIRED_AICONPOT_V2_SAVED_OBJECTS,
    )


def api(base, path, body=None):
    request = Request(
        base.rstrip("/") + path,
        data=None if body is None else json.dumps(body).encode(),
        headers={"Content-Type": "application/json", "kbn-xsrf": "true"},
    )
    with urlopen(request, timeout=30) as response:
        return json.load(response)


def audit(elasticsearch="http://localhost:9200", kibana="http://localhost:5601"):
    expected = {}
    dashboards_dir = Path(__file__).parent / "dashboards"
    for filename in BUNDLED_DASHBOARD_FILENAMES:
        path = dashboards_dir / filename
        assert path.is_file(), f"Missing bundled dashboard source: {path}"
        for line in path.read_text(encoding="utf-8").splitlines():
            obj = json.loads(line)
            expected[(obj["type"], obj["id"])] = obj
    live = {}
    for kind in ("dashboard", "visualization", "search", "index-pattern"):
        result = api(kibana, f"/api/saved_objects/_find?type={kind}&per_page=1000")
        assert result["total"] <= 1000, "Audit pagination required"
        live.update({(obj["type"], obj["id"]): obj for obj in result["saved_objects"]})
    for key, obj in expected.items():
        assert key in live, f"Missing saved object: {key}"
        attrs = live[key]["attributes"]
        for field in ("title", "panelsJSON", "visState", "columns", "runtimeFieldMap"):
            if field not in obj["attributes"]:
                continue
            wanted, actual = obj["attributes"][field], attrs[field]
            if field.endswith("JSON") or field in {"visState", "runtimeFieldMap"}:
                wanted, actual = json.loads(wanted), json.loads(actual)
            assert wanted == actual, f"Source/live mismatch: {key} {field}"
        for reference in obj.get("references", []):
            assert (reference["type"], reference["id"]) in live
    retired_v2 = set(RETIRED_AICONPOT_V2_SAVED_OBJECTS)
    present_v2 = retired_v2.intersection(live)
    assert not present_v2, (
        f"Retired AiConpot SOC V2 objects remain: {sorted(present_v2)}"
    )
    dashboards = {
        obj["id"]: len(json.loads(obj["attributes"]["panelsJSON"]))
        for obj in live.values()
        if obj["type"] == "dashboard"
    }
    assert set(dashboards) == {
        "conpot-dashboard-original-soc",
        "conpot-dashboard-aiconpot-soc",
        "conpot-dashboard-comparative-benchmark",
    }, dashboards
    report = {
        "checked_at": datetime.now(timezone.utc).isoformat(),
        "saved_objects": len(expected),
        "dashboards": dashboards,
        "views": {},
    }
    for (kind, object_id), obj in expected.items():
        if kind != "index-pattern":
            continue
        pattern = obj["attributes"]["title"]
        runtime_fields = json.loads(obj["attributes"].get("runtimeFieldMap", "{}"))
        runtime_mappings = {
            field: {
                "type": definition["type"],
                "script": definition.get("script", {}),
            }
            for field, definition in runtime_fields.items()
        }
        caps = api(
            elasticsearch,
            f"/{pattern}/_field_caps?fields=*",
            {"runtime_mappings": runtime_mappings},
        )["fields"]
        fields = {
            field: sorted(t for t in types if t != "unmapped")
            for field, types in caps.items()
            if not field.startswith("_")
            and not set(types).issubset({"object", "nested", "unmapped"})
        }
        conflicts = {field: types for field, types in fields.items() if len(types) > 1}
        assert not conflicts, f"Mapping conflicts in {object_id}: {conflicts}"
        response = api(
            elasticsearch,
            f"/{pattern}/_search",
            {
                "size": 0,
                "runtime_mappings": runtime_mappings,
                "aggs": {
                    "presence": {
                        "filters": {
                            "filters": {
                                field: {"exists": {"field": field}} for field in fields
                            }
                        }
                    }
                },
            },
        )
        assert response["_shards"]["failed"] == 0 and not response["timed_out"]
        buckets = response["aggregations"]["presence"]["buckets"]
        report["views"][object_id] = {
            "pattern": pattern,
            "conflicts": conflicts,
            "populated_fields": sum(
                bucket["doc_count"] > 0 for bucket in buckets.values()
            ),
            "empty_fields": sum(
                bucket["doc_count"] == 0 for bucket in buckets.values()
            ),
            "fields": {
                field: {"types": types, "documents": buckets[field]["doc_count"]}
                for field, types in fields.items()
            },
        }
    response = api(
        elasticsearch,
        "/logs-conpot.security-*,metrics-aiconpot.telemetry-*,metrics-conpot.benchmark-*,metrics-conpot.benchmark_samples-*/_search",
        {
            "size": 0,
            "query": {"range": {"@timestamp": {"gte": "now-1h"}}},
            "aggs": {
                "parse_failures": {"filter": {"term": {"tags": "_jsonparsefailure"}}},
                "latest": {"max": {"field": "@timestamp"}},
                "datasets": {"terms": {"field": "event.dataset", "size": 10}},
            },
        },
    )
    assert response["_shards"]["failed"] == 0 and not response["timed_out"]
    assert response["aggregations"]["parse_failures"]["doc_count"] == 0
    report["recent_ingestion"] = response["aggregations"]
    report["cluster"] = api(elasticsearch, "/_cluster/health")
    assert report["cluster"]["status"] == "green"
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--output", default="data/benchmark/dashboard-review-audit.json"
    )
    args = parser.parse_args()
    result = audit()
    path = Path(args.output)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(result, indent=2), encoding="utf-8")
    print(
        f"PASS: {result['saved_objects']} saved objects; dashboard panels: {result['dashboards']}"
    )
    for view, details in result["views"].items():
        print(
            f"{view}: {details['populated_fields']} populated / {details['empty_fields']} empty fields; no mapping conflicts"
        )
    print(f"Green cluster; no recent parse failures. Detailed field audit: {path}")
