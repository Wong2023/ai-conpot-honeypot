# AiConpot Unified Logging Schema Specification

## 1. Overview

AiConpot generates structured, correlated JSON event records formatted as Newline Delimited JSON (NDJSON). The logging engine (`conpot/core/unified_logger.py`) correlates the full attack chain across network connection, ICS protocol request, PLC register/coil tampering, thermodynamic plant state evolution, and AI simulation telemetry.

Log records are written to `/data/conpot_events.json` (shared volume), ingested by Logstash, and mapped to the Elastic Common Schema (ECS) in Elasticsearch (`conpot-events-*`).

---

## 2. Event Types & Taxonomy

All events belong to one of seven core taxonomies defined by the `event_type` field. Every event also carries a top-level `outcome` field (`success` / `failure`).

| `event_type` | Description | Emitted By |
| :--- | :--- | :--- |
| **`ics_request`** | Inbound ICS protocol request/response (Modbus FC1/4/5 or Siemens S7comm Read/Write Var). | `slave.py`, `s7.py`, `unified_logger.py` |
| **`hacker_action`** | Attacker state tampering event (pump override, sensor spoofing, coil modification). | `ai_honeypot.py` |
| **`plant_state_change`**| State record associated with an attacker pump or sensor write. It is not emitted on every physics tick. | `ai_honeypot.py` |
| **`plant_observation`** | Plant snapshot after the first physics tick, at alarm transitions, and every 30 seconds by default. No attacker source is implied. | `ai_honeypot.py` |
| **`ai_telemetry`** | LLM inference metrics, response latency, token consumption, and engineer comments. | `ai_honeypot.py` |
| **`cache_telemetry`** | Cache hit/miss on the attacker read path: cache age, cooldown, AI availability, in-flight status, whether a refresh was triggered. Proves protocol responses never wait for the AI. | `ai_honeypot.py` |
| **`session_summary`** | AI-authored plain-English recap of an attacker session for the SOC/blue team, emitted once on session close (deterministic fallback if the AI is unavailable). | `ai_honeypot.py`, `slave.py`, `s7_server.py` |

---

## 3. Schema Data Dictionary

### 3.1 Root Metadata Fields
| Field Name | Type | Description | Example |
| :--- | :--- | :--- | :--- |
| `@timestamp` | `date` (ISO8601) | UTC timestamp with millisecond/microsecond precision ending in `Z`. | `"2026-08-21T18:30:15.123456Z"` |
| `session_id` | `keyword` | Unique correlation identifier for the attacker connection/session. | `"modbus-sess-9f8a2b"` |
| `event_type` | `keyword` | Taxonomy type of the event record (`ics_request`, `hacker_action`, etc.). | `"hacker_action"` |

### 3.2 Network & ECS Fields (`source.*`, `destination.*`, `network.*`)
| Field Name | Type | Description | Example |
| :--- | :--- | :--- | :--- |
| `source.ip` | `ip` | Remote attacker IP address. | `"198.51.100.44"` |
| `source.port` | `integer` | Remote attacker TCP/UDP source port. | `49812` |
| `source.geo.location` | `geo_point` | Latitude and longitude enriched by Logstash GeoIP. | `{"lat": 37.751, "lon": -122.42}` |
| `source.geo.country_name`| `keyword` | Country name enriched by Logstash GeoIP. | `"United States"` |
| `source.as.number` | `long` | Public source IP autonomous-system number, when the GeoIP ASN database has a match. | `64500` |
| `source.as.organization.name` | `keyword` | Public source IP network/provider name, when available. | `"Example Network"` |
| `destination.ip` | `ip` | Honeypot internal / interface IP address. | `"172.20.0.5"` |
| `destination.port` | `integer` | Target decoy service port (`5020`, `102`, `161`, etc.). | `5020` |
| `network.protocol` | `keyword` | Application-layer protocol (`modbus`, `s7comm`, `ai_engine`, `snmp`). | `"modbus"` |
| `network.transport` | `keyword` | Transport layer protocol (`tcp`, `udp`). | `"tcp"` |

