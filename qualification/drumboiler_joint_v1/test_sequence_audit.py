"""Regression for the delivered v1 memory discontinuity; no model calls."""

import copy
import csv
import json
from pathlib import Path

import pytest

from .sequence_audit import adjacent


def first_pair(version):
    path = (
        Path(__file__).resolve().parents[2]
        / "artifacts"
        / f"drumboiler-dataset-20261104-v{version}"
        / "handoff"
        / "validation.csv"
    )
    with path.open(newline="", encoding="utf-8") as source:
        rows = csv.DictReader(source)
        return [
            {
                "input": json.loads(row["input_json"]),
                "target": json.loads(row["target_json"]),
            }
            for row in (next(rows), next(rows))
        ]


def test_original_delivered_sequence_is_rejected():
    with pytest.raises(ValueError, match="memory.previous_error"):
        adjacent(*first_pair(1))


def test_regenerated_sequence_is_consistent():
    adjacent(*first_pair(2))


@pytest.mark.parametrize("key", ["actual_start", "prior_commands", "controller_memory"])
def test_corrupt_carried_state_is_detected(key):
    previous, current = copy.deepcopy(first_pair(2))
    if key == "actual_start":
        current["input"][key]["pressure_bar"] += 0.1
    elif key == "prior_commands":
        current["input"][key]["heat_MW"] += 0.1
    else:
        current["input"][key]["previous_error"]["heat_MW"] += 0.1
    with pytest.raises(ValueError, match="Sequence value differs"):
        adjacent(previous, current)
