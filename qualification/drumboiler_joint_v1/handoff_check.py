"""Run with ordinary Python: verify_bundle.py [train|validation]. No ML packages."""

import csv
import hashlib
import json
from pathlib import Path
import sys

import drumboiler_contract as contract
from controller_audit import expected_control
from sequence_audit import adjacent, equal


def verify(folder, splits=("train", "validation")):
    folder = Path(folder)
    manifest = folder / "checksums.json"
    if manifest.exists():
        for name, expected in json.loads(manifest.read_text(encoding="utf-8")).items():
            if hashlib.sha256((folder / name).read_bytes()).hexdigest() != expected:
                raise ValueError("File checksum mismatch: " + name)
    counts, episodes, signatures = {}, {}, set()
    for split in splits:
        ids, count, pairs = set(), 0, 0
        previous = {}
        with (folder / (split + ".csv")).open(newline="", encoding="utf-8") as source, (
            folder / (split + ".jsonl")
        ).open(encoding="utf-8") as formatted:
            for row in csv.DictReader(source):
                request, target = json.loads(row["input_json"]), json.loads(
                    row["target_json"]
                )
                contract.validate_input(request)
                contract.validate_result(request, target)
                record = {"input": request, "target": target}
                expected = expected_control(request)
                equal(expected["commands"], target["commands"], "controller")
                equal(
                    expected["controller_memory"],
                    target["controller_memory"],
                    "controller memory",
                )
                episode, step = row["episode_id"], int(row["step"])
                if episode in previous:
                    prior_step, prior = previous[episode]
                    if step != prior_step + 1:
                        raise ValueError("Nonconsecutive episode step")
                    adjacent(prior, record)
                    pairs += 1
                elif step != 0:
                    raise ValueError("Episode must start at step zero")
                previous[episode] = (step, record)
                example = json.loads(next(formatted))
                if example != {
                    "prompt": contract.render_prompt(request),
                    "completion": contract.compact(target),
                }:
                    raise ValueError("CSV/JSONL mismatch")
                signature = contract.compact(request)
                if signature in signatures:
                    raise ValueError("Duplicate prompt")
                signatures.add(signature)
                if row["split"] != split:
                    raise ValueError("Split mismatch")
                ids.add(row["episode_id"])
                count += 1
            if next(formatted, None) is not None:
                raise ValueError("Extra JSONL row")
        if any(ids & other for other in episodes.values()):
            raise ValueError("Episode leakage")
        episodes[split], counts[split] = ids, count
        if pairs != count - len(ids):
            raise ValueError("Incomplete sequence audit")
    return {
        "status": "passed",
        "rows": counts,
        "episodes": {k: len(v) for k, v in episodes.items()},
    }


if __name__ == "__main__":
    print(
        json.dumps(
            verify(
                Path(__file__).parent, tuple(sys.argv[1:]) or ("train", "validation")
            ),
            indent=2,
        )
    )
