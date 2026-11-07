"""
Unified Structured Event Logger for AiConpot.
Captures correlated event records for Modbus TCP, Siemens S7comm,
plant physics state changes, hacker actions, and AI telemetry in NDJSON format.
"""

import atexit
import os
import sys
import json
import time
import threading
import logging
import re
from datetime import datetime, timezone
from collections import deque

logger = logging.getLogger(__name__)

# The framework release is independent of the AiConpot source/model revision.
FRAMEWORK_PROVENANCE = {
    "name": "Conpot",
    "version": "1.0.0",
    "upstream_ref": "c9245e6cb0fe7166298068dc983f273ad282f0de",
}

# Primary path in Docker container: /data/conpot_events.json
# Fallback for host/Windows execution: ./data/conpot_events.json
DEFAULT_LOG_PATH = (
    os.environ.get("CONPOT_EVENTS_LOG_PATH") or "/data/conpot_events.json"
)
FALLBACK_LOG_PATH = os.path.abspath(
    os.path.join(os.path.dirname(__file__), "..", "..", "data", "conpot_events.json")
)

# Lock for thread-safe file operations
_log_lock = threading.RLock()

# In-memory recent events buffer (for dashboard API / telemetry queries)
_RECENT_EVENTS = deque(maxlen=200)

# Sensitive key patterns for redaction (distinguishes auth tokens from LLM token metrics)
SENSITIVE_KEY_PATTERNS = re.compile(
    r"(?:api_?key|openai_?api_?key|secret|password|passwd|auth|authorization|private_?key|access_token|auth_token|api_token|session_token|^token$)",
    re.IGNORECASE,
)
OPENAI_KEY_REGEX = re.compile(r"sk-[a-zA-Z0-9_\-]{20,}")


def _get_active_openai_key():
    return os.environ.get("OPENAI_API_KEY", "").strip()


def sanitize_data(obj):
    """Recursively sanitize any sensitive strings, keys, or credentials."""
    active_key = _get_active_openai_key()
    try:
        if isinstance(obj, dict):
            clean_dict = {}
            for k, v in obj.items():
                if isinstance(k, str) and SENSITIVE_KEY_PATTERNS.search(k):
                    clean_dict[k] = "[REDACTED]"
                else:
                    clean_dict[k] = sanitize_data(v)
            return clean_dict
        elif isinstance(obj, list):
            return [sanitize_data(item) for item in obj]
        elif isinstance(obj, tuple):
            return tuple(sanitize_data(item) for item in obj)
        elif isinstance(obj, str):
            res = obj
            if active_key and len(active_key) > 5 and active_key in res:
                res = res.replace(active_key, "[REDACTED_API_KEY]")
            res = OPENAI_KEY_REGEX.sub("[REDACTED_API_KEY]", res)
            return res
        else:
            return obj
    except Exception as e:
        logger.debug("Sanitization fallback error: %s", e)
        return str(obj)


def resolve_log_path():
    """Determine writable log path between primary and fallback."""
    explicit_path = os.environ.get("CONPOT_EVENTS_LOG_PATH")
    if explicit_path:
        try:
            os.makedirs(os.path.dirname(os.path.abspath(explicit_path)), exist_ok=True)
            return explicit_path
        except Exception:
            pass

    # Try default path (/data/conpot_events.json)
    try:
        dir_name = os.path.dirname(DEFAULT_LOG_PATH)
        if dir_name:
            os.makedirs(dir_name, exist_ok=True)
        with open(DEFAULT_LOG_PATH, "a", encoding="utf-8") as test_f:
            pass
        return DEFAULT_LOG_PATH
    except (OSError, IOError, PermissionError):
        # Fallback to ./data/conpot_events.json
        try:
            fallback_dir = os.path.dirname(FALLBACK_LOG_PATH)
            os.makedirs(fallback_dir, exist_ok=True)
            with open(FALLBACK_LOG_PATH, "a", encoding="utf-8") as test_f:
                pass
            return FALLBACK_LOG_PATH
        except Exception as e:
            logger.warning(
                "Could not create fallback log dir %s: %s", FALLBACK_LOG_PATH, e
            )
            return "conpot_events.json"


