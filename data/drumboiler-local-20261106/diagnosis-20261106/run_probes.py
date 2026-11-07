"""Separately labeled diagnostic probes; no training or heldout access."""
import argparse
import copy
import json
import math
from pathlib import Path
import sys
from unittest.mock import patch

HERE=Path(__file__).resolve().parent
ROOT=HERE.parent
sys.path.insert(0,str(ROOT))
import numerical_suite as s
import gguf_numerical_backend as b
from gguf_test import LimitedServer

def score(case,response):
    result={'full_target_available':case.get('target') is not None}
    if result['full_target_available']:result['frozen_numerical_score']=s.numerical_score(case['input'],case['target'],response)
    expected=s.expected_control(case['input'])
    result['expected_controller']=expected
    try:
        parsed=json.loads(response)
        s.c.validate_result(case['input'],parsed)
        result['contract_valid']=True
    except Exception as exc:
        result['contract_valid']=False;result['contract_error']=str(exc)
        try:parsed=json.loads(response)
        except Exception:return result
    for section,target in [('commands',expected['commands']),('previous_error',expected['controller_memory']['previous_error']),('integral',expected['controller_memory']['integral'])]:
        values=parsed.get('commands',{}) if section=='commands' else parsed.get('controller_memory',{}).get(section,{})
        result[section+'_absolute_error']={k:abs(values[k]-v) for k,v in target.items()
            if k in values and isinstance(values[k],(int,float)) and not isinstance(values[k],bool) and math.isfinite(values[k])}
    return result

def prepare(directory):
    directory.mkdir(exist_ok=False)
    cases=s.load(HERE/'training-probe-cases.json')
    first=s.load(ROOT/'numerical-checks-gguf-01/attempts/001.json')
    req=copy.deepcopy(first['input'])
    req['setpoints']['pressure_bar']=req['reported_start']['pressure_bar']
    cases.append({'name':'diagnostic_pressure_setpoint_equals_reported','input':req,'target':None,
                  'meaning':'Change current pressure setpoint only; expected current heat error is zero; no physical-endpoint oracle'})
    req=copy.deepcopy(first['input'])
    req['controller_memory']['previous_error']['heat_MW']=s.expected_control(req)['controller_memory']['previous_error']['heat_MW']
    cases.append({'name':'diagnostic_previous_heat_error_changed','input':req,'target':None,
                  'meaning':'Change only prior heat error memory; current reported error must stay unchanged; no physical-endpoint oracle'})
    prior=s.load(ROOT/'numerical-checks-gguf-01/attempts/008.json')
    req=copy.deepcopy(prior['input'])
    req['overrides'].pop('pressure_bar');req['reported_start']['pressure_bar']=req['actual_start']['pressure_bar']
    cases.append({'name':'diagnostic_pressure_spoof_removed','input':req,'target':None,
                  'meaning':'Remove pressure reporting override, keeping its other inputs; recompute controller only'})
    for c in cases:s.c.validate_input(c['input'])
    s.dump(directory/'cases.json',cases)
    settings=s.load(ROOT/'numerical-checks-gguf-01/settings.json')
    settings.update(startup_minimum_free_gib=3.5,purpose='Diagnostic training-row regeneration and input-dependence probes; not blind qualification',
                    native_resident_cap_bytes=3*1024**3,heldout_accessed=False)
    s.dump(directory/'settings.json',settings)
    paths=[Path(__file__),HERE/'audit_dataset.py',HERE/'training-probe-cases.json',ROOT/'gguf_numerical_backend.py',ROOT/'gguf_test.py',ROOT/'numerical_suite.py',
           s.HANDOFF/'drumboiler_contract.py',s.HANDOFF/'controller_audit.py',s.HANDOFF/'train.csv',s.HANDOFF/'train.jsonl',s.ADAPTER/'tokenizer.json',
           Path(s.load(ROOT/'gguf-manifest.json')['file']),directory/'cases.json',directory/'settings.json']
    s.dump(directory/'sources.json',{str(p.resolve()):s.sha(p) for p in paths})
    print('PROBES_PREPARED',len(cases),flush=True)

def run(directory):
    s.verify_sources(directory)
    assert not (directory/'launch.json').exists()
    s.dump(directory/'launch.json',{'state':'started'})
    cases=s.load(directory/'cases.json');settings=s.load(directory/'settings.json')
    records=[];backend=None
    try:
        with patch.object(b.subprocess,'Popen',LimitedServer):backend=b.GGUFBackend(directory,settings)
        s.dump(directory/'environment.json',backend.environment)
        for n,case in enumerate(cases,1):
            prompt=s.c.render_prompt(case['input'])
            outcome=backend.generate(prompt,n,'diagnostic',case['name'])
            record={'case':case,'prompt':prompt,'outcome':outcome,'score':score(case,outcome['response'])}
            records.append(record);s.dump(directory/'records.json',records)
            print('PROBE_DONE',n,case['name'],json.dumps({'joint':record['score'].get('frozen_numerical_score',{}).get('pass'),
                'contract':record['score']['contract_valid'],'command_errors':record['score'].get('commands_absolute_error'),
                'previous_error_errors':record['score'].get('previous_error_absolute_error')}),flush=True)
            if outcome.get('resource_stop'):raise RuntimeError(outcome['resource_stop'])
    finally:
        if backend is not None:backend.close()
        s.verify_sources(directory)
    s.dump(directory/'status.json',{'state':'completed','calls':len(records)})

def audit(directory):
    from tokenizers import Tokenizer
    tok=Tokenizer.from_file(str(s.ADAPTER/'tokenizer.json'))
    s.verify_sources(directory)
    cases=s.load(directory/'cases.json');records=s.load(directory/'records.json')
    assert len(cases)==len(records)==9
    for c,r in zip(cases,records,strict=True):
        assert r['case']==c and r['prompt']==s.c.render_prompt(c['input'])
        assert r['outcome']['prompt_ids']==tok.encode(r['prompt'],add_special_tokens=True).ids
        assert r['outcome']['response']==tok.decode(r['outcome']['generated_ids'],skip_special_tokens=True)
        assert r['score']==score(c,r['outcome']['response'])
    s.dump(directory/'audit.json',{'verified':True,'records':len(records),'heldout_accessed':False,'control_only_counterfactuals':3,'training_examples':6})
    print('PROBE_AUDIT_PASSED',len(records))

if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('action',choices=['prepare','run','audit']);p.add_argument('directory',type=Path)
    a=p.parse_args();{'prepare':prepare,'run':run,'audit':audit}[a.action](a.directory.resolve())
