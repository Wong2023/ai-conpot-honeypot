"""Level-and-rate SUBNET development; never load the official test during fitting.

This separate candidate preserves the v2 data partitions, targets, curriculum
and acceptance thresholds. Its model representation is an unproven hypothesis.
"""
import argparse
from dataclasses import dataclass, asdict
import hashlib
import io
import json
import os
from pathlib import Path
import time
import zipfile

import numpy as np
import torch

from qualification.subnet_two_tank.data import read_recording
from qualification.subnet_two_tank.evidence import append_log, environment, sha256, timestamp, write_json, write_npz
from qualification.subnet_two_tank.metrics import score_predictions
from qualification.subnet_two_tank.model import configure_cpu, tensor, verify_deepsi
from qualification.subnet_two_tank_v2.data import read_training, development_folds, fit_normalization, valid_origins, batch_windows, slice_recording
from .model import create_model, model_recipe


@dataclass
class Settings:
    history: int = 100
    nx: int = 4
    dt: float = 0.1
    hidden_layers: int = 2
    hidden_nodes: int = 64
    initial_velocity_damping: float = 0.1
    cpu_threads: int = 2
    horizons: tuple = (300, 600)
    rolling_stride: int = 100
    maximum_full_nrmse: float = .30
    maximum_persistence_ratio: float = .80
    stability_steps: int = 6000
    stability_domain_margin: float = .25
    stability_switch_steps: int = 300


def sources():
    root = Path(__file__).parent.parent
    paths = [path for name in ('subnet_two_tank', 'subnet_two_tank_v2', 'subnet_two_tank_v3') for path in (root/name).glob('*.py')]
    return {p.relative_to(root).as_posix(): sha256(p) for p in sorted(paths) if not p.name.startswith('test_')}


def checkpoint(path, model, metadata):
    temporary = path.with_name(path.name + '.tmp')
    torch.save({'state_dict': model.state_dict(), **metadata}, temporary)
    os.replace(temporary, path)


def rollout(model, u, y, config):
    model.eval()
    with torch.no_grad():
        state = model.encoder(tensor(u[None, :config.history]), tensor(y[None, :config.history]))
        states, predictions = [state.numpy().copy()], []
        for command in tensor(u[None, config.history:]).swapaxes(0, 1):
            value = model.h(state)
            if not torch.isfinite(value).all() or not torch.isfinite(state).all():
                raise FloatingPointError('Non-finite free simulation; no repairs')
            predictions.append(value.numpy().copy())
            state = model.f(state, command)
            if not torch.isfinite(state).all():
                raise FloatingPointError('Non-finite advanced latent state; no repairs')
            states.append(state.numpy().copy())
        output = {'full_indices': np.arange(config.history, len(u), dtype=np.int64),
                  'full_predictions': np.stack(predictions, axis=1)[0],
                  'full_latents': np.stack(states, axis=1)[0]}
        for horizon in config.horizons:
            origins = np.arange(config.history, len(u)-horizon+1, config.rolling_stride)
            past = origins[:, None] + np.arange(-config.history, 0)
            future = origins[:, None] + np.arange(horizon)
            prediction = model(tensor(u[past]), tensor(y[past]), tensor(u[future])).numpy()
            if not np.isfinite(prediction).all():
                raise FloatingPointError('Non-finite rolling forecast; no repairs')
            output[f'rolling_{horizon}_starts'] = origins
            output[f'rolling_{horizon}_predictions'] = prediction
    return output


def quality(report):
    """Worst normalized gate violation, so a good tank cannot hide a bad tank."""
    values = [v / .30 for v in report['metrics']['full']['nrmse']]
    for horizon in (300, 600):
        ratios = report['metrics'][f'rolling_{horizon}']['ratio']
        values.extend(float('inf') if v is None else v / .80 for v in ratios)
    return max(values)


