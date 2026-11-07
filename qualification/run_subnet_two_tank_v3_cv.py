"""Run each declared development trial once, with bounded laptop resources."""
import argparse
from datetime import datetime, timezone
import hashlib
import json
import math
from pathlib import Path
import subprocess
import sys
import time

import psutil

MODULE='qualification.subnet_two_tank_v3.run'
TRAINING_MODULES=('qualification.subnet_two_tank_v2.run', MODULE)
OPTIONS=('training','history','stages','lr','batch','val_interval','patience','min_updates','max_seconds','grad_norm')
PRIOR_FILES=('manifest.json','result.json','best.pt','fitting.npz','validation.npz',
             'validation_predictions.npz','validation_report.json','training.jsonl')


def stamp(): return datetime.now(timezone.utc).isoformat()


def digest(path): return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def source_hashes(root):
    paths=[p for family in ('subnet_two_tank','subnet_two_tank_v2','subnet_two_tank_v3') for p in (root/'qualification'/family).glob('*.py')]
    return {p.relative_to(root/'qualification').as_posix():digest(p) for p in sorted(paths) if not p.name.startswith('test_')}


def live_trials():
    trials={}
    for process in psutil.process_iter(['pid','name','cmdline']):
        try:
            info=process.info; command=info['cmdline'] or []
            if not (info['name'] or '').lower().startswith('python'): continue
            if '-m' not in command or command[command.index('-m')+1] not in TRAINING_MODULES or '--output' not in command: continue
            output=command[command.index('--output')+1]
            trials.setdefault(output,[]).append(info['pid'])
        except (psutil.NoSuchProcess,psutil.AccessDenied,IndexError):
            continue
    return trials


def earlier_phase_running():
    names=('qualification.subnet_two_tank_v2.run','qualification.run_subnet_two_tank_v2_cv')
    for process in psutil.process_iter(['cmdline']):
        try:
            command=process.info['cmdline'] or []
            if '-m' in command and command[command.index('-m')+1] in names:
                return True
        except (psutil.NoSuchProcess,psutil.AccessDenied,IndexError):
            continue
    return False



def _require(condition, message):
    if not condition: raise ValueError(message)


def _read_json(path):
    def reject(value): raise ValueError('Nonstandard JSON number: '+value)
    with Path(path).open(encoding='utf-8') as stream:
        value=json.load(stream,parse_constant=reject)
    _require(isinstance(value,dict),'Expected a JSON object: '+str(path))
    return value


