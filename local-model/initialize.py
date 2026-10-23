"""Install the pinned fine-tuned GGUF into the stack's Ollama server.

Only the initializer contacts Hugging Face. Completed installations are reusable
offline; downloaded files and Ollama's model store live in separate volumes.
"""

import hashlib
import http.client
import json
import os
from pathlib import Path
import re
import shlex
import sys
import time
import urllib.error
import urllib.request
from urllib.parse import urlsplit

LOCK_PATH = Path(__file__).with_name("model.lock.json")
CHUNK_SIZE = 1024 * 1024


def read_json(path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def write_json(path, value):
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(json.dumps(value, indent=2) + "\n", encoding="utf-8")
    temporary.replace(path)


def file_matches(path, artifact):
    if not path.is_file() or path.stat().st_size != artifact["size"]:
        return False
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(CHUNK_SIZE), b""):
            digest.update(chunk)
    return digest.hexdigest() == artifact["sha256"]


def download_artifact(repository, revision, artifact, directory, attempts=3):
    """Resume partial transfers and publish only a size/hash-verified artifact."""
    filename = artifact["filename"]
    if Path(filename).name != filename:
        raise ValueError("Model artifacts must have plain filenames")
    destination = directory / filename
    if file_matches(destination, artifact):
        print(f"Using verified cached {filename}", flush=True)
        return destination
    partial = destination.with_name(destination.name + ".part")
    url = f"https://huggingface.co/{repository}/resolve/{revision}/{filename}"
    for attempt in range(1, attempts + 1):
        try:
            offset = partial.stat().st_size if partial.exists() else 0
            if offset > artifact["size"]:
                partial.unlink()
                offset = 0
            if offset != artifact["size"]:
                request = urllib.request.Request(
                    url, headers={"Range": f"bytes={offset}-"} if offset else {}
                )
                print(
                    f"Downloading {filename} ({offset}/{artifact['size']} bytes; attempt {attempt})",
                    flush=True,
                )
                with urllib.request.urlopen(request, timeout=90) as response:
                    if response.status == 206:
                        content_range = response.headers.get("Content-Range", "")
                        if not content_range.startswith(f"bytes {offset}-"):
                            raise ValueError("Unexpected download resume position")
                    else:
                        offset = 0
                    mode = "ab" if offset else "wb"
                    last_progress = offset // (100 * CHUNK_SIZE)
                    with partial.open(mode) as target:
                        while chunk := response.read(CHUNK_SIZE):
                            offset += len(chunk)
                            if offset > artifact["size"]:
                                raise ValueError("Download exceeds locked file size")
                            target.write(chunk)
                            progress = offset // (100 * CHUNK_SIZE)
                            if progress != last_progress:
                                print(
                                    f"  {filename}: {offset * 100 // artifact['size']}%",
                                    flush=True,
                                )
                                last_progress = progress
            if not file_matches(partial, artifact):
                # Retain incomplete transfers for a later range request. A full
                # but corrupt file must be downloaded again instead.
                if partial.stat().st_size >= artifact["size"]:
                    partial.unlink()
                raise ValueError(f"Size or SHA-256 mismatch for {filename}")
            partial.replace(destination)
            print(f"Verified SHA-256 for {filename}", flush=True)
            return destination
        except (OSError, ValueError, http.client.HTTPException) as error:
            if attempt == attempts:
                raise RuntimeError(
                    f"Cannot download verified {filename}: {error}"
                ) from error
            print(f"Download interrupted: {error}; retrying", flush=True)
            time.sleep(2)
    raise RuntimeError("Download attempts exhausted")


def parse_modelfile(text, expected_filename):
    """Accept the locked author's template and parameters without executing code."""
    match = re.fullmatch(
        r'\s*FROM\s+(\S+)\s+TEMPLATE\s+"""(.*?)"""\s*(.*?)\s*', text, re.S
    )
    if not match or match[1] != expected_filename:
        raise ValueError("Unsupported pinned Modelfile structure")
    parameters = {}
    for line in match[3].splitlines():
        if not line.strip():
            continue
        fields = shlex.split(line)
        if len(fields) != 3 or fields[0] != "PARAMETER":
            raise ValueError("Unsupported pinned Modelfile parameter")
        key, value = fields[1:]
        if key == "stop":
            parameters.setdefault("stop", []).append(value)
        else:
            parameters[key] = json.loads(value)
    return match[2], parameters


