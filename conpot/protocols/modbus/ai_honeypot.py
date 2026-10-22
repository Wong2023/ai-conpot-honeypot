import json
import os
import struct
import sys
import threading
import time

import httpx
from openai import OpenAI

try:
    from conpot.core.unified_logger import (
        log_hacker_action,
        log_plant_state_change,
        log_ai_telemetry,
        log_cache_telemetry,
        log_session_summary,
        log_plant_observation,
        get_plant_state_snapshot,
    )
except ImportError:
    _core_dir = os.path.normpath(
        os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "core")
    )
    if _core_dir not in sys.path:
        sys.path.insert(0, _core_dir)
    from unified_logger import (
        log_hacker_action,
        log_plant_state_change,
        log_ai_telemetry,
        log_cache_telemetry,
        log_session_summary,
        log_plant_observation,
        get_plant_state_snapshot,
    )

OPENAI_API_KEY = os.environ.get("OPENAI_API_KEY", "")
# Optional OpenAI-compatible endpoint. Empty = api.openai.com (unchanged
# behaviour). Point it at a local server for offline/private inference, e.g.
# Ollama (http://host.docker.internal:11434/v1) or vLLM. The API key can be
# any non-empty string for Ollama; the wizard still writes a real key.
AI_BASE_URL = os.environ.get("AI_BASE_URL", "").strip()
client = None
_client_key = OPENAI_API_KEY or ("ollama" if AI_BASE_URL else "")
if _client_key and not _client_key.startswith("YOUR_"):
    try:
        client = OpenAI(
            api_key=_client_key,
            base_url=AI_BASE_URL or None,
            http_client=httpx.Client(trust_env=False),
        )
    except Exception as e:
        print(f"[!] OpenAI init error: {e}", flush=True)

# Path is configurable so the engine also runs outside Docker (e.g. on Windows).
STATE_FILE = os.environ.get("STATE_FILE_PATH", "/data/factory_state.json")
# Model is configurable via the setup wizard / .env; empty string falls back.
AI_MODEL = os.environ.get("AI_MODEL") or "gpt-4o-mini"
AI_COOLDOWN = (
    15.0  # Seconds between OpenAI calls; reads in between are served from cache
)
HISTORY_SAMPLE_INTERVAL = 6.0
HISTORY_RETENTION = 90.0
HISTORY_MAX_SAMPLES = int(HISTORY_RETENTION / HISTORY_SAMPLE_INTERVAL) + 1
try:
    PLANT_TELEMETRY_INTERVAL = max(
        0.0, float(os.environ.get("CONPOT_PLANT_TELEMETRY_INTERVAL", "30"))
    )
except ValueError:
    PLANT_TELEMETRY_INTERVAL = 30.0
STATE_LOCK = threading.Lock()
AI_IN_FLIGHT = False  # True while a background OpenAI request is running

DEFAULT_STATE = {
    "holding_registers": {"40001": 0},
    "analog_inputs": {"30001": 24.5, "30002": 1.0, "30003": 75.0},
    "coils": {"1": 0, "2": 0},
    "last_update": time.time(),
    "last_physics_update": None,
    "last_ai_update": 0,
    "recent_history": [],
    "sensor_history": [],
}


def _normalize_state(state):
    """Merge a persisted state with the current schema defaults.

    Older snapshots can legitimately contain only the register or coil that
    was touched most recently.  Returning a complete schema here prevents the
    always-on physics thread from failing when a newly introduced field is
    absent from an existing ``factory_state.json`` file.
    """
    normalized = json.loads(json.dumps(DEFAULT_STATE))
    if not isinstance(state, dict):
        return normalized

    for section in ("holding_registers", "analog_inputs", "coils"):
        persisted_section = state.get(section)
        if isinstance(persisted_section, dict):
            normalized[section].update(persisted_section)

    for field in ("last_update", "last_physics_update", "last_ai_update"):
        if field in state:
            normalized[field] = state[field]

    for field in ("recent_history", "sensor_history"):
        if isinstance(state.get(field), list):
            normalized[field] = state[field]

    return normalized


