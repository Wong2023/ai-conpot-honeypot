# Conpot Suite Security Logging Schema

## 1. Overview

The suite ingests two newline-delimited JSON security streams. AiConpot's
`unified_logger.py` correlates network connections, ICS requests, PLC
tampering, physical process changes, and AI/cache telemetry. Stock Conpot's
native JSON logger records sessions, protocols, lifecycle events, and raw
request/response evidence without changing its upstream protocol code.

AiConpot writes `/data/conpot_events.json`; the baseline writes
`/data/original_conpot.json`. Logstash normalizes both into the ECS-oriented
`logs-conpot.security-default` data stream and identifies them with
`deployment.variant = ai | original`. Controlled thesis summaries use the
separate `metrics-conpot.benchmark-default` summary and `metrics-conpot.benchmark_samples-default` request-sample contracts documented in `BENCHMARKING.md`. Legacy index patterns remain readable in Kibana during migration.

---

## 2. Event Types & Taxonomy

AiConpot events belong to six core taxonomies defined by `event_type`:

| `event_type` | Description | Emitted By |
| :--- | :--- | :--- |
| **`ics_request`** | Inbound ICS protocol request/response (Modbus FC1/4/5 or Siemens S7comm Read/Write Var). | `slave.py`, `s7.py`, `unified_logger.py` |
| **`hacker_action`** | Attacker state tampering event (pump override, sensor spoofing, coil modification). | `ai_honeypot.py` |
| **`plant_state_change`**| Physical plant transition associated with an attacker pump/sensor write. The idle two-second physics loop does not emit one event per tick. | `ai_honeypot.py` |
| **`ai_telemetry`** | LLM inference metrics, response latency, token consumption, and engineer comments. | `ai_honeypot.py` |
| **`cache_telemetry`** | Cached plant-state read classified as a fresh hit or stale miss, including refresh status. | `ai_honeypot.py` |
| **`plant_observation`** | Low-rate 30-second process snapshot plus startup/alarm-transition observations. | `ai_honeypot.py` |

Original Conpot retains native names such as `NEW_CONNECTION`,
`CONNECTION_LOST`, and protocol-specific SNMP actions. Logstash assigns
`protocol_interaction` when a stock record contains request data without a
native event type, and `session_event` for any remaining untyped record.

---

## 3. Schema Data Dictionary

### 3.1 Root Metadata Fields
| Field Name | Type | Description | Example |
| :--- | :--- | :--- | :--- |
| `@timestamp` | `date` (ISO8601) | UTC timestamp with millisecond/microsecond precision ending in `Z`. | `"2026-08-21T18:30:15.123456Z"` |
| `session_id` | `keyword` | Unique correlation identifier for the attacker connection/session. | `"modbus-sess-9f8a2b"` |
| `event_type` | `keyword` | Taxonomy type of the event record (`ics_request`, `hacker_action`, etc.). | `"hacker_action"` |
| `event.id` | `keyword` | UUID assigned at emission for idempotent security writes and cross-event correlation. | `"9e1d..."` |
| `event.kind` / `event.dataset` | `keyword` | ECS classification and routed evidence family (`event`/`metric`, `aiconpot.ics`, `aiconpot.telemetry`). | `"aiconpot.ics"` |
| `event.outcome` | `keyword` | Normalized `success`, `failure`, or `unknown` protocol/operation result. | `"failure"` |
| `event.ingested` / `event.ingest_delay_ms` | `date` / `float` | Logstash arrival time and non-negative ingestion freshness delay. | `84.1` |
| `ecs.version` | `keyword` | ECS compatibility version emitted by the application. | `"8.17.0"` |
| `deployment.variant` | `keyword` | Stream identity: `ai` or `original`. | `"original"` |
| `service.name` | `keyword` | Compose/service identity. | `"conpot-original"` |
| `observer.name` | `keyword` | Sensor name used by SOC filters. | `"aiconpot"` |
| `observer.product` | `keyword` | `AiConpot` or upstream `Conpot`. | `"Conpot"` |
| `event.start` | `date` | Original Conpot session-start time; its `@timestamp` remains ingestion time. | `"2026-08-30T12:00:00Z"` |

