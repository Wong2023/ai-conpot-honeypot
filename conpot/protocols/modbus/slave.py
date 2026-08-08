import os

# Aggressively clear proxy env duplicates (protects against a boot loop on Windows Docker)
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
import json
import threading
from http.server import HTTPServer, BaseHTTPRequestHandler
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

# PATH INJECTOR (guarantees that Docker finds ai_honeypot.py next to this file)
current_dir = os.path.dirname(os.path.abspath(__file__))
if current_dir not in sys.path:
    sys.path.insert(0, current_dir)

from ai_honeypot import process_hacker_action, STATE_FILE

logger = logging.getLogger(__name__)

# --- INTEGRATED HMI WEB TELEMETRY DASHBOARD ---
HTML_TEMPLATE = """<!DOCTYPE html>
<html lang="en">
<head>
    <meta charset="UTF-8">
    <title>Technodrome HMI - Boiler Control Unit</title>
    <style>
        * { box-sizing: border-box; }
        body { font-family: 'Segoe UI', Tahoma, Geneva, Verdana, sans-serif; background: #12151c; color: #e2e8f0; margin: 0; padding: 0; }
        .topbar { background: #1c2230; border-bottom: 3px solid #0ea5e9; padding: 14px 28px; display: flex; justify-content: space-between; align-items: center; flex-wrap: wrap; gap: 10px; }
        .brand { font-size: 20px; font-weight: 700; letter-spacing: 2px; color: #f8fafc; }
        .brand span { color: #0ea5e9; }
        .sysline { font-size: 12px; color: #94a3b8; display: flex; gap: 18px; align-items: center; flex-wrap: wrap; }
        .lamp { display: inline-block; width: 10px; height: 10px; border-radius: 50%; margin-right: 6px; }
        .lamp-green { background: #22c55e; box-shadow: 0 0 6px #22c55e; }
        .alarm-bar { padding: 10px 28px; font-weight: 700; font-size: 13px; letter-spacing: 1px; }
        .alarm-ok { background: #14532d; color: #4ade80; }
        .alarm-active { background: #7f1d1d; color: #fca5a5; }
        .container { padding: 24px 28px; }
        .grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(260px, 1fr)); gap: 18px; }
        .tile { background: #1c2230; border: 1px solid #2d3748; border-radius: 6px; padding: 18px; border-top: 3px solid #475569; }
        .tile.ok { border-top-color: #22c55e; }
        .tile.warn { border-top-color: #eab308; }
        .tile.alarm { border-top-color: #ef4444; }
        .tag { font-size: 11px; color: #94a3b8; text-transform: uppercase; letter-spacing: 1px; margin-bottom: 4px; }
        .caption { font-size: 13px; color: #cbd5e1; margin-bottom: 12px; }
        .value { font-size: 34px; font-weight: 700; color: #f8fafc; }
        .unit { font-size: 16px; color: #64748b; margin-left: 6px; }
        .gauge { background: #0f172a; border: 1px solid #2d3748; border-radius: 4px; height: 14px; margin-top: 12px; overflow: hidden; }
        .gauge-fill { height: 100%; transition: width 0.5s ease; }
        .fill-ok { background: #22c55e; }
        .fill-warn { background: #eab308; }
        .fill-alarm { background: #ef4444; }
        .scale { display: flex; justify-content: space-between; font-size: 10px; color: #64748b; margin-top: 4px; }
        .status-pill { display: inline-block; padding: 6px 16px; border-radius: 4px; font-weight: 700; font-size: 14px; letter-spacing: 1px; }
        .status-run { background: #14532d; color: #4ade80; }
        .status-stop { background: #450a0a; color: #f87171; }
        .footer { padding: 14px 28px; border-top: 1px solid #2d3748; font-size: 11px; color: #64748b; display: flex; justify-content: space-between; flex-wrap: wrap; gap: 8px; }
    </style>
    <meta http-equiv="refresh" content="2">
</head>
<body>
    <div class="topbar">
        <div class="brand">TECHNODROME <span>INDUSTRIES</span></div>
        <div class="sysline">
            <span><span class="lamp lamp-green"></span>SYSTEM RUN</span>
            <span>MODBUS TCP :5020 &mdash; LINK OK</span>
            <span>BOILER CONTROL UNIT &mdash; HMI</span>
        </div>
    </div>

    <div class="alarm-bar {{ALARM_CLASS}}">{{ALARM_TEXT}}</div>

    <div class="container">
        <div class="grid">
            <div class="tile {{TEMP_CLASS}}">
                <div class="tag">TT-30001 &middot; Input Register 30001</div>
                <div class="caption">Boiler Temperature</div>
                <div><span class="value">{{TEMP}}</span><span class="unit">&deg;C</span></div>
                <div class="gauge"><div class="gauge-fill {{TEMP_FILL}}" style="width: {{TEMP_PCT}}%;"></div></div>
                <div class="scale"><span>20</span><span>60</span><span>100 &deg;C</span></div>
            </div>

            <div class="tile {{PRESS_CLASS}}">
                <div class="tag">PT-30002 &middot; Input Register 30002</div>
                <div class="caption">Steam Pressure</div>
                <div><span class="value">{{PRESS}}</span><span class="unit">bar</span></div>
                <div class="gauge"><div class="gauge-fill {{PRESS_FILL}}" style="width: {{PRESS_PCT}}%;"></div></div>
                <div class="scale"><span>0</span><span>2.5</span><span>5 bar</span></div>
            </div>

            <div class="tile {{LEVEL_CLASS}}">
                <div class="tag">LT-30003 &middot; Input Register 30003</div>
                <div class="caption">Water Level</div>
                <div><span class="value">{{LEVEL}}</span><span class="unit">%</span></div>
                <div class="gauge"><div class="gauge-fill {{LEVEL_FILL}}" style="width: {{LEVEL_PCT}}%;"></div></div>
                <div class="scale"><span>0</span><span>50</span><span>100 %</span></div>
            </div>

            <div class="tile ok">
                <div class="tag">P-01 &middot; Coil 1</div>
                <div class="caption">Cooling Pump</div>
                <div style="margin-top: 18px;"><span class="status-pill {{PUMP1_CLASS}}">{{PUMP1_STATUS}}</span></div>
            </div>

            <div class="tile ok">
                <div class="tag">P-02 &middot; Coil 2</div>
                <div class="caption">Water Feed Pump</div>
                <div style="margin-top: 18px;"><span class="status-pill {{PUMP2_CLASS}}">{{PUMP2_STATUS}}</span></div>
            </div>
        </div>
    </div>

    <div class="footer">
        <span>LAST UPDATE: {{LAST_UPDATE}}</span>
        <span>AUTO-REFRESH: 2 s &middot; AI PHYSICS ENGINE ONLINE</span>
    </div>
</body>
</html>
"""