def load_permanent_state():
    if os.path.exists(STATE_FILE):
        try:
            with open(STATE_FILE, "r") as f:
                return _normalize_state(json.load(f))
        except Exception:
            pass
    return _normalize_state(None)


def save_permanent_state(state):
    # This timestamp is for persistence/HMI only, never the physics stopwatch.
    state["last_update"] = time.time()
    try:
        os.makedirs(os.path.dirname(STATE_FILE), exist_ok=True)
        with open(STATE_FILE, "w") as f:
            json.dump(state, f, indent=2)
    except Exception:
        pass


def _history_snapshot(state, now, event_text=None):
    return {
        "time": now,
        "temp": state["analog_inputs"].get("30001", 0.0),
        "pressure": state["analog_inputs"].get("30002", 0.0),
        "water": state["analog_inputs"].get("30003", 0.0),
        "cooling": state["coils"].get("1", 0),
        "feed": state["coils"].get("2", 0),
        "event": event_text,
    }


def _record_history_entry(state, event_text=None):
    """Keep the last 15 command/AI events independently of periodic readings."""
    state.setdefault("recent_history", []).append(
        _history_snapshot(state, time.time(), event_text)
    )
    # Keep last 15 entries
    if len(state["recent_history"]) > 15:
        state["recent_history"] = state["recent_history"][-15:]


def _prune_sensor_history(state, now):
    cutoff = now - HISTORY_RETENTION
    state["sensor_history"] = [
        entry
        for entry in state.get("sensor_history", [])
        if isinstance(entry, dict)
        and isinstance(entry.get("time"), (int, float))
        and cutoff <= entry["time"] <= now
    ][-HISTORY_MAX_SAMPLES:]


def _record_sensor_snapshot(state, now):
    """Record one real reading; the physics loop controls the sampling cadence."""
    state.setdefault("sensor_history", []).append(_history_snapshot(state, now))
    _prune_sensor_history(state, now)


