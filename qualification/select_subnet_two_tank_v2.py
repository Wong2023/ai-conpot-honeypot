"""Freeze validation-only SUBNET selection; never read the official test."""
import argparse
import json
import math
from pathlib import Path
import statistics

from qualification.subnet_two_tank.evidence import read_json, sha256, timestamp, write_json
from qualification.subnet_two_tank_v2.audit import audit_saved_predictions
from qualification.subnet_two_tank_v2.run import quality, sources

HASH_FILES = ('manifest.json','result.json','best.pt','fitting.npz','validation.npz',
              'validation_predictions.npz','validation_report.json','training.jsonl')
FIT_ARGUMENTS = ('lr','batch','grad_norm','max_seconds','min_updates','val_interval','patience')


def _require(condition, message):
    if not condition:
        raise ValueError(message)


def _finite_nonnegative(value, label):
    _require(type(value) in (int, float) and math.isfinite(value) and value >= 0,
             label + ' must be finite and nonnegative')
    return float(value)


def _positive_integer(value, label):
    _require(type(value) is int and value > 0, label + ' must be a positive integer')
    return value


def _close_score(actual, expected, label):
    actual = _finite_nonnegative(actual, label)
    _require(math.isclose(actual, expected, rel_tol=1e-12, abs_tol=1e-10),
             label + ' differs from independently recomputed evidence')


def _metric_pairs(metrics):
    result = {}
    for family, names in {'full': ('rmse', 'nrmse'),
                          'rolling_300': ('rmse', 'persistence_rmse', 'ratio'),
                          'rolling_600': ('rmse', 'persistence_rmse', 'ratio')}.items():
        for name in names:
            pair = metrics[family][name]
            _require(isinstance(pair, list) and len(pair) == 2,
                     'Expected both output metrics: ' + family + '.' + name)
            result[family + '.' + name] = [
                _finite_nonnegative(value, family + '.' + name) for value in pair]
    return result


def _metrics_score(metrics, fitting_std):
    pairs = _metric_pairs(metrics)
    for error, normalized, scale in zip(pairs['full.rmse'], pairs['full.nrmse'], fitting_std):
        _require(scale > 0, 'Fitting standard deviation must be positive')
        _close_score(normalized, error / scale, 'Logged full NRMSE')
    values = [value / .30 for value in pairs['full.nrmse']]
    passed = all(value <= .30 for value in pairs['full.nrmse'])
    for family in ('rolling_300', 'rolling_600'):
        for error, baseline, ratio in zip(pairs[family + '.rmse'],
                                          pairs[family + '.persistence_rmse'],
                                          pairs[family + '.ratio']):
            _require(baseline > 0, 'A zero persistence baseline cannot yield a finite selection score')
            _close_score(ratio, error / baseline, 'Logged persistence ratio')
            values.append(ratio / .80)
            passed = passed and error <= .80 * baseline
    return max(values), passed


