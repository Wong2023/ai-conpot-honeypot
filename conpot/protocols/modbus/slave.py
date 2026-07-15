import os

# ЖЕСТКАЯ ЗАЧИСТКА ДУБЛИКАТОВ ДЛЯ CONFIGPARSER (Защита от Boot Loop на Windows Docker)
proxy_keys_to_clear = [
    'http_proxy', 'https_proxy', 'all_proxy', 'no_proxy',
    'HTTP_PROXY', 'HTTPS_PROXY', 'ALL_PROXY', 'NO_PROXY'
]
for key in proxy_keys_to_clear:
    if key in os.environ:
        del os.environ[key]

import struct
import logging
import sys
import socket
import time
import codecs
from lxml import etree
from gevent.server import StreamServer

import modbus_tk.modbus_tcp as modbus_tcp
from modbus_tk.modbus import (
    Slave,
    ModbusError,
    ModbusInvalidRequestError,
    InvalidArgumentError,
    DuplicatedKeyError,
    InvalidModbusBlockError,
    OverlapModbusBlockError,
    Server,
    Databank
)
import modbus_tk.defines as mdef
from modbus_tk import defines, utils
from conpot.utils.networking import str_to_bytes
from .modbus_block_databus_mediator import ModbusBlockDatabusMediator
from conpot.core.protocol_wrapper import conpot_protocol
from conpot.protocols.modbus import slave_db
import conpot.core as conpot_core

# DYNAMIC ROADMAP INJECTOR (Гарантирует, что Docker найдет ai_honeypot.py)
current_dir = os.path.dirname(os.path.abspath(__file__))
if current_dir not in sys.path:
    sys.path.insert(0, current_dir)

from ai_honeypot import process_hacker_action

logger = logging.getLogger(__name__)


class MBSlave(Slave):
    def __init__(self, slave_id, dom):
        Slave.__init__(self, slave_id)
        self._fn_code_map = {
            defines.READ_COILS: self._read_coils,
            defines.READ_DISCRETE_INPUTS: self._read_discrete_inputs,
            defines.READ_INPUT_REGISTERS: self._read_input_registers,
            defines.READ_HOLDING_REGISTERS: self._read_holding_registers,
            defines.WRITE_SINGLE_COIL: self._write_single_coil,
            defines.WRITE_SINGLE_REGISTER: self._write_single_register,
            defines.WRITE_MULTIPLE_COILS: self._write_multiple_coils,
            defines.WRITE_MULTIPLE_REGISTERS: self._write_multiple_registers,
            defines.DEVICE_INFO: self._device_info,
            defines.REPORT_SLAVE_ID: self._report_slave_id,
        }
        self.dom = dom
        logger.debug("Modbus slave (ID: %d) created" % self._id)

    def _report_slave_id(self, request_pdu):
        response = struct.pack(">B", 0x11)
        response += struct.pack(">B", 1)
        response += struct.pack(">B", 1)
        response += struct.pack(">B", 0xFF)
        return response

    def _device_info(self, request_pdu):
        info_root = self.dom.xpath("//modbus/device_info")[0]
        vendor_name = info_root.xpath("./VendorName/text()")[0]
        product_code = info_root.xpath("./ProductCode/text()")[0]
        major_minor_revision = info_root.xpath("./MajorMinorRevision/text()")[0]

        req_device_id, _ = struct.unpack(">BB", request_pdu[2:4])
        device_info = {0: vendor_name, 1: product_code, 2: major_minor_revision}

        response = struct.pack(">B", 0x0E)
        response += struct.pack(">B", req_device_id)
        response += struct.pack(">B", 0x01)
        response += struct.pack(">B", 0x00)
        response += struct.pack(">B", 0x00)
        response += struct.pack(">B", len(device_info))
        for i in range(len(device_info)):
            response += struct.pack(">B", i)
            response += struct.pack(">B", len(device_info[i]))
            response += str_to_bytes(device_info[i])
        return response

    def handle_request(self, request_pdu, broadcast=False):
        with self._data_lock:
            try:
                (self.function_code,) = struct.unpack(">B", request_pdu[:1])

                if not self.function_code in self._fn_code_map:
                    raise ModbusError(defines.ILLEGAL_FUNCTION)

                # --- AI INDUSTRIAL LOGIC INTERCEPT (Полная автономия) ---
                try:
                    # 1. Чтение температуры (Slave 2, Функция 04, Регистр 30001 -> Hex 7531)
                    if self.function_code == defines.READ_INPUT_REGISTERS and self._id == 2:
                        starting_address, quantity = struct.unpack(">HH", request_pdu[1:5])
                        if starting_address == 0x7531:
                            hex_res = process_hacker_action("READ", "30001")
                            # Сразу формируем чистый валидный Modbus PDU ответ наружу
                            return struct.pack(">BB", self.function_code, 2) + bytes.fromhex(hex_res)

                    # 2. Запись насоса (Slave 1, Функция 05, Coil 1 -> Hex 0001)
                    elif self.function_code == defines.WRITE_SINGLE_COIL and self._id == 1:
                        address, value = struct.unpack(">HH", request_pdu[1:5])
                        if address == 0x0001:
                            int_val = 1 if value == 0xFF00 else 0
                            process_hacker_action("WRITE", "1", value=int_val)
                            return request_pdu  # Возвращаем эхо-запрос как ответ по стандарту

                    # 3. Чтение статуса насоса (Slave 1, Функция 01, Coil 1 -> Hex 0001)
                    elif self.function_code == defines.READ_COILS and self._id == 1:
                        address, quantity = struct.unpack(">HH", request_pdu[1:5])
                        if address == 0x0001:
                            hex_res = process_hacker_action("READ", "1")
                            return struct.pack(">BB", self.function_code, 1) + bytes.fromhex(hex_res)

                except Exception as ai_err:
                    logger.error("AI Memory Engine exception: %s. Falling back to native Conpot mapping." % ai_err)
                # -------------------------------------------------------------------------

                can_broadcast = [
                    defines.WRITE_MULTIPLE_COILS,
                    defines.WRITE_MULTIPLE_REGISTERS,
                    defines.WRITE_SINGLE_COIL,
                    defines.WRITE_SINGLE_REGISTER,
                ]
                if broadcast and (self.function_code not in can_broadcast):
                    raise ModbusInvalidRequestError("Function %d can not be broadcasted" % self.function_code)

                try:
                    response_pdu = self._fn_code_map[self.function_code](request_pdu)
                except struct.error:
                    raise ModbusError(exception_code=3)
                    
                if response_pdu:
                    if broadcast:
                        return ""
                    else:
                        return struct.pack(">B", self.function_code) + response_pdu
                raise Exception("No response for function %d" % self.function_code)

            except ModbusError as e:
                return struct.pack(">BB", self.function_code + 128, e.get_exception_code())

    def add_block(self, block_name, block_type, starting_address, size):
        with self._data_lock:
            if size <= 0:
                raise InvalidArgumentError("size must be a positive number")
            if starting_address < 0:
                raise InvalidArgumentError("starting address must be zero or positive number")
            if block_name in self._blocks:
                raise DuplicatedKeyError("Block %s already exists. " % block_name)
            if block_type not in self._memory:
                raise InvalidModbusBlockError("Invalid block type %d" % block_type)

            index = 0
            for i in range(len(self._memory[block_type])):
                block = self._memory[block_type][i]
                if block.is_in(starting_address, size):
                    raise OverlapModbusBlockError("Overlap block at %d size %d" % (block.starting_address, block.size))
                if block.starting_address > starting_address:
                    index = i
                    break

            self._blocks[block_name] = (block_type, starting_address)
            self._memory[block_type].insert(index, ModbusBlockDatabusMediator(block_name, starting_address))


