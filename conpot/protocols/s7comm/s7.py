# References: S7_300-400_full_reference_handbook_ENGLISH.pdf
#             http://www.bj-ig.de/147.html
#             https://code.google.com/p/plcscan/source/browse/trunk/s7.py


from struct import pack, unpack

import struct
import conpot.core as conpot_core
from conpot.protocols.s7comm.exceptions import AssembleException, ParseException
from conpot.protocols.s7comm.s7_memory_map import S7AddressError, S7MemoryMap
from conpot.protocols.modbus import ai_honeypot as plant
from conpot.core.unified_logger import log_ics_request
from conpot.utils.networking import str_to_bytes
import logging

logger = logging.getLogger(__name__)

# PI-Service object for CPU control, and the start modes accepted in the data.
_CPU_CONTROL_OBJECT = b"P_PROGRAM"
_CPU_START_MODES = frozenset(
    {
        b"WARM",
        b"COLD",
        b"HOT",
        b"WARM_START",
        b"COLD_START",
        b"HOT_START",
    }
)
S7_ITEM_OK = 0xFF
S7_ITEM_ADDRESS_ERROR = 0x05
S7_ITEM_NOT_AVAILABLE = 0x0A
S7_AI_DB = 1
S7_AI_DB_SIZE = 64 if plant.drum_enabled() else 24
AREA_DB = 0x84

# Request-item word lengths (any-type) → bytes per element
_WORD_LEN_BYTES = {
    0x01: 0,  # BIT — handled specially
    0x02: 1,  # BYTE
    0x03: 1,  # CHAR
    0x04: 2,  # WORD
    0x05: 2,  # INT
    0x06: 4,  # DWORD
    0x07: 4,  # DINT
    0x08: 4,  # REAL
}


def _item_byte_length(word_len, count):
    if word_len == 0x01:
        return (count + 7) // 8
    unit = _WORD_LEN_BYTES.get(word_len)
    if unit is None:
        return count
    return count * unit


def _length_prefixed_strings(blob):
    """Pull ASCII strings stored as a length byte plus that many characters."""
    found = []
    index = 0
    while index < len(blob):
        length = blob[index]
        end = index + 1 + length
        if length and end <= len(blob):
            chunk = blob[index + 1 : end]
            if all(32 <= byte <= 126 for byte in chunk):
                found.append(chunk)
                index = end
                continue
        index += 1
    return found


