"""Offline contract, runtime parity, supervision and real loopback protocol tests."""

import copy
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from conpot.core.plant_contract import (
    examples,
    model_input,
    validate_behavior,
    zero_time_outputs,
    controller_step,
)
from conpot.core.plant_models import (
    OpenAIBackend,
    OpenAITokenCounter,
    messages_for,
    AttemptBudget,
)
from conpot.core.plant_simulation import SimulationRuntime, end_controls
from migration.api_cases import independent_cases, inspect_raw
from migration.api_qualification import (
    make_store,
    summarize,
    RunGuard,
    Stopped,
    SupervisedBackend,
)


def response(value):
    return SimpleNamespace(
        model="gpt-4o-mini-2024-07-18",
        usage=SimpleNamespace(
            prompt_tokens=1900, completion_tokens=60, total_tokens=1960
        ),
        choices=[
            SimpleNamespace(
                finish_reason="stop",
                message=SimpleNamespace(content=json.dumps(value), refusal=None),
            )
        ],
    )


@pytest.mark.parametrize("example", examples(), ids=lambda e: e["name"])
def test_examples_satisfy_independent_rubric_and_runtime(example):
    assert not inspect_raw(example["request"], json.dumps(example["output"]))["issues"]
    assert validate_behavior(example["request"], example["output"]) == example["output"]


def test_pressure_reporting_and_bookkeeping_do_not_change_model_input():
    request = independent_cases("development")[0]["request"]
    variant = copy.deepcopy(request)
    variant["overrides"]["30002"] = 8.5
    variant["reported"]["30002"] = 8.5
    variant["revision"] += 2
    variant["events"] = [
        {"time": 0, "kind": "override", "key": "30002", "value": 7, "revision": 1}
    ]
    assert messages_for(request, "F") == messages_for(variant, "F")
    assert "pressure_bar" in model_input(request)["physical_start"]


@pytest.mark.parametrize("split", ("development", "confirmation"))
def test_frozen_initial_cases_fit_shared_openai_budget(split):
    counter = OpenAITokenCounter("gpt-4o-mini", "F")
    for case in independent_cases(split):
        assert counter(messages_for(case["request"], "F")) <= 3072


def test_real_factory_selects_variant_and_shared_preparer(monkeypatch):
    from conpot.protocols.modbus import ai_honeypot as plant

    monkeypatch.setenv("AI_SIM_PROMPT_VARIANT", "F")
    monkeypatch.setenv("AI_SIM_BACKEND", "openai")
    request = examples()[0]["request"]
    runtime = plant.make_backend()
    experiment = OpenAIBackend(None, plant.AI_MODEL, variant="F")
    assert runtime.variant == experiment.variant == "F"
    assert runtime.prepare(request) == experiment.prepare(request)
    assert runtime.token_counter(
        messages_for(request, "F")
    ) == experiment.token_counter(messages_for(request, "F"))
    monkeypatch.setenv("AI_SIM_PROMPT_VARIANT", "not-a-variant")
    with pytest.raises(ValueError):
        plant.make_backend()


def test_semantic_failure_retains_raw_and_pending_events(tmp_path):
    case = independent_cases("development")[0]
    case["request"]["events"] = [
        {"time": 0, "kind": "override", "key": "30001", "value": 39, "revision": 1}
    ]
    store, clock = make_store(tmp_path / "state.json", case["request"])
    initial = store.snapshot(True)
    invalid = {"actual": copy.deepcopy(initial["actual"]), "pumps": {"1": 1, "2": 1}}
    client = Mock()
    client.with_options.return_value.chat.completions.create.return_value = response(
        invalid
    )
    backend = OpenAIBackend(client, variant="F")
    assert not SimulationRuntime(store, backend).step(target=clock.value)
    assert backend.last_raw == json.dumps(invalid)
    assert store.snapshot(True)["actual"] == initial["actual"]
    assert store.snapshot(True)["events"] == initial["events"]
    assert store.snapshot()["simulation"]["simulation_time"] == 0


def test_api_timeout_charges_once_and_preserves_state_and_pending_events(tmp_path):
    import httpx
    from openai import APITimeoutError

    request = copy.deepcopy(independent_cases("development")[8]["request"])
    store, clock = make_store(tmp_path / "state.json", request)
    initial = store.snapshot(True)
    client = Mock()
    create = client.with_options.return_value.chat.completions.create
    create.side_effect = APITimeoutError(
        request=httpx.Request("POST", "https://example.invalid")
    )
    budget = AttemptBudget(tmp_path / "budget.json", limit=1)
    backend = OpenAIBackend(client, variant="F", budget=budget)
    backend.last_raw = "old reply"
    assert not SimulationRuntime(store, backend).step(target=clock.value)
    after = store.snapshot(True)
    assert after["actual"] == initial["actual"]
    assert after["events"] == initial["events"]
    assert after["simulation_time"] == initial["simulation_time"]
    assert backend.last_raw is None
    assert backend.last_metrics == {}
    assert json.loads((tmp_path / "budget.json").read_text())["used"] == 1
    create.assert_called_once()
    client.with_options.assert_called_once_with(max_retries=0)


