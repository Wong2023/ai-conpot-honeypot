"""Threaded runtime lifecycle, single-flight inference, and stale merge checks."""

from concurrent.futures import ThreadPoolExecutor
import copy
import json
import os
import subprocess
import struct
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from conpot.protocols.modbus import ai_honeypot as plant


def response(content):
    return SimpleNamespace(
        choices=[SimpleNamespace(message=SimpleNamespace(content=content))]
    )


class TestPlantLifecycle(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.enterContext(
            patch.object(
                plant, "STATE_FILE", os.path.join(directory.name, "plant.json")
            )
        )
        self.enterContext(patch.object(plant, "AI_IN_FLIGHT", False))
        self.enterContext(patch.object(plant, "_PHYSICS_THREAD", None))
        self.enterContext(patch.object(plant, "_RUNTIME_STARTED", False))
        self.enterContext(patch.object(plant, "_RUNTIME_GENERATION", 0))
        self.enterContext(patch.object(plant, "_PHYSICS_STOP", threading.Event()))
        self.enterContext(patch.object(plant, "_STOPPING", threading.Event()))
        self.enterContext(patch.object(plant, "_WORKERS", set()))
        self.enterContext(patch.object(plant, "client", None))
        for name in (
            "log_plant_observation",
            "log_hacker_action",
            "log_plant_state_change",
            "log_ai_telemetry",
        ):
            self.enterContext(patch.object(plant, name))
        self.cache_log = self.enterContext(patch.object(plant, "log_cache_telemetry"))
        plant.save_permanent_state(
            plant._normalize_state(
                {
                    "analog_inputs": {"30001": 70.0, "30002": 2.8, "30003": 75.0},
                }
            )
        )

    def test_batched_register_read_loads_once_and_logs_after_releasing_state(self):
        def record(**event):
            self.assertFalse(plant.STATE_LOCK._is_owned())
            self.assertEqual(event["plant_state"]["temperature"], 70.0)

        self.cache_log.side_effect = record
        with patch.object(
            plant, "load_permanent_state", wraps=plant.load_permanent_state
        ) as load:
            values, state = plant.read_sensor_registers(
                ["30001", "30002", "30003"],
                session_context={"session_id": "coherent-read", "src_ip": "192.0.2.1"},
            )
        self.assertEqual(load.call_count, 1)
        self.assertEqual(values, ["0046", "0003", "004B"])
        self.assertEqual(state["analog_inputs"]["30002"], 2.8)
        self.assertEqual(self.cache_log.call_count, 3)
        for call in self.cache_log.call_args_list:
            self.assertEqual(call.kwargs["session_id"], "coherent-read")
            self.assertFalse(call.kwargs["refresh_triggered"])

    def test_concurrent_sensor_write_survives_a_read_waiting_on_journal_io(self):
        logging_started, release_log = threading.Event(), threading.Event()

        def delayed_journal(**event):
            if not logging_started.is_set():
                logging_started.set()
                self.assertTrue(release_log.wait(timeout=3))

        self.cache_log.side_effect = delayed_journal
        with ThreadPoolExecutor(max_workers=2) as pool:
            reading = pool.submit(
                plant.read_sensor_registers, ["30001", "30002", "30003"]
            )
            try:
                self.assertTrue(logging_started.wait(timeout=1))
                writing = pool.submit(
                    plant.s7_apply_db_write, 0, struct.pack(">f", 88.5)
                )
                self.assertTrue(writing.result(timeout=1))
            finally:
                release_log.set()
            values, snapshot = reading.result(timeout=1)
        self.assertEqual(values, ["0046", "0003", "004B"])
        self.assertEqual(snapshot["analog_inputs"]["30001"], 70.0)
        self.assertEqual(plant.load_permanent_state()["analog_inputs"]["30001"], 88.5)

    def test_import_does_not_start_physics_or_create_state(self):
        env = dict(
            os.environ,
            OPENAI_API_KEY="",
            AI_BASE_URL="",
            STATE_FILE_PATH=plant.STATE_FILE + ".unused",
        )
        env.pop("CONPOT_DISABLE_PHYSICS_THREAD", None)
        code = "from conpot.protocols.modbus import ai_honeypot as p; assert p._PHYSICS_THREAD is None"
        subprocess.run([sys.executable, "-c", code], env=env, check=True, timeout=15)
        self.assertFalse(os.path.exists(env["STATE_FILE_PATH"]))

    def test_start_is_idempotent_and_stop_wakes_physics_immediately(self):
        with patch.dict(os.environ, {"CONPOT_DISABLE_PHYSICS_THREAD": "0"}):
            first = plant.start_physics_engine()
            self.assertIs(plant.start_physics_engine(), first)
            self.assertTrue(first.is_alive())
            started = time.monotonic()
            plant.stop_background_workers(timeout=1.0)
            self.assertLess(time.monotonic() - started, 1.0)
            self.assertFalse(first.is_alive())
            second = plant.start_physics_engine()
            self.assertIsNot(first, second)
            plant.stop_background_workers(timeout=1.0)
            self.assertFalse(second.is_alive())

    def test_restart_does_not_revive_physics_still_finishing_an_old_tick(self):
        logging_started, release_log, new_tick = (
            threading.Event(),
            threading.Event(),
            threading.Event(),
        )
        observed_threads = []

        def blocked_observation(**event):
            observed_threads.append(threading.current_thread())
            if len(observed_threads) == 1:
                logging_started.set()
                release_log.wait(8)
            else:
                new_tick.set()

        with (
            patch.dict(os.environ, {"CONPOT_DISABLE_PHYSICS_THREAD": "0"}),
            patch.object(
                plant, "log_plant_observation", side_effect=blocked_observation
            ),
        ):
            first = second = None
            try:
                first = plant.start_physics_engine()
                self.assertTrue(logging_started.wait(4))
                before_restart = plant.load_permanent_state()
                started = time.monotonic()
                plant.stop_background_workers(timeout=0.02)
                self.assertLess(time.monotonic() - started, 0.5)
                self.assertTrue(first.is_alive())
                second = plant.start_physics_engine()
                self.assertIs(plant.start_physics_engine(), second)
                release_log.set()
                first.join(1)
                self.assertFalse(first.is_alive(), "stopped physics run was revived")
                self.assertTrue(new_tick.wait(4))
                self.assertEqual(observed_threads, [first, second])
                after_restart = plant.load_permanent_state()
                self.assertGreater(
                    after_restart["last_physics_update"],
                    before_restart["last_physics_update"],
                )
                self.assertGreater(
                    after_restart["analog_inputs"]["30001"],
                    before_restart["analog_inputs"]["30001"],
                )
            finally:
                release_log.set()
                plant.stop_background_workers(timeout=1)
                for worker in (first, second):
                    if worker is not None:
                        worker.join(1)
            self.assertFalse(first.is_alive())
            self.assertFalse(second.is_alive())

    def test_stop_prevents_due_tick_waiting_for_state_lock_from_writing(self):
        tick_due = threading.Event()

        class DueTick(threading.Event):
            def wait(self, timeout=None):
                tick_due.set()
                return self.is_set()

        stop = DueTick()
        before = plant.load_permanent_state()
        worker = threading.Thread(target=plant.physics_simulation_loop, args=(stop,))
        with patch.object(
            plant, "save_permanent_state", wraps=plant.save_permanent_state
        ) as save:
            with plant.STATE_LOCK:
                worker.start()
                self.assertTrue(tick_due.wait(1))
                stop.set()
            worker.join(1)
            self.assertFalse(worker.is_alive())
            self.assertEqual(save.call_count, 0)
        self.assertEqual(plant.load_permanent_state(), before)

    def test_disable_flag_is_preserved_and_disabled_start_is_idempotent(self):
        with patch.dict(os.environ, {"CONPOT_DISABLE_PHYSICS_THREAD": "1"}):
            self.assertIsNone(plant.start_physics_engine())
            generation = plant._RUNTIME_GENERATION
            self.assertIsNone(plant.start_physics_engine())
            self.assertEqual(plant._RUNTIME_GENERATION, generation)
            self.assertIsNone(plant._PHYSICS_THREAD)
        plant.stop_background_workers()

    def test_simultaneous_reads_launch_one_inference_and_keep_replies_available(self):
        entered, release = threading.Event(), threading.Event()

        def slow_response(**kwargs):
            entered.set()
            self.assertTrue(release.wait(5))
            return response(json.dumps({"30001": 70.1, "30002": 2.9, "30003": 75.1}))

        create = Mock(side_effect=slow_response)
        fake = SimpleNamespace(
            chat=SimpleNamespace(completions=SimpleNamespace(create=create))
        )
        with patch.object(plant, "client", fake):
            try:
                with ThreadPoolExecutor(max_workers=12) as executor:
                    readings = list(
                        executor.map(
                            lambda _: plant.process_hacker_action(
                                "READ_ANALOG", "30001"
                            ),
                            range(32),
                        )
                    )
                self.assertTrue(entered.wait(1))
                self.assertEqual(readings, ["0046"] * 32)
                self.assertEqual(create.call_count, 1)
                self.assertEqual(
                    sum(
                        bool(c.kwargs["refresh_triggered"])
                        for c in self.cache_log.call_args_list
                    ),
                    1,
                )
                # Physics and accepted sensor writes proceed during the network call.
                plant.s7_apply_db_write(0, __import__("struct").pack(">f", 88.5))
                with plant.STATE_LOCK:
                    state = plant.load_permanent_state()
                    plant.fallback_if_ai_failed_or_throttled(state, 2)
                    plant.save_permanent_state(state)
                    expected = copy.deepcopy(state["analog_inputs"])
            finally:
                release.set()
                with plant._WORKERS_LOCK:
                    workers = list(plant._WORKERS)
                for worker in workers:
                    worker.join(2)
            self.assertFalse(plant.AI_IN_FLIGHT)
            self.assertEqual(plant.load_permanent_state()["analog_inputs"], expected)

    def test_failure_and_malformed_output_clear_single_flight_without_changing_state(
        self,
    ):
        for result in (
            RuntimeError("offline"),
            response("not JSON"),
            response('{"30001": NaN}'),
        ):
            with self.subTest(result=type(result).__name__):
                state = plant.load_permanent_state()
                snapshot = copy.deepcopy(state)
                create = (
                    Mock(side_effect=result)
                    if isinstance(result, Exception)
                    else Mock(return_value=result)
                )
                fake = SimpleNamespace(
                    chat=SimpleNamespace(completions=SimpleNamespace(create=create))
                )
                with patch.object(plant, "client", fake):
                    plant.AI_IN_FLIGHT = True
                    plant._ai_refresh_worker(snapshot, 0)
                self.assertFalse(plant.AI_IN_FLIGHT)
                self.assertEqual(
                    plant.load_permanent_state()["analog_inputs"],
                    state["analog_inputs"],
                )

    def test_shutdown_has_bounded_wait_and_discards_late_provider_result(self):
        entered, release = threading.Event(), threading.Event()

        def slow_response(**kwargs):
            entered.set()
            release.wait(5)
            return response(json.dumps({"30001": 71.0, "30002": 3.0, "30003": 77.0}))

        fake = SimpleNamespace(
            chat=SimpleNamespace(completions=SimpleNamespace(create=slow_response))
        )
        with patch.object(plant, "client", fake):
            try:
                plant.process_hacker_action("READ_ANALOG", "30001")
                self.assertTrue(entered.wait(1))
                before = plant.load_permanent_state()["analog_inputs"]
                started = time.monotonic()
                plant.stop_background_workers(timeout=0.05)
                self.assertLess(time.monotonic() - started, 0.5)
                with plant._WORKERS_LOCK:
                    workers = list(plant._WORKERS)
            finally:
                release.set()
                for worker in workers:
                    worker.join(2)
            self.assertEqual(plant.load_permanent_state()["analog_inputs"], before)
            self.assertFalse(plant.AI_IN_FLIGHT)


if __name__ == "__main__":
    unittest.main()
