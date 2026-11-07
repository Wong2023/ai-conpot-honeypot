"""Preserve a user-stopped study and audit only fully completed predictions."""
import copy
from pathlib import Path
import shutil
import numerical_suite as s

ROOT=Path(__file__).resolve().parent
FIRST=ROOT/'numerical-checks-01'
SECOND=ROOT/'numerical-checks-02-paged'
DEST=ROOT/'nf4-user-stopped-results'

def main():
    s.verify_sources(FIRST);s.verify_sources(SECOND)
    assert s.load(SECOND/'user-stop-result.json')['worker_exit_observed']
    progress=s.load(SECOND/'progress.json')
    records=s.load(SECOND/'records.json')
    partial=s.load(SECOND/'attempts'/f"{len(records)+1:03}.json")
    assert partial['state']=='started' and partial['id']==progress['case']
    assert progress['attempt']==len(records)+1
    samples=[s.load_line(line) for line in []]  # Filled below without importing model libraries.
    import json
    with (SECOND/'resources.jsonl').open() as f:
        for line in f:
            if line.strip():samples.append(json.loads(line))
    resource={'minimum_available_ram_bytes':min(x['available_bytes'] for x in samples),
              'peak_process_rss_bytes':max(x['process_rss_bytes'] for x in samples),
              'user_stop':True,'samples':len(samples)}
    s.dump(SECOND/'resource_summary.json',resource)
    stop={'ordinary_rollout':{'reason':'User requested switching from NF4 to a separate GGUF study; unfinished response excluded from numerical counts',
          'at':partial['id'],'attempted':len(records)+1,'completed':len(records),'planned':22}}
    s.summary(SECOND,records,s.load(SECOND/'cases.json'),'user_stopped',stop)
    s.dump(SECOND/'status.json',{'state':'user_stopped','completed_calls':len(records),'partial_attempt':partial['number'],'sequence_stops':stop})
    s.dump(SECOND/'interrupted-progress.json',progress)
    DEST.mkdir(exist_ok=False);(DEST/'attempts').mkdir()
    chosen=[(FIRST,r) for r in s.load(FIRST/'records.json') if r['stage']=='independent']+[(SECOND,r) for r in records]
    combined=[]
    for n,(source,original) in enumerate(chosen,1):
        r=copy.deepcopy(original)
        p=source/'attempts'/f"{original['number']:03}.json"
        assert s.load(p)==original
        r['number']=n;r['provenance']={'primary_run':source.name,'primary_number':original['number'],'primary_record_sha256':s.sha(p)}
        combined.append(r);s.dump(DEST/'attempts'/f'{n:03}.json',r)
    s.dump(DEST/'records.json',combined)
    plan=s.load(FIRST/'cases.json');s.dump(DEST/'cases.json',plan)
    settings=s.load(FIRST/'settings.json')
    settings['user_stop']='Requested switch to separately downloaded GGUF; completed NF4 predictions preserved without replacement'
    s.dump(DEST/'settings.json',settings)
    s.summary(DEST,combined,plan,'user_stopped',stop)
    s.dump(DEST/'status.json',{'state':'user_stopped','completed_calls':len(combined)})
    s.dump(DEST/'interrupted-attempts.json',{'original_resource_stop':[r for r in s.load(FIRST/'records.json') if r['stage']!='independent'],
           'user_stop_partial_attempt':partial,'last_progress':progress,'reason':s.load(SECOND/'user-stop-result.json')})
    first_resource=s.load(FIRST/'resource_summary.json')
    s.dump(DEST/'resource_summary.json',{
        'minimum_available_ram_bytes':min(first_resource['minimum_available_ram_bytes'],resource['minimum_available_ram_bytes']),
        'peak_process_rss_bytes':max(first_resource['peak_process_rss_bytes'],resource['peak_process_rss_bytes']),
        'runs':[{'run':FIRST.name,**first_resource},{'run':SECOND.name,**resource}]})
    for name in ['reference-valve-check.json','repeatability.json']:
        shutil.copy2(FIRST/name,DEST/name)
    paths=s.frozen_paths()+[Path(__file__),FIRST/'sources.json',SECOND/'sources.json',FIRST/'records.json',SECOND/'records.json',SECOND/'interrupted-progress.json',SECOND/'user-stop-result.json']+list(DEST.glob('*.json'))
    s.dump(DEST/'sources.json',{str(p.resolve()):s.sha(p) for p in paths})
    s.audit(DEST)
    print('NF4_USER_STOP_PRESERVED',len(combined),'completed; original resource partial and user-stop partial kept separately')

if __name__=='__main__':main()
