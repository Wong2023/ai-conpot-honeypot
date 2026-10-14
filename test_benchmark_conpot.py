"""Offline regression checks for the packaged benchmark contract."""

import struct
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

    def test_docker_job_propagates_the_build_ref(self):
        compose = Path(__file__).with_name("docker-compose.yml").read_text()
        ref = "${UPSTREAM_CONPOT_REF:-" + runner.ORIGINAL_UPSTREAM_REF + "}"
        self.assertEqual(compose.count(ref), 2)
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


if __name__ == "__main__":
    unittest.main()
