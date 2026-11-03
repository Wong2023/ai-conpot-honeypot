"""AI-owned boiler state, measurements and accepted controls.

This module contains no boiler integration equations. Time, command authority,
validation and persistence belong to the host; process evolution belongs to a
replaceable transition backend.
"""

import copy
import json
import math
import os
import threading
import time
from email.utils import parsedate_to_datetime
from pathlib import Path

SENSORS = ("30001", "30002", "30003")
BOUNDS = {"30001": (20.0, 95.0), "30002": (0.0, 10.0), "30003": (0.0, 100.0)}
PUMPS = ("1", "2")


def number(value, lo, hi):
    if isinstance(value, bool) or not isinstance(value, (float, int)):
        raise ValueError("expected a finite number")
    if not math.isfinite(value) or not lo <= value <= hi:
        raise ValueError("value outside supported envelope")
    return float(value)


def initial_state(legacy=None):
    legacy = legacy or {}
    if legacy.get("schema_version") == 2:
        state = copy.deepcopy(legacy)
        for key in SENSORS:
            number(state["actual"][key], *BOUNDS[key])
        return state
    values = {"30001": 24.5, "30002": 1.0, "30003": 75.0}
    values.update(legacy.get("analog_inputs", {}))
    for key in SENSORS:
        values[key] = number(values[key], *BOUNDS[key])
    state = {
        "schema_version": 2,
        "actual": values,
        "overrides": {},
        "modes": {key: "AUTO" for key in PUMPS},
        "setpoints": {"temperature": 70.0, "water_level": 75.0},
        "coils": {key: int(legacy.get("coils", {}).get(key, 0)) for key in PUMPS},
        "simulation_time": 0.0,
        "clock_time": 0.0,
        "revision": 0,
        "events": [],
        "history": [],
        "backend_state": None,
        "last_success_at": None,
        "sample_at": None,
        "last_attempt_at": None,
        "last_update": time.time(),
        "status": "initial",
        "error": None,
    }
    state["basis_controls"] = controls(state)
    return state


def controls(state):
    return {
        key: copy.deepcopy(state[key])
        for key in ("modes", "setpoints", "coils", "overrides")
    }


def end_controls(request):
    result = {
        "modes": copy.deepcopy(request["modes"]),
        "setpoints": copy.deepcopy(request["setpoints"]),
        "coils": copy.deepcopy(request["pumps"]),
        "overrides": copy.deepcopy(request["overrides"]),
    }
    for event in request["events"]:
        kind, key, value = event["kind"], event["key"], event["value"]
        if kind == "pump":
            result["coils"][key], result["modes"][key] = int(value), "MANUAL"
        elif kind == "mode":
            result["modes"][key] = value
        elif kind == "override":
            result["overrides"][key] = value
        elif kind == "release":
            result["overrides"].pop(key, None)
        elif kind == "setpoint":
            result["setpoints"][key] = value
    return result


def refresh_auto_outputs(state):
    from conpot.core.plant_contract import controller_step

    state["coils"] = controller_step(
        state["coils"],
        state["modes"],
        state["overrides"],
        state["setpoints"],
        state["actual"],
    )


def reported(state):
    return {key: state["overrides"].get(key, state["actual"][key]) for key in SENSORS}


def validate_requested_transition(request, result):
    """Reject unsupported predictions; never calculate replacement physics.

    These are the controller rules and continuity envelope declared before the
    comparison. Enforcing them does not qualify thermodynamic fidelity.
    """
    from conpot.core.plant_models import validate_transition

    result = validate_transition(result)
    final = end_controls(request)
    duration = request["to_time"] - request["from_time"]
    if duration < 0 or duration > 60:
        raise ValueError("unsupported transition duration")
    for key, limit in (("30001", 5.0), ("30002", 1.0), ("30003", 5.0)):
        if (
            abs(result["actual"][key] - request["actual"][key])
            > limit * duration / 15.0 + 1e-9
        ):
            raise ValueError("transition exceeds the prototype continuity envelope")
    measured = {
        key: final["overrides"].get(key, result["actual"][key]) for key in SENSORS
    }
    for pump, sensor, target, band, reverse in (
        ("1", "30001", "temperature", 1.0, False),
        ("2", "30003", "water_level", 2.0, True),
    ):
        expected = None
        if final["modes"][pump] == "MANUAL":
            expected = final["coils"][pump]
        elif measured[sensor] > final["setpoints"][target] + band:
            expected = 0 if reverse else 1
        elif measured[sensor] < final["setpoints"][target] - band:
            expected = 1 if reverse else 0
        if expected is not None and result["pumps"][pump] != expected:
            raise ValueError("model contradicted the declared controller policy")
    return result


