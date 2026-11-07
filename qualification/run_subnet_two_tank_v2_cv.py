"""Run each declared development trial once, with bounded laptop resources."""
import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import time

import psutil

MODULE='qualification.subnet_two_tank_v2.run'
OPTIONS=('training','history','stages','lr','batch','val_interval','patience','min_updates','max_seconds','grad_norm')


def stamp(): return datetime.now(timezone.utc).isoformat()


def digest(path): return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def source_hashes(root):
    paths=list((root/'qualification/subnet_two_tank').glob('*.py'))+list((root/'qualification/subnet_two_tank_v2').glob('*.py'))
    return {p.relative_to(root/'qualification').as_posix():digest(p) for p in sorted(paths) if not p.name.startswith('test_')}


def live_trials():
    trials={}
    for process in psutil.process_iter(['pid','name','cmdline']):
        try:
            info=process.info; command=info['cmdline'] or []
            if not (info['name'] or '').lower().startswith('python'): continue
            if '-m' not in command or command[command.index('-m')+1] != MODULE or '--output' not in command: continue
            output=command[command.index('--output')+1]
            trials.setdefault(output,[]).append(info['pid'])
        except (psutil.NoSuchProcess,psutil.AccessDenied,IndexError):
            continue
    return trials


def run(args):
    root=Path(__file__).resolve().parents[1]
    reference=json.loads(Path(args.reference).read_text(encoding='utf-8'))
    if source_hashes(root)!=reference['sources']: raise ValueError('Reference source snapshot changed')
    queue=Path(args.output).resolve(); queue.mkdir(parents=True,exist_ok=False)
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
    (queue/'manifest.json').write_text(json.dumps({'created_at':stamp(),'jobs':jobs,'reference_sha256':digest(args.reference),
        'sources':reference['sources'],'helper_sha256':digest(__file__),'maximum_training_jobs':args.maximum,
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
        if pending and len(live)<args.maximum and free>=args.minimum_free_gib:
            job=pending.pop(0)
            if Path(job['output']).exists(): raise FileExistsError('Trial appeared; do not duplicate: '+job['output'])
            stream=(queue/f'fold{job["fold"]}-seed{job["seed"]}.console.log').open('x',encoding='utf-8')
            flags=getattr(subprocess,'CREATE_NO_WINDOW',0)
            process=subprocess.Popen(job['command'],cwd=root,stdout=stream,stderr=subprocess.STDOUT,creationflags=flags)
            active[process.pid]=(process,job,stream)
            log({'event':'started','pid':process.pid,'output':job['output'],'available_gib':free,'other_live_trials':live})
            last_wait=None
        elif pending:
            reason='cpu_slots' if len(live)>=args.maximum else 'memory'
            if reason!=last_wait:
                log({'event':'waiting','reason':reason,'available_gib':free,'live_trials':live}); last_wait=reason
        if pending or active: time.sleep(10)
    result={'completed_at':stamp(),'all_processes_terminal':True,'jobs':completed,
            'all_exit_zero':all(j['exit_code']==0 for j in completed),'model_accuracy_passed':None,
            'scope':'Process completion only; independent validation/selection still required'}
    (queue/'result.json').write_text(json.dumps(result,indent=2),encoding='utf-8')
    print(json.dumps(result,indent=2))


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--reference',required=True)
    p.add_argument('--output',required=True)
    p.add_argument('--prefix',default='v2-dev-03')
    p.add_argument('--jobs',default='1:0,1:1,1:2,2:0,2:1,2:2')
    p.add_argument('--maximum',type=int,default=3)
    p.add_argument('--minimum-free-gib',type=float,default=2.)
    run(p.parse_args())


if __name__=='__main__': main()