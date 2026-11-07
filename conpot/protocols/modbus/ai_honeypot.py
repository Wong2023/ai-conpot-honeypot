"""Protocol facade for the autonomous, AI-owned boiler service."""

import copy
import json
import math
import os
import struct
import threading
import time
from pathlib import Path

import httpx
from openai import OpenAI

from conpot.core.plant_simulation import (
    PlantStore,
    SimulationRuntime,
    initial_state,
    public_state,
    SENSORS,
    BOUNDS,
)
from conpot.core.drumboiler_runtime import (
    enabled as drum_enabled,
    DrumBoilerStore,
    DrumBoilerBackend,
)
from conpot.core import drumboiler_io
from conpot.core.plant_models import OpenAIBackend, OllamaBackend
from conpot.core.unified_logger import (
    log_hacker_action,
    log_plant_state_change,
    log_ai_telemetry,
    log_cache_telemetry,
    log_session_summary,
    log_plant_observation,
    get_plant_state_snapshot,
)


def _ai_request_options():
    options = {"timeout": 30.0, "max_retries": 0}
    if "AI_REQUEST_TIMEOUT_SECONDS" in os.environ:
        try:
            value = float(os.environ["AI_REQUEST_TIMEOUT_SECONDS"])
            if not math.isfinite(value) or value <= 0:
                raise ValueError
        except ValueError:
            raise ValueError(
                "AI_REQUEST_TIMEOUT_SECONDS must be a positive finite number"
            ) from None
        options["timeout"] = value
    if "AI_MAX_RETRIES" in os.environ:
        try:
            value = int(os.environ["AI_MAX_RETRIES"])
            if not 0 <= value <= 10:
                raise ValueError
        except ValueError:
            raise ValueError("AI_MAX_RETRIES must be an integer from 0 to 10") from None
        # Plant requests always disable SDK retries; the scheduler owns backoff.
        options["max_retries"] = value
    return options


STATE_FILE = os.environ.get(
    "STATE_FILE_PATH",
    "/data/drumboiler_state.json" if drum_enabled() else "/data/factory_state.json",
)
AI_MODEL = os.environ.get("AI_MODEL") or "gpt-4o-mini"
AI_BASE_URL = os.environ.get("AI_BASE_URL", "").strip()
AI_COOLDOWN = float(os.environ.get("AI_SIM_INTERVAL_SECONDS", "15"))
STATE_LOCK = threading.RLock()
_LIFECYCLE_LOCK = threading.Lock()
_STOPPING = threading.Event()
_WORKERS, _WORKERS_LOCK = set(), threading.Lock()
_STORE = None
_RUNTIME = None
_PHYSICS_THREAD = None  # Compatibility name for the replacement model worker.
_RUNTIME_GENERATION = 0
_RUNTIME_STARTED = False
client = None
_client_key = os.environ.get("OPENAI_API_KEY", "") or (
    "local-model-no-auth" if AI_BASE_URL else ""
)
if not drum_enabled() and _client_key and not _client_key.startswith("YOUR_"):
    try:
        client = OpenAI(
            api_key=_client_key,
            base_url=AI_BASE_URL or None,
            http_client=httpx.Client(trust_env=False),
            **_ai_request_options(),
        )
    except Exception as error:
        print(
            "[!] AI client initialization failed: " + type(error).__name__, flush=True
        )


def __getattr__(name):
    if name == "AI_IN_FLIGHT":
        return bool(_RUNTIME and _RUNTIME.in_flight)
    raise AttributeError(name)


DEFAULT_STATE = {
    "analog_inputs": {"30001": 24.5, "30002": 1.0, "30003": 75.0},
    "coils": {"1": 0, "2": 0},
    "holding_registers": {"40001": 0},
    "recent_history": [],
    "sensor_history": [],
    "last_ai_update": 0,
    "last_physics_update": None,
    "last_update": 0,
}


def _normalize_state(state):
    result = copy.deepcopy(DEFAULT_STATE)
    for key, value in (state or {}).items():
        if isinstance(result.get(key), dict) and isinstance(value, dict):
            result[key].update(value)
        else:
            result[key] = copy.deepcopy(value)
    return result


