"""Read-only verification of the completed test's own process identities."""
import json
from pathlib import Path
import psutil

root=Path(__file__).resolve().parent
manual=max((root/'manual-gguf-tests').iterdir(),key=lambda x:x.name)
targets=[root/'numerical-checks-gguf-01/server-process.json',manual/'server-process.json']
results=[]
for path in targets:
    info=json.loads(path.read_text())
    same=False
    try:
        p=psutil.Process(info['pid'])
        same=p.create_time()==info['creation_time']
    except psutil.NoSuchProcess:pass
    results.append({'identity_file':str(path),'pid':info['pid'],'same_process_still_running':same})
assert not any(r['same_process_still_running'] for r in results)
result={'verified':True,'runtime_processes_closed':True,'targets':results,
        'system_available_ram_bytes':psutil.virtual_memory().available,'read_only':True}
(root/'runtime-cleanup-verification.json').write_text(json.dumps(result,indent=2)+'\n')
print(json.dumps(result,indent=2))
