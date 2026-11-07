"""Experimental velocity-state SUBNET; not a demonstrated training repair.

Two coordinates carry normalized measured levels and two carry their slopes,
scaled by a fixed ten-second timescale. The kinematic level integration is an
architecture prior; every acceleration and response to the pump is learned.
There are no tank-flow equations, output bounds, clipping, or output repairs.
"""

import math

import torch
from torch import nn

from qualification.subnet_two_tank.config import DEEPSI_COMMIT
from qualification.subnet_two_tank.model import configure_cpu, verify_deepsi


VELOCITY_TIMESCALE_SECONDS = 10.0


def model_recipe(config):
    """Describe the hypothesis and every configurable initialization choice."""
    return {
        "architecture": "measured_level_velocity_subnet",
        "deepSI_commit": DEEPSI_COMMIT,
        "nx": int(config.nx),
        "nu": 1,
        "ny": 2,
        "history": int(config.history),
        "dt": float(config.dt),
        "hidden_layers": int(config.hidden_layers),
        "hidden_nodes": int(config.hidden_nodes),
        "activation": "Tanh",
        "velocity_timescale_seconds": VELOCITY_TIMESCALE_SECONDS,
        "velocity_coordinates": "v = 10 seconds * d(normalized_y)/dt",
        "encoder_slope": "causal ordinary least squares over every genuine history sample",
        "encoder_anchor": "last normalized readings + dt * OLS normalized slope",
        "encoder_correction_scale": float(getattr(config, "encoder_correction_scale", 0.05)),
        "encoder_velocity_correction_scale": float(getattr(config, "encoder_velocity_correction_scale", 1.0)),
        "initial_velocity_damping_per_second": float(getattr(config, "initial_velocity_damping", 0.1)),
        "initial_encoder": "OLS level extrapolation and scaled OLS velocity; learned correction initially zero",
        "initial_acceleration": "-initial_velocity_damping * velocity; all coefficients trainable",
        "transition": "level_next = level + dt * velocity / 10; velocity_next = velocity + dt * learned_acceleration(state, normalized_u)",
        "output": "y[k] = x[k, :2] * y_std + y_mean",
        "index_convention": "y[k]=h(x[k]); x[k+1]=f(x[k],u[k]); past[k-history:k]",
        "integration": "explicit Euler using the current velocity",
        "feedthrough": False,
        "output_clipping": False,
        "plant_flow_equations": False,
        "plant_equations": False,
        "fixed_kinematic_relation": True,
        "qualification_status": "unproven candidate; requires independent validation",
    }


def _normalization(normalization):
    values = {}
    for key, width in (("u_mean", 1), ("u_std", 1), ("y_mean", 2), ("y_std", 2)):
        value = torch.as_tensor(normalization[key], dtype=torch.float32).detach().clone()
        if value.shape != (width,) or not bool(torch.isfinite(value).all()):
            raise ValueError(f"Invalid {key}; expected {width} finite values")
        if key.endswith("std") and not bool((value > 0).all()):
            raise ValueError(f"Invalid {key}; standard deviations must be positive")
        values[key] = value
    return values


def _network(inputs, outputs, config):
    from deepSI.networks import MLP_res_net

    network = MLP_res_net(
        inputs, outputs,
        n_hidden_layers=config.hidden_layers,
        n_hidden_nodes=config.hidden_nodes,
        activation=nn.Tanh,
    )
    # Retain the random hidden features while starting from a transparent
    # kinematic estimate. Both linear and nonlinear output weights stay learned.
    for layer in (network.net_res, network.net_nonlin[-1]):
        nn.init.zeros_(layer.weight)
        nn.init.zeros_(layer.bias)
    return network


def _check(value, width, dimensions, label):
    # Export traces contain the same numerical graph; Python input checks are
    # performed by the calling runtime, rather than becoming trace constants.
    if torch.jit.is_tracing() or torch.onnx.is_in_onnx_export():
        return
    if not isinstance(value, torch.Tensor) or value.ndim != dimensions or value.shape[-1] != width:
        raise ValueError(f"Invalid {label} shape")
    if not bool(torch.isfinite(value).all()):
        raise ValueError(f"Nonfinite {label}")


