"""Stop only the failed task-owned local API startup and its own server."""
import json
from pathlib import Path
import psutil

root=Path(__file__).resolve().parent
expected=(root/'smoke_gguf.py').resolve()
parents=[]
for p in psutil.process_iter(['name']):
    if p.info['name'] and p.info['name'].lower()=='python.exe':
        try:
            if any(Path(a).resolve()==expected for a in p.cmdline() if a.endswith('smoke_gguf.py')):parents.append(p)
        except (psutil.AccessDenied,psutil.NoSuchProcess):pass
assert len(parents)==1
parent=parents[0];all_children=parent.children(recursive=True)
children=[p for p in all_children if Path(p.exe()).resolve().is_relative_to((root/'llama-cpp-b12110').resolve())]
assert len(children)==1 and children[0].name().lower()=='llama-server.exe'
targets=children+[parent]
evidence=[{'pid':p.pid,'creation_time':p.create_time(),'name':p.name()} for p in targets]
for p in targets:p.terminate()
psutil.wait_procs(targets,timeout=20)
(root/'gguf-smoke-01/startup-stop.json').write_text(json.dumps({'reason':'Local loopback/memory inspection denied in initial restricted launch; zero predictions made','targets':evidence,'other_processes_changed':False},indent=2)+'\n')
print('OWN_STARTUP_PROCESSES_STOPPED',len(targets))