class SCADAHttpHandler(BaseHTTPRequestHandler):
    def log_message(self, format, *args):
        return  # Suppress access-log spam in the Conpot console

    def do_GET(self):
        if os.path.exists(STATE_FILE):
            try:
                with open(STATE_FILE, "r") as f:
                    data = json.load(f)

                temp = float(data.get("analog_inputs", {}).get("30001", 0.0))
                press = float(data.get("analog_inputs", {}).get("30002", 0.0))
                level = float(data.get("analog_inputs", {}).get("30003", 0.0))
                pump1_on = data.get("coils", {}).get("1", 0) == 1
                pump2_on = data.get("coils", {}).get("2", 0) == 1
                last_up = data.get("last_update", 0)
                last_up_str = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(last_up))

                def gauge_pct(value, low, high):
                    return max(0.0, min(100.0, (value - low) / (high - low) * 100.0))

                # HMI severity semantics: green = normal, amber = warning, red = alarm
                temp_class, temp_fill = "ok", "fill-ok"
                if temp >= 85.0:
                    temp_class, temp_fill = "alarm", "fill-alarm"
                elif temp >= 70.0:
                    temp_class, temp_fill = "warn", "fill-warn"

                press_class, press_fill = "ok", "fill-ok"
                if press >= 3.5:
                    press_class, press_fill = "alarm", "fill-alarm"
                elif press >= 2.8:
                    press_class, press_fill = "warn", "fill-warn"

                level_class, level_fill = "ok", "fill-ok"
                if level <= 10.0:
                    level_class, level_fill = "alarm", "fill-alarm"
                elif level <= 25.0:
                    level_class, level_fill = "warn", "fill-warn"

                alarms = []
                if temp >= 85.0:
                    alarms.append("HIGH BOILER TEMPERATURE")
                if press >= 3.5:
                    alarms.append("HIGH STEAM PRESSURE")
                if level <= 10.0:
                    alarms.append("LOW WATER LEVEL")

                if alarms:
                    alarm_class = "alarm-active"
                    alarm_text = "ALARM: " + "  |  ".join(alarms)
                else:
                    alarm_class = "alarm-ok"
                    alarm_text = "SYSTEM NORMAL - ALL PARAMETERS WITHIN LIMITS"

                html = (HTML_TEMPLATE
                        .replace("{{TEMP}}", f"{temp:.1f}")
                        .replace("{{TEMP_PCT}}", f"{gauge_pct(temp, 20.0, 100.0):.0f}")
                        .replace("{{TEMP_CLASS}}", temp_class)
                        .replace("{{TEMP_FILL}}", temp_fill)
                        .replace("{{PRESS}}", f"{press:.2f}")
                        .replace("{{PRESS_PCT}}", f"{gauge_pct(press, 0.0, 5.0):.0f}")
                        .replace("{{PRESS_CLASS}}", press_class)
                        .replace("{{PRESS_FILL}}", press_fill)
                        .replace("{{LEVEL}}", f"{level:.1f}")
                        .replace("{{LEVEL_PCT}}", f"{gauge_pct(level, 0.0, 100.0):.0f}")
                        .replace("{{LEVEL_CLASS}}", level_class)
                        .replace("{{LEVEL_FILL}}", level_fill)
                        .replace("{{PUMP1_STATUS}}", "RUNNING" if pump1_on else "STOPPED")
                        .replace("{{PUMP1_CLASS}}", "status-run" if pump1_on else "status-stop")
                        .replace("{{PUMP2_STATUS}}", "RUNNING" if pump2_on else "STOPPED")
                        .replace("{{PUMP2_CLASS}}", "status-run" if pump2_on else "status-stop")
                        .replace("{{ALARM_CLASS}}", alarm_class)
                        .replace("{{ALARM_TEXT}}", alarm_text)
                        .replace("{{LAST_UPDATE}}", last_up_str))

                self.send_response(200)
                self.send_header("Content-type", "text/html; charset=utf-8")
                self.end_headers()
                self.wfile.write(html.encode("utf-8"))
                return
            except Exception:
                pass

        self.send_response(500)
        self.end_headers()

