"""Download the user-selected GGUF at a pinned revision and verify LFS hash."""
import hashlib
import json
from pathlib import Path
import shutil
import time
import urllib.request

ROOT=Path(__file__).resolve().parent
REV='3e9fb98effd8ef2f450b614350dc1e93650a7a0a'
NAME='Llama-3.2-3B.Q4_K_M.gguf'
EXPECTED='5e9b06eb6db28fde47ec95e2c5d77e09e05754733ed4192accba1092450d522a'
SIZE=2019373600
DEST=ROOT/'gguf'/REV

def digest(path):
    h=hashlib.sha256()
    with path.open('rb') as f:
        while b:=f.read(4*1024**2):h.update(b)
    return h.hexdigest()

def main():
    metadata=json.loads((ROOT/'gguf-repository.json').read_text())
    assert metadata['sha']==REV
    item=next(x for x in metadata['siblings'] if x['rfilename']==NAME)
    assert item['size']==SIZE and item['lfs']['sha256']==EXPECTED
    DEST.mkdir(parents=True,exist_ok=True)
    path=DEST/NAME
    if not path.exists():
        assert shutil.disk_usage(ROOT).free>SIZE+5*1024**3
        partial=path.with_suffix('.gguf.partial')
        opener=urllib.request.build_opener(urllib.request.ProxyHandler({}))
        url=f'https://huggingface.co/AckerHHHH/honeypot-llama3B-drumboiler-GGUF/resolve/{REV}/{NAME}'
        for attempt in range(5):
            try:
                offset=partial.stat().st_size if partial.exists() else 0
                req=urllib.request.Request(url,headers={'Range':f'bytes={offset}-'} if offset else {})
                with opener.open(req,timeout=60) as response:
                    resume=offset>0 and response.status==206
                    if resume:assert response.headers.get('Content-Range','').startswith(f'bytes {offset}-')
                    count=offset if resume else 0
                    last=time.monotonic()
                    with partial.open('ab' if resume else 'wb') as target:
                        while chunk:=response.read(4*1024**2):
                            target.write(chunk);count+=len(chunk)
                            if time.monotonic()-last>10:
                                print('GGUF_DOWNLOAD',count,SIZE,flush=True);last=time.monotonic()
                assert partial.stat().st_size==SIZE and digest(partial)==EXPECTED
                partial.replace(path)
                break
            except Exception as exc:
                print('RETRY',attempt+1,type(exc).__name__,str(exc),flush=True)
                if attempt==4:raise
                time.sleep(min(2**attempt,8))
    assert path.stat().st_size==SIZE and digest(path)==EXPECTED
    result={'repository':metadata['id'],'revision':REV,'file':str(path),'bytes':SIZE,'sha256':EXPECTED,'published_hash_matched':True}
    (ROOT/'gguf-manifest.json').write_text(json.dumps(result,indent=2)+'\n')
    print('GGUF_VERIFIED',json.dumps(result),flush=True)

if __name__=='__main__':main()
