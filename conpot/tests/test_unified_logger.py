"""
Unit and integration test suite for the Unified Structured Logger (Milestone 2).
"""

import json
import os
import shutil
import struct
import tempfile
import threading
import time
import unittest
from datetime import datetime, timezone
from types import SimpleNamespace

from conpot.core.unified_logger import (
    FALLBACK_LOG_PATH,
    UnifiedLogger,
    compute_alarm_state,
    format_timestamp,
    get_plant_state_snapshot,
    log_ai_telemetry,
    log_cache_telemetry,
    log_event,
    log_hacker_action,
    log_ics_request,
    log_plant_observation,
    log_plant_state_change,
    log_cache_telemetry,
    log_session_summary,
    sanitize_data,
    unified_logger,
)
import conpot.protocols.modbus.ai_honeypot as ai_honeypot
from conpot.protocols.modbus.ai_honeypot import (
    load_permanent_state,
    process_hacker_action,
    s7_apply_db_write,
    s7_get_pump_bits,
    s7_get_sensor_floats,
    save_permanent_state,
)
from conpot.protocols.modbus.slave import MBSlave
from conpot.protocols.s7comm.s7 import S7


class TestUnifiedLoggerBasics(unittest.TestCase):
    def setUp(self):
        self.test_dir = tempfile.mkdtemp()
        self.log_file = os.path.join(self.test_dir, "test_events.json")
        self.orig_env = os.environ.get("CONPOT_EVENTS_LOG_PATH")
        os.environ["CONPOT_EVENTS_LOG_PATH"] = self.log_file
        unified_logger._target_path = self.log_file

    def tearDown(self):
        if self.orig_env is not None:
            os.environ["CONPOT_EVENTS_LOG_PATH"] = self.orig_env
        else:
            os.environ.pop("CONPOT_EVENTS_LOG_PATH", None)
        unified_logger._target_path = None
        shutil.rmtree(self.test_dir, ignore_errors=True)

    def test_format_timestamp(self):
        ts = format_timestamp()
        self.assertTrue(ts.endswith("Z"))
        self.assertIn("T", ts)
        # Parse ISO8601
        dt = datetime.fromisoformat(ts.replace("Z", "+00:00"))
        self.assertIsNotNone(dt)

    def test_write_and_read_event(self):
        test_payload = {
            "session_id": "test-uuid-1234",
            "event_type": "ics_request",
            "source": {"ip": "192.168.1.100", "port": 49152},
            "network": {"protocol": "modbus", "transport": "tcp"},
            "message": "Custom event test",
        }
        returned = log_event(test_payload)

        self.assertTrue(os.path.exists(self.log_file))
        with open(self.log_file, "r", encoding="utf-8") as f:
            lines = [line.strip() for line in f if line.strip()]

        self.assertEqual(len(lines), 1)
        logged_data = json.loads(lines[0])
        self.assertEqual(logged_data["session_id"], "test-uuid-1234")
        self.assertEqual(logged_data["event_type"], "ics_request")
        self.assertEqual(logged_data["source"]["ip"], "192.168.1.100")
        self.assertIn("@timestamp", logged_data)
        self.assertIn("event", logged_data)
        self.assertIn("id", logged_data["event"])
        self.assertEqual(logged_data["event"]["created"], logged_data["@timestamp"])
        self.assertEqual(logged_data["ecs"]["version"], "8.17.0")
        self.assertEqual(logged_data["session"]["id"], "test-uuid-1234")
        self.assertEqual(returned["event"]["id"], logged_data["event"]["id"])

    def test_recent_events_buffer(self):
        for i in range(10):
            log_event({"index": i, "event_type": "test_event"})

        recent = unified_logger.get_recent_events(limit=5)
        self.assertEqual(len(recent), 5)
        self.assertEqual(recent[-1]["index"], 9)


