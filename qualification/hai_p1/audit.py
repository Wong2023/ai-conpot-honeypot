"""Readiness evidence only: no model calls, training, repairs, or recording-4 parsing.

Run with ``python -m qualification.hai_p1.audit`` from the review worktree.
The immutable source inventory and frozen policy are checked before CSV values.
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import math
import platform
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import pandas as pd

from .manifest import (
    COMMANDS, CONTEXT_FIELDS, CROSSCHECK_ALIASES, DATASET_COMMIT, FIELDS,
    FORECAST_OFFSETS_SECONDS, GENERATED_FIELDS, NUMERIC_STATES,
)

EXPECTED_POLICY_SHA256 = "d0763a0b0f9ed412b03d9755925989f5f262e5878c874f41dd4e3706fc471bc2"


def sha256(path):
    h = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def write_new_json(path, value):
    with Path(path).open("x", encoding="utf-8", newline="\n") as stream:
        json.dump(value, stream, indent=2, allow_nan=False)
        stream.write("\n")


def unit_key(field):
    return "percent" if field.unit == "%" else field.unit


def utc_now():
    return datetime.now(timezone.utc).isoformat()


def number(value):
    return float(value) if np.isfinite(value) else None


def timestamp(value):
    if value == np.iinfo(np.int64).min:
        return None
    return str(np.datetime64(int(value), "s"))


def describe(values):
    values = np.asarray(values, dtype=float)
    values = values[np.isfinite(values)]
    if not len(values):
        return {"count": 0}
    return {"count": int(len(values)), "minimum": float(values.min()),
            "maximum": float(values.max()), "mean": float(values.mean()),
            "std": float(values.std()), "median": float(np.median(values)),
            "p95": float(np.quantile(values, .95))}


def quantize(values, precision):
    """One shared NumPy decimal-place quantizer for serialized numeric values."""
    decimals = int(round(-math.log10(precision)))
    if not math.isclose(precision, 10.0**(-decimals)):
        raise ValueError("Serialization precision must be a decimal power")
    return np.round(values, decimals)


def field_valid(values, field):
    good = np.isfinite(values)
    if field.minimum is not None:
        good &= values >= field.minimum
    if field.maximum is not None:
        good &= values <= field.maximum
    if field.value_type == "bool":
        good &= np.isin(values, (0, 1))
    return good


def constant_run_durations(values, times, valid):
    """Observed last-minus-first time in unchanged valid runs, split at every gap."""
    if not len(values):
        return np.array([], dtype=float)
    same_interval = (valid[1:] & valid[:-1] & (np.diff(times) == 1)
                     & (values[1:] == values[:-1]))
    starts = np.flatnonzero(valid & np.r_[True, ~same_interval])
    ends = np.flatnonzero(valid & np.r_[~same_interval, True])
    return times[ends]-times[starts]


def context_valid(times, row_valid, history=180, future=180):
    """Inclusive history/anchor/future; no invalid row or broken 1s interval."""
    n = len(times)
    result = np.zeros(n, dtype=bool)
    if n < history + future + 1:
        return result
    indices = np.arange(history, n - future)
    bad_rows = np.r_[0, np.cumsum(~np.asarray(row_valid, dtype=bool))]
    # break[j] denotes the invalid interval (j-1,j), not row j itself.
    breaks = np.r_[False, np.diff(times) != 1]
    bad_intervals = np.r_[0, np.cumsum(breaks)]
    left, right = indices-history, indices+future
    result[indices] = ((bad_rows[right+1]-bad_rows[left] == 0)
                       & (bad_intervals[right+1]-bad_intervals[left+1] == 0))
    return result


def meaningful_events(values, times, valid, threshold):
    """Cumulative departure from last accepted anchor; gaps/invalid reset it."""
    result = []
    anchor = None
    for i, value in enumerate(values):
        if not valid[i]:
            anchor = None
            continue
        if anchor is None or (i > 0 and times[i] - times[i-1] != 1):
            anchor = float(value)
            continue
        difference = float(value)-anchor
        if abs(difference) + 1e-10 >= threshold:
            result.append((i, anchor, 1 if difference > 0 else -1))
            anchor = float(value)
    return result


def sustained(values, index, valid, tolerance, dwell=60):
    end = index+dwell+1
    return bool(end <= len(values) and valid[index:end].all()
                and np.all(np.abs(values[index:end]-values[index]) <= tolerance+1e-10))


def nonoverlap_indices(mask, history=180, future=180):
    """Greedy earliest complete windows; their history+future rows never overlap."""
    result, next_anchor = [], 0
    for i in np.flatnonzero(mask):
        if i >= next_anchor:
            result.append(int(i))
            next_anchor = int(i) + history + future + 1
    return result


def future_extrema(values, horizon):
    series = pd.Series(values[::-1])
    return (series.rolling(horizon+1, min_periods=horizon+1).min().to_numpy()[::-1],
            series.rolling(horizon+1, min_periods=horizon+1).max().to_numpy()[::-1])


def held_masks(values, fields, eligible, tolerances, horizon=180):
    exact, approximate = eligible.copy(), eligible.copy()
    for field in fields:
        column = values[field.tag]
        rounded = quantize(column, field.precision)
        low, high = future_extrema(rounded, horizon)
        exact &= (low == rounded) & (high == rounded)
        low, high = future_extrema(column, horizon)
        tol = tolerances[unit_key(field)]
        approximate &= (low >= column-tol-1e-10) & (high <= column+tol+1e-10)
    return exact, approximate


def scan_csv(path, retained):
    """Bounded chunk parsing; all columns checked, only selected numeric arrays retained."""
    path = Path(path)
    if "train4" in path.name or "test" in path.name:
        raise ValueError("Only fitting/development normal recordings may be parsed")
    with path.open("r", encoding="utf-8-sig", newline="") as stream:
        header = next(csv.reader(stream))
    if len(header) != len(set(header)):
        raise ValueError("Duplicate CSV column names")
    time_column = header[0]
    if time_column.lower() not in ("time", "timestamp", "datetime"):
        raise ValueError(f"Unrecognized timestamp column: {time_column}")
    stats, arrays, times = {}, {key: [] for key in retained if key in header}, []
    total = invalid_timestamps = 0
    for chunk in pd.read_csv(path, chunksize=15000, low_memory=False):
        parsed_time = pd.to_datetime(chunk[time_column], errors="coerce")
        invalid_timestamps += int(parsed_time.isna().sum())
        # NaT remains int64-min rather than becoming a plausible time.
        time_values = parsed_time.to_numpy(dtype="datetime64[s]").astype(np.int64)
        times.append(time_values)
        total += len(chunk)
        for column in header[1:]:
            raw = chunk[column]
            numeric = pd.to_numeric(raw, errors="coerce").to_numpy(dtype=float)
            finite = np.isfinite(numeric)
            current = stats.setdefault(column, {"missing": 0, "nonnumeric": 0,
                "nonfinite_nonmissing": 0, "finite": 0, "minimum": None,
                "maximum": None, "value_524320_count": 0, "values_up_to_64": set(),
                "more_than_64_values": False})
            missing = raw.isna().to_numpy()
            current["missing"] += int(missing.sum())
            current["nonnumeric"] += int((np.isnan(numeric) & ~missing).sum())
            current["nonfinite_nonmissing"] += int((~finite & ~missing).sum())
            current["finite"] += int(finite.sum())
            current["value_524320_count"] += int((numeric == 524320).sum())
            if finite.any():
                lower, upper = float(numeric[finite].min()), float(numeric[finite].max())
                current["minimum"] = lower if current["minimum"] is None else min(current["minimum"], lower)
                current["maximum"] = upper if current["maximum"] is None else max(current["maximum"], upper)
                if not current["more_than_64_values"]:
                    vals = np.unique(numeric[finite])
                    current["values_up_to_64"].update(float(x) for x in vals[:65])
                    if len(current["values_up_to_64"]) > 64 or len(vals) > 64:
                        current["more_than_64_values"] = True
                        current["values_up_to_64"].clear()
            if column in arrays:
                arrays[column].append(numeric.copy())
    for item in stats.values():
        item["values_up_to_64"] = sorted(item["values_up_to_64"])
    times = np.concatenate(times) if times else np.array([], dtype=np.int64)
    arrays = {key: np.concatenate(parts) for key, parts in arrays.items()}
    delta = np.diff(times)
    deltas, counts = np.unique(delta, return_counts=True)
    summary = {"file": str(path), "rows": total, "columns": len(header)-1,
        "timestamp_column": time_column, "first_timestamp": timestamp(times[0]) if total else None,
        "last_timestamp": timestamp(times[-1]) if total else None,
        "invalid_timestamps": invalid_timestamps,
        "duplicate_timestamps": int(total-len(np.unique(times))),
        "nonincreasing_intervals": int((delta <= 0).sum()),
        "gaps_over_1s": int((delta > 1).sum()),
        "cadence_counts": {str(int(d)): int(c) for d,c in zip(deltas, counts)},
        "column_quality": stats}
    return times, arrays, summary


def paired_comparison(t1, v1, t2, v2, precision):
    if len(np.unique(t1)) != len(t1) or len(np.unique(t2)) != len(t2):
        return {"status": "refused_duplicate_timestamps"}
    joined, first, second = np.intersect1d(t1, t2, return_indices=True)
    x, y = v1[first], v2[second]
    valid = np.isfinite(x) & np.isfinite(y)
    difference = np.abs(x[valid]-y[valid])
    mismatches = np.flatnonzero(valid & (np.abs(x-y) > precision+1e-10))[:3]
    return {"status": "joined_by_timestamp", "joined_rows": len(joined),
        "canonical_only": len(t1)-len(joined), "ordinary_only": len(t2)-len(joined),
        "finite_pairs": int(valid.sum()), "exact_equal_pairs": int((x[valid] == y[valid]).sum()),
        "within_serialization_resolution_pairs": int((difference <= precision+1e-10).sum()),
        "absolute_difference": describe(difference),
        "example_mismatches": [{"timestamp": timestamp(joined[i]), "canonical": float(x[i]),
                                "ordinary": float(y[i])} for i in mismatches]}


def audit_recording(number_, source_root, policy, event_stream):
    canonical_path = source_root / "haiend-23.05" / f"end-train{number_}.csv"
    ordinary_path = source_root / "hai-23.05" / f"hai-train{number_}.csv"
    times, values, quality = scan_csv(canonical_path, [f.tag for f in FIELDS])
    n = len(times)
    valid = np.ones(n, dtype=bool)
    field_reports = {}
    for field in FIELDS:
        if field.tag not in values:
            values[field.tag] = np.full(n, np.nan)
        column = values[field.tag]
        good = field_valid(column, field)
        if field.is_command or field.role in ("numeric_state", "boolean_feedback"):
            valid &= good
        report = {**field.to_dict(), "present": field.tag in quality["column_quality"],
            "invalid_rows": int((~good).sum()), "observed": describe(column),
            "raw_adjacent_changes": int(((column[1:] != column[:-1]) & good[1:] & good[:-1]
                                         & (np.diff(times) == 1)).sum())}
        if np.isfinite(column).any():
            quantized = quantize(column[good], field.precision)
            errors = quantized-column[good]
            report["serialization_error"] = {"absolute": describe(np.abs(errors)),
                                              "rmse": float(np.sqrt(np.mean(errors**2))) if len(errors) else None}
        report["raw_constant_run_duration_seconds"] = describe(constant_run_durations(column, times, good))
        field_reports[field.tag] = report
    valid &= times != np.iinfo(np.int64).min
    eligible = context_valid(times, valid)
    command_reports = {}
    all_change = np.zeros((n, len(COMMANDS)), dtype=bool)
    for j, field in enumerate(COMMANDS):
        col = values[field.tag]
        all_change[1:,j] = (quantize(col[1:], field.precision) != quantize(col[:-1], field.precision))
    for field in COMMANDS:
        column = values[field.tag]
        key = unit_key(field)
        threshold = (policy["commands"]["boolean_meaningful_change"] if field.value_type == "bool"
                     else policy["commands"]["analog_meaningful_change"][key])
        command_valid = field_valid(column, field)
        events = meaningful_events(column, times, command_valid, threshold)
        report = {"threshold": threshold, "raw_adjacent_changes": field_reports[field.tag]["raw_adjacent_changes"],
                  "meaningful_up": 0, "meaningful_down": 0, "sustained_up": 0, "sustained_down": 0,
                  "valid_context_events": 0, "initial_state_coverage": {}, "response_delta_summary": {}}
        selected = []
        for index, anchor, direction in events:
            suffix = "up" if direction == 1 else "down"
            report["meaningful_"+suffix] += 1
            context_ok = bool(eligible[index])
            report["valid_context_events"] += int(context_ok)
            dwell_ok = sustained(column, index, command_valid,
                                 policy["commands"]["dwell_tolerance"][key],
                                 policy["commands"]["minimum_dwell_seconds"])
            qualified = context_ok and dwell_ok
            report["sustained_"+suffix] += int(qualified)
            event = {"recording": number_, "row_index_zero_based": index, "timestamp": timestamp(times[index]),
                     "command": field.tag, "direction": suffix, "prior_threshold_anchor": anchor,
                     "previous_sample": number(column[index-1]), "event_value": float(column[index]),
                     "context_valid": context_ok, "dwell_valid": dwell_ok, "qualifies": qualified}
            if qualified:
                selected.append(index)
                event["initial_measurements_and_feedback"] = {f.tag: float(values[f.tag][index]) for f in GENERATED_FIELDS}
                event["context_values"] = {f.tag: number(values[f.tag][index]) for f in CONTEXT_FIELDS}
                event["invalid_context_fields"] = [f.tag for f in CONTEXT_FIELDS
                    if not field_valid(np.asarray([values[f.tag][index]]), f)[0]]
                event["other_command_changes_next_180s"] = {
                    f.tag: int(all_change[index+1:index+181,j].sum()) for j,f in enumerate(COMMANDS) if f.tag != field.tag}
                event["sensor_deltas"] = {str(offset): {f.tag: float(values[f.tag][index+offset]-values[f.tag][index])
                                          for f in NUMERIC_STATES} for offset in FORECAST_OFFSETS_SECONDS}
            event_stream.write(json.dumps(event, allow_nan=False)+"\n")
        if selected:
            indices = np.asarray(selected)
            report["initial_state_coverage"] = {f.tag: describe(values[f.tag][indices]) for f in GENERATED_FIELDS}
            report["response_delta_summary"] = {str(offset): {f.tag: describe(values[f.tag][indices+offset]-values[f.tag][indices])
                                    for f in NUMERIC_STATES} for offset in FORECAST_OFFSETS_SECONDS}
        command_reports[field.tag] = report
    exact, approx = held_masks(values, COMMANDS, eligible,
                              policy["held_commands"]["approximate_diagnostic_only"],
                              policy["held_commands"]["duration_seconds"])
    held = {}
    for name, mask in (("exact", exact), ("approximate_diagnostic_only", approx)):
        selected = nonoverlap_indices(mask)
        held[name] = {"candidate_anchor_count": int(mask.sum()),
                      "nonoverlapping_windows": len(selected),
                      "nonoverlap_definition": "inclusive 180s history + anchor + 180s future; no shared rows",
                      "selected_anchor_timestamps": [timestamp(times[i]) for i in selected],
                      "initial_state_coverage": {f.tag: describe(values[f.tag][selected]) for f in GENERATED_FIELDS}}
    # Drop unused all-change array before loading ordinary-source arrays.
    del all_change
    ordinary_tags = set(CROSSCHECK_ALIASES.values()) | {"P1_SOL01D", "P1_SOL03D", "P1_PIT01_HH", "P1_PP04"}
    ordinary_times, ordinary_values, ordinary_quality = scan_csv(ordinary_path, ordinary_tags)
    comparisons = {}
    for tag, alias in CROSSCHECK_ALIASES.items():
        comparisons[tag+" / "+alias] = (paired_comparison(times, values[tag], ordinary_times, ordinary_values[alias],
                                                       field_reports[tag]["precision"])
            if alias in ordinary_values else {"status": "ordinary_field_missing"})
    # Expose conflicting manual aliases as explicit alternatives, never automatically select one.
    for tag, alias in (("DM-TIT02", "P1_TIT03"), ("DM-TWIT-03", "P1_TIT02")):
        if alias in ordinary_values:
            comparisons["manual_alias_alternative: "+tag+" / "+alias] = paired_comparison(
                times, values[tag], ordinary_times, ordinary_values[alias], .01)
    comparisons["cooling_frequency_vs_percent"] = {"status": "no_unit_conversion_assumed",
        "DM-PP04-AO_Hz": describe(values["DM-PP04-AO"]),
        "P1_PP04_percent": describe(ordinary_values.get("P1_PP04", []))}
    return {"recording": number_, "canonical_quality": quality, "ordinary_quality": ordinary_quality,
            "fields": field_reports, "commands": command_reports, "held_commands": held,
            "timestamp_crosschecks": comparisons, "eligible_180s_history_future_anchors": int(eligible.sum())}


def evaluate(records, policy):
    failures, command_status = [], {}
    for field in COMMANDS:
        checks = {}
        for partition in ("fitting", "development"):
            selected = [r for r in records if r["recording"] in policy["partitions"][partition]]
            totals = {key: sum(r["commands"][field.tag][key] for r in selected)
                      for key in ("meaningful_up", "meaningful_down", "sustained_up", "sustained_down")}
            totals["pass"] = all(totals["meaningful_"+d] >= policy["commands"]["minimum_each_direction"][partition]
                                 and totals["sustained_"+d] >= policy["commands"]["minimum_sustained_events_each_direction"][partition]
                                 for d in ("up", "down"))
            checks[partition] = totals
            if not totals["pass"]:
                failures.append({"kind": "command_coverage", "tag": field.tag, "partition": partition, "counts": totals})
        command_status[field.tag] = checks
    for partition in ("fitting", "development"):
        count = sum(r["held_commands"]["exact"]["nonoverlapping_windows"] for r in records
                    if r["recording"] in policy["partitions"][partition])
        minimum = policy["held_commands"]["minimum_nonoverlapping_windows"][partition]
        if count < minimum:
            failures.append({"kind": "exact_held_command_coverage", "partition": partition, "count": count, "required": minimum})
    for record in records:
        q = record["canonical_quality"]
        for key in ("invalid_timestamps", "duplicate_timestamps", "nonincreasing_intervals", "gaps_over_1s"):
            if q[key]:
                failures.append({"kind": "canonical_time_quality", "recording": record["recording"], "field": key, "count": q[key]})
        for tag, field in record["fields"].items():
            if field["invalid_rows"] or not field["present"]:
                failures.append({"kind": "canonical_field_quality", "recording": record["recording"], "tag": tag,
                                 "invalid_rows": field["invalid_rows"], "present": field["present"]})
    assignments = {}
    for field in FIELDS:
        reports = [r["fields"][field.tag] for r in records]
        invalid = any(r["invalid_rows"] or not r["present"] for r in reports)
        fixed_values = {r["observed"].get("minimum") for r in reports}
        fixed = (not invalid and len(fixed_values) == 1
                 and all(r["observed"].get("minimum") == r["observed"].get("maximum") for r in reports))
        if invalid:
            status, reason = "unresolved", "Missing/invalid canonical values"
        elif field.is_command:
            qualified = all(x["pass"] for x in command_status[field.tag].values())
            status = "supported_command" if qualified else ("fixed_operating_condition" if fixed else "unresolved")
            reason = "Passes minimum coverage only; causality not established" if qualified else "Required writable command lacks frozen coverage; slot remains reserved"
        elif field.role in ("numeric_state", "boolean_feedback"):
            status, reason = "generated_measurement_or_feedback", "Candidate target with valid values; model generation not tested"
        else:
            status = "fixed_operating_condition" if fixed else "unresolved"
            reason = "Fixed in all audited recordings only" if fixed else "Changing context needs runtime source or generated-state decision"
        assignments[field.tag] = {"status": status, "reason": reason, "constant_across_audited_recordings": fixed,
                                  "fixed_value": next(iter(fixed_values)) if fixed else None}
    # Even a mechanical pass needs physical-driver review; this tool cannot assert causal sufficiency.
    return {"decision": "FAIL" if failures else "NOT_APPROVED_PENDING_DRIVER_REVIEW",
            "failures": failures, "command_partition_counts": command_status, "field_assignments": assignments,
            "model_training_authorized": False, "runtime_changes_authorized": False,
            "causal_sufficiency": "Not established by coverage counts or correlations"}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sources", type=Path, default=Path("data/hai-p1/sources"))
    parser.add_argument("--output", type=Path, default=Path("data/hai-p1/audit-20261030"))
    args = parser.parse_args()
    policy_path = Path(__file__).with_name("readiness-policy.json")
    policy_hash = sha256(policy_path)
    if policy_hash != EXPECTED_POLICY_SHA256:
        raise ValueError("Frozen policy hash mismatch")
    policy = json.loads(policy_path.read_text(encoding="utf-8-sig"))
    if policy["dataset_commit"] != DATASET_COMMIT:
        raise ValueError("Dataset commit mismatch")
    manifest_path = args.sources / "source-manifest.json"
    source_manifest = json.loads(manifest_path.read_text(encoding="utf-8-sig"))
    if source_manifest["commit"] != DATASET_COMMIT:
        raise ValueError("Source manifest commit mismatch")
    inventory = source_manifest["files"]
    if isinstance(inventory, dict):
        inventory = [dict(item, path=key) for key,item in inventory.items()]
    indexed = {item["path"]: item for item in inventory}
    verified = []
    for recording in (1, 2, 3):
        for folder, prefix in (("haiend-23.05", "end"), ("hai-23.05", "hai")):
            relative = f"{folder}/{prefix}-train{recording}.csv"
            item, path = indexed[relative], args.sources / relative
            digest = sha256(path)
            expected = item.get("sha256", item.get("content_sha256"))
            size = item.get("size", item.get("size_bytes"))
            if (digest != expected or path.stat().st_size != size or not item.get("lfs_verified")
                    or item.get("lfs_sha256") != digest or item.get("lfs_size") != size):
                raise ValueError(f"Source hash/size mismatch: {relative}")
            verified.append({"path": relative, "sha256": digest, "size": size})
    final_inventory = [indexed[f"{folder}/{prefix}-train4.csv"] for folder,prefix in
                       (("haiend-23.05", "end"), ("hai-23.05", "hai"))]
    if not all(item.get("lfs_verified") and item["sha256"] == item["lfs_sha256"]
               and item["size"] == item["lfs_size"] for item in final_inventory):
        raise ValueError("Recording 4 acquisition/hash inventory incomplete")
    args.output.mkdir(parents=True, exist_ok=True)
    provenance = {"started_utc": utc_now(), "policy_sha256": policy_hash,
        "auditor_sha256": sha256(__file__), "tests_sha256": sha256(Path(__file__).with_name("test_audit.py")),
        "candidate_manifest_sha256": sha256(Path(__file__).with_name("manifest.py")),
        "source_manifest_sha256": sha256(manifest_path), "dataset_commit": DATASET_COMMIT,
        "verified_sources": verified, "python": platform.python_version(),
        "numpy": np.__version__, "pandas": pd.__version__,
        "parsed_recordings": [1,2,3], "recording4_values_accessed": False,
        "recording4_inventory_hashes": [{"path": item["path"], "sha256": item["sha256"]} for item in final_inventory],
        "event_context_validity": "37 modeled commands/measurements/feedback;13 extra context fields assessed separately",
        "event_interpretation": "Observed associations with concurrent controls; not causal treatment effects",
        "nonoverlap_interpretation": "Full history and future inclusive windows share no rows",
        "serialization_quantizer": "numpy.round(values, decimal_places); same method for errors, held commands and concurrent changes"}
    write_new_json(args.output / "run-start.json", provenance)
    records = []
    with (args.output / "command-events.jsonl").open("x", encoding="utf-8") as stream:
        for recording in (1,2,3):
            print(f"Auditing recording {recording}", flush=True)
            result = audit_recording(recording, args.sources, policy, stream)
            stream.flush()
            write_new_json(args.output / f"recording-{recording}.json", result)
            records.append(result)
    result = {"provenance": provenance, "completed_utc": utc_now(), "policy": policy,
              "recordings": records, "readiness": evaluate(records, policy)}
    write_new_json(args.output / "audit.json", result)
    print(json.dumps({"decision": result["readiness"]["decision"],
                      "failure_count": len(result["readiness"]["failures"]),
                      "output": str(args.output / "audit.json")}))


if __name__ == "__main__":
    main()
