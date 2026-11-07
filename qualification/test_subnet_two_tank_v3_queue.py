"""The CV queue must count jobs rather than launchers and never restart evidence."""
from types import SimpleNamespace
import json
from pathlib import Path
import pytest
from qualification import run_subnet_two_tank_v3_cv as queue


def test_launcher_and_worker_count_as_one_training_job(monkeypatch):
    def process(pid,output):
        return SimpleNamespace(info={'pid':pid,'name':'python.exe','cmdline':['python','-m',queue.MODULE,'fit','--output',output]})
    monkeypatch.setattr(queue.psutil,'process_iter',lambda fields:[process(1,'same'),process(2,'same'),process(3,'other')])
    assert queue.live_trials()=={'same':[1,2],'other':[3]}


def test_other_python_work_does_not_count_as_training(monkeypatch):
    process=SimpleNamespace(info={'pid':1,'name':'python.exe','cmdline':['python','-m','unrelated','--output','something']})
    monkeypatch.setattr(queue.psutil,'process_iter',lambda fields:[process])
    assert queue.live_trials()=={}


def test_existing_trial_refused_before_any_process_starts(monkeypatch,tmp_path):
    root=tmp_path/'repo'; script=root/'qualification/queue.py'; script.parent.mkdir(parents=True); script.write_text('fixture')
    monkeypatch.setattr(queue,'__file__',str(script))
    monkeypatch.setattr(queue,'earlier_phase_running',lambda:False)
    monkeypatch.setattr(queue,'source_hashes',lambda path:{})
    target=root/'data/subnet-two-tank/runs/example-fold0-seed1'; target.mkdir(parents=True)
    reference=tmp_path/'reference.json'; reference.write_text(json.dumps({'sources':{},'arguments':{}}))
    def forbidden(*args,**kwargs): raise AssertionError('No process may be started')
    monkeypatch.setattr(queue.subprocess,'Popen',forbidden)
    monkeypatch.setattr(queue,'validate_prior_selection',lambda path,root:{'path':'synthetic','sha256':'synthetic'})
    args=SimpleNamespace(prior_selection='synthetic',reference=str(reference),output=str(tmp_path/'queue'),jobs='1:0',prefix='example',maximum=3,minimum_free_gib=2.)
    with pytest.raises(FileExistsError,match='Never restart'):
        queue.run(args)

def test_live_earlier_phase_refused_after_prior_validation_before_output_access(monkeypatch):
    seen=[]
    monkeypatch.setattr(queue,'validate_prior_selection',lambda path,root:seen.append(path) or {})
    monkeypatch.setattr(queue,'earlier_phase_running',lambda:True)
    with pytest.raises(ValueError,match='Earlier v2 phase'):
        queue.run(SimpleNamespace(prior_selection='synthetic'))
    assert seen==['synthetic']


def test_both_training_families_count_toward_resource_limit(monkeypatch):
    rows=[SimpleNamespace(info={'pid':i,'name':'python.exe','cmdline':['python','-m',module,'fit','--output',module]})
          for i,module in enumerate(queue.TRAINING_MODULES)]
    monkeypatch.setattr(queue.psutil,'process_iter',lambda fields:rows)
    assert len(queue.live_trials())==2


def prior_fixture(tmp_path, monkeypatch):
    """Nine artificial metadata/artifact sets; no real checkpoint or workbook."""
    root=tmp_path/'repo'; script=root/'qualification/run_subnet_two_tank_v3_cv.py'
    script.parent.mkdir(parents=True); script.write_text('Synthetic queue helper')
    selector=script.with_name('select_subnet_two_tank_v2.py')
    selector.write_text('Synthetic selector helper')
    previous={'subnet_two_tank/source.py':'a'*64,'subnet_two_tank_v2/source.py':'b'*64}
    current={**previous,'subnet_two_tank_v3/source.py':'c'*64}
    monkeypatch.setattr(queue,'__file__',str(script))
    monkeypatch.setattr(queue,'source_hashes',lambda path:dict(current))
    rows=[]
    for seed in (0,1,2):
        for fold in (0,1,2):
            directory=root/f'old-seed{seed}-fold{fold}'; directory.mkdir()
            manifest={'sources':previous,'arguments':{'seed':seed,'fold':fold}}
            (directory/'manifest.json').write_text(json.dumps(manifest))
            for name in queue.PRIOR_FILES:
                if name not in ('manifest.json','result.json','validation_report.json'):
                    (directory/name).write_bytes(('Synthetic '+name).encode())
            (directory/'validation_report.json').write_text(json.dumps({'passed':fold==0}))
            result={'status':'completed','manifest_sha256':queue.digest(directory/'manifest.json'),
                    'checkpoint_sha256':queue.digest(directory/'best.pt')}
            (directory/'result.json').write_text(json.dumps(result))
            rows.append({'run':str(directory),'seed':seed,'fold':fold,'passed':fold==0,
                         'hashes':{name:queue.digest(directory/name) for name in queue.PRIOR_FILES}})
    selection={'schema_version':1,'passed':False,'official_test_used_for_selection':False,
               'selection_helper_sha256':queue.digest(selector),'sources':previous,
               'all_trials':rows,'candidates':[{'seed':seed,'passed':False} for seed in (0,1,2)]}
    prior=tmp_path/'prior-selection.json'; prior.write_text(json.dumps(selection))
    reference=tmp_path/'reference.json'
    arguments={name:'unused' for name in queue.OPTIONS}
    reference.write_text(json.dumps({'sources':current,'arguments':arguments}))
    args=SimpleNamespace(prior_selection=str(prior),reference=str(reference),
                         output=str(tmp_path/'queue'),jobs='0:0,0:1',prefix='new',
                         maximum=3,minimum_free_gib=2.)
    return SimpleNamespace(root=root,script=script,selector=selector,current=current,
                           previous=previous,selection=selection,prior=prior,args=args)