class HistoryEncoder(nn.Module):
    """Estimate x[k] solely from genuine observations in [k-history, k)."""

    def __init__(self, config, normalization):
        super().__init__()
        self.history = int(config.history)
        for key, value in normalization.items():
            self.register_buffer(key, value.clone())
        self.register_buffer("dt", torch.tensor(float(config.dt), dtype=torch.float32))
        self.register_buffer("velocity_timescale", torch.tensor(VELOCITY_TIMESCALE_SECONDS))
        # Centering cancels arbitrary level offsets. All observations contribute
        # to the OLS slope, including samples earlier than the last two readings.
        times = torch.arange(self.history, dtype=torch.float64) * float(config.dt)
        centered = times - times.mean()
        weights = (centered / centered.square().sum()).to(torch.float32)
        self.register_buffer("slope_weights", weights)
        level_scale = float(getattr(config, "encoder_correction_scale", 0.05))
        velocity_scale = float(getattr(config, "encoder_velocity_correction_scale", 1.0))
        self.register_buffer("correction_scale", torch.tensor([level_scale, level_scale, velocity_scale, velocity_scale]))
        self.history_net = _network([(self.history, 1), (self.history, 2)], 4, config)

    def forward(self, upast, ypast):
        _check(upast, 1, 3, "past commands")
        _check(ypast, 2, 3, "past readings")
        if not (torch.jit.is_tracing() or torch.onnx.is_in_onnx_export()):
            if upast.shape[:2] != ypast.shape[:2] or upast.shape[1] != self.history:
                raise ValueError("Past command/readings batch or history lengths differ")
        normalized_u = (upast - self.u_mean) / self.u_std
        normalized_y = (ypast - self.y_mean) / self.y_std
        centered_y = normalized_y - normalized_y[:, -1:, :]
        slope = (centered_y * self.slope_weights[None, :, None]).sum(dim=1)
        level = normalized_y[:, -1] + self.dt * slope
        velocity = self.velocity_timescale * slope
        correction = self.history_net(normalized_u, normalized_y) * self.correction_scale
        return torch.cat((level, velocity), dim=1) + correction


class VelocityTransition(nn.Module):
    """Integrate learned acceleration without imposing any tank-flow equation."""

    def __init__(self, config, normalization):
        super().__init__()
        self.register_buffer("u_mean", normalization["u_mean"].clone())
        self.register_buffer("u_std", normalization["u_std"].clone())
        self.register_buffer("dt", torch.tensor(float(config.dt), dtype=torch.float32))
        self.register_buffer("velocity_timescale", torch.tensor(VELOCITY_TIMESCALE_SECONDS))
        self.acceleration_net = _network([4, 1], 2, config)
        damping = float(getattr(config, "initial_velocity_damping", 0.1))
        with torch.no_grad():
            self.acceleration_net.net_res.weight[0, 2] = -damping
            self.acceleration_net.net_res.weight[1, 3] = -damping

    def forward(self, state, command):
        _check(state, 4, 2, "state")
        _check(command, 1, 2, "command")
        if not (torch.jit.is_tracing() or torch.onnx.is_in_onnx_export()):
            if state.shape[0] != command.shape[0]:
                raise ValueError("State and command batches differ")
        normalized_u = (command - self.u_mean) / self.u_std
        acceleration = self.acceleration_net(state, normalized_u)
        level = state[:, :2] + self.dt * state[:, 2:] / self.velocity_timescale
        velocity = state[:, 2:] + self.dt * acceleration
        return torch.cat((level, velocity), dim=1)


class MeasuredOutput(nn.Module):
    def __init__(self, normalization):
        super().__init__()
        self.register_buffer("y_mean", normalization["y_mean"].clone())
        self.register_buffer("y_std", normalization["y_std"].clone())

    def forward(self, state):
        _check(state, 4, 2, "state")
        return state[:, :2] * self.y_std + self.y_mean


def create_model(config, normalization):
    """Build the pinned CPU SUBNET API using raw-unit histories and commands.

    The production study uses 100 genuine samples at 0.1 seconds. Histories of
    at least two samples also support isolated synthetic contract tests. No
    future target reading is an encoder input, including in upstream forward.
    """
    from deepSI.models import SUBNET
    from deepSI.normalization import Norm

    verify_deepsi()
    recipe = model_recipe(config)
    if type(config.nx) is not int or config.nx != 4:
        raise ValueError("The velocity-state model requires exactly four coordinates")
    if type(config.history) is not int or config.history < 2:
        raise ValueError("OLS velocity initialization needs at least two history samples")
    for key in ("hidden_layers", "hidden_nodes"):
        if type(getattr(config, key)) is not int or getattr(config, key) < 1:
            raise ValueError("The neural networks need positive integer hidden dimensions")
    if not math.isfinite(config.dt) or config.dt <= 0:
        raise ValueError("The sampling interval must be finite and positive")
    for key in ("encoder_correction_scale", "encoder_velocity_correction_scale"):
        if not math.isfinite(recipe[key]) or recipe[key] <= 0:
            raise ValueError("Encoder correction scales must be finite and positive")
    damping = recipe["initial_velocity_damping_per_second"]
    if not math.isfinite(damping) or damping < 0:
        raise ValueError("Initial velocity damping must be finite and nonnegative")
    values = _normalization(normalization)
    norm = Norm(values["u_mean"], values["u_std"], values["y_mean"], values["y_std"], sampling_time=config.dt)
    model = SUBNET(
        nu=1, ny=2, nx=4, na=config.history, nb=config.history, norm=norm,
        f=VelocityTransition(config, values), h=MeasuredOutput(values),
        encoder=HistoryEncoder(config, values), feedthrough=False,
    ).cpu().float()
    model.qualification_recipe = recipe
    return model


__all__ = ["VELOCITY_TIMESCALE_SECONDS", "configure_cpu", "create_model", "model_recipe", "verify_deepsi"]