def validate_prior_selection(path, root):
    """Verify failed complete v2 selection using saved metadata/hashes only.

    This deliberately imports no model or evaluation code and opens no workbook.
    Exactly the declared nine completed trials must support the failed selection.
    """
    path=Path(path).resolve(); root=Path(root).resolve()
    selection=_read_json(path)
    _require(selection.get('schema_version')==1,'Unsupported prior selection schema')
    _require(selection.get('passed') is False,'Prior v2 selection must have failed')
    _require(selection.get('official_test_used_for_selection') is False,
             'Prior selection must exclude the official test')
    _require(selection.get('selected_seed') is None,'Failed prior selection cannot contain a selected seed')
    selector=root/'qualification/select_subnet_two_tank_v2.py'
    _require(selection.get('selection_helper_sha256')==digest(selector),
             'Prior v2 selector helper changed')
    previous_sources={name:value for name,value in source_hashes(root).items()
                      if name.startswith(('subnet_two_tank/','subnet_two_tank_v2/'))}
    _require(bool(previous_sources) and selection.get('sources')==previous_sources,
             'Prior v1/v2 source provenance changed')
    rows=selection.get('all_trials')
    _require(isinstance(rows,list) and len(rows)==9,'Prior selection requires exactly nine trials')
    seen={}
    for row in rows:
        _require(isinstance(row,dict),'Prior trial must be an object')
        seed,fold=row.get('seed'),row.get('fold')
        _require(type(seed) is int and type(fold) is int and seed in (0,1,2) and fold in (0,1,2),
                 'Prior trial has invalid seed/fold')
        _require((seed,fold) not in seen,'Prior selection contains duplicate seed/fold')
        _require(type(row.get('passed')) is bool,'Prior trial needs an explicit pass flag')
        directory=Path(row['run'])
        if not directory.is_absolute(): directory=path.parent/directory
        directory=directory.resolve()
        hashes=row.get('hashes')
        _require(isinstance(hashes,dict) and set(hashes)==set(PRIOR_FILES),
                 'Prior trial requires all eight artifact hashes')
        for name in PRIOR_FILES:
            _require(type(hashes[name]) is str and digest(directory/name)==hashes[name],
                     'Prior trial artifact changed: '+str(directory/name))
        manifest=_read_json(directory/'manifest.json')
        result=_read_json(directory/'result.json')
        report=_read_json(directory/'validation_report.json')
        _require(result.get('status')=='completed','Prior trial result is incomplete')
        _require(result.get('manifest_sha256')==hashes['manifest.json'],
                 'Prior trial result manifest hash differs')
        _require(result.get('checkpoint_sha256')==hashes['best.pt'],
                 'Prior trial result checkpoint hash differs')
        arguments=manifest.get('arguments',{})
        _require(arguments.get('seed')==seed and arguments.get('fold')==fold,
                 'Prior trial manifest seed/fold differs')
        _require(manifest.get('sources')==previous_sources,'Prior trial source provenance differs')
        _require(type(report.get('passed')) is bool and report['passed']==row['passed'],
                 'Prior trial pass flag differs from saved validation report')
        seen[seed,fold]=row
    _require(set(seen)=={(seed,fold) for seed in (0,1,2) for fold in (0,1,2)},
             'Prior selection does not cover all seed/fold combinations')
    candidates=selection.get('candidates')
    _require(isinstance(candidates,list) and len(candidates)==3,
             'Prior selection requires exactly three candidates')
    candidate_seeds=set()
    for candidate in candidates:
        _require(isinstance(candidate,dict),'Prior candidate must be an object')
        seed=candidate.get('seed')
        _require(type(seed) is int and seed in (0,1,2) and seed not in candidate_seeds,
                 'Prior candidates must be unique seeds zero, one and two')
        candidate_seeds.add(seed)
        _require(candidate.get('passed') is False,'Prior selection contains an eligible candidate')
        _require(not all(seen[seed,fold]['passed'] for fold in (0,1,2)),
                 'Prior candidate flag hides three passing folds')
    return {'path':str(path),'sha256':digest(path),'completed_trials':9,
            'candidates':3,'eligible_candidates':0,
            'selector_helper_sha256':digest(selector),'sources':previous_sources}


