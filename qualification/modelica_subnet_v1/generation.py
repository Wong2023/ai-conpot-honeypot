"""Generate and independently audit fresh reference episodes in isolated paths.

No simulation runs at import. The frozen pilot is read only. Every native
invocation is supervised and needs the agreed available-memory start gate.
"""

from __future__ import annotations

import ctypes
import importlib.util
import json
import os
from pathlib import Path
import shutil
import time
from types import SimpleNamespace
import zipfile

import numpy as np

from .data import Episode, load_episode, save_episode, sha256
from .schedules import build_specs, canonical_hash, validate_specs

PILOT_ROOT = Path(__file__).resolve().parents[1] / "modelica_boiler_20261030"
SOURCE_COMMIT = "6626538a236a34a390655b55d5e8c906bfe31772"
SOURCE_ARCHIVE_SHA = "998dfd6f891d934541e058c95a42ff9877a120a7a39c18646ffa2ff90f152bac"
PINNED_FILES = {
    "BoilerExperiment.mo": "915b023464a45b0d05c8aac67ae29f868c604d2e2fb87c5376d89dfe19d9a0c7",
    "pilot-policy.json": "5911cdc32102d842209735576c12442e4f7a9c8d07620b680aba75092d449a57",
    "independent_review/audit_csv.py": "e0b35db9b96efe3d85cecafad70893d40e634b3e74e3b631f1f8d1002bb8bc0f",
    "runtime/omc/bin/omc.exe": "461af7f3a8ea20252fa1659902206598739c49f5f5114617a6d8751173bf1da5",
    "runs/build/BoilerExperiment.exe": "64202a777e8737c7165873c185cd186dc981e90e8bfd6bf61a7b5e0bcaa36042",
    "runs/build/BoilerExperiment_init.xml": "8861522858d458fec4ff64320562a81a1a572ae68b30c9123185ab98f39507cc",
    "runs/build/BoilerExperiment_JacA.bin": "ef38534b0bcf3c96ac236a766fa89a56fad401a99cf311c0c17d626dfbec2fc7",
}
VARIABLE_FILTER = (
    "time|q_F|Y_Valve|T_S|p_S|qm_S|V_l|(plant[.])?"
    "(controller[.](x|y|u)|limiter[.]y|evaporator[.]"
    "(U|m|p|V_l|V_v|q_F|qm_W|qm_S|h_W|h_S|h_v|h_l|T|rho_v|rho_l)"
    "|pump[.]h|q_F_Tab[.]y|Y_Valve_Tab[.]y)"
)


def _json(path, value):
    Path(path).write_text(
        json.dumps(value, indent=2, allow_nan=False) + "\n", encoding="utf-8"
    )


def verify_sources(pilot_root=PILOT_ROOT):
    """Check the pinned source tree and the exact previously audited executable."""
    root = Path(pilot_root)
    manifest = json.loads((root / "sources/manifest.json").read_text())
    if (
        manifest.get("commit") != SOURCE_COMMIT
        or manifest.get("sha256") != SOURCE_ARCHIVE_SHA
    ):
        raise ValueError("Modelica source manifest differs from the qualified pilot")
    archive = root / "sources" / manifest["archive"]
    if sha256(archive) != SOURCE_ARCHIVE_SHA:
        raise ValueError("Modelica source archive hash mismatch")
    observed = {}
    for relative, expected in PINNED_FILES.items():
        path = root / relative
        digest = sha256(path)
        if digest != expected:
            raise ValueError("Pinned pilot artifact changed: " + relative)
        observed[relative] = digest
    changed, count = [], 0
    with zipfile.ZipFile(archive) as zipped:
        for member in zipped.infolist():
            parts = Path(member.filename).parts
            if member.is_dir() or len(parts) < 2:
                continue
            relative = Path(*parts[1:])
            local = root / "sources/msl4" / relative
            count += 1
            import hashlib

            if (
                not local.is_file()
                or sha256(local) != hashlib.sha256(zipped.read(member)).hexdigest()
            ):
                changed.append(str(relative))
    if changed:
        raise ValueError(
            "Extracted Modelica source differs from its pinned archive: "
            + repr(changed[:10])
        )
    if "1.27.1" not in (root / "runtime-version.txt").read_text():
        raise ValueError("Unexpected recorded compiler version")
    return {
        "source_commit": SOURCE_COMMIT,
        "source_archive_sha256": SOURCE_ARCHIVE_SHA,
        "source_files_checked": count,
        "pinned_files": observed,
        "compiler_version": "OpenModelica 1.27.1",
        "compiled_model": "BoilerExperiment",
    }


