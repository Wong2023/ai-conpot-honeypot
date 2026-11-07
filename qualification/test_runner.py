"""Gate arithmetic and evidence checks, without launching a model or containers."""

import json
from pathlib import Path
import tempfile
import subprocess
from types import SimpleNamespace
import unittest
from unittest import mock

from qualification import run as runner


def cases():
    return [{"id": f"case-{index:02d}", "mandatory": True} for index in range(30)]


def records():
    return [
        {
            "scenario_id": case["id"],
            "seed": seed,
            "structurally_valid": True,
            "usable": True,
            "request_to_validation_s": 100.0,
        }
        for case in cases()
        for seed in (13, 17, 23)
    ]


class GateTests(unittest.TestCase):
    def summarize(self, data=None, elapsed=10000, **kwargs):
        return runner.summarize(
            records() if data is None else data, elapsed, cases(), "evaluate", **kwargs
        )

    def test_all_requirements_pass_together(self):
        summary = self.summarize()
        self.assertTrue(summary["qualification_passed"])
        self.assertEqual(summary["accepted_generated_coverage_s"], 16200)
        self.assertEqual(summary["request_to_validation_p95_s"], 100)
        self.assertEqual(summary["status"], "passed")

    def test_exact_valid_and_usable_thresholds_pass(self):
        data = records()
        for index in range(4):
            data[index * 3]["structurally_valid"] = False
        for index in range(9):
            data[index * 3]["usable"] = False
        summary = self.summarize(data, elapsed=12000)
        self.assertEqual(summary["structurally_valid"], 86)
        self.assertEqual(summary["usable"], 81)
        self.assertTrue(summary["qualification_passed"])

    def test_one_below_structure_threshold_fails(self):
        data = records()
        for index in range(5):
            data[index * 3].update(structurally_valid=False, usable=False)
        summary = self.summarize(data)
        self.assertFalse(summary["gates"]["structure_86_of_90"])
        self.assertFalse(summary["qualification_passed"])

    def test_one_below_usable_threshold_fails(self):
        data = records()
        for index in range(10):
            data[index * 3]["usable"] = False
        summary = self.summarize(data)
        self.assertFalse(summary["gates"]["usable_81_of_90"])
        self.assertFalse(summary["qualification_passed"])

    def test_structurally_valid_but_unusable_results_add_no_coverage(self):
        data = records()
        data[0]["usable"] = False
        summary = self.summarize(data)
        self.assertEqual(summary["structurally_valid"], 90)
        self.assertEqual(summary["accepted_generated_coverage_s"], 89 * 180)

    def test_each_mandatory_case_needs_one_success(self):
        data = records()
        for record in data[:3]:
            record["usable"] = False
        summary = self.summarize(data)
        self.assertTrue(summary["gates"]["usable_81_of_90"])
        self.assertFalse(summary["gates"]["every_mandatory_scenario"])
        self.assertFalse(summary["qualification_passed"])

    def test_complete_means_exactly_ninety_and_no_abort(self):
        for data in (records()[:-1], records() + [records()[0]]):
            with self.subTest(count=len(data)):
                summary = self.summarize(data)
                self.assertFalse(summary["gates"]["complete_90"])
                self.assertFalse(summary["qualification_passed"])
        summary = self.summarize(abort_reason="uncertain server execution")
        self.assertFalse(summary["qualification_passed"])
        self.assertEqual(summary["status"], "incomplete")

    def test_whole_elapsed_time_is_used_including_failures_and_overhead(self):
        data = records()
        data[0].update(
            structurally_valid=False, usable=False, request_to_validation_s=300
        )
        summary = self.summarize(data, elapsed=15000)
        self.assertEqual(summary["sequential_evaluation_time_s"], 15000)
        self.assertAlmostEqual(summary["coverage_ratio"], 89 * 180 / 15000)
        self.assertFalse(summary["gates"]["coverage_ratio_at_least_1_2"])

    def test_coverage_ratio_boundary_is_inclusive(self):
        self.assertTrue(
            self.summarize(elapsed=13500)["gates"]["coverage_ratio_at_least_1_2"]
        )
        self.assertFalse(
            self.summarize(elapsed=13500.01)["gates"]["coverage_ratio_at_least_1_2"]
        )

    def test_p95_is_nearest_rank_over_every_attempt(self):
        data = records()
        for index, record in enumerate(data):
            record["request_to_validation_s"] = index + 1
        self.assertEqual(self.summarize(data)["request_to_validation_p95_s"], 86)
        for index, record in enumerate(data[-5:]):
            record.update(
                structurally_valid=False, usable=False, request_to_validation_s=300
            )
        summary = self.summarize(data)
        self.assertEqual(summary["request_to_validation_p95_s"], 300)
        self.assertFalse(summary["gates"]["p95_at_most_150s"])

    def test_latency_boundary_is_inclusive(self):
        data = records()
        for record in data:
            record["request_to_validation_s"] = 150
        self.assertTrue(self.summarize(data)["gates"]["p95_at_most_150s"])
        for record in data:
            record["request_to_validation_s"] = 150.001
        self.assertFalse(self.summarize(data)["gates"]["p95_at_most_150s"])

    def test_monitoring_failure_prevents_pass(self):
        summary = self.summarize(workload_valid=False)
        self.assertFalse(summary["gates"]["monitoring_workload_valid"])
        self.assertFalse(summary["qualification_passed"])

    def test_empty_run_has_no_percentile_and_cannot_pass(self):
        summary = self.summarize([], elapsed=0)
        self.assertIsNone(summary["request_to_validation_p95_s"])
        self.assertEqual(summary["coverage_ratio"], 0)
        self.assertFalse(summary["qualification_passed"])

    def test_development_results_never_qualify(self):
        summary = runner.summarize(records(), 10000, cases(), "develop")
        self.assertEqual(summary["status"], "development_only")
        self.assertFalse(summary["qualification_passed"])


