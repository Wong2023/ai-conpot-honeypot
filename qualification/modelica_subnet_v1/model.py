"""Numerical SUBNET interfaces for the frozen two-input DrumBoiler task.

Histories exclude the forecast origin. Outputs are h(x[k]); the accepted u[k]
advances x[k+1]. Normalization is inside the model and never fitted here.
"""

from __future__ import annotations

import hashlib
import random
from pathlib import Path

import numpy as np
import torch
from torch import nn

from .contract import DEEPSI_BLOBS, DEEPSI_COMMIT


def verify_deepsi():
    import deepSI

    root = Path(deepSI.__file__).parent
    observed = {}
    for name, expected in DEEPSI_BLOBS.items():
        content = (root / name).read_bytes()
        digest = hashlib.sha1(
            b"blob " + str(len(content)).encode("ascii") + b"\0" + content
        ).hexdigest()
        if digest != expected:
            raise ValueError("Installed deepSI differs from the pinned source: " + name)
        observed[name] = digest
    return {"commit": DEEPSI_COMMIT, "git_blob_hashes": observed}


def configure_cpu(config, seed=0):
    torch.set_num_threads(int(config.cpu_threads))
    if torch.get_num_interop_threads() != 1:
        torch.set_num_interop_threads(1)
    torch.use_deterministic_algorithms(True)
    torch.manual_seed(int(seed))
    np.random.seed(int(seed))
    random.seed(int(seed))


def tensor(value):
    return torch.from_numpy(np.ascontiguousarray(value, dtype=np.float32))


def require_finite(value, name="model value"):
    if not torch.isfinite(value).all().item():
        raise FloatingPointError("Nonfinite " + name + "; no repair applied")


def _normalization(values):
    result = {}
    for key in ("u_mean", "u_std", "y_mean", "y_std"):
        item = torch.as_tensor(values[key], dtype=torch.float32).detach().clone()
        if item.shape != (2,) or not torch.isfinite(item).all():
            raise ValueError("Expected two finite values in " + key)
        if key.endswith("std") and not (item > 0).all():
            raise ValueError("Standard deviation must be positive in " + key)
        result[key] = item
    return result


def _network(inputs, outputs, config):
    from deepSI.networks import MLP_res_net

    model = MLP_res_net(
        inputs,
        outputs,
        n_hidden_layers=int(config.hidden_layers),
        n_hidden_nodes=int(config.hidden_nodes),
        activation=nn.Tanh,
    )
    for layer in (model.net_res, model.net_nonlin[-1]):
        nn.init.zeros_(layer.weight)
        nn.init.zeros_(layer.bias)
    return model


class HistoryEncoder(nn.Module):
    def __init__(self, config, normalization):
        super().__init__()
        self.history, self.nx = int(config.history), int(config.nx)
        for key, value in normalization.items():
            self.register_buffer(key, value.clone())
        self.register_buffer(
            "correction_scale", torch.tensor([0.05, 0.05] + [1.0] * (self.nx - 2))
        )
        self.history_net = _network(
            [(self.history, 2), (self.history, 2)], self.nx, config
        )

    def forward(self, past_controls, past_readings):
        u = (past_controls - self.u_mean) / self.u_std
        y = (past_readings - self.y_mean) / self.y_std
        anchor = torch.cat((y[:, -1], y.new_zeros((y.shape[0], self.nx - 2))), dim=1)
        return anchor + self.history_net(u, y) * self.correction_scale


class ResidualTransition(nn.Module):
    def __init__(self, config, normalization):
        super().__init__()
        self.register_buffer("u_mean", normalization["u_mean"].clone())
        self.register_buffer("u_std", normalization["u_std"].clone())
        self.register_buffer("dt", torch.tensor(float(config.dt)))
        self.rate_net = _network([int(config.nx), 2], int(config.nx), config)

    def forward(self, state, control):
        return state + self.dt * self.rate_net(
            state, (control - self.u_mean) / self.u_std
        )


