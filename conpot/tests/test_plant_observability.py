"""Dashboard telemetry contracts that must hold without an AI provider."""

import json
import os
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

os.environ.setdefault("CONPOT_DISABLE_PHYSICS_THREAD", "1")

from conpot.core.unified_logger import (  # noqa: E402
    log_ics_request,
    log_plant_observation,
    unified_logger,
)
from conpot.protocols.modbus import ai_honeypot  # noqa: E402


class TestPlantObservability(unittest.TestCase):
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

    def test_write_marker_represents_accepted_requests_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            previous_path = unified_logger._target_path
            path = os.path.join(tmp, "events.ndjson")
            unified_logger._target_path = path
            try:
                log_ics_request(request_type="READ", function_code=4)
                log_ics_request(request_type="WRITE", function_code=5)
                log_ics_request(request_type="ERROR", function_code=5)
                log_ics_request(
                    request_type="WRITE", function_code=5, write_accepted=False
                )
                with open(path, encoding="utf-8") as handle:
                    events = [json.loads(line) for line in handle]
            finally:
                unified_logger._target_path = previous_path

        self.assertEqual(
            [event["ics"]["write_accepted"] for event in events],
            [None, True, False, False],
        )

    def test_observation_is_a_plant_metric_without_attacker_context(self):
        snapshot = {
            "temperature": 75.0,
            "pressure": 3.0,
            "water_level": 50.0,
            "cooling_pump": False,
            "feed_pump": True,
            "alarm_state": "NORMAL",
            "alarm_active": False,
            "active_alarms": [],
        }
        with tempfile.TemporaryDirectory() as tmp:
            previous_path = unified_logger._target_path
            path = os.path.join(tmp, "events.ndjson")
            unified_logger._target_path = path
            try:
                log_plant_observation(
                    plant_state=snapshot,
                    reason="startup",
                    sequence=1,
                    interval_seconds=30.0,
                )
                with open(path, encoding="utf-8") as handle:
                    event = json.loads(handle.readline())
            finally:
                unified_logger._target_path = previous_path

        self.assertEqual(event["event_type"], "plant_observation")
        self.assertEqual(event["plant_state"], snapshot)
        self.assertEqual(event["plant_observation"]["reason"], "startup")
        self.assertNotIn("source", event)
        self.assertNotIn("session_id", event)

    def test_physics_emits_startup_interval_and_alarm_transition(self):
        def state(temperature):
            return {
                "analog_inputs": {
                    "30001": temperature,
                    "30002": temperature * 0.04,
                    "30003": 75.0,
                },
                "coils": {"1": 0, "2": 0},
                "last_update": 1.0,
            }

        states = [state(25.0), state(25.0), state(25.0), state(90.0)]
        with (
            patch.object(ai_honeypot, "PLANT_TELEMETRY_INTERVAL", 30.0),
            patch.object(
                ai_honeypot.time,
                "sleep",
                side_effect=[None, None, None, None, RuntimeError("stop")],
            ),
            patch.object(ai_honeypot.time, "time", side_effect=[100, 105, 131, 135]),
            patch.object(ai_honeypot, "load_permanent_state", side_effect=states),
            patch.object(ai_honeypot, "save_permanent_state"),
            patch.object(ai_honeypot, "fallback_if_ai_failed_or_throttled"),
            patch.object(ai_honeypot, "log_plant_observation") as log_observation,
        ):
            with self.assertRaisesRegex(RuntimeError, "stop"):
                ai_honeypot.physics_simulation_loop()

        self.assertEqual(
            [call.kwargs["reason"] for call in log_observation.call_args_list],
            ["startup", "interval", "alarm_transition"],
        )
        self.assertEqual(
            [call.kwargs["sequence"] for call in log_observation.call_args_list],
            [1, 2, 3],
        )


if __name__ == "__main__":
    unittest.main()
