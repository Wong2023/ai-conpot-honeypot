"""Compile pinned source and wrapper once; no fitting or Conpot access."""
from pathlib import Path
from toolchain import ROOT, OMC, invoke
import sys

build = ROOT/'runs/build'
build.mkdir(parents=True, exist_ok=True)
def quote(path):
    return '"'+Path(path).as_posix()+'"'

script = ['setCommandLineOptions("--numProcs=1");']
for path in ['Complex.mo','ModelicaServices/package.mo','Modelica/package.mo']:
    script += [f'loadFile({quote(ROOT/"sources/msl4"/path)}, uses=false);', 'getErrorString();']
script += [f'loadFile({quote(ROOT/"BoilerExperiment.mo")});','getErrorString();',
           'getVersion(Modelica);','getSourceFile(Modelica.Fluid.Examples.DrumBoiler.DrumBoiler);',
           'buildModel(Modelica.Fluid.Examples.DrumBoiler.DrumBoiler, startTime=0, stopTime=5400, numberOfIntervals=5400, tolerance=1e-7, method="dassl", outputFormat="csv", fileNamePrefix="StockBoiler");','getErrorString();',
           'buildModel(BoilerExperiment, startTime=0, stopTime=18000, numberOfIntervals=18000, tolerance=1e-7, method="dassl", outputFormat="csv", fileNamePrefix="BoilerExperiment");','getErrorString();']
mos = build/'compile.mos'
mos.write_text('\n'.join(script)+'\n',encoding='utf-8')
log = build/'compile-output.txt'
if log.exists():
    import time
    log.rename(build/f'compile-attempt-{time.time_ns()}.txt')
code = invoke([OMC/'bin/omc.exe',mos], build, log,1200)
print(log.read_text(encoding='utf-8',errors='replace')[-4000:])
ok = all((build/name).is_file() for name in ['StockBoiler.exe','BoilerExperiment.exe'])
sys.exit(0 if code == 0 and ok else 1)