def prepare_manifest(run_dir, pilot_root=PILOT_ROOT):
    run_dir = Path(run_dir)
    run_dir.mkdir(parents=True, exist_ok=True)
    specs = build_specs()
    result = {
        "schema_version": 1,
        "episodes": specs,
        "schedule_sha256": canonical_hash(specs),
        "source_identity": verify_sources(pilot_root),
        "final_sensor_generation_requires_frozen_selection": True,
        "shared_startup_excluded_before_seconds": 9000,
    }
    path = run_dir / "corpus_manifest.json"
    if path.exists():
        if json.loads(path.read_text()) != result:
            raise ValueError("Existing frozen corpus/source manifest differs")
    else:
        _json(path, result)
    return result


def load_auditor(pilot_root=PILOT_ROOT):
    path = Path(pilot_root) / "independent_review/audit_csv.py"
    if sha256(path) != PINNED_FILES["independent_review/audit_csv.py"]:
        raise ValueError("Read-only pilot auditor changed")
    spec = importlib.util.spec_from_file_location("modelica_subnet_csv_auditor", path)
    module = importlib.util.module_from_spec(spec)
    # Python's loader may otherwise create __pycache__ in the preserved pilot.
    source = path.read_text(encoding="utf-8")
    exec(compile(source, str(path), "exec"), module.__dict__)
    return module


def reference_domain(pilot_root=PILOT_ROOT):
    constants = load_auditor(pilot_root).source_constants(Path(pilot_root))
    return {
        "pressure_bar_min": constants["triple_pressure_Pa"] / 1e5,
        "pressure_bar_max": (
            constants["critical_pressure_Pa"]
            - constants["source_subcritical_margin_Pa"]
        )
        / 1e5,
        "volume_m3_min": 0.0,
        "volume_m3_max": constants["volume_m3"],
    }


def cadence_check(time_values, readings, controls=None):
    """Diagnostic reconstruction only; never changes exported model targets."""
    t = np.asarray(time_values, dtype=np.float64)
    y = np.asarray(readings, dtype=np.float64)
    if t.ndim != 1 or y.shape != (len(t), 2) or len(t) < 3 or not np.isfinite(y).all():
        raise ValueError("Invalid cadence diagnostic arrays")
    if (
        not np.allclose(np.diff(t), 1.0, rtol=0, atol=1e-9)
        or int(t[0]) % 2
        or int(t[-1]) % 2
    ):
        raise ValueError("Cadence diagnostic requires even-ended one-second reference")
    sampled_t, sampled_y = t[::2], y[::2]
    reconstruction = np.column_stack(
        [np.interp(t, sampled_t, sampled_y[:, index]) for index in range(2)]
    )
    maximum = np.max(np.abs(reconstruction - y), axis=0)
    boundaries = [0, len(t) - 1]
    if controls is not None:
        u = np.asarray(controls)
        if u.shape != (len(t), 2) or not np.isfinite(u).all():
            raise ValueError("Invalid controls for cadence diagnostic")
        changes = np.flatnonzero(np.any(np.abs(np.diff(u, axis=0)) > 1e-7, axis=1)) + 1
        if any(int(t[index]) % 2 for index in changes):
            raise ValueError("Command change is not aligned to the model grid")
        boundaries = sorted(set([0, *changes.tolist(), len(t) - 1]))
    shifts = []
    for start, stop in zip(boundaries[:-1], boundaries[1:]):
        if stop - start < 2:
            continue
        one_t, one_y = t[start : stop + 1], y[start : stop + 1]
        even = ((one_t - sampled_t[0]) % 2) == 0
        for output in range(2):
            excursion = np.abs(one_y[:, output] - one_y[0, output])
            coarse = excursion[even]
            if excursion.max() < 1e-10:
                continue
            one_peak = one_t[np.flatnonzero(excursion >= 0.99 * excursion.max())[0]]
            coarse_peak = one_t[even][np.flatnonzero(coarse >= 0.99 * coarse.max())[0]]
            shifts.append(float(abs(one_peak - coarse_peak)))
    max_shift = max(shifts, default=0.0)
    return {
        "passed": bool(
            np.all(maximum <= np.asarray([0.02, 0.002])) and max_shift <= 2.0
        ),
        "max_reconstruction_error": maximum.tolist(),
        "maximum_peak_time_shift_seconds": max_shift,
        "reference_interval_seconds": 1,
        "model_interval_seconds": 2,
        "interpolation_scope": "sampling diagnostic only; exported values remain original grid rows",
    }