@conpot_protocol
class ModbusServer(Server):
    def __init__(self, template, template_directory, args):
        self.timeout = 5
        self.delay = None
        self.mode = None
        self.host = None
        self.port = None
        self.server = None

        databank = slave_db.SlaveBase(template)
        Server.__init__(self, databank if databank else Databank())

        self._get_mode_and_delay(template)
        self.remove_all_slaves()
        self._configure_slaves(template)

    def _get_mode_and_delay(self, template):
        dom = etree.parse(template)
        self.mode = dom.xpath("//modbus/mode/text()")[0].lower()
        if self.mode not in ["tcp", "serial"]:
            sys.exit(3)
        try:
            self.delay = int(dom.xpath("//modbus/delay/text()")[0])
        except ValueError:
            sys.exit(3)

    def _configure_slaves(self, template):
        dom = etree.parse(template)
        slaves = dom.xpath("//modbus/slaves/*")
        try:
            for s in slaves:
                slave_id = int(s.attrib["id"])
                slave = MBSlave(slave_id, dom)  # Гарантируем использование нашего кастомного MBSlave
                self._databank.add_slave(slave)
                for b in s.xpath("./blocks/*"):
                    name = b.attrib["name"]
                    request_type = eval("mdef." + b.xpath("./type/text()")[0])
                    start_addr = int(b.xpath("./starting_address/text()")[0])
                    size = int(b.xpath("./size/text()")[0])
                    slave.add_block(name, request_type, start_addr, size)
            logger.info("Conpot modbus initialized")
        except Exception as e:
            logger.error(e)

    def handle(self, sock, address):
        sock.settimeout(self.timeout)
        session = conpot_core.get_session("modbus", address[0], address[1], sock.getsockname()[0], sock.getsockname()[1])
        self.start_time = time.time()
        logger.info("New Modbus connection from %s:%s. (%s)", address[0], address[1], session.id)
        session.add_event({"type": "NEW_CONNECTION"})

        try:
            while True:
                request = None
                try:
                    request = sock.recv(7)
                except Exception as e:
                    pass

                if not request:
                    break
                if request.strip().lower() == b"quit.":
                    break
                if len(request) < 7:
                    break
                _, _, length = struct.unpack(">HHH", request[:6])
                while len(request) < (length + 6):
                    try:
                        new_byte = sock.recv(1)
                        request += new_byte
                    except Exception:
                        break
                query = modbus_tcp.TcpQuery()
                response, logdata = self._databank.handle_request(query, request, self.mode)
                logdata["request"] = codecs.encode(request, "hex")
                session.add_event(logdata)

                if response:
                    sock.sendall(response)
                else:
                    break
        except socket.timeout:
            pass

    def start(self, host, port):
        self.host = host
        self.port = port
        connection = (host, port)
        self.server = StreamServer(connection, self.handle)
        logger.info("Modbus server started on: %s", connection)
        self.server.serve_forever()

    def stop(self):
        self.server.stop()