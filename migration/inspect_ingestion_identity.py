"""Read-only Logstash container/mount/file/checkpoint identity at cutover.

Capture --output before stopping the drained existing container. Run again after
starting that SAME container, before restarting application writers, supplying
--baseline. A mismatch fails closed; this helper never edits checkpoints.
"""

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import subprocess

STREAMS = {
    "conpot_events.json": ".sincedb",
    "aiconpot_native.json": ".sincedb-aiconpot-native",
    "original/original_conpot.json": ".sincedb-original",
    "benchmark/benchmark_results.json": ".sincedb-benchmark",
    "benchmark/benchmark_samples.json": ".sincedb-benchmark-samples",
}


def command(*args):
    return subprocess.run(
        ["docker", *args], check=True, capture_output=True, text=True, timeout=30
    ).stdout.strip()


def snapshot(container):
    meta = json.loads(
        command(
            "inspect",
            "--format",
            '{"id":{{json .Id}},"mounts":{{json .Mounts}}}',
            container,
        )
    )
    result = {
        "checked_at": datetime.now(timezone.utc).isoformat(),
        "container": container,
        "container_id": meta["id"],
        "mounts": [
            item
            for item in meta["mounts"]
            if item["Destination"]
            in {"/usr/share/logstash/ingest", "/usr/share/logstash/data"}
        ],
        "files": {},
    }
    for relative, checkpoint in STREAMS.items():
        path = "/usr/share/logstash/ingest/" + relative
        inode, device, size = map(
            int, command("exec", container, "stat", "-c", "%i %d %s", path).split()
        )
        major = (device >> 8 & 0xFFF) | (device >> 32 & 0xFFFFF000)
        minor = (device & 0xFF) | (device >> 12 & 0xFFFFFF00)
        rows = []
        for line in command(
            "exec", container, "cat", "/usr/share/logstash/data/" + checkpoint
        ).splitlines():
            fields = line.split(" ", 5)
            rows.append(
                {
                    "inode": int(fields[0]),
                    "device_major": int(fields[1]),
                    "device_minor": int(fields[2]),
                    "offset": int(fields[3]),
                    "last_active_epoch": float(fields[4]),
                    "path": fields[5] if len(fields) > 5 else None,
                }
            )
        active = [
            row
            for row in rows
            if (row["inode"], row["device_major"], row["device_minor"])
            == (inode, major, minor)
        ]
        result["files"][relative] = {
            "inode": inode,
            "device_major": major,
            "device_minor": minor,
            "size": size,
            "checkpoint": checkpoint,
            "checkpoint_rows": rows,
            "matching_checkpoint_offset": max(
                (row["offset"] for row in active), default=None
            ),
        }
    return result


def identity_errors(current, baseline=None, require_drained=False):
    errors = []
    for name, item in current["files"].items():
        if item["size"] and item["matching_checkpoint_offset"] is None:
            errors.append(name + ": current filesystem identity has no checkpoint")
        if (
            item["matching_checkpoint_offset"] is not None
            and item["matching_checkpoint_offset"] > item["size"]
        ):
            errors.append(name + ": checkpoint exceeds current file size")
        if (
            require_drained
            and item["size"]
            and item["matching_checkpoint_offset"] != item["size"]
        ):
            errors.append(name + ": journal is not fully checkpointed at EOF")
    if baseline is None:
        return errors
    if current["container_id"] != baseline["container_id"]:
        errors.append("Logstash container was replaced")
    for old_mount in baseline["mounts"]:
        matching = [
            item
            for item in current["mounts"]
            if item["Destination"] == old_mount["Destination"]
        ]
        if not matching or any(
            matching[0].get(key) != old_mount.get(key)
            for key in ("Type", "Source", "Name", "Destination")
        ):
            errors.append("Input/checkpoint mount changed: " + old_mount["Destination"])
    for name, old in baseline["files"].items():
        new = current["files"].get(name)
        if new is None:
            errors.append("Missing journal: " + name)
            continue
        if any(
            new[key] != old[key] for key in ("inode", "device_major", "device_minor")
        ):
            errors.append(
                name + ": filesystem identity changed; do not resume ingestion"
            )
        if new["size"] < old["size"]:
            errors.append(name + ": journal shrank")
        if old["matching_checkpoint_offset"] is not None and (
            new["matching_checkpoint_offset"] is None
            or new["matching_checkpoint_offset"] < old["matching_checkpoint_offset"]
        ):
            errors.append(name + ": ingestion offset regressed")
    return errors


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--container", required=True)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--baseline", type=Path)
    parser.add_argument(
        "--require-drained",
        action="store_true",
        help="For stopped writers: require every nonempty journal checkpoint to equal file size",
    )
    args = parser.parse_args()
    result = snapshot(args.container)
    baseline = (
        json.loads(args.baseline.read_text(encoding="utf-8")) if args.baseline else None
    )
    result["require_drained"] = args.require_drained
    result["errors"] = identity_errors(result, baseline, args.require_drained)
    result["passed"] = not result["errors"]
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    print(
        json.dumps(
            {
                "passed": result["passed"],
                "container": result["container"],
                "errors": result["errors"],
                "output": str(args.output),
            }
        )
    )
    return 0 if result["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
