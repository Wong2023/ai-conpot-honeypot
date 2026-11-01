"""Live facade reads stay available while the sole state producer is busy."""

import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from conpot.protocols.modbus import ai_honeypot as plant
from conpot.core.plant_simulation import PlantStore, SimulationRuntime
from conpot.tests.test_ai_process import transition


class TestPlantLifecycle(unittest.TestCase):
    def test_protocol_reads_do_not_wait_for_or_trigger_inference(self):
        with tempfile.TemporaryDirectory() as directory:
            path = str(Path(directory) / "state.json")
            store = PlantStore(path)
            store.initialize(
                {"analog_inputs": {"30001": 70, "30002": 2.8, "30003": 75}}
            )
            entered, release = threading.Event(), threading.Event()

            def advance(request):
                entered.set()
                release.wait(2)
                return transition()

            backend = SimpleNamespace(advance=advance, last_metrics={})
            runtime = SimulationRuntime(store, backend)
            with (
                patch.object(plant, "STATE_FILE", path),
                patch.object(plant, "_STORE", store),
                patch.object(plant, "_RUNTIME", runtime),
                patch.object(plant, "log_cache_telemetry"),
            ):
                worker = threading.Thread(target=runtime.step, args=(15,))
                worker.start()
                try:
                    self.assertTrue(entered.wait(1))
                    started = time.monotonic()
                    self.assertEqual(
                        plant.read_sensor_registers(["30001"])[0], ["0046"]
                    )
                    self.assertEqual(plant.s7_get_sensor_floats()[0], 70)
                    self.assertLess(time.monotonic() - started, 0.5)
                finally:
                    runtime.stop(0)
                    release.set()
                    worker.join(2)
            self.assertEqual(store.snapshot(True)["actual"]["30001"], 70)

    def test_disabled_start_does_not_create_a_worker(self):
        with (
            patch.dict("os.environ", {"AI_SIM_AUTOSTART": "0"}),
            patch.object(plant, "_RUNTIME_STARTED", False),
            patch.object(plant, "_RUNTIME", None),
            patch.object(plant, "_PHYSICS_THREAD", None),
        ):
            self.assertIsNone(plant.start_physics_engine())
            self.assertIsNone(plant.start_physics_engine())
            plant.stop_background_workers()
