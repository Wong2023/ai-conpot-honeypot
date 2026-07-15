import os
import json
import time
import httpx
from openai import OpenAI

OPENAI_API_KEY = os.environ.get("OPENAI_API_KEY", "")
client = None
if OPENAI_API_KEY and not OPENAI_API_KEY.startswith("ТВОЙ"):
    try:
        client = OpenAI(api_key=OPENAI_API_KEY, http_client=httpx.Client(trust_env=False))
    except Exception as e:
        print(f"[!] OpenAI Init Error: {e}", flush=True)

STATE_FILE = "/data/factory_state.json"

DEFAULT_STATE = {
    "holding_registers": {"40001": 0},
    "analog_inputs": {"30001": 24.5},
    "coils": {"1": 0},
    "last_update": time.time()
}

def load_permanent_state():
    if os.path.exists(STATE_FILE):
        try:
            with open(STATE_FILE, "r") as f: return json.load(f)
        except Exception: pass
    return json.loads(json.dumps(DEFAULT_STATE))

def save_permanent_state(state):
    try:
        with open(STATE_FILE, "w") as f: json.dump(state, f, indent=2)
    except Exception: pass

def generate_ai_physics_prompt(current_temp, pump_status, time_delta):
    return f"""
    You are the brain of an industrial SCADA/PLC system. Your task is to add realistic thermodynamic fluctuations (noise, inertia) to the calculated temperature of a boiler.
    
    BASE PHYSICS REPORT:
    - Current Temperature: {current_temp} °C
    - Cooling Pump Status: {pump_status} (1 = ON, 0 = OFF)
    - Seconds passed since last measurement: {time_delta:.2f} seconds
    
    RULES FOR REALISM:
    1. If pump is 0 (OFF), system heats up. Calculate a realistic temperature increase (approx +0.1°C per second).
    2. If pump is 1 (ON), system cools down (approx -0.05°C per second).
    3. CRITICAL: Add a small random thermodynamic fluctuation (-0.3°C to +0.4°C) to simulate real sensor noise so the numbers look alive, not like a fixed script.
    4. Keep within bounds: min 20.0°C, max 95.0°C.
    
    OUTPUT FORMAT:
    Return strictly a JSON object with two keys:
    "calculated_temp": (float, e.g. 26.3)
    "engineer_comment": (brief text in Russian explaining the physical status of the boiler, e.g., "Наблюдается избыточное тепловыделение из-за простоя контура охлаждения.")
    """

def process_hacker_action(action_type, register, value=None):
    PLANT_STATE = load_permanent_state()
    current_time = time.time()
    
    last_update = PLANT_STATE.get("last_update", current_time)
    time_delta = current_time - last_update
    if time_delta < 0: time_delta = 0

    current_temp = float(PLANT_STATE["analog_inputs"]["30001"])
    pump_status = int(PLANT_STATE["coils"]["1"])

    # Если ИИ подключен и идет чтение температуры — отдаем расчеты ИИ!
    if action_type == "READ" and register == "30001" and client is not None:
        try:
            prompt = generate_ai_physics_prompt(current_temp, pump_status, time_delta)
            response = client.chat.completions.create(
                model="gpt-4o-mini",
                messages=[
                    {"role": "system", "content": "You are a SCADA system physics engine. Respond strictly in JSON."},
                    {"role": "user", "content": prompt}
                ],
                response_format={"type": "json_object"}
            )
            
            result = json.loads(response.choices[0].message.content)
            new_temp = float(result["calculated_temp"])
            comment = result.get("engineer_comment", "")
            
            # ВЫВОДИМ В ТЕРМИНАЛ КОНТЕЙНЕРА КОММЕНТАРИЙ ИИ
            print(f"\n[AI ENGINEER LOG]: {comment} (Calculated Temp: {new_temp} °C)\n", flush=True)
            
            # Сохраняем стейт в новом формате без старых вложенных циклов
            PLANT_STATE["analog_inputs"]["30001"] = round(new_temp, 1)
            PLANT_STATE["last_update"] = current_time
            save_permanent_state(PLANT_STATE)
            
            return f"{int(round(new_temp)):04X}"
            
        except Exception as e:
            print(f"[!] AI processing error, using fallback math: {e}", flush=True)

    # --- ЛОКАЛЬНЫЙ БЭКАП НА PYTHON (Если OpenAI недоступен или выдал ошибку) ---
    if action_type == "READ" and register == "30001":
        if pump_status == 1:
            new_temp = max(20.0, current_temp - (time_delta * 0.05))
        else:
            new_temp = min(95.0, current_temp + (time_delta * 0.1))
        PLANT_STATE["analog_inputs"]["30001"] = round(new_temp, 1)
        PLANT_STATE["last_update"] = current_time
        save_permanent_state(PLANT_STATE)
        return f"{int(round(new_temp)):04X}"

    elif action_type == "WRITE" and register == "1":
        PLANT_STATE["coils"]["1"] = int(value)
        PLANT_STATE["last_update"] = current_time
        save_permanent_state(PLANT_STATE)
        return f"{int(value):02X}"

    elif action_type == "READ" and register == "1":
        return f"{pump_status:02X}"

    return "00"