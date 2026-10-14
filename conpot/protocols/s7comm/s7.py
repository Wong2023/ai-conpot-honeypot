# References: S7_300-400_full_reference_handbook_ENGLISH.pdf
#             http://www.bj-ig.de/147.html
#             https://code.google.com/p/plcscan/source/browse/trunk/s7.py


import os
import sys
from struct import pack, unpack

import struct
import conpot.core as conpot_core
from conpot.protocols.s7comm.exceptions import AssembleException, ParseException
from conpot.utils.networking import str_to_bytes
import logging

logger = logging.getLogger(__name__)

# The AI simulation engine lives next to the Modbus slave; reuse the same
# shared plant state so Modbus and S7 attackers see one consistent factory.
_modbus_dir = os.path.normpath(
    os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "modbus")
)
if _modbus_dir not in sys.path:
    sys.path.insert(0, _modbus_dir)

try:
    from conpot.protocols.modbus.ai_honeypot import (
        s7_get_sensor_floats,
        s7_get_pump_bits,
        s7_apply_db_write,
    )
except ImportError:
    try:
        from ai_honeypot import (
            s7_get_sensor_floats,
            s7_get_pump_bits,
            s7_apply_db_write,
        )
    except Exception as _ai_import_err:
        s7_get_sensor_floats = s7_get_pump_bits = s7_apply_db_write = None
        logger.warning("AI honeypot unavailable for S7comm: %s", _ai_import_err)

try:
    from conpot.core.unified_logger import log_ics_request, get_plant_state_snapshot
except ImportError:
    _core_dir = os.path.normpath(
        os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "core")
    )
    if _core_dir not in sys.path:
        sys.path.insert(0, _core_dir)
    from unified_logger import log_ics_request, get_plant_state_snapshot

# DB1 is the process image of the simulated boiler (see ai_honeypot.py).
S7_AI_DB = 1
S7_AI_DB_SIZE = 24  # bytes: 3 REALs at 0/4/8, pump byte at 12, rest reserved
AREA_DB = 0x84

# Data-section transport sizes (response / write-data coding).
TRANSPORT_BIT = 0x03
TRANSPORT_BYTE_WORD_DWORD = 0x04
TRANSPORT_INTEGER = 0x05
TRANSPORT_REAL = 0x07

# Item-spec (request) transport sizes: code -> (name, byte width of element).
REQ_TRANSPORT_SIZES = {
    0x01: ("BIT", 1),
    0x02: ("BYTE", 1),
    0x03: ("CHAR", 1),
    0x04: ("WORD", 2),
    0x05: ("INT", 2),
    0x06: ("DWORD", 4),
    0x07: ("DINT", 4),
    0x08: ("REAL", 4),
}


