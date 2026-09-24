# AiConpot ELK Stack & Operational Deployment Guide

## 1. Architecture Overview & Data Flow

AiConpot is an AI-augmented Industrial Control Systems (ICS) honeypot that emulates physical industrial processes (specifically an industrial boiler steam generation unit) across Modbus TCP and Siemens S7comm. It provides realistic telemetry, authentic PLC response timing, cross-protocol process image synchronization, and an integrated Elastic Stack (ELK 8.17.0) pipeline for deep threat intelligence and security analytics alongside a lightweight standalone SCADA HMI dashboard for thesis demonstration.

```
[Attacker Client / Red Team Tooling]
    │ (Modbus TCP :5020 / Siemens S7comm :102)
    ▼
[Conpot Protocol Interceptors] (slave.py, s7.py, s7_server.py)
    │ Extracts: src_ip, src_port, session_id, function_code, DB1/registers
    ▼
[Plant State & AI Engine] (ai_honeypot.py)
    │ Local physics loop (2.0s), AI cooldown (15s), LLM latency/jitter
    ▼
[Unified Structured Logger] (unified_logger.py)
    │ Correlates attack chain & writes NDJSON (sanitizes API keys)
    ▼
[/data/conpot_events.json] (Shared Docker Volume)
    ├──► [Custom SCADA HMI Dashboard] (:8080 via SCADAHttpHandler REST API)
    │      - 4-Tab UI: Plant HMI, Threat Monitor, AI Telemetry, Thesis Eval
    │      - REST Endpoints: /api/state, /api/events, /api/ai_metrics, /api/thesis_eval
    │
    └──► [Logstash 8.17.0 Ingestion Pipeline]
           │ (File tailing, GeoIP enrichment, ECS normalization, Type coercion)
           ▼
         [Elasticsearch 8.17.0] (:9200 Index: conpot-events-YYYY.MM.dd)
           │ (Index Template: conpot-events mapping geo_point, ip, keywords, floats)
           ▼
         [Kibana 8.17.0] (:5601 Dashboards & Security Analytics)
           ├── Threat Intelligence & Attacker Geolocation
           ├── ICS Protocol & Attack Analytics
           └── AI Physics Simulation & SCADA Telemetry
```

---

## 2. Multi-Container Docker Compose Setup

The entire stack is orchestrated using Docker Compose (`docker-compose.yml`) across a dedicated bridge network (`conpot-elk-net`):

| Container / Service | Image / Base | Internal Port | Host Port | Role & Configuration |
| :--- | :--- | :--- | :--- | :--- |
| **`conpot`** | `conpot-conpot` (Python 3.12) | 5020, 102, 9999, 161, 47808 | 5020, 102, 8080->9999, etc. | Honeypot engine, physics loop, AI simulation, custom HMI dashboard |
| **`elasticsearch`** | `elasticsearch:8.17.0` | 9200, 9300 | 9200 | Single-node search engine, index storage, healthcheck enabled |
| **`logstash`** | `logstash:8.17.0` | - | - | Log parser, GeoIP lookup, ECS field mapper, ES indexer |
| **`kibana`** | `kibana:8.17.0` | 5601 | 5601 | Analytics UI, saved dashboards, visualization engine |

### Volume Mappings:
- `./data:/data`: Shared volume between Conpot (writer) and Logstash (reader via `./data:/usr/share/logstash/ingest:ro`).
- `es_data:/usr/share/elasticsearch/data`: Persistent storage for Elasticsearch indices.
- `logstash_sincedb:/usr/share/logstash/data`: Persistent tracking of ingested file offsets.
- `./elasticsearch/templates:/usr/share/elasticsearch/templates:ro`: Index mapping template.
- `./logstash/pipeline:/usr/share/logstash/pipeline:ro`: Logstash ingestion rules (`logstash.conf`).
- `./logstash/config:/usr/share/logstash/config:ro`: Logstash execution parameters (`logstash.yml`).

---

## 3. Quick Start Instructions

### Step 1: Initialize Configuration & API Keys
Run the interactive setup wizard to configure the OpenAI API key and AI model selection (or set local LLM parameters in `.env`):
```bash
python setup_honeypot.py
```

### Step 2: Launch the Multi-Container Stack
Start all 4 containers in detached mode:
```bash
docker compose up -d
```
*Note: Conpot binds Modbus and S7 listeners within ~20-30 seconds after container initialization. Elasticsearch and Kibana healthchecks will report healthy within ~30-45 seconds.*

### Step 3: Automatically Import Kibana Dashboards
Once Kibana is healthy, import the version-controlled saved objects and visual dashboards:
```bash
python kibana/import_dashboards.py --url http://localhost:5601
```

