"""Offline checks for pinned model installation, recovery, and API uploads."""

import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parent
SPEC = importlib.util.spec_from_file_location(
    "local_model_initialize", ROOT / "local-model" / "initialize.py"
)
INITIALIZER = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(INITIALIZER)


def artifact(filename, content):
    return {
        "filename": filename,
        "size": len(content),
        "sha256": hashlib.sha256(content).hexdigest(),
    }


class DownloadResponse(io.BytesIO):
    def __init__(self, content, status=200, content_range=None, interrupt_after=None):
        super().__init__(content)
        self.status = status
        self.headers = {}
        if content_range is not None:
            self.headers["Content-Range"] = content_range
        self.interrupt_after = interrupt_after

    def read(self, size=-1):
        if self.interrupt_after is not None:
            remaining = self.interrupt_after - self.tell()
            if remaining <= 0:
                raise OSError("simulated connection interruption")
            size = remaining if size < 0 else min(size, remaining)
        return super().read(size)


class TestArtifactDownloads(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.directory = Path(self.temporary.name)
        self.content = b"GGUF-example-verified-model"
        self.artifact = artifact("model.gguf", self.content)
        self.destination = self.directory / "model.gguf"
        self.partial = self.directory / "model.gguf.part"

    def download(self, attempts=1):
        return INITIALIZER.download_artifact(
            "owner/model", "a" * 40, self.artifact, self.directory, attempts=attempts
        )

    def test_hash_mismatch_never_publishes_or_keeps_complete_corrupt_file(self):
        corrupt = b"!" * len(self.content)
        with patch.object(
            INITIALIZER.urllib.request,
            "urlopen",
            return_value=DownloadResponse(corrupt),
        ):
            with self.assertRaisesRegex(RuntimeError, "SHA-256 mismatch"):
                self.download()
        self.assertFalse(self.destination.exists())
        self.assertFalse(self.partial.exists())

    def test_verified_cached_artifact_needs_no_network(self):
        self.destination.write_bytes(self.content)
        with patch.object(INITIALIZER.urllib.request, "urlopen") as download:
            self.assertEqual(self.download(), self.destination)
        download.assert_not_called()

    def test_range_resume_preserves_prefix_and_verifies_complete_artifact(self):
        prefix = 7
        self.partial.write_bytes(self.content[:prefix])
        response = DownloadResponse(
            self.content[prefix:],
            status=206,
            content_range=f"bytes {prefix}-{len(self.content) - 1}/{len(self.content)}",
        )
        with patch.object(
            INITIALIZER.urllib.request, "urlopen", return_value=response
        ) as download:
            self.download()
        self.assertEqual(download.call_args.args[0].get_header("Range"), "bytes=7-")
        self.assertEqual(self.destination.read_bytes(), self.content)
        self.assertFalse(self.partial.exists())

    def test_server_ignoring_range_replaces_partial_instead_of_appending(self):
        self.partial.write_bytes(b"bad-prefix")
        with patch.object(
            INITIALIZER.urllib.request,
            "urlopen",
            return_value=DownloadResponse(self.content, status=200),
        ):
            self.download()
        self.assertEqual(self.destination.read_bytes(), self.content)
        self.assertFalse(self.partial.exists())

    def test_wrong_range_is_rejected_without_publishing(self):
        self.partial.write_bytes(self.content[:7])
        with patch.object(
            INITIALIZER.urllib.request,
            "urlopen",
            return_value=DownloadResponse(
                self.content[7:], status=206, content_range="bytes 0-18/26"
            ),
        ):
            with self.assertRaisesRegex(RuntimeError, "resume position"):
                self.download()
        self.assertFalse(self.destination.exists())
        self.assertEqual(self.partial.read_bytes(), self.content[:7])

    def test_interrupted_transfer_remains_partial_and_can_resume_next_attempt(self):
        interrupted = DownloadResponse(self.content, interrupt_after=7)
        resumed = DownloadResponse(
            self.content[7:],
            status=206,
            content_range=f"bytes 7-{len(self.content) - 1}/{len(self.content)}",
        )
        with (
            patch.object(
                INITIALIZER.urllib.request,
                "urlopen",
                side_effect=[interrupted, resumed],
            ) as download,
            patch.object(INITIALIZER.time, "sleep"),
        ):
            self.download(attempts=2)
        self.assertIsNone(download.call_args_list[0].args[0].get_header("Range"))
        self.assertEqual(
            download.call_args_list[1].args[0].get_header("Range"), "bytes=7-"
        )
        self.assertEqual(self.destination.read_bytes(), self.content)

    def test_exhausted_interrupted_transfer_never_publishes(self):
        with patch.object(
            INITIALIZER.urllib.request,
            "urlopen",
            return_value=DownloadResponse(self.content, interrupt_after=7),
        ):
            with self.assertRaisesRegex(RuntimeError, "interruption"):
                self.download()
        self.assertFalse(self.destination.exists())
        self.assertEqual(self.partial.read_bytes(), self.content[:7])

    def test_artifact_cannot_escape_cache_directory(self):
        self.artifact["filename"] = "../outside.gguf"
        with patch.object(INITIALIZER.urllib.request, "urlopen") as download:
            with self.assertRaisesRegex(ValueError, "plain filenames"):
                self.download()
        download.assert_not_called()


class TestPinnedModelfile(unittest.TestCase):
    def test_representative_template_preserves_stops_and_numeric_parameters(self):
        # Exercise the representative tracked template without requiring a
        # network download of the separately hash-locked author artifact.
        original = (ROOT / "Modelfile_abs").read_text(encoding="utf-8")
        _, separator, rest = original.partition("\n")
        self.assertTrue(separator)
        text = "FROM model.gguf\n" + rest
        template, parameters = INITIALIZER.parse_modelfile(text, "model.gguf")
        self.assertIn("{{ if .Messages }}", template)
        self.assertIn("<|start_header_id|>", template)
        self.assertEqual(
            parameters["stop"],
            ["<|start_header_id|>", "<|end_header_id|>", "<|eot_id|>", "<|eom_id|>"],
        )
        self.assertEqual(parameters["temperature"], 1.5)
        self.assertEqual(parameters["min_p"], 0.1)

    def test_unexpected_source_or_instruction_is_rejected(self):
        for text in (
            'FROM other.gguf\nTEMPLATE """template"""',
            'FROM model.gguf\nTEMPLATE """template"""\nSYSTEM unexpected',
            'FROM model.gguf\nTEMPLATE """template"""\nPARAMETER stop',
        ):
            with self.subTest(text=text), self.assertRaises(ValueError):
                INITIALIZER.parse_modelfile(text, "model.gguf")

    def test_release_lock_pins_revision_and_content_hashes(self):
        lock = json.loads(INITIALIZER.LOCK_PATH.read_text(encoding="utf-8"))
        self.assertRegex(lock["revision"], r"^[0-9a-f]{40}$")
        for name in ("weights", "modelfile"):
            with self.subTest(artifact=name):
                entry = lock[name]
                self.assertRegex(entry["sha256"], r"^[0-9a-f]{64}$")
                self.assertGreater(entry["size"], 0)
                self.assertEqual(Path(entry["filename"]).name, entry["filename"])


class FakeOllama:
    def __init__(self):
        self.digest = None
        self.wait = Mock()
        self.import_model = Mock(side_effect=self._import)
        self.warm = Mock()

    def _import(self, *args):
        self.digest = "sha256:imported-manifest"

    def model_digest(self, model):
        return self.digest


class TestInstallationLifecycle(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.directory = Path(self.temporary.name)
        self.weights = self.directory / "model.gguf"
        self.weights.write_bytes(b"small model fixture")
        self.modelfile = self.directory / "Modelfile"
        self.modelfile.write_text(
            'FROM model.gguf\nTEMPLATE """{{ .Prompt }}"""\n'
            'PARAMETER stop "<|eot_id|>"\nPARAMETER temperature 1.5\n',
            encoding="utf-8",
        )
        self.lock = {
            "repository": "owner/model",
            "revision": "a" * 40,
            "model_name": "honeypot-test",
            "weights": artifact(self.weights.name, self.weights.read_bytes()),
            "modelfile": artifact(self.modelfile.name, self.modelfile.read_bytes()),
        }
        self.server = FakeOllama()
        self.marker = self.directory / "installed.json"

    def initialize(self, context=4096):
        INITIALIZER.initialize(self.lock, self.directory, self.server, context)

    def install(self, context=4096):
        with patch.object(
            INITIALIZER,
            "download_artifact",
            side_effect=[self.weights, self.modelfile],
        ) as download:
            self.initialize(context)
        return download

    def test_successful_import_warms_model_and_records_revision_and_digest(self):
        self.install()
        self.server.wait.assert_called_once_with()
        self.server.warm.assert_called_once_with("honeypot-test", 4096)
        imported_parameters = self.server.import_model.call_args.args[3]
        self.assertEqual(imported_parameters["num_ctx"], 4096)
        self.assertEqual(imported_parameters["stop"], ["<|eot_id|>"])
        marker = json.loads(self.marker.read_text(encoding="utf-8"))
        self.assertEqual(marker["revision"], self.lock["revision"])
        self.assertEqual(marker["digest"], self.server.digest)

    def test_restart_with_matching_installation_is_offline_and_still_warms(self):
        self.install()
        self.weights.unlink()
        self.modelfile.unlink()
        self.server.import_model.reset_mock()
        self.server.warm.reset_mock()
        with patch.object(
            INITIALIZER,
            "download_artifact",
            side_effect=AssertionError("offline startup must not download"),
        ) as download:
            self.initialize()
        download.assert_not_called()
        self.server.import_model.assert_not_called()
        self.server.warm.assert_called_once_with("honeypot-test", 4096)

    def test_missing_or_replaced_server_model_invalidates_success_marker(self):
        for digest in (None, "sha256:unexpected-model"):
            with self.subTest(digest=digest):
                self.install()
                self.server.digest = digest
                self.server.import_model.reset_mock()
                download = self.install()
                self.assertEqual(download.call_count, 2)
                self.server.import_model.assert_called_once()
                marker = json.loads(self.marker.read_text(encoding="utf-8"))
                self.assertEqual(marker["digest"], "sha256:imported-manifest")

    def test_context_change_reimports_instead_of_reusing_old_configuration(self):
        self.install()
        old_marker = json.loads(self.marker.read_text(encoding="utf-8"))
        self.server.import_model.reset_mock()
        self.install(context=8192)
        self.server.import_model.assert_called_once()
        self.assertEqual(self.server.import_model.call_args.args[3]["num_ctx"], 8192)
        new_marker = json.loads(self.marker.read_text(encoding="utf-8"))
        self.assertNotEqual(new_marker["fingerprint"], old_marker["fingerprint"])

    def test_failed_reconfiguration_removes_previous_success_marker(self):
        self.install()
        self.server.import_model.side_effect = RuntimeError("simulated failed import")
        with self.assertRaisesRegex(RuntimeError, "failed import"):
            self.install(context=8192)
        self.assertFalse(self.marker.exists())

    def test_missing_imported_model_does_not_write_success_marker(self):
        self.server.import_model.side_effect = None
        with self.assertRaisesRegex(RuntimeError, "missing from Ollama"):
            self.install()
        self.assertFalse(self.marker.exists())
        self.server.warm.assert_not_called()

    def test_failed_first_warmup_does_not_write_success_marker(self):
        self.server.warm.side_effect = RuntimeError("simulated warmup failure")
        with self.assertRaisesRegex(RuntimeError, "warmup failure"):
            self.install()
        self.assertFalse(self.marker.exists())

    def test_invalid_context_fails_before_network_or_installation(self):
        for context in (511, 131073):
            with self.subTest(context=context), self.assertRaises(ValueError):
                self.initialize(context)
        self.server.wait.assert_not_called()
        self.server.import_model.assert_not_called()


class TestOllamaApi(unittest.TestCase):
    def test_blob_upload_streams_bytes_with_explicit_content_length(self):
        received = {}

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                received["path"] = self.path
                received["length"] = self.headers.get("Content-Length")
                received["type"] = self.headers.get("Content-Type")
                received["transfer_encoding"] = self.headers.get("Transfer-Encoding")
                received["body"] = self.rfile.read(int(received["length"]))
                self.send_response(201)
                self.send_header("Content-Length", "0")
                self.end_headers()

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.addCleanup(server.server_close)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 5)
        self.addCleanup(server.shutdown)
        content = bytes(range(256)) * 512
        stream = io.BytesIO(content)
        source = Mock(wraps=stream)
        api = INITIALIZER.Ollama(f"http://127.0.0.1:{server.server_port}")
        result = api.request(
            "POST", "/api/blobs/sha256:fixture", file=source, size=len(content)
        )
        self.assertEqual(result, {})
        self.assertEqual(received["path"], "/api/blobs/sha256:fixture")
        self.assertEqual(received["length"], str(len(content)))
        self.assertEqual(received["type"], "application/octet-stream")
        self.assertIsNone(received["transfer_encoding"])
        self.assertEqual(received["body"], content)
        self.assertGreater(source.read.call_count, 1)
        self.assertTrue(
            all(0 < call.args[0] < len(content) for call in source.read.call_args_list)
        )

    def test_missing_blob_is_uploaded_then_created_with_verified_digest(self):
        with tempfile.TemporaryDirectory() as directory:
            weights = Path(directory) / "model.gguf"
            weights.write_bytes(b"model fixture")
            lock = {
                "model_name": "test-model",
                "weights": artifact(weights.name, weights.read_bytes()),
            }
            uploaded = []

            def request(method, path, payload=None, **kwargs):
                if method == "HEAD":
                    return None
                if "file" in kwargs:
                    uploaded.append((kwargs["file"].read(), kwargs["size"]))
                    return {}
                return {"status": "success"}

            api = INITIALIZER.Ollama("http://ollama:11434")
            with patch.object(api, "request", side_effect=request) as requests:
                api.import_model(lock, weights, "template", {"num_ctx": 4096})
            self.assertEqual(uploaded, [(b"model fixture", len(b"model fixture"))])
            create = requests.call_args_list[-1]
            self.assertEqual(create.args[:2], ("POST", "/api/create"))
            self.assertEqual(
                create.args[2]["files"],
                {"model.gguf": "sha256:" + lock["weights"]["sha256"]},
            )
            self.assertFalse(create.args[2]["stream"])


SHELL = shutil.which("sh")
if os.name == "nt" and Path("C:/Program Files/Git/bin/sh.exe").is_file():
    SHELL = "C:/Program Files/Git/bin/sh.exe"
POWERSHELL = shutil.which("pwsh") or shutil.which("powershell")


class StartupWrapperChecks:
    """Run entrypoints with a shell function intercepting every Docker call."""

    shell_mock = r"""
docker() {
    printf '%s\t' "$@" >> "$MOCK_DOCKER_LOG"
    printf '\n' >> "$MOCK_DOCKER_LOG"
    if [ "$1" = info ]; then printf 'linux\n'; return 0; fi
    if [ "$1" = compose ] && [ "${2:-}" = version ]; then
        printf '2.40.3\n'; return 0
    fi
    for argument do
        if [ "$argument" = "$MOCK_DOCKER_FAIL" ]; then return 23; fi
    done
    return 0
}
startup_script=$1
shift
. "$startup_script"
"""
    powershell_mock = r"""
function global:docker {
    $commandArguments = @($args)
    Add-Content -LiteralPath $env:MOCK_DOCKER_LOG -Value ($commandArguments -join "`t")
    $global:LASTEXITCODE = 0
    if ($commandArguments[0] -eq 'info') { 'linux'; return }
    if ($commandArguments[0] -eq 'compose' -and $commandArguments[1] -eq 'version') {
        '2.40.3'; return
    }
    if ($env:MOCK_DOCKER_FAIL -and $commandArguments -contains $env:MOCK_DOCKER_FAIL) {
        $global:LASTEXITCODE = 23
    }
}
$scriptArguments = @(ConvertFrom-Json $env:MOCK_SCRIPT_ARGUMENTS)
$scriptOptions = @{}
for ($index = 0; $index -lt $scriptArguments.Count; $index++) {
    switch ($scriptArguments[$index]) {
        '-HoneypotOnly' { $scriptOptions.HoneypotOnly = $true }
        '-WithOriginal' { $scriptOptions.WithOriginal = $true }
        '-NoBuild' { $scriptOptions.NoBuild = $true }
        '-WaitTimeout' { $index++; $scriptOptions.WaitTimeout = [int]$scriptArguments[$index] }
        default { throw "Unsupported test argument: $($scriptArguments[$index])" }
    }
}
& $env:MOCK_SCRIPT @scriptOptions
exit $LASTEXITCODE
"""

    def run_wrapper(self, arguments, fail=""):
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary)
            log = directory / "docker-calls.txt"
            environment = dict(os.environ)
            environment.update(MOCK_DOCKER_LOG=str(log), MOCK_DOCKER_FAIL=fail)
            if self.kind == "shell":
                script = ROOT / "start-local.sh"
                command = [SHELL, "-c", self.shell_mock, str(script), str(script)]
                command.extend(arguments)
            else:
                script = ROOT / "start-local.ps1"
                harness = directory / "mock-docker.ps1"
                harness.write_text(self.powershell_mock, encoding="utf-8")
                environment.update(
                    MOCK_SCRIPT=str(script), MOCK_SCRIPT_ARGUMENTS=json.dumps(arguments)
                )
                command = [
                    POWERSHELL,
                    "-NoProfile",
                    "-NonInteractive",
                    "-ExecutionPolicy",
                    "Bypass",
                    "-File",
                    str(harness),
                ]
            result = subprocess.run(
                command,
                cwd=directory,
                env=environment,
                capture_output=True,
                text=True,
                timeout=30,
                check=False,
            )
            calls = (
                [line.rstrip("\t").split("\t") for line in log.read_text().splitlines()]
                if log.exists()
                else []
            )
        return result, calls

    def compose_commands(self, calls):
        prefix = [
            "compose",
            "-f",
            "docker-compose.yml",
            "-f",
            "docker-compose.local.yml",
        ]
        self.assertEqual(
            calls[:2],
            [["info", "--format", "{{.OSType}}"], ["compose", "version", "--short"]],
        )
        commands = []
        for call in calls[2:]:
            self.assertEqual(call[: len(prefix)], prefix)
            commands.append(call[len(prefix) :])
        return commands

    def test_default_builds_full_stack_before_model_check_and_dashboard_import(self):
        result, calls = self.run_wrapper([])
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        commands = self.compose_commands(calls)
        self.assertEqual(commands[0], ["config", "--quiet"])
        up = commands[1]
        self.assertEqual(up[0], "up")
        self.assertIn("--build", up)
        self.assertIn("--wait", up)
        self.assertEqual(up[up.index("--wait-timeout") + 1], "1800")
        self.assertEqual(
            up[-4:],
            ["aiconpot", "elasticsearch", "logstash", "kibana"],
        )
        self.assertEqual(
            commands[2],
            [
                "run",
                "--rm",
                "--no-deps",
                "--entrypoint",
                "python",
                "model-init",
                "/opt/local-model/check.py",
            ],
        )
        self.assertEqual(
            commands[3], ["run", "--rm", "--no-deps", "dashboard-importer"]
        )
        self.assertEqual(
            commands[4:], [["port", "aiconpot", "9999"], ["port", "kibana", "5601"]]
        )

    def test_honeypot_only_no_build_excludes_elk_and_dashboard_import(self):
        arguments = (
            ["--honeypot-only", "--no-build", "--timeout", "120"]
            if self.kind == "shell"
            else ["-HoneypotOnly", "-NoBuild", "-WaitTimeout", "120"]
        )
        result, calls = self.run_wrapper(arguments)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        commands = self.compose_commands(calls)
        up = commands[1]
        self.assertNotIn("--build", up)
        self.assertEqual(up[-1], "aiconpot")
        self.assertEqual(up[up.index("--wait-timeout") + 1], "120")
        self.assertNotIn("conpot-original", up)
        self.assertNotIn("elasticsearch", up)
        self.assertEqual(len(commands), 4)
        self.assertIn("check.py", commands[2][-1])
        self.assertEqual(commands[3], ["port", "aiconpot", "9999"])

    def test_original_is_explicit_opt_in(self):
        option = "--with-original" if self.kind == "shell" else "-WithOriginal"
        result, calls = self.run_wrapper([option])
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("conpot-original", self.compose_commands(calls)[1])

    def test_original_and_honeypot_only_are_rejected_together(self):
        options = (
            ["--with-original", "--honeypot-only"]
            if self.kind == "shell"
            else ["-WithOriginal", "-HoneypotOnly"]
        )
        result, _calls = self.run_wrapper(options)
        self.assertNotEqual(result.returncode, 0)

    def test_failed_native_startup_stops_before_model_check(self):
        result, calls = self.run_wrapper([], fail="up")
        self.assertNotEqual(result.returncode, 0)
        commands = self.compose_commands(calls)
        self.assertEqual(len(commands), 2)
        self.assertEqual(commands[-1][0], "up")
        self.assertNotIn("are ready", result.stdout)


@unittest.skipUnless(SHELL, "POSIX shell unavailable")
class TestShellStartupWrapper(StartupWrapperChecks, unittest.TestCase):
    kind = "shell"


@unittest.skipUnless(POWERSHELL, "PowerShell unavailable")
class TestPowerShellStartupWrapper(StartupWrapperChecks, unittest.TestCase):
    kind = "powershell"


if __name__ == "__main__":
    unittest.main()
