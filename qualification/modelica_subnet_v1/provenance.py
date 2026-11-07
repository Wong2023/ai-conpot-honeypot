"""Bound source, environment, schedule and preservation evidence; no model calls."""

import importlib.metadata
import importlib.util
import json
from pathlib import Path
import platform
import sys
import zipfile

from .contract import (
    DEEPSI_BLOBS,
    DEEPSI_COMMIT,
    PILOT_ROOT,
    PROJECT_ROOT,
    canonical_hash,
    sha256,
    write_json,
)

PACKAGE = Path(__file__).resolve().parent
VERSIONS = {
    "torch": "2.11.0",
    "numpy": "2.4.4",
    "onnx": "1.20.1",
    "onnxruntime": "1.24.3",
}


def verify_environment():
    """Verify distribution versions, the CPU runtime and pinned deepSI bytes."""
    import hashlib

    observed = {name: importlib.metadata.version(name) for name in VERSIONS}
    if observed != VERSIONS:
        raise ValueError(
            "Qualification environment differs from pinned CPU versions: "
            + repr(observed)
        )
    import torch

    if str(torch.__version__) != "2.11.0+cpu" or torch.version.cuda is not None:
        raise ValueError(
            "Qualification requires the verified PyTorch 2.11.0+cpu runtime"
        )
    spec = importlib.util.find_spec("deepSI")
    if spec is None or spec.origin is None:
        raise ValueError("Pinned deepSI is unavailable")
    root = Path(spec.origin).parent
    blobs = {}
    for name, expected in DEEPSI_BLOBS.items():
        raw = (root / name).read_bytes()
        digest = hashlib.sha1(
            b"blob " + str(len(raw)).encode() + b"\0" + raw
        ).hexdigest()
        if digest != expected:
            raise ValueError("deepSI source mismatch: " + name)
        blobs[name] = digest
    return {
        "python": sys.version,
        "executable": sys.executable,
        "platform": platform.platform(),
        "packages": observed,
        "torch_runtime_version": str(torch.__version__),
        "torch_cuda_version": torch.version.cuda,
        "deepSI_commit": DEEPSI_COMMIT,
        "deepSI_blobs": blobs,
    }


def source_manifest():
    return {
        str(path.relative_to(PACKAGE)): sha256(path)
        for path in sorted(PACKAGE.rglob("*"))
        if path.is_file()
        and path.suffix in (".py", ".md", ".txt")
        and "__pycache__" not in path.parts
    }


def freeze_sources(run_dir):
    run_dir = Path(run_dir)
    manifest = source_manifest()
    target = run_dir / "source_manifest.json"
    if target.exists():
        if json.loads(target.read_text()) != manifest:
            raise ValueError("Experiment implementation changed after source freeze")
    else:
        write_json(target, manifest)
        with zipfile.ZipFile(
            run_dir / "source_snapshot.zip", "x", compression=zipfile.ZIP_DEFLATED
        ) as archive:
            for relative in manifest:
                archive.write(PACKAGE / relative, relative)
    return manifest


def preservation_inventory():
    """Hash relevant historical evidence, excluding environments and credentials."""
    old = Path.home() / ".codex/worktrees/conpot-1-migration/Ai Honeypot"
    roots = [
        PROJECT_ROOT / "conpot",
        old / "qualification/subnet_two_tank",
        old / "qualification/subnet_two_tank_v2",
        old / "data/subnet-two-tank/runs/run-20261029-01",
        PILOT_ROOT / "runs",
    ]
    paths = set()
    for root in roots:
        if root.exists():
            for path in root.rglob("*"):
                if path.is_file() and "__pycache__" not in path.parts:
                    paths.add(path)
    paths.update(
        path
        for path in PILOT_ROOT.iterdir()
        if path.is_file() and path.suffix in (".py", ".mo", ".json", ".md")
    )
    return {str(path.resolve()): sha256(path) for path in sorted(paths)}


def verify_preservation(before):
    missing, changed = [], []
    for name, expected in before.items():
        path = Path(name)
        if not path.is_file():
            missing.append(name)
        elif sha256(path) != expected:
            changed.append(name)
    return {
        "passed": not missing and not changed,
        "files_checked": len(before),
        "missing": missing,
        "changed": changed,
    }


def verify_frozen_inputs(run_dir):
    """Bind final evaluation to the selected baseline, data, code and weights."""
    run_dir = Path(run_dir)
    frozen = json.loads((run_dir / "freeze.json").read_text())
    for relative, field in {
        "source_manifest.json": "source_manifest_sha256",
        "learning_data_manifest.json": "learning_data_manifest_sha256",
        "baselines/linear_baseline.json": "linear_baseline_sha256",
        "selection.json": "selection_sha256",
        "corpus_manifest.json": "corpus_manifest_sha256",
    }.items():
        if sha256(run_dir / relative) != frozen[field]:
            raise ValueError("Final-test dependency changed: " + relative)
    for relative, field in (
        ("config.json", "contract_sha256"),
        ("normalization.json", "normalization_sha256"),
    ):
        if (
            canonical_hash(json.loads((run_dir / relative).read_text()))
            != frozen[field]
        ):
            raise ValueError("Final-test configuration changed: " + relative)
    if sha256(frozen["checkpoint_path"]) != frozen["checkpoint_sha256"]:
        raise ValueError("Selected weights changed after freeze")
    data = json.loads((run_dir / "learning_data_manifest.json").read_text())
    for episode_id, entry in data.items():
        if Path(episode_id).name != episode_id:
            raise ValueError("Unsafe frozen episode identifier")
        for filename, field in (
            ("episode.npz", "array_sha256"),
            ("episode.json", "manifest_sha256"),
        ):
            if sha256(run_dir / "episodes" / episode_id / filename) != entry[field]:
                raise ValueError("Learning data changed after freeze: " + episode_id)
    freeze_sources(run_dir)
    return frozen
