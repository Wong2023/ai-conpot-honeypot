"""Independent read-only physics consistency audit of existing Modelica CSVs."""
import csv, hashlib, json, sys
from pathlib import Path
import numpy as np

ROOT=Path(__file__).resolve().parent.parent
NAMES=sys.argv[1:] or ["stock","stock_repeat","wrapper_stock","center"]

def cumulative_trap(t,y):
    return np.r_[0.,np.cumsum(np.diff(t)*(y[:-1]+y[1:])/2)]

def summary(a):
    return {"min":float(np.min(a)),"max":float(np.max(a)),"initial":float(a[0]),"final":float(a[-1])}

def balance(t,state,rate):
    integ=cumulative_trap(t,rate)
    residual=state-state[0]-integ
    dt=np.diff(t)
    intervals=np.diff(state)-dt*(rate[:-1]+rate[1:])/2
    return {"method":"Trapezoid integration of exported samples; numerical quadrature diagnostic, not exact solver residual.",
            "observed_change":float(state[-1]-state[0]),"integrated_rate":float(integ[-1]),
            "end_residual":float(residual[-1]),"max_absolute_accumulated_residual":float(np.max(np.abs(residual))),
            "max_absolute_interval_residual":float(np.max(np.abs(intervals))),
            "integral_absolute_rate":float(cumulative_trap(t,np.abs(rate))[-1])}

out={"scope":"Read-only audit of existing solver CSVs; no training or simulator execution.",
     "source_commit":"6626538a236a34a390655b55d5e8c906bfe31772",
     "temperature_correction":"The steam-port T_S sensor evaluates inStream enthalpy. It is not always the saturated drum temperature at zero/very low flow. Use evaporator.T for internal saturation consistency.",
     "runs":{}}
