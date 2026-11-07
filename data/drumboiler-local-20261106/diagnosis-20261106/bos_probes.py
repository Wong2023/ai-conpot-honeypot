"""Controlled zero/one/two BOS comparison, separate from the frozen qualification."""
import ctypes
from ctypes import wintypes
import json
from pathlib import Path
import subprocess
import sys
import time
import urllib.request
from unittest.mock import patch

HERE=Path(__file__).resolve().parent
ROOT=HERE.parent
sys.path.insert(0,str(ROOT))
import numerical_suite as s
import gguf_numerical_backend as b
ORIGINAL_POPEN=subprocess.Popen

class LimitedServer(ORIGINAL_POPEN):
    def __init__(self,args,*a,**kw):
        super().__init__(args,*a,**kw)
        if Path(args[0]).name.lower()=='llama-server.exe' and '-m' in args:
            setter=ctypes.WinDLL('kernel32',use_last_error=True).SetProcessWorkingSetSizeEx
            setter.argtypes=[wintypes.HANDLE,ctypes.c_size_t,ctypes.c_size_t,wintypes.DWORD];setter.restype=wintypes.BOOL
            if not setter(int(self._handle),16*1024**2,2*1024**3,6):
                self.terminate();self.wait(timeout=20);raise ctypes.WinError(ctypes.get_last_error())

def main():
    directory=HERE/'bos-probes-01';directory.mkdir(exist_ok=False)
    training=s.load(HERE/'training-probe-cases.json')[0]
    prior=s.load(ROOT/'numerical-checks-gguf-01/attempts/001.json')
    cases=[{'name':'training_start','input':training['input'],'target':training['target']},
           {'name':'validation_start','input':prior['input'],'target':prior['reference_target']}]
    settings=s.load(ROOT/'numerical-checks-gguf-01/settings.json');settings.update(startup_minimum_free_gib=2.75,native_resident_cap_bytes=2*1024**3)
    s.dump(directory/'settings.json',settings);s.dump(directory/'cases.json',cases)
    paths=[Path(__file__),ROOT/'gguf_numerical_backend.py',ROOT/'numerical_suite.py',s.HANDOFF/'drumboiler_contract.py',s.HANDOFF/'controller_audit.py',
           s.ADAPTER/'tokenizer.json',Path(s.load(ROOT/'gguf-manifest.json')['file']),directory/'settings.json',directory/'cases.json']
    s.dump(directory/'sources.json',{str(p.resolve()):s.sha(p) for p in paths})
    backend=None;records=[]
    try:
        with patch.object(b.subprocess,'Popen',LimitedServer):backend=b.GGUFBackend(directory,settings)
        s.dump(directory/'environment.json',backend.environment)
        for case in cases:
            prompt=s.c.render_prompt(case['input']);base_ids=backend.tokenizer.encode(prompt,add_special_tokens=True).ids
            assert base_ids[0]==128000 and base_ids.count(128000)==1
            for count in [1,0,2]:
                n=len(records)+1;ids=[128000]*count+base_ids[1:]
                backend.stage=case['name']+f' BOS={count}'
                payload=s.load(ROOT/'numerical-checks-gguf-01/request-001.json')
                payload.update(prompt=ids,stream=True,return_progress=False,return_tokens=True,cache_prompt=False)
                s.dump(directory/f'request-{n:03}.json',payload)
                started=time.perf_counter();text=[];generated=[];final=None;reason=None
                req=urllib.request.Request(backend.url+'/completion',data=json.dumps(payload).encode(),headers={'Content-Type':'application/json'})
                with (directory/f'events-{n:03}.jsonl').open('w',encoding='utf-8') as events,backend.opener.open(req,timeout=None) as response:
                    for line in response:
                        if not line.startswith(b'data: '):continue
                        if line.strip()==b'data: [DONE]':break
                        item=json.loads(line[6:]);events.write(json.dumps(item)+'\n');events.flush()
                        assert 'error' not in item and 'prompt_progress' not in item
                        text.append(item.get('content',''));generated.extend(item.get('tokens',[]))
                        if item.get('stop'):final=item
                        if backend.low_memory:reason='low available memory';break
                raw=''.join(text)
                assert backend.tokenizer.decode(generated,skip_special_tokens=True)==raw
                assert final is not None and final['tokens_evaluated']==len(ids) and not final.get('truncated',False)
                record={'case':case,'bos_count':count,'prompt':prompt,'prompt_ids':ids,'generated_ids':generated,'response':raw,
                        'generation_seconds':time.perf_counter()-started,'final':final,'resource_stop':reason,
                        'score':s.numerical_score(case['input'],case['target'],raw)}
                records.append(record);s.dump(directory/'records.json',records)
                print('BOS_PROBE_DONE',case['name'],count,json.dumps({k:v for k,v in record['score'].items() if isinstance(v,bool)}),flush=True)
                if reason:raise RuntimeError(reason)
        s.dump(directory/'status.json',{'state':'completed','calls':len(records),'heldout_accessed':False})
    finally:
        if backend is not None:backend.close()
        s.verify_sources(directory)

if __name__=='__main__':main()
