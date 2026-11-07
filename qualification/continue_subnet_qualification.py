"""Continue frozen development experiments; never open the official test.

Observe an existing queue without restarting it. Audit all nine v2 trials; only
an audited refusal permits the separate v3 comparison. Stop at a candidate ready
for full fitting, or at a recorded failure requiring another scientific choice.
This helper never integrates a model, touches Docker, or resumes migration.
"""
import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import time

import psutil

V2_MODULES=('qualification.run_subnet_two_tank_v2_cv','qualification.subnet_two_tank_v2.run')


def timestamp():
    return datetime.now(timezone.utc).isoformat()


def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def load(path):
    with Path(path).open(encoding='utf-8') as stream:
        return json.load(stream)


def require(condition, message):
    if not condition:
        raise ValueError(message)


def check_sources(root, expected):
    require(bool(expected), 'Missing frozen source map')
    for relative, expected_hash in expected.items():
        require(digest(root/'qualification'/relative)==expected_hash,
                'Frozen source changed: '+relative)


def matching_processes(modules):
    rows=[]
    for process in psutil.process_iter(['pid','create_time','cmdline']):
        try:
            info=process.info
            command=info['cmdline'] or []
            if '-m' in command and command[command.index('-m')+1] in modules:
                rows.append(info)
        except (psutil.AccessDenied,psutil.NoSuchProcess,IndexError):
            continue
    return rows


def observe_process(pid, created):
    try:
        process=psutil.Process(pid)
        return abs(process.create_time()-created)<.001 and process.is_running()
    except psutil.NoSuchProcess:
        return False


def validate_queue_result(path):
    result=load(Path(path)/'result.json')
    require(result.get('all_processes_terminal') is True, 'Queue is incomplete')
    require(result.get('all_exit_zero') is True, 'A declared training process failed')
    require(result.get('jobs') and all(row.get('exit_code')==0 for row in result['jobs']),
            'Queue did not finish every declared process successfully')
    return result


def validate_selection(path, returncode):
    require(returncode in (0,1), 'Selection helper failed with an unexpected exit code')
    result=load(path)
    require(type(result.get('passed')) is bool, 'Missing selection decision')
    require(returncode==(0 if result['passed'] else 1), 'Selection result/exit-code mismatch')
    trials=result.get('all_trials',[])
    require(len(trials)==9 and {(row['seed'],row['fold']) for row in trials}==
            {(seed,fold) for seed in (0,1,2) for fold in (0,1,2)},
            'Selection did not audit all nine unique trials')
    candidates=result.get('candidates',[])
    require(len(candidates)==3 and {row['seed'] for row in candidates}=={0,1,2},
            'Selection candidates are incomplete')
    require(result['passed']==any(row.get('passed') is True for row in candidates),
            'Selection decision contradicts candidate eligibility')
    require(result.get('official_test_used_for_selection') is False,
            'Official test was used to choose a development candidate')
    return result


