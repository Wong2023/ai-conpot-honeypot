"""Acquire pinned HAI normal files; verify Git blobs and LFS SHA256/size.

Never parse CSV data, including reserved recording4. No models or training.
"""
import hashlib
import json
import re
import time
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

COMMIT = '2a814cebc9a66b06c9e5cd545e2d72e65d383737'
ROOT = Path(__file__).resolve().parents[2]
DEST = ROOT / 'data/hai-p1/sources'
BASE = 'https://raw.githubusercontent.com/icsdataset/hai/' + COMMIT + '/'

def now():
    return datetime.now(timezone.utc).isoformat()

def digest(path):
    h = hashlib.sha256()
    with path.open('rb') as f:
        for chunk in iter(lambda: f.read(1024*1024), b''):
            h.update(chunk)
    return h.hexdigest()

def get(url):
    with urllib.request.urlopen(urllib.request.Request(url, headers={'User-Agent':'AiConpot-HAI-readiness-audit'}), timeout=60) as r:
        return r.read()

def preserve(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        if path.read_bytes() != data:
            raise RuntimeError('Refusing changed immutable source: ' + str(path))
    else:
        path.write_bytes(data)

def git_blob(data):
    return hashlib.sha1(b'blob ' + str(len(data)).encode() + b'\0' + data).hexdigest()

def main():
    DEST.mkdir(parents=True, exist_ok=True)
    tree_url = 'https://api.github.com/repos/icsdataset/hai/git/trees/' + COMMIT + '?recursive=1'
    commit_url = 'https://api.github.com/repos/icsdataset/hai/git/commits/' + COMMIT
    commit_bytes = get(commit_url)
    commit = json.loads(commit_bytes)
    tree_url = commit['tree']['url'] + '?recursive=1'
    tree_bytes = get(tree_url)
    tree = json.loads(tree_bytes)
    assert commit['sha'] == COMMIT and not tree.get('truncated')
    assert commit['tree']['sha'] == tree['sha']
    preserve(DEST/'tree.json', tree_bytes)
    preserve(DEST/'commit.json', commit_bytes)
    entries = {r['path']:r for r in tree['tree'] if r['type']=='blob'}
    licenses = [p for p in entries if any(x in p.lower() for x in ('license','copying','copyright'))]
    paths = ['README.md','.gitattributes','hai_dataset_technical_details.pdf'] + licenses
    paths += [f'{directory}/{prefix}-train{i}.csv' for i in range(1,5) for directory,prefix in [('haiend-23.05','end'),('hai-23.05','hai')]]
    manifest = {'repository':'https://github.com/icsdataset/hai','commit':COMMIT,'started_utc':now(),'tree_url':tree_url,'tree_sha256':hashlib.sha256(tree_bytes).hexdigest(),'commit_url':commit_url,'commit_sha256':hashlib.sha256(commit_bytes).hexdigest(),'license_paths':licenses,'license_note':'No dedicated license file in pinned tree' if not licenses else 'See preserved license files','recording4_access':'binary download and hashing only; no CSV parsing','files':[]}
    for name in paths:
        raw_url = BASE + name
        raw = get(raw_url)
        assert git_blob(raw) == entries[name]['sha'], ('Git blob mismatch', name)
        path = DEST/name
        row = {'path':name,'raw_url':raw_url,'git_blob_sha1':entries[name]['sha'],'acquired_utc':now()}
        if raw.startswith(b'version https://git-lfs.github.com/spec/v1\n'):
            pointer = raw.decode('ascii')
            expected_hash = re.search(r'^oid sha256:([a-f0-9]{64})$', pointer, re.M).group(1)
            expected_size = int(re.search(r'^size (\d+)$',pointer,re.M).group(1))
            preserve(DEST/'pointers'/name,raw)
            url = 'https://media.githubusercontent.com/media/icsdataset/hai/' + COMMIT + '/' + name
            row.update({'content_url':url,'lfs_sha256':expected_hash,'lfs_size':expected_size,'pointer_sha256':hashlib.sha256(raw).hexdigest()})
            path.parent.mkdir(parents=True,exist_ok=True)
            if path.exists():
                assert path.stat().st_size==expected_size and digest(path)==expected_hash, ('Existing content mismatch',name)
            else:
                success=False
                for attempt in range(1,4):
                    tmp=path.with_name(path.name+'.partial-'+str(time.time_ns()))
                    try:
                        h=hashlib.sha256(); count=0; tick=time.monotonic()
                        with urllib.request.urlopen(urllib.request.Request(url,headers={'User-Agent':'AiConpot-HAI-readiness-audit'}),timeout=60) as r, tmp.open('xb') as f:
                            for chunk in iter(lambda:r.read(1024*1024),b''):
                                f.write(chunk); h.update(chunk); count+=len(chunk)
                                if time.monotonic()-tick>20:
                                    print(json.dumps({'downloading':name,'bytes':count,'total':expected_size}),flush=True); tick=time.monotonic()
                        assert count==expected_size and h.hexdigest()==expected_hash, ('LFS mismatch',name,count,h.hexdigest())
                        tmp.rename(path); success=True; break
                    except Exception as e:
                        print(json.dumps({'download_failure':name,'attempt':attempt,'error':str(e),'preserved_partial':str(tmp)}),flush=True)
                if not success:
                    raise RuntimeError('Download failed: '+name)
            row.update({'sha256':digest(path),'size':path.stat().st_size,'lfs_verified':True})
        else:
            preserve(path,raw)
            row.update({'content_url':raw_url,'sha256':digest(path),'size':path.stat().st_size,'lfs_verified':None})
        manifest['files'].append(row)
        (DEST/'source-manifest.json').write_text(json.dumps(manifest,indent=2)+'\n',encoding='utf-8')
        print(json.dumps({'verified':name,'size':row['size'],'sha256':row['sha256']}),flush=True)
    manifest['completed_utc']=now()
    (DEST/'source-manifest.json').write_text(json.dumps(manifest,indent=2)+'\n',encoding='utf-8')
    print('ACQUISITION_COMPLETE',flush=True)

if __name__=='__main__':
    main()
