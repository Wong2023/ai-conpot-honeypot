"""Check local stack readiness without creating synthetic protocol attacks."""

import json
from pathlib import Path
import sys
import time
import urllib.error
import urllib.request

from initialize import Ollama


def main():
    lock = json.loads(Path(__file__).with_name("model.lock.json").read_text())
    if not Ollama("http://ollama:11434").model_digest(lock["model_name"]):
        raise RuntimeError("The fine-tuned model is missing from Ollama")
    deadline = time.monotonic() + 90
    while True:
        try:
            with urllib.request.urlopen(
                "http://aiconpot:9999/api/state", timeout=5
            ) as response:
                state = json.load(response)
            if not isinstance(state, dict) or not state:
                raise ValueError("Empty plant state")
            break
        except (OSError, ValueError) as error:
            if time.monotonic() >= deadline:
                raise RuntimeError("Honeypot HMI did not become ready") from error
            time.sleep(2)
    print("Local model registered; honeypot HMI is responding.")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (OSError, ValueError, RuntimeError) as error:
        print(f"Local stack check failed: {error}", file=sys.stderr)
        sys.exit(1)
