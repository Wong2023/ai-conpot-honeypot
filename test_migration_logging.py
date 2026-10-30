"""Migration logger and native-schema regressions using the production filters."""

import importlib.util
import json
import re
import subprocess
import tempfile
import unittest
from unittest.mock import patch
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from test_elk_ai_delta_normalization import RUBY_COMMAND, RUBY_HARNESS

ROOT = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location(
    "migration_logger", ROOT / "conpot/core/unified_logger.py"
)
logger = importlib.util.module_from_spec(spec)
spec.loader.exec_module(logger)


class TestMigrationLogger(unittest.TestCase):
    def test_provenance_redaction_and_input_are_independent(self):
        with tempfile.TemporaryDirectory() as directory:
            sink = logger.UnifiedLogger()
            sink._target_path = str(Path(directory) / "journal.json")
            payload = {
                "event_type": "fixture",
                "password": "do-not-log",
                "session_id": "one",
            }
            sink.write_event(payload)
            result = json.loads(Path(sink._target_path).read_text())
            sink.close()
        self.assertEqual(result["framework"], logger.FRAMEWORK_PROVENANCE)
        self.assertEqual(result["password"], "[REDACTED]")
        self.assertNotIn("framework", payload)
        self.assertNotIn("@timestamp", payload)
        self.assertEqual(payload["password"], "do-not-log")

    def test_historical_provenance_is_not_rewritten(self):
        with tempfile.TemporaryDirectory() as directory:
            sink = logger.UnifiedLogger()
            sink._target_path = str(Path(directory) / "journal.json")
            sink.write_event({"framework": {"name": "Conpot", "version": "0.6.0"}})
            result = json.loads(Path(sink._target_path).read_text())
            sink.close()
        self.assertEqual(result["framework"]["version"], "0.6.0")
        self.assertNotIn("upstream_ref", result["framework"])

    def test_concurrent_sessions_are_not_lost_or_misattributed(self):
        with tempfile.TemporaryDirectory() as directory:
            sink = logger.UnifiedLogger()
            sink._target_path = str(Path(directory) / "journal.json")

            def write(index):
                sink.write_event(
                    {"session_id": str(index), "source": {"port": 20000 + index}}
                )

            with ThreadPoolExecutor(max_workers=12) as executor:
                list(executor.map(write, range(240)))
            results = [
                json.loads(line)
                for line in Path(sink._target_path).read_text().splitlines()
            ]
            sink.close()
        self.assertEqual(len(results), 240)
        self.assertEqual(len({item["session_id"] for item in results}), 240)
        for event in results:
            self.assertEqual(event["source"]["port"], 20000 + int(event["session_id"]))
            self.assertEqual(event["framework"]["version"], "1.0.0")


class TestExistingMappingUpgrade(unittest.TestCase):
    def test_only_missing_fields_are_added_to_existing_backing_indices(self):
        setup_spec = importlib.util.spec_from_file_location(
            "migration_resources", ROOT / "elasticsearch/setup_resources.py"
        )
        resources = importlib.util.module_from_spec(setup_spec)
        setup_spec.loader.exec_module(resources)
        requests = []
        existing = {
            ".ds-logs-aiconpot.security-default-existing": {
                "mappings": {
                    "properties": {
                        "framework": {"properties": {"version": {"type": "keyword"}}},
                        "conpot": {"properties": {"request_raw": {"type": "wildcard"}}},
                        "historical_custom_field": {"type": "long"},
                    }
                }
            }
        }

        def request(_base, method, path, body=None):
            requests.append((method, path, body))
            return (
                existing if method == "GET" and "logs-aiconpot.security" in path else {}
            )

        with patch.object(resources, "request_json", side_effect=request):
            resources.install_migration_mappings("http://isolated.invalid")
        writes = [(path, body) for method, path, body in requests if method == "PUT"]
        self.assertEqual(len(writes), 1)
        path, body = writes[0]
        self.assertTrue(path.endswith("/_mapping"))
        self.assertNotIn("settings", body)
        self.assertNotIn("historical_custom_field", body["properties"])
        self.assertNotIn("version", body["properties"]["framework"]["properties"])
        self.assertNotIn("request_raw", body["properties"]["conpot"]["properties"])
        self.assertEqual(
            body["properties"]["framework"]["properties"]["upstream_ref"],
            {"type": "keyword"},
        )
        self.assertEqual(
            body["properties"]["conpot"]["properties"]["data_raw"], {"type": "text"}
        )


