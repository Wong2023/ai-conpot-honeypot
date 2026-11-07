"""Task-local native OpenModelica invocation; no global environment edits."""
from pathlib import Path
import ctypes
import os
import subprocess
import sys

ROOT = Path(__file__).resolve().parent
OMC = ROOT / 'runtime/omc'


def environment():
    env = os.environ.copy()
    env['OPENMODELICAHOME'] = str(OMC)
    env['OPENMODELICALIBRARY'] = str(ROOT/'sources/msl4')
    env['PATH'] = os.pathsep.join(str(OMC/p) for p in ['bin','tools/msys/ucrt64/bin','tools/msys/usr/bin']) + os.pathsep + env['PATH']
    env['MSYS2_PATH_TYPE'] = 'inherit'
    env['NUMBER_OF_PROCESSORS'] = '1'
    userdata = ROOT/'runtime/userdata'
    (userdata/'.openmodelica/libraries/pinned-source-marker').mkdir(parents=True,exist_ok=True)
    env['APPDATA'] = str(userdata)
    return env


def invoke(args, cwd, log, timeout=900):
    if os.name == 'nt':
        ctypes.windll.kernel32.SetErrorMode(0x0001 | 0x0002 | 0x8000)
    with open(log, 'w', encoding='utf-8') as output:
        result = subprocess.run([str(a) for a in args], cwd=cwd, env=environment(), stdout=output,
                                stderr=subprocess.STDOUT, timeout=timeout)
    return result.returncode


if __name__ == '__main__':
    log = ROOT/'runtime-version.txt'
    code = invoke([OMC/'bin/omc.exe','--version'], ROOT, log, 60)
    print(f'exit={code}\n{log.read_text(encoding="utf-8")}')
    sys.exit(code)
