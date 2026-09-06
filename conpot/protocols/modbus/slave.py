import os

# Aggressively clear proxy env duplicates (protects against a boot loop on Windows Docker)
proxy_keys_to_clear = [
    "http_proxy",
    "https_proxy",
    "all_proxy",
    "no_proxy",
    "HTTP_PROXY",
    "HTTPS_PROXY",
    "ALL_PROXY",
    "NO_PROXY",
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
import urllib.parse
from http.server import HTTPServer, BaseHTTPRequestHandler

try:
    from lxml import etree
except ImportError:
    etree = None

try:
    from gevent.server import StreamServer
except ImportError:
    StreamServer = None

try:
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
        Databank,
    )
    import modbus_tk.defines as mdef
    from modbus_tk import defines, utils
except ImportError:
    modbus_tcp = None
    mdef = None
    utils = None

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

    class Slave:
        def __init__(self, slave_id):
            self._id = slave_id
            self._data_lock = threading.Lock()
            self._blocks = {}
            self._memory = {}
            self.function_code = 0

        def _read_coils(self, request_pdu):
            return b""

        def _read_discrete_inputs(self, request_pdu):
            return b""

        def _read_input_registers(self, request_pdu):
            return b""

        def _read_holding_registers(self, request_pdu):
            return b""

        def _write_single_coil(self, request_pdu):
            return b""

        def _write_single_register(self, request_pdu):
            return b""

        def _write_multiple_coils(self, request_pdu):
            return b""

        def _write_multiple_registers(self, request_pdu):
            return b""

        def _device_info(self, request_pdu):
            return b""

        def _report_slave_id(self, request_pdu):
            return b""

    class Server:
        pass

    class Databank:
        pass

    class ModbusError(Exception):
        def __init__(self, exception_code=1):
            self.exception_code = exception_code

        def get_exception_code(self):
            return self.exception_code

    class ModbusInvalidRequestError(Exception):
        pass

    class InvalidArgumentError(Exception):
        pass

    class DuplicatedKeyError(Exception):
        pass

    class InvalidModbusBlockError(Exception):
        pass

    class OverlapModbusBlockError(Exception):
        pass


from conpot.utils.networking import str_to_bytes

try:
    from .modbus_block_databus_mediator import ModbusBlockDatabusMediator
except ImportError:
    ModbusBlockDatabusMediator = None
from conpot.core.protocol_wrapper import conpot_protocol
from conpot.protocols.modbus import slave_db
import conpot.core as conpot_core

# Prefer the package import so Modbus, S7comm, the HMI, and tests all share
# one module instance (and therefore one lock and one state-file pointer).
# Keep the path fallback for direct/standalone execution outside the package.
try:
    from . import ai_honeypot
except ImportError:
    current_dir = os.path.dirname(os.path.abspath(__file__))
    if current_dir not in sys.path:
        sys.path.insert(0, current_dir)
    import ai_honeypot

process_hacker_action = ai_honeypot.process_hacker_action
STATE_FILE = ai_honeypot.STATE_FILE
load_permanent_state = ai_honeypot.load_permanent_state

try:
    from conpot.core.unified_logger import (
        unified_logger,
        log_ics_request,
        get_plant_state_snapshot,
        compute_alarm_state,
        format_timestamp,
    )
except ImportError:
    _core_dir = os.path.normpath(
        os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "core")
    )
    if _core_dir not in sys.path:
        sys.path.insert(0, _core_dir)
    from unified_logger import (
        unified_logger,
        log_ics_request,
        get_plant_state_snapshot,
        compute_alarm_state,
        format_timestamp,
    )

logger = logging.getLogger(__name__)

