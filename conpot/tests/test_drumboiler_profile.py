"""State/wire/transport regressions; fixtures are measured Modelica outputs."""

import copy
import json
from pathlib import Path
import struct
from types import SimpleNamespace

import httpx
import pytest

from conpot.core import drumboiler_contract as c, drumboiler_io as wire
from conpot.core.drumboiler_runtime import DrumBoilerBackend, DrumBoilerStore, change


@pytest.fixture
def example():
    return json.loads(
        (Path(__file__).parent / "data" / "drumboiler_step.json").read_text(
            encoding="utf-8"
        )
    )


@pytest.fixture
def store(tmp_path):
    return DrumBoilerStore(tmp_path / "drum.json", clock=lambda: 0.0)


def test_reference_fixture_and_public_separation(store, example):
    request = store.request(15)
    assert request["input"] == example["input"]
    result = store.commit(request, example["target"])
    assert result["reported"] == example["target"]["actual"]
    assert "actual" not in result and "controller_memory" not in result
    assert json.loads(store.path.read_text())["actual"] == example["target"]["actual"]


def test_spoof_and_release_never_reset_physics(store):
    actual = copy.deepcopy(store._load()["actual"])
    view = store.apply([("override", "temperature_C", 40)])
    assert view["reported"]["temperature_C"] == 40
    assert store.state["actual"] == actual
    view = store.apply([("release", "temperature_C", None)])
    assert view["reported"] == actual


def test_newer_manual_command_survives_inflight_result(store, example):
    request = store.request(15)
    store.apply([("command", "feedwater_kg_s", 170)])
    view = store.commit(request, example["target"])
    assert view["commands"]["feedwater_kg_s"] == 170
    assert view["modes"]["feedwater_kg_s"] == "MANUAL"
    assert len(store.state["events"]) == 1


def test_event_segmentation(store):
    store._load()
    store.clock = lambda: 5
    store.apply([("override", "pressure_bar", 80)])
    store.clock = lambda: 9
    store.apply([("release", "pressure_bar", None)])
    request = store.request(15)
    assert request["to_time"] == 5 and request["input"]["overrides"] == {}
    store.state["simulation_time"] = 5
    store.state["controller_memory"]["last_decision_seconds"] = 0
    request = store.request(15)
    assert request["to_time"] == 9 and request["input"]["overrides"] == {
        "pressure_bar": 80
    }
    assert len(request["consumed"]) == 1


def test_mode_manual_freezes_last_command(store):
    old = store.snapshot()["commands"]["heat_MW"]
    view = store.apply([("mode", "heat_MW", "MANUAL")])
    assert view["commands"]["heat_MW"] == old
    assert store.request(15)["input"]["manual_commands"]["heat_MW"] == old


@pytest.mark.parametrize(
    "commands",
    [
        [("override", "pressure_bar", float("nan"))],
        [("command", "heat_MW", 0)],
        [("mode", "heat_MW", "INVALID")],
        [("setpoint", "water_volume_m3", 500)],
        [("command", "feedwater_kg_s", 170), ("override", "bad", 0)],
    ],
)
def test_atomic_command_rejection(store, commands):
    before = copy.deepcopy(store._load())
    with pytest.raises(ValueError):
        store.apply(commands)
    assert store.state == before


def test_rollback_after_persistence_failure(store, monkeypatch):
    before = copy.deepcopy(store._load())

    def fail():
        raise OSError("test disk error")

    monkeypatch.setattr(store, "save", fail)
    with pytest.raises(OSError):
        store.apply([("command", "heat_MW", 350)])
    assert store.state == before


def test_obsolete_reply_rejected(store, example):
    request = store.request(15)
    store.commit(request, example["target"])
    with pytest.raises(ValueError, match="obsolete"):
        store.commit(request, example["target"])


def test_wrong_profile_checkpoint_refused(tmp_path):
    path = tmp_path / "old.json"
    path.write_text('{"schema_version":2}')
    with pytest.raises(ValueError, match="own state"):
        DrumBoilerStore(path).snapshot()


def test_exact_manual_authority(example):
    request = copy.deepcopy(example["input"])
    request["modes"]["heat_MW"] = "MANUAL"
    result = copy.deepcopy(example["target"])
    result["controller_memory"]["previous_auto"]["heat_MW"] = False
    with pytest.raises(ValueError, match="MANUAL"):
        c.validate_result(request, result)


@pytest.mark.parametrize(
    "offset,raw,mask",
    [
        (1, b"\0" * 4, None),
        (0, b"\0" * 2, None),
        (41, b"\0", None),
        (44, b"\0" * 4, None),
        (0, b"\0" * 4, b"\1\0\0\0"),
        (40, b"\0", b"\x80"),
    ],
)
def test_s7_rejects_partial_and_readonly(offset, raw, mask):
    with pytest.raises((ValueError, PermissionError)):
        wire.db_write(offset, raw, mask)


def test_s7_bit_mode_only_changes_selected_bit():
    assert wire.db_write(40, b"\x05", b"\x02") == [("mode", "heat_MW", "MANUAL")]
    assert wire.db_write(42, b"\x04") == [("release", "water_volume_m3", None)]


def test_modbus_s7_same_float_image(store):
    facade = SimpleNamespace(
        load_permanent_state=store.snapshot, _apply=lambda cmd, ctx: store.apply(cmd)
    )
    response = wire.modbus(1, struct.pack(">BHH", 4, 30001, 8), facade)
    assert response[2:] == wire.db_image(store.snapshot())[:16]
    assert wire.modbus(2, struct.pack(">BHH", 6, 40001, 2), facade) == b"\x86\x03"
    assert wire.modbus(2, struct.pack(">BHH", 6, 40014, 2), facade) == b"\x86\x02"


