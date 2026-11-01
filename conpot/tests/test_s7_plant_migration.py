"""DB1 wire contracts and cross-protocol state under the threaded 1.0 runtime."""

import concurrent.futures
import os
import struct
import tempfile
import unittest
from unittest.mock import patch

from conpot.protocols.modbus import ai_honeypot as plant
from conpot.protocols.s7comm.s7 import S7
from conpot.protocols.s7comm.s7_memory_map import S7MemoryMap


def item(word_len=2, count=1, db=1, bit_address=0, area=0x84):
    return struct.pack(
        "!BBBBHHB", 0x12, 10, 0x10, word_len, count, db, area
    ) + bit_address.to_bytes(3, "big")


def request(function, items, data=b"", context=None):
    packet = S7().parse(
        S7(1, 0, 1, 0, bytes([function, len(items)]) + b"".join(items), data).pack()
    )
    return packet.handle(session_context=context)


class TestS7PlantMigration(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.enterContext(
            patch.object(
                plant, "STATE_FILE", os.path.join(directory.name, "plant.json")
            )
        )
        self.enterContext(patch.object(plant, "client", None))
        self.enterContext(patch.object(S7, "memory_map", S7MemoryMap()))
        for name in (
            "log_hacker_action",
            "log_plant_state_change",
            "log_cache_telemetry",
        ):
            self.enterContext(patch.object(plant, name))
        self.ics_log = self.enterContext(
            patch("conpot.protocols.s7comm.s7.log_ics_request")
        )
        state = plant._normalize_state(None)
        state["analog_inputs"] = {"30001": 70.125, "30002": 2.805, "30003": 75.5}
        state["coils"] = {"1": 1, "2": 0}
        plant.save_permanent_state(state)

    def test_real_read_and_byte_read_share_identical_values(self):
        _, real = request(4, [item(word_len=8, count=3)])
        _, byte = request(4, [item(count=12)])
        self.assertEqual(real[:4], b"\xff\x07\x00\x0c")
        self.assertEqual(byte[:4], b"\xff\x04\x00\x60")
        self.assertEqual(real[4:], byte[4:])
        self.assertAlmostEqual(struct.unpack(">f", real[4:8])[0], 70.125)

    def test_bit_write_preserves_the_other_pump_and_is_visible_in_modbus(self):
        with patch.object(plant, "make_backend") as trigger:
            _, status = request(
                5, [item(word_len=1, bit_address=97)], b"\x00\x03\x00\x01\x01"
            )
        self.assertEqual(status, b"\xff")
        trigger.assert_not_called()
        self.assertEqual(plant.process_hacker_action("READ", "1"), "01")
        self.assertEqual(plant.process_hacker_action("READ", "2"), "01")
        _, data = request(4, [item(word_len=1, count=2, bit_address=96)])
        self.assertEqual(data, b"\xff\x03\x00\x02\x03")
        _, status = request(
            5, [item(word_len=1, bit_address=96)], b"\x00\x03\x00\x01\x00"
        )
        self.assertEqual(status, b"\xff")
        self.assertEqual(plant.s7_get_pump_bits(), (0, 1))

    def test_multi_item_read_padding_and_full_error_headers(self):
        params, data = request(4, [item(bit_address=96), item(db=2), item(count=4)])
        self.assertEqual(params, b"\x04\x03")
        self.assertEqual(data[:6], b"\xff\x04\x00\x08\x01\x00")
        self.assertEqual(data[6:10], b"\x0a\x00\x00\x00")
        self.assertEqual(data[10:14], b"\xff\x04\x00\x20")
        self.assertEqual(len(data), 18)

    def test_multi_item_write_and_real_transport(self):
        payload = (
            b"\x00\x04\x00\x08\x03\x00" + b"\x00\x07\x00\x04" + struct.pack(">f", 88.5)
        )
        params, status = request(5, [item(bit_address=96), item(word_len=8)], payload)
        self.assertEqual(params, b"\x05\x02")
        self.assertEqual(status, b"\xff\xff")
        self.assertEqual(plant.s7_get_pump_bits(), (1, 1))
        self.assertEqual(
            int(plant.process_hacker_action("READ_ANALOG", "30001"), 16), 88
        )

    def test_control_fields_and_readonly_status_reject_an_invalid_full_write(self):
        _, status = request(
            5, [item(count=11, bit_address=104)], b"\x00\x04\x00\x58" + b"\xff" * 11
        )
        self.assertEqual(status, b"\x05")
        _, data = request(4, [item(count=11, bit_address=104)])
        expected = bytes((3, 0, 0)) + struct.pack(">ff", 70.0, 75.0)
        self.assertEqual(data[4:], expected)
        _, status = request(
            5, [item(count=2, bit_address=184)], b"\x00\x04\x00\x10\xff\xff"
        )
        self.assertEqual(status, b"\x05")
        _, data = request(4, [item(count=2, bit_address=184)])
        self.assertEqual(data, b"\x0a\x00\x00\x00")

    def test_invalid_write_lengths_and_nonfinite_sensors_do_not_mutate_state(self):
        initial = plant.load_permanent_state()["analog_inputs"]
        _, status = request(5, [item(count=4)], b"\x00\x04\x00\x08\x01")
        self.assertEqual(status, b"\x05")
        _, status = request(
            5, [item(word_len=8)], b"\x00\x07\x00\x04" + struct.pack(">f", float("nan"))
        )
        self.assertEqual(status, b"\x05")
        self.assertEqual(plant.load_permanent_state()["analog_inputs"], initial)

    def test_concurrent_bit_writes_and_request_attribution(self):
        def write(index):
            context = {
                "session_id": str(index),
                "src_ip": "127.0.0.1",
                "src_port": 20000 + index,
            }
            return request(
                5,
                [item(word_len=1, bit_address=96 + index % 2)],
                b"\x00\x03\x00\x01\x01",
                context,
            )[1]

        with concurrent.futures.ThreadPoolExecutor(max_workers=8) as executor:
            results = list(executor.map(write, range(24)))
        self.assertEqual(results, [b"\xff"] * 24)
        self.assertEqual(plant.s7_get_pump_bits(), (1, 1))
        for call in self.ics_log.call_args_list:
            self.assertEqual(
                call.kwargs["src_port"], 20000 + int(call.kwargs["session_id"])
            )


if __name__ == "__main__":
    unittest.main()