def _store():
    global _STORE
    with STATE_LOCK:
        if _STORE is None or _STORE.path != Path(STATE_FILE):
            if drum_enabled():
                _STORE = DrumBoilerStore(STATE_FILE, lock=STATE_LOCK)
                return _STORE
            _STORE = PlantStore(
                STATE_FILE,
                lock=STATE_LOCK,
                host_auto=os.environ.get("AI_SIM_PROMPT_VARIANT") == "G",
            )
        return _STORE


def _publish(view):
    # One detached value prevents a reader from observing a partially updated DB.
    try:
        import conpot.core as core

        core.get_databus().set_value("ai_plant_snapshot", copy.deepcopy(view))
    except Exception:
        pass


def load_permanent_state():
    view = _store().snapshot()
    _publish(view)
    return view


def save_permanent_state(state):
    # This is a LOCAL initialization API, never a network-exposed physical reset.
    if state.get("schema_version") == 2 and "actual" not in state:
        state = {key: value for key, value in state.items() if key != "schema_version"}
    _store().initialize(state)
    _publish(_store().snapshot())


def _on_update(status, view, metrics, latency):
    _publish(view)
    log_ai_telemetry(
        model=AI_MODEL,
        base_url=(
            (
                os.environ.get("OLLAMA_URL")
                or AI_BASE_URL.removesuffix("/v1")
                or "http://ollama:11434"
            )
            if drum_enabled()
            else (AI_BASE_URL or "https://api.openai.com/v1")
        ),
        latency_ms=round(latency, 2),
        status=status,
        prompt_tokens=metrics.get("prompt_tokens", metrics.get("prompt_eval_count", 0)),
        completion_tokens=metrics.get(
            "completion_tokens", metrics.get("eval_count", 0)
        ),
        total_tokens=metrics.get(
            "total_tokens",
            metrics.get("prompt_eval_count", 0) + metrics.get("eval_count", 0),
        ),
        plant_state=get_plant_state_snapshot(view),
        extra={
            "ai_application": {
                "applied": status == "success",
                "applied_sensors": (
                    list(view["analog_inputs"]) if status == "success" else []
                ),
                "stale_sensors": [],
            },
            "simulation": view["simulation"],
        },
    )
    log_plant_observation(
        plant_state=get_plant_state_snapshot(view),
        reason="model_transition" if status == "success" else "model_error",
        interval_seconds=AI_COOLDOWN,
    )


def make_backend():
    if drum_enabled():
        return DrumBoilerBackend(
            os.environ.get("OLLAMA_URL")
            or AI_BASE_URL.removesuffix("/v1")
            or "http://ollama:11434",
            AI_MODEL,
            float(os.environ.get("AI_REQUEST_TIMEOUT_SECONDS", "30")),
        )
    from conpot.core.plant_prompts import SUPPORTED_VARIANTS

    variant = os.environ.get("AI_SIM_PROMPT_VARIANT", "A")
    if variant not in SUPPORTED_VARIANTS:
        raise ValueError("unknown AI_SIM_PROMPT_VARIANT")
    if (
        os.environ.get("AI_SIM_BACKEND", os.environ.get("AI_PROVIDER", "openai"))
        == "ollama"
    ):
        url = (
            os.environ.get("OLLAMA_URL")
            or AI_BASE_URL.removesuffix("/v1")
            or "http://ollama:11434"
        )
        return OllamaBackend(
            url,
            AI_MODEL,
            float(os.environ.get("AI_REQUEST_TIMEOUT_SECONDS", "30")),
            variant=variant,
        )
    return OpenAIBackend(client, AI_MODEL, variant=variant)


