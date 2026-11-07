"""Read-only HAI representation audit; writes one report, never a training corpus.

Sampling and the representative formats below are defined before reading values.
Only fitting recordings 1/2 and development recording 3 may be opened. The exact
saved tokenizer is reused without model execution or network access.
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import pandas as pd
from tokenizers import Tokenizer

from qualification.hai_p1.manifest import (
    COMMANDS, DATASET_COMMIT, FORECAST_OFFSETS_SECONDS, GENERATED_FIELDS,
    MANIFEST_VERSION,
)

ROOT = Path(__file__).resolve().parents[2]
TOKENIZER_RELATIVE = 'qualification/evidence/prompt-study-02/tokenizer.json'
TOKENIZER_SHA256 = '6b9e4e7fb171f92fd137b777cc2714bf87d11576700a1dcd7a399e7bbe39537b'
VERSION = 'hai-p1-representation-audit-v1'
SAMPLER = {
    'recordings': [1, 2, 3],
    'partitions': {'fitting': [1, 2], 'development': [3]},
    'anchor_start_seconds_from_recording_start': 180,
    'anchor_spacing_seconds': 1800,
    'history_seconds': 180,
    'future_seconds': 180,
    'required_window_cadence_seconds': 1,
    'required_window_rows': 361,
    'history_offsets_seconds': list(range(-180, 1, 10)),
    'future_offsets_seconds': list(FORECAST_OFFSETS_SECONDS),
    'maximum_command_event_timestamps_per_request': 64,
    'event_definition': 'Any command difference after rounding to manifest precision; one timestamp event contains all changed field-index/value pairs.',
    'overflow_policy': 'Count full untruncated payload for diagnosis, but reject requests above the event cap.',
    'no_reselection': 'Use all scheduled anchors with complete temporal extent; flag gaps/duplicates/invalid values, never replace them with easier anchors.',
}
SYSTEM = (
    'Predict the future measurements and actuator feedback of the HAI-derived '
    'water/heat-transfer plant. Use only supplied history, accepted commands, '
    'command events and future-command condition. Field orders and units are '
    'fixed by the provided schema. History rows contain relative seconds, then '
    'values in state order, and optionally commands in command order. Command '
    'events contain relative seconds and changed command-index/value pairs. '
    'Commands are application-owned: never output or alter them. Preserve the '
    'exact anchor in the application; output future rows only at the requested '
    'offsets. Return only JSON with version, request_id and rows. Each row has '
    'relative seconds followed by state values. Do not invent evidence or '
    'include commentary.'
)


def digest(path: Path) -> str:
    result = hashlib.sha256()
    with path.open('rb') as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b''):
            result.update(block)
    return result.hexdigest()


def compact(value) -> str:
    return json.dumps(value, separators=(',', ':'), ensure_ascii=True, allow_nan=False)


def decimals(field) -> int:
    return 0 if field.value_type == 'bool' else int(round(-np.log10(field.precision)))


def numbers(row, fields):
    return [int(value) if field.value_type == 'bool' else float(value)
            for value, field in zip(row, fields)]


def events(commands, start, stop):
    output = []
    for index in range(start, stop):
        changed = np.flatnonzero(commands[index] != commands[index - 1])
        if changed.size:
            output.append([int(index - 180), [
                [int(col), numbers([commands[index, col]], [COMMANDS[col]])[0]]
                for col in changed]])
    return output


def representative_chat(system, user, assistant=None):
    # A declared Llama-style wrapper, not a claim that the historical author
    # template has been reverified. Special-token counts use the pinned tokenizer.
    out = '<|begin_of_text|><|start_header_id|>system<|end_header_id|>\n\n'
    out += system + '<|eot_id|><|start_header_id|>user<|end_header_id|>\n\n'
    out += compact(user) + '<|eot_id|><|start_header_id|>assistant<|end_header_id|>\n\n'
    if assistant is not None:
        out += compact(assistant) + '<|eot_id|>'
    return out


def distribution(values):
    a = np.asarray(values, dtype=float)
    return None if a.size == 0 else {
        'count': int(a.size), 'min': float(a.min()), 'median': float(np.median(a)),
        'p95': float(np.quantile(a, .95)), 'max': float(a.max()),
    }


def report_recording(number, sources, tokenizer):
    relative = f'haiend-23.05/end-train{number}.csv'
    source = next(x for x in sources['files'] if x['path'] == relative)
    path = ROOT / 'data/hai-p1/sources' / relative
    actual = digest(path)
    if not (source['lfs_verified'] and actual == source['sha256'] == source['lfs_sha256']
            and path.stat().st_size == source['size'] == source['lfs_size']):
        raise ValueError('Source integrity failure: ' + relative)
    with path.open(encoding='utf-8-sig', newline='') as stream:
        header = next(csv.reader(stream))
    time_column = header[0]
    fields = list(GENERATED_FIELDS) + list(COMMANDS)
    tags = [f.tag for f in fields]
    missing = [tag for tag in tags if tag not in header]
    result = {'recording': number, 'partition': 'development' if number == 3 else 'fitting',
              'path': relative, 'sha256': actual, 'missing_fields': missing}
    if missing:
        result['status'] = 'unavailable_required_columns'
        return result
    frame = pd.read_csv(path, usecols=[time_column] + tags, low_memory=False)
    times = pd.to_datetime(frame.pop(time_column), errors='coerce')
    timestamp_ns = times.astype('int64').to_numpy()
    array = frame[tags].apply(pd.to_numeric, errors='coerce').to_numpy(dtype=float)
    del frame
    field_stats = {}
    valid = np.isfinite(array)
    in_instrument_range = np.ones(array.shape[0], dtype=bool)
    for col, field in enumerate(fields):
        values = array[:, col]
        finite = np.isfinite(values)
        if field.value_type == 'bool':
            accepted = finite & np.isin(values, [0, 1])
            quantized = values.copy()
        else:
            accepted = finite
            quantized = np.round(values, decimals(field))
            # JSON numerical values need not retain trailing zeroes; precision is
            # numerical resolution, not a requirement for a fixed-width string.
            quantized[quantized == 0] = 0.0
        in_instrument_range &= finite & (values >= field.minimum) & (values <= field.maximum)
        errors = np.abs(values[finite] - quantized[finite])
        field_stats[field.tag] = {
            'unit': field.unit, 'precision': field.precision,
            'rows': int(values.size), 'finite_rows': int(finite.sum()),
            'invalid_boolean_rows': int((finite & ~accepted).sum()),
            'mean_absolute_rounding_error': float(errors.mean()) if errors.size else None,
            'max_absolute_rounding_error': float(errors.max()) if errors.size else None,
            'rmse_rounding_error': float(np.sqrt(np.mean(errors ** 2))) if errors.size else None,
            'instrument_range_violations': int((finite & ((values < field.minimum) | (values > field.maximum))).sum()),
            'rounding_applied_only': True,
        }
        valid[:, col] = accepted
        array[:, col] = quantized
    del values, quantized
    result['field_representation_error'] = field_stats
    result['rows'] = int(len(times))
    result['invalid_timestamps'] = int(times.isna().sum())
    result['duplicate_timestamps'] = int(times.duplicated().sum())
    result['start'] = str(times.iloc[0])
    result['end'] = str(times.iloc[-1])
    result['samples'] = []
    if times.isna().any() or len(times) < 361 or np.any(np.diff(timestamp_ns) < 0):
        result['status'] = 'invalid_time_axis'
        return result
    schema = {
        'manifest': MANIFEST_VERSION,
        'state_order': [[f.tag, f.unit] for f in GENERATED_FIELDS],
        'command_order': [[f.tag, f.unit] for f in COMMANDS],
        'future_offsets_seconds': list(FORECAST_OFFSETS_SECONDS),
        'precision': {f.tag: f.precision for f in fields},
    }
    start, end = timestamp_ns[0], timestamp_ns[-1]
    second = 1000000000
    for anchor in range(int(start + 180 * second), int(end - 180 * second) + 1,
                        SAMPLER['anchor_spacing_seconds'] * second):
        left = np.searchsorted(timestamp_ns, anchor - 180 * second, side='left')
        right = np.searchsorted(timestamp_ns, anchor + 180 * second, side='right')
        ts = timestamp_ns[left:right]
        sample = {'anchor': str(pd.Timestamp(anchor)), 'status': 'checked', 'formats': {}}
        result['samples'].append(sample)
        if ts.size != 361 or not np.array_equal(ts, anchor + np.arange(-180, 181) * second):
            sample['status'] = 'rejected_noncontiguous_window'
            continue
        sample['instrument_range_valid'] = bool(in_instrument_range[left:right].all())
        sample['rows_with_instrument_range_violations'] = int((~in_instrument_range[left:right]).sum())
        if not valid[left:right].all():
            sample['status'] = 'rejected_nonfinite_or_invalid_boolean'
            continue
        block = array[left:right]
        states = block[:, :len(GENERATED_FIELDS)]
        commands = block[:, len(GENERATED_FIELDS):]
        past_events = events(commands, 1, 181)
        future_events = events(commands, 181, 361)
        sample['past_event_timestamps'] = len(past_events)
        sample['future_event_timestamps'] = len(future_events)
        sample['future_commands_held_at_serialized_precision'] = not future_events
        request_id = f'audit-r{number}-t{int((anchor - start) // second)}'
        target = {'version': VERSION, 'request_id': request_id, 'rows': [
            [int(offset)] + numbers(states[180 + offset], GENERATED_FIELDS)
            for offset in FORECAST_OFFSETS_SECONDS]}
        target_text = compact(target) + '<|eot_id|>'
        target_count = len(tokenizer.encode(target_text, add_special_tokens=False).ids)
        for history_mode in ('repeated_commands', 'event_compressed_commands'):
            history = []
            for index in range(0, 181, 10):
                row = [index - 180] + numbers(states[index], GENERATED_FIELDS)
                if history_mode == 'repeated_commands':
                    row += numbers(commands[index], COMMANDS)
                history.append(row)
            for future_mode in ('recorded_future_commands', 'held_current_commands'):
                body = {'version': VERSION, 'request_id': request_id, 'schema': schema,
                        'history_encoding': history_mode, 'history': history,
                        'current_commands': numbers(commands[180], COMMANDS),
                        'past_command_events': past_events, 'future_condition': future_mode}
                if history_mode == 'event_compressed_commands':
                    body['history_initial_commands'] = numbers(commands[0], COMMANDS)
                event_count = len(past_events)
                if future_mode == 'recorded_future_commands':
                    body['future_command_events'] = future_events
                    event_count += len(future_events)
                prompt = representative_chat(SYSTEM, body)
                input_count = len(tokenizer.encode(prompt, add_special_tokens=False).ids)
                # Combined tokenization is counted directly as well, so a BPE
                # boundary difference cannot silently change the context result.
                combined = representative_chat(SYSTEM, body, target)
                total_count = len(tokenizer.encode(combined, add_special_tokens=False).ids)
                key = history_mode + '__' + future_mode
                sample['formats'][key] = {
                    'input_tokens': input_count, 'output_tokens': target_count,
                    'full_input_output_tokens': total_count,
                    'input_plus_1536_output_cap': input_count + 1536,
                    'fits_4096_with_actual_completion': total_count <= 4096 and target_count <= 1536,
                    'fits_4096_with_full_output_cap': input_count + 1536 <= 4096,
                    'command_event_count': event_count,
                    'event_bound_pass': event_count <= 64,
                    'recorded_target_matches_future_command_condition': future_mode == 'recorded_future_commands' or not future_events,
                    'prompt_sha256': hashlib.sha256(prompt.encode()).hexdigest(),
                    'target_sha256': hashlib.sha256(target_text.encode()).hexdigest(),
                }
    result['sampled_windows_with_instrument_range_violations'] = sum(not x.get('instrument_range_valid', True) for x in result['samples'])
    result['status'] = 'audited'
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', default='data/hai-p1/audit-20261030/representation.json')
    args = parser.parse_args()
    destination = ROOT / args.output
    if destination.exists():
        raise FileExistsError('Preserve existing evidence: ' + str(destination))
    source_path = ROOT / 'data/hai-p1/sources/source-manifest.json'
    sources = json.loads(source_path.read_text(encoding='utf-8-sig'))
    if sources['commit'] != DATASET_COMMIT or not sources.get('completed_utc'):
        raise ValueError('Require completed pinned source acquisition')
    tokenizer_path = ROOT / TOKENIZER_RELATIVE
    if digest(tokenizer_path) != TOKENIZER_SHA256:
        raise ValueError('Pinned tokenizer hash mismatch')
    tokenizer = Tokenizer.from_file(str(tokenizer_path))
    report = {
        'version': VERSION, 'created_utc': datetime.now(timezone.utc).isoformat(),
        'sampler': SAMPLER, 'source_manifest_sha256': digest(source_path),
        'script_sha256': digest(Path(__file__)),
        'manifest_sha256': digest(ROOT / 'qualification/hai_p1/manifest.py'),
        'tokenizer': {'path': TOKENIZER_RELATIVE, 'sha256': TOKENIZER_SHA256},
        'limits': {'total_context_tokens': 4096, 'output_tokens': 1536},
        'instruction': SYSTEM,
        'chat_wrapper': 'Declared Llama-style BOS/system/user/assistant headers and EOT; historical author template not reverified.',
        'precision_method': 'Nearest decimal resolution from manifest via numpy.round, ties-to-even, then compact JSON numbers; no clipping or invented measurements.',
        'scope': 'Representation audit only; no training examples, no model execution, no evidence of predictive fidelity.',
        'recording4_values_accessed': False,
        'limitations': [
            'Scheduled samples may miss worst-case episodes; passing sampled budgets does not prove all examples fit.',
            'Held-command outputs are valid recorded supervision only when all future commands remain constant at serialized precision.',
            'Bounded-event overflow is rejected, never truncated. Exact serialized changes include analogue jitter.',
            'Additional auxiliary drivers, prompt instructions or metadata can enlarge the final contract.',
            'Fitting/development data only; 1024 process examples are not established sufficient coverage.',
            'Serialization/condition check counts exclude instrument-range and causal-coverage approval; they are not counts of valid training examples.',
            'Both actual-completion fit and full1536-output-reservation fit are reported; production context semantics must be explicit.',
        ], 'recordings': [],
    }
    for number in (1, 2, 3):
        print('AUDITING_RECORDING', number, flush=True)
        report['recordings'].append(report_recording(number, sources, tokenizer))
    formats = {}
    for recording in report['recordings']:
        for sample in recording.get('samples', []):
            for key, values in sample['formats'].items():
                formats.setdefault(key, []).append(values)
    report['format_summary'] = {}
    for key, rows in formats.items():
        report['format_summary'][key] = {
            'samples': len(rows),
            'input_tokens': distribution([x['input_tokens'] for x in rows]),
            'output_tokens': distribution([x['output_tokens'] for x in rows]),
            'full_input_output_tokens': distribution([x['full_input_output_tokens'] for x in rows]),
            'actual_completion_fit_count': sum(x['fits_4096_with_actual_completion'] for x in rows),
            'full_output_reservation_fit_count': sum(x['fits_4096_with_full_output_cap'] for x in rows),
            'event_bound_pass_count': sum(x['event_bound_pass'] for x in rows),
            'recorded_condition_match_count': sum(x['recorded_target_matches_future_command_condition'] for x in rows),
            'serialization_and_condition_checks_actual_completion_count': sum(x['fits_4096_with_actual_completion'] and x['event_bound_pass'] and x['recorded_target_matches_future_command_condition'] for x in rows),
            'serialization_and_condition_checks_full_output_reservation_count': sum(x['fits_4096_with_full_output_cap'] and x['output_tokens'] <= 1536 and x['event_bound_pass'] and x['recorded_target_matches_future_command_condition'] for x in rows),
        }
    destination.parent.mkdir(parents=True, exist_ok=True)
    with destination.open('x', encoding='utf-8') as stream:
        json.dump(report, stream, indent=2, allow_nan=False)
        stream.write('\n')
    print(json.dumps({'report': str(destination), 'sha256': digest(destination),
                      'summary': report['format_summary']}, indent=2))


if __name__ == '__main__':
    main()