def generate_ai_physics_prompt(state, snapshot_age):
    history_text = ""
    snapshot_time = state.get("snapshot_time") or time.time()
    for title, entries in (
        (
            "PLANT READINGS (last 90 seconds; sampled every 6 seconds)",
            state.get("sensor_history", []),
        ),
        ("RECENT EVENTS (last 15 entries)", state.get("recent_history", [])),
    ):
        if not entries:
            continue
        history_text += f"{title}:\n"
        for entry in entries:
            age = max(0.0, snapshot_time - entry["time"])
            cooling_str = "ON" if entry["cooling"] else "OFF"
            feed_str = "ON" if entry["feed"] else "OFF"
            event_str = f" [{entry['event']}]" if entry["event"] else ""
            history_text += f"  {age:.1f}s ago: temp={entry['temp']:.1f}°C pressure={entry['pressure']:.2f}bar water={entry['water']:.1f}% cooling={cooling_str} feed={feed_str}{event_str}\n"
        history_text += "\n"

    return f"""
        You are the thermodynamic simulation engine and SCADA security telemetry generator 
        for an industrial boiler honeypot (Modbus TCP / Siemens S7). 
        Output strictly JSON with keys: 30001, 30002, 30003, engineer_comment.

    PROTOCOL ADDRESS MAP:
    Modbus and S7comm access the SAME shared plant state through different addresses.

    Modbus TCP:
    - Input register 30001 = temperature.
    - Input register 30002 = steam pressure.
    - Input register 30003 = water level.
    - Coil 1 = cooling pump.
    - Coil 2 = water feed pump.
    - Sensor input registers are read-only; pump coils are writable.

    Siemens S7comm:
    - DB1.DBD0 (REAL) = temperature.
    - DB1.DBD4 (REAL) = steam pressure.
    - DB1.DBD8 (REAL) = water level.
    - DB1.DBX12.0 (BOOL) = cooling pump.
    - DB1.DBX12.1 (BOOL) = water feed pump.
    - Both sensor values and pump bits in DB1 are writable.

    TELEMETRY RULES:
    - Identify the protocol from the supplied activity history, never from the JSON keys.
    - For Modbus activity, use Modbus register and coil addresses.
    - For S7comm activity, use DB1 addresses.
    - If the protocol is unknown, refer to process variables without guessing addresses.
    - Successful S7 writes are supported honeypot behavior and are logged.
    - Do not claim a security or logging bypass without explicit evidence.
    - Distinguish observed actions from inferred intent.
    - Do not invent reads, writes, register ranges, or attacker actions.
    - A pump's current state alone does not prove that the current client changed it.
    - If no attacker activity is supplied, describe only the current plant condition.
    - JSON keys 30001, 30002, 30003 are internal shared-state identifiers
      and MUST remain unchanged even for S7comm activity.
    - In engineer_comment, use only DB1 addresses for S7comm events.
    - Do not include internal identifiers such as 30001 or Modbus coil addresses when describing S7comm events.
    - Keep internal identifiers only as the numeric JSON field names.


    {history_text}CURRENT STATES:
    - Temperature (Slave 2, Modbus 30001 / S7 DB1.DBD0): {state["analog_inputs"]["30001"]} degC
    - Steam Pressure (Slave 3, Modbus 30002 / S7 DB1.DBD4): {state["analog_inputs"]["30002"]} bar
    - Water Level (Slave 4, 30003 / S7 DB1.DBD8): {state["analog_inputs"]["30003"]} %
    - Cooling Pump (Slave 1, Modbus Coil 1 / S7 DB1.DBX12.0): {state["coils"]["1"]} (1=ON, 0=OFF)
    - Water Feed Pump (Slave 4, Modbus Coil 2 / S7 DB1.DBX12.1): {state["coils"]["2"]} (1=ON, 0=OFF)
    - Time since last local physics update at snapshot capture: {snapshot_age:.2f} seconds (context only).

    TIMING RULE:
    Local Python physics has already advanced these readings to the last physics update.
    Review the supplied snapshot and timed history. Do not advance time again.
    Return only small adjustments to this snapshot, within +/-0.2 per sensor.

    PHYSICAL RELATIONSHIPS (already applied by local physics):
    1. Temperature: If Cooling Pump is 0, heats up (+0.1 degC/sec) under load towards 95.0 degC. If ON, cools down (-0.08 degC/sec) towards 25.0 degC.
    2. Steam Pressure: Directly depends on Temperature. Formula: P = Temp * 0.04. Must change proportionally to current temp.
    3. Water Level: If Temp > 60 degC, water evaporates (-0.01%/sec). If Water Feed Pump is 1, level increases (+0.15%/sec). Bounds: 0.0% to 100.0%.
    4. Realism: Add subtle random noise to all three values (-0.2 to +0.2) to simulate real hardware jitter.

    OUTPUT FORMAT:
    Return only a valid JSON object, without Markdown or additional text.
    Use numeric values for 30001, 30002, and 30003.
    Write engineer_comment in English, in 1-3 brief sentences describing
    the plant condition and any attacker actions supported by the history.

    Return strictly a JSON object with these exact keys:
    {{
        "30001": (float, new temperature),
        "30002": (float, new pressure),
        "30003": (float, new water level),
        "engineer_comment": (brief text in English explaining the current industrial status)
    }}

    The example values illustrate the format only.
    Base your response on the supplied snapshot and trends; do not add another elapsed-time step.
    """


