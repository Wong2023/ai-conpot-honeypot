"""Independent, read-only review of completed pilot results; no model import."""
from pathlib import Path
from types import SimpleNamespace
import json
import hashlib

import numpy as np
import pandas as pd

import audit_csv as audit

ROOT = Path(__file__).resolve().parent.parent
OWN = Path(__file__).resolve().parent
POLICY = json.loads((ROOT / "pilot-policy.json").read_text())
CONSTANTS = audit.source_constants()
TIME_TOLERANCE = 1e-6


def stats(frame):
    return {name: {"min": float(frame[name].min()), "max": float(frame[name].max()), "std": float(frame[name].std(ddof=0))}
            for name in audit.OUTPUTS + ("controller.x",)}


def integral(y, t):
    return np.cumsum((y[:-1] + y[1:]) * 0.5 * np.diff(t))


result = {"scope": "Independent data/runtime evidence review; no training, no readiness certification.",
          "policy_sha256": audit.sha256(ROOT / "pilot-policy.json"),
          "script_sha256": audit.sha256(__file__),
          "event_timestamp_tolerance_seconds": TIME_TOLERANCE,
          "runs": {}, "comparisons": {}, "step_response": {}, "mixed": {}, "event_examples": {}}
frames = {}
raw_frames = {}
manifests = {}
for directory in sorted((ROOT / "runs").iterdir()):
    if not (directory / "run.json").exists() or directory.name.endswith("setup_failure"):
        continue
    run = json.loads((directory / "run.json").read_text())
    args = SimpleNamespace(start_time=0, stop_time=run["stop"], time_tolerance=TIME_TOLERANCE,
                           control_atol=1e-7, schedule=directory / "controls.txt" if (directory / "controls.txt").exists() else None)
    check = audit.audit(directory / "result.csv", args, POLICY, CONSTANTS)
    log = (directory / "simulation.log").read_text()
    raw = audit.read_csv(directory / "result.csv")
    grid, _ = audit.post_event_grid(raw, 0, run["stop"], TIME_TOLERANCE)
    names = ("time",) + audit.INPUTS + audit.OUTPUTS + audit.DIAGNOSTICS
    canonical = audit.canonical(grid, names)
    canonical.index = grid.index
    frames[directory.name], raw_frames[directory.name], manifests[directory.name] = canonical, raw, run
    times = raw[audit.resolve(raw,"time")].to_numpy()
    offsets = np.abs(times - np.rint(times))
    near = offsets[(offsets > 0) & (offsets < TIME_TOLERANCE)]
    logs_problem = [line for line in log.splitlines() if "LOG_ASSERT" in line or "| error" in line or "| warning" in line]
    row = {"csv_sha256": audit.sha256(directory / "result.csv"),
           "manifest_hash_matches": audit.sha256(directory / "result.csv") == run.get("sha256"),
           "csv_check_status": check["status"], "csv_errors": check["errors"],
           "solver_success": run["exit_code"] == 0 and "The simulation finished successfully." in log,
           "problem_log_lines": logs_problem, "raw_rows": len(raw), "grid_rows": len(grid),
           "maximum_near_integer_offset_s": float(near.max()) if near.size else 0.,
           "whole_run_ranges": stats(canonical), "output_alias_errors": check.get("unit_alias_max_errors"),
           "wall_seconds": run["wall_seconds"], "simulated_seconds": run["stop"],
           "feed_limiter_grid_seconds_at_zero": int((abs(canonical["limiter.y"]) < 1e-7).sum()),
           "feed_limiter_grid_seconds_at_500": int((abs(canonical["limiter.y"] - 500) < 1e-7).sum())}
    if run["stop"] >= 9000:
        row["post_9000_ranges"] = stats(canonical.loc[9000:])
    result["runs"][directory.name] = row

for name, run in manifests.items():
    refined = name + "_refined"
    if refined in manifests:
        args = SimpleNamespace(start_time=0, stop_time=run["stop"], time_tolerance=TIME_TOLERANCE,
                               control_atol=1e-7, allow_different_inputs=False)
        comparison = audit.compare([ROOT/"runs"/name/"result.csv", ROOT/"runs"/refined/"result.csv"], args, POLICY)
        result["comparisons"][name] = {"status": comparison["status"], "errors": comparison["errors"], "metrics": comparison["metrics"]}

for other in ["stock_repeat", "wrapper_stock"]:
    args = SimpleNamespace(start_time=0, stop_time=5400, time_tolerance=TIME_TOLERANCE,
                           control_atol=1e-7, allow_different_inputs=False)
    comparison = audit.compare([ROOT/"runs"/"stock"/"result.csv", ROOT/"runs"/other/"result.csv"], args, POLICY)
    result["comparisons"]["stock_vs_"+other] = {"status": comparison["status"], "errors": comparison["errors"], "metrics": comparison["metrics"]}