def start_physics_engine():
    """Compatibility startup hook: starts AI transitions, never numerical physics."""
    global _RUNTIME, _PHYSICS_THREAD, _RUNTIME_STARTED, _RUNTIME_GENERATION
    with _LIFECYCLE_LOCK:
        if _RUNTIME_STARTED:
            return _PHYSICS_THREAD
        if _RUNTIME and _RUNTIME.thread and _RUNTIME.thread.is_alive():
            raise RuntimeError("previous model worker is still draining")
        _RUNTIME_STARTED = True
        _STOPPING.clear()
        _RUNTIME_GENERATION += 1
        if os.environ.get("CONPOT_DISABLE_PHYSICS_THREAD", "").lower() in {
            "1",
            "true",
            "yes",
        } or os.environ.get("AI_SIM_AUTOSTART", "1").lower() in {"0", "false", "no"}:
            return None
        _RUNTIME = SimulationRuntime(
            _store(),
            make_backend(),
            interval=AI_COOLDOWN,
            minimum=float(os.environ.get("AI_SIM_MIN_INTERVAL_SECONDS", "5")),
            debounce=float(os.environ.get("AI_SIM_DEBOUNCE_SECONDS", ".25")),
            on_update=_on_update,
        )
        _PHYSICS_THREAD = _RUNTIME.start()
        return _PHYSICS_THREAD


def stop_background_workers(timeout=5):
    global _RUNTIME_STARTED, _RUNTIME_GENERATION
    _STOPPING.set()
    _RUNTIME_STARTED = False
    _RUNTIME_GENERATION += 1
    if _RUNTIME:
        _RUNTIME.stop(timeout)
    deadline = time.monotonic() + timeout
    with _WORKERS_LOCK:
        workers = list(_WORKERS)
    for worker in workers:
        worker.join(max(0, deadline - time.monotonic()))


def _apply(commands, context=None):
    store = _store()
    with STATE_LOCK:
        before = store.snapshot()
        view = store.apply(commands)
    _publish(view)
    context = context or {}
    for kind, key, value in commands:
        old = (
            before["analog_inputs"].get(key)
            if kind in {"override", "release"}
            else before["coils"].get(key) if kind == "pump" else None
        )
        details = f"Accepted {kind} {key}: {value}"
        target = f"{kind}:{key}"
        if kind == "pump":
            target = (
                "Cooling Pump" if key == "1" else "Water Feed Pump"
            ) + f" (Coil {key})"
        elif kind in {"override", "release"} and not drum_enabled():
            target = f"Boiler Sensor {key} (DB1.DBD{SENSORS.index(key) * 4})"
        log_hacker_action(
            session_id=context.get("session_id"),
            src_ip=context.get("src_ip"),
            src_port=context.get("src_port"),
            dst_ip=context.get("dst_ip"),
            dst_port=context.get("dst_port"),
            protocol=context.get("protocol", "modbus"),
            target=target,
            old_value=old,
            new_value=value,
            details=details,
            plant_state=get_plant_state_snapshot(view),
        )
        log_plant_state_change(
            session_id=context.get("session_id"),
            plant_state=get_plant_state_snapshot(view),
            details=details,
        )
    return view


def read_sensor_registers(registers, session_context=None, slave_id=1):
    view = load_permanent_state()
    context = session_context or {}
    for _ in registers:
        log_cache_telemetry(
            session_id=context.get("session_id"),
            src_ip=context.get("src_ip"),
            src_port=context.get("src_port"),
            protocol="modbus",
            outcome="hit",
            cache_age_ms=(view["simulation"]["age_seconds"] or 0) * 1000,
            cooldown_ms=AI_COOLDOWN * 1000,
            ai_available=client is not None,
            ai_in_flight=bool(_RUNTIME and _RUNTIME.in_flight),
            refresh_triggered=False,
            plant_state=get_plant_state_snapshot(view),
        )
    return [
        f"{int(round(view['analog_inputs'].get(str(key), 0))):04X}" for key in registers
    ], view


def process_hacker_action(
    action_type, register, value=None, slave_id=1, session_context=None
):
    if action_type == "READ_ANALOG":
        return read_sensor_registers([register], session_context, slave_id)[0][0]
    if slave_id == 1 and register in ("1", "2"):
        if action_type == "WRITE":
            _apply([("pump", register, int(value))], session_context)
        return f"{load_permanent_state()['coils'][register]:02X}"
    return "0000"