def _compute_baseline_math(snap, dt):
    t = float(snap["analog_inputs"]["30001"])
    p_pump = int(snap["coils"]["1"])
    w_pump = int(snap["coils"]["2"])
    w_level = float(snap["analog_inputs"]["30003"])

    if p_pump == 1:
        t = max(25.0, t - (dt * 0.08))
    else:
        t = min(95.0, t + (dt * 0.1))

    p = t * 0.04
    if t > 60.0:
        w_level -= dt * 0.01
    if w_pump == 1:
        w_level += dt * 0.15

    # Retain fractional progress between ticks; round only when presenting
    # readings. A two-second evaporation step is only 0.02 percentage points.
    return t, max(0.0, p), max(0.0, min(100.0, w_level))


def fallback_if_ai_failed_or_throttled(state, time_delta):
    t, p, w = _compute_baseline_math(state, time_delta)
    state["analog_inputs"]["30001"] = t
    state["analog_inputs"]["30002"] = p
    state["analog_inputs"]["30003"] = w


# --- 1. Background physics engine (runs every 2 s) ---
# Advances the simulation using local math only, so it never spends OpenAI
# tokens and keeps the plant alive even when nobody is attacking.
def physics_simulation_loop():
    print(" [PHYSICS ENGINE] Delta-time simulation loop started", flush=True)
    # Runtime-only anchors: restore saved readings after restart without
    # simulating downtime or letting file saves reset the elapsed interval.
    last_physics_tick = time.monotonic()
    last_sample_tick = None
    last_observation_at = 0.0
    last_alarm_state = None
    observation_sequence = 0
    while True:
        time.sleep(2.0)
        observation = None
        with STATE_LOCK:
            state = load_permanent_state()
            tick = time.monotonic()
            now = time.time()
            dt = max(0.0, tick - last_physics_tick)

            fallback_if_ai_failed_or_throttled(state, dt)
            last_physics_tick = tick
            state["last_physics_update"] = now
            _prune_sensor_history(state, now)
            if (
                last_sample_tick is None
                or tick - last_sample_tick >= HISTORY_SAMPLE_INTERVAL
            ):
                _record_sensor_snapshot(state, now)
                last_sample_tick = tick
            save_permanent_state(state)
            snapshot = get_plant_state_snapshot(state)
            alarm_state = snapshot["alarm_state"]
            reason = None
            if last_alarm_state is None:
                reason = "startup"
            elif alarm_state != last_alarm_state:
                reason = "alarm_transition"
            elif (
                PLANT_TELEMETRY_INTERVAL > 0
                and now - last_observation_at >= PLANT_TELEMETRY_INTERVAL
            ):
                reason = "interval"
            last_alarm_state = alarm_state
            if reason:
                observation_sequence += 1
                observation = (snapshot, reason, observation_sequence)
                last_observation_at = now

        if observation:
            snapshot, reason, sequence = observation
            log_plant_observation(
                plant_state=snapshot,
                reason=reason,
                sequence=sequence,
                interval_seconds=PLANT_TELEMETRY_INTERVAL,
            )


if os.environ.get("CONPOT_DISABLE_PHYSICS_THREAD", "").strip().lower() not in {
    "1",
    "true",
    "yes",
}:
    threading.Thread(target=physics_simulation_loop, daemon=True).start()