def test_complete_failed_prior_selection_verifies_all_nine_trials(tmp_path,monkeypatch):
    fixture=prior_fixture(tmp_path,monkeypatch)
    proof=queue.validate_prior_selection(fixture.prior,fixture.root)
    assert proof['completed_trials']==9
    assert proof['candidates']==3
    assert proof['eligible_candidates']==0
    assert proof['sha256']==queue.digest(fixture.prior)
    assert proof['sources']==fixture.previous
    assert not Path(fixture.args.output).exists()


@pytest.mark.parametrize('case',('passed','missing_trial','duplicate_trial','missing_candidate',
                                 'eligible_candidate','changed_sources','changed_selector',
                                 'missing_artifact_hash'))
def test_invalid_or_forged_prior_selection_refused_before_queue_mutation(tmp_path,monkeypatch,case):
    fixture=prior_fixture(tmp_path,monkeypatch)
    selection=fixture.selection
    if case=='passed': selection['passed']=True
    elif case=='missing_trial': selection['all_trials'].pop()
    elif case=='duplicate_trial': selection['all_trials'][-1]=selection['all_trials'][0]
    elif case=='missing_candidate': selection['candidates'].pop()
    elif case=='eligible_candidate': selection['candidates'][0]['passed']=True
    elif case=='changed_sources': selection['sources']={}
    elif case=='changed_selector': selection['selection_helper_sha256']='forged'
    else: selection['all_trials'][0]['hashes'].pop('training.jsonl')
    fixture.prior.write_text(json.dumps(selection))
    def forbidden(*args,**kwargs): raise AssertionError('No child may start')
    monkeypatch.setattr(queue.subprocess,'Popen',forbidden)
    with pytest.raises(ValueError): queue.run(fixture.args)
    assert not Path(fixture.args.output).exists()


def test_changed_prior_artifact_and_incomplete_result_are_refused(tmp_path,monkeypatch):
    fixture=prior_fixture(tmp_path,monkeypatch)
    row=fixture.selection['all_trials'][0]
    directory=Path(row['run'])
    (directory/'best.pt').write_bytes(b'Changed synthetic checkpoint')
    with pytest.raises(ValueError,match='artifact changed'):
        queue.validate_prior_selection(fixture.prior,fixture.root)
    row['hashes']['best.pt']=queue.digest(directory/'best.pt')
    result=json.loads((directory/'result.json').read_text())
    result.update(status='failed',checkpoint_sha256=row['hashes']['best.pt'])
    (directory/'result.json').write_text(json.dumps(result))
    row['hashes']['result.json']=queue.digest(directory/'result.json')
    fixture.prior.write_text(json.dumps(fixture.selection))
    with pytest.raises(ValueError,match='result is incomplete'):
        queue.validate_prior_selection(fixture.prior,fixture.root)


def test_false_candidate_cannot_hide_three_passing_folds(tmp_path,monkeypatch):
    fixture=prior_fixture(tmp_path,monkeypatch)
    for row in fixture.selection['all_trials']:
        if row['seed']!=0: continue
        row['passed']=True
        path=Path(row['run'])/'validation_report.json'
        path.write_text(json.dumps({'passed':True}))
        row['hashes']['validation_report.json']=queue.digest(path)
    fixture.prior.write_text(json.dumps(fixture.selection))
    with pytest.raises(ValueError,match='hides three passing folds'):
        queue.validate_prior_selection(fixture.prior,fixture.root)


def test_late_v2_phase_pauses_new_starts_and_keeps_observing_children(tmp_path,monkeypatch,capsys):
    fixture=prior_fixture(tmp_path,monkeypatch)
    phase={'v2':False,'sleeps':0}; started=[]; observed=[]
    monkeypatch.setattr(queue,'earlier_phase_running',lambda:phase['v2'])
    monkeypatch.setattr(queue,'live_trials',lambda:{})
    monkeypatch.setattr(queue.psutil,'virtual_memory',lambda:SimpleNamespace(available=3*1024**3))
    class Child:
        def __init__(self,pid): self.pid=pid; self.polls=0
        def poll(self):
            self.polls+=1; observed.append((self.pid,phase['v2']))
            return None if self.pid==101 and self.polls==1 else 0
    def popen(command,**kwargs):
        assert phase['v2'] is False,'No process starts during the external v2 phase'
        child=Child(101+len(started)); started.append(child)
        if len(started)==1: phase['v2']=True
        return child
    def sleep(seconds):
        phase['sleeps']+=1
        if phase['sleeps']>=3: phase['v2']=False
        assert phase['sleeps']<10,'Queue should finish its artificial children'
    monkeypatch.setattr(queue.subprocess,'Popen',popen)
    monkeypatch.setattr(queue.time,'sleep',sleep)
    queue.run(fixture.args)
    capsys.readouterr()
    output=Path(fixture.args.output)
    events=[json.loads(line) for line in (output/'events.jsonl').read_text().splitlines()]
    waiting=[row for row in events if row['event']=='waiting' and row['reason']=='earlier_v2_phase']
    assert waiting and waiting[0]['active_children_still_observed']==[101]
    assert (101,True) in observed
    assert len(started)==2
    completed=json.loads((output/'result.json').read_text())
    assert completed['all_processes_terminal'] and completed['all_exit_zero']
    manifest=json.loads((output/'manifest.json').read_text())
    assert manifest['prior_selection_sha256']==queue.digest(fixture.prior)
    assert manifest['prior_selection_validation']['completed_trials']==9
    assert manifest['maximum_training_jobs']==3
    assert manifest['minimum_available_gib_before_start']==2.