def run(args):
    root=Path(__file__).resolve().parents[1]
    reference=load(args.v2_reference)
    candidate=load(args.v3_reference)
    check_sources(root,reference['sources'])
    check_sources(root,candidate['sources'])
    require(observe_process(args.watch_pid,args.watch_created_at),
            'The explicitly watched queue is not live; inspect state before creating a continuation')
    watched=psutil.Process(args.watch_pid).cmdline()
    require('-m' in watched and watched[watched.index('-m')+1]==V2_MODULES[0],
            'Watched process is not the declared v2 queue')
    require('--output' in watched and Path(watched[watched.index('--output')+1]).resolve()==Path(args.v2_queue).resolve(),
            'Watched queue output differs from the declared evidence directory')
    directory=Path(args.output).resolve()
    directory.mkdir(parents=True,exist_ok=False)
    def log(event, **values):
        row={'timestamp':timestamp(),'event':event,**values}
        with (directory/'events.jsonl').open('a',encoding='utf-8') as stream:
            stream.write(json.dumps(row,allow_nan=False)+'\n')
    def save(value):
        with (directory/'result.json').open('x',encoding='utf-8') as stream:
            json.dump(value,stream,indent=2,allow_nan=False)
    def child(module, arguments, label):
        check_sources(root,reference['sources'])
        check_sources(root,candidate['sources'])
        command=[sys.executable,'-B','-m',module,*arguments]
        with (directory/(label+'.console.log')).open('x',encoding='utf-8') as stream:
            process=subprocess.Popen(command,cwd=root,stdout=stream,stderr=subprocess.STDOUT,
                creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
            log('child_started',label=label,pid=process.pid,command=command,
                create_time=psutil.Process(process.pid).create_time())
            while process.poll() is None:
                time.sleep(5)
            code=process.returncode
        log('child_completed',label=label,pid=process.pid,exit_code=code)
        return code
    try:
        log('observing_existing_queue',pid=args.watch_pid,create_time=args.watch_created_at,
            command=watched,existing_queue=str(Path(args.v2_queue).resolve()),
            helper_sha256=digest(__file__),v3_reference_sha256=digest(args.v3_reference))
        previous=None
        while True:
            rows=matching_processes(V2_MODULES)
            state=tuple(sorted(row['pid'] for row in rows))
            if state!=previous:
                log('existing_phase_processes',processes=rows)
                previous=state
            if not rows:
                break
            check_sources(root,reference['sources'])
            time.sleep(10)
        validate_queue_result(args.v2_queue)
        log('existing_queue_terminal',queue_result_sha256=digest(Path(args.v2_queue)/'result.json'))
        v2_runs=[str(root/'data/subnet-two-tank/runs'/
            (f'v2-dev-03-fold{fold}-seed0' if seed==0 else f'v2-dev-03-recovery-fold{fold}-seed{seed}'))
            for seed in (0,1,2) for fold in (0,1,2)]
        selection=directory/'v2_selection.json'
        code=child('qualification.select_subnet_two_tank_v2',
                   ['--runs',*v2_runs,'--output',str(selection)],'v2-selection')
        selected=validate_selection(selection,code)
        if selected['passed']:
            save({'status':'candidate_ready_for_full_fit','family':'v2','selection':str(selection),
                  'selected_seed':selected['selected_seed'],'qualification_passed':False,
                  'migration_resumed':False})
            log('candidate_ready_for_full_fit',family='v2',selection=str(selection))
            return True
        log('v2_accuracy_refused',selection=str(selection),selection_sha256=digest(selection))
        queue=root/'data/subnet-two-tank/runs/v3-dev-01-cv-queue'
        require(not queue.exists(), 'Never restart or overwrite an existing v3 queue')
        code=child('qualification.run_subnet_two_tank_v3_cv',
            ['--reference',str(Path(args.v3_reference).resolve()),'--prior-selection',str(selection),
             '--output',str(queue),'--prefix','v3-dev-01','--maximum','3','--minimum-free-gib','2'],
            'v3-cv-queue')
        require(code==0, 'V3 queue failed; inspect its preserved evidence before any recovery')
        validate_queue_result(queue)
        runs=[str(root/'data/subnet-two-tank/runs'/f'v3-dev-01-fold{fold}-seed{seed}')
              for seed in (0,1,2) for fold in (0,1,2)]
        selection=directory/'v3_selection.json'
        code=child('qualification.select_subnet_two_tank_v3',
                   ['--runs',*runs,'--output',str(selection)],'v3-selection')
        selected=validate_selection(selection,code)
        save({'status':'candidate_ready_for_full_fit' if selected['passed'] else 'next_approach_required',
              'family':'v3','selection':str(selection),'qualification_passed':False,
              'migration_resumed':False})
        log('v3_selection_completed',passed=selected['passed'],selection=str(selection))
        return selected['passed']
    except Exception as error:
        log('stopped_without_retry',reason=type(error).__name__+': '+str(error))
        if not (directory/'result.json').exists():
            save({'status':'orchestration_failed','reason':type(error).__name__+': '+str(error),
                  'qualification_passed':False,'migration_resumed':False,'automatic_retry':False})
        raise


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--watch-pid',type=int,required=True)
    parser.add_argument('--watch-created-at',type=float,required=True)
    parser.add_argument('--v2-queue',required=True)
    parser.add_argument('--v2-reference',required=True)
    parser.add_argument('--v3-reference',required=True)
    parser.add_argument('--output',required=True)
    return 0 if run(parser.parse_args()) else 1


if __name__=='__main__':
    raise SystemExit(main())
