# modified by Sooky Peter <xsooky00@stud.fit.vutbr.cz>
# Brno University of Technology, Faculty of Information Technology
import struct
import codecs
import logging

try:
    from lxml import etree
except ImportError:
    etree = None

try:
    from modbus_tk.modbus import (
        Databank,
        DuplicatedKeyError,
        MissingKeyError,
        ModbusInvalidRequestError,
    )
    from modbus_tk import defines
except ImportError:

    class Databank:
        def __init__(self):
            self._slaves = {}

        def get_slave(self, s_id):
            return self._slaves.get(s_id)

    class DuplicatedKeyError(Exception):
        pass

    class MissingKeyError(Exception):
        pass

    class ModbusInvalidRequestError(Exception):
        pass

    class defines:
        SLAVE_DEVICE_FAILURE = 4
        ILLEGAL_FUNCTION = 1
        READ_COILS = 1
        READ_DISCRETE_INPUTS = 2
        READ_HOLDING_REGISTERS = 3
        READ_INPUT_REGISTERS = 4
        WRITE_SINGLE_COIL = 5
        WRITE_SINGLE_REGISTER = 6
        WRITE_MULTIPLE_COILS = 15
        WRITE_MULTIPLE_REGISTERS = 16
        DEVICE_INFO = 43
        REPORT_SLAVE_ID = 17


try:
    from conpot.core.unified_logger import log_ics_request
except ImportError:
    try:
        from unified_logger import log_ics_request
    except ImportError:

        def log_ics_request(*args, **kwargs):
            pass


logger = logging.getLogger(__name__)


