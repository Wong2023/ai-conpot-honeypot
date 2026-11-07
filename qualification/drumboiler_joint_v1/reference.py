"""Generate genuine Modelica trajectories; no neural model is invoked."""

from pathlib import Path
import argparse
import copy
import csv
import ctypes
import hashlib
import json
import shutil
import time

from .toolchain import ROOT, invoke
from .profile import ACTUATORS, SENSORS, TARGETS

RUNS = ROOT / "runs" / "v2"
WARMUP = 9000.0
DEFAULT = {
    "modes": dict.fromkeys(ACTUATORS, "AUTO"),
    "manual_commands": dict(zip(ACTUATORS, (160.5, 360.0, 0.9))),
    "setpoints": dict(zip(TARGETS, (67.0, 90.0, 160.5))),
    "overrides": {},
}


def sha256(path):
    digest = hashlib.sha256()
    with open(path, "rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def resources():
    class Memory(ctypes.Structure):
        _fields_ = [("length", ctypes.c_ulong), ("load", ctypes.c_ulong)] + [
            (name, ctypes.c_ulonglong) for name in
            ("total_phys", "available_phys", "total_page", "available_page", "total_virtual", "available_virtual", "extended")
        ]
    memory = Memory()
    memory.length = ctypes.sizeof(memory)
    if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(memory)):
        raise OSError("Could not measure available memory")
    return {"available_bytes": memory.available_phys, "free_disk_bytes": shutil.disk_usage(ROOT).free}


def apply_changes(config, changes):
    result = copy.deepcopy(config)
    for field in ("modes", "manual_commands", "setpoints"):
        result[field].update(changes.get(field, {}))
    for key in changes.get("release", []):
        result["overrides"].pop(key, None)
    result["overrides"].update(changes.get("overrides", {}))
    for key in changes.get("manual_commands", {}):
        result["modes"][key] = "MANUAL"
    # Explicit mode changes in the same event have final authority.
    result["modes"].update(changes.get("modes", {}))
    return result


def configuration_at(events, seconds):
    result = copy.deepcopy(DEFAULT)
    for event in events:
        if event["seconds"] > seconds + 1e-6:
            break
        result = apply_changes(result, event)
    return result


def schedule_rows(events):
    rows = []
    config = copy.deepcopy(DEFAULT)
    # The first row defines settings during the common initialization prefix.
    changes = [(0.0, {})] + [(WARMUP + e["seconds"], e) for e in events]
    for event_id, (at, event) in enumerate(changes):
        config = apply_changes(config, event)
        rows.append([at, event_id]
            + [int(config["modes"][k] == "AUTO") for k in ACTUATORS]
            + [config["manual_commands"][k] for k in ACTUATORS]
            + [config["setpoints"][k] for k in TARGETS]
            + [int(k in config["overrides"]) for k in SENSORS]
            + [config["overrides"].get(k, 0.0) for k in SENSORS])
    return rows


def run(name, events, duration=1800, refined=False):
    info = resources()
    if info["available_bytes"] < 1024**3 or info["free_disk_bytes"] < 2 * 1024**3:
        raise RuntimeError(f"Reference admission resources insufficient: {info}")
    directory = RUNS / name
    directory.mkdir(parents=True, exist_ok=False)
    build = ROOT / "build-v2"
    executable = build / "DrumBoilerJoint.exe"
    for path in build.glob("DrumBoilerJoint_Jac*.bin"):
        shutil.copy2(path, directory / path.name)
    rows = schedule_rows(events)
    (directory / "controls.txt").write_text(
        f"#1\ndouble controls({len(rows)},19)\n"
        + "\n".join(" ".join(format(v, ".16g") for v in row) for row in rows) + "\n",
        encoding="ascii",
    )
    variables = "|".join([
        "time", "actual.*", "reported.*", "effective.*", "basis.*", "decision.*", "elapsedPrevious",
        "command.*", "integral.*", "error.*", "autoMode.*", "unrestricted.*", "canIntegrate.*",
        "target.*", "manual.*", "override.*", "eventId", "diagnosticSteamTemperature", "startupFeed",
        "evaporator[.](p|T|V_l|V_v|m|U|q_F|qm_W|qm_S|h_W|h_S|h_v|h_l|rho_v|rho_l)",
    ])
    args = [executable, "-f=" + str(build / "DrumBoilerJoint_init.xml"),
        "-r=" + str(directory / "result.csv"), "-s=dassl", "-startTime=0",
        f"-stopTime={WARMUP + duration:g}", "-stepSize=1",
        f"-tolerance={1e-8 if refined else 1e-7}",
        "-maxStepSize=" + ("0.5" if refined else "1"), "-lv=LOG_STATS",
        "-variableFilter=" + variables]
    manifest = {"name": name, "events": events, "duration": duration, "warmup": WARMUP,
        "refined": refined, "solver": "dassl", "tolerance": 1e-8 if refined else 1e-7,
        "maximum_internal_step_seconds": 0.5 if refined else 1,
        "resources_before": info, "executable_sha256": sha256(executable),
        "modelica_sha256": sha256(ROOT / "DrumBoilerJoint.mo"),
        "schedule_sha256": sha256(directory / "controls.txt"),
        "started_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}
    (directory / "run.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    begin = time.perf_counter()
    code = invoke(args, directory, directory / "simulation.log", timeout=180)
    manifest.update(exit_code=code, wall_seconds=time.perf_counter()-begin, resources_after=resources())
    if (directory / "result.csv").exists():
        manifest.update(csv_sha256=sha256(directory / "result.csv"), csv_bytes=(directory / "result.csv").stat().st_size)
    (directory / "run.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    if code:
        raise RuntimeError(f"Reference failed: {directory / 'simulation.log'}")
    return directory


def decision_rows(directory):
    last_index, selected = 0, None
    with open(Path(directory) / "result.csv", newline="", encoding="utf-8") as source:
        reader = csv.DictReader(source)
        for raw in reader:
            row = {key: float(value) for key, value in raw.items()}
            index = int(row["decisionIndex"])
            if index <= 0:
                continue
            if index != last_index and selected is not None:
                yield selected
            # Decision aliases are held between events. Keeping the last row
            # avoids selecting an intermediate solver event iteration.
            selected, last_index = row, index
    if selected is not None:
        yield selected


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("name")
    parser.add_argument("--refined", action="store_true")
    parser.add_argument("--duration", type=int, default=1800)
    args = parser.parse_args()
    location = run(args.name, [], args.duration, args.refined)
    decisions = list(decision_rows(location))
    print(json.dumps({"directory": str(location), "decisions": len(decisions),
        "first": {k: v for k, v in decisions[0].items() if k.startswith(("basisActual", "command", "integral"))},
        "last": {k: v for k, v in decisions[-1].items() if k.startswith(("basisActual", "command", "integral"))}}, indent=2))
