"""Gate the final SUBNET candidate before opening the previously used test.

Run with ``python -m qualification.finalize_subnet_two_tank_v2``. This helper
never trains, exports, or changes the runtime. It is outside the frozen v2
package so adding it does not invalidate running development experiments.

Selection schema 1 requires passed, selected_seed, settings, sources,
training_sha256, development_stages, stages, fixed_updates, fit_arguments,
fixed_update_rule='median_selected_seed_cv_best_update', and exactly three
cv_folds. Each fold has run, fold, and hashes for the eight CV_FILES below.
Relative fold paths resolve against the selection file's parent. fit_arguments
contains lr, batch, grad_norm, max_seconds, min_updates, val_interval, patience.
The final curriculum must be the development curriculum truncated at the median
of the three selected seed checkpoint updates. Every CV gate is recomputed.
"""

import argparse
from dataclasses import asdict
import json
from pathlib import Path
import statistics
import time

import numpy as np
import torch

from qualification.subnet_two_tank.data import read_recording
from qualification.subnet_two_tank.evidence import environment, sha256, timestamp
from qualification.subnet_two_tank.model import configure_cpu, tensor, verify_deepsi
from qualification.subnet_two_tank_v2.audit import (
    CASE_NAMES, STABILITY_STEPS, STABILITY_SWITCH_STEPS,
    audit_saved_predictions, audit_saved_stability,
)
from qualification.subnet_two_tank_v2.data import (
    TRAINING_ROWS, TRAINING_SHA256, development_folds, fit_normalization,
    read_training, slice_recording,
)
from qualification.subnet_two_tank_v2.model import create_model, model_recipe
from qualification.subnet_two_tank_v2.run import Settings, rollout, sources, trace
from qualification.select_subnet_two_tank_v2 import verify_training_log


TESTING_SHA256 = '8f55ea51c7cfd7551a7cdd10df4feaa911f89e6c267f95ce7f24a3f89b996fad'
TESTING_ROWS = 3000
ORIGINAL_REFERENCE_ROWS = 16800
CV_FILES = (
    'manifest.json', 'result.json', 'best.pt', 'fitting.npz',
    'validation.npz', 'validation_predictions.npz', 'validation_report.json', 'training.jsonl',
)
FIT_ARGUMENTS = (
    'lr', 'batch', 'grad_norm', 'max_seconds', 'min_updates',
    'val_interval', 'patience',
)
PRIOR_TEST_USE = (
    'The official test was already inspected in failed run-20261029-01. '
    'It is reused evidence, not a fresh untouched test. Development choices '
    'may be influenced by that prior failure; an independent recording is '
    'still needed for a strong generalization claim.'
)


def require(condition, message):
    if not condition:
        raise ValueError(message)


def canonical(value):
    return json.loads(json.dumps(value, allow_nan=False))


def read_json(path):
    def reject(value):
        raise ValueError('Nonstandard JSON number: ' + value)
    with Path(path).open(encoding='utf-8') as stream:
        value = json.load(stream, parse_constant=reject)
    require(isinstance(value, dict), 'Expected JSON object: ' + str(path))
    return value


def write_json_new(path, value):
    content = json.dumps(value, indent=2, sort_keys=True, allow_nan=False) + '\n'
    with Path(path).open('x', encoding='utf-8', newline='\n') as stream:
        stream.write(content)


def write_npz_new(path, arrays):
    with Path(path).open('xb') as stream:
        np.savez_compressed(stream, **arrays)


def read_npz(path):
    with np.load(path, allow_pickle=False) as archive:
        return {key: archive[key] for key in archive.files}


def positive_int(value, label, allow_zero=False):
    require(type(value) is int and value >= (0 if allow_zero else 1),
            label + ' must be an integer in the allowed range')
    return value


def parse_stages(text):
    require(isinstance(text, str), 'Stages must be a string')
    result = []
    for item in text.split(','):
        parts = item.split(':')
        require(len(parts) == 2, 'Invalid stage specification')
        end, horizon = (int(value) for value in parts)
        require(end > 0 and horizon > 0, 'Stages must be positive')
        require(not result or end > result[-1][0], 'Stage ends must strictly increase')
        result.append((end, horizon))
    require(result, 'At least one stage is required')
    return result


def truncated_stages(development, updates):
    positive_int(updates, 'fixed_updates')
    stages = parse_stages(development)
    require(updates <= stages[-1][0], 'Fixed updates exceed the development curriculum')
    result = []
    for end, horizon in stages:
        result.append((min(end, updates), horizon))
        if end >= updates:
            break
    return ','.join(f'{end}:{horizon}' for end, horizon in result)


