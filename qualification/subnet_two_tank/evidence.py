"""Content-addressed provenance and atomic writes for the new experiment only."""

import hashlib
import importlib.metadata
import json
import os
import platform
from datetime import datetime, timezone
from pathlib import Path

import numpy as np

from .config import Config

CORE_FILES = ("__init__.py", "config.py", "data.py", "evidence.py", "model.py", "metrics.py", "stability.py", "run.py", "export.py")


def timestamp():
    return datetime.now(timezone.utc).isoformat()


def sha256(path):
    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def read_json(path):
    with Path(path).open(encoding="utf-8") as handle:
        return json.load(handle)


def write_json(path, values):
    path = Path(path)
    temporary = path.with_name(path.name + ".tmp")
    with temporary.open("w", encoding="utf-8", newline="\n") as handle:
        json.dump(values, handle, indent=2, sort_keys=True, allow_nan=False)
        handle.write("\n")
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(temporary, path)


def write_npz(path, **arrays):
    path = Path(path)
    temporary = path.with_name(path.name + ".tmp")
    with temporary.open("wb") as handle:
        np.savez_compressed(handle, **arrays)
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(temporary, path)


def append_log(path, values):
    with Path(path).open("a", encoding="utf-8", newline="\n") as handle:
        handle.write(json.dumps({"timestamp": timestamp(), **values}, allow_nan=False, sort_keys=True) + "\n")
        handle.flush()


def environment():
    return {
        "python": platform.python_version(),
        "platform": platform.platform(),
        "packages": {name: importlib.metadata.version(name) for name in ("numpy", "torch", "deepSI", "openpyxl", "onnx", "onnxruntime")},
    }


def source_hashes():
    parent = Path(__file__).parent
    return {name: sha256(parent / name) for name in CORE_FILES}


def verify_run(run):
    run = Path(run)
    freeze = read_json(run / "freeze.json")
    for name, digest in freeze["files"].items():
        if sha256(run / name) != digest:
            raise ValueError("Frozen experiment input changed: " + name)
    manifest = read_json(run / "manifest.json")
    if source_hashes() != manifest["source_hashes"]:
        raise ValueError("Qualification source changed after freeze; preserve the old run and create a new one")
    if environment() != manifest["environment"]:
        raise ValueError("Runtime environment differs from the frozen environment")
    return Config.from_dict(read_json(run / "config.json")), manifest
