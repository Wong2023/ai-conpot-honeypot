"""Persistent journal handles preserve immediate visibility and rotation behavior."""

from concurrent.futures import ThreadPoolExecutor
import importlib.util
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

spec = importlib.util.spec_from_file_location(
    "handle_test_logger", Path(__file__).parent / "conpot/core/unified_logger.py"
)
logger = importlib.util.module_from_spec(spec)
spec.loader.exec_module(logger)


class PersistentJournalTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name) / "events.json"
        self.sink = logger.UnifiedLogger()
        self.sink._target_path = str(self.path)
        self.addCleanup(self.sink.close)

    def rows(self, path=None):
        return [
            json.loads(line)
            for line in (path or self.path).read_text(encoding="utf-8").splitlines()
        ]

    def test_reuses_handle_and_flushes_every_record(self):
        real_open = open
        with patch("builtins.open", wraps=real_open) as observed:
            self.sink.write_event({"number": 1, "text": "temperature °C"})
            first = self.sink._handle
            self.assertEqual([row["number"] for row in self.rows()], [1])
            self.sink.write_event({"number": 2})
            self.assertIs(self.sink._handle, first)
            self.assertEqual([row["number"] for row in self.rows()], [1, 2])
            self.assertEqual(observed.call_count, 1)
        self.sink.close()
        self.sink.close()
        self.assertTrue(first.closed)
        self.sink.write_event({"number": 3})
        self.assertIsNot(self.sink._handle, first)
        self.assertEqual([row["number"] for row in self.rows()], [1, 2, 3])

    def test_path_switch_closes_previous_descriptor(self):
        self.sink.write_event({"destination": "first"})
        first = self.sink._handle
        next_path = self.path.with_name("next.json")
        self.sink._target_path = str(next_path)
        self.assertTrue(first.closed)
        self.sink.write_event({"destination": "second"})
        self.assertEqual(self.rows()[0]["destination"], "first")
        self.assertEqual(self.rows(next_path)[0]["destination"], "second")
        second = self.sink._handle
        self.sink._target_path = None
        self.assertTrue(second.closed)

    def test_copy_truncate_reopens_without_gaps_or_old_records(self):
        self.sink.write_event({"number": 1})
        first = self.sink._handle
        self.path.write_text("", encoding="utf-8")
        self.sink.write_event({"number": 2})
        self.assertTrue(first.closed)
        self.assertEqual([row["number"] for row in self.rows()], [2])

    @unittest.skipIf(
        os.name == "nt",
        "Windows native open files cannot be renamed; exercised in Linux runtime",
    )
    def test_rename_rotation_reopens_new_journal(self):
        self.sink.write_event({"number": 1})
        first = self.sink._handle
        rotated = self.path.with_name("events.rotated")
        self.path.rename(rotated)
        self.path.write_text("", encoding="utf-8")
        self.sink.write_event({"number": 2})
        self.assertTrue(first.closed)
        self.assertEqual([row["number"] for row in self.rows(rotated)], [1])
        self.assertEqual([row["number"] for row in self.rows()], [2])

    @unittest.skipIf(
        os.name == "nt",
        "Windows native open files cannot be deleted; exercised in Linux runtime",
    )
    def test_deleted_journal_is_recreated(self):
        self.sink.write_event({"number": 1})
        first = self.sink._handle
        self.path.unlink()
        self.sink.write_event({"number": 2})
        self.assertTrue(first.closed)
        self.assertEqual([row["number"] for row in self.rows()], [2])

    def test_primary_open_failure_uses_persistent_fallback(self):
        self.sink._target_path = str(
            self.path.parent / "missing-parent" / "events.json"
        )
        fallback = self.path.parent / "fallback" / "events.json"
        with patch.object(logger, "FALLBACK_LOG_PATH", str(fallback)):
            self.sink.write_event({"number": 1})
            handle = self.sink._handle
            self.sink.write_event({"number": 2})
            self.assertIs(self.sink._handle, handle)
        self.assertEqual([row["number"] for row in self.rows(fallback)], [1, 2])

    def test_concurrent_records_remain_complete_and_attributed(self):
        def write(number):
            self.sink.write_event(
                {"session_id": str(number), "source": {"port": 20000 + number}}
            )

        with ThreadPoolExecutor(max_workers=12) as pool:
            list(pool.map(write, range(360)))
        rows = self.rows()
        self.assertEqual(len(rows), 360)
        self.assertEqual(len({row["session_id"] for row in rows}), 360)
        self.assertTrue(
            all(row["source"]["port"] == 20000 + int(row["session_id"]) for row in rows)
        )

    def test_write_failure_closes_failed_descriptor_before_fallback(self):
        self.sink.write_event({"number": 1})
        first = self.sink._handle
        fallback = self.path.with_name("fallback.json")
        with patch.object(first, "write", side_effect=OSError("injected write error")):
            with patch.object(logger, "FALLBACK_LOG_PATH", str(fallback)):
                self.sink.write_event({"number": 2})
        self.assertTrue(first.closed)
        self.assertEqual([row["number"] for row in self.rows(fallback)], [2])


if __name__ == "__main__":
    unittest.main()
