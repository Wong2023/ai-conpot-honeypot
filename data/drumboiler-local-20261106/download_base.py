"""Download and verify the declared base at an explicitly pinned revision."""
import hashlib
import json
import shutil
import time
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent
REPO = "unsloth/Llama-3.2-3B-unsloth-bnb-4bit"
REVISION = "406ad803b95ec6ea3e4242fab0e6b08147b025c8"
DEST = ROOT / "base" / REVISION
OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def hashes(path):
    size = path.stat().st_size
    sha = hashlib.sha256()
    git = hashlib.sha1(f"blob {size}\0".encode())
    with path.open("rb") as source:
        while chunk := source.read(4 * 1024 * 1024):
            sha.update(chunk)
            git.update(chunk)
    return size, sha.hexdigest(), git.hexdigest()


def main():
    DEST.mkdir(parents=True, exist_ok=True)
    with OPENER.open(
        f"https://huggingface.co/api/models/{REPO}/revision/{REVISION}?blobs=true",
        timeout=60,
    ) as response:
        metadata = json.load(response)
    assert metadata["sha"] == REVISION
    (ROOT / "base_repository.json").write_text(json.dumps(metadata, indent=2), encoding="utf-8")
    manifest = []
    for entry in metadata["siblings"]:
        name = entry["rfilename"]
        path = (DEST / name).resolve()
        if not path.is_relative_to(DEST.resolve()):
            raise ValueError("Path outside model directory")
        path.parent.mkdir(parents=True, exist_ok=True)
        if not path.exists():
            partial = path.with_name(path.name + ".partial")
            if shutil.disk_usage(ROOT).free < entry["size"] + 5 * 1024**3:
                raise RuntimeError("Insufficient disk headroom")
            url = f"https://huggingface.co/{REPO}/resolve/{REVISION}/" + urllib.parse.quote(name, safe="/")
            for attempt in range(5):
                try:
                    offset = partial.stat().st_size if partial.exists() else 0
                    headers = {"Range": f"bytes={offset}-"} if offset else {}
                    request = urllib.request.Request(url, headers=headers)
                    with OPENER.open(request, timeout=120) as response:
                        resume = offset > 0 and response.status == 206
                        if resume and not response.headers.get("Content-Range", "").startswith(f"bytes {offset}-"):
                            raise RuntimeError("Invalid resume range")
                        downloaded = offset if resume else 0
                        last = time.monotonic()
                        print(f"DOWNLOADING {name} {downloaded}/{entry['size']}", flush=True)
                        with partial.open("ab" if resume else "wb") as target:
                            while chunk := response.read(4 * 1024 * 1024):
                                target.write(chunk)
                                downloaded += len(chunk)
                                if time.monotonic() - last >= 10:
                                    print(f"PROGRESS {name} {downloaded}/{entry['size']}", flush=True)
                                    last = time.monotonic()
                    size, sha, git = hashes(partial)
                    assert size == entry["size"], (name, size, entry["size"])
                    assert sha == entry["lfs"]["sha256"] if entry.get("lfs") else git == entry["blobId"], name
                    partial.replace(path)
                    break
                except Exception as exc:
                    print(f"RETRY {name} attempt {attempt + 1}: {type(exc).__name__}: {exc}", flush=True)
                    if attempt == 4:
                        raise
                    time.sleep(min(2**attempt, 8))
        size, sha, git = hashes(path)
        assert size == entry["size"], name
        assert sha == entry["lfs"]["sha256"] if entry.get("lfs") else git == entry["blobId"], name
        item = {"file": name, "bytes": size, "sha256": sha, "published_hash_matched": True}
        manifest.append(item)
        print(json.dumps(item), flush=True)
    report = {
        "repository": REPO,
        "revision": REVISION,
        "training_revision_confirmed": False,
        "files": manifest,
        "total_bytes": sum(x["bytes"] for x in manifest),
    }
    (ROOT / "base_manifest.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print("BASE_DOWNLOAD_VERIFIED", DEST, flush=True)


if __name__ == "__main__":
    main()
