"""Verify project-file preservation and exact extracted upstream source bytes."""
from pathlib import Path
import hashlib
import json
import zipfile
from toolchain import ROOT

sha=lambda value:hashlib.sha256(value).hexdigest()
repo=ROOT.parent.parent
before=json.loads((ROOT/'preservation-before.json').read_text())
changed=[]
for item in before['files']:
    path=repo/item['path']
    if not path.is_file() or sha(path.read_bytes())!=item['sha256']:
        changed.append(item['path'])
archive=next((ROOT/'sources').glob('*.zip'))
source_changes=[]
count=0
with zipfile.ZipFile(archive) as zipped:
    for item in zipped.infolist():
        parts=Path(item.filename).parts
        if len(parts)<2 or item.is_dir():
            continue
        rel=Path(*parts[1:])
        local=ROOT/'sources/msl4'/rel
        count+=1
        if not local.is_file() or sha(local.read_bytes())!=sha(zipped.read(item)):
            source_changes.append(str(rel))
result={'project_files_checked':len(before['files']),'changed_project_files':changed,
        'upstream_source_files_checked':count,'changed_source_files':source_changes,
        'archive_sha256':sha(archive.read_bytes()),
        'scope':'Tracked inventoried project files excluding AGENTS.md/.gitignore; source extraction compared with exact pinned downloaded ZIP.'}
(ROOT/'preservation-after.json').write_text(json.dumps(result,indent=2)+'\n')
print(json.dumps(result,indent=2))
