"""Read-only CSV checks for the frozen DrumBoiler pilot; never repairs data.

Examples:
  python audit_csv.py audit run.csv --stop-time 7200 --schedule controls.txt
  python audit_csv.py compare nominal.csv refined.csv --stop-time 7200

The last raw row within time_tolerance of each integer second is the explicit
post-event sample. Missing grid points are errors; no interpolation occurs.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
from pathlib import Path
import re
import sys

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
OUTPUTS = ("T_S", "p_S", "qm_S", "V_l")
INPUTS = ("q_F", "Y_Valve")
DIAGNOSTICS = ("controller.x", "controller.y", "limiter.y")


def sha256(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def source_constants(root=ROOT):
    base = root / "sources" / "msl4" / "Modelica"
    water = base / "Media" / "Water" / "package.mo"
    boiler = base / "Fluid" / "Examples" / "DrumBoiler.mo"
    wt, bt = water.read_text(encoding="utf-8"), boiler.read_text(encoding="utf-8")

    def number(pattern, source):
        m = re.search(pattern, source)
        if not m:
            raise ValueError(f"Pinned source constant not found: {pattern}")
        return float(m.group(1))

    num = r"([0-9.eE+\-]+)"
    return {
        "critical_pressure_Pa": number(r"each criticalPressure\s*=\s*" + num, wt),
        "triple_pressure_Pa": number(r"each triplePointPressure\s*=\s*" + num, wt),
        "volume_m3": number(r"V_t\s*=\s*" + num, bt),
        "source_subcritical_margin_Pa": number(r"criticalPressure\s*-\s*" + num, bt),
        "water_source_sha256": sha256(water),
        "boiler_source_sha256": sha256(boiler),
    }


def read_csv(path):
    frame = pd.read_csv(path)
    frame.columns = [str(c).strip().lstrip("\ufeff") for c in frame.columns]
    if len(set(frame.columns)) != len(frame.columns):
        raise ValueError("Duplicate source column names")
    # Numeric coercion exposes malformed numeric cells rather than dropping them.
    numeric = frame.apply(pd.to_numeric, errors="coerce")
    return numeric


def resolve(frame, name):
    if name in frame.columns:
        return name
    # The stock example has TimeTable outputs instead of external connectors.
    # Never use evaporator.q_F as the external MW command: it is heat in W.
    stock_alias = {"q_F": "q_F_Tab.y", "Y_Valve": "Y_Valve_Tab.y"}.get(name)
    if stock_alias:
        aliases = [c for c in frame.columns if c == stock_alias or c.endswith("." + stock_alias)]
        if len(aliases) == 1:
            return aliases[0]
    matches = [c for c in frame.columns if c.endswith("." + name)]
    if name == "q_F":
        matches = [c for c in matches if c != "evaporator.q_F" and not c.endswith(".evaporator.q_F")]
    if len(matches) != 1:
        raise ValueError(f"Missing or ambiguous column {name!r}; matches={matches}")
    return matches[0]


def canonical(frame, names):
    return pd.DataFrame({name: frame[resolve(frame, name)].to_numpy() for name in names})


def post_event_grid(frame, start, stop, tolerance):
    tcol = resolve(frame, "time")
    times = frame[tcol].to_numpy(dtype=float)
    if not np.isfinite(times).all():
        raise ValueError("Nonfinite time")
    if np.any(np.diff(times) < -tolerance):
        raise ValueError("Raw timestamps decrease; refusing to reorder")
    rounded = np.rint(times)
    mask = (np.abs(times - rounded) <= tolerance) & (rounded >= math.ceil(start)) & (rounded <= math.floor(stop))
    selected = frame.loc[mask].copy()
    selected["__grid_second"] = rounded[mask].astype(np.int64)
    duplicate_count = int(selected["__grid_second"].duplicated().sum())
    selected = selected.drop_duplicates("__grid_second", keep="last").set_index("__grid_second")
    expected = np.arange(math.ceil(start), math.floor(stop) + 1, dtype=np.int64)
    missing = np.setdiff1d(expected, selected.index.to_numpy())
    if len(missing):
        raise ValueError(f"Missing {len(missing)} integer-second samples; first={missing[:12].tolist()}")
    return selected.loc[expected], {
        "grid_samples": int(len(expected)), "duplicate_integer_rows_resolved_last": duplicate_count,
        "off_integer_raw_rows": int((np.abs(times - rounded) > tolerance).sum()),
        "rule": "last source row within tolerance of integer second; no interpolation",
    }


def read_schedule(path):
    text = Path(path).read_text(encoding="utf-8-sig")
    header = re.search(r"(?:double|float)\s+controls\s*\(\s*(\d+)\s*,\s*(\d+)\s*\)", text)
    if not header or int(header.group(2)) != 3:
        raise ValueError("Expected Modelica table declaration double controls(N,3)")
    rows = []
    for line in text[header.end():].splitlines():
        line = line.split("#", 1)[0].split("//", 1)[0].strip().rstrip(";")
        if line:
            rows.append([float(x) for x in re.split(r"[\s,;]+", line)])
    a = np.asarray(rows, dtype=float)
    if a.shape != (int(header.group(1)), 3) or not np.isfinite(a).all():
        raise ValueError("Invalid controls table dimensions or nonfinite values")
    if np.any(np.diff(a[:, 0]) < 0):
        raise ValueError("Schedule times must be nondecreasing")
    return a


def prescribed_controls(times, schedule):
    indexes = np.clip(np.searchsorted(schedule[:, 0], times, side="right") - 1, 0, len(schedule) - 1)
    fuel = np.where(times < 3600, 400 * times / 3600, np.where(times < 5400, 400, schedule[indexes, 1]))
    valve = np.where(times < 900, times / 900, np.where(times < 5400, 1, schedule[indexes, 2]))
    return {"q_F": fuel, "Y_Valve": valve}


def series_stats(values):
    a = np.asarray(values, dtype=float)
    finite = a[np.isfinite(a)]
    return {"minimum": float(finite.min()) if finite.size else None,
            "maximum": float(finite.max()) if finite.size else None,
            "first": float(a[0]) if a.size and np.isfinite(a[0]) else None,
            "last": float(a[-1]) if a.size and np.isfinite(a[-1]) else None,
            "nonfinite": int((~np.isfinite(a)).sum())}


def audit(path, args, policy, constants):
    result = {"kind": "single_csv_audit", "csv": str(Path(path).resolve()), "sha256": sha256(path),
              "errors": [], "not_checked": ["Solver exit status/assertion log; CSV alone cannot establish these.",
              "Independent saturation T(p) closure and integral mass/energy balances.",
              "Absence of upstream clipping/replay substitution and complete source provenance must be checked by the runner."],
              "source_constants": constants}
    f = read_csv(path)
    result["raw_rows"] = int(len(f))
    result["raw_columns"] = len(f.columns)
    result["nonfinite_by_column"] = {str(c): int((~np.isfinite(f[c])).sum()) for c in f if not np.isfinite(f[c]).all()}
    if result["nonfinite_by_column"]:
        result["errors"].append("Nonfinite or nonnumeric cells in raw CSV")
    required = ("time",) + INPUTS + OUTPUTS + DIAGNOSTICS
    try:
        result["resolved_columns"] = {name: resolve(f, name) for name in required}
        c = canonical(f, required)
    except ValueError as e:
        result["errors"].append(str(e)); result["status"] = "FAIL"; return result
    if c.empty:
        result["errors"].append("Empty CSV"); result["status"] = "FAIL"; return result
    result["ranges"] = {name: series_stats(c[name]) for name in c}
    if abs(float(c.time.iloc[0]) - args.start_time) > args.time_tolerance:
        result["errors"].append("CSV does not start at requested start time")
    if abs(float(c.time.iloc[-1]) - args.stop_time) > args.time_tolerance:
        result["errors"].append("CSV does not finish at requested stop time")
    pressure = c.p_S.to_numpy() * 1e5
    domain = {
        "pressure_at_or_below_triple": int((pressure <= constants["triple_pressure_Pa"]).sum()),
        "pressure_at_or_above_subcritical_limit": int((pressure >= constants["critical_pressure_Pa"] - constants["source_subcritical_margin_Pa"]).sum()),
        "liquid_volume_outside_open_interval": int(((c.V_l <= 0) | (c.V_l >= constants["volume_m3"])).sum()),
        "negative_fuel": int((c.q_F < -args.control_atol).sum()),
        "valve_outside_zero_one": int(((c.Y_Valve < -args.control_atol) | (c.Y_Valve > 1 + args.control_atol)).sum()),
        "feed_limiter_outside_zero_500": int(((c["limiter.y"] < -args.control_atol) | (c["limiter.y"] > 500 + args.control_atol)).sum()),
    }
    result["domain_violations_raw_rows"] = domain
    if any(domain.values()):
        result["errors"].append("Raw rows violate pilot physical/interface domain")
    result["pi"] = {
        "state": series_stats(c["controller.x"]),
        "unlimited_output": series_stats(c["controller.y"]),
        "feed_limiter": series_stats(c["limiter.y"]),
        "raw_rows_at_zero": int((np.abs(c["limiter.y"]) <= args.control_atol).sum()),
        "raw_rows_at_500": int((np.abs(c["limiter.y"] - 500) <= args.control_atol).sum()),
        "sampling_note": "Raw row counts are not duration fractions because event times may duplicate.",
        "controller_algebraic_max_abs_error": float(np.nanmax(np.abs(c["controller.y"] - 10 * (c["controller.x"] + 67 - c.V_l)))) if np.isfinite(c[list(DIAGNOSTICS) + ["V_l"]]).all().all() else None,
    }
    for raw_name, public, factor, offset in [("evaporator.p", "p_S", 1e-5, 0), ("evaporator.T", "T_S", 1, -273.15)]:
        try:
            raw = f[resolve(f, raw_name)].to_numpy()
            error = np.abs(raw * factor + offset - c[public].to_numpy())
            result.setdefault("unit_alias_max_errors", {})[raw_name] = float(error.max()) if np.isfinite(error).all() else None
        except ValueError:
            pass
    try:
        g, gridinfo = post_event_grid(f, args.start_time, args.stop_time, args.time_tolerance)
        result["grid"] = gridinfo
        cg = canonical(g, required)
        times = g.index.to_numpy(dtype=float)
        result["post_startup_input_events"] = {}
        for name in INPUTS:
            v = cg[name].to_numpy()
            events = np.flatnonzero((np.abs(np.diff(v)) > args.control_atol) & (times[1:] >= 5400)) + 1
            result["post_startup_input_events"][name] = [{"time_s": float(times[i]), "before": float(v[i-1]), "after": float(v[i])} for i in events]
        if args.schedule:
            expected = prescribed_controls(times, read_schedule(args.schedule))
            result["schedule_sha256"] = sha256(args.schedule)
            result["schedule_max_errors"] = {}
            for name in INPUTS:
                error = np.abs(cg[name].to_numpy() - expected[name])
                maximum = float(error.max()) if np.isfinite(error).all() else None
                result["schedule_max_errors"][name] = maximum
                if maximum is None or maximum > args.control_atol:
                    result["errors"].append(f"Applied {name} disagrees with prescribed wrapper schedule")
        else:
            result["not_checked"].append("No --schedule supplied: prescribed controls not checked.")
    except ValueError as e:
        result["errors"].append(str(e))
    result["status"] = "FAIL" if result["errors"] else "CSV_CHECKS_PASS"
    result["qualification_limit"] = "CSV checks only; does not certify solver completion, causal coverage, model fidelity or training readiness."
    return result


def compare(paths, args, policy):
    result = {"kind": "integer_grid_comparison", "csvs": [str(Path(p).resolve()) for p in paths],
              "sha256": [sha256(p) for p in paths], "errors": [], "metrics": {},
              "thresholds": policy["convergence_max_absolute_error"], "interval_seconds": [args.start_time, args.stop_time]}
    frames = [read_csv(p) for p in paths]
    grids = []
    for path, frame in zip(paths, frames):
        if not np.isfinite(frame.to_numpy()).all():
            result["errors"].append(f"Nonfinite/nonnumeric raw cells: {path}")
        try:
            g, info = post_event_grid(frame, args.start_time, args.stop_time, args.time_tolerance)
            grids.append(canonical(g, INPUTS + OUTPUTS + DIAGNOSTICS))
            result.setdefault("grids", []).append(info)
        except ValueError as e:
            result["errors"].append(f"{path}: {e}")
    if len(grids) == 2:
        for name in INPUTS + OUTPUTS + DIAGNOSTICS:
            error = np.abs(grids[0][name].to_numpy() - grids[1][name].to_numpy())
            finite = np.isfinite(error).all()
            maximum = float(error.max()) if finite else None
            threshold = result["thresholds"].get(name)
            result["metrics"][name] = {"max_absolute_error": maximum, "rms_error": float(np.sqrt(np.mean(error ** 2))) if finite else None,
                "threshold": threshold, "pass": bool(maximum is not None and maximum <= threshold) if threshold is not None else None}
            if threshold is not None and (maximum is None or maximum > threshold):
                result["errors"].append(f"{name} exceeds frozen convergence threshold")
            if name in INPUTS and not args.allow_different_inputs and (maximum is None or maximum > args.control_atol):
                result["errors"].append(f"{name} differs; comparison is not matched-input numerical convergence")
        result["diagnostic_note"] = "PI state/output differences are reported without an invented pass threshold."
    result["status"] = "FAIL" if result["errors"] else "COMPARISON_PASS"
    result["qualification_limit"] = "Comparison alone does not establish physical validity or an untouched learned-model test."
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=["audit", "compare"])
    parser.add_argument("csvs", nargs="+")
    parser.add_argument("--policy", type=Path, default=ROOT / "pilot-policy.json")
    parser.add_argument("--start-time", type=float, default=0)
    parser.add_argument("--stop-time", type=float, required=True)
    parser.add_argument("--time-tolerance", type=float, default=1e-7)
    parser.add_argument("--control-atol", type=float, default=1e-7)
    parser.add_argument("--schedule", type=Path)
    parser.add_argument("--allow-different-inputs", action="store_true")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    if len(args.csvs) != (1 if args.mode == "audit" else 2):
        parser.error("audit requires one CSV; compare requires two")
    if args.stop_time < args.start_time or not all(math.isfinite(x) for x in [args.start_time, args.stop_time, args.time_tolerance, args.control_atol]) or min(args.time_tolerance, args.control_atol) <= 0:
        parser.error("Invalid interval/tolerance")
    policy = json.loads(args.policy.read_text(encoding="utf-8-sig"))
    try:
        result = audit(args.csvs[0], args, policy, source_constants()) if args.mode == "audit" else compare(args.csvs, args, policy)
    except (ValueError, OSError, pd.errors.ParserError) as e:
        result = {"status": "FAIL", "errors": [f"Audit could not complete: {e}"]}
    result["policy_sha256"] = sha256(args.policy)
    result["audit_script_sha256"] = sha256(__file__)
    result["wrapper_sha256"] = sha256(ROOT / "BoilerExperiment.mo")
    output = json.dumps(result, indent=2, allow_nan=False)
    if args.output:
        if args.output.resolve() in [Path(p).resolve() for p in args.csvs]:
            parser.error("Output must not overwrite an input CSV")
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(output + "\n", encoding="utf-8")
    print(output)
    return 1 if result["status"] == "FAIL" else 0


if __name__ == "__main__":
    sys.exit(main())
