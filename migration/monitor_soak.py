"""Record resource use and container health for the private migration soak."""

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import subprocess
import time


def docker(*args):
    result = subprocess.run(
        ["docker", *args], capture_output=True, text=True, timeout=25, check=False
    )
    if result.returncode:
        raise RuntimeError(result.stderr.strip() or "Docker command failed")
    return result.stdout


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runner", required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--interval", type=float, default=30)
    parser.add_argument("--maximum-seconds", type=float, default=3900)
    args = parser.parse_args()
    if not args.runner.startswith("aiconpot-migration-"):
        parser.error("Only explicitly named private migration runners are allowed")
    if args.interval < 5 or args.maximum_seconds < 1:
        parser.error("Invalid sampling bounds")
    args.output.parent.mkdir(parents=True, exist_ok=True)
    started = time.monotonic()
    errors = 0
    with args.output.open("x", encoding="utf-8") as stream:
        while time.monotonic() - started < args.maximum_seconds:
            record = {"timestamp": datetime.now(timezone.utc).isoformat()}
            try:
                ids = docker(
                    "ps",
                    "-aq",
                    "--filter",
                    "label=com.docker.compose.project=aiconpot-migration-v1",
                ).split()
                state = json.loads(
                    docker("inspect", "--format", "{{json .State}}", args.runner)
                )
                record["runner"] = state
                if ids:
                    record["resources"] = [
                        json.loads(line)
                        for line in docker(
                            "stats", "--no-stream", "--format", "{{json .}}", *ids
                        ).splitlines()
                        if line.strip()
                    ]
                    record["containers"] = [
                        json.loads(line)
                        for line in docker(
                            "inspect",
                            "--format",
                            '{"name":{{json .Name}},"image":{{json .Image}},"state":{{json .State}},"restarts":{{.RestartCount}}}',
                            *ids,
                        ).splitlines()
                        if line.strip()
                    ]
                finished = not state["Running"]
            except (RuntimeError, subprocess.TimeoutExpired, ValueError) as exc:
                errors += 1
                record["collection_error"] = str(exc)
                finished = False
            stream.write(json.dumps(record, allow_nan=False) + "\n")
            stream.flush()
            if finished:
                print(
                    json.dumps(
                        {
                            "collection_errors": errors,
                            "runner_exit_code": state["ExitCode"],
                        }
                    )
                )
                return 0 if errors == 0 and state["ExitCode"] == 0 else 1
            time.sleep(args.interval)
    raise SystemExit("Runner did not finish within the monitoring bound")


if __name__ == "__main__":
    raise SystemExit(main())
