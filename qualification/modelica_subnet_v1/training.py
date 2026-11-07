"""Bounded CPU optimization with retained failures and episode-safe windows."""

from __future__ import annotations

from dataclasses import asdict, is_dataclass
import hashlib
import json
import os
from pathlib import Path
import time

import numpy as np
import torch

from .model import configure_cpu, create_model, require_finite, tensor


def configuration(config):
    return asdict(config) if is_dataclass(config) else dict(vars(config))


def identity(value):
    return hashlib.sha256(
        json.dumps(
            value, sort_keys=True, separators=(",", ":"), allow_nan=False
        ).encode()
    ).hexdigest()


def sha256(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def _json(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(
        json.dumps(value, indent=2, allow_nan=False) + "\n", encoding="utf-8"
    )
    os.replace(temporary, path)


def _check(guard=None, deadline=None):
    if deadline is not None:
        deadline.check()
    if guard is not None:
        guard.check()


def _begin(guard, stage):
    if guard is not None:
        guard.start(stage)


def _deadline(seconds, name):
    from .resources import Deadline

    return Deadline(seconds, stage=name)


def make_batch(episodes, history, steps, batch_size, rng, origins=None):
    """Sample lazily; half the windows contain a command transition when possible."""
    if not episodes or min(history, steps, batch_size) < 1:
        raise ValueError("Empty fitting data or invalid batch dimensions")
    valid = [ep for ep in episodes if len(ep.u) >= history + steps]
    if not valid:
        raise ValueError("No complete fitting window at the requested horizon")
    windows = []
    for slot in range(batch_size):
        if origins is not None:
            episode_index, start = origins[slot % len(origins)]
            ep = episodes[episode_index]
        else:
            ep = valid[int(rng.integers(len(valid)))]
            maximum = len(ep.u) - steps
            start = int(rng.integers(history, maximum + 1))
            if slot % 2 == 0:
                events = np.flatnonzero(np.any(np.diff(ep.u, axis=0) != 0, axis=1)) + 1
                events = events[(events >= history) & (events < maximum + steps)]
                if len(events):
                    event = int(events[int(rng.integers(len(events)))])
                    lower, upper = max(history, event - steps + 1), min(event, maximum)
                    if lower <= upper:
                        start = int(rng.integers(lower, upper + 1))
        if start < history or start + steps > len(ep.u):
            raise ValueError("A batch window crossed an episode boundary")
        windows.append(
            (
                ep.u[start - history : start],
                ep.y[start - history : start],
                ep.u[start : start + steps],
                ep.y[start : start + steps],
            )
        )
    return tuple(
        tensor(np.stack([row[column] for row in windows])) for column in range(4)
    )


def rollout_loss(model, batch, normalization, guard=None, deadline=None):
    upast, ypast, ufuture, target = batch
    state = model.encoder(upast, ypast)
    scale = tensor(np.asarray(normalization["y_std"]))
    losses = []
    for index in range(ufuture.shape[1]):
        if index % 32 == 0:
            _check(guard, deadline)
        predicted = model.h(state)
        require_finite(state, "training latent")
        require_finite(predicted, "training readings")
        losses.append(torch.mean(((predicted - target[:, index]) / scale) ** 2))
        if index + 1 < ufuture.shape[1]:
            state = model.f(state, ufuture[:, index])
    result = torch.stack(losses).mean()
    require_finite(result, "normalized fitting loss")
    return result


def optimize(model, optimizer, batch, normalization, config, guard=None, deadline=None):
    model.train()
    optimizer.zero_grad(set_to_none=True)
    loss = rollout_loss(model, batch, normalization, guard, deadline)
    loss.backward()
    gradient = torch.nn.utils.clip_grad_norm_(
        model.parameters(), float(config.gradient_clip)
    )
    require_finite(gradient, "gradient norm")
    optimizer.step()
    for parameter in model.parameters():
        require_finite(parameter, "updated parameter")
    return float(loss.detach()), float(gradient)


def save_checkpoint(
    path, model, config, normalization, seed, update, optimizer=None, **metadata
):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    content = {
        "schema_version": 1,
        "state_dict": model.state_dict(),
        "config": configuration(config),
        "normalization": normalization,
        "config_sha256": identity(configuration(config)),
        "normalization_sha256": identity(normalization),
        "model_recipe": model.qualification_recipe,
        "seed": int(seed),
        "update": int(update),
        **metadata,
    }
    if optimizer is not None:
        content["optimizer"] = optimizer.state_dict()
    torch.save(content, temporary)
    os.replace(temporary, path)
    return sha256(path)


def load_checkpoint(path, config, normalization):
    content = torch.load(path, map_location="cpu", weights_only=True)
    if content.get("schema_version") != 1:
        raise ValueError("Unsupported checkpoint schema")
    if content.get("config_sha256") != identity(configuration(config)):
        raise ValueError("Checkpoint configuration mismatch")
    if identity(content.get("config")) != content["config_sha256"]:
        raise ValueError("Checkpoint configuration hash mismatch")
    if content.get("normalization_sha256") != identity(normalization):
        raise ValueError("Checkpoint normalization mismatch")
    if identity(content.get("normalization")) != content["normalization_sha256"]:
        raise ValueError("Checkpoint normalization hash mismatch")
    model = create_model(config, normalization)
    if content.get("model_recipe") != model.qualification_recipe:
        raise ValueError("Checkpoint architecture mismatch")
    model.load_state_dict(content["state_dict"], strict=True)
    for value in model.state_dict().values():
        require_finite(value, "reloaded state")
    for key, value in model.state_dict().items():
        suffix = key.rsplit(".", 1)[-1]
        if suffix in ("u_mean", "u_std", "y_mean", "y_std"):
            if not torch.equal(value, tensor(normalization[suffix])):
                raise ValueError("Checkpoint normalization buffer mismatch: " + key)
    return model.eval(), content


def _stopped(output, model, config, normalization, optimizer, seed, update, exc):
    failure = {
        "status": "incomplete",
        "passed": False,
        "seed": int(seed),
        "completed_updates": int(update),
        "error_type": type(exc).__name__,
        "error": str(exc),
    }
    if model is not None:
        try:
            name = f"stopped-{time.time_ns()}.pt"
            failure["checkpoint"] = name
            failure["checkpoint_sha256"] = save_checkpoint(
                Path(output) / name,
                model,
                config,
                normalization,
                seed,
                update,
                optimizer=optimizer,
                stop_reason=type(exc).__name__,
            )
        except Exception as save_error:
            failure["checkpoint_error"] = (
                type(save_error).__name__ + ": " + str(save_error)
            )
    _json(Path(output) / "status.json", failure)
    return failure


def profile_batches(
    episodes, config, normalization, output_dir, guard=None, deadline=None
):
    """Choose batch size solely from measured memory, before freezing training."""
    output = Path(output_dir)
    output.mkdir(parents=True, exist_ok=True)
    deadline = deadline or _deadline(config.development_seconds, "development")
    _begin(guard, "training profile")
    records = []
    for batch_size in (16, 8, 4):
        model = optimizer = None
        update = 0
        try:
            configure_cpu(config, 0)
            rng = np.random.default_rng(80000)
            model = create_model(config, normalization)
            optimizer = torch.optim.Adam(
                model.parameters(), lr=float(config.learning_rate)
            )
            for steps in (30, 150, 450):
                timings = []
                for _ in range(100):
                    _check(guard, deadline)
                    begin = time.perf_counter()
                    batch = make_batch(episodes, config.history, steps, batch_size, rng)
                    loss, gradient = optimize(
                        model, optimizer, batch, normalization, config, guard, deadline
                    )
                    timings.append(time.perf_counter() - begin)
                    update += 1
                records.append(
                    {
                        "batch_size": batch_size,
                        "steps": steps,
                        "updates": 100,
                        "median_update_seconds": float(np.median(timings)),
                        "maximum_update_seconds": float(max(timings)),
                        "last_loss": loss,
                        "last_gradient_norm": gradient,
                    }
                )
                np.save(
                    output / f"batch-{batch_size}-steps-{steps}-seconds.npy",
                    np.asarray(timings),
                    allow_pickle=False,
                )
            report = {
                "status": "complete",
                "passed": True,
                "batch_size": batch_size,
                "profiles": records,
            }
            _json(output / "profile.json", report)
            return report
        except Exception as exc:
            failed = _stopped(
                output / f"batch-{batch_size}",
                model,
                config,
                normalization,
                optimizer,
                0,
                update,
                exc,
            )
            records.append({"batch_size": batch_size, "failure": failed})
            text = str(exc).lower()
            memory_retry = isinstance(exc, MemoryError) or (
                "rss" in text or "out of memory" in text
            )
            if not memory_retry or batch_size == 4:
                report = {
                    "status": "incomplete",
                    "passed": False,
                    "profiles": records,
                    "error_type": type(exc).__name__,
                    "error": str(exc),
                }
                _json(output / "profile.json", report)
                return report
            del model, optimizer
    raise AssertionError("Batch profile did not reach a result")


def capacity_check(
    episodes, config, normalization, output_dir, guard=None, deadline=None
):
    output = Path(output_dir)
    output.mkdir(parents=True, exist_ok=True)
    deadline = deadline or _deadline(config.development_seconds, "development")
    _begin(guard, "small fitting capacity")
    if len(episodes) < 2 or any(ep.partition != "fit" for ep in episodes[:2]):
        raise ValueError("Capacity check requires two fitting trajectories")
    model = optimizer = None
    update = 0
    completed = 0
    try:
        configure_cpu(config, 0)
        model = create_model(config, normalization)
        optimizer = torch.optim.Adam(model.parameters(), lr=float(config.learning_rate))
        rng = np.random.default_rng(80001)
        episodes = list(episodes[:2])
        diagnostic = []
        for index, episode in enumerate(episodes):
            origins = np.linspace(config.history, len(episode.u) - 450, 8, dtype=int)
            diagnostic.extend((index, int(start)) for start in origins)
        fixed = make_batch(
            episodes, config.history, 450, len(diagnostic), rng, diagnostic
        )
        with torch.no_grad():
            initial = float(rollout_loss(model, fixed, normalization, guard, deadline))
        if initial <= 0:
            raise ValueError(
                "Zero initial capacity loss cannot establish a 50% reduction"
            )
        for update in range(1, 1001):
            batch = make_batch(episodes, config.history, 450, config.batch_size, rng)
            optimize(model, optimizer, batch, normalization, config, guard, deadline)
            completed = update
        with torch.no_grad():
            final = float(rollout_loss(model, fixed, normalization, guard, deadline))
        passed = final <= 0.5 * initial
        checkpoint_hash = save_checkpoint(
            output / "capacity.pt",
            model,
            config,
            normalization,
            0,
            update,
            optimizer=optimizer,
        )
        report = {
            "status": "complete",
            "passed": passed,
            "updates": update,
            "initial_normalized_mse": initial,
            "final_normalized_mse": final,
            "loss_ratio": final / initial,
            "diagnostic_origins": diagnostic,
            "checkpoint_sha256": checkpoint_hash,
            "scope": "Fitting-capacity diagnostic only; not generalization qualification",
        }
        _json(output / "status.json", report)
        return report
    except Exception as exc:
        return _stopped(
            output, model, config, normalization, optimizer, 0, completed, exc
        )


def train_seed(
    fit_episodes,
    dev_episodes,
    config,
    normalization,
    seed,
    output_dir,
    guard=None,
    evaluate_callback=None,
    transient_callback=None,
):
    """Complete a frozen 4,000-update recipe or retain an incomplete checkpoint."""
    output = Path(output_dir)
    output.mkdir(parents=True, exist_ok=True)
    if (output / "status.json").exists() or (output / "training.ndjson").exists():
        raise FileExistsError("Refusing to overwrite a previous seed attempt")
    if evaluate_callback is None:
        raise ValueError("Full development evaluation callback is required")
    if any(ep.partition != "fit" for ep in fit_episodes):
        raise ValueError("Only fitting episodes may enter optimization")
    if any(ep.partition != "dev" for ep in dev_episodes):
        raise ValueError("Only development episodes may enter model selection")
    deadline = _deadline(config.seed_seconds, f"confirmation seed {seed}")
    started = time.monotonic()
    model = optimizer = None
    update = 0
    completed = 0
    candidates = []
    try:
        _begin(guard, f"confirmation seed {seed}")
        configure_cpu(config, seed)
        model = create_model(config, normalization)
        optimizer = torch.optim.Adam(model.parameters(), lr=float(config.learning_rate))
        rng = np.random.default_rng(90000 + int(seed))
        with (output / "training.ndjson").open("x", encoding="utf-8") as log:
            for update in range(1, 4001):
                _check(guard, deadline)
                steps = 30 if update <= 500 else 150 if update <= 2000 else 450
                batch = make_batch(
                    fit_episodes, config.history, steps, config.batch_size, rng
                )
                begin = time.perf_counter()
                loss, gradient = optimize(
                    model, optimizer, batch, normalization, config, guard, deadline
                )
                completed = update
                row = {
                    "update": update,
                    "steps": steps,
                    "loss": loss,
                    "gradient_norm_before_clipping": gradient,
                    "update_seconds": time.perf_counter() - begin,
                }
                log.write(json.dumps(row, allow_nan=False) + "\n")
                log.flush()
                if update % 250 == 0 and transient_callback is not None:
                    model.eval()
                    transient_callback(model, update)
                    _check(guard, deadline)
                if update in (500, 1000, 2000, 3000, 4000):
                    model.eval()
                    report = evaluate_callback(model, update)
                    _check(guard, deadline)
                    _json(output / f"development-{update}.json", report)
                    if update in (3000, 4000):
                        path = output / f"checkpoint-{update}.pt"
                        checksum = save_checkpoint(
                            path,
                            model,
                            config,
                            normalization,
                            seed,
                            update,
                            optimizer=optimizer,
                        )
                        candidates.append(
                            {
                                "seed": int(seed),
                                "update": update,
                                "checkpoint": str(path.resolve()),
                                "checkpoint_sha256": checksum,
                                "passed": bool(report["passed"]),
                                "worst_gate_ratio": report.get(
                                    "worst_gate_ratio", report.get("score_worst")
                                ),
                                "mean_nrmse": report["mean_nrmse"],
                            }
                        )
                if update % 250 == 0:
                    save_checkpoint(
                        output / "latest.pt",
                        model,
                        config,
                        normalization,
                        seed,
                        update,
                        optimizer=optimizer,
                    )
        report = {
            "status": "complete",
            "seed": int(seed),
            "completed_updates": update,
            "passed": any(item["passed"] for item in candidates),
            "candidates": candidates,
            "elapsed_seconds": time.monotonic() - started,
        }
        _json(output / "status.json", report)
        return report
    except Exception as exc:
        report = _stopped(
            output, model, config, normalization, optimizer, seed, completed, exc
        )
        report["candidates"] = candidates
        report["elapsed_seconds"] = time.monotonic() - started
        _json(output / "status.json", report)
        return report
