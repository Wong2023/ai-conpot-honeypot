"""Independent streaming raw-command audit; never reads reserved recording4.

Unlike the pandas readiness auditor this uses csv and bounded counters. It does
not assess dwell, tokenization, causal effects, or training readiness by itself.
"""
import argparse
import csv
import hashlib
import json
import math
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SOURCES = ROOT / 'data/hai-p1/sources'
COMMIT = '2a814cebc9a66b06c9e5cd545e2d72e65d383737'
BOOLEAN = ('DM-PP01A-D','DM-PP01B-D','DM-PP02-D','DM-PP04-D','DM-HT01-D',
           'DM-SOL01-D','DM-SOL02-D','DM-SOL03-D','DM-SOL04-D')
ANALOG = ('DM-FCV01-D','DM-FCV02-D','DM-FCV03-D','DM-LCV01-D',
          'DM-PCV01-D','DM-PCV02-D','DM-PP04-AO')

def sha256(path):
    h = hashlib.sha256()
    with path.open('rb') as f:
        for chunk in iter(lambda: f.read(1024*1024), b''):
            h.update(chunk)
    return h.hexdigest()

def check(number, manifest):
    if number not in (1,2,3):
        raise ValueError('Reserved/attack recording access refused')
    relative = f'haiend-23.05/end-train{number}.csv'
    records = [r for r in manifest['files'] if r['path'] == relative]
    if len(records) != 1:
        raise ValueError('Exactly one verified source entry required: ' + relative)
    item = records[0]
    path = SOURCES / relative
    digest = sha256(path)
    if not (manifest['commit'] == COMMIT and item['lfs_verified'] is True
            and digest == item['sha256'] == item['lfs_sha256']
            and path.stat().st_size == item['size'] == item['lfs_size']):
        raise ValueError('Source integrity mismatch: ' + relative)
    stats = {tag:{'minimum':None,'maximum':None,'invalid_rows':0,
        'up':0,'down':0,'unchanged':0,'valid_adjacent_pairs':0,
        'distinct_counts':{} if tag in BOOLEAN else None,
        'distinct_overflow':False} for tag in BOOLEAN + ANALOG}
    previous = {}; previous_time = None
    joint_states = {}
    pair_stats = [(a,b,{'first':a,'second':b,'valid_rows':0,
        'equal_rows':0,'different_rows':0,'valid_adjacent_pairs':0,
        'both_changed':0,'first_only_changed':0,'second_only_changed':0,
        'neither_changed':0,'same_direction_changes':0,'opposite_direction_changes':0})
        for i,a in enumerate(BOOLEAN) for b in BOOLEAN[i+1:]]
    rows = bad_time = nonunit_intervals = 0
    with path.open('r',encoding='utf-8-sig',newline='') as f:
        reader = csv.DictReader(f)
        if len(reader.fieldnames) != len(set(reader.fieldnames)):
            raise ValueError('Duplicate column names')
        missing = set(stats) - set(reader.fieldnames)
        if missing:
            raise ValueError('Required commands missing: '+str(sorted(missing)))
        time_column = reader.fieldnames[0]
        for row in reader:
            rows += 1
            try:
                now = datetime.strptime(row[time_column], '%Y-%m-%d %H:%M:%S')
            except (ValueError,TypeError):
                now = None; bad_time += 1
            consecutive = now is not None and previous_time is not None and (now-previous_time).total_seconds() == 1
            if rows > 1 and not consecutive:
                nonunit_intervals += 1
            bool_values = {}; bool_changes = {}
            for tag,stat in stats.items():
                try:
                    value = float(row[tag])
                except (ValueError,TypeError):
                    value = float('nan')
                finite = math.isfinite(value)
                if finite:
                    stat['minimum'] = value if stat['minimum'] is None else min(stat['minimum'],value)
                    stat['maximum'] = value if stat['maximum'] is None else max(stat['maximum'],value)
                valid = finite and (value in (0,1) if tag in BOOLEAN else 0 <= value <= 100)
                if not valid:
                    stat['invalid_rows'] += 1
                if tag in BOOLEAN:
                    key = repr(value)
                    if key in stat['distinct_counts']:
                        stat['distinct_counts'][key] += 1
                    elif len(stat['distinct_counts']) < 128:
                        stat['distinct_counts'][key] = 1
                    else:
                        stat['distinct_overflow'] = True
                old = previous.get(tag)
                if consecutive and valid and old is not None:
                    stat['valid_adjacent_pairs'] += 1
                    direction = 'up' if value > old else ('down' if value < old else 'unchanged')
                    stat[direction] += 1
                if tag in BOOLEAN and valid:
                    bool_values[tag] = int(value)
                    if consecutive and old is not None:
                        bool_changes[tag] = int(value-old)
                previous[tag] = value if valid else None
            if len(bool_values) == len(BOOLEAN):
                state = ','.join(str(bool_values[tag]) for tag in BOOLEAN)
                joint_states[state] = joint_states.get(state,0)+1
            for first,second,pair in pair_stats:
                if first in bool_values and second in bool_values:
                    pair['valid_rows'] += 1
                    key = 'equal_rows' if bool_values[first] == bool_values[second] else 'different_rows'
                    pair[key] += 1
                if first in bool_changes and second in bool_changes:
                    a,b = bool_changes[first],bool_changes[second]
                    pair['valid_adjacent_pairs'] += 1
                    if a and b:
                        pair['both_changed'] += 1
                        pair['same_direction_changes' if a == b else 'opposite_direction_changes'] += 1
                    elif a:
                        pair['first_only_changed'] += 1
                    elif b:
                        pair['second_only_changed'] += 1
                    else:
                        pair['neither_changed'] += 1
            previous_time = now
    return {'recording':number,'path':relative,'sha256':digest,'size':path.stat().st_size,
            'rows':rows,'invalid_timestamps':bad_time,'nonunit_intervals':nonunit_intervals,
            'commands':stats,
            'joint_boolean_states':{'tag_order':BOOLEAN,'counts':joint_states,
                'definition':'Exact 0/1 states for rows with all nine Boolean commands valid.'},
            'boolean_pair_diagnostics':[item[2] for item in pair_stats]}

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--recordings',type=int,nargs='+',choices=(1,2,3),default=[1,2,3])
    parser.add_argument('--stdout-only',action='store_true')
    args = parser.parse_args()
    if len(args.recordings) != len(set(args.recordings)):
        raise ValueError('Duplicate recording selection')
    source_path = SOURCES/'source-manifest.json'
    source_bytes = source_path.read_bytes()
    manifest = json.loads(source_bytes)
    result = {'created_utc':datetime.now(timezone.utc).isoformat(),'dataset_commit':COMMIT,
              'checker_sha256':sha256(Path(__file__)),'source_manifest_sha256':hashlib.sha256(source_bytes).hexdigest(),
              'source_manifest_completed_utc_at_read':manifest.get('completed_utc'),
              'method':'Independent stdlib CSV pass; finite/instrument-valid commands, 1s adjacent comparisons; explicit %Y-%m-%d %H:%M:%S parsing accepts source unpadded hours; no rounding or thresholding.',
              'pair_diagnostic_note':'Descriptive agreement/coincident-change counts only; not a pass gate or proof of independently identifiable effects.',
              'recording4_values_accessed':False,'recordings':[check(n,manifest) for n in args.recordings]}
    if not args.stdout_only:
        if sorted(args.recordings) != [1,2,3]:
            raise ValueError('Final evidence requires all three audit recordings')
        output = ROOT/'data/hai-p1/audit-20261030/independent-check.json'
        with output.open('x',encoding='utf-8') as f:
            json.dump(result,f,indent=2,allow_nan=False); f.write('\n')
    print(json.dumps(result,indent=2,allow_nan=False))

if __name__ == '__main__':
    main()