@unittest.skipUnless(RUBY_COMMAND, "Ruby unavailable; set ELK_TEST_RUBY_COMMAND")
class TestNativeSchemaMigration(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        pipeline = (ROOT / "logstash/pipeline/logstash.conf").read_text(
            encoding="utf-8"
        )
        blocks = re.findall(r"\bruby\s*\{\s*code\s*=>\s*'([^']*)'\s*\}", pipeline)
        payload = [
            code
            for code in blocks
            if '["request", "response", "data", "error"]' in code
        ]
        provenance = [
            code
            for code in blocks
            if 'version = event.get("[framework][version]")' in code
        ]
        if len(payload) != 1 or len(provenance) != 1:
            raise AssertionError("Missing unique production native migration filters")
        cls.code = "\n".join(payload + provenance)

    def normalize(self, event):
        harness = "module LogStash; Json = JSON; end\n" + RUBY_HARNESS
        result = subprocess.run(
            [*RUBY_COMMAND, "-rjson", "-e", harness],
            input=json.dumps({"code": self.code, "event": event}),
            capture_output=True,
            text=True,
            timeout=90,
            cwd=ROOT,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        return json.loads(result.stdout)

    def test_native_shapes_and_release_metadata(self):
        # One interpreter invocation per case keeps each check independent.
        event = self.normalize(
            {
                "schema_version": 1,
                "conpot_version": "0.6.0",
                "@metadata": {"stream": "original"},
                "request": {"fc": 4},
                "response": [1, 2],
                "data": {"success": False},
                "error": {"message": {"reason": "invalid"}, "code": [1]},
            }
        )
        self.assertEqual(json.loads(event["conpot"]["request_raw"]), {"fc": 4})
        self.assertEqual(json.loads(event["conpot"]["response_raw"]), [1, 2])
        self.assertEqual(json.loads(event["conpot"]["data_raw"]), {"success": False})
        self.assertEqual(json.loads(event["error"]["message"]), {"reason": "invalid"})
        self.assertEqual(event["framework"]["version"], "1.0.0")
        self.assertEqual(event["framework"]["declared_version"], "0.6.0")
        self.assertEqual(event["conpot_version"], "0.6.0")
        self.assertNotIn("outcome", event.get("event", {}))
        for field in ("request", "response", "data"):
            self.assertNotIn(field, event)

    def test_legacy_record_keeps_legacy_release(self):
        event = self.normalize(
            {
                "@metadata": {"stream": "original"},
                "error": "bad packet",
                "data": "legacy",
            }
        )
        self.assertEqual(event["framework"]["version"], "0.6.0")
        self.assertEqual(
            event["framework"]["upstream_ref"],
            "32fc03bbdbbcbbb685c8d7e086210e0ecdcd7044",
        )
        self.assertEqual(event["error"], {"message": "bad packet"})
        self.assertEqual(event["conpot"]["data_raw"], "legacy")

    def test_unknown_schema_does_not_claim_current_release(self):
        event = self.normalize(
            {"schema_version": 99, "conpot_version": "unverified", "data": [0, False]}
        )
        self.assertEqual(event["framework"]["version"], "unknown")
        self.assertEqual(event["framework"]["declared_version"], "unverified")
        self.assertNotIn("upstream_ref", event["framework"])
        self.assertEqual(json.loads(event["conpot"]["data_raw"]), [0, False])


if __name__ == "__main__":
    unittest.main()
