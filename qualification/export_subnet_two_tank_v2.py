"""Export only a fully qualified v2 candidate, preserving every prior artifact.

This creates a portable model bundle, not a running honeypot integration. The
official workbook is never opened here: inference uses the finalizer's saved
test arrays after their recorded hashes and independent gates are verified.
"""

import argparse
from pathlib import Path
import time

import numpy as np
import torch

from qualification import finalize_subnet_two_tank_v2 as finalizer
from qualification.subnet_two_tank.evidence import environment, sha256, timestamp
from qualification.subnet_two_tank.model import EncoderExport, StepExport, tensor
from qualification.subnet_two_tank_v2.audit import (
    CASE_NAMES, audit_saved_predictions, audit_saved_stability,
)
from qualification.subnet_two_tank_v2.run import trace


LOCAL_ATOL = 1e-5
LOCAL_RTOL = 1e-5
TRAJECTORY_ATOL = 1e-3
TRAJECTORY_RTOL = 1e-4
BENCHMARK_CALLS = 10000
BENCHMARK_WARMUP = 100
BENCHMARK_P99_MS = 50.0
require = finalizer.require
read_json = finalizer.read_json
read_npz = finalizer.read_npz
write_json_new = finalizer.write_json_new
write_npz_new = finalizer.write_npz_new


def thresholds():
    return {
        'encoder_and_same_input_step': {'atol': LOCAL_ATOL, 'rtol': LOCAL_RTOL},
        'accumulated_trajectory': {'atol': TRAJECTORY_ATOL, 'rtol': TRAJECTORY_RTOL},
        'optional_isolated_benchmark': {'calls': BENCHMARK_CALLS,
            'warmup_calls': BENCHMARK_WARMUP, 'p99_strictly_below_ms': BENCHMARK_P99_MS},
    }


def parity(actual, expected, label, *, accumulated=False):
    actual, expected = np.asarray(actual), np.asarray(expected)
    require(actual.shape == expected.shape, label + ': shape differs')
    require(actual.dtype.kind in 'fiu' and expected.dtype.kind in 'fiu', label + ': nonnumeric')
    require(np.isfinite(actual).all() and np.isfinite(expected).all(), label + ': nonfinite')
    atol, rtol = ((TRAJECTORY_ATOL, TRAJECTORY_RTOL) if accumulated else (LOCAL_ATOL, LOCAL_RTOL))
    if actual.dtype.kind in 'iu' or expected.dtype.kind in 'iu':
        require(np.array_equal(actual, expected), label + ': indices differ')
    else:
        require(np.allclose(actual, expected, atol=atol, rtol=rtol), label + ': numerical parity failed')
    return float(np.max(np.abs(actual.astype(np.float64) - expected.astype(np.float64)))) if actual.size else 0.0


def _audit_passed(audit, label):
    require(audit.get('integrity_passed') is True and audit.get('passed') is True,
            label + ' failed: ' + str(audit.get('issues', [])))


def _audit_matches(saved, recomputed, fields, label):
    _audit_passed(saved, label + ' saved')
    _audit_passed(recomputed, label + ' recomputed')
    for key in fields:
        require(saved.get(key) == recomputed.get(key), label + ': saved ' + key + ' differs')