# S7 packet
class S7(object):
    ssl_lists = {}
    memory_map = S7MemoryMap()
    # Emulated CPU mode. Never stop the listening greenlet; a stop probe must
    # not take the honeypot down.
    cpu_running = True

    def __init__(
        self,
        pdu_type=0,
        reserved=0,
        request_id=0,
        result_info=0,
        parameters="",
        data="",
        *,
        memory_map=None,
        ssl_lists=None,
    ):
        self.magic = 0x32
        self.pdu_type = pdu_type
        self.reserved = reserved
        self.request_id = request_id
        # sometimes "parameters"/"data" happen to be of type int, and not a byte string
        self.param_length = (
            len(parameters) if isinstance(parameters, bytes) else len(str(parameters))
        )
        self.data_length = (
            len(data) if isinstance(data, (bytes, str)) else len(str(data))
        )
        self.result_info = result_info
        self.parameters = parameters
        self.data = data
        self._session = None
        self._session_context = None
        self.memory_map = memory_map if memory_map is not None else S7.memory_map
        self.ssl_lists = ssl_lists if ssl_lists is not None else S7.ssl_lists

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
            0x28: ("plc_control", self.plc_control),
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

    def handle(self, current_client=None, session=None, session_context=None):
        self._session = session
        self._session_context = dict(session_context or {})
        if self.param in self.param_mapping:
            if self.param == 0x29:
                return self.param_mapping[self.param][1](current_client)
            # direct execution to the correct method based on the param
            return self.param_mapping[self.param][1]()
        return self.request_not_implemented()

    def request_not_implemented(self):
        raise ParseException("s7comm", "request not implemented in honeypot yet.")

    def _parse_request_items(self):
        """Parse any-type (0x10) request items from the parameter section."""
        params = self.parameters
        if not isinstance(params, bytes):
            params = str_to_bytes(params)
        if len(params) < 2:
            raise ParseException("s7comm", "truncated read/write parameters")
        item_count = params[1]
        offset = 2
        items = []
        for _ in range(item_count):
            if offset + 2 > len(params):
                raise ParseException("s7comm", "truncated request item")
            spec = params[offset]
            rest_len = params[offset + 1]
            item_end = offset + 2 + rest_len
            if spec != 0x12 or item_end > len(params):
                raise ParseException("s7comm", "malformed request item")
            body = params[offset + 2 : item_end]
            if len(body) != 10 or body[0] != 0x10:
                raise ParseException(
                    "s7comm", "unsupported or malformed addressing mode"
                )
            word_len = body[1]
            count = unpack("!H", body[2:4])[0]
            if word_len not in _WORD_LEN_BYTES or count == 0:
                raise ParseException("s7comm", "invalid transport or item count")
            db_number = unpack("!H", body[4:6])[0]
            area = body[6]
            bit_addr = (body[7] << 16) | (body[8] << 8) | body[9]
            items.append(
                {
                    "word_len": word_len,
                    "count": count,
                    "db_number": db_number,
                    "area": area,
                    "bit_addr": bit_addr,
                    "byte_offset": bit_addr >> 3,
                }
            )
            offset = item_end
        if offset != len(params) or not items:
            raise ParseException("s7comm", "invalid parameter length")
        return items

    def _parse_write_data_items(self, item_count):
        """Parse write request data items; lengths are even-padded between items."""
        raw = self.data
        if not isinstance(raw, bytes):
            raw = str_to_bytes(raw)
        offset = 0
        payloads = []
        for i in range(item_count):
            if offset + 4 > len(raw):
                raise ParseException("s7comm", "truncated write data item")
            # return_code (ignored on request), transport_size, length
            transport = raw[offset + 1]
            length_field = unpack("!H", raw[offset + 2 : offset + 4])[0]
            if transport not in (0x03, 0x04, 0x05, 0x06, 0x07, 0x09):
                raise ParseException("s7comm", "unsupported data transport")
            # BIT/BYTE/INTEGER lengths are bits; DINTEGER/REAL/OCTET are bytes.
            if transport in (0x03, 0x04, 0x05):
                byte_len = (length_field + 7) // 8
            else:
                byte_len = length_field
            data_start = offset + 4
            data_end = data_start + byte_len
            if data_end > len(raw):
                raise ParseException("s7comm", "truncated write data payload")
            payloads.append((transport, length_field, raw[data_start:data_end]))
            offset = data_end
            # Pad to even boundary when another item follows
            if i < item_count - 1 and (byte_len % 2) == 1:
                offset += 1
        if offset != len(raw):
            raise ParseException("s7comm", "invalid write data length")
        return payloads

    def _log_var_event(self, event_type, item, length, success, response):
        if self._session is not None:
            self._session.log_event(
                event_type=event_type,
                area=item["area"],
                db=item["db_number"],
                offset=item["byte_offset"],
                length=length,
                success=success,
            )
        context = self._session_context or {}
        log_ics_request(
            **{
                key: context.get(key)
                for key in ("session_id", "src_ip", "src_port", "dst_ip", "dst_port")
            },
            protocol="s7comm",
            unit_id=1,
            function_code=4 if event_type == "READ_VAR" else 5,
            function_name=event_type,
            request_type=(
                ("READ" if event_type == "READ_VAR" else "WRITE")
                if success
                else "ERROR"
            ),
            s7_db=item["db_number"],
            s7_offset=item["byte_offset"],
            s7_data_type={
                1: "BIT",
                2: "BYTE",
                3: "CHAR",
                4: "WORD",
                5: "INT",
                6: "DWORD",
                7: "DINT",
                8: "REAL",
            }[item["word_len"]],
            register_address=item["byte_offset"],
            register_count=item["count"],
            raw_pdu_hex=(
                self.parameters + (self.data if isinstance(self.data, bytes) else b"")
            ).hex(),
            response_pdu_hex=response.hex(),
            extra=(
                {}
                if success
                else {"error": "S7 address or data rejected", "is_error": True}
            ),
        )

    @staticmethod
    def _build_db_image(session_context=None, refresh=True):
        if plant.drum_enabled():
            return plant.drumboiler_io.db_image(plant.load_permanent_state())
        # One transaction: sensor values and both coils describe the same instant.
        with plant.STATE_LOCK:
            if refresh:
                sensors = plant.s7_get_sensor_floats(session_context=session_context)
                cooling, feed = plant.s7_get_pump_bits()
            else:
                state = plant.load_permanent_state()
                sensors = tuple(
                    float(state["analog_inputs"][key])
                    for key in ("30001", "30002", "30003")
                )
                cooling, feed = int(state["coils"]["1"]), int(state["coils"]["2"])
            image = bytearray(S7_AI_DB_SIZE)
            struct.pack_into(">fff", image, 0, *sensors)
            image[12] = (cooling & 1) | ((feed & 1) << 1)
            state = plant.load_permanent_state()
            image[13] = int(state["modes"]["1"] == "AUTO") | (
                int(state["modes"]["2"] == "AUTO") << 1
            )
            image[14] = state["override_mask"]
            struct.pack_into(
                ">ff",
                image,
                16,
                state["setpoints"]["temperature"],
                state["setpoints"]["water_level"],
            )
            return image

    @staticmethod
    def _is_plant(item):
        return item["area"] == AREA_DB and item["db_number"] == S7_AI_DB

    @staticmethod
    def _span(item):
        if item["word_len"] == 1:
            return ((item["bit_addr"] & 7) + item["count"] + 7) // 8
        if item["bit_addr"] & 7:
            raise S7AddressError("non-bit access must be byte aligned")
        return _item_byte_length(item["word_len"], item["count"])

    def _read_bytes(self, item, length, image=None):
        offset = item["byte_offset"]
        if self._is_plant(item):
            if offset + length > S7_AI_DB_SIZE:
                raise S7AddressError("DB1 address outside process image")
            if image is None:
                image = self._build_db_image(self._session_context)
            return bytes(image[offset : offset + length])
        return self.memory_map.read(item["area"], item["db_number"], offset, length)

    def request_read_var(self):
        """Read the plant DB1 overlay or the configured native S7 memory areas."""
        items = self._parse_request_items()
        image = (
            self._build_db_image(self._session_context)
            if any(self._is_plant(i) for i in items)
            else None
        )
        response_data = b""
        for index, item in enumerate(items):
            byte_len = _item_byte_length(item["word_len"], item["count"])
            try:
                raw = self._read_bytes(item, self._span(item), image)
                if item["word_len"] == 1:
                    shifted = int.from_bytes(raw, "little") >> (item["bit_addr"] & 7)
                    raw = (shifted & ((1 << item["count"]) - 1)).to_bytes(
                        byte_len, "little"
                    )
                    transport, wire_length = 0x03, item["count"]
                elif item["word_len"] == 8:
                    transport, wire_length = 0x07, byte_len
                elif item["word_len"] in (5, 7):
                    transport, wire_length = 0x05, byte_len * 8
                else:
                    transport, wire_length = 0x04, byte_len * 8
                chunk = pack("!BBH", S7_ITEM_OK, transport, wire_length) + raw
                success = True
            except S7AddressError:
                chunk = pack("!BBH", S7_ITEM_NOT_AVAILABLE, 0, 0)
                success = False
            self._log_var_event("READ_VAR", item, byte_len, success, chunk)
            if index < len(items) - 1 and len(chunk) % 2:
                chunk += b"\x00"
            response_data += chunk
        return pack("!BB", 0x04, len(items)), response_data

    def request_write_var(self):
        """Validate every item and atomically preserve unrelated bits on BIT writes."""
        items = self._parse_request_items()
        payloads = self._parse_write_data_items(len(items))
        status = b""
        for item, (transport, wire_length, payload) in zip(items, payloads):
            expected = _item_byte_length(item["word_len"], item["count"])
            try:
                span = self._span(item)
                if len(payload) != expected or (
                    item["word_len"] == 1
                    and (transport != 0x03 or wire_length != item["count"])
                ):
                    raise S7AddressError("write length does not match request")
                if item["word_len"] != 1 and transport == 0x03:
                    raise S7AddressError("BIT transport for non-bit request")
                lock = (
                    plant.STATE_LOCK if self._is_plant(item) else self.memory_map.lock
                )
                with lock:
                    # Read first to validate bounds even when the written bytes are reserved.
                    image = (
                        self._build_db_image(refresh=False)
                        if self._is_plant(item)
                        else None
                    )
                    old = self._read_bytes(item, span, image)
                    raw = payload
                    if item["word_len"] == 1:
                        shift = item["bit_addr"] & 7
                        mask = ((1 << item["count"]) - 1) << shift
                        updated = (int.from_bytes(old, "little") & ~mask) | (
                            (int.from_bytes(payload, "little") << shift) & mask
                        )
                        raw = updated.to_bytes(span, "little")
                    if self._is_plant(item):
                        if not plant.s7_apply_db_write(
                            item["byte_offset"],
                            raw,
                            self._session_context,
                            bit_mask=(
                                mask.to_bytes(span, "little")
                                if item["word_len"] == 1
                                else None
                            ),
                        ):
                            raise S7AddressError("unsupported partial sensor write")
                    else:
                        self.memory_map.write(
                            item["area"], item["db_number"], item["byte_offset"], raw
                        )
                result, success = bytes([S7_ITEM_OK]), True
            except S7AddressError:
                result, success = bytes([S7_ITEM_ADDRESS_ERROR]), False
            status += result
            self._log_var_event("WRITE_VAR", item, len(payload), success, result)
        return pack("!BB", 0x05, len(items)), status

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

        if len(packet) != 10 + header_offset + self.param_length + self.data_length:
            raise ParseException("s7comm", "incorrect S7 packet length")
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
        logger.info("Stop signal received from %s", current_client)
        S7.cpu_running = False
        if self._session is not None:
            self._session.log_event(event_type="PLC_STOP")
        return b"\x29", b""

    def plc_control(self):
        """PI-Service (0x28). Only warm/cold/hot start is emulated."""
        params = self.parameters
        data = self.data
        if not isinstance(params, bytes):
            params = str_to_bytes(params)
        if not isinstance(data, bytes):
            data = str_to_bytes(data)
        param_strings = _length_prefixed_strings(params)
        data_strings = _length_prefixed_strings(data)
        if _CPU_CONTROL_OBJECT in param_strings and any(
            mode in _CPU_START_MODES for mode in data_strings
        ):
            S7.cpu_running = True
            if self._session is not None:
                self._session.log_event(event_type="PLC_START")
            return b"\x28", b""
        return self.request_not_implemented()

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

        # No matching SSL/SZL handler — return empty byte payloads (not ints).
        # Returning ints used to crash S7.__init__ via len(data).
        return b"", b""

    # W#16#xy11 - module identification
    def request_ssl_17(self, data_ssl_index):
        # just for convenience
        current_ssl = self.ssl_lists["W#16#xy11"]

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
                0x5633,  # 1  WORD   ( 'V' and first digit '3' as ASCII bytes )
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
                0x5633,  # 1  WORD   ( 'V' and first digit '3' as ASCII bytes )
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
        current_ssl = self.ssl_lists["W#16#xy1C"]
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
