"""Reconstruct the extracted official NSIS payload without running the installer."""
from pathlib import Path
import hashlib
import json
import shutil

ROOT = Path(__file__).resolve().parent
BASE = (ROOT / 'runtime').resolve()
EXTRACT = BASE / 'extracted'
DEST = BASE / 'omc'


def checked(path):
    path = path.resolve()
    if BASE not in path.parents:
        raise RuntimeError(f'Outside task runtime: {path}')
    return path


def transfer(source, target):
    source, target = checked(source), checked(target)
    if not source.exists():
        return
    if target.exists():
        if source.is_dir() and target.is_dir():
            for child in list(source.iterdir()):
                transfer(child, target/child.name)
            return
        if source.is_file() and target.is_file() and source.read_bytes() == target.read_bytes():
            return
        raise RuntimeError(f'Refusing to overwrite different content at {target}')
    target.parent.mkdir(parents=True, exist_ok=True)
    source.rename(target)


def copy_one(source, target):
    source, target = checked(source), checked(target)
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.exists():
        if source.read_bytes() != target.read_bytes():
            raise RuntimeError(f'Different duplicate {target}')
    else:
        shutil.copy2(source, target)


def main():
    transfer(EXTRACT / '_' / '$INSTDIR', DEST)
    loose = EXTRACT / '$R0'
    groups = {
        'tools/msys': ['ucrt64','usr','etc','var','installerResources'],
        'include/omc': ['c','ModelicaExternalC','antlr3','fmil','sundials','oneapi','tbb','fmt','omsic','scripting-API'],
        'lib/omc': ['ffi','cmake','pkgconfig','libexec'],
        'share': ['omc','omlibrary','doc','omedit','omnotebook','omshell'],
        'bin': ['generic','iconengines','imageformats','networkinformation','osgPlugins-3.6.5','platforms','position','qmltooling','resources','share','styles','tls'],
    }
    for prefix, names in groups.items():
        for name in names:
            transfer(loose/name, DEST/prefix/name)
    for name in ['cpp','omsicpp','omsi']:
        source = loose/name
        if source.exists():
            for path in source.rglob('*'):
                if path.is_file():
                    prefix = 'lib/omc' if path.suffix in ['.a','.dll'] else 'include/omc'
                    copy_one(path, DEST/prefix/name/path.relative_to(source))
    source = loose/'OMSimulator'
    if source.exists():
        for path in source.rglob('*'):
            if path.is_file():
                prefix = 'include/omc' if path.suffix == '.h' else 'share'
                copy_one(path, DEST/prefix/'OMSimulator'/path.relative_to(source))
    for path in loose.iterdir():
        if path.is_file():
            transfer(path, DEST/'bin'/path.name)
    (DEST/'tools/msys/tmp').mkdir(exist_ok=True)
    required = ['bin/omc.exe','bin/libSimulationRuntimeC.dll','share/omc/scripts/Compile.bat','include/omc/c/simulation/simulation_runtime.h','lib/omc/libSimulationRuntimeC.dll.a','lib/omc/ModelicaBuiltin.mo','lib/omc/NFModelicaBuiltin.mo','tools/msys/ucrt64/bin/gcc.exe','tools/msys/ucrt64/bin/mingw32-make.exe','tools/msys/usr/bin/sh.exe']
    status = {p:(DEST/p).is_file() for p in required}
    manifest = {'method':'7-Zip extraction and local payload reconstruction; NSIS installer not executed; no registry/system PATH changes.',
        'mapping_source':'https://raw.githubusercontent.com/OpenModelica/OpenModelicaSetup/12adb1b68b505d31131950444a8bcc9fa3798764/GenerateFilesList.py',
        'runtime_root':str(DEST),'required_files':status,
        'omc_sha256':hashlib.sha256((DEST/'bin/omc.exe').read_bytes()).hexdigest()}
    (ROOT/'runtime-assembly.json').write_text(json.dumps(manifest,indent=2),encoding='utf-8')
    print(json.dumps(manifest,indent=2))
    if not all(status.values()):
        raise RuntimeError('Required compiler files missing')


if __name__ == '__main__':
    main()