class TestUnifiedLoggerSanitization(unittest.TestCase):
    def setUp(self):
        self.test_dir = tempfile.mkdtemp()
        self.log_file = os.path.join(self.test_dir, "test_sanitize.json")
        os.environ["CONPOT_EVENTS_LOG_PATH"] = self.log_file
        unified_logger._target_path = self.log_file
        self.fake_api_key = "sk-" + ("F" * 40)
        os.environ["OPENAI_API_KEY"] = self.fake_api_key

    def tearDown(self):
        os.environ.pop("CONPOT_EVENTS_LOG_PATH", None)
        os.environ.pop("OPENAI_API_KEY", None)
        unified_logger._target_path = None
        shutil.rmtree(self.test_dir, ignore_errors=True)

    def test_sanitize_api_key_in_string(self):
        raw = f"Connecting with {self.fake_api_key} to endpoint"
        sanitized = sanitize_data(raw)
        self.assertNotIn(self.fake_api_key, sanitized)
        self.assertIn("[REDACTED_API_KEY]", sanitized)

    def test_sanitize_generic_openai_key_regex(self):
        fake_api_key = "sk-" + ("G" * 40)
        raw = f"Bearer {fake_api_key}"
        sanitized = sanitize_data(raw)
        self.assertNotIn(fake_api_key, sanitized)
        self.assertIn("[REDACTED_API_KEY]", sanitized)

    def test_sanitize_dict_sensitive_keys(self):
        raw_dict = {
            "username": "admin",
            "password": "SuperSecretPassword!",
            "api_key": "sk-" + ("H" * 40),
            "openai_api_key": "some-key",
            "nested": {
                "auth_token": "token123",
                "safe_field": 42,
            },
            "list_items": [
                {"secret": "hidden"},
                "Authorization: Bearer " + ("sk-" + ("I" * 40)),
            ],
        }
        clean = sanitize_data(raw_dict)
        self.assertEqual(clean["password"], "[REDACTED]")
        self.assertEqual(clean["api_key"], "[REDACTED]")
        self.assertEqual(clean["openai_api_key"], "[REDACTED]")
        self.assertEqual(clean["nested"]["auth_token"], "[REDACTED]")
        self.assertEqual(clean["nested"]["safe_field"], 42)
        self.assertEqual(clean["list_items"][0]["secret"], "[REDACTED]")
        self.assertNotIn("sk-" + ("I" * 40), clean["list_items"][1])
        self.assertIn("[REDACTED_API_KEY]", clean["list_items"][1])

    def test_logging_event_with_secret_is_sanitized_on_disk(self):
        event = {
            "session_id": "test-sec",
            "api_key": self.fake_api_key,
            "details": f"Used key {self.fake_api_key}",
        }
        log_event(event)

        with open(self.log_file, "r", encoding="utf-8") as f:
            content = f.read()

        self.assertNotIn(self.fake_api_key, content)
        self.assertIn("[REDACTED]", content)


