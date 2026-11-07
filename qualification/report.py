"""Audit a completed qualification directory without model calls or source changes.

Usage: python -m qualification.report RUN_DIRECTORY [--output audit.json]
Only the optional new output file is written. This is conditional behavioral
qualification evidence, not evidence of physical accuracy or a completed migration.
"""

import argparse
from collections import Counter
from datetime import datetime
import hashlib
import json
import math
from pathlib import Path
import re
import struct
import sys

VERSION = "1.1.0"
SEEDS = (13, 17, 23)
OFFSETS = tuple(range(0, 181, 30))
BOUNDS = {"temperature": (20, 95), "pressure": (0, 10), "water_level": (0, 100)}
CATEGORIES = (
    "steady",
    "pumpchanges",
    "shortpulses",
    "sensoroverrides",
    "boundaries",
    "conflicting_histories",
)
SEMANTIC_EPSILON = 1e-6


class EvidenceError(ValueError):
    """Evidence is missing, malformed or internally inconsistent."""


def _pairs(pairs):
    value = {}
    for key, item in pairs:
        if key in value:
            raise EvidenceError("duplicate_json_key:" + key)
        value[key] = item
    return value


def _constant(value):
    raise EvidenceError("nonfinite_json_constant:" + value)


def parse(text):
    return json.loads(text, object_pairs_hook=_pairs, parse_constant=_constant)


def _number(value):
    try:
        return type(value) in (int, float) and math.isfinite(value)
    except (OverflowError, TypeError):
        return False


def _same_number(left, right):
    return (
        _number(left)
        and _number(right)
        and math.isclose(left, right, rel_tol=1e-9, abs_tol=1e-6)
    )


def nearest_rank(values, percentile):
    if not values:
        return None
    ordered = sorted(values)
    return ordered[math.ceil(percentile * len(ordered)) - 1]


def distribution(values):
    return {
        "count": len(values),
        "total": sum(values),
        "min": min(values) if values else None,
        "p50": nearest_rank(values, 0.5),
        "p95": nearest_rank(values, 0.95),
        "max": max(values) if values else None,
    }