### 3.2 Network & ECS Fields (`source.*`, `destination.*`, `network.*`)
| Field Name | Type | Description | Example |
| :--- | :--- | :--- | :--- |
| `source.ip` | `ip` | Remote attacker IP address. | `"198.51.100.44"` |
| `source.port` | `integer` | Remote attacker TCP/UDP source port. | `49812` |
| `source.geo.location` | `geo_point` | Latitude and longitude enriched by Logstash GeoIP. | `{"lat": 37.751, "lon": -122.42}` |
| `source.geo.country_name`| `keyword` | Country name enriched by Logstash GeoIP. | `"United States"` |
| `source.as.number` | `long` | Autonomous-system number from public-IP ASN enrichment. | `13335` |
| `source.as.organization.name` | `keyword` | ASN organization name; absent for private/reserved source addresses. | `"Cloudflare, Inc."` |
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
| `ics.register_address` | `integer` | Target register or coil address (e.g. `30001`, `1`). | `1` |
| `ics.register_count` | `integer` | Number of registers/coils requested. | `1` |
| `ics.coil_value` | `boolean` | Boolean state for coil write operations (`true`=ON, `false`=OFF). | `true` |
| `ics.raw_pdu_hex` | `keyword` | Hexadecimal representation of incoming PDU request. | `"01050000ff00"` |
| `ics.response_pdu_hex` | `keyword` | Hexadecimal representation of honeypot response PDU. | `"01050000ff00"` |
| `ics.s7_db` | `integer` | Siemens S7 Data Block number (e.g. `1` for DB1). | `1` |
| `ics.s7_offset` | `integer` | Byte offset within the S7 Data Block (`0`, `4`, `8`, `12`). | `12` |
| `ics.s7_data_type` | `keyword` | S7 data type (`REAL`, `BOOL`, `BYTE`, `REAL_ARRAY`). | `"BOOL"` |
| `ics.exception_code` / `ics.return_code` | `integer` | Modbus exception or S7 item return code when a request is rejected. | `2` |
| `ics.address_valid` | `boolean` | Whether the addressed PLC/register target was accepted as valid. | `false` |
| `ics.write_accepted` | `boolean` | Whether a protocol write was accepted by the honeypot. | `true` |
| `ics.target_type` / `ics.target_name` | `keyword` | Normalized target classification and name for Modbus/S7 drill-down. | `"data_block"` |

### 3.4 Action Details (`action.*`)
| Field Name | Type | Description | Example |
| :--- | :--- | :--- | :--- |
| `action.target` | `keyword` | Human-readable name of manipulated target component. | `"Cooling Pump (Coil 1)"` |
| `action.old_value` | `keyword` | Previous state serialized for stable mixed-value indexing. | `"0"` |
| `action.new_value` | `keyword` | New state serialized for stable mixed-value indexing. | `"1"` |
| `action.old_value_number` / `action.new_value_number` | `float` | Numeric mirror values when the action is measurable. | `1.0` |
| `action.delta` | `float` | New minus old numeric value, when both values are numeric. | `-0.5` |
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
| `plant_state.alarm_active` | `boolean` | Machine-friendly copy of alarm status. | `true` |
| `plant_state.physics_residual` | `float` | `pressure - temperature × 0.04` in bar; values outside ±0.35 flag coherence drift. | `0.0` |

### 3.6 Plant Observation Fields (`plant_observation.*`)

`plant_observation` is low-volume: it is emitted at startup, at alarm transitions, and every 30 seconds by default. Set `CONPOT_PLANT_TELEMETRY_INTERVAL=0` to disable only the periodic observations.

| Field Name | Type | Description |
| :--- | :--- | :--- |
| `plant_observation.reason` | `keyword` | `startup`, `interval`, or `alarm_transition`. |
| `plant_observation.sequence` | `long` | Monotonic observation count for the running process. |
| `plant_observation.interval_seconds` | `float` | Configured periodic interval. |
| `plant_observation.last_action.*` | `object` | Most recent accepted action plus correlation/session/age fields, when known. |

### 3.7 AI Engine Telemetry Fields (`ai.*`)
| Field Name | Type | Description | Example |
| :--- | :--- | :--- | :--- |
| `ai.invoked` | `boolean` | Reserved/mapped compatibility field; current `ai_telemetry` records indicate invocation through their event type and status. | `true` |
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

### 3.8 Cache Telemetry Fields (`cache.*`)
| Field Name | Type | Description | Example |
| :--- | :--- | :--- | :--- |
| `cache.name` | `keyword` | Cache being measured. | `"plant_state"` |
| `cache.outcome` | `keyword` | `hit` when cached state is within the AI cooldown; `miss` when it is stale and needs refresh. | `"hit"` |
| `cache.age_ms` | `float` | Age of the last AI-refreshed state at read time; null before the first refresh. | `4200.5` |
| `cache.cooldown_ms` | `float` | Freshness window used for cache classification. | `15000.0` |
| `cache.refresh_triggered` | `boolean` | Whether this miss started a background AI refresh. | `true` |
| `cache.ai_available` | `boolean` | Whether an AI client was configured when the read occurred. | `true` |
| `cache.ai_in_flight` | `boolean` | Whether a background AI request was active after the decision. | `false` |

### 3.9 Original Conpot Payload Fields (`conpot.*`)

Stock handlers emit request/response values as strings, byte
representations, or small objects. Logstash JSON-serializes all shapes before
indexing to prevent scalar/object mapping conflicts.

| Field Name | Type | Description |
| :--- | :--- | :--- |
| `conpot.request_raw` | `wildcard` | Searchable serialized stock request evidence. |
| `conpot.response_raw` | `wildcard` | Searchable serialized stock response evidence. |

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
