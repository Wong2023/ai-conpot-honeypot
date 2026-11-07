"""Synthetic archived-evidence integrity tests; no model or network access."""

import contextlib
import copy
from datetime import datetime, timedelta, timezone
import hashlib
import io
import json
import math
from pathlib import Path
import tempfile
import unittest

from . import report

DATASET = Path(__file__).with_name("scenarios.json")


def feasible_plan(case):
    """Solve declared difference constraints without providing model examples."""
    values = {}
    for sensor, (lower, upper) in report.BOUNDS.items():
        edges = [
            (a, b, limit)
            for index in range(7)
            for a, b, limit in ((7, index, upper), (index, 7, -lower))
        ]
        anchor = case["input"]["anchor"][sensor]
        edges.extend(((7, 0, anchor), (0, 7, -anchor)))
        for rule in case["expectations"]:
            if rule["sensor"] != sensor:
                continue
            left = report.OFFSETS.index(rule["from_s"])
            right = report.OFFSETS.index(rule["to_s"])
            if rule["rule"] == "delta":
                edges.extend(((left, right, rule["max"]), (right, left, -rule["min"])))
            else:
                for index in range(left, right + 1):
                    edges.extend(((7, index, rule["max"]), (index, 7, -rule["min"])))
        distances = [0.0] * 8
        for _ in range(8):
            changed = False
            for left, right, limit in edges:
                if distances[right] > distances[left] + limit + 1e-10:
                    distances[right] = distances[left] + limit
                    changed = True
            if not changed:
                break
        if changed:
            raise AssertionError("Infeasible synthetic fixture")
        values[sensor] = [
            round(distances[index] - distances[7], 8) for index in range(7)
        ]
    return {
        "rows": [
            dict(
                offset_s=offset,
                **{sensor: values[sensor][index] for sensor in report.BOUNDS},
            )
            for index, offset in enumerate(report.OFFSETS)
        ],
        "episode_context": {
            "summary": "Synthetic evidence auditor fixture.",
            "history_ids": [entry["id"] for entry in case["input"]["history"]],
        },
    }


def playback(plan):
    rows = []
    for left, right in zip(plan["rows"], plan["rows"][1:]):
        for offset in range(left["offset_s"], right["offset_s"], 2):
            fraction = (offset - left["offset_s"]) / 30
            rows.append(
                dict(
                    offset_s=offset,
                    **{
                        sensor: (1 - fraction) * left[sensor] + fraction * right[sensor]
                        for sensor in report.BOUNDS
                    },
                )
            )
    return rows + [dict(plan["rows"][-1])]


def summarize(records, cases, elapsed=1000.0, abort=None):
    structural = sum(record["structurally_valid"] for record in records)
    usable = sum(record["usable"] for record in records)
    per_case = {
        case["id"]: sum(
            record["usable"]
            for record in records
            if record["scenario_id"] == case["id"]
        )
        for case in cases
    }
    values = sorted(record["request_to_validation_s"] for record in records)
    p95 = values[math.ceil(0.95 * len(values)) - 1] if values else None
    gates = {
        "complete_90": len(records) == 90 and not abort,
        "structure_86_of_90": structural >= 86,
        "usable_81_of_90": usable >= 81,
        "every_mandatory_scenario": all(per_case.values()),
        "coverage_ratio_at_least_1_2": usable * 180 / elapsed >= 1.2,
        "p95_at_most_150s": p95 is not None and p95 <= 150,
        "monitoring_workload_valid": True,
    }
    passed = all(gates.values())
    return {
        "phase": "evaluate",
        "status": "passed" if passed else "incomplete" if abort else "failed",
        "attempts": len(records),
        "structurally_valid": structural,
        "usable": usable,
        "usable_by_scenario": per_case,
        "accepted_generated_coverage_s": usable * 180,
        "sequential_evaluation_time_s": elapsed,
        "coverage_ratio": usable * 180 / elapsed,
        "request_to_validation_p95_s": p95,
        "p95_method": "nearest_rank",
        "gates": gates,
        "qualification_passed": passed,
        "abort_reason": abort,
    }