def public_state(state):
    """A detached view: actual state and pending physical history stay private."""
    return {
        "schema_version": 2,
        "analog_inputs": reported(state),
        "coils": copy.deepcopy(state["coils"]),
        "modes": copy.deepcopy(state["modes"]),
        "setpoints": copy.deepcopy(state["setpoints"]),
        "override_mask": sum(
            1 << i for i, key in enumerate(SENSORS) if key in state["overrides"]
        ),
        "last_update": state["last_update"],
        "last_ai_update": state.get("last_attempt_at") or 0,
        "last_physics_update": state.get("last_success_at"),
        "simulation": {
            "status": state["status"],
            "simulation_time": state["simulation_time"],
            "last_success_at": state.get("last_success_at"),
            "sample_at": state.get("sample_at"),
            "age_seconds": (
                max(
                    0.0,
                    time.time() - (state.get("sample_at") or state["last_success_at"]),
                )
                if state.get("last_success_at")
                else None
            ),
            "error": state.get("error"),
        },
        "recent_history": [],
        "sensor_history": [],
    }


class PlantStore:
    def __init__(self, path, lock=None, clock=time.monotonic, *, host_auto=False):
        self.path = Path(path)
        self.lock = lock or threading.RLock()
        self.clock = clock
        self.host_auto = host_auto
        self.wake = threading.Event()
        self.state = None
        self.anchor = clock()
        self.base_clock = 0.0
        self.paused = False

    def _load(self):
        if self.state is None:
            raw = (
                json.loads(self.path.read_text(encoding="utf-8"))
                if self.path.exists()
                else None
            )
            self.state = initial_state(raw)
            if raw is not None and raw.get("schema_version") != 2:
                backup = self.path.with_suffix(self.path.suffix + ".v1.bak")
                if not backup.exists():
                    backup.write_bytes(self.path.read_bytes())
            self.base_clock = max(
                self.state["clock_time"], self.state["simulation_time"]
            )
            self.anchor = self.clock()
        return self.state

    def now(self):
        self._load()
        return self.base_clock + (
            0.0 if self.paused else max(0.0, self.clock() - self.anchor)
        )

    def pause(self):
        with self.lock:
            self.base_clock = self.now()
            self.anchor = self.clock()
            self.paused = True
            self.save()

    def resume(self):
        with self.lock:
            if self.paused:
                self.anchor = self.clock()
                self.paused = False

    def snapshot(self, private=False):
        with self.lock:
            state = self._load()
            return copy.deepcopy(state) if private else public_state(state)

    def save(self):
        self.state["last_update"] = time.time()
        self.state["clock_time"] = self.now()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.path.with_suffix(self.path.suffix + ".tmp")
        temporary.write_text(json.dumps(self.state, allow_nan=False), encoding="utf-8")
        os.replace(temporary, self.path)

    def initialize(self, state):
        """Explicit local initialization for migration and isolated experiments."""
        with self.lock:
            self.state = initial_state(state)
            self.base_clock = self.state["clock_time"]
            self.paused = False
            self.anchor = self.clock()
            self.save()

    def apply(self, commands):
        """Validate one transaction completely before changing any field."""
        with self.lock:
            old = self._load()
            candidate = copy.deepcopy(old)
            for kind, key, value in commands:
                if kind == "pump" and key in PUMPS:
                    if value not in (0, 1):
                        raise ValueError("pump value must be 0 or 1")
                    candidate["coils"][key] = int(value)
                    candidate["modes"][key] = "MANUAL"
                elif kind == "mode" and key in PUMPS:
                    if value not in ("AUTO", "MANUAL"):
                        raise ValueError("unsupported control mode")
                    candidate["modes"][key] = value
                elif kind == "override" and key in SENSORS:
                    candidate["overrides"][key] = number(value, *BOUNDS[key])
                elif kind == "release" and key in SENSORS:
                    candidate["overrides"].pop(key, None)
                elif kind == "setpoint" and key in ("temperature", "water_level"):
                    candidate["setpoints"][key] = number(
                        value,
                        *(BOUNDS["30001"] if key == "temperature" else BOUNDS["30003"]),
                    )
                else:
                    raise ValueError("unsupported plant command")
                if self.host_auto:
                    refresh_auto_outputs(candidate)
            at = self.now()
            if controls(candidate) == controls(old):
                return public_state(old)
            for kind, key, value in commands:
                candidate["revision"] += 1
                candidate["events"].append(
                    {
                        "revision": candidate["revision"],
                        "time": at,
                        "kind": kind,
                        "key": key,
                        "value": value,
                    }
                )
            self.state = candidate
            try:
                self.save()
            except Exception:
                self.state = old
                raise
            self.wake.set()
            return public_state(self.state)

    def request(self, target=None):
        with self.lock:
            state = self._load()
            end = min(
                self.now() if target is None else target,
                state["simulation_time"] + 60.0,
            )
            if end < state["simulation_time"]:
                raise ValueError("simulation time cannot move backwards")
            events = [e for e in state["events"] if e["time"] <= end]
            if len(events) > 32:
                events = events[:32]
                end = events[-1]["time"]
            basis = state["basis_controls"]
            return {
                "from_time": state["simulation_time"],
                "to_time": end,
                "actual": copy.deepcopy(state["actual"]),
                "reported": {
                    key: basis["overrides"].get(key, state["actual"][key])
                    for key in SENSORS
                },
                "modes": copy.deepcopy(basis["modes"]),
                "setpoints": copy.deepcopy(basis["setpoints"]),
                "pumps": copy.deepcopy(basis["coils"]),
                "overrides": copy.deepcopy(basis["overrides"]),
                "events": copy.deepcopy(events),
                "revision": state["revision"],
                "history": copy.deepcopy(state["history"][-4:]),
                "backend_state": copy.deepcopy(state["backend_state"]),
            }

    def commit(self, request, result):
        result = validate_requested_transition(request, result)
        final_controls = end_controls(request)
        for key in PUMPS:
            if (
                final_controls["modes"][key] == "MANUAL"
                and result["pumps"][key] != final_controls["coils"][key]
            ):
                raise ValueError("model contradicted a manual pump command")
        if (
            request["to_time"] == request["from_time"]
            and result["actual"] != request["actual"]
        ):
            raise ValueError("zero-duration transition changed physical state")
        with self.lock:
            previous = self._load()
            state = copy.deepcopy(previous)
            if state["simulation_time"] != request["from_time"]:
                raise ValueError("obsolete transition basis")
            state["actual"] = result["actual"]
            consumed = {e["revision"] for e in request["events"]}
            controls_are_current = state["revision"] == request["revision"]
            if self.host_auto and any(
                e["revision"] not in consumed for e in state["events"]
            ):
                controls_are_current = False
            if controls_are_current:
                for key in PUMPS:
                    if state["modes"][key] == "AUTO":
                        state["coils"][key] = result["pumps"][key]
            elif self.host_auto:
                # Evaluate live controls using the newly accepted actual state.
                refresh_auto_outputs(state)
            state["simulation_time"] = request["to_time"]
            state["basis_controls"] = final_controls
            state["basis_controls"]["coils"] = copy.deepcopy(result["pumps"])
            state["events"] = [
                e for e in state["events"] if e["revision"] not in consumed
            ]
            state["history"].append(
                {
                    "time": request["to_time"],
                    "actual": copy.deepcopy(result["actual"]),
                    "pumps": copy.deepcopy(result["pumps"]),
                }
            )
            state["history"] = state["history"][-16:]
            state["last_success_at"] = time.time()
            state["sample_at"] = time.time() - max(0, self.now() - request["to_time"])
            state["status"], state["error"] = "valid", None
            self.state = state
            try:
                self.save()
            except Exception:
                self.state = previous
                raise
            audit = self.path.parent / "plant_transitions.private.ndjson"
            try:
                with audit.open("a", encoding="utf-8") as handle:
                    handle.write(
                        json.dumps(
                            {"at": time.time(), "request": request, "result": result},
                            allow_nan=False,
                        )
                        + "\n"
                    )
            except OSError:
                state["audit_error"] = "OSError"
            return public_state(state)

    def failure(self, error):
        with self.lock:
            self._load()
            self.state["status"] = "error"
            # Only a classified error is public; provider messages may contain
            # prompts, private actual state or credentials.
            self.state["error"] = type(error).__name__
            self.save()


