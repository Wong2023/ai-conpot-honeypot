"""Install an official pinned Windows CPU runtime within project data."""
import hashlib
import json
from pathlib import Path
import urllib.request
import zipfile

ROOT=Path(__file__).resolve().parent
NAME='llama-b12110-bin-win-cpu-x64.zip'
EXPECTED='98901e327c252875accaf2d1bf364e10e868843b0b63468baad1aa945cdc5da2'

def main():
    release=json.loads((ROOT/'llama-b12110-release.json').read_text())
    assert release['tag_name']=='b12110'
    asset=next(a for a in release['assets'] if a['name']==NAME)
    assert asset['digest']=='sha256:'+EXPECTED
    directory=ROOT/'llama-cpp-b12110'
    directory.mkdir(exist_ok=True)
    archive=directory/NAME
    if not archive.exists():
        o=urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with o.open(asset['browser_download_url'],timeout=60) as response, archive.with_suffix('.partial').open('wb') as f:
            while b:=response.read(1024**2):f.write(b)
        archive.with_suffix('.partial').replace(archive)
    assert archive.stat().st_size==asset['size']
    assert hashlib.sha256(archive.read_bytes()).hexdigest()==EXPECTED
    dest=directory/'runtime'
    dest.mkdir(exist_ok=True)
    with zipfile.ZipFile(archive) as z:
        for entry in z.infolist():
            target=(dest/entry.filename).resolve()
            assert target.is_relative_to(dest.resolve())
            assert not entry.filename.startswith(('/', '\\'))
        z.extractall(dest)
    files={str(p.relative_to(dest)):hashlib.sha256(p.read_bytes()).hexdigest() for p in dest.rglob('*') if p.is_file()}
    result={'tag':release['tag_name'],'target_commitish':release['target_commitish'],'archive_sha256':EXPECTED,
            'published_hash_matched':True,'files':files,'installed_within_project':True}
    (directory/'manifest.json').write_text(json.dumps(result,indent=2)+'\n')
    print('RUNTIME_VERIFIED',str(dest),flush=True)

if __name__=='__main__':main()