def run(args):
    root=Path(__file__).resolve().parents[1]
    prior=validate_prior_selection(args.prior_selection,root)
    if earlier_phase_running(): raise ValueError('Earlier v2 phase is live; do not run two phase queues concurrently')
    _require(type(args.maximum) is int and 1<=args.maximum<=3,'At most three training jobs are permitted')
    _require(math.isfinite(args.minimum_free_gib) and args.minimum_free_gib>=2.,'At least two GiB must be available before a start')
    reference=json.loads(Path(args.reference).read_text(encoding='utf-8'))
    if source_hashes(root)!=reference['sources']: raise ValueError('Reference source snapshot changed')
    queue=Path(args.output).resolve()
    jobs=[]
    for part in args.jobs.split(','):
        seed,fold=map(int,part.split(':'))
        if seed not in (0,1,2) or fold not in (0,1,2): raise ValueError('Invalid seed/fold')
        output=root/'data/subnet-two-tank/runs'/f'{args.prefix}-fold{fold}-seed{seed}'
        if output.exists(): raise FileExistsError('Never restart or overwrite an existing trial: '+str(output))
        command=[sys.executable,'-B','-m',MODULE,'fit','--fold',str(fold),'--seed',str(seed),'--output',str(output)]
        for option in OPTIONS:
            command.extend(['--'+option.replace('_','-'),str(reference['arguments'][option])])
        jobs.append({'seed':seed,'fold':fold,'output':str(output),'command':command})
    if len({j['output'] for j in jobs}) != len(jobs): raise ValueError('Duplicate jobs')
    queue.mkdir(parents=True,exist_ok=False)
    (queue/'manifest.json').write_text(json.dumps({'created_at':stamp(),'jobs':jobs,'reference_sha256':digest(args.reference),
        'sources':reference['sources'],'helper_sha256':digest(__file__),
        'prior_selection':prior['path'],'prior_selection_sha256':prior['sha256'],
        'prior_selection_validation':prior,'maximum_training_jobs':args.maximum,
        'minimum_available_gib_before_start':args.minimum_free_gib,'no_retries':True},indent=2),encoding='utf-8')
    active={}; completed=[]; pending=list(jobs); last_wait=None
    def log(value):
        with (queue/'events.jsonl').open('a',encoding='utf-8') as stream:
            stream.write(json.dumps({'timestamp':stamp(),**value})+'\n')
    while pending or active:
        if source_hashes(root)!=reference['sources']: raise ValueError('Source changed; refusing further starts')
        for pid,(process,job,stream) in list(active.items()):
            code=process.poll()
            if code is not None:
                stream.close(); completed.append({**job,'exit_code':code,'pid':pid})
                log({'event':'completed','pid':pid,'output':job['output'],'exit_code':code})
                del active[pid]
        live=live_trials(); free=psutil.virtual_memory().available/(1024**3)
        reason=None
        if pending:
            if earlier_phase_running(): reason='earlier_v2_phase'
            elif len(live)>=args.maximum: reason='cpu_slots'
            elif free<args.minimum_free_gib: reason='memory'
            # Check again immediately before Popen, after process/RAM inspection.
            if reason is None and earlier_phase_running(): reason='earlier_v2_phase'
        if pending and reason is None:
            job=pending.pop(0)
            if Path(job['output']).exists(): raise FileExistsError('Trial appeared; do not duplicate: '+job['output'])
            stream=(queue/f'fold{job["fold"]}-seed{job["seed"]}.console.log').open('x',encoding='utf-8')
            flags=getattr(subprocess,'CREATE_NO_WINDOW',0)
            process=subprocess.Popen(job['command'],cwd=root,stdout=stream,stderr=subprocess.STDOUT,creationflags=flags)
            active[process.pid]=(process,job,stream)
            log({'event':'started','pid':process.pid,'output':job['output'],'available_gib':free,'other_live_trials':live})
            last_wait=None
        elif pending:
            if reason!=last_wait:
                log({'event':'waiting','reason':reason,'available_gib':free,'live_trials':live,
                     'active_children_still_observed':list(active)}); last_wait=reason
        if pending or active: time.sleep(10)
    result={'completed_at':stamp(),'all_processes_terminal':True,'jobs':completed,
            'all_exit_zero':all(j['exit_code']==0 for j in completed),'model_accuracy_passed':None,
            'scope':'Process completion only; independent validation/selection still required'}
    (queue/'result.json').write_text(json.dumps(result,indent=2),encoding='utf-8')
    print(json.dumps(result,indent=2))


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--reference',required=True)
    p.add_argument('--prior-selection',required=True,help='Completed failed v2 selection; all nine trial artifacts are rechecked')
    p.add_argument('--output',required=True)
    p.add_argument('--prefix',default='v3-dev-01')
    p.add_argument('--jobs',default='0:0,0:1,0:2,1:0,1:1,1:2,2:0,2:1,2:2')
    p.add_argument('--maximum',type=int,default=3)
    p.add_argument('--minimum-free-gib',type=float,default=2.)
    run(p.parse_args())


if __name__=='__main__': main()