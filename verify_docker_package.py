#!/usr/bin/env python3
"""Read-only verification of the installed dashboard suite and isolated streams."""

import argparse
import json
from pathlib import Path
import urllib.request

ROOT = Path(__file__).resolve().parent
EXPECTED = {
    "aiconpot_soc.ndjson": ("conpot-dashboard-aiconpot-soc", 8),
    "original_conpot_soc.ndjson": ("conpot-dashboard-original-soc", 12),
    "comparative_benchmark.ndjson": ("conpot-dashboard-comparative-benchmark", 15),
}


def request(base, path, body=None):
    encoded = None if body is None else json.dumps(body).encode()
    req = urllib.request.Request(
        base.rstrip("/") + path,
        data=encoded,
        headers={"Content-Type": "application/json", "kbn-xsrf": "verification"},
    )
    with urllib.request.urlopen(req, timeout=30) as response:
        return json.load(response)


def verify(args):
    expected_objects = {}
    for filename, (dashboard_id, panel_count) in EXPECTED.items():
        path = ROOT / "kibana" / "dashboards" / filename
        objects = [
            json.loads(line)
            for line in path.read_text(encoding="utf-8").splitlines()
            if line
        ]
        for obj in objects:
            key = (obj["type"], obj["id"])
            assert key not in expected_objects, f"Duplicate saved object: {key}"
            expected_objects[key] = obj
        dashboard = expected_objects[("dashboard", dashboard_id)]
        assert len(json.loads(dashboard["attributes"]["panelsJSON"])) == panel_count

    installed = request(
        args.kibana_url,
        "/api/saved_objects/_bulk_get",
        [{"type": kind, "id": object_id} for kind, object_id in expected_objects],
    )["saved_objects"]
    assert {(obj["type"], obj["id"]) for obj in installed} == set(
        expected_objects
    ), "Incomplete saved-object verification response"
    for obj in installed:
        key = (obj["type"], obj["id"])
        assert "error" not in obj, f"Missing saved object: {key}"
        expected = expected_objects[key]
        for attribute, value in expected.get("attributes", {}).items():
            assert (
                obj["attributes"].get(attribute) == value
            ), f"Changed saved-object attribute: {key} / {attribute}"
        assert obj.get("references", []) == expected.get(
            "references", []
        ), f"Changed references: {key}"
        if obj["type"] == "dashboard":
            assert obj["attributes"]["title"] == expected["attributes"]["title"]
            assert json.loads(obj["attributes"]["panelsJSON"]) == json.loads(
                expected["attributes"]["panelsJSON"]
            )
        elif obj["type"] == "index-pattern":
            assert (
                obj["attributes"]["title"] == expected["attributes"]["title"]
            ), f"Incorrect source: {key}"
    print(
        f"PASS: {len(installed)} saved objects, three dashboards, all panel references and data views."
    )

    for stream, variant in (
        ("logs-aiconpot.security-*", "ai"),
        ("metrics-aiconpot.telemetry-*", "ai"),
        ("logs-conpot.original-*", "original"),
    ):
        result = request(
            args.es_url,
            f"/{stream}/_search?allow_no_indices=true",
            {
                "size": 0,
                "track_total_hits": True,
                "aggs": {
                    "wrong_source": {
                        "filter": {
                            "bool": {
                                "must_not": [{"term": {"deployment.variant": variant}}]
                            }
                        }
                    }
                },
            },
        )
        total = result["hits"]["total"]["value"]
        wrong_source = (
            result.get("aggregations", {}).get("wrong_source", {}).get("doc_count", 0)
        )
        assert wrong_source == 0, f"Mixed sources: {stream}"
        assert total > 0 or not args.require_events, f"No events: {stream}"
        print(f"PASS: {stream}: {total} records, only variant={variant}.")

    if args.require_benchmark:
        result = request(
            args.es_url,
            "/metrics-conpot.benchmark-*/_search",
            {
                "size": 0,
                "query": {"term": {"benchmark.synthetic": False}},
                "aggs": {"variants": {"terms": {"field": "deployment.variant"}}},
            },
        )
        variants = {
            bucket["key"] for bucket in result["aggregations"]["variants"]["buckets"]
        }
        assert variants == {"ai", "original"}, "Missing real paired benchmark results"
        print("PASS: measured benchmark summaries from both variants.")

        # Vega searches go straight to Elasticsearch, bypassing data-view
        # runtime fields. Exercise their real aggregations, not just imports.
        checked = 0
        for obj in expected_objects.values():
            if obj["type"] != "visualization" or not obj["id"].startswith("bench-"):
                continue
            state = json.loads(obj["attributes"]["visState"])
            if state["type"] != "vega":
                continue
            for dataset in json.loads(state["params"]["spec"]).get("data", []):
                url = dataset.get("url", {})
                body = url.get("body", {})
                if "conditions" not in body.get("aggs", {}):
                    continue
                # Resolve the dashboard context to real measured records for
                # this read-only check; keep the chart's exact aggregations.
                result = request(
                    args.es_url,
                    f"/{url['index']}/_search",
                    {
                        "size": 0,
                        "query": {"term": {"benchmark.synthetic": False}},
                        "aggs": body["aggs"],
                        "runtime_mappings": body.get("runtime_mappings", {}),
                    },
                )
                buckets = result["aggregations"]["conditions"]["buckets"]
                assert buckets, f"Empty benchmark comparison: {obj['id']}"
                if obj["id"] not in {"bench-cpu-compare", "bench-memory-compare"}:
                    assert any(
                        variant["mean"]["value"] is not None
                        for condition in buckets
                        for variant in condition["variants"]["buckets"]
                    ), f"Missing measured chart values: {obj['id']}"
                checked += 1
        assert checked == 6, "Missing benchmark comparison charts"
        print(
            "PASS: all six benchmark comparison aggregations execute with real conditions."
        )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--es-url", default="http://localhost:9200")
    parser.add_argument("--kibana-url", default="http://localhost:5601")
    parser.add_argument(
        "--require-events",
        action="store_true",
        help="Require all three SOC/telemetry streams to contain records",
    )
    parser.add_argument(
        "--require-benchmark",
        action="store_true",
        help="Require measured results from both variants",
    )
    args = parser.parse_args()
    verify(args)


if __name__ == "__main__":
    main()