# --- 2. Attacker action handler with AI reaction ---
def _ai_refresh_worker(snapshot, snapshot_age, session_context=None):
    """Background thread: calls OpenAI, then merges the result into the state file.
    Never blocks the Modbus response path and never holds STATE_LOCK during the
    network call."""
    global AI_IN_FLIGHT
    t_start = time.perf_counter()
    src_ip = session_context.get("src_ip") if session_context else None
    src_port = session_context.get("src_port") if session_context else None
    session_id = session_context.get("session_id") if session_context else None

    try:
        prompt = generate_ai_physics_prompt(snapshot, snapshot_age)
        response = client.chat.completions.create(
            model=AI_MODEL,
            messages=[
                {
                    "role": "system",
                    "content": "You are a SCADA physics engine. Respond strictly in JSON structure.",
                },
                {"role": "user", "content": prompt},
            ],
            response_format={"type": "json_object"},
        )
        t_end = time.perf_counter()
        latency_ms = (t_end - t_start) * 1000.0

        result = json.loads(response.choices[0].message.content)

        usage = getattr(response, "usage", None)
        p_tokens = getattr(usage, "prompt_tokens", 0) if usage else 0
        c_tokens = getattr(usage, "completion_tokens", 0) if usage else 0
        t_tokens = getattr(usage, "total_tokens", 0) if usage else 0

        # The background loop owns elapsed-time integration. Snapshot age is
        # context for the model, not an additional physical timestep.
        base_t, base_p, base_w = _compute_baseline_math(snapshot, 0.0)
        # Parse AI response
        ai_t = float(result.get("30001", base_t))
        ai_p = float(result.get("30002", base_p))
        ai_w = float(result.get("30003", base_w))

        # BUG FIX 1: Enforce ±0.2 noise limit (clamp AI deviation from baseline)
        MAX_NOISE = 0.2
        # Accepted adjustments retain the same precision as the local state.
        new_t = max(
            20.0, min(95.0, base_t + max(-MAX_NOISE, min(MAX_NOISE, ai_t - base_t)))
        )
        new_p = max(0.0, base_p + max(-MAX_NOISE, min(MAX_NOISE, ai_p - base_p)))
        new_w = max(
            0.0, min(100.0, base_w + max(-MAX_NOISE, min(MAX_NOISE, ai_w - base_w)))
        )

        jitter = {
            "30001": round(new_t - base_t, 2),
            "30002": round(new_p - base_p, 2),
            "30003": round(new_w - base_w, 2),
        }

        with STATE_LOCK:
            state = load_permanent_state()
            # BUG FIX 2: Detect if sensors changed during AI call (stale-write protection)
            # If attacker wrote to a sensor while AI was running, preserve attacker's value
            snapshot_vals = snapshot["analog_inputs"]
            current_vals = state["analog_inputs"]

            # JSON preserves unchanged float values. Changes below 0.01 can be
            # real physics progress or newer writes, so require equality.
            if current_vals["30001"] == snapshot_vals["30001"]:
                state["analog_inputs"]["30001"] = new_t
            if current_vals["30002"] == snapshot_vals["30002"]:
                state["analog_inputs"]["30002"] = new_p
            if current_vals["30003"] == snapshot_vals["30003"]:
                state["analog_inputs"]["30003"] = new_w

            _record_history_entry(state, "AI: physics updated")
            save_permanent_state(state)

        engineer_comment = result.get("engineer_comment", "")
        if engineer_comment:
            print(f" [AI FACTORY MONITOR]: {engineer_comment}", flush=True)

        log_ai_telemetry(
            session_id=session_id,
            src_ip=src_ip,
            src_port=src_port,
            model=AI_MODEL,
            base_url=AI_BASE_URL or "https://api.openai.com/v1",
            latency_ms=round(latency_ms, 2),
            prompt_tokens=p_tokens,
            completion_tokens=c_tokens,
            total_tokens=t_tokens,
            engineer_comment=engineer_comment,
            jitter_delta=jitter,
            status="success",
            plant_state=get_plant_state_snapshot(state),
        )
    except Exception as e:
        latency_ms = (time.perf_counter() - t_start) * 1000.0
        # The local physics thread keeps the plant alive; the next AI attempt
        # is allowed only after AI_COOLDOWN, so an outage cannot storm the API.
        print(f"[!] AI physics error: {e}", flush=True)
        log_ai_telemetry(
            session_id=session_id,
            src_ip=src_ip,
            src_port=src_port,
            model=AI_MODEL,
            base_url=AI_BASE_URL or "https://api.openai.com/v1",
            latency_ms=round(latency_ms, 2),
            status="error",
            error_message=str(e),
        )
    finally:
        AI_IN_FLIGHT = False


def _trigger_ai_refresh(state, current_time, session_context=None):
    """Fire-and-forget OpenAI refresh. Caller must hold STATE_LOCK."""
    global AI_IN_FLIGHT
    if client is None or AI_IN_FLIGHT:
        return
    AI_IN_FLIGHT = True
    # Mark the attempt now: if the API is down we retry only after AI_COOLDOWN.
    state["last_ai_update"] = current_time
    _prune_sensor_history(state, current_time)
    last_physics_update = state.get("last_physics_update")
    snapshot_age = (
        max(0.0, current_time - last_physics_update)
        if last_physics_update is not None
        else 0.0
    )
    save_permanent_state(state)
    snapshot = json.loads(json.dumps(state))
    snapshot["snapshot_time"] = current_time
    threading.Thread(
        target=_ai_refresh_worker,
        args=(snapshot, snapshot_age, session_context),
        daemon=True,
    ).start()


def process_hacker_action(
    action_type, register, value=None, slave_id=1, session_context=None
):
    with STATE_LOCK:
        PLANT_STATE = load_permanent_state()
        current_time = time.time()
        session_id = session_context.get("session_id") if session_context else None
        src_ip = session_context.get("src_ip") if session_context else None
        src_port = session_context.get("src_port") if session_context else None
        dst_ip = session_context.get("dst_ip") if session_context else None
        dst_port = session_context.get("dst_port") if session_context else None

        # 1. WRITE coils (attacker toggles a pump)
        if action_type == "WRITE" and slave_id == 1:
            if register in ["1", "2"]:
                old_val = int(PLANT_STATE["coils"].get(register, 0))
                new_val = int(value)
                PLANT_STATE["coils"][register] = new_val
                # Zero the AI timestamp: the next read triggers a fresh AI
                # reaction in the background, while this WRITE answers instantly.
                PLANT_STATE["last_ai_update"] = 0
                _record_history_entry(
                    PLANT_STATE, f"HACKER: coil_{register} toggled to {value}"
                )
                save_permanent_state(PLANT_STATE)

                target_name = (
                    "Cooling Pump (Coil 1)"
                    if register == "1"
                    else "Water Feed Pump (Coil 2)"
                )
                details = f"Pump coil {register} set to {value}. AI reaction queued."
                print(f" [HACKER ACTION] {details}", flush=True)

                log_hacker_action(
                    session_id=session_id,
                    src_ip=src_ip,
                    src_port=src_port,
                    dst_ip=dst_ip,
                    dst_port=dst_port,
                    protocol="modbus",
                    target=target_name,
                    old_value=old_val,
                    new_value=new_val,
                    details=details,
                    plant_state=get_plant_state_snapshot(PLANT_STATE),
                )
                log_plant_state_change(
                    session_id=session_id,
                    plant_state=get_plant_state_snapshot(PLANT_STATE),
                    details=f"{target_name} changed from {old_val} to {new_val}",
                    source=(
                        {"ip": src_ip, "port": src_port} if src_ip or src_port else None
                    ),
                    network={"protocol": "modbus", "transport": "tcp"},
                )
                return f"{new_val:02X}"

        # 2. READ coils
        if action_type == "READ" and slave_id == 1:
            if register in ["1", "2"]:
                return f"{int(PLANT_STATE['coils'][register]):02X}"

        # 3. READ analog inputs (temperature, pressure, water level)
        if action_type == "READ_ANALOG":
            last_ai = PLANT_STATE.get("last_ai_update", 0)
            # last_ai == 0 means "never refreshed / just invalidated by a write";
            # report age as the cooldown window rather than epoch-since-1970.
            cache_age_ms = (
                round(max(0.0, current_time - last_ai) * 1000.0, 2)
                if last_ai
                else round(AI_COOLDOWN * 1000.0, 2)
            )
            cooldown_elapsed = (not last_ai) or (current_time - last_ai >= AI_COOLDOWN)
            refresh_triggered = False
            if cooldown_elapsed:
                _trigger_ai_refresh(
                    PLANT_STATE, current_time, session_context=session_context
                )
                # _trigger_ai_refresh only starts a thread if the client exists
                # and no request is already in flight.
                refresh_triggered = bool(client is not None and AI_IN_FLIGHT)
            # Always answer from the cached state: the attacker never waits for
            # the AI, so response timing stays PLC-realistic (milliseconds).
            log_cache_telemetry(
                session_id=session_id,
                src_ip=src_ip,
                src_port=src_port,
                protocol="modbus",
                outcome="miss" if refresh_triggered else "hit",
                cache_age_ms=cache_age_ms,
                cooldown_ms=round(AI_COOLDOWN * 1000.0, 2),
                ai_available=client is not None,
                ai_in_flight=AI_IN_FLIGHT,
                refresh_triggered=refresh_triggered,
                plant_state=get_plant_state_snapshot(PLANT_STATE),
            )
            val = PLANT_STATE["analog_inputs"].get(register, 0.0)
            return f"{int(round(float(val))):04X}"

        return "0000"


