"""Exercise source promotion and interrupted-copy recovery in disposable repos."""

import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
import zipfile

SHELL = shutil.which("pwsh") or shutil.which("powershell")
SCRIPT = Path(__file__).parent / "migration" / "promote_source.ps1"


@unittest.skipUnless(
    os.name == "nt" and SHELL and shutil.which("git"),
    "Windows PowerShell and Git are required",
)
class SourcePromotionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="conpot-promotion-test-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.source = self.root / "source"
        self.destination = self.root / "destination"
        self.backup = self.root / "backup"
        self.backup.mkdir()
        for repo in (self.source, self.destination):
            repo.mkdir()
            self.git(repo, "init", "--quiet")
            for name, text in {
                "a.txt": "source" if repo == self.source else "old",
                "gone.txt": "remove only the tracked old source file",
                "AGENTS.md": str(repo),
                ".env": str(repo),
                "data/state.json": str(repo),
                "artifacts/history.txt": str(repo),
            }.items():
                path = repo / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(text, encoding="utf-8")
            self.git(repo, "add", ".")
        (self.source / "gone.txt").unlink()
        (self.source / "migration").mkdir()
        shutil.copyfile(SCRIPT, self.source / "migration" / "promote_source.ps1")
        with zipfile.ZipFile(self.backup / "primary-source-before.zip", "w") as archive:
            for path in self.destination.rglob("*"):
                if (
                    path.is_file()
                    and ".git" not in path.relative_to(self.destination).parts
                ):
                    archive.write(path, path.relative_to(self.destination))

    def git(self, repo, *args):
        return subprocess.run(
            ["git", "-C", str(repo), *args],
            check=True,
            capture_output=True,
            text=True,
            timeout=20,
        )

    def run_script(self, apply=False):
        args = [
            SHELL,
            "-NoProfile",
            "-NonInteractive",
            "-File",
            str(self.source / "migration" / "promote_source.ps1"),
            "-Destination",
            str(self.destination),
            "-BackupDirectory",
            str(self.backup),
        ]
        if apply:
            args.append("-Apply")
        return subprocess.run(args, capture_output=True, text=True, timeout=30)

    def test_preview_then_apply_preserves_protected_files_and_records_progress(self):
        preview = self.run_script()
        self.assertEqual(preview.returncode, 0, preview.stderr)
        self.assertEqual((self.destination / "a.txt").read_text(), "old")
        self.assertFalse((self.backup / "source-promotion-intent.json").exists())
        result = self.run_script(apply=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual((self.destination / "a.txt").read_text(), "source")
        self.assertFalse((self.destination / "gone.txt").exists())
        for name in ("AGENTS.md", ".env", "data/state.json", "artifacts/history.txt"):
            self.assertEqual(
                (self.destination / name).read_text(), str(self.destination)
            )
        intent = json.loads((self.backup / "source-promotion-intent.json").read_text())
        applied = json.loads(
            (self.backup / "source-promotion-applied.json").read_text()
        )
        self.assertFalse(intent["applied"])
        self.assertTrue(applied["applied"])
        progress = [
            json.loads(line)
            for line in (self.backup / "source-promotion-progress.ndjson")
            .read_text()
            .splitlines()
        ]
        for row in intent["copied"] + intent["removed"]:
            self.assertEqual(
                [entry["status"] for entry in progress if entry["path"] == row["path"]],
                ["started", "verified"],
            )

    def test_interrupted_copy_retains_intent_and_completed_file_progress(self):
        (self.source / "z.txt").write_text("copy will encounter a directory")
        (self.destination / "z.txt").mkdir()
        result = self.run_script(apply=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual((self.destination / "a.txt").read_text(), "source")
        self.assertTrue((self.backup / "source-promotion-intent.json").exists())
        self.assertFalse((self.backup / "source-promotion-applied.json").exists())
        progress_path = self.backup / "source-promotion-progress.ndjson"
        progress = [json.loads(line) for line in progress_path.read_text().splitlines()]
        self.assertIn(
            ("a.txt", "verified"), [(row["path"], row["status"]) for row in progress]
        )
        self.assertEqual(
            (progress[-1]["path"], progress[-1]["status"]), ("z.txt", "failed")
        )
        before = progress_path.read_bytes()
        again = self.run_script(apply=True)
        self.assertNotEqual(again.returncode, 0)
        self.assertEqual(progress_path.read_bytes(), before)

    def test_existing_applied_manifest_is_never_overwritten(self):
        path = self.backup / "source-promotion-applied.json"
        path.write_text("existing audit record", encoding="utf-8")
        result = self.run_script(apply=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(path.read_text(), "existing audit record")
        self.assertEqual((self.destination / "a.txt").read_text(), "old")
        self.assertFalse((self.backup / "source-promotion-intent.json").exists())


if __name__ == "__main__":
    unittest.main()
