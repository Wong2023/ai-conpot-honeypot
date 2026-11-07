"""Limit resident pages of this study's own verified native server only."""
import ctypes
from ctypes import wintypes
import hashlib
import json
from pathlib import Path
import time
import psutil

root=Path(__file__).resolve().parent
directory=root/'numerical-checks-gguf-01'
info=json.loads((directory/'server-process.json').read_text())
process=psutil.Process(info['pid'])
assert process.create_time()==info['creation_time']
assert Path(process.exe()).resolve()==Path(info['executable']).resolve()
assert process.ppid()==info['evaluator_pid']
assert any(Path(x).resolve()==(root/'gguf_numerical_suite.py').resolve() for x in process.parent().cmdline() if x.endswith('gguf_numerical_suite.py'))
kernel=ctypes.WinDLL('kernel32',use_last_error=True)
kernel.OpenProcess.argtypes=[wintypes.DWORD,wintypes.BOOL,wintypes.DWORD];kernel.OpenProcess.restype=wintypes.HANDLE
kernel.SetProcessWorkingSetSizeEx.argtypes=[wintypes.HANDLE,ctypes.c_size_t,ctypes.c_size_t,wintypes.DWORD]
kernel.SetProcessWorkingSetSizeEx.restype=wintypes.BOOL
kernel.CloseHandle.argtypes=[wintypes.HANDLE]
handle=kernel.OpenProcess(0x0100|0x0400,False,process.pid)
if not handle:raise ctypes.WinError(ctypes.get_last_error())
before=psutil.virtual_memory().available
cap=3*1024**3
try:
    if not kernel.SetProcessWorkingSetSizeEx(handle,16*1024**2,cap,6):raise ctypes.WinError(ctypes.get_last_error())
finally:kernel.CloseHandle(handle)
result={'time':time.time(),'pid':process.pid,'creation_time':process.create_time(),'native_resident_cap_bytes':cap,
        'available_before_bytes':before,'rss_after_bytes':process.memory_info().rss,
        'reason':'Native resident memory grew to roughly 4.5 GiB while free RAM approached the 512 MiB guard; keep existing disk paging within this process',
        'flags':6,'global_settings_changed':False,'other_applications_changed':False,
        'weights_changed':False,'precision_changed':False,'prompts_changed':False,'numerical_gates_changed':False,
        'source_sha256':hashlib.sha256(Path(__file__).read_bytes()).hexdigest()}
(directory/'native-residency-amendment.json').write_text(json.dumps(result,indent=2)+'\n')
print(json.dumps(result),flush=True)
