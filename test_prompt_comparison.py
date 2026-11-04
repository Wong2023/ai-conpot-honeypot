"""Offline prompt, scoring, provider and bounded-run regression coverage."""

import copy
import hashlib
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest

from conpot.core.plant_models import (
    SYSTEM_PROMPT,
    AttemptBudget,
    OpenAIBackend,
    OllamaBackend,
    messages_for,
    prepare_request,
)
from conpot.core.plant_prompts import (
    repair_teaching_examples,
    teaching_examples,
    system_prompt,
    response_format,
    TRANSITION_SCHEMA,
)
from migration.compare_prompt_models import (
    make_store,
    case_request,
    score_record,
    summary,
    select_candidate,
    qualifies,
    check_host,
    RunStopped,
    supervised,
    SETTINGS,
    freeze,
    evaluate,
    provider_run,
)
from migration.prompt_cases import (
    confirmation_cases,
    development_cases,
    inspect_raw,
    fixed_output,
)
from migration.run_openai_prompt_repair import repair_cases


def example():
    item = teaching_examples()[0]
    return item["input"], item["output"]


def response(value, finish="stop", refusal=None):
    return SimpleNamespace(
        choices=[
            SimpleNamespace(
                message=SimpleNamespace(content=json.dumps(value), refusal=refusal),
                finish_reason=finish,
            )
        ],
        model="gpt-4o-mini-2024-07-18",
        usage=SimpleNamespace(
            prompt_tokens=100, completion_tokens=40, total_tokens=140
        ),
    )


def test_baseline_is_exact_and_defaults_do_not_change():
    request, _ = example()
    assert messages_for(request) == messages_for(request, "A")
    assert messages_for(request)[0]["content"] == SYSTEM_PROMPT
    assert response_format("openai", "A") == {"type": "json_object"}
    assert response_format("ollama", "A") == "json"
    assert OllamaBackend().num_thread == 16
    assert OllamaBackend().strict_input is False
    assert system_prompt("C", SYSTEM_PROMPT) == system_prompt("D", SYSTEM_PROMPT)
    assert system_prompt("B", SYSTEM_PROMPT) != SYSTEM_PROMPT
    with pytest.raises(ValueError):
        messages_for(request, "unknown")


@pytest.mark.parametrize("item", teaching_examples(), ids=lambda item: item["name"])
def test_examples_have_exact_semantics(item):
    assert item["input"]["from_time"] == item["input"]["to_time"]
    checked = inspect_raw(json.dumps(item["output"]), item["input"], {})
    assert checked["issues"] == []
    assert item["output"]["actual"] == item["input"]["actual"]


@pytest.mark.parametrize(
    "item", repair_teaching_examples(), ids=lambda item: item["name"]
)
def test_repair_examples_have_exact_semantics(item):
    checked = inspect_raw(json.dumps(item["output"]), item["input"], {})
    assert checked["issues"] == []


def test_repair_examples_cover_observed_failure_modes():
    examples = repair_teaching_examples()
    names = {item["name"] for item in examples}
    assert any(
        item["input"]["to_time"] > item["input"]["from_time"] for item in examples
    )
    assert any(
        event["kind"] == "override" and event["key"] == "30003"
        for item in examples
        for event in item["input"]["events"]
    )
    assert {
        "positive-duration MANUAL cooling and feed",
        "AUTO decision before positive-duration evolution",
        "end-time event changes output but not trajectory",
        "pressure counterfactual base",
        "pressure counterfactual with reporting override",
    } <= names
    pressure = [
        item["output"] for item in examples if "pressure counterfactual" in item["name"]
    ]
    assert pressure[0] == pressure[1]


def test_repair_runner_uses_only_independent_failure_cases():
    cases = repair_cases()
    assert len(cases) == 20
    assert all(case["episode"] == case["id"] for case in cases)
    assert len({case["id"] for case in cases}) == len(cases)


def test_examples_keep_two_messages_and_input_budget_never_truncates():
    request, _ = example()
    original = copy.deepcopy(request)
    request["history"] = [{"time": -1}] * 4
    original = copy.deepcopy(request)
    assert [m["role"] for m in messages_for(request, "C")] == ["system", "user"]
    with pytest.raises(ValueError, match="refusing truncation"):
        prepare_request(request, lambda _: 3073, "C", True)
    assert request == original
    assert prepare_request(request, lambda _: 3072, "C", True) == request