def _normalization_equal(actual, expected, label):
    require(set(actual) == set(expected), label + ': normalization keys changed')
    for key in expected:
        supplied = np.asarray(actual[key], dtype=np.float64)
        wanted = np.asarray(expected[key], dtype=np.float64)
        require(supplied.shape == wanted.shape and np.isfinite(supplied).all()
                and np.allclose(supplied, wanted, rtol=1e-12, atol=1e-12),
                label + ': normalization mismatch for ' + key)


def _arrays_equal(actual, expected, label):
    for key, wanted in expected.items():
        require(key in actual, label + ': missing ' + key)
        supplied = np.asarray(actual[key])
        require(supplied.dtype.kind in 'fiu' and np.isfinite(supplied).all()
                and np.array_equal(supplied, wanted),
                label + ': source observations differ for ' + key)


def _fit_arrays(recording, segments):
    return {key: np.concatenate([recording[key][a:b] for a, b in segments])
            for key in ('time', 'u', 'y')}


def _prediction_parity(saved, reproduced):
    """Verify saved values are reproducible from the selected CPU weights."""
    require(set(saved) == set(reproduced), 'Reproduced CV prediction keys differ')
    summary = {}
    for name, wanted in saved.items():
        actual = reproduced[name]
        require(actual.shape == wanted.shape, 'Reproduced CV shape differs: ' + name)
        require(np.isfinite(wanted).all() and np.isfinite(actual).all(),
                'Reproduced CV evidence is nonfinite: ' + name)
        if wanted.dtype.kind in 'iu':
            require(np.array_equal(actual, wanted), 'Reproduced CV indices differ: ' + name)
            summary[name] = {'exact': True}
        else:
            require(wanted.dtype.kind == 'f' and actual.dtype.kind == 'f',
                    'Unexpected prediction dtype: ' + name)
            difference = np.abs(actual.astype(np.float64) - wanted.astype(np.float64))
            # Identical deterministic CPU runs ordinarily match exactly. Permit
            # at most four float32 ULPs, with an absolute 1e-7 near-zero floor.
            tolerance = np.maximum(4 * np.spacing(np.abs(wanted.astype(np.float32))).astype(np.float64), 1e-7)
            require(bool((difference <= tolerance).all()),
                    'Checkpoint does not reproduce saved CV predictions: ' + name)
            summary[name] = {'exact': bool(np.array_equal(actual, wanted)),
                             'maximum_absolute_difference': float(difference.max())}
    return summary


def _settings(value):
    require(isinstance(value, dict), 'settings must be an object')
    config = Settings(**value)
    require(canonical(asdict(config)) == value, 'Incomplete settings')
    # This delivery uses the originally approved genuine ten-second warm start.
    require(type(config.history) is int and config.history == 100,
            'Final qualification requires the first 100 genuine history samples')
    expected = Settings()
    for field in ('dt', 'horizons', 'rolling_stride', 'maximum_full_nrmse',
                  'maximum_persistence_ratio', 'stability_steps',
                  'stability_domain_margin', 'stability_switch_steps'):
        require(canonical(getattr(config, field)) == canonical(getattr(expected, field)),
                'Frozen qualification setting changed: ' + field)
    return config


def _checkpoint(path, manifest, result, expected_update):
    require(sha256(path) == result.get('checkpoint_sha256'), 'Checkpoint hash mismatch')
    checkpoint = torch.load(path, map_location='cpu', weights_only=True)
    require(isinstance(checkpoint, dict), 'Invalid checkpoint')
    require(checkpoint.get('manifest_sha256') == result['manifest_sha256'],
            'Checkpoint belongs to a different manifest')
    require(type(checkpoint.get('update')) is int and checkpoint['update'] == expected_update,
            'Checkpoint update differs from selected update')
    require(type(checkpoint.get('seed')) is int
            and checkpoint['seed'] == manifest['arguments']['seed'], 'Checkpoint seed mismatch')
    require(canonical(checkpoint.get('settings')) == manifest['settings'],
            'Checkpoint settings mismatch')
    _normalization_equal(checkpoint.get('normalization', {}), manifest['normalization'],
                         'checkpoint')
    state = checkpoint.get('state_dict')
    require(isinstance(state, dict) and state, 'Missing checkpoint state')
    require(all(isinstance(value, torch.Tensor) and bool(torch.isfinite(value).all())
                for value in state.values()), 'Checkpoint contains nonfinite/non-tensor values')
    return checkpoint


