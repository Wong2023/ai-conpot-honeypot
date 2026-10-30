"""Regression coverage for elapsed physics time and bounded AI sensor history."""

import json
import os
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


class TestPlantTimingHistory(unittest.TestCase):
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
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.state_file = os.path.join(self.directory.name, "plant.json")
        self.enterContext(patch.object(ai_honeypot, "STATE_FILE", self.state_file))
        self.enterContext(patch.object(ai_honeypot, "client", None))
        self.enterContext(patch.object(ai_honeypot, "log_plant_observation"))
        self.enterContext(patch.object(ai_honeypot, "log_hacker_action"))
        self.enterContext(patch.object(ai_honeypot, "log_plant_state_change"))
        self.enterContext(patch.object(ai_honeypot, "log_ai_telemetry"))
        self.enterContext(patch.object(ai_honeypot, "AI_IN_FLIGHT", False))

    def state(self):
        return ai_honeypot._normalize_state(
            {
                "analog_inputs": {"30001": 70.0, "30002": 2.8, "30003": 75.0},
                "coils": {"1": 0, "2": 0},
                "last_update": 1.0,
            }
        )

    def test_old_json_loads_without_losing_values(self):
        legacy = {
            "analog_inputs": {"30001": 81.5},
            "coils": {"1": 1},
            "last_update": 20.0,
            "recent_history": [{"event": "old command"}],
        }
        with open(self.state_file, "w", encoding="utf-8") as handle:
            json.dump(legacy, handle)

        state = ai_honeypot.load_permanent_state()

        self.assertEqual(state["analog_inputs"]["30001"], 81.5)
        self.assertEqual(state["coils"]["1"], 1)
        self.assertEqual(state["recent_history"], legacy["recent_history"])
        self.assertEqual(state["sensor_history"], [])

    def test_saving_preserves_last_physics_calculation_time(self):
        state = self.state()
        state["last_physics_update"] = 100.0

        with patch.object(ai_honeypot.time, "time", return_value=999.0):
            ai_honeypot.save_permanent_state(state)
        restored = ai_honeypot.load_permanent_state()

        self.assertEqual(restored["last_update"], 999.0)
        self.assertEqual(restored["last_physics_update"], 100.0)

    def test_physics_uses_actual_intervals_despite_saves_and_wall_clock_jump(self):
        state = self.state()
        ai_honeypot.save_permanent_state(state)
        wall_time = [10000.0]
        sleeps = [0]

        def sleep_with_unrelated_save(_seconds):
            sleeps[0] += 1
            if sleeps[0] > 2:
                raise RuntimeError("stop physics")
            # A save immediately before each tick must not consume physics time.
            # The second tick also sees a wall-clock correction backwards.
            wall_time[0] = 10000.0 if sleeps[0] == 1 else 9000.0
            ai_honeypot.save_permanent_state(ai_honeypot.load_permanent_state())

        with (
            patch.object(
                ai_honeypot.time, "sleep", side_effect=sleep_with_unrelated_save
            ),
            patch.object(ai_honeypot.time, "time", side_effect=lambda: wall_time[0]),
            patch.object(
                ai_honeypot.time, "monotonic", side_effect=[100.0, 102.0, 108.0]
            ),
        ):
            with self.assertRaisesRegex(RuntimeError, "stop physics"):
                ai_honeypot.physics_simulation_loop()

        restored = ai_honeypot.load_permanent_state()
        self.assertAlmostEqual(restored["analog_inputs"]["30001"], 70.8)
        self.assertAlmostEqual(restored["analog_inputs"]["30002"], 2.832)
        self.assertEqual(restored["last_physics_update"], 9000.0)

    def test_restart_resumes_saved_state_without_integrating_downtime(self):
        state = self.state()
        state["last_update"] = 1.0
        state["last_physics_update"] = 1.0
        with open(self.state_file, "w", encoding="utf-8") as handle:
            json.dump(state, handle)

        with (
            patch.object(
                ai_honeypot.time,
                "sleep",
                side_effect=[None, RuntimeError("stop physics")],
            ),
            patch.object(ai_honeypot.time, "monotonic", side_effect=[700.0, 702.0]),
            patch.object(ai_honeypot.time, "time", return_value=100000.0),
        ):
            with self.assertRaisesRegex(RuntimeError, "stop physics"):
                ai_honeypot.physics_simulation_loop()

        restored = ai_honeypot.load_permanent_state()
        self.assertEqual(restored["analog_inputs"]["30001"], 70.2)
        self.assertEqual(restored["last_physics_update"], 100000.0)

    def test_history_records_every_six_seconds_and_survives_save_reload(self):
        state = self.state()
        ai_honeypot.save_permanent_state(state)
        wall_time = [98.0]

        def sleep_until_next_tick(_seconds):
            wall_time[0] += 2.0
            if wall_time[0] > 112.0:
                raise RuntimeError("stop physics")

        with (
            patch.object(ai_honeypot.time, "sleep", side_effect=sleep_until_next_tick),
            patch.object(ai_honeypot.time, "time", side_effect=lambda: wall_time[0]),
            patch.object(
                ai_honeypot.time,
                "monotonic",
                side_effect=[0.0, 2.0, 4.0, 6.0, 8.0, 10.0, 12.0, 14.0],
            ),
        ):
            with self.assertRaisesRegex(RuntimeError, "stop physics"):
                ai_honeypot.physics_simulation_loop()
        state = ai_honeypot.load_permanent_state()

        self.assertEqual(
            [entry["time"] for entry in state["sensor_history"]],
            [100.0, 106.0, 112.0],
        )
        for entry, expected in zip(state["sensor_history"], [70.2, 70.8, 71.4]):
            self.assertAlmostEqual(entry["temp"], expected)
        for entry in state["sensor_history"]:
            self.assertIn("pressure", entry)
            self.assertIn("water", entry)
            self.assertEqual(entry["cooling"], 0)
            self.assertEqual(entry["feed"], 0)

    def test_history_expires_after_ninety_seconds_even_between_samples(self):
        state = self.state()
        for timestamp in range(100, 197, 6):
            ai_honeypot._record_sensor_snapshot(state, float(timestamp))

        self.assertEqual(
            [entry["time"] for entry in state["sensor_history"]],
            [float(timestamp) for timestamp in range(106, 197, 6)],
        )
        self.assertEqual(len(state["sensor_history"]), 16)

        ai_honeypot._prune_sensor_history(state, 198.0)
        self.assertEqual(state["sensor_history"][0]["time"], 112.0)
        self.assertTrue(
            all(198.0 - entry["time"] <= 90.0 for entry in state["sensor_history"])
        )

    def test_idle_tick_prunes_expired_history_before_next_sample_is_due(self):
        state = self.state()
        ai_honeypot._record_sensor_snapshot(state, 10.0)
        ai_honeypot.save_permanent_state(state)

        with (
            patch.object(
                ai_honeypot.time,
                "sleep",
                side_effect=[None, None, RuntimeError("stop physics")],
            ),
            patch.object(ai_honeypot.time, "monotonic", side_effect=[0.0, 2.0, 6.0]),
            patch.object(
                ai_honeypot.time, "time", side_effect=[98.0, 98.0, 102.0, 102.0]
            ),
        ):
            with self.assertRaisesRegex(RuntimeError, "stop physics"):
                ai_honeypot.physics_simulation_loop()

        restored = ai_honeypot.load_permanent_state()
        self.assertEqual(restored["last_physics_update"], 102.0)
        self.assertEqual(
            [entry["time"] for entry in restored["sensor_history"]], [98.0]
        )

    def test_delayed_tick_records_only_real_samples_without_backfilling(self):
        ai_honeypot.save_permanent_state(self.state())

        with (
            patch.object(
                ai_honeypot.time,
                "sleep",
                side_effect=[None, None, RuntimeError("stop physics")],
            ),
            patch.object(ai_honeypot.time, "monotonic", side_effect=[0.0, 2.0, 22.0]),
            patch.object(
                ai_honeypot.time, "time", side_effect=[100.0, 100.0, 120.0, 120.0]
            ),
        ):
            with self.assertRaisesRegex(RuntimeError, "stop physics"):
                ai_honeypot.physics_simulation_loop()

        restored = ai_honeypot.load_permanent_state()
        self.assertEqual(restored["analog_inputs"]["30001"], 72.2)
        self.assertEqual(
            [entry["time"] for entry in restored["sensor_history"]], [100.0, 120.0]
        )

    def test_event_flood_does_not_evict_sensor_history(self):
        state = self.state()
        for timestamp in (100.0, 106.0, 112.0):
            ai_honeypot._record_sensor_snapshot(state, timestamp)

        with patch.object(ai_honeypot.time, "time", return_value=114.0):
            for index in range(30):
                ai_honeypot._record_history_entry(state, f"command {index}")
        ai_honeypot.save_permanent_state(state)
        restored = ai_honeypot.load_permanent_state()

        self.assertEqual(len(restored["recent_history"]), 15)
        self.assertEqual(
            [entry["time"] for entry in restored["sensor_history"]],
            [100.0, 106.0, 112.0],
        )

    def test_ai_snapshot_age_comes_from_physics_before_the_save(self):
        state = self.state()
        state["last_physics_update"] = 100.0
        with (
            patch.object(ai_honeypot, "client", object()),
            patch.object(ai_honeypot.time, "time", return_value=999.0),
            patch.object(ai_honeypot.threading, "Thread") as thread,
        ):
            ai_honeypot._trigger_ai_refresh(state, 112.0)

        snapshot, snapshot_age, _context = thread.call_args.kwargs["args"]
        self.assertEqual(snapshot_age, 12.0)
        self.assertEqual(snapshot["snapshot_time"], 112.0)
        self.assertEqual(snapshot["last_physics_update"], 100.0)
        self.assertEqual(state["last_ai_update"], 112.0)
        thread.return_value.start.assert_called_once_with()

    def test_ai_reviews_history_without_integrating_elapsed_time_twice(self):
        state = self.state()
        state["last_physics_update"] = 112.0
        for timestamp in (100.0, 106.0, 112.0):
            ai_honeypot._record_sensor_snapshot(state, timestamp)
        ai_honeypot.save_permanent_state(state)
        snapshot = json.loads(json.dumps(state))
        snapshot["snapshot_time"] = 112.0
        response = SimpleNamespace(
            choices=[
                SimpleNamespace(
                    message=SimpleNamespace(
                        content=json.dumps(
                            {
                                "30001": 70.0,
                                "30002": 2.8,
                                "30003": 75.0,
                                "engineer_comment": "Cooling is off.",
                            }
                        )
                    )
                )
            ]
        )
        create = Mock(return_value=response)
        fake_client = SimpleNamespace(
            chat=SimpleNamespace(completions=SimpleNamespace(create=create))
        )

        with (
            patch.object(ai_honeypot, "client", fake_client),
            patch.object(ai_honeypot.time, "time", return_value=112.0),
            patch.object(
                ai_honeypot,
                "_compute_baseline_math",
                wraps=ai_honeypot._compute_baseline_math,
            ) as baseline,
        ):
            ai_honeypot._ai_refresh_worker(snapshot, 12.0)

        baseline.assert_called_once_with(snapshot, 0.0)
        restored = ai_honeypot.load_permanent_state()
        self.assertEqual(restored["analog_inputs"], state["analog_inputs"])
        self.assertEqual(len(restored["sensor_history"]), 3)
        self.assertFalse(ai_honeypot.AI_IN_FLIGHT)
        prompt = create.call_args.kwargs["messages"][1]["content"]
        self.assertIn("70.0", prompt)
        self.assertIn("2.80", prompt)
        self.assertIn("90", prompt)
        self.assertIn("12.0s ago", prompt)
        self.assertIn("6.0s ago", prompt)
        self.assertNotIn("Time Passed:", prompt)
        self.assertIn("do not advance time again", prompt.lower())


if __name__ == "__main__":
    unittest.main()
