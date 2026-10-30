"""Offline tests for the portable component probe; no live provider calls."""

from contextlib import redirect_stderr, redirect_stdout
from copy import deepcopy
import io
import json
import os
import sys
from pathlib import Path
from types import SimpleNamespace
import tempfile
import unittest
from unittest.mock import patch
import subprocess

from migration import probe_hosted_engine as probe


def passing_report():
    return {
        "plant": {
            "status": "success",
            "applied": True,
            "applied_sensors": ["30003"],
            "stale_sensors": ["30001", "30002"],
        },
        "summary": {"status": "success", "origin": "model", "text_characters": 42},
        "physics_progress": True,
        "sdk_calls": [{"kind": "plant"}, {"kind": "summary"}],
        "cached_engine_read_max_ms": 2.5,
    }


class ComponentProbeTests(unittest.TestCase):
    def test_component_requires_real_application_and_model_summary(self):
        report = passing_report()
        probe.evaluate(report)
        self.assertTrue(report["passed"])
        self.assertEqual(report["sdk_call_counts"], {"plant": 1, "summary": 1})

    def test_stale_only_is_preserved_as_failed_evidence(self):
        report = passing_report()
        report["plant"].update(
            applied=False, applied_sensors=[], stale_sensors=list(probe.SENSORS)
        )
        probe.evaluate(report)
        self.assertFalse(report["passed"])
        self.assertIn("plant_response_has_no_applied_model_sensor", report["failures"])
        self.assertEqual(report["plant"]["stale_sensors"], list(probe.SENSORS))

    def test_fallback_or_missing_summary_cannot_pass(self):
        for summary in (
            {},
            {"status": "success", "origin": "fallback", "text_characters": 42},
        ):
            report = passing_report()
            report["summary"] = summary
            probe.evaluate(report)
            self.assertFalse(report["passed"])
            self.assertIn("model_authored_summary_missing", report["failures"])

    def test_provider_error_retains_safe_type_status_but_not_error_body(self):
        class ProviderError(RuntimeError):
            status_code = 429

        result = probe.safe_request_error(
            ProviderError("API KEY AND BODY MUST REMAIN PRIVATE")
        )
        self.assertEqual(result, {"type": "ProviderError", "http_status": 429})
        self.assertNotIn("PRIVATE", json.dumps(result))

    def test_sdk_observer_passes_real_arguments_and_response_unchanged(self):
        calls = []
        response = object()

        def actual(*args, **kwargs):
            calls.append((args, kwargs))
            return response

        client = SimpleNamespace(
            chat=SimpleNamespace(completions=SimpleNamespace(create=actual))
        )
        observations = []
        probe.observe_sdk(client, observations)
        prompt = [{"role": "user", "content": "PRIVATE PROMPT"}]
        result = client.chat.completions.create(
            model="test", messages=prompt, response_format={"type": "json_object"}
        )
        self.assertIs(result, response)
        self.assertIs(calls[0][1]["messages"], prompt)
        self.assertEqual(observations[0]["kind"], "plant")
        self.assertTrue(observations[0]["response_returned"])
        self.assertNotIn("PRIVATE", json.dumps(observations))

    def test_extra_or_missing_sdk_call_cannot_pass(self):
        for calls in (
            [{"kind": "plant"}],
            [{"kind": "plant"}, {"kind": "plant"}, {"kind": "summary"}],
        ):
            report = passing_report()
            report["sdk_calls"] = calls
            probe.evaluate(report)
            self.assertFalse(report["passed"])
            self.assertIn("expected_exactly_one_sdk_call_per_kind", report["failures"])

    def test_redacted_ai_and_summary_evidence(self):
        raw = {
            "ai": {
                "status": "error",
                "error_message": "PRIVATE KEY",
                "engineer_comment": "PRIVATE OUTPUT",
                "prompt_tokens": 123,
            },
            "ai_application": {
                "applied": False,
                "applied_sensors": [],
                "stale_sensors": ["30001"],
            },
            "summary": {"status": "success", "text": "PRIVATE SUMMARY"},
            "summary_origin": "model",
        }
        data = json.dumps(
            {
                "plant": probe.safe_ai_evidence(raw),
                "summary": probe.safe_summary_evidence(raw),
            }
        )
        self.assertNotIn("PRIVATE", data)
        self.assertNotIn("error_message", data)
        self.assertIn("123", data)

    def test_private_config_parser_does_not_expand_shell_or_overwrite_key(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "private.env"
            path.write_text(
                'OPENAI_API_KEY="secret-$HOME-value"\nAI_MODEL=gemini-test\n'
                "AI_BASE_URL=https://generativelanguage.googleapis.com/v1beta/openai/\n",
                encoding="utf-8",
            )
            config = probe.read_private_config(path)
        self.assertEqual(config["OPENAI_API_KEY"], "secret-$HOME-value")

    def test_openai_default_endpoint_and_model_are_preserved(self):
        base = "OPENAI_API_KEY=private-test-value\nAI_MODEL=gpt-4o-mini\n"
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "private.env"
            for endpoint_line in ("AI_BASE_URL=\n", "AI_BASE_URL=   \n", ""):
                with self.subTest(endpoint_line=endpoint_line):
                    path.write_text(base + endpoint_line, encoding="utf-8")
                    config = probe.read_private_config(path)
                    self.assertEqual(config["AI_BASE_URL"], "")
                    self.assertEqual(config["AI_MODEL"], "gpt-4o-mini")
                    self.assertEqual(
                        probe.approved_api_host(config["AI_BASE_URL"]),
                        "api.openai.com",
                    )

    def test_only_approved_https_origins_are_accepted(self):
        for endpoint, expected_host in (
            ("", "api.openai.com"),
            ("https://api.openai.com/v1", "api.openai.com"),
            ("https://api.openai.com:443/v1/", "api.openai.com"),
            (
                "https://generativelanguage.googleapis.com/v1beta/openai/",
                "generativelanguage.googleapis.com",
            ),
        ):
            with self.subTest(endpoint=endpoint):
                self.assertEqual(probe.approved_api_host(endpoint), expected_host)
        for endpoint in (
            "http://api.openai.com/v1",
            "https://api.openai.com.evil.invalid/v1",
            "https://secret@api.openai.com/v1",
            "https://api.openai.com/v1?key=PRIVATE",
            "https://api.openai.com/v1#PRIVATE",
            "https://api.openai.com:444/v1",
            "https://api.openai.com:invalid/v1",
        ):
            with self.subTest(endpoint=endpoint):
                with self.assertRaisesRegex(
                    probe.ProbeFailure, "^unexpected_hosted_endpoint$"
                ):
                    probe.approved_api_host(endpoint)

    def test_private_config_rejects_placeholder_duplicate_or_untrusted_origin(self):
        base = "OPENAI_API_KEY=secret-value\nAI_MODEL=gemini-test\nAI_BASE_URL=https://generativelanguage.googleapis.com/v1beta/openai/\n"
        variants = [
            base.replace("secret-value", "YOUR_API_KEY"),
            base + "OPENAI_API_KEY=other\n",
            base.replace("generativelanguage.googleapis.com", "attacker.invalid"),
            base.replace("/v1beta/openai/", "/v1beta/openai/?key=PRIVATE"),
        ]
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "private.env"
            for text in variants:
                path.write_text(text, encoding="utf-8")
                with self.assertRaises(probe.ProbeFailure):
                    probe.read_private_config(path)

    def test_parent_timeout_has_no_false_acceptance_and_hides_subprocess_text(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            output = root / "report.json"
            with (
                patch.object(probe, "ROOT", root),
                patch.object(
                    probe.subprocess,
                    "run",
                    side_effect=subprocess.TimeoutExpired(
                        "PRIVATE COMMAND", 91, output="PRIVATE OUTPUT"
                    ),
                ),
            ):
                with redirect_stdout(io.StringIO()):
                    result = probe.main(["--output", str(output)])
            report = json.loads(output.read_text())
        self.assertEqual(result, 1)
        self.assertFalse(report["passed"])
        self.assertFalse(report["full_acceptance_passed"])
        self.assertFalse(report["wire_protocols_tested"])
        self.assertTrue(report["original_acceptance_hold"])
        self.assertEqual(report["failure"], {"type": "TimeoutExpired"})
        self.assertNotIn("PRIVATE", json.dumps(report))

    def test_parent_accepts_only_successful_child_component_result(self):
        def fake_child(command, **kwargs):
            target = Path(command[command.index("--worker-directory") + 1])
            (target / "component-result.json").write_text(
                '{"passed": true}', encoding="utf-8"
            )
            return SimpleNamespace(returncode=0)

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            output = root / "report.json"
            with (
                patch.object(probe, "ROOT", root),
                patch.object(probe.subprocess, "run", side_effect=fake_child),
            ):
                with redirect_stdout(io.StringIO()):
                    self.assertEqual(probe.main(["--output", str(output)]), 0)
            report = json.loads(output.read_text())
            self.assertTrue(report["passed"])
            self.assertFalse(report["full_acceptance_passed"])
            self.assertFalse(report["docker_tested"])
            self.assertEqual(report["child_process_deadline_seconds"], 91)

    def test_actual_sources_and_physics_load_without_linux_core_or_any_credential(self):
        code = r"""
import json, os, sys, tempfile, time
from pathlib import Path
from migration import probe_hosted_engine as probe
with tempfile.TemporaryDirectory() as directory:
    os.environ['OPENAI_API_KEY'] = ''
    os.environ['AI_BASE_URL'] = ''
    os.environ['STATE_FILE_PATH'] = str(Path(directory) / 'state.json')
    os.environ['CONPOT_EVENTS_LOG_PATH'] = str(Path(directory) / 'events.json')
    os.environ.pop('CONPOT_DISABLE_PHYSICS_THREAD', None)
    plant, logger = probe.load_actual_components()
    assert plant.client is None
    assert getattr(sys.modules['conpot.core'], '__file__', None) is None
    assert Path(plant.__file__).resolve() == (probe.ROOT / 'conpot/protocols/modbus/ai_honeypot.py').resolve()
    plant.save_permanent_state(plant._normalize_state(None))
    try:
        plant.start_physics_engine()
        deadline = time.monotonic() + 5
        while plant.load_permanent_state()['last_physics_update'] is None and time.monotonic() < deadline:
            time.sleep(0.05)
        assert plant.load_permanent_state()['last_physics_update'] is not None
        logger.log_event({'event_type': 'offline_component_loader_test'})
    finally:
        plant.stop_background_workers(timeout=2)
        logger.unified_logger.close()
    events = [json.loads(line) for line in (Path(directory) / 'events.json').read_text().splitlines()]
    assert any(event['event_type'] == 'offline_component_loader_test' for event in events)
    assert not any(event['event_type'] == 'ai_telemetry' for event in events)
"""
        environment = dict(os.environ, OPENAI_API_KEY="", AI_BASE_URL="")
        result = subprocess.run(
            [sys.executable, "-c", code],
            cwd=probe.ROOT,
            env=environment,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            timeout=15,
            check=False,
        )
        self.assertEqual(
            result.returncode, 0, "credential-free actual-source/lifecycle check failed"
        )

    def test_existing_report_is_not_overwritten_and_never_launches_child(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "report.json"
            output.write_text("original", encoding="utf-8")
            with (
                patch.object(probe.subprocess, "run") as run,
                redirect_stderr(io.StringIO()),
            ):
                with self.assertRaises(SystemExit):
                    probe.main(["--output", str(output)])
                run.assert_not_called()
            self.assertEqual(output.read_text(), "original")


if __name__ == "__main__":
    unittest.main()
