import hashlib
import json
import urllib.parse
import urllib.request
from pathlib import Path

REPO = 'AckerHHHH/honeypot-llama3B-drumboiler'
REVISION = '17497bda50d9ed9acf7ad91d2f8156f6f5168b41'
ROOT = Path(__file__).resolve().parent
DEST = ROOT / 'snapshot' / REVISION
opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

def get(url):
    return opener.open(url, timeout=60)

with get(f'https://huggingface.co/api/models/{REPO}/revision/{REVISION}?blobs=true') as response:
    metadata = json.load(response)
assert metadata['sha'] == REVISION
ROOT.mkdir(parents=True, exist_ok=True)
(ROOT / 'repository.json').write_text(json.dumps(metadata, indent=2), encoding='utf-8')
DEST.mkdir(parents=True, exist_ok=True)
manifest = []
for entry in metadata['siblings']:
    name = entry['rfilename']
    path = (DEST / name).resolve()
    assert path.is_relative_to(DEST.resolve())
    path.parent.mkdir(parents=True, exist_ok=True)
    if not path.exists():
        temporary = path.with_name(path.name + '.partial')
        url = f'https://huggingface.co/{REPO}/resolve/{REVISION}/' + urllib.parse.quote(name, safe='/')
        with get(url) as response, temporary.open('wb') as out:
            while chunk := response.read(1024 * 1024):
                out.write(chunk)
        temporary.replace(path)
    size = path.stat().st_size
    sha = hashlib.sha256()
    git = hashlib.sha1(f'blob {size}\0'.encode())
    with path.open('rb') as source:
        while chunk := source.read(1024 * 1024):
            sha.update(chunk)
            git.update(chunk)
    assert size == entry['size'], name
    lfs = entry.get('lfs')
    if lfs:
        assert sha.hexdigest() == lfs['sha256'], name
    else:
        assert git.hexdigest() == entry['blobId'], name
    record = {'file': name, 'bytes': size, 'sha256': sha.hexdigest(),
              'remote_hash_matched': True, 'verification': 'LFS SHA256' if lfs else 'Git blob SHA1'}
    manifest.append(record)
    print(json.dumps(record), flush=True)
(ROOT / 'download_manifest.json').write_text(json.dumps({
    'repository': REPO, 'revision': REVISION, 'files': manifest,
    'total_bytes': sum(x['bytes'] for x in manifest)
}, indent=2), encoding='utf-8')
print('DOWNLOAD_VERIFIED', str(DEST), flush=True)