def format_timestamp(dt=None):
    """Generate ISO8601 UTC timestamp ending in Z."""
    if dt is None:
        dt = datetime.now(timezone.utc)
    elif isinstance(dt, (int, float)):
        dt = datetime.fromtimestamp(dt, tz=timezone.utc)
    return dt.strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def compute_alarm_state(temp=None, pressure=None, water_level=None):
    """Compute active alarms based on SCADA thresholds."""
    alarms = []
    if temp is not None and temp >= 85.0:
        alarms.append("HIGH BOILER TEMPERATURE")
    if pressure is not None and pressure >= 3.5:
        alarms.append("HIGH STEAM PRESSURE")
    if water_level is not None and water_level <= 10.0:
        alarms.append("LOW WATER LEVEL")

    alarm_status = "ALARM" if alarms else "NORMAL"
    return {
        "status": alarm_status,
        "active_alarms": alarms,
        "is_alarm": len(alarms) > 0,
    }


def get_plant_state_snapshot(raw_state=None):
    """Build a normalized plant state dictionary."""
    if raw_state is None:
        try:
            from conpot.protocols.modbus.ai_honeypot import (
                STATE_LOCK,
                load_permanent_state,
            )

            # The engine uses an RLock: accepted writes may already hold it.
            # Release it before the independent journal file lock is acquired.
            with STATE_LOCK:
                raw_state = load_permanent_state()
        except Exception:
            raw_state = {}

    if raw_state.get("profile") == "drumboiler-joint-v1":
        return {
            "profile": raw_state["profile"],
            "reported": raw_state["reported"],
            "commands": raw_state["commands"],
            "modes": raw_state["modes"],
            "setpoints": raw_state["setpoints"],
            "simulation": raw_state["simulation"],
        }

    analog = raw_state.get("analog_inputs", {})
    coils = raw_state.get("coils", {})

    temp = float(analog.get("30001", 24.5))
    pressure = float(analog.get("30002", 1.0))
    water_level = float(analog.get("30003", 75.0))
    # SOC/SIEM ingestion expects strict JSON booleans for pump and alarm state
    # (Logstash + Elasticsearch mappings type these as boolean). The
    # human-readable alarm_state string is kept for the HMI dashboard.
    cooling_pump = bool(int(coils.get("1", 0)))
    feed_pump = bool(int(coils.get("2", 0)))

    alarm_info = compute_alarm_state(temp, pressure, water_level)

    return {
        "temperature": temp,
        "pressure": pressure,
        "water_level": water_level,
        "cooling_pump": cooling_pump,
        "feed_pump": feed_pump,
        "alarm_state": alarm_info["status"],
        "alarm_active": alarm_info["is_alarm"],
        "active_alarms": alarm_info["active_alarms"],
    }


