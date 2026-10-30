"""Offline regression checks for exact soak ingestion verification."""

from collections import defaultdict
from copy import deepcopy
import json
from pathlib import Path
import tempfile
import unittest

from migration.verify_soak_ingestion import (
    REF,
    STREAMS,
    compare,
    expected_document,
    identity,
    milliseconds,
    read_journals,
    strict_json,
    verify_logs,
)

STAMP = "2026-10-25T12:00:03.123456Z"


def native_pair():
    source = {
        "schema_version": 1,
        "conpot_version": "0.6.0",
        "sensorid": "original-conpot",
        "event_time": STAMP,
        "session_time": "2026-10-25T12:00:00.000001Z",
        "session_id": "session-a",
        "protocol": "modbus",
        "src_port": 30000,
        "dst_port": 5020,
        "event_type": None,
        "request": "0400010003",
        "response": [25, 1, 75],
        "data": {"success": False, "details": [0, True]},
        "error": "bad address",
    }
    indexed = {
        "@timestamp": "2026-10-25T12:00:03.123Z",
        "schema_version": 1,
        "conpot_version": "0.6.0",
        "sensorid": "original-conpot",
        "event_type": "protocol_interaction",
        "event": {
            "dataset": "conpot.original",
            "start": "2026-10-25T12:00:00.000Z",
            "ingested": "2026-10-25T12:00:04.000Z",
        },
        "session_id": "session-a",
        "session": {"id": "session-a"},
        "network": {"protocol": "modbus", "transport": "tcp"},
        "source": {"port": 30000},
        "destination": {"port": 5020},
        "deployment": {"variant": "original"},
        "framework": {
            "name": "Conpot",
            "version": "1.0.0",
            "upstream_ref": REF,
            "declared_version": "0.6.0",
        },
        "conpot": {
            "request_raw": "0400010003",
            "response_raw": "[25,1,75]",
            "data_raw": '{"success":false,"details":[0,true]}',
            "error_raw": "bad address",
        },
        "error": {"message": "bad address"},
    }
    return source, indexed


def expected(records, stream="original"):
    groups = defaultdict(list)
    for row in records:
        doc, raw = expected_document(row, stream)
        groups[identity(doc)].append((doc, raw))
    return groups


class SoakIngestionTests(unittest.TestCase):
    def test_exact_native_projection_and_time_precision(self):
        source, indexed = native_pair()
        result = compare(expected([source]), [indexed])
        self.assertEqual(result["missing"], 0)
        self.assertEqual(result["extra"], 0)
        self.assertEqual(result["unmatched_source_records"], 0)
        self.assertEqual(result["field_errors"], {})

    def test_missing_duplicate_and_changed_payload_are_detected(self):
        source, indexed = native_pair()
        self.assertEqual(compare(expected([source, source]), [indexed])["missing"], 1)
        self.assertEqual(compare(expected([source]), [indexed, indexed])["extra"], 1)
        changed = deepcopy(indexed)
        changed["conpot"]["data_raw"] = '{"success":true,"details":[0,true]}'
        self.assertEqual(
            compare(expected([source]), [changed])["unmatched_source_records"], 1
        )

    def test_same_clock_records_match_their_distinct_payloads(self):
        first, indexed_first = native_pair()
        second, indexed_second = native_pair()
        second["request"] = indexed_second["conpot"]["request_raw"] = "050001ff00"
        result = compare(expected([first, second]), [indexed_second, indexed_first])
        self.assertEqual(result["unmatched_source_records"], 0)

    def test_native_outcome_wrong_types_and_error_shapes_are_failures(self):
        source, indexed = native_pair()
        indexed["event"]["outcome"] = "success"
        indexed["source"]["port"] = "30000"
        indexed["error"] = "bad address"
        indexed["tags"] = ["_dateparsefailure"]
        result = compare(expected([source]), [indexed])
        self.assertIn("invalid source.port", result["field_errors"])
        self.assertIn("invalid error.message", result["field_errors"])
        self.assertIn("inferred native outcome", result["field_errors"])
        self.assertIn("pipeline failure tag", result["field_errors"])

    def test_enhanced_epoch_action_and_sensor_delta_transform(self):
        source = {
            "@timestamp": STAMP,
            "event_type": "plant_observation",
            "outcome": "success",
            "framework": {"name": "Conpot", "version": "1.0.0", "upstream_ref": REF},
            "plant_observation": {"last_action": {"timestamp": 1792929603.125}},
            "ai": {"jitter_delta": {"30001": 0.25, "30002": 0, "30003": -0.5}},
        }
        indexed = {
            "@timestamp": "2026-10-25T12:00:03.123Z",
            "event_type": "plant_observation",
            "outcome": "success",
            "framework": {"name": "Conpot", "version": "1.0.0", "upstream_ref": REF},
            "plant_observation": {
                "last_action": {"timestamp": "2026-10-25T12:00:03.125Z"}
            },
            "ai": {
                "temperature_delta": 0.25,
                "pressure_delta": 0.0,
                "water_level_delta": -0.5,
            },
            "event": {
                "dataset": "aiconpot.telemetry",
                "outcome": "success",
                "ingested": "2026-10-25T12:00:04Z",
            },
            "deployment": {"variant": "ai"},
        }
        result = compare(expected([source], "enhanced"), [indexed])
        self.assertEqual(result["unmatched_source_records"], 0)
        self.assertEqual(result["field_errors"], {})

    def test_strict_json_rejects_duplicate_keys_and_nonfinite_numbers(self):
        for value in ('{"key":1,"key":2}', '{"x": NaN}', '{"x": Infinity}'):
            with self.assertRaises(ValueError):
                strict_json(value)

    def test_complete_journals_interval_and_invalid_tail(self):
        with tempfile.TemporaryDirectory() as root:
            directory = Path(root)
            for name, stream in STREAMS.items():
                path = directory / name
                path.parent.mkdir(parents=True, exist_ok=True)
                row = native_pair()[0]
                if stream == "enhanced":
                    row = {"@timestamp": STAMP, "event_type": "ics_request"}
                older = dict(row)
                older["event_time" if stream != "enhanced" else "@timestamp"] = (
                    "2026-10-24T00:00:00Z"
                )
                path.write_text(
                    json.dumps(older) + "\n" + json.dumps(row) + "\n", encoding="utf-8"
                )
            groups, reports, errors = read_journals(
                directory,
                milliseconds("2026-10-25T12:00:00Z"),
                milliseconds("2026-10-25T12:01:00Z"),
            )
            self.assertFalse(errors)
            self.assertEqual(sum(len(rows) for rows in groups.values()), 3)
            self.assertTrue(
                all(
                    info["records"] == 2 and info["interval_records"] == 1
                    for info in reports.values()
                )
            )
            with (directory / "conpot_events.json").open("ab") as handle:
                handle.write(b'{"unfinished":')
            _, _, errors = read_journals(
                directory,
                milliseconds("2026-10-25T12:00:00Z"),
                milliseconds("2026-10-25T12:01:00Z"),
            )
            self.assertEqual(errors[0]["line"], 3)

    def test_logstash_mapping_error_detected_without_geoip_false_positive(self):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / "logstash.log"
            path.write_text(
                "[ERROR] GeoIP database update failed: DNS unavailable\n[WARN] Could not index event: mapper_parsing_exception\n",
                encoding="utf-8",
            )
            self.assertEqual(verify_logs(path)["failure_line_numbers"], [2])


if __name__ == "__main__":
    unittest.main()
