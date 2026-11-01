"""Actual process data is private; public snapshots contain reported values."""

import json
import tempfile
import unittest
from pathlib import Path
from conpot.core.plant_simulation import PlantStore
from conpot.tests.test_ai_process import Clock, transition


class TestPlantObservability(unittest.TestCase):
    def test_private_audit_and_public_measurements_stay_separate(self):
        with tempfile.TemporaryDirectory() as directory:
            clock = Clock()
            store = PlantStore(Path(directory) / "factory_state.json", clock=clock)
            store.initialize(
                {"analog_inputs": {"30001": 70, "30002": 2.8, "30003": 75}}
            )
            store.apply([("override", "30001", 40)])
            clock.value = 15
            store.commit(store.request(), transition())
            view = store.snapshot()
            self.assertEqual(view["analog_inputs"]["30001"], 40)
            self.assertNotIn("actual", view)
            self.assertNotIn("history", view)
            audit = json.loads(
                (Path(directory) / "plant_transitions.private.ndjson").read_text()
            )
            self.assertEqual(audit["result"]["actual"]["30001"], 69)
