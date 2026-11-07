"""Bounded source-data screening; no model fitting or inference."""
from pathlib import Path
import gzip
import hashlib
import io
import json
import zipfile

import numpy as np
import pandas as pd

ROOT = Path(__file__).parent


def summary(a, names, controls, dt=None, time_col=None):
    a = np.asarray(a, dtype=float)
    result = {"rows": len(a), "columns": names, "nonfinite": int((~np.isfinite(a)).sum()), "sample_seconds_from_description": dt}
    result["ranges"] = {n: [float(np.nanmin(a[:, i])), float(np.nanmax(a[:, i]))] for i, n in enumerate(names)}
    if time_col is not None:
        t = a[:, time_col]
        differences = np.diff(t)
        result["time"] = {"first": float(t[0]), "last": float(t[-1]), "median_step_raw_units": float(np.median(differences)), "nonpositive_steps": int((differences <= 0).sum()), "max_step_raw_units": float(differences.max())}
    u = a[:, controls]
    if u.ndim == 1:
        u = u[:, None]
    change = np.diff(u, axis=0) != 0
    result["controls"] = {}
    for j, col in enumerate(controls):
        ix = np.r_[0, np.where(change[:, j])[0] + 1, len(a)]
        dwell = np.diff(ix)
        result["controls"][names[col]] = {"unique_values": len(np.unique(u[:, j])), "exact_changes": int(change[:, j].sum()), "up": int((np.diff(u[:, j]) > 0).sum()), "down": int((np.diff(u[:, j]) < 0).sum()), "median_dwell_samples": float(np.median(dwell)), "maximum_dwell_samples": int(dwell.max()), "isolated_transition_samples": int((change[:, j] & (change.sum(axis=1) == 1)).sum())}
    joint = np.r_[0, np.where(change.any(axis=1))[0] + 1, len(a)]
    result["joint_maximum_dwell_samples"] = int(np.diff(joint).max())
    result["joint_control_unique_combinations"] = len(np.unique(u, axis=0))
    return result


out = {"scope": "Source schema/range/cadence/control variation only; no model, no causal validation, no trainability claim."}
specs = {
    "steamgen": (["time_s", "fuel", "air", "level_reference_inches", "load_disturbance", "drum_pressure_PSI", "excess_oxygen_pct", "drum_level", "steam_flow_kg_s"], [1, 2, 3, 4], 3, 0),
    "cstr": (["time_min", "coolant_flow_l_min", "concentration_mol_l", "temperature_K"], [1], 6, 0),
    "exchanger": (["time_s", "liquid_flow", "outlet_temperature"], [1], 1, 0),
    "evaporator": (["feed_flow", "vapor_flow", "cooling_flow", "dry_content", "output_flow", "output_temperature"], [0, 1, 2], None, None),
    "dryer2": (["time_or_index", "fuel_flow", "hot_gas_fan", "raw_material_flow", "dry_bulb", "wet_bulb", "moisture"], [1, 2, 3], 10, 0),
    "powerplant": (["index_inferred", "gas_flow_inferred", "turbine_valve_inferred", "spray_flow_inferred", "gas_damper_inferred", "air_flow_inferred", "steam_pressure_inferred", "main_steam_temperature_inferred", "reheat_steam_temperature_inferred", "reference_1_inferred", "reference_2_inferred", "reference_3_inferred"], [1, 2, 3, 4, 5], 1228.8, 0),
    "heating_system": (["time_s", "drive_voltage", "temperature_C"], [1], 2, 0),
}
for n, (names, controls, dt, tc) in specs.items():
    try:
        a = np.loadtxt(gzip.open(ROOT / (n + ".dat.gz")))
        if len(names) != a.shape[1]:
            raise ValueError(f"Expected {len(names)} columns, found {a.shape}")
        out[n] = summary(a, names, controls, dt, tc)
        if n == "powerplant":
            out[n]["unresolved"] = "Raw file has a leading 1..200 index and 12 columns; supplied MATLAB mapping describes 11 columns without that index. Shifted mapping here is an explicit inference and requires validation before modelling."
    except Exception as e:
        out[n] = {"error": str(e)}
if (ROOT / "tclab.csv").exists():
    d = pd.read_csv(ROOT / "tclab.csv")
    out["tclab"] = summary(d.values, list(d.columns), [1, 2], 1, 0)
out["intas"] = {}
with zipfile.ZipFile(ROOT / "intas.zip") as z:
    for n in z.namelist():
        if n.endswith(".xlsx") and "InTaSet-ID" in n:
            d = pd.read_excel(io.BytesIO(z.read(n)))
            names = [str(c).strip().lstrip("- ") for c in d.columns]
            names[0] = "Time"
            controls = [i for i, c in enumerate(names) if "Pump" in c]
            out["intas"][n] = summary(d.values, names, controls, None, 0)
            out["intas"][n]["unresolved"] = "Archive headers do not declare measurement units; do not assume level or pump engineering units. Time step 0.1 in source units."
if (ROOT / "cascaded.zip").exists():
    with zipfile.ZipFile(ROOT / "cascaded.zip") as z:
        f = next(n for n in z.namelist() if n.endswith("dataBenchmark.csv"))
        m = pd.read_csv(io.BytesIO(z.read(f)))
        out["cascaded"] = {}
        for split in ["Est", "Val"]:
            a = np.c_[m["u" + split].values, m["y" + split].values]
            out["cascaded"][split] = summary(a, ["pump_voltage", "lower_tank_level_voltage"], [0], float(m["Ts"].iloc[0]), None)
            out["cascaded"][split]["source_precision"] = "Packaged CSV, rounded relative to MAT file. Ts is scalar metadata stored in the first CSV row. Trailing empty column ignored."
if (ROOT / "udc.zip").exists():
    results = {}
    with zipfile.ZipFile(ROOT / "udc.zip") as z:
        for n in z.namelist():
            if not n.endswith(".csv"):
                continue
            d = pd.read_csv(io.BytesIO(z.read(n)))
            u = d["Control_Signal_pct"]
            results[n] = {
                "rows": len(d), "missing_values": int(d.isna().sum().sum()),
                "numeric_nonfinite": int((~np.isfinite(d.select_dtypes(include=[np.number]).values)).sum()),
                "time_step_values": sorted(d.Time_s.diff().dropna().unique().tolist()),
                "level_range": [float(d.Level_pct.min()), float(d.Level_pct.max())],
                "sensor_dropouts": int(d.Sensor_Dropout.sum()),
                "pump_range": [float(u.min()), float(u.max())],
                "pump_exact_changes": int((u.diff().iloc[1:] != 0).sum()),
                "pump_saturated_100": int((u == 100).sum()),
                "setpoint_changes": int((d.Setpoint_pct.diff().iloc[1:] != 0).sum()),
                "setpoint_decreases": int((d.Setpoint_pct.diff().iloc[1:] < 0).sum()),
                "valve_unique": d.Valve_Opening_pct.unique().tolist(),
                "perturbation_samples": int(d.perturbation.sum()) if "perturbation" in d else None,
            }
    (ROOT / "udc_numeric_screen.json").write_text(json.dumps(results, indent=2))
(ROOT / "numeric_screen.json").write_text(json.dumps(out, indent=2), encoding="utf-8")
print(json.dumps(out, indent=2))
