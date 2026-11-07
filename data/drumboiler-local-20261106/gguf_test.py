"""Repeat one frozen numerical case locally with the downloaded GGUF."""
import argparse
import ctypes
from ctypes import wintypes
from datetime import datetime, timezone
import json
from pathlib import Path
import subprocess
from unittest.mock import patch

import numerical_suite as s
import gguf_numerical_backend as b

ROOT=Path(__file__).resolve().parent
ORIGINAL_POPEN=subprocess.Popen

class LimitedServer(ORIGINAL_POPEN):
    def __init__(self,args,*a,**kw):
        super().__init__(args,*a,**kw)
        if Path(args[0]).name.lower()=='llama-server.exe' and '-m' in args:
            kernel=ctypes.WinDLL('kernel32',use_last_error=True)
            setter=kernel.SetProcessWorkingSetSizeEx
            setter.argtypes=[wintypes.HANDLE,ctypes.c_size_t,ctypes.c_size_t,wintypes.DWORD]
            setter.restype=wintypes.BOOL
            if not setter(int(self._handle),16*1024**2,3*1024**3,6):
                self.terminate();self.wait(timeout=20)
                raise ctypes.WinError(ctypes.get_last_error())

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--case-index',type=int,default=0,choices=range(16))
    args=parser.parse_args()
    plan=s.load(ROOT/'numerical-checks-gguf-01/cases.json')
    case=plan['independent'][args.case_index]
    manifest=s.load(ROOT/'gguf-manifest.json')
    assert s.sha(manifest['file'])==manifest['sha256'],'Downloaded model hash changed'
    directory=ROOT/'manual-gguf-tests'/datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%fZ')
    directory.mkdir(parents=True,exist_ok=False)
    settings=s.load(ROOT/'numerical-checks-gguf-01/settings.json')
    settings['startup_minimum_free_gib']=3.5
    settings['native_resident_cap_bytes']=3*1024**3
    s.dump(directory/'settings.json',settings)
    prompt=s.c.render_prompt(case['input'])
    s.dump(directory/'case.json',case)
    backend=None
    try:
        with patch.object(b.subprocess,'Popen',LimitedServer):
            backend=b.GGUFBackend(directory,settings)
        s.dump(directory/'environment.json',backend.environment)
        result=backend.generate(prompt,1,'manual_test',case['id'])
        score=s.numerical_score(case['input'],case['target'],result['response'])
        s.dump(directory/'result.json',{'case':case,'prompt':prompt,'outcome':result,'score':score})
        print(result['response'],flush=True)
        print('Numerical checks:',json.dumps({k:v for k,v in score.items() if isinstance(v,bool)}),flush=True)
        print(f"Prediction time: {result['generation_seconds']:.2f} seconds",flush=True)
    finally:
        if backend is not None:backend.close()
    print('Saved results:',directory,flush=True)

if __name__=='__main__':main()
