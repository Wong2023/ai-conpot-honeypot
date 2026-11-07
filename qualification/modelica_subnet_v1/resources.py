"""Fail-closed resource and elapsed-time limits for isolated qualification."""

import json
import os
from pathlib import Path
import subprocess
import time

import psutil


class ResourceLimitError(RuntimeError):
    pass


class BudgetExceeded(TimeoutError):
    pass


class ExperimentLock:
    """Kernel-released exclusive lock: one qualification runner at a time."""

    def __init__(self, root):
        self.path = Path(root) / "qualification.lock"
        self.stream = None

    def __enter__(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.stream = self.path.open("a+b")
        if self.path.stat().st_size == 0:
            self.stream.write(b"\0")
            self.stream.flush()
        self.stream.seek(0)
        try:
            if os.name == "nt":
                import msvcrt

                msvcrt.locking(self.stream.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(self.stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as error:
            self.stream.close()
            self.stream = None
            raise ResourceLimitError(
                "Another qualification runner holds the exclusive experiment lock"
            ) from error
        return self

    def __exit__(self, *args):
        if self.stream is not None:
            self.stream.seek(0)
            if os.name == "nt":
                import msvcrt

                msvcrt.locking(self.stream.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl

                fcntl.flock(self.stream.fileno(), fcntl.LOCK_UN)
            self.stream.close()
            self.stream = None


class Deadline:
    def __init__(self, seconds, stage="", clock=time.monotonic):
        if seconds <= 0:
            raise ValueError("deadline must be positive")
        self.clock = clock
        self.end = clock() + seconds
        self.stage = stage

    @property
    def remaining_seconds(self):
        return max(0.0, self.end - self.clock())

    def check(self):
        if self.remaining_seconds <= 0:
            raise BudgetExceeded(f"elapsed-time budget exhausted: {self.stage}")


class ResourceGuard:
    def __init__(self, run_dir, config, require_start=True, clock=time.monotonic):
        self.run_dir = Path(run_dir)
        self.config = config
        self.require_start = require_start
        self.clock = clock
        self.low_since = None
        self.last_check = float("-inf")
        self.last_disk = float("-inf")
        self.artifact_bytes = 0
        self.peak_rss = 0
        self.samples = 0
        self.started = False

    def snapshot(self):
        process = psutil.Process()
        rss = 0
        for worker in [process, *process.children(recursive=True)]:
            try:
                rss += worker.memory_info().rss
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                continue
        return {
            "available_bytes": psutil.virtual_memory().available,
            "process_tree_rss_bytes": rss,
            "disk_free_bytes": psutil.disk_usage(self.run_dir.anchor or ".").free,
        }

    def start(self, stage=""):
        snapshot = self.snapshot()
        if (
            self.require_start
            and snapshot["available_bytes"] < self.config.min_available_gib * 2**30
        ):
            raise ResourceLimitError(
                f"{stage}: requires {self.config.min_available_gib:g} GiB available RAM; "
                f"observed {snapshot['available_bytes'] / 2**30:.3f} GiB"
            )
        self.started = True
        self.check(stage, force=True)
        return snapshot

    def check(self, stage="", force=False):
        now = self.clock()
        if not force and now - self.last_check < 0.25:
            return
        self.last_check = now
        snapshot = self.snapshot()
        self.peak_rss = max(self.peak_rss, snapshot["process_tree_rss_bytes"])
        if snapshot["available_bytes"] < self.config.low_available_gib * 2**30:
            if self.low_since is None:
                self.low_since = now
        else:
            self.low_since = None
        if now - self.last_disk >= 5 or force:
            self.artifact_bytes = (
                sum(
                    path.stat().st_size
                    for path in self.run_dir.rglob("*")
                    if path.is_file() and not path.is_symlink()
                )
                if self.run_dir.exists()
                else 0
            )
            self.last_disk = now
        self.run_dir.mkdir(parents=True, exist_ok=True)
        with (self.run_dir / "resources.ndjson").open("a", encoding="utf-8") as stream:
            stream.write(
                json.dumps(
                    {
                        "monotonic": now,
                        "stage": stage,
                        "artifact_bytes": self.artifact_bytes,
                        **snapshot,
                    }
                )
                + "\n"
            )
        self.samples += 1
        if snapshot["process_tree_rss_bytes"] > self.config.max_rss_gib * 2**30:
            raise ResourceLimitError(
                f"{stage}: process-tree RSS exceeds {self.config.max_rss_gib:g} GiB"
            )
        if (
            self.low_since is not None
            and now - self.low_since >= self.config.low_memory_seconds
        ):
            raise ResourceLimitError(
                f"{stage}: available memory below {self.config.low_available_gib:g} GiB for 15 seconds"
            )
        if self.artifact_bytes > self.config.max_artifact_gib * 2**30:
            raise ResourceLimitError(
                f"{stage}: experiment artifacts exceed {self.config.max_artifact_gib:g} GiB"
            )
        if snapshot["disk_free_bytes"] < 2 * 2**30:
            raise ResourceLimitError(f"{stage}: less than 2 GiB free disk")
        return snapshot

    def supervise(self, command, cwd, log, timeout=300, env=None):
        """Monitor a child, stopping only the child process tree on a failed gate."""
        self.start("reference generation")
        deadline = Deadline(timeout, "reference subprocess")
        log = Path(log)
        log.parent.mkdir(parents=True, exist_ok=True)
        with log.open("wb") as output:
            process = subprocess.Popen(
                [str(v) for v in command],
                cwd=cwd,
                env=env,
                stdout=output,
                stderr=subprocess.STDOUT,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            try:
                while process.poll() is None:
                    self.check("reference subprocess")
                    deadline.check()
                    time.sleep(0.1)
                self.check("reference subprocess complete", force=True)
                return process.returncode
            except BaseException:
                try:
                    parent = psutil.Process(process.pid)
                    for child in parent.children(recursive=True):
                        try:
                            child.kill()
                        except psutil.NoSuchProcess:
                            pass
                    parent.kill()
                except psutil.NoSuchProcess:
                    pass
                process.wait(timeout=15)
                raise
