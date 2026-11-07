"""Opt-in Llama-owned drum process. The offline teacher is never called here."""

import copy
import json
import math
import os
from pathlib import Path
import threading
import time

import httpx

from . import drumboiler_contract as contract


def enabled():
    return os.environ.get("AI_PLANT_PROFILE", "") == contract.PROFILE


def configuration(request):
    return copy.deepcopy(
        {k: request[k] for k in ("modes", "setpoints", "manual_commands", "overrides")}
    )


def initial():
    request = json.loads(
        Path(__file__).with_name("drumboiler_initial.json").read_text(encoding="utf-8")
    )
    contract.validate_input(request)
    return {
        "profile": contract.PROFILE,
        "schema_version": 3,
        "actual": request["actual_start"],
        "prior_commands": request["prior_commands"],
        "commands": copy.deepcopy(request["prior_commands"]),
        "controller_memory": request["controller_memory"],
        "basis": configuration(request),
        "live": configuration(request),
        "simulation_time": 0.0,
        "revision": 0,
        "generation": 0,
        "events": [],
        "status": "awaiting_model",
        "error": None,
        "last_attempt_at": None,
        "last_success_at": None,
        "sample_at": None,
    }


def change(config, commands, prior):
    result = copy.deepcopy(config)
    for kind, key, value in commands:
        if kind == "override" and key in contract.SENSORS:
            result["overrides"][key] = contract.finite(
                value, contract.REPORTED_BOUNDS[contract.SENSORS.index(key)]
            )
        elif kind == "release" and key in contract.SENSORS:
            result["overrides"].pop(key, None)
        elif kind == "command" and key in contract.ACTUATORS:
            result["manual_commands"][key] = contract.finite(
                value, contract.COMMAND_BOUNDS[contract.ACTUATORS.index(key)]
            )
            result["modes"][key] = "MANUAL"
        elif (
            kind == "mode" and key in contract.ACTUATORS and value in {"AUTO", "MANUAL"}
        ):
            if value == "MANUAL" and result["modes"][key] != "MANUAL":
                result["manual_commands"][key] = prior[key]
            result["modes"][key] = value
        elif kind == "setpoint" and key in contract.TARGETS:
            result["setpoints"][key] = contract.finite(
                value, contract.TARGET_BOUNDS[contract.TARGETS.index(key)]
            )
        else:
            raise ValueError("unknown drum boiler command")
    return result