def test_modbus_float_write_and_mode(store):
    facade = SimpleNamespace(
        load_permanent_state=store.snapshot, _apply=lambda cmd, ctx: store.apply(cmd)
    )
    pdu = struct.pack(">BHHBf", 16, 40003, 2, 4, 350)
    assert wire.modbus(2, pdu, facade) == pdu[:5]
    assert store.snapshot()["commands"]["heat_MW"] == 350
    assert store.snapshot()["modes"]["heat_MW"] == "MANUAL"
    wire.modbus(2, struct.pack(">BHH", 6, 40013, 7), facade)
    assert all(v == "AUTO" for v in store.snapshot()["modes"].values())


def test_raw_completion_transport_uses_training_prompt(store, example, monkeypatch):
    def respond(request):
        body = json.loads(request.content)
        assert body["raw"] and body["stream"] is False
        assert body["prompt"] == c.render_prompt(example["input"])
        assert request.url.path == "/api/generate"
        return httpx.Response(
            200,
            json={
                "done": True,
                "done_reason": "stop",
                "response": json.dumps(example["target"]),
                "eval_count": 123,
            },
        )

    original = httpx.Client
    monkeypatch.setattr(
        httpx,
        "Client",
        lambda **kw: original(transport=httpx.MockTransport(respond), **kw),
    )
    backend = DrumBoilerBackend("http://test.invalid", "trained-drum")
    result = backend.advance(store.request(15))
    assert result == example["target"] and backend.last_metrics["eval_count"] == 123


def test_zero_time_continuity_and_algebraic_flow(example):
    request = copy.deepcopy(example["input"])
    request["elapsed_seconds"] = 0
    result = copy.deepcopy(example["target"])
    result["actual"] = copy.deepcopy(request["actual_start"])
    result["actual"]["steam_flow_kg_s"] += 1
    c.validate_result(request, result)
    result["actual"]["temperature_C"] += 1
    with pytest.raises(ValueError, match="instantaneous"):
        c.validate_result(request, result)


def test_backlog_wakes_bounded_scheduler(store, example):
    store._load()
    store.clock = lambda: 45
    request = store.request(45)
    assert request["to_time"] == 15
    store.commit(request, example["target"])
    assert store.wake.is_set()


def test_rejected_model_reply_preserves_actual_and_pending_events(store, example):
    from conpot.core.plant_simulation import SimulationRuntime

    before = copy.deepcopy(store._load()["actual"])
    store.apply([("override", "temperature_C", 40)])
    result = copy.deepcopy(example["target"])
    result["actual"]["pressure_bar"] = -1
    backend = SimpleNamespace(advance=lambda request: result, last_metrics={})
    runtime = SimulationRuntime(store, backend)
    assert not runtime.step(15)
    assert store.state["actual"] == before and len(store.state["events"]) == 1
    assert store.snapshot()["simulation"]["status"] == "error"
    assert runtime.retry_at == 15


def test_drum_telemetry_records_local_endpoint(store, monkeypatch):
    from conpot.protocols.modbus import ai_honeypot as plant

    captured = []
    monkeypatch.setenv("AI_PLANT_PROFILE", "drumboiler-joint-v1")
    monkeypatch.setenv("OLLAMA_URL", "http://localhost:11434")
    monkeypatch.setattr(plant, "_publish", lambda view: None)
    monkeypatch.setattr(plant, "log_ai_telemetry", lambda **kw: captured.append(kw))
    monkeypatch.setattr(plant, "log_plant_observation", lambda **kw: None)
    plant._on_update("success", store.snapshot(), {}, 1)
    assert captured[0]["base_url"] == "http://localhost:11434"
    assert captured[0]["extra"]["ai_application"]["applied_sensors"] == list(c.SENSORS)


def test_windows_transient_checkpoint_lock_retries_only_replace(store, monkeypatch):
    from conpot.core import drumboiler_runtime

    store.snapshot()
    original = Path.replace
    attempts, sleeps = [], []

    def temporarily_locked(path, target):
        attempts.append((path, target))
        if len(attempts) <= 2:
            error = PermissionError("temporary sharing conflict")
            error.winerror = 32
            raise error
        return original(path, target)

    monkeypatch.setattr(Path, "replace", temporarily_locked)
    monkeypatch.setattr(drumboiler_runtime.time, "sleep", sleeps.append)
    view = store.apply([("command", "heat_MW", 350)])
    assert len(attempts) == 3 and sleeps == [0.01, 0.02]
    assert view["commands"]["heat_MW"] == 350
    assert (
        json.loads(store.path.read_text())["live"]["manual_commands"]["heat_MW"] == 350
    )
    assert len(store.state["events"]) == 1


@pytest.mark.parametrize("windows_error, expected_attempts", [(5, 6), (None, 1)])
def test_checkpoint_permission_failure_is_bounded_and_rolls_back(
    store, monkeypatch, windows_error, expected_attempts
):
    from conpot.core import drumboiler_runtime

    before = copy.deepcopy(store._load())
    calls = []

    def permanently_locked(path, target):
        calls.append(1)
        error = PermissionError("denied")
        if windows_error is not None:
            error.winerror = windows_error
        raise error

    monkeypatch.setattr(Path, "replace", permanently_locked)
    monkeypatch.setattr(drumboiler_runtime.time, "sleep", lambda _: None)
    with pytest.raises(PermissionError):
        store.apply([("command", "heat_MW", 350)])
    assert len(calls) == expected_attempts
    assert store.state == before
