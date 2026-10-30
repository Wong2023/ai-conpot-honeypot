"""Bounded deployment labeling never expands its reviewed source/time manifest."""

from copy import deepcopy
import json
import unittest
from migration.label_verification_records import (
    REF,
    apply_manifest,
    build_query,
    capture,
    validate_manifest,
)


class FakeES:
    base = "http://isolated.invalid:9200"

    def __init__(self):
        self.calls = []
        self.hit = {
            "_index": ".ds-logs-aiconpot.security-default-2026.10.25-000001",
            "_id": "one",
            "_seq_no": 14,
            "_primary_term": 1,
            "_source": {
                "@timestamp": "2026-10-25T12:00:02Z",
                "event": {
                    "dataset": "aiconpot.ics",
                    "ingested": "2026-10-25T12:00:03Z",
                },
                "source": {"ip": "192.0.2.10"},
                "framework": {"version": "1.0.0", "upstream_ref": REF},
                "session": {"id": "test-session"},
            },
        }
        self.field = None
        self.conflict = False

    def request(self, method, path, body=None, ndjson=False):
        self.calls.append((method, path, body))
        if path.endswith("/_search"):
            return {
                "hits": {"total": {"value": 1}, "hits": [deepcopy(self.hit)]},
                "_shards": {"failed": 0},
            }
        if path.endswith("/_mapping"):
            if method == "PUT":
                return {"acknowledged": True}
            props = (
                {"labels": {"properties": {"validation_run_id": self.field}}}
                if self.field
                else {}
            )
            return {self.hit["_index"]: {"mappings": {"properties": props}}}
        if path.startswith("/_bulk"):
            update = {
                "_index": self.hit["_index"],
                "_id": "one",
                "status": 409 if self.conflict else 200,
            }
            if self.conflict:
                update["error"] = {"type": "version_conflict_engine_exception"}
            return {"errors": self.conflict, "items": [{"update": update}]}
        if path == "/_mget":
            return {
                "docs": [
                    {
                        "found": True,
                        "_source": {
                            "tags": ["deployment_verification"],
                            "labels": {"validation_run_id": "run-1"},
                        },
                    }
                ]
            }
        raise AssertionError(path)


def manifest(client):
    return capture(
        client,
        "run-1",
        ["192.0.2.10"],
        "2026-10-25T12:00:00Z",
        "2026-10-25T12:00:10Z",
        "2026-10-25T12:00:30Z",
    )


class VerificationLabelTests(unittest.TestCase):
    def test_capture_is_read_only_and_keeps_concurrency_identity(self):
        client = FakeES()
        result = manifest(client)
        self.assertEqual(len(client.calls), 1)
        self.assertTrue(client.calls[0][1].endswith("/_search"))
        self.assertEqual(result["records"][0]["seq_no"], 14)
        self.assertFalse(result["journals_modified"])
        self.assertEqual(len(result["query"]["bool"]["filter"]), 6)

    def test_no_source_or_unbounded_interval_is_refused(self):
        for ips, end in (
            ([], "2026-10-25T12:00:10Z"),
            (["192.0.2.0/24"], "2026-10-25T12:00:10Z"),
            (["192.0.2.10"], "2026-10-25T14:00:00Z"),
        ):
            with self.assertRaises(ValueError):
                build_query(ips, "2026-10-25T12:00:00Z", end, end)

    def test_apply_updates_exact_ids_without_upserts_and_verifies(self):
        client = FakeES()
        result = apply_manifest(client, manifest(client))
        self.assertTrue(result["passed"])
        bulk = next(call[2] for call in client.calls if call[1].startswith("/_bulk"))
        action, change = map(json.loads, bulk.splitlines())
        self.assertEqual(action["update"]["_id"], "one")
        self.assertEqual(action["update"]["if_seq_no"], 14)
        self.assertEqual(action["update"]["if_primary_term"], 1)
        self.assertNotIn("upsert", change)
        self.assertNotIn("doc_as_upsert", change)
        self.assertEqual(result["verified"], 1)

    def test_cross_endpoint_or_outside_source_cannot_be_applied(self):
        client = FakeES()
        result = manifest(client)
        with self.assertRaises(ValueError):
            validate_manifest(result, "http://different.invalid:9200")
        result["records"][0]["context"]["source"]["ip"] = "192.0.2.11"
        with self.assertRaises(ValueError):
            validate_manifest(result, client.base)

    def test_different_run_and_invalid_clock_are_refused(self):
        client = FakeES()
        result = manifest(client)
        result["records"][0]["context"]["labels"] = {"validation_run_id": "another-run"}
        with self.assertRaises(ValueError):
            validate_manifest(result, client.base)
        result = manifest(client)
        result["records"][0]["context"]["@timestamp"] = "2026-10-24T12:00:02Z"
        with self.assertRaises(ValueError):
            validate_manifest(result, client.base)

    def test_incompatible_mapping_is_not_overwritten(self):
        client = FakeES()
        client.field = {"type": "long"}
        with self.assertRaises(ValueError):
            apply_manifest(client, manifest(client))
        self.assertFalse(
            any(
                method == "PUT" or path.startswith("/_bulk")
                for method, path, _ in client.calls
            )
        )

    def test_optimistic_conflict_fails_without_retry_or_query_update(self):
        client = FakeES()
        client.conflict = True
        result = apply_manifest(client, manifest(client))
        self.assertFalse(result["passed"])
        self.assertEqual(result["errors"][0]["status"], 409)
        self.assertEqual(
            sum(path.startswith("/_bulk") for _, path, _ in client.calls), 1
        )
        self.assertFalse(any("update_by_query" in path for _, path, _ in client.calls))


if __name__ == "__main__":
    unittest.main()
