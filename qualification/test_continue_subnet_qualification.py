"""Synthetic transition guards; no model fitting or real workbook access."""
import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from qualification import continue_subnet_qualification as runner


def selection(passed=False):
    return {'passed':passed,'official_test_used_for_selection':False,
            'all_trials':[{'seed':seed,'fold':fold} for seed in (0,1,2) for fold in (0,1,2)],
            'candidates':[{'seed':seed,'passed':passed and seed==0} for seed in (0,1,2)]}


def test_audited_refusal_is_distinct_from_execution_error(tmp_path):
    path=tmp_path/'selection.json'
    path.write_text(json.dumps(selection(False)))
    assert runner.validate_selection(path,1)['passed'] is False
    with pytest.raises(ValueError,match='exit-code mismatch'):
        runner.validate_selection(path,0)
    with pytest.raises(ValueError,match='unexpected exit code'):
        runner.validate_selection(path,2)


def test_eligible_selection_has_consistent_exit_code(tmp_path):
    path=tmp_path/'selection.json'
    path.write_text(json.dumps(selection(True)))
    assert runner.validate_selection(path,0)['passed'] is True


@pytest.mark.parametrize('corruption',('missing_trial','duplicate_trial','missing_seed','test_used','contradiction'))
def test_incomplete_or_contradictory_selection_cannot_advance(tmp_path,corruption):
    value=selection(False)
    if corruption=='missing_trial': value['all_trials'].pop()
    elif corruption=='duplicate_trial': value['all_trials'][-1]=value['all_trials'][0]
    elif corruption=='missing_seed': value['candidates'].pop()
    elif corruption=='test_used': value['official_test_used_for_selection']=True
    elif corruption=='contradiction': value['candidates'][0]['passed']=True
    path=tmp_path/'selection.json';path.write_text(json.dumps(value))
    with pytest.raises(ValueError):runner.validate_selection(path,1)


def test_partial_queue_is_not_training_completion(tmp_path):
    path=tmp_path/'result.json'
    path.write_text(json.dumps({'all_processes_terminal':True,'all_exit_zero':True,
                               'jobs':[{'exit_code':1}]}))
    with pytest.raises(ValueError,match='every declared process'):
        runner.validate_queue_result(tmp_path)


def test_missing_watch_process_refused_without_output_creation(monkeypatch,tmp_path):
    reference=tmp_path/'reference.json';reference.write_text(json.dumps({'sources':{'fixture':'hash'}}))
    monkeypatch.setattr(runner,'check_sources',lambda root,expected:None)
    monkeypatch.setattr(runner,'observe_process',lambda pid,created:False)
    args=SimpleNamespace(v2_reference=str(reference),v3_reference=str(reference),watch_pid=1,
                         watch_created_at=0.,output=str(tmp_path/'must-not-exist'))
    with pytest.raises(ValueError,match='not live'):
        runner.run(args)
    assert not (tmp_path/'must-not-exist').exists()


def flow_fixture(monkeypatch,tmp_path,v2_passed,*,omit_selection=False):
    root=tmp_path/'repo';script=root/'qualification/continue_subnet_qualification.py'
    script.parent.mkdir(parents=True);script.write_text('fixture')
    monkeypatch.setattr(runner,'__file__',str(script))
    monkeypatch.setattr(runner,'check_sources',lambda root,expected:None)
    monkeypatch.setattr(runner,'observe_process',lambda pid,created:True)
    monkeypatch.setattr(runner,'matching_processes',lambda modules:[])
    reference=tmp_path/'reference.json';reference.write_text(json.dumps({'sources':{'fixture':'hash'}}))
    prior=tmp_path/'prior-queue';prior.mkdir()
    (prior/'result.json').write_text(json.dumps({'all_processes_terminal':True,'all_exit_zero':True,
                                              'jobs':[{'exit_code':0}]}))
    command=['python','-m',runner.V2_MODULES[0],'--output',str(prior)]
    monkeypatch.setattr(runner.psutil,'Process',lambda pid:SimpleNamespace(cmdline=lambda:command,create_time=lambda:1.))
    calls=[]
    class FakeProcess:
        pid=100
        def __init__(self,argv,**kwargs):
            module=argv[argv.index('-m')+1];calls.append(module)
            output=Path(argv[argv.index('--output')+1])
            if 'select_subnet' in module:
                passed=v2_passed if module.endswith('_v2') else False
                value=selection(passed)
                if passed:value['selected_seed']=0
                if not omit_selection:output.write_text(json.dumps(value))
                self.returncode=0 if passed else 1
            else:
                assert module=='qualification.run_subnet_two_tank_v3_cv'
                assert '--prior-selection' in argv
                output.mkdir(parents=True,exist_ok=False)
                (output/'result.json').write_text(json.dumps({'all_processes_terminal':True,
                    'all_exit_zero':True,'jobs':[{'exit_code':0}]}))
                self.returncode=0
        def poll(self):return self.returncode
    monkeypatch.setattr(runner.subprocess,'Popen',FakeProcess)
    args=SimpleNamespace(v2_reference=str(reference),v3_reference=str(reference),watch_pid=1,
                         watch_created_at=1.,v2_queue=str(prior),output=str(tmp_path/'continuation'))
    return args,calls


def test_flow_stops_before_new_training_if_v2_has_eligible_seed(monkeypatch,tmp_path):
    args,calls=flow_fixture(monkeypatch,tmp_path,True)
    assert runner.run(args) is True
    assert calls==['qualification.select_subnet_two_tank_v2']
    result=json.loads((Path(args.output)/'result.json').read_text())
    assert result['status']=='candidate_ready_for_full_fit'
    assert result['qualification_passed'] is False and result['migration_resumed'] is False


def test_flow_advances_once_only_after_audited_v2_refusal(monkeypatch,tmp_path):
    args,calls=flow_fixture(monkeypatch,tmp_path,False)
    assert runner.run(args) is False
    assert calls==['qualification.select_subnet_two_tank_v2',
                   'qualification.run_subnet_two_tank_v3_cv','qualification.select_subnet_two_tank_v3']
    result=json.loads((Path(args.output)/'result.json').read_text())
    assert result['status']=='next_approach_required'
    assert result['qualification_passed'] is False and result['migration_resumed'] is False


def test_failed_selector_without_output_stops_without_training_or_retry(monkeypatch,tmp_path):
    args,calls=flow_fixture(monkeypatch,tmp_path,False,omit_selection=True)
    with pytest.raises(FileNotFoundError):runner.run(args)
    assert calls==['qualification.select_subnet_two_tank_v2']
    result=json.loads((Path(args.output)/'result.json').read_text())
    assert result['status']=='orchestration_failed' and result['automatic_retry'] is False