def qualification_gate(directory, run, selection_path, config, normalization, training, selection, proof):
    """Bind the completed finalizer to this exact selection, weights and source."""
    directory = Path(directory).resolve()
    result = read_json(directory / 'result.json')
    require(result.get('status') == 'completed', 'Final qualification did not complete')
    for flag in ('passed', 'preflight_passed', 'test_accuracy_passed',
                 'actual_fit_scale_passed', 'original_reference_scale_passed', 'stability_passed'):
        require(result.get(flag) is True, 'Final qualification did not pass ' + flag)
    require(result.get('run') == str(Path(run).resolve()), 'Qualification is for a different fit')
    require(result.get('selection') == str(Path(selection_path).resolve()), 'Qualification selection differs')
    require(result.get('helper_sha256') == sha256(finalizer.__file__), 'Finalizer source changed')
    require(result.get('environment') == environment(), 'Qualification/export environments differ')
    require(result.get('testing_sha256') == finalizer.TESTING_SHA256, 'Qualification test provenance differs')
    hashes = result.get('artifacts_sha256')
    required = {'preflight.json', 'settings.json', 'selection.json', 'fitting.npz',
        'original_reference_fit.npz', 'testing.npz', 'test_predictions.npz', 'test_trace.json',
        'test_audit.json', 'test_original_scale_audit.json', 'stability_predictions.npz',
        'stability_trace.json', 'stability_audit.json'}
    require(isinstance(hashes, dict) and required.issubset(hashes), 'Incomplete final qualification artifacts')
    protected = {str(directory / 'result.json'): sha256(directory / 'result.json')}
    for name, expected in hashes.items():
        require(isinstance(name, str) and Path(name).name == name, 'Invalid qualification artifact name')
        require(sha256(directory / name) == expected, 'Qualification artifact changed: ' + name)
        protected[str(directory / name)] = expected
    require(read_json(directory / 'settings.json') == selection['settings'], 'Qualification settings differ')
    require(read_json(directory / 'selection.json') == selection, 'Qualification selection copy differs')
    saved_proof = read_json(directory / 'preflight.json')
    require(saved_proof.get('protected_sha256') == proof['protected_sha256'], 'Qualification preflight binding differs')
    finalizer._arrays_equal(read_npz(directory / 'fitting.npz'), {**training, **normalization}, 'qualification fitting')
    original = {name: training[name][:finalizer.ORIGINAL_REFERENCE_ROWS] for name in ('time', 'u', 'y')}
    finalizer._arrays_equal(read_npz(directory / 'original_reference_fit.npz'), original, 'original reference')
    test_trace = read_json(directory / 'test_trace.json')
    require(test_trace == trace(config), 'Qualification trace differs from the frozen evaluator')
    accuracy = audit_saved_predictions(directory / 'fitting.npz', directory / 'testing.npz',
        directory / 'test_predictions.npz', selection['settings'], test_trace)
    reference = audit_saved_predictions(directory / 'original_reference_fit.npz', directory / 'testing.npz',
        directory / 'test_predictions.npz', selection['settings'], test_trace)
    stability_trace = read_json(directory / 'stability_trace.json')
    stability = audit_saved_stability(directory / 'fitting.npz', directory / 'stability_predictions.npz',
                                     selection['settings'], stability_trace)
    fields = ('gates', 'metrics', 'evidence_sha256')
    _audit_matches(read_json(directory / 'test_audit.json'), accuracy, fields, 'Actual-scale accuracy')
    _audit_matches(read_json(directory / 'test_original_scale_audit.json'), reference, fields, 'Original-scale accuracy')
    _audit_matches(read_json(directory / 'stability_audit.json'), stability,
                   ('cases', 'bounds_low', 'bounds_high', 'evidence_sha256'), 'Stability')
    return protected, {'actual_scale': accuracy, 'original_scale': reference, 'stability': stability}


def export_networks(model, fitting, config, output):
    """Pure writer for the separately gated caller; fixed batch size one."""
    import onnx

    past = (tensor(fitting['u'][None, :config.history]), tensor(fitting['y'][None, :config.history]))
    encoder, step = EncoderExport(model).eval(), StepExport(model).eval()
    with torch.no_grad():
        state, _ = encoder(*past)
    torch.onnx.export(encoder, past, str(output / 'encoder.onnx'),
        input_names=['past_commands', 'past_readings'], output_names=['state', 'readings'],
        opset_version=17, dynamo=False)
    torch.onnx.export(step, (state, tensor(fitting['u'][config.history:config.history + 1])),
        str(output / 'step.onnx'), input_names=['state', 'command'],
        output_names=['next_state', 'next_readings'], opset_version=17, dynamo=False)
    for name in ('encoder.onnx', 'step.onnx'):
        onnx.checker.check_model(onnx.load(str(output / name)))


def sessions(output):
    import onnxruntime as ort

    options = ort.SessionOptions()
    options.intra_op_num_threads = 2
    options.inter_op_num_threads = 1
    options.execution_mode = ort.ExecutionMode.ORT_SEQUENTIAL
    encoder = ort.InferenceSession(str(output / 'encoder.onnx'), options, providers=['CPUExecutionProvider'])
    step = ort.InferenceSession(str(output / 'step.onnx'), options, providers=['CPUExecutionProvider'])
    for session, inputs, outputs in (
        (encoder, ['past_commands', 'past_readings'], ['state', 'readings']),
        (step, ['state', 'command'], ['next_state', 'next_readings']),
    ):
        require([value.name for value in session.get_inputs()] == inputs, 'Exported input contract differs')
        require([value.name for value in session.get_outputs()] == outputs, 'Exported output contract differs')
        require(session.get_providers() == ['CPUExecutionProvider'], 'Unexpected inference provider')
    return encoder, step


