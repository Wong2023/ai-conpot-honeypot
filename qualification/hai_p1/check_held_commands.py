"""Command-only held-window diagnostic; no sensor columns or recording 4 values.

Reuses the reviewed readiness helpers. This isolates the sensor-validity filter;
it is not a second independently implemented held-window algorithm or new gate.
"""
import csv
import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import pandas as pd

from .audit import (EXPECTED_POLICY_SHA256, context_valid, field_valid, held_masks,
                    nonoverlap_indices, quantize, sha256, timestamp)
from .manifest import COMMANDS, DATASET_COMMIT

ROOT = Path(__file__).resolve().parents[2]
SOURCES = ROOT / 'data/hai-p1/sources'
OUTPUT = ROOT / 'data/hai-p1/audit-20261030/held-command-diagnostic.json'


def longest_fixed_run(times, values, row_valid):
    """Maximum last-minus-first duration, split at invalid rows and nonunit time."""
    if not len(times) or not row_valid.any():
        return {'duration_seconds': None, 'rows': 0}
    same = row_valid[1:] & row_valid[:-1] & (np.diff(times) == 1)
    for field in COMMANDS:
        rounded = quantize(values[field.tag], field.precision)
        same &= rounded[1:] == rounded[:-1]
    starts = np.flatnonzero(row_valid & np.r_[True, ~same])
    ends = np.flatnonzero(row_valid & np.r_[~same, True])
    durations = times[ends] - times[starts]
    selected = int(np.argmax(durations))
    left, right = int(starts[selected]), int(ends[selected])
    return {'duration_seconds': int(durations[selected]), 'rows': right-left+1,
            'start': timestamp(times[left]), 'end': timestamp(times[right]),
            'definition': 'All 16 commands unchanged after decimal quantization; valid commands and exact 1s cadence; no history requirement for this descriptive longest run.'}


def check_recording(number, source_manifest, policy):
    if number not in (1, 2, 3):
        raise ValueError('Only audit recordings 1-3 may be parsed')
    relative = f'haiend-23.05/end-train{number}.csv'
    inventory = [item for item in source_manifest['files'] if item['path'] == relative]
    if len(inventory) != 1:
        raise ValueError('Require one verified source record: ' + relative)
    item = inventory[0]
    path = SOURCES / relative
    digest = sha256(path)
    if not (item['lfs_verified'] is True and digest == item['sha256'] == item['lfs_sha256']
            and path.stat().st_size == item['size'] == item['lfs_size']):
        raise ValueError('Source integrity failure: ' + relative)
    with path.open(encoding='utf-8-sig', newline='') as stream:
        header = next(csv.reader(stream))
    if len(header) != len(set(header)):
        raise ValueError('Duplicate column names')
    time_column = header[0]
    if time_column.lower() not in ('time', 'timestamp', 'datetime'):
        raise ValueError('Unknown timestamp column')
    requested = [time_column] + [field.tag for field in COMMANDS]
    if not set(requested).issubset(header):
        raise ValueError('Missing command columns')
    # Only timestamp and 16 command columns are decoded into the DataFrame.
    frame = pd.read_csv(path, usecols=requested, low_memory=False)
    parsed_time = pd.to_datetime(frame.pop(time_column), errors='coerce')
    times = parsed_time.to_numpy(dtype='datetime64[s]').astype(np.int64)
    invalid_times = int(parsed_time.isna().sum())
    del parsed_time
    values = {field.tag: pd.to_numeric(frame[field.tag], errors='coerce').to_numpy(dtype=float)
              for field in COMMANDS}
    del frame
    row_valid = times != np.iinfo(np.int64).min
    invalid_commands = {}
    for field in COMMANDS:
        good = field_valid(values[field.tag], field)
        invalid_commands[field.tag] = int((~good).sum())
        row_valid &= good
    eligible = context_valid(times, row_valid, history=180, future=180)
    exact, approximate = eligible.copy(), eligible.copy()
    per_command = {}
    for field in COMMANDS:
        field_exact, field_approximate = held_masks(
            values, (field,), eligible, policy['held_commands']['approximate_diagnostic_only'], horizon=180)
        per_command[field.tag] = {'exact_candidate_anchors': int(field_exact.sum()),
                                 'approximate_candidate_anchors': int(field_approximate.sum())}
        exact &= field_exact
        approximate &= field_approximate
    masks = {'exact': exact, 'approximate_diagnostic_only': approximate}
    held = {}
    for name, mask in masks.items():
        anchors = nonoverlap_indices(mask, history=180, future=180)
        held[name] = {'candidate_anchors': int(mask.sum()), 'nonoverlapping_windows': len(anchors),
                      'selected_anchor_timestamps': [timestamp(times[i]) for i in anchors]}
    return {'recording': number, 'path': relative, 'sha256': digest, 'size': path.stat().st_size,
            'rows': len(times), 'invalid_timestamps': invalid_times,
            'nonunit_intervals': int((np.diff(times) != 1).sum()),
            'invalid_command_rows_by_tag': invalid_commands,
            'eligible_180s_history_future_anchors_without_sensor_filter': int(eligible.sum()),
            'held_commands_without_sensor_filter': held,
            'per_command_held_counts_without_sensor_filter': per_command,
            'longest_joint_exactly_fixed_run': longest_fixed_run(times, values, row_valid)}