class SlaveBase(Databank):
    """
    Database keeping track of the slaves.
    """

    def __init__(self, template):
        Databank.__init__(self)
        if etree is not None and template:
            self.dom = etree.parse(template)
        else:
            self.dom = None

    def add_slave(self, slave_id, unsigned=True, memory=None):
        """
        Add a new slave with the given id
        """
        # ``modbus_tk.Server._configure_slaves`` passes a pre-built Slave
        # instance, whereas Conpot's template loader passes an integer id.
        # Supporting both forms keeps this custom databank active instead of
        # silently falling back to modbus_tk's stock Databank (which cannot
        # forward our per-connection session metadata).
        if hasattr(slave_id, "_id"):
            slave = slave_id
            actual_id = int(slave._id)
            if (actual_id < 0) or (actual_id > 255):
                raise Exception("Invalid slave id %d" % actual_id)
            if actual_id in self._slaves:
                raise DuplicatedKeyError("Slave %d already exists" % actual_id)
            self._slaves[actual_id] = slave
            return slave

        if (slave_id < 0) or (slave_id > 255):
            raise Exception("Invalid slave id %d" % slave_id)
        if slave_id not in self._slaves:
            from conpot.protocols.modbus.slave import MBSlave

            self._slaves[slave_id] = MBSlave(slave_id, self.dom)
            return self._slaves[slave_id]
        else:
            raise DuplicatedKeyError("Slave %d already exists" % slave_id)

    def handle_request(self, query, request, mode, session_context=None):
        """
        Handles a request. Return value is a tuple where element 0
        is the response object and element 1 is a dictionary
        of items to log.
        """
        request_pdu = None
        response_pdu = b""
        slave_id = None
        function_code = None
        func_code = None
        slave = None
        response = None

        src_ip = session_context.get("src_ip") if session_context else None
        src_port = session_context.get("src_port") if session_context else None
        dst_ip = session_context.get("dst_ip") if session_context else None
        dst_port = session_context.get("dst_port") if session_context else None
        session_id = session_context.get("session_id") if session_context else None

        def log_unit_error(message, unit_id, function, request_pdu, response_pdu):
            log_ics_request(
                session_id=session_id,
                src_ip=src_ip,
                src_port=src_port,
                dst_ip=dst_ip,
                dst_port=dst_port,
                protocol="modbus",
                unit_id=unit_id,
                function_code=function,
                request_type="ERROR",
                raw_pdu_hex=(
                    request_pdu.hex() if isinstance(request_pdu, bytes) else ""
                ),
                response_pdu_hex=(
                    response_pdu.hex() if isinstance(response_pdu, bytes) else ""
                ),
                extra={
                    "error": message,
                    "is_error": True,
                    "exception_code": defines.SLAVE_DEVICE_FAILURE,
                    "address_valid": False,
                },
            )

        def find_slave(unit_id):
            try:
                return self.get_slave(unit_id)
            except MissingKeyError:
                return None

        try:
            # extract the pdu and the slave id
            slave_id, request_pdu = query.parse_request(request)
            if request_pdu and len(request_pdu) > 0:
                (func_code,) = struct.unpack(">B", request_pdu[:1])

            logger.debug("Working mode: %s" % mode)

            if mode == "tcp":
                # Route any valid Modbus TCP unit id (0-247, plus legacy 255).
                # Without this, slaves declared in the template (e.g. id 1 and 2)
                # are unreachable over TCP and always get SLAVE_DEVICE_FAILURE.
                if slave_id == 255 or 0 <= slave_id <= 247:
                    slave = find_slave(slave_id)
                    if slave is not None:
                        response_pdu = slave.handle_request(
                            request_pdu, session_context=session_context
                        )
                        response = query.build_response(response_pdu)
                    else:
                        fc = func_code or 0
                        r = struct.pack(
                            ">BB", (fc + 0x80) & 0xFF, defines.SLAVE_DEVICE_FAILURE
                        )
                        response_pdu = r
                        response = query.build_response(r)
                        log_unit_error(
                            f"Slave ID {slave_id} not configured",
                            slave_id,
                            fc,
                            request_pdu,
                            r,
                        )
                else:
                    fc = func_code or 0
                    r = struct.pack(
                        ">BB", (fc + 0x80) & 0xFF, defines.SLAVE_DEVICE_FAILURE
                    )
                    response_pdu = r
                    response = query.build_response(r)
                    log_unit_error(
                        f"Invalid unit ID {slave_id}",
                        slave_id,
                        fc,
                        request_pdu,
                        r,
                    )

            elif mode == "serial":
                if slave_id == 0:  # broadcasting
                    for key in self._slaves:
                        response_pdu = self._slaves[key].handle_request(
                            request_pdu, broadcast=True, session_context=session_context
                        )

                    # no response is sent back
                    return (
                        None,
                        {
                            "request": (
                                request_pdu.hex()
                                if isinstance(request_pdu, bytes)
                                else str(request_pdu or "")
                            ),
                            "slave_id": slave_id,
                            "function_code": func_code,
                            "response": "",
                        },
                    )
                elif 0 < slave_id <= 247:  # normal request handling
                    slave = find_slave(slave_id)
                    if slave is not None:
                        response_pdu = slave.handle_request(
                            request_pdu, session_context=session_context
                        )
                        # make the full response
                        response = query.build_response(response_pdu)
                    else:
                        fc = func_code or 0
                        r = struct.pack(
                            ">BB", (fc + 0x80) & 0xFF, defines.SLAVE_DEVICE_FAILURE
                        )
                        response_pdu = r
                        response = query.build_response(r)
                        log_unit_error(
                            f"Slave ID {slave_id} not configured",
                            slave_id,
                            fc,
                            request_pdu,
                            r,
                        )
                else:
                    fc = func_code or 0
                    r = struct.pack(
                        ">BB", (fc + 0x80) & 0xFF, defines.SLAVE_DEVICE_FAILURE
                    )
                    response_pdu = r
                    response = query.build_response(r)
                    log_unit_error(
                        f"Invalid unit ID {slave_id}",
                        slave_id,
                        fc,
                        request_pdu,
                        r,
                    )

        except (MissingKeyError, IOError) as e:
            logger.error("Modbus slave error: %s", e)
            fc = func_code or 0
            r = struct.pack(">BB", (fc + 0x80) & 0xFF, defines.SLAVE_DEVICE_FAILURE)
            response_pdu = r
            response = query.build_response(r)
        except ModbusInvalidRequestError as e:
            logger.error("Modbus invalid request error: %s", e)
            fc = func_code or 0
            r = struct.pack(">BB", (fc + 0x80) & 0xFF, defines.ILLEGAL_FUNCTION)
            response_pdu = r
            response = query.build_response(r)
        except Exception as e:
            logger.error("Modbus unexpected error: %s", e)
            fc = func_code or 0
            r = struct.pack(">BB", (fc + 0x80) & 0xFF, defines.SLAVE_DEVICE_FAILURE)
            response_pdu = r
            response = query.build_response(r)

        if slave:
            function_code = getattr(slave, "function_code", func_code)

        def _safe_hex(data):
            if isinstance(data, bytes):
                return data.hex()
            elif isinstance(data, str):
                return codecs.encode(data.encode("latin-1"), "hex").decode("ascii")
            return ""

        return (
            response,
            {
                "request": _safe_hex(request_pdu),
                "slave_id": slave_id,
                "function_code": (
                    function_code if function_code is not None else (func_code or 0)
                ),
                "response": _safe_hex(response_pdu),
            },
        )