def _environment(pilot_root, run_dir):
    omc = Path(pilot_root) / "runtime/omc"
    env = os.environ.copy()
    env["OPENMODELICAHOME"] = str(omc)
    env["OPENMODELICALIBRARY"] = str(Path(pilot_root) / "sources/msl4")
    env["PATH"] = (
        os.pathsep.join(
            str(omc / relative)
            for relative in ("bin", "tools/msys/ucrt64/bin", "tools/msys/usr/bin")
        )
        + os.pathsep
        + env.get("PATH", "")
    )
    env["NUMBER_OF_PROCESSORS"] = "1"
    env["MSYS2_PATH_TYPE"] = "inherit"
    userdata = Path(run_dir) / "runtime_userdata"
    (userdata / ".openmodelica/libraries/pinned-source-marker").mkdir(
        parents=True, exist_ok=True
    )
    env["APPDATA"] = str(userdata)
    return env


def _assert_frozen_selection(run_dir, freeze_path):
    if freeze_path is None:
        raise ValueError("Final sensor generation requires a frozen selection")
    freeze = json.loads(Path(freeze_path).read_text())
    required = (
        "checkpoint_path",
        "checkpoint_sha256",
        "evaluator_path",
        "evaluator_sha256",
        "contract_sha256",
        "corpus_schedule_sha256",
    )
    if any(key not in freeze for key in required):
        raise ValueError("Incomplete final selection freeze")
    for prefix in ("checkpoint", "evaluator"):
        if sha256(Path(freeze[prefix + "_path"])) != freeze[prefix + "_sha256"]:
            raise ValueError("Frozen " + prefix + " identity changed")
    corpus = json.loads((Path(run_dir) / "corpus_manifest.json").read_text())
    if freeze["corpus_schedule_sha256"] != corpus["schedule_sha256"]:
        raise ValueError("Final corpus schedule differs from selection freeze")
    config = json.loads((Path(run_dir) / "config.json").read_text())
    if canonical_hash(config) != freeze["contract_sha256"]:
        raise ValueError("Experiment configuration differs from final selection freeze")
    return freeze