def s7_get_sensor_floats(session_context=None):
    view = load_permanent_state()
    return tuple(view["analog_inputs"][key] for key in SENSORS)


def s7_get_pump_bits():
    view = load_permanent_state()
    return view["coils"]["1"], view["coils"]["2"]


def read_control_registers(address, quantity):
    state = load_permanent_state()
    actual = state["analog_inputs"]
    values = [
        round(state["setpoints"]["temperature"] * 10),
        round(state["setpoints"]["water_level"] * 10),
        int(state["modes"]["1"] == "AUTO") | (int(state["modes"]["2"] == "AUTO") << 1),
        state["override_mask"],
        0,
        round(actual["30001"] * 10),
        round(actual["30002"] * 100),
        round(actual["30003"] * 10),
    ]
    offset = address - 40001
    if offset < 0 or quantity < 1 or offset + quantity > len(values):
        raise ValueError("unsupported control address")
    return values[offset : offset + quantity]


def _mode_commands(mask, selected=3):
    if mask & ~3:
        raise ValueError("unsupported mode bits")
    return [
        ("mode", str(i + 1), "AUTO" if mask & (1 << i) else "MANUAL")
        for i in range(2)
        if selected & (1 << i)
    ]


def _release_commands(mask):
    if mask & ~7:
        raise ValueError("unsupported release bits")
    return [("release", key, None) for i, key in enumerate(SENSORS) if mask & (1 << i)]


def write_control_registers(address, values, session_context=None):
    if address < 40001 or address + len(values) > 40009:
        raise ValueError("unsupported control address")
    commands = []
    for register, value in enumerate(values, address):
        if register == 40004:
            raise PermissionError("override status is read-only")
        if register in (40001, 40002):
            commands.append(
                (
                    "setpoint",
                    "temperature" if register == 40001 else "water_level",
                    value / 10,
                )
            )
        elif register == 40003:
            commands.extend(_mode_commands(value))
        elif register == 40005:
            commands.extend(_release_commands(value))
        else:
            commands.append(
                (
                    "override",
                    SENSORS[register - 40006],
                    value / (100 if register == 40007 else 10),
                )
            )
    return _apply(commands, session_context)


S7_SENSOR_BY_OFFSET = {0: "30001", 4: "30002", 8: "30003"}
S7_SENSOR_CLAMP = BOUNDS


def s7_apply_db_write(offset, raw_bytes, session_context=None, bit_mask=None):
    if drum_enabled():
        try:
            commands = drumboiler_io.db_write(offset, raw_bytes, bit_mask)
            _apply(commands, dict(session_context or {}, protocol="s7comm"))
            return True
        except (ValueError, PermissionError, struct.error):
            return False
    if not raw_bytes or offset < 0 or offset + len(raw_bytes) > 24:
        return False
    commands = []
    end = offset + len(raw_bytes)
    try:
        for start, size in (
            (0, 4),
            (4, 4),
            (8, 4),
            (12, 1),
            (13, 1),
            (14, 1),
            (15, 1),
            (16, 4),
            (20, 4),
        ):
            if start >= end or start + size <= offset:
                continue
            if offset > start or end < start + size or start == 14:
                return False
            data = raw_bytes[start - offset : start - offset + size]
            selected = bit_mask[start - offset] if bit_mask is not None else 255
            if start in S7_SENSOR_BY_OFFSET:
                commands.append(
                    (
                        "override",
                        S7_SENSOR_BY_OFFSET[start],
                        struct.unpack(">f", data)[0],
                    )
                )
            elif start == 12:
                if data[0] & ~3:
                    return False
                commands.extend(
                    ("pump", str(i + 1), (data[0] >> i) & 1)
                    for i in range(2)
                    if selected & (1 << i)
                )
            elif start == 13:
                commands.extend(_mode_commands(data[0], selected))
            elif start == 15:
                commands.extend(_release_commands(data[0] & selected))
            else:
                commands.append(
                    (
                        "setpoint",
                        "temperature" if start == 16 else "water_level",
                        struct.unpack(">f", data)[0],
                    )
                )
        _apply(commands, dict(session_context or {}, protocol="s7comm"))
        return True
    except (ValueError, PermissionError, struct.error):
        return False


