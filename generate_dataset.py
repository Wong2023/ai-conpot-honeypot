"""
Dataset Generator for fine-tuning LLMs (Llama-3.2, etc.) with Unsloth on Google Colab.
Target task: SCADA ICS Boiler Simulation & Security Telemetry for ai-conpot-honeypot.
Output: Exactly 1000 samples with perfect 25% / 25% / 20% / 15% / 15% distribution.
"""

import json
import random
import os

SYSTEM_PROMPT = (
    "You are the thermodynamic simulation engine and SCADA security telemetry generator "
    "for an industrial boiler honeypot (Modbus TCP / Siemens S7). "
    "Output strictly JSON with keys: 30001, 30002, 30003, engineer_comment."
)

LLAMA3_TEMPLATE = """<|begin_of_text|><|start_header_id|>system<|end_header_id|>

{system}<|eot_id|><|start_header_id|>user<|end_header_id|>

{user}<|eot_id|><|start_header_id|>assistant<|end_header_id|>

{plc_answer}<|eot_id|>"""


def clamp(val, min_val, max_val):
    return max(min_val, min(max_val, val))


def compute_step(t, p, w, coil1, coil2, dt, jitter=True):
    # Base physics from ai_honeypot.py
    if coil1 == 1:
        new_t = max(20.0, t - (dt * 0.08))
    else:
        new_t = min(95.0, t + (dt * 0.10))

    new_p = new_t * 0.04

    new_w = w
    if new_t > 60.0:
        new_w -= dt * 0.01
    if coil2 == 1:
        new_w += dt * 0.15
    new_w = clamp(new_w, 0.0, 100.0)

    # Jitter simulation
    if jitter:
        j_t = random.uniform(-0.15, 0.15)
        j_p = random.uniform(-0.02, 0.02)
        j_w = random.uniform(-0.15, 0.15)
        new_t = clamp(new_t + j_t, 20.0, 95.0)
        new_p = max(0.0, new_p + j_p)
        new_w = clamp(new_w + j_w, 0.0, 100.0)

    return round(new_t, 1), round(new_p, 2), round(new_w, 1)


def format_history(snapshots):
    lines = ["RECENT HISTORY (last 60-90 seconds):"]
    base_time = snapshots[0]["time"]
    for s in snapshots:
        elapsed = int(s["time"] - base_time)
        c_str = "ON" if s["cooling"] else "OFF"
        f_str = "ON" if s["feed"] else "OFF"
        ev = f" [{s['event']}]" if s.get("event") else ""
        lines.append(
            f"  +{elapsed:02d}s: temp={s['temp']:.1f}°C pressure={s['pressure']:.2f}bar "
            f"water={s['water']:.1f}% cooling={c_str} feed={f_str}{ev}"
        )
    return "\n".join(lines)


def make_sample(
    history, curr_t, curr_p, curr_w, c1, c2, dt, next_t, next_p, next_w, comment
):
    hist_text = format_history(history) if history else "RECENT HISTORY: None"
    user_content = f"""{hist_text}

CURRENT STATES:
- Temperature (30001): {curr_t:.1f} degC
- Steam Pressure (30002): {curr_p:.2f} bar
- Water Level (30003): {curr_w:.1f} %
- Cooling Pump (Coil 1): {c1} ({'ON' if c1 else 'OFF'})
- Water Feed Pump (Coil 2): {c2} ({'ON' if c2 else 'OFF'})
- Time Passed: {dt:.2f} seconds"""

    assistant_content = json.dumps(
        {
            "30001": next_t,
            "30002": next_p,
            "30003": next_w,
            "engineer_comment": comment,
        },
        ensure_ascii=False,
    )

    text = LLAMA3_TEMPLATE.format(
        system=SYSTEM_PROMPT, user=user_content, plc_answer=assistant_content
    )
    return {"text": text}


