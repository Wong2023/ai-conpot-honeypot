import json
import os
import struct
import threading
import time

import httpx
from openai import OpenAI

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
AI_COOLDOWN = 15.0  # Seconds between OpenAI calls; reads in between are served from cache
STATE_LOCK = threading.Lock()
AI_IN_FLIGHT = False  # True while a background OpenAI request is running

DEFAULT_STATE = {
    "holding_registers": {"40001": 0},
    "analog_inputs": {
        "30001": 24.5,
        "30002": 1.0,
        "30003": 75.0
    },
    "coils": {
        "1": 0,
        "2": 0
    },
    "last_update": time.time(),
    "last_ai_update": 0
}

def load_permanent_state():
    if os.path.exists(STATE_FILE):
        try:
            with open(STATE_FILE, "r") as f:
                return json.load(f)
        except Exception:
            pass
    return json.loads(json.dumps(DEFAULT_STATE))

def save_permanent_state(state):
    state["last_update"] = time.time()
    try:
        os.makedirs(os.path.dirname(STATE_FILE), exist_ok=True)
        with open(STATE_FILE, "w") as f:
            json.dump(state, f, indent=2)
    except Exception:
        pass

def generate_ai_physics_prompt(state, time_delta):
    return f"""
    You are the thermodynamic simulation engine of a critical industrial boiler system supervising 4 Modbus slaves.
    Calculate the new realistic physical states of the system based on the elapsed time.

    CURRENT STATES:
    - Temperature (Slave 2, AI 30001): {state["analog_inputs"]["30001"]} degC
    - Steam Pressure (Slave 3, AI 30002): {state["analog_inputs"]["30002"]} bar
    - Water Level (Slave 4, AI 30003): {state["analog_inputs"]["30003"]} %
    - Cooling Pump (Slave 1, Coil 1): {state["coils"]["1"]} (1=ON, 0=OFF)
    - Water Feed Pump (Slave 4, Coil 2): {state["coils"]["2"]} (1=ON, 0=OFF)
    - Time Passed: {time_delta:.2f} seconds

    PHYSICAL LAWS TO APPLY:
    1. Temperature: If Cooling Pump is 0, heats up (+0.1 degC/sec) under load towards 95.0 degC. If ON, cools down (-0.08 degC/sec) towards 25.0 degC.
    2. Steam Pressure: Directly depends on Temperature. Formula: P = Temp * 0.04. Must change proportionally to current temp.
    3. Water Level: If Temp > 60 degC, water evaporates (-0.01%/sec). If Water Feed Pump is 1, level increases (+0.15%/sec). Bounds: 0.0% to 100.0%.
    4. Realism: Add subtle random noise to all three values (-0.2 to +0.2) to simulate real hardware jitter.

    OUTPUT FORMAT:
    Return strictly a JSON object with these exact keys:
    {{
        "30001": (float, new temperature),
        "30002": (float, new pressure),
        "30003": (float, new water level),
        "engineer_comment": (brief text in English explaining the current industrial status)
    }}
    """

def fallback_if_ai_failed_or_throttled(state, time_delta):
    t = float(state["analog_inputs"]["30001"])
    p_pump = int(state["coils"]["1"])
    w_pump = int(state["coils"]["2"])
    w_level = float(state["analog_inputs"]["30003"])

    if p_pump == 1:
        t = max(25.0, t - (time_delta * 0.08))
    else:
        t = min(95.0, t + (time_delta * 0.1))

    p = t * 0.04
    if t > 60.0:
        w_level -= (time_delta * 0.01)
    if w_pump == 1:
        w_level += (time_delta * 0.15)

    state["analog_inputs"]["30001"] = round(t, 1)
    state["analog_inputs"]["30002"] = round(max(0.0, p), 2)
    state["analog_inputs"]["30003"] = round(max(0.0, min(100.0, w_level)), 1)


# --- 1. Background physics engine (runs every 2 s) ---
# Advances the simulation using local math only, so it never spends OpenAI
# tokens and keeps the plant alive even when nobody is attacking.
def physics_simulation_loop():
    print(" [PHYSICS ENGINE] Delta-time simulation loop started", flush=True)
    while True:
        time.sleep(2.0)
        with STATE_LOCK:
            state = load_permanent_state()
            now = time.time()
            last_update = state.get("last_update", now)

            dt = now - last_update
            if dt <= 0:
                dt = 2.0

            fallback_if_ai_failed_or_throttled(state, dt)
            save_permanent_state(state)

threading.Thread(target=physics_simulation_loop, daemon=True).start()