### 3.3 ICS Protocol Fields (`ics.*`)
| Field Name | Type | Description | Example |
| :--- | :--- | :--- | :--- |
| `ics.unit_id` | `integer` | Modbus Slave Unit ID (1-247). | `1` |
| `ics.function_code` | `integer` | Modbus Function Code (1, 4, 5, 6, 16) or S7comm PDU type. | `5` |
| `ics.function_name` | `keyword` | Human-readable function name (`WRITE_SINGLE_COIL`, `READ_VAR`). | `"WRITE_SINGLE_COIL"` |
| `ics.request_type` | `keyword` | High-level request intent (`READ`, `WRITE`, `DIAGNOSTIC`). | `"WRITE"` |
| `ics.write_accepted` | `boolean` | `true` for a successful protocol write response, `false` for a rejected write; absent/null on reads. Acceptance does not prove a plant value changed. | `true` |
| `ics.register_address` | `integer` | Target register or coil address (e.g. `30001`, `1`). | `1` |
| `ics.register_count` | `integer` | Number of registers/coils requested. | `1` |
| `ics.coil_value` | `boolean` | Boolean state for coil write operations (`true`=ON, `false`=OFF). | `true` |
| `ics.raw_pdu_hex` | `keyword` | Hexadecimal representation of incoming PDU request. | `"01050000ff00"` |
| `ics.response_pdu_hex` | `keyword` | Hexadecimal representation of honeypot response PDU. | `"01050000ff00"` |
| `ics.s7_db` | `integer` | Siemens S7 Data Block number (e.g. `1` for DB1). | `1` |
| `ics.s7_offset` | `integer` | Byte offset within the S7 Data Block (`0`, `4`, `8`, `12`). | `12` |
| `ics.s7_data_type` | `keyword` | S7 data type (`REAL`, `BOOL`, `BYTE`, `REAL_ARRAY`). | `"BOOL"` |

### 3.4 Action Details (`action.*`)
| Field Name | Type | Description | Example |
| :--- | :--- | :--- | :--- |
| `action.target` | `keyword` | Human-readable name of manipulated target component. | `"Cooling Pump (Coil 1)"` |
| `action.old_value` | `keyword` / `float` | Previous state value before modification. | `0` |
| `action.new_value` | `keyword` / `float` | New state value after attacker modification. | `1` |
| `action.details` | `text` | Detailed contextual description of the action. | `"Pump coil 1 set to 1. AI reaction queued."` |

### 3.5 Plant State Snapshot Fields (`plant_state.*`)
| Field Name | Type | Description | Example |
| :--- | :--- | :--- | :--- |
| `plant_state.temperature` | `float` | Boiler temperature in degrees Celsius (20.0 - 95.0°C). | `72.4` |
| `plant_state.pressure` | `float` | Steam pressure in bar ($P = T \times 0.04$). | `2.90` |
| `plant_state.water_level` | `float` | Boiler water reservoir level percentage (0.0 - 100.0%). | `68.5` |
| `plant_state.cooling_pump` | `integer` / `boolean`| Status of cooling pump (1=ON, 0=OFF). | `1` |
| `plant_state.feed_pump` | `integer` / `boolean`| Status of water feed pump (1=ON, 0=OFF). | `0` |
| `plant_state.alarm_state` | `keyword` | Overall alarm status (`NORMAL`, `ALARM`). | `"NORMAL"` |
| `plant_state.active_alarms`| `keyword[]` | List of active threshold alarms. | `["HIGH BOILER TEMPERATURE"]` |

`plant_observation.reason` is `startup`, `interval`, or `alarm_transition`.
`plant_observation.sequence` counts observations since process start and
`plant_observation.interval_seconds` records the configured periodic cadence.
The physics loop still runs every two seconds; these records are lower-rate
monitoring samples, not a complete tick-by-tick history. Set
`CONPOT_PLANT_TELEMETRY_INTERVAL=0` to disable periodic samples while retaining
startup and alarm-transition records.

### 3.6 AI Engine Telemetry Fields (`ai.*`)
| Field Name | Type | Description | Example |
| :--- | :--- | :--- | :--- |
| `ai.invoked` | `boolean` | Flag indicating if LLM inference was executed. | `true` |
| `ai.status` | `keyword` | Inference execution status (`success`, `error`, `throttled`). | `"success"` |
| `ai.model` | `keyword` | Model identifier used for simulation. | `"gpt-4o-mini"` |
| `ai.base_url` | `keyword` | API endpoint used (sanitized; excludes sensitive paths). | `"https://api.openai.com/v1"` |
| `ai.latency_ms` | `float` | LLM API request execution latency in milliseconds. | `642.8` |
| `ai.prompt_tokens` | `integer` | Token count consumed by prompt input. | `210` |
| `ai.completion_tokens` | `integer` | Token count generated by model response. | `45` |
| `ai.total_tokens` | `integer` | Total tokens consumed. | `255` |
| `ai.engineer_comment` | `text` | Natural language explanation generated by AI plant engineer. | `"Cooling pump engaged. Temp decreasing."` |
| `ai.jitter_delta` | `object` | Subtle physical noise added to analog readings. | `{"30001": -0.1, "30002": -0.01}` |
| `ai.error_message` | `text` | Error details if inference failed. | `null` |

The NDJSON journal retains `ai.jitter_delta` as a per-sensor object. Before
indexing, Logstash maps its values to the existing numeric Elasticsearch fields:

| Journal value | Elasticsearch field |
| :--- | :--- |
| `ai.jitter_delta.30001` | `ai.temperature_delta` |
| `ai.jitter_delta.30002` | `ai.pressure_delta` |
| `ai.jitter_delta.30003` | `ai.water_level_delta` |

