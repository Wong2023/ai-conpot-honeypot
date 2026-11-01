"""Wire-level plant controls and persistent shared measurement overrides."""

import struct
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from conpot.protocols.modbus import ai_honeypot as plant
from conpot.protocols.modbus.slave import MBSlave
from conpot.protocols.s7comm.s7 import S7


class TestPlantControls(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        for name, value in (
            ("STATE_FILE", str(Path(directory.name) / "state.json")),
            ("_STORE", None),
            ("_RUNTIME", None),
            ("client", None),
        ):
            self.enterContext(patch.object(plant, name, value))
        for name in (
            "log_hacker_action",
            "log_plant_state_change",
            "log_cache_telemetry",
        ):
            self.enterContext(patch.object(plant, name))
        self.enterContext(patch("conpot.protocols.modbus.slave.log_ics_request"))
        plant.save_permanent_state(
            {"analog_inputs": {"30001": 80, "30002": 3.2, "30003": 75}}
        )
        self.unit = MBSlave(2, None)

    def request(self, fc, address, value):
        return self.unit.handle_request(struct.pack(">BHH", fc, address, value))

    def test_holding_override_is_reported_in_s7_and_input_reads_but_not_actual(self):
        self.assertEqual(
            self.request(6, 40006, 400), struct.pack(">BHH", 6, 40006, 400)
        )
        self.assertEqual(plant.s7_get_sensor_floats()[0], 40)
        self.assertEqual(plant.read_sensor_registers(["30001"])[0], ["0028"])
        self.assertEqual(plant._store().snapshot(True)["actual"]["30001"], 80)
        self.assertEqual(self.request(3, 40004, 1), struct.pack(">BBH", 3, 2, 1))

    def test_release_restores_latest_actual_and_command_reads_zero(self):
        self.request(6, 40006, 400)
        self.request(6, 40005, 1)
        self.assertEqual(plant.s7_get_sensor_floats()[0], 80)
        self.assertEqual(self.request(3, 40005, 1), struct.pack(">BBH", 3, 2, 0))

    def test_input_register_write_and_readonly_status_do_not_mutate(self):
        before = plant._store().snapshot(True)
        self.assertEqual(self.request(6, 30001, 40), b"\x86\x02")
        self.assertEqual(self.request(6, 40004, 7), b"\x86\x02")
        self.assertEqual(plant._store().snapshot(True), before)

    def test_mixed_holding_write_rejects_before_changing_any_field(self):
        before = plant._store().snapshot(True)
        pdu = struct.pack(">BHHB4H", 16, 40001, 4, 8, 900, 850, 0, 7)
        self.assertEqual(self.unit.handle_request(pdu), b"\x90\x02")
        self.assertEqual(plant._store().snapshot(True), before)

    def test_setpoints_modes_and_scaling_are_shared_with_db1(self):
        self.request(6, 40001, 900)
        self.request(6, 40002, 850)
        image = S7._build_db_image()
        self.assertEqual(struct.unpack(">ff", image[16:24]), (90, 85))
        self.assertEqual(plant._store().snapshot(True)["actual"]["30001"], 80)
        self.request(6, 40003, 0)
        self.assertEqual(S7._build_db_image()[13], 0)
        self.request(6, 40003, 3)
        self.assertEqual(S7._build_db_image()[13], 3)

    def test_s7_bit_pump_write_latches_only_targeted_loop(self):
        self.assertTrue(plant.s7_apply_db_write(12, b"\x01", bit_mask=b"\x01"))
        self.assertEqual(
            plant.load_permanent_state()["modes"], {"1": "MANUAL", "2": "AUTO"}
        )
        self.assertEqual(plant.s7_get_pump_bits(), (1, 0))

    def test_s7_readonly_status_rejects_entire_item(self):
        before = plant._store().snapshot(True)
        self.assertFalse(
            plant.s7_apply_db_write(0, struct.pack(">fff", 40, 2, 10) + bytes(4))
        )
        self.assertEqual(plant._store().snapshot(True), before)

    def test_read_paths_never_create_a_backend(self):
        with patch.object(plant, "make_backend") as backend:
            for _ in range(3):
                self.request(3, 40001, 8)
                self.request(4, 30001, 3)
                S7._build_db_image()
            backend.assert_not_called()