class TestUnifiedLoggerEventTypes(unittest.TestCase):
    def setUp(self):
        self.test_dir = tempfile.mkdtemp()
        self.log_file = os.path.join(self.test_dir, "test_event_types.json")
        os.environ["CONPOT_EVENTS_LOG_PATH"] = self.log_file
        unified_logger._target_path = self.log_file

    def tearDown(self):
        os.environ.pop("CONPOT_EVENTS_LOG_PATH", None)
        unified_logger._target_path = None
        shutil.rmtree(self.test_dir, ignore_errors=True)

    def test_log_ics_request_modbus(self):
        log_ics_request(
            session_id="sess-modbus-1",
            src_ip="10.0.0.5",
            src_port=50200,
            dst_ip="10.0.0.1",
            dst_port=5020,
            protocol="modbus",
            unit_id=1,
            function_code=4,
            function_name="READ_INPUT_REGISTERS",
            request_type="READ",
            register_address=30001,
            register_count=3,
            raw_pdu_hex="0475310003",
            response_pdu_hex="040600180001004b",
        )

        with open(self.log_file, "r", encoding="utf-8") as f:
            event = json.loads(f.readline())

        self.assertEqual(event["event_type"], "ics_request")
        self.assertEqual(event["network"]["protocol"], "modbus")
        self.assertEqual(event["ics"]["function_code"], 4)
        self.assertEqual(event["ics"]["register_address"], 30001)
        self.assertEqual(event["ics"]["register_count"], 3)
        self.assertIn("temperature", event["plant_state"])
        self.assertIn("pressure", event["plant_state"])
        self.assertIn("water_level", event["plant_state"])
        self.assertEqual(event["event"]["outcome"], "success")
        self.assertEqual(event["event"]["dataset"], "aiconpot.ics")
        self.assertEqual(event["ics"]["target_type"], "register")
        self.assertTrue(event["ics"]["address_valid"])

    def test_log_ics_request_s7comm(self):
        log_ics_request(
            session_id="sess-s7-1",
            src_ip="10.0.0.6",
            src_port=50300,
            dst_ip="10.0.0.1",
            dst_port=102,
            protocol="s7comm",
            unit_id=1,
            function_code=4,
            function_name="READ_VAR",
            request_type="READ",
            s7_db=1,
            s7_offset=0,
            s7_data_type="REAL",
            register_address=0,
            register_count=1,
            raw_pdu_hex="0401120a1002000c000184000000",
            response_pdu_hex="ff07002041c40000",
        )

        with open(self.log_file, "r", encoding="utf-8") as f:
            event = json.loads(f.readline())

        self.assertEqual(event["event_type"], "ics_request")
        self.assertEqual(event["network"]["protocol"], "s7comm")
        self.assertEqual(event["ics"]["s7_db"], 1)
        self.assertEqual(event["ics"]["s7_offset"], 0)
        self.assertEqual(event["ics"]["s7_data_type"], "REAL")

    def test_log_hacker_action(self):
        log_hacker_action(
            session_id="sess-hack-1",
            src_ip="192.168.1.50",
            src_port=44444,
            dst_ip="192.168.1.1",
            dst_port=5020,
            protocol="modbus",
            target="Cooling Pump (Coil 1)",
            old_value=0,
            new_value=1,
            details="Pump coil 1 set to 1. AI reaction queued.",
        )

        with open(self.log_file, "r", encoding="utf-8") as f:
            event = json.loads(f.readline())

        self.assertEqual(event["event_type"], "hacker_action")
        self.assertEqual(event["action"]["target"], "Cooling Pump (Coil 1)")
        self.assertEqual(event["action"]["old_value"], 0)
        self.assertEqual(event["action"]["new_value"], 1)
        self.assertEqual(event["action"]["details"], "Pump coil 1 set to 1. AI reaction queued.")
        self.assertEqual(event["action"]["delta"], 1.0)
        self.assertEqual(event["event"]["action"], "ics_write")

    def test_log_plant_state_change(self):
        state_snap = {
            "temperature": 88.5,
            "pressure": 3.54,
            "water_level": 50.0,
            "cooling_pump": 1,
            "feed_pump": 0,
            "alarm_state": "ALARM",
            "active_alarms": ["HIGH BOILER TEMPERATURE", "HIGH STEAM PRESSURE"],
        }
        log_plant_state_change(
            session_id="sess-state-1",
            plant_state=state_snap,
            details="Cooling pump toggled OFF -> ON",
        )

        with open(self.log_file, "r", encoding="utf-8") as f:
            event = json.loads(f.readline())

        self.assertEqual(event["event_type"], "plant_state_change")
        self.assertEqual(event["plant_state"]["temperature"], 88.5)
        self.assertEqual(event["plant_state"]["alarm_state"], "ALARM")
        self.assertEqual(event["action"]["details"], "Cooling pump toggled OFF -> ON")

    def test_log_ai_telemetry(self):
        jitter = {"30001": -0.15, "30002": -0.01, "30003": 0.0}
        log_ai_telemetry(
            session_id="sess-ai-1",
            src_ip="192.168.1.99",
            src_port=51000,
            model="gpt-4o-mini",
            base_url="https://api.openai.com/v1",
            latency_ms=950.5,
            prompt_tokens=240,
            completion_tokens=65,
            total_tokens=305,
            engineer_comment="Cooling pump engaged. Temperature stabilizing.",
            jitter_delta=jitter,
            status="success",
        )

        with open(self.log_file, "r", encoding="utf-8") as f:
            event = json.loads(f.readline())

        self.assertEqual(event["event_type"], "ai_telemetry")
        self.assertEqual(event["ai"]["model"], "gpt-4o-mini")
        self.assertEqual(event["ai"]["latency_ms"], 950.5)
        self.assertEqual(event["ai"]["total_tokens"], 305)
        self.assertEqual(event["ai"]["engineer_comment"], "Cooling pump engaged. Temperature stabilizing.")
        self.assertEqual(event["ai"]["jitter_delta"]["30001"], -0.15)

    def test_log_cache_telemetry(self):
        log_cache_telemetry(
            session_id="sess-cache-1",
            src_ip="192.168.1.50",
            src_port=52000,
            dst_ip="192.168.1.10",
            dst_port=5020,
            protocol="modbus",
            outcome="hit",
            age_ms=1250.5,
            cooldown_ms=15000.0,
            refresh_triggered=False,
            ai_available=True,
            ai_in_flight=False,
        )

        with open(self.log_file, "r", encoding="utf-8") as f:
            event = json.loads(f.readline())

        self.assertEqual(event["event_type"], "cache_telemetry")
        self.assertEqual(event["network"]["protocol"], "modbus")
        self.assertEqual(event["cache"]["outcome"], "hit")
        self.assertEqual(event["cache"]["age_ms"], 1250.5)
        self.assertFalse(event["cache"]["refresh_triggered"])
        self.assertTrue(event["cache"]["ai_available"])

    def test_log_plant_observation(self):
        log_plant_observation(
            plant_state={
                "temperature": 90.0,
                "pressure": 3.6,
                "water_level": 9.0,
                "cooling_pump": 0,
                "feed_pump": 0,
            },
            reason="alarm_transition",
            sequence=3,
            interval_seconds=30.0,
            last_action={"event_id": "event-1", "session_id": "session-1", "age_ms": 10.0},
        )

        with open(self.log_file, "r", encoding="utf-8") as f:
            event = json.loads(f.readline())

        self.assertEqual(event["event_type"], "plant_observation")
        self.assertEqual(event["event"]["kind"], "metric")
        self.assertEqual(event["event"]["dataset"], "aiconpot.telemetry")
        self.assertEqual(event["plant_observation"]["reason"], "alarm_transition")
        self.assertTrue(event["plant_state"]["alarm_active"])
        self.assertAlmostEqual(event["plant_state"]["physics_residual"], 0.0)


