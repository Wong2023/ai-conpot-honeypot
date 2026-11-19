"""Offline checks. Fake protocol transports are not thesis performance evidence."""

import contextlib
import io
import json
import os
import struct
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import thesis_benchmark as b


class FakeSocket:
    def __init__(self, reply):
        self.reply = bytearray(reply)
        self.sent = b""

    def __enter__(self):
        return self

    def __exit__(self, *args):
        pass

    def settimeout(self, value):
        pass

    def sendall(self, data):
        self.sent = data

    def recv(self, length):
        # Deliver fragmented TCP chunks to catch one-recv assumptions.
        size = min(length, 2, len(self.reply))
        out = bytes(self.reply[:size])
        del self.reply[:size]
        return out


def recv_exact(sock, count):
    result = b""
    while len(result) < count:
        chunk = sock.recv(count - len(result))
        if not chunk:
            raise ConnectionError("Truncated fixture")
        result += chunk
    return result


class BenchmarkTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.path = Path(self.temp.name)
        self.args = b.parse_args(["--output", str(self.path)])
        self.runner = SimpleNamespace(_recv_exact=recv_exact)
        self.target = SimpleNamespace(host="127.0.0.1", port=15020)
        self.record = b.Recorder(self.path, "offline")

    def tearDown(self):
        self.temp.cleanup()

    def test_fragmented_exception_response_and_request(self):
        sock = FakeSocket(struct.pack(">HHHB", 17, 0, 3, 1) + b"\xc1\x01")
        with patch.object(b.socket, "create_connection", return_value=sock):
            result = b.exchange(self.runner, self.target, b"\x41", 1, transaction=17)
        self.assertEqual(result, b"\xc1\x01")
        self.assertEqual(sock.sent, struct.pack(">HHHB", 17, 0, 2, 1) + b"\x41")

    def test_wrong_tid_unit_length_and_function_fail(self):
        fixtures = [
            struct.pack(">HHHB", 18, 0, 3, 1) + b"\xc1\x01",
            struct.pack(">HHHB", 17, 0, 3, 2) + b"\xc1\x01",
            struct.pack(">HHHB", 17, 0, 300, 1),
            struct.pack(">HHHB", 17, 0, 3, 1) + b"\x84\x01",
        ]
        for payload in fixtures:
            with (
                self.subTest(payload=payload),
                patch.object(
                    b.socket, "create_connection", return_value=FakeSocket(payload)
                ),
            ):
                with self.assertRaises(ValueError):
                    b.exchange(self.runner, self.target, b"\x41", 1, transaction=17)

    def test_truncated_body_fails(self):
        sock = FakeSocket(struct.pack(">HHHB", 17, 0, 3, 1) + b"\xc1")
        with patch.object(b.socket, "create_connection", return_value=sock):
            with self.assertRaises(ConnectionError):
                b.exchange(self.runner, self.target, b"\x41", 1, transaction=17)

    def test_coil_echo_required(self):
        with patch.object(b, "exchange", return_value=b"\x85\x02"):
            with self.assertRaises(ValueError):
                b.write_coil(self.runner, self.target, 1, 1)

    def test_coil_restored_after_mid_scenario_failure(self):
        self.args.allow_writes = True
        targets = {"ai": {"modbus": self.target}}
        with (
            patch.object(b, "read_coil", return_value=1),
            patch.object(b, "write_coil") as write,
            patch.object(b, "shared_state", return_value=(True, {})),
            patch.object(b, "http_json", side_effect=ConnectionError("Fixture outage")),
        ):
            with self.assertRaises(ConnectionError):
                b.behaviour(self.runner, targets, self.args, self.record)
        self.assertEqual([call.args[2] for call in write.call_args_list], [0, 1])
        self.assertEqual(self.record.rows[-1]["test"], "ai.restore_original_coil")
        self.assertEqual(self.record.rows[-1]["status"], "pass")

    def test_no_writes_without_flag(self):
        with (
            patch.object(b, "read_coil") as read,
            patch.object(b, "write_coil") as write,
        ):
            b.behaviour(None, {}, self.args, self.record)
        read.assert_not_called()
        write.assert_not_called()
        self.assertEqual(self.record.rows[0]["status"], "not_run")

    def test_bound_is_inconclusive_and_wrong_direction_fails(self):
        self.assertEqual(b.trajectory_status(25, 25, 1, 0.5), "inconclusive")
        self.assertEqual(b.trajectory_status(50, 52, 1, 0.5), "fail")
        self.assertEqual(b.trajectory_status(50, 48, 1, 0.5), "pass")
        self.assertEqual(b.trajectory_status(50, 52, 0, 0.5), "pass")

    def test_journal_exact_correlation_and_duplicates(self):
        path = self.path / "journal.ndjson"

        def row(kind="ics_request", token="41abcd"):
            return (
                json.dumps({"event_type": kind, "ics": {"raw_pdu_hex": token}}).encode()
                + b"\n"
            )

        old = row()
        path.write_bytes(
            old
            + row()
            + row()
            + row("hacker_action")
            + row(token="41ffff")
            + b'{"partial":'
        )
        counts = b.count_journal(path, len(old), {"41abcd"})
        self.assertEqual(counts, {"41abcd": 2})
        with self.assertRaises(ValueError):
            b.count_journal(path, path.stat().st_size + 1, {"41abcd"})

    def test_elasticsearch_incomplete_search_rejected(self):
        with patch.object(b, "http_json", return_value={"timed_out": True}):
            with self.assertRaises(ValueError):
                b.es_counts(self.args, ["41abcd"])

    def test_elasticsearch_query_uses_unique_raw_pdu(self):
        result = {
            "aggregations": {
                "requests": {"buckets": [{"key": "41abcd", "doc_count": 2}]}
            }
        }
        with patch.object(b, "http_json", return_value=result) as query:
            self.assertEqual(b.es_counts(self.args, ["41abcd"]), {"41abcd": 2})
        body = query.call_args.args[2]
        self.assertEqual(
            body["query"]["bool"]["filter"][0],
            {"terms": {"ics.raw_pdu_hex": ["41abcd"]}},
        )
        self.assertNotIn("refresh", query.call_args.args[0])

    def test_cross_protocol_nan_fails_without_nonstandard_json(self):
        runner = SimpleNamespace(
            _read_modbus_values=lambda *x: (50, 2, 60),
            _read_s7_db1_values=lambda *x: (float("nan"), 2, 60, 0),
        )
        with patch.object(
            b,
            "http_json",
            return_value={
                "temperature": 50,
                "pressure": 2,
                "water_level": 60,
                "cooling_pump": 0,
                "feed_pump": 0,
            },
        ):
            passed, details = b.shared_state(
                runner, {"ai": {"modbus": None, "s7comm": None}}, self.args
            )
        self.assertFalse(passed)
        json.dumps(details, allow_nan=False)

    def test_plan_does_not_load_runner_or_create_run(self):
        with (
            patch.object(b, "load_runner") as load,
            contextlib.redirect_stdout(io.StringIO()),
        ):
            self.assertEqual(
                b.main(["--plan", "--output", str(self.path / "absent")]), 0
            )
        load.assert_not_called()
        self.assertFalse((self.path / "absent").exists())

    def test_invalid_cli_values(self):
        for command in (
            ["--run-id", "../escape"],
            ["--timeout", "nan"],
            ["--clients", "0"],
            ["--ai-port", "99999"],
        ):
            with (
                self.subTest(command=command),
                contextlib.redirect_stderr(io.StringIO()),
            ):
                with self.assertRaises(SystemExit):
                    b.parse_args(command)

    def test_source_version_guard_rejects_1_0(self):
        (self.path / "conpot").mkdir()
        (self.path / "conpot" / "__init__.py").write_text('__version__ = "1.0.0"')
        with self.assertRaisesRegex(ValueError, "0.6"):
            b.load_runner(self.path)

    def test_setup_error_is_saved_not_a_false_pass(self):
        with contextlib.redirect_stdout(io.StringIO()):
            code = b.main(
                [
                    "--repo",
                    str(self.path / "missing"),
                    "--output",
                    str(self.path),
                    "--run-id",
                    "fixture",
                ]
            )
        self.assertEqual(code, 2)
        summary = json.loads((self.path / "fixture" / "summary.json").read_text())
        self.assertEqual(summary["exit_code"], 2)
        self.assertEqual(summary["checks"][0]["status"], "inconclusive")

    def test_performance_csv_preserves_failures_and_empty_resources(self):
        row = {
            "experiment": {"id": "fixture"},
            "deployment": {"variant": "ai"},
            "benchmark": {
                "request_count": 10,
                "successful_request_count": 9,
                "validation_status": "fail",
            },
        }
        (self.path / "benchmark_results.json").write_text(json.dumps(row) + "\n")
        b.export_performance_csv(self.path)
        import csv

        with (self.path / "performance.csv").open(newline="") as stream:
            data = list(csv.DictReader(stream))[0]
        self.assertEqual(data["validation_status"], "fail")
        self.assertEqual(data["cpu_percent"], "")

    @unittest.skipUnless(
        os.environ.get("CONPOT_BENCHMARK_REPO"),
        "Set CONPOT_BENCHMARK_REPO for existing-runner compatibility",
    )
    def test_existing_0_6_runner_compatibility(self):
        repo = Path(os.environ["CONPOT_BENCHMARK_REPO"])
        runner, version = b.load_runner(repo)
        self.assertEqual(version, "0.6.0")
        self.assertEqual(runner.RUNNER_VERSION, "2.1.0")
        self.assertEqual(
            runner._build_request(17)[7:], struct.pack(">BHH", 4, 30001, 3)
        )
        self.assertIn("s7comm", runner.WORKLOADS)


if __name__ == "__main__":
    unittest.main()
