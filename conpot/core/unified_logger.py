"""
Unified Structured Event Logger for AiConpot.
Captures correlated event records for Modbus TCP, Siemens S7comm,
plant physics state changes, hacker actions, and AI telemetry in NDJSON format.
"""

import os
import sys
import json
import time
import threading
import logging
import re
import uuid
from datetime import datetime, timezone
from collections import deque

logger = logging.getLogger(__name__)

# Primary path in Docker container: /data/conpot_events.json
# Fallback for host/Windows execution: ./data/conpot_events.json
DEFAULT_LOG_PATH = os.environ.get("CONPOT_EVENTS_LOG_PATH") or "/data/conpot_events.json"
FALLBACK_LOG_PATH = os.path.abspath(
    os.path.join(os.path.dirname(__file__), "..", "..", "data", "conpot_events.json")
)

# Lock for thread-safe file operations
_log_lock = threading.Lock()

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
            logger.warning("Could not create fallback log dir %s: %s", FALLBACK_LOG_PATH, e)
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
            from conpot.protocols.modbus.ai_honeypot import load_permanent_state
            raw_state = load_permanent_state()
        except Exception:
            raw_state = {}

    if "temperature" in raw_state:
        # Callers that already captured a process snapshot should not lose its
        # values by treating it as the persisted register-shaped state.
        temp = float(raw_state.get("temperature", 24.5))
        pressure = float(raw_state.get("pressure", 1.0))
        water_level = float(raw_state.get("water_level", 75.0))
        # SOC/SIEM ingestion expects strict JSON booleans for pump and alarm state
        # (Logstash + Elasticsearch mappings type these as boolean). The
        # human-readable alarm_state string is kept for the HMI dashboard.
        cooling_pump = bool(int(raw_state.get("cooling_pump", 0)))
        feed_pump = bool(int(raw_state.get("feed_pump", 0)))
    else:
        analog = raw_state.get("analog_inputs", {})
        coils = raw_state.get("coils", {})
        temp = float(analog.get("30001", 24.5))
        pressure = float(analog.get("30002", 1.0))
        water_level = float(analog.get("30003", 75.0))
        cooling_pump = bool(int(coils.get("1", 0)))
        feed_pump = bool(int(coils.get("2", 0)))

    alarm_info = compute_alarm_state(temp, pressure, water_level)
    physics_residual = round(pressure - (temp * 0.04), 4)

    return {
        "temperature": temp,
        "pressure": pressure,
        "water_level": water_level,
        "cooling_pump": cooling_pump,
        "feed_pump": feed_pump,
        "alarm_state": alarm_info["status"],
        "alarm_active": alarm_info["is_alarm"],
        "active_alarms": alarm_info["active_alarms"],
        "physics_residual": physics_residual,
    }


class UnifiedLogger:
    def __init__(self):
        self._target_path = None

    def get_log_path(self):
        if not self._target_path:
            self._target_path = resolve_log_path()
        return self._target_path

    def write_event(self, event_dict):
        """Thread-safe write of a single event dictionary to NDJSON file."""
        try:
            if "@timestamp" not in event_dict:
                event_dict["@timestamp"] = format_timestamp()

            plant_state = event_dict.get("plant_state")
            if isinstance(plant_state, dict):
                event_dict["plant_state"] = get_plant_state_snapshot(plant_state)

            event = event_dict.get("event")
            if not isinstance(event, dict):
                event = {}
                event_dict["event"] = event
            event.setdefault("id", str(uuid.uuid4()))
            event.setdefault("created", event_dict["@timestamp"])
            event_dict.setdefault("ecs", {"version": "8.17.0"})

            session_id = event_dict.get("session_id")
            if session_id and not event_dict.get("session"):
                event_dict["session"] = {"id": str(session_id)}

            clean_event = sanitize_data(event_dict)
            line = json.dumps(clean_event, ensure_ascii=False)

            with _log_lock:
                _RECENT_EVENTS.append(clean_event)
                target = self.get_log_path()
                try:
                    with open(target, "a", encoding="utf-8") as f:
                        f.write(line + "\n")
                except (OSError, IOError) as write_err:
                    # If target failed, try fallback
                    fallback = FALLBACK_LOG_PATH
                    if target != fallback:
                        self._target_path = fallback
                        os.makedirs(os.path.dirname(fallback), exist_ok=True)
                        with open(fallback, "a", encoding="utf-8") as f:
                            f.write(line + "\n")
                    else:
                        logger.error("UnifiedLogger write failed: %s", write_err)
            return clean_event
        except Exception as e:
            logger.error("UnifiedLogger error in write_event: %s", e)
            return None

    def get_recent_events(self, limit=50):
        with _log_lock:
            events = list(_RECENT_EVENTS)
        return events[-limit:]


