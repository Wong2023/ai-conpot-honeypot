"""
Unit and Integration Test Suite for Custom HMI Dashboard & REST APIs (Milestone 5).
Tests SCADAHttpHandler endpoints:
- GET /
- GET /api/state
- GET /api/events
- GET /api/ai_metrics
- GET /api/thesis_eval
- OPTIONS /api/state
- Error handling (404 on unknown routes)
- Dynamic state and event correlation
"""

import json
import os
import shutil
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from http.server import HTTPServer
from unittest.mock import patch

from conpot.core.unified_logger import (
    log_ai_telemetry,
    log_hacker_action,
    log_ics_request,
    log_plant_state_change,
    unified_logger,
)
import conpot.protocols.modbus.ai_honeypot as ai_honeypot
from conpot.protocols.modbus.ai_honeypot import save_permanent_state
from conpot.protocols.modbus.slave import SCADAHttpHandler


class TestHMIDashboardServer(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # Create a temporary directory for permanent state and events log
        cls.test_dir = tempfile.mkdtemp()
        cls.state_file = os.path.join(cls.test_dir, "factory_state.json")
        cls.events_file = os.path.join(cls.test_dir, "conpot_events.json")

        cls.orig_state_env = os.environ.get("STATE_FILE_PATH")
        cls.orig_events_env = os.environ.get("CONPOT_EVENTS_LOG_PATH")

        os.environ["STATE_FILE_PATH"] = cls.state_file
        os.environ["CONPOT_EVENTS_LOG_PATH"] = cls.events_file
        unified_logger._target_path = cls.events_file
        cls.orig_state_file = ai_honeypot.STATE_FILE
        ai_honeypot.STATE_FILE = cls.state_file

        # Initialize clean state file
        save_permanent_state(
            {
                "holding_registers": {"40001": 0},
                "analog_inputs": {
                    "30001": 72.4,
                    "30002": 2.90,
                    "30003": 68.5,
                },
                "coils": {
                    "1": 1,
                    "2": 0,
                },
                "last_update": time.time(),
                "last_ai_update": time.time(),
            }
        )

        # Start an ephemeral test HTTP server on port 0 (OS picks a free port)
        cls.httpd = HTTPServer(("127.0.0.1", 0), SCADAHttpHandler)
        cls.port = cls.httpd.server_port
        cls.base_url = f"http://127.0.0.1:{cls.port}"

        cls.server_thread = threading.Thread(
            target=cls.httpd.serve_forever, daemon=True
        )
        cls.server_thread.start()
        time.sleep(0.1)

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()

        if cls.orig_state_env is not None:
            os.environ["STATE_FILE_PATH"] = cls.orig_state_env
        else:
            os.environ.pop("STATE_FILE_PATH", None)
        ai_honeypot.STATE_FILE = cls.orig_state_file

        if cls.orig_events_env is not None:
            os.environ["CONPOT_EVENTS_LOG_PATH"] = cls.orig_events_env
        else:
            os.environ.pop("CONPOT_EVENTS_LOG_PATH", None)

        unified_logger._target_path = None
        shutil.rmtree(cls.test_dir, ignore_errors=True)

    def _get(self, path):
        req = urllib.request.Request(f"{self.base_url}{path}")
        with urllib.request.urlopen(req, timeout=5) as resp:
            status = resp.status
            headers = dict(resp.headers)
            body = resp.read()
            return status, headers, body

    def test_root_index_html(self):
        status, headers, body = self._get("/")
        self.assertEqual(status, 200)
        self.assertIn("text/html", headers.get("Content-Type", ""))
        html = body.decode("utf-8")

        # Verify branding & key tabs
        self.assertIn("TECHNODROME", html)
        self.assertIn("SCADA HMI", html)
        self.assertIn("tab-hmi", html)
        self.assertIn("tab-threats", html)
        self.assertIn("tab-ai", html)
        self.assertIn("tab-thesis", html)

        # Verify circular SVG gauge elements
        self.assertIn("arcTemp", html)
        self.assertIn("arcPress", html)
        self.assertIn("arcLevel", html)
        self.assertIn("pump1Icon", html)
        self.assertIn("pump2Icon", html)

        # Verify client-side async polling JavaScript
        self.assertIn("fetchState", html)
        self.assertIn("fetchEvents", html)
        self.assertIn("fetchAiMetrics", html)
        self.assertIn("fetchThesisEval", html)
        self.assertIn("plantFreshnessStatus", html)
        self.assertIn("data.state_fresh", html)
        self.assertIn("UNAVAILABLE", html)

    def test_api_state_endpoint(self):
        status, headers, body = self._get("/api/state")
        self.assertEqual(status, 200)
        self.assertIn("application/json", headers.get("Content-Type", ""))
        self.assertEqual(headers.get("Access-Control-Allow-Origin"), "*")

        data = json.loads(body.decode("utf-8"))
        self.assertEqual(data["status"], "success")

        # Check process variables
        self.assertAlmostEqual(data["temperature"], 72.4, places=1)
        self.assertAlmostEqual(data["pressure"], 2.90, places=2)
        self.assertAlmostEqual(data["water_level"], 68.5, places=1)
        self.assertEqual(data["cooling_pump"], 1)
        self.assertEqual(data["feed_pump"], 0)
        self.assertEqual(data["cooling_pump_status"], "RUNNING")
        self.assertEqual(data["feed_pump_status"], "STOPPED")
        self.assertTrue(data["state_fresh"])
        self.assertLessEqual(data["state_age_seconds"], 6.0)
        self.assertEqual(data["freshness_threshold_seconds"], 6.0)

        # Check gauge metrics
        gauges = data["gauges"]
        self.assertIn("temperature", gauges)
        self.assertIn("pressure", gauges)
        self.assertIn("water_level", gauges)
        self.assertAlmostEqual(gauges["temperature"]["value"], 72.4, places=1)
        self.assertEqual(gauges["temperature"]["unit"], "°C")
        self.assertEqual(gauges["temperature"]["severity"], "warn")

        # Check analog inputs and coils mappings
        self.assertIn("30001", data["analog_inputs"])
        self.assertIn("30002", data["analog_inputs"])
        self.assertIn("30003", data["analog_inputs"])
        self.assertEqual(data["coils"]["1"], 1)
        self.assertEqual(data["coils"]["2"], 0)

    def test_api_state_marks_stale_process_state(self):
        stale_state = {
            "analog_inputs": {"30001": 50.0, "30002": 2.0, "30003": 70.0},
            "coils": {"1": 0, "2": 0},
            "last_update": time.time() - 30,
        }
        with patch(
            "conpot.protocols.modbus.slave.load_permanent_state",
            return_value=stale_state,
        ):
            status, _, body = self._get("/api/state")

        self.assertEqual(status, 200)
        data = json.loads(body.decode("utf-8"))
        self.assertFalse(data["state_fresh"])
        self.assertGreaterEqual(data["state_age_seconds"], 29.0)

    def test_api_events_endpoint(self):
        # Emit a sample ICS request and hacker action
        log_ics_request(
            session_id="test-sess-events-1",
            src_ip="192.168.1.150",
            src_port=52345,
            dst_ip="192.168.1.10",
            dst_port=5020,
            protocol="modbus",
            unit_id=1,
            function_code=5,
            function_name="WRITE_SINGLE_COIL",
            request_type="WRITE",
            register_address=1,
            register_count=1,
        )
        log_hacker_action(
            session_id="test-sess-events-1",
            src_ip="192.168.1.150",
            src_port=52345,
            protocol="modbus",
            target="Cooling Pump (Coil 1)",
            old_value=0,
            new_value=1,
            details="Pump coil 1 set to 1. AI reaction queued.",
        )

        status, headers, body = self._get("/api/events?limit=25")
        self.assertEqual(status, 200)
        self.assertIn("application/json", headers.get("Content-Type", ""))

        data = json.loads(body.decode("utf-8"))
        self.assertEqual(data["status"], "success")
        self.assertGreaterEqual(data["count"], 2)
        self.assertEqual(data["limit"], 25)

        summary = data["summary"]
        self.assertGreaterEqual(summary["total_events"], 2)
        self.assertGreaterEqual(summary["modbus_count"], 1)
        self.assertGreaterEqual(summary["hacker_action_count"], 1)
        self.assertIn("192.168.1.150", summary["unique_ips"])

        # Check events structure
        events = data["events"]
        self.assertIsInstance(events, list)
        self.assertTrue(any(e.get("event_type") == "hacker_action" for e in events))
        self.assertTrue(any(e.get("event_type") == "ics_request" for e in events))

    def test_api_ai_metrics_endpoint(self):
        # Log a telemetry record
        log_ai_telemetry(
            session_id="test-ai-sess-1",
            src_ip="10.0.0.99",
            model="gpt-4o-mini",
            latency_ms=880.5,
            prompt_tokens=320,
            completion_tokens=75,
            total_tokens=395,
            engineer_comment="Cooling pump active. Steam pressure stabilized at 2.90 bar.",
            jitter_delta={"30001": -0.1, "30002": -0.01, "30003": 0.0},
            status="success",
        )

        status, headers, body = self._get("/api/ai_metrics")
        self.assertEqual(status, 200)
        self.assertIn("application/json", headers.get("Content-Type", ""))

        data = json.loads(body.decode("utf-8"))
        self.assertEqual(data["status"], "success")

        # Engine details
        engine = data["engine"]
        self.assertIn("model", engine)
        self.assertIn("provider", engine)
        self.assertIn("status", engine)
        self.assertEqual(engine["cooldown_seconds"], 15.0)

        # Telemetry metrics
        telemetry = data["telemetry"]
        self.assertGreaterEqual(telemetry["total_ai_calls"], 1)
        self.assertGreaterEqual(telemetry["prompt_tokens"], 320)
        self.assertGreaterEqual(telemetry["completion_tokens"], 75)
        self.assertGreaterEqual(telemetry["total_tokens"], 395)
        self.assertIn("Cooling pump active", telemetry["latest_engineer_comment"])

        # Physics coherence
        coherence = data["physics_coherence"]
        self.assertEqual(coherence["formula"], "P = Temp * 0.04")
        self.assertEqual(coherence["adherence_status"], "COHERENT")

    def test_api_thesis_eval_endpoint(self):
        status, headers, body = self._get("/api/thesis_eval")
        self.assertEqual(status, 200)
        self.assertIn("application/json", headers.get("Content-Type", ""))

        data = json.loads(body.decode("utf-8"))
        self.assertEqual(data["status"], "success")
        self.assertIn("evaluation_title", data)

        dimensions = data["dimensions"]
        self.assertEqual(len(dimensions), 5)

        dim_ids = [d["id"] for d in dimensions]
        self.assertIn("physics_realism", dim_ids)
        self.assertIn("response_timing", dim_ids)
        self.assertIn("interaction_depth", dim_ids)
        self.assertIn("protocol_conformance", dim_ids)
        self.assertIn("threat_intel", dim_ids)

        for d in dimensions:
            self.assertGreater(d["ai_score"], d["static_score"])
            self.assertTrue(d["improvement"].startswith("+"))
            self.assertIn("static_baseline", d)
            self.assertIn("ai_conpot", d)

        summary = data["summary"]
        self.assertEqual(summary["static_composite_score"], 130)
        self.assertEqual(summary["ai_composite_score"], 469)
        self.assertEqual(summary["overall_fidelity_multiplier"], "3.6x")
        self.assertLess(summary["protocol_response_latency_ms"], 5.0)
        self.assertEqual(summary["cross_protocol_coherence_pct"], 100.0)

    def test_cors_options_preflight(self):
        req = urllib.request.Request(f"{self.base_url}/api/state", method="OPTIONS")
        with urllib.request.urlopen(req, timeout=5) as resp:
            self.assertEqual(resp.status, 204)
            self.assertEqual(resp.headers.get("Access-Control-Allow-Origin"), "*")
            self.assertIn("GET", resp.headers.get("Access-Control-Allow-Methods", ""))

    def test_not_found_endpoint(self):
        req = urllib.request.Request(f"{self.base_url}/api/non_existent_endpoint")
        try:
            with urllib.request.urlopen(req, timeout=5) as resp:
                self.fail("Expected HTTP 404")
        except urllib.error.HTTPError as e:
            self.assertEqual(e.code, 404)
            body = e.read().decode("utf-8")
            e.close()
            err_data = json.loads(body)
            self.assertEqual(err_data["error"], "Not Found")
            self.assertEqual(err_data["status"], 404)

    def test_dynamic_alarm_state_update(self):
        # Update plant state to trigger a critical overpressure and high temp alarm
        save_permanent_state(
            {
                "holding_registers": {"40001": 0},
                "analog_inputs": {
                    "30001": 92.5,
                    "30002": 3.70,
                    "30003": 8.0,
                },
                "coils": {
                    "1": 0,
                    "2": 0,
                },
                "last_update": time.time(),
                "last_ai_update": time.time(),
            }
        )

        status, headers, body = self._get("/api/state")
        self.assertEqual(status, 200)
        data = json.loads(body.decode("utf-8"))

        self.assertEqual(data["alarm_status"], "ALARM")
        self.assertTrue(data["is_alarm"])
        self.assertIn("HIGH BOILER TEMPERATURE", data["alarms"])
        self.assertIn("HIGH STEAM PRESSURE", data["alarms"])
        self.assertIn("LOW WATER LEVEL", data["alarms"])
        self.assertEqual(data["gauges"]["temperature"]["severity"], "alarm")
        self.assertEqual(data["gauges"]["pressure"]["severity"], "alarm")
        self.assertEqual(data["gauges"]["water_level"]["severity"], "alarm")


if __name__ == "__main__":
    unittest.main()