# --- 2. Attacker action handler with AI reaction ---
def _ai_refresh_worker(snapshot, time_delta):
    """Background thread: calls OpenAI, then merges the result into the state file.
    Never blocks the Modbus response path and never holds STATE_LOCK during the
    network call."""
    global AI_IN_FLIGHT
    try:
        prompt = generate_ai_physics_prompt(snapshot, time_delta)
        response = client.chat.completions.create(
            model=AI_MODEL,
            messages=[
                {"role": "system", "content": "You are a SCADA physics engine. Respond strictly in JSON structure."},
                {"role": "user", "content": prompt}
            ],
            response_format={"type": "json_object"}
        )
        result = json.loads(response.choices[0].message.content)

        with STATE_LOCK:
            state = load_permanent_state()
            state["analog_inputs"]["30001"] = round(max(20.0, min(95.0, float(result["30001"]))), 1)
            state["analog_inputs"]["30002"] = round(max(0.0, float(result["30002"])), 2)
            state["analog_inputs"]["30003"] = round(max(0.0, min(100.0, float(result["30003"]))), 1)
            save_permanent_state(state)

        if "engineer_comment" in result:
            print(f"\n[AI FACTORY MONITOR]: {result['engineer_comment']}\n", flush=True)
    except Exception as e:
        # The local physics thread keeps the plant alive; the next AI attempt
        # is allowed only after AI_COOLDOWN, so an outage cannot storm the API.
        print(f"[!] AI physics error: {e}", flush=True)
    finally:
        AI_IN_FLIGHT = False


def _trigger_ai_refresh(state, current_time):
    """Fire-and-forget OpenAI refresh. Caller must hold STATE_LOCK."""
    global AI_IN_FLIGHT
    if client is None or AI_IN_FLIGHT:
        return
    AI_IN_FLIGHT = True
    # Mark the attempt now: if the API is down we retry only after AI_COOLDOWN.
    state["last_ai_update"] = current_time
    save_permanent_state(state)
    snapshot = json.loads(json.dumps(state))
    time_delta = max(0.0, current_time - state.get("last_update", current_time))
    threading.Thread(target=_ai_refresh_worker, args=(snapshot, time_delta), daemon=True).start()


def process_hacker_action(action_type, register, value=None, slave_id=1):
    with STATE_LOCK:
        PLANT_STATE = load_permanent_state()
        current_time = time.time()

        # 1. WRITE coils (attacker toggles a pump)
        if action_type == "WRITE" and slave_id == 1:
            if register in ["1", "2"]:
                PLANT_STATE["coils"][register] = int(value)
                # Zero the AI timestamp: the next read triggers a fresh AI
                # reaction in the background, while this WRITE answers instantly.
                PLANT_STATE["last_ai_update"] = 0
                save_permanent_state(PLANT_STATE)
                print(f" [HACKER ACTION] Pump coil {register} set to {value}. AI reaction queued.", flush=True)
                return f"{int(value):02X}"

        # 2. READ coils
        if action_type == "READ" and slave_id == 1:
            if register in ["1", "2"]:
                return f"{int(PLANT_STATE['coils'][register]):02X}"

        # 3. READ analog inputs (temperature, pressure, water level)
        if action_type == "READ_ANALOG":
            last_ai = PLANT_STATE.get("last_ai_update", 0)
            if current_time - last_ai >= AI_COOLDOWN:
                _trigger_ai_refresh(PLANT_STATE, current_time)
            # Always answer from the cached state: the attacker never waits for
            # the AI, so response timing stays PLC-realistic (milliseconds).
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


def s7_get_sensor_floats():
    """Float sensor values for S7 REAL reads. Applies the same AI cooldown
    trigger as Modbus READ_ANALOG, but keeps full float precision."""
    with STATE_LOCK:
        state = load_permanent_state()
        current_time = time.time()
        if current_time - state.get("last_ai_update", 0) >= AI_COOLDOWN:
            _trigger_ai_refresh(state, current_time)
        # Answer from cache, exactly like the Modbus path: the attacker never
        # waits for the AI.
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


def s7_apply_db_write(offset, raw_bytes):
    """Attacker wrote raw_bytes at DB1 byte offset. Pump bits go through the
    Modbus coil path; sensor REALs are clamped and force an AI reaction on the
    next read, exactly like a Modbus coil write does."""
    for i, b in enumerate(raw_bytes):
        byte_off = offset + i
        if byte_off == 12:
            process_hacker_action("WRITE", "1", value=(b >> 0) & 1, slave_id=1)
            process_hacker_action("WRITE", "2", value=(b >> 1) & 1, slave_id=1)
    # Sensor REALs are 4-byte aligned at offsets 0/4/8; only rewrite a sensor
    # when all 4 of its bytes are covered by this write.
    for base, reg in S7_SENSOR_BY_OFFSET.items():
        start = max(offset, base)
        end = min(offset + len(raw_bytes), base + 4)
        if end - start == 4:
            value = struct.unpack(">f", bytes(raw_bytes[start - offset:end - offset]))[0]
            with STATE_LOCK:
                state = load_permanent_state()
                lo, hi = S7_SENSOR_CLAMP[reg]
                state["analog_inputs"][reg] = round(max(lo, min(hi, value)), 2)
                state["last_ai_update"] = 0  # next read triggers a fresh AI reaction
                save_permanent_state(state)
            print(f" [HACKER ACTION] S7 write: sensor {reg} forced to {value:.2f}", flush=True)
