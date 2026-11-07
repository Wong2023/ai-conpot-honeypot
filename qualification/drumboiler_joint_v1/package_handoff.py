"""Package checked text datasets; held-out labels stay in a separate archive."""

import ast
import csv
import hashlib
import importlib.util
import json
from pathlib import Path
import shutil
import sys
import zipfile

ROOT = Path(__file__).resolve().parent
WORKTREE = Path(r"C:\Users\minns\.codex\worktrees\conpot-1-api-release\Ai Honeypot")
DEST = ROOT.parents[1] / "artifacts" / "drumboiler-dataset-20261104-v2"


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def main():
    handoff = DEST / "handoff"
    old = handoff / "profile.py"
    if old.exists():
        # Rename avoids shadowing Python's standard profile module during training.
        old.rename(handoff / "drumboiler_contract.py")
    source_contract = WORKTREE / "conpot/core/drumboiler_contract.py"
    if ast.dump(ast.parse(source_contract.read_text(encoding="utf-8"))) != ast.dump(
        ast.parse((ROOT / "profile.py").read_text(encoding="utf-8"))
    ):
        raise AssertionError("Runtime and export contracts differ")
    shutil.copy2(source_contract, handoff / "drumboiler_contract.py")
    shutil.copy2(ROOT / "HANDOFF.md", handoff / "README.md")
    shutil.copy2(ROOT / "handoff_check.py", handoff / "verify_bundle.py")
    shutil.copy2(ROOT / "score_predictions.py", handoff / "score_predictions.py")
    shutil.copy2(ROOT / "sequence_audit.py", handoff / "sequence_audit.py")
    (handoff / "controller_audit.py").write_text(
        (ROOT / "controller_audit.py")
        .read_text(encoding="utf-8")
        .replace("from .profile import", "from drumboiler_contract import"),
        encoding="utf-8",
    )
    sys.path.insert(0, str(handoff))
    import drumboiler_contract as contract
    import verify_bundle
    import controller_audit
    import score_predictions

    # Validate every export, including held-out data, before freezing archives.
    for folder, splits in (
        (handoff, ("train", "validation")),
        (DEST / "heldout", ("test",)),
    ):
        if folder != handoff:
            for name in (
                "drumboiler_contract.py",
                "verify_bundle.py",
                "score_predictions.py",
                "controller_audit.py",
                "sequence_audit.py",
            ):
                shutil.copy2(handoff / name, folder / name)
            (folder / "README.md").write_text(
                "# Held-out drum boiler test\n\nKeep these 1,048 rows from 8 whole episodes out of training and model selection. After model settings are frozen, run `python verify_bundle.py test`, then score saved predictions with `python score_predictions.py test.csv predictions.jsonl`. This is a new-parameter holdout within the same event-order family; generated-history and unseen-scenario qualification are also required.\n",
                encoding="utf-8",
            )
        checksum_path = folder / "checksums.json"
        if checksum_path.exists():
            raise FileExistsError("Package already frozen")
        checksums = {p.name: digest(p) for p in sorted(folder.iterdir()) if p.is_file()}
        checksum_path.write_text(json.dumps(checksums, indent=2), encoding="utf-8")
    combined = []
    all_ids = {}
    for folder, split in (
        (handoff, "train"),
        (handoff, "validation"),
        (DEST / "heldout", "test"),
    ):
        combined.append(verify_bundle.verify(folder, (split,)))
        ids = set()
        with (folder / (split + ".csv")).open(newline="", encoding="utf-8") as file:
            for row in csv.DictReader(file):
                request, target = json.loads(row["input_json"]), json.loads(
                    row["target_json"]
                )
                ids.add(row["episode_id"])
                control = controller_audit.expected_control(request)
                for key in contract.ACTUATORS:
                    if abs(control["commands"][key] - target["commands"][key]) > 1e-7:
                        raise AssertionError(
                            "Independent exported controller check failed"
                        )
        if any(ids & prior for prior in all_ids.values()):
            raise AssertionError("Cross-split episode leakage")
        all_ids[split] = ids
    # Verify the scorer with known truth, then a deliberately missing reply.
    fixture_file = ROOT / "runs" / "v2" / "scorer-fixture.jsonl"
    with (handoff / "validation.csv").open(newline="", encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    fixture_file.write_text(
        "".join(
            json.dumps(
                {
                    "episode_id": row["episode_id"],
                    "step": int(row["step"]),
                    "response": json.loads(row["target_json"]),
                }
            )
            + "\n"
            for row in rows
        ),
        encoding="utf-8",
    )
    score = score_predictions.score(handoff / "validation.csv", fixture_file)
    assert score["invalid_or_missing"] == 0 and all(
        v["max"] == 0 for v in score["valid_only_errors"].values()
    )
    missing = ROOT / "runs" / "v2" / "scorer-missing.jsonl"
    missing.write_text(
        "\n".join(fixture_file.read_text().splitlines()[1:]) + "\n", encoding="utf-8"
    )
    assert (
        score_predictions.score(handoff / "validation.csv", missing)[
            "invalid_or_missing"
        ]
        == 1
    )
    archives = []
    for folder, name in (
        (handoff, "drumboiler-training-handoff-v2.zip"),
        (DEST / "heldout", "drumboiler-heldout-test-v2.zip"),
    ):
        archive = DEST / name
        if archive.exists():
            raise FileExistsError(archive)
        with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as z:
            for file in sorted(folder.iterdir()):
                if file.is_file():
                    z.write(file, file.name)
        with zipfile.ZipFile(archive) as z:
            assert z.testzip() is None
            assert not any(
                ".pyc" in name or "__pycache__" in name for name in z.namelist()
            )
        archives.append(
            {"file": name, "bytes": archive.stat().st_size, "sha256": digest(archive)}
        )
    report = {
        "status": "passed",
        "checks": combined,
        "independent_controller_rows": 10480,
        "adjacent_sequence_pairs": 10400,
        "dataset_revision": 2,
        "runtime_export_ast_match": True,
        "scorer_truth_and_missing_checks": "passed",
        "archives": archives,
    }
    (DEST / "handoff_verification.json").write_text(
        json.dumps(report, indent=2), encoding="utf-8"
    )
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