class UnifiedLogger:
    def __init__(self):
        self._configured_path = None
        self._handle = None
        self._handle_path = None
        self._file_identity = None
        self._written_size = 0

    @property
    def _target_path(self):
        return self._configured_path

    @_target_path.setter
    def _target_path(self, path):
        # Existing callers/tests may switch the destination directly. Release
        # the old descriptor immediately, including on Windows temporary paths.
        with _log_lock:
            if path != self._configured_path:
                self._close_locked()
            self._configured_path = path

    def get_log_path(self):
        with _log_lock:
            if not self._configured_path:
                self._configured_path = resolve_log_path()
            return self._configured_path

    def _close_locked(self):
        handle, self._handle = self._handle, None
        self._handle_path = None
        self._file_identity = None
        self._written_size = 0
        if handle is not None:
            try:
                handle.close()
            except OSError as error:
                logger.error("UnifiedLogger close failed: %s", error)

    def close(self):
        """Release the append descriptor; a later write can reopen it safely."""
        with _log_lock:
            self._close_locked()

    def _append_locked(self, target, line):
        # Check every record, like a watched file handler, so rename/delete and
        # copy-truncate rotation cannot keep subsequent events in an old file.
        status = None
        if self._handle is not None:
            if target != self._handle_path:
                self._close_locked()
            else:
                try:
                    status = os.stat(target)
                except FileNotFoundError:
                    self._close_locked()
                else:
                    if (
                        status.st_dev,
                        status.st_ino,
                    ) != self._file_identity or status.st_size < self._written_size:
                        self._close_locked()
        if self._handle is None:
            self._handle = open(target, "a", encoding="utf-8")
            self._handle_path = target
            status = os.fstat(self._handle.fileno())
            self._file_identity = (status.st_dev, status.st_ino)
        self._handle.write(line + "\n")
        # Preserve close-per-record visibility/durability: each accepted record
        # is synchronously flushed, with no queue, batch or new fsync promise.
        self._handle.flush()
        self._written_size = (
            status.st_size + len(line.encode("utf-8")) + len(os.linesep)
        )

    def write_event(self, event_dict):
        """Thread-safe write of a single event dictionary to NDJSON file."""
        try:
            # Copy before enriching so concurrent callers retain their input.
            # Explicit provenance on replayed historical records stays intact.
            event_dict = dict(event_dict)
            event_dict.setdefault("@timestamp", format_timestamp())
            event_dict.setdefault("framework", dict(FRAMEWORK_PROVENANCE))
            clean_event = sanitize_data(event_dict)
            line = json.dumps(clean_event, ensure_ascii=False)

            with _log_lock:
                _RECENT_EVENTS.append(clean_event)
                target = self.get_log_path()
                try:
                    self._append_locked(target, line)
                except (OSError, IOError) as write_err:
                    self._close_locked()
                    # If target failed, try fallback
                    fallback = FALLBACK_LOG_PATH
                    if target != fallback:
                        self._target_path = fallback
                        os.makedirs(os.path.dirname(fallback), exist_ok=True)
                        self._append_locked(fallback, line)
                    else:
                        logger.error("UnifiedLogger write failed: %s", write_err)
        except Exception as e:
            with _log_lock:
                self._close_locked()
            logger.error("UnifiedLogger error in write_event: %s", e)

    def get_recent_events(self, limit=50):
        with _log_lock:
            events = list(_RECENT_EVENTS)
        return events[-limit:]


# Global singleton instance
unified_logger = UnifiedLogger()
atexit.register(unified_logger.close)


def log_event(event_dict):
    """Public API to log an arbitrary structured event."""
    unified_logger.write_event(event_dict)


def log_ics_request(
    session_id=None,
    src_ip=None,
    src_port=None,
    dst_ip=None,
    dst_port=None,
    protocol="modbus",
    unit_id=1,
    function_code=None,
    function_name=None,
    request_type="READ",
    register_address=None,
    register_count=None,
    raw_pdu_hex=None,
    response_pdu_hex=None,
    s7_db=None,
    s7_offset=None,
    s7_data_type=None,
    outcome=None,
    write_accepted=None,
    plant_state=None,
    extra=None,
):
    """Log an ICS protocol request/response (Modbus FC1/FC4/FC5 or S7 Read/Write Var)."""
    try:
        source = None
        if src_ip is not None or src_port is not None:
            source = {"ip": src_ip, "port": src_port}

        destination = None
        if dst_ip is not None or dst_port is not None:
            destination = {"ip": dst_ip, "port": dst_port}

        if outcome is None:
            outcome = "failure" if str(request_type).upper() == "ERROR" else "success"
        if write_accepted is None and str(request_type).upper() in {"WRITE", "ERROR"}:
            write_accepted = (
                str(request_type).upper() == "WRITE" and outcome == "success"
            )
        event = {
            "@timestamp": format_timestamp(),
            "session_id": str(session_id) if session_id else None,
            "event_type": "ics_request",
            "outcome": outcome,
            "source": source,
            "destination": destination,
            "network": {"protocol": protocol, "transport": "tcp"},
            "ics": {
                "unit_id": unit_id,
                "function_code": function_code,
                "function_name": function_name,
                "request_type": request_type,
                "write_accepted": write_accepted,
                "register_address": register_address,
                "register_count": register_count,
                "raw_pdu_hex": raw_pdu_hex,
                "response_pdu_hex": response_pdu_hex,
            },
            "plant_state": plant_state or get_plant_state_snapshot(),
        }
        if s7_db is not None or s7_offset is not None or s7_data_type is not None:
            event["ics"]["s7_db"] = s7_db
            event["ics"]["s7_offset"] = s7_offset
            event["ics"]["s7_data_type"] = s7_data_type

        if extra and isinstance(extra, dict):
            event.update(extra)

        unified_logger.write_event(event)
    except Exception as e:
        logger.error("Failed to log ics_request: %s", e)