center = frames["center"]
for name in ["fuel_up", "fuel_down", "valve_up", "valve_down", "joint_high", "joint_low"]:
    f = frames[name]
    pre = f.loc[:8999, list(audit.OUTPUTS) + ["controller.x"]] - center.loc[:8999, list(audit.OUTPUTS) + ["controller.x"]]
    delta = f.loc[9000:12599, list(audit.OUTPUTS)] - center.loc[9000:12599, list(audit.OUTPUTS)]
    result["step_response"][name] = {
        "prehistory_max_errors": {k: float(pre[k].abs().max()) for k in pre},
        "paired_output_deltas": {str(h): {k: float(delta.loc[9000+h,k]) for k in delta} for h in [0,1,10,60,120,300,600,1800,3599]},
        "last_120s_mean_delta": {k:float(delta.loc[12480:12599,k].mean()) for k in delta},
        "last_120s_delta_slope_per_s": {k:float(np.polyfit(np.arange(120),delta.loc[12480:12599,k],1)[0]) for k in delta},
        "largest_absolute_delta": {k:float(delta[k].abs().max()) for k in delta},
    }
    raw=raw_frames[name]
    for event in [9000,12600]:
        around=raw[np.abs(raw[audit.resolve(raw,"time")]-event)<TIME_TOLERANCE]
        event_data=audit.canonical(around,("time",)+audit.INPUTS+audit.OUTPUTS+("controller.x",))
        result["event_examples"][name+"_"+str(event)]={
            "records":event_data.to_dict(orient="records"),
            "post_minus_pre":{k:float(event_data[k].iloc[-1]-event_data[k].iloc[0]) for k in audit.OUTPUTS+("controller.x",)},
        }

for name in ["mixed_4101","mixed_4102","mixed_4103"]:
    f=frames[name]
    u=f.loc[9000:, list(audit.INPUTS)].to_numpy()
    changes=np.abs(np.diff(u,axis=0))>1e-7
    joint=np.r_[0,np.flatnonzero(changes.any(axis=1))+1,len(u)]
    # The last sample represents the interval endpoint, not an extra second.
    boundaries = f.loc[9000:].index.to_numpy()[joint[:-1]]
    dwell = np.diff(np.r_[boundaries, f.index[-1]])
    run=manifests[name]
    schedule=np.asarray(run["schedule"],dtype=float)
    schedule=schedule[schedule[:,0]>=9000]
    commanded_segments=schedule[:-1]
    unique,counts=np.unique(commanded_segments[:,1:],axis=0,return_counts=True)
    result["mixed"][name]={
        "scheduled_segments_excluding_final_return":len(commanded_segments),
        "scheduled_combination_counts":[{"fuel_MW":float(pair[0]),"valve":float(pair[1]),"segments":int(count)} for pair,count in zip(unique,counts)],
        "observed_distinct_input_pairs":len(np.unique(u,axis=0)),
        "observed_transition_instants_after_9000":int(changes.any(axis=1).sum()),
        "fuel_changes":int(changes[:,0].sum()),"valve_changes":int(changes[:,1].sum()),
        "isolated_fuel_changes":int((changes[:,0]&~changes[:,1]).sum()),
        "isolated_valve_changes":int((changes[:,1]&~changes[:,0]).sum()),
        "joint_changes":int(changes.all(axis=1).sum()),
        "observed_dwell_seconds_min_median_max_including_final_recovery":[float(dwell.min()),float(np.median(dwell)),float(dwell.max())],
        "output_state_ranges":stats(f.loc[9000:]),
        "prehistory_vs_center_max_error":{k:float(np.max(np.abs(f.loc[:8999,k]-center.loc[:8999,k]))) for k in audit.OUTPUTS+("controller.x",)},
    }

# Verify the valve's instantaneous algebraic relation on raw samples. This is
# an audit of the generator, not a proposal to add this equation to runtime.
result["flow_relation_max_error_raw"]={}
for name,raw in raw_frames.items():
    c=audit.canonical(raw,("p_S","Y_Valve","qm_S"))
    error=c.qm_S-2*c.Y_Valve*(c.p_S-.5)
    result["flow_relation_max_error_raw"][name]=float(error.abs().max())

for name in ["center","energy_center","mixed_4101"]:
    raw=raw_frames[name]; t=raw.time.to_numpy()
    x=raw[audit.resolve(raw,"controller.x")].to_numpy()
    v=raw[audit.resolve(raw,"V_l")].to_numpy()
    residual=x[1:]-x[0]-integral((67-v)/120,t)
    result.setdefault("pi_integral_diagnostic",{})[name]={"maximum_abs_residual":float(np.abs(residual).max()),"final_residual":float(residual[-1]),"method":"Trapezoid on raw event rows; diagnostic quadrature error included, not exact equation residual."}

result["summary"]={
    "completed_runs":len(result["runs"]),
    "raw_rows":sum(r["raw_rows"] for r in result["runs"].values()),
    "csv_failures":[n for n,r in result["runs"].items() if r["csv_check_status"]!="CSV_CHECKS_PASS"],
    "solver_or_log_failures":[n for n,r in result["runs"].items() if not r["solver_success"] or r["problem_log_lines"]],
    "refinement_failures":[n for n,r in result["comparisons"].items() if r["status"]!="COMPARISON_PASS"],
    "maximum_near_integer_offset_s":max(r["maximum_near_integer_offset_s"] for r in result["runs"].values()),
}
(OWN/"actual-data-review.json").write_text(json.dumps(result,indent=2,allow_nan=False)+"\n",encoding="utf-8")
print(json.dumps(result["summary"],indent=2))
print(json.dumps({n:{k:v for k,v in r.items() if k!="scheduled_combination_counts"} for n,r in result["mixed"].items()},indent=2))
