"""Check state carried between rows, independently of single-row labels."""

import math


def equal(left, right, path="state"):
    if isinstance(left, dict):
        if not isinstance(right, dict) or left.keys() != right.keys():
            raise ValueError(f"Sequence keys differ: {path}")
        for key in left:
            equal(left[key], right[key], path + "." + key)
    elif isinstance(left, bool):
        if type(right) is not bool or left != right:
            raise ValueError(f"Sequence flag differs: {path}")
    elif isinstance(left, (int, float)):
        if not math.isclose(left, right, abs_tol=1e-7, rel_tol=1e-10):
            raise ValueError(f"Sequence value differs: {path}: {left} != {right}")
    elif left != right:
        raise ValueError(f"Sequence value differs: {path}")


def adjacent(previous, current):
    """Events may change configuration, but cannot replace private carried state."""
    before, output = previous["input"], previous["target"]
    after = current["input"]
    equal(
        before["start_seconds"] + before["elapsed_seconds"],
        after["start_seconds"],
        "time",
    )
    equal(output["actual"], after["actual_start"], "actual")
    equal(output["commands"], after["prior_commands"], "commands")
    equal(output["controller_memory"], after["controller_memory"], "memory")