def float32(array):
    return np.ascontiguousarray(array, dtype=np.float32)


def episode(encoder, step, model, upast, ypast, commands, *, partial_path=None):
    """One initialization and carried ONNX state; no later observed readings."""
    readings_list, latent_list = [], []
    local = {'encoder_state_max_abs': 0.0, 'encoder_readings_max_abs': 0.0,
             'step_state_max_abs': 0.0, 'step_readings_max_abs': 0.0}
    started = time.monotonic()
    try:
        upast, ypast, commands = float32(upast), float32(ypast), float32(commands)
        with torch.no_grad():
            state, readings = encoder.run(None, {'past_commands': upast[None], 'past_readings': ypast[None]})
            latent_list.append(state[0].copy())
            wanted_state, wanted_readings = EncoderExport(model)(tensor(upast[None]), tensor(ypast[None]))
            local['encoder_state_max_abs'] = parity(state, wanted_state.numpy(), 'Encoder state')
            local['encoder_readings_max_abs'] = parity(readings, wanted_readings.numpy(), 'Encoder readings')
            torch_step = StepExport(model)
            for command in commands:
                require(np.isfinite(state).all() and np.isfinite(readings).all(), 'Nonfinite ONNX published state')
                readings_list.append(readings[0].copy())
                # Check a step using identical inputs, separately from the
                # accumulated rollout comparison against saved Torch results.
                wanted_state, wanted_readings = torch_step(tensor(state), tensor(command[None]))
                state, readings = step.run(None, {'state': float32(state), 'command': command[None]})
                latent_list.append(state[0].copy())
                local['step_state_max_abs'] = max(local['step_state_max_abs'], parity(state, wanted_state.numpy(), 'Step state'))
                local['step_readings_max_abs'] = max(local['step_readings_max_abs'], parity(readings, wanted_readings.numpy(), 'Step readings'))
        return (np.asarray(readings_list, dtype=np.float32), np.asarray(latent_list, dtype=np.float32),
                {**local, 'steps': len(readings_list), 'elapsed_seconds': time.monotonic() - started})
    except Exception:
        if partial_path is not None:
            write_npz_new(partial_path, {'commands': commands, 'predictions': np.asarray(readings_list),
                                       'latents': np.asarray(latent_list)})
        raise


def test_predictions(encoder, step, model, recording, config, output):
    """All full and rolling predictions are generated by ONNX, not copied."""
    history, u, y = config.history, recording['u'], recording['y']
    full, latents, stats = episode(encoder, step, model, u[:history], y[:history], u[history:],
                                 partial_path=output / 'partial-test-full.npz')
    arrays = {'full_indices': np.arange(history, len(u), dtype=np.int64),
              'full_predictions': full, 'full_latents': latents}
    statistics = {'full': stats, 'rolling': {}}
    for horizon in config.horizons:
        origins = np.arange(history, len(u) - horizon + 1, config.rolling_stride, dtype=np.int64)
        forecasts, trial_stats = [], []
        for origin in origins:
            predicted, _, record = episode(encoder, step, model,
                u[origin - history:origin], y[origin - history:origin], u[origin:origin + horizon],
                partial_path=output / f'partial-rolling-{horizon}-{origin}.npz')
            forecasts.append(predicted)
            trial_stats.append(record)
        arrays[f'rolling_{horizon}_starts'] = origins
        arrays[f'rolling_{horizon}_predictions'] = np.asarray(forecasts, dtype=np.float32)
        statistics['rolling'][str(horizon)] = trial_stats
    return arrays, statistics


def stability_predictions(encoder, step, model, fitting, config, reference, output):
    arrays = {'history_indices': np.arange(config.history, dtype=np.int64)}
    trials = {}
    for name in CASE_NAMES:
        commands = reference['commands_' + name]
        predicted, latents, stats = episode(encoder, step, model,
            fitting['u'][:config.history], fitting['y'][:config.history], commands,
            partial_path=output / ('partial-stability-' + name + '.npz'))
        arrays['commands_' + name] = commands.copy()
        arrays['predictions_' + name] = predicted
        arrays['latents_' + name] = latents
        trials[name] = {'dt': config.dt, 'history_start': 0, 'history_end': config.history,
                       'encoder_calls': 1, 'state_resets': 0, 'teacher_forcing': False,
                       'repairs': False, 'clipping': False, 'status': 'completed', **stats}
    return arrays, {'cases': trials}


