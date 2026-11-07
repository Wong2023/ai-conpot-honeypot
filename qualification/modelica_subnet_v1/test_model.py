"""Numerical contract tests; these do not fit or qualify the boiler model."""

from dataclasses import replace
import json
from types import SimpleNamespace

import numpy as np
import pytest

torch = pytest.importorskip("torch")
pytest.importorskip("deepSI")

from .contract import Config
from .model import (
    configure_cpu,
    create_model,
    encode_numpy,
    step_numpy,
    StepExport,
    TorchPredictor,
    verify_deepsi,
)
from .training import (
    make_batch,
    rollout_loss,
    save_checkpoint,
    load_checkpoint,
    train_seed,
    identity,
)
from .export import save_restart, load_restart, export_qualified


@pytest.fixture
def config():
    value = replace(Config(), history=4, hidden_nodes=8, batch_size=4)
    configure_cpu(value, 0)
    return value


@pytest.fixture
def normalization():
    return {
        "u_mean": [360.0, 0.9],
        "u_std": [40.0, 0.1],
        "y_mean": [90.0, 67.0],
        "y_std": [10.0, 2.0],
    }


def episode(partition="fit", length=20):
    return SimpleNamespace(
        id="fixture",
        partition=partition,
        score_start=4,
        u=np.column_stack((np.full(length, 360.0), np.full(length, 0.9))),
        y=np.column_stack(
            (80.0 + np.arange(length) * 0.1, 66.0 + np.arange(length) * 0.01)
        ),
    )


def test_pinned_source_and_two_input_shapes(config, normalization):
    assert verify_deepsi()["commit"] == "3851ebda19144c658e0efc9beed25d3c916ed8d5"
    model = create_model(config, normalization)
    assert model.f.rate_net.net_res.weight.shape == (4, 6)
    assert model.encoder.history_net.net_res.weight.shape == (4, 16)
    assert model.qualification_recipe["nu"] == 2
    assert model.qualification_recipe["plant_equations"] is False


def test_initial_encoder_and_zero_increment(config, normalization):
    model = create_model(config, normalization)
    ep = episode()
    state = encode_numpy(model, ep.u[:4], ep.y[:4])
    np.testing.assert_allclose(state[:2], (ep.y[3] - [90, 67]) / [10, 2], atol=1e-6)
    next_state, output = step_numpy(model, state, ep.u[4])
    np.testing.assert_array_equal(next_state, state)
    np.testing.assert_allclose(output, ep.y[3], atol=1e-5)


def test_transition_uses_both_normalized_controls(config, normalization):
    model = create_model(config, normalization)
    with torch.no_grad():
        model.f.rate_net.net_res.weight[0, 4] = 1
        model.f.rate_net.net_res.weight[1, 5] = 1
    state = np.zeros(4, dtype=np.float32)
    following, readings = step_numpy(model, state, [400, 1.0])
    np.testing.assert_allclose(following[:2], [2, 2], atol=1e-5)
    np.testing.assert_allclose(readings, [110, 71], atol=1e-5)


def test_export_step_publishes_next_output(config, normalization):
    model = create_model(config, normalization)
    with torch.no_grad():
        model.f.rate_net.net_res.bias[0] = 0.25
        state, output = StepExport(model)(
            torch.zeros((1, 4)), torch.tensor([[360.0, 0.9]])
        )
    assert float(state[0, 0]) == 0.5
    assert float(output[0, 0]) == 95


def test_batch_history_excludes_origin_and_never_crosses_episode():
    first, second = episode(length=12), episode(length=12)
    second.y += 1000
    rng = np.random.default_rng(1)
    upast, ypast, ufuture, target = make_batch(
        [first, second], 4, 3, 2, rng, origins=[(0, 5), (1, 7)]
    )
    np.testing.assert_allclose(ypast[0].numpy(), first.y[1:5], atol=1e-5)
    np.testing.assert_allclose(target[0].numpy(), first.y[5:8], atol=1e-5)
    np.testing.assert_allclose(ypast[1].numpy(), second.y[3:7], atol=1e-4)
    assert target.shape == (2, 3, 2)
    with pytest.raises(ValueError, match="crossed"):
        make_batch([first], 4, 3, 1, rng, origins=[(0, 11)])


def test_raw_units_loss_and_gradients(config, normalization):
    model = create_model(config, normalization)
    ep = episode()
    batch = make_batch([ep], 4, 3, 1, np.random.default_rng(1), [(0, 4)])
    loss = rollout_loss(model, batch, normalization)
    expected = np.mean(((np.repeat(ep.y[3:4], 3, axis=0) - ep.y[4:7]) / [10, 2]) ** 2)
    assert float(loss.detach()) == pytest.approx(expected, rel=2e-4)
    loss.backward()
    assert model.f.rate_net.net_res.bias.grad is not None
    assert torch.isfinite(model.f.rate_net.net_res.bias.grad).all()


def test_generated_rollout_never_consumes_future_y(config, normalization):
    model = create_model(config, normalization)
    ep = episode()
    predictor = TorchPredictor(model, config)
    before = predictor.predict(ep, 4, 10)
    ep.y[4:] = 999999
    after = predictor.predict(ep, 4, 10)
    np.testing.assert_array_equal(before, after)


def test_normalization_rejects_width_and_zero_std(config, normalization):
    bad = dict(normalization, u_std=[1.0])
    with pytest.raises(ValueError):
        create_model(config, bad)
    with pytest.raises(ValueError):
        create_model(config, dict(normalization, y_std=[0.0, 1.0]))