def sha256(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def _anchor_tolerance(value):
    bits = struct.unpack("!I", struct.pack("!f", abs(float(value))))[0]
    low = struct.unpack("!f", struct.pack("!I", bits))[0]
    high = struct.unpack("!f", struct.pack("!I", bits + 1))[0]
    return max(1e-5, 2 * (high - low))


def check_plan(text, scenario):
    """Independent raw-output schema, anchor and frozen-rule assessment."""
    plan = parse(text)
    if type(plan) is not dict or set(plan) != {"rows", "episode_context"}:
        raise EvidenceError("top_level_schema")
    rows = plan["rows"]
    if type(rows) is not list or len(rows) != 7:
        raise EvidenceError("row_count")
    anchor = scenario["input"]["anchor"]
    for index, (row, offset) in enumerate(zip(rows, OFFSETS)):
        if type(row) is not dict or set(row) != {"offset_s", *BOUNDS}:
            raise EvidenceError("row_schema:" + str(index))
        if type(row["offset_s"]) is not int or row["offset_s"] != offset:
            raise EvidenceError("offset:" + str(index))
        for sensor, (low, high) in BOUNDS.items():
            value = row[sensor]
            if not _number(value):
                raise EvidenceError("non_numeric_or_non_finite:" + sensor)
            if not low <= value <= high:
                raise EvidenceError("range:" + sensor)
            if not index and abs(value - anchor[sensor]) > _anchor_tolerance(
                anchor[sensor]
            ):
                raise EvidenceError("anchor:" + sensor)
    context = plan["episode_context"]
    if type(context) is not dict or set(context) != {"summary", "history_ids"}:
        raise EvidenceError("context_schema")
    if type(context["summary"]) is not str or not 1 <= len(context["summary"]) <= 300:
        raise EvidenceError("context_summary_length")
    ids = context["history_ids"]
    if (
        type(ids) is not list
        or len(ids) > 15
        or any(type(item) is not str or not 1 <= len(item) <= 64 for item in ids)
    ):
        raise EvidenceError("context_history_ids")
    rows[0].update(anchor)
    failures = []
    if ids != [item["id"] for item in scenario["input"]["history"]]:
        failures.append("history_ids")
    by_time = {row["offset_s"]: row for row in rows}
    for index, rule in enumerate(scenario["expectations"]):
        sensor = rule["sensor"]
        if rule["rule"] == "delta":
            values = [by_time[rule["to_s"]][sensor] - by_time[rule["from_s"]][sensor]]
        elif rule["rule"] == "range":
            values = [
                row[sensor]
                for row in rows
                if rule["from_s"] <= row["offset_s"] <= rule["to_s"]
            ]
        else:
            raise EvidenceError("unknown_frozen_rule")
        if not values or any(
            not rule["min"] - SEMANTIC_EPSILON <= item <= rule["max"] + SEMANTIC_EPSILON
            for item in values
        ):
            failures.append(f"rule:{index}:{sensor}:{rule['rule']}")
    return plan, failures


def _playback(plan):
    output = []
    for offset in range(0, 181, 2):
        left_index = min(offset // 30, 5)
        left, right = plan["rows"][left_index : left_index + 2]
        fraction = (offset - left["offset_s"]) / 30
        output.append(
            dict(
                offset_s=offset,
                **{
                    sensor: left[sensor] + fraction * (right[sensor] - left[sensor])
                    for sensor in BOUNDS
                },
            )
        )
    return output


def audit(directory, dataset_path=None, prompt_path=None):
    """Read archived artifacts and return an independently derived audit report."""
    root = Path(directory).resolve()
    issues = []
    hashes = {}

    def issue(message):
        issues.append(message)

    def artifact(name):
        path = (root / name).resolve()
        if not path.is_relative_to(root):
            raise EvidenceError("artifact_outside_run_directory")
        return path

    def read(name, required=True, text=False):
        try:
            encoding = (
                "utf-8" if name.endswith((".raw", ".generated.txt")) else "utf-8-sig"
            )
            content = artifact(name).read_bytes().decode(encoding)
            return content if text else parse(content)
        except (OSError, ValueError, TypeError) as error:
            if required:
                issue(name + ": " + str(error))
            return None

    def dictionary(name):
        value = read(name)
        if type(value) is not dict:
            issue(name + ": expected_object")
            return {}
        return value

    manifest = dictionary("manifest.json")
    summary = dictionary("summary.json")
    provenance = dictionary("provenance.json")
    before = dictionary("monitor-before.json")
    prompt = read("prompt.txt", text=True)
    cases = read("scenarios.json")
    if type(cases) is not list:
        issue("scenarios.json: expected_scenario_array")
        cases = []
    try:
        case_map = {case["id"]: case for case in cases}
        if (
            len(cases) != 30
            or len(case_map) != 30
            or Counter(case["category"] for case in cases)
            != dict.fromkeys(CATEGORIES, 5)
            or any(case.get("mandatory") is not True for case in cases)
            or any(
                not re.fullmatch(r"[A-Za-z0-9_-]{1,100}", case["id"]) for case in cases
            )
        ):
            issue(
                "scenarios.json: expected_30_unique_mandatory_cases_in_six_categories"
            )
        for case in cases:
            if set(case["input"]["anchor"]) != set(BOUNDS) or not case["expectations"]:
                issue("scenarios.json: missing_anchor_or_expectations:" + case["id"])
    except (KeyError, TypeError, AttributeError):
        issue("scenarios.json: invalid_scenario_schema")
        case_map = {}
    if manifest.get("seeds") != list(SEEDS):
        issue("manifest.json: seeds_must_be_13_17_23")
    files = manifest.get("files")
    if type(files) is not dict:
        issue("manifest.json: files_must_be_an_object")
        files = {}
    selected = manifest.get("selected_inputs")
    has_selection = "selected_inputs" in manifest
    identities = {}
    if has_selection and (
        type(selected) is not dict or set(selected) != {"dataset", "prompt"}
    ):
        issue("manifest.json: selected_inputs_schema")
        selected = {}
    if has_selection and provenance.get("selected_inputs") != selected:
        issue("provenance.json: selected_inputs_differ_from_manifest")
    for kind, legacy_path in (
        ("dataset", "qualification/scenarios.json"),
        ("prompt", "qualification/prompt.txt"),
    ):
        if has_selection:
            identity = selected.get(kind)
            if (
                type(identity) is not dict
                or set(identity) != {"path", "sha256"}
                or type(identity.get("path")) is not str
                or not identity["path"]
                or "\\" in identity["path"]
                or ":" in identity["path"]
                or any(part in ("", ".", "..") for part in identity["path"].split("/"))
                or type(identity.get("sha256")) is not str
                or not re.fullmatch(r"[0-9a-f]{64}", identity["sha256"])
            ):
                issue("manifest.json: invalid_selected_input:" + kind)
                identities[kind] = {"path": None, "sha256": None}
                continue
            identities[kind] = dict(identity)
            if files.get(identity["path"]) != identity["sha256"]:
                issue("manifest.json: selected_input_hash_disagrees_with_files:" + kind)
        else:
            identities[kind] = {"path": legacy_path, "sha256": files.get(legacy_path)}
            if type(identities[kind]["sha256"]) is not str or not re.fullmatch(
                r"[0-9a-f]{64}", identities[kind]["sha256"]
            ):
                issue("manifest.json: legacy_input_hash_missing_or_invalid:" + kind)

    snapshot_verified = False
    archived_dataset = None
    if has_selection:
        archived_dataset = read("dataset.json")
        try:
            if sha256(artifact("dataset.json")) != identities["dataset"]["sha256"]:
                issue("archived_selected_dataset_hash_mismatch")
        except OSError as error:
            issue("archived_selected_dataset: " + str(error))
    if dataset_path is None:
        dataset_path = (
            artifact("dataset.json")
            if has_selection
            else Path(__file__).with_name("scenarios.json")
        )
    try:
        dataset = parse(Path(dataset_path).read_text(encoding="utf-8-sig"))
        expected_hash = identities["dataset"]["sha256"]
        if sha256(dataset_path) != expected_hash:
            issue("frozen_dataset_hash_mismatch")
        elif (
            dataset["scenarios"] != cases
            or dataset["evaluation_seeds"] != list(SEEDS)
            or dataset["freeze"]["status"] != "frozen"
            or (has_selection and dataset != archived_dataset)
        ):
            issue("archived_scenarios_do_not_match_frozen_dataset")
        else:
            snapshot_verified = True
    except (OSError, ValueError, KeyError, TypeError) as error:
        issue("frozen_dataset: " + str(error))

    prompt_verified = False
    prompt_archive_mode = None
    try:
        archived_prompt_bytes = artifact("prompt.txt").read_bytes()
        # Path.read_text(encoding="utf-8-sig"), used by the runner, normalizes
        # text newlines. Preserve bytes for hashes; normalize only model text.
        prompt = (
            archived_prompt_bytes.decode("utf-8-sig")
            .replace("\r\n", "\n")
            .replace("\r", "\n")
        )
        expected_prompt_hash = identities["prompt"]["sha256"]
        archive_hash = hashlib.sha256(archived_prompt_bytes).hexdigest()
        if archive_hash == expected_prompt_hash:
            prompt_verified = True
            prompt_archive_mode = "exact_bytes"
        elif has_selection:
            issue("archived_selected_prompt_hash_mismatch")
        else:
            legacy_prompt = (
                Path(prompt_path)
                if prompt_path is not None
                else Path(__file__).with_name("prompt.txt")
            )
            legacy_bytes = legacy_prompt.read_bytes()
            legacy_text = (
                legacy_bytes.decode("utf-8-sig")
                .replace("\r\n", "\n")
                .replace("\r", "\n")
            )
            if (
                hashlib.sha256(legacy_bytes).hexdigest() == expected_prompt_hash
                and legacy_text == prompt
            ):
                prompt_verified = True
                prompt_archive_mode = "legacy_normalized_archive"
            else:
                issue("legacy_prompt_snapshot_cannot_be_verified")
        if has_selection and prompt_path is not None:
            external_prompt = Path(prompt_path).read_bytes()
            if (
                hashlib.sha256(external_prompt).hexdigest() != expected_prompt_hash
                or external_prompt != archived_prompt_bytes
            ):
                issue("selected_prompt_source_hash_mismatch")
                prompt_verified = False
    except (OSError, ValueError, TypeError) as error:
        issue("frozen_prompt: " + str(error))
    records = []
    journal = read("results.ndjson", text=True)
    if journal is not None:
        for line_number, line in enumerate(journal.splitlines(), 1):
            if not line.strip():
                issue("results.ndjson: blank_line:" + str(line_number))
                continue
            try:
                value = parse(line)
                if type(value) is not dict:
                    raise EvidenceError("record_not_object")
                records.append(value)
            except (ValueError, TypeError) as error:
                issue(f"results.ndjson:{line_number}: {error}")
    expected = {(case_id, seed) for case_id in case_map for seed in SEEDS}
    pairs = Counter()
    taxonomy = Counter()
    reasons = Counter()
    per_case = {
        case_id: {
            "attempts": 0,
            "structurally_valid": 0,
            "usable": 0,
            "usable_seeds": [],
        }
        for case_id in case_map
    }
    categories = {
        name: {"attempts": 0, "structurally_valid": 0, "usable": 0}
        for name in CATEGORIES
    }
    latency = {
        name: [] for name in ("request_s", "validation_s", "request_to_validation_s")
    }
    timing_ns = {
        name: []
        for name in (
            "total_duration",
            "load_duration",
            "prompt_eval_duration",
            "eval_duration",
        )
    }
    tokens = {
        "input": 0,
        "output": 0,
        "attempts_with_complete_counts": 0,
        "attempts_missing_counts": 0,
    }
    first_load = None
    structural_count = usable_count = 0
    monitor_valid = bool(before)
    if (
        before.get("healthy") is not True
        or before.get("last_error")
        or not _number(before.get("indexed_records"))
        or not _number(before.get("query_successes"))
        or before.get("indexed_records", 0) < 1
        or before.get("query_successes", 0) < 1
    ):
        monitor_valid = False
    last_monitor = before
    uncertainty = False
    for index, record in enumerate(records):
        label = str(record.get("run_id", "record-" + str(index + 1)))
        scenario_id, seed = record.get("scenario_id"), record.get("seed")
        if type(scenario_id) is not str or type(seed) is not int:
            issue(label + ": invalid_scenario_or_seed")
            taxonomy["evidence_error"] += 1
            continue
        pairs[(scenario_id, seed)] += 1
        case = case_map.get(scenario_id)
        if case is None or seed not in SEEDS or label != f"{scenario_id}-seed-{seed}":
            issue(label + ": unknown_or_mislabelled_trial")
            taxonomy["evidence_error"] += 1
            continue
        category = case["category"]
        if category not in categories:
            issue(label + ": unknown_scenario_category")
            taxonomy["evidence_error"] += 1
            continue
        per_case[scenario_id]["attempts"] += 1
        categories[category]["attempts"] += 1
        if read(label + ".result.json") != record:
            issue(label + ": per_attempt_result_differs_from_journal")
        for field, values in latency.items():
            value = record.get(field)
            if not _number(value) or value < 0:
                issue(label + ": invalid_" + field)
            else:
                values.append(value)
        if not _same_number(
            record.get("request_to_validation_s"),
            (
                sum(record.get(key, 0) for key in ("request_s", "validation_s"))
                if all(
                    _number(record.get(key)) for key in ("request_s", "validation_s")
                )
                else None
            ),
        ):
            issue(label + ": inconsistent_request_validation_components")
        try:
            wall = (
                datetime.fromisoformat(record["finished_at"])
                - datetime.fromisoformat(record["started_at"])
            ).total_seconds()
            if abs(wall - record["request_to_validation_s"]) > 0.5:
                issue(label + ": wall_clock_duration_disagrees_with_monotonic_latency")
        except (KeyError, TypeError, ValueError):
            issue(label + ": invalid_wall_clock_timestamps")
        request = read(label + ".request.json")
        try:
            body = request["body"]
            wanted_options = dict(manifest["settings"], seed=seed)
            wanted_input = dict(
                case["input"],
                required_first_row=dict(offset_s=0, **case["input"]["anchor"]),
            )
            messages = body["messages"]
            if (
                body["options"] != wanted_options
                or body["stream"] is not False
                or body["model"] != provenance["lock"]["model_name"]
                or len(messages) != 2
                or messages[0]["role"] != "system"
                or messages[0]["content"] != prompt
                or messages[1]["role"] != "user"
                or parse(messages[1]["content"]) != wanted_input
            ):
                issue(label + ": request_differs_from_frozen_input_or_settings")
        except (KeyError, TypeError, ValueError):
            issue(label + ": malformed_request")
        record_reasons = record.get("rejection_reasons")
        if type(record_reasons) is not list or any(
            type(item) is not str for item in record_reasons
        ):
            issue(label + ": invalid_rejection_reasons")
            record_reasons = []
        timed_out = "hard_timeout_300s" in record_reasons
        if not timed_out and type(record.get("worker_exit_code")) is not int:
            issue(label + ": missing_or_invalid_worker_exit_code")
        uncertainty = (
            uncertainty
            or timed_out
            or bool(record.get("server_termination_uncertain"))
            or record.get("worker_exit_code", 0) != 0
        )
        valid = usable = False
        outcome = "timeout" if timed_out else "evidence_error"
        plan = None
        semantic = []
        response = None
        meta = read(label + ".response.json", required=not timed_out)
        if not timed_out and type(meta) is not dict:
            uncertainty = True
        if not timed_out and type(meta) is dict:
            if ("http_status" in meta) == ("transport_error" in meta) or (
                "http_status" in meta
                and (
                    type(meta["http_status"]) is not int
                    or not 100 <= meta["http_status"] <= 599
                )
            ):
                issue(label + ": invalid_response_metadata")
            if meta.get("transport_error"):
                uncertainty = True
                outcome = "transport_error"
            elif meta.get("http_status") != 200:
                outcome = "http_error"
            else:
                response = read(label + ".response.json.raw")
                if type(response) is not dict:
                    issue(label + ": response_envelope_not_object")
                    response = None
                if type(response) is dict:
                    if (
                        response.get("done") is not True
                        or response.get("done_reason") != "stop"
                    ):
                        outcome = "incomplete_envelope"
                    else:
                        try:
                            content = response["message"]["content"]
                            if type(content) is not str:
                                raise EvidenceError("message_content_not_string")
                            generated = read(label + ".generated.txt", text=True)
                            if generated != content:
                                issue(
                                    label + ": generated_text_differs_from_raw_response"
                                )
                            plan, semantic = check_plan(content, case)
                            valid, usable = True, not semantic
                            outcome = "usable" if usable else "semantic_reject"
                        except (ValueError, KeyError, TypeError) as error:
                            outcome = "structural_reject"
                            reasons[str(error).split(":")[0]] += 1
        if response is not None:
            raw_tokens = {
                "input": response.get("prompt_eval_count"),
                "output": response.get("eval_count"),
            }
            if record.get("tokens") != raw_tokens:
                issue(label + ": recorded_tokens_differ_from_raw_response")
            if all(type(value) is int and value >= 0 for value in raw_tokens.values()):
                tokens["input"] += raw_tokens["input"]
                tokens["output"] += raw_tokens["output"]
                tokens["attempts_with_complete_counts"] += 1
            else:
                tokens["attempts_missing_counts"] += 1
            raw_timings = {key: response.get(key) for key in timing_ns}
            if record.get("ollama_timings_ns") != raw_timings:
                issue(label + ": recorded_timings_differ_from_raw_response")
            for key, value in raw_timings.items():
                if value is not None:
                    if not _number(value) or value < 0:
                        issue(label + ": invalid_ollama_timing:" + key)
                    else:
                        timing_ns[key].append(value / 1e9)
            if index == 0 and _number(response.get("load_duration")):
                first_load = response["load_duration"] / 1e9
        else:
            tokens["attempts_missing_counts"] += 1
        if (
            type(record.get("structurally_valid")) is not bool
            or record["structurally_valid"] != valid
        ):
            issue(label + ": recorded_structural_flag_disagrees_with_raw_evidence")
        if type(record.get("usable")) is not bool or record["usable"] != usable:
            issue(label + ": recorded_usable_flag_disagrees_with_raw_evidence")
        if valid:
            archived_plan = read(label + ".validated-plan.json")
            if archived_plan != plan:
                issue(
                    label + ": validated_plan_differs_from_independent_raw_validation"
                )
            playback = read(label + ".playback.json")
            expected_playback = _playback(plan)
            try:
                same = (
                    type(playback) is list
                    and len(playback) == 91
                    and all(
                        type(actual) is dict
                        and set(actual) == set(wanted)
                        and actual["offset_s"] == wanted["offset_s"]
                        and all(
                            _same_number(actual[sensor], wanted[sensor])
                            for sensor in BOUNDS
                        )
                        for actual, wanted in zip(playback, expected_playback)
                    )
                )
            except (KeyError, TypeError):
                same = False
            if not same:
                issue(label + ": archived_playback_differs_from_accepted_plan")
            if record_reasons != semantic:
                issue(label + ": semantic_rejections_disagree_with_frozen_rules")
            reasons.update(semantic)
        elif artifact(label + ".validated-plan.json").exists():
            issue(label + ": rejected_attempt_has_a_validated_plan")
        taxonomy[outcome] += 1
        structural_count += valid
        usable_count += usable
        per_case[scenario_id]["structurally_valid"] += valid
        per_case[scenario_id]["usable"] += usable
        categories[category]["structurally_valid"] += valid
        categories[category]["usable"] += usable
        if usable:
            per_case[scenario_id]["usable_seeds"].append(seed)
        monitor = record.get("monitor_status")
        try:
            age = (
                datetime.fromisoformat(record["finished_at"]).timestamp()
                - monitor["updated_at"]
            )
            okay = (
                monitor["healthy"]
                and not monitor["last_error"]
                and monitor["run_id"] == before["run_id"]
                and monitor["unhealthy_samples"] == before["unhealthy_samples"]
                and monitor["indexed_records"] >= 1
                and monitor["query_successes"] >= 1
                and monitor["query_samples"] >= last_monitor["query_samples"]
                and -5 <= age <= 20
            )
            monitor_valid = monitor_valid and bool(okay)
            last_monitor = monitor
        except (TypeError, KeyError, ValueError):
            monitor_valid = False
    missing = sorted(expected - set(pairs))
    unexpected = sorted(set(pairs) - expected)
    duplicates = [
        {"scenario_id": key[0], "seed": key[1], "count": count}
        for key, count in sorted(pairs.items())
        if count != 1
    ]
    if duplicates or unexpected:
        issue("trial_matrix_contains_duplicate_or_unexpected_pairs")
    complete = (
        len(records) == 90
        and len(expected) == 90
        and not missing
        and not unexpected
        and not duplicates
        and not summary.get("abort_reason")
        and not uncertainty
    )
    elapsed = summary.get("sequential_evaluation_time_s")
    elapsed_valid = _number(elapsed) and elapsed > 0
    if not elapsed_valid:
        issue("summary.json: sequential_evaluation_time_s_must_be_positive")
    elif elapsed + 1e-6 < sum(latency["request_to_validation_s"]):
        issue("reported_sequential_time_is_less_than_sum_of_attempt_latencies")
    if uncertainty and not summary.get("abort_reason"):
        issue("server_termination_uncertainty_without_recorded_abort")
    p95 = nearest_rank(latency["request_to_validation_s"], 0.95)
    coverage = usable_count * 180
    ratio = coverage / elapsed if elapsed_valid else None
    usable_by_scenario = {key: value["usable"] for key, value in per_case.items()}
    gates = {
        "complete_90": complete,
        "structure_86_of_90": structural_count >= 86,
        "usable_81_of_90": usable_count >= 81,
        "every_mandatory_scenario": len(per_case) == 30
        and all(usable_by_scenario.values()),
        "coverage_ratio_at_least_1_2": ratio is not None and ratio >= 1.2,
        "p95_at_most_150s": p95 is not None and p95 <= 150,
        "monitoring_workload_valid": monitor_valid,
    }
    derived = {
        "attempts": len(records),
        "structurally_valid": structural_count,
        "usable": usable_count,
        "usable_by_scenario": usable_by_scenario,
        "accepted_generated_coverage_s": coverage,
        "coverage_ratio": ratio,
        "request_to_validation_p95_s": p95,
        "p95_method": "nearest_rank",
        "gates": gates,
    }
    for key, value in derived.items():
        reported = summary.get(key)
        if isinstance(value, float):
            same = _same_number(reported, value)
        elif key == "usable_by_scenario":
            same = (
                type(reported) is dict
                and reported == value
                and all(type(item) is int for item in reported.values())
            )
        elif key == "gates":
            same = (
                type(reported) is dict
                and reported == value
                and all(type(item) is bool for item in reported.values())
            )
        else:
            same = reported == value and not (
                type(value) is int and type(reported) is bool
            )
        if not same:
            issue("summary.json: derived_metric_mismatch:" + key)
    expected_claim = summary.get("phase") == "evaluate" and all(gates.values())
    if (
        type(summary.get("qualification_passed")) is not bool
        or summary["qualification_passed"] != expected_claim
    ):
        issue("summary.json: derived_metric_mismatch:qualification_passed")
    expected_status = (
        "passed"
        if expected_claim
        else (
            "development_only"
            if summary.get("phase") == "develop"
            else "incomplete" if summary.get("abort_reason") else "failed"
        )
    )
    if summary.get("status") != expected_status:
        issue("summary.json: derived_metric_mismatch:status")
    if summary.get("phase") != "evaluate":
        issue("not_an_evaluation_run")
    for name in ("manifest.json", "scenarios.json", "results.ndjson", "summary.json"):
        try:
            hashes[name] = sha256(artifact(name))
        except OSError:
            pass
    tokens["total"] = tokens["input"] + tokens["output"]
    passed = complete and not issues and all(gates.values())
    return {
        "auditor_version": VERSION,
        "run_directory": str(root),
        "audit_status": (
            "inconsistent" if issues else "complete" if complete else "incomplete"
        ),
        "qualification_status": (
            "passed"
            if passed
            else "unqualified" if issues or not complete else "failed"
        ),
        "qualification_passed": passed,
        "issues": issues,
        "frozen_scenario_snapshot_verified": snapshot_verified,
        "frozen_prompt_snapshot_verified": prompt_verified,
        "selected_input_identities": identities,
        "prompt_archive_mode": prompt_archive_mode,
        "matrix": {
            "expected": 90,
            "recorded": len(records),
            "unique": len(pairs),
            "missing_count": len(missing),
            "missing": missing,
            "unexpected": unexpected,
            "duplicates": duplicates,
        },
        "derived_summary": derived,
        "per_scenario": per_case,
        "categories": categories,
        "attempt_taxonomy": dict(taxonomy),
        "rejection_reasons": dict(reasons),
        "latency_seconds": {
            key: distribution(values) for key, values in latency.items()
        },
        "sequential_evaluation_seconds": elapsed,
        "sum_request_to_validation_seconds": sum(latency["request_to_validation_s"]),
        "elapsed_time_basis": "Reported monotonic sequential interval, checked against the sum of recorded attempt intervals; not independently clocked by this post-run auditor.",
        "tokens": tokens,
        "production_ollama_timing_seconds": {
            key: distribution(values) for key, values in timing_ns.items()
        },
        "first_production_response_load_seconds": first_load,
        "startup_and_warmup_timing": {
            "available": False,
            "included_in_evaluation": False,
            "note": "Startup/import/warmup duration is not recorded in these run artifacts. Production load_duration is not startup duration.",
        },
        "artifact_sha256": hashes,
        "scope": "Conditional behavioral model qualification only. Generated coverage counts independent accepted trials, not proven uninterrupted online operation; no physical-accuracy or completed-migration claim.",
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run_directory", type=Path)
    parser.add_argument(
        "--dataset",
        type=Path,
        default=None,
        help="Optional full frozen dataset; selected runs default to archived dataset.json",
    )
    parser.add_argument(
        "--prompt",
        type=Path,
        help="Optional selected prompt source, or original legacy prompt for normalized archives",
    )
    parser.add_argument(
        "--output",
        type=Path,
        help="Create a new JSON report; existing files are never replaced",
    )
    args = parser.parse_args(argv)
    if not args.run_directory.is_dir():
        parser.error("run_directory must be an existing directory")
    report = audit(args.run_directory, args.dataset, args.prompt)
    text = json.dumps(report, indent=2, allow_nan=False) + "\n"
    if args.output:
        try:
            with args.output.open("x", encoding="utf-8", newline="\n") as output:
                output.write(text)
        except OSError as error:
            parser.error(str(error))
    else:
        sys.stdout.write(text)
    return 0 if report["qualification_passed"] else 1


if __name__ == "__main__":
    sys.exit(main())