class TestUnifiedLoggerConcurrency(unittest.TestCase):
    def setUp(self):
        self.test_dir = tempfile.mkdtemp()
        self.log_file = os.path.join(self.test_dir, "test_concurrency.json")
        os.environ["CONPOT_EVENTS_LOG_PATH"] = self.log_file
        unified_logger._target_path = self.log_file

    def tearDown(self):
        os.environ.pop("CONPOT_EVENTS_LOG_PATH", None)
        unified_logger._target_path = None
        shutil.rmtree(self.test_dir, ignore_errors=True)

    def test_concurrent_writes(self):
        num_threads = 10
        events_per_thread = 25
        threads = []

        def worker(thread_idx):
            for i in range(events_per_thread):
                log_ics_request(
                    session_id=f"thread-{thread_idx}",
                    src_ip=f"10.0.0.{thread_idx}",
                    src_port=50000 + i,
                    function_code=4,
                    function_name="READ_INPUT_REGISTERS",
                    register_address=30001,
                    register_count=3,
                )

        for t in range(num_threads):
            th = threading.Thread(target=worker, args=(t,))
            threads.append(th)
            th.start()

        for th in threads:
            th.join()

        with open(self.log_file, "r", encoding="utf-8") as f:
            lines = [json.loads(line) for line in f if line.strip()]

        self.assertEqual(len(lines), num_threads * events_per_thread)
        for entry in lines:
            self.assertEqual(entry["event_type"], "ics_request")
            self.assertIn("@timestamp", entry)