def test_saved_checkpoint_identity_and_reload(config, normalization, tmp_path):
    model = create_model(config, normalization)
    path = tmp_path / "model.pt"
    checksum = save_checkpoint(path, model, config, normalization, 0, 3000)
    assert len(checksum) == 64
    loaded, metadata = load_checkpoint(path, config, normalization)
    for key, value in model.state_dict().items():
        torch.testing.assert_close(value, loaded.state_dict()[key], rtol=0, atol=0)
    assert metadata["update"] == 3000
    with pytest.raises(ValueError, match="normalization"):
        load_checkpoint(path, config, dict(normalization, y_mean=[80, 67]))


class RestartFixture:
    manifest = {
        "checkpoint_sha256": "a" * 64,
        "normalization_sha256": "b" * 64,
        "dt": 2.0,
        "nx": 4,
        "supported_controls": {
            "fuel_MW": [320, 360, 400],
            "valve_fraction": [0.8, 0.9, 1],
        },
        "source_domain": {
            "pressure_bar_min": 0.01,
            "pressure_bar_max": 220.54,
            "volume_m3_min": 0,
            "volume_m3_max": 100,
        },
    }

    def readings(self, state):
        return np.asarray(state)[:2] + [90, 67]


def test_restart_json_preserves_float32_and_identity(tmp_path):
    fixture = RestartFixture()
    path = tmp_path / "state.json"
    state = np.asarray([0.12345, 0.98765, 1.23456, -2.34567], dtype=np.float32)
    save_restart(path, fixture, state, [360, 0.9], 40)
    restored = load_restart(path, fixture)
    np.testing.assert_array_equal(restored["latent"], state)
    assert restored["tick"] == 40
    body = json.loads(path.read_text())
    body["model_sha256"] = "c" * 64
    body.pop("snapshot_sha256")
    body["snapshot_sha256"] = identity(body)
    path.write_text(json.dumps(body))
    with pytest.raises(ValueError, match="mismatch"):
        load_restart(path, fixture)


def test_restart_tamper_and_unsupported_controls_rejected(tmp_path):
    fixture = RestartFixture()
    path = tmp_path / "state.json"
    with pytest.raises(ValueError, match="Unsupported fuel"):
        save_restart(path, fixture, [0, 0, 0, 0], [380, 0.9], 1)
    save_restart(path, fixture, [0, 0, 0, 0], [360, 0.9], 1)
    body = json.loads(path.read_text())
    body["latent"][0] = 100
    path.write_text(json.dumps(body))
    with pytest.raises(ValueError, match="hash"):
        load_restart(path, fixture)


def test_export_refuses_development_or_failed_results(config, normalization, tmp_path):
    with pytest.raises(ValueError, match="final"):
        export_qualified(
            None, config, normalization, [], tmp_path / "out", {"passed": False}
        )
    with pytest.raises(ValueError, match="final"):
        export_qualified(
            None,
            config,
            normalization,
            [],
            tmp_path / "out",
            {"passed": True, "partition": "dev"},
        )
    assert not (tmp_path / "out").exists()


def test_training_preflight_failure_records_incomplete_without_model(
    config, normalization, tmp_path
):
    from .resources import ResourceLimitError

    class Blocked:
        def start(self, stage=""):
            raise ResourceLimitError("requires 6 GiB")

    report = train_seed(
        [episode()],
        [episode("dev")],
        config,
        normalization,
        0,
        tmp_path,
        guard=Blocked(),
        evaluate_callback=lambda model, update: {},
    )
    assert report["status"] == "incomplete"
    assert report["completed_updates"] == 0
    assert not list(tmp_path.glob("*.pt"))


def test_synthetic_onnx_encoder_step_and_restart(config, normalization, tmp_path):
    pytest.importorskip("onnx")
    pytest.importorskip("onnxruntime")
    from .contract import write_json
    from .export import ONNXPredictor, restart_test
    from .model import EncoderExport
    from .training import sha256

    model = create_model(config, normalization).eval()
    ep = episode("final")
    upast = torch.as_tensor(ep.u[None, :4], dtype=torch.float32)
    ypast = torch.as_tensor(ep.y[None, :4], dtype=torch.float32)
    with torch.no_grad():
        state = model.encoder(upast, ypast)
    torch.onnx.export(
        EncoderExport(model),
        (upast, ypast),
        tmp_path / "encoder.onnx",
        input_names=["past_controls", "past_readings"],
        output_names=["latent"],
        opset_version=17,
        dynamo=False,
        external_data=False,
    )
    torch.onnx.export(
        StepExport(model),
        (state, upast[:, 0]),
        tmp_path / "step.onnx",
        input_names=["latent", "controls"],
        output_names=["next_latent", "readings"],
        opset_version=17,
        dynamo=False,
        external_data=False,
    )
    manifest = {
        "schema_version": 1,
        "backend": "subnet_onnx",
        "status": "synthetic_fixture",
        "checkpoint_sha256": "a" * 64,
        "normalization": normalization,
        "normalization_sha256": identity(normalization),
        "dt": 2.0,
        "nx": 4,
        "history": 4,
        "cpu_threads": 2,
        "supported_controls": RestartFixture.manifest["supported_controls"],
        "source_domain": RestartFixture.manifest["source_domain"],
        "artifacts": {
            name: sha256(tmp_path / name) for name in ("encoder.onnx", "step.onnx")
        },
    }
    write_json(tmp_path / "manifest.json", manifest)
    predictor = ONNXPredictor(tmp_path)
    np.testing.assert_allclose(
        predictor.predict(ep, 4, 10),
        TorchPredictor(model, config).predict(ep, 4, 10),
        atol=1e-5,
    )
    assert restart_test(predictor, ep, tmp_path)["passed"]
    with pytest.raises(ValueError, match="fuel"):
        predictor.step(np.zeros(4), [380, 0.9])
