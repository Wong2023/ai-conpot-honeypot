"""Aggregate numerical qualification, preserving individual raw CSV evidence."""
import hashlib
import json
from pathlib import Path
from types import SimpleNamespace
import sys
from toolchain import ROOT
sys.path.insert(0,str(ROOT/'independent_review'))
import audit_csv as audit

def save(path,value):
    path.write_text(json.dumps(value,indent=2,allow_nan=False)+'\n',encoding='utf-8')

policy = json.loads((ROOT/'pilot-policy.json').read_text())
constants = audit.source_constants()
summary = {'runs':{},'comparisons':{},'policy_sha256':audit.sha256(ROOT/'pilot-policy.json'),
           'audit_sha256':audit.sha256(ROOT/'independent_review/audit_csv.py'),
           'sampling_timestamp_tolerance_seconds':1e-6,
           'sampling_note':'Revised timestamp matching from 0.1us to 1us after observing raw 12600s event rows at 12600.00000012605. Raw data and all frozen numerical output thresholds unchanged; original failed audit preserved.'}
for directory in sorted((ROOT/'runs').iterdir()):
    if not (directory/'run.json').exists() or directory.name.endswith('setup_failure'):
        continue
    run = json.loads((directory/'run.json').read_text())
    args = SimpleNamespace(start_time=0,stop_time=run['stop'],time_tolerance=1e-6,
                          control_atol=1e-7,schedule=directory/'controls.txt' if (directory/'controls.txt').exists() else None)
    result = audit.audit(directory/'result.csv',args,policy,constants)
    log = (directory/'simulation.log').read_text()
    result['solver_exit_success'] = run['exit_code'] == 0 and 'The simulation finished successfully.' in log
    result['log_error_lines'] = [line for line in log.splitlines() if 'LOG_ASSERT' in line or '| warning' in line or '| error' in line]
    if not result['solver_exit_success'] or result['log_error_lines']:
        result['errors'].append('Solver completion/log check failed')
        result['status']='FAIL'
    save(directory/'audit.json',result)
    summary['runs'][directory.name] = {'status':result['status'],'errors':result['errors'],'grid':result['grid'],
        'wall_seconds':run['wall_seconds'],'raw_rows':result['raw_rows']}

pairs = [('stock','stock_repeat',5400),('stock','wrapper_stock',5400)]
pairs += [(name,name+'_refined',18000) for name in ['center','fuel_up','fuel_down','valve_up','valve_down','joint_high','joint_low']]
for seed in [4101,4102,4103]:
    name = f'mixed_{seed}'
    runpath = ROOT/'runs'/name/'run.json'
    if runpath.exists():
        pairs.append((name,name+'_refined',json.loads(runpath.read_text())['stop']))
for left,right,stop in pairs:
    args = SimpleNamespace(start_time=0,stop_time=stop,time_tolerance=1e-6,control_atol=1e-7,allow_different_inputs=False)
    result = audit.compare([ROOT/'runs'/left/'result.csv',ROOT/'runs'/right/'result.csv'],args,policy)
    save(ROOT/'runs'/right/'comparison.json',result)
    summary['comparisons'][left+'__'+right] = result
save(ROOT/'audit-summary.json',summary)
print(json.dumps({'runs':{k:v['status'] for k,v in summary['runs'].items()},
                  'comparisons':{k:{'status':v['status'],'errors':v['errors'],
                    'max_abs':{name:metric['max_absolute_error'] for name,metric in v['metrics'].items() if name in audit.OUTPUTS}}
                    for k,v in summary['comparisons'].items()}},indent=2))
