"""Offline contract and evidence-safety tests for the hosted integration smoke."""

from copy import deepcopy
import json
from pathlib import Path
from types import SimpleNamespace
import tempfile
import unittest
from unittest.mock import patch

from migration import validate_hosted_api as smoke


class Clock:
    def __init__(self):
        self.value = 0.0

    def now(self):
        return self.value

    def sleep(self, seconds):
        self.value += seconds


class FakeWire:
    def __init__(self):
        self.closed = False

    def connect(self):
        pass

    def coils(self):
        return 0

    def invalidate(self, coils):
        if coils != 0:
            raise AssertionError("unexpected initial pump bits")

    def modbus(self):
        return [70, 3, 75]

    def s7(self):
        return [70.1, 2.804, 75.0]

    def hmi(self):
        return [70.1, 2.8, 75.0]

    def close(self):
        self.closed = True


def args():
    return SimpleNamespace(
        model="gpt-4o-mini",
        provider="openai",
        api_host="api.openai.com",
        expect_api_error=False,
        timeout=5,
        summary_timeout=3,
        max_cached_read_ms=1000,
        runtime_directory=Path("unused"),
    )


def state(clock):
    return {
        "analog_inputs": {"30001": 70.1, "30002": 2.804, "30003": 75.0},
        "last_physics_update": 10 + clock.now(),
    }


def ai_event():
    return {
        "event_type": "ai_telemetry",
        "session_id": "main",
        "ai": {
            "model": "gpt-4o-mini",
            "base_url": "https://api.openai.com/v1",
            "status": "success",
            "latency_ms": 12.5,
            "prompt_tokens": 123,
            "completion_tokens": 15,
            "total_tokens": 138,
            "engineer_comment": "PRIVATE GENERATED TEXT",
            "error_message": "SECRET PROVIDER BODY",
        },
        "ai_application": {
            "applied": True,
            "applied_sensors": ["30003"],
            "stale_sensors": ["30001", "30002"],
        },
    }


def summary_event():
    return {
        "event_type": "session_summary",
        "session_id": "main",
        "summary_origin": "model",
        "summary": {
            "model": "gpt-4o-mini",
            "status": "success",
            "text": "PRIVATE SUMMARY TEXT",
        },
    }


class FakeJournal:
    def __init__(self, wire, ai=None, summary=None):
        self.wire = wire
        self.sent = False
        self.summary_sent = False
        self.ai = ai
        self.summary = summary

    def read_new(self):
        if not self.sent:
            self.sent = True
            base = [
                {
                    "event_type": "cache_telemetry",
                    "session_id": "main",
                    "cache": {"refresh_triggered": True, "result": "miss"},
                },
                {
                    "event_type": "cache_telemetry",
                    "session_id": "main",
                    "cache": {"refresh_triggered": False, "result": "hit"},
                },
            ]
            return base + ([self.ai] if self.ai is not None else [])
        if self.wire.closed and not self.summary_sent and self.summary is not None:
            self.summary_sent = True
            return [self.summary]
        return []