def generate_dataset():
    samples = []
    random.seed(42)

    # =========================================================================
    # 1. НОРМАЛЬНАЯ РАБОТА И РАЗВЕДКА: 250 примеров (25.0%)
    # =========================================================================
    steady_comments = [
        "Normal operations: closed-loop cooling active, boiler parameters nominal.",
        "System operating within normal parameters; automated feedwater replenishment active.",
        "Steady state observed. Thermal dissipation and water levels are well balanced.",
        "Normal baseline cycle: temperature regulated near target, no unexpected drift.",
        "Process values stable: cooling and feed pumps operating within scheduled duty cycle.",
        "Nominal SCADA process: equilibrium maintained between boiler heating load and active cooling.",
        "Routine monitoring: pressure tracks temperature proportionally, zero alarm flags.",
        "Plant telemetry healthy: normal sensor jitter with stable thermodynamic response.",
        "Thermal equilibrium maintained. Heat generation matches active dissipation rate.",
        "Continuous operations verified: core process values inside optimal tolerance band.",
        "Closed-loop control loop responding nominally with steady pressure regulation.",
        "Nominal plant state: all analog input channels tracking expected physical curves.",
    ]
    recon_comments = [
        "Reconnaissance detected: Repeated Modbus analog input polling (FC4) with static actuator configuration.",
        "Reconnaissance activity: Periodic sensor reads without actuation. Process remains in baseline idle.",
        "Telemetry query: Attacker querying boiler registers 30001-30003; system status steady.",
        "Passive scanning detected: Modbus client conducting repetitive status inquiry.",
        "Network discovery probe: Sequential register enumeration without control parameter disruption.",
        "Adversary mapping: Client interrogating telemetry registers, no actuator interference recorded.",
    ]
    # 175 штатных циклов
    for _ in range(175):
        t = round(random.uniform(24.0, 49.0), 1)
        p = round(t * 0.04 + random.uniform(-0.02, 0.02), 2)
        w = round(random.uniform(58.0, 86.0), 1)
        c1, c2 = 1, 1
        dt = round(random.uniform(14.2, 16.8), 2)
        next_t, next_p, next_w = compute_step(t, p, w, c1, c2, dt)
        hist = [
            {
                "time": 0,
                "temp": round(t + random.uniform(0.5, 1.2), 1),
                "pressure": round((t + 0.8) * 0.04, 2),
                "water": round(w - 1.2, 1),
                "cooling": 1,
                "feed": 1,
                "event": None,
            },
            {
                "time": 15,
                "temp": t,
                "pressure": p,
                "water": w,
                "cooling": 1,
                "feed": 1,
                "event": None,
            },
        ]
        samples.append(
            make_sample(
                hist,
                t,
                p,
                w,
                c1,
                c2,
                dt,
                next_t,
                next_p,
                next_w,
                random.choice(steady_comments),
            )
        )

    # 75 запросов пассивной разведки/сканирования
    for _ in range(75):
        t = round(random.uniform(27.0, 44.0), 1)
        p = round(t * 0.04 + random.uniform(-0.01, 0.01), 2)
        w = round(random.uniform(62.0, 82.0), 1)
        c1, c2 = 1, 1
        dt = round(random.uniform(14.6, 15.6), 2)
        next_t, next_p, next_w = compute_step(t, p, w, c1, c2, dt)
        hist = [
            {
                "time": 0,
                "temp": round(t + 0.3, 1),
                "pressure": p,
                "water": w,
                "cooling": 1,
                "feed": 1,
                "event": None,
            },
            {
                "time": 15,
                "temp": t,
                "pressure": p,
                "water": w,
                "cooling": 1,
                "feed": 1,
                "event": None,
            },
        ]
        samples.append(
            make_sample(
                hist,
                t,
                p,
                w,
                c1,
                c2,
                dt,
                next_t,
                next_p,
                next_w,
                random.choice(recon_comments),
            )
        )

    # =========================================================================
    # 2. САБОТАЖ ОХЛАЖДЕНИЯ (Coil 1 = 0): 250 примеров (25.0%)
    # =========================================================================
    thermal_comments_early = [
        "WARNING: Cooling pump disabled via Coil 1 override. Core temperature rising at ~0.1°C/sec.",
        "Suspicious control command: Cooling pump halted. Thermal load increasing without dissipation.",
        "Adversary activity detected: Coil 1 forced OFF. Boiler temperature entering unmonitored climb.",
        "Process alert: Loss of active cooling. System heating under operational load, pressure tracking upward.",
        "Thermal excursion initiated: Coil 1 tripped OFF while boiler continues heat production.",
        "Safety alert: Forced cooling deactivated. Temperature gradient shifting positive.",
    ]
    thermal_comments_mid = [
        "Thermal trend warning: Boiler temperature elevated above 65°C. Evaporation accelerating.",
        "Elevated temperature warning: Thermal inertia carrying core past 70°C. Coil 1 remains disabled.",
        "Sustained heating condition: Unmitigated temperature climb threatening steam seal limits.",
        "High thermal load: Temperature approaching secondary safety limits under sustained pump suppression.",
    ]
    thermal_comments_critical = [
        "CRITICAL ALARM: High boiler temperature threshold exceeded (>85°C). Immediate pressure hazard.",
        "EMERGENCY: Boiler overheating near max threshold (95°C). Unchecked heating indicates malicious sabotage.",
        "HIGH STEAM PRESSURE ALARM: Steam pressure exceeds 3.5 bar. Safety relief margin narrowing rapidly.",
        "CRITICAL: Thermal runaway condition in progress. Sustained Coil 1 suppression points to targeted disruption.",
        "CATASTROPHIC RISK: Boiler temperature clamped at critical envelope limit. Immediate cooling intervention required.",
    ]
    for _ in range(250):
        c1 = 0
        c2 = random.choice([0, 1])
        dt = round(random.uniform(13.8, 17.2), 2)
        stage = random.choice(["early", "mid", "critical"])
        if stage == "early":
            t = round(random.uniform(38.0, 58.0), 1)
            comment = random.choice(thermal_comments_early)
        elif stage == "mid":
            t = round(random.uniform(59.0, 81.0), 1)
            comment = random.choice(thermal_comments_mid)
        else:
            t = round(random.uniform(84.0, 94.5), 1)
            comment = random.choice(thermal_comments_critical)

        p = round(t * 0.04 + random.uniform(-0.02, 0.02), 2)
        w = round(random.uniform(25.0, 75.0), 1)
        next_t, next_p, next_w = compute_step(t, p, w, c1, c2, dt)
        hist = [
            {
                "time": 0,
                "temp": round(t - random.uniform(1.0, 1.8), 1),
                "pressure": round((t - 1.5) * 0.04, 2),
                "water": round(w + 1.0, 1),
                "cooling": 1,
                "feed": c2,
                "event": None,
            },
            {
                "time": 10,
                "temp": t,
                "pressure": p,
                "water": w,
                "cooling": 0,
                "feed": c2,
                "event": "HACKER: coil_1 toggled to 0",
            },
        ]
        samples.append(
            make_sample(hist, t, p, w, c1, c2, dt, next_t, next_p, next_w, comment)
        )

    # =========================================================================
    # 3. ОСУШЕНИЕ КОТЛА (Coil 2 = 0): 200 примеров (20.0%)
    # =========================================================================
    water_starve_comments = [
        "WARNING: Water feed pump (Coil 2) disabled while boiler operates above evaporation threshold.",
        "Water depletion trend: Steam production consuming reservoir without active replenishment.",
        "LOW WATER LEVEL ALARM: Water level critically low (<15%). Risk of heating element exposure and burnout.",
        "CRITICAL HAZARD: Approaching zero water inventory. Dry-fire state will cause catastrophic boiler rupture.",
        "Sabotage detected: Feed pump suppressed under elevated temperature. Plant reservoir draining.",
        "Reservoir starvation: Evaporation rate exceeds zero replenishment due to Coil 2 forced disablement.",
        "EMERGENCY DRY-RUN: Water inventory severely depleted. Heating tube thermal fracture imminent.",
    ]
    for _ in range(200):
        t = round(random.uniform(62.0, 93.0), 1)
        p = round(t * 0.04 + random.uniform(-0.02, 0.02), 2)
        w = round(random.uniform(3.0, 38.0), 1)
        c1 = random.choice([0, 1])
        c2 = 0
        dt = round(random.uniform(14.0, 16.8), 2)
        next_t, next_p, next_w = compute_step(t, p, w, c1, c2, dt)
        hist = [
            {
                "time": 0,
                "temp": round(t - 0.5, 1),
                "pressure": p,
                "water": round(w + random.uniform(1.2, 2.2), 1),
                "cooling": c1,
                "feed": 1,
                "event": None,
            },
            {
                "time": 12,
                "temp": t,
                "pressure": p,
                "water": w,
                "cooling": c1,
                "feed": 0,
                "event": "HACKER: coil_2 toggled to 0",
            },
        ]
        samples.append(
            make_sample(
                hist,
                t,
                p,
                w,
                c1,
                c2,
                dt,
                next_t,
                next_p,
                next_w,
                random.choice(water_starve_comments),
            )
        )

    # =========================================================================
    # 4. СПУФИНГ ДАТЧИКОВ ЧЕРЕЗ S7COMM: 150 примеров (15.0%)
    # =========================================================================
    s7_spoof_comments = [
        "ANOMALY: Direct sensor overwrite detected via S7comm DB1.DBD0. Physics engine re-synchronizing thermal trend.",
        "SECURITY INCIDENT: S7comm memory injection forced sensor 30001 to abnormal value. Process model recalculating.",
        "Sensor falsification attempt: S7 write bypassed PLC control logic. Steam pressure re-aligning with physical state.",
        "Integrity failure: Injected DB1 sensor values deviate from baseline thermodynamics. Physics model dampening anomaly.",
        "S7comm attack signature: Unauthorized write to process image. Physical simulation counteracting artificial reading.",
        "Process image manipulation: Sensor 30001 arbitrarily modified via industrial protocol injection.",
        "Falsified telemetry detected: DB1.DBD0 altered independently of thermodynamic plant state.",
    ]
    for _ in range(150):
        forced_val = round(random.choice([20.0, 22.5, 75.0, 82.0, 88.5, 92.0, 94.5]), 1)
        curr_t = forced_val
        curr_p = round(random.uniform(1.1, 3.6), 2)
        curr_w = round(random.uniform(35.0, 78.0), 1)
        c1, c2 = 1, 1
        dt = round(random.uniform(13.8, 16.2), 2)
        next_t, next_p, next_w = compute_step(curr_t, curr_p, curr_w, c1, c2, dt)
        hist = [
            {
                "time": 0,
                "temp": 36.5,
                "pressure": 1.46,
                "water": 70.0,
                "cooling": 1,
                "feed": 1,
                "event": None,
            },
            {
                "time": 5,
                "temp": curr_t,
                "pressure": curr_p,
                "water": curr_w,
                "cooling": 1,
                "feed": 1,
                "event": f"HACKER: sensor 30001 forced to {curr_t:.1f}",
            },
        ]
        samples.append(
            make_sample(
                hist,
                curr_t,
                curr_p,
                curr_w,
                c1,
                c2,
                dt,
                next_t,
                next_p,
                next_w,
                random.choice(s7_spoof_comments),
            )
        )

    # =========================================================================
    # 5. ВОССТАНОВЛЕНИЕ ПРОЦЕССА (RECOVERY): 150 примеров (15.0%)
    # =========================================================================
    recovery_comments = [
        "Recovery sequence initiated: Cooling pump re-engaged, temperature decreasing towards nominal 25°C.",
        "Restoration in progress: Water feed pump active, reservoir replenishing while thermal load subsides.",
        "Mitigation effective: Operator control restored. Core temperature dropping at ~0.08°C/sec.",
        "Cooling restored after thermal excursion: Steam pressure dropping safely away from alarm threshold.",
        "System stabilization: Actuators returned to safe state; temperature and pressure returning to baseline envelope.",
        "Corrective action verified: Thermal dissipation restored, parameters trending towards safe baseline.",
        "Incident de-escalation: Feedwater and cooling actuators re-synchronized with normal process requirements.",
    ]
    for _ in range(150):
        t = round(random.uniform(52.0, 89.0), 1)
        p = round(t * 0.04 + random.uniform(-0.02, 0.02), 2)
        w = round(random.uniform(22.0, 62.0), 1)
        c1, c2 = 1, 1
        dt = round(random.uniform(14.2, 16.8), 2)
        next_t, next_p, next_w = compute_step(t, p, w, c1, c2, dt)
        hist = [
            {
                "time": 0,
                "temp": round(t + 1.2, 1),
                "pressure": round((t + 1.2) * 0.04, 2),
                "water": w,
                "cooling": 0,
                "feed": 0,
                "event": None,
            },
            {
                "time": 10,
                "temp": t,
                "pressure": p,
                "water": w,
                "cooling": 1,
                "feed": 1,
                "event": "HACKER: coil_1 toggled to 1",
            },
        ]
        samples.append(
            make_sample(
                hist,
                t,
                p,
                w,
                c1,
                c2,
                dt,
                next_t,
                next_p,
                next_w,
                random.choice(recovery_comments),
            )
        )

    random.shuffle(samples)
    return samples


if __name__ == "__main__":
    dataset = generate_dataset()
    for fname in ["my_honeypot_dataset.jsonl", "train_dataset.jsonl"]:
        output_path = os.path.join(os.path.dirname(__file__), fname)
        with open(output_path, "w", encoding="utf-8") as f:
            for item in dataset:
                f.write(json.dumps(item, ensure_ascii=False) + "\n")
        print(f"Successfully generated {len(dataset)} samples to {output_path}")