@pytest.mark.parametrize("variant", ("A", "B", "C", "D", "E"))
def test_openai_request_and_finish_metadata(variant):
    request, value = example()
    client = Mock()
    create = client.with_options.return_value.chat.completions.create
    create.return_value = response(value)
    backend = OpenAIBackend(
        client, variant=variant, strict_input=True, token_counter=lambda _: 99
    )
    assert backend.advance(request) == value
    args = create.call_args.kwargs
    assert args["response_format"] == response_format("openai", variant)
    assert args["messages"] == messages_for(request, variant)
    assert args["temperature"] == 0 and args["max_tokens"] == 512
    assert client.with_options.call_args.kwargs == {"max_retries": 0}
    assert backend.last_model == "gpt-4o-mini-2024-07-18"


@pytest.mark.parametrize("variant", ("A", "D"))
def test_ollama_request_and_durable_budget(variant, tmp_path):
    request, value = example()
    transport = Mock()
    transport.post.return_value.json.return_value = {
        "message": {"content": json.dumps(value)},
        "done": True,
        "done_reason": "stop",
        "model": "s7-honeypot-v2",
        "prompt_eval_count": 99,
        "eval_count": 35,
    }
    with patch("conpot.core.plant_models.httpx.Client") as cls:
        cls.return_value.__enter__.return_value = transport
        backend = OllamaBackend(
            variant=variant,
            strict_input=True,
            token_counter=lambda _: 99,
            num_thread=2,
            budget=AttemptBudget(tmp_path / "budget.json", 1),
        )
        assert backend.advance(request) == value
        payload = transport.post.call_args.kwargs["json"]
        assert payload["format"] == response_format("ollama", variant)
        assert payload["options"] == {
            "temperature": 0,
            "num_predict": 512,
            "num_ctx": 4096,
            "num_thread": 2,
            "num_gpu": 0,
        }
        with pytest.raises(RuntimeError):
            backend.advance(request)
        assert transport.post.call_count == 1


def test_schema_is_complete_and_not_shared_mutable_state():
    schema = response_format("ollama", "D")
    assert schema == TRANSITION_SCHEMA
    for node in (schema, schema["properties"]["actual"], schema["properties"]["pumps"]):
        assert node["additionalProperties"] is False
        assert set(node["required"]) == set(node["properties"])
    schema["required"].clear()
    assert len(TRANSITION_SCHEMA["required"]) == 2


@pytest.mark.parametrize(
    "finish,refusal", [("length", None), ("content_filter", None), ("stop", "refused")]
)
def test_refused_and_truncated_outputs_fail_but_keep_raw(finish, refusal):
    request, value = example()
    client = Mock()
    client.with_options.return_value.chat.completions.create.return_value = response(
        value, finish, refusal
    )
    backend = OpenAIBackend(client)
    with pytest.raises(ValueError):
        backend.advance(request)
    assert backend.last_raw == json.dumps(value)
    assert backend.last_metrics["completion_tokens"] == 40


@pytest.mark.parametrize(
    "raw",
    [
        "{}",
        "[]",
        '{"actual":{},"actual":{}}',
        '{"actual":{"30001":NaN},"pumps":{}}',
        "not json",
    ],
)
def test_malformed_raw_is_independently_rejected(raw):
    request, _ = example()
    assert inspect_raw(raw, request, {})["issues"] == ["schema"]


@pytest.mark.parametrize(
    "key,bad", [("30001", True), ("30002", "3.2"), ("30003", float("inf"))]
)
def test_sensor_type_and_finiteness(key, bad):
    request, value = example()
    value["actual"][key] = bad
    assert inspect_raw(json.dumps(value), request, {})["schema_valid"] is False


@pytest.mark.parametrize("bad", [True, 1.0, 2, "1"])
def test_pump_bits_are_integer_only(bad):
    request, value = example()
    value["pumps"]["1"] = bad
    assert inspect_raw(json.dumps(value), request, {})["schema_valid"] is False


def test_old_spoof_failure_is_recorded_before_runtime_rejection(tmp_path):
    case = next(c for c in development_cases() if c["id"] == "temperature-feedback-low")
    store, clock = make_store(tmp_path / "state.json", case)
    request = case_request(store, clock, case)
    value = {
        "actual": {"30001": 40, "30002": 3.2, "30003": 75},
        "pumps": {"1": 0, "2": 0},
    }
    record = score_record(
        case, request, {"raw": json.dumps(value), "result": value}, store
    )
    assert "measurement_copy_30001" in record["raw_issues"]
    assert "continuity_30001" in record["raw_issues"]
    assert not record["runtime_accepted"] and not record["passed"]
    assert store.snapshot(True)["actual"]["30001"] == 80