# --- 4. Session summary: AI recaps an attacker session for the SOC/blue team ---
# Fires once when a session closes (or periodically for unusually long sessions).
# One AI call per session, in a background thread, so it never blocks protocol
# handling. If the AI is unavailable, a deterministic local summary is logged
# instead, so the SOC always gets a record.
SESSION_SUMMARY_MIN_EVENTS = int(os.environ.get("SESSION_SUMMARY_MIN_EVENTS", "1"))
_SUMMARY_IN_FLIGHT = set()
_SUMMARY_LOCK = threading.Lock()


def _collect_session_events(session_id):
    """Pull this session's events from the in-memory buffer (newest kept)."""
    from conpot.core.unified_logger import unified_logger as _ul

    events = _ul.get_recent_events(limit=200)
    return [e for e in events if e.get("session_id") == str(session_id)]


def _summarize_session_stats(events):
    reads = writes = actions = 0
    protocols = set()
    for e in events:
        et = e.get("event_type")
        proto = (e.get("network") or {}).get("protocol")
        if proto and proto != "ai_engine":
            protocols.add(proto)
        if et == "hacker_action":
            actions += 1
        elif et == "ics_request":
            rt = str((e.get("ics") or {}).get("request_type", "")).upper()
            if rt == "WRITE":
                writes += 1
            elif rt == "READ":
                reads += 1
    return reads, writes, actions, sorted(protocols)


def _build_session_summary_prompt(session_id, events, duration_sec):
    reads, writes, actions, protocols = _summarize_session_stats(events)
    lines = []
    for e in events:
        et = e.get("event_type")
        if et == "hacker_action":
            a = e.get("action") or {}
            lines.append(
                f"- ATTACK: {a.get('target')} {a.get('old_value')}->{a.get('new_value')} ({a.get('details')})"
            )
        elif et == "ics_request":
            ics = e.get("ics") or {}
            lines.append(
                f"- {ics.get('request_type')} {ics.get('function_name')} on {(e.get('network') or {}).get('protocol')}"
            )
    joined = chr(10).join(lines[:40]) or "- (no protocol activity recorded)"
    return f"""You are a SCADA security analyst writing a short incident note for the SOC blue team.
Summarize this honeypot attacker session in 2-3 plain-English sentences.
Be concrete about what the attacker touched and whether it looked like sabotage, reconnaissance, or scanning.

Protocol and address rules:
- Use the protocols recorded below. Never describe S7comm-only activity as Modbus.
- Both protocols access the same shared plant state.
- Internal sensor identifiers 30001, 30002, 30003 mean temperature, pressure, and water level.
- For Modbus: these are input registers 30001, 30002, 30003.
  Cooling pump = Coil 1; water feed pump = Coil 2.
  Input registers are read-only; pump coils are writable.
- For S7comm: temperature = DB1.DBD0, pressure = DB1.DBD4,
  water level = DB1.DBD8, cooling pump = DB1.DBX12.0,
  water feed pump = DB1.DBX12.1.
  Sensor values and pump bits in DB1 are writable.
- When an S7 event uses an internal sensor or coil identifier,
  describe it using the corresponding DB1 address.
- If an event's protocol is unclear in a mixed-protocol session,
  name the process variable without guessing its address.
- Successful writes are supported honeypot behavior and are logged.
  Do not claim a security or telemetry bypass without explicit evidence.
- Report failed requests as attempts, not successful changes.
- A write of an unchanged value does not prove a state change.
- Do not invent register ranges, actions, outcomes, or operational context.
- Do not call activity sabotage solely because a write occurred.
  If intent is unclear, say so.
- Do not include internal identifiers such as 30001 or Modbus coil
  addresses when describing S7comm events.
- In this plain-text summary, use only DB1 addresses for S7comm
  activity. Never include internal identifiers 30001, 30002, 30003
  or Modbus coil addresses when describing S7comm events.

Session id: {session_id}
Duration: {duration_sec:.0f} seconds
Protocols: {', '.join(protocols) or 'none'}
Reads: {reads}  Writes: {writes}  Pump/sensor overrides: {actions}

Event log:
{joined}

Return only the summary text, no preamble."""


