"""Backup orchestration is explicit, complete and safe to inspect after failure."""

from copy import deepcopy
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import urllib.error

from migration.backup_elasticsearch import (
    LOCATION,
    REPOSITORY,
    capture,
    require_snapshot_config,
    snapshot_result,
    take_snapshot,
    verify_history,
)

INDEX = ".ds-logs-aiconpot.security-default-2026.10.25-000001"
INVENTORY = [
    {"index": INDEX, "uuid": "data-uuid", "status": "open"},
    {"index": ".kibana_8.17.0_001", "uuid": "kibana-uuid", "status": "open"},
]


class FakeAPI:
    base = "http://test.invalid:9200"

    def __init__(self):
        self.calls = []
        self.count = 4
        self.found = True
        self.inventory = deepcopy(INVENTORY)
        self.repository = None
        self.allowed = "/migration-snapshots"
        self.export_missing = False
        self.snapshot_name = None
        self.failed_shards = 0

    def request(self, method, path, body=None, raw=False):
        self.calls.append((method, path, body))
        if path == "/":
            return {"cluster_uuid": "cluster", "version": {"number": "8.17.0"}}
        if path.startswith("/_cat/indices?"):
            return deepcopy(self.inventory)
        if path.endswith("/_search"):
            return {
                "_shards": {"total": 1, "successful": 1, "failed": 0},
                "hits": {
                    "total": {"relation": "eq", "value": self.count},
                    "hits": [{"_index": INDEX, "_id": "known-id"}],
                },
            }
        if path.endswith("/_mget?_source=false"):
            return {"docs": [{"_index": INDEX, "_id": "known-id", "found": self.found}]}
        if path == "/api/saved_objects/_export":
            self.export_body = body
            return (
                json.dumps(
                    {"type": "dashboard", "id": "dashboard-id", "references": []}
                )
                + "\n"
                + json.dumps(
                    {
                        "exportedCount": 1,
                        "missingRefCount": int(self.export_missing),
                        "missingReferences": [],
                    }
                )
                + "\n"
            ).encode()
        if path.startswith("/_nodes/settings?"):
            return {
                "nodes": {
                    "one": {
                        "roles": ["master", "data"],
                        "settings": {"path": {"repo": [self.allowed]}},
                    }
                }
            }
        if path == f"/_snapshot/{REPOSITORY}":
            if method == "GET":
                if self.repository is None:
                    raise urllib.error.HTTPError(
                        self.base + path, 404, "missing", {}, None
                    )
                return {REPOSITORY: self.repository}
            self.repository = deepcopy(body)
            return {"acknowledged": True}
        if path.endswith("/_verify"):
            return {"nodes": {"one": {"name": "node"}}}
        if "?wait_for_completion=false" in path:
            self.snapshot_name = path.split("/")[-1].split("?")[0]
            self.snapshot_body = deepcopy(body)
            return {"accepted": True}
        if path.startswith(f"/_snapshot/{REPOSITORY}/"):
            return {
                "snapshots": [
                    {
                        "snapshot": self.snapshot_name,
                        "state": "SUCCESS",
                        "shards": {
                            "total": 2,
                            "successful": 2 - self.failed_shards,
                            "failed": self.failed_shards,
                        },
                        "failures": [],
                        "include_global_state": True,
                        "indices": [row["index"] for row in INVENTORY],
                        "feature_states": [{"feature_name": "kibana"}],
                    }
                ]
            }
        raise AssertionError((method, path, body))


class ELKBackupTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.output = Path(self.temp.name)
        self.es = FakeAPI()
        self.kibana = FakeAPI()
        self.baseline = capture(self.es, self.kibana, self.output)
        self.es.calls.clear()

    def test_capture_has_exact_counts_known_ids_and_complete_export(self):
        self.assertEqual(self.baseline["indices"][0]["count"], 4)
        self.assertEqual(self.baseline["indices"][0]["known_ids"], ["known-id"])
        self.assertEqual(self.baseline["kibana_export"]["count"], 1)
        self.assertTrue(self.kibana.export_body["includeReferencesDeep"])
        self.assertTrue(self.baseline["read_only"])
        self.assertFalse(
            any(method in {"PUT", "DELETE"} for method, _, _ in self.kibana.calls)
        )

    def test_export_missing_reference_fails(self):
        self.kibana.export_missing = True
        with self.assertRaisesRegex(ValueError, "incomplete"):
            capture(self.es, self.kibana, self.output)

    def test_history_allows_growth_but_not_count_loss(self):
        self.es.count = 5
        self.assertTrue(verify_history(self.es, self.baseline)["passed"])
        self.assertFalse(verify_history(self.es, self.baseline, exact=True)["passed"])
        self.es.count = 3
        self.assertFalse(verify_history(self.es, self.baseline)["passed"])
        self.assertFalse(
            any(method in {"PUT", "DELETE"} for method, _, _ in self.es.calls)
        )

    def test_history_rejects_missing_ids_and_replaced_index(self):
        self.es.found = False
        self.assertFalse(verify_history(self.es, self.baseline)["passed"])
        self.es.found = True
        self.es.inventory[0]["uuid"] = "different"
        self.assertFalse(verify_history(self.es, self.baseline)["passed"])

    def test_snapshot_requires_assertion_and_stable_counts_before_mutation(self):
        with self.assertRaisesRegex(ValueError, "writers-stopped"):
            take_snapshot(self.es, self.baseline, self.output, False)
        self.es.count = 5
        with self.assertRaisesRegex(ValueError, "Data changed"):
            take_snapshot(self.es, self.baseline, self.output, True)
        self.assertFalse(any(method == "PUT" for method, _, _ in self.es.calls))

    def test_snapshot_requires_configured_parent_directory(self):
        self.es.allowed = "/migration-snapshots-other"
        with self.assertRaisesRegex(ValueError, "path.repo"):
            require_snapshot_config(self.es)
        self.assertFalse(any(method == "PUT" for method, _, _ in self.es.calls))

    def test_repository_cannot_be_repointed(self):
        self.es.repository = {"type": "fs", "settings": {"location": "/somewhere-else"}}
        with self.assertRaisesRegex(ValueError, "not be overwritten"):
            take_snapshot(self.es, self.baseline, self.output, True)
        self.assertFalse(any(method == "PUT" for method, _, _ in self.es.calls))

    def test_snapshot_covers_all_global_and_feature_state_and_records_intent(self):
        result = take_snapshot(self.es, self.baseline, self.output, True)
        self.assertTrue(result["passed"])
        self.assertEqual(self.es.snapshot_body["indices"], [])
        self.assertTrue(self.es.snapshot_body["include_global_state"])
        self.assertNotIn("feature_states", self.es.snapshot_body)
        self.assertFalse(self.es.snapshot_body["partial"])
        request = json.loads((self.output / "snapshot-request.json").read_text())
        self.assertEqual(request["snapshot"], self.es.snapshot_name)
        self.assertEqual(request["location"], LOCATION)

    def test_success_text_cannot_hide_failed_shard_or_missing_feature(self):
        self.es.failed_shards = 1
        result = take_snapshot(self.es, self.baseline, self.output, True)
        self.assertFalse(result["passed"])
        snapshot = result["snapshot"]
        snapshot["shards"] = {"total": 2, "successful": 2, "failed": 0}
        snapshot["feature_states"] = []
        self.assertFalse(
            snapshot_result(snapshot, self.baseline, self.es.snapshot_name)["passed"]
        )
        snapshot["indices"] = []
        self.assertTrue(
            snapshot_result(snapshot, self.baseline, self.es.snapshot_name)[
                "missing_indices"
            ]
        )


if __name__ == "__main__":
    unittest.main()