def compare_arrays(actual, expected):
    require(set(actual) == set(expected), 'ONNX/reference array keys differ')
    return {key: parity(actual[key], expected[key], key, accumulated=True) for key in expected}


def benchmark(step, state, commands):
    """A repeated known-input microbenchmark, not an additional plant trial."""
    initial = float32(state[None] if state.ndim == 1 else state)
    commands = float32(commands)
    durations = []
    for index in range(BENCHMARK_WARMUP + BENCHMARK_CALLS):
        inputs = {'state': initial, 'command': commands[index % len(commands):index % len(commands) + 1]}
        start = time.perf_counter_ns()
        values = step.run(None, inputs)
        elapsed = (time.perf_counter_ns() - start) / 1e6
        require(all(np.isfinite(value).all() for value in values), 'Nonfinite benchmark output')
        if index >= BENCHMARK_WARMUP:
            durations.append(elapsed)
    array = np.asarray(durations, dtype=np.float64)
    p99 = float(np.percentile(array, 99))
    return array, {'calls': BENCHMARK_CALLS, 'warmup_calls': BENCHMARK_WARMUP,
        'p50_ms': float(np.percentile(array, 50)), 'p95_ms': float(np.percentile(array, 95)),
        'p99_ms': p99, 'maximum_ms': float(array.max()), 'passed': p99 < BENCHMARK_P99_MS,
        'threshold_ms': BENCHMARK_P99_MS, 'provider': 'CPUExecutionProvider',
        'intra_op_threads': 2, 'inter_op_threads': 1,
        'scope': 'Isolated repeated state/command call timing; no Llama, Docker, protocol, full-runtime or GPU claim'}


