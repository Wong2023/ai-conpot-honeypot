"""Cutover identity checks must reject remount replay and offset regression."""

from copy import deepcopy
import unittest
from migration.inspect_ingestion_identity import identity_errors


class IngestionIdentityTests(unittest.TestCase):
    def setUp(self):
        self.baseline = {
            "container_id": "unchanged-id",
            "mounts": [
                {
                    "Type": "bind",
                    "Source": "existing-data",
                    "Destination": "/usr/share/logstash/ingest",
                }
            ],
            "files": {
                "journal": {
                    "inode": 123,
                    "device_major": 0,
                    "device_minor": 67,
                    "size": 100,
                    "matching_checkpoint_offset": 100,
                }
            },
        }

    def test_same_container_identity_and_offset_pass(self):
        self.assertEqual(identity_errors(deepcopy(self.baseline), self.baseline), [])

    def test_device_change_and_offset_regression_fail(self):
        current = deepcopy(self.baseline)
        current["files"]["journal"]["device_minor"] = 66
        current["files"]["journal"]["matching_checkpoint_offset"] = 0
        errors = identity_errors(current, self.baseline)
        self.assertTrue(any("filesystem identity changed" in error for error in errors))
        self.assertTrue(any("offset regressed" in error for error in errors))

    def test_drained_boundary_rejects_behind_eof_without_offset_regression(self):
        current = deepcopy(self.baseline)
        current["files"]["journal"]["size"] = 200
        self.assertEqual(identity_errors(current, self.baseline), [])
        errors = identity_errors(current, self.baseline, require_drained=True)
        self.assertEqual(errors, ["journal: journal is not fully checkpointed at EOF"])

    def test_drained_initial_capture_rejects_existing_backlog(self):
        current = deepcopy(self.baseline)
        current["files"]["journal"]["matching_checkpoint_offset"] = 99
        self.assertEqual(identity_errors(current), [])
        self.assertIn(
            "journal: journal is not fully checkpointed at EOF",
            identity_errors(current, require_drained=True),
        )

    def test_drained_boundary_accepts_eof_and_empty_unused_stream(self):
        current = deepcopy(self.baseline)
        current["files"]["empty"] = {"size": 0, "matching_checkpoint_offset": None}
        self.assertEqual(identity_errors(current, require_drained=True), [])

    def test_drained_boundary_does_not_mask_offset_past_eof(self):
        current = deepcopy(self.baseline)
        current["files"]["journal"]["matching_checkpoint_offset"] = 101
        self.assertIn(
            "journal: checkpoint exceeds current file size",
            identity_errors(current, require_drained=True),
        )

    def test_container_replacement_and_missing_checkpoint_fail(self):
        current = deepcopy(self.baseline)
        current["container_id"] = "replacement-id"
        current["files"]["journal"]["matching_checkpoint_offset"] = None
        errors = identity_errors(current, self.baseline)
        self.assertIn("Logstash container was replaced", errors)
        self.assertTrue(any("has no checkpoint" in error for error in errors))


if __name__ == "__main__":
    unittest.main()