def _run_native(spec, directory, guard, pilot_root, run_dir, refined):
    guard.start("reference simulation " + spec["id"])
    directory.mkdir(parents=True, exist_ok=False)
    schedule = directory / "controls.txt"
    rows = spec["schedule"]
    schedule.write_text(
        "#1\ndouble controls(%d,3)\n" % len(rows)
        + "\n".join(" ".join(str(value) for value in row) for row in rows)
        + "\n",
        encoding="ascii",
    )
    build = Path(pilot_root) / "runs/build"
    for binary in build.glob("BoilerExperiment_Jac*.bin"):
        shutil.copy2(binary, directory / binary.name)
    csv = directory / "result.csv"
    args = [
        str(build / "BoilerExperiment.exe"),
        "-f=" + str(build / "BoilerExperiment_init.xml"),
        "-r=" + str(csv.resolve()),
        "-s=dassl",
        "-startTime=0",
        f"-stopTime={spec['stop']}",
        "-stepSize=1",
        "-tolerance=" + ("1e-8" if refined else "1e-7"),
        "-maxStepSize=" + ("1" if refined else "2"),
        "-lv=LOG_STATS",
        "-variableFilter=" + VARIABLE_FILTER,
    ]
    if os.name == "nt":
        ctypes.windll.kernel32.SetErrorMode(0x0001 | 0x0002 | 0x8000)
    began = time.monotonic()
    _json(
        directory / "started.json", {"spec": spec, "refined": refined, "command": args}
    )
    # ResourceGuard.supervise intentionally accepts a task-specific environment.
    code = guard.supervise(
        args,
        cwd=directory,
        log=directory / "simulation.log",
        timeout=300,
        env=_environment(pilot_root, run_dir),
    )
    record = {
        "spec_id": spec["id"],
        "refined": refined,
        "exit_code": code,
        "wall_seconds": time.monotonic() - began,
        "command": args,
        "controls_sha256": sha256(schedule),
        "csv_sha256": sha256(csv) if csv.exists() else None,
        "csv_bytes": csv.stat().st_size if csv.exists() else None,
    }
    _json(directory / "run.json", record)
    log = (directory / "simulation.log").read_text(errors="replace")
    if (
        code
        or "The simulation finished successfully." not in log
        or any(
            "LOG_ASSERT" in line or "| error" in line or "| warning" in line
            for line in log.splitlines()
        )
    ):
        raise ValueError("Native simulation did not complete cleanly: " + spec["id"])
    return record