def test_confirmation_shape_and_initial_controls(tmp_path):
    cases = confirmation_cases()
    assert len(cases) == 56
    assert len({c["id"] for c in cases}) == 56
    assert sum(c["id"] == c["episode"] for c in cases) == 16
    assert sum(c["episode"] == "confirm-normal" for c in cases) == 20
    assert sum(c["episode"] == "confirm-recovery" for c in cases) == 20
    case = next(c for c in cases if c.get("semantic") == "release")
    store, clock = make_store(tmp_path / "state.json", case)
    request = case_request(store, clock, case)
    assert request["overrides"] == {"30001": 44, "30003": 94}
    value = {"actual": request["actual"], "pumps": {"1": 1, "2": 1}}
    assert inspect_raw(json.dumps(value), request, case)["issues"] == []


@pytest.mark.parametrize("semantic", ["hysteresis-order", "zero-feedback"])
def test_zero_duration_hysteresis_and_same_time_order(tmp_path, semantic):
    case = next(c for c in confirmation_cases() if c.get("semantic") == semantic)
    store, clock = make_store(tmp_path / "state.json", case)
    request = case_request(store, clock, case)
    expected = {"1": 0, "2": 1 if semantic == "hysteresis-order" else 0}
    value = {"actual": request["actual"], "pumps": expected}
    assert inspect_raw(json.dumps(value), request, case)["issues"] == []
    value["pumps"]["1"] = 1
    assert inspect_raw(json.dumps(value), request, case)["issues"]


def test_end_event_cannot_retroactively_heat(tmp_path):
    case = next(c for c in confirmation_cases() if c.get("semantic") == "end-event")
    store, clock = make_store(tmp_path / "state.json", case)
    request = case_request(store, clock, case)
    value = {"actual": {**request["actual"], "30001": 85}, "pumps": {"1": 0, "2": 0}}
    assert (
        "direction_temperature"
        in inspect_raw(json.dumps(value), request, case)["issues"]
    )
    assert fixed_output(request, "1") == 1


def test_mid_interval_envelope_excludes_full_interval_cooling(tmp_path):
    case = next(c for c in confirmation_cases() if c.get("semantic") == "mid-event")
    store, clock = make_store(tmp_path / "state.json", case)
    request = case_request(store, clock, case)
    value = {"actual": {**request["actual"], "30001": 82}, "pumps": {"1": 1, "2": 0}}
    assert (
        "causality_mid_event" in inspect_raw(json.dumps(value), request, case)["issues"]
    )


def test_skips_remain_in_denominator_and_no_false_winner():
    records = [
        {
            "case": "x",
            "episode": "x",
            "passed": True,
            "schema_valid": True,
            "runtime_accepted": True,
            "raw_issues": [],
            "latency_ms": 5,
        },
        {"case": "y", "episode": "r", "passed": False, "skipped": "prior_failure"},
    ]
    result = summary(records)
    assert result["planned"] == 2 and result["passed"] == 1 and result["skipped"] == 1
    perfect = {
        "planned": 56,
        "passed": 56,
        "independent_passes": 16,
        "rollout_passes": 40,
        "critical_failures": 0,
        "schema_valid": 56,
    }
    assert not qualifies({"passed": 20}, perfect, perfect)
    assert qualifies({"passed": 18}, perfect, {"passed": 55})
    assert not qualifies({"passed": 17}, perfect, {"passed": 0})


def test_selection_precedence():
    development = {
        v: {"passed": 10, "critical_failures": 2, "p50_ms": 100} for v in "BCD"
    }
    assert select_candidate(development, {"B": 20, "C": 30, "D": 30}) == "B"
    development["D"]["passed"] = 11
    assert select_candidate(development, {"B": 20, "C": 30, "D": 30}) == "D"
    development["C"]["passed"] = 11
    development["C"]["critical_failures"] = 1
    assert select_candidate(development, {"B": 20, "C": 30, "D": 30}) == "C"


def write_host(tmp_path, available=7 * 1024**3, low=0, age=0, deadline=1000):
    (tmp_path / "host-memory.json").write_text(
        json.dumps({"time": 100 - age, "available_bytes": available, "low_count": low})
    )
    (tmp_path / "launch.json").write_text(json.dumps({"deadline_epoch": deadline}))


