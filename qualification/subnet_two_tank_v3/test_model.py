"""Synthetic velocity-candidate contracts; no datasets or optimizer updates."""

from dataclasses import asdict, dataclass
from io import BytesIO

import numpy as np
import pytest
import torch

from qualification.subnet_two_tank.config import DEEPSI_COMMIT
from qualification.subnet_two_tank.model import rollout_from_state, tensor
from qualification.subnet_two_tank_v3.model import create_model, configure_cpu, model_recipe


@dataclass
class Config:
    history: int = 100
    nx: int = 4
    dt: float = 0.1
    hidden_layers: int = 2
    hidden_nodes: int = 8
    cpu_threads: int = 2
    initial_velocity_damping: float = 0.1
    encoder_correction_scale: float = 0.05
    encoder_velocity_correction_scale: float = 1.0


def normalization():
    return {"u_mean": np.array([50.]), "u_std": np.array([20.]),
            "y_mean": np.array([3., 6.]), "y_std": np.array([2., 4.])}


def initialized(config=None):
    config = config or Config()
    configure_cpu(config, 0)
    return create_model(config, normalization())


def histories(config=None, slopes=(0., 0.)):
    config = config or Config()
    normalized = torch.arange(config.history, dtype=torch.float32)[None, :, None] * config.dt
    normalized = normalized * tensor(slopes)[None, None, :]
    raw_y = normalized * tensor([2., 4.]) + tensor([3., 6.])
    return torch.full((1, config.history, 1), 50.), raw_y


def test_constant_history_has_exact_zero_velocity_and_no_initial_drift():
    model = initialized()
    upast, ypast = histories()
    ypast[:] = tensor([123.25, -57.5])
    state = model.encoder(upast, ypast)
    torch.testing.assert_close(state[:, 2:], torch.zeros((1, 2)), rtol=0, atol=0)
    torch.testing.assert_close(model.h(state), ypast[:, -1], rtol=0, atol=0)
    torch.testing.assert_close(model.f(state, tensor([[100.]])), state, rtol=0, atol=0)


def test_ols_linear_slopes_advance_anchor_one_step_without_future_readings():
    model = initialized()
    upast, ypast = histories(slopes=(.1, -.2))
    state = model.encoder(upast, ypast)
    torch.testing.assert_close(state, tensor([[1., -2., 1., -2.]]), rtol=2e-6, atol=2e-6)
    torch.testing.assert_close(model.h(state), tensor([[5., -2.]]), rtol=2e-6, atol=2e-6)


def test_ols_uses_entire_history_not_only_last_difference():
    model = initialized()
    upast, ypast = histories()
    ypast[:, 0, 0] += 2.
    assert torch.equal(ypast[:, -1], ypast[:, -2])
    state = model.encoder(upast, ypast)
    assert state[0, 2].item() < 0
    assert state[0, 3].item() == 0


def test_explicit_kinematic_update_and_trainable_initial_damping():
    model = initialized()
    state = tensor([[.5, -2., 8., -7.]])
    advanced = model.f(state, tensor([[95.]]))
    expected = tensor([[.58, -2.07, 7.92, -6.93]])
    torch.testing.assert_close(advanced, expected, rtol=1e-6, atol=1e-6)
    assert model.f.acceleration_net.net_res.weight.requires_grad
    with torch.no_grad():
        model.f.acceleration_net.net_res.weight[:, 2:4].zero_()
    undamped = model.f(state, tensor([[95.]]))
    torch.testing.assert_close(undamped[:, 2:], state[:, 2:], rtol=0, atol=0)


def test_command_normalized_once_and_no_direct_output_feedthrough():
    model = initialized(Config(initial_velocity_damping=0.))
    with torch.no_grad():
        model.f.acceleration_net.net_res.weight[:, -1] = tensor([1., 2.])
        upast, ypast = histories()
        commands = tensor([[[70.], [50.], [30.]]])
        actual = model(upast, ypast, commands)
        expected = tensor([[[3., 6.], [3., 6.], [3.002, 6.008]]])
        torch.testing.assert_close(actual, expected, rtol=1e-6, atol=1e-6)
        manual, _ = rollout_from_state(model, model.encoder(upast, ypast), commands, keep_latents=True)
    np.testing.assert_allclose(actual.numpy(), manual, rtol=1e-6, atol=1e-6)


def test_future_target_values_are_ignored_by_upstream_forward():
    model = initialized()
    upast, ypast = histories(slopes=(.1, .2))
    commands = torch.full((1, 5, 1), 75.)
    with torch.no_grad():
        expected = model(upast, ypast, commands)
        actual = model(upast, ypast, commands, torch.full((1, 5, 2), 1e9))
    torch.testing.assert_close(actual, expected, rtol=0, atol=0)


def test_learned_encoder_can_use_past_commands_without_future_inputs():
    model = initialized()
    with torch.no_grad():
        model.encoder.history_net.net_res.weight[0, 0] = 1.
        upast, ypast = histories()
        ordinary = model.encoder(upast, ypast)
        upast[:, 0] = 70.
        changed = model.encoder(upast, ypast)
    torch.testing.assert_close(changed - ordinary, tensor([[.05, 0., 0., 0.]]), rtol=1e-6, atol=1e-6)