def log_hacker_action(
    session_id=None,
    src_ip=None,
    src_port=None,
    dst_ip=None,
    dst_port=None,
    protocol="modbus",
    target=None,
    old_value=None,
    new_value=None,
    details=None,
    plant_state=None,
    extra=None,
):
    """Log an attacker state-modifying action (pump override, sensor spoofing)."""
    try:
        source = None
        if src_ip is not None or src_port is not None:
            source = {"ip": src_ip, "port": src_port}

        destination = None
        if dst_ip is not None or dst_port is not None:
            destination = {"ip": dst_ip, "port": dst_port}

        event = {
            "@timestamp": format_timestamp(),
            "session_id": str(session_id) if session_id else None,
            "event_type": "hacker_action",
            "outcome": "success",
            "source": source,
            "destination": destination,
            "network": {"protocol": protocol, "transport": "tcp"},
            "action": {
                "target": target,
                "old_value": old_value,
                "new_value": new_value,
                "details": details,
            },
            "plant_state": plant_state or get_plant_state_snapshot(),
        }
        if extra and isinstance(extra, dict):
            event.update(extra)

        unified_logger.write_event(event)
    except Exception as e:
        logger.error("Failed to log hacker_action: %s", e)


def log_plant_state_change(
    session_id=None,
    plant_state=None,
    details=None,
    action=None,
    source=None,
    network=None,
    extra=None,
):
    """Log a physical plant state transition."""
    try:
        event = {
            "@timestamp": format_timestamp(),
            "session_id": str(session_id) if session_id else None,
            "event_type": "plant_state_change",
            "outcome": "success",
            "plant_state": plant_state or get_plant_state_snapshot(),
            "action": action or {"details": details or "Plant state updated"},
        }
        if source:
            event["source"] = source
        if network:
            event["network"] = network
        if extra and isinstance(extra, dict):
            event.update(extra)

        unified_logger.write_event(event)
    except Exception as e:
        logger.error("Failed to log plant_state_change: %s", e)


def log_plant_observation(
    plant_state=None, reason="interval", sequence=None, interval_seconds=None
):
    """Record a low-rate plant snapshot independent of attacker requests."""
    try:
        event = {
            "@timestamp": format_timestamp(),
            "event_type": "plant_observation",
            "outcome": "success",
            "network": {"protocol": "physics_engine"},
            "plant_state": plant_state or get_plant_state_snapshot(),
            "plant_observation": {
                "reason": reason,
                "sequence": sequence,
                "interval_seconds": interval_seconds,
            },
        }
        unified_logger.write_event(event)
    except Exception as e:
        logger.error("Failed to log plant_observation: %s", e)