class SimulationRuntime:
    """A single chronological producer. Reads never invoke this scheduler."""

    def __init__(
        self, store, backend, interval=15.0, minimum=5.0, debounce=0.25, on_update=None
    ):
        self.store, self.backend = store, backend
        self.interval, self.minimum, self.debounce = interval, minimum, debounce
        if not all(math.isfinite(x) and x > 0 for x in (interval, minimum, debounce)):
            raise ValueError("simulation intervals must be positive finite numbers")
        self.on_update = on_update or (lambda *args: None)
        self.stop_event = threading.Event()
        self.thread = None
        self.in_flight = False
        self.run_lock = threading.Lock()
        self.last_start = None
        self.retry_at = 0.0
        self.failures = 0
        self.last_write = None

    def start(self):
        if self.thread and self.thread.is_alive():
            return self.thread
        self.store.resume()
        self.thread = threading.Thread(
            target=self.loop, name="conpot-plant-model", daemon=True
        )
        self.thread.start()
        return self.thread

    def stop(self, timeout=5):
        self.stop_event.set()
        self.store.wake.set()
        self.store.pause()
        if self.thread and self.thread is not threading.current_thread():
            self.thread.join(timeout)

    def step(self, target=None):
        if self.stop_event.is_set() or not self.run_lock.acquire(blocking=False):
            return False
        request = None
        started = time.perf_counter()
        self.in_flight = True
        try:
            request = self.store.request(target)
            if callable(getattr(type(self.backend), "prepare", None)):
                request = self.backend.prepare(request)
            with self.store.lock:
                self.store.state["last_attempt_at"] = time.time()
                self.store.state["status"] = "pending"
                self.store.save()
            result = self.backend.advance(request)
            if self.stop_event.is_set():
                return False
            view = self.store.commit(request, result)
            self.failures, self.retry_at = 0, 0.0
            self.on_update(
                "success",
                view,
                self.backend.last_metrics,
                (time.perf_counter() - started) * 1000,
            )
            return True
        except Exception as error:
            if not self.stop_event.is_set():
                self.store.failure(error)
                self.failures += 1
                delay = min(60.0, 15.0 * 2 ** min(self.failures - 1, 2))
                response = getattr(error, "response", None)
                try:
                    delay = (
                        max(delay, float(response.headers.get("retry-after", "0")))
                        if response is not None
                        else delay
                    )
                except (ValueError, TypeError):
                    try:
                        retry_date = parsedate_to_datetime(
                            response.headers["retry-after"]
                        )
                        delay = max(delay, retry_date.timestamp() - time.time())
                    except (ValueError, TypeError, KeyError, AttributeError):
                        pass
                self.retry_at = self.store.clock() + delay
                self.on_update(
                    "error",
                    self.store.snapshot(),
                    {},
                    (time.perf_counter() - started) * 1000,
                )
            return False
        finally:
            self.in_flight = False
            self.run_lock.release()

    def loop(self):
        next_periodic = self.store.clock() + self.interval
        self.store.snapshot()
        while not self.stop_event.is_set():
            self.store.wake.wait(0.05)
            if self.stop_event.is_set():
                break
            now = self.store.clock()
            if self.store.wake.is_set():
                self.store.wake.clear()
                self.last_write = now
            pending_write = (
                self.last_write is not None and now - self.last_write >= self.debounce
            )
            due = now >= next_periodic or pending_write
            allowed = (
                self.last_start is None or now - self.last_start >= self.minimum
            ) and now >= self.retry_at
            if due and allowed:
                self.last_write = None
                self.last_start = now
                self.step()
                next_periodic = self.last_start + self.interval