def _common_run(run, selection, config, stage_text, fold_index):
    manifest = read_json(run / 'manifest.json')
    result = read_json(run / 'result.json')
    require(result.get('status') == 'completed', 'Training run did not complete: ' + str(run))
    require(result.get('manifest_sha256') == sha256(run / 'manifest.json'),
            'Result manifest hash mismatch')
    require(manifest.get('sources') == selection['sources'] == sources(),
            'Frozen source hashes differ from the current source')
    require(manifest.get('training_sha256') == selection['training_sha256'] == TRAINING_SHA256,
            'Original training workbook provenance changed')
    require(manifest.get('settings') == selection['settings'], 'Run settings differ from selection')
    require(manifest.get('model_recipe') == canonical(model_recipe(config)),
            'Run architecture recipe differs from the current implementation')
    require(manifest.get('official_test_used') is False, 'Training declared use of official test')
    require(manifest.get('environment') == environment(), 'Training/evaluation environment differs')
    require(manifest.get('upstream') == verify_deepsi(), 'Pinned deepSI provenance differs')
    arguments = manifest.get('arguments', {})
    require(type(arguments.get('seed')) is int and arguments['seed'] == selection['selected_seed'],
            'Selected seed differs from training seed')
    require(type(arguments.get('fold')) is int and arguments['fold'] == fold_index,
            'Training fold differs from declared fold')
    require(arguments.get('stages') == stage_text, 'Training curriculum differs from selection')
    require(arguments.get('history') == config.history, 'Training history differs from settings')
    for field in FIT_ARGUMENTS:
        require(arguments.get(field) == selection['fit_arguments'][field],
                'Training argument differs from selection: ' + field)
    updates = positive_int(result.get('updates'), 'completed updates')
    best_update = positive_int(result.get('best_update'), 'best update')
    require(best_update <= updates <= parse_stages(stage_text)[-1][0],
            'Selected/completed updates outside the curriculum')
    checkpoint = _checkpoint(run / 'best.pt', manifest, result, best_update)
    return manifest, result, checkpoint