### Step 4: Access Dashboards
- **Custom SCADA HMI Dashboard:** [http://localhost:8080](http://localhost:8080)
- **Kibana Security Analytics:** [http://localhost:5601](http://localhost:5601)
- **Elasticsearch Cluster Health:** [http://localhost:9200/_cluster/health](http://localhost:9200/_cluster/health)

---

## 4. Executing Attack Tests & Pipeline Verification

### 1. Modbus TCP Attack Self-Test (`test_modbus.py`)
Executes FC4 analog register reads (30001-30003), FC5 coil write (cooling pump toggle), and FC1 coil readback:
```bash
python test_modbus.py
```

### 2. Siemens S7comm Attack Self-Test (`test_s7.py`)
Connects via S7comm client (`python-snap7`), reads DB1 process image REALs, overrides pump bit DBX12.0, and tampers with temperature sensor DBD0:
```bash
python test_s7.py
```

### 3. Comprehensive End-to-End Attack Verification (`test_e2e_attack_pipeline.py`)
Runs the full verification harness covering Modbus attacks, S7 attacks, cross-protocol synchronization, physical state differential logging, AI telemetry capture, secrets redaction, Elasticsearch schema conformance, and HMI REST endpoints:
```bash
# Automated run (auto-detects live container or runs offline test harness)
python test_e2e_attack_pipeline.py

# Force live container mode against specific host
python test_e2e_attack_pipeline.py --mode live --host localhost --modbus-port 5020 --s7-port 102 --hmi-port 8080
```

---

## 5. Kibana Dashboard Guide

The stack provides three purpose-built Kibana dashboards located in `kibana/dashboards/conpot_dashboards.ndjson`:

### Dashboard 1: ICS Threat Intelligence & Attacker Geolocation
**Target ID:** `conpot-dashboard-threat-intel`
- **Threat Map (Coordinate Map):** Visualizes global attacker origins based on `source.geo.location` and country codes enriched by Logstash GeoIP.
- **Top Attacker Source IPs (Horizontal Bar / Table):** Aggregates incoming connection attempts and request frequency per source IP.
- **Protocol Distribution (Donut / Pie Chart):** Modbus TCP vs Siemens S7comm traffic ratio.
- **Attack Event Timeline (Date Histogram):** Rolling count of `ics_request`, `hacker_action`, and `plant_state_change` events over time.
- **Session Intelligence Table (Data Table):** Displays timestamp, session ID, source IP, protocol, action target, and old/new state values.

### Dashboard 2: ICS Protocol & Attack Analytics
**Target ID:** `conpot-dashboard-ics-analytics`
- **Modbus Function Code Distribution (Bar Chart):** Breakdown of FC1 (Read Coils), FC4 (Read Input Registers), FC5 (Write Single Coil), FC6/FC16.
- **Register Access Heatmap:** Visualizes targeted register addresses (`30001` Temperature, `30002` Pressure, `30003` Level, `1` Cooling Pump, `2` Feed Pump).
- **Hacker Actions Timeline:** Tracks deliberate sabotage attempts (pump deactivations, sensor spoofing).
- **S7comm DB1 Access Distribution:** Correlates S7 Read Var vs Write Var operations across DB1 data blocks.

### Dashboard 3: AI Physics Simulation & SCADA Telemetry
**Target ID:** `conpot-dashboard-ai-telemetry`
- **Boiler Physical Process Dynamics (Line Timeseries):** Live overlay of Temperature (°C), Steam Pressure (bar), and Water Level (%) showing thermodynamic realism.
- **AI Latency Histogram:** Distribution of LLM inference latency (`ai.latency_ms`), demonstrating response jitter.
- **LLM Token Consumption Metrics (Metric Panels):** Cumulative prompt tokens, completion tokens, and total token count.
- **AI Plant Engineer Commentary Feed:** Real-time log stream of AI reasoning comments describing plant health and detected anomalies.

### Optional AiConpot SOC dashboard preview

`kibana/dashboards/aiconpot_soc.ndjson` adds the eight-panel
`conpot-dashboard-aiconpot-soc` view with its own data views. Import it separately:

```powershell
python kibana/import_dashboards.py --file kibana/dashboards/aiconpot_soc.ndjson
```

The overview shows the latest recorded boiler state, request activity, plant
history and write markers, five recent pump/sensor write records, source
geography and attribution, services, and industrial targets. The three summary
tables count **request rows**, not unique attackers, connections, or incidents;
S7 may log one row per requested item. Closed Connection Recaps and the
Investigation Stream remain saved searches for Discover.

This is a dashboard preview against the current `main` telemetry contract.
The current runtime emits structured requests, actions, and write-linked plant
state changes, but it does not emit periodic `plant_observation` events or
`ics.write_accepted`. Therefore the latest-state/history panels and accepted-write
series need a separate telemetry change before they can represent the intended
continuous plant view. The current stack also lacks the native extra-protocol
stream and ASN enrichment used by some source/service context. Do not treat
empty preview panels as evidence of plant health or zero attacks. The saved
objects do not change protocol handling, physics, AI calls, or stored records.

---

## 6. Custom SCADA HMI Dashboard Guide

The Custom SCADA HMI dashboard ([http://localhost:8080](http://localhost:8080)) provides a 4-tab standalone Single Page Application (SPA) designed for thesis demonstration without requiring external JavaScript dependencies.

### Tab Navigation & Visual Elements:
1. **Plant HMI Tab:**
   - Circular SVG gauges for Temperature (0-100°C), Steam Pressure (0-4 bar), and Water Level (0-100%).
   - Animated spinning pump impellers with RUNNING / STOPPED status indicators.
   - Dynamic top alarm banner displaying active alarm severity (NORMAL vs WARNING vs ALARM).
   - 60-second rolling trend sparklines showing real-time physical coherence ($P = T \times 0.04$).
2. **Threat Monitor Tab:**
   - Real-time stream of parsed attack events and sabotage attempts.
   - Summary stat cards showing Total Events, Modbus Attacks, S7 Attacks, Hacker Sabotage Actions, and Unique Attacker IPs.
3. **AI Telemetry Tab:**
   - Active AI model name, provider endpoint, and cooldown status.
   - Average LLM latency, cumulative token consumption, and estimated API cost.
   - Live AI Plant Engineer Commentary Cards explaining physics adjustments.
4. **Thesis Evaluation Tab:**
   - 5-dimensional comparative evaluation matrix comparing Static Honeypot Baseline vs AiConpot MVP:
     - Physical Realism (Thermodynamic state coupling).
     - Dynamic Response Time (Millisecond PLC response cache + async background LLM).
     - Attacker Dwell Time (Engagement multiplier).
     - Protocol Conformance (Modbus FC1/4/5 + S7comm DB1 Read/Write Var).
     - Threat Intel Enrichment (Unified NDJSON correlation + GeoIP).

### REST API Endpoints:
- `GET /api/state`: Returns live process variables, pump states, alarm flags, and normalized gauge metrics.
- `GET /api/events?limit=50`: Returns recent parsed structured events and threat counts.
- `GET /api/ai_metrics`: Returns engine status, token usage, latency averages, and recent commentary.
- `GET /api/thesis_eval`: Returns comparative scoring data and evaluation summary metrics.

---

## 7. Production Deployment Considerations

### 1. Memory & JVM Heap Tuning
The Docker Compose environment is tuned for lightweight deployments:
- **Elasticsearch:** Set to 512MB heap (`ES_JAVA_OPTS=-Xms512m -Xmx512m`). On servers with $\ge 8\text{ GB}$ RAM, scale to `1g` or `2g` for high event volumes.
- **Logstash:** Set to 256MB heap (`LS_JAVA_OPTS=-Xms256m -Xmx256m`).
- **Total Footprint:** ~1.8 GB RAM across all 4 containers.

### 2. Log Retention & Index Lifecycle Management (ILM)
By default, Logstash writes daily indices: `conpot-events-YYYY.MM.dd`. To prevent disk exhaustion on long-running deployments, configure an ILM policy in Elasticsearch:
```json
PUT _ilm/policy/conpot_events_retention
{
  "policy": {
    "phases": {
      "hot": { "min_age": "0ms", "actions": { "rollover": { "max_size": "5GB", "max_age": "7d" } } },
      "delete": { "min_age": "30d", "actions": { "delete": {} } }
    }
  }
}
```

### 3. GeoIP Database Updates
Logstash utilizes the bundled MaxMind GeoLite2 City database. For offline installations, mount a dedicated database file:
```yaml
geoip {
  source => "[source][ip]"
  target => "[source][geo]"
  database => "/usr/share/logstash/vendor/geoip/GeoLite2-City.mmdb"
}
```

### 4. Authentication & Network Isolation
For public Internet honeypot deployments:
- Isolate management ports (8080, 5601, 9200) behind a reverse proxy (Nginx / Caddy) with TLS and HTTP Basic Auth.
- Expose only honeypot decoy ports (Modbus 5020, S7comm 102, SNMP 161, BACnet 47808) to the public interface.