def _session_summary_worker(session_context, reason, duration_sec):
    session_id = session_context.get("session_id") if session_context else None
    try:
        events = _collect_session_events(session_id)
        if len(events) < SESSION_SUMMARY_MIN_EVENTS:
            return
        reads, writes, actions, protocols = _summarize_session_stats(events)
        summary_text = None
        summary_origin = "fallback"
        status = "success"
        error_message = None
        if client is not None:
            try:
                prompt = _build_session_summary_prompt(
                    session_id, events, duration_sec or 0.0
                )
                resp = client.chat.completions.create(
                    model=AI_MODEL,
                    messages=[
                        {
                            "role": "system",
                            "content": "You are a concise SCADA SOC analyst.",
                        },
                        {"role": "user", "content": prompt},
                    ],
                )
                summary_text = (resp.choices[0].message.content or "").strip()
                if summary_text:
                    summary_origin = "model"
            except Exception as ai_err:
                status = "error"
                error_message = str(ai_err)
        else:
            status = "error"
            error_message = "AI client unavailable"

        if not summary_text:
            # Deterministic fallback so the SOC always gets a record.
            verb = (
                "attempted sabotage"
                if actions or writes
                else "performed reconnaissance/scanning"
            )
            summary_text = (
                f"Attacker session over {', '.join(protocols) or 'no'} {verb}: "
                f"{reads} reads, {writes} writes, {actions} pump/sensor overrides "
                f"in {duration_sec:.0f}s."
            )
            if status == "success":
                status = "success"

        if summary_text:
            print(f" [AI SESSION SUMMARY] {summary_text}", flush=True)

        log_session_summary(
            session_id=session_id,
            src_ip=session_context.get("src_ip") if session_context else None,
            src_port=session_context.get("src_port") if session_context else None,
            dst_ip=session_context.get("dst_ip") if session_context else None,
            dst_port=session_context.get("dst_port") if session_context else None,
            protocol=(protocols[0] if protocols else "modbus"),
            summary_text=summary_text,
            reason=reason,
            duration_sec=round(duration_sec, 1) if duration_sec else None,
            action_count=actions,
            read_count=reads,
            write_count=writes,
            protocols=protocols,
            model=AI_MODEL if client is not None else None,
            status=status,
            error_message=error_message,
            extra={"summary_origin": summary_origin},
        )
    except Exception as e:
        print(f"[!] Session summary error: {e}", flush=True)
    finally:
        with _SUMMARY_LOCK:
            _SUMMARY_IN_FLIGHT.discard(str(session_id))
        with _WORKERS_LOCK:
            _WORKERS.discard(threading.current_thread())


def trigger_session_summary(session_context, reason="session_closed", duration_sec=0.0):
    """Fire-and-forget: generate an AI session summary in a background thread.

    Deduplicated per session so a close plus a long-session tick cannot double up.
    Safe to call from protocol servers; never raises, never blocks.
    """
    try:
        if drum_enabled() or os.environ.get("AI_SESSION_SUMMARIES", "1").lower() in {
            "0",
            "false",
            "no",
        }:
            return
        session_id = session_context.get("session_id") if session_context else None
        if not session_id or _STOPPING.is_set():
            return
        with _SUMMARY_LOCK:
            if str(session_id) in _SUMMARY_IN_FLIGHT:
                return
            _SUMMARY_IN_FLIGHT.add(str(session_id))
        worker = threading.Thread(
            target=_session_summary_worker,
            args=(dict(session_context), reason, duration_sec),
            name="conpot-session-summary",
            daemon=True,
        )
        with _WORKERS_LOCK:
            _WORKERS.add(worker)
        try:
            worker.start()
        except Exception:
            with _WORKERS_LOCK:
                _WORKERS.discard(worker)
            with _SUMMARY_LOCK:
                _SUMMARY_IN_FLIGHT.discard(str(session_id))
            raise
    except Exception as e:
        print(f"[!] trigger_session_summary error: {e}", flush=True)