def preflight(run, selection_path):
    """Read training/CV evidence only; deliberately has no testing-path argument."""
    run, selection_path = Path(run).resolve(), Path(selection_path).resolve()
    selection = read_json(selection_path)
    require(selection.get('schema_version') == 1, 'Unsupported selection schema')
    require(selection.get('passed') is True, 'Selection has not passed')
    require(selection.get('official_test_used_for_selection') is False,
            'Selection must explicitly exclude the official test')
    selection_helper = Path(__file__).with_name('select_subnet_two_tank_v2.py')
    require(selection.get('selection_helper_sha256') == sha256(selection_helper),
            'Selection helper provenance changed')
    positive_int(selection.get('selected_seed'), 'selected_seed', allow_zero=True)
    require(selection.get('fixed_update_rule') == 'median_selected_seed_cv_best_update',
            'Unapproved final-update selection rule')
    require(selection.get('training_sha256') == TRAINING_SHA256, 'Wrong training provenance')
    require(selection.get('sources') == sources(), 'Selection frozen sources changed')
    require(isinstance(selection.get('fit_arguments'), dict)
            and set(selection['fit_arguments']) == set(FIT_ARGUMENTS),
            'Incomplete or unexpected fitting arguments')
    require(isinstance(selection.get('cv_folds'), list) and len(selection['cv_folds']) == 3,
            'Exactly three selected-seed CV folds are required')
    config = _settings(selection['settings'])
    final_manifest, final_result, checkpoint = _common_run(
        run, selection, config, selection['stages'], -1)
    require(final_result.get('stop_reason') == 'max_updates',
            'Full fit must finish its fixed updates, not stop early or time out')
    full_fold = {'name': 'full-training-fixed-budget',
                 'fit_segments': [[0, TRAINING_ROWS]], 'validation': None}
    require(final_manifest.get('fold') == full_fold, 'Final run is not a full-training fit')
    final_log = verify_training_log(run / 'training.jsonl', final_manifest, final_result)
    training_path = Path(final_manifest['arguments']['training'])
    if not training_path.is_absolute():
        training_path = Path(__file__).resolve().parents[1] / training_path
    recording = read_training(training_path)
    full_normalization = fit_normalization(recording, ((0, TRAINING_ROWS),))
    _normalization_equal(final_manifest['normalization'], full_normalization, 'full fit')
    _arrays_equal(read_npz(run / 'fitting.npz'),
                  {**recording, **full_normalization}, 'full fitting archive')
    folds, seen, summaries, best_updates, protected = development_folds(), set(), [], [], {}
    protected[str(selection_path)] = sha256(selection_path)
    protected[str(selection_helper)] = sha256(selection_helper)
    protected[str(training_path.resolve())] = TRAINING_SHA256
    for item in selection['cv_folds']:
        index = item.get('fold')
        require(type(index) is int and index in range(3) and index not in seen,
                'CV folds must be exactly 0, 1 and 2')
        seen.add(index)
        directory = Path(item['run'])
        if not directory.is_absolute():
            directory = selection_path.parent / directory
        directory = directory.resolve()
        require(directory != run, 'Full fit cannot also be a CV run')
        hashes = item.get('hashes')
        require(isinstance(hashes, dict) and set(CV_FILES).issubset(hashes),
                'CV evidence hashes are incomplete')
        for name, expected in hashes.items():
            require(Path(name).name == name, 'CV hash keys must be plain filenames')
            require(sha256(directory / name) == expected, 'CV evidence hash mismatch: ' + name)
            protected[str(directory / name)] = expected
        manifest, result, cv_checkpoint = _common_run(
            directory, selection, config, selection['development_stages'], index)
        require(manifest.get('fold') == canonical(folds[index].to_dict()),
                'CV split differs from the original embargoed folds')
        normalization = fit_normalization(recording, folds[index].fit_segments)
        _normalization_equal(manifest['normalization'], normalization, 'CV fit')
        _arrays_equal(read_npz(directory / 'fitting.npz'),
                      {**_fit_arrays(recording, folds[index].fit_segments), **normalization},
                      'CV fitting archive')
        validation = slice_recording(recording, folds[index].validation)
        validation = {**validation, 'source_time': validation['time'].copy(),
                      'time': np.arange(len(validation['u'])) * config.dt}
        _arrays_equal(read_npz(directory / 'validation.npz'), validation, 'CV validation archive')
        producer = read_json(directory / 'validation_report.json')
        require(producer.get('update') == result['best_update'], 'CV report checkpoint mismatch')
        require(producer.get('trace') == trace(config), 'CV execution trace differs from frozen evaluator')
        audit = audit_saved_predictions(
            directory / 'fitting.npz', directory / 'validation.npz',
            directory / 'validation_predictions.npz', selection['settings'], producer['trace'])
        require(audit['integrity_passed'] and audit['passed'],
                'CV fold ' + str(index) + ' failed independent qualification: ' + json.dumps(audit))
        require(producer.get('gates') == audit['gates'] and producer.get('passed') is True,
                'CV producer claims differ from independently recomputed gates')
        log_verification = verify_training_log(directory / 'training.jsonl', manifest, result,
                                               producer, audit)
        model = load_final_model(config, normalization, cv_checkpoint, selection['selected_seed'])
        reproduced = rollout(model, validation['u'], validation['y'], config)
        parity = _prediction_parity(read_npz(directory / 'validation_predictions.npz'), reproduced)
        best_updates.append(result['best_update'])
        summaries.append({'fold': index, 'run': str(directory),
                          'best_update': result['best_update'], 'audit': audit, 'hashes': hashes,
                          'checkpoint_prediction_parity': parity,
                          'training_log_verification': log_verification})
    expected_updates = int(statistics.median(best_updates))
    require(type(selection.get('fixed_updates')) is int
            and selection['fixed_updates'] == expected_updates, 'Fixed updates are not the CV median')
    require(selection['stages'] == truncated_stages(selection['development_stages'], expected_updates),
            'Final stages are not the exact truncated development curriculum')
    require(final_result['updates'] == final_result['best_update'] == expected_updates,
            'Full-fit checkpoint did not reach the selected fixed budget')
    for name in ('manifest.json', 'result.json', 'best.pt', 'fitting.npz', 'training.jsonl'):
        protected[str(run / name)] = sha256(run / name)
    proof = {'passed': True, 'selected_seed': selection['selected_seed'],
             'fixed_updates': expected_updates, 'stages': selection['stages'],
             'cv_folds': summaries, 'protected_sha256': protected,
             'final_manifest': final_manifest, 'final_result': final_result,
             'final_training_log_verification': final_log,
             'training_path': str(training_path.resolve())}
    return config, full_normalization, recording, checkpoint, selection, proof