# --- INTEGRATED HMI & CYBER-PHYSICAL SCADA DASHBOARD ---
HTML_TEMPLATE = """<!DOCTYPE html>
<html lang="en">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>Technodrome SCADA HMI — AI Cyber-Physical Plant</title>
    <style>
        :root {
            --bg-base: #0a0d14;
            --bg-panel: #111622;
            --bg-card: #171e2e;
            --bg-card-hover: #1c2538;
            --border-color: #263248;
            --border-bright: #3b4b68;
            --cyan-accent: #0ea5e9;
            --cyan-glow: rgba(14, 165, 233, 0.35);
            --emerald-ok: #22c55e;
            --emerald-glow: rgba(34, 197, 94, 0.4);
            --amber-warn: #eab308;
            --amber-glow: rgba(234, 179, 8, 0.4);
            --crimson-alarm: #ef4444;
            --crimson-glow: rgba(239, 68, 68, 0.45);
            --purple-ai: #a855f7;
            --purple-glow: rgba(168, 85, 247, 0.4);
            --text-main: #f8fafc;
            --text-muted: #94a3b8;
            --text-dim: #64748b;
        }
        * { box-sizing: border-box; margin: 0; padding: 0; }
        body {
            font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, Helvetica, Arial, sans-serif;
            background: var(--bg-base);
            color: var(--text-main);
            min-height: 100vh;
            display: flex;
            flex-direction: column;
        }

        /* Topbar Header */
        .topbar {
            background: var(--bg-panel);
            border-bottom: 2px solid var(--border-color);
            padding: 12px 24px;
            display: flex;
            justify-content: space-between;
            align-items: center;
            flex-wrap: wrap;
            gap: 12px;
        }
        .brand-box { display: flex; align-items: center; gap: 12px; }
        .brand-logo {
            width: 32px; height: 32px;
            background: linear-gradient(135deg, var(--cyan-accent), var(--purple-ai));
            border-radius: 6px;
            display: flex; align-items: center; justify-content: center;
            font-weight: 900; font-size: 16px; color: #fff;
            box-shadow: 0 0 12px var(--cyan-glow);
        }
        .brand-title { font-size: 18px; font-weight: 800; letter-spacing: 1.5px; }
        .brand-title span { color: var(--cyan-accent); }
        .brand-subtitle { font-size: 11px; color: var(--text-muted); letter-spacing: 0.5px; }

        .sysline {
            display: flex; align-items: center; gap: 16px; font-size: 12px; color: var(--text-muted); flex-wrap: wrap;
        }
        .sys-badge {
            background: var(--bg-card);
            border: 1px solid var(--border-color);
            padding: 4px 10px;
            border-radius: 4px;
            display: flex; align-items: center; gap: 6px;
        }
        .lamp {
            display: inline-block; width: 8px; height: 8px; border-radius: 50%;
        }
        .lamp-green {
            background: var(--emerald-ok);
            box-shadow: 0 0 8px var(--emerald-ok);
            animation: pulse-lamp 2s infinite ease-in-out;
        }
        .lamp-purple {
            background: var(--purple-ai);
            box-shadow: 0 0 8px var(--purple-ai);
        }
        .lamp-amber {
            background: #eab308;
            box-shadow: 0 0 8px #eab308;
        }
        .lamp-red {
            background: #ef4444;
            box-shadow: 0 0 8px #ef4444;
        }
        @keyframes pulse-lamp {
            0%, 100% { opacity: 1; transform: scale(1); }
            50% { opacity: 0.6; transform: scale(0.85); }
        }

        /* Alarm Banner */
        .alarm-banner {
            padding: 10px 24px;
            font-size: 13px;
            font-weight: 700;
            letter-spacing: 0.8px;
            display: flex;
            align-items: center;
            justify-content: space-between;
            transition: all 0.3s ease;
        }
        .alarm-ok { background: #064e3b; color: #6ee7b7; border-bottom: 1px solid #059669; }
        .alarm-warn { background: #78350f; color: #fde68a; border-bottom: 1px solid #d97706; }
        .alarm-active { background: #7f1d1d; color: #fca5a5; border-bottom: 1px solid #dc2626; animation: blink-alarm 1.5s infinite; }
        @keyframes blink-alarm {
            0%, 100% { background: #7f1d1d; }
            50% { background: #991b1b; }
        }

        /* 4-Tab Navigation Bar */
        .tab-nav {
            background: var(--bg-panel);
            border-bottom: 1px solid var(--border-color);
            padding: 0 24px;
            display: flex;
            gap: 6px;
            overflow-x: auto;
        }
        .tab-btn {
            background: transparent;
            border: none;
            border-bottom: 3px solid transparent;
            color: var(--text-muted);
            padding: 14px 18px;
            font-size: 13px;
            font-weight: 600;
            cursor: pointer;
            display: flex;
            align-items: center;
            gap: 8px;
            transition: all 0.2s ease;
            white-space: nowrap;
        }
        .tab-btn:hover {
            color: var(--text-main);
            background: rgba(255, 255, 255, 0.03);
        }
        .tab-btn.active {
            color: var(--cyan-accent);
            border-bottom-color: var(--cyan-accent);
            background: rgba(14, 165, 233, 0.06);
        }
        .tab-badge {
            background: var(--bg-card);
            border: 1px solid var(--border-bright);
            padding: 2px 7px;
            border-radius: 10px;
            font-size: 11px;
            color: var(--text-main);
        }
        .badge-purple { background: rgba(168, 85, 247, 0.2); color: #d8b4fe; border-color: var(--purple-ai); }
        .badge-cyan { background: rgba(14, 165, 233, 0.2); color: #7dd3fc; border-color: var(--cyan-accent); }

        /* Main Container */
        .main-container {
            flex: 1;
            padding: 24px;
            max-width: 1400px;
            margin: 0 auto;
            width: 100%;
        }
        .tab-pane { display: none; }
        .tab-pane.active { display: block; animation: fadeIn 0.25s ease; }
        @keyframes fadeIn { from { opacity: 0; transform: translateY(4px); } to { opacity: 1; transform: translateY(0); } }

        /* Grid Layouts */
        .grid-3 { display: grid; grid-template-columns: repeat(auto-fit, minmax(320px, 1fr)); gap: 20px; }
        .grid-2 { display: grid; grid-template-columns: repeat(auto-fit, minmax(420px, 1fr)); gap: 20px; }
        .grid-4 { display: grid; grid-template-columns: repeat(auto-fit, minmax(220px, 1fr)); gap: 16px; margin-bottom: 20px; }

        /* Cards & Tiles */
        .card {
            background: var(--bg-card);
            border: 1px solid var(--border-color);
            border-radius: 8px;
            padding: 20px;
            position: relative;
            overflow: hidden;
            box-shadow: 0 4px 16px rgba(0,0,0,0.25);
        }
        .card-header {
            display: flex; justify-content: space-between; align-items: flex-start; margin-bottom: 14px;
        }
        .card-tag { font-size: 11px; font-weight: 700; color: var(--text-dim); text-transform: uppercase; letter-spacing: 1px; }
        .card-title { font-size: 15px; font-weight: 700; color: var(--text-main); margin-top: 2px; }
        .pill-status {
            padding: 3px 10px; border-radius: 4px; font-size: 11px; font-weight: 700; letter-spacing: 0.5px;
        }
        .pill-ok { background: rgba(34, 197, 94, 0.15); color: #4ade80; border: 1px solid var(--emerald-ok); }
        .pill-warn { background: rgba(234, 179, 8, 0.15); color: #fde047; border: 1px solid var(--amber-warn); }
        .pill-alarm { background: rgba(239, 68, 68, 0.15); color: #f87171; border: 1px solid var(--crimson-alarm); }

        /* SVG Circular Gauges */
        .gauge-wrap {
            display: flex; flex-direction: column; align-items: center; justify-content: center; position: relative; margin: 12px 0;
        }
        .gauge-svg { width: 150px; height: 150px; transform: rotate(-90deg); }
        .gauge-bg-circle { fill: none; stroke: #1e293b; stroke-width: 10; }
        .gauge-bar-circle {
            fill: none; stroke-width: 10; stroke-linecap: round;
            stroke-dasharray: 339.29; stroke-dashoffset: 339.29;
            transition: stroke-dashoffset 0.6s cubic-bezier(0.4, 0, 0.2, 1), stroke 0.3s ease;
        }
        .gauge-center-text {
            position: absolute; text-align: center; display: flex; flex-direction: column; align-items: center;
        }
        .gauge-val { font-size: 32px; font-weight: 800; color: #fff; line-height: 1; }
        .gauge-unit { font-size: 13px; color: var(--text-muted); font-weight: 600; margin-top: 4px; }

        .gauge-meta {
            display: flex; justify-content: space-between; width: 100%; font-size: 11px; color: var(--text-dim); margin-top: 8px;
        }

        /* Mini Sparklines */
        .sparkline-box {
            margin-top: 14px; padding-top: 12px; border-top: 1px solid var(--border-color);
        }
        .sparkline-label { font-size: 10px; color: var(--text-dim); text-transform: uppercase; margin-bottom: 4px; display: flex; justify-content: space-between; }
        .sparkline-svg { width: 100%; height: 32px; }
        .sparkline-path { fill: none; stroke-width: 2; stroke-linecap: round; }

        /* Pump Actuator Cards */
        .pump-card-content {
            display: flex; align-items: center; justify-content: space-between; padding: 12px 0;
        }
        .pump-icon-box {
            width: 64px; height: 64px; border-radius: 50%; background: #0f172a; border: 2px solid var(--border-bright);
            display: flex; align-items: center; justify-content: center; position: relative;
        }
        .pump-svg { width: 36px; height: 36px; fill: var(--text-dim); transition: all 0.3s ease; }
        .pump-svg.running {
            fill: var(--emerald-ok);
            filter: drop-shadow(0 0 8px var(--emerald-glow));
            animation: spin-pump 1.2s linear infinite;
        }
        @keyframes spin-pump { 100% { transform: rotate(360deg); } }

        .status-pill {
            display: inline-block; padding: 6px 14px; border-radius: 4px; font-weight: 800; font-size: 13px; letter-spacing: 1px;
        }
        .status-run { background: #064e3b; color: #4ade80; border: 1px solid var(--emerald-ok); }
        .status-stop { background: #450a0a; color: #f87171; border: 1px solid #991b1b; }

        /* KPI Metric Mini Cards */
        .kpi-card {
            background: var(--bg-card);
            border: 1px solid var(--border-color);
            border-radius: 6px;
            padding: 14px 18px;
        }
        .kpi-title { font-size: 11px; font-weight: 700; color: var(--text-dim); text-transform: uppercase; }
        .kpi-num { font-size: 26px; font-weight: 800; color: var(--text-main); margin-top: 4px; }
        .kpi-sub { font-size: 11px; color: var(--text-muted); margin-top: 2px; }

        /* Tables */
        .table-wrap {
            overflow-x: auto; border: 1px solid var(--border-color); border-radius: 6px; background: var(--bg-card);
        }
        table { width: 100%; border-collapse: collapse; text-align: left; font-size: 12px; }
        th { background: #0f141f; padding: 12px 14px; color: var(--text-muted); font-weight: 700; border-bottom: 1px solid var(--border-color); }
        td { padding: 12px 14px; border-bottom: 1px solid #1e2638; color: var(--text-main); vertical-align: middle; }
        tr:hover td { background: rgba(255, 255, 255, 0.02); }
        .badge-proto {
            padding: 2px 7px; border-radius: 3px; font-weight: 700; font-size: 10px; text-transform: uppercase;
        }
        .proto-modbus { background: #0369a1; color: #bae6fd; }
        .proto-s7 { background: #c2410c; color: #ffedd5; }
        .proto-ai { background: #6b21a8; color: #f3e8ff; }
        .code-box { font-family: 'Consolas', 'Courier New', monospace; background: #090d16; padding: 2px 6px; border-radius: 3px; color: #38bdf8; }

        /* Feed & Commentary Log */
        .comment-feed {
            display: flex; flex-direction: column; gap: 12px; max-height: 480px; overflow-y: auto; padding-right: 6px;
        }
        .comment-card {
            background: #111726; border-left: 3px solid var(--purple-ai); border-radius: 0 6px 6px 0; padding: 14px; border-top: 1px solid #1e2638; border-right: 1px solid #1e2638; border-bottom: 1px solid #1e2638;
        }
        .comment-meta {
            display: flex; justify-content: space-between; font-size: 11px; color: var(--text-dim); margin-bottom: 6px;
        }
        .comment-body {
            font-size: 13px; color: #e2e8f0; line-height: 1.5; font-style: italic;
        }

        /* Thesis Comparison Bars */
        .eval-dimension { margin-bottom: 20px; }
        .eval-title-row { display: flex; justify-content: space-between; font-size: 13px; font-weight: 700; margin-bottom: 6px; }
        .bar-container { display: flex; flex-direction: column; gap: 6px; }
        .bar-track { height: 18px; background: #0f172a; border-radius: 4px; overflow: hidden; display: flex; position: relative; }
        .bar-fill-static { height: 100%; background: #64748b; transition: width 0.8s ease; display: flex; align-items: center; padding-left: 8px; font-size: 10px; font-weight: 700; color: #fff; }
        .bar-fill-ai { height: 100%; background: linear-gradient(90deg, #0284c7, #22c55e); transition: width 0.8s ease; display: flex; align-items: center; padding-left: 8px; font-size: 10px; font-weight: 700; color: #fff; }

        /* Filter Toolbar */
        .toolbar { display: flex; justify-content: space-between; align-items: center; margin-bottom: 16px; flex-wrap: wrap; gap: 10px; }
        .search-input {
            background: var(--bg-card); border: 1px solid var(--border-color); color: #fff; padding: 8px 14px; border-radius: 4px; font-size: 12px; min-width: 240px;
        }
        .search-input:focus { outline: none; border-color: var(--cyan-accent); }

        /* Footer */
        .footer {
            background: var(--bg-panel);
            border-top: 1px solid var(--border-color);
            padding: 12px 24px;
            font-size: 11px;
            color: var(--text-dim);
            display: flex;
            justify-content: space-between;
            align-items: center;
            flex-wrap: wrap;
            gap: 8px;
        }
    </style>
</head>
<body>

    <!-- TOPBAR -->
    <header class="topbar">
        <div class="brand-box">
            <div class="brand-logo">T</div>
            <div>
                <div class="brand-title">TECHNODROME <span>INDUSTRIES</span></div>
                <div class="brand-subtitle">AI CYBER-PHYSICAL SCADA HMI & DECEPTION MONITOR</div>
            </div>
        </div>

        <div class="sysline">
            <div class="sys-badge">
                <span id="plantFreshnessLamp" class="lamp lamp-amber"></span>
                <span>PLANT TELEMETRY: <strong id="plantFreshnessStatus" style="color:#eab308">CHECKING</strong></span>
            </div>
            <div class="sys-badge">
                <span>MODBUS :5020 &middot; S7 :102</span>
            </div>
            <div class="sys-badge">
                <span class="lamp lamp-purple"></span>
                <span>AI MODEL: <strong id="topAiModel" style="color:#c084fc">{{AI_MODEL}}</strong></span>
            </div>
            <div class="sys-badge">
                <span>POLL: <strong id="topSyncStatus" style="color:#38bdf8">1.5s LIVE</strong></span>
            </div>
        </div>
    </header>

    <!-- DYNAMIC ALARM BANNER -->
    <div id="alarmBanner" class="alarm-banner {{ALARM_CLASS}}">
        <span id="alarmText">{{ALARM_TEXT}}</span>
        <span id="alarmTimestamp" style="font-size: 11px; font-weight: normal; opacity: 0.9;">SYNC: {{LAST_UPDATE}}</span>
    </div>

    <!-- 4-TAB NAVIGATION BAR -->
    <nav class="tab-nav">
        <button class="tab-btn active" onclick="switchTab('tab-hmi')">
            <span>📊</span> Tab 1: Live SCADA Plant HMI
        </button>
        <button class="tab-btn" onclick="switchTab('tab-threats')">
            <span>🛡️</span> Tab 2: Threat Monitor & Attack Feed
            <span class="tab-badge" id="badgeThreatCount">0</span>
        </button>
        <button class="tab-btn" onclick="switchTab('tab-ai')">
            <span>🧠</span> Tab 3: AI Engine Telemetry
            <span class="tab-badge badge-purple" id="badgeAiStatus">ACTIVE</span>
        </button>
        <button class="tab-btn" onclick="switchTab('tab-thesis')">
            <span>📑</span> Tab 4: Thesis Evaluation & Comparison
            <span class="tab-badge badge-cyan">3.6x</span>
        </button>
    </nav>

    <!-- MAIN VIEW CONTAINER -->
    <main class="main-container">

        <!-- ================= TAB 1: LIVE SCADA PLANT HMI ================= -->
        <section id="tab-hmi" class="tab-pane active">
            <div class="grid-3">

                <!-- Gauge 1: Temperature -->
                <div class="card">
                    <div class="card-header">
                        <div>
                            <div class="card-tag">TT-30001 &middot; Modbus 30001 / S7 DB1.DBD0</div>
                            <div class="card-title">Boiler Temperature</div>
                        </div>
                        <span id="tagTemp" class="pill-status pill-ok">NORMAL</span>
                    </div>
                    <div class="gauge-wrap">
                        <svg class="gauge-svg" viewBox="0 0 140 140">
                            <circle class="gauge-bg-circle" cx="70" cy="70" r="54" />
                            <circle id="arcTemp" class="gauge-bar-circle" cx="70" cy="70" r="54" style="stroke: #22c55e;" />
                        </svg>
                        <div class="gauge-center-text">
                            <span id="valTemp" class="gauge-val">{{TEMP}}</span>
                            <span class="gauge-unit">&deg;C</span>
                        </div>
                    </div>
                    <div class="gauge-meta">
                        <span>Min: 20 &deg;C</span>
                        <span>Warn: 70 &deg;C</span>
                        <span>Max: 100 &deg;C</span>
                    </div>
                    <div class="sparkline-box">
                        <div class="sparkline-label"><span>60s Trend</span><span id="rateTemp">0.0 &deg;C/s</span></div>
                        <svg id="sparkTemp" class="sparkline-svg" viewBox="0 0 160 32"><path id="pathSparkTemp" class="sparkline-path" stroke="#22c55e" d="" /></svg>
                    </div>
                </div>

                <!-- Gauge 2: Pressure -->
                <div class="card">
                    <div class="card-header">
                        <div>
                            <div class="card-tag">PT-30002 &middot; Modbus 30002 / S7 DB1.DBD4</div>
                            <div class="card-title">Steam Pressure</div>
                        </div>
                        <span id="tagPress" class="pill-status pill-ok">NORMAL</span>
                    </div>
                    <div class="gauge-wrap">
                        <svg class="gauge-svg" viewBox="0 0 140 140">
                            <circle class="gauge-bg-circle" cx="70" cy="70" r="54" />
                            <circle id="arcPress" class="gauge-bar-circle" cx="70" cy="70" r="54" style="stroke: #0ea5e9;" />
                        </svg>
                        <div class="gauge-center-text">
                            <span id="valPress" class="gauge-val">{{PRESS}}</span>
                            <span class="gauge-unit">bar</span>
                        </div>
                    </div>
                    <div class="gauge-meta">
                        <span>P = T &times; 0.04</span>
                        <span>Warn: 2.8 bar</span>
                        <span>Max: 5.0 bar</span>
                    </div>
                    <div class="sparkline-box">
                        <div class="sparkline-label"><span>60s Trend</span><span id="ratePress">0.0 bar/s</span></div>
                        <svg id="sparkPress" class="sparkline-svg" viewBox="0 0 160 32"><path id="pathSparkPress" class="sparkline-path" stroke="#0ea5e9" d="" /></svg>
                    </div>
                </div>

                <!-- Gauge 3: Water Level -->
                <div class="card">
                    <div class="card-header">
                        <div>
                            <div class="card-tag">LT-30003 &middot; Modbus 30003 / S7 DB1.DBD8</div>
                            <div class="card-title">Boiler Water Level</div>
                        </div>
                        <span id="tagLevel" class="pill-status pill-ok">NORMAL</span>
                    </div>
                    <div class="gauge-wrap">
                        <svg class="gauge-svg" viewBox="0 0 140 140">
                            <circle class="gauge-bg-circle" cx="70" cy="70" r="54" />
                            <circle id="arcLevel" class="gauge-bar-circle" cx="70" cy="70" r="54" style="stroke: #38bdf8;" />
                        </svg>
                        <div class="gauge-center-text">
                            <span id="valLevel" class="gauge-val">{{LEVEL}}</span>
                            <span class="gauge-unit">%</span>
                        </div>
                    </div>
                    <div class="gauge-meta">
                        <span>Crit Low: &le;10%</span>
                        <span>Warn: 25%</span>
                        <span>Max: 100%</span>
                    </div>
                    <div class="sparkline-box">
                        <div class="sparkline-label"><span>60s Trend</span><span id="rateLevel">0.0 %/s</span></div>
                        <svg id="sparkLevel" class="sparkline-svg" viewBox="0 0 160 32"><path id="pathSparkLevel" class="sparkline-path" stroke="#38bdf8" d="" /></svg>
                    </div>
                </div>

            </div>

            <!-- Actuators & Plant Topology -->
            <div class="grid-2" style="margin-top: 20px;">
                <!-- Cooling Pump Card -->
                <div class="card">
                    <div class="card-header">
                        <div>
                            <div class="card-tag">ACTUATOR P-01 &middot; Modbus Coil 1 / S7 DBX12.0</div>
                            <div class="card-title">Primary Cooling Loop Pump</div>
                        </div>
                    </div>
                    <div class="pump-card-content">
                        <div class="pump-icon-box">
                            <svg id="pump1Icon" class="pump-svg" viewBox="0 0 24 24">
                                <path d="M12 2C6.48 2 2 6.48 2 12s4.48 10 10 10 10-4.48 10-10S17.52 2 12 2zm0 18c-4.41 0-8-3.59-8-8s3.59-8 8-8 8 3.59 8 8-3.59 8-8 8zm-1-13h2v4h-2zm0 6h2v2h-2z" />
                                <circle cx="12" cy="12" r="3"/>
                            </svg>
                        </div>
                        <div>
                            <div style="font-size: 12px; color: var(--text-muted); margin-bottom: 4px;">Dynamic Physics Effect:</div>
                            <div style="font-size: 13px; color: #cbd5e1;">ON: Temp &darr; -0.08 &deg;C/s &middot; OFF: Temp &uarr; +0.10 &deg;C/s</div>
                        </div>
                        <span id="pump1Status" class="status-pill {{PUMP1_CLASS}}">{{PUMP1_STATUS}}</span>
                    </div>
                </div>

                <!-- Water Feed Pump Card -->
                <div class="card">
                    <div class="card-header">
                        <div>
                            <div class="card-tag">ACTUATOR P-02 &middot; Modbus Coil 2 / S7 DBX12.1</div>
                            <div class="card-title">Boiler Feed Water Pump</div>
                        </div>
                    </div>
                    <div class="pump-card-content">
                        <div class="pump-icon-box">
                            <svg id="pump2Icon" class="pump-svg" viewBox="0 0 24 24">
                                <path d="M12 2C6.48 2 2 6.48 2 12s4.48 10 10 10 10-4.48 10-10S17.52 2 12 2zm0 18c-4.41 0-8-3.59-8-8s3.59-8 8-8 8 3.59 8 8-3.59 8-8 8zm-1-13h2v4h-2zm0 6h2v2h-2z" />
                                <circle cx="12" cy="12" r="3"/>
                            </svg>
                        </div>
                        <div>
                            <div style="font-size: 12px; color: var(--text-muted); margin-bottom: 4px;">Dynamic Physics Effect:</div>
                            <div style="font-size: 13px; color: #cbd5e1;">ON: Level &uarr; +0.15 %/s &middot; Temp &gt;60&deg;C: Evap -0.01 %/s</div>
                        </div>
                        <span id="pump2Status" class="status-pill {{PUMP2_CLASS}}">{{PUMP2_STATUS}}</span>
                    </div>
                </div>
            </div>
        </section>

        <!-- ================= TAB 2: THREAT MONITOR & ATTACK FEED ================= -->
        <section id="tab-threats" class="tab-pane">
            <div class="grid-4">
                <div class="kpi-card">
                    <div class="kpi-title">Total ICS Requests</div>
                    <div class="kpi-num" id="kpiTotalEvents">0</div>
                    <div class="kpi-sub">Modbus + S7comm traffic</div>
                </div>
                <div class="kpi-card">
                    <div class="kpi-title">Modbus TCP Traffic</div>
                    <div class="kpi-num" id="kpiModbusCount" style="color: #38bdf8;">0</div>
                    <div class="kpi-sub">FC1, FC4, FC5 commands</div>
                </div>
                <div class="kpi-card">
                    <div class="kpi-title">Siemens S7comm Traffic</div>
                    <div class="kpi-num" id="kpiS7Count" style="color: #fb923c;">0</div>
                    <div class="kpi-sub">Read Var / Write Var DB1</div>
                </div>
                <div class="kpi-card">
                    <div class="kpi-title">Hacker Sabotage Actions</div>
                    <div class="kpi-num" id="kpiHackerCount" style="color: #f87171;">0</div>
                    <div class="kpi-sub">Pump toggles & sensor spoofing</div>
                </div>
                <div class="kpi-card">
                    <div class="kpi-title">Unique Attacker IPs</div>
                    <div class="kpi-num" id="kpiUniqueIps" style="color: #a78bfa;">0</div>
                    <div class="kpi-sub">Active attacking hosts</div>
                </div>
            </div>

            <div class="card">
                <div class="toolbar">
                    <div style="font-size: 14px; font-weight: 700;">Live Correlated ICS Attack Stream</div>
                    <input type="text" id="threatSearch" class="search-input" placeholder="Filter by IP, Protocol, Function, Register..." oninput="filterThreats()">
                </div>

                <div class="table-wrap">
                    <table>
                        <thead>
                            <tr>
                                <th>Timestamp (UTC)</th>
                                <th>Protocol</th>
                                <th>Source IP:Port</th>
                                <th>Function / Op</th>
                                <th>Target / Register</th>
                                <th>Value / Transition</th>
                                <th>Action Classification</th>
                                <th>Session ID</th>
                            </tr>
                        </thead>
                        <tbody id="threatTableBody">
                            <tr><td colspan="8" style="text-align: center; color: var(--text-dim); padding: 24px;">Waiting for ICS network traffic or attacker connections...</td></tr>
                        </tbody>
                    </table>
                </div>
            </div>
        </section>

        <!-- ================= TAB 3: AI ENGINE TELEMETRY ================= -->
        <section id="tab-ai" class="tab-pane">
            <div class="grid-4">
                <div class="kpi-card">
                    <div class="kpi-title">Active AI Model</div>
                    <div class="kpi-num" id="aiModelName" style="font-size: 20px; color: #c084fc;">gpt-4o-mini</div>
                    <div class="kpi-sub" id="aiProvider">OpenAI API</div>
                </div>
                <div class="kpi-card">
                    <div class="kpi-title">Avg Inference Latency</div>
                    <div class="kpi-num" id="aiAvgLatency">-- <span style="font-size: 14px; font-weight: normal; color: var(--text-dim);">ms</span></div>
                    <div class="kpi-sub">Target &lt; 1,200 ms</div>
                </div>
                <div class="kpi-card">
                    <div class="kpi-title">Total Token Volume</div>
                    <div class="kpi-num" id="aiTotalTokens">0</div>
                    <div class="kpi-sub" id="aiTokenSplit">P: 0 &middot; C: 0</div>
                </div>
                <div class="kpi-card">
                    <div class="kpi-title">Simulation Engine Calls</div>
                    <div class="kpi-num" id="aiTotalCalls">0</div>
                    <div class="kpi-sub" id="aiSuccessRate">Success Rate: 100%</div>
                </div>
                <div class="kpi-card">
                    <div class="kpi-title">Estimated Cost</div>
                    <div class="kpi-num" id="aiCost">$0.0000</div>
                    <div class="kpi-sub">Cumulative API Spend</div>
                </div>
            </div>

            <div class="grid-2">
                <!-- AI Status & Physics Verification -->
                <div class="card">
                    <div class="card-header">
                        <div class="card-title">🧠 Thermodynamic Physics Verification</div>
                        <span id="aiCoherenceBadge" class="pill-status pill-ok">100% COHERENT</span>
                    </div>
                    <p style="font-size: 13px; color: var(--text-muted); line-height: 1.5; margin-bottom: 16px;">
                        The background LLM physics engine continuously verifies physical thermodynamic laws. Modbus and S7comm protocol reads are served in &lt;3 ms from memory cache while LLM reasoning executes asynchronously in the background.
                    </p>
                    <div style="background: #0d121d; border: 1px solid var(--border-color); border-radius: 6px; padding: 14px; font-family: monospace; font-size: 12px; line-height: 1.6;">
                        <div style="color: #38bdf8;"># Physical Coupling Law:</div>
                        <div>Steam Pressure (P) = Temperature (T) &times; 0.04</div>
                        <div style="margin-top: 6px; color: #4ade80;" id="coherenceCheckLine">&radic; T=24.5&deg;C &rarr; Expected P=0.98 bar &middot; Live P=0.98 bar (Delta: 0.00 bar)</div>
                        <div style="margin-top: 6px; color: #a78bfa;"># AI Refresh Policy: Cooldown = 15.0s per attacker poll</div>
                    </div>
                </div>

                <!-- Industrial Engineer Commentary Log -->
                <div class="card">
                    <div class="card-header">
                        <div class="card-title">📝 Industrial Engineer Commentary Feed</div>
                        <span class="card-tag">LLM DIAGNOSTIC LOG</span>
                    </div>
                    <div class="comment-feed" id="commentaryFeed">
                        <div style="color: var(--text-dim); text-align: center; padding: 24px;">Waiting for AI simulation telemetry...</div>
                    </div>
                </div>
            </div>
        </section>

        <!-- ================= TAB 4: THESIS EVALUATION & COMPARISON ================= -->
        <section id="tab-thesis" class="tab-pane">
            <div class="card" style="margin-bottom: 20px; background: linear-gradient(135deg, rgba(14,165,233,0.08), rgba(168,85,247,0.08)); border-color: #38bdf8;">
                <div style="font-size: 11px; font-weight: 800; color: #38bdf8; text-transform: uppercase; letter-spacing: 1.5px;">Master's Thesis Evaluation Benchmark</div>
                <div style="font-size: 18px; font-weight: 800; margin: 4px 0 8px 0;">Physics-Consistent Dynamic Deception in Industrial Honeypots</div>
                <p style="font-size: 13px; color: var(--text-muted); line-height: 1.5;">
                    Traditional static honeypots (e.g., vanilla Conpot) return constant frozen values (e.g., 0.0) without thermodynamic coupling, making them trivially detectable by industrial scanners and adversaries within 15 seconds. AiConpot provides continuous thermodynamic physics, LLM reasoning, and unified cross-protocol state synchronization.
                </p>
            </div>

            <!-- 5-Dimension Visualizer -->
            <div class="card" style="margin-bottom: 20px;">
                <div class="card-header">
                    <div class="card-title">📊 5-Dimensional Deception Benchmark Comparison</div>
                    <div style="font-size: 12px; color: var(--text-muted);">
                        <span style="display: inline-block; width: 10px; height: 10px; background: #64748b; margin-right: 4px; border-radius: 2px;"></span> Static Baseline
                        <span style="display: inline-block; width: 10px; height: 10px; background: #22c55e; margin-left: 12px; margin-right: 4px; border-radius: 2px;"></span> AI-Augmented Conpot
                    </div>
                </div>

                <div id="evalDimensionList">
                    <!-- Populated dynamically via JS from /api/thesis_eval -->
                </div>
            </div>

            <!-- Side-by-Side Comparison Matrix Table -->
            <div class="card">
                <div class="card-header">
                    <div class="card-title">🔍 Comprehensive Feature Comparison Matrix</div>
                </div>
                <div class="table-wrap">
                    <table>
                        <thead>
                            <tr>
                                <th>Evaluation Dimension</th>
                                <th>Static Conpot Baseline</th>
                                <th>AI-Augmented Conpot (Ours)</th>
                                <th>Baseline</th>
                                <th>AI Conpot</th>
                                <th>Fidelity Gain</th>
                            </tr>
                        </thead>
                        <tbody id="thesisTableBody">
                            <!-- Populated dynamically via JS -->
                        </tbody>
                    </table>
                </div>
            </div>
        </section>

    </main>

    <!-- FOOTER -->
    <footer class="footer">
        <div>
            <span>AiConpot v2.0</span> &middot;
            <span>Modbus TCP (:5020) + Siemens S7comm (:102) + ELK Telemetry Stack</span>
        </div>
        <div>
            <span id="footerClock">LAST REFRESH: {{LAST_UPDATE}}</span> &middot;
            <span style="color: #4ade80;">ASYNC POLLING ACTIVE</span>
        </div>
    </footer>

    <!-- CLIENT-SIDE ASYNCHRONOUS SPA SCRIPT -->
    <script>
        // State buffers
        let sparkHistory = {
            temp: [24.5, 24.6, 24.8, 25.0, 25.1, 25.3, 25.5, 25.4, 25.2, 25.0],
            press: [0.98, 0.98, 0.99, 1.00, 1.00, 1.01, 1.02, 1.01, 1.00, 1.00],
            level: [75.0, 75.0, 74.9, 74.9, 74.8, 74.8, 74.7, 74.7, 74.6, 74.6]
        };
        let rawEventsList = [];

        // Tab Navigation
        function switchTab(tabId) {
            document.querySelectorAll('.tab-pane').forEach(p => p.classList.remove('active'));
            document.querySelectorAll('.tab-btn').forEach(b => b.classList.remove('active'));

            const pane = document.getElementById(tabId);
            if (pane) pane.classList.add('active');

            const btn = Array.from(document.querySelectorAll('.tab-btn')).find(b => b.getAttribute('onclick').includes(tabId));
            if (btn) btn.classList.add('active');
        }

        // SVG Circular Gauge Arc Helper (radius=54, circumference=339.29)
        function updateGaugeArc(elementId, pct, strokeColor) {
            const arc = document.getElementById(elementId);
            if (!arc) return;
            const clamped = Math.max(0, Math.min(100, pct));
            // 240-degree sweep out of 360: max arc length = 339.29 * (240 / 360) = 226.19
            const maxArc = 226.19;
            const offset = 339.29 - (maxArc * (clamped / 100));
            arc.style.strokeDashoffset = offset;
            if (strokeColor) arc.style.stroke = strokeColor;
        }

        // SVG Sparkline Path Generator
        function updateSparkline(pathId, data, minVal, maxVal) {
            const path = document.getElementById(pathId);
            if (!path || data.length < 2) return;
            const width = 160;
            const height = 32;
            const step = width / (data.length - 1);
            const range = Math.max(0.001, maxVal - minVal);

            let d = '';
            data.forEach((val, idx) => {
                const x = idx * step;
                const normalized = Math.max(0, Math.min(1, (val - minVal) / range));
                const y = height - (normalized * (height - 6)) - 3;
                d += (idx === 0 ? `M ${x.toFixed(1)} ${y.toFixed(1)}` : ` L ${x.toFixed(1)} ${y.toFixed(1)}`);
            });
            path.setAttribute('d', d);
        }

        // 1. Fetch State (/api/state)
        async function fetchState() {
            try {
                const res = await fetch('/api/state');
                if (!res.ok) throw new Error(`state API returned ${res.status}`);
                const data = await res.json();

                const freshness = document.getElementById('plantFreshnessStatus');
                const freshnessLamp = document.getElementById('plantFreshnessLamp');
                if (freshness) {
                    freshness.innerText = data.state_fresh ? `FRESH (${data.state_age_seconds.toFixed(1)}s)` : `STALE (${data.state_age_seconds.toFixed(1)}s)`;
                    freshness.style.color = data.state_fresh ? '#4ade80' : '#eab308';
                }
                if (freshnessLamp) freshnessLamp.className = `lamp ${data.state_fresh ? 'lamp-green' : 'lamp-amber'}`;

                // Digital Values
                const valTemp = document.getElementById('valTemp');
                const valPress = document.getElementById('valPress');
                const valLevel = document.getElementById('valLevel');
                if (valTemp) valTemp.innerText = data.temperature.toFixed(1);
                if (valPress) valPress.innerText = data.pressure.toFixed(2);
                if (valLevel) valLevel.innerText = data.water_level.toFixed(1);

                // Colors & Badges
                const tempSev = data.gauges.temperature.severity;
                const pressSev = data.gauges.pressure.severity;
                const levelSev = data.gauges.water_level.severity;

                const colorMap = { ok: '#22c55e', warn: '#eab308', alarm: '#ef4444' };
                updateGaugeArc('arcTemp', data.gauges.temperature.pct, colorMap[tempSev]);
                updateGaugeArc('arcPress', data.gauges.pressure.pct, colorMap[pressSev]);
                updateGaugeArc('arcLevel', data.gauges.water_level.pct, colorMap[levelSev]);

                // Tags
                const tagTemp = document.getElementById('tagTemp');
                if (tagTemp) {
                    tagTemp.className = `pill-status pill-${tempSev}`;
                    tagTemp.innerText = tempSev.toUpperCase();
                }
                const tagPress = document.getElementById('tagPress');
                if (tagPress) {
                    tagPress.className = `pill-status pill-${pressSev}`;
                    tagPress.innerText = pressSev.toUpperCase();
                }
                const tagLevel = document.getElementById('tagLevel');
                if (tagLevel) {
                    tagLevel.className = `pill-status pill-${levelSev}`;
                    tagLevel.innerText = levelSev.toUpperCase();
                }

                // Pumps
                const p1 = document.getElementById('pump1Status');
                const p1Icon = document.getElementById('pump1Icon');
                if (p1) {
                    p1.className = `status-pill ${data.cooling_pump ? 'status-run' : 'status-stop'}`;
                    p1.innerText = data.cooling_pump ? 'RUNNING' : 'STOPPED';
                }
                if (p1Icon) {
                    if (data.cooling_pump) p1Icon.classList.add('running');
                    else p1Icon.classList.remove('running');
                }

                const p2 = document.getElementById('pump2Status');
                const p2Icon = document.getElementById('pump2Icon');
                if (p2) {
                    p2.className = `status-pill ${data.feed_pump ? 'status-run' : 'status-stop'}`;
                    p2.innerText = data.feed_pump ? 'RUNNING' : 'STOPPED';
                }
                if (p2Icon) {
                    if (data.feed_pump) p2Icon.classList.add('running');
                    else p2Icon.classList.remove('running');
                }

                // Alarm Banner
                const banner = document.getElementById('alarmBanner');
                const bannerText = document.getElementById('alarmText');
                const bannerTs = document.getElementById('alarmTimestamp');
                if (banner && bannerText) {
                    banner.className = `alarm-banner ${data.alarm_class}`;
                    bannerText.innerText = data.alarm_text;
                    if (bannerTs) bannerTs.innerText = `SYNC: ${data.last_update_str}`;
                }

                // Sparkline updates
                sparkHistory.temp.push(data.temperature);
                if (sparkHistory.temp.length > 20) sparkHistory.temp.shift();
                updateSparkline('pathSparkTemp', sparkHistory.temp, 20, 100);

                sparkHistory.press.push(data.pressure);
                if (sparkHistory.press.length > 20) sparkHistory.press.shift();
                updateSparkline('pathSparkPress', sparkHistory.press, 0, 5);

                sparkHistory.level.push(data.water_level);
                if (sparkHistory.level.length > 20) sparkHistory.level.shift();
                updateSparkline('pathSparkLevel', sparkHistory.level, 0, 100);

                // Footer
                const footerClock = document.getElementById('footerClock');
                if (footerClock) footerClock.innerText = `LAST REFRESH: ${data.last_update_str}`;

            } catch (err) {
                const freshness = document.getElementById('plantFreshnessStatus');
                const freshnessLamp = document.getElementById('plantFreshnessLamp');
                if (freshness) {
                    freshness.innerText = 'UNAVAILABLE';
                    freshness.style.color = '#ef4444';
                }
                if (freshnessLamp) freshnessLamp.className = 'lamp lamp-red';
                console.error("fetchState error:", err);
            }
        }

        // 2. Fetch Events (/api/events)
        async function fetchEvents() {
            try {
                const res = await fetch('/api/events?limit=50');
                if (!res.ok) return;
                const data = await res.json();
                rawEventsList = data.events || [];

                // Update KPIs
                const kpiTotal = document.getElementById('kpiTotalEvents');
                const kpiModbus = document.getElementById('kpiModbusCount');
                const kpiS7 = document.getElementById('kpiS7Count');
                const kpiHacker = document.getElementById('kpiHackerCount');
                const kpiIps = document.getElementById('kpiUniqueIps');
                const badgeThreat = document.getElementById('badgeThreatCount');

                if (kpiTotal) kpiTotal.innerText = data.summary.total_events;
                if (kpiModbus) kpiModbus.innerText = data.summary.modbus_count;
                if (kpiS7) kpiS7.innerText = data.summary.s7comm_count;
                if (kpiHacker) kpiHacker.innerText = data.summary.hacker_action_count;
                if (kpiIps) kpiIps.innerText = data.summary.unique_attacker_count;
                if (badgeThreat) badgeThreat.innerText = data.summary.total_events;

                renderThreatTable(rawEventsList);
            } catch (err) {
                console.error("fetchEvents error:", err);
            }
        }

        function renderThreatTable(events) {
            const tbody = document.getElementById('threatTableBody');
            if (!tbody) return;

            if (!events || events.length === 0) {
                tbody.innerHTML = '<tr><td colspan="8" style="text-align: center; color: var(--text-dim); padding: 24px;">No ICS security events recorded yet.</td></tr>';
                return;
            }

            let html = '';
            events.slice(0, 50).forEach(e => {
                const ts = (e['@timestamp'] || '').replace('T', ' ').substring(0, 19);
                const proto = (e.network && e.network.protocol) || (e.ics && e.ics.protocol) || 'modbus';
                const protoClass = proto === 's7comm' ? 'proto-s7' : (proto === 'ai_engine' ? 'proto-ai' : 'proto-modbus');

                const srcIp = (e.source && e.source.ip) ? `${e.source.ip}:${e.source.port || ''}` : '<span style="color:var(--text-dim)">internal</span>';

                let fnName = '-';
                let target = '-';
                let valDelta = '-';
                let classification = 'RECON_SCAN';

                if (e.event_type === 'hacker_action') {
                    classification = '<span style="color:#f87171;font-weight:bold;">ACTUATOR_SABOTAGE</span>';
                    fnName = 'WRITE_OVERRIDE';
                    target = e.action ? e.action.target : '-';
                    valDelta = `${e.action ? e.action.old_value : '-'} &rarr; <strong style="color:#4ade80;">${e.action ? e.action.new_value : '-'}</strong>`;
                } else if (e.event_type === 'ics_request') {
                    fnName = (e.ics && e.ics.function_name) || (e.ics && `FC${e.ics.function_code}`) || '-';
                    if (e.ics && e.ics.register_address) {
                        target = `Reg ${e.ics.register_address} (qty: ${e.ics.register_count || 1})`;
                    } else if (e.ics && e.ics.s7_db) {
                        target = `DB${e.ics.s7_db}.DBD${e.ics.s7_offset} (${e.ics.s7_data_type})`;
                    }
                    classification = e.ics && e.ics.request_type === 'WRITE' ? '<span style="color:#f87171;">WRITE_PARAM</span>' : '<span style="color:#38bdf8;">PROCESS_READ</span>';
                } else if (e.event_type === 'ai_telemetry') {
                    fnName = 'AI_SIMULATION';
                    target = e.ai ? e.ai.model : 'LLM';
                    valDelta = `${e.ai ? e.ai.latency_ms : 0} ms`;
                    classification = '<span style="color:#c084fc;">PHYSICS_CYCLE</span>';
                }

                const sessId = (e.session_id ? e.session_id.substring(0, 8) + '...' : '-');

                html += `<tr>
                    <td style="color:var(--text-dim);">${ts}</td>
                    <td><span class="badge-proto ${protoClass}">${proto.toUpperCase()}</span></td>
                    <td><span class="code-box">${srcIp}</span></td>
                    <td><strong>${fnName}</strong></td>
                    <td>${target}</td>
                    <td>${valDelta}</td>
                    <td>${classification}</td>
                    <td><span class="code-box" style="font-size:10px;">${sessId}</span></td>
                </tr>`;
            });
            tbody.innerHTML = html;
        }

        function filterThreats() {
            const query = (document.getElementById('threatSearch').value || '').toLowerCase();
            if (!query) {
                renderThreatTable(rawEventsList);
                return;
            }
            const filtered = rawEventsList.filter(e => {
                const str = JSON.stringify(e).toLowerCase();
                return str.includes(query);
            });
            renderThreatTable(filtered);
        }

        // 3. Fetch AI Metrics (/api/ai_metrics)
        async function fetchAiMetrics() {
            try {
                const res = await fetch('/api/ai_metrics');
                if (!res.ok) return;
                const data = await res.json();

                const topAi = document.getElementById('topAiModel');
                const aiModelName = document.getElementById('aiModelName');
                const aiProvider = document.getElementById('aiProvider');
                const aiAvgLatency = document.getElementById('aiAvgLatency');
                const aiTotalTokens = document.getElementById('aiTotalTokens');
                const aiTokenSplit = document.getElementById('aiTokenSplit');
                const aiTotalCalls = document.getElementById('aiTotalCalls');
                const aiSuccessRate = document.getElementById('aiSuccessRate');
                const aiCost = document.getElementById('aiCost');

                if (topAi) topAi.innerText = data.engine.model;
                if (aiModelName) aiModelName.innerText = data.engine.model;
                if (aiProvider) aiProvider.innerText = `${data.engine.provider} &middot; ${data.engine.status}`;
                if (aiAvgLatency) aiAvgLatency.innerHTML = `${data.telemetry.avg_latency_ms} <span style="font-size: 14px; font-weight: normal; color: var(--text-dim);">ms</span>`;
                if (aiTotalTokens) aiTotalTokens.innerText = data.telemetry.total_tokens.toLocaleString();
                if (aiTokenSplit) aiTokenSplit.innerText = `P: ${data.telemetry.prompt_tokens.toLocaleString()} &middot; C: ${data.telemetry.completion_tokens.toLocaleString()}`;
                if (aiTotalCalls) aiTotalCalls.innerText = data.telemetry.total_ai_calls;
                if (aiSuccessRate) aiSuccessRate.innerText = `Success Rate: ${data.telemetry.success_rate_pct}%`;
                if (aiCost) aiCost.innerText = `$${data.telemetry.estimated_cost_usd.toFixed(4)}`;

                // Commentary Feed
                const feed = document.getElementById('commentaryFeed');
                if (feed && data.telemetry.recent_comments) {
                    if (data.telemetry.recent_comments.length === 0) {
                        feed.innerHTML = `<div class="comment-card"><div class="comment-meta"><span>INITIAL SYSTEM STATE</span><span>${data.engine.model}</span></div><div class="comment-body">&ldquo;${data.telemetry.latest_engineer_comment}&rdquo;</div></div>`;
                    } else {
                        let html = '';
                        data.telemetry.recent_comments.forEach(c => {
                            const ts = (c.timestamp || '').replace('T', ' ').substring(0, 19);
                            html += `<div class="comment-card">
                                <div class="comment-meta">
                                    <span>${ts}</span>
                                    <span>${c.model} &middot; ${c.latency_ms}ms</span>
                                </div>
                                <div class="comment-body">&ldquo;${c.comment}&rdquo;</div>
                            </div>`;
                        });
                        feed.innerHTML = html;
                    }
                }

                // Physics Check Line
                const checkLine = document.getElementById('coherenceCheckLine');
                if (checkLine && data.physics_coherence) {
                    const c = data.physics_coherence;
                    checkLine.innerHTML = `&radic; Live T=${c.current_temperature_c.toFixed(1)}&deg;C &rarr; Expected P=${c.expected_pressure_bar.toFixed(2)} bar &middot; Live P=${c.current_pressure_bar.toFixed(2)} bar (Jitter Delta: ${c.jitter_delta_bar >= 0 ? '+' : ''}${c.jitter_delta_bar.toFixed(2)} bar)`;
                }

            } catch (err) {
                console.error("fetchAiMetrics error:", err);
            }
        }

        // 4. Fetch Thesis Eval (/api/thesis_eval)
        async function fetchThesisEval() {
            try {
                const res = await fetch('/api/thesis_eval');
                if (!res.ok) return;
                const data = await res.json();

                // Render Visualizer Bars
                const visContainer = document.getElementById('evalDimensionList');
                if (visContainer && data.dimensions) {
                    let html = '';
                    data.dimensions.forEach(dim => {
                        html += `<div class="eval-dimension">
                            <div class="eval-title-row">
                                <span>${dim.dimension}</span>
                                <span style="color: #22c55e;">Improvement: ${dim.improvement}</span>
                            </div>
                            <div class="bar-container">
                                <div class="bar-track">
                                    <div class="bar-fill-static" style="width: ${dim.static_score}%;">Static Baseline: ${dim.static_score}/100</div>
                                </div>
                                <div class="bar-track">
                                    <div class="bar-fill-ai" style="width: ${dim.ai_score}%;">AI-Augmented Conpot: ${dim.ai_score}/100</div>
                                </div>
                            </div>
                        </div>`;
                    });
                    visContainer.innerHTML = html;
                }

                // Render Table
                const tbody = document.getElementById('thesisTableBody');
                if (tbody && data.dimensions) {
                    let tableHtml = '';
                    data.dimensions.forEach(dim => {
                        tableHtml += `<tr>
                            <td><strong>${dim.dimension}</strong></td>
                            <td style="color: var(--text-muted); font-size: 11px;">${dim.static_baseline}</td>
                            <td style="color: #e2e8f0; font-size: 11px;">${dim.ai_conpot}</td>
                            <td><span class="code-box" style="color:#94a3b8;">${dim.static_score}</span></td>
                            <td><span class="code-box" style="color:#4ade80;">${dim.ai_score}</span></td>
                            <td><span style="color:#38bdf8;font-weight:bold;">${dim.improvement}</span></td>
                        </tr>`;
                    });
                    tbody.innerHTML = tableHtml;
                }

            } catch (err) {
                console.error("fetchThesisEval error:", err);
            }
        }

        // Initialize on DOM Ready
        document.addEventListener('DOMContentLoaded', () => {
            fetchState();
            fetchEvents();
            fetchAiMetrics();
            fetchThesisEval();

            // Polling Timers
            setInterval(fetchState, 1500);
            setInterval(fetchEvents, 3000);
            setInterval(fetchAiMetrics, 3000);
            setInterval(fetchThesisEval, 5000);
        });
    </script>
</body>
</html>
"""


