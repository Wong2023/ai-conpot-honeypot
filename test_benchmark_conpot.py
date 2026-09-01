import struct
import unittest

from benchmark_conpot import (
    MODBUS_REGISTER_COUNT,
    MODBUS_UNIT,
    RequestResult,
    Target,
    Workload,
    _attach_comparison,
    _build_request,
    _cohens_d,
    _latency_statistics,
    _memory_to_mib,
    _pack_s7_job,
    _parse_s7_response,
    _percentile,
    _relative_change,
    _validate_response,
    run_target,
)


class BenchmarkHelpersTests(unittest.TestCase):
    def test_builds_same_valid_request_for_both_variants(self):
        request = _build_request(17)
        transaction_id, protocol_id, length, unit_id = struct.unpack(
            ">HHHB", request[:7]
        )
        self.assertEqual((transaction_id, protocol_id, unit_id), (17, 0, MODBUS_UNIT))
        self.assertEqual(length, len(request) - 6)
        self.assertEqual(request[7:], bytes.fromhex("0475310003"))

    def test_validates_success_and_protocol_exception(self):
        header = struct.pack(">HHHB", 9, 0, 9, MODBUS_UNIT)
        success = bytes([4, MODBUS_REGISTER_COUNT * 2]) + bytes(6)
        self.assertEqual(_validate_response(header, success, 9), "success")

        exception_header = struct.pack(">HHHB", 9, 0, 3, MODBUS_UNIT)
        self.assertEqual(
            _validate_response(exception_header, bytes([0x84, 2]), 9),
            "protocol_error",
        )

    def test_percentile_interpolates_and_handles_empty(self):
        self.assertIsNone(_percentile([], 0.95))
        self.assertEqual(_percentile([4], 0.95), 4)
        self.assertEqual(_percentile([1, 2, 3, 4], 0.5), 2.5)

    def test_latency_statistics_and_standardized_effect_size(self):
        stats = _latency_statistics([1.0, 2.0, 3.0, 4.0])
        self.assertEqual(stats["mean"], 2.5)
        self.assertAlmostEqual(stats["stddev"], 1.2909944487)
        self.assertEqual(stats["mad"], 1.0)
        self.assertLess(stats["ci95_low"], stats["mean"])
        self.assertGreater(stats["ci95_high"], stats["mean"])
        self.assertIsNone(_cohens_d(2.0, 0.0, 1, 1.0, 0.0, 1))
        self.assertAlmostEqual(_cohens_d(3.0, 1.0, 10, 2.0, 1.0, 10), 1.0)

    def test_parses_docker_memory_units(self):
        self.assertEqual(_memory_to_mib("512MiB"), 512)
        self.assertEqual(_memory_to_mib("1GiB"), 1024)
        self.assertAlmostEqual(_memory_to_mib("1024KiB"), 1)

    def test_builds_and_validates_s7_ack_data(self):
        request = _pack_s7_job(23, bytes.fromhex("f0000001000101e0"))
        self.assertEqual(request[:4], bytes.fromhex("03000019"))
        self.assertEqual(request[4:7], bytes.fromhex("02f080"))

        parameters = bytes.fromhex("f0000001000101e0")
        response = (
            bytes.fromhex("02f080")
            + struct.pack("!BBHHHHH", 0x32, 3, 0, 23, len(parameters), 0, 0)
            + parameters
        )
        parsed_parameters, parsed_data = _parse_s7_response(response, 23)
        self.assertEqual(parsed_parameters, parameters)
        self.assertEqual(parsed_data, b"")
        with self.assertRaises(ValueError):
            _parse_s7_response(response, 24)

    def test_attaches_ai_overhead_to_complete_pair(self):
        rows = [
            {
                "deployment": {"variant": "original"},
                "benchmark": {
                    "latency_p50_ms": 2.0,
                    "latency_p95_ms": 4.0,
                    "latency_p99_ms": 5.0,
                    "latency_mean_ms": 2.0,
                    "latency_stddev_ms": 0.5,
                    "latency_sample_count": 10,
                    "throughput_rps": 100.0,
                    "cpu_percent": 10.0,
                    "memory_mb": 100.0,
                },
            },
            {
                "deployment": {"variant": "ai"},
                "benchmark": {
                    "latency_p50_ms": 2.5,
                    "latency_p95_ms": 5.0,
                    "latency_p99_ms": 6.0,
                    "latency_mean_ms": 2.5,
                    "latency_stddev_ms": 0.5,
                    "latency_sample_count": 10,
                    "throughput_rps": 80.0,
                    "cpu_percent": 15.0,
                    "memory_mb": 120.0,
                },
            },
        ]
        _attach_comparison(rows)
        comparison = rows[1]["comparison"]
        self.assertTrue(comparison["pair_complete"])
        self.assertEqual(comparison["latency_p95_overhead_percent"], 25.0)
        self.assertEqual(comparison["latency_mean_overhead_percent"], 25.0)
        self.assertAlmostEqual(comparison["latency_cohens_d"], 1.0)
        self.assertEqual(comparison["throughput_change_percent"], -20.0)
        self.assertEqual(comparison["cpu_overhead_percent"], 50.0)
        self.assertEqual(_relative_change(12, 10), 20.0)
        self.assertIsNone(_relative_change(12, 0))

    def test_run_target_enforces_success_threshold_and_records_contract(self):
        def synthetic_request(_target, _timeout, transaction_id):
            status = "success" if transaction_id == 1 else "error"
            return RequestResult(status, float(transaction_id))

        workload = Workload(
            "test", "validated_operation", "controlled", synthetic_request
        )
        samples = []
        result = run_target(
            Target("original", "127.0.0.1", 1, "unused"),
            experiment_id="test-experiment",
            experiment_name="test",
            round_number=1,
            execution_order=1,
            requests=2,
            concurrency=1,
            warmup=0,
            timeout=1.0,
            sample_resources=False,
            workload=workload,
            success_threshold=100.0,
            provenance={"runner_version": "test"},
            sample_sink=samples.append,
        )
        benchmark = result["benchmark"]
        self.assertEqual(benchmark["success_rate"], 50.0)
        self.assertEqual(benchmark["failure_rate"], 50.0)
        self.assertEqual(benchmark["successful_request_count"], 1)
        self.assertEqual(benchmark["validation_status"], "fail")
        self.assertFalse(benchmark["consistency_passed"])
        self.assertFalse(benchmark["synthetic"])
        self.assertEqual(benchmark["latency_sample_count"], 1)
        self.assertEqual(benchmark["latency_mean_ms"], 1.0)
        self.assertEqual(result["provenance"]["runner_version"], "test")
        self.assertEqual(len(samples), 2)
        self.assertEqual(samples[0]["benchmark_sample"]["transaction_id"], 1)
        self.assertEqual(samples[1]["event"]["outcome"], "failure")


if __name__ == "__main__":
    unittest.main()