def run_telemetry_web():
    try:
        # Port 9999 is guaranteed to be free inside the Conpot container
        server = HTTPServer(("0.0.0.0", 9999), SCADAHttpHandler)
        print(" [WEB HMI] Dashboard active on port 9999", flush=True)
        server.serve_forever()
    except Exception as e:
        print(f" [WEB HMI] Error starting dashboard: {e}", flush=True)

# Start the HMI web dashboard as soon as the Conpot module loads
threading.Thread(target=run_telemetry_web, daemon=True).start()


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
        self.function_code = 0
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
                logger.debug("Modbus PDU: slave=%d fc=%d raw=%s", self._id, self.function_code, request_pdu.hex())

                if not self.function_code in self._fn_code_map:
                    raise ModbusError(defines.ILLEGAL_FUNCTION)

                # --- AI INDUSTRIAL LOGIC INTERCEPT ---
                try:
                    # 1. Read analog inputs (Read Input Registers, FC4)
                    if self.function_code == defines.READ_INPUT_REGISTERS:
                        starting_address, quantity = struct.unpack(">HH", request_pdu[1:5])
                        if starting_address in (0x7531, 0x7532, 0x7533, 0x0000):
                            base_reg = 30001 if starting_address == 0x0000 else starting_address
                            data_bytes = b""
                            for offset in range(quantity):
                                reg_key = str(base_reg + offset)
                                if reg_key in ("30001", "30002", "30003"):
                                    hex_res = process_hacker_action("READ_ANALOG", reg_key, slave_id=self._id)
                                    data_bytes += struct.pack(">H", int(str(hex_res), 16))
                                else:
                                    data_bytes += struct.pack(">H", 0)
                            logger.debug("AI hook: FC4 slave=%d start=%d qty=%d", self._id, starting_address, quantity)
                            return struct.pack(">BB", self.function_code, len(data_bytes)) + data_bytes

                    # 2. Pump control (Write Single Coil, FC5): coil address N maps to state key N+1
                    elif self.function_code == defines.WRITE_SINGLE_COIL:
                        address, value = struct.unpack(">HH", request_pdu[1:5])
                        if address in (0x0000, 0x0001):
                            int_val = 1 if value == 0xFF00 else 0
                            process_hacker_action("WRITE", str(address + 1), value=int_val, slave_id=self._id)
                            return request_pdu  # FC5 response is an echo of the request PDU

                    # 3. Pump status (Read Coils, FC1): bits packed LSB-first per Modbus spec
                    elif self.function_code == defines.READ_COILS:
                        address, quantity = struct.unpack(">HH", request_pdu[1:5])
                        if address in (0x0000, 0x0001):
                            packed = 0
                            for offset in range(quantity):
                                coil_addr = address + offset
                                if coil_addr in (0, 1):
                                    hex_res = process_hacker_action("READ", str(coil_addr + 1), slave_id=self._id)
                                    if int(str(hex_res), 16):
                                        packed |= (1 << offset)
                            coil_bytes = packed.to_bytes((quantity + 7) // 8, "little")
                            return struct.pack(">BB", self.function_code, len(coil_bytes)) + coil_bytes

                except Exception as ai_err:
                    logger.error("AI engine exception: %s. Falling back to native Conpot mapping.", ai_err)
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
                slave = MBSlave(slave_id, dom)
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