def export_qualified(run, selection_path, qualification, output, *, run_benchmark=False):
    run, selection_path, qualification, output = map(lambda path: Path(path).resolve(),
                                                     (run, selection_path, qualification, output))
    output.mkdir(parents=True, exist_ok=False)
    started = time.monotonic()
    helper_hash, finalizer_hash = sha256(__file__), sha256(finalizer.__file__)
    report = {'schema_version': 1, 'status': 'started', 'passed': False, 'created_at': timestamp(),
        'run': str(run), 'selection': str(selection_path), 'qualification': str(qualification),
        'helper_sha256': helper_hash, 'finalizer_sha256': finalizer_hash, 'thresholds': thresholds(),
        'environment': environment(), 'runtime_modified': False, 'runtime_performance_qualified': False,
        'physical_accuracy_established': False, 'official_workbook_opened': False,
        'prior_test_use': finalizer.PRIOR_TEST_USE}
    write_json_new(output / 'started.json', report)
    try:
        config, norm, training, checkpoint, selection, proof = finalizer.preflight(run, selection_path)
        protected, audits = qualification_gate(qualification, run, selection_path, config, norm, training, selection, proof)
        write_json_new(output / 'pre_export_audits.json', audits)
        write_json_new(output / 'preflight.json', proof)
        protected.update({str(Path(finalizer.__file__).resolve()): finalizer_hash,
                          str(Path(__file__).resolve()): helper_hash})
        def verify_all():
            finalizer.verify_protected(proof, selection['sources'], finalizer_hash)
            for path, expected in protected.items():
                require(sha256(path) == expected, 'Export input/helper changed: ' + path)
        verify_all()
        model = finalizer.load_final_model(config, norm, checkpoint, selection['selected_seed'])
        export_networks(model, training, config, output)
        exported_hashes = {name: sha256(output / name) for name in ('encoder.onnx', 'step.onnx')}
        encoder, step = sessions(output)
        test = read_npz(qualification / 'testing.npz')
        predicted, local_stats = test_predictions(encoder, step, model, test, config, output)
        write_npz_new(output / 'test_predictions.npz', predicted)
        write_json_new(output / 'test_step_parity.json', local_stats)
        accumulated = {'test': compare_arrays(predicted, read_npz(qualification / 'test_predictions.npz'))}
        test_trace = trace(config)
        write_json_new(output / 'test_trace.json', test_trace)
        actual = audit_saved_predictions(qualification / 'fitting.npz', qualification / 'testing.npz',
            output / 'test_predictions.npz', selection['settings'], test_trace)
        reference = audit_saved_predictions(qualification / 'original_reference_fit.npz', qualification / 'testing.npz',
            output / 'test_predictions.npz', selection['settings'], test_trace)
        write_json_new(output / 'test_audit.json', actual)
        write_json_new(output / 'test_original_scale_audit.json', reference)
        _audit_passed(actual, 'ONNX actual-scale accuracy')
        _audit_passed(reference, 'ONNX original-scale accuracy')
        stable, stable_trace = stability_predictions(encoder, step, model, training, config,
            read_npz(qualification / 'stability_predictions.npz'), output)
        write_npz_new(output / 'stability_predictions.npz', stable)
        write_json_new(output / 'stability_trace.json', stable_trace)
        accumulated['stability'] = compare_arrays(stable, read_npz(qualification / 'stability_predictions.npz'))
        stable_audit = audit_saved_stability(qualification / 'fitting.npz', output / 'stability_predictions.npz',
                                           selection['settings'], stable_trace)
        write_json_new(output / 'stability_audit.json', stable_audit)
        _audit_passed(stable_audit, 'ONNX stability')
        write_json_new(output / 'accumulated_parity.json', accumulated)
        if run_benchmark:
            timings, timing_report = benchmark(step, predicted['full_latents'][0], test['u'])
            write_npz_new(output / 'benchmark_timings.npz', {'latency_ms': timings})
            write_json_new(output / 'benchmark.json', timing_report)
            require(timing_report['passed'], 'Isolated CPU benchmark failed')
            report['isolated_benchmark_passed'] = True
        else:
            report['isolated_benchmark_passed'] = None
        write_npz_new(output / 'startup_history.npz', {name: training[name][:config.history] for name in ('u', 'y')})
        verify_all()
        require(all(sha256(output / name) == value for name, value in exported_hashes.items()), 'ONNX files changed during verification')
        bundle = {'schema_version': 1, 'passed': True, 'created_at': timestamp(),
            'dt': config.dt, 'history': config.history, 'nx': config.nx,
            'encoder_contract': '100 genuine past samples ending k-1 -> x[k], y[k]',
            'step_contract': 'x[k],u[k] -> x[k+1],y[k+1]; carry state between steps',
            'input': 'One pump command in original dataset units, range 0..100',
            'outputs': ['Tank 1, native dataset units', 'Tank 2, native dataset units'],
            'units': 'Native dataset units; physical calibration unverified',
            'empirical_domain_guard': {'low': stable_audit['bounds_low'], 'high': stable_audit['bounds_high'],
                'meaning': 'Actual fit min/max plus25% range; empirical domain, not physical limits'},
            'checkpoint_sha256': sha256(run / 'best.pt'), 'selection_sha256': sha256(selection_path),
            'qualification_result_sha256': sha256(qualification / 'result.json'),
            'helper_sha256': helper_hash, 'thresholds': thresholds(),
            'runtime_modified': False, 'runtime_performance_qualified': False,
            'physical_accuracy_established': False, 'prior_test_use': finalizer.PRIOR_TEST_USE,
            'files': {path.name: sha256(path) for path in sorted(output.iterdir()) if path.is_file()}}
        write_json_new(output / 'bundle.json', bundle)
        report.update(status='completed', passed=True, checkpoint_sha256=bundle['checkpoint_sha256'],
                      onnx_sha256=exported_hashes, bundle_sha256=sha256(output / 'bundle.json'))
    except Exception as error:
        report.update(status='failed', failure=type(error).__name__ + ': ' + str(error))
    report['elapsed_seconds'] = time.monotonic() - started
    report['completed_at'] = timestamp()
    report['artifacts_sha256'] = {path.name: sha256(path) for path in sorted(output.iterdir()) if path.is_file()}
    write_json_new(output / 'result.json', report)
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--run', type=Path, required=True)
    parser.add_argument('--selection', type=Path, required=True)
    parser.add_argument('--qualification', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--benchmark', action='store_true')
    args = parser.parse_args(argv)
    if args.output.exists():
        parser.error('Output must be new; preserve previous attempts')
    report = export_qualified(args.run, args.selection, args.qualification, args.output, run_benchmark=args.benchmark)
    print(__import__('json').dumps(report, indent=2, allow_nan=False))
    return 0 if report['passed'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
