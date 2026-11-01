"""Model-time and context boundaries preserve chronology and pending events."""

import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from conpot.core.plant_simulation import PlantStore, SimulationRuntime
from conpot.core.plant_models import prepare_request, messages_for
from conpot.tests.test_ai_process import Clock, transition


class TestPlantTimingHistory(unittest.TestCase):
    def test_recovery_is_chunked_without_losing_elapsed_time(self):
        with tempfile.TemporaryDirectory() as directory:
            clock = Clock()
            store = PlantStore(Path(directory) / "state.json", clock=clock)
            store.initialize({})
            clock.value = 300
            request = store.request()
            self.assertEqual(request["to_time"], 60)
            store.commit(request, transition(t=25.5, p=1.02, level=75))
            self.assertEqual(store.request()["from_time"], 60)
            self.assertEqual(store.request()["to_time"], 120)

    def test_history_is_trimmed_before_events_for_context_fit(self):
        with tempfile.TemporaryDirectory() as directory:
            store = PlantStore(Path(directory) / "state.json")
            store.initialize({})
            request = store.request()
            request["history"] = [{"payload": "x" * 10000}]
            fitted = prepare_request(request)
            self.assertEqual(fitted["history"], [])
            self.assertEqual(fitted["events"], request["events"])
            self.assertLessEqual(
                sum(len(m["content"].encode()) for m in messages_for(fitted)) + 64, 3072
            )

    def test_retry_after_wins_over_scheduler_backoff(self):
        with tempfile.TemporaryDirectory() as directory:
            clock = Clock()
            store = PlantStore(Path(directory) / "state.json", clock=clock)
            store.initialize({})

            class Limited(Exception):
                response = SimpleNamespace(headers={"retry-after": "120"})

            def fail(request):
                raise Limited()

            runtime = SimulationRuntime(
                store, SimpleNamespace(advance=fail, last_metrics={})
            )
            clock.value = 15
            self.assertFalse(runtime.step())
            self.assertEqual(runtime.retry_at, 135)
