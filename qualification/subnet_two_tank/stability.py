"""Empirical-domain stability checks; these do not prove physical accuracy."""

import numpy as np
import torch

from .model import tensor


def command_cases(config):
    result = {
        f"constant_{value}": np.full((config.stability_steps, 1), value, dtype=np.float64)
        for value in (0, 25, 50, 75, 100)
    }
    result["alternating_0_100"] = (
        ((np.arange(config.stability_steps) // config.stability_switch_steps) % 2) * 100.0
    )[:, None]
    return result


@torch.no_grad()
def evaluate_stability(model, fitting_data, config):
    model.eval()
    fitting_y = fitting_data["y"][:config.fit_rows]
    low, high = fitting_y.min(axis=0), fitting_y.max(axis=0)
    margin = config.stability_domain_margin * (high - low)
    low, high = low - margin, high + margin
    arrays = {"history_indices": np.arange(config.history, dtype=np.int64)}
    cases = {}
    for name, commands in command_cases(config).items():
        # Re-initialize once per independent trial, never during its rollout.
        state = model.encoder(tensor(fitting_data["u"][None, :config.history]),
                              tensor(fitting_data["y"][None, :config.history]))
        predictions = []
        latents = [state[0].detach().cpu().numpy().copy()]
        finite = bool(torch.isfinite(state).all())
        if finite:
            for command in commands:
                readings = model.h(state)
                predictions.append(readings[0].detach().cpu().numpy().copy())
                if not torch.isfinite(readings).all():
                    finite = False
                    break
                state = model.f(state, tensor(command[None]))
                latents.append(state[0].detach().cpu().numpy().copy())
                if not torch.isfinite(state).all():
                    finite = False
                    break
        predicted = np.asarray(predictions, dtype=np.float32).reshape(-1, 2)
        latent = np.asarray(latents, dtype=np.float32).reshape(-1, config.nx)
        complete = len(predicted) == config.stability_steps and len(latent) == config.stability_steps + 1
        within = bool(complete and finite and np.all((predicted >= low) & (predicted <= high)))
        arrays[f"commands_{name}"] = commands
        arrays[f"predictions_{name}"] = predicted
        arrays[f"latents_{name}"] = latent
        clean = predicted[np.isfinite(predicted).all(axis=1)]
        cases[name] = {
            "passed": bool(complete and finite and within), "complete": complete,
            "finite": finite, "within_bounds": within, "encoder_calls": 1,
            "teacher_forcing": False, "repairs": False, "state_resets": 0,
            "history_start": 0, "history_end": config.history,
            "published_steps": len(predicted),
            "range_min": clean.min(axis=0).tolist() if len(clean) else None,
            "range_max": clean.max(axis=0).tolist() if len(clean) else None,
            "net_change": (clean[-1] - clean[0]).tolist() if len(clean) else None,
            "last_minute_change": (clean[-1] - clean[-601]).tolist() if len(clean) >= 601 else None,
        }
    return arrays, {
        "passed": all(case["passed"] for case in cases.values()),
        "bounds_low": low.tolist(), "bounds_high": high.tolist(), "cases": cases,
        "bounds_meaning": "Fit-only sensor min/max extended by 25% of fit range; empirical domain guard, not physical limits",
        "physical_accuracy_established": False,
    }
