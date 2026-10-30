"""
Comprehensive Adversarial & Empirical Validation Suite for Milestone 2
Challenger 2 Verification
"""

import os
import sys
import json
import time
import struct
import tempfile
import threading
import shutil
import unittest
import re
from datetime import datetime, timezone

sys.path.insert(0, os.path.abspath(os.path.dirname(__file__)))

from conpot.core.unified_logger import (
    UnifiedLogger,
    unified_logger,
    log_event,
    log_ics_request,
    log_hacker_action,
    log_plant_state_change,
    log_ai_telemetry,
    sanitize_data,
    format_timestamp,
    compute_alarm_state,
    get_plant_state_snapshot,
    _RECENT_EVENTS,
    _log_lock,
)
import conpot.protocols.modbus.ai_honeypot as ai_honeypot
from conpot.protocols.modbus.ai_honeypot import (
    load_permanent_state,
    save_permanent_state,
    process_hacker_action,
    s7_apply_db_write,
    s7_get_sensor_floats,
    s7_get_pump_bits,
)
from conpot.protocols.modbus.slave import MBSlave
from conpot.protocols.s7comm.s7 import S7


class ComprehensiveMilestone2AdversarialSuite(unittest.TestCase):
    def setUp(self):
        self.test_dir = tempfile.mkdtemp()
        self.log_file = os.path.join(self.test_dir, "conpot_events.json")
        self.state_file = os.path.join(self.test_dir, "factory_state.json")
        os.environ["CONPOT_EVENTS_LOG_PATH"] = self.log_file
        os.environ["STATE_FILE_PATH"] = self.state_file
        self.active_api_key = "sk-" + ("A" * 40)
        os.environ["OPENAI_API_KEY"] = self.active_api_key
        unified_logger._target_path = self.log_file
        self.orig_state_file = ai_honeypot.STATE_FILE
        ai_honeypot.STATE_FILE = self.state_file

        save_permanent_state(
            {
                "holding_registers": {"40001": 0},
                "analog_inputs": {"30001": 50.0, "30002": 2.0, "30003": 75.0},
                "coils": {"1": 0, "2": 0},
                "last_update": time.time(),
                "last_ai_update": time.time(),
            }
        )

    def tearDown(self):
        os.environ.pop("CONPOT_EVENTS_LOG_PATH", None)
        os.environ.pop("STATE_FILE_PATH", None)
        os.environ.pop("OPENAI_API_KEY", None)
        ai_honeypot.STATE_FILE = self.orig_state_file
        unified_logger._target_path = None
        shutil.rmtree(self.test_dir, ignore_errors=True)

    def _read_and_strictly_parse_ndjson(self):
        if not os.path.exists(self.log_file):
            return []
        events = []
        with open(self.log_file, "r", encoding="utf-8") as f:
            for line_no, raw_line in enumerate(f, 1):
                line = raw_line.strip()
                if not line:
                    continue
                try:
                    obj = json.loads(line)
                except Exception as e:
                    self.fail(
                        f"Strict JSON parse error on line {line_no}: {e}\nRaw line: {line}"
                    )

                self.assertNotIn(": NaN", line)
                self.assertNotIn(": Infinity", line)
                self.assertNotIn(": -Infinity", line)
                events.append((line_no, obj, line))
        return events

    # =========================================================================
    # 1. ADVERSARIAL SECRETS SANITIZATION CHALLENGE
    # =========================================================================
    def test_adversarial_secrets_injection(self):
        """Attempt to inject various API keys and credentials into every possible channel."""
        fake_keys = [
            self.active_api_key,
            "sk-" + ("B" * 40),
            "sk-" + ("C" * 40),
            "sk-" + ("D" * 40),
        ]

        # Injected in session_id
        for k in fake_keys:
            log_ics_request(
                session_id=f"sess_{k}",
                function_code=4,
                function_name="READ_INPUT_REGISTERS",
            )

        # Injected in client IP & port
        log_ics_request(src_ip=self.active_api_key, src_port=5020, function_code=4)

        # Injected in AI engineer comments and error messages
        log_ai_telemetry(
            model="gpt-4o",
            engineer_comment=f"Plant state normal with key {self.active_api_key}",
            status="error",
            error_message=f"Auth error with {fake_keys[1]}",
        )

        # Injected in hacker action target & details
        log_hacker_action(
            target=f"Pump-{self.active_api_key}",
            details=f"Tampering with auth key {fake_keys[2]}",
        )

        # Injected in nested dictionary with various sensitive key names
        log_event(
            {
                "credentials": {
                    "api_key": self.active_api_key,
                    "openai_api_key": fake_keys[1],
                    "secret": "hidden_pass",
                    "password": "p@ssw0rd123!",
                    "auth_token": "token_abc",
                    "access_token": "token_def",
                    "api_token": "token_ghi",
                    "session_token": "token_jkl",
                    "token": "token_mno",
                }
            }
        )

        with open(self.log_file, "r", encoding="utf-8") as f:
            raw_text = f.read()

        for k in fake_keys:
            self.assertNotIn(k, raw_text, f"Key {k} leaked into raw NDJSON log file!")

        self.assertNotIn("hidden_pass", raw_text)
        self.assertNotIn("p@ssw0rd123!", raw_text)
        self.assertNotIn("token_abc", raw_text)

    # =========================================================================
    # 2. TOKEN METRICS INTEGRITY (Preserve numerical counts)
    # =========================================================================
    def test_token_counts_numeric_preservation(self):
        """Ensure that LLM prompt/completion/total tokens remain integer metrics."""
        log_ai_telemetry(
            session_id="token-test-1",
            model="gpt-4o-mini",
            latency_ms=450.0,
            prompt_tokens=312,
            completion_tokens=88,
            total_tokens=400,
            status="success",
        )

        events = self._read_and_strictly_parse_ndjson()
        ai_events = [e[1] for e in events if e[1].get("event_type") == "ai_telemetry"]
        self.assertEqual(len(ai_events), 1)
        ai_data = ai_events[0]["ai"]

        self.assertEqual(ai_data["prompt_tokens"], 312)
        self.assertEqual(ai_data["completion_tokens"], 88)
        self.assertEqual(ai_data["total_tokens"], 400)
        self.assertIsInstance(ai_data["prompt_tokens"], int)
        self.assertIsInstance(ai_data["completion_tokens"], int)
        self.assertIsInstance(ai_data["total_tokens"], int)

    # =========================================================================
    # 3. SCHEMA CONSISTENCY ACROSS ALL 4 EVENT TYPES
    # =========================================================================
    def test_schema_conformance_for_elastic_and_logstash(self):
        """Verify strict schema structure, ISO8601 timestamps, and ECS field compliance."""
        log_ics_request(
            session_id="sess-mb-001",
            src_ip="192.168.10.50",
            src_port=49876,
            dst_ip="192.168.10.1",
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
        log_ics_request(
            session_id="sess-s7-001",
            src_ip="192.168.10.60",
            src_port=49877,
            dst_ip="192.168.10.1",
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
            raw_pdu_hex="0401120a10080001000184000000",
            response_pdu_hex="ff07002042480000",
        )
        log_hacker_action(
            session_id="sess-mb-001",
            src_ip="192.168.10.50",
            src_port=49876,
            dst_ip="192.168.10.1",
            dst_port=5020,
            protocol="modbus",
            target="Cooling Pump (Coil 1)",
            old_value=0,
            new_value=1,
            details="Pump coil 1 set to 1. AI reaction queued.",
        )
        log_plant_state_change(
            session_id="sess-mb-001",
            plant_state=get_plant_state_snapshot(),
            details="Cooling pump coil 1 turned ON",
            source={"ip": "192.168.10.50", "port": 49876},
            network={"protocol": "modbus", "transport": "tcp"},
        )
        log_ai_telemetry(
            session_id="sess-mb-001",
            src_ip="192.168.10.50",
            src_port=49876,
            model="gpt-4o-mini",
            latency_ms=780.4,
            prompt_tokens=220,
            completion_tokens=60,
            total_tokens=280,
            engineer_comment="Cooling active. System stabilizing.",
            jitter_delta={"30001": 0.05, "30002": 0.0, "30003": -0.1},
            status="success",
        )

        events = self._read_and_strictly_parse_ndjson()
        self.assertEqual(len(events), 5)

        for line_no, ev, raw_line in events:
            self.assertIn("@timestamp", ev)
            ts = ev["@timestamp"]
            self.assertTrue(ts.endswith("Z"))
            parsed_dt = datetime.fromisoformat(ts.replace("Z", "+00:00"))
            self.assertEqual(parsed_dt.tzinfo, timezone.utc)
            self.assertIn("session_id", ev)
            self.assertIn(
                ev["event_type"],
                ["ics_request", "hacker_action", "plant_state_change", "ai_telemetry"],
            )
            if "network" in ev and ev["network"]:
                self.assertIn("protocol", ev["network"])
            if "plant_state" in ev and ev["plant_state"]:
                ps = ev["plant_state"]
                for expected_k in [
                    "temperature",
                    "pressure",
                    "water_level",
                    "cooling_pump",
                    "feed_pump",
                    "alarm_state",
                    "active_alarms",
                ]:
                    self.assertIn(expected_k, ps)

    # =========================================================================
    # 4. FULL ATTACK CHAIN CORRELATION VERIFICATION
    # =========================================================================
    def test_full_attack_chain_correlation(self):
        """Simulate a multi-stage attack across Modbus and S7comm and verify end-to-end log correlation."""
        shared_session_id = "attacker-correlated-sess-999"
        attacker_ip = "203.0.113.42"
        attacker_port = 52345

        session_ctx = {
            "session_id": shared_session_id,
            "src_ip": attacker_ip,
            "src_port": attacker_port,
            "dst_ip": "10.0.0.1",
            "dst_port": 5020,
        }

        # Step 1: Attacker scans Modbus analog inputs (FC4)
        slave = MBSlave(1, None)
        req_fc4 = struct.pack(">BHH", 4, 30001, 3)
        resp_fc4 = slave.handle_request(req_fc4, session_context=session_ctx)
        self.assertEqual(resp_fc4[:2], struct.pack(">BB", 4, 6))

        # Step 2: Attacker disables Cooling Pump (Coil 1 -> 0)
        req_fc5 = struct.pack(">BHH", 5, 0, 0x0000)
        resp_fc5 = slave.handle_request(req_fc5, session_context=session_ctx)
        self.assertEqual(resp_fc5, req_fc5)

        # Step 3: Attacker reads S7comm DB1
        s7_ctx = dict(session_ctx)
        s7_ctx["dst_port"] = 102
        s7_read = S7()
        s7_read.param = 0x04
        spec_r = bytes(
            [0x12, 0x0A, 0x10, 0x08, 0x00, 0x03, 0x00, 0x01, 0x84, 0x00, 0x00, 0x00]
        )
        s7_read.parameters = bytes([0x04, 0x01]) + spec_r
        params_r, data_r = s7_read.handle(session_context=s7_ctx)
        self.assertEqual(params_r, b"\x04\x01")
        self.assertEqual(data_r[:4], b"\xff\x07\x00\x0c")

        # Step 4: Attacker writes S7comm DB1 temperature to 92.0 degC
        s7_write = S7()
        s7_write.param = 0x05
        spec_w = bytes(
            [0x12, 0x0A, 0x10, 0x08, 0x00, 0x01, 0x00, 0x01, 0x84, 0x00, 0x00, 0x00]
        )
        s7_write.parameters = bytes([0x05, 0x01]) + spec_w
        s7_write.data = bytes([0x00, 0x04, 0x00, 0x20]) + struct.pack(">f", 92.0)
        params_w, data_w = s7_write.handle(session_context=s7_ctx)
        self.assertEqual(params_w, b"\x05\x01")
        self.assertEqual(data_w, b"\xff")

        # Step 5: Verify all correlated events in NDJSON log
        events = self._read_and_strictly_parse_ndjson()
        correlated = [
            e[1] for e in events if e[1].get("session_id") == shared_session_id
        ]

        self.assertGreaterEqual(len(correlated), 4)
        types = [e["event_type"] for e in correlated]
        self.assertIn("ics_request", types)
        self.assertIn("hacker_action", types)
        self.assertIn("plant_state_change", types)

        # Verify all correlated events share the exact attacker IP
        for e in correlated:
            if "source" in e and e["source"]:
                self.assertEqual(e["source"]["ip"], attacker_ip)

    # =========================================================================
    # 5. HIGH CONCURRENCY AND RING BUFFER BOUNDS
    # =========================================================================
    def test_concurrency_and_ring_buffer_stability(self):
        """Stress test with 30 threads concurrently emitting events."""
        threads = []
        num_threads = 30
        events_per_thread = 40
        errors = []

        def worker(tid):
            try:
                for i in range(events_per_thread):
                    log_ics_request(
                        session_id=f"stress-sess-{tid}",
                        src_ip=f"10.100.{tid}.{i % 254}",
                        src_port=30000 + i,
                        dst_ip="10.100.0.1",
                        dst_port=5020,
                        protocol="modbus",
                        unit_id=1,
                        function_code=4,
                        function_name="READ_INPUT_REGISTERS",
                        register_address=30001,
                        register_count=3,
                        raw_pdu_hex="0475310003",
                        response_pdu_hex="040600180001004b",
                    )
            except Exception as e:
                errors.append(e)

        t_start = time.perf_counter()
        for t in range(num_threads):
            th = threading.Thread(target=worker, args=(t,))
            threads.append(th)
            th.start()

        for th in threads:
            th.join()
        t_elapsed = time.perf_counter() - t_start

        self.assertEqual(len(errors), 0, f"Thread errors occurred: {errors}")
        events = self._read_and_strictly_parse_ndjson()
        self.assertEqual(len(events), num_threads * events_per_thread)

        recent = unified_logger.get_recent_events(limit=500)
        self.assertLessEqual(len(recent), 200)

        eps = len(events) / t_elapsed
        print(
            f"\n[BENCHMARK] Ingested {len(events)} events across {num_threads} threads in {t_elapsed:.3f}s ({eps:.1f} events/sec)"
        )


if __name__ == "__main__":
    unittest.main()
