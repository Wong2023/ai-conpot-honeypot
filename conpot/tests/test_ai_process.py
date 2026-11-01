"""Behavioral contracts for AI-owned state; no provider or network calls."""

import copy
import json
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from conpot.core.plant_simulation import PlantStore, SimulationRuntime
from conpot.core.plant_models import (
    AttemptBudget,
    OpenAIBackend,
    strict_json,
    validate_transition,
)


class Clock:
    value = 0.0

    def __call__(self):
        return self.value


def transition(t=69.0, p=2.76, level=76.0, cooling=0, feed=0):
    return {
        "actual": {"30001": t, "30002": p, "30003": level},
        "pumps": {"1": cooling, "2": feed},
    }


class TestAIProcess(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name) / "factory_state.json"
        self.clock = Clock()
        self.store = PlantStore(self.path, clock=self.clock)
        self.store.initialize(
            {
                "analog_inputs": {"30001": 70.0, "30002": 2.8, "30003": 75.0},
                "coils": {"1": 0, "2": 0},
            }
        )

    def test_override_and_release_do_not_reinitialize_physical_state(self):
        self.store.apply([("override", "30001", 40.0)])
        self.assertEqual(self.store.snapshot()["analog_inputs"]["30001"], 40)
        self.assertEqual(self.store.snapshot(True)["actual"]["30001"], 70)
        self.clock.value = 15
        self.store.commit(self.store.request(), transition(cooling=0))
        self.assertEqual(self.store.snapshot()["analog_inputs"]["30001"], 40)
        self.store.apply([("release", "30001", None)])
        self.assertEqual(self.store.snapshot()["analog_inputs"]["30001"], 69)

    def test_transaction_rejects_every_field_when_one_field_is_invalid(self):
        before = self.store.snapshot(True)
        with self.assertRaises(ValueError):
            self.store.apply([("pump", "1", 1), ("override", "30003", 101)])
        self.assertEqual(self.store.snapshot(True), before)

    def test_pump_write_latches_manual_until_explicit_auto(self):
        self.store.apply([("pump", "1", 1)])
        self.assertEqual(self.store.snapshot()["modes"]["1"], "MANUAL")
        self.clock.value = 15
        with self.assertRaises(ValueError):
            self.store.commit(self.store.request(), transition(cooling=0))
        self.store.commit(self.store.request(), transition(cooling=1))
        self.store.apply([("mode", "1", "AUTO")])
        self.clock.value = 30
        self.store.commit(self.store.request(), transition(cooling=0))
        self.assertEqual(self.store.snapshot()["coils"]["1"], 0)

    def test_newer_writes_survive_an_older_model_result(self):
        self.clock.value = 15
        request = self.store.request()
        self.clock.value = 16
        self.store.apply([("pump", "1", 0), ("override", "30003", 10)])
        self.store.commit(request, transition(cooling=1, feed=1))
        self.assertEqual(self.store.snapshot()["coils"]["1"], 0)
        self.assertEqual(self.store.snapshot()["analog_inputs"]["30003"], 10)
        self.assertEqual(len(self.store.snapshot(True)["events"]), 2)

    def test_command_history_starts_from_prior_controls_not_latest_controls(self):
        self.clock.value = 5
        self.store.apply([("pump", "1", 1)])
        self.clock.value = 15
        request = self.store.request()
        self.assertEqual(request["modes"]["1"], "AUTO")
        self.assertEqual(request["pumps"]["1"], 0)
        self.assertEqual(request["events"][0]["time"], 5)
        self.assertEqual(request["events"][0]["value"], 1)

    def test_many_simultaneous_commands_are_paginated_not_dropped(self):
        self.clock.value = 5
        for i in range(40):
            self.store.apply([("setpoint", "temperature", 60 + i % 2)])
        self.clock.value = 15
        first = self.store.request()
        self.assertEqual(len(first["events"]), 32)
        self.assertEqual(first["to_time"], 5)
        self.store.commit(first, transition(cooling=1))
        self.assertEqual(len(self.store.request()["events"]), 8)

    def test_restart_preserves_overrides_pending_commands_and_excludes_downtime(self):
        self.clock.value = 5
        self.store.apply([("override", "30001", 40)])
        self.clock.value = 99999
        restored = PlantStore(self.path, clock=self.clock)
        self.assertEqual(restored.snapshot()["analog_inputs"]["30001"], 40)
        self.assertEqual(restored.now(), 5)
        self.assertEqual(len(restored.request()["events"]), 1)

    def test_migration_backs_up_exact_legacy_bytes_only_once(self):
        legacy = b'{"analog_inputs":{"30001":80,"30002":3.2,"30003":60},"coils":{"1":1,"2":0}}'
        self.path.write_bytes(legacy)
        store = PlantStore(self.path, clock=self.clock)
        self.assertEqual(store.snapshot(True)["actual"]["30001"], 80)
        self.assertEqual(self.path.with_suffix(".json.v1.bak").read_bytes(), legacy)
        store.apply([("override", "30001", 40)])
        self.assertEqual(self.path.with_suffix(".json.v1.bak").read_bytes(), legacy)

    def test_corrupt_checkpoint_is_not_overwritten(self):
        self.path.write_text("broken", encoding="utf-8")
        with self.assertRaises(ValueError):
            PlantStore(self.path).snapshot()
        self.assertEqual(self.path.read_text(), "broken")

    def test_same_process_stop_and_resume_excludes_stopped_time(self):
        self.clock.value = 5
        self.store.pause()
        self.clock.value = 1000
        self.assertEqual(self.store.now(), 5)
        self.store.resume()
        self.clock.value = 1002
        self.assertEqual(self.store.now(), 7)

    def test_public_snapshot_and_error_do_not_reveal_private_actual_values(self):
        self.store.apply([("override", "30001", 40)])
        self.store.failure(ValueError("actual=70 api_key=PRIVATE"))
        view = self.store.snapshot()
        self.assertNotIn("actual", view)
        self.assertNotIn("PRIVATE", json.dumps(view))
        self.assertEqual(view["simulation"]["error"], "ValueError")

    def test_failed_persistence_does_not_accept_a_control(self):
        before = self.store.snapshot()
        with patch("conpot.core.plant_simulation.os.replace", side_effect=OSError):
            with self.assertRaises(OSError):
                self.store.apply([("pump", "1", 1)])
        self.assertEqual(self.store.snapshot()["coils"], before["coils"])

    def test_invalid_transitions_leave_actual_state_untouched(self):
        self.clock.value = 15
        for invalid in (
            {},
            transition(t=float("nan")),
            transition(t=96),
            {**transition(), "extra": 1},
        ):
            with self.subTest(invalid=invalid):
                with self.assertRaises(ValueError):
                    self.store.commit(self.store.request(), invalid)
                self.assertEqual(self.store.snapshot(True)["actual"]["30001"], 70)
        with self.assertRaises(ValueError):
            strict_json('{"actual":{},"actual":{}}')

    def test_controller_and_spoof_continuity_failures_hold_actual_state(self):
        self.store.apply([("override", "30001", 40)])
        self.clock.value = 15
        with self.assertRaises(ValueError):
            self.store.commit(self.store.request(), transition(t=40))
        self.assertEqual(self.store.snapshot(True)["actual"]["30001"], 70)
        self.store.apply([("release", "30001", None), ("setpoint", "temperature", 50)])
        with self.assertRaises(ValueError):
            self.store.commit(self.store.request(), transition(t=69, cooling=0))
        self.assertEqual(self.store.snapshot(True)["actual"]["30001"], 70)

    def test_single_flight_and_shutdown_prevent_late_result_application(self):
        entered, release = threading.Event(), threading.Event()
        backend = Mock(last_metrics={})
        backend.advance.side_effect = lambda request: (
            entered.set(),
            release.wait(2),
            transition(),
        )[2]
        runtime = SimulationRuntime(self.store, backend)
        self.clock.value = 15
        worker = threading.Thread(target=runtime.step)
        worker.start()
        self.assertTrue(entered.wait(1))
        self.assertFalse(runtime.step())
        runtime.stop(0)
        release.set()
        worker.join(2)
        self.assertEqual(self.store.snapshot(True)["actual"]["30001"], 70)
        self.assertEqual(backend.advance.call_count, 1)

    def test_periodic_updates_do_not_need_reads_and_stop_promptly(self):
        backend = Mock(last_metrics={})
        backend.advance.return_value = transition(t=70, p=2.8, level=75)
        store = PlantStore(self.path)
        runtime = SimulationRuntime(
            store, backend, interval=0.08, minimum=0.04, debounce=0.01
        )
        runtime.start()
        self.addCleanup(runtime.stop)
        deadline = time.monotonic() + 1
        while backend.advance.call_count < 2 and time.monotonic() < deadline:
            time.sleep(0.02)
        runtime.stop()
        self.assertGreaterEqual(backend.advance.call_count, 2)
        self.assertFalse(runtime.thread.is_alive())

    def test_failure_holds_state_and_sets_backoff(self):
        backend = Mock(last_metrics={})
        backend.advance.side_effect = RuntimeError("provider down")
        runtime = SimulationRuntime(self.store, backend)
        self.clock.value = 15
        self.assertFalse(runtime.step())
        self.assertEqual(self.store.snapshot(True)["actual"]["30001"], 70)
        self.assertEqual(runtime.retry_at, 30)

    def test_budget_is_consumed_before_failed_dispatch_and_survives_restart(self):
        path = Path(self.directory.name) / "budget.json"
        client = Mock()
        client.with_options.return_value.chat.completions.create.side_effect = (
            RuntimeError("network")
        )
        backend = OpenAIBackend(client, budget=AttemptBudget(path, limit=2))
        for _ in range(2):
            with self.assertRaises(RuntimeError):
                backend.advance(self.store.request())
        with self.assertRaises(RuntimeError):
            OpenAIBackend(client, budget=AttemptBudget(path, limit=2)).advance(
                self.store.request()
            )
        self.assertEqual(
            client.with_options.return_value.chat.completions.create.call_count, 2
        )
        self.assertEqual(json.loads(path.read_text())["used"], 2)


if __name__ == "__main__":
    unittest.main()
