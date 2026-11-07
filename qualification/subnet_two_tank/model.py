"""The pinned upstream SUBNET, with no plant equations or future-output feedback."""

import hashlib
import random
import time
from pathlib import Path

import numpy as np
import torch
from torch import nn

from .config import DEEPSI_BLOBS, DEEPSI_COMMIT
from .data import batch_windows, valid_origins


def verify_deepsi():
    import deepSI

    parent = Path(deepSI.__file__).parent
    observed = {}
    for name, expected in DEEPSI_BLOBS.items():
        content = (parent / name).read_bytes()
        digest = hashlib.sha1(b"blob " + str(len(content)).encode("ascii") + b"\0" + content).hexdigest()
        if digest != expected:
            raise ValueError("Installed deepSI does not match the pinned source: " + name)
        observed[name] = digest
    return {"commit": DEEPSI_COMMIT, "git_blob_hashes": observed}


def configure_cpu(config, seed):
    torch.set_num_threads(config.cpu_threads)
    if torch.get_num_interop_threads() != 1:
        torch.set_num_interop_threads(1)
    torch.use_deterministic_algorithms(True)
    torch.manual_seed(seed)
    np.random.seed(seed)
    random.seed(seed)


def create_model(config, normalization):
    from deepSI.models import SUBNET
    from deepSI.networks import MLP_res_net
    from deepSI.normalization import Norm

    verify_deepsi()
    norm = Norm(
        normalization["u_mean"], normalization["u_std"],
        normalization["y_mean"], normalization["y_std"], sampling_time=config.dt,
    )

    def network(inputs, outputs):
        return MLP_res_net(inputs, outputs, n_hidden_layers=config.hidden_layers,
                           n_hidden_nodes=config.hidden_nodes, activation=nn.Tanh)

    model = SUBNET(
        nu=1, ny=2, nx=config.nx, na=config.history, nb=config.history, norm=norm,
        f=norm.f(network([config.nx, 1], config.nx)),
        h=norm.h(network(config.nx, 2)),
        encoder=norm.encoder(network([(config.history, 1), (config.history, 2)], config.nx)),
        feedthrough=False,
    )
    return model.cpu().float()


def tensor(array):
    return torch.from_numpy(np.ascontiguousarray(array, dtype=np.float32))


def require_finite(value, name):
    if not torch.isfinite(value).all().item():
        raise FloatingPointError("Non-finite " + name + "; no repair or clipping applied")


@torch.no_grad()
def rollout_from_state(model, state, inputs, keep_latents=False, deadline=None):
    """Publish h(x[k]), then advance x[k+1]=f(x[k], u[k]).

    There is deliberately no observed-output argument in this function.
    """
    predictions = []
    latents = [state.detach().cpu().numpy().copy()] if keep_latents else []
    require_finite(state, "initial latent state")
    for offset, command in enumerate(inputs.swapaxes(0, 1)):
        if deadline is not None and time.monotonic() >= deadline:
            raise TimeoutError("Validation reached the seed wall-time budget")
        output = model.h(state)
        require_finite(output, f"predicted readings at offset {offset}")
        predictions.append(output.detach().cpu().numpy().copy())
        state = model.f(state, command)
        require_finite(state, f"latent state at offset {offset + 1}")
        if keep_latents:
            latents.append(state.detach().cpu().numpy().copy())
    return np.stack(predictions, axis=1), (np.stack(latents, axis=1) if keep_latents else None)


@torch.no_grad()
def prediction_arrays(model, u, y, config, deadline=None):
    """One full free run plus explicitly separate rolling-origin forecasts."""
    model.eval()
    history = config.history
    state = model.encoder(tensor(u[None, :history]), tensor(y[None, :history]))
    full, latents = rollout_from_state(model, state, tensor(u[None, history:]), keep_latents=True, deadline=deadline)
    arrays = {
        "full_indices": np.arange(history, len(y), dtype=np.int64),
        "full_predictions": full[0],
        "full_latents": latents[0],
    }
    for horizon in config.horizons:
        origins = valid_origins(len(u), history, horizon, config.rolling_stride)
        upast, ypast, ufuture, _ = batch_windows(u, y, origins, history, horizon)
        state = model.encoder(tensor(upast), tensor(ypast))
        predictions, _ = rollout_from_state(model, state, tensor(ufuture), deadline=deadline)
        arrays[f"rolling_{horizon}_starts"] = origins
        arrays[f"rolling_{horizon}_predictions"] = predictions
    return arrays


def evaluation_trace(config):
    return {
        "full_encoder_calls": 1,
        "history_start": 0,
        "history_end": config.history,
        "teacher_forcing": False,
        "repairs": False,
        "full_state_resets": 0,
        "index_convention": "y[k]=h(x[k]); x[k+1]=f(x[k],u[k]); encoder uses samples[k-history:k]",
        "rolling_origins_are_separate_forecasts": True,
    }


class EncoderExport(nn.Module):
    def __init__(self, model):
        super().__init__()
        self.encoder = model.encoder
        self.h = model.h

    def forward(self, past_commands, past_readings):
        state = self.encoder(past_commands, past_readings)
        return state, self.h(state)


class StepExport(nn.Module):
    def __init__(self, model):
        super().__init__()
        self.f = model.f
        self.h = model.h

    def forward(self, state, command):
        next_state = self.f(state, command)
        return next_state, self.h(next_state)
