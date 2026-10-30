"""Disposable in-process profiling of the frozen Modbus adapter and state journal."""

import concurrent.futures
import json
import os
from pathlib import Path
import statistics
import struct
import threading
import time

label = os.environ.get("PROFILE_LABEL", "before")
assert label.replace("-", "").isalnum()
os.environ["STATE_FILE_PATH"] = f"/probe/profile-state-{label}.json"
os.environ["CONPOT_EVENTS_LOG_PATH"] = f"/probe/profile-events-{label}.ndjson"
os.environ["CONPOT_DISABLE_PHYSICS_THREAD"] = "1"
os.environ["OPENAI_API_KEY"] = ""
os.environ["AI_BASE_URL"] = ""
from conpot.protocols.modbus import ai_honeypot as plant, slave
from conpot.core.unified_logger import unified_logger

metrics, metrics_lock = {}, threading.Lock()


def measure(name, elapsed):
    with metrics_lock:
        values = metrics.setdefault(name, {"count": 0, "seconds": 0.0})
        values["count"] += 1
        values["seconds"] += elapsed


class LockProbe:
    def __init__(self, lock, name):
        self.lock, self.name, self.local = lock, name, threading.local()

    def __enter__(self):
        began = time.perf_counter()
        self.lock.acquire()
        measure(self.name + "_acquire", time.perf_counter() - began)
        depth = getattr(self.local, "depth", 0)
        if depth == 0:
            self.local.started = time.perf_counter()
        self.local.depth = depth + 1
        return self

    def __exit__(self, *args):
        self.local.depth -= 1
        if self.local.depth == 0:
            measure(self.name + "_outer_hold", time.perf_counter() - self.local.started)
        self.lock.release()


def timed(function, name):
    def wrapped(*args, **kwargs):
        started = time.perf_counter()
        try:
            return function(*args, **kwargs)
        finally:
            measure(name, time.perf_counter() - started)

    return wrapped


plant.client = None
plant.save_permanent_state(plant._normalize_state({"last_ai_update": time.time()}))
plant.STATE_LOCK = LockProbe(plant.STATE_LOCK, "state_lock")
slave._MODBUS_DATA_LOCK = LockProbe(slave._MODBUS_DATA_LOCK, "modbus_lock")
plant.load_permanent_state = timed(plant.load_permanent_state, "state_load")
unified_logger.write_event = timed(unified_logger.write_event, "journal_append")
adapter = slave.MBSlave(1, None)
pdu = struct.pack(">BHH", 4, 30001, 3)
report = {
    "source": os.environ.get("PROFILE_SOURCE", "installed frozen image"),
    "label": label,
    "cases": [],
}
for concurrency in (1, 10):
    metrics.clear()

    def request(index):
        started = time.perf_counter()
        response = adapter.handle_request(
            pdu,
            session_context={
                "session_id": "profile-" + str(index),
                "src_ip": "192.0.2.55",
                "src_port": 45000 + index,
            },
        )
        assert response[:2] == bytes.fromhex("0406")
        return (time.perf_counter() - started) * 1000

    began = time.perf_counter()
    with concurrent.futures.ThreadPoolExecutor(max_workers=concurrency) as pool:
        latencies = list(pool.map(request, range(100)))
    case = {
        "concurrency": concurrency,
        "requests": 100,
        "elapsed_s": time.perf_counter() - began,
        "latency_ms": {
            "median": statistics.median(latencies),
            "p95": sorted(latencies)[94],
            "max": max(latencies),
        },
        "timings": {key: dict(value) for key, value in metrics.items()},
    }
    report["cases"].append(case)
    print(json.dumps(case), flush=True)
Path(f"/results/modbus-path-profile-{label}.json").write_text(
    json.dumps(report, indent=2) + "\n"
)
