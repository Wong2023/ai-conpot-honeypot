"""Resource-only launch adjustment for the unchanged diagnostic case plan."""
import argparse
import ctypes
from ctypes import wintypes
from pathlib import Path
import sys
import subprocess

HERE=Path(__file__).resolve().parent
sys.path.insert(0,str(HERE))
import run_probes as p
s=p.s
ORIGINAL_POPEN=subprocess.Popen

class LimitedServer(ORIGINAL_POPEN):
    def __init__(self,args,*a,**kw):
        super().__init__(args,*a,**kw)
        if Path(args[0]).name.lower()=='llama-server.exe' and '-m' in args:
            setter=ctypes.WinDLL('kernel32',use_last_error=True).SetProcessWorkingSetSizeEx
            setter.argtypes=[wintypes.HANDLE,ctypes.c_size_t,ctypes.c_size_t,wintypes.DWORD];setter.restype=wintypes.BOOL
            if not setter(int(self._handle),16*1024**2,5*1024**3//2,6):
                self.terminate();self.wait(timeout=20);raise ctypes.WinError(ctypes.get_last_error())

def prepare(directory):
    p.prepare(directory)
    settings=s.load(directory/'settings.json')
    settings.update(startup_minimum_free_gib=3.0,native_resident_cap_bytes=5*1024**3//2)
    s.dump(directory/'settings.json',settings)
    s.dump(directory/'resource-policy.json',{'reason':'Available RAM below earlier 3.5 GiB startup allowance; prior diagnostic attempt made zero predictions',
           'cap_bytes':5*1024**3//2,'changed_math':False,'changed_weights':False,'changed_prompts':False,'other_applications_changed':False})
    manifest=s.load(directory/'sources.json')
    for path in [Path(__file__),directory/'settings.json',directory/'resource-policy.json']:
        manifest[str(path.resolve())]=s.sha(path)
    s.dump(directory/'sources.json',manifest)

if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('action',choices=['prepare','run','audit']);parser.add_argument('directory',type=Path)
    a=parser.parse_args();p.LimitedServer=LimitedServer
    {'prepare':prepare,'run':p.run,'audit':p.audit}[a.action](a.directory.resolve())