class TestEvidenceReport(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temporary = tempfile.TemporaryDirectory(prefix="conpot-report-test-")
        cls.root = Path(cls.temporary.name).resolve()
        if cls.root.parent != Path(tempfile.gettempdir()).resolve():
            raise AssertionError("Unexpected temporary fixture root")
        cls.dataset = json.loads(DATASET.read_text(encoding="utf-8"))
        cls.cases = cls.dataset["scenarios"]
        cls.settings = {
            "num_ctx": 4096,
            "temperature": 0.2,
            "num_predict": 768,
            "num_gpu": 0,
            "num_thread": 16,
        }

        def save(name, value):
            (cls.root / name).write_text(
                json.dumps(value, allow_nan=False), encoding="utf-8"
            )

        save(
            "manifest.json",
            {
                "seeds": [13, 17, 23],
                "settings": cls.settings,
                "files": {
                    "qualification/scenarios.json": hashlib.sha256(
                        DATASET.read_bytes()
                    ).hexdigest(),
                    "qualification/prompt.txt": hashlib.sha256(
                        b"Fixture instruction."
                    ).hexdigest(),
                },
            },
        )
        save("scenarios.json", cls.cases)
        save("provenance.json", {"lock": {"model_name": "fixture-model"}})
        (cls.root / "prompt.txt").write_text("Fixture instruction.", encoding="utf-8")
        start = datetime(2026, 10, 24, 12, tzinfo=timezone.utc)
        cls.before = {
            "healthy": True,
            "last_error": None,
            "indexed_records": 1,
            "query_successes": 1,
            "run_id": "fixture-monitor",
            "unhealthy_samples": 0,
            "query_samples": 0,
            "updated_at": start.timestamp() - 1,
        }
        save("monitor-before.json", cls.before)
        cls.records = []
        for case in cls.cases:
            for seed in report.SEEDS:
                index = len(cls.records)
                label = f"{case['id']}-seed-{seed}"
                plan = feasible_plan(case)
                response = {
                    "done": True,
                    "done_reason": "stop",
                    "message": {"content": json.dumps(plan)},
                    "prompt_eval_count": 100,
                    "eval_count": 200,
                    "total_duration": 9000000000,
                    "load_duration": 1000000,
                    "prompt_eval_duration": 1000000000,
                    "eval_duration": 7990000000,
                }
                raw = json.dumps(response)
                (cls.root / (label + ".response.json.raw")).write_text(
                    raw, encoding="utf-8"
                )
                save(
                    label + ".response.json",
                    {"http_status": 200, "body_bytes": len(raw.encode())},
                )
                (cls.root / (label + ".generated.txt")).write_text(
                    response["message"]["content"], encoding="utf-8"
                )
                save(label + ".validated-plan.json", plan)
                save(label + ".playback.json", playback(plan))
                user = dict(
                    case["input"],
                    required_first_row=dict(offset_s=0, **case["input"]["anchor"]),
                )
                save(
                    label + ".request.json",
                    {
                        "url": "http://fixture.invalid",
                        "body": {
                            "model": "fixture-model",
                            "stream": False,
                            "options": dict(cls.settings, seed=seed),
                            "messages": [
                                {"role": "system", "content": "Fixture instruction."},
                                {"role": "user", "content": json.dumps(user)},
                            ],
                        },
                    },
                )
                began = start + timedelta(seconds=index * 11)
                ended = began + timedelta(seconds=10)
                record = {
                    "run_id": label,
                    "scenario_id": case["id"],
                    "seed": seed,
                    "started_at": began.isoformat(),
                    "finished_at": ended.isoformat(),
                    "structurally_valid": True,
                    "usable": True,
                    "rejection_reasons": [],
                    "tokens": {"input": 100, "output": 200},
                    "ollama_timings_ns": {
                        key: response[key]
                        for key in (
                            "total_duration",
                            "load_duration",
                            "prompt_eval_duration",
                            "eval_duration",
                        )
                    },
                    "request_s": 9.9,
                    "validation_s": 0.1,
                    "request_to_validation_s": 10.0,
                    "worker_exit_code": 0,
                    "monitor_status": dict(
                        cls.before,
                        query_samples=index + 1,
                        updated_at=ended.timestamp(),
                    ),
                }
                cls.records.append(record)
                save(label + ".result.json", record)
        cls.summary = summarize(cls.records, cls.cases)
        save("summary.json", cls.summary)
        (cls.root / "results.ndjson").write_text(
            "".join(json.dumps(record) + "\n" for record in cls.records),
            encoding="utf-8",
        )

    @classmethod
    def tearDownClass(cls):
        if cls.root.parent != Path(tempfile.gettempdir()).resolve():
            raise AssertionError("Refusing unexpected temporary cleanup target")
        cls.temporary.cleanup()

    def setUp(self):
        self.changed = {}

    def tearDown(self):
        for path, original in self.changed.items():
            if original is None:
                path.unlink(missing_ok=True)
            else:
                path.write_bytes(original)

    def change(self, name, value=None, raw=False, delete=False):
        path = (self.root / name).resolve()
        self.assertEqual(path.parent, self.root)
        if path not in self.changed:
            self.changed[path] = path.read_bytes() if path.exists() else None
        if delete:
            path.unlink(missing_ok=True)
        else:
            path.write_text(
                value if raw else json.dumps(value, allow_nan=False),
                encoding="utf-8",
                newline="\n",
            )

    def journal(self, records, update_summary=False, elapsed=1000.0, abort=None):
        self.change(
            "results.ndjson",
            "".join(json.dumps(record) + "\n" for record in records),
            raw=True,
        )
        if update_summary:
            self.change("summary.json", summarize(records, self.cases, elapsed, abort))

    def audit(self, dataset=DATASET):
        return report.audit(self.root, dataset)

    def test_complete_evidence_recomputes_from_raw(self):
        result = self.audit()
        self.assertTrue(result["qualification_passed"], result["issues"])
        self.assertEqual(result["tokens"]["total"], 27000)
        self.assertEqual(result["matrix"]["unique"], 90)

    def test_production_load_is_not_claimed_as_startup_time(self):
        result = self.audit()
        self.assertEqual(
            result["production_ollama_timing_seconds"]["load_duration"]["count"], 90
        )
        self.assertAlmostEqual(result["first_production_response_load_seconds"], 0.001)
        self.assertFalse(result["startup_and_warmup_timing"]["available"])

    def test_summary_count_corruption(self):
        changed = copy.deepcopy(self.summary)
        changed["usable"] = 89
        self.change("summary.json", changed)
        self.assertFalse(self.audit()["qualification_passed"])

    def test_summary_p95_corruption(self):
        changed = copy.deepcopy(self.summary)
        changed["request_to_validation_p95_s"] = 150.0
        self.change("summary.json", changed)
        self.assertIn(
            "summary.json: derived_metric_mismatch:request_to_validation_p95_s",
            self.audit()["issues"],
        )

    def test_reported_elapsed_cannot_be_less_than_attempt_sum(self):
        changed = copy.deepcopy(self.summary)
        changed["sequential_evaluation_time_s"] = 1.0
        self.change("summary.json", changed)
        self.assertIn(
            "reported_sequential_time_is_less_than_sum_of_attempt_latencies",
            self.audit()["issues"],
        )

    def test_duplicate_and_missing_trial_detection(self):
        self.journal(self.records[:-1] + [self.records[0]])
        result = self.audit()
        self.assertTrue(result["matrix"]["duplicates"])
        self.assertFalse(result["qualification_passed"])

    def test_incomplete_evidence_is_unqualified(self):
        self.journal(self.records[:-2])
        result = self.audit()
        self.assertEqual(result["qualification_status"], "unqualified")
        self.assertEqual(result["matrix"]["missing_count"], 2)

    def corrupt_raw_plan(self, mutation):
        label = self.records[0]["run_id"]
        response = json.loads((self.root / (label + ".response.json.raw")).read_text())
        plan = json.loads(response["message"]["content"])
        mutation(plan)
        response["message"]["content"] = json.dumps(plan)
        self.change(label + ".response.json.raw", response)

    def test_raw_anchor_corruption(self):
        self.corrupt_raw_plan(
            lambda plan: plan["rows"][0].update(
                temperature=plan["rows"][0]["temperature"] + 0.01
            )
        )
        result = self.audit()
        self.assertFalse(result["qualification_passed"])
        self.assertEqual(result["derived_summary"]["structurally_valid"], 89)

    def test_raw_history_corruption(self):
        self.corrupt_raw_plan(
            lambda plan: plan["episode_context"].update(history_ids=[])
        )
        result = self.audit()
        self.assertEqual(result["derived_summary"]["usable"], 89)
        self.assertFalse(result["qualification_passed"])

    def test_generated_content_preserves_exact_crlf_bytes(self):
        label = self.records[0]["run_id"]
        response = json.loads((self.root / (label + ".response.json.raw")).read_text())
        plan = json.loads(response["message"]["content"])
        response["message"]["content"] = json.dumps(plan, indent=2).replace(
            "\n", "\r\n"
        )
        self.change(label + ".response.json.raw", response)
        self.change(label + ".generated.txt", response["message"]["content"], raw=True)
        result = self.audit()
        self.assertTrue(result["qualification_passed"], result["issues"])

    def test_nonobject_envelope_does_not_crash(self):
        self.change(self.records[0]["run_id"] + ".response.json.raw", [])
        self.assertFalse(self.audit()["qualification_passed"])

    def test_saved_plan_tampering(self):
        label = self.records[0]["run_id"]
        plan = json.loads((self.root / (label + ".validated-plan.json")).read_text())
        plan["rows"][-1]["temperature"] += 0.1
        self.change(label + ".validated-plan.json", plan)
        self.assertFalse(self.audit()["qualification_passed"])

    def test_nearest_rank_and_failed_call_latency_inclusion(self):
        self.assertEqual(report.nearest_rank(list(range(1, 91)), 0.95), 86)
        self.assertEqual(report.nearest_rank([9], 0.95), 9)
        self.assertEqual(report.distribution([10, 300])["p95"], 300)

    def test_boolean_and_oversized_integer_are_not_sensor_numbers(self):
        self.assertFalse(report._number(True))
        self.assertFalse(report._number(10**1000))

    def test_worker_uncertainty_is_inferred_without_trusting_flag(self):
        changed = copy.deepcopy(self.records)
        changed[0]["worker_exit_code"] = 2
        self.change(changed[0]["run_id"] + ".result.json", changed[0])
        self.journal(changed)
        result = self.audit()
        self.assertFalse(result["derived_summary"]["gates"]["complete_90"])
        self.assertFalse(result["qualification_passed"])

    def test_malformed_monitor_counter_does_not_crash(self):
        self.change("monitor-before.json", dict(self.before, indexed_records="invalid"))
        self.assertFalse(self.audit()["qualification_passed"])

    def test_frozen_dataset_hash_mismatch(self):
        changed = copy.deepcopy(self.dataset)
        changed["dataset_version"] = "tampered"
        self.change("tampered-dataset.json", changed)
        result = self.audit(self.root / "tampered-dataset.json")
        self.assertFalse(result["frozen_scenario_snapshot_verified"])
        self.assertFalse(result["qualification_passed"])

    def selected_fixture(self):
        dataset = copy.deepcopy(self.dataset)
        dataset["dataset_version"] = "2.0.0"
        self.change("dataset.json", dataset)
        manifest = json.loads((self.root / "manifest.json").read_text())
        manifest["files"].pop("qualification/scenarios.json")
        manifest["files"].pop("qualification/prompt.txt")
        manifest["selected_inputs"] = {
            "dataset": {
                "path": "qualification/scenarios-v2.json",
                "sha256": hashlib.sha256(
                    (self.root / "dataset.json").read_bytes()
                ).hexdigest(),
            },
            "prompt": {
                "path": "qualification/prompt-v2.txt",
                "sha256": hashlib.sha256(
                    (self.root / "prompt.txt").read_bytes()
                ).hexdigest(),
            },
        }
        for identity in manifest["selected_inputs"].values():
            manifest["files"][identity["path"]] = identity["sha256"]
        self.change("manifest.json", manifest)
        provenance = json.loads((self.root / "provenance.json").read_text())
        provenance["selected_inputs"] = copy.deepcopy(manifest["selected_inputs"])
        self.change("provenance.json", provenance)
        return manifest

    def test_selected_dataset_and_prompt_use_actual_paths_and_archives(self):
        manifest = self.selected_fixture()
        result = report.audit(self.root)
        self.assertTrue(result["qualification_passed"], result["issues"])
        self.assertTrue(result["frozen_scenario_snapshot_verified"])
        self.assertTrue(result["frozen_prompt_snapshot_verified"])
        self.assertEqual(
            result["selected_input_identities"], manifest["selected_inputs"]
        )
        self.assertEqual(result["prompt_archive_mode"], "exact_bytes")

    def test_explicit_null_selection_is_not_legacy_fallback(self):
        manifest = json.loads((self.root / "manifest.json").read_text())
        manifest["selected_inputs"] = None
        self.change("manifest.json", manifest)
        result = report.audit(self.root)
        self.assertFalse(result["qualification_passed"])
        self.assertIn("manifest.json: selected_inputs_schema", result["issues"])

    def test_selected_provenance_must_repeat_manifest_identity(self):
        self.selected_fixture()
        provenance = json.loads((self.root / "provenance.json").read_text())
        provenance["selected_inputs"]["prompt"]["sha256"] = "0" * 64
        self.change("provenance.json", provenance)
        result = report.audit(self.root)
        self.assertFalse(result["qualification_passed"])
        self.assertIn(
            "provenance.json: selected_inputs_differ_from_manifest", result["issues"]
        )

    def test_selected_run_rejects_explicit_old_dataset(self):
        self.selected_fixture()
        result = report.audit(self.root, DATASET)
        self.assertFalse(result["qualification_passed"])
        self.assertIn("frozen_dataset_hash_mismatch", result["issues"])

    def test_selected_identity_hash_must_match_files_actual_path(self):
        manifest = self.selected_fixture()
        manifest["files"]["qualification/scenarios-v2.json"] = "0" * 64
        self.change("manifest.json", manifest)
        result = report.audit(self.root)
        self.assertFalse(result["qualification_passed"])
        self.assertIn(
            "manifest.json: selected_input_hash_disagrees_with_files:dataset",
            result["issues"],
        )

    def test_selected_path_must_be_canonical_repo_relative(self):
        manifest = self.selected_fixture()
        identity = manifest["selected_inputs"]["dataset"]
        manifest["files"]["../scenarios-v2.json"] = identity["sha256"]
        identity["path"] = "../scenarios-v2.json"
        self.change("manifest.json", manifest)
        result = report.audit(self.root)
        self.assertFalse(result["qualification_passed"])
        self.assertIn("manifest.json: invalid_selected_input:dataset", result["issues"])

    def test_selected_dataset_archive_tamper_is_detected(self):
        self.selected_fixture()
        dataset = json.loads((self.root / "dataset.json").read_text())
        dataset["dataset_version"] = "tampered"
        self.change("dataset.json", dataset)
        result = report.audit(self.root)
        self.assertFalse(result["qualification_passed"])
        self.assertIn("archived_selected_dataset_hash_mismatch", result["issues"])

    def test_selected_prompt_archive_tamper_is_detected(self):
        self.selected_fixture()
        self.change("prompt.txt", "Unselected prompt.", raw=True)
        result = report.audit(self.root)
        self.assertFalse(result["qualification_passed"])
        self.assertIn("archived_selected_prompt_hash_mismatch", result["issues"])

    def test_selected_system_message_must_match_archived_selected_prompt(self):
        self.selected_fixture()
        label = self.records[0]["run_id"]
        request = json.loads((self.root / (label + ".request.json")).read_text())
        request["body"]["messages"][0]["content"] = "Unselected prompt."
        self.change(label + ".request.json", request)
        result = report.audit(self.root)
        self.assertFalse(result["qualification_passed"])
        self.assertIn(
            label + ": request_differs_from_frozen_input_or_settings", result["issues"]
        )

    def test_selected_external_prompt_must_match_bytes(self):
        self.selected_fixture()
        self.change("different-prompt.txt", "Unselected prompt.", raw=True)
        result = report.audit(self.root, prompt_path=self.root / "different-prompt.txt")
        self.assertFalse(result["qualification_passed"])
        self.assertIn("selected_prompt_source_hash_mismatch", result["issues"])

    def test_legacy_normalized_prompt_archive_verifies_original_raw_hash(self):
        self.change("source-prompt.txt", "\ufeffFixture instruction.", raw=True)
        manifest = json.loads((self.root / "manifest.json").read_text())
        manifest["files"]["qualification/prompt.txt"] = hashlib.sha256(
            (self.root / "source-prompt.txt").read_bytes()
        ).hexdigest()
        self.change("manifest.json", manifest)
        result = report.audit(self.root, DATASET, self.root / "source-prompt.txt")
        self.assertTrue(result["qualification_passed"], result["issues"])
        self.assertEqual(result["prompt_archive_mode"], "legacy_normalized_archive")

    def test_selected_cli_auto_uses_archived_dataset(self):
        self.selected_fixture()
        output = self.root / "selected-audit.json"
        self.change(output.name, delete=True)
        self.assertEqual(report.main([str(self.root), "--output", str(output)]), 0)
        result = json.loads(output.read_text())
        self.assertTrue(result["frozen_scenario_snapshot_verified"])
        self.assertTrue(result["frozen_prompt_snapshot_verified"])

    def test_output_cli_refuses_overwrite(self):
        output = self.root / "audit.json"
        self.change("audit.json", delete=True)
        args = [str(self.root), "--dataset", str(DATASET), "--output", str(output)]
        self.assertEqual(report.main(args), 0)
        original = output.read_bytes()
        with contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaises(SystemExit) as caught:
                report.main(args)
        self.assertEqual(caught.exception.code, 2)
        self.assertEqual(output.read_bytes(), original)

    def test_consistent_complete_http_failure_without_generated_files(self):
        changed = copy.deepcopy(self.records)
        for record in changed[:3]:
            label = record["run_id"]
            self.change(label + ".response.json", {"http_status": 400})
            self.change(label + ".response.json.raw", "Bad request", raw=True)
            for suffix in (".generated.txt", ".validated-plan.json", ".playback.json"):
                self.change(label + suffix, delete=True)
            record.update(
                structurally_valid=False,
                usable=False,
                tokens=None,
                rejection_reasons=["http_status:400"],
            )
            record.pop("ollama_timings_ns")
            self.change(label + ".result.json", record)
        self.journal(changed, update_summary=True)
        result = self.audit()
        self.assertEqual(result["issues"], [])
        self.assertEqual(result["qualification_status"], "failed")
        self.assertEqual(result["attempt_taxonomy"]["http_error"], 3)

    def abort_fixture(self, timeout):
        record = copy.deepcopy(self.records[0])
        label = record["run_id"]
        duration = 300.0 if timeout else 1.0
        began = datetime.fromisoformat(record["started_at"])
        ended = began + timedelta(seconds=duration)
        record.update(
            structurally_valid=False,
            usable=False,
            tokens=None,
            rejection_reasons=(
                ["hard_timeout_300s"] if timeout else ["fixture_transport"]
            ),
            request_s=duration,
            validation_s=0.0,
            request_to_validation_s=duration,
            finished_at=ended.isoformat(),
            server_termination_uncertain=True,
        )
        record["monitor_status"]["updated_at"] = ended.timestamp()
        record.pop("ollama_timings_ns")
        if timeout:
            record.pop("worker_exit_code")
            self.change(label + ".response.json", delete=True)
        else:
            record["worker_exit_code"] = 2
            self.change(
                label + ".response.json", {"transport_error": "fixture_transport"}
            )
        for suffix in (
            ".response.json.raw",
            ".generated.txt",
            ".validated-plan.json",
            ".playback.json",
        ):
            self.change(label + suffix, delete=True)
        self.change(label + ".result.json", record)
        self.journal(
            [record],
            update_summary=True,
            elapsed=duration + 0.2,
            abort="fixture aborted",
        )
        return self.audit()

    def test_clean_timeout_missing_response_is_incomplete_not_corrupt(self):
        result = self.abort_fixture(timeout=True)
        self.assertEqual(result["issues"], [])
        self.assertEqual(result["audit_status"], "incomplete")
        self.assertEqual(result["qualification_status"], "unqualified")
        self.assertEqual(result["attempt_taxonomy"]["timeout"], 1)

    def test_clean_transport_failure_without_generated_output(self):
        result = self.abort_fixture(timeout=False)
        self.assertEqual(result["issues"], [])
        self.assertEqual(result["audit_status"], "incomplete")
        self.assertFalse(result["qualification_passed"])

    def test_truncated_response_needs_no_generated_file(self):
        changed = copy.deepcopy(self.records)
        for record in changed[:3]:
            label = record["run_id"]
            response = json.loads(
                (self.root / (label + ".response.json.raw")).read_text()
            )
            response["done_reason"] = "length"
            self.change(label + ".response.json.raw", response)
            for suffix in (".generated.txt", ".validated-plan.json", ".playback.json"):
                self.change(label + suffix, delete=True)
            record.update(
                structurally_valid=False,
                usable=False,
                rejection_reasons=["truncated_or_incomplete_response:length"],
            )
            self.change(label + ".result.json", record)
        self.journal(changed, update_summary=True)
        result = self.audit()
        self.assertEqual(result["issues"], [])
        self.assertEqual(result["qualification_status"], "failed")
        self.assertEqual(result["attempt_taxonomy"]["incomplete_envelope"], 3)


if __name__ == "__main__":
    unittest.main()