class TestProtocolAndSimulationIntegration(unittest.TestCase):
    def setUp(self):
        self.test_dir = tempfile.mkdtemp()
        self.log_file = os.path.join(self.test_dir, "test_integration.json")
        self.state_file = os.path.join(self.test_dir, "factory_state.json")
        os.environ["CONPOT_EVENTS_LOG_PATH"] = self.log_file
        os.environ["STATE_FILE_PATH"] = self.state_file
        unified_logger._target_path = self.log_file
        self.orig_state_file = ai_honeypot.STATE_FILE
        ai_honeypot.STATE_FILE = self.state_file

        # Initialize clean permanent state
        save_permanent_state({
            "holding_registers": {"40001": 0},
            "analog_inputs": {"30001": 50.0, "30002": 2.0, "30003": 80.0},
            "coils": {"1": 0, "2": 0},
            "last_update": time.time(),
            "last_ai_update": time.time(),
        })

    def tearDown(self):
        os.environ.pop("CONPOT_EVENTS_LOG_PATH", None)
        os.environ.pop("STATE_FILE_PATH", None)
        ai_honeypot.STATE_FILE = self.orig_state_file
        unified_logger._target_path = None
        shutil.rmtree(self.test_dir, ignore_errors=True)

    def test_modbus_process_hacker_action_and_logging(self):
        session_ctx = {
            "session_id": "modbus-sess-101",
            "src_ip": "172.16.0.42",
            "src_port": 61234,
            "dst_ip": "172.16.0.1",
            "dst_port": 5020,
        }

        # Attacker writes coil 1 (Cooling Pump ON)
        res = process_hacker_action("WRITE", "1", value=1, slave_id=1, session_context=session_ctx)
        self.assertEqual(res, "01")

        state = load_permanent_state()
        self.assertEqual(state["coils"]["1"], 1)

        with open(self.log_file, "r", encoding="utf-8") as f:
            records = [json.loads(line) for line in f if line.strip()]

        # Should contain hacker_action and plant_state_change
        action_events = [r for r in records if r.get("event_type") == "hacker_action"]
        self.assertTrue(len(action_events) >= 1)
        act = action_events[0]
        self.assertEqual(act["session_id"], "modbus-sess-101")
        self.assertEqual(act["source"]["ip"], "172.16.0.42")
        self.assertEqual(act["action"]["target"], "Cooling Pump (Coil 1)")
        self.assertEqual(act["action"]["new_value"], 1)

    def test_s7_db_write_and_logging(self):
        session_ctx = {
            "session_id": "s7-sess-202",
            "src_ip": "172.16.0.88",
            "src_port": 49100,
            "dst_ip": "172.16.0.1",
            "dst_port": 102,
        }

        # S7 write sensor REAL 88.5 at offset 0 (Temp)
        raw_float_bytes = struct.pack(">f", 88.5)
        s7_apply_db_write(0, raw_float_bytes, session_context=session_ctx)

        state = load_permanent_state()
        self.assertEqual(state["analog_inputs"]["30001"], 88.5)

        with open(self.log_file, "r", encoding="utf-8") as f:
            records = [json.loads(line) for line in f if line.strip()]

        action_events = [r for r in records if r.get("event_type") == "hacker_action"]
        self.assertTrue(len(action_events) >= 1)
        act = action_events[-1]
        self.assertEqual(act["session_id"], "s7-sess-202")
        self.assertEqual(act["network"]["protocol"], "s7comm")
        self.assertEqual(act["action"]["new_value"], 88.5)

    def test_recent_plant_history_is_bounded_and_reaches_ai_prompt(self):
        """Attacker writes provide a small, persistent context window for AI."""
        for index in range(16):
            value = index % 2
            process_hacker_action("WRITE", "1", value=value, slave_id=1)

        state = load_permanent_state()
        history = state["recent_history"]
        self.assertEqual(len(history), 15)
        self.assertEqual(history[-1]["event"], "HACKER: coil_1 toggled to 1")
        self.assertEqual(history[-1]["cooling"], 1)
        self.assertTrue(
            {"time", "temp", "pressure", "water", "cooling", "feed", "event"}
            .issubset(history[-1])
        )

        prompt = ai_honeypot.generate_ai_physics_prompt(state, 2.0)
        self.assertIn("RECENT HISTORY", prompt)
        self.assertIn("HACKER: coil_1 toggled to 1", prompt)

    def test_ai_refresh_clamps_noise_and_preserves_newer_sensor_write(self):
        """A slow model response cannot undo a newer sensor override."""
        original_client = ai_honeypot.client
        original_in_flight = ai_honeypot.AI_IN_FLIGHT
        snapshot = load_permanent_state()

        class FakeCompletions:
            def create(self, **_kwargs):
                # This represents an attacker writing while the model call is active.
                current = load_permanent_state()
                current["analog_inputs"]["30001"] = 88.5
                save_permanent_state(current)
                return SimpleNamespace(
                    choices=[
                        SimpleNamespace(
                            message=SimpleNamespace(
                                content=json.dumps(
                                    {
                                        "30001": 95.0,
                                        "30002": 10.0,
                                        "30003": 0.0,
                                        "engineer_comment": "Synthetic test response",
                                    }
                                )
                            )
                        )
                    ],
                    usage=SimpleNamespace(
                        prompt_tokens=1, completion_tokens=1, total_tokens=2
                    ),
                )

        try:
            ai_honeypot.client = SimpleNamespace(
                chat=SimpleNamespace(completions=FakeCompletions())
            )
            ai_honeypot.AI_IN_FLIGHT = True
            ai_honeypot._ai_refresh_worker(snapshot, 2.0)

            state = load_permanent_state()
            # The attacker's newer temperature wins over the AI's stale result.
            self.assertEqual(state["analog_inputs"]["30001"], 88.5)

            base_temp, base_pressure, base_water = ai_honeypot._compute_baseline_math(
                snapshot, 2.0
            )
            self.assertLessEqual(
                abs(state["analog_inputs"]["30002"] - base_pressure), 0.2 + 1e-9
            )
            self.assertLessEqual(
                abs(state["analog_inputs"]["30003"] - base_water), 0.2 + 1e-9
            )
        finally:
            ai_honeypot.client = original_client
            ai_honeypot.AI_IN_FLIGHT = original_in_flight

    def test_modbus_slave_handle_request_pdu_logging(self):
        slave = MBSlave(1, None)
        session_ctx = {
            "session_id": "mb-pdu-sess-1",
            "src_ip": "10.10.10.10",
            "src_port": 54321,
            "dst_ip": "10.10.10.1",
            "dst_port": 5020,
        }

        # 1. Test FC4 Read Input Registers (30001, count 3)
        req_fc4 = struct.pack(">BHH", 4, 30001, 3)
        resp_fc4 = slave.handle_request(req_fc4, session_context=session_ctx)
        self.assertEqual(resp_fc4[:2], struct.pack(">BB", 4, 6))

        # 2. Test FC5 Write Single Coil (Coil 1 -> ON)
        req_fc5 = struct.pack(">BHH", 5, 0, 0xFF00)
        resp_fc5 = slave.handle_request(req_fc5, session_context=session_ctx)
        self.assertEqual(resp_fc5, req_fc5)

        # 3. Test FC1 Read Coils (Coil 0-1)
        req_fc1 = struct.pack(">BHH", 1, 0, 2)
        resp_fc1 = slave.handle_request(req_fc1, session_context=session_ctx)
        self.assertEqual(resp_fc1[:2], struct.pack(">BB", 1, 1))

        with open(self.log_file, "r", encoding="utf-8") as f:
            records = [json.loads(line) for line in f if line.strip()]

        mb_requests = [r for r in records if r.get("event_type") == "ics_request" and r.get("network", {}).get("protocol") == "modbus"]
        fc_names = [r["ics"]["function_name"] for r in mb_requests]
        self.assertIn("READ_INPUT_REGISTERS", fc_names)
        self.assertIn("WRITE_SINGLE_COIL", fc_names)
        self.assertIn("READ_COILS", fc_names)

        cache_events = [r for r in records if r.get("event_type") == "cache_telemetry"]
        self.assertEqual(len(cache_events), 1)
        self.assertEqual(cache_events[0]["cache"]["outcome"], "hit")

    def test_modbus_cache_telemetry_when_read_starts_before_first_sensor(self):
        slave = MBSlave(1, None)
        session_ctx = {
            "session_id": "mb-zero-based-sess-1",
            "src_ip": "10.10.10.20",
            "src_port": 54322,
            "dst_ip": "10.10.10.1",
            "dst_port": 5020,
        }

        # Some clients address 30001 as offset 30000. The first valid sensor
        # in this range must still record the request's single cache decision.
        req_fc4 = struct.pack(">BHH", 4, 30000, 3)
        resp_fc4 = slave.handle_request(req_fc4, session_context=session_ctx)
        self.assertEqual(resp_fc4[:2], struct.pack(">BB", 4, 6))

        with open(self.log_file, "r", encoding="utf-8") as f:
            records = [json.loads(line) for line in f if line.strip()]

        cache_events = [r for r in records if r.get("event_type") == "cache_telemetry"]
        self.assertEqual(len(cache_events), 1)
        self.assertEqual(cache_events[0]["session_id"], "mb-zero-based-sess-1")
        self.assertEqual(cache_events[0]["cache"]["outcome"], "hit")

    def test_s7_handle_request_pdu_logging(self):
        session_ctx = {
            "session_id": "s7-pdu-sess-1",
            "src_ip": "10.20.30.40",
            "src_port": 55555,
            "dst_ip": "10.20.30.1",
            "dst_port": 102,
        }

        # 1. Test S7 Read Var (0x04) on DB1
        s7_read = S7()
        s7_read.param = 0x04
        # S7ANY address item spec: syntax_id 0x12, count 10, transport REAL(0x08), count 3, DB 1, area DB(0x84), offset 0
        spec = bytes([0x12, 0x0A, 0x10, 0x08, 0x00, 0x03, 0x00, 0x01, 0x84, 0x00, 0x00, 0x00])
        s7_read.parameters = bytes([0x04, 0x01]) + spec
        params, data, pdu_type, res_info = s7_read.handle(session_context=session_ctx)
        self.assertEqual(pdu_type, 3)

        # 2. Test S7 Write Var (0x05) on DB1 offset 0 (Temp)
        s7_write = S7()
        s7_write.param = 0x05
        spec_w = bytes([0x12, 0x0A, 0x10, 0x08, 0x00, 0x01, 0x00, 0x01, 0x84, 0x00, 0x00, 0x00])
        s7_write.parameters = bytes([0x05, 0x01]) + spec_w
        s7_write.data = bytes([0x00, 0x04, 0x00, 0x20]) + struct.pack(">f", 77.5)
        params, data, pdu_type, res_info = s7_write.handle(session_context=session_ctx)
        self.assertEqual(pdu_type, 3)
        self.assertEqual(data, b"\xff")

        with open(self.log_file, "r", encoding="utf-8") as f:
            records = [json.loads(line) for line in f if line.strip()]

        s7_requests = [r for r in records if r.get("event_type") == "ics_request" and r.get("network", {}).get("protocol") == "s7comm"]
        s7_fn_names = [r["ics"]["function_name"] for r in s7_requests]
        self.assertIn("READ_VAR", s7_fn_names)
        self.assertIn("WRITE_VAR", s7_fn_names)


