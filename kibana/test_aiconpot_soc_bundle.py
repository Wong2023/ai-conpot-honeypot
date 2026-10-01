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


if __name__ == "__main__":
    unittest.main()