The object is then removed from the indexed event so existing indices that
mapped legacy `ai.jitter_delta` values as floats can accept current telemetry.
Legacy scalar events keep their original field. The raw journal is unchanged.

---

## 4. Concrete JSON Event Examples

### Example 1: Inbound Modbus FC4 Read Request (`ics_request`)
```json
{
  "@timestamp": "2026-08-21T18:45:01.120000Z",
  "session_id": "sess-modbus-a1b2c3d4",
  "event_type": "ics_request",
  "source": {
    "ip": "198.51.100.44",
    "port": 49812
  },
  "destination": {
    "ip": "172.20.0.5",
    "port": 5020
  },
  "network": {
    "protocol": "modbus",
    "transport": "tcp"
  },
  "ics": {
    "unit_id": 1,
    "function_code": 4,
    "function_name": "READ_INPUT_REGISTERS",
    "request_type": "READ",
    "register_address": 30001,
    "register_count": 3,
    "raw_pdu_hex": "010475310003",
    "response_pdu_hex": "010406004800030044"
  },
  "plant_state": {
    "temperature": 72.0,
    "pressure": 2.88,
    "water_level": 68.0,
    "cooling_pump": 0,
    "feed_pump": 0,
    "alarm_state": "NORMAL",
    "active_alarms": []
  }
}
```

### Example 2: Attacker Coil Sabotage Action (`hacker_action`)
```json
{
  "@timestamp": "2026-08-21T18:45:05.340000Z",
  "session_id": "sess-modbus-a1b2c3d4",
  "event_type": "hacker_action",
  "source": {
    "ip": "198.51.100.44",
    "port": 49812
  },
  "destination": {
    "ip": "172.20.0.5",
    "port": 5020
  },
  "network": {
    "protocol": "modbus",
    "transport": "tcp"
  },
  "action": {
    "target": "Cooling Pump (Coil 1)",
    "old_value": 0,
    "new_value": 1,
    "details": "Pump coil 1 set to 1. AI reaction queued."
  },
  "plant_state": {
    "temperature": 72.0,
    "pressure": 2.88,
    "water_level": 68.0,
    "cooling_pump": 1,
    "feed_pump": 0,
    "alarm_state": "NORMAL",
    "active_alarms": []
  }
}
```

### Example 3: S7comm Sensor Tampering (`hacker_action`)
```json
{
  "@timestamp": "2026-08-21T18:46:12.780000Z",
  "session_id": "sess-s7-8899aabb",
  "event_type": "hacker_action",
  "source": {
    "ip": "203.0.113.88",
    "port": 55120
  },
  "destination": {
    "ip": "172.20.0.5",
    "port": 102
  },
  "network": {
    "protocol": "s7comm",
    "transport": "tcp"
  },
  "action": {
    "target": "Boiler Sensor 30001 (DB1.DBD0)",
    "old_value": 72.0,
    "new_value": 88.5,
    "details": "S7 write: sensor 30001 forced to 88.50"
  },
  "plant_state": {
    "temperature": 88.5,
    "pressure": 2.88,
    "water_level": 68.0,
    "cooling_pump": 1,
    "feed_pump": 0,
    "alarm_state": "ALARM",
    "active_alarms": ["HIGH BOILER TEMPERATURE"]
  }
}
```

### Example 4: AI Telemetry & Inference Record (`ai_telemetry`)
```json
{
  "@timestamp": "2026-08-21T18:46:14.250000Z",
  "session_id": "sess-s7-8899aabb",
  "event_type": "ai_telemetry",
  "source": {
    "ip": "203.0.113.88",
    "port": 55120
  },
  "network": {
    "protocol": "ai_engine"
  },
  "ai": {
    "model": "gpt-4o-mini",
    "base_url": "https://api.openai.com/v1",
    "latency_ms": 642.8,
    "prompt_tokens": 210,
    "completion_tokens": 45,
    "total_tokens": 255,
    "engineer_comment": "Boiler cooling loop active; temperature dropping at 0.8 degC/min.",
    "jitter_delta": {
      "30001": -0.2,
      "30002": -0.008,
      "30003": 0.0
    },
    "status": "success"
  },
  "plant_state": {
    "temperature": 87.7,
    "pressure": 3.51,
    "water_level": 67.9,
    "cooling_pump": 1,
    "feed_pump": 0,
    "alarm_state": "ALARM",
    "active_alarms": ["HIGH BOILER TEMPERATURE", "HIGH STEAM PRESSURE"]
  }
}
```

---

## 5. Secrets Redaction Guarantee

The logger implements multi-layer regex-based and token-pattern sanitization. API keys (e.g. `sk-...`), bearer tokens, and passwords are unconditionally scrubbed before serialization to disk, preventing any credential leakage in logs or ELK indices.
