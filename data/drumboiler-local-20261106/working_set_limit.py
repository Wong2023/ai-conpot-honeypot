"""Limit only the current Windows process's resident working set."""
import ctypes
from ctypes import wintypes
import json
import os


def memory_status():
    class MemoryStatus(ctypes.Structure):
        _fields_=[("length",wintypes.DWORD),("load",wintypes.DWORD)]+[
            (key,ctypes.c_ulonglong) for key in ["total","available","commit_limit","commit_available",
                                              "virtual_total","virtual_available","extended"]]
    state=MemoryStatus();state.length=ctypes.sizeof(state)
    kernel=ctypes.WinDLL("kernel32",use_last_error=True)
    if not kernel.GlobalMemoryStatusEx(ctypes.byref(state)):
        raise ctypes.WinError(ctypes.get_last_error())
    return {"ram_available_bytes":state.available,"commit_available_bytes":state.commit_available,
            "commit_limit_bytes":state.commit_limit}


def apply_limit(maximum_bytes):
    kernel=ctypes.WinDLL("kernel32",use_last_error=True)
    kernel.GetCurrentProcess.argtypes=[]
    kernel.GetCurrentProcess.restype=wintypes.HANDLE
    process=kernel.GetCurrentProcess()
    setter=kernel.SetProcessWorkingSetSizeEx
    setter.argtypes=[wintypes.HANDLE,ctypes.c_size_t,ctypes.c_size_t,wintypes.DWORD]
    setter.restype=wintypes.BOOL
    getter=kernel.GetProcessWorkingSetSizeEx
    getter.argtypes=[wintypes.HANDLE,ctypes.POINTER(ctypes.c_size_t),ctypes.POINTER(ctypes.c_size_t),ctypes.POINTER(wintypes.DWORD)]
    getter.restype=wintypes.BOOL
    # Disable a hard minimum and enable a hard maximum. Only this process is
    # affected; Windows's existing virtual-memory configuration is unchanged.
    if not setter(process,16*1024**2,int(maximum_bytes),0x00000002|0x00000004):
        raise ctypes.WinError(ctypes.get_last_error())
    lower,upper,flags=ctypes.c_size_t(),ctypes.c_size_t(),wintypes.DWORD()
    if not getter(process,ctypes.byref(lower),ctypes.byref(upper),ctypes.byref(flags)):
        raise ctypes.WinError(ctypes.get_last_error())
    assert flags.value&0x00000004
    assert upper.value<=maximum_bytes
    return {"pid":os.getpid(),"minimum_bytes":lower.value,"maximum_bytes":upper.value,
            "flags":flags.value,"hard_maximum":True,"scope":"Current model process only"}


def probe():
    import psutil
    limit=128*1024**2
    policy=apply_limit(limit)
    buffers=[];peak=0;total=0
    for index in range(16):
        block=bytearray([index])* (16*1024**2)
        buffers.append(block)
        total+=sum(block)
        peak=max(peak,psutil.Process().memory_info().rss)
    expected=16*1024**2*sum(range(16))
    assert total==expected
    assert peak<=limit+8*1024**2,(peak,limit)
    print(json.dumps({"policy":policy,"allocated_bytes":sum(len(b) for b in buffers),
                      "peak_sampled_rss_bytes":peak,"checksum_verified":True,"memory":memory_status()},indent=2))


if __name__=="__main__":
    probe()