def test_zero_time_hysteresis_uses_event_order():
    request = independent_cases("development")[13]["request"]
    outputs = zero_time_outputs(request)
    assert outputs["1"] == 0
    result = {"actual": request["actual"], "pumps": outputs}
    assert not inspect_raw(request, json.dumps(result))["issues"]
    bad = copy.deepcopy(result)
    bad["pumps"]["1"] = 1
    with pytest.raises(ValueError):
        validate_behavior(request, bad)


def test_no_invented_final_pump_label_inside_unknown_positive_time_band():
    request = independent_cases("development")[4]["request"]
    request["actual"] = {"30001": 70, "30002": 2.8, "30003": 75}
    for bit in (0, 1):
        result = {"actual": request["actual"], "pumps": {"1": bit, "2": bit}}
        assert not inspect_raw(request, json.dumps(result))["issues"]
        validate_behavior(request, result)


def test_saturation_allows_no_motion_only_at_driven_boundary():
    request = independent_cases("development")[18]["request"]
    result = {"actual": request["actual"], "pumps": {"1": 1, "2": 1}}
    validate_behavior(request, result)
    bad = copy.deepcopy(result)
    bad["actual"]["30001"] += 0.1
    with pytest.raises(ValueError):
        validate_behavior(request, bad)


def test_raw_oracle_checks_causality_without_exact_cross_call_equality():
    request = independent_cases("development")[19]["request"]
    bad = {"actual": copy.deepcopy(request["actual"]), "pumps": {"1": 1, "2": 1}}
    bad["actual"]["30001"] -= 4
    bad["actual"]["30003"] += 1
    assert "event_causality" in inspect_raw(request, json.dumps(bad))["issues"]
    with pytest.raises(ValueError, match="causality"):
        validate_behavior(request, bad)


def test_openai_refuses_unprepared_oversize_and_resets_previous_response():
    request = examples()[0]["request"]
    backend = OpenAIBackend(Mock(), variant="F", token_counter=lambda messages: 4000)
    backend.last_raw = "previous response"
    with pytest.raises(ValueError, match="3072"):
        backend.advance(request)
    assert backend.last_raw is None
    backend.client.with_options.assert_not_called()


def test_openai_fits_history_without_changing_events_or_horizon():
    request = copy.deepcopy(examples()[0]["request"])
    request["history"] = [
        {"time": i, "actual": request["actual"], "pumps": request["pumps"]}
        for i in range(100)
    ]
    fitted = OpenAIBackend(None, variant="F").prepare(request)
    assert len(fitted["history"]) < 100
    assert fitted["events"] == request["events"]
    assert fitted["to_time"] == request["to_time"]


def test_incomplete_rollout_and_slow_inference_cannot_qualify():
    record = {
        "passed": True,
        "runtime_accepted": True,
        "raw_score": {"schema_valid": True, "issues": []},
        "outcome": {"latency_ms": 500},
    }
    assert not summarize([record] * 19, 20)["qualified"]
    assert summarize([record] * 20, 20)["qualified"]
    record["outcome"]["latency_ms"] = 15000
    assert not summarize([record] * 20, 20)["qualified"]


def test_budget_consumed_before_dispatch_and_cannot_be_reset(tmp_path):
    guard = RunGuard(tmp_path, "integration")
    try:
        assert guard.consume({}) == 1
        assert (
            json.loads((tmp_path / "attempts/001.json").read_text())["status"]
            == "dispatch_pending"
        )
        assert json.loads((tmp_path / "budget.json").read_text())["used"] == 1
        (tmp_path / "allocations.json").write_text(json.dumps({"integration": 20}))
        with pytest.raises(Stopped, match="stage_attempt_budget"):
            guard.consume({})
        assert json.loads((tmp_path / "budget.json").read_text())["used"] == 1
    finally:
        guard.close()


def test_memory_and_deadline_stops_fail_closed(tmp_path):
    guard = RunGuard(tmp_path, "development")
    try:
        guard.reason = "host_memory_below_1GiB"
        with pytest.raises(Stopped, match="host_memory"):
            guard.check()
        guard.reason = None
        (tmp_path / "launch.json").write_text('{"deadline_epoch":0}')
        with pytest.raises(Stopped, match="two_hour"):
            guard.check()
    finally:
        guard.close()