arrays={}
for name in NAMES:
    p=ROOT/"runs"/name/"result.csv"
    with p.open(newline="") as f:
        rows=list(csv.DictReader(f))
    d={k:np.array([float(r[k]) for r in rows]) for k in rows[0]}
    arrays[name]=d
    prefix="plant." if "plant.controller.x" in d else ""
    t=d["time"]
    state=lambda key:d[prefix+key]
    controls=d.get("q_F",d.get("q_F_Tab.y"))
    valve=d.get("Y_Valve",d.get("Y_Valve_Tab.y"))
    pressure=d["p_S"]
    volume=d["V_l"]
    steam=d["qm_S"]
    feed=state("evaporator.qm_W")
    x=state("controller.x")
    y=state("controller.y")
    netm=feed+state("evaporator.qm_S")
    u=67-volume
    run=json.loads((p.parent/"run.json").read_text())
    entry={
      "sha256":hashlib.sha256(p.read_bytes()).hexdigest(),"rows":len(t),
      "solver_exit_code":run["exit_code"],
      "requested_stop":run["stop"],"observed_final_time":float(t[-1]),
      "all_values_finite":all(bool(np.isfinite(a).all()) for a in d.values()),
      "time_non_decreasing":bool(np.all(np.diff(t)>=0)),
      "zero_time_intervals":int(np.sum(np.diff(t)==0)),
      "very_small_intervals_le_1e-6":int(np.sum((np.diff(t)>0)&(np.diff(t)<=1e-6))),
      "ranges":{k:summary(v) for k,v in {"q_F_MW":controls,"valve_fraction":valve,"p_S_bar":pressure,"T_S_C":d["T_S"],"V_l_m3":volume,"steam_kg_s":steam,"feed_kg_s":feed,"controller_x":x,"total_mass_including_metal_kg":state("evaporator.m"),"U_J":state("evaporator.U")}.items()},
      "source_identity_max_abs_residual":{
         "valve_flow_kg_s":float(np.max(np.abs(steam-2*valve*(pressure-.5)))),
         "PI_output":float(np.max(np.abs(y-10*(x+u)))),
         "PI_input":float(np.max(np.abs(state("controller.u")-u))),
         "feed_limiter_kg_s":float(np.max(np.abs(feed-np.clip(y,0,500)))),
         "pressure_unit_conversion_bar":float(np.max(np.abs(pressure-state("evaporator.p")/100000))),
         "steam_port_sign_kg_s":float(np.max(np.abs(steam+state("evaporator.qm_S")))),
         "heat_unit_conversion_W":float(np.max(np.abs(state("evaporator.q_F")-controls*1e6)))
      },
      "mass_balance_kg":balance(t,state("evaporator.m"),netm),
      "PI_integral_balance":balance(t,x,u/120),
      "internal_fluid_mass_kg":summary(state("evaporator.m")-300000),
      "volume_inside_0_100":bool(np.all((volume>0)&(volume<100))),
      "no_reverse_steam_flow":bool(np.all(steam>=0)),
      "feed_within_0_500":bool(np.all((feed>=0)&(feed<=500))),
      "initial_port_temperature_samples":[{"time":float(t[i]),"p_bar":float(pressure[i]),"T_S_C":float(d["T_S"][i]),"steam_kg_s":float(steam[i])} for i in range(min(16,len(t)))]
    }
    last=t>=t[-1]-600
    entry["last_600_seconds_range"]={k:{"min":float(np.min(a[last])),"max":float(np.max(a[last])),"span":float(np.ptp(a[last]))} for k,a in {"p_S_bar":pressure,"T_S_C":d["T_S"],"V_l_m3":volume,"steam_kg_s":steam,"feed_kg_s":feed,"controller_x":x}.items()}
    hv=state("evaporator.h_v") if prefix+"evaporator.h_v" in d else None
    if hv is not None:
        hl=state("evaporator.h_l") if prefix+"evaporator.h_l" in d else None
        hs=state("evaporator.h_S")
        hw=state("evaporator.h_W") if prefix+"evaporator.h_W" in d else np.full_like(t,500000.)
        qs=state("evaporator.qm_S")
        if hl is None and np.any(feed<0):
            entry["energy_balance"]="Unavailable: reverse feed needs h_l."
        else:
            hin=np.where(feed>=0,hw,hl if hl is not None else 0.)
            hout=np.where(qs>=0,hs,hv)
            rate=state("evaporator.q_F")+feed*hin+qs*hout
            entry["energy_balance_J"]=balance(t,state("evaporator.U"),rate)
            entry["energy_boundary_enthalpy_note"]="Forward feed h_W is fixed500000J/kg when omitted as an alias. Outgoing steam uses h_v; incoming reverse steam uses h_S."
    else:
        entry["energy_balance"]="NOT COMPUTED: h_v missing. h_S is incoming sink enthalpy, not outgoing steam. Substitution would be wrong."
    if prefix+"evaporator.T" in d:
        drum=state("evaporator.T")-273.15
        entry["true_drum_T_C"]=summary(drum)
        delta=d["T_S"]-drum
        entry["port_vs_drum_temperature_difference_C"]=summary(delta)
        bad=np.abs(delta)>0.001
        entry["port_temperature_difference_gt_0_001C"]={"rows":int(np.sum(bad)),"first_time":float(t[bad][0]) if np.any(bad) else None,"last_time":float(t[bad][-1]) if np.any(bad) else None,"max_abs_difference":float(np.max(np.abs(delta)))}
        mask=steam>.1
        entry["port_vs_drum_T_max_abs_difference_with_steam_gt_0_1kg_s"]=float(np.max(np.abs((d["T_S"]-drum)[mask])))
        if all(prefix+"evaporator."+k in d for k in ["rho_v","rho_l","V_v","h_v","h_l"]):
            rv=state("evaporator.rho_v"); rl=state("evaporator.rho_l"); vv=state("evaporator.V_v")
            hv=state("evaporator.h_v"); hl=state("evaporator.h_l")
            internal_p=state("evaporator.p"); internal_T=state("evaporator.T")
            entry["source_identity_max_abs_residual"].update({
                "volume_sum_m3":float(np.max(np.abs(volume+vv-100))),
                "total_mass_kg":float(np.max(np.abs(state("evaporator.m")-(rv*vv+rl*volume+300000)))),
                "total_energy_J":float(np.max(np.abs(state("evaporator.U")-(rv*vv*hv+rl*volume*hl-internal_p*100+300000*500*internal_T))))})
    out["runs"][name]=entry

if "stock" in arrays and "stock_repeat" in arrays:
    out["stock_repeat_byte_identical"]=(ROOT/"runs/stock/result.csv").read_bytes()==(ROOT/"runs/stock_repeat/result.csv").read_bytes()
if "stock" in arrays and "wrapper_stock" in arrays:
    errors={}
    for key in ["T_S","p_S","V_l","qm_S"]:
        def grid(a):
            t=a["time"]; v=a[key]
            return {int(round(ti)):float(vi) for ti,vi in zip(t,v) if abs(ti-round(ti))<1e-8}
        a=grid(arrays["stock"]); b=grid(arrays["wrapper_stock"])
        keys=set(a)&set(b)
        errors[key]={"matching_integer_time_points":len(keys),"max_abs_difference":max(abs(a[k]-b[k]) for k in keys)}
    out["wrapper_stock_comparison"]=errors
target=Path(__file__).with_name("run_consistency.json")
target.write_text(json.dumps(out,indent=2),encoding="utf-8")
for name,e in out["runs"].items():
    print(json.dumps({"name":name,"ranges":e["ranges"],"identities":e["source_identity_max_abs_residual"],"mass":e["mass_balance_kg"],"PI":e["PI_integral_balance"],"energy":e.get("energy_balance_J",e.get("energy_balance"))}))
print(json.dumps({"stock_repeat_byte_identical":out.get("stock_repeat_byte_identical"),"wrapper_stock":out.get("wrapper_stock_comparison")}))