@pytest.mark.parametrize(
    "kwargs,admission,reason",
    [
        ({"available": 5 * 1024**3}, True, "6GiB"),
        ({"low": 2}, False, "1GiB"),
        ({"age": 21}, False, "stale"),
        ({"deadline": 99}, False, "deadline"),
    ],
)
def test_resource_gates(tmp_path, kwargs, admission, reason):
    write_host(tmp_path, **kwargs)
    with patch("migration.compare_prompt_models.time.time", return_value=100):
        with pytest.raises(RunStopped, match=reason):
            check_host(tmp_path, admission)


def test_one_low_sample_does_not_stop_and_api_does_not_require_6GiB(tmp_path):
    write_host(tmp_path, available=2 * 1024**3, low=1)
    with patch("migration.compare_prompt_models.time.time", return_value=100):
        check_host(tmp_path)


def test_failed_dispatch_consumes_budget_and_reopening_cannot_reset(tmp_path):
    budget = AttemptBudget(tmp_path / "ledger.json", 2)
    budget.consume()
    AttemptBudget(tmp_path / "ledger.json", 2).consume()
    with pytest.raises(RuntimeError):
        AttemptBudget(tmp_path / "ledger.json", 2).consume()
    with pytest.raises(RuntimeError):
        AttemptBudget(tmp_path / "ledger.json", 3).consume()
    assert json.loads((tmp_path / "ledger.json").read_text())["used"] == 2


def test_timeout_stops_worker_without_retry(tmp_path):
    parent, child, process, context = Mock(), Mock(), Mock(), Mock()
    parent.poll.return_value = False
    process.is_alive.return_value = True
    context.Pipe.return_value = parent, child
    context.Process.return_value = process
    request, _ = example()
    with (
        patch("migration.compare_prompt_models.check_host"),
        patch("migration.compare_prompt_models.mp.get_context", return_value=context),
        patch(
            "migration.compare_prompt_models.time.monotonic", side_effect=[0, 121, 122]
        ),
    ):
        result = supervised("openai", "A", request, Path("unused"), "unused", tmp_path)
    assert result["abort"] and result["termination_uncertain"]
    assert context.Process.call_count == 1
    assert process.terminate.call_count == 1
    assert json.loads((tmp_path / "openai-budget.json").read_text())["used"] == 1


def test_full_rendered_counter_includes_examples():
    from migration.compare_process_models import TokenCounter

    counter = object.__new__(TokenCounter)
    counter.tokenizer = Mock()
    counter.tokenizer.encode.return_value.ids = list(range(123))
    request, _ = example()
    assert counter(messages_for(request, "C")) == 123
    rendered = counter.tokenizer.encode.call_args.args[0]
    assert "feedback separation" in rendered
    assert rendered.count("<|start_header_id|>") == 3


def test_launcher_is_scoped_to_experiment_resources():
    script = (Path(__file__).parent / "migration/run_prompt_comparison.ps1").read_text()
    assert "stop_development.ps1" not in script
    assert "down --timeout 5" in script and "down -v" not in script
    assert "--cpus','2'" in script
    assert "host-memory" in script
    assert "FileShare]::None" in script
    assert SETTINGS["attempt_limit"] == 200


def test_generated_history_and_rejection_end_rollout_without_repair(tmp_path):
    cases = [
        {
            "id": f"roll-{i}",
            "episode": "roll",
            "initial": {
                "analog_inputs": {"30001": 80, "30002": 3.2, "30003": 75},
                "coils": {"1": 0, "2": 0},
            },
            "duration": 15,
            "timed_commands": [],
            "direction": None,
            "expected_pumps": None,
        }
        for i in range(4)
    ]
    calls = []

    def fake(provider, variant, request, *args):
        calls.append(copy.deepcopy(request))
        temp = 79 if len(calls) == 1 else 40
        value = {
            "actual": {"30001": temp, "30002": 3.16, "30003": 75},
            "pumps": {"1": 1, "2": 0},
        }
        return {
            "raw": json.dumps(value),
            "result": value,
            "latency_ms": 1,
            "metrics": {},
        }

    with patch("migration.compare_prompt_models.supervised", side_effect=fake):
        result = evaluate(
            "openai",
            "B",
            "development",
            cases,
            tmp_path,
            Path("unused"),
            lambda _: 200,
            "unused",
            {},
        )
    assert len(calls) == 2
    assert calls[1]["actual"]["30001"] == 79
    assert calls[1]["history"][0]["actual"]["30001"] == 79
    assert result["planned"] == 4 and result["passed"] == 1 and result["skipped"] == 2
    second = json.loads((tmp_path / "openai/development/B/002-roll-1.json").read_text())
    assert second["raw_issues"] and second["rejection"] == "ValueError"