# S7 packet
class S7(object):
    ssl_lists = {}

    def __init__(
        self,
        pdu_type=0,
        reserved=0,
        request_id=0,
        result_info=0,
        parameters="",
        data="",
    ):
        self.magic = 0x32
        self.pdu_type = pdu_type
        self.reserved = reserved
        self.request_id = request_id
        # sometimes "parameters" happen to be of type int, and not a byte string
        self.param_length = (
            len(parameters) if isinstance(parameters, bytes) else len(str(parameters))
        )
        self.data_length = len(data)
        self.result_info = result_info
        self.parameters = parameters
        self.data = data

        # param codes (http://www.bj-ig.de/147.html):
        # maps request types to methods
        self.param_mapping = {
            0x00: ("diagnostics", self.request_diagnostics),
            0x04: ("read", self.request_read_var),
            0x05: ("write", self.request_write_var),
            0x1A: ("request_download", self.request_not_implemented),
            0x1B: ("download_block", self.request_not_implemented),
            0x1C: ("end_download", self.request_not_implemented),
            0x1D: ("start_upload", self.request_not_implemented),
            0x1E: ("upload", self.request_not_implemented),
            0x1F: ("end_upload", self.request_not_implemented),
            0x28: ("insert_block", self.request_not_implemented),
            0x29: ("plc_stop", self.plc_stop_signal),
        }

        # maps valid pdu codes to name
        self.pdu_mapping = {
            0x01: set("request_pdu"),
            0x02: set("known_but_unindentified_pdu"),
            0x03: set("response_pdu"),
            0x07: set("system_status_list"),
        }

        self.data_bus = conpot_core.get_databus()

    def __len__(self):
        if self.pdu_type in (2, 3):
            return 12 + int(self.param_length) + int(self.data_length)
        else:
            return 10 + int(self.param_length) + int(self.data_length)

    def handle(self, current_client=None, session_context=None):
        if self.param in self.param_mapping:
            try:
                if self.param == 0x29:
                    params, data = self.param_mapping[self.param][1](current_client)
                    return params, data, 0x07, 0
                if self.param in (0x04, 0x05):
                    # Read Var / Write Var: Ack_Data response (pdu type 3, no error)
                    params, data = self.param_mapping[self.param][1](
                        session_context=session_context
                    )
                    return params, data, 0x03, 0
                # direct execution to the correct method based on the param
                params, data = self.param_mapping[self.param][1]()
                return params, data, 0x07, 0
            except ParseException:
                raise
            except Exception as e:
                logger.error("S7 handling error for param 0x%02X: %s", self.param, e)
                return b"", b"", 0x03, 0x8104
        else:
            logger.warning(
                "Unsupported S7 parameter code: 0x%02X",
                self.param if self.param is not None else 0,
            )
            return b"", b"", 0x03, 0x8104

    def request_not_implemented(self):
        raise ParseException("s7comm", "request not implemented in honeypot yet.")

    # --- Read Var (0x04) / Write Var (0x05): DB1 is wired to the AI plant ---

    @staticmethod
    def _ai_available():
        return s7_get_sensor_floats is not None

    @staticmethod
    def _parse_var_items(params):
        """Parse S7ANY address items from a Read/Write Var parameter block.
        Returns a list of dicts with transport name, count, db, area, byte/bit."""
        if len(params) < 2:
            raise ParseException("s7comm", "malformed read/write parameter block")
        item_count = params[1]
        items = []
        pos = 2
        for _ in range(item_count):
            if pos + 12 > len(params):
                raise ParseException("s7comm", "truncated S7ANY item spec")
            spec = params[pos : pos + 12]
            if spec[0] != 0x12 or spec[2] != 0x10:
                raise ParseException("s7comm", "unsupported address specification")
            transport_code = spec[3]
            if transport_code not in REQ_TRANSPORT_SIZES:
                raise ParseException("s7comm", "unsupported transport size")
            name, width = REQ_TRANSPORT_SIZES[transport_code]
            count = unpack("!H", spec[4:6])[0]
            db_number = unpack("!H", spec[6:8])[0]
            area = spec[8]
            bit_address = int.from_bytes(spec[9:12], "big")
            items.append(
                {
                    "transport": name,
                    "width": width,
                    "count": max(1, count),
                    "db": db_number,
                    "area": area,
                    "byte": bit_address >> 3,
                    "bit": bit_address & 7,
                }
            )
            pos += 12
        return items

    @staticmethod
    def _build_db_image(session_context=None):
        """DB1 as a byte array: 3 sensor REALs + pump bits byte + reserved."""
        image = bytearray(S7_AI_DB_SIZE)
        temp, pressure, level = s7_get_sensor_floats(session_context=session_context)
        struct.pack_into(">f", image, 0, temp)
        struct.pack_into(">f", image, 4, pressure)
        struct.pack_into(">f", image, 8, level)
        cooling, feed = s7_get_pump_bits()
        image[12] = (cooling & 1) | ((feed & 1) << 1)
        return image

    @staticmethod
    def _read_response_transport(item):
        if item["transport"] == "BIT":
            return TRANSPORT_BIT
        if item["transport"] in ("INT", "DINT"):
            return TRANSPORT_INTEGER
        if item["transport"] == "REAL":
            return TRANSPORT_REAL
        return TRANSPORT_BYTE_WORD_DWORD

    def request_read_var(self, session_context=None):
        items = self._parse_var_items(self.parameters)
        image = (
            self._build_db_image(session_context=session_context)
            if self._ai_available()
            else None
        )
        resp_data = b""
        src_ip = session_context.get("src_ip") if session_context else None
        src_port = session_context.get("src_port") if session_context else None
        dst_ip = session_context.get("dst_ip") if session_context else None
        dst_port = session_context.get("dst_port") if session_context else None
        session_id = session_context.get("session_id") if session_context else None

        for item_index, item in enumerate(items):
            if (
                image is None
                or item["area"] != AREA_DB
                or item["db"] != S7_AI_DB
                or item["byte"] >= S7_AI_DB_SIZE
            ):
                # 0x0A = object does not exist (real S7 error for a bad DB read)
                err_resp = pack("!BBH", 0x0A, 0x00, 0)
                resp_data += err_resp
                log_ics_request(
                    session_id=session_id,
                    src_ip=src_ip,
                    src_port=src_port,
                    dst_ip=dst_ip,
                    dst_port=dst_port,
                    protocol="s7comm",
                    unit_id=1,
                    function_code=4,
                    function_name="READ_VAR",
                    request_type="ERROR",
                    s7_db=item.get("db"),
                    s7_offset=item.get("byte"),
                    s7_data_type=item.get("transport"),
                    register_address=item.get("byte"),
                    register_count=item.get("count"),
                    raw_pdu_hex=(
                        self.parameters.hex()
                        if isinstance(self.parameters, bytes)
                        else str(self.parameters)
                    ),
                    response_pdu_hex=err_resp.hex(),
                    extra={
                        "error": "S7 read rejected (invalid address or DB)",
                        "is_error": True,
                        "s7_return_code": 0x0A,
                    },
                )
                continue

            size = item["width"] * item["count"]
            if item["transport"] == "BIT":
                payload = bytes([(image[item["byte"]] >> item["bit"]) & 1])
            else:
                end = min(item["byte"] + size, S7_AI_DB_SIZE)
                payload = bytes(image[item["byte"] : end]).ljust(size, b"\x00")
            item_resp = (
                pack(
                    "!BBH", 0xFF, self._read_response_transport(item), len(payload) * 8
                )
                + payload
            )
            resp_data += item_resp
            if len(payload) % 2 and item_index < len(items) - 1:
                resp_data += b"\x00"  # Align the next item, never pad the final item.

            log_ics_request(
                session_id=session_id,
                src_ip=src_ip,
                src_port=src_port,
                dst_ip=dst_ip,
                dst_port=dst_port,
                protocol="s7comm",
                unit_id=1,
                function_code=4,
                function_name="READ_VAR",
                request_type="READ",
                s7_db=item.get("db"),
                s7_offset=item.get("byte"),
                s7_data_type=item.get("transport"),
                register_address=item.get("byte"),
                register_count=item.get("count"),
                raw_pdu_hex=(
                    self.parameters.hex()
                    if isinstance(self.parameters, bytes)
                    else str(self.parameters)
                ),
                response_pdu_hex=item_resp.hex(),
            )
        return pack("!BB", 0x04, len(items)), resp_data

    def request_write_var(self, session_context=None):
        items = self._parse_var_items(self.parameters)
        # Data section: per item -> return code, transport size, bit length, bytes
        pos = 0
        resp_data = b""
        src_ip = session_context.get("src_ip") if session_context else None
        src_port = session_context.get("src_port") if session_context else None
        dst_ip = session_context.get("dst_ip") if session_context else None
        dst_port = session_context.get("dst_port") if session_context else None
        session_id = session_context.get("session_id") if session_context else None

        for item in items:
            if pos + 4 > len(self.data):
                raise ParseException("s7comm", "truncated write data section")
            data_transport = self.data[pos + 1]
            bit_length = unpack("!H", self.data[pos + 2 : pos + 4])[0]
            byte_length = (bit_length + 7) // 8
            start = pos + 4
            if start + byte_length > len(self.data):
                raise ParseException("s7comm", "truncated write payload")
            payload = self.data[start : start + byte_length]
            pos = start + byte_length + (byte_length % 2)  # skip alignment fill

            expected_len = (
                1
                if (data_transport == TRANSPORT_BIT or item["transport"] == "BIT")
                else (item["width"] * item["count"])
            )
            ok = (
                self._ai_available()
                and item["area"] == AREA_DB
                and item["db"] == S7_AI_DB
                and item["byte"] < S7_AI_DB_SIZE
                and len(payload) >= expected_len
            )
            if ok:
                if data_transport == TRANSPORT_BIT or item["transport"] == "BIT":
                    mask = 1 << item["bit"]
                    raw = bytes([payload[0] & mask])
                else:
                    raw = bytes(payload[:expected_len])
                try:
                    write_ok = s7_apply_db_write(
                        item["byte"], raw, session_context=session_context
                    )
                    if write_ok is False:
                        ok = False
                except Exception as write_err:
                    logger.error("AI S7 write failed: %s", write_err)
                    ok = False
            # 0xFF = success, 0x0A = object does not exist / invalid item length
            item_ret = pack("!B", 0xFF if ok else 0x0A)
            resp_data += item_ret

            log_ics_request(
                session_id=session_id,
                src_ip=src_ip,
                src_port=src_port,
                dst_ip=dst_ip,
                dst_port=dst_port,
                protocol="s7comm",
                unit_id=1,
                function_code=5,
                function_name="WRITE_VAR",
                request_type="WRITE" if ok else "ERROR",
                s7_db=item.get("db"),
                s7_offset=item.get("byte"),
                s7_data_type=item.get("transport"),
                register_address=item.get("byte"),
                register_count=item.get("count"),
                raw_pdu_hex=(
                    (self.parameters + self.data).hex()
                    if isinstance(self.parameters, bytes)
                    and isinstance(self.data, bytes)
                    else None
                ),
                response_pdu_hex=item_ret.hex(),
                extra=(
                    None
                    if ok
                    else {
                        "error": "S7 write rejected (invalid address or truncated payload)",
                        "is_error": True,
                        "s7_return_code": 0x0A,
                    }
                ),
            )
        return pack("!BB", 0x05, len(items)), resp_data

    def pack(self):
        if self.pdu_type not in self.pdu_mapping:
            raise AssembleException("s7comm", "invalid or unsupported pdu type")
        elif self.pdu_type in (2, 3):
            # type 2 and 3 feature an additional RESULT INFORMATION header
            return (
                pack(
                    "!BBHHHHH",
                    self.magic,
                    self.pdu_type,
                    self.reserved,
                    self.request_id,
                    self.param_length,
                    self.data_length,
                    self.result_info,
                )
                + str_to_bytes(self.parameters)
                + str_to_bytes(self.data)
            )
        else:
            return (
                pack(
                    "!BBHHHH",
                    self.magic,
                    self.pdu_type,
                    self.reserved,
                    self.request_id,
                    self.param_length,
                    self.data_length,
                )
                + str_to_bytes(self.parameters)
                + str_to_bytes(self.data)
            )

    def parse(self, packet):
        # dissect fixed header
        try:
            fixed_header = unpack("!BBHHHH", packet[:10])
        except struct.error:
            raise ParseException("s7comm", "malformed fixed packet header structure")

        self.magic = int(fixed_header[0])

        if self.magic != 0x32:
            raise ParseException(
                "s7comm",
                "bad magic number, expected 0x32 but got {0}.".format(self.magic),
            )

        self.pdu_type = fixed_header[1]
        self.reserved = fixed_header[2]
        self.request_id = fixed_header[3]
        self.param_length = fixed_header[4]
        self.data_length = fixed_header[5]

        # dissect variable header

        if self.pdu_type in (2, 3):
            # type 2 and 3 feature an additional RESULT INFORMATION header
            self.result_info = unpack("!H", packet[10:12])
            header_offset = 2
        else:
            header_offset = 0

        self.parameters = packet[
            10 + header_offset : 10 + header_offset + self.param_length
        ]
        self.data = packet[
            10
            + header_offset
            + self.param_length : 10
            + header_offset
            + self.param_length
            + self.data_length
        ]

        try:
            self.param = unpack("!B", self.parameters[:1])[0]
        except:
            raise ParseException("s7comm", "invalid packet")

        return self

    # SSL/SZL System Status List/Systemzustandsliste
    def plc_stop_signal(self, current_client):
        # This function gets executed after plc stop signal is received the function stops the server for a while and then restarts it
        logger.info("Stop signal recieved from {}".format(current_client))
        return str_to_bytes("0x00"), str_to_bytes("0x29")

    def request_diagnostics(self):
        # semi-check
        try:
            unpack("!BBBBBBBB", self.parameters[:8])
        except struct.error:
            raise ParseException("s7comm", "malformed SSL/SZL parameter structure")

        chunk = self.data
        chunk_id = 0

        while chunk:
            try:
                ssl_chunk_header = unpack("!BBH", chunk[:4])
            except struct.error:
                raise ParseException("s7comm", "malformed SSL/SZL data structure")

            # dissect data blocks

            # data_error_code = ssl_chunk_header[0]
            # data_data_type = ssl_chunk_header[1]
            data_next_bytes = ssl_chunk_header[2]
            data_ssl_id = ""
            data_ssl_index = ""
            # data_ssl_unknown = ""

            if data_next_bytes > 0:
                data_ssl_id = unpack("!H", chunk[4:6])[0]

            if data_next_bytes > 1:
                data_ssl_index = unpack("!H", chunk[6:8])[0]

            if data_next_bytes > 2:
                # data_ssl_unknown = chunk[8 : 4 + data_next_bytes]
                pass

            # map request ssl to method
            if hasattr(self, "request_ssl_{0}".format(data_ssl_id)):
                m = getattr(self, "request_ssl_{0}".format(data_ssl_id))
                _, params, data = m(data_ssl_index)
                return params, data

            chunk = chunk[4 + data_next_bytes :]
            chunk_id += 1

        return 0x00, 0x00

    # W#16#xy11 - module identification
    def request_ssl_17(self, data_ssl_index):
        # just for convenience
        current_ssl = S7.ssl_lists["W#16#xy11"]

        if data_ssl_index == 1:  # 0x0001 - component identification
            ssl_index_description = "Component identification"

            ssl_resp_data = pack(
                "!HHHHH20sHHH",
                17,  # 1  WORD   ( ID )
                data_ssl_index,  # 1  WORD   ( Index )
                28,  # 1  WORD   ( Length of payload after element count )
                0x01,  # 1  WORD   ( 1 element follows )
                data_ssl_index,  # 1  WORD   ( Data Index )
                str_to_bytes(self.data_bus.get_value(current_ssl["W#16#0001"])),
                # 10 WORDS  ( MLFB of component: 20 bytes => 19 chars + 1 blank (0x20) )
                0x0,  # 1  WORD   ( RESERVED )
                0x0,  # 1  WORD   ( Output state of component )
                0x0,
            )  # 1  WORD   ( RESERVED )

            ssl_resp_head = pack(
                "!BBH",
                0xFF,  # 1  BYTE   ( Data Error Code. 0xFF = OK )
                0x09,  # 1  BYTE   ( Data Type. 0x09 = Char/String )
                len(ssl_resp_data),
            )  # 1  WORD   ( Length of following data )

        elif data_ssl_index == 6:  # 0x0006 - hardware identification
            ssl_index_description = "Hardware identification"

            ssl_resp_data = pack(
                "!HHHHH20sHHH",
                17,  # 1  WORD   ( ID )
                data_ssl_index,  # 1  WORD   ( Index )
                28,  # 1  WORD   ( Length of payload after element count )
                0x01,  # 1  WORD   ( 1 element follows )
                data_ssl_index,  # 1  WORD   ( Data Index )
                str_to_bytes(self.data_bus.get_value(current_ssl["W#16#0006"])),
                # 10 WORDS  ( MLFB of component: 20 bytes => 19 chars + 1 blank (0x20) )
                0x0,  # 1  WORD   ( RESERVED )
                "V3",  # 1  WORD   ( 'V' and first digit of version number )
                0x539,
            )  # 1  WORD   ( remaining digits of version number )

            ssl_resp_head = pack(
                "!BBH",
                0xFF,  # 1  BYTE   ( Data Error Code. 0xFF = OK )
                0x09,  # 1  BYTE   ( Data Type. 0x09 = Char/String )
                len(ssl_resp_data),
            )  # 1  WORD   ( Length of following data )

        elif data_ssl_index == 7:  # 0x0007 - firmware identification
            ssl_index_description = "Firmware identification"

            ssl_resp_data = pack(
                "!HHHHH20sHHH",
                17,  # 1  WORD   ( ID )
                data_ssl_index,  # 1  WORD   ( Index )
                28,  # 1  WORD   ( Length of payload after element count )
                0x01,  # 1  WORD   ( 1 element follows )
                data_ssl_index,  # 1  WORD   ( Data Index )
                str_to_bytes(str(0x0)),  # 10 WORDS  ( RESERVED )
                0x0,  # 1  WORD   ( RESERVED )
                "V3",  # 1  WORD   ( 'V' and first digit of version number )
                0x53A,
            )  # 1  WORD   ( remaining digits of version number )

            ssl_resp_head = pack(
                "!BBH",
                0xFF,  # 1  BYTE   ( Data Error Code. 0xFF = OK )
                0x09,  # 1  BYTE   ( Data Type. 0x09 = Char/String )
                len(ssl_resp_data),
            )  # 1  WORD   ( Length of following data )
        else:
            ssl_index_description = "UNKNOWN / UNDEFINED / RESERVED {0}".format(
                hex(data_ssl_index)
            )
            ssl_resp_data = ""
            ssl_resp_head = ""

        ssl_resp_params = pack(
            "!BBBBBBBB",
            0x00,  # SSL DIAG
            0x01,  # unknown
            0x12,  # unknown
            0x08,  # bytes following
            0x12,  # unknown, maybe 0x11 + 1
            0x84,  # function; response to 0x44
            0x01,  # subfunction; readszl
            0x01,
        )  # sequence ( = sequence + 1 )
        return ssl_index_description, ssl_resp_params, ssl_resp_head + ssl_resp_data

    # W#16#011C
    def request_ssl_28(self, data_ssl_index):
        # just for convenience
        current_ssl = S7.ssl_lists["W#16#xy1C"]
        # initiate header for mass component block
        ssl_resp_data = pack(
            "!HHHH",
            28,  # 1  WORD   ( ID )
            data_ssl_index,  # 1  WORD   ( Index )
            34,  # 1  WORD   ( Length of payload after element count )
            0x08,
        )  # 1  WORD   ( 2 elements follow )

        # craft module data 0x0001 - automation system name
        ssl_resp_data += pack(
            "!H24s8s",
            0x01,  # 1  WORD   ( Data Index )
            str_to_bytes(
                self.data_bus.get_value(current_ssl["W#16#0001"])
            ),  # TODO: PADDING
            # 'System Name             ', # 12 WORDS  ( Name of automation system, padded with (0x00) )
            str_to_bytes(""),
        )  # 4  WORDS  ( RESERVED )

        # craft module data 0x0002 - component name
        ssl_resp_data += pack(
            "!H24s8s",
            0x02,  # 1  WORD   ( Data Index )
            str_to_bytes(self.data_bus.get_value(current_ssl["W#16#0002"])),
            # 12 WORDS  ( Name of component, padded with (0x00) )
            str_to_bytes(""),
        )  # 4  WORDS  ( RESERVED )

        # craft module data 0x0003 - plant identification
        ssl_resp_data += pack(
            "!H32s",
            0x03,  # 1  WORD   ( Data Index )
            str_to_bytes(self.data_bus.get_value(current_ssl["W#16#0003"])),
        )
        # 16 WORDS  ( Name of plant, padded with (0x00) )

        # craft module data 0x0004 - copyright
        ssl_resp_data += pack(
            "!H26s6s",
            0x04,  # 1  WORD   ( Data Index )
            str_to_bytes(
                self.data_bus.get_value(current_ssl["W#16#0004"])
            ),  # 13 WORDS  ( CONSTANT )
            str_to_bytes(""),
        )  # 3  WORDS  ( RESERVED )

        # craft module data 0x0005 - module serial number
        ssl_resp_data += pack(
            "!H24s8s",
            0x05,  # 1  WORD   ( Data Index )
            str_to_bytes(self.data_bus.get_value(current_ssl["W#16#0005"])),
            # 12 WORDS  ( Unique Serial Number )
            str_to_bytes(""),
        )  # 4  WORDS  ( RESERVED )

        # craft module data 0x0007 - module type name
        ssl_resp_data += pack(
            "!H32s",
            0x07,  # 1  WORD   ( Data Index )
            str_to_bytes(self.data_bus.get_value(current_ssl["W#16#0007"])),
        )
        # 16 WORDS  ( CPU type name, padded wit (0x00) )

        # craft module data 0x000a - OEM ID of module
        ssl_resp_data += pack(
            "!H20s6s2s4s",
            0x0A,  # 1  WORD   ( Data Index )
            str_to_bytes(self.data_bus.get_value(current_ssl["W#16#000A"])),
            # 10 WORDS  ( OEM-Copyright Text, padded with (0x00) )
            str_to_bytes(
                ""
            ),  # 3  WORDS  ( OEM Copyright Text padding to 26 characters )
            str_to_bytes(""),  # 1  WORD   ( OEM ID provided by Siemens )
            str_to_bytes(""),
        )  # 2  WORDS  ( OEM user defined ID )

        # craft module data 0x000b - location
        ssl_resp_data += pack(
            "!H32s",
            0x0B,  # 1  WORD   ( Data Index )
            str_to_bytes(self.data_bus.get_value(current_ssl["W#16#000B"])),
        )
        # 16 WORDS  ( Location String, padded with (0x00) )

        # craft leading response header
        ssl_resp_head = pack(
            "!BBH",
            0xFF,  # 1  BYTE   ( Data Error Code. 0xFF = OK )
            0x09,  # 1  BYTE   ( Data Type. 0x09 = Char/String )
            len(ssl_resp_data),
        )  # 1  WORD   ( Length of following data )

        ssl_resp_packet = ssl_resp_head + ssl_resp_data
        ssl_resp_params = pack(
            "!BBBBBBBB",
            0x00,  # SSL DIAG
            0x01,  # unknown
            0x12,  # unknown
            0x08,  # bytes following
            0x12,  # unknown, maybe 0x11 + 1
            0x84,  # function; response to 0x44
            0x01,  # subfunction; readszl
            0x01,
        )  # sequence ( = sequence + 1 )

        return "", ssl_resp_params, ssl_resp_packet
