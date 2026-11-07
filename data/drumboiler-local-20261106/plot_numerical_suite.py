"""Static scientific figures from recorded results; run after model exit."""
import argparse
import json
import os
from pathlib import Path


def main(directory):
    os.environ.setdefault("MPLCONFIGDIR",str(directory/"mpl-cache"))
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    import numpy as np
    from matplotlib.colors import TwoSlopeNorm

    records=json.loads((directory/"records.json").read_text(encoding="utf-8"))
    plan=json.loads((directory/"cases.json").read_text(encoding="utf-8"))
    settings=json.loads((directory/"settings.json").read_text(encoding="utf-8"))
    summary=json.loads((directory/"summary.json").read_text(encoding="utf-8"))
    model_label='GGUF Q4_K_M' if settings.get('model_format')=='GGUF Q4_K_M' else 'NF4 base plus adapter'
    plt.rcParams.update({"font.family":"DejaVu Sans","font.size":10,"axes.spines.top":False,
                         "axes.spines.right":False,"figure.facecolor":"white"})
    selected=[r for r in records if r["stage"]=="independent"]
    columns=list(settings["sensor_screening_tolerances"])+list(settings["control_screening_tolerances"])
    labels=["Temperature","Pressure","Water volume","Steam flow","Feedwater","Heat","Valve"]
    values=np.full((len(selected),7),np.nan)
    for i,row in enumerate(selected):
        for j,key in enumerate(columns):
            section="sensor_absolute_error" if j<4 else "controller_absolute_error"
            tolerance=settings["sensor_screening_tolerances" if j<4 else "control_screening_tolerances"][key]
            if section in row["score"]:
                values[i,j]=row["score"][section][key]/tolerance
    if len(selected):
        fig,ax=plt.subplots(figsize=(12,max(5,len(selected)*.43+2)))
        cmap=plt.get_cmap("RdYlBu_r").copy();cmap.set_bad("#dddddd")
        logged=np.log10(np.maximum(values,1e-3))
        im=ax.imshow(logged,aspect="auto",cmap=cmap,norm=TwoSlopeNorm(vmin=-2,vcenter=0,vmax=2))
        for i in range(values.shape[0]):
            for j in range(values.shape[1]):
                if np.isfinite(values[i,j]):
                    ratio=values[i,j]
                    text="0" if ratio<1e-7 else f"{ratio:.2g}"
                    if float(text)==1.0:text="≤1" if ratio<=1 else ">1"
                    ax.text(j,i,text,ha="center",va="center",fontsize=9,
                            color="white" if abs(logged[i,j])>1.3 else "#111111")
        rowlabels=[r["category"].replace("_"," ")+(f" ({r['id']})" if r["category"]=="ordinary_auto" else "") for r in selected]
        ax.set(xticks=range(7),xticklabels=labels,yticks=range(len(selected)),yticklabels=rowlabels)
        ax.tick_params(axis="x",labelrotation=30)
        ax.set_title(model_label+": individual-case error divided by screening tolerance",loc="left",fontweight="bold",pad=18)
        cbar=fig.colorbar(im,ax=ax,fraction=.025,pad=.025,ticks=[-2,-1,0,1,2])
        cbar.ax.set_yticklabels(["0.01×","0.1×","1× limit","10×","100×"])
        fig.text(.02,.015,"Values ≤ 1 meet that field's tolerance. Grey cells lack a complete numeric score. Controller memory and contract checks are separate.",fontsize=9)
        fig.tight_layout(rect=(0,.045,1,1))
        fig.savefig(directory/"individual-errors.png",dpi=170,bbox_inches="tight")
        plt.close(fig)
    sensors=[("temperature_C","Temperature (°C)"),("pressure_bar","Pressure (bar)"),
             ("water_volume_m3","Water volume (m³)"),("steam_flow_kg_s","Steam flow (kg/s)")]
    fig,axes=plt.subplots(4,2,figsize=(13,11),sharex="col")
    for col,(stage,cases) in enumerate(plan["rollouts"].items()):
        stage_rows=[r for r in records if r["stage"]==stage]
        first=cases[0]["input"]
        times=[first["start_seconds"]]+[r["input"]["start_seconds"]+r["input"]["elapsed_seconds"] for r in cases]
        accepted=[r for r in stage_rows if r["score"]["runtime_contract_valid"]]
        predicted_times=[first["start_seconds"]]+[r["input"]["start_seconds"]+r["input"]["elapsed_seconds"] for r in accepted]
        for row,(sensor,label) in enumerate(sensors):
            ax=axes[row,col]
            reference=[first["actual_start"][sensor]]+[r["target"]["actual"][sensor] for r in cases]
            ax.plot(times,reference,color="#234b75",linewidth=1.8,label="Synthetic teacher")
            if stage_rows:
                predicted=[first["actual_start"][sensor]]+[json.loads(r["outcome"]["response"])["actual"][sensor] for r in accepted]
                ax.plot(predicted_times,predicted,color="#c46c18",marker="o",markersize=3,linewidth=1.5,label="Model accepted")
                failed=[r for r in stage_rows if not r["score"]["runtime_contract_valid"] and r["score"]["numeric_fields_valid"]]
                for failed_row in failed:
                    value=json.loads(failed_row["outcome"]["response"])["actual"][sensor]
                    end=failed_row["input"]["start_seconds"]+failed_row["input"]["elapsed_seconds"]
                    ax.scatter([end],[value],marker="x",s=55,color="#af2838",label="Rejected reply")
            ax.set_ylabel(label);ax.grid(alpha=.18)
            if summary.get('sequence_stops',{}).get(stage) and stage_rows:
                stopped_row=stage_rows[-1]
                stop_time=stopped_row['input']['start_seconds']+stopped_row['input']['elapsed_seconds']
                ax.axvline(stop_time,color='#666666',linestyle=':',linewidth=1)
                reason=summary['sequence_stops'][stage]['reason']
                stop_label=(f'User stop after accepted {stop_time:g} s' if 'User requested' in reason else f'Contract stop at {stop_time:g} s')
                if row==0:ax.text(.98,.52 if col==0 else .03,stop_label,transform=ax.transAxes,ha='right',fontsize=8,color='#555555')
            if row==0:
                ax.set_title(stage.replace("_"," ").capitalize(),loc="left",fontweight="bold")
                ax.legend(fontsize=8,loc="best")
                if not stage_rows:ax.text(.98,.03,'Not attempted',transform=ax.transAxes,ha='right',fontsize=8,color='#555555')
            if row==3:ax.set_xlabel("Simulated time (s)")
    fig.suptitle(model_label+": generated-history trajectory checks",x=.07,ha="left",fontsize=15,fontweight="bold")
    fig.text(.02,.01,"Each sequence is seeded once; subsequent inputs carry the model's state, commands and memory. A contract rejection ends that sequence.\nDrift from the fixed teacher combines controller and dynamics errors. No teacher resets or repaired replies.",fontsize=9)
    fig.tight_layout(rect=(0,.055,1,.97))
    fig.savefig(directory/"trajectories.png",dpi=170,bbox_inches="tight")
    plt.close(fig)
    print("Saved figures",directory)


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory",type=Path)
    main(parser.parse_args().directory)