class MeasuredOutput(nn.Module):
    def __init__(self, normalization):
        super().__init__()
        self.register_buffer("y_mean", normalization["y_mean"].clone())
        self.register_buffer("y_std", normalization["y_std"].clone())

    def forward(self, state):
        return state[:, :2] * self.y_std + self.y_mean


def create_model(config, normalization):
    from deepSI.models import SUBNET
    from deepSI.normalization import Norm

    verify_deepsi()
    if config.history < 1 or config.nx < 2 or config.dt <= 0:
        raise ValueError("Invalid model dimensions or interval")
    values = _normalization(normalization)
    norm = Norm(
        values["u_mean"],
        values["u_std"],
        values["y_mean"],
        values["y_std"],
        sampling_time=float(config.dt),
    )
    model = (
        SUBNET(
            nu=2,
            ny=2,
            nx=int(config.nx),
            na=int(config.history),
            nb=int(config.history),
            norm=norm,
            f=ResidualTransition(config, values),
            h=MeasuredOutput(values),
            encoder=HistoryEncoder(config, values),
            feedthrough=False,
        )
        .cpu()
        .float()
    )
    model.qualification_recipe = {
        "architecture": "measured_state_incremental_subnet",
        "deepSI_commit": DEEPSI_COMMIT,
        "nu": 2,
        "ny": 2,
        "nx": int(config.nx),
        "history": int(config.history),
        "dt": float(config.dt),
        "hidden_layers": int(config.hidden_layers),
        "hidden_nodes": int(config.hidden_nodes),
        "activation": "Tanh",
        "initial_increment": "zero",
        "encoder_correction_scale": [0.05, 0.05],
        "feedthrough": False,
        "plant_equations": False,
        "clipping": False,
        "index_convention": "y[k]=h(x[k]); x[k+1]=f(x[k],u[k]); past[k-H:k]",
    }
    return model


class EncoderExport(nn.Module):
    def __init__(self, model):
        super().__init__()
        self.encoder = model.encoder

    def forward(self, past_controls, past_readings):
        return self.encoder(past_controls, past_readings)


class StepExport(nn.Module):
    def __init__(self, model):
        super().__init__()
        self.f, self.h = model.f, model.h

    def forward(self, latent, controls):
        next_latent = self.f(latent, controls)
        return next_latent, self.h(next_latent)


@torch.no_grad()
def encode_numpy(model, controls, readings):
    state = model.encoder(tensor(controls[None]), tensor(readings[None]))
    require_finite(state, "encoded state")
    return state.numpy()[0].copy()


@torch.no_grad()
def step_numpy(model, latent, control):
    state = model.f(tensor(np.asarray(latent)[None]), tensor(np.asarray(control)[None]))
    output = model.h(state)
    require_finite(state, "next state")
    require_finite(output, "readings")
    return state.numpy()[0].copy(), output.numpy()[0].copy()


class TorchPredictor:
    def __init__(self, model, config):
        self.model, self.config = model.eval(), config

    @torch.no_grad()
    def predict(self, episode, start, steps, deadline=None, guard=None):
        h = int(self.config.history)
        if start < h or steps < 1 or start + steps > len(episode.u):
            raise ValueError("Forecast outside episode")
        state = self.model.encoder(
            tensor(episode.u[None, start - h : start]),
            tensor(episode.y[None, start - h : start]),
        )
        predictions = []
        for offset in range(steps):
            if deadline is not None:
                deadline.check()
            if guard is not None:
                guard.check()
            output = self.model.h(state)
            require_finite(output, "prediction")
            require_finite(state, "latent")
            predictions.append(output.numpy()[0].copy())
            if offset + 1 < steps:
                state = self.model.f(state, tensor(episode.u[None, start + offset]))
        return np.asarray(predictions)

    def predict_episode(self, episode, **kwargs):
        return self.predict(
            episode, episode.score_start, len(episode.u) - episode.score_start, **kwargs
        )
