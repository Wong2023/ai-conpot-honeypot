"""Template-created PLC threads must stop during startup and scan waits."""

import threading
import time
from types import SimpleNamespace
from unittest.mock import Mock, patch

from conpot.emulators.plc import scan_cycle


def test_stop_before_databus_ready_does_not_leave_a_waiting_thread():
    databus = SimpleNamespace(initialized=threading.Event())
    with (
        patch.object(scan_cycle.conpot_core, "get_databus", return_value=databus),
        patch.object(scan_cycle, "_make_engine") as make_engine,
    ):
        worker = scan_cycle.PlcScanCycle()
        worker.stop()
        assert worker.stopped.is_set()
        assert not worker._thread.is_alive()
        make_engine.assert_not_called()


def test_stop_interrupts_a_long_scan_interval_without_an_extra_scan():
    scanned = threading.Event()
    engine = SimpleNamespace(scan=Mock(side_effect=lambda image: scanned.set()))
    ready = threading.Event()
    ready.set()
    databus = SimpleNamespace(initialized=ready, get_value=Mock(return_value=[0]))
    with (
        patch.object(scan_cycle.conpot_core, "get_databus", return_value=databus),
        patch.object(scan_cycle, "_make_engine", return_value=engine),
    ):
        worker = scan_cycle.PlcScanCycle(scan_ms=60000)
        try:
            assert scanned.wait(timeout=1)
            began = time.monotonic()
            worker.stop()
            assert time.monotonic() - began < 1
            assert worker.stopped.is_set()
            assert not worker._thread.is_alive()
            assert engine.scan.call_count == 1
        finally:
            worker.stop()
