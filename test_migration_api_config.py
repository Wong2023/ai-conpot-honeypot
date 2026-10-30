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

    def render(self, env_file=None, compose_file=None):
        environment = dict(os.environ)
        environment.update(
            {
                "AICONPOT_API_ENV_FILE": str(env_file or self.env_file),
                "AICONPOT_ENV_FILE": str(env_file or self.env_file),
                "COMPOSE_DISABLE_ENV_FILE": "1",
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
        result = self.render(compose_file=ROOT / "docker-compose.yml")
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
                "30001": 70.1,
                "30002": 2.9,
                "30003": 75.1,
                "engineer_comment": "Offline fixture.",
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
    def test_empty_base_url_uses_openai_and_records_sdk_usage(self):
        with patch("sys.stdout", new_callable=io.StringIO):
            self.plant._ai_refresh_worker(self.state, 0.0, {"session_id": "offline"})
        payload = self.request_payload()
        self.assertEqual(payload["response_format"], {"type": "json_object"})
        self.assertEqual(self.plant.AI_BASE_URL, "")
        self.assertIsNone(self.client_arguments[0]["base_url"])
        self.assertEqual(str(self.plant.client.base_url), OPENAI_BASE_URL)
        telemetry = self.logger.log_ai_telemetry.call_args.kwargs
        self.assertEqual(telemetry["status"], "success")
        self.assertEqual(telemetry["base_url"], OPENAI_BASE_URL.rstrip("/"))
        self.assertEqual(telemetry["model"], FIXTURE_MODEL)
        self.assertEqual(telemetry["total_tokens"], 60)
        self.assertEqual(
            telemetry["extra"]["ai_application"],
            {
                "applied": True,
                "applied_sensors": ["30001", "30002", "30003"],
                "stale_sensors": [],
            },
        )
        self.assertAlmostEqual(
            self.plant.load_permanent_state()["analog_inputs"]["30001"], 70.1
        )
        self.assertFalse(self.plant.AI_IN_FLIGHT)

    def test_explicit_compatible_endpoint_is_preserved_without_using_network(self):
        endpoint = "https://compatible-provider.example/v1/"
        plant = self.load_engine({"AI_BASE_URL": endpoint})
        with patch("sys.stdout", new_callable=io.StringIO):
            plant._ai_refresh_worker(self.state, 0.0, {"session_id": "offline"})
        self.assertEqual(self.client_arguments[0]["base_url"], endpoint)
        self.assertEqual(len(self.requests), 1)
        self.assertEqual(str(self.requests[0].url), endpoint + "chat/completions")
        self.assertEqual(
            json.loads(self.requests[0].content)["response_format"],
            {"type": "json_object"},
        )
        self.assertEqual(
            self.logger.log_ai_telemetry.call_args.kwargs["base_url"], endpoint
        )

    def test_summary_uses_the_same_provider_with_plain_text_completion(self):
        self.response_content = "The session read the temperature using Modbus."
        events = [
            {
                "event_type": "ics_request",
                "network": {"protocol": "modbus"},
                "ics": {
                    "request_type": "READ",
                    "function_name": "Read Input Registers",
                },
            }
        ]
        with (
            patch.object(self.plant, "_collect_session_events", return_value=events),
            patch("sys.stdout", new_callable=io.StringIO),
        ):
            self.plant._session_summary_worker(
                {"session_id": "offline"}, "session_closed", 10.0
            )
        payload = self.request_payload()
        self.assertNotIn("response_format", payload)
        summary = self.logger.log_session_summary.call_args.kwargs
        self.assertEqual(summary["status"], "success")
        self.assertEqual(summary["summary_text"], self.response_content)
        self.assertEqual(summary["model"], FIXTURE_MODEL)
        self.assertEqual(summary["read_count"], 1)
        self.assertEqual(summary["extra"]["summary_origin"], "model")

    def test_provider_rejection_keeps_cached_state_and_clears_single_flight(self):
        self.response_status = 401
        self.plant.AI_IN_FLIGHT = True
        with patch("sys.stdout", new_callable=io.StringIO):
            self.plant._ai_refresh_worker(self.state, 0.0, {"session_id": "offline"})
        self.request_payload()
        self.assertFalse(self.plant.AI_IN_FLIGHT)
        self.assertEqual(
            self.plant.load_permanent_state()["analog_inputs"],
            self.state["analog_inputs"],
        )
        self.assertEqual(
            self.logger.log_ai_telemetry.call_args.kwargs["status"], "error"
        )

    def test_empty_object_is_not_recorded_as_an_applied_model_result(self):
        self.response_content = "{}"
        with patch("sys.stdout", new_callable=io.StringIO):
            self.plant._ai_refresh_worker(self.state, 0.0, {"session_id": "offline"})
        self.request_payload()
        application = self.logger.log_ai_telemetry.call_args.kwargs["extra"][
            "ai_application"
        ]
        self.assertEqual(
            application,
            {"applied": False, "applied_sensors": [], "stale_sensors": []},
        )
        restored = self.plant.load_permanent_state()["analog_inputs"]
        for sensor, expected in self.state["analog_inputs"].items():
            self.assertAlmostEqual(restored[sensor], expected)

    def test_all_stale_sensors_are_preserved_and_not_recorded_as_applied(self):
        newer = self.plant._normalize_state(
            {"analog_inputs": {"30001": 80.0, "30002": 3.2, "30003": 60.0}}
        )
        self.plant.save_permanent_state(newer)
        with patch("sys.stdout", new_callable=io.StringIO):
            self.plant._ai_refresh_worker(self.state, 0.0, {"session_id": "offline"})
        self.request_payload()
        application = self.logger.log_ai_telemetry.call_args.kwargs["extra"][
            "ai_application"
        ]
        self.assertEqual(
            application,
            {
                "applied": False,
                "applied_sensors": [],
                "stale_sensors": ["30001", "30002", "30003"],
            },
        )
        self.assertEqual(
            self.plant.load_permanent_state()["analog_inputs"], newer["analog_inputs"]
        )

    def test_summary_provider_error_and_empty_response_are_identified_as_fallback(self):
        events = [
            {
                "event_type": "ics_request",
                "network": {"protocol": "modbus"},
                "ics": {
                    "request_type": "READ",
                    "function_name": "Read Input Registers",
                },
            }
        ]
        for status, content, expected_status in (
            (401, "", "error"),
            (200, "", "success"),
        ):
            with self.subTest(provider_status=status):
                self.requests.clear()
                self.response_status = status
                self.response_content = content
                self.logger.log_session_summary.reset_mock()
                with (
                    patch.object(
                        self.plant, "_collect_session_events", return_value=events
                    ),
                    patch("sys.stdout", new_callable=io.StringIO),
                ):
                    self.plant._session_summary_worker(
                        {"session_id": "offline"}, "session_closed", 10.0
                    )
                self.request_payload()
                summary = self.logger.log_session_summary.call_args.kwargs
                self.assertEqual(summary["extra"]["summary_origin"], "fallback")
                self.assertEqual(summary["status"], expected_status)
                self.assertTrue(summary["summary_text"])
                self.assertIn("1 reads", summary["summary_text"])


class TestSdkRequestOptions(HostedSdkFixture):
    def test_absent_options_preserve_sdk_defaults_without_explicit_overrides(self):
        from openai._constants import DEFAULT_MAX_RETRIES, DEFAULT_TIMEOUT

        arguments = self.client_arguments[0]
        self.assertNotIn("timeout", arguments)
        self.assertNotIn("max_retries", arguments)
        self.assertEqual(self.plant.client.max_retries, DEFAULT_MAX_RETRIES)
        self.assertEqual(self.plant.client.timeout.read, DEFAULT_TIMEOUT.read)

    def test_explicit_options_configure_real_sdk_timeout_and_retry_policy(self):
        plant = self.load_engine(
            {"AI_REQUEST_TIMEOUT_SECONDS": " 30.5 ", "AI_MAX_RETRIES": "0"}
        )
        self.assertIsNotNone(plant.client)
        arguments = self.client_arguments[0]
        self.assertEqual(arguments["timeout"], 30.5)
        self.assertEqual(arguments["max_retries"], 0)
        self.assertEqual(plant.client.max_retries, 0)
        self.assertEqual(plant.client.timeout, 30.5)

        self.response_status = 503
        with patch("sys.stdout", new_callable=io.StringIO):
            plant._ai_refresh_worker(self.state, 0.0, {"session_id": "offline"})
        self.assertEqual(len(self.requests), 1)
        self.assertEqual(self.requests[0].extensions["timeout"]["read"], 30.5)
        self.assertEqual(self.requests[0].extensions["timeout"]["connect"], 30.5)
        self.assertEqual(
            self.logger.log_ai_telemetry.call_args.kwargs["status"], "error"
        )
        self.assertFalse(plant.AI_IN_FLIGHT)

    def test_each_option_can_be_configured_independently(self):
        from openai._constants import DEFAULT_MAX_RETRIES, DEFAULT_TIMEOUT

        plant = self.load_engine({"AI_REQUEST_TIMEOUT_SECONDS": "0.25"})
        self.assertEqual(plant.client.timeout, 0.25)
        self.assertEqual(plant.client.max_retries, DEFAULT_MAX_RETRIES)
        self.assertNotIn("max_retries", self.client_arguments[0])

        plant = self.load_engine({"AI_MAX_RETRIES": "10"})
        self.assertEqual(plant.client.max_retries, 10)
        self.assertEqual(plant.client.timeout.read, DEFAULT_TIMEOUT.read)
        self.assertNotIn("timeout", self.client_arguments[0])

    def test_real_sdk_retries_only_the_configured_number_of_times(self):
        plant = self.load_engine(
            {"AI_REQUEST_TIMEOUT_SECONDS": "1.25", "AI_MAX_RETRIES": "1"}
        )
        self.response_status = 503
        with (
            patch("sys.stdout", new_callable=io.StringIO),
            patch.object(plant.client, "_sleep_for_retry"),
        ):
            plant._ai_refresh_worker(self.state, 0.0, {"session_id": "offline"})
        self.assertEqual(len(self.requests), 2)
        self.assertTrue(
            all(
                request.extensions["timeout"]["read"] == 1.25
                for request in self.requests
            )
        )
        self.assertEqual(
            self.logger.log_ai_telemetry.call_args.kwargs["status"], "error"
        )

    def test_network_timeout_respects_the_configured_retry_limit(self):
        plant = self.load_engine(
            {"AI_REQUEST_TIMEOUT_SECONDS": "0.5", "AI_MAX_RETRIES": "1"}
        )
        self.raise_timeout = True
        with (
            patch("sys.stdout", new_callable=io.StringIO),
            patch.object(plant.client, "_sleep_for_retry"),
        ):
            plant._ai_refresh_worker(self.state, 0.0, {"session_id": "offline"})
        self.assertEqual(len(self.requests), 2)
        self.assertTrue(
            all(
                request.extensions["timeout"]["read"] == 0.5
                for request in self.requests
            )
        )
        self.assertFalse(plant.AI_IN_FLIGHT)
        self.assertEqual(
            self.logger.log_ai_telemetry.call_args.kwargs["status"], "error"
        )

    def test_invalid_explicit_configuration_disables_init_with_safe_diagnostic(self):
        cases = {
            "AI_REQUEST_TIMEOUT_SECONDS": (
                "",
                "0",
                "-1",
                "nan",
                "inf",
                "1e999",
                "PRIVATE_OPTION_VALUE",
            ),
            "AI_MAX_RETRIES": ("", "-1", "11", "1.5", "nan", "PRIVATE_OPTION_VALUE"),
        }
        for name, invalid_values in cases.items():
            for value in invalid_values:
                with self.subTest(name=name, value=value):
                    with patch("sys.stdout", new_callable=io.StringIO) as output:
                        plant = self.load_engine({name: value})
                    self.assertIsNone(plant.client)
                    self.assertEqual(self.client_arguments, [])
                    self.assertIn("OpenAI init error", output.getvalue())
                    self.assertIn(name, output.getvalue())
                    self.assertNotIn(FIXTURE_KEY, output.getvalue())
                    self.assertNotIn("PRIVATE_OPTION_VALUE", output.getvalue())
                    self.assertEqual(self.requests, [])


if __name__ == "__main__":
    unittest.main()
