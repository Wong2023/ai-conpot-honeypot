"""Replay every exported teacher sequence through the real Conpot store; no inference."""

import csv
import argparse
import json
from pathlib import Path
from types import SimpleNamespace

from . import gpt41_validation as g
from .sequence_audit import equal


def main(output=None):
    directory = Path(output) if output else g.ROOT / "runs/v2/runtime-replay"
    directory.mkdir(parents=True, exist_ok=False)
    clock = [0.0]
    store = g.DrumBoilerStore(directory / "state.private.json", clock=lambda: clock[0])
    counts = {}
    episodes = {}
    total = 0
    for split, folder in (
        ("train", "handoff"),
        ("validation", "handoff"),
        ("test", "heldout"),
    ):
        count = 0
        ids = set()
        current = None
        with (g.DATASET / folder / (split + ".csv")).open(
            newline="", encoding="utf-8"
        ) as source:
            for raw in csv.DictReader(source):
                request = json.loads(raw["input_json"])
                target = json.loads(raw["target_json"])
                clock[0] = request["start_seconds"]
                if raw["episode_id"] != current:
                    g.seed_store(store, request)
                    current = raw["episode_id"]
                    ids.add(current)
                else:
                    g.apply_config(store, request)
                end = request["start_seconds"] + request["elapsed_seconds"]
                dispatched = store.request(end)["input"]
                equal(dispatched, request, current + ":" + raw["step"])
                assessed = g.score(dispatched, target, {"result": target})
                if not assessed["pass"]:
                    raise AssertionError((current, raw["step"], assessed))
                backend = SimpleNamespace(advance=lambda _: target, last_metrics={})
                if not g.SimulationRuntime(store, backend).step(end):
                    raise AssertionError("Runtime rejected teacher sequence")
                count += 1
        counts[split] = count
        episodes[split] = len(ids)
        total += count
        print(
            json.dumps({"split": split, "rows": count, "episodes": len(ids)}),
            flush=True,
        )
    result = {
        "status": "passed",
        "rows": counts,
        "episodes": episodes,
        "total_transitions": total,
        "model_calls": 0,
        "checks": [
            "full runtime input parity",
            "complete state and memory carry",
            "manual commands and AUTO modes",
            "spoof and release event application",
            "teacher output acceptance",
        ],
    }
    (directory / "report.json").write_text(
        json.dumps(result, indent=2), encoding="utf-8"
    )
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--output")
    main(parser.parse_args().output)
