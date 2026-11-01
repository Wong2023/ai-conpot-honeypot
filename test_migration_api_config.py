"""Offline hosted-API configuration and request-boundary regressions.

Compose is rendered with dummy credentials; no Docker daemon or provider is used.
The real engine and SDK run against an in-memory HTTP transport.
"""

import importlib.util
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from types import ModuleType
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parent
OPENAI_BASE_URL = "https://api.openai.com/v1/"
FIXTURE_BASE_URL = ""
FIXTURE_MODEL = "gpt-4o-mini"
FIXTURE_KEY = "offline-test-credential"


class TestApiCompose(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.directory = Path(self.temporary.name)
        self.env_file = self.directory / "provider.env"
        self.env_file.write_text(
            f"OPENAI_API_KEY={FIXTURE_KEY}\n"
            f"AI_MODEL={FIXTURE_MODEL}\n"
            f"AI_BASE_URL={FIXTURE_BASE_URL}\n",
            encoding="utf-8",
        )
        self.empty_file = self.directory / "empty.env"
        self.empty_file.write_text("", encoding="utf-8")
        self.docker = shutil.which("docker")
        self.assertIsNotNone(
            self.docker, "Docker Compose CLI is required; no daemon is used"
        )

    def render(self, env_file=None, compose_file=None, with_original=False):
        environment = dict(os.environ)
        environment.update(
            {
                "AICONPOT_API_ENV_FILE": str(env_file or self.env_file),
                "AICONPOT_ENV_FILE": str(env_file or self.env_file),
                "COMPOSE_DISABLE_ENV_FILE": "1",
                "COMPOSE_PROFILES": "original" if with_original else "",
                # A process-level model must not replace the dedicated env file.
                "OPENAI_API_KEY": "wrong-process-key",
                "AI_MODEL": "wrong-process-model",
                "AI_BASE_URL": "http://wrong-process.invalid/v1",
            }
        )
        return subprocess.run(
            [
                self.docker,
                "compose",
                "--env-file",
                str(self.empty_file),
                "-f",
                str(compose_file or ROOT / "migration" / "compose.api.yml"),
                "config",
                "--format",
                "json",
            ],
            cwd=ROOT,
            env=environment,
            text=True,
            capture_output=True,
            timeout=30,
            check=False,
        )

    def config(self):
        result = self.render()
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def test_dedicated_required_env_file_wins_over_process_configuration(self):
        config = self.config()
        environment = config["services"]["aiconpot"]["environment"]
        self.assertEqual(environment["OPENAI_API_KEY"], FIXTURE_KEY)
        self.assertEqual(environment["AI_MODEL"], FIXTURE_MODEL)
        self.assertEqual(environment["AI_BASE_URL"], FIXTURE_BASE_URL)
        self.assertEqual(environment["STATE_FILE_PATH"], "/data/factory_state.json")
        for name in ("http_proxy", "https_proxy", "HTTP_PROXY", "HTTPS_PROXY"):
            self.assertEqual(environment[name], "")

        missing = self.render(self.directory / "missing.env")
        self.assertNotEqual(missing.returncode, 0)
        self.assertIn("missing.env", missing.stderr)

    def test_full_stack_selects_explicit_provider_file_without_configuring_original(
        self,
    ):
        result = self.render(
            compose_file=ROOT / "docker-compose.yml", with_original=True
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        config = json.loads(result.stdout)
        environment = config["services"]["aiconpot"]["environment"]
        self.assertEqual(environment["OPENAI_API_KEY"], FIXTURE_KEY)
        self.assertEqual(environment["AI_MODEL"], FIXTURE_MODEL)
        self.assertEqual(environment["AI_BASE_URL"], FIXTURE_BASE_URL)
        original = config["services"]["conpot-original"].get("environment") or {}
        self.assertFalse(
            {"OPENAI_API_KEY", "AI_MODEL", "AI_BASE_URL"} & original.keys()
        )

    def test_stack_has_only_isolated_storage_and_no_local_model_dependencies(self):
        config = self.config()
        self.assertEqual(set(config["services"]), {"aiconpot", "data-init"})
        service = config["services"]["aiconpot"]
        self.assertEqual(set(service["depends_on"]), {"data-init"})
        self.assertNotIn("local", service["image"])
        mounts = {
            item["target"]: Path(item["source"]).resolve()
            for item in service["volumes"]
        }
        self.assertEqual(
            mounts,
            {
                "/data": (ROOT / "data/migration-api/runtime").resolve(),
                "/etc/conpot/aiconpot.cfg": (ROOT / "config/aiconpot.cfg").resolve(),
            },
        )
        initialization = config["services"]["data-init"]
        self.assertEqual(initialization["network_mode"], "none")
        self.assertEqual(
            Path(initialization["volumes"][0]["source"]).resolve(), mounts["/data"]
        )
        self.assertEqual(set(service["networks"]), {"api"})
        network = config["networks"]["api"]
        self.assertFalse(network.get("internal", False))
        self.assertFalse(network.get("external", False))
        self.assertEqual(Path(service["build"]["context"]).resolve(), ROOT.resolve())

    def test_published_endpoints_are_localhost_only(self):
        ports = self.config()["services"]["aiconpot"]["ports"]
        self.assertEqual(
            {(str(item["published"]), item["target"]) for item in ports},
            {("28080", 9999), ("25020", 5020), ("2102", 10201)},
        )
        self.assertTrue(all(item["host_ip"] == "127.0.0.1" for item in ports))


class TestApiPrivacy(unittest.TestCase):
    def test_git_ignores_credentials_and_thesis_but_keeps_shared_context(self):
        # Use an independent temporary repository, never the user's index.
        with tempfile.TemporaryDirectory() as directory:
            destination = Path(directory)
            shutil.copyfile(ROOT / ".gitignore", destination / ".gitignore")
            subprocess.run(
                ["git", "init", "--quiet", str(destination)],
                capture_output=True,
                text=True,
                check=True,
                timeout=15,
            )
            result = subprocess.run(
                [
                    "git",
                    "-C",
                    str(destination),
                    "check-ignore",
                    "--no-index",
                    "--stdin",
                    "-z",
                ],
                input=(
                    ".env.api\0docs/thesis/private.md\0"
                    "AGENTS.md\0migration/api.env.example\0"
                ),
                capture_output=True,
                text=True,
                check=False,
                timeout=15,
            )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(
            set(result.stdout.rstrip("\0").split("\0")),
            {".env.api", "docs/thesis/private.md"},
        )

    def test_docker_context_excludes_private_credentials_and_thesis(self):
        patterns = {
            line.strip().strip("/")
            for line in (ROOT / ".dockerignore")
            .read_text(encoding="utf-8")
            .splitlines()
            if line.strip() and not line.lstrip().startswith("#")
        }
        self.assertIn(".env.*", patterns)
        self.assertIn("docs/thesis", patterns)
        self.assertNotIn("!docs/thesis", patterns)
        self.assertNotIn("!.env.api", patterns)
        self.assertNotIn("AGENTS.md", patterns)


class HostedSdkFixture(unittest.TestCase):
    def setUp(self):
        # Import dependencies only for SDK tests so config checks also run on
        # a Windows host without the complete Linux Conpot dependency tree.
        import httpx

        self.httpx = httpx
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.requests = []
        self.response_status = 200
        self.raise_timeout = False
        self.response_content = json.dumps(
            {
                "actual": {"30001": 70.1, "30002": 2.9, "30003": 75.1},
                "pumps": {"1": 0, "2": 0},
            }
        )
        self.logger = ModuleType("conpot.core.unified_logger")
        for name in (
            "log_hacker_action",
            "log_plant_state_change",
            "log_ai_telemetry",
            "log_cache_telemetry",
            "log_session_summary",
            "log_plant_observation",
        ):
            setattr(self.logger, name, Mock())
        self.logger.get_plant_state_snapshot = Mock(return_value={})
        self.plant = self.load_engine()
        self.assertIsNotNone(self.plant.client)
        self.state = self.plant._normalize_state(
            {"analog_inputs": {"30001": 70.0, "30002": 2.8, "30003": 75.0}}
        )
        self.plant.save_permanent_state(self.state)

    def load_engine(self, options=None):
        import openai

        transport = self.httpx.MockTransport(self.respond)
        real_client = self.httpx.Client
        sdk_constructor = openai.OpenAI
        http_options = []
        self.client_arguments = []

        class MockedClient(real_client):
            def __init__(self, **kwargs):
                http_options.append(kwargs.copy())
                super().__init__(transport=transport, **kwargs)

        def construct_client(**kwargs):
            self.client_arguments.append(kwargs.copy())
            return sdk_constructor(**kwargs)

        spec = importlib.util.spec_from_file_location(
            "hosted_api_fixture", ROOT / "conpot/protocols/modbus/ai_honeypot.py"
        )
        plant = importlib.util.module_from_spec(spec)
        previous_logger = sys.modules.get("conpot.core.unified_logger")
        sys.modules["conpot.core.unified_logger"] = self.logger
        try:
            with (
                patch.dict(
                    os.environ,
                    {
                        "OPENAI_API_KEY": FIXTURE_KEY,
                        "AI_BASE_URL": FIXTURE_BASE_URL,
                        "AI_MODEL": FIXTURE_MODEL,
                        "STATE_FILE_PATH": str(
                            Path(self.temporary.name) / "plant.json"
                        ),
                        "CONPOT_DISABLE_PHYSICS_THREAD": "1",
                        "SESSION_SUMMARY_MIN_EVENTS": "1",
                    },
                ),
                patch.object(self.httpx, "Client", MockedClient),
                patch.object(openai, "OpenAI", construct_client),
            ):
                os.environ.pop("AI_REQUEST_TIMEOUT_SECONDS", None)
                os.environ.pop("AI_MAX_RETRIES", None)
                os.environ.pop("OPENAI_BASE_URL", None)
                os.environ.update(options or {})
                spec.loader.exec_module(plant)
        finally:
            self.restore_logger_module(previous_logger)
        if plant.client is not None:
            self.addCleanup(plant.client.close)
            self.assertTrue(http_options)
            self.assertTrue(
                all(item.get("trust_env") is False for item in http_options)
            )
        return plant

    @staticmethod
    def restore_logger_module(previous):
        if previous is None:
            sys.modules.pop("conpot.core.unified_logger", None)
        else:
            sys.modules["conpot.core.unified_logger"] = previous

    def respond(self, request):
        self.requests.append(request)
        if self.raise_timeout:
            raise self.httpx.ReadTimeout("Offline timeout fixture", request=request)
        if self.response_status != 200:
            return self.httpx.Response(
                self.response_status,
                json={
                    "error": {
                        "message": "Offline unauthorized fixture",
                        "type": "invalid_request_error",
                    }
                },
            )
        return self.httpx.Response(
            200,
            json={
                "id": "offline-completion",
                "object": "chat.completion",
                "created": 1,
                "model": FIXTURE_MODEL,
                "choices": [
                    {
                        "index": 0,
                        "message": {
                            "role": "assistant",
                            "content": self.response_content,
                        },
                        "finish_reason": "stop",
                    }
                ],
                "usage": {
                    "prompt_tokens": 40,
                    "completion_tokens": 20,
                    "total_tokens": 60,
                },
            },
        )

    def request_payload(self):
        self.assertEqual(len(self.requests), 1)
        request = self.requests[0]
        self.assertEqual(request.method, "POST")
        self.assertEqual(str(request.url), OPENAI_BASE_URL + "chat/completions")
        self.assertEqual(request.headers["authorization"], f"Bearer {FIXTURE_KEY}")
        payload = json.loads(request.content)
        self.assertEqual(payload["model"], FIXTURE_MODEL)
        self.assertEqual(
            [message["role"] for message in payload["messages"]], ["system", "user"]
        )
        return payload


class TestHostedSdkRequests(HostedSdkFixture):
    def advance(self):
        from conpot.core.plant_models import OpenAIBackend

        request = self.plant._store().request(15)
        backend = OpenAIBackend(self.plant.client)
        result = backend.advance(request)
        self.plant._store().commit(request, result)
        return result

    def test_complete_transition_uses_json_zero_temperature_and_output_cap(self):
        result = self.advance()
        payload = self.request_payload()
        self.assertEqual(payload["response_format"], {"type": "json_object"})
        self.assertEqual(payload["temperature"], 0)
        self.assertEqual(payload["max_tokens"], 512)
        self.assertEqual(result["actual"]["30001"], 70.1)
        self.assertNotIn("Do not advance time again", payload["messages"][0]["content"])

    def test_invalid_and_partial_responses_are_rejected(self):
        for response in ("{}", '{"actual":{}}', '{"actual":NaN}'):
            with self.subTest(response=response):
                self.response_content = response
                with self.assertRaises(ValueError):
                    self.advance()
        self.assertEqual(self.plant._store().snapshot(True)["actual"]["30001"], 70)

    def test_authentication_failure_is_not_retried(self):
        self.response_status = 401
        with self.assertRaises(Exception):
            self.advance()
        self.assertEqual(len(self.requests), 1)

    def test_rate_limit_is_not_retried_by_sdk(self):
        self.response_status = 429
        with self.assertRaises(Exception):
            self.advance()
        self.assertEqual(len(self.requests), 1)

    def test_timeout_preserves_actual_state(self):
        self.raise_timeout = True
        with self.assertRaises(Exception):
            self.advance()
        self.assertEqual(len(self.requests), 1)
        self.assertEqual(self.plant._store().snapshot(True)["actual"]["30001"], 70)


class TestSdkRequestOptions(HostedSdkFixture):
    def test_default_limits_are_explicit(self):
        self.assertEqual(self.client_arguments[0]["timeout"], 30)
        self.assertEqual(self.client_arguments[0]["max_retries"], 0)

    def test_configured_timeout_is_preserved(self):
        plant = self.load_engine({"AI_REQUEST_TIMEOUT_SECONDS": "12.5"})
        self.assertEqual(plant.client.timeout, 12.5)

    def test_bad_options_disable_client_without_printing_values(self):
        for value in ("0", "nan", "PRIVATE_OPTION_VALUE"):
            capture = io.StringIO()
            with patch("sys.stdout", capture):
                plant = self.load_engine({"AI_REQUEST_TIMEOUT_SECONDS": value})
            self.assertIsNone(plant.client)
            self.assertNotIn(value, capture.getvalue())


if __name__ == "__main__":
    unittest.main()
