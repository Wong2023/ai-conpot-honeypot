"""Measured-state residual SUBNET with learned dynamics and no tank equations.

The first two state coordinates are normalized water levels. The remaining
coordinates store learned hidden state. Carrying levels through the transition
gives a slow process a useful initialization without specifying its response to
the pump. Every subsequent change still comes from a trained neural network.
"""

import math

import torch
from torch import nn

from qualification.subnet_two_tank.config import DEEPSI_COMMIT
from qualification.subnet_two_tank.model import configure_cpu, verify_deepsi


def model_recipe(config):
    """Return all architecture choices so a run can freeze them in its evidence."""
    return {
        "architecture": "measured_state_residual_subnet",
        "deepSI_commit": DEEPSI_COMMIT,
        "nx": int(config.nx),
        "nu": 1,
        "ny": 2,
        "history": int(config.history),
        "dt": float(config.dt),
        "hidden_layers": int(config.hidden_layers),
        "hidden_nodes": int(config.hidden_nodes),
        "activation": "Tanh",
        "encoder_correction_scale": float(getattr(config, "encoder_correction_scale", 0.05)),
        "encoder_anchor": "last genuine normalized readings plus learned correction",
        "initial_rate": "exactly zero; output projections initialized to zero",
        "initial_encoder": "last readings plus zero hidden coordinates",
        "transition": "x[k+1] = x[k] + dt * learned_rate(x[k], normalized_u[k])",
        "output": "y[k] = x[k, :2] * y_std + y_mean",
        "feedthrough": False,
        "output_clipping": False,
        "plant_equations": False,
    }


def _normalization(normalization):
    values = {}
    for key, width in (("u_mean", 1), ("u_std", 1), ("y_mean", 2), ("y_std", 2)):
        value = torch.as_tensor(normalization[key], dtype=torch.float32).detach().clone()
        if value.shape != (width,) or not torch.isfinite(value).all():
            raise ValueError(f"Invalid {key}; expected {width} finite values")
        if key.endswith("std") and not (value > 0).all():
            raise ValueError(f"Invalid {key}; standard deviations must be positive")
        values[key] = value
    return values


def _network(inputs, outputs, config):
    from deepSI.networks import MLP_res_net

    network = MLP_res_net(
        inputs,
        outputs,
        n_hidden_layers=config.hidden_layers,
        n_hidden_nodes=config.hidden_nodes,
        activation=nn.Tanh,
    )
    # The upstream network adds a linear branch and a nonlinear branch. Zero
    # both output projections, retaining random features inside the hidden MLP.
    for layer in (network.net_res, network.net_nonlin[-1]):
        nn.init.zeros_(layer.weight)
        nn.init.zeros_(layer.bias)
    return network


class HistoryEncoder(nn.Module):
    """Estimate x[k] using only samples [k-history, k), never target readings."""

    def __init__(self, config, normalization):
        super().__init__()
        self.history = int(config.history)
        self.nx = int(config.nx)
        for key, value in normalization.items():
            self.register_buffer(key, value.clone())
        scale = float(getattr(config, "encoder_correction_scale", 0.05))
        self.register_buffer("correction_scale", torch.tensor([scale, scale] + [1.0] * (self.nx - 2)))
        self.history_net = _network([(self.history, 1), (self.history, 2)], self.nx, config)

    def forward(self, upast, ypast):
        normalized_u = (upast - self.u_mean) / self.u_std
        normalized_y = (ypast - self.y_mean) / self.y_std
        correction = self.history_net(normalized_u, normalized_y) * self.correction_scale
        # The correction learns the one-step offset between the last measured
        # y[k-1] and the encoded y[k]. Its scale is an initialization prior, not
        # an output bound: neither corrections nor future levels are clipped.
        anchor = torch.cat(
            (normalized_y[:, -1], normalized_y.new_zeros((normalized_y.shape[0], self.nx - 2))),
            dim=1,
        )
        return anchor + correction


class ResidualTransition(nn.Module):
    """Generic learned state increment at the dataset's fixed sampling period."""

    def __init__(self, config, normalization):
        super().__init__()
        self.register_buffer("u_mean", normalization["u_mean"].clone())
        self.register_buffer("u_std", normalization["u_std"].clone())
        self.register_buffer("dt", torch.tensor(float(config.dt), dtype=torch.float32))
        self.rate_net = _network([config.nx, 1], config.nx, config)

    def forward(self, state, command):
        normalized_u = (command - self.u_mean) / self.u_std
        return state + self.dt * self.rate_net(state, normalized_u)


class MeasuredOutput(nn.Module):
    def __init__(self, normalization):
        super().__init__()
        self.register_buffer("y_mean", normalization["y_mean"].clone())
        self.register_buffer("y_std", normalization["y_std"].clone())

    def forward(self, state):
        return state[:, :2] * self.y_std + self.y_mean


def create_model(config, normalization):
    """Construct a CPU model with the pinned upstream SUBNET calling convention.

    ``forward(upast, ypast, ufuture)`` returns raw sensor units. Histories and
    commands must also be supplied in their original units. The timing remains
    y[k]=h(x[k]), x[k+1]=f(x[k],u[k]); h has no direct command feedthrough.
    """
    from deepSI.models import SUBNET
    from deepSI.normalization import Norm

    verify_deepsi()
    recipe = model_recipe(config)
    if config.nx < 2 or config.history < 1:
        raise ValueError("The state needs two measured coordinates and positive history")
    if config.hidden_layers < 1 or config.hidden_nodes < 1:
        raise ValueError("The neural networks need positive hidden dimensions")
    if not math.isfinite(config.dt) or config.dt <= 0:
        raise ValueError("The sampling interval must be finite and positive")
    if not math.isfinite(recipe["encoder_correction_scale"]) or recipe["encoder_correction_scale"] <= 0:
        raise ValueError("The encoder correction scale must be finite and positive")
    values = _normalization(normalization)
    norm = Norm(values["u_mean"], values["u_std"], values["y_mean"], values["y_std"], sampling_time=config.dt)
    model = SUBNET(
        nu=1,
        ny=2,
        nx=config.nx,
        na=config.history,
        nb=config.history,
        norm=norm,
        f=ResidualTransition(config, values),
        h=MeasuredOutput(values),
        encoder=HistoryEncoder(config, values),
        feedthrough=False,
    ).cpu().float()
    model.qualification_recipe = recipe
    return model


__all__ = ["configure_cpu", "create_model", "model_recipe", "verify_deepsi"]
