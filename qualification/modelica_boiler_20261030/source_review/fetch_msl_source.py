"""Fetch and safely extract pinned upstream Modelica Standard Library source only."""
import hashlib
import json
import shutil
import stat
import urllib.request
import zipfile
from pathlib import Path, PurePosixPath

ROOT = Path(__file__).resolve().parent.parent / "sources"
COMMIT = "6626538a236a34a390655b55d5e8c906bfe31772"
URL = f"https://codeload.github.com/modelica/ModelicaStandardLibrary/zip/{COMMIT}"
ARCHIVE = ROOT / f"ModelicaStandardLibrary-{COMMIT}.zip"
TOP = f"ModelicaStandardLibrary-{COMMIT}"
MAX_DOWNLOAD = 100 * 1024 * 1024
MAX_EXPANDED = 500 * 1024 * 1024
ROOT.mkdir(parents=True, exist_ok=True)
h = hashlib.sha256()
size = 0
length = None
final_url = None
reused_archive = ARCHIVE.exists()
if reused_archive:
    with ARCHIVE.open("rb") as source:
        while chunk := source.read(1024 * 1024):
            size += len(chunk)
            h.update(chunk)
    # This checksum was measured immediately after the successful official fetch.
    assert h.hexdigest() == "998dfd6f891d934541e058c95a42ff9877a120a7a39c18646ffa2ff90f152bac"
else:
    request = urllib.request.Request(URL, headers={"User-Agent": "Modelica-source-qualification/1.0"})
    with urllib.request.urlopen(request, timeout=90) as response:
        final_url = response.url
        length = response.headers.get("Content-Length")
        if length and int(length) > MAX_DOWNLOAD:
            raise SystemExit("Archive exceeds bounded-download budget.")
        with ARCHIVE.open("xb") as output:
            while chunk := response.read(1024 * 1024):
                size += len(chunk)
                if size > MAX_DOWNLOAD:
                    raise RuntimeError("Archive exceeds bounded-download budget.")
                output.write(chunk)
                h.update(chunk)
extracted = (ROOT / "msl4").resolve()
partial = (ROOT / TOP).resolve()
assert extracted.is_relative_to(ROOT.resolve()) and partial.is_relative_to(ROOT.resolve())
if partial.exists():
    if extracted.exists():
        raise SystemExit("Both extraction directories exist; refusing ambiguous move.")
    partial.rename(extracted)
manifest = {"commit": COMMIT, "url": URL, "final_url": final_url,
            "archive": ARCHIVE.name, "bytes": size, "sha256": h.hexdigest(),
            "content_length": length, "upstream_code_executed": False,
            "reused_archive_after_windows_path_length_failure": reused_archive}
with zipfile.ZipFile(ARCHIVE) as archive:
    members = archive.infolist()
    total = sum(info.file_size for info in members)
    if total > MAX_EXPANDED:
        raise RuntimeError("Archive exceeds bounded-extraction budget.")
    planned = []
    for info in members:
        name = PurePosixPath(info.filename)
        if (name.is_absolute() or ".." in name.parts or "\\" in info.filename
                or ":" in info.filename or not name.parts or name.parts[0] != TOP
                or stat.S_ISLNK(info.external_attr >> 16)):
            raise RuntimeError("Unsafe archive member: " + info.filename)
        target = (extracted / Path(*name.parts[1:])).resolve()
        if target != extracted and not target.is_relative_to(extracted):
            raise RuntimeError("Archive member leaves source root.")
        planned.append((info,target))
    bad = archive.testzip()
    if bad:
        raise RuntimeError("ZIP CRC failure: " + bad)
    for info,target in planned:
        if info.is_dir():
            target.mkdir(parents=True, exist_ok=True)
        else:
            target.parent.mkdir(parents=True, exist_ok=True)
            if target.exists():
                expected = hashlib.sha256(archive.read(info)).digest()
                if hashlib.sha256(target.read_bytes()).digest() != expected:
                    raise RuntimeError("Existing extraction differs: " + str(target))
                continue
            with archive.open(info) as source, target.open("xb") as output:
                shutil.copyfileobj(source, output)
    manifest.update({"member_count":len(members), "expanded_bytes":total,
                     "extracted_root":str(extracted), "zip_crc":"PASS"})
boiler = extracted / "Modelica" / "Fluid" / "Examples" / "DrumBoiler.mo"
raw = boiler.read_bytes()
git_sha = hashlib.sha1(b"blob " + str(len(raw)).encode() + b"\0" + raw).hexdigest()
assert git_sha == "e10f16cb0a7e3dea88410fb63683ea3b25673c34", git_sha
manifest["DrumBoiler_git_blob_sha1"] = git_sha
manifest["DrumBoiler_sha256"] = hashlib.sha256(raw).hexdigest()
manifest["modelica_package"] = str(extracted / "Modelica" / "package.mo")
(ROOT / "manifest.json").write_text(json.dumps(manifest, indent=2),encoding="utf-8")
print(json.dumps(manifest,indent=2))

