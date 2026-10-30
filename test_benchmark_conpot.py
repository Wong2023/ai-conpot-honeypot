"""Offline regression checks for the packaged benchmark contract."""

import struct
import json
import unittest
from pathlib import Path
from unittest.mock import patch

import benchmark_conpot as runner


class TestBenchmarkPackage(unittest.TestCase):
    def test_modbus_packet_and_response_validation(self):
        request = runner._build_request(17)
        transaction, protocol, length, unit = struct.unpack(">HHHB", request[:7])
        self.assertEqual((transaction, protocol, length, unit), (17, 0, 6, 2))
        self.assertEqual(request[7:], struct.pack(">BHH", 4, 30001, 3))
        response = b"\x04\x06" + struct.pack(">HHH", 80, 3, 40)
        header = struct.pack(">HHHB", 17, 0, len(response) + 1, 2)
        self.assertEqual(runner._validate_response(header, response, 17), "success")
        self.assertEqual(runner._validate_response(header, response, 18), "error")
        self.assertEqual(runner._validate_response(header, response[:-1], 17), "error")

    @patch.object(runner, "_command_output", return_value=None)
    def test_missing_git_is_not_recorded_as_clean(self, _command):
        provenance = runner._common_provenance()
        self.assertEqual(provenance["git_commit"], "unknown")
        self.assertIsNone(provenance["git_dirty"])

    @patch.object(runner, "_command_output", return_value=None)
    def test_original_provenance_uses_selected_ref(self, _command):
        target = runner.VariantTarget("original", "localhost", 5021, 1102, "stock")
        provenance = runner._target_provenance(
            target,
            {"git_commit": "unknown"},
            ai_mode="unknown",
            ai_model="unknown",
            original_ref="selected-upstream-ref",
        )
        self.assertEqual(provenance["upstream_ref"], "selected-upstream-ref")

    @patch.object(runner, "_command_output", return_value=None)
    def test_ai_framework_is_not_its_source_revision(self, _command):
        target = runner.VariantTarget("ai", "localhost", 5020, 102, "isolated-ai")
        provenance = runner._target_provenance(
            target,
            {"git_commit": "fork-source-revision", "git_dirty": True},
            ai_mode="disabled",
            ai_model="unused",
            original_ref=runner.ORIGINAL_UPSTREAM_REF,
        )
        self.assertEqual(provenance["framework_revision"], runner.ORIGINAL_UPSTREAM_REF)
        self.assertEqual(provenance["upstream_ref"], runner.ORIGINAL_UPSTREAM_REF)
        self.assertEqual(provenance["source_revision"], "fork-source-revision")
        self.assertEqual(provenance["framework_version"], "1.0.0")
        self.assertEqual(provenance["framework_evidence"], "configured_build_ref")
        self.assertEqual(provenance["container_name"], "isolated-ai")

    @patch.object(runner, "_command_output")
    def test_image_labels_override_configured_framework(self, command):
        command.side_effect = [
            json.dumps(
                [
                    {
                        "Id": "container123456",
                        "Image": "sha256:image",
                        "Config": {
                            "Image": "isolated:tested",
                            "Labels": {
                                "org.conpot.upstream-revision": "verified-ref",
                                "org.conpot.framework-version": "1.0.0",
                                "org.opencontainers.image.revision": "verified-source",
                            },
                        },
                    }
                ]
            ),
            json.dumps([{"RepoDigests": ["image@sha256:verified"]}]),
        ]
        target = runner.VariantTarget(
            "original", "localhost", 5021, 1102, "isolated-stock"
        )
        provenance = runner._target_provenance(
            target,
            {"git_commit": "runner-source"},
            ai_mode="disabled",
            ai_model="unused",
            original_ref="configured-ref",
        )
        self.assertEqual(provenance["framework_revision"], "verified-ref")
        self.assertEqual(provenance["source_revision"], "verified-source")
        self.assertEqual(provenance["framework_evidence"], "image_labels")
        self.assertEqual(provenance["image_digest"], "image@sha256:verified")
        self.assertEqual(provenance["git_commit"], "runner-source")

    def test_docker_job_propagates_the_build_ref(self):
        compose = Path(__file__).with_name("docker-compose.yml").read_text()
        ref = "${UPSTREAM_CONPOT_REF:-" + runner.ORIGINAL_UPSTREAM_REF + "}"
        self.assertGreaterEqual(compose.count(ref), 2)
        self.assertIn('      - --original-ref\n      - "' + ref + '"', compose)

    def test_measured_summary_and_samples_keep_failures(self):
        samples = []

        def request(_target, _timeout, transaction):
            status = "success" if transaction == 1 else "timeout"
            return runner.RequestResult(status, 2.0, "2026-10-01T00:00:00Z")

        result = runner.run_target(
            runner.Target("original", "unused", 0, "stock"),
            experiment_id="test",
            experiment_name="offline test",
            round_number=1,
            execution_order=1,
            requests=2,
            concurrency=1,
            warmup=0,
            timeout=1,
            sample_resources=False,
            workload=runner.Workload("modbus", "read", "test-workload", request),
            sample_sink=samples.append,
        )
        metrics = result["benchmark"]
        self.assertEqual(metrics["success_rate"], 50.0)
        self.assertEqual(metrics["timeout_count"], 1)
        self.assertEqual(metrics["latency_sample_count"], 1)
        self.assertEqual(metrics["resource_sample_count"], 0)
        self.assertNotIn("cpu_percent", metrics)
        self.assertFalse(metrics["synthetic"])
        self.assertEqual(metrics["validation_status"], "fail")
        self.assertEqual(len(samples), 2)
        self.assertEqual(
            {sample["benchmark_sample"]["status"] for sample in samples},
            {"success", "timeout"},
        )

    def test_warmup_failures_fail_acceptance_without_changing_measured_metrics(self):
        calls = []
        samples = []

        def request(_target, _timeout, transaction):
            calls.append(transaction)
            if transaction == 1:
                return runner.RequestResult(
                    "timeout",
                    3000.0,
                    "2026-10-01T00:00:01Z",
                    "TimeoutError",
                    "timed out",
                )
            if transaction == 2:
                return runner.RequestResult(
                    "error",
                    999.0,
                    "2026-10-01T00:00:02Z",
                    "ConnectionResetError",
                    "connection reset by peer",
                )
            return runner.RequestResult("success", 2.0, "2026-10-01T00:00:03Z")

        result = runner.run_target(
            runner.Target("original", "unused", 0, "stock"),
            experiment_id="warmup-test",
            experiment_name="offline warmup test",
            round_number=1,
            execution_order=1,
            requests=2,
            concurrency=1,
            warmup=2,
            timeout=3,
            sample_resources=False,
            workload=runner.Workload("s7comm", "negotiate", "test", request),
            sample_sink=samples.append,
        )
        metrics = result["benchmark"]
        self.assertEqual(calls, [1, 2, 3, 4])
        self.assertEqual(metrics["request_count"], 2)
        self.assertEqual(metrics["successful_request_count"], 2)
        self.assertEqual(metrics["success_rate"], 100.0)
        self.assertEqual(metrics["error_count"], 0)
        self.assertEqual(metrics["latency_p95_ms"], 2.0)
        self.assertEqual(metrics["latency_sample_count"], 2)
        self.assertEqual(metrics["warmup_count"], 2)
        self.assertEqual(metrics["warmup_successful_request_count"], 0)
        self.assertEqual(metrics["warmup_failure_count"], 2)
        self.assertEqual(
            metrics["warmup_status_counts"],
            {
                "success": 0,
                "timeout": 1,
                "protocol_error": 0,
                "error": 1,
            },
        )
        self.assertEqual(metrics["warmup_validation_status"], "fail")
        self.assertEqual(metrics["validation_status"], "fail")
        failures = metrics["warmup_failures"]
        self.assertEqual([item["transaction_id"] for item in failures], [1, 2])
        self.assertEqual(failures[0]["error_type"], "TimeoutError")
        self.assertEqual(failures[1]["error_message"], "connection reset by peer")
        self.assertEqual(failures[1]["timestamp"], "2026-10-01T00:00:02Z")
        self.assertEqual(len(samples), 2)
        self.assertEqual(
            [item["benchmark_sample"]["transaction_id"] for item in samples], [3, 4]
        )

    def test_successful_warmups_are_counted_but_excluded_from_latency(self):
        result = runner.run_target(
            runner.Target("original", "unused", 0, "stock"),
            experiment_id="warmup-pass",
            experiment_name="offline warmup pass",
            round_number=1,
            execution_order=1,
            requests=1,
            concurrency=1,
            warmup=2,
            timeout=3,
            sample_resources=False,
            workload=runner.Workload(
                "modbus",
                "read",
                "test",
                lambda _target, _timeout, transaction: runner.RequestResult(
                    "success",
                    900.0 if transaction <= 2 else 3.0,
                ),
            ),
        )
        metrics = result["benchmark"]
        self.assertEqual(metrics["warmup_successful_request_count"], 2)
        self.assertEqual(len(metrics["warmup_request_results"]), 2)
        self.assertEqual(
            [row["status"] for row in metrics["warmup_request_results"]],
            ["success", "success"],
        )
        self.assertEqual(metrics["warmup_failure_count"], 0)
        self.assertEqual(metrics["warmup_failures"], [])
        self.assertEqual(metrics["warmup_validation_status"], "pass")
        self.assertEqual(metrics["validation_status"], "pass")
        self.assertEqual(metrics["latency_p95_ms"], 3.0)
        self.assertEqual(metrics["latency_sample_count"], 1)

    def test_protocol_request_failures_keep_exception_details(self):
        target = runner.Target("original", "unused", 0, "stock")
        for method, dependency in (
            (runner._one_request, "_modbus_exchange"),
            (runner._one_s7_request, "_s7_connect_and_negotiate"),
        ):
            for exception, status in (
                (TimeoutError("timed out"), "timeout"),
                (ConnectionResetError("connection reset by peer"), "error"),
            ):
                with self.subTest(
                    protocol=method.__name__, error=type(exception).__name__
                ):
                    with patch.object(runner, dependency, side_effect=exception):
                        result = method(target, 3, 1)
                    self.assertEqual(result.status, status)
                    self.assertEqual(result.error_type, type(exception).__name__)
                    self.assertEqual(result.error_message, str(exception))

    def test_modbus_rejection_keeps_validation_detail(self):
        with patch.object(
            runner, "_modbus_exchange", return_value=("protocol_error", b"\x84\x02")
        ):
            result = runner._one_request(
                runner.Target("original", "unused", 0, "stock"), 3, 1
            )
        self.assertEqual(result.status, "protocol_error")
        self.assertEqual(result.error_type, "ResponseValidationError")
        self.assertIn("protocol_error", result.error_message)


if __name__ == "__main__":
    unittest.main()
