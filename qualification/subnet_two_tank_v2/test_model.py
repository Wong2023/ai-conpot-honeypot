"""Small synthetic contract checks; no dataset fitting or optimizer updates."""

from types import SimpleNamespace

import numpy as np
import pytest
import torch

from qualification.subnet_two_tank.model import rollout_from_state, tensor
from .model import configure_cpu, create_model, model_recipe


def settings():
    return SimpleNamespace(history=3, nx=4, dt=0.1, hidden_layers=2, hidden_nodes=8, cpu_threads=2)


def normalization():
    return {"u_mean": np.array([50.0]), "u_std": np.array([20.0]),
            "y_mean": np.array([3.0, 6.0]), "y_std": np.array([2.0, 4.0])}


def initialized():
    config = settings()
    configure_cpu(config, 0)
    return create_model(config, normalization())


def history():
    return tensor([[[20], [30], [40]]]), tensor([[[1, 2], [2, 4], [3, 6]]])


def test_identity_initialization_preserves_measured_levels_and_all_latents():
    model = initialized()
    upast, ypast = history()
    with torch.no_grad():
        state = model.encoder(upast, ypast)
        torch.testing.assert_close(model.h(state), ypast[:, -1], rtol=0, atol=0)
        torch.testing.assert_close(state[:, 2:], torch.zeros((1, 2)), rtol=0, atol=0)
        arbitrary_state = tensor([[0.5, -2.0, 8.0, -7.0]])
        torch.testing.assert_close(model.f(arbitrary_state, tensor([[95]])), arbitrary_state, rtol=0, atol=0)


def test_learned_increment_uses_single_normalization_and_proper_command_timing():
    model = initialized()
    with torch.no_grad():
        # This test recurrence is not a plant model: it exposes exact indexing.
        model.f.rate_net.net_res.weight[0, -1] = 1
        model.f.rate_net.net_res.weight[1, -1] = 2
        model.f.rate_net.net_res.weight[2, -1] = 3
        model.f.rate_net.net_res.weight[3, -1] = 4
        upast, ypast = history()
        commands = tensor([[[70], [50], [30]]])
        direct = model(upast, ypast, commands)
        manual, latents = rollout_from_state(model, model.encoder(upast, ypast), commands, keep_latents=True)
    torch.testing.assert_close(direct, tensor([[[3, 6], [3.2, 6.8], [3.2, 6.8]]]))
    np.testing.assert_allclose(manual, direct.numpy(), rtol=1e-6, atol=1e-6)
    np.testing.assert_allclose(latents[0, 1], [.1, .2, .3, .4], rtol=1e-6, atol=1e-6)


def test_supplied_future_targets_do_not_change_predictions():
    model = initialized()
    upast, ypast = history()
    commands = tensor([[[0], [100], [50]]])
    with torch.no_grad():
        ordinary = model(upast, ypast, commands)
        replaced_targets = model(upast, ypast, commands, torch.full((1, 3, 2), 1e9))
    torch.testing.assert_close(ordinary, replaced_targets, rtol=0, atol=0)


def test_encoder_correction_is_learned_without_output_clipping():
    model = initialized()
    with torch.no_grad():
        model.encoder.history_net.net_res.bias[:] = tensor([20, -20, 3, 4])
        upast, ypast = history()
        state = model.encoder(upast, ypast)
    torch.testing.assert_close(state, tensor([[1, -1, 3, 4]]))
    torch.testing.assert_close(model.h(state), tensor([[5, 2]]))


def test_normalization_and_sampling_period_are_checkpoint_buffers():
    model = initialized()
    values = model.state_dict()
    assert {"f.dt", "f.u_std", "h.y_std", "encoder.u_std", "encoder.correction_scale"} <= values.keys()
    clone = initialized()
    clone.load_state_dict(values, strict=True)
    upast, ypast = history()
    commands = tensor([[[100], [0]]])
    with torch.no_grad():
        torch.testing.assert_close(model(upast, ypast, commands), clone(upast, ypast, commands), rtol=0, atol=0)


def test_identity_initialization_still_allows_learning_the_rate():
    model = initialized()
    upast, ypast = history()
    predictions = model(upast, ypast, tensor([[[100], [100], [100]]]))
    loss = torch.square(predictions - tensor([[[3.1, 6.2], [3.2, 6.4], [3.3, 6.6]]])).mean()
    loss.backward()
    gradient = model.f.rate_net.net_res.weight.grad
    assert torch.isfinite(gradient).all()
    assert gradient.abs().sum().item() > 0
    assert all(torch.isfinite(parameter.grad).all() for parameter in model.parameters() if parameter.grad is not None)


@pytest.mark.parametrize("key,value", [("y_std", [2, 0]), ("u_std", [-1]), ("y_mean", [float("nan"), 0])])
def test_invalid_normalization_is_rejected(key, value):
    norm = normalization()
    norm[key] = np.array(value)
    with pytest.raises(ValueError):
        create_model(settings(), norm)


def test_recipe_identifies_residual_architecture_without_claiming_physics():
    recipe = model_recipe(settings())
    assert recipe["encoder_correction_scale"] == .05
    assert recipe["plant_equations"] is False
    assert recipe["feedthrough"] is False
    assert recipe["output_clipping"] is False