class DrumBoilerStore:
    """Persist true state privately; publish reported values and accepted controls."""

    def __init__(self, path, lock=None, clock=time.monotonic):
        self.path, self.lock, self.clock = Path(path), lock or threading.RLock(), clock
        self.wake = threading.Event()
        self.state = None
        self.origin = self.clock()
        self.offset = 0.0
        self.paused = False

    def _load(self):
        if self.state is None:
            if self.path.exists():
                state = json.loads(self.path.read_text(encoding="utf-8"))
                if (
                    state.get("profile") != contract.PROFILE
                    or state.get("schema_version") != 3
                ):
                    raise ValueError("drum profile requires its own state file")
                self.state = state
                self.offset = state["simulation_time"]
            else:
                self.state = initial()
            self.origin = self.clock()
        return self.state

    def now(self):
        self._load()
        return self.offset + (0 if self.paused else max(0, self.clock() - self.origin))

    def pause(self):
        with self.lock:
            self.offset = self.now()
            self.paused = True

    def resume(self):
        with self.lock:
            self._load()
            if self.paused:
                self.origin, self.paused = self.clock(), False

    def save(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.path.with_suffix(self.path.suffix + ".tmp")
        temporary.write_text(json.dumps(self.state, allow_nan=False), encoding="utf-8")
        # Windows scanners may briefly hold a checkpoint without delete sharing.
        # Retry only the atomic replacement; never rerun inference or discard state.
        for attempt in range(6):
            try:
                temporary.replace(self.path)
                break
            except PermissionError as error:
                if getattr(error, "winerror", None) not in {5, 32, 33} or attempt == 5:
                    raise
                time.sleep(0.01 * 2**attempt)

    def initialize(self, value):
        if value.get("profile") != contract.PROFILE or value.get("schema_version") != 3:
            raise ValueError("explicit drum-profile checkpoint required")
        with self.lock:
            previous = self.state
            self.state = copy.deepcopy(value)
            try:
                self.save()
            except Exception:
                self.state = previous
                raise
            self.offset, self.origin = value["simulation_time"], self.clock()

    def snapshot(self):
        with self.lock:
            state = self._load()
            live = state["live"]
            reported = {
                k: live["overrides"].get(k, state["actual"][k])
                for k in contract.SENSORS
            }
            return {
                "profile": contract.PROFILE,
                "schema_version": 3,
                "analog_inputs": reported,
                "reported": copy.deepcopy(reported),
                "commands": copy.deepcopy(state["commands"]),
                "coils": {},
                "modes": copy.deepcopy(live["modes"]),
                "setpoints": copy.deepcopy(live["setpoints"]),
                "override_mask": sum(
                    1 << i
                    for i, k in enumerate(contract.SENSORS)
                    if k in live["overrides"]
                ),
                "simulation": {
                    "time": state["simulation_time"],
                    "status": state["status"],
                    "error": state["error"],
                    "pending_events": len(state["events"]),
                    "age_seconds": max(0, self.now() - state["simulation_time"]),
                    "last_attempt_at": state["last_attempt_at"],
                    "last_success_at": state["last_success_at"],
                },
            }

    def apply(self, commands):
        with self.lock:
            previous = self._load()
            state = copy.deepcopy(previous)
            # Validate the complete transaction before changing any state.
            live = change(state["live"], commands, state["commands"])
            if len(state["events"]) >= 1024:
                raise ValueError("pending command queue full")
            state["revision"] += 1
            # Capture mode-to-MANUAL latches at acceptance, not during a later replay.
            state["events"].append(
                {
                    "time": max(self.now(), state["simulation_time"]),
                    "revision": state["revision"],
                    "config": copy.deepcopy(live),
                }
            )
            state["live"] = live
            for key in contract.ACTUATORS:
                if live["modes"][key] == "MANUAL":
                    state["commands"][key] = live["manual_commands"][key]
            self.state = state
            try:
                self.save()
            except Exception:
                self.state = previous
                raise
            self.wake.set()
            return self.snapshot()

    def request(self, target=None):
        with self.lock:
            state = self._load()
            start = state["simulation_time"]
            limit = self.now() if target is None else contract.finite(target)
            if limit < start:
                raise ValueError("simulation time cannot move backwards")
            end = min(limit, (math.floor((start + 1e-8) / 15) + 1) * 15, start + 15)
            basis = copy.deepcopy(state["basis"])
            consumed = []
            for event in state["events"]:
                if event["time"] <= start:
                    basis = copy.deepcopy(event["config"])
                    consumed.append(event["revision"])
                else:
                    end = min(end, event["time"])
                    break
            request = {
                "profile": contract.PROFILE,
                "start_seconds": start,
                "elapsed_seconds": end - start,
                "actual_start": copy.deepcopy(state["actual"]),
                "reported_start": {
                    k: basis["overrides"].get(k, state["actual"][k])
                    for k in contract.SENSORS
                },
                **basis,
                "prior_commands": copy.deepcopy(state["prior_commands"]),
                "controller_memory": copy.deepcopy(state["controller_memory"]),
            }
            contract.validate_input(request)
            return {
                "input": request,
                "consumed": consumed,
                "revision": state["revision"],
                "generation": state["generation"],
                "to_time": end,
            }

    def commit(self, request, result):
        value = contract.validate_result(request["input"], result)
        with self.lock:
            previous = self._load()
            if (
                previous["generation"] != request["generation"]
                or previous["simulation_time"] != request["input"]["start_seconds"]
            ):
                raise ValueError("obsolete drum transition")
            state = copy.deepcopy(previous)
            state.update(
                actual=value["actual"],
                prior_commands=value["commands"],
                controller_memory=value["controller_memory"],
                simulation_time=request["to_time"],
                basis=configuration(request["input"]),
                generation=state["generation"] + 1,
                status="valid",
                error=None,
                last_success_at=time.time(),
                sample_at=time.time(),
            )
            state["events"] = [
                e for e in state["events"] if e["revision"] not in request["consumed"]
            ]
            for key in contract.ACTUATORS:
                if state["live"]["modes"][key] == "MANUAL":
                    state["commands"][key] = state["live"]["manual_commands"][key]
                elif state["revision"] == request["revision"]:
                    state["commands"][key] = value["commands"][key]
            self.state = state
            try:
                self.save()
            except Exception:
                self.state = previous
                raise
            try:
                with self.path.with_suffix(".transitions.private.ndjson").open(
                    "a", encoding="utf-8"
                ) as audit:
                    audit.write(
                        json.dumps(
                            {"at": time.time(), "request": request, "result": value},
                            allow_nan=False,
                        )
                        + "\n"
                    )
            except OSError:
                state["audit_error"] = "OSError"
            # Event splits can require several model calls for one wall interval.
            # Ask the existing scheduler for bounded catch-up (its minimum delay
            # still applies), rather than accumulating one extra 15 s of lag per
            # split or outage. Reads never request this work.
            now = self.now()
            if now - state["simulation_time"] >= contract.DECISION_PERIOD or any(
                event["time"] <= now for event in state["events"]
            ):
                self.wake.set()
            return self.snapshot()

    def failure(self, error):
        with self.lock:
            self._load()
            self.state.update(status="error", error=type(error).__name__)
            self.save()


class DrumBoilerBackend:
    """Raw completion transport preserves the base-model training prompt exactly."""

    def __init__(self, url, model, timeout=30):
        if not model or model == "gpt-4o-mini":
            raise ValueError("Set AI_MODEL to the trained drum-boiler Ollama model")
        self.url, self.model, self.timeout = url.rstrip("/"), model, timeout
        self.last_metrics = {}

    def advance(self, request):
        payload = {
            "model": self.model,
            "prompt": contract.render_prompt(request["input"]),
            "raw": True,
            "stream": False,
            "format": "json",
            "options": {"temperature": 0, "num_ctx": 4096, "num_predict": 1024},
        }
        with httpx.Client(timeout=self.timeout, trust_env=False) as client:
            response = client.post(self.url + "/api/generate", json=payload)
            response.raise_for_status()
            body = response.json()
        self.last_metrics = {
            k: body.get(k, 0) for k in ("prompt_eval_count", "eval_count")
        }
        if body.get("done_reason") == "length" or not body.get("done", False):
            raise ValueError("incomplete drum model completion")
        return json.loads(body["response"])