class TestSOCReadinessEvents(unittest.TestCase):
    """Milestone 3: cache_telemetry, session_summary, outcome field, boolean types."""

    def setUp(self):
        self.test_dir = tempfile.mkdtemp()
        self.log_file = os.path.join(self.test_dir, "test_soc.json")
        self.orig_env = os.environ.get("CONPOT_EVENTS_LOG_PATH")
        os.environ["CONPOT_EVENTS_LOG_PATH"] = self.log_file
        unified_logger._target_path = self.log_file

    def tearDown(self):
        if self.orig_env is not None:
            os.environ["CONPOT_EVENTS_LOG_PATH"] = self.orig_env
        else:
            os.environ.pop("CONPOT_EVENTS_LOG_PATH", None)
        unified_logger._target_path = None
        shutil.rmtree(self.test_dir, ignore_errors=True)

    def _read_events(self):
        with open(self.log_file, "r", encoding="utf-8") as f:
            return [json.loads(line) for line in f if line.strip()]

    def test_snapshot_boolean_types(self):
        snap = get_plant_state_snapshot(
            {"analog_inputs": {"30001": 90.0, "30002": 3.6, "30003": 5.0},
             "coils": {"1": 1, "2": 0}}
        )
        self.assertIsInstance(snap["cooling_pump"], bool)
        self.assertIsInstance(snap["feed_pump"], bool)
        self.assertIsInstance(snap["alarm_active"], bool)
        self.assertTrue(snap["cooling_pump"])
        self.assertFalse(snap["feed_pump"])
        self.assertTrue(snap["alarm_active"])  # temp>=85 and pressure>=3.5 and level<=10

    def test_ics_request_outcome_success_and_failure(self):
        log_ics_request(session_id="s-ok", src_ip="1.2.3.4", src_port=5000,
                        function_code=4, function_name="READ_INPUT_REGISTERS",
                        request_type="READ")
        log_ics_request(session_id="s-err", src_ip="1.2.3.4", src_port=5001,
                        function_code=4, function_name="READ_INPUT_REGISTERS",
                        request_type="ERROR")
        events = self._read_events()
        self.assertEqual(events[0]["outcome"], "success")
        self.assertEqual(events[1]["outcome"], "failure")

    def test_cache_telemetry_hit_and_miss(self):
        log_cache_telemetry(session_id="c-1", src_ip="9.9.9.9", src_port=6000,
                            protocol="modbus", outcome="hit", cache_age_ms=1200.0,
                            cooldown_ms=15000.0, ai_available=True,
                            ai_in_flight=False, refresh_triggered=False)
        log_cache_telemetry(session_id="c-2", src_ip="9.9.9.9", src_port=6001,
                            protocol="s7comm", outcome="miss", cache_age_ms=16000.0,
                            cooldown_ms=15000.0, ai_available=True,
                            ai_in_flight=True, refresh_triggered=True)
        events = self._read_events()
        hit = next(e for e in events if e["session_id"] == "c-1")
        miss = next(e for e in events if e["session_id"] == "c-2")
        self.assertEqual(hit["event_type"], "cache_telemetry")
        self.assertEqual(hit["cache"]["result"], "hit")
        self.assertFalse(hit["cache"]["refresh_triggered"])
        self.assertEqual(miss["cache"]["result"], "miss")
        self.assertTrue(miss["cache"]["refresh_triggered"])
        self.assertIsInstance(miss["cache"]["ai_in_flight"], bool)

    def test_session_summary_event(self):
        log_session_summary(session_id="sum-1", src_ip="45.11.22.33", src_port=7000,
                            dst_ip="10.0.0.2", dst_port=5020, protocol="s7comm",
                            summary_text="Attacker spoofed boiler temperature and disabled cooling.",
                            reason="session_closed", duration_sec=142.0,
                            action_count=3, read_count=5, write_count=2,
                            protocols=["s7comm", "modbus"], model="gpt-4o-mini",
                            status="success")
        e = self._read_events()[0]
        self.assertEqual(e["event_type"], "session_summary")
        self.assertEqual(e["outcome"], "success")
        self.assertIn("spoofed", e["summary"]["text"])
        self.assertEqual(e["summary"]["write_count"], 2)
        self.assertEqual(e["summary"]["protocols"], ["s7comm", "modbus"])

    def test_all_new_lines_parse_independently(self):
        log_cache_telemetry(session_id="p-1", outcome="hit")
        log_session_summary(session_id="p-1", summary_text="recap", protocols=["modbus"])
        with open(self.log_file, "r", encoding="utf-8") as f:
            for line in f:
                if line.strip():
                    json.loads(line)  # must not raise


if __name__ == "__main__":
    unittest.main()