# Global singleton instance
unified_logger = UnifiedLogger()


def log_event(event_dict):
    """Public API to log an arbitrary structured event."""
    return unified_logger.write_event(event_dict)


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
    exception_code=None,
    address_valid=None,
    write_accepted=None,
    target_type=None,
    target_name=None,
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

        is_error = request_type == "ERROR" or bool(
            isinstance(extra, dict) and extra.get("is_error")
        )
        normalized_outcome = outcome or ("failure" if is_error else "success")
        normalized_type = (
            "error"
            if is_error
            else "change" if request_type == "WRITE" else "access"
        )
        if exception_code is None and isinstance(extra, dict):
            exception_code = extra.get("exception_code", extra.get("s7_return_code"))
        if address_valid is None:
            address_valid = not is_error
        if write_accepted is None and request_type in {"WRITE", "ERROR"}:
            write_accepted = request_type == "WRITE" and not is_error
        if target_type is None:
            if protocol == "s7comm":
                target_type = "data_block"
            elif function_code in {1, 5, 15}:
                target_type = "coil"
            elif register_address is not None:
                target_type = "register"
        if target_name is None and register_address is not None:
            target_name = (
                f"DB{s7_db}.offset.{s7_offset}"
                if protocol == "s7comm" and s7_db is not None
                else str(register_address)
            )

        event = {
            "@timestamp": format_timestamp(),
            "session_id": str(session_id) if session_id else None,
            "event_type": "ics_request",
            "outcome": normalized_outcome,
            "event": {
                "kind": "event",
                "category": ["network"],
                "type": [normalized_type],
                "action": (function_name or request_type or "ics_request").lower(),
                "outcome": normalized_outcome,
                "dataset": "aiconpot.ics",
                "module": "conpot",
            },
            "source": source,
            "destination": destination,
            "network": {"protocol": protocol, "transport": "tcp"},
            "ics": {
                "unit_id": unit_id,
                "function_code": function_code,
                "function_name": function_name,
                "request_type": request_type,
                "register_address": register_address,
                "register_count": register_count,
                "raw_pdu_hex": raw_pdu_hex,
                "response_pdu_hex": response_pdu_hex,
                "exception_code": exception_code,
                "address_valid": bool(address_valid),
                "write_accepted": write_accepted,
                "target_type": target_type,
                "target_name": target_name,
            },
            "plant_state": plant_state or get_plant_state_snapshot(),
        }
        if s7_db is not None or s7_offset is not None or s7_data_type is not None:
            event["ics"]["s7_db"] = s7_db
            event["ics"]["s7_offset"] = s7_offset
            event["ics"]["s7_data_type"] = s7_data_type

        if extra and isinstance(extra, dict):
            event.update(extra)

        return unified_logger.write_event(event)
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
    """Log an attacker actuator or sensor write."""
    try:
        source = None
        if src_ip is not None or src_port is not None:
            source = {"ip": src_ip, "port": src_port}

        destination = None
        if dst_ip is not None or dst_port is not None:
            destination = {"ip": dst_ip, "port": dst_port}

        numeric_delta = None
        try:
            numeric_delta = round(float(new_value) - float(old_value), 6)
        except (TypeError, ValueError):
            pass

        event = {
            "@timestamp": format_timestamp(),
            "session_id": str(session_id) if session_id else None,
            "event_type": "hacker_action",
            "outcome": "success",
            "event": {
                "kind": "event",
                "category": ["network", "process"],
                "type": ["change"],
                "action": "ics_write",
                "outcome": "success",
                "dataset": "aiconpot.ics",
                "module": "conpot",
            },
            "source": source,
            "destination": destination,
            "network": {"protocol": protocol, "transport": "tcp"},
            "action": {
                "target": target,
                "old_value": old_value,
                "new_value": new_value,
                "old_value_number": old_value if isinstance(old_value, (int, float)) else None,
                "new_value_number": new_value if isinstance(new_value, (int, float)) else None,
                "delta": numeric_delta,
                "details": details,
            },
            "plant_state": plant_state or get_plant_state_snapshot(),
        }
        if extra and isinstance(extra, dict):
            event.update(extra)

        return unified_logger.write_event(event)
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
            "event": {
                "kind": "event",
                "category": ["process"],
                "type": ["change"],
                "action": "plant_state_change",
                "outcome": "success",
                "dataset": "aiconpot.ics",
                "module": "conpot",
            },
            "plant_state": plant_state or get_plant_state_snapshot(),
            "action": action or {"details": details or "Plant state updated"},
        }
        if source:
            event["source"] = source
        if network:
            event["network"] = network
        if extra and isinstance(extra, dict):
            event.update(extra)

        return unified_logger.write_event(event)
    except Exception as e:
        logger.error("Failed to log plant_state_change: %s", e)


