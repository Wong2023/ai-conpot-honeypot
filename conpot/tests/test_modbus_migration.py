"""Migration contract: shared plant overlay, native tables, concurrency and HMI lifecycle."""

import concurrent.futures
import json
import struct
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.request import urlopen

import conpot.core as conpot_core
from conpot.protocols.modbus import ai_honeypot, slave
from conpot.protocols.modbus.slave_db import SlaveBase


class TestModbusMigration(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.state_patch = patch.object(
            ai_honeypot, "STATE_FILE", str(Path(self.directory.name) / "state.json")
        )
        self.state_patch.start()
        self.addCleanup(self.state_patch.stop)
        self.client_patch = patch.object(ai_honeypot, "client", None)
        self.client_patch.start()
        self.addCleanup(self.client_patch.stop)
        ai_honeypot.save_permanent_state(
            {
                "analog_inputs": {"30001": 72.4, "30002": 2.9, "30003": 68.5},
                "coils": {"1": 0, "2": 1},
                "history": [],
                "last_ai_update": 0,
            }
        )
        self.log_patch = patch.object(slave, "log_ics_request")
        self.log = self.log_patch.start()
        self.addCleanup(self.log_patch.stop)
        self.unit = slave.MBSlave(1, {"ai_plant_enabled": True})
        conpot_core.get_databus().set_value("migration_coils", [1] * 128)
        self.unit.add_block("migration_coils", slave.BLOCK_TYPES["COILS"], 1, 128)
        conpot_core.get_databus().set_value("migration_registers", [11, 12, 13, 14])
        self.unit.add_block(
            "migration_registers", slave.BLOCK_TYPES["HOLDING_REGISTERS"], 40001, 4
        )

    def request(self, fc, address, quantity):
        return self.unit.handle_request(
            struct.pack(">BHH", fc, address, quantity),
            session_context={"session_id": "migration-test", "src_ip": "192.0.2.1"},
        )

    def test_analog_aliases_and_full_quantity(self):
        for address in (0, 1, 30001):
            with self.subTest(address=address):
                self.assertEqual(
                    self.request(4, address, 5),
                    struct.pack(">BB5H", 4, 10, 72, 3, 68, 0, 0),
                )
        self.assertEqual(self.request(4, 30002, 2), struct.pack(">BBHH", 4, 4, 3, 68))

    def test_analog_request_loads_one_coherent_state(self):
        with patch.object(
            ai_honeypot,
            "load_permanent_state",
            wraps=ai_honeypot.load_permanent_state,
        ) as load:
            response = self.request(4, 30001, 3)
        self.assertEqual(response, struct.pack(">BB3H", 4, 6, 72, 3, 68))
        self.assertEqual(load.call_count, 1)
        self.assertEqual(self.log.call_args.kwargs["plant_state"]["temperature"], 72.4)

    def test_analog_journal_uses_response_snapshot_after_a_new_write(self):
        read = ai_honeypot.read_sensor_registers

        def read_then_change(*args, **kwargs):
            values, snapshot = read(*args, **kwargs)
            replacement = json.loads(json.dumps(snapshot))
            replacement["analog_inputs"]["30001"] = 91.2
            ai_honeypot.save_permanent_state(replacement)
            return values, snapshot

        with patch.object(
            ai_honeypot, "read_sensor_registers", side_effect=read_then_change
        ):
            response = self.request(4, 0, 3)
        self.assertEqual(response, struct.pack(">BB3H", 4, 6, 72, 3, 68))
        self.assertEqual(self.log.call_args.kwargs["plant_state"]["temperature"], 72.4)
        self.assertEqual(
            ai_honeypot.load_permanent_state()["analog_inputs"]["30001"], 91.2
        )

    def test_analog_read_does_not_wait_for_native_memory_lock(self):
        with concurrent.futures.ThreadPoolExecutor(max_workers=1) as executor:
            with slave._MODBUS_DATA_LOCK:
                future = executor.submit(self.request, 4, 30001, 3)
                response = future.result(timeout=2)
        self.assertEqual(response, struct.pack(">BB3H", 4, 6, 72, 3, 68))

    def test_slow_request_journal_does_not_hold_native_memory_lock(self):
        logging_started = threading.Event()
        allow_log = threading.Event()

        def log(**kwargs):
            if kwargs.get("session_id") == "slow":
                logging_started.set()
                allow_log.wait(3)

        self.log.side_effect = log
        pdu = struct.pack(">BHH", 3, 40001, 1)
        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as executor:
            first = executor.submit(
                self.unit.handle_request, pdu, session_context={"session_id": "slow"}
            )
            try:
                self.assertTrue(logging_started.wait(2))
                second = executor.submit(
                    self.unit.handle_request,
                    pdu,
                    session_context={"session_id": "fast"},
                )
                self.assertEqual(
                    second.result(timeout=1), struct.pack(">BBH", 3, 2, 11)
                )
            finally:
                allow_log.set()
            self.assertEqual(first.result(timeout=2), struct.pack(">BBH", 3, 2, 11))

    def test_invalid_reads_do_not_trigger_ai(self):
        with patch.object(slave, "process_hacker_action") as action:
            for fc, addr, qty in ((4, 0, 0), (4, 0, 126), (1, 0, 0), (1, 0, 2001)):
                self.assertEqual(self.request(fc, addr, qty), bytes((fc | 128, 3)))
            self.assertEqual(self.request(1, 0, 130), b"\x81\x02")
            action.assert_not_called()

    def test_mixed_pumps_and_native_coils(self):
        self.assertEqual(self.request(1, 0, 10), b"\x01\x02\xfe\x03")
        self.assertEqual(self.request(1, 0, 2), b"\x01\x01\x02")
        self.assertEqual(self.request(1, 128, 2), b"\x81\x02")

    def test_pump_write_and_invalid_value(self):
        self.assertEqual(self.request(5, 0, 0xFF00), b"\x05\x00\x00\xff\x00")
        self.assertEqual(ai_honeypot.load_permanent_state()["coils"]["1"], 1)
        with patch.object(slave, "process_hacker_action") as action:
            self.assertEqual(self.request(5, 0, 1), b"\x85\x03")
            self.assertEqual(
                self.unit.handle_request(b"\x05\x00\x00\xff\x00\x00"), b"\x85\x03"
            )
            action.assert_not_called()
        self.assertEqual(ai_honeypot.load_permanent_state()["coils"]["1"], 1)

    def test_native_fc5_and_fc15_preserve_plant_semantics(self):
        self.assertEqual(self.request(5, 2, 0), b"\x05\x00\x02\x00\x00")
        self.assertEqual(self.request(1, 2, 1), b"\x01\x01\x00")
        # FC15 writes native memory, including wire address 1, without altering pumps.
        request = struct.pack(">BHHBB", 15, 1, 3, 1, 0)
        self.assertEqual(
            self.unit.handle_request(request), struct.pack(">BHH", 15, 1, 3)
        )
        self.assertEqual(self.request(1, 0, 4), b"\x01\x01\x02")
        self.assertEqual(
            conpot_core.get_databus().get_value("migration_coils")[:4], [0, 0, 0, 1]
        )

    def test_malformed_multiple_writes_cannot_mutate(self):
        before = list(conpot_core.get_databus().get_value("migration_coils"))
        for raw in (
            bytes.fromhex("0f0001000801"),
            bytes.fromhex("0f0001000802ffff"),
            bytes.fromhex("0f0001000801ffff"),
        ):
            self.assertEqual(self.unit.handle_request(raw), b"\x8f\x03")
        self.assertEqual(conpot_core.get_databus().get_value("migration_coils"), before)
        registers = list(conpot_core.get_databus().get_value("migration_registers"))
        self.assertEqual(
            self.unit.handle_request(bytes.fromhex("109c410002020007")), b"\x90\x03"
        )
        self.assertEqual(
            conpot_core.get_databus().get_value("migration_registers"), registers
        )

    def test_native_register_roundtrip(self):
        self.assertEqual(self.request(6, 40001, 45), struct.pack(">BHH", 6, 40001, 45))
        self.assertEqual(self.request(3, 40001, 2), struct.pack(">BBHH", 3, 4, 45, 12))
        self.assertEqual(self.request(6, 30001, 88), b"\x86\x02")

    def test_concurrent_context_and_function_metadata_stay_local(self):
        bank = SlaveBase({"ai_plant_enabled": True})
        bank._slaves[1] = self.unit
        barrier = threading.Barrier(8)

        def issue(index):
            fc = 1 if index % 2 else 4
            pdu = struct.pack(">BHH", fc, 0, 2)
            request = struct.pack(">HHHB", index, 0, len(pdu) + 1, 1) + pdu
            barrier.wait(timeout=5)
            response, metadata = bank.handle_request(
                request,
                "tcp",
                {"session_id": str(index), "src_ip": "192.0.2.%s" % (index + 1)},
            )
            return index, fc, response, metadata

        with concurrent.futures.ThreadPoolExecutor(max_workers=8) as executor:
            responses = list(executor.map(issue, range(8)))
        for index, fc, response, metadata in responses:
            self.assertEqual(struct.unpack(">H", response[:2])[0], index)
            self.assertEqual(response[7], fc)
            self.assertEqual(metadata["function_code"], fc)
        self.assertEqual(len(self.log.call_args_list), 8)
        for call in self.log.call_args_list:
            args = call.kwargs
            index = int(args["session_id"])
            self.assertEqual(args["src_ip"], "192.0.2.%s" % (index + 1))
            self.assertEqual(args["function_code"], 1 if index % 2 else 4)

    def test_unit_routing_and_protocol_id_validation(self):
        bank = SlaveBase({"ai_plant_enabled": True})
        for unit_id in (0, 1, 2, 247, 255):
            bank.add_slave(unit_id)
            pdu = bytes.fromhex("0400000003")
            packet = struct.pack(">HHHB", 10, 0, 6, unit_id) + pdu
            response, metadata = bank.handle_request(packet, "tcp")
            self.assertEqual(response[6:8], bytes((unit_id, 4)))
        bad = struct.pack(">HHHB", 0, 1, 6, 1) + bytes.fromhex("050000ff00")
        self.assertIsNone(bank.handle_request(bad, "tcp")[0])
        self.assertEqual(ai_honeypot.load_permanent_state()["coils"]["1"], 0)

    def test_hmi_lifecycle_is_idempotent_and_scores_are_unmeasured(self):
        slave.stop_hmi_server()
        self.addCleanup(slave.stop_hmi_server)
        first = slave.start_hmi_server("127.0.0.1", 0)
        self.assertIs(slave.start_hmi_server("127.0.0.1", 0), first)
        with urlopen(
            "http://127.0.0.1:%s/api/thesis_eval" % first.server_port, timeout=3
        ) as response:
            data = json.load(response)
        self.assertEqual(data["framework_version"], "1.0.0")
        self.assertIsNone(data["summary"]["protocol_response_latency_ms"])
        self.assertTrue(all(d["ai_score"] is None for d in data["dimensions"]))
        slave.stop_hmi_server()
        self.assertFalse(
            any(t.name == "conpot-hmi" and t.is_alive() for t in threading.enumerate())
        )
        self.assertIsNot(first, slave.start_hmi_server("127.0.0.1", 0))