class EvidenceTests(unittest.TestCase):
    def test_freeze_records_settings_and_hashes_and_cannot_overwrite(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "freeze.json"
            files = {"qualification/run.py": "a" * 64}
            with (
                mock.patch.object(runner, "load", return_value={}),
                mock.patch.object(runner, "validate_cases"),
                mock.patch.object(runner, "fingerprint", return_value=files),
            ):
                runner.freeze(path)
                before = path.read_bytes()
                frozen = json.loads(before)
                self.assertEqual(frozen["files"], files)
                self.assertEqual(frozen["settings"], runner.SETTINGS)
                self.assertEqual(frozen["seeds"], [13, 17, 23])
                self.assertEqual(frozen["hard_timeout_s"], 300)
                self.assertEqual(frozen["playback_step_s"], 2)
                with self.assertRaisesRegex(ValueError, "cannot be overwritten"):
                    runner.freeze(path)
                self.assertEqual(path.read_bytes(), before)

    def test_digest_and_saved_evidence_are_byte_stable(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "result.json"
            runner.save(path, {"outcome": "rejected", "count": 0})
            first = runner.digest(path)
            self.assertEqual(runner.load(path), {"outcome": "rejected", "count": 0})
            runner.save(path, {"outcome": "rejected", "count": 0})
            self.assertEqual(runner.digest(path), first)
            runner.save(path, {"outcome": "accepted", "count": 1})
            self.assertNotEqual(runner.digest(path), first)
            self.assertFalse(path.with_suffix(".json.tmp").exists())


class RunnerFlowTests(unittest.TestCase):
    """Exercise the full coordinator with disk evidence and a fake worker.

    No API is contacted and no process, model, or container is launched.
    """

    def setUp(self):
        from qualification.test_contract import ANCHOR, proposal

        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.here = self.root / "qualification"
        self.here.mkdir()
        (self.root / "local-model").mkdir()
        self.output = self.root / "output"
        self.anchor = dict(ANCHOR)
        self.plan = proposal()
        sample = {
            "input": {"anchor": self.anchor, "history": []},
            "expectations": [
                {
                    "rule": "range",
                    "sensor": "temperature",
                    "from_s": 0,
                    "to_s": 180,
                    "min": 20,
                    "max": 95,
                }
            ],
        }
        dataset = {
            "scenarios": [dict(sample, id=f"eval-{index}") for index in range(30)],
            "development_examples": [
                dict(sample, id="dev-one"),
                dict(sample, id="dev-two"),
            ],
            "evaluation_seeds": [13, 17, 23],
        }
        runner.save(self.here / "scenarios.json", dataset)
        runner.save(
            self.root / "local-model/model.lock.json", {"model_name": "synthetic-test"}
        )
        (self.here / "prompt.txt").write_text(
            "Synthetic test prompt.", encoding="utf-8"
        )
        self.args = SimpleNamespace(
            phase="develop",
            manifest=None,
            output=str(self.output),
            url="http://unused-in-tests",
            model_dir="unused",
            monitor_status=None,
        )
        for patcher in (
            mock.patch.object(runner, "ROOT", self.root),
            mock.patch.object(runner, "HERE", self.here),
            mock.patch.object(
                runner, "fingerprint", return_value={"test-fixture": "frozen"}
            ),
            mock.patch.object(runner, "provenance", return_value={"mocked": True}),
            mock.patch("builtins.print"),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    def envelope(self):
        return {
            "message": {"content": json.dumps(self.plan)},
            "done": True,
            "done_reason": "stop",
            "prompt_eval_count": 70,
            "eval_count": 150,
        }

    def worker(self, command, *, envelope=None, code=0, write_metadata=True, **kwargs):
        response = Path(command[-1])
        if write_metadata:
            runner.save(response, {"http_status": 200, "body_bytes": 0})
            raw = self.envelope() if envelope is None else envelope
            Path(str(response) + ".raw").write_text(json.dumps(raw), encoding="utf-8")
        return subprocess.CompletedProcess(command, code, stdout="", stderr="")

    def evidence(self):
        summary = runner.load(self.output / "summary.json")
        attempts = [
            json.loads(line)
            for line in (self.output / "results.ndjson").read_text().splitlines()
        ]
        self.assertEqual(summary["attempts"], len(attempts))
        return summary, attempts

    def test_hard_timeout_aborts_without_launching_second_case(self):
        with mock.patch.object(
            runner.subprocess,
            "run",
            side_effect=subprocess.TimeoutExpired("mock worker", 300),
        ) as process:
            self.assertEqual(runner.run(self.args), 1)
        process.assert_called_once()
        self.assertEqual(process.call_args.kwargs["timeout"], 300)
        summary, attempts = self.evidence()
        self.assertEqual(len(attempts), 1)
        self.assertFalse(attempts[0]["usable"])
        self.assertIn("hard_timeout_300s", attempts[0]["rejection_reasons"])
        self.assertIn("termination", summary["abort_reason"])
        self.assertFalse(summary["qualification_passed"])

    def test_missing_metadata_is_uncertain_even_if_worker_exits_zero(self):
        def missing(command, **kwargs):
            return self.worker(command, write_metadata=False, **kwargs)

        with mock.patch.object(
            runner.subprocess, "run", side_effect=missing
        ) as process:
            self.assertEqual(runner.run(self.args), 1)
        process.assert_called_once()
        summary, attempts = self.evidence()
        self.assertEqual(len(attempts), 1)
        self.assertFalse(attempts[0]["usable"])
        self.assertIn("metadata", summary["abort_reason"])
        self.assertIn("uncertain", summary["abort_reason"])

    def test_nonzero_worker_exit_aborts_with_no_second_case(self):
        def failed(command, **kwargs):
            return self.worker(command, code=7, write_metadata=False, **kwargs)

        with mock.patch.object(runner.subprocess, "run", side_effect=failed) as process:
            self.assertEqual(runner.run(self.args), 1)
        process.assert_called_once()
        summary, attempts = self.evidence()
        self.assertEqual(attempts[0]["worker_exit_code"], 7)
        self.assertFalse(attempts[0]["usable"])
        self.assertIn("uncertain", summary["abort_reason"])

    def test_corrupt_metadata_aborts_without_second_case(self):
        def corrupt(command, **kwargs):
            Path(command[-1]).write_text("{truncated", encoding="utf-8")
            return subprocess.CompletedProcess(command, 0, stdout="", stderr="")

        with mock.patch.object(
            runner.subprocess, "run", side_effect=corrupt
        ) as process:
            self.assertEqual(runner.run(self.args), 1)
        process.assert_called_once()
        summary, attempts = self.evidence()
        self.assertFalse(attempts[0]["usable"])
        self.assertIn("metadata", summary["abort_reason"])

    def test_list_envelope_is_rejected_cleanly_and_next_case_can_run(self):
        calls = 0

        def malformed_then_valid(command, **kwargs):
            nonlocal calls
            calls += 1
            return self.worker(
                command, envelope=[] if calls == 1 else self.envelope(), **kwargs
            )

        with mock.patch.object(
            runner.subprocess, "run", side_effect=malformed_then_valid
        ) as process:
            self.assertEqual(runner.run(self.args), 0)
        self.assertEqual(process.call_count, 2)
        summary, attempts = self.evidence()
        self.assertIsNone(summary["abort_reason"])
        self.assertFalse(attempts[0]["usable"])
        self.assertEqual(
            attempts[0]["rejection_reasons"], ["response_envelope_not_object"]
        )
        self.assertTrue(attempts[1]["usable"])
        self.assertEqual(
            (self.output / "dev-one-seed-13.response.json.raw").read_text(), "[]"
        )

    def test_evidence_write_failure_aborts_and_never_counts_as_usable(self):
        original_save = runner.save

        def fail_plan_save(path, value):
            if str(path).endswith(".playback.json"):
                raise OSError("simulated evidence disk failure")
            return original_save(path, value)

        with (
            mock.patch.object(
                runner.subprocess, "run", side_effect=self.worker
            ) as process,
            mock.patch.object(runner, "save", side_effect=fail_plan_save),
        ):
            self.assertEqual(runner.run(self.args), 1)
        process.assert_called_once()
        summary, attempts = self.evidence()
        self.assertTrue(attempts[0]["structurally_valid"])
        self.assertFalse(attempts[0]["usable"])
        self.assertEqual(summary["usable"], 0)
        self.assertEqual(summary["accepted_generated_coverage_s"], 0)
        self.assertIn("Evidence I/O failed", summary["abort_reason"])

    def test_monitor_failure_aborts_before_second_case(self):
        self.args.monitor_status = "mock-monitor.json"
        with (
            mock.patch.object(
                runner.subprocess, "run", side_effect=self.worker
            ) as process,
            mock.patch.object(
                runner,
                "monitor_status",
                side_effect=[
                    {"run_id": "monitor-1"},
                    ValueError("transient monitoring failure"),
                ],
            ) as monitor,
        ):
            self.assertEqual(runner.run(self.args), 1)
        process.assert_called_once()
        self.assertEqual(monitor.call_count, 2)
        summary, attempts = self.evidence()
        self.assertEqual(len(attempts), 1)
        self.assertFalse(summary["gates"]["monitoring_workload_valid"])
        self.assertFalse(summary["qualification_passed"])
        self.assertIn("monitoring workload failed", summary["abort_reason"])

    def test_timeout_uncertainty_survives_simultaneous_monitoring_failure(self):
        self.args.monitor_status = "mock-monitor.json"
        with (
            mock.patch.object(
                runner.subprocess,
                "run",
                side_effect=subprocess.TimeoutExpired("mock worker", 300),
            ) as process,
            mock.patch.object(
                runner,
                "monitor_status",
                side_effect=[{"run_id": "monitor-1"}, ValueError("monitor stopped")],
            ),
        ):
            self.assertEqual(runner.run(self.args), 1)
        process.assert_called_once()
        summary, attempts = self.evidence()
        self.assertTrue(attempts[0]["server_termination_uncertain"])
        self.assertIn("termination", summary["abort_reason"])
        self.assertIn("monitor", summary["abort_reason"])
        self.assertFalse(summary["gates"]["monitoring_workload_valid"])
        self.assertFalse(attempts[0]["usable"])

    def test_successful_development_exits_zero_without_qualifying(self):
        with mock.patch.object(
            runner.subprocess, "run", side_effect=self.worker
        ) as process:
            self.assertEqual(runner.run(self.args), 0)
        self.assertEqual(process.call_count, 2)
        summary, attempts = self.evidence()
        self.assertEqual(summary["usable"], 2)
        self.assertFalse(summary["qualification_passed"])
        self.assertIsNone(summary["abort_reason"])
        self.assertTrue(all(attempt["usable"] for attempt in attempts))

    def test_selected_development_inputs_use_all_seeds_and_archive_exact_bytes(self):
        dataset = runner.load(self.here / "scenarios.json")
        sample = dataset["development_examples"][0]
        dataset["development_examples"] = [
            dict(sample, id=f"selected-dev-{index:02d}") for index in range(12)
        ]
        selected_dataset = self.here / "selected-dataset.json"
        selected_prompt = self.here / "selected-prompt.txt"
        runner.save(selected_dataset, dataset)
        prompt_bytes = b"\xef\xbb\xbfSelected prompt.\r\nSecond line.\r\n"
        selected_prompt.write_bytes(prompt_bytes)
        self.args.dataset = str(selected_dataset)
        self.args.prompt = str(selected_prompt)
        self.args.development_seeds = "all"
        with mock.patch.object(
            runner.subprocess, "run", side_effect=self.worker
        ) as worker:
            self.assertEqual(runner.run(self.args), 0)
        self.assertEqual(worker.call_count, 36)
        summary, attempts = self.evidence()
        self.assertEqual(summary["usable"], 36)
        self.assertFalse(summary["qualification_passed"])
        self.assertEqual(
            [(item["scenario_id"], item["seed"]) for item in attempts],
            [
                (f"selected-dev-{index:02d}", seed)
                for index in range(12)
                for seed in runner.SEEDS
            ],
        )
        self.assertEqual(
            (self.output / "dataset.json").read_bytes(), selected_dataset.read_bytes()
        )
        self.assertEqual((self.output / "prompt.txt").read_bytes(), prompt_bytes)
        request = runner.load(self.output / "selected-dev-00-seed-13.request.json")
        self.assertEqual(
            request["body"]["messages"][0]["content"],
            "Selected prompt.\nSecond line.\n",
        )
        manifest = runner.load(self.output / "manifest.json")
        self.assertEqual(manifest["attempt_seeds"], runner.SEEDS)
        self.assertEqual(manifest["development_seed_mode"], "all")
        provenance = runner.load(self.output / "provenance.json")
        self.assertEqual(provenance["selected_inputs"], manifest["selected_inputs"])
        self.assertEqual(
            manifest["selected_inputs"]["dataset"]["sha256"],
            runner.digest(selected_dataset),
        )
        self.assertEqual(len(runner.load(self.output / "scenarios.json")), 12)

    def test_evaluation_keeps_all_three_seeds_regardless_of_development_seed_mode(self):
        dataset = runner.load(self.here / "scenarios.json")
        dataset["freeze"] = {"status": "frozen"}
        runner.save(self.here / "scenarios.json", dataset)
        manifest = self.root / "freeze.json"
        runner.freeze(manifest)
        self.args.phase = "evaluate"
        self.args.manifest = str(manifest)
        self.args.monitor_status = "fake-monitor.json"
        self.args.development_seeds = "single"
        with (
            mock.patch.object(
                runner.subprocess, "run", side_effect=self.worker
            ) as worker,
            mock.patch.object(
                runner, "monitor_status", return_value={"run_id": "monitor-1"}
            ),
        ):
            self.assertEqual(runner.run(self.args), 0)
        self.assertEqual(worker.call_count, 90)
        summary, attempts = self.evidence()
        self.assertEqual(
            len({(item["scenario_id"], item["seed"]) for item in attempts}), 90
        )
        self.assertEqual({item["seed"] for item in attempts}, set(runner.SEEDS))
        self.assertTrue(summary["qualification_passed"])


class WorkerEvidenceTests(unittest.TestCase):
    def test_complete_response_bytes_are_preserved_without_rewriting(self):
        with tempfile.TemporaryDirectory() as directory:
            request = Path(directory) / "request.json"
            response = Path(directory) / "response.json"
            runner.save(
                request,
                {"url": "http://isolated-model:11434", "body": {"model": "pinned"}},
            )
            raw = b'{"message": {"content": "raw output"}, "done": true}\n'
            with mock.patch.object(runner, "api", return_value=(200, raw)) as api:
                self.assertEqual(runner.request_worker(str(request), str(response)), 0)
                api.assert_called_once()
            self.assertEqual(Path(str(response) + ".raw").read_bytes(), raw)
            self.assertEqual(runner.load(response)["body_bytes"], len(raw))

    def test_transport_failure_is_uncertain_and_never_retried(self):
        with tempfile.TemporaryDirectory() as directory:
            request = Path(directory) / "request.json"
            response = Path(directory) / "response.json"
            runner.save(
                request,
                {"url": "http://isolated-model:11434", "body": {"model": "pinned"}},
            )
            with mock.patch.object(
                runner, "api", side_effect=TimeoutError("socket timed out")
            ) as api:
                self.assertEqual(runner.request_worker(str(request), str(response)), 2)
                api.assert_called_once()
            saved = runner.load(response)
            self.assertTrue(saved["server_termination_uncertain"])
            self.assertIn("TimeoutError", saved["transport_error"])
            self.assertFalse(Path(str(response) + ".raw").exists())


class MonitorTests(unittest.TestCase):
    def status(self):
        return {
            "updated_at": 1000,
            "healthy": True,
            "last_error": None,
            "indexed_records": 100,
            "query_successes": 20,
            "run_id": "monitor-1",
            "query_samples": 23,
            "healthy_samples": 20,
            "unhealthy_samples": 3,
            "request_errors": 0,
            "running": True,
        }

    def call(self, status, baseline=None):
        with (
            mock.patch.object(runner, "load", return_value=status),
            mock.patch.object(runner.time, "time", return_value=1005),
        ):
            if baseline is None:
                return runner.monitor_status("unused.json")
            return runner.monitor_status("unused.json", baseline=baseline)

    def test_fresh_healthy_ingestion_and_queries_required(self):
        self.assertEqual(self.call(self.status())["run_id"], "monitor-1")
        for changed in (
            {"updated_at": 900},
            {"updated_at": 1100},
            {"healthy": False},
            {"last_error": "indexing failed"},
            {"indexed_records": 0},
            {"query_successes": 0},
        ):
            status = dict(self.status(), **changed)
            with self.subTest(changed=changed), self.assertRaises(ValueError):
                self.call(status)

    def test_monitoring_cannot_restart_mid_evaluation(self):
        status = dict(self.status(), run_id="restarted-monitor")
        with self.assertRaises(ValueError):
            self.call(status, self.status())

    def test_recovered_transient_failure_still_invalidates_workload(self):
        baseline = self.status()
        status = dict(
            baseline,
            query_samples=25,
            healthy_samples=21,
            unhealthy_samples=4,
            query_successes=21,
        )
        with self.assertRaises(ValueError):
            self.call(status, baseline)

    def test_baseline_startup_failures_do_not_invalidate_healthy_run(self):
        baseline = self.status()
        status = dict(
            baseline, query_samples=25, healthy_samples=22, query_successes=22
        )
        self.assertTrue(self.call(status, baseline)["healthy"])


class InputSelectionTests(unittest.TestCase):
    """Use actual selected bytes and runtime hashes without model calls."""

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.here = self.root / "qualification"
        self.here.mkdir()
        self.variant_dir = self.here / "experiments"
        self.variant_dir.mkdir()
        base = {
            "input": {
                "anchor": {"temperature": 50, "pressure": 2, "water_level": 60},
                "history": [],
            },
            "expectations": [
                {
                    "rule": "range",
                    "sensor": "temperature",
                    "from_s": 0,
                    "to_s": 180,
                    "min": 20,
                    "max": 95,
                }
            ],
        }
        self.dataset = {
            "freeze": {"status": "frozen"},
            "scenarios": [dict(base, id=f"case-{index:02d}") for index in range(30)],
            "development_examples": [dict(base, id="dev-one")],
            "evaluation_seeds": list(runner.SEEDS),
        }
        runner.save(self.here / "scenarios.json", self.dataset)
        (self.here / "prompt.txt").write_text("Original prompt.", encoding="utf-8")
        self.selected_dataset = self.variant_dir / "selected.json"
        self.selected_prompt = self.variant_dir / "selected.txt"
        runner.save(self.selected_dataset, self.dataset)
        self.selected_prompt.write_bytes(
            b"\xef\xbb\xbfSelected prompt.\r\nSecond line.\r\n"
        )
        self.files = [
            "qualification/run.py",
            "qualification/contract.py",
            "qualification/monitor_workload.py",
            "qualification/scenarios.json",
            "qualification/prompt.txt",
        ]
        for name in self.files[:3]:
            (self.root / name).write_text(
                "# Runtime fixture: " + name, encoding="utf-8"
            )
        for patcher in (
            mock.patch.object(runner, "ROOT", self.root),
            mock.patch.object(runner, "HERE", self.here),
            mock.patch.object(runner, "FROZEN_FILES", self.files),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.manifest_path = self.root / "frozen.json"
        self.args = SimpleNamespace(
            phase="evaluate",
            manifest=str(self.manifest_path),
            dataset=str(self.selected_dataset),
            prompt=str(self.selected_prompt),
            development_seeds="single",
            output=str(self.root / "output"),
            url="http://unused",
            model_dir="unused",
            monitor_status="unused",
        )

    def freeze_selected(self):
        runner.freeze(self.manifest_path, self.selected_dataset, self.selected_prompt)
        return runner.load(self.manifest_path)

    def assert_preflight_rejects(self, message):
        with (
            mock.patch.object(runner, "provenance") as provenance,
            mock.patch.object(runner.subprocess, "run") as worker,
            self.assertRaisesRegex(ValueError, message),
        ):
            runner.run(self.args)
        provenance.assert_not_called()
        worker.assert_not_called()
        self.assertFalse(Path(self.args.output).exists())

    def test_freeze_binds_actual_selected_paths_and_all_runtime_bytes(self):
        manifest = self.freeze_selected()
        selected = manifest["selected_inputs"]
        self.assertEqual(
            selected["dataset"]["path"], "qualification/experiments/selected.json"
        )
        self.assertEqual(
            selected["prompt"]["path"], "qualification/experiments/selected.txt"
        )
        for kind, path in (
            ("dataset", self.selected_dataset),
            ("prompt", self.selected_prompt),
        ):
            self.assertEqual(selected[kind]["sha256"], runner.digest(path))
            self.assertEqual(
                manifest["files"][selected[kind]["path"]], runner.digest(path)
            )
        self.assertNotIn("qualification/scenarios.json", manifest["files"])
        self.assertNotIn("qualification/prompt.txt", manifest["files"])
        for name in self.files[:3]:
            self.assertEqual(manifest["files"][name], runner.digest(self.root / name))

    def test_default_freeze_keeps_legacy_input_paths_and_explicit_identity(self):
        runner.freeze(self.manifest_path)
        manifest = runner.load(self.manifest_path)
        self.assertIn("qualification/scenarios.json", manifest["files"])
        self.assertIn("qualification/prompt.txt", manifest["files"])
        self.assertEqual(
            manifest["selected_inputs"]["dataset"]["path"],
            "qualification/scenarios.json",
        )

    def test_changed_selected_prompt_or_dataset_is_rejected_before_any_model_work(self):
        for kind in ("prompt", "dataset"):
            with self.subTest(kind=kind):
                self.manifest_path.unlink(missing_ok=True)
                self.freeze_selected()
                path = (
                    self.selected_prompt if kind == "prompt" else self.selected_dataset
                )
                original = path.read_bytes()
                if kind == "prompt":
                    path.write_bytes(original + b"Changed.")
                else:
                    changed = runner.load(path)
                    changed["scenarios"][0]["input"]["context"] = "Changed input."
                    runner.save(path, changed)
                self.assert_preflight_rejects("frozen selection")
                path.write_bytes(original)

    def test_identical_bytes_at_a_different_selected_path_are_not_silently_substituted(
        self,
    ):
        self.freeze_selected()
        alternate = self.variant_dir / "same-content-different-path.txt"
        alternate.write_bytes(self.selected_prompt.read_bytes())
        self.args.prompt = str(alternate)
        self.assert_preflight_rejects("frozen selection")

    def test_runtime_code_change_is_rejected_even_when_inputs_are_unchanged(self):
        self.freeze_selected()
        (self.here / "contract.py").write_text("# Changed runtime", encoding="utf-8")
        self.assert_preflight_rejects("Frozen files/settings changed")

    def test_freeze_and_evaluation_require_the_selected_dataset_to_be_frozen(self):
        self.dataset["freeze"]["status"] = "draft"
        runner.save(self.selected_dataset, self.dataset)
        with self.assertRaisesRegex(ValueError, "freeze.status"):
            runner.freeze(
                self.manifest_path, self.selected_dataset, self.selected_prompt
            )
        self.assertFalse(self.manifest_path.exists())
        self.assert_preflight_rejects("freeze.status")

    def test_selection_cannot_escape_the_read_only_worktree(self):
        with tempfile.TemporaryDirectory() as outside:
            prompt = Path(outside) / "outside.txt"
            prompt.write_text("Outside prompt", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "inside the worktree"):
                runner.selected_input_paths(self.selected_dataset, prompt)

    def test_legacy_manifest_cannot_select_a_different_input(self):
        runner.freeze(self.manifest_path)
        manifest = runner.load(self.manifest_path)
        manifest.pop("selected_inputs")
        runner.save(self.manifest_path, manifest)
        self.assert_preflight_rejects("legacy manifest")

    def test_cli_forwards_selected_files_to_freeze(self):
        with (
            mock.patch.object(
                runner.sys,
                "argv",
                [
                    "qualification.run",
                    "--freeze",
                    "new-freeze.json",
                    "--dataset",
                    "qualification/experiments/selected.json",
                    "--prompt",
                    "qualification/experiments/selected.txt",
                    "--development-seeds",
                    "all",
                ],
            ),
            mock.patch.object(runner, "freeze") as freeze,
        ):
            self.assertEqual(runner.main(), 0)
        freeze.assert_called_once_with(
            "new-freeze.json",
            "qualification/experiments/selected.json",
            "qualification/experiments/selected.txt",
        )


if __name__ == "__main__":
    unittest.main()