def trace(config):
    return {'dt': config.dt, 'history_start': 0, 'history_end': config.history,
            'full_encoder_calls': 1, 'full_state_resets': 0, 'teacher_forcing': False,
            'repairs': False, 'clipping': False, 'rolling_origins_are_separate_forecasts': True,
            'index_convention': 'y[k]=h(x[k]); x[k+1]=f(x[k],u[k]); past[k-history:k]'}


def fit(args):
    config = Settings(history=args.history)
    configure_cpu(config, args.seed)
    recording = read_training(args.training)
    if args.fold == -1:
        fit_segments, validation = ((0, len(recording['u'])),), None
        fold_description = {'name': 'full-training-fixed-budget', 'fit_segments': fit_segments, 'validation': None}
    else:
        fold = development_folds()[args.fold]
        fit_segments, validation = fold.fit_segments, fold.validation
        fold_description = fold.to_dict()
    normalization = fit_normalization(recording, fit_segments)
    directory = Path(args.output)
    directory.mkdir(parents=True, exist_ok=False)
    stage_spec = [(int(a), int(b)) for a, b in (part.split(':') for part in args.stages.split(','))]
    if not stage_spec or any(a <= 0 or b <= 0 for a, b in stage_spec) or any(stage_spec[i][0] >= stage_spec[i+1][0] for i in range(len(stage_spec)-1)):
        raise ValueError('Stages must be increasing end_update:unroll pairs')
    manifest = {'created_at': timestamp(), 'settings': asdict(config), 'arguments': vars(args),
                'fold': fold_description, 'model_recipe': model_recipe(config), 'normalization': {k: v.tolist() for k,v in normalization.items()},
                'sources': sources(), 'environment': environment(), 'upstream': verify_deepsi(),
                'training_sha256': sha256(args.training), 'official_test_used': False,
                'selection_rule': 'minimum worst normalized validation gate violation',
                'prior_test_use': 'Official test inspected in failed run-20261029-01; never an untouched test again'}
    write_json(directory/'manifest.json', manifest)
    with zipfile.ZipFile(directory/'source.zip', 'w', zipfile.ZIP_DEFLATED) as archive:
        for name in manifest['sources']:
            archive.write(Path(__file__).parent.parent/name, name)
    fitting = {key: np.concatenate([recording[key][a:b] for a,b in fit_segments]) for key in ('time','u','y')}
    write_npz(directory/'fitting.npz', **fitting, **normalization)
    if validation is not None:
        val = slice_recording(recording, validation)
        # Keep the source timestamps as well as the relative episode clock.
        write_npz(directory/'validation.npz', **{**val, 'source_time': val['time'].copy(), 'time': np.arange(len(val['u']))*config.dt})
    model = create_model(config, normalization)
    optimizer = torch.optim.Adam(model.parameters(), lr=args.lr)
    generator = np.random.default_rng(args.seed)
    best, best_update, patience = float('inf'), None, 0
    started = time.monotonic()
    append_log(directory/'training.jsonl', {'event':'started', 'parameters':sum(p.numel() for p in model.parameters())})
    outcome, update, completed_updates, stage_index = 'max_updates', 0, 0, -1
    try:
        for update in range(1, stage_spec[-1][0]+1):
            if time.monotonic()-started >= args.max_seconds:
                outcome = 'time_budget'; break
            selected = next(i for i,(end,_) in enumerate(stage_spec) if update <= end)
            if selected != stage_index:
                stage_index, patience = selected, 0
                append_log(directory/'training.jsonl', {'event':'stage', 'update':update, 'unroll':stage_spec[selected][1]})
            horizon = stage_spec[selected][1]
            origins = valid_origins(fit_segments, config.history, horizon)
            chosen = generator.choice(origins, size=args.batch, replace=True)
            up,yp,uf,yf = batch_windows(recording['u'], recording['y'], chosen, config.history, horizon, fit_segments)
            model.train(); optimizer.zero_grad(set_to_none=True)
            prediction = model(tensor(up), tensor(yp), tensor(uf))
            loss = (((prediction-tensor(yf))/tensor(normalization['y_std']))**2).mean()
            if not torch.isfinite(loss):
                raise FloatingPointError('Non-finite training loss')
            loss.backward()
            grad = torch.nn.utils.clip_grad_norm_(model.parameters(), args.grad_norm, error_if_nonfinite=True)
            optimizer.step()
            completed_updates = update
            append_log(directory/'training.jsonl', {'event':'update', 'update':update, 'unroll':horizon,
                        'loss':float(loss.detach()), 'gradient_norm_before_clip':float(grad), 'elapsed_seconds':time.monotonic()-started})
            if validation is not None and (update%args.val_interval==0 or update==stage_spec[-1][0]):
                arrays = rollout(model, val['u'], val['y'], config)
                report = score_predictions(arrays, val['y'], normalization['y_std'], config)
                current = quality(report)
                improved = current < best
                patience = 0 if current < best*(1-.001) else patience+1
                append_log(directory/'training.jsonl', {'event':'validation','update':update,'score':current,
                            'passed':report['passed'],'metrics':report['metrics'],'patience':patience,'elapsed_seconds':time.monotonic()-started})
                if improved:
                    best, best_update = current, update
                    checkpoint(directory/'best.pt', model, {'update':update,'seed':args.seed,'settings':asdict(config),
                               'normalization':manifest['normalization'],'manifest_sha256':sha256(directory/'manifest.json')})
                    write_npz(directory/'validation_predictions.npz', **arrays)
                    write_json(directory/'validation_report.json', {**report, 'trace':trace(config), 'score':current, 'update':update})
                checkpoint(directory/'last.pt', model, {'update':update,'seed':args.seed,'settings':asdict(config),
                           'normalization':manifest['normalization'],'manifest_sha256':sha256(directory/'manifest.json')})
                # Do not stop during the shorter warm-up stages. Longer stages need
                # enough updates and several checks to learn slower responses.
                if stage_index == len(stage_spec)-1 and update >= args.min_updates and patience >= args.patience:
                    outcome = 'early_stop'; break
        update = completed_updates
        if validation is None:
            checkpoint(directory/'best.pt', model, {'update':update,'seed':args.seed,'settings':asdict(config),
                       'normalization':manifest['normalization'],'manifest_sha256':sha256(directory/'manifest.json')})
            best_update = update
        if manifest['sources'] != sources():
            raise ValueError('Source changed during experiment; result cannot qualify')
        status = 'completed'
    except Exception as error:
        outcome, status = type(error).__name__+': '+str(error), 'failed'
        append_log(directory/'training.jsonl', {'event':'failed','reason':outcome})
    result = {'status':status,'stop_reason':outcome,'updates':completed_updates,'best_update':best_update,
              'validation_score':best if np.isfinite(best) else None,'elapsed_seconds':time.monotonic()-started,
              'manifest_sha256':sha256(directory/'manifest.json')}
    if (directory/'best.pt').exists(): result['checkpoint_sha256'] = sha256(directory/'best.pt')
    write_json(directory/'result.json', result)
    print(json.dumps(result, indent=2))
    return status == 'completed'


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest='command', required=True)
    train = sub.add_parser('fit')
    train.add_argument('--training', default='data/subnet-two-tank/dataset/InTaSet-ID-2T_training.xlsx')
    train.add_argument('--output', required=True)
    train.add_argument('--fold', type=int, choices=(-1,0,1,2), required=True)
    train.add_argument('--seed', type=int, default=0)
    train.add_argument('--history', type=int, default=100)
    train.add_argument('--stages', default='500:50,1500:200,3500:600')
    train.add_argument('--lr', type=float, default=.001)
    train.add_argument('--batch', type=int, default=32)
    train.add_argument('--val-interval', type=int, default=250)
    train.add_argument('--patience', type=int, default=12)
    train.add_argument('--min-updates', type=int, default=3000)
    train.add_argument('--max-seconds', type=int, default=7200)
    train.add_argument('--grad-norm', type=float, default=10.)
    args = parser.parse_args()
    return 0 if fit(args) else 1


if __name__ == '__main__':
    raise SystemExit(main())