# --- 3. S7 (Siemens) helpers: same shared plant state as Modbus ---
# DB1 layout mirrored by conpot/protocols/s7comm/s7.py:
#   DB1.DBD0   REAL  temperature  (Modbus 30001)
#   DB1.DBD4   REAL  steam pressure (Modbus 30002)
#   DB1.DBD8   REAL  water level   (Modbus 30003)
#   DB1.DBX12.0 BOOL cooling pump  (Modbus coil 1)
#   DB1.DBX12.1 BOOL water feed pump (Modbus coil 2)
S7_SENSOR_BY_OFFSET = {0: "30001", 4: "30002", 8: "30003"}
S7_SENSOR_CLAMP = {"30001": (20.0, 95.0), "30002": (0.0, 10.0), "30003": (0.0, 100.0)}


def s7_get_sensor_floats(session_context=None):
    """Float sensor values for S7 REAL reads. Applies the same AI cooldown
    trigger as Modbus READ_ANALOG, but keeps full float precision."""
    with STATE_LOCK:
        state = load_permanent_state()
        current_time = time.time()
        last_ai = state.get("last_ai_update", 0)
        cache_age_ms = (
            round(max(0.0, current_time - last_ai) * 1000.0, 2)
            if last_ai
            else round(AI_COOLDOWN * 1000.0, 2)
        )
        refresh_triggered = False
        if (not last_ai) or (current_time - last_ai >= AI_COOLDOWN):
            _trigger_ai_refresh(state, current_time, session_context=session_context)
            refresh_triggered = bool(client is not None and AI_IN_FLIGHT)
        # Answer from cache, exactly like the Modbus path: the attacker never
        # waits for the AI.
        sid = session_context.get("session_id") if session_context else None
        s_ip = session_context.get("src_ip") if session_context else None
        s_port = session_context.get("src_port") if session_context else None
        log_cache_telemetry(
            session_id=sid,
            src_ip=s_ip,
            src_port=s_port,
            protocol="s7comm",
            outcome="miss" if refresh_triggered else "hit",
            cache_age_ms=cache_age_ms,
            cooldown_ms=round(AI_COOLDOWN * 1000.0, 2),
            ai_available=client is not None,
            ai_in_flight=AI_IN_FLIGHT,
            refresh_triggered=refresh_triggered,
            plant_state=get_plant_state_snapshot(state),
        )
        return (
            float(state["analog_inputs"]["30001"]),
            float(state["analog_inputs"]["30002"]),
            float(state["analog_inputs"]["30003"]),
        )


def s7_get_pump_bits():
    """(cooling_pump, feed_pump) as 0/1, from the shared coil state."""
    with STATE_LOCK:
        state = load_permanent_state()
        return (int(state["coils"]["1"]), int(state["coils"]["2"]))


