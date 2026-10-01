"""Structural checks for the standalone AiConpot SOC saved-object export."""

import json
import unittest
from pathlib import Path

from kibana.import_dashboards import OBSOLETE_SAVED_OBJECTS

BUNDLE = Path(__file__).parent / "dashboards" / "aiconpot_soc.ndjson"
OTHER_BUNDLES = (
    Path(__file__).parent / "dashboards" / "original_conpot_soc.ndjson",
    Path(__file__).parent / "dashboards" / "comparative_benchmark.ndjson",
)


class TestAiConpotSocBundle(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.objects = [
            json.loads(line) for line in BUNDLE.read_text(encoding="utf-8").splitlines()
        ]
        cls.by_key = {(obj["type"], obj["id"]): obj for obj in cls.objects}

    def test_saved_objects_have_unique_ids_and_resolved_references(self):
        self.assertEqual(len(self.objects), 13)
        self.assertEqual(len(self.objects), len(self.by_key))
        other_objects = {
            (obj["type"], obj["id"])
            for bundle in OTHER_BUNDLES
            for line in bundle.read_text(encoding="utf-8").splitlines()
            if line
            for obj in (json.loads(line),)
        }
        self.assertFalse(other_objects.intersection(self.by_key))
        for obj in self.objects:
            for ref in obj.get("references", []):
                self.assertIn((ref["type"], ref["id"]), self.by_key)

    def test_dashboard_is_eight_panels_with_its_own_data_views(self):
        dashboard = self.by_key[("dashboard", "conpot-dashboard-aiconpot-soc")]
        panels = json.loads(dashboard["attributes"]["panelsJSON"])
        self.assertEqual(len(panels), 8)
        self.assertEqual(
            {obj["id"] for obj in self.objects if obj["type"] == "index-pattern"},
            {"aiconpot-events-view", "aiconpot-telemetry-view"},
        )
        controls = json.loads(
            dashboard["attributes"]["controlGroupInput"]["panelsJSON"]
        )
        self.assertEqual(
            {panel["explicitInput"]["dataViewId"] for panel in controls.values()},
            {"aiconpot-events-view"},
        )

    def test_summary_counts_are_labelled_as_request_rows(self):
        for object_id in ("ai-top-attackers", "ai-targeted-services", "ai-ics-targets"):
            obj = self.by_key[("visualization", object_id)]
            state = json.loads(obj["attributes"]["visState"])
            self.assertEqual(state["aggs"][0]["params"]["customLabel"], "Request rows")

    def test_cleanup_never_targets_a_current_saved_object(self):
        current_objects = set(self.by_key)
        for bundle in OTHER_BUNDLES:
            current_objects.update(
                (obj["type"], obj["id"])
                for line in bundle.read_text(encoding="utf-8").splitlines()
                if line
                for obj in (json.loads(line),)
            )
        self.assertFalse(current_objects.intersection(OBSOLETE_SAVED_OBJECTS))

    def test_direct_benchmark_charts_include_runtime_condition(self):
        objects = [
            json.loads(line)
            for line in OTHER_BUNDLES[1].read_text(encoding="utf-8").splitlines()
            if line
        ]
        view = next(obj for obj in objects if obj["id"] == "conpot-benchmarks-view")
        condition = json.loads(view["attributes"]["runtimeFieldMap"])[
            "benchmark.condition"
        ]
        checked = 0
        for obj in objects:
            if obj["type"] != "visualization":
                continue
            state = json.loads(obj["attributes"]["visState"])
            if state["type"] != "vega":
                continue
            spec = json.loads(state["params"]["spec"])
            for dataset in spec.get("data", []):
                body = dataset.get("url", {}).get("body", {})
                if "benchmark.condition" not in json.dumps(body.get("aggs", {})):
                    continue
                # Direct Vega searches bypass data-view runtime fields.
                self.assertEqual(
                    body.get("runtime_mappings", {}).get("benchmark.condition"),
                    condition,
                    obj["id"],
                )
                checked += 1
        self.assertEqual(checked, 6)

    def test_all_bundles_resolve_every_panel_and_dependency(self):
        for bundle, object_count, panel_count in (
            (BUNDLE, 13, 8),
            (OTHER_BUNDLES[0], 14, 12),
            (OTHER_BUNDLES[1], 17, 15),
        ):
            with self.subTest(bundle=bundle.name):
                objects = [
                    json.loads(line)
                    for line in bundle.read_text(encoding="utf-8").splitlines()
                    if line
                ]
                keys = {(obj["type"], obj["id"]) for obj in objects}
                self.assertEqual(len(objects), object_count)
                self.assertEqual(len(keys), object_count)
                dashboards = [obj for obj in objects if obj["type"] == "dashboard"]
                self.assertEqual(len(dashboards), 1)
                dashboard = dashboards[0]
                panels = json.loads(dashboard["attributes"]["panelsJSON"])
                self.assertEqual(len(panels), panel_count)
                references = {ref["name"] for ref in dashboard["references"]}
                for panel in panels:
                    self.assertIn(panel["panelRefName"], references)
                for obj in objects:
                    for ref in obj.get("references", []):
                        self.assertIn((ref["type"], ref["id"]), keys)


if __name__ == "__main__":
    unittest.main()