def test_loopback_protocol_integration_without_model_calls(tmp_path, monkeypatch):
    from conpot.protocols.modbus import ai_honeypot as plant
    from migration.api_integration import run_integration

    monkeypatch.setenv("AI_SIM_PROMPT_VARIANT", "F")
    monkeypatch.setenv("AI_SIM_BACKEND", "openai")
    monkeypatch.setenv("AI_SESSION_SUMMARIES", "0")
    monkeypatch.setattr(plant, "client", None)

    class FixtureGuard:
        """Synthetic test fixture only; never used in the live runner."""

        def invoke(self, request):
            final = end_controls(request)
            pumps = controller_step(
                final["coils"],
                final["modes"],
                final["overrides"],
                final["setpoints"],
                request["actual"],
            )
            actual = copy.deepcopy(request["actual"])
            actual["30001"] = max(
                20, min(95, actual["30001"] + (-0.3 if pumps["1"] else 0.3))
            )
            actual["30003"] = max(
                0, min(100, actual["30003"] + (0.2 if pumps["2"] else -0.2))
            )
            actual["30002"] += -0.01 if pumps["1"] else 0.01
            pumps = controller_step(
                pumps, final["modes"], final["overrides"], final["setpoints"], actual
            )
            result = {"actual": actual, "pumps": pumps}
            validate_behavior(request, result)
            return {
                "result": result,
                "raw": json.dumps(result),
                "usage": {},
                "latency_ms": 1,
            }

    records = run_integration(tmp_path, FixtureGuard())
    assert len(records) == 20
    assert all(r["passed"] for r in records), [
        (
            r["id"],
            r.get("protocol_error"),
            r["protocol_read_during_inference"],
            r["raw_score"],
        )
        for r in records
        if not r["passed"]
    ]


def test_host_auto_replays_spoof_and_release_with_plant_only_replies(tmp_path):
    # Use a portable fixture with the same direction and duration as the live test.
    request = independent_cases("confirmation")[4]["request"]
    request.update(to_time=0, actual={"30001": 80, "30002": 3.2, "30003": 60})
    request["pumps"] = {"1": 1, "2": 1}
    store, clock = make_store(tmp_path / "state.json", request)
    store.host_auto = True
    client = Mock()
    create = client.with_options.return_value.chat.completions.create
    backend = OpenAIBackend(client, "gpt-4.1", variant="G")
    runtime = SimulationRuntime(store, backend)

    for commands, starting_temp, actual, bits, visible in (
        ([("override", "30001", 40)], 80, (85, 4.2, 65), (0, 1), 40),
        ([], 85, (90, 5.2, 70), (0, 1), 40),
        ([("release", "30001", None)], 90, (85, 4.2, 75), (1, 1), 85),
    ):
        if commands:
            store.apply(commands)
        assert list(store.snapshot()["coils"].values()) == list(bits)
        create.return_value = response(
            {"actual": dict(zip(("30001", "30002", "30003"), actual))}
        )
        clock.value += 15
        assert runtime.step(target=clock.value)
        payload = json.loads(create.call_args.kwargs["messages"][1]["content"])
        assert set(payload) == {
            "elapsed_seconds",
            "physical_start",
            "cooling",
            "feedwater",
        }
        assert payload["physical_start"]["30001"] == starting_temp
        assert (payload["cooling"], payload["feedwater"]) == bits
        assert store.snapshot()["analog_inputs"]["30001"] == visible
        assert store.snapshot(True)["actual"]["30001"] == actual[0]


def test_host_auto_splits_later_command_and_preserves_live_hysteresis(tmp_path):
    from conpot.core.plant_contract import plant_only_result

    request = independent_cases("confirmation")[4]["request"]
    request.update(to_time=0, actual={"30001": 70, "30002": 3.2, "30003": 60})
    request["pumps"] = {"1": 0, "2": 1}
    store, clock = make_store(tmp_path / "state.json", request)
    store.host_auto = True
    clock.value = 5
    store.apply([("override", "30001", 40)])
    clock.value = 10
    store.apply([("override", "30001", 90)])
    backend = OpenAIBackend(None, "gpt-4.1", variant="G")
    fitted = backend.prepare(store.request(target=15))
    assert fitted["to_time"] == 5
    assert len(fitted["events"]) == 1
    result = plant_only_result(fitted, {"30001": 71, "30002": 3.21, "30003": 61})
    assert result["pumps"]["1"] == 0
    view = store.commit(fitted, result)
    assert view["coils"]["1"] == 1
    assert len(store.snapshot(True)["events"]) == 1
