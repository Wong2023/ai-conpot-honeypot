"""Use the already pinned compiler without modifying its source or global setup."""

from pathlib import Path
import ctypes
import os
import subprocess
import time

ROOT = Path(__file__).resolve().parent
PILOT = ROOT.parent / "modelica_boiler_20261030"
OMC = PILOT / "runtime" / "omc"


def environment():
    env = os.environ.copy()
    env["OPENMODELICAHOME"] = str(OMC)
    env["OPENMODELICALIBRARY"] = str(PILOT / "sources" / "msl4")
    env["PATH"] = os.pathsep.join(
        str(OMC / p) for p in ("bin", "tools/msys/ucrt64/bin", "tools/msys/usr/bin")
    ) + os.pathsep + env["PATH"]
    env["MSYS2_PATH_TYPE"] = "inherit"
    env["NUMBER_OF_PROCESSORS"] = "1"
    userdata = ROOT / "userdata"
    (userdata / ".openmodelica/libraries/pinned-source-marker").mkdir(parents=True, exist_ok=True)
    env["APPDATA"] = str(userdata)
    return env


def invoke(args, cwd, log, timeout=1200):
    if os.name == "nt":
        ctypes.windll.kernel32.SetErrorMode(0x0001 | 0x0002 | 0x8000)
    with open(log, "w", encoding="utf-8") as output:
        result = subprocess.run(
            [str(a) for a in args], cwd=cwd, env=environment(), stdout=output,
            stderr=subprocess.STDOUT, timeout=timeout,
        )
    return result.returncode


def compile_model():
    build = ROOT / "build-v2"
    build.mkdir(exist_ok=True)
    if (build / "DrumBoilerJoint.exe").exists():
        raise RuntimeError("Build already exists; preserve evidence before using a new build directory")
    lines = ['setCommandLineOptions("--numProcs=1");']
    for name in ("Complex.mo", "ModelicaServices/package.mo", "Modelica/package.mo"):
        path = (PILOT / "sources/msl4" / name).as_posix()
        lines += [f'loadFile("{path}", uses=false);', "getErrorString();"]
    lines += [f'loadFile("{(ROOT / "DrumBoilerJoint.mo").as_posix()}");', "getErrorString();",
              'checkModel(DrumBoilerJoint);', "getErrorString();",
              'buildModel(DrumBoilerJoint, startTime=0, stopTime=10800, numberOfIntervals=10800, tolerance=1e-7, method="dassl", outputFormat="csv");', "getErrorString();"]
    mos = build / "compile.mos"
    mos.write_text("\n".join(lines) + "\n", encoding="utf-8")
    log = build / f"compile-{time.time_ns()}.log"
    code = invoke([OMC / "bin/omc.exe", mos], build, log)
    print(log.read_text(encoding="utf-8", errors="replace")[-6000:], flush=True)
    if code or not (build / "DrumBoilerJoint.exe").is_file():
        raise RuntimeError(f"Modelica build failed; see {log}")


if __name__ == "__main__":
    compile_model()
