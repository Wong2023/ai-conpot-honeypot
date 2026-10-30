"""Internal precision regressions with isolated state and mocked AI responses."""

import json
import os
import struct
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

with patch.dict(
    os.environ,
    {
        "CONPOT_DISABLE_PHYSICS_THREAD": "1",
        "OPENAI_API_KEY": "",
        "AI_BASE_URL": "",
    },
):
    from conpot.protocols.modbus import ai_honeypot
    from conpot.protocols.s7comm.s7 import S7


class TestPlantPrecision(unittest.TestCase):
    def setUp(self):
        # Replace the engine's clock reference, never the shared time module.
        self.enterContext(
            patch.object(
                ai_honeypot,
                "time",
                SimpleNamespace(
                    time=time.time,
                    monotonic=time.monotonic,
                    sleep=time.sleep,
                    perf_counter=time.perf_counter,
                ),
            )
        )
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.enterContext(
            patch.object(
                ai_honeypot, "STATE_FILE", os.path.join(directory.name, "plant.json")
            )
        )
        self.enterContext(patch.object(ai_honeypot, "client", None))
        self.enterContext(patch.object(ai_honeypot, "AI_IN_FLIGHT", False))
        for name in (
            "log_plant_observation",
            "log_hacker_action",
            "log_plant_state_change",
            "log_cache_telemetry",
        ):
            self.enterContext(patch.object(ai_honeypot, name))
        self.ai_log = self.enterContext(patch.object(ai_honeypot, "log_ai_telemetry"))

    def state(self, temperature=70.0, level=75.0, cooling=0, feed=0):
        return ai_honeypot._normalize_state(
            {
                "analog_inputs": {
                    "30001": temperature,
                    "30002": temperature * 0.04,
                    "30003": level,
                },
                "coils": {"1": cooling, "2": feed},
            }
        )

    def assert_sensors_close(self, state, expected):
        for register, value in zip(("30001", "30002", "30003"), expected):
            self.assertAlmostEqual(
                state["analog_inputs"][register], value, delta=1e-10, msg=register
            )

    def run_ai(self, state, proposed, during_request=None):
        """Run the real merge path while replacing only the network request."""
        ai_honeypot.save_permanent_state(state)
        snapshot = json.loads(json.dumps(state))
        snapshot["snapshot_time"] = 100.0
        response = SimpleNamespace(
            choices=[
                SimpleNamespace(message=SimpleNamespace(content=json.dumps(proposed)))
            ]
        )

        def respond(**_kwargs):
            if during_request is not None:
                during_request()
            return response

        create = Mock(side_effect=respond)
        fake_client = SimpleNamespace(
            chat=SimpleNamespace(completions=SimpleNamespace(create=create))
        )
        with (
            patch.object(ai_honeypot, "client", fake_client),
            patch.object(ai_honeypot, "AI_IN_FLIGHT", True),
        ):
            ai_honeypot._ai_refresh_worker(snapshot, 0.0)
            self.assertFalse(ai_honeypot.AI_IN_FLIGHT)

        create.assert_called_once()
        self.assertEqual(self.ai_log.call_args.kwargs["status"], "success")
        return ai_honeypot.load_permanent_state()

    def test_one_minute_preserves_evaporation_cooling_and_feed_rates(self):
        # All scenarios stay above the evaporation threshold and below bounds.
        cases = (
            (0, 0, (76.0, 3.04, 74.4)),
            (1, 0, (65.2, 2.608, 74.4)),
            (0, 1, (76.0, 3.04, 83.4)),
            (1, 1, (65.2, 2.608, 83.4)),
        )
        for cooling, feed, expected in cases:
            with self.subTest(cooling=cooling, feed=feed):
                state = self.state(cooling=cooling, feed=feed)
                for _ in range(30):
                    ai_honeypot.fallback_if_ai_failed_or_throttled(state, 2.0)
                    ai_honeypot.save_permanent_state(state)
                    state = ai_honeypot.load_permanent_state()
                self.assert_sensors_close(state, expected)

    def test_time_partition_does_not_change_result_away_from_thresholds(self):
        for cooling, feed in ((0, 0), (1, 0), (0, 1), (1, 1)):
            whole_minute = self.state(cooling=cooling, feed=feed)
            ai_honeypot.fallback_if_ai_failed_or_throttled(whole_minute, 60.0)
            expected = tuple(whole_minute["analog_inputs"].values())
            for intervals in ([2.0] * 30, [0.25] * 240, [0.3, 1.7, 4.0] * 10):
                with self.subTest(cooling=cooling, feed=feed, ticks=len(intervals)):
                    state = self.state(cooling=cooling, feed=feed)
                    for interval in intervals:
                        ai_honeypot.fallback_if_ai_failed_or_throttled(state, interval)
                    self.assert_sensors_close(state, expected)

    def test_physics_still_enforces_existing_limits(self):
        cases = (
            (self.state(94.95, 99.95, feed=1), (95.0, 3.8, 100.0)),
            (self.state(25.05, 75.0, cooling=1), (25.0, 1.0, 75.0)),
            (self.state(70.0, 0.05), (76.0, 3.04, 0.0)),
        )
        for state, expected in cases:
            with self.subTest(expected=expected):
                ai_honeypot.fallback_if_ai_failed_or_throttled(state, 60.0)
                self.assert_sensors_close(state, expected)

    def test_json_and_both_histories_retain_fractional_sensor_values(self):
        state = self.state(70.123456789, 75.987654321)
        ai_honeypot.fallback_if_ai_failed_or_throttled(state, 0.25)
        expected = dict(state["analog_inputs"])
        with patch.object(ai_honeypot.time, "time", return_value=100.0):
            ai_honeypot._record_history_entry(state, "Precision observation")
            ai_honeypot._record_sensor_snapshot(state, 100.0)
            ai_honeypot.save_permanent_state(state)

        restored = ai_honeypot.load_permanent_state()
        self.assertEqual(restored["analog_inputs"], expected)
        for history in ("recent_history", "sensor_history"):
            entry = restored[history][0]
            self.assertEqual(entry["temp"], expected["30001"])
            self.assertEqual(entry["pressure"], expected["30002"])
            self.assertEqual(entry["water"], expected["30003"])

    def test_fractional_noop_ai_response_preserves_exact_sensor_values(self):
        state = self.state(70.123456789, 75.987654321)
        expected = dict(state["analog_inputs"])

        restored = self.run_ai(state, expected)

        self.assertEqual(restored["analog_inputs"], expected)

    def test_ai_preserves_subdecimal_adjustments(self):
        state = self.state(70.1234, 75.5678)
        proposed = {"30001": 70.146856, "30002": 2.809503, "30003": 75.554344}

        restored = self.run_ai(state, proposed)

        self.assert_sensors_close(restored, (70.146856, 2.809503, 75.554344))

    def test_ai_keeps_noise_bounds_and_sensor_limits(self):
        cases = (
            (self.state(70.1234, 75.5678), 1000.0, (70.3234, 3.004936, 75.7678)),
            (self.state(70.1234, 75.5678), -1000.0, (69.9234, 2.604936, 75.3678)),
            (self.state(94.95, 99.95), 1000.0, (95.0, 3.998, 100.0)),
            (self.state(20.05, 0.05), -1000.0, (20.0, 0.602, 0.0)),
        )
        for state, proposal, expected in cases:
            with self.subTest(expected=expected):
                proposed = {register: proposal for register in state["analog_inputs"]}
                restored = self.run_ai(state, proposed)
                self.assert_sensors_close(restored, expected)

    def test_ai_does_not_overwrite_fractional_physics_during_request(self):
        # The shorter interval changes every sensor by less than 0.01;
        # the normal two-second tick changes pressure by only 0.008 bar.
        for interval in (0.05, 2.0):
            with self.subTest(interval=interval):
                state = self.state(70.1234, 75.5678)
                expected = {}

                def physics_during_request():
                    with ai_honeypot.STATE_LOCK:
                        current = ai_honeypot.load_permanent_state()
                        ai_honeypot.fallback_if_ai_failed_or_throttled(
                            current, interval
                        )
                        expected.update(current["analog_inputs"])
                        ai_honeypot.save_permanent_state(current)

                proposed = {
                    register: value + 0.1
                    for register, value in state["analog_inputs"].items()
                }
                restored = self.run_ai(state, proposed, physics_during_request)

                self.assertEqual(restored["analog_inputs"], expected)
                self.assertNotEqual(expected, state["analog_inputs"])

    def test_ai_preserves_small_and_large_s7_sensor_writes_during_request(self):
        for forced_level in (75.01, 12.34):
            with self.subTest(forced_level=forced_level):
                state = self.state(70.1234, 75.006)

                def write_during_request():
                    ai_honeypot.s7_apply_db_write(8, struct.pack(">f", forced_level))

                restored = self.run_ai(
                    state, dict(state["analog_inputs"]), write_during_request
                )

                self.assertEqual(restored["analog_inputs"]["30003"], forced_level)
                self.assertEqual(restored["last_ai_update"], 0)

    def test_existing_modbus_integer_and_s7_real_encodings_are_unchanged(self):
        state = self.state(70.1234, 75.5678)
        ai_honeypot.save_permanent_state(state)

        modbus = tuple(
            int(ai_honeypot.process_hacker_action("READ_ANALOG", register), 16)
            for register in ("30001", "30002", "30003")
        )
        self.assertEqual(modbus, (70, 3, 76))
        self.assertEqual(
            ai_honeypot.s7_get_sensor_floats(),
            tuple(state["analog_inputs"].values()),
        )
        image = S7._build_db_image()
        sensors = struct.unpack(">fff", image[:12])
        for observed, expected in zip(sensors, (70.1234, 2.804936, 75.5678)):
            self.assertAlmostEqual(observed, expected, delta=1e-5)
        self.assertEqual(
            ai_honeypot.load_permanent_state()["analog_inputs"], state["analog_inputs"]
        )


if __name__ == "__main__":
    unittest.main()