class HostedSmokeTests(unittest.TestCase):
    def run_fake(self, ai=None, summary=None, options=None):
        clock, wire = Clock(), FakeWire()
        journal = FakeJournal(wire, ai=ai, summary=summary)
        report = {"passed": False}
        smoke.exercise(
            options or args(),
            report,
            wire=wire,
            journal=journal,
            now=clock.now,
            sleep=clock.sleep,
            state=lambda: state(clock),
        )
        return report, wire, clock

    def test_success_requires_applied_sensor_and_model_authored_summary(self):
        report, wire, _ = self.run_fake(ai_event(), summary_event())
        self.assertTrue(report["passed"])
        self.assertTrue(wire.closed)
        self.assertEqual(report["ai"]["applied_sensors"], ["30003"])
        self.assertEqual(report["summary"]["origin"], "model")
        text = json.dumps(report)
        for private in (
            "PRIVATE",
            "SECRET",
            "main",
            "engineer_comment",
            "error_message",
        ):
            self.assertNotIn(private, text)

    def test_success_status_with_all_stale_sensors_fails(self):
        event = ai_event()
        event["ai_application"] = {
            "applied": False,
            "applied_sensors": [],
            "stale_sensors": list(smoke.SENSORS),
        }
        with self.assertRaisesRegex(
            smoke.CheckFailure, "no_explicit_model_sensor_applied"
        ):
            self.run_fake(event, summary_event())

    def test_stale_failure_preserves_redacted_application_evidence(self):
        event = ai_event()
        event["ai_application"] = {
            "applied": False,
            "applied_sensors": [],
            "stale_sensors": list(smoke.SENSORS) + ["PRIVATE"],
        }
        clock, wire = Clock(), FakeWire()
        report = {"passed": False}
        with self.assertRaisesRegex(
            smoke.CheckFailure, "no_explicit_model_sensor_applied"
        ):
            smoke.exercise(
                args(),
                report,
                wire=wire,
                journal=FakeJournal(wire, event, summary_event()),
                now=clock.now,
                sleep=clock.sleep,
                state=lambda: state(clock),
            )
        self.assertFalse(report["passed"])
        self.assertEqual(report["ai"]["stale_sensors"], list(smoke.SENSORS))
        self.assertNotIn("PRIVATE", json.dumps(report))
        self.assertTrue(wire.closed)

    def test_old_telemetry_without_merge_proof_fails(self):
        event = ai_event()
        del event["ai_application"]
        with self.assertRaisesRegex(
            smoke.CheckFailure, "no_explicit_model_sensor_applied"
        ):
            self.run_fake(event, summary_event())

    def test_successful_deterministic_fallback_is_not_ai_summary(self):
        summary = summary_event()
        summary["summary_origin"] = "fallback"
        with self.assertRaisesRegex(smoke.CheckFailure, "unproven_summary_origin"):
            self.run_fake(ai_event(), summary)

    def test_missing_summary_times_out(self):
        with self.assertRaisesRegex(smoke.CheckFailure, "hosted_summary_timeout"):
            self.run_fake(ai_event())

    def test_missing_completion_is_bounded_and_closes_connections(self):
        clock, wire = Clock(), FakeWire()
        with self.assertRaisesRegex(smoke.CheckFailure, "hosted_refresh_timeout"):
            smoke.exercise(
                args(),
                {},
                wire=wire,
                journal=FakeJournal(wire),
                now=clock.now,
                sleep=clock.sleep,
                state=lambda: state(clock),
            )
        self.assertTrue(wire.closed)
        self.assertEqual(clock.now(), 5)

    def test_expected_api_error_requires_error_and_fallback(self):
        event, summary, options = ai_event(), summary_event(), args()
        options.expect_api_error = True
        event["ai"]["status"] = "error"
        event.pop("ai_application")
        summary["summary"]["status"] = "error"
        summary["summary_origin"] = "fallback"
        report, _, _ = self.run_fake(event, summary, options)
        self.assertTrue(report["passed"])
        self.assertFalse(report["ai"]["cache_applied"])

    def test_controlled_stub_cannot_claim_hosted_integration(self):
        event = ai_event()
        event["ai"]["base_url"] = "http://ai-stub:8000/v1"
        with self.assertRaisesRegex(smoke.CheckFailure, "unexpected_hosted_api_origin"):
            self.run_fake(event, summary_event())

    def test_default_expected_api_origin_is_openai(self):
        with tempfile.TemporaryDirectory() as directory:
            options = smoke.parse_args(
                [
                    "--provider",
                    "openai",
                    "--model",
                    "gpt-4o-mini",
                    "--image-id",
                    "sha256:" + "a" * 64,
                    "--output",
                    str(Path(directory) / "evidence.json"),
                ]
            )
        self.assertEqual(options.api_host, "api.openai.com")

    def test_compatible_api_origin_requires_explicit_host_selection(self):
        event = ai_event()
        event["ai"]["base_url"] = "https://compatible-provider.example/v1/"
        with self.assertRaisesRegex(smoke.CheckFailure, "unexpected_hosted_api_origin"):
            self.run_fake(event, summary_event())
        options = args()
        options.api_host = "compatible-provider.example"
        options.provider = "compatible"
        report, wire, _ = self.run_fake(event, summary_event(), options)
        self.assertTrue(report["passed"])
        self.assertTrue(wire.closed)

    def test_wrong_model_is_rejected(self):
        event = ai_event()
        event["ai"]["model"] = "different-model"
        with self.assertRaisesRegex(smoke.CheckFailure, "unexpected_ai_model"):
            self.run_fake(event, summary_event())

    def test_foreign_session_completion_cannot_satisfy_run(self):
        event = ai_event()
        event["session_id"] = "old-session"
        with self.assertRaisesRegex(smoke.CheckFailure, "hosted_refresh_timeout"):
            self.run_fake(event, summary_event())

    def test_inconsistent_or_nonfinite_sensor_response_fails(self):
        before = state(Clock())
        for values in ([90, 3, 75], [float("nan"), 3, 75]):
            with self.subTest(values=values):
                with self.assertRaises(smoke.CheckFailure):
                    smoke.check_reading("modbus", values, before, before)

    def test_elapsed_physics_and_rounding_are_accepted(self):
        before = state(Clock())
        after = deepcopy(before)
        after["analog_inputs"]["30001"] = 70.7
        smoke.check_reading("modbus", [71, 3, 75], before, after)
        smoke.check_reading("s7", [70.5, 2.804, 75.0], before, after)

    def test_journal_excludes_previous_events_and_retains_partial_line(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "events.json"
            path.write_bytes(b'{"event_type":"old"}\n')
            journal = smoke.Journal(path)
            with path.open("ab") as handle:
                handle.write(b'{"event_type":"new"')
            self.assertEqual(journal.read_new(), [])
            with path.open("ab") as handle:
                handle.write(b"}\n")
            self.assertEqual(journal.read_new(), [{"event_type": "new"}])
            self.assertEqual(journal.read_new(), [])

    def test_journal_truncation_refused(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "events.json"
            path.write_text('{"event_type":"old"}\n', encoding="utf-8")
            journal = smoke.Journal(path)
            path.write_bytes(b"")
            with self.assertRaisesRegex(smoke.CheckFailure, "journal_truncated"):
                journal.read_new()

    def test_main_redacts_unexpected_exception_and_never_overwrites(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "evidence.json"
            cli = [
                "--provider",
                "openai",
                "--model",
                "gpt-4o-mini",
                "--image-id",
                "sha256:" + "a" * 64,
                "--output",
                str(output),
            ]
            with patch.object(
                smoke, "exercise", side_effect=ValueError("key=TOP_SECRET")
            ):
                self.assertEqual(smoke.main(cli), 1)
            payload = json.loads(output.read_text())
            self.assertFalse(payload["passed"])
            self.assertEqual(payload["failure"], {"type": "ValueError"})
            self.assertNotIn("TOP_SECRET", output.read_text())
            original = output.read_bytes()
            with patch.object(smoke, "exercise") as exercise:
                with self.assertRaises(SystemExit):
                    smoke.main(cli)
                exercise.assert_not_called()
            self.assertEqual(output.read_bytes(), original)

    def test_normal_deployment_targets_are_refused_before_network_use(self):
        base = [
            "--provider",
            "openai",
            "--model",
            "gpt-4o-mini",
            "--image-id",
            "sha256:" + "a" * 64,
            "--output",
            "unused-evidence.json",
        ]
        for override in (
            ["--host", "192.0.2.5"],
            ["--modbus-port", "5020"],
            ["--runtime-directory", str(smoke.ROOT / "data")],
            ["--timeout", "nan"],
        ):
            with self.subTest(override=override):
                with self.assertRaises(SystemExit):
                    smoke.parse_args(base + override)


if __name__ == "__main__":
    unittest.main()