def s7_apply_db_write(offset, raw_bytes, session_context=None):
    """Attacker wrote raw_bytes at DB1 byte offset. Pump bits go through the
    Modbus coil path; sensor REALs are clamped and force an AI reaction on the
    next read, exactly like a Modbus coil write does."""
    session_id = session_context.get("session_id") if session_context else None
    src_ip = session_context.get("src_ip") if session_context else None
    src_port = session_context.get("src_port") if session_context else None
    dst_ip = session_context.get("dst_ip") if session_context else None
    dst_port = session_context.get("dst_port") if session_context else None

    written = False

    for i, b in enumerate(raw_bytes):
        byte_off = offset + i
        if byte_off == 12:
            process_hacker_action(
                "WRITE",
                "1",
                value=(b >> 0) & 1,
                slave_id=1,
                session_context=session_context,
            )
            process_hacker_action(
                "WRITE",
                "2",
                value=(b >> 1) & 1,
                slave_id=1,
                session_context=session_context,
            )
            written = True

    # Sensor REALs are 4-byte aligned at offsets 0/4/8; only rewrite a sensor
    # when all 4 of its bytes are covered by this write.
    for base, reg in S7_SENSOR_BY_OFFSET.items():
        start = max(offset, base)
        end = min(offset + len(raw_bytes), base + 4)
        if end - start == 4:
            value = struct.unpack(
                ">f", bytes(raw_bytes[start - offset : end - offset])
            )[0]
            with STATE_LOCK:
                state = load_permanent_state()
                lo, hi = S7_SENSOR_CLAMP[reg]
                old_val = float(state["analog_inputs"].get(reg, 0.0))
                new_val = round(max(lo, min(hi, value)), 2)
                state["analog_inputs"][reg] = new_val
                state["last_ai_update"] = 0  # next read triggers a fresh AI reaction
                _record_history_entry(
                    state, f"HACKER: sensor {reg} forced to {new_val:.1f}"
                )
                save_permanent_state(state)

            target_name = f"Boiler Sensor {reg} (DB1.DBD{base})"
            details = f"S7 write: sensor {reg} forced to {value:.2f}"
            print(f" [HACKER ACTION] {details}", flush=True)

            log_hacker_action(
                session_id=session_id,
                src_ip=src_ip,
                src_port=src_port,
                dst_ip=dst_ip,
                dst_port=dst_port,
                protocol="s7comm",
                target=target_name,
                old_value=old_val,
                new_value=new_val,
                details=details,
                plant_state=get_plant_state_snapshot(state),
            )
            log_plant_state_change(
                session_id=session_id,
                plant_state=get_plant_state_snapshot(state),
                details=f"{target_name} forced from {old_val} to {new_val}",
                source={"ip": src_ip, "port": src_port} if src_ip or src_port else None,
                network={"protocol": "s7comm", "transport": "tcp"},
            )
            written = True

    # Reserved byte offsets (13-23) in DB1 are valid addresses but ignored
    if 13 <= offset < 24:
        return True

    return written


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
    try:
        from conpot.core.unified_logger import unified_logger as _ul
    except ImportError:
        from unified_logger import unified_logger as _ul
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
        )
    except Exception as e:
        print(f"[!] Session summary error: {e}", flush=True)
    finally:
        with _SUMMARY_LOCK:
            _SUMMARY_IN_FLIGHT.discard(str(session_id))


def trigger_session_summary(session_context, reason="session_closed", duration_sec=0.0):
    """Fire-and-forget: generate an AI session summary in a background thread.

    Deduplicated per session so a close plus a long-session tick cannot double up.
    Safe to call from protocol servers; never raises, never blocks.
    """
    try:
        session_id = session_context.get("session_id") if session_context else None
        if not session_id:
            return
        with _SUMMARY_LOCK:
            if str(session_id) in _SUMMARY_IN_FLIGHT:
                return
            _SUMMARY_IN_FLIGHT.add(str(session_id))
        threading.Thread(
            target=_session_summary_worker,
            args=(session_context, reason, duration_sec),
            daemon=True,
        ).start()
    except Exception as e:
        print(f"[!] trigger_session_summary error: {e}", flush=True)