def validate_longest_run_helper():
    values = {field.tag: np.zeros(5) for field in COMMANDS}
    result = longest_fixed_run(np.arange(5), values, np.ones(5, dtype=bool))
    assert result['duration_seconds'] == 4 and result['rows'] == 5
    result = longest_fixed_run(np.array([0,1,5,6,7]), values, np.ones(5, dtype=bool))
    assert result['duration_seconds'] == 2 and result['rows'] == 3
    values[COMMANDS[0].tag][2:] = 1
    result = longest_fixed_run(np.arange(5), values, np.ones(5, dtype=bool))
    assert result['duration_seconds'] == 2 and result['rows'] == 3
    result = longest_fixed_run(np.arange(5), values, np.array([True,True,False,True,True]))
    assert result['duration_seconds'] == 1 and result['rows'] == 2


def main():
    if OUTPUT.exists():
        raise FileExistsError('Preserve existing diagnostic: ' + str(OUTPUT))
    validate_longest_run_helper()
    policy_path = Path(__file__).with_name('readiness-policy.json')
    if sha256(policy_path) != EXPECTED_POLICY_SHA256:
        raise ValueError('Frozen policy hash mismatch')
    policy = json.loads(policy_path.read_text(encoding='utf-8-sig'))
    source_bytes = (SOURCES / 'source-manifest.json').read_bytes()
    manifest = json.loads(source_bytes)
    if manifest['commit'] != DATASET_COMMIT or not manifest.get('completed_utc'):
        raise ValueError('Require complete pinned acquisition')
    report = {'created_utc': datetime.now(timezone.utc).isoformat(),
              'dataset_commit': DATASET_COMMIT, 'script_sha256': sha256(__file__),
              'source_manifest_sha256': hashlib.sha256(source_bytes).hexdigest(),
              'policy_sha256': sha256(policy_path),
              'reused_readiness_helper_sha256': sha256(Path(__file__).with_name('audit.py')),
              'candidate_manifest_sha256': sha256(Path(__file__).with_name('manifest.py')),
              'method': 'Command-only sensitivity check reusing tested readiness helpers; not an independent held-window algorithm. Same 180s history/future cadence, command validity, decimal quantization, and anchored approximate tolerance; no sensor values or sensor-range masks read.',
              'approximate_tolerances': policy['held_commands']['approximate_diagnostic_only'],
              'read_columns': ['Timestamp'] + [field.tag for field in COMMANDS],
              'recording4_values_accessed': False, 'changes_frozen_gate': False,
              'synthetic_longest_run_checks': 4,
              'recordings': [check_recording(n, manifest, policy) for n in (1,2,3)]}
    totals = {name: sum(r['held_commands_without_sensor_filter'][name]['candidate_anchors']
                       for r in report['recordings'])
              for name in ('exact','approximate_diagnostic_only')}
    report['all_recordings_candidate_totals'] = totals
    report['interpretation'] = (
        'No joint held-command anchors exist even without sensor-quality exclusions; the zero held-window result is not caused solely by those exclusions.'
        if not any(totals.values()) else
        'Command-only held anchors exist; compare these counts with the original sensor-valid gate. This diagnostic does not relax that gate.')
    with OUTPUT.open('x', encoding='utf-8') as stream:
        json.dump(report, stream, indent=2, allow_nan=False)
        stream.write('\n')
    print(json.dumps({'output': str(OUTPUT), 'sha256': sha256(OUTPUT), 'totals': totals,
                      'longest_runs': {r['recording']:r['longest_joint_exactly_fixed_run'] for r in report['recordings']}}, indent=2))


if __name__ == '__main__':
    main()
