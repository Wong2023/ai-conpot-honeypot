"""Download the official pinned compiler installer for task-local extraction."""
from pathlib import Path
import datetime
import hashlib
import json
import time
import urllib.request

ROOT = Path(__file__).resolve().parent
BASE = 'https://build.openmodelica.org/omc/builds/windows/releases/1.27/1/64bit/'
NAME = 'OpenModelica-v1.27.1-64bit.exe'
EXPECTED_SIZE = 1641607496


def main():
    target = ROOT / 'downloads'
    target.mkdir(exist_ok=True)
    with urllib.request.urlopen(BASE+NAME+'.md5sum', timeout=60) as response:
        published = response.read().decode().strip().split()[0]
    path = target / NAME
    started = time.monotonic()
    if not path.exists():
        partial = path.with_suffix('.part')
        count = 0
        with urllib.request.urlopen(BASE+NAME, timeout=60) as response, partial.open('wb') as output:
            while block := response.read(1024*1024):
                output.write(block)
                count += len(block)
                if count > EXPECTED_SIZE:
                    raise RuntimeError('Unexpected installer size')
                if count % (128*1024*1024) == 0:
                    print(f'Downloaded {count / 2**20:.0f} MiB of {EXPECTED_SIZE / 2**20:.0f}', flush=True)
        if count != EXPECTED_SIZE:
            raise RuntimeError(f'Incomplete download: {count}')
        partial.rename(path)
    md5, sha = hashlib.md5(), hashlib.sha256()
    with path.open('rb') as source:
        while block := source.read(1024*1024):
            md5.update(block)
            sha.update(block)
    if path.stat().st_size != EXPECTED_SIZE or md5.hexdigest() != published:
        raise RuntimeError('Published installer integrity check failed')
    manifest = {'url': BASE+NAME, 'version':'1.27.1', 'bytes':path.stat().st_size,
        'published_md5':published, 'actual_md5':md5.hexdigest(), 'sha256':sha.hexdigest(),
        'verified_utc':datetime.datetime.now(datetime.timezone.utc).isoformat(),
        'seconds':time.monotonic()-started,
        'method':'Official HTTPS download; published MD5 checks integrity, local SHA256 pins the inspected bytes. Installer not run.'}
    (ROOT/'runtime-download.json').write_text(json.dumps(manifest,indent=2),encoding='utf-8')
    print(json.dumps(manifest,indent=2),flush=True)


if __name__ == '__main__':
    main()
