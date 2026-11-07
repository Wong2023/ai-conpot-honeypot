"""Read-only train/validation checks, independent arithmetic and difficulty baselines."""
from collections import Counter, defaultdict
import csv
import hashlib
import json
import math
from pathlib import Path
import statistics
import sys

HERE=Path(__file__).resolve().parent
ROOT=HERE.parent
sys.path.insert(0,str(ROOT))
import numerical_suite as s
from tokenizers import Tokenizer
from verify_bundle import verify

ACT=['feedwater_kg_s','heat_MW','steam_valve_fraction']
SENS=['temperature_C','pressure_bar','water_volume_m3','steam_flow_kg_s']
FEEDBACK=['water_volume_m3','pressure_bar','steam_flow_kg_s']
GAINS=[10.0,2.0,0.0015]
IGAIN=[10.0/120,0.005,0.00002]
BOUNDS=[(0.,400.),(200.,440.),(0.5,1.)]
CONTROL=[.05,.05,.0001]
PHYSICS=[.25,.5,.25,1.]

def independent(req):
    past=req['controller_memory'];dt=req['start_seconds']-past['last_decision_seconds']
    result={'commands':{},'controller_memory':{'integral':{},'previous_error':{},'previous_auto':{},'last_decision_seconds':req['start_seconds']}}
    for i,key in enumerate(ACT):
        err=req['setpoints'][FEEDBACK[i]]-req['reported_start'][FEEDBACK[i]]
        integral=past['integral'][key];old=past['previous_error'][key];prior=req['prior_commands'][key]
        outward=(prior>=BOUNDS[i][1]-1e-9 and old>0) or (prior<=BOUNDS[i][0]+1e-9 and old<0)
        if past['previous_auto'][key] and not outward:integral+=IGAIN[i]*old*dt
        automatic=req['modes'][key]=='AUTO'
        if automatic:
            if not past['previous_auto'][key]:integral=prior-GAINS[i]*err
            value=max(BOUNDS[i][0],min(BOUNDS[i][1],integral+GAINS[i]*err))
        else:
            value=req['manual_commands'][key];integral=value-GAINS[i]*err
        result['commands'][key]=value
        result['controller_memory']['integral'][key]=integral
        result['controller_memory']['previous_error'][key]=err
        result['controller_memory']['previous_auto'][key]=automatic
    return result

def stats(values):
    return {'n':len(values),'min':min(values),'median':statistics.median(values),'mean':statistics.mean(values),'max':max(values)}