def test_freeze_preserves_original_bytes_and_rejects_source_change(tmp_path):
    source, output, models = (
        tmp_path / name for name in ("source", "output", "models")
    )
    for directory in (source / "local-model", output, models):
        directory.mkdir(parents=True)
    (source / "source.py").write_text("original")
    lock = {}
    for name in ("weights", "modelfile"):
        content = name.encode()
        (models / name).write_bytes(content)
        lock[name] = {
            "filename": name,
            "size": len(content),
            "sha256": hashlib.sha256(content).hexdigest(),
        }
    (source / "local-model/model.lock.json").write_text(json.dumps(lock))
    (models / "installed.json").write_text(json.dumps({"digest": "fixture"}))
    (output / "launch.json").write_text(json.dumps({"deadline_epoch": 1000}))
    with (
        patch("migration.compare_prompt_models.ROOT", source),
        patch("migration.compare_prompt_models.SOURCE_FILES", ("source.py",)),
        patch(
            "migration.compare_prompt_models.TokenCounter", return_value=lambda _: 100
        ),
    ):
        freeze(output, Path("unused"), models)
        before = (output / "source.zip").read_bytes()
        freeze(output, Path("unused"), models)
        assert (output / "source.zip").read_bytes() == before
        (source / "source.py").write_text("changed")
        with pytest.raises(ValueError, match="identity changed"):
            freeze(output, Path("unused"), models)


def test_input_rejection_cannot_dispatch_or_shorten_interval(tmp_path):
    cases = development_cases()[:1]
    with patch("migration.compare_prompt_models.supervised") as dispatch:
        result = evaluate(
            "openai",
            "C",
            "development",
            cases,
            tmp_path,
            Path("unused"),
            lambda _: 3073,
            "unused",
            {},
        )
    dispatch.assert_not_called()
    assert result["abort"] == "ValueError" and result["passed"] == 0
    saved = json.loads((tmp_path / "openai/development/C/001-idle.json").read_text())
    assert saved["request"]["to_time"] == 15


def test_probe_resource_abort_retains_specific_reason_without_more_calls(tmp_path):
    args = SimpleNamespace(
        output=tmp_path,
        provider="openai",
        tokenizer=Path("unused"),
        ollama_url="unused",
    )
    with (
        patch("migration.compare_prompt_models.check_host"),
        patch.dict("os.environ", {"OPENAI_API_KEY": "test-fixture"}),
        patch(
            "migration.compare_prompt_models.supervised",
            return_value={
                "abort": True,
                "error": "host_memory_below_1GiB",
                "termination_uncertain": True,
            },
        ) as call,
    ):
        result = provider_run(args, lambda _: 100)
    assert result["stop_reason"] == "host_memory_below_1GiB"
    assert result["status"] == "incomplete" and not result["qualified"]
    assert call.call_count == 1 and result["development"] == {}


def test_hosted_only_freeze_never_requires_local_model_files(tmp_path):
    source, output = tmp_path / "source", tmp_path / "output"
    source.mkdir()
    output.mkdir()
    (source / "source.py").write_text("fixture")
    (output / "launch.json").write_text(json.dumps({"providers": ["openai"]}))
    with (
        patch("migration.compare_prompt_models.ROOT", source),
        patch("migration.compare_prompt_models.SOURCE_FILES", ("source.py",)),
        patch(
            "migration.compare_prompt_models.TokenCounter", return_value=lambda _: 100
        ),
    ):
        freeze(output, Path("unused"), tmp_path / "absent-model-cache")
    frozen = json.loads((output / "freeze.json").read_text())
    assert frozen["models"] == {
        "openai": "gpt-4o-mini",
        "ollama": {"status": "excluded"},
    }


def test_hosted_scope_rejects_local_cli_before_freeze_or_inference(tmp_path):
    from migration.compare_prompt_models import main

    (tmp_path / "launch.json").write_text(json.dumps({"providers": ["openai"]}))
    with (
        patch(
            "sys.argv",
            [
                "runner",
                "--provider",
                "ollama",
                "--output",
                str(tmp_path),
                "--tokenizer",
                "unused",
            ],
        ),
        patch("migration.compare_prompt_models.freeze") as freeze_call,
    ):
        with pytest.raises(ValueError, match="excluded"):
            main()
    freeze_call.assert_not_called()
