"""Resource-only continuation amendment for the identified local model process.

Changes resident-page limits, never model data/math or global Windows settings.
"""
import ctypes
from ctypes import wintypes
import json
from pathlib import Path
import time

import psutil
from working_set_limit import memory_status

ROOT=Path(__file__).resolve().parent
DIRECTORY=ROOT/"numerical-checks-02-paged"
MIB=1024**2


def save(name,value):
    (DIRECTORY/name).write_text(json.dumps(value,indent=2)+"\n",encoding="utf-8")


def main():
    initial=json.loads((DIRECTORY/"paging-policy.json").read_text(encoding="utf-8"))
    pid=initial["applied"]["pid"]
    process=psutil.Process(pid)
    expected=(ROOT/"continue_numerical_suite.py").resolve()
    assert any(Path(arg).resolve()==expected for arg in process.cmdline() if arg.endswith("continue_numerical_suite.py"))
    assert any(Path(arg).resolve()==DIRECTORY.resolve() for arg in process.cmdline() if "numerical-checks-02-paged" in arg)
    created=process.create_time()
    kernel=ctypes.WinDLL("kernel32",use_last_error=True)
    kernel.OpenProcess.argtypes=[wintypes.DWORD,wintypes.BOOL,wintypes.DWORD]
    kernel.OpenProcess.restype=wintypes.HANDLE
    handle=kernel.OpenProcess(0x0100|0x0400,False,pid)
    if not handle:raise ctypes.WinError(ctypes.get_last_error())
    setter=kernel.SetProcessWorkingSetSizeEx
    setter.argtypes=[wintypes.HANDLE,ctypes.c_size_t,ctypes.c_size_t,wintypes.DWORD]
    setter.restype=wintypes.BOOL
    getter=kernel.GetProcessWorkingSetSizeEx
    getter.argtypes=[wintypes.HANDLE,ctypes.POINTER(ctypes.c_size_t),ctypes.POINTER(ctypes.c_size_t),ctypes.POINTER(wintypes.DWORD)]
    getter.restype=wintypes.BOOL
    kernel.CloseHandle.argtypes=[wintypes.HANDLE]
    policy={"amendment":"Resource policy v2 only, before first completed rollout reply",
        "reason":"Size resident budget from actual process RSS and currently free RAM, preserving a 1 GiB reserve as RAM availability recovers",
        "target_pid":pid,"target_creation_time":created,"target_script":str(expected),
        "maximum_cap_bytes":5*1024**3,"minimum_cap_bytes":512*MIB,"available_reserve_bytes":1024*MIB,
        "rule":"Every 2 seconds, reduce immediately when needed; increase by available surplus after 15 seconds of stability. Round cap down to 128 MiB.",
        "supersedes":"Earlier resident-cap schedules only; numerical settings and frozen source/model/data files remain unchanged",
        "weights_changed":False,"precision_changed":False,"pass_criteria_changed":False,"global_settings_changed":False,
        "source_sha256":__import__('hashlib').sha256(Path(__file__).read_bytes()).hexdigest()}
    save("residency-amendment-v2.json",policy)
    events=[];stable_since=None
    try:
        while process.is_running() and process.create_time()==created:
            lower,upper,flags=ctypes.c_size_t(),ctypes.c_size_t(),wintypes.DWORD()
            if not getter(handle,ctypes.byref(lower),ctypes.byref(upper),ctypes.byref(flags)):
                break
            current=upper.value
            memory=memory_status()
            available=memory["ram_available_bytes"]
            total_budget=process.memory_info().rss+available-policy["available_reserve_bytes"]
            desired=min(policy["maximum_cap_bytes"],max(policy["minimum_cap_bytes"],
                        (total_budget//(128*MIB))*(128*MIB)))
            if available<768*MIB:desired=policy["minimum_cap_bytes"]
            if desired>current:
                if stable_since is None:stable_since=time.monotonic()
                if time.monotonic()-stable_since<15:
                    time.sleep(2);continue
            else:
                stable_since=None
            if desired!=current:
                # The handle refers to the verified task-owned process object,
                # so PID reuse cannot redirect this write to another process.
                if not setter(handle,16*MIB,desired,6):
                    raise ctypes.WinError(ctypes.get_last_error())
                event={"time":time.time(),"old_cap_bytes":current,"new_cap_bytes":desired,
                       "available_bytes_before":available}
                events.append(event);save("adaptive-residency-events-v2.json",events)
                print("MODEL_RESIDENT_CAP_MIB",desired//MIB,"FREE_MIB",available//MIB,flush=True)
                stable_since=None
            time.sleep(2)
    except (psutil.NoSuchProcess,psutil.ZombieProcess):
        pass
    finally:
        kernel.CloseHandle(handle)
        save("adaptive-residency-final-v2.json",{"finished":True,"events":events,"only_task_process_changed":True})


if __name__=="__main__":
    main()
