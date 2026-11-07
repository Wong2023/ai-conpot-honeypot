"""Create a research summary and plot from measured paired interventions."""
import json
import sys
import numpy as np
import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
from toolchain import ROOT
sys.path.insert(0,str(ROOT/'independent_review'))
import audit_csv as audit

def grid(name):
    run = json.loads((ROOT/'runs'/name/'run.json').read_text())
    raw = audit.read_csv(ROOT/'runs'/name/'result.csv')
    return audit.post_event_grid(raw,0,run['stop'],1e-6)[0].reset_index(drop=True)

center=grid('center')
summary={'paired':{},'mixed':{}}
for name in ['fuel_up','fuel_down','valve_up','valve_down','joint_high','joint_low']:
    frame=grid(name)
    delta=frame[list(audit.OUTPUTS)]-center[list(audit.OUTPUTS)]
    summary['paired'][name]={
        'prehistory_output_max_difference':float(delta.loc[:8999].abs().max().max()),
        'delta_from_no_change_at_9000_seconds':delta.loc[9000].to_dict(),
        'delta_from_no_change_at_9060_seconds':delta.loc[9060].to_dict(),
        'delta_from_no_change_at_12599_seconds':delta.loc[12599].to_dict(),
        'max_absolute_effect_9000_to_12599':delta.loc[9000:12599].abs().max().to_dict(),
        'final_delta_after_return':delta.loc[18000].to_dict()}

for seed in [4101,4102,4103]:
    frame=grid(f'mixed_{seed}')
    trial=frame.loc[frame.time>=9000]
    controls=trial[['q_F','Y_Valve']].to_numpy()
    events=np.any(np.abs(np.diff(controls,axis=0))>1e-7,axis=1)
    summary['mixed'][str(seed)]={'start':9000,'stop':float(frame.time.max()),
        'seconds_after_common_prefix':float(frame.time.max()-9000),
        'distinct_input_pairs':int(len(np.unique(controls,axis=0))),
        'joint_or_single_events_after_9000':int(events.sum()),
        'output_ranges':{col:[float(trial[col].min()),float(trial[col].max())] for col in audit.OUTPUTS},
        'feed_at_zero_samples':int((trial['plant.limiter.y']<=1e-7).sum()),
        'feed_at_500_samples':int((trial['plant.limiter.y']>=500-1e-7).sum())}

fig,axes=plt.subplots(3,2,figsize=(11,8.7),sharex=True)
styles=[('center','#536779','No change'),(None,'#bf502e','Increase'),(None,'#247f7d','Decrease')]
for column,kind in enumerate(['fuel','valve']):
    for name,color,label in [('center','#536779','No change'),(kind+'_up','#bf502e','Increase'),(kind+'_down','#247f7d','Decrease')]:
        frame=grid(name)
        keep=(frame.time>=8700)&(frame.time<=16200)
        x=(frame.time[keep]-9000)/60
        for row,(signal,unit) in enumerate([('p_S','Pressure (bar)'),('qm_S','Steam flow (kg/s)'),('V_l','Water volume (m³)')]):
            ax=axes[row,column]
            ax.plot(x,frame.loc[keep,signal],color=color,lw=1.8,label=label)
            ax.axvspan(0,60,color='#dce5eb',alpha=.35)
            ax.grid(alpha=.2)
            ax.spines[['top','right']].set_visible(False)
            if column==0:ax.set_ylabel(unit)
            if row==2:ax.set_xlabel('Minutes since control change')
    axes[0,column].set_title('Fuel: 360 → 400 or 320 MW' if kind=='fuel' else 'Valve: 90% → 100% or 80%',fontsize=12)
axes[0,0].legend(loc='lower right',frameon=False,fontsize=9)
fig.suptitle('Measured DrumBoiler responses\nShaded hour: changed control; then return to the starting setting',fontsize=14,y=.98)
fig.text(.05,.015,'MSL 4.0.0 · OpenModelica 1.27.1 · Same full startup and PI-controller history · Simulation evidence, no trained model',fontsize=9,color='#536779')
fig.tight_layout(rect=[.015,.04,1,.93])
fig.savefig(ROOT/'control-responses.png',dpi=150)
plt.close(fig)
(ROOT/'response-summary.json').write_text(json.dumps(summary,indent=2)+'\n')
print(json.dumps(summary,indent=2))