def verify_training_log(path, manifest, result, validation_report=None, audit=None):
    """Recheck complete training history and strict earliest-best selection.

    This reads saved evidence only. The finalizer invokes it again before test
    access instead of trusting the selector's stored verification result.
    """
    path = Path(path)
    _require(result.get('status') == 'completed', 'Training log belongs to an incomplete run')
    completed = _positive_integer(result.get('updates'), 'Completed updates')
    arguments = manifest['arguments']
    stages = []
    for text in arguments['stages'].split(','):
        end, unroll = (int(value) for value in text.split(':'))
        _require(end > 0 and unroll > 0 and (not stages or end > stages[-1][0]),
                 'Invalid frozen training curriculum')
        stages.append((end, unroll))
    _require(stages and completed <= stages[-1][0], 'Completed updates exceed the curriculum')
    if result.get('stop_reason') == 'max_updates':
        _require(completed == stages[-1][0], 'Max-updates run did not finish its curriculum')
    interval = _positive_integer(arguments['val_interval'], 'Validation interval')
    has_validation = manifest['fold']['validation'] is not None
    fitting_std = [_finite_nonnegative(value, 'Fitting std')
                   for value in manifest['normalization']['y_std']]
    _require(len(fitting_std) == 2 and all(value > 0 for value in fitting_std),
             'Expected two positive fitting standard deviations')
    updates, validations, stage_events = [], [], []
    best_score, best_update, best_metrics = math.inf, None, None
    def reject_constant(value):
        raise ValueError('Nonstandard JSON number in training log: ' + value)
    with path.open(encoding='utf-8') as stream:
        for line_number, line in enumerate(stream, 1):
            _require(line.endswith('\n'), 'Truncated training log line')
            row = json.loads(line, parse_constant=reject_constant)
            _require(isinstance(row, dict), 'Training log row must be an object')
            event = row.get('event')
            if line_number == 1:
                _require(event == 'started', 'Training log must begin with one started event')
                _positive_integer(row.get('parameters'), 'Parameter count')
                continue
            _require(event in ('stage', 'update', 'validation'),
                     'Unexpected or failed event in completed training log: ' + str(event))
            update = _positive_integer(row.get('update'), 'Logged update')
            if event == 'stage':
                _require(update == len(updates) + 1, 'Stage event is not before its next update')
                stage_events.append((update, _positive_integer(row.get('unroll'), 'Stage unroll')))
            elif event == 'update':
                _require(update == len(updates) + 1 and update <= completed,
                         'Training update sequence must be exactly 1..completed_updates')
                expected_unroll = next(horizon for end, horizon in stages if update <= end)
                _require(row.get('unroll') == expected_unroll, 'Logged training unroll differs from curriculum')
                _finite_nonnegative(row.get('loss'), 'Training loss')
                _finite_nonnegative(row.get('gradient_norm_before_clip'), 'Training gradient norm')
                _finite_nonnegative(row.get('elapsed_seconds'), 'Training elapsed time')
                updates.append(update)
            else:
                _require(has_validation and update == len(updates),
                         'Validation is not attached to its completed update')
                _require(not validations or update > validations[-1],
                         'Duplicate or out-of-order validation')
                current, passed = _metrics_score(row['metrics'], fitting_std)
                _close_score(row.get('score'), current, 'Logged worst-gate score')
                _require(type(row.get('passed')) is bool and row['passed'] == passed,
                         'Logged validation pass flag differs from metrics')
                _finite_nonnegative(row.get('elapsed_seconds'), 'Validation elapsed time')
                validations.append(update)
                # Frozen training uses strict improvement, without a tolerance;
                # equal scores keep the earlier checkpoint.
                if current < best_score:
                    best_score, best_update, best_metrics = current, update, row['metrics']
    _require(len(updates) == completed, 'Training log is missing completed updates')
    expected_stages = [(1 if index == 0 else stages[index - 1][0] + 1, horizon)
                       for index, (end, horizon) in enumerate(stages)
                       if (1 if index == 0 else stages[index - 1][0] + 1) <= completed]
    _require(stage_events == expected_stages, 'Training stage events are missing or changed')
    expected_validations = list(range(interval, completed + 1, interval)) if has_validation else []
    if has_validation and completed == stages[-1][0] and completed not in expected_validations:
        expected_validations.append(completed)
    _require(validations == expected_validations, 'Scheduled validation coverage changed')
    if has_validation:
        _require(best_update is not None, 'No validation checkpoint can be selected')
        _require(type(result.get('best_update')) is int and result['best_update'] == best_update,
                 'Declared best checkpoint is not the earliest strict log minimum')
        _close_score(result.get('validation_score'), best_score, 'Result validation_score')
        _require(validation_report is not None and audit is not None,
                 'CV selection requires saved report and independent raw-array audit')
        _require(validation_report.get('update') == best_update, 'Saved validation report update differs from log minimum')
        _close_score(validation_report.get('score'), best_score, 'Saved report worst-gate score')
        _close_score(quality(audit), best_score, 'Independent audit worst-gate score')
        _close_score(validation_report.get('validation_score'), audit['validation_score'],
                     'Saved report mean full NRMSE')
        logged = _metric_pairs(best_metrics)
        saved = _metric_pairs(validation_report['metrics'])
        independent = _metric_pairs(audit['metrics'])
        for key in logged:
            for log_value, saved_value, actual_value in zip(logged[key], saved[key], independent[key]):
                _close_score(log_value, actual_value, 'Best logged metric ' + key)
                _close_score(saved_value, actual_value, 'Best saved metric ' + key)
    else:
        _require(result.get('best_update') == completed and result.get('validation_score') is None,
                 'Fixed-budget full fit must select its final update without validation')
        _require(validation_report is None and audit is None, 'Full fit must not use validation evidence')
    return {'passed': True, 'training_sha256': sha256(path), 'completed_updates': completed,
            'validation_updates': validations, 'best_update': best_update if has_validation else completed,
            'best_worst_gate_score': best_score if has_validation else None,
            'selection_rule': 'earliest strict minimum of frozen worst-gate validation score'
                              if has_validation else 'fixed final update',
            'finite_training_losses_and_gradient_norms': True}