def log_ai_telemetry(
    session_id=None,
    src_ip=None,
    src_port=None,
    model=None,
    base_url=None,
    latency_ms=0.0,
    prompt_tokens=0,
    completion_tokens=0,
    total_tokens=0,
    engineer_comment=None,
    jitter_delta=0.0,
    status="success",
    error_message=None,
    plant_state=None,
    extra=None,
):
    """Log an async AI inference reaction."""
    try:
        source = None
        if src_ip is not None or src_port is not None:
            source = {"ip": src_ip, "port": src_port}

        event = {
            "@timestamp": format_timestamp(),
            "session_id": str(session_id) if session_id else None,
            "event_type": "ai_telemetry",
            "outcome": "success" if status == "success" else "failure",
            "event": {
                "kind": "metric",
                "category": ["configuration"],
                "type": ["info" if status == "success" else "error"],
                "action": "ai_refresh",
                "outcome": "success" if status == "success" else "failure",
                "dataset": "aiconpot.telemetry",
                "module": "conpot",
            },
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

        return unified_logger.write_event(event)
    except Exception as e:
        logger.error("Failed to log ai_telemetry: %s", e)


def log_cache_telemetry(
    session_id=None,
    src_ip=None,
    src_port=None,
    dst_ip=None,
    dst_port=None,
    protocol="modbus",
    outcome="hit",
    age_ms=None,
    cache_age_ms=None,
    cooldown_ms=None,
    refresh_triggered=False,
    ai_available=False,
    ai_in_flight=False,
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

        destination = None
        if dst_ip is not None or dst_port is not None:
            destination = {"ip": dst_ip, "port": dst_port}

        effective_age_ms = cache_age_ms if cache_age_ms is not None else age_ms

        event = {
            "@timestamp": format_timestamp(),
            "session_id": str(session_id) if session_id else None,
            "event_type": "cache_telemetry",
            "outcome": "success",
            "event": {
                "kind": "metric",
                "category": ["configuration"],
                "type": ["info"],
                "action": "cache_lookup",
                "outcome": "success",
                "dataset": "aiconpot.telemetry",
                "module": "conpot",
            },
            "source": source,
            "destination": destination,
            "network": {"protocol": protocol, "transport": "tcp"},
            "cache": {
                "name": "plant_state",
                "outcome": outcome,
                "result": outcome,
                "age_ms": effective_age_ms,
                "cache_age_ms": effective_age_ms,
                "cooldown_ms": cooldown_ms,
                "refresh_triggered": bool(refresh_triggered),
                "ai_available": bool(ai_available),
                "ai_in_flight": bool(ai_in_flight),
            },
            "plant_state": plant_state or get_plant_state_snapshot(),
        }
        if extra and isinstance(extra, dict):
            event.update(extra)

        return unified_logger.write_event(event)
    except Exception as e:
        logger.error("Failed to log cache_telemetry: %s", e)


def log_plant_observation(
    plant_state=None,
    reason="interval",
    sequence=None,
    interval_seconds=None,
    last_action=None,
    extra=None,
):
    """Log a low-rate plant metric and alarm-transition observation."""
    try:
        event = {
            "@timestamp": format_timestamp(),
            "event_type": "plant_observation",
            "outcome": "success",
            "event": {
                "kind": "metric",
                "category": ["process"],
                "type": ["info"],
                "action": "plant_observation",
                "outcome": "success",
                "dataset": "aiconpot.telemetry",
                "module": "conpot",
            },
            "network": {"protocol": "physics_engine"},
            "plant_state": plant_state or get_plant_state_snapshot(),
            "plant_observation": {
                "reason": reason,
                "sequence": sequence,
                "interval_seconds": interval_seconds,
                "last_action": last_action,
            },
        }
        if extra and isinstance(extra, dict):
            event.update(extra)
        return unified_logger.write_event(event)
    except Exception as e:
        logger.error("Failed to log plant_observation: %s", e)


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