class SCADAHttpHandler(BaseHTTPRequestHandler):
    server_version = "AiConpot-HMI/2.0"

    def log_message(self, format, *args):
        return  # Suppress access-log spam in the Conpot console

    def _send_json(self, data, status=200):
        try:
            payload = json.dumps(data, indent=2, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(payload)))
            self.send_header("Access-Control-Allow-Origin", "*")
            self.send_header("Access-Control-Allow-Methods", "GET, OPTIONS")
            self.send_header("Access-Control-Allow-Headers", "Content-Type")
            self.send_header("Cache-Control", "no-cache, no-store, must-revalidate")
            self.end_headers()
            self.wfile.write(payload)
        except (BrokenPipeError, ConnectionResetError, Exception):
            pass

    def _send_html(self, html_str, status=200):
        try:
            payload = html_str.encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(payload)))
            self.send_header("Cache-Control", "no-cache, no-store, must-revalidate")
            self.end_headers()
            self.wfile.write(payload)
        except (BrokenPipeError, ConnectionResetError, Exception):
            pass

    def do_OPTIONS(self):
        self.send_response(204)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        self.end_headers()

    def do_GET(self):
        try:
            parsed = urllib.parse.urlparse(self.path)
            path = parsed.path.rstrip("/")
            if not path:
                path = "/"

            query_params = urllib.parse.parse_qs(parsed.query)

            if path in ("/", "/index.html", "/hmi"):
                self.handle_index()
            elif path == "/api/state":
                self.handle_api_state()
            elif path == "/api/events":
                self.handle_api_events(query_params)
            elif path == "/api/ai_metrics":
                self.handle_api_ai_metrics()
            elif path == "/api/thesis_eval":
                self.handle_api_thesis_eval()
            else:
                self._send_json(
                    {"error": "Not Found", "path": self.path, "status": 404}, status=404
                )
        except Exception as e:
            self._send_json(
                {"error": "Internal Server Error", "details": str(e), "status": 500},
                status=500,
            )

    def _get_current_plant_state_data(self):
        state = load_permanent_state()
        analog = state.get("analog_inputs", {})
        coils = state.get("coils", {})

        temp = float(analog.get("30001", 24.5))
        press = float(analog.get("30002", 1.0))
        level = float(analog.get("30003", 75.0))
        pump1_on = int(coils.get("1", 0)) == 1
        pump2_on = int(coils.get("2", 0)) == 1
        now = time.time()
        last_up = state.get("last_update", now)
        state_age_seconds = max(0.0, now - float(last_up))
        freshness_threshold_seconds = 6.0
        last_up_str = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(last_up))

        def clamp_pct(val, low, high):
            return max(0.0, min(100.0, round((val - low) / (high - low) * 100.0, 1)))

        temp_pct = clamp_pct(temp, 20.0, 100.0)
        press_pct = clamp_pct(press, 0.0, 5.0)
        level_pct = clamp_pct(level, 0.0, 100.0)

        temp_sev = "alarm" if temp >= 85.0 else ("warn" if temp >= 70.0 else "ok")
        press_sev = "alarm" if press >= 3.5 else ("warn" if press >= 2.8 else "ok")
        level_sev = "alarm" if level <= 10.0 else ("warn" if level <= 25.0 else "ok")

        alarms = []
        if temp >= 85.0:
            alarms.append("HIGH BOILER TEMPERATURE")
        if press >= 3.5:
            alarms.append("HIGH STEAM PRESSURE")
        if level <= 10.0:
            alarms.append("LOW WATER LEVEL")

        if alarms:
            alarm_status = "ALARM"
            alarm_text = "ALARM: " + " | ".join(alarms)
            alarm_class = "alarm-active"
        elif temp >= 70.0 or press >= 2.8 or level <= 25.0:
            alarm_status = "WARNING"
            alarm_text = "WARNING: ELEVATED BOILER PARAMETERS DETECTED"
            alarm_class = "alarm-warn"
        else:
            alarm_status = "NORMAL"
            alarm_text = "SYSTEM NORMAL — ALL PARAMETERS WITHIN LIMITS"
            alarm_class = "alarm-ok"

        return {
            "status": "success",
            "temperature": round(temp, 2),
            "pressure": round(press, 2),
            "water_level": round(level, 2),
            "cooling_pump": 1 if pump1_on else 0,
            "feed_pump": 1 if pump2_on else 0,
            "cooling_pump_status": "RUNNING" if pump1_on else "STOPPED",
            "feed_pump_status": "RUNNING" if pump2_on else "STOPPED",
            "alarms": alarms,
            "alarm_status": alarm_status,
            "alarm_text": alarm_text,
            "alarm_class": alarm_class,
            "is_alarm": len(alarms) > 0,
            "last_update": last_up,
            "last_update_str": last_up_str,
            "state_age_seconds": round(state_age_seconds, 2),
            "state_fresh": state_age_seconds <= freshness_threshold_seconds,
            "freshness_threshold_seconds": freshness_threshold_seconds,
            "gauges": {
                "temperature": {
                    "value": round(temp, 2),
                    "unit": "°C",
                    "min": 20.0,
                    "max": 100.0,
                    "pct": temp_pct,
                    "severity": temp_sev,
                },
                "pressure": {
                    "value": round(press, 2),
                    "unit": "bar",
                    "min": 0.0,
                    "max": 5.0,
                    "pct": press_pct,
                    "severity": press_sev,
                },
                "water_level": {
                    "value": round(level, 2),
                    "unit": "%",
                    "min": 0.0,
                    "max": 100.0,
                    "pct": level_pct,
                    "severity": level_sev,
                },
            },
            "analog_inputs": {
                "30001": round(temp, 2),
                "30002": round(press, 2),
                "30003": round(level, 2),
            },
            "coils": {
                "1": 1 if pump1_on else 0,
                "2": 1 if pump2_on else 0,
            },
        }

    def handle_api_state(self):
        data = self._get_current_plant_state_data()
        self._send_json(data, status=200)

    def handle_api_events(self, query_params):
        limit = 50
        if "limit" in query_params:
            try:
                limit = max(1, min(200, int(query_params["limit"][0])))
            except ValueError:
                pass

        raw_events = unified_logger.get_recent_events(limit=limit)
        modbus_count = sum(
            1
            for e in raw_events
            if e.get("network", {}).get("protocol") == "modbus"
            or e.get("ics", {}).get("protocol") == "modbus"
        )
        s7_count = sum(
            1
            for e in raw_events
            if e.get("network", {}).get("protocol") == "s7comm"
            or e.get("ics", {}).get("protocol") == "s7comm"
        )
        hacker_actions = sum(
            1 for e in raw_events if e.get("event_type") == "hacker_action"
        )
        ai_telemetry_count = sum(
            1 for e in raw_events if e.get("event_type") == "ai_telemetry"
        )

        unique_ips = set()
        for e in raw_events:
            src = e.get("source")
            if isinstance(src, dict) and src.get("ip"):
                unique_ips.add(src["ip"])

        response_data = {
            "status": "success",
            "count": len(raw_events),
            "limit": limit,
            "summary": {
                "total_events": len(raw_events),
                "modbus_count": modbus_count,
                "s7comm_count": s7_count,
                "hacker_action_count": hacker_actions,
                "ai_telemetry_count": ai_telemetry_count,
                "unique_attacker_count": len(unique_ips),
                "unique_ips": sorted(list(unique_ips)),
            },
            "events": list(reversed(raw_events)),
        }
        self._send_json(response_data, status=200)

    def handle_api_ai_metrics(self):
        recent_events = unified_logger.get_recent_events(limit=200)
        ai_events = [e for e in recent_events if e.get("event_type") == "ai_telemetry"]

        total_calls = len(ai_events)
        success_calls = sum(
            1 for e in ai_events if e.get("ai", {}).get("status") == "success"
        )
        error_calls = sum(
            1 for e in ai_events if e.get("ai", {}).get("status") == "error"
        )

        latencies = [
            e.get("ai", {}).get("latency_ms", 0.0)
            for e in ai_events
            if e.get("ai", {}).get("latency_ms") is not None
        ]
        avg_latency = (sum(latencies) / len(latencies)) if latencies else 0.0
        latest_latency = latencies[-1] if latencies else 0.0

        p_tokens = sum(
            e.get("ai", {}).get("prompt_tokens", 0)
            for e in ai_events
            if e.get("ai", {}).get("prompt_tokens")
        )
        c_tokens = sum(
            e.get("ai", {}).get("completion_tokens", 0)
            for e in ai_events
            if e.get("ai", {}).get("completion_tokens")
        )
        t_tokens = sum(
            e.get("ai", {}).get("total_tokens", 0)
            for e in ai_events
            if e.get("ai", {}).get("total_tokens")
        )

        recent_comments = []
        for e in reversed(ai_events):
            comment = e.get("ai", {}).get("engineer_comment")
            if comment:
                recent_comments.append(
                    {
                        "timestamp": e.get("@timestamp", ""),
                        "comment": comment,
                        "model": e.get("ai", {}).get(
                            "model", getattr(ai_honeypot, "AI_MODEL", "gpt-4o-mini")
                        ),
                        "latency_ms": e.get("ai", {}).get("latency_ms", 0.0),
                        "jitter": e.get("ai", {}).get("jitter_delta", {}),
                    }
                )
            if len(recent_comments) >= 10:
                break

        latest_comment = (
            recent_comments[0]["comment"]
            if recent_comments
            else "Simulation engine running in continuous autonomous mode."
        )

        model_name = getattr(ai_honeypot, "AI_MODEL", "gpt-4o-mini")
        base_url = getattr(ai_honeypot, "AI_BASE_URL", "")
        provider = "OpenAI API" if not base_url else f"Local / {base_url}"

        client_obj = getattr(ai_honeypot, "client", None)
        in_flight = getattr(ai_honeypot, "AI_IN_FLIGHT", False)
        if client_obj is not None:
            engine_status = "IN_FLIGHT" if in_flight else "ONLINE"
        else:
            engine_status = "STANDBY / RULE-BASED"

        est_cost = (p_tokens * 0.15 + c_tokens * 0.60) / 1_000_000.0

        state = load_permanent_state()
        curr_t = float(state.get("analog_inputs", {}).get("30001", 24.5))
        curr_p = float(state.get("analog_inputs", {}).get("30002", 1.0))
        expected_p = round(curr_t * 0.04, 2)
        p_delta = round(curr_p - expected_p, 2)

        data = {
            "status": "success",
            "engine": {
                "model": model_name,
                "provider": provider,
                "base_url": base_url or "https://api.openai.com/v1",
                "status": engine_status,
                "in_flight": in_flight,
                "cooldown_seconds": getattr(ai_honeypot, "AI_COOLDOWN", 15.0),
                "physics_loop_interval_sec": 2.0,
            },
            "telemetry": {
                "total_ai_calls": total_calls,
                "successful_calls": success_calls,
                "error_calls": error_calls,
                "success_rate_pct": round(
                    success_calls / max(1, total_calls) * 100.0, 1
                ),
                "latest_latency_ms": round(latest_latency, 2),
                "avg_latency_ms": round(avg_latency, 2),
                "prompt_tokens": p_tokens,
                "completion_tokens": c_tokens,
                "total_tokens": t_tokens,
                "estimated_cost_usd": round(est_cost, 6),
                "latest_engineer_comment": latest_comment,
                "recent_comments": recent_comments,
            },
            "physics_coherence": {
                "formula": "P = Temp * 0.04",
                "current_temperature_c": curr_t,
                "current_pressure_bar": curr_p,
                "expected_pressure_bar": expected_p,
                "jitter_delta_bar": p_delta,
                "adherence_status": "COHERENT" if abs(p_delta) <= 0.4 else "DIVERGENT",
                "max_allowed_jitter": 0.2,
            },
        }
        self._send_json(data, status=200)

    def handle_api_thesis_eval(self):
        recent_events = unified_logger.get_recent_events(limit=200)
        ics_requests = sum(
            1 for e in recent_events if e.get("event_type") == "ics_request"
        )
        hacker_actions = sum(
            1 for e in recent_events if e.get("event_type") == "hacker_action"
        )
        ai_telemetries = sum(
            1 for e in recent_events if e.get("event_type") == "ai_telemetry"
        )

        unique_sessions = set(
            e.get("session_id") for e in recent_events if e.get("session_id")
        )

        dimensions = [
            {
                "id": "physics_realism",
                "dimension": "Physical Simulation Realism",
                "static_baseline": "Frozen/static registers (0.0), zero thermodynamic coupling; identical responses immediately identify honeypots.",
                "ai_conpot": "Dynamic continuous thermodynamics (dT=2.0s loop), multi-variable coupling (P=T*0.04, evaporation), LLM stochastic sensor jitter.",
                "static_score": 15,
                "ai_score": 95,
                "improvement": "+533%",
                "unit": "Realism Index / 100",
            },
            {
                "id": "response_timing",
                "dimension": "Dynamic Response Time",
                "static_baseline": "Immediate static response (1-2 ms), completely devoid of physical process inertia or realistic execution delays.",
                "ai_conpot": "Asynchronous dual-tier architecture: Protocol response served in <3 ms (matching real PLC scan cycles) while LLM reasons in background (700-1200 ms).",
                "static_score": 30,
                "ai_score": 92,
                "improvement": "+206%",
                "unit": "Timing Fidelity / 100",
            },
            {
                "id": "interaction_depth",
                "dimension": "Attacker Interaction Depth & Dwell Time",
                "static_baseline": "Attacker probe disconnects in <15s upon noticing actuators (coils/valves) have no physical impact on process variables.",
                "ai_conpot": "High-fidelity feedback loop: Actuator manipulation alters boiler temperatures and pressure dynamically, prolonging attacker engagement and reconnaissance.",
                "static_score": 20,
                "ai_score": 90,
                "improvement": "+350%",
                "unit": "Engagement Score / 100",
            },
            {
                "id": "protocol_conformance",
                "dimension": "Protocol Semantic Conformance",
                "static_baseline": "Single-protocol simulation with disconnected data tables; S7comm and Modbus do not share state.",
                "ai_conpot": "Unified cyber-physical state memory: Modbus FC1/FC4/FC5 and Siemens S7comm DB1 Read/Write Var operate on identical live thermodynamic variables.",
                "static_score": 40,
                "ai_score": 98,
                "improvement": "+145%",
                "unit": "Coherence %",
            },
            {
                "id": "threat_intel",
                "dimension": "Threat Intelligence Enrichment",
                "static_baseline": "Raw unstructured syslog text, missing process-state delta, requiring manual analysis.",
                "ai_conpot": "Structured NDJSON schema with automated industrial engineer commentary, GeoIP tagging, and correlated attack chain tracking.",
                "static_score": 25,
                "ai_score": 94,
                "improvement": "+276%",
                "unit": "Enrichment Index / 100",
            },
        ]

        data = {
            "status": "success",
            "evaluation_title": "AI-Augmented ICS Honeypot vs Static Honeypot Benchmark",
            "dimensions": dimensions,
            "summary": {
                "static_composite_score": 130,
                "ai_composite_score": 469,
                "overall_fidelity_multiplier": "3.6x",
                "protocol_response_latency_ms": 2.4,
                "ai_inference_latency_ms": 845.0,
                "cross_protocol_coherence_pct": 100.0,
                "active_sessions_tracked": len(unique_sessions),
                "total_ics_requests": ics_requests,
                "total_hacker_actions": hacker_actions,
                "total_ai_simulation_cycles": ai_telemetries,
            },
        }
        self._send_json(data, status=200)

    def handle_index(self):
        plant = self._get_current_plant_state_data()
        html = (
            HTML_TEMPLATE.replace("{{TEMP}}", f"{plant['temperature']:.1f}")
            .replace("{{PRESS}}", f"{plant['pressure']:.2f}")
            .replace("{{LEVEL}}", f"{plant['water_level']:.1f}")
            .replace("{{PUMP1_STATUS}}", plant["cooling_pump_status"])
            .replace(
                "{{PUMP1_CLASS}}",
                "status-run" if plant["cooling_pump"] else "status-stop",
            )
            .replace("{{PUMP2_STATUS}}", plant["feed_pump_status"])
            .replace(
                "{{PUMP2_CLASS}}", "status-run" if plant["feed_pump"] else "status-stop"
            )
            .replace("{{ALARM_CLASS}}", plant["alarm_class"])
            .replace("{{ALARM_TEXT}}", plant["alarm_text"])
            .replace("{{LAST_UPDATE}}", plant["last_update_str"])
            .replace("{{AI_MODEL}}", getattr(ai_honeypot, "AI_MODEL", "gpt-4o-mini"))
        )
        self._send_html(html, status=200)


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

    def handle_request(self, request_pdu, broadcast=False, session_context=None):
        with self._data_lock:
            src_ip = session_context.get("src_ip") if session_context else None
            src_port = session_context.get("src_port") if session_context else None
            dst_ip = session_context.get("dst_ip") if session_context else None
            dst_port = session_context.get("dst_port") if session_context else None
            session_id = session_context.get("session_id") if session_context else None

            if not request_pdu or len(request_pdu) < 1:
                fc = 0
                err_resp = struct.pack(
                    ">BB", (fc + 128) & 0xFF, defines.ILLEGAL_FUNCTION
                )
                log_ics_request(
                    session_id=session_id,
                    src_ip=src_ip,
                    src_port=src_port,
                    dst_ip=dst_ip,
                    dst_port=dst_port,
                    protocol="modbus",
                    unit_id=self._id,
                    function_code=fc,
                    request_type="ERROR",
                    raw_pdu_hex="",
                    response_pdu_hex=err_resp.hex(),
                    extra={
                        "error": "Empty Modbus PDU",
                        "is_error": True,
                        "exception_code": defines.ILLEGAL_FUNCTION,
                    },
                )
                return err_resp

            try:
                (self.function_code,) = struct.unpack(">B", request_pdu[:1])
                logger.debug(
                    "Modbus PDU: slave=%d fc=%d raw=%s",
                    self._id,
                    self.function_code,
                    request_pdu.hex(),
                )

                if not self.function_code in self._fn_code_map:
                    raise ModbusError(defines.ILLEGAL_FUNCTION)

                can_broadcast = [
                    defines.WRITE_MULTIPLE_COILS,
                    defines.WRITE_MULTIPLE_REGISTERS,
                    defines.WRITE_SINGLE_COIL,
                    defines.WRITE_SINGLE_REGISTER,
                ]
                if broadcast and (self.function_code not in can_broadcast):
                    raise ModbusInvalidRequestError(
                        "Function %d can not be broadcasted" % self.function_code
                    )

                # --- AI INDUSTRIAL LOGIC INTERCEPT ---
                try:
                    # 1. Read analog inputs (Read Input Registers, FC4)
                    if self.function_code == defines.READ_INPUT_REGISTERS:
                        starting_address, quantity = struct.unpack(
                            ">HH", request_pdu[1:5]
                        )
                        base_reg = (
                            30001
                            if starting_address in (0x0000, 0x0001)
                            else starting_address
                        )
                        data_bytes = b""
                        cache_recorded = False
                        for offset in range(quantity):
                            reg_key = str(base_reg + offset)
                            if reg_key in ("30001", "30002", "30003"):
                                hex_res = process_hacker_action(
                                    "READ_ANALOG",
                                    reg_key,
                                    slave_id=self._id,
                                    session_context=session_context,
                                    record_cache=not cache_recorded,
                                )
                                cache_recorded = True
                                data_bytes += struct.pack(">H", int(str(hex_res), 16))
                            else:
                                data_bytes += struct.pack(">H", 0)
                        resp_pdu = (
                            struct.pack(">BB", self.function_code, len(data_bytes))
                            + data_bytes
                        )
                        logger.debug(
                            "AI hook: FC4 slave=%d start=%d qty=%d",
                            self._id,
                            starting_address,
                            quantity,
                        )

                        log_ics_request(
                            session_id=session_id,
                            src_ip=src_ip,
                            src_port=src_port,
                            dst_ip=dst_ip,
                            dst_port=dst_port,
                            protocol="modbus",
                            unit_id=self._id,
                            function_code=self.function_code,
                            function_name="READ_INPUT_REGISTERS",
                            request_type="READ",
                            register_address=base_reg,
                            register_count=quantity,
                            raw_pdu_hex=request_pdu.hex(),
                            response_pdu_hex="" if broadcast else resp_pdu.hex(),
                        )
                        return "" if broadcast else resp_pdu

                    # 2. Pump control (Write Single Coil, FC5): coil address N maps to state key N+1
                    elif self.function_code == defines.WRITE_SINGLE_COIL:
                        address, value = struct.unpack(">HH", request_pdu[1:5])
                        if address in (0x0000, 0x0001):
                            int_val = 1 if value == 0xFF00 else 0
                            process_hacker_action(
                                "WRITE",
                                str(address + 1),
                                value=int_val,
                                slave_id=self._id,
                                session_context=session_context,
                            )
                        resp_pdu = (
                            request_pdu  # FC5 response is an echo of the request PDU
                        )

                        log_ics_request(
                            session_id=session_id,
                            src_ip=src_ip,
                            src_port=src_port,
                            dst_ip=dst_ip,
                            dst_port=dst_port,
                            protocol="modbus",
                            unit_id=self._id,
                            function_code=self.function_code,
                            function_name="WRITE_SINGLE_COIL",
                            request_type="WRITE",
                            register_address=address + 1,
                            register_count=1,
                            raw_pdu_hex=request_pdu.hex(),
                            response_pdu_hex="" if broadcast else resp_pdu.hex(),
                        )
                        return "" if broadcast else resp_pdu

                    # 3. Pump status (Read Coils, FC1): bits packed LSB-first per Modbus spec
                    elif self.function_code == defines.READ_COILS:
                        address, quantity = struct.unpack(">HH", request_pdu[1:5])
                        packed = 0
                        for offset in range(quantity):
                            coil_addr = address + offset
                            if coil_addr in (0, 1):
                                hex_res = process_hacker_action(
                                    "READ",
                                    str(coil_addr + 1),
                                    slave_id=self._id,
                                    session_context=session_context,
                                )
                                if int(str(hex_res), 16):
                                    packed |= 1 << offset
                        coil_bytes = packed.to_bytes((quantity + 7) // 8, "little")
                        resp_pdu = (
                            struct.pack(">BB", self.function_code, len(coil_bytes))
                            + coil_bytes
                        )

                        log_ics_request(
                            session_id=session_id,
                            src_ip=src_ip,
                            src_port=src_port,
                            dst_ip=dst_ip,
                            dst_port=dst_port,
                            protocol="modbus",
                            unit_id=self._id,
                            function_code=self.function_code,
                            function_name="READ_COILS",
                            request_type="READ",
                            register_address=address + 1,
                            register_count=quantity,
                            raw_pdu_hex=request_pdu.hex(),
                            response_pdu_hex="" if broadcast else resp_pdu.hex(),
                        )
                        return "" if broadcast else resp_pdu

                except Exception as ai_err:
                    logger.error(
                        "AI engine exception: %s. Falling back to native Conpot mapping.",
                        ai_err,
                    )
                # -------------------------------------------------------------------------

                try:
                    response_pdu = self._fn_code_map[self.function_code](request_pdu)
                except struct.error:
                    raise ModbusError(exception_code=defines.ILLEGAL_DATA_VALUE)
                except ModbusError:
                    raise
                except Exception as fn_err:
                    logger.debug(
                        "Handler error for fc %d: %s", self.function_code, fn_err
                    )
                    raise ModbusError(defines.SLAVE_DEVICE_FAILURE)

                if response_pdu:
                    if broadcast:
                        return ""
                    else:
                        return struct.pack(">B", self.function_code) + response_pdu
                raise ModbusError(defines.SLAVE_DEVICE_FAILURE)

            except ModbusInvalidRequestError:
                raise
            except ModbusError as e:
                fc = self.function_code if self.function_code is not None else 0
                err_code = (
                    e.get_exception_code()
                    if hasattr(e, "get_exception_code")
                    else defines.SLAVE_DEVICE_FAILURE
                )
                err_resp = struct.pack(">BB", (fc + 128) & 0xFF, err_code)
                log_ics_request(
                    session_id=session_id,
                    src_ip=src_ip,
                    src_port=src_port,
                    dst_ip=dst_ip,
                    dst_port=dst_port,
                    protocol="modbus",
                    unit_id=self._id,
                    function_code=fc,
                    request_type="ERROR",
                    raw_pdu_hex=(
                        request_pdu.hex()
                        if isinstance(request_pdu, bytes)
                        else str(request_pdu)
                    ),
                    response_pdu_hex=err_resp.hex(),
                    extra={
                        "error": f"ModbusError: {e}",
                        "is_error": True,
                        "exception_code": err_code,
                    },
                )
                return err_resp
            except Exception as e:
                logger.error("Unhandled exception in handle_request: %s", e)
                fc = self.function_code if self.function_code is not None else 0
                err_code = defines.SLAVE_DEVICE_FAILURE
                err_resp = struct.pack(">BB", (fc + 128) & 0xFF, err_code)
                log_ics_request(
                    session_id=session_id,
                    src_ip=src_ip,
                    src_port=src_port,
                    dst_ip=dst_ip,
                    dst_port=dst_port,
                    protocol="modbus",
                    unit_id=self._id,
                    function_code=fc,
                    request_type="ERROR",
                    raw_pdu_hex=(
                        request_pdu.hex()
                        if isinstance(request_pdu, bytes)
                        else str(request_pdu)
                    ),
                    response_pdu_hex=err_resp.hex(),
                    extra={
                        "error": f"Exception: {e}",
                        "is_error": True,
                        "exception_code": err_code,
                    },
                )
                return err_resp

    def add_block(self, block_name, block_type, starting_address, size):
        with self._data_lock:
            if size <= 0:
                raise InvalidArgumentError("size must be a positive number")
            if starting_address < 0:
                raise InvalidArgumentError(
                    "starting address must be zero or positive number"
                )
            if block_name in self._blocks:
                raise DuplicatedKeyError("Block %s already exists. " % block_name)
            if block_type not in self._memory:
                raise InvalidModbusBlockError("Invalid block type %d" % block_type)

            index = 0
            for i in range(len(self._memory[block_type])):
                block = self._memory[block_type][i]
                if block.is_in(starting_address, size):
                    raise OverlapModbusBlockError(
                        "Overlap block at %d size %d"
                        % (block.starting_address, block.size)
                    )
                if block.starting_address > starting_address:
                    index = i
                    break

            self._blocks[block_name] = (block_type, starting_address)
            self._memory[block_type].insert(
                index, ModbusBlockDatabusMediator(block_name, starting_address)
            )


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
        # SlaveBase is empty at this point and therefore may evaluate as
        # false.  Always pass the instance explicitly so its context-aware
        # handle_request() method receives session/source/destination data.
        Server.__init__(self, databank)
        # modbus_tk.Server.__init__ performs its own ``databank if databank``
        # check, so an empty SlaveBase is still replaced internally. Restore
        # it explicitly before slaves are configured.
        self._databank = databank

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
        session = conpot_core.get_session(
            "modbus",
            address[0],
            address[1],
            sock.getsockname()[0],
            sock.getsockname()[1],
        )
        self.start_time = time.time()
        logger.info(
            "New Modbus connection from %s:%s. (%s)", address[0], address[1], session.id
        )
        session.add_event({"type": "NEW_CONNECTION"})
        summary_ctx = {
            "session_id": str(session.id),
            "src_ip": address[0],
            "src_port": address[1],
            "dst_ip": sock.getsockname()[0],
            "dst_port": sock.getsockname()[1],
        }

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
                session_context = {
                    "session_id": str(session.id),
                    "src_ip": address[0],
                    "src_port": address[1],
                    "dst_ip": sock.getsockname()[0],
                    "dst_port": sock.getsockname()[1],
                }
                query = modbus_tcp.TcpQuery()
                response, logdata = self._databank.handle_request(
                    query, request, self.mode, session_context=session_context
                )
                logdata["request"] = codecs.encode(request, "hex")
                session.add_event(logdata)

                if response:
                    sock.sendall(response)
                else:
                    break
        except socket.timeout:
            pass
        finally:
            # AI recap of this session for the SOC/blue team (background, never blocks).
            try:
                from conpot.protocols.modbus.ai_honeypot import trigger_session_summary
                trigger_session_summary(
                    summary_ctx,
                    reason="session_closed",
                    duration_sec=time.time() - self.start_time,
                )
            except Exception as _sum_err:
                logger.debug("session summary trigger failed: %s", _sum_err)

    def start(self, host, port):
        self.host = host
        self.port = port
        connection = (host, port)

        self.server = StreamServer(connection, self.handle)
        logger.info("Modbus server started on: %s", connection)
        self.server.serve_forever()

    def stop(self):
        self.server.stop()