def log_ai_telemetry(
    session_id=None,
    src_ip=None,
    src_port=None,
    model=None,
    base_url=None,
    latency_ms=None,
    prompt_tokens=None,
    completion_tokens=None,
    total_tokens=None,
    engineer_comment=None,
    jitter_delta=None,
    status="success",
    error_message=None,
    plant_state=None,
    extra=None,
):
    """Log an AI inference execution event with latency, token counts, and telemetry."""
    try:
        source = None
        if src_ip is not None or src_port is not None:
            source = {"ip": src_ip, "port": src_port}

        event = {
            "@timestamp": format_timestamp(),
            "session_id": str(session_id) if session_id else None,
            "event_type": "ai_telemetry",
            "outcome": "success" if status == "success" else "failure",
            "source": source,
            "network": {"protocol": "ai_engine"},
            "ai": {
                "model": model,
                "base_url": base_url or "https://api.openai.com/v1",
                "latency_ms": latency_ms,
                "prompt_tokens": prompt_tokens,
                "completion_tokens": completion_tokens,
                "total_tokens": total_tokens,
                "engineer_comment": engineer_comment,
                "jitter_delta": jitter_delta,
                "status": status,
            },
            "plant_state": plant_state or get_plant_state_snapshot(),
        }
        if error_message:
            event["ai"]["error_message"] = error_message
        if extra and isinstance(extra, dict):
            event.update(extra)

        unified_logger.write_event(event)
    except Exception as e:
        logger.error("Failed to log ai_telemetry: %s", e)


def log_cache_telemetry(
    session_id=None,
    src_ip=None,
    src_port=None,
    protocol="modbus",
    outcome="hit",
    cache_age_ms=None,
    cooldown_ms=None,
    ai_available=None,
    ai_in_flight=None,
    refresh_triggered=False,
    plant_state=None,
    extra=None,
):
    """Log a cache lookup on the attacker read path.

    outcome: "hit" (served from cache, no refresh) or "miss" (cooldown elapsed,
    a background AI refresh was triggered). This proves the dual-tier design:
    protocol responses never wait for the AI.
    """
    try:
        source = None
        if src_ip is not None or src_port is not None:
            source = {"ip": src_ip, "port": src_port}

        event = {
            "@timestamp": format_timestamp(),
            "session_id": str(session_id) if session_id else None,
            "event_type": "cache_telemetry",
            "outcome": "success",
            "source": source,
            "network": {"protocol": protocol, "transport": "tcp"},
            "cache": {
                "result": outcome,
                "cache_age_ms": cache_age_ms,
                "cooldown_ms": cooldown_ms,
                "ai_available": ai_available,
                "ai_in_flight": ai_in_flight,
                "refresh_triggered": bool(refresh_triggered),
            },
            "plant_state": plant_state or get_plant_state_snapshot(),
        }
        if extra and isinstance(extra, dict):
            event.update(extra)

        unified_logger.write_event(event)
    except Exception as e:
        logger.error("Failed to log cache_telemetry: %s", e)


def log_session_summary(
    session_id=None,
    src_ip=None,
    src_port=None,
    dst_ip=None,
    dst_port=None,
    protocol="modbus",
    summary_text=None,
    reason="session_closed",
    duration_sec=None,
    action_count=None,
    read_count=None,
    write_count=None,
    protocols=None,
    model=None,
    status="success",
    error_message=None,
    plant_state=None,
    extra=None,
):
    """Log an AI-authored session summary for the SOC/blue team.

    Emitted once when an attacker session closes (or periodically for unusually
    long sessions). Gives analysts a plain-language recap instead of raw logs.
    """
    try:
        source = None
        if src_ip is not None or src_port is not None:
            source = {"ip": src_ip, "port": src_port}
        destination = None
        if dst_ip is not None or dst_port is not None:
            destination = {"ip": dst_ip, "port": dst_port}

        event = {
            "@timestamp": format_timestamp(),
            "session_id": str(session_id) if session_id else None,
            "event_type": "session_summary",
            "outcome": "success" if status == "success" else "failure",
            "source": source,
            "destination": destination,
            "network": {"protocol": protocol, "transport": "tcp"},
            "summary": {
                "text": summary_text,
                "reason": reason,
                "duration_sec": duration_sec,
                "action_count": action_count,
                "read_count": read_count,
                "write_count": write_count,
                "protocols": protocols or [],
                "model": model,
                "status": status,
            },
            "plant_state": plant_state or get_plant_state_snapshot(),
        }
        if error_message:
            event["summary"]["error_message"] = error_message
        if extra and isinstance(extra, dict):
            event.update(extra)

        unified_logger.write_event(event)
    except Exception as e:
        logger.error("Failed to log session_summary: %s", e)
