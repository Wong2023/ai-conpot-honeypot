"""The CV queue must count jobs rather than launchers and never restart evidence."""
from types import SimpleNamespace
import json
from pathlib import Path
import pytest
from qualification import run_subnet_two_tank_v2_cv as queue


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
    monkeypatch.setattr(queue,'source_hashes',lambda path:{})
    target=root/'data/subnet-two-tank/runs/example-fold0-seed1'; target.mkdir(parents=True)
    reference=tmp_path/'reference.json'; reference.write_text(json.dumps({'sources':{},'arguments':{}}))
    def forbidden(*args,**kwargs): raise AssertionError('No process may be started')
    monkeypatch.setattr(queue.subprocess,'Popen',forbidden)
    args=SimpleNamespace(reference=str(reference),output=str(tmp_path/'queue'),jobs='1:0',prefix='example',maximum=3,minimum_free_gib=2.)
    with pytest.raises(FileExistsError,match='Never restart'):
        queue.run(args)