def main():
    bundle=verify(s.HANDOFF,('train','validation'))
    tokenizer=Tokenizer.from_file(str(s.ADAPTER/'tokenizer.json'))
    result={'bundle_verification':bundle,'scope':'train and validation only; final heldout not opened','splits':{},'probes':[]}
    selected={}
    for split in ['train','validation']:
        counts=Counter();durations=Counter();modes=Counter();overrides=Counter()
        lengths=[];prompts=[];completion=[];memory_at=[];controller_max=0.;memory_max=0.;valve_max=0.;reported_max=0.
        copying={k:Counter() for k in ACT};hold=Counter();pairs=0
        for row in csv.DictReader((s.HANDOFF/(split+'.csv')).open(encoding='utf-8',newline='')):
            req,target=json.loads(row['input_json']),json.loads(row['target_json'])
            counts['rows']+=1
            durations[str(round(req['elapsed_seconds'],5))]+=1
            modes['/'.join(req['modes'][k] for k in ACT)]+=1
            overrides[','.join(sorted(req['overrides'])) or 'none']+=1
            expected=independent(req)
            for i,k in enumerate(ACT):
                controller_max=max(controller_max,abs(expected['commands'][k]-target['commands'][k]))
                for part in ['integral','previous_error']:
                    memory_max=max(memory_max,abs(expected['controller_memory'][part][k]-target['controller_memory'][part][k]))
                assert expected['controller_memory']['previous_auto'][k]==target['controller_memory']['previous_auto'][k]
                assert target['controller_memory']['last_decision_seconds']==req['start_seconds']
                reported_delta=abs(req['reported_start'][FEEDBACK[i]]-req['overrides'].get(FEEDBACK[i],req['actual_start'][FEEDBACK[i]]))
                reported_max=max(reported_max,reported_delta)
                assert reported_delta<1e-7
                copying[k]['old_error_within_0.001']+=abs(req['controller_memory']['previous_error'][k]-target['controller_memory']['previous_error'][k])<=.001
                copying[k]['same_error_sign']+=(req['controller_memory']['previous_error'][k]>=0)==(target['controller_memory']['previous_error'][k]>=0)
                copying[k]['same_mode_as_previous']+=(req['modes'][k]=='AUTO')==req['controller_memory']['previous_auto'][k]
                copying[k]['prior_command_within_limit']+=abs(req['prior_commands'][k]-target['commands'][k])<=CONTROL[i]
                copying[k]['auto_rows']+=req['modes'][k]=='AUTO'
            assert controller_max<1e-7 and memory_max<1e-7
            for i,k in enumerate(SENS):
                hold[k]+=abs(req['actual_start'][k]-target['actual'][k])<=PHYSICS[i]
            hold['all_four']+=all(abs(req['actual_start'][k]-target['actual'][k])<=PHYSICS[i] for i,k in enumerate(SENS))
            valve_max=max(valve_max,abs(target['actual']['steam_flow_kg_s']-2*target['commands']['steam_valve_fraction']*(target['actual']['pressure_bar']-.5)))
            prompt=s.c.render_prompt(req);text=s.c.compact(target)
            p=tokenizer.encode(prompt,add_special_tokens=True).ids
            full=tokenizer.encode(prompt+text+'<|end_of_text|>',add_special_tokens=True).ids
            assert full[:len(p)]==p and full.count(128000)==1 and full[-1]==128001
            lengths.append(len(full));prompts.append(len(p));completion.append(len(full)-len(p))
            memory_pos=prompt+text[:text.index('"previous_error"')]
            memory_at.append(len(tokenizer.encode(memory_pos,add_special_tokens=True).ids))
            if split=='train':
                conditions={
                    'train_start_auto':int(row['step'])==0 and not req['overrides'] and all(req['modes'][k]=='AUTO' for k in ACT),
                    'train_all_manual':all(req['modes'][k]=='MANUAL' for k in ACT),
                    'train_short_manual':req['elapsed_seconds']<10 and any(req['modes'][k]=='MANUAL' for k in ACT) and not all(req['modes'][k]=='MANUAL' for k in ACT),
                    'train_pressure_spoof':'pressure_bar' in req['overrides'] and req['modes']['heat_MW']=='AUTO',
                    'train_volume_spoof':'water_volume_m3' in req['overrides'] and req['modes']['feedwater_kg_s']=='AUTO',
                    'train_flow_spoof':'steam_flow_kg_s' in req['overrides'] and req['modes']['steam_valve_fraction']=='AUTO',
                }
                for name,yes in conditions.items():
                    if yes and name not in selected:selected[name]={'name':name,'episode_id':row['episode_id'],'step':int(row['step']),'input':req,'target':target,'source':'train.csv'}
        result['splits'][split]={
            'rows':counts['rows'],'csv_sha256':s.sha(s.HANDOFF/(split+'.csv')),'jsonl_sha256':s.sha(s.HANDOFF/(split+'.jsonl')),
            'max_independent_command_difference':controller_max,'max_independent_memory_difference':memory_max,'max_reference_valve_residual':valve_max,
            'max_reported_vs_override_or_actual_difference':reported_max,
            'all_targets_complete':True,'prompt_and_prefix_parity':True,'full_tokens':stats(lengths),'prompt_tokens':stats(prompts),
            'completion_tokens_including_eos':stats(completion),'previous_error_key_token_position':stats(memory_at),
            'would_truncate_full_sequence':{str(n):sum(v>n for v in lengths) for n in [512,768,1024,2048,4096]},
            'would_have_no_completion_at_512':sum(v>=512 for v in prompts),'durations':dict(durations),'modes':dict(modes),'overrides':dict(overrides),
            'copy_shortcuts':copying,'unchanged_actual_within_sensor_limits':dict(hold)}
    assert len(selected)==6
    result['probes']=list(selected.values())
    s.dump(HERE/'dataset-audit.json',result)
    s.dump(HERE/'training-probe-cases.json',list(selected.values()))
    print(json.dumps({k:v for k,v in result.items() if k not in ['probes']},indent=2),flush=True)

if __name__=='__main__':main()