def verify_protected(proof, expected_sources, helper_hash):
    require(sources() == expected_sources, 'Source changed during final qualification')
    require(sha256(__file__) == helper_hash, 'Final qualification helper changed during execution')
    for path, digest in proof['protected_sha256'].items():
        require(sha256(path) == digest, 'Protected evidence changed during qualification: ' + path)


def stability_arrays(model, recording, config):
    """Six independent genuine-history trials; retain partial/invalid outputs."""
    arrays = {'history_indices': np.arange(config.history, dtype=np.int64)}
    evidence = {'cases': {}}
    model.eval()
    with torch.no_grad():
        for name in CASE_NAMES:
            if name.startswith('constant_'):
                commands = np.full((STABILITY_STEPS, 1), int(name.removeprefix('constant_')),
                                   dtype=np.float64)
            else:
                commands = (((np.arange(STABILITY_STEPS) // STABILITY_SWITCH_STEPS) % 2) * 100.0)[:, None]
            case_trace = {'dt': config.dt, 'history_start': 0, 'history_end': config.history,
                          'encoder_calls': 1, 'state_resets': 0, 'teacher_forcing': False,
                          'repairs': False, 'clipping': False}
            values, latents = [], []
            began = time.monotonic()
            try:
                state = model.encoder(tensor(recording['u'][None, :config.history]),
                                      tensor(recording['y'][None, :config.history]))
                latents.append(state[0].detach().cpu().numpy().copy())
                if not torch.isfinite(state).all():
                    raise FloatingPointError('Nonfinite initial latent state')
                for command in commands:
                    readings = model.h(state)
                    values.append(readings[0].detach().cpu().numpy().copy())
                    if not torch.isfinite(readings).all():
                        raise FloatingPointError('Nonfinite published readings')
                    state = model.f(state, tensor(command[None]))
                    latents.append(state[0].detach().cpu().numpy().copy())
                    if not torch.isfinite(state).all():
                        raise FloatingPointError('Nonfinite advanced latent state')
                case_trace['status'] = 'completed'
            except Exception as error:
                case_trace['status'] = 'failed'
                case_trace['failure'] = type(error).__name__ + ': ' + str(error)
            case_trace['elapsed_seconds'] = time.monotonic() - began
            case_trace['published_steps'] = len(values)
            arrays['commands_' + name] = commands
            arrays['predictions_' + name] = np.asarray(values, dtype=np.float32).reshape(-1, 2)
            arrays['latents_' + name] = np.asarray(latents, dtype=np.float32).reshape(-1, config.nx)
            evidence['cases'][name] = case_trace
    return arrays, evidence


def load_final_model(config, normalization, checkpoint, seed):
    configure_cpu(config, seed)
    model = create_model(config, normalization)
    # Metadata alone is insufficient: normalization buffers in the trained
    # state must also match the actual full fitting observations.
    for name, value in model.state_dict().items():
        if name.rsplit('.', 1)[-1] in normalization:
            require(name in checkpoint['state_dict']
                    and torch.equal(checkpoint['state_dict'][name], value),
                    'Checkpoint normalization buffer differs: ' + name)
    model.load_state_dict(checkpoint['state_dict'], strict=True)
    model.cpu().float().eval()
    return model


def finalize(run, selection_path, output, testing):
    output = Path(output).resolve()
    output.mkdir(parents=True, exist_ok=False)
    began = time.monotonic()
    helper_hash = sha256(__file__)
    report = {'schema_version': 1, 'status': 'started', 'passed': False,
              'created_at': timestamp(), 'run': str(Path(run).resolve()),
              'selection': str(Path(selection_path).resolve()),
              'helper_sha256': helper_hash, 'environment': environment(),
              'prior_test_use': PRIOR_TEST_USE, 'official_test_opened': False,
              'preflight_passed': False,
              'test_accuracy_passed': False, 'stability_passed': False,
              'onnx_exported': False, 'runtime_modified': False,
              'physical_accuracy_established': False}
    write_json_new(output / 'started.json', report)
    try:
        config, normalization, training, checkpoint, selection, proof = preflight(run, selection_path)
        report['preflight_passed'] = True
        write_json_new(output / 'preflight.json', proof)
        write_json_new(output / 'settings.json', selection['settings'])
        write_json_new(output / 'selection.json', selection)
        write_npz_new(output / 'fitting.npz', {**training, **normalization})
        original_reference = {key: training[key][:ORIGINAL_REFERENCE_ROWS].copy()
                              for key in ('time', 'u', 'y')}
        write_npz_new(output / 'original_reference_fit.npz', original_reference)
        write_json_new(output / 'original_reference_scale.json', {
            'purpose': 'original-contract-reference-scale',
            'source': 'Original training workbook rows [0, 16800)',
            'training_sha256': TRAINING_SHA256,
            'y_std': original_reference['y'].std(axis=0, ddof=0).tolist(),
            'not_the_v2_training_normalizer': True,
            'requirement': 'The same final predictions must pass both this reference scale and the actual full-fit scale',
        })
        model = load_final_model(config, normalization, checkpoint, selection['selected_seed'])
        verify_protected(proof, selection['sources'], helper_hash)
        # No testing file access, including hashing, occurs before all gates above.
        testing = Path(testing).resolve()
        report['official_test_opened'] = True
        require(sha256(testing) == TESTING_SHA256, 'Test workbook is not the frozen original')
        test = read_recording(testing, TESTING_ROWS, config.dt)
        report['testing_path'] = str(testing)
        report['testing_sha256'] = TESTING_SHA256
        write_npz_new(output / 'testing.npz', test)
        inference_started = time.monotonic()
        predictions = rollout(model, test['u'], test['y'], config)
        report['test_rollout_seconds'] = time.monotonic() - inference_started
        write_npz_new(output / 'test_predictions.npz', predictions)
        test_trace = trace(config)
        write_json_new(output / 'test_trace.json', test_trace)
        audit = audit_saved_predictions(output / 'fitting.npz', output / 'testing.npz',
                                        output / 'test_predictions.npz', selection['settings'], test_trace)
        write_json_new(output / 'test_audit.json', audit)
        reference_audit = audit_saved_predictions(output / 'original_reference_fit.npz',
            output / 'testing.npz', output / 'test_predictions.npz', selection['settings'], test_trace)
        reference_audit['normalization_role'] = 'original-contract-reference-scale'
        reference_audit['not_the_v2_training_normalizer'] = True
        write_json_new(output / 'test_original_scale_audit.json', reference_audit)
        report['actual_fit_scale_passed'] = audit['integrity_passed'] and audit['passed']
        report['original_reference_scale_passed'] = reference_audit['integrity_passed'] and reference_audit['passed']
        report['test_accuracy_passed'] = report['actual_fit_scale_passed'] and report['original_reference_scale_passed']
        if report['test_accuracy_passed']:
            stability_started = time.monotonic()
            arrays, stability_trace = stability_arrays(model, training, config)
            report['stability_seconds'] = time.monotonic() - stability_started
            write_npz_new(output / 'stability_predictions.npz', arrays)
            write_json_new(output / 'stability_trace.json', stability_trace)
            stability_audit = audit_saved_stability(output / 'fitting.npz',
                output / 'stability_predictions.npz', selection['settings'], stability_trace)
            write_json_new(output / 'stability_audit.json', stability_audit)
            report['stability_passed'] = stability_audit['integrity_passed'] and stability_audit['passed']
        else:
            report['stability_skipped_reason'] = 'Final accuracy gates failed; no automatic retries or repairs'
        verify_protected(proof, selection['sources'], helper_hash)
        require(sha256(testing) == TESTING_SHA256, 'Test workbook changed during qualification')
        report['passed'] = report['test_accuracy_passed'] and report['stability_passed']
        report['status'] = 'completed'
    except Exception as error:
        report['status'] = 'failed'
        report['failure'] = type(error).__name__ + ': ' + str(error)
    report['elapsed_seconds'] = time.monotonic() - began
    report['completed_at'] = timestamp()
    report['artifacts_sha256'] = {path.name: sha256(path) for path in sorted(output.iterdir()) if path.is_file()}
    write_json_new(output / 'result.json', report)
    print(json.dumps(report, indent=2, allow_nan=False))
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--run', required=True, type=Path)
    parser.add_argument('--selection', required=True, type=Path)
    parser.add_argument('--output', required=True, type=Path)
    parser.add_argument('--testing', type=Path,
                        default=Path('data/subnet-two-tank/dataset/InTaSet-ID-2T_testing.xlsx'))
    args = parser.parse_args(argv)
    if args.output.exists():
        parser.error('Output must be a new directory; preserve previous attempts')
    report = finalize(args.run, args.selection, args.output, args.testing)
    return 0 if report['passed'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
