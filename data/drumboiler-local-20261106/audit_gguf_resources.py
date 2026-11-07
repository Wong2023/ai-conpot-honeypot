"""Audit resource-policy evidence separately from frozen numerical scoring."""
from pathlib import Path
import json
import shutil
import statistics
import numerical_suite as s

ROOT=Path(__file__).resolve().parent
directory=ROOT/'numerical-checks-gguf-01'

def main():
    assert s.load(directory/'status.json')['state']=='completed'
    assert s.load(directory/'audit.json')['verified']
    policy=s.load(directory/'native-residency-amendment.json')
    assert policy['source_sha256']==s.sha(ROOT/'limit_native_residency.py')
    assert all(policy[k] is False for k in ['global_settings_changed','other_applications_changed','weights_changed','precision_changed','prompts_changed','numerical_gates_changed'])
    samples=[json.loads(x) for x in (directory/'resources.jsonl').read_text().splitlines() if x]
    after=[x for x in samples if x['time']>=policy['time']+3]
    records=s.load(directory/'records.json')
    assert not any(r['outcome'].get('resource_stop') for r in records)
    old=s.load(ROOT/'numerical-checks-01/sources.json');new=s.load(directory/'sources.json')
    for name in ['validation.csv','validation.jsonl']:
        path=str((s.HANDOFF/name).resolve());assert old[path]==new[path]
    shutil.copy2(ROOT/'numerical-checks-01/reference-valve-check.json',directory/'reference-valve-check.json')
    delays=[r['outcome']['generation_seconds'] for r in records]
    result={'verified':True,'numerical_sources_verified_by_primary_audit':True,'resource_amendment_source_verified':True,
            'completed_generation_attempts':len(records),'resource_stopped_predictions':0,
            'minimum_available_after_cap_settled_bytes':min(x['available_bytes'] for x in after),
            'peak_evaluator_plus_native_rss_after_cap_settled_bytes':max(x['process_rss_bytes'] for x in after),
            'median_generation_seconds':statistics.median(delays),'total_generation_seconds':sum(delays),
            'minimum_generation_seconds':min(delays),'maximum_generation_seconds':max(delays),
            'same_input_cap_parity':s.load(directory/'resident-cap-parity.json'),
            'native_cap_bytes':policy['native_resident_cap_bytes'],
            'scope':'Numerical precision/settings unchanged; process-local resident-page scheduling only'}
    s.dump(directory/'resource-policy-audit.json',result)
    print(json.dumps(result,indent=2))

if __name__=='__main__':main()