def generate_episode(spec, run_dir, guard, pilot_root=PILOT_ROOT, freeze_path=None):
    """Generate exactly one frozen nominal/refined pair; no automatic retry."""
    run_dir = Path(run_dir)
    manifest = json.loads((run_dir / "corpus_manifest.json").read_text())
    if (
        spec not in manifest["episodes"]
        or canonical_hash(manifest["episodes"]) != manifest["schedule_sha256"]
    ):
        raise ValueError("Episode is not in the frozen corpus manifest")
    if spec["partition"] == "final":
        _assert_frozen_selection(run_dir, freeze_path)
    directory = run_dir / "episodes" / spec["id"]
    if (directory / "episode.json").exists():
        existing = load_episode(directory)
        if existing.metadata.get("spec_sha256") != canonical_hash(spec):
            raise ValueError("Completed episode has another schedule")
        return existing
    if directory.exists():
        raise FileExistsError(
            "Previous incomplete episode retained; refusing to retry/overwrite"
        )
    guard.start("generate " + spec["id"])
    directory.mkdir(parents=True)
    try:
        identity = manifest["source_identity"]
        for relative, expected in identity["pinned_files"].items():
            if sha256(Path(pilot_root) / relative) != expected:
                raise ValueError(
                    "Pilot artifact changed after corpus freeze: " + relative
                )
        nominal = _run_native(
            spec, directory / "nominal", guard, pilot_root, run_dir, False
        )
        refined = _run_native(
            spec, directory / "refined", guard, pilot_root, run_dir, True
        )
        guard.check("reference audit")
        audit = load_auditor(pilot_root)
        constants = audit.source_constants(Path(pilot_root))
        policy = json.loads((Path(pilot_root) / "pilot-policy.json").read_text())
        checks = {}
        for kind in ("nominal", "refined"):
            args = SimpleNamespace(
                start_time=0,
                stop_time=spec["stop"],
                time_tolerance=1e-6,
                control_atol=1e-7,
                schedule=directory / kind / "controls.txt",
            )
            checks[kind] = audit.audit(
                directory / kind / "result.csv", args, policy, constants
            )
        args = SimpleNamespace(
            start_time=0,
            stop_time=spec["stop"],
            time_tolerance=1e-6,
            control_atol=1e-7,
            allow_different_inputs=False,
        )
        checks["convergence"] = audit.compare(
            [directory / kind / "result.csv" for kind in ("nominal", "refined")],
            args,
            policy,
        )
        _json(directory / "reference_checks.json", checks)
        if (
            any(
                checks[kind]["status"] != "CSV_CHECKS_PASS"
                for kind in ("nominal", "refined")
            )
            or checks["convergence"]["status"] != "COMPARISON_PASS"
        ):
            raise ValueError("Reference data failed integrity/convergence gates")
        frame = audit.read_csv(directory / "nominal/result.csv")
        grid, grid_info = audit.post_event_grid(
            frame, spec["retain_from"], spec["stop"], 1e-6
        )
        canonical = audit.canonical(grid, audit.INPUTS + ("p_S", "V_l"))
        times = grid.index.to_numpy(dtype=np.float64)
        u = canonical[list(audit.INPUTS)].to_numpy(dtype=np.float64)
        y = canonical[["p_S", "V_l"]].to_numpy(dtype=np.float64)
        cadence = cadence_check(times, y, u)
        _json(directory / "cadence_check.json", cadence)
        if not cadence["passed"]:
            raise ValueError(
                "Two-second representation failed the frozen sampling gate"
            )
        metadata = {key: value for key, value in spec.items() if key != "schedule"}
        metadata.update(
            {
                "spec_sha256": canonical_hash(spec),
                "schedule_sha256": manifest["schedule_sha256"],
                "nominal_csv_sha256": nominal["csv_sha256"],
                "refined_csv_sha256": refined["csv_sha256"],
                "cadence": cadence,
                "grid": grid_info,
                "intervention_index": (spec["score_start"] - spec["retain_from"]) // 2,
                "return_index": (
                    spec.get("return_time", spec["stop"]) - spec["retain_from"]
                )
                // 2,
                "source_domain": {
                    "pressure_bar_min": constants["triple_pressure_Pa"] / 1e5,
                    "pressure_bar_max": (
                        constants["critical_pressure_Pa"]
                        - constants["source_subcritical_margin_Pa"]
                    )
                    / 1e5,
                    "volume_m3_min": 0.0,
                    "volume_m3_max": constants["volume_m3"],
                },
            }
        )
        episode = Episode(
            spec["id"],
            spec["partition"],
            spec["family"],
            spec["group"],
            times[::2],
            u[::2],
            y[::2],
            (spec["score_start"] - spec["retain_from"]) // 2,
            metadata,
        )
        save_episode(episode, directory)
        guard.check("reference export")
        return episode
    except BaseException as error:
        _json(
            directory / "failure.json",
            {
                "type": type(error).__name__,
                "message": str(error),
                "episode_id": spec["id"],
            },
        )
        raise


def generate_partition(
    specs, partition, run_dir, guard, pilot_root=PILOT_ROOT, ids=None, freeze_path=None
):
    validate_specs(specs)
    selected = [
        spec
        for spec in specs
        if spec["partition"] == partition and (ids is None or spec["id"] in ids)
    ]
    if ids is not None and set(ids) != {spec["id"] for spec in selected}:
        raise ValueError("Requested pilot episode IDs are not in the chosen partition")
    result = [
        generate_episode(spec, run_dir, guard, pilot_root, freeze_path)
        for spec in selected
    ]
    # Related branches must have exactly matching numerical histories.
    groups = {}
    for episode in result:
        if episode.metadata.get("kind") == "paired":
            groups.setdefault(episode.group, []).append(episode)
    for episodes in groups.values():
        first = episodes[0]
        for other in episodes[1:]:
            before = slice(0, first.score_start)
            if not np.array_equal(first.u[before], other.u[before]) or not np.allclose(
                first.y[before], other.y[before], rtol=0, atol=1e-9
            ):
                raise ValueError("Paired branches have unequal prehistories")
    return result
