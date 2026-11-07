"""Offline correctness checks for the hosted experiment; no paid calls."""

import copy
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from . import gpt41_validation as g


@pytest.fixture(scope="module")
def plan():
    return g.select_plan(g.load_rows())


def test_plan_is_bounded_and_validation_only(plan):
    assert len(plan["independent"]) == 16
    assert len({r["id"] for r in plan["independent"]}) == 16
    assert plan["planned_calls"] <= 80
    assert all(
        r["source"] == "validation.csv" or r["category"].startswith("zero_")
        for r in plan["independent"]
    )
    for rows in plan["rollouts"].values():
        assert (
            abs(
                rows[-1]["input"]["start_seconds"]
                + rows[-1]["input"]["elapsed_seconds"]
                - rows[0]["input"]["start_seconds"]
                - 300
            )
            < 1e-5
        )


def test_frozen_canonical_prompt_has_no_reference_or_target(plan):
    case = plan["independent"][0]
    assert g.messages(case["input"], "canonical") == [
        {"role": "user", "content": g.c.render_prompt(case["input"])}
    ]
    informed = g.messages(case["input"], "reference_informed")
    assert len(informed) == 2 and informed[0]["content"] == g.REFERENCE_CONTEXT
    assert informed[1] == g.messages(case["input"], "canonical")[0]


def test_all_reference_targets_pass_scores(plan):
    for case in plan["independent"]:
        assert g.score(case["input"], case["target"], {"result": case["target"]})[
            "pass"
        ], case["id"]


def test_manual_rejection_still_records_raw_numeric_errors(plan):
    case = next(r for r in plan["independent"] if r["category"] == "all_manual")
    result = copy.deepcopy(case["target"])
    result["commands"]["heat_MW"] += 1
    scored = g.score(case["input"], case["target"], {"result": result})
    assert not scored["runtime_contract_valid"] and not scored["pass"]
    assert scored["controller_absolute_error"]["heat_MW"] > 0.9
    assert "sensor_absolute_error" in scored


def test_wrong_controller_and_memory_are_not_schema_success(plan):
    case = plan["independent"][0]
    result = copy.deepcopy(case["target"])
    result["commands"]["feedwater_kg_s"] += 1
    result["controller_memory"]["previous_error"]["heat_MW"] += 1
    scored = g.score(case["input"], case["target"], {"result": result})
    assert scored["runtime_contract_valid"] and not scored["pass"]
    assert not scored["controller_within_screening_limits"]
    assert not scored["memory_within_screening_limits"]


def test_all_independent_runtime_requests_and_fixtures(plan, tmp_path):
    clock = [0.0]
    store = g.DrumBoilerStore(tmp_path / "state.json", clock=lambda: clock[0])
    for case in plan["independent"]:
        request = case["input"]
        clock[0] = request["start_seconds"]
        g.seed_store(store, request)
        actual_request = store.request(
            request["start_seconds"] + request["elapsed_seconds"]
        )["input"]
        for key in request:
            if key == "elapsed_seconds":
                assert abs(actual_request[key] - request[key]) < 1e-6
            elif key == "reported_start":
                assert all(
                    abs(actual_request[key][k] - request[key][k]) < 1e-10
                    for k in g.c.SENSORS
                )
            else:
                assert actual_request[key] == request[key], (case["id"], key)
        backend = SimpleNamespace(advance=lambda req: case["target"], last_metrics={})
        assert g.SimulationRuntime(store, backend).step(
            request["start_seconds"] + request["elapsed_seconds"]
        )


@pytest.mark.parametrize("label", ["ordinary_rollout", "spoof_recovery_rollout"])
def test_reference_rollouts_replay_exact_controls_and_history(plan, tmp_path, label):
    rows = plan["rollouts"][label]
    clock = [rows[0]["input"]["start_seconds"]]
    store = g.DrumBoilerStore(tmp_path / "state.json", clock=lambda: clock[0])
    g.seed_store(store, rows[0]["input"])
    for case in rows:
        reference = case["input"]
        clock[0] = reference["start_seconds"]
        g.apply_config(store, reference)
        target = reference["start_seconds"] + reference["elapsed_seconds"]
        request = store.request(target)["input"]
        assert request["actual_start"] == reference["actual_start"]
        assert request["prior_commands"] == reference["prior_commands"]
        assert request["modes"] == reference["modes"]
        assert request["manual_commands"] == reference["manual_commands"]
        assert request["overrides"] == reference["overrides"]
        assert abs(request["start_seconds"] - reference["start_seconds"]) < 1e-6
        scored = g.score(request, case["target"], {"result": case["target"]})
        assert scored["pass"], (
            case["id"],
            request["start_seconds"],
            reference["start_seconds"],
            scored,
        )
        backend = SimpleNamespace(advance=lambda req: case["target"], last_metrics={})
        assert g.SimulationRuntime(store, backend).step(target)


def test_provider_request_is_strict_and_does_not_retry(plan, monkeypatch):
    import openai

    captured = []
    target = plan["independent"][0]["target"]

    def create(**kw):
        captured.append(kw)
        return SimpleNamespace(
            model="gpt-4.1-2025-04-14",
            usage=SimpleNamespace(
                model_dump=lambda: {"prompt_tokens": 100, "completion_tokens": 50}
            ),
            choices=[
                SimpleNamespace(
                    message=SimpleNamespace(content=json.dumps(target), refusal=None),
                    finish_reason="stop",
                )
            ],
        )

    class Fake:
        def __init__(self, **kw):
            assert (
                kw["max_retries"] == 0 and kw["base_url"] == "https://api.openai.com/v1"
            )
            kw["http_client"].close()
            self.chat = SimpleNamespace(completions=SimpleNamespace(create=create))

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

    monkeypatch.setattr(openai, "OpenAI", Fake)
    monkeypatch.setenv("OPENAI_API_KEY", "offline-test-only")
    sent = []
    pipe = SimpleNamespace(send=sent.append, close=lambda: None)
    g.provider_worker(pipe, plan["independent"][0]["input"], "canonical")
    assert sent[0]["result"] == target
    assert len(captured) == 1 and captured[0]["model"] == "gpt-4.1"
    assert captured[0]["response_format"]["json_schema"]["strict"]
    assert captured[0]["max_completion_tokens"] == 1024