def test_learned_corrections_and_outputs_are_not_bounded_or_clipped():
    model = initialized()
    with torch.no_grad():
        model.encoder.history_net.net_res.bias[:] = tensor([1000., -1000., 300., -400.])
        upast, ypast = histories()
        state = model.encoder(upast, ypast)
    torch.testing.assert_close(state, tensor([[50., -50., 300., -400.]]), rtol=0, atol=0)
    torch.testing.assert_close(model.h(state), tensor([[103., -194.]]), rtol=0, atol=0)


def test_normalization_cadence_timescale_and_ols_are_checkpoint_buffers():
    model = initialized()
    saved = model.state_dict()
    assert {"encoder.dt", "encoder.velocity_timescale", "encoder.slope_weights",
            "encoder.correction_scale", "encoder.u_std", "h.y_std", "f.dt",
            "f.velocity_timescale", "f.u_std"} <= saved.keys()
    clone = initialized()
    clone.load_state_dict(saved, strict=True)
    upast, ypast = histories(slopes=(.1, -.2))
    commands = torch.full((1, 5, 1), 100.)
    with torch.no_grad():
        torch.testing.assert_close(model(upast, ypast, commands), clone(upast, ypast, commands), rtol=0, atol=0)


def test_all_trainable_parameters_participate_in_differentiable_forward():
    model = initialized()
    # Zero output initialization intentionally delays hidden feature gradients.
    # Nonzero synthetic projections expose every trainable path without fitting.
    with torch.no_grad():
        for network in (model.encoder.history_net, model.f.acceleration_net):
            network.net_nonlin[-1].weight.fill_(.01)
    upast, ypast = histories(slopes=(.1, .2))
    predictions = model(upast, ypast, torch.full((1, 5, 1), 75.))
    predictions.square().mean().backward()
    assert all(parameter.requires_grad for parameter in model.parameters())
    assert all(parameter.grad is not None and torch.isfinite(parameter.grad).all() for parameter in model.parameters())
    assert model.f.acceleration_net.net_res.weight.grad.abs().sum() > 0
    assert model.encoder.history_net.net_res.weight.grad.abs().sum() > 0


def test_recipe_and_settings_round_trip_describe_hypothesis_honestly():
    config = Config()
    clone_config = Config(**asdict(config))
    assert model_recipe(config) == model_recipe(clone_config)
    recipe = model_recipe(config)
    assert recipe["deepSI_commit"] == DEEPSI_COMMIT
    assert recipe["velocity_timescale_seconds"] == 10.
    assert recipe["initial_velocity_damping_per_second"] == .1
    assert recipe["fixed_kinematic_relation"] is True
    assert recipe["plant_flow_equations"] is False
    assert recipe["output_clipping"] is False
    assert recipe["feedthrough"] is False
    model = initialized(config)
    memory = BytesIO()
    torch.save({"state_dict": model.state_dict(), "settings": asdict(config), "recipe": recipe}, memory)
    memory.seek(0)
    saved = torch.load(memory, weights_only=True)
    clone = initialized(Config(**saved["settings"]))
    clone.load_state_dict(saved["state_dict"], strict=True)
    assert clone.qualification_recipe == saved["recipe"]


@pytest.mark.parametrize("field,value", [("nx", 2), ("history", 1), ("hidden_nodes", 0),
                                        ("dt", 0.), ("dt", float("nan")),
                                        ("initial_velocity_damping", -1.),
                                        ("encoder_correction_scale", 0.),
                                        ("encoder_velocity_correction_scale", float("inf"))])
def test_invalid_configuration_is_rejected(field, value):
    config = Config()
    setattr(config, field, value)
    with pytest.raises(ValueError):
        create_model(config, normalization())


@pytest.mark.parametrize("field,value", [("y_std", [2., 0.]), ("u_std", [-1.]),
                                        ("y_mean", [float("nan"), 0.]), ("u_mean", [1., 2.])])
def test_invalid_normalization_is_rejected(field, value):
    values = normalization()
    values[field] = np.array(value)
    with pytest.raises(ValueError):
        create_model(Config(), values)


def test_nonfinite_and_malformed_runtime_inputs_are_rejected():
    model = initialized()
    upast, ypast = histories()
    with pytest.raises(ValueError, match="Nonfinite"):
        model.encoder(upast, torch.full_like(ypast, float("nan")))
    with pytest.raises(ValueError, match="history"):
        model.encoder(upast[:, :-1], ypast[:, :-1])
    with pytest.raises(ValueError, match="shape"):
        model.f(torch.zeros((1, 3)), torch.zeros((1, 1)))
    with pytest.raises(ValueError, match="batches"):
        model.f(torch.zeros((2, 4)), torch.zeros((1, 1)))
    with pytest.raises(ValueError, match="Nonfinite"):
        model.h(torch.full((1, 4), float("inf")))