def truncate_stages(stages, stop):
    out=[]
    for part in stages.split(','):
        end,horizon=map(int,part.split(':'))
        out.append(f'{min(end,stop)}:{horizon}')
        if stop <= end:
            break
    if not out or int(out[-1].split(':')[0]) != stop:
        raise ValueError('Invalid fixed-update derivation')
    return ','.join(out)


def select(run_paths, output):
    output=Path(output)
    if output.exists(): raise FileExistsError(output)
    trials={}; reference=None
    for name in run_paths:
        run=Path(name).resolve(); m=read_json(run/'manifest.json'); r=read_json(run/'result.json')
        arguments=m['arguments']; seed=arguments['seed']; fold=arguments['fold']
        if fold not in (0,1,2) or seed not in (0,1,2) or (seed,fold) in trials:
            raise ValueError('Expected unique seeds0/1/2 and folds0/1/2')
        if r['status'] != 'completed' or r['checkpoint_sha256'] != sha256(run/'best.pt'):
            raise ValueError('Candidate is incomplete or weights changed')
        if r['manifest_sha256'] != sha256(run/'manifest.json') or m['sources'] != sources():
            raise ValueError('Candidate manifest/source provenance differs')
        common={'settings':m['settings'],'development_stages':arguments['stages'],
                'training_sha256':m['training_sha256'],'sources':m['sources'],
                'fit_arguments':{key:arguments[key] for key in FIT_ARGUMENTS}}
        if reference is None: reference=common
        if common != reference: raise ValueError('Mixed experiment recipes are not comparable')
        report=read_json(run/'validation_report.json')
        audit=audit_saved_predictions(run/'fitting.npz',run/'validation.npz',
                    run/'validation_predictions.npz',m['settings'],report['trace'])
        if not audit['integrity_passed']: raise ValueError('Independent candidate audit failed: '+str(audit['issues']))
        if audit['passed'] != report['passed'] or abs(quality(audit)-report['score']) > 1e-10:
            raise ValueError('Recorded validation does not match independent raw-array metrics')
        log_verification=verify_training_log(run/'training.jsonl',m,r,report,audit)
        trials[seed,fold]={'run':str(run),'fold':fold,'seed':seed,'passed':audit['passed'],
                           'score':quality(audit),'best_update':r['best_update'],
                           'training_log_verification':log_verification,
                           'hashes':{filename:sha256(run/filename) for filename in HASH_FILES}}
    if set(trials) != {(seed,fold) for seed in (0,1,2) for fold in (0,1,2)}:
        raise ValueError('All nine seed/fold trials are required')
    candidates=[]
    for seed in (0,1,2):
        rows=[trials[seed,fold] for fold in (0,1,2)]
        candidates.append({'seed':seed,'passed':all(r['passed'] for r in rows),
                           'worst_score':max(r['score'] for r in rows),
                           'mean_score':sum(r['score'] for r in rows)/3})
    eligible=[r for r in candidates if r['passed']]
    result={'schema_version':1,'created_at':timestamp(),'passed':bool(eligible),
            'candidates':candidates,'all_trials':list(trials.values()),
            'selection_helper_sha256':sha256(__file__),
            'official_test_used_for_selection':False,
            'prior_test_use':'Official test previously inspected; future test is a reused benchmark.',**reference}
    if eligible:
        winner=min(eligible,key=lambda r:(r['worst_score'],r['mean_score'],r['seed']))
        seed=winner['seed']; selected=[trials[seed,fold] for fold in (0,1,2)]
        budget=int(statistics.median(r['best_update'] for r in selected))
        result.update(selected_seed=seed,cv_folds=selected,fixed_updates=budget,
                      fixed_update_rule='median_selected_seed_cv_best_update',
                      stages=truncate_stages(reference['development_stages'],budget))
    write_json(output,result)
    print(json.dumps(result,indent=2))
    return result['passed']


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--runs',nargs='+',required=True)
    parser.add_argument('--output',required=True)
    args=parser.parse_args()
    return 0 if select(args.runs,args.output) else 1


if __name__=='__main__': raise SystemExit(main())