class Ollama:
    def __init__(self, url):
        parsed = urlsplit(url)
        if (
            parsed.scheme != "http"
            or not parsed.hostname
            or parsed.path not in ("", "/")
        ):
            raise ValueError("OLLAMA_URL must identify the internal HTTP server")
        self.host = parsed.hostname
        self.port = parsed.port or 80

    def request(self, method, path, payload=None, timeout=30, file=None, size=None):
        connection = http.client.HTTPConnection(self.host, self.port, timeout=timeout)
        headers = {}
        body = None
        if file is not None:
            body = file
            headers = {
                "Content-Type": "application/octet-stream",
                "Content-Length": str(size),
            }
        elif payload is not None:
            body = json.dumps(payload).encode()
            headers = {"Content-Type": "application/json"}
        try:
            connection.request(method, path, body=body, headers=headers)
            response = connection.getresponse()
            data = response.read()
            if response.status == 404 and method == "HEAD":
                return None
            if response.status >= 400:
                raise RuntimeError(
                    f"Ollama {method} {path}: HTTP {response.status}: {data[:1000].decode(errors='replace')}"
                )
            return json.loads(data) if data else {}
        finally:
            connection.close()

    def model_digest(self, model):
        for entry in self.request("GET", "/api/tags").get("models", []):
            if entry.get("name") in (model, model + ":latest"):
                return entry.get("digest")
        return None

    def wait(self, timeout=180):
        deadline = time.monotonic() + timeout
        while True:
            try:
                self.request("GET", "/api/tags", timeout=5)
                return
            except (OSError, RuntimeError, ValueError, http.client.HTTPException):
                if time.monotonic() >= deadline:
                    raise RuntimeError(
                        "Ollama did not become ready before the deadline"
                    )
                time.sleep(2)

    def import_model(self, lock, weights, template, parameters):
        digest = "sha256:" + lock["weights"]["sha256"]
        if self.request("HEAD", "/api/blobs/" + digest) is None:
            print("Copying verified GGUF into Ollama's persistent store", flush=True)
            with weights.open("rb") as source:
                self.request(
                    "POST",
                    "/api/blobs/" + digest,
                    file=source,
                    size=lock["weights"]["size"],
                    timeout=900,
                )
        result = self.request(
            "POST",
            "/api/create",
            {
                "model": lock["model_name"],
                "files": {weights.name: digest},
                "template": template,
                "parameters": parameters,
                "stream": False,
            },
            timeout=900,
        )
        if result.get("status") != "success":
            raise RuntimeError(f"Ollama import did not succeed: {result}")

    def warm(self, model, context):
        print(
            "Loading the local model into memory (first load can take a while)",
            flush=True,
        )
        result = self.request(
            "POST",
            "/api/generate",
            {
                "model": model,
                "prompt": "",
                "stream": False,
                "keep_alive": -1,
                "options": {"num_ctx": context},
            },
            timeout=900,
        )
        if not result.get("done"):
            raise RuntimeError("Ollama model warmup did not complete")


def initialize(lock, directory, server, context):
    if not 512 <= context <= 131072:
        raise ValueError("LOCAL_MODEL_CONTEXT must be between 512 and 131072")
    directory.mkdir(parents=True, exist_ok=True)
    fingerprint = hashlib.sha256(
        json.dumps({"lock": lock, "context": context}, sort_keys=True).encode()
    ).hexdigest()
    marker_path = directory / "installed.json"
    marker = read_json(marker_path) or {}
    server.wait()
    digest = server.model_digest(lock["model_name"])
    if not (
        marker.get("fingerprint") == fingerprint
        and digest
        and marker.get("digest") == digest
    ):
        # An old success marker must not survive a failed reconfiguration.
        marker_path.unlink(missing_ok=True)
        weights = download_artifact(
            lock["repository"], lock["revision"], lock["weights"], directory
        )
        modelfile = download_artifact(
            lock["repository"], lock["revision"], lock["modelfile"], directory
        )
        template, parameters = parse_modelfile(
            modelfile.read_text(encoding="utf-8"), lock["weights"]["filename"]
        )
        parameters["num_ctx"] = context
        server.import_model(lock, weights, template, parameters)
        digest = server.model_digest(lock["model_name"])
        if not digest:
            raise RuntimeError("Imported model is missing from Ollama")
    else:
        print(
            "Pinned model already installed; no download or import needed", flush=True
        )
    server.warm(lock["model_name"], context)
    write_json(
        marker_path,
        {
            "fingerprint": fingerprint,
            "digest": digest,
            "model": lock["model_name"],
            "revision": lock["revision"],
        },
    )
    print(
        f"Local model ready: {lock['model_name']} ({lock['revision'][:12]})", flush=True
    )


def main():
    try:
        lock = json.loads(LOCK_PATH.read_text(encoding="utf-8"))
        initialize(
            lock,
            Path(os.environ.get("MODEL_CACHE", "/models")),
            Ollama(os.environ.get("OLLAMA_URL", "http://ollama:11434")),
            int(os.environ.get("LOCAL_MODEL_CONTEXT", "4096")),
        )
    except (OSError, ValueError, RuntimeError, http.client.HTTPException) as error:
        print(f"Local model setup failed: {error}", file=sys.stderr, flush=True)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
