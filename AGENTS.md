# AGENTS.md — canonical living context for AiConpot

This is the first file every AI coding agent must read before working in this
repository. It is the durable project memory shared by Codex, Agy, and other
agents that do not retain reliable context between sessions.

## Agent operating contract

1. Read this file completely before inspecting or changing the project.
2. At the start of work, run `git status --short`, `git branch --show-current`,
   and `git log -5 --oneline`. Never assume the branch or worktree is clean.
3. Treat code, configuration, and tests as the ultimate source of truth. If
   this document disagrees with the implementation, verify the behavior, fix
   the implementation or documentation as appropriate, and record the result.
4. Preserve existing uncommitted work. In particular,
   `data/factory_state.json` is runtime state and often changes while Docker is
   running; do not discard it merely to make Git clean.
5. Never read secrets into chat output or commit `.env`, API keys, tokens,
   generated telemetry, Elasticsearch data, or other credentials/runtime data.
6. After every material project change, update the relevant durable section of
   this file and append a concise entry to `Session log`. Record what changed,
   why, verification performed, remaining limitations, and the active branch.
7. Keep this file about AiConpot only. Do not add unrelated work from other
   repositories or machines.
8. Do not merge or push to `main` unless the user explicitly requests it. Use a
   `codex/` branch for new agent work unless the user names another branch.

For agents that do not automatically discover `AGENTS.md`, use this bootstrap
instruction: **“Read `AGENTS.md` completely before changing the repository,
then update it after completing the work.”**

## Project identity and objective

- Repository: <https://github.com/Wong2023/ai-conpot-honeypot>
- Upstream: `mushorg/conpot`, an industrial control system (ICS) honeypot.
- License: GPL-2.0-only.
- Runtime language: Python 3.12.
- Primary development host: Windows with PowerShell and Docker Desktop.
- Current laptop checkout: `C:\Users\minns\Documents\ChatGPT\Ai Honeypot`.
  Always discover the actual root with `git rev-parse --show-toplevel` rather
  than hard-coding this path.
- Authoring rule: code comments, prompts, tests, and documentation are English.

This fork turns the default Siemens-style Conpot template into a cyber-physical
industrial boiler deception system. Modbus TCP and Siemens S7comm expose a
single shared process image consisting of temperature, steam pressure, water
level, a cooling pump, and a water-feed pump. Local deterministic physics keeps
the plant alive continuously. An optional OpenAI-compatible model adds bounded
sensor jitter and an industrial engineer comment without delaying protocol
responses. The distributable suite also runs a pinned, unmodified upstream
Conpot as the experimental baseline. Both security streams and controlled
benchmark results flow through Logstash and Elasticsearch into exactly three
Kibana dashboards; a standalone HMI provides a lightweight live demonstration.

The central design objective is believable PLC behavior under attack:

- protocol replies remain millisecond-scale because they use cached state;
- actuator and sensor tampering changes a persistent, physically coupled plant;
- Modbus and S7comm observe the same values and pump states;
- AI outages never stop the local simulation or create request storms;
- attacker sessions, writes, AI performance, and cache behavior are correlated
  in one structured event stream.

## Documentation hierarchy

Use these sources in this order when facts conflict:

1. Executing code, `docker-compose.yml`, XML templates, and tests.
2. This `AGENTS.md` project map and current operating context.
3. `LOGGING_SCHEMA.md` for the structured event contract.
4. `ELK_GUIDE.md` for Elastic Stack operation and dashboard details.
5. `OLLAMA.md` for local OpenAI-compatible model configuration.
6. `README.md` and `docs/` for upstream Conpot concepts and general usage.
7. The dated `Session log` at the end of this file.

Tests are executable documentation. When changing an interface, update its
tests and the corresponding human/agent documentation in the same change.

## System architecture and data flow

```text
Attacker / test client
  ├─ AiConpot :5020/:102 ──> shared boiler state + physics + async AI
  │                            ├─ HMI/API :8080
  │                            └─ /data/conpot_events.json
  └─ Original :5021/:1102 ──> pinned stock mushorg/conpot
                               ├─ stock HTTP :8081
                               └─ /data/original/original_conpot.json
                                            │
                          Logstash four exact file inputs
                         ├─ security -> logs-conpot.security-default
                         ├─ operational telemetry -> metrics-aiconpot.telemetry-default
                         ├─ benchmark summaries -> metrics-conpot.benchmark-default
                         └─ benchmark samples -> metrics-conpot.benchmark_samples-default
                                            │
                            Elasticsearch :9200 -> Kibana :5601
                              ├─ Original Conpot SOC
                              ├─ AiConpot SOC
                              └─ comparative benchmark
```

Conpot’s original session/logging pipeline still exists alongside the new
structured logger. `SessionManager`, `AttackSession`, and `LogWorker` produce
the normal Conpot console/file events. The custom `unified_logger.py` produces
the NDJSON used by the HMI and Elastic Stack. Do not confuse or remove one
while modifying the other.

At startup, `bin/conpot` applies gevent monkey-patching, loads the default XML
template and testing configuration, initializes the databus and virtual file
system, creates every enabled protocol server, and starts the original log
worker. Importing `ai_honeypot.py` starts a daemon physics thread unless
`CONPOT_DISABLE_PHYSICS_THREAD` is true. Importing the custom Modbus
`slave.py` starts the HMI daemon thread on container port 9999.

## Runtime components

| Compose service | Container | Main role | Persistence |
| --- | --- | --- | --- |
| `aiconpot` | `aiconpot-honeypot` | Modified protocol listeners, plant simulation, async AI, HMI, NDJSON writer | Host `./data` mounted at `/data` |
| `conpot-original` | `conpot-original` | Stock upstream protocol listeners and native JSON logger | Host `./data/original` mounted at `/data` |
| `elasticsearch` | `conpot-elasticsearch` | ILM data streams plus transformed session/source summaries | Named volume `es_data` |
| `elastic-bootstrap` | one-shot | Idempotently installs ILM, stream templates, and transforms | None; exits successfully after bootstrap |
| `logstash` | `conpot-logstash` | Tails security logs, benchmark summaries, and request samples | Named volume `logstash_sincedb` |
| `kibana` | `conpot-kibana` | Saved visualizations and dashboards | Saved objects stored through Elasticsearch |
| `dashboard-importer` | `aiconpot-dashboard-importer` | One-shot import of all three dashboard bundles | None; exits successfully after import |

Elastic Stack version is pinned to 8.17.0. Elasticsearch security and TLS are
disabled for local development. Elasticsearch uses a 512 MB heap and Logstash
uses 256 MB. The two honeypots use separate networks so one cannot contact the
other; only their host-mounted logs are shared with Logstash. The base Compose
file starts the full suite and uses `restart: unless-stopped` for long-running
services. It keeps the historical Compose project name `aihoneypot` so upgrades
reuse existing `aihoneypot_es_data` and `aihoneypot_logstash_sincedb` volumes.
`docker-compose.dev.yml` adds source bind mounts for local code iteration.
`docker-compose.deploy.yml` changes long-running services to `restart: always`
for a dedicated host.

### Published ports

| Host | Container | Protocol/purpose |
| --- | --- | --- |
| `8080/tcp` | AiConpot `9999/tcp` | Custom SCADA/HMI and REST API |
| `8081/tcp` | Original `8800/tcp` | Stock Conpot HTTP decoy |
| `127.0.0.1:5601/tcp` | `5601/tcp` | Kibana, loopback-only because authentication is disabled |
| `127.0.0.1:9200/tcp` | `9200/tcp` | Elasticsearch HTTP API, loopback-only because authentication is disabled |
| `5020/tcp` / `5021/tcp` | Ai/Original `5020/tcp` | Modbus TCP |
| `102/tcp` / `1102/tcp` | Ai/Original `10201/tcp` | Siemens S7comm |
| `161/udp` / `1161/udp` | Ai/Original `16100/udp` | SNMP |
| `47808/udp` / `47809/udp` | Ai/Original `47808/udp` | BACnet |
| `623/udp` / `1623/udp` | Ai/Original `6230/udp` | IPMI |
| `21/tcp` / `2121/tcp` | Ai/Original `2121/tcp` | FTP |
| `69/udp` / `6969/udp` | Ai/Original `6969/udp` | TFTP |
| `44818/tcp` / `44819/tcp` | Ai/Original `44818/tcp` | EtherNet/IP |

Every host port is environment-variable overridable in `docker-compose.yml`.

## Repository map

### Fork-specific runtime code

- `conpot/protocols/modbus/ai_honeypot.py`: persistent plant state, local
  physics, OpenAI-compatible client, AI refresh worker, cache telemetry,
  Modbus action handler, and S7 shared-state helpers.
- `conpot/protocols/modbus/slave.py`: upstream Modbus slave implementation plus
  custom FC1/FC4/FC5 intercepts, structured logging, embedded HMI HTML/JS, and
  HMI REST handlers.
- `conpot/protocols/modbus/slave_db.py`: routes per-connection session metadata
  into `MBSlave`, accepts configured unit IDs, and creates protocol errors for
  invalid/missing units.
- `conpot/protocols/modbus/modbus_server.py`: creates Conpot attack sessions,
  parses Modbus/TCP frames, builds session context, and passes it downstream.
- `conpot/protocols/s7comm/s7.py`: S7 packet parsing plus DB1 Read Var (0x04)
  and Write Var (0x05) backed by the shared plant state.
- `conpot/protocols/s7comm/s7_server.py`: COTP/S7 connection lifecycle,
  session context propagation, and Ack_Data response construction.
- `conpot/core/unified_logger.py`: thread-safe NDJSON writer, in-memory ring
  buffer, schema helpers, alarm snapshots, event builders, and secret
  sanitization.

The release Compose file runs a self-contained image so GitHub users can pull
and deploy it without the source tree. `docker-compose.dev.yml` bind-mounts
these seven files over the installed package for local iteration; with that
overlay, a source edit needs only `docker compose restart aiconpot`.

### Observability

- `logstash/pipeline/logstash.conf`: four exact file inputs, Original/Ai
  normalization, GeoIP/ASN enrichment, type coercion, secret-field removal,
  and ECS-routed security, telemetry, benchmark-summary, and sample streams.
- `logstash/pipeline/conpot_events_template.json`: template copy actually read
  by the running Logstash container.
- `elasticsearch/templates/conpot_events_template.json`: canonical composable
  template/reference copy. Keep it synchronized with the Logstash copy.
- `logstash/pipeline/conpot_benchmarks_template.json` and
  `elasticsearch/templates/conpot_benchmarks_template.json`: synchronized
  controlled-result mappings for benchmark summary streams.
- `logstash/pipeline/conpot_benchmark_samples_template.json` and
  `elasticsearch/templates/conpot_benchmark_samples_template.json`:
  synchronized request-level benchmark-sample mappings.
- `elasticsearch/setup_resources.py`: idempotently creates four ILM policies,
  four data-stream templates, and continuous session/source transforms; it
  never deletes, reindexes, or rolls over existing telemetry.
- `kibana/dashboards/conpot_dashboards.ndjson`: Original Conpot data view,
  searches, visualizations, and 18-panel professional SOC dashboard.
- `kibana/dashboards/unified_operations.ndjson`: AiConpot SOC KPI cards,
  Modbus/S7 activity, alarms, plant/AI/cache health, and 28-panel dashboard.
- `kibana/dashboards/comparative_benchmark.ndjson`: benchmark data view and
  28-panel Original-vs-Ai research dashboard with controls, evidence warning,
  validation/failure analysis, paired deltas, and provenance.
- `kibana/build_dashboards.py`: deterministic generator for exactly those
  three version-controlled NDJSON bundles.
- `kibana/import_dashboards.py`: waits for Kibana and imports every bundled
  `*.ndjson` file by default, then deletes only 24 explicitly listed legacy
  saved objects; it also upserts eight disabled-by-default detection rules.
  `--file` imports only one file and skips cleanup.
- `kibana/seed_mock_data.py`: idempotently bulk-upserts versioned, mock-only
  Original/Ai SOC events, paired benchmark summaries, request samples, and
  entity summaries so all three dashboards can be reviewed without live traffic.
- `ELK_GUIDE.md`: deployment and dashboard operator guide.
- `LOGGING_SCHEMA.md`: event taxonomy and field dictionary.

### Configuration, packaging, and tests

- `docker-compose.yml`: authoritative local multi-container topology.
- `docker-compose.dev.yml`: local source-bind overlay.
- `docker-compose.deploy.yml`: dedicated-host restart-policy overlay.
- `Dockerfile`: Python 3.12 two-stage Conpot build; runtime uses non-root user
  `conpot` and strips inherited proxy variables through `sitecustomize.py`.
- `Dockerfile.original`: reproducible stock Conpot image pinned to upstream
  commit `32fc03bbdbbcbbb685c8d7e086210e0ecdcd7044`.
- `Dockerfile.dashboard-importer`: minimal one-shot dashboard importer image.
- `original-conpot/conpot.cfg`: stock JSON logging configuration writing only
  to `data/original` through its container mount.
- `.github/workflows/container-images.yml`: GHCR builds for AiConpot, Original
  Conpot, and dashboard importer on main/tags; pull requests build only.
- `pyproject.toml` and `uv.lock`: Python package/dependency lock. Runtime needs
  Python 3.12 or later; CI and Docker use 3.12.
- `setup_honeypot.py`: interactive `.env` wizard for OpenAI key and model.
- `test_modbus.py`: live host Modbus FC4/FC5/FC1 smoke test.
- `test_s7.py`: live host S7 DB1 read/write/error smoke test.
- `conpot/tests/test_unified_logger.py`: structured logging and protocol
  integration tests.
- `conpot/tests/test_hmi_dashboard.py`: HMI HTML and REST API tests.
- `test_elk_integration.py`: Compose, mappings, Logstash, Kibana NDJSON, and
  importer tests.
- `benchmark_conpot.py`: paired Modbus FC4 and S7comm negotiation runner with
  strict response validation, AiConpot consistency/physics preflight, resource
  sampling, comparison deltas, and reproducibility provenance.
- `test_benchmark_conpot.py`: request-validation and benchmark helper tests.
- `test_e2e_attack_pipeline.py`: in-process attack-to-dashboard verification.
- `test_adversarial_m2.py`: secret injection, numeric telemetry, schema,
  correlation, and concurrency challenges.
- `conpot/tests/`: inherited upstream protocol/core regression suite.
- `.github/workflows/`: Black, full pytest/coverage, and XML schema lint CI.

The rest of `conpot/protocols`, `conpot/core`, `conpot/emulators`, templates,
and Sphinx `docs/` are inherited Conpot infrastructure. Preserve upstream
behavior unless a fork feature explicitly requires a change.

## Persistent plant model

The authoritative runtime snapshot is `/data/factory_state.json`, mapped to
host `data/factory_state.json`. `STATE_FILE_PATH` can override the path for
tests or host execution. The unrelated root `factory_state.json` is not the
Docker runtime state.

The normalized state shape is:

```json
{
  "holding_registers": {"40001": 0},
  "analog_inputs": {"30001": 24.5, "30002": 1.0, "30003": 75.0},
  "coils": {"1": 0, "2": 0},
  "last_update": 0.0,
  "last_ai_update": 0.0
}
```

`_normalize_state()` merges old/incomplete snapshots with the current default
schema. `STATE_LOCK` protects state access inside the Conpot process.
`save_permanent_state()` updates `last_update` on every write. State-loading
and saving intentionally tolerate I/O/JSON failures so a corrupt or missing
snapshot falls back to defaults instead of crashing protocol servers.

### Local physics

The daemon loop sleeps for 2 seconds, calculates real elapsed time, applies
local math, clamps values, and persists the result. It consumes no AI tokens.

- Cooling pump OFF: `temperature += 0.10 * dt`, maximum 95 °C.
- Cooling pump ON: `temperature -= 0.08 * dt`, minimum 25 °C.
- Pressure: `pressure = temperature * 0.04` bar.
- When temperature exceeds 60 °C: `water_level -= 0.01 * dt` percent.
- Feed pump ON: `water_level += 0.15 * dt` percent.
- Water level is clamped to 0–100 percent.
- Persisted temperature/level are rounded to one decimal; pressure to two.

Alarm thresholds used by structured snapshots and the HMI are temperature
>=85 °C, pressure >=3.5 bar, and water level <=10 percent. The HMI also has a
WARNING display band at temperature >=70, pressure >=2.8, or level <=25.

### AI refresh and response timing

`OPENAI_API_KEY`, optional `AI_BASE_URL`, and `AI_MODEL` configure an
OpenAI-compatible `chat.completions` client. `AI_MODEL` defaults to
`gpt-4o-mini`; `AI_COOLDOWN` is 15 seconds.

Protocol reads never wait for the model. The sequence is:

1. Load the persisted plant snapshot under `STATE_LOCK`.
2. Classify the cache as fresh or stale from `last_ai_update`.
3. If stale, an AI client exists, and no request is in flight, mark
   `AI_IN_FLIGHT`, persist the attempt timestamp, and start a daemon worker.
4. Immediately answer Modbus/S7 from cached state.
5. The worker asks for strict JSON, clamps the model output, merges it into the
   latest persisted state, logs latency/tokens/comment/jitter, and clears the
   in-flight flag.
6. On any AI error, log `ai.status=error`; local physics continues.

Marking `last_ai_update` at attempt time prevents an unavailable API from
being called on every attacker poll. Pump or sensor writes reset it to zero so
the next sensor read can queue a reaction.

Cache telemetry uses operational freshness, not a separate cache library:

- `hit`: `last_ai_update` is less than 15 seconds old.
- `miss`: no prior AI timestamp or it is at least 15 seconds old.
- `refresh_triggered=true`: this miss actually started a background request.
- With no configured AI client, stale reads remain misses and
  `refresh_triggered=false`; local state is still returned normally.
- One multi-register Modbus FC4 request and one S7 process-image read each emit
  only one cache decision.

## Protocol contracts

### Modbus TCP

Intended client endpoint: host port 5020, unit/device ID 1.

| Logical item | Protocol address | Implementation key | Behavior |
| --- | --- | --- | --- |
| Temperature | input register 30001 | `analog_inputs["30001"]` | FC4, integer wire value |
| Steam pressure | input register 30002 | `analog_inputs["30002"]` | FC4, integer wire value |
| Water level | input register 30003 | `analog_inputs["30003"]` | FC4, integer wire value |
| Cooling pump | coil 1 / client offset 0 | `coils["1"]` | FC1 read, FC5 write |
| Water-feed pump | coil 2 / client offset 1 | `coils["2"]` | FC1 read, FC5 write |

The custom FC4 path returns the full requested quantity and fills unknown
addresses with zero. Sensor floats are rounded to unsigned 16-bit integers on
the Modbus wire. FC1 packs bits least-significant-bit first. FC5 echoes the
request as required and maps zero-based wire address `N` to state coil `N+1`.
Session metadata originates in `ModbusServer.handle()` and is propagated to
all structured events.

Addressing is intentionally tolerant: FC4 starting addresses 0 or 1 are
treated as a request beginning at logical register 30001, while literal 30001
also works. A request beginning at literal 30000 returns zero for that first
slot and sensors for subsequent valid slots; cache telemetry is attached to
the first valid sensor, not necessarily loop offset zero.

Raw Modbus/TCP example for literal registers 30001–30003:

```text
MBAP: 00 01 00 00 00 06 01
PDU:  04 75 31 00 03
```

The XML template defines units 0, 1, 2, and 255. `SlaveBase` preserves those
legacy decoys and returns realistic Modbus exception responses for missing or
invalid IDs. The shared plant’s supported client contract remains unit 1.

### Siemens S7comm

Intended client endpoint: host port 102, rack 0, slot 0. DB1 is a 24-byte
process image of the same plant used by Modbus.

| S7 address | Type | Shared value |
| --- | --- | --- |
| `DB1.DBD0` | REAL | temperature / Modbus 30001 |
| `DB1.DBD4` | REAL | pressure / Modbus 30002 |
| `DB1.DBD8` | REAL | water level / Modbus 30003 |
| `DB1.DBX12.0` | BOOL | cooling pump / Modbus coil 1 |
| `DB1.DBX12.1` | BOOL | feed pump / Modbus coil 2 |
| bytes 13–23 | reserved | reads as zero; writes are accepted and ignored |

Supported S7ANY request types are BIT, BYTE, CHAR, WORD, INT, DWORD, DINT, and
REAL. Read Var uses function 0x04 and Write Var uses 0x05. Successful
read/write responses use S7 PDU type 3 (Ack_Data). Existing SZL/diagnostics
behavior uses PDU type 7. Unknown DBs, areas, addresses, or invalid lengths
return item code 0x0A. Sensor writes are accepted only when all four REAL bytes
are included, are clamped (temperature 20–95, pressure 0–10, level 0–100),
and reset the AI timestamp. Writing the full pump byte at offset 12 rewrites
both pump bits and therefore produces two hacker-action events.

## Standalone HMI and REST API

`SCADAHttpHandler` serves an embedded, dependency-free HTML/JavaScript HMI on
<http://localhost:8080>. It has four tabs:

1. Plant HMI: gauges, pump animation, alarm banner, and rolling trends.
2. Threat Monitor: recent Modbus/S7 events, actions, sessions, and source IPs.
3. AI Telemetry: model/provider status, latency, tokens, estimated cost,
   physics coherence, and recent engineer comments.
4. Thesis Evaluation: a fixed comparison model between static Conpot and the
   AI-augmented system plus live event counters.

REST endpoints:

| Endpoint | Contents | Poll cadence in UI |
| --- | --- | --- |
| `GET /api/state` | plant values, pumps, alarms, gauge metadata | 1.5 s |
| `GET /api/events?limit=50` | last 1–200 in-memory structured events and summaries | 3 s |
| `GET /api/ai_metrics` | last 200 in-memory AI events, tokens, latency, comments, engine status | 3 s |
| `GET /api/thesis_eval` | fixed evaluation dimensions plus live counts | 5 s |

The logger ring buffer holds at most 200 events and is not repopulated from
disk after a Conpot restart. Kibana/Elasticsearch are the persistent history.
The HMI suppresses access-log spam, permits cross-origin GET/OPTIONS, and has
no authentication. The cost estimate currently assumes fixed
gpt-4o-mini-style rates even when a different model is selected, so treat it
as illustrative rather than billing-grade.

## Structured telemetry and Elastic Stack

`UnifiedLogger` writes one sanitized JSON object per line. It chooses an
explicit `CONPOT_EVENTS_LOG_PATH`, then `/data/conpot_events.json`, then a
repository `data/conpot_events.json` fallback. File writes and the 200-event
deque are protected by a lock. API keys and values under common credential
field names are redacted recursively before serialization.

### Event taxonomy

| `event_type` | Meaning | Principal emitter |
| --- | --- | --- |
| `ics_request` | protocol read/write/error and raw PDU metadata | `slave.py`, `slave_db.py`, `s7.py` |
| `hacker_action` | pump override or S7 sensor spoof | `ai_honeypot.py` |
| `plant_state_change` | state transition associated with an attacker write | `ai_honeypot.py` |
| `ai_telemetry` | model success/error, latency, tokens, comment, and jitter | AI worker |
| `cache_telemetry` | hit/miss, age, cooldown, availability, in-flight/refresh status | read paths |
| `plant_observation` | low-rate process snapshot at startup, alarm changes, and configured intervals | physics loop |

The background two-second physics loop does not emit a `plant_state_change`
event every tick. It emits bounded `plant_observation` records at startup,
alarm transitions, and every 30 seconds by default; setting
`CONPOT_PLANT_TELEMETRY_INTERVAL=0` disables only the periodic observations.

### Ingestion pipeline

1. Logstash tails exactly `conpot_events.json`,
   `original/original_conpot.json`, `benchmark/benchmark_results.json`, and
   `benchmark/benchmark_samples.json`. Do not broaden these paths to `*.json`:
   `factory_state.json` is multi-line persistence JSON and will generate
   `_jsonparsefailure` documents.
2. AiConpot events receive `deployment.variant=ai`. Original native events
   receive `deployment.variant=original`; their variable request/response
   shapes are serialized into stable `conpot.request_raw` and
   `conpot.response_raw` fields. Stock Conpot repeats the session-start time on
   every event, so it becomes `event.start` while Logstash ingestion time stays
   in `@timestamp` for correct timelines.
3. Common processing adds honeypot/ECS fields, public-IP GeoIP/ASN, numeric/
   boolean conversions, and secret removal. The historical `.sincedb` checkpoint
   remains assigned to AiConpot so an upgrade does not replay its entire file;
   Original, summary, and sample inputs have separate checkpoints.
4. An idempotent bootstrap installs four ILM data streams: security (90 days),
   operational telemetry (60 days), benchmark summaries (10 years), and
   request samples (30 days), plus continuous session/source transforms.
5. Kibana reads both new streams and legacy `conpot-events-*` /
   `conpot-benchmarks-*` data during migration.

Each canonical/runtime mapping-template pair must stay byte-for-byte or
semantically in sync. The running pipeline uses copies inside
`logstash/pipeline`. A field
whose type was dynamically created in an existing index cannot be changed in
place (for example, `text` to `keyword`); install the corrected template and
roll over/create a new index. Never delete a real telemetry index without
explicit user authorization and a retention/backup decision.

### Kibana saved objects

The importer deploys 83 saved objects across exactly three source dashboards:

- `conpot-dashboard-original-soc`: 18-panel Original Conpot SOC view covering
  totals, attackers, sessions, services, map/timeline, protocol/source/port,
  lifecycle/event types, request outcomes, and a raw investigation stream.
- `conpot-dashboard-aiconpot-soc`: 28-panel AiConpot SOC view covering common
  SOC evidence plus tampering, Modbus/S7 targets, plant state/alarms, AI p95
  latency/errors/tokens/status, cache health, and a full-width investigation
  stream.
- `conpot-dashboard-comparative-benchmark`: 28-panel controlled research view
  with a synthetic-evidence warning, seven controls, success/failure/quality
  evidence, p50/p95/p99 latency, throughput/resources, direct paired Ai
  overhead, a timeline, detailed results, and reproducibility provenance.

All three dashboards restore a seven-day time range on first open. AiConpot
write/action panels accept both the current `hacker_action` taxonomy and the
historical `ICS_TAMPER_ATTACK` / `ICS_WRITE_ATTACK` mock event names.

Fresh deployments contain these three. Reusing a Kibana volume may preserve
older manually imported dashboards; the importer overwrites the three current
IDs but does not destructively delete unrelated saved objects.

NDJSON files are version-controlled source artifacts. Any dashboard edit made
only in the Kibana UI is not durable; export it back to the appropriate file,
review the diff, and verify imports.

The importer additionally upserts eight disabled-by-default Kibana detection
rules for accepted writes, write-followed-by-alarm, enumeration, cross-protocol
activity, invalid bursts, physics residuals, AI errors, and unavailable cache
providers. Enable only after reviewing local alert routing and thresholds.

## Configuration and secret handling

`.env` is loaded optionally by the `aiconpot` service using Compose `env_file`.
The suite starts with deterministic local physics when the file is absent.
This is intentional: a stale host `OPENAI_API_KEY` must not override the
project file.

| Variable | Default/meaning |
| --- | --- |
| `OPENAI_API_KEY` | Required for OpenAI; any non-empty placeholder is accepted by local compatible servers |
| `AI_MODEL` | `gpt-4o-mini` when empty or unset |
| `AI_BASE_URL` | Empty uses OpenAI; otherwise an OpenAI-compatible `/v1` endpoint |
| `STATE_FILE_PATH` | `/data/factory_state.json` |
| `CONPOT_EVENTS_LOG_PATH` | `/data/conpot_events.json`, then repository fallback |
| `CONPOT_DISABLE_PHYSICS_THREAD` | `1`, `true`, or `yes` disables the daemon loop for isolated tests |
| `CONPOT_PLANT_TELEMETRY_INTERVAL` | `30` seconds; `0` disables periodic plant observations but retains startup/alarm transitions |
| `CONPOT_HOST` | Host override used by live client scripts |
| `CONPOT_S7_PORT` | S7 client port override, default 102 |
| `KIBANA_URL` | Dashboard importer base URL, default `http://localhost:5601` |

`setup_honeypot.py` writes `OPENAI_API_KEY` and `AI_MODEL`, optionally verifies
them with a one-token request, and supports `--output` and `--no-verify`. It
does not configure `AI_BASE_URL`; local models require a manual `.env` edit as
documented in `OLLAMA.md`. When stdin is piped on Windows it uses visible
`input()` instead of `getpass` to avoid a console deadlock.

Never print `.env`. If configuration must be diagnosed, report only whether a
secret is missing, a placeholder, or configured. A key beginning with the
placeholder sentinel `YOUR_` deliberately leaves the AI client disabled.

After any `.env` change, recreate the AiConpot container:

```powershell
docker compose up -d --force-recreate aiconpot
```

`docker compose restart aiconpot` does not reload environment variables.

## Build and run workflows

### First setup

```powershell
docker compose pull
docker compose up -d
docker compose ps -a
```

If published GHCR images are unavailable or local source changes must be
included, replace the first two Docker commands with `docker compose up -d
--build`. The seven-service application starts together: five long-running
services plus the `elastic-bootstrap` and dashboard-importer one-shots. The
importer exits zero after loading all dashboards. Elastic uses roughly 1.5–2
GB RAM. Run
`python setup_honeypot.py` before Compose only when AI enrichment is wanted.

A dedicated host uses T-Pot-style restart behavior with:

```powershell
docker compose -f docker-compose.yml -f docker-compose.deploy.yml `
  up -d
```

The Conpot ports may be published immediately while the Modbus and S7 servers
are still initializing. EN/IP startup usually delays them by 20–30 seconds.
Wait for `Modbus server started` and `S7Comm server started` in
`docker compose logs aiconpot conpot-original` before diagnosing connection
failures. Process-only Docker health checks intentionally avoid probing decoy
sockets because probes would create artificial attacker sessions.

### Daily operation

```powershell
docker compose up -d
docker compose ps -a
docker compose logs -f aiconpot conpot-original
```

Useful local URLs:

- HMI: <http://localhost:8080>
- Original Conpot HTTP: <http://localhost:8081>
- Kibana: <http://localhost:5601>
- Elasticsearch health: <http://localhost:9200/_cluster/health>

### Applying different change types

| Changed artifact | Required action |
| --- | --- |
| Bind-mounted AiConpot Python file with dev overlay | `docker compose -f docker-compose.yml -f docker-compose.dev.yml restart aiconpot` |
| `.env` | `docker compose up -d --force-recreate aiconpot` |
| `Dockerfile`, dependencies, release image code | `docker compose up -d --build --force-recreate aiconpot` |
| `Dockerfile.original`, upstream ref, or stock config | `docker compose up -d --build --force-recreate conpot-original` |
| Logstash config or runtime template copy | `docker compose restart logstash` |
| Elasticsearch field mapping | restart Logstash/install template, then use a new index/rollover |
| Kibana generator/NDJSON | run `python kibana/build_dashboards.py`, then recreate `dashboard-importer` or run the host importer |
| Compose topology | `docker compose up -d` with rebuild/recreate as indicated by the diff |

Avoid `docker compose down -v` during normal work: `-v` destroys the persistent
Elasticsearch and Logstash tracking volumes.

## Verification strategy

Match verification effort to the changed layer. The minimum fork-focused
suite is:

```powershell
python -m pytest conpot/tests/test_unified_logger.py test_elk_integration.py -q
```

On this Windows laptop, native dependency installation can fail while building
`crc16` without Microsoft C++ Build Tools. The already verified fallback is to
run the tests in the Linux Conpot image:

```powershell
docker compose run --rm --no-deps --user root `
  --env CONPOT_DISABLE_PHYSICS_THREAD=1 `
  --env CONPOT_EVENTS_LOG_PATH=/tmp/conpot-test-events.json `
  --volume '.:/src' --workdir /src --entrypoint sh aiconpot `
  -lc "uv pip install --system pytest && python -m pytest conpot/tests/test_unified_logger.py conpot/tests/test_hmi_dashboard.py test_elk_integration.py test_benchmark_conpot.py -q"
```

Additional checks:

| Scope | Command/test |
| --- | --- |
| Logging, redaction, cache, protocol events | `conpot/tests/test_unified_logger.py` |
| Embedded HMI and REST contract | `conpot/tests/test_hmi_dashboard.py` |
| Compose/Logstash/mappings/Kibana artifacts | `test_elk_integration.py` |
| Paired benchmark request/result helpers | `test_benchmark_conpot.py` |
| Attack-chain offline harness | `python test_e2e_attack_pipeline.py --mode offline` |
| Adversarial redaction/schema/concurrency | `python -m pytest test_adversarial_m2.py -q` |
| Live Modbus | `python test_modbus.py` after startup delay; needs `pymodbus` |
| Live S7 | `python test_s7.py`; needs `python-snap7` |
| Full upstream/fork suite | `uv run pytest` in a complete dev environment |
| Formatting | `black --check .` or CI Black workflow |
| Template schema | CI XMLLint workflow |

The root E2E script’s current `auto/live` option detects open ports and labels
the run, but its unittest cases still exercise the in-process harness. Use
`test_modbus.py`, `test_s7.py`, direct HTTP/Elasticsearch queries, and container
logs for true live verification.

For observability changes, additionally verify:

1. appended `data/conpot_events.json` lines parse as one JSON object each;
2. no `_jsonparsefailure` tags appear in the new Elasticsearch documents;
3. expected fields have the intended mapping types;
4. Kibana saved-object import succeeds;
5. the saved dashboard API/page returns HTTP 200 and the expected panel count.

## Cross-layer change checklist

### Changing plant state or physics

- Update normalization/default state and all protocol views.
- Preserve Modbus/S7 cross-protocol equality.
- Recheck clamps, pressure coupling, alarms, persistence, and concurrency.
- Update `test_modbus.py`, `test_s7.py`, integration tests, and this file.

### Changing Modbus or S7 mappings

- Update protocol code, XML templates if applicable, HMI labels, structured
  event fields, tests, register/data-block tables here, and `LOGGING_SCHEMA.md`.
- Verify both a successful request and a realistic invalid-address response.
- Verify a write through one protocol is visible through the other.

### Adding or changing telemetry fields/events

- Update the event builder in `unified_logger.py`.
- Update both Elasticsearch template copies.
- Update Logstash type conversion/normalization if needed.
- Update `LOGGING_SCHEMA.md` with exact types and semantics.
- Update Kibana visualizations/searches and re-export/import NDJSON.
- Add schema, redaction, and live-ingestion tests.
- Remember that existing indices do not accept incompatible mapping changes.

### Changing HMI or dashboards

- HMI: update embedded HTML/JS, REST response tests, and endpoint docs.
- Kibana: make the UI change, export version-controlled NDJSON, import it into
  a clean/current Kibana, and verify saved-object references.
- Do not claim live AI metrics when `.env` contains a placeholder key.

## Engineering invariants and safety boundaries

- Protocol response paths must never block on an LLM request.
- Local physics must continue when no attacker is connected or AI is down.
- At most one AI refresh may be in flight per process.
- AI attempts must be cooldown-limited even on errors.
- Modbus and S7 must share one persisted state, not duplicate process images.
- Writes must be logged with session/source context and should queue an AI
  reaction without slowing the write response.
- Unified log records must be valid one-line JSON and must not contain secrets.
- Runtime/generation artifacts stay out of Git; preserve user work and state.
- Do not expose Elasticsearch, Kibana, or HMI directly on a public deployment.
  The current stack has no authentication/TLS and HMI CORS is permissive.
- Public deployment should expose only intentional honeypot ports and place
  management services behind firewall/VPN/reverse-proxy authentication.
- Review the supplied ILM retention, disk-watermarks, and backup plan before
  long-running Internet deployment.

## Troubleshooting knowledge

### Modbus/S7 connection closes just after startup

Usually a startup race. Docker publishes ports before Conpot finishes EN/IP
initialization. Wait 20–30 seconds and confirm listener-start messages in logs.

### OpenAI 401 after editing `.env`

The running container retains the environment from creation. Recreate it;
restart is insufficient. Compose intentionally uses `env_file` so stale shell
variables do not win over `.env`.

### AI panels are empty

Check only the safe configuration status: a placeholder/missing key leaves the
engine in rule-based standby. Plant, ICS, and cache dashboards still work. A
real key or reachable compatible `AI_BASE_URL` is required for `ai_telemetry`.

### Logstash produces `_jsonparsefailure`

Confirm the four inputs are the exact AiConpot, Original, benchmark-summary,
and benchmark-sample paths, not `*.json`. Also validate every new row is
NDJSON and inspect the four persisted sincedb checkpoints.

### New dashboard field cannot be aggregated

Check the current index mapping. Dynamic mapping may have made it `text`; a
template correction affects new indices only. Roll over/create a new index
rather than trying to change an incompatible field in place.

### Dashboard changes disappear

Kibana UI edits are stored in Elasticsearch, not Git. Export saved objects to
the repository NDJSON and re-import them as part of the change.

### Host tests cannot import dependencies

This laptop currently has Python 3.12.10 and `httpx`, but not host `openai`,
`pymodbus`, or `python-snap7`. Use the Docker test command or install a complete
3.12 toolchain including C++ build tools for `crc16`.

## Known limitations and technical debt

- AI is optional and the current laptop `.env` contains a placeholder key, so
  live model latency/token/response metrics do not accumulate until configured.
- `_trigger_ai_refresh()` persists the attempt before calculating its
  `time_delta`; because saving also updates `last_update`, the AI prompt’s
  elapsed time is usually near zero. Local physics remains correct, but this
  calculation should be reordered if the model is expected to evolve a full
  elapsed interval.
- Modbus exposes analog floats as rounded integers; S7 REALs retain precision.
- The HMI event/AI views are process-local rings, not queries against
  Elasticsearch, and are empty immediately after a Conpot restart.
- The HMI estimated AI cost is hard-coded rather than model-aware.
- Elasticsearch/Kibana security, TLS, snapshots, and alert routing are not
  configured. Management ports are loopback-only, but an Internet-facing
  deployment still needs a protected management plane and backup policy.
- The GHCR workflow exists, but the three packages are not available to users
  until this branch is committed/pushed and the workflow succeeds on GitHub;
  local `docker compose up -d --build` is the verified fallback.
- `benchmark_conpot.py` measures identical Modbus FC4 connect/read/close and
  S7comm connection/PDU-negotiation workloads. It validates AiConpot's
  Modbus/S7 process image and pressure coupling before measurement. Protocol
  write/persistence workloads, long-lived sessions, and automated AI
  disabled/success/slow/unavailable matrices remain future modules.
- `data/factory_state.json` is tracked in the current repository history even
  though it drifts at runtime. Treat changes cautiously; a future migration
  could replace it with a committed example plus an ignored runtime file.
- The Black CI workflow has historically exposed formatting drift in the PR
  branch. Run formatting checks before publishing further commits.

## Current workspace snapshot — 2026-09-01

- Active branch: `codex/elk-observability-stack`. The working tree contains
  preserved pre-existing observability/runtime edits plus the uncommitted
  dual-honeypot suite work; inspect `git status` before every change.
- The prior deployment had five long-running containers (AiConpot, pinned
  Original Conpot, Elasticsearch, Logstash, Kibana) and an importer that had
  loaded 58 older saved objects. The current source adds `elastic-bootstrap`
  and generates 83 objects with 18/28/28 panels; these new resources have not
  been applied to the live cluster in this session.
- Compose keeps project identity `aihoneypot` and reuses the existing named
  Elastic/sincedb volumes. Two empty temporary `aiconpot-suite_*` volumes made
  during migration discovery were verified unused and removed.
- Live HTTP/HMI, identical valid Modbus FC4 requests, and S7comm connection/PDU
  negotiation previously succeeded for both variants. AiConpot's Modbus/S7
  process-image and pressure-coupling preflight passed. The versioned mock
  seed source now validates 248 SOC events, 24 summaries, 384 request samples,
  184 session summaries, and 12 source summaries; it was not run against
  Elasticsearch in this session.
- The prior Kibana deployment returned the three dashboard IDs at 13/20/20
  panels. Current source integrity verifies the same three IDs at 18/28/28
  panels with 83 saved objects. Four obsolete dashboards and 20 unshared
  legacy panels were previously deleted.
- Generated Python/test caches, benchmark output, wizard-input scratch data,
  the project-local `.codex` machine configuration, and empty package metadata
  were removed. `.env`, `.venv`, plant state, mock data, source tests, and
  version-controlled dashboard artifacts were preserved.
- Latest cache-free Linux-container verification passed for unified logging,
  HMI, ELK/Compose/dashboard artifacts, and benchmark helpers. The broader
  E2E/adversarial suite remains available for a deployment-level verification.
- Host dependency installation can still fail on `crc16` without Microsoft C++
  Build Tools; the Linux-image test fallback remains authoritative.

## Roadmap / likely next steps

- Configure a real OpenAI key or local Ollama/vLLM endpoint and capture live AI
  success/error, latency, token, response, and cache metrics.
- Make the setup wizard support `AI_BASE_URL` and local-model presets.
- Fix the AI refresh elapsed-time ordering noted above.
- Add model-aware cost estimation and cache metrics to the standalone HMI.
- Extend the paired runner with S7, cross-protocol consistency, and automated
  physics-coherence workloads before collecting final thesis data.
- Validate the supplied ILM periods, then add authentication/TLS, network
  isolation, snapshot/backup, and alert-routing guidance before a 24/7 VPS
  deployment.
- Publish/verify the three GHCR packages from GitHub and pin release tags or
  digests in thesis deployments instead of relying on `latest`.
- Fine-tune an ICS/Modbus model, export GGUF, import it into Ollama, and compare
  its realism/latency/cost with hosted models.

## Durable decision history

- The 2-second physics loop is local and continuous; AI is enrichment, not the
  primary plant clock.
- AI calls are background-only, single-flight, and cooldown-limited so the
  honeypot preserves realistic PLC response timing during provider outages.
- Modbus and S7comm intentionally share the same JSON-backed process image.
- `.env` is authoritative through Compose `env_file`; this fixed recurring
  stale host-environment key failures.
- Release Compose uses self-contained pullable images; source bind mounts are
  opt-in through `docker-compose.dev.yml`.
- Structured event logging is separate from upstream Conpot session logging.
- Original Conpot is built from a fixed upstream commit and kept isolated from
  AiConpot so it remains a defensible thesis baseline.
- Logstash tails four exact NDJSON files because the data directory also
  contains multi-line persistence JSON; it must never glob the data directory.
- Operational SOC telemetry, security evidence, benchmark summaries, and raw
  benchmark samples use separate ILM data streams and must not be interpreted
  as the same evidence.
- Kibana saved objects are version-controlled NDJSON and imported through the
  API for reproducibility.
- Cache telemetry defines freshness relative to AI cooldown, making cache
  hit/miss observable even though every protocol response uses persisted state.
- Main-branch safety is explicit: PR work stays isolated until the user asks to
  merge or push it.

## Session log

### 2026-08-28 — latest GitHub integration

- Fetched GitHub and fast-forwarded the working branch from `fcaafb1` to
  `origin/main` at `7debaf2` while preserving all local uncommitted work.
- Incorporated post-merge hardening: Elasticsearch and Kibana publish only on
  `127.0.0.1`, Logstash tails only the event journal, and AI monitor comments
  print as one clean line. No changes were pushed to GitHub or local `main`.
- Recreated Elasticsearch/Kibana, restarted Logstash/Conpot, and verified all
  services on the integrated code. Compose/Python/JSON validation and 39 tests
  passed; live Modbus -> cache telemetry -> Elasticsearch succeeded, cluster
  health was green, HMI returned 200, and the unified dashboard had nine panels.

### 2026-08-24
- Analysis-only session (user asked for read/answers, no code changes).
- Current local-model status confirmed: transition NOT started. `.env` still
  `AI_MODEL=gpt-4o` with no `AI_BASE_URL` (OpenAI path); Ollama is NOT
  installed on the host. Code support (`AI_BASE_URL`) is committed and ready.
- Decision: run the local model on a VPS (laptop RAM is insufficient),
  keep the honeypot local, connect via SSH tunnel. Recommended plan:
  VPS 2 vCPU / 4-8 GB RAM, Ubuntu 22.04/24.04; `ufw allow OpenSSH` only;
  `curl -fsSL https://ollama.com/install.sh | sh` (Ollama binds 127.0.0.1:11434);
  `ollama pull llama3.2:3b`. Tunnel from laptop (keep open while honeypot runs):
  `ssh -N -L 11434:localhost:11434 root@VPS_IP`, verify with
  `curl http://localhost:11434/api/tags`. `.env` then gets
  `OPENAI_API_KEY=ollama`, `AI_MODEL=llama3.2:3b`,
  `AI_BASE_URL=http://host.docker.internal:11434/v1`
  (host.docker.internal on Docker Desktop reaches the laptop, so the
  container sees the tunnel). Then `docker compose up -d --force-recreate`
  (plain restart does NOT reload .env), wait ~30 s, `python test_modbus.py`,
  watch logs for `[AI FACTORY MONITOR]`. Rollback = remove `AI_BASE_URL` +
  force-recreate. If the tunnel drops, honeypot logs `[!] AI physics error`
  and keeps running on local math (attacker never notices: replies come
  from cache in ms).
- PR #1 analysis (`codex/elk-observability-stack`, author eurusfox-24):
  base = 8d346ba = current main HEAD, so it IS the latest version of our
  code; `git merge-tree` shows a clean conflict-free merge (effectively
  fast-forward). 4 commits, +6302/-330 across 22 files, no deletions, no
  secrets in diff (scanned for sk-...). NOT merged yet.
  - Adds `conpot/core/unified_logger.py`: NDJSON event log at
    `/data/conpot_events.json` (ICS requests, hacker actions, plant state
    changes, AI telemetry with latency/tokens), correlated by
    session_id/src_ip; API keys auto-redacted.
  - Adds ELK 8.17.0 to docker-compose (elasticsearch/logstash/kibana,
    GeoIP enrichment, ECS normalization, index template, 17 Kibana
    dashboards + `kibana/import_dashboards.py`), docs `ELK_GUIDE.md` +
    `LOGGING_SCHEMA.md`.
  - HMI dashboard grows to 4 tabs (Live SCADA, Threat Monitor, AI
    Telemetry, Thesis Evaluation vs vanilla Conpot) + REST
    `/api/state|events|ai_metrics|thesis_eval`.
  - Session context (src_ip/port, session_id) threaded from
    modbus_server/s7_server down to ai_honeypot; S7 handle() now catches
    exceptions and answers S7 error 0x8104 instead of dropping the
    connection; unknown slave ids get a proper Modbus exception; unified
    package import of ai_honeypot (single instance/lock/state); new
    `_normalize_state()` repairs old factory_state.json; import fallbacks
    for gevent/lxml/modbus_tk so host-side tests can run.
  - 58 new tests (logger 17, HMI 8, ELK 19, e2e 9, adversarial 5); all 13
    py files pass ast syntax check. Could NOT run tests on host (no gevent
    locally) - run them inside the container after merge.
  - Post-merge caveats: (1) container_name changed conpot-conpot-1 ->
    conpot-honeypot - FIXED in this file's docs; (2) ES 9200 / Kibana 5601
    bound to 127.0.0.1 - FIXED in docker-compose.yml; (3) Logstash glob
    narrowed to conpot_events.json - FIXED; (4) ELK eats ~1.5-2 GB RAM -
    documented, start honeypot alone with `docker compose up -d conpot`.
- Environment facts learned: `gh` CLI is NOT installed; the GitHub repo is
  private (API returns 404 unauthenticated); PR refs are reachable via
  `git fetch origin refs/pull/N/head` with stored credentials.

### 2026-08-19
- Added Siemens S7comm to the AI simulation (was: SZL/diagnostics only,
  read/write raised "not implemented"). `s7.py` now parses S7ANY address
  items and serves Read Var / Write Var for DB1 from the shared plant
  state; `s7_server.py` handles the new 4-tuple handle() return so
  read/write answer with Ack_Data (pdu 3) instead of userdata (pdu 7).
- Added `AI_BASE_URL` support in `ai_honeypot.py` (OpenAI-compatible
  endpoint override; empty = unchanged OpenAI behaviour; placeholder key
  "ollama" allowed when a base URL is set). Wizard untouched — local-model
  setup is a manual `.env` edit documented in `OLLAMA.md`.
- New helpers in `ai_honeypot.py`: `s7_get_sensor_floats()` (float
  precision, same AI cooldown trigger as Modbus READ_ANALOG),
  `s7_get_pump_bits()`, `s7_apply_db_write()` (pump byte -> coil path,
  sensor REALs clamped + AI reaction queued).
- New files: `test_s7.py` (python-snap7 e2e), `OLLAMA.md`. docker-compose
  now also mounts `s7comm/s7.py` + `s7comm/s7_server.py`.
- Verified end-to-end after recreate: test_modbus.py OK, test_s7.py OK
  (REAL reads, pump bit write, sensor REAL write, DB2 refused), S7 pump
  write visible as `[HACKER ACTION]` and cooling effect seen from Modbus
  (cross-protocol consistency), `[AI FACTORY MONITOR]` comment present,
  HMI dashboard 200.
- Gotcha: python-snap7 `db_write` of a full pump BYTE rewrites both pump
  bits — by design (byte 12 = both coils), logged as two HACKER ACTIONs.
### 2026-08-23 — canonical agent documentation

- Audited the repository structure, startup path, plant engine, Modbus/S7
  implementations, embedded HMI, structured logger, Compose stack, Logstash,
  Elasticsearch mappings, Kibana artifacts, tests, CI, and local runtime.
- Rebuilt `AGENTS.md` as the canonical living project context with an agent
  maintenance contract, source-of-truth hierarchy, architecture/data flow,
  repository map, exact protocol/state contracts, operational workflows,
  verification matrix, change checklists, safety invariants, troubleshooting,
  known technical debt, and current workspace snapshot.
- Removed stale machine/container/package assumptions and unrelated historical
  notes from the old session memory while preserving project decisions.

### 2026-08-23 — unified Kibana and cache telemetry

- Fetched PR #1 into local branch `codex/elk-observability-stack` without
  merging or pushing `main`; confirmed `ELK_GUIDE.md` and
  `LOGGING_SCHEMA.md` are the branch’s main operator documents.
- Built and launched Conpot, Elasticsearch 8.17.0, Logstash 8.17.0, and Kibana
  8.17.0. A gitignored placeholder `.env` keeps local physics/dashboards live
  while disabling model calls.
- Fixed Logstash’s broad `*.json` input, which incorrectly parsed
  `factory_state.json`, by targeting only `conpot_events.json`. Added generated
  telemetry to `.gitignore` and recreated the clean local test index.
- Added `cache_telemetry`, typed mappings/coercion, tests, and documentation.
  Fixed one-event-per-request recording when FC4 begins before the first valid
  sensor. Verified a live miss and hit in Elasticsearch.
- Added and imported `Conpot - Unified ICS & AI Operations`, combining attack,
  protocol, session, boiler, AI latency/token/status/response, and cache panels.
  Current bundle is 20 saved objects across four dashboards.
- Verified dashboard HTTP 200 and 39 focused tests in Linux Docker.

### 2026-08-24 — roadmap and local-model plan

- PR #1 merged (8685ae8) and post-merge fixes applied (see 2026-08-24 log).
  Optional: pull ELK images when network allows and validate the pipeline
  end-to-end (`python kibana/import_dashboards.py` after Kibana is up).
- Set up the VPS + SSH-tunnel local-model path (full step-by-step in the
  2026-08-24 session log): Ollama on VPS, `ssh -N -L 11434:...` tunnel,
  `.env` -> `AI_BASE_URL=http://host.docker.internal:11434/v1`.
- Fine-tune `unsloth/Llama-3.2-3B-Instruct` on ICS/Modbus data (Unsloth
  notebook, free Colab T4), export GGUF, import into Ollama (on the VPS),
  set `AI_MODEL` + `AI_BASE_URL` in `.env` (see `OLLAMA.md`).
- Optionally teach the wizard to offer a local-model endpoint
  (currently a manual `.env` edit).
- Long term: move the honeypot itself onto the same VPS (reachable 24/7);
  before exposing ELK there, bind 9200/5601 to localhost or enable xpack
  security.


### 2026-08-25
- User asked for a full explanation of the post-merge session: what was changed,
  what was checked, and how to read/delete the new logs.
- Verified current git state: post-merge fixes (Logstash scope, 127.0.0.1 binding
  for ES/Kibana, test updates) were committed as 12b3dd4 and pushed to origin/main.
- Tested attacker capabilities live:
  - Modbus: sensor registers are READ-ONLY; attempted write to 30001 was rejected
    (FC6 returned error). Only coils (pumps) are writable.
  - S7comm: DB1 is fully writable; successfully spoofed temperature to 88.5 degC
    via DB1.DBD0 write. Cross-protocol consistency confirmed: Modbus FC4 immediately
    returned T=88 from the same shared state. Local physics loop then gradually
    pulled it back down (~86 degC within seconds).
- Confirmed 3-source logging integrity:
  - File data/conpot_events.json (NDJSON, 97 events at the time of check)
  - HMI /api/events (in-memory deque, maxlen=200, last 48 events shown)
  - docker logs (stdout [HACKER ACTION] + [AI FACTORY MONITOR])
  All three show identical event flow; nothing was lost on container restart
  because the JSON file is host-mounted (./data).
- Explained to user (simple terms):
  - Kibana/ELK is NOT a global threat map for the whole world, it is only for THIS
    honeypot. It exists for long-term storage, fast search, GeoIP dashboards and
    thesis metrics, while HMI is just a live snapshot (last 200 events) and the
    JSON file is raw history.
  - AI is called at most once per 15 s (AI_COOLDOWN) and only when an attacker
    actually polls/reads; otherwise physics runs on local math (zero tokens).
  - Ports: 5020=Modbus/TCP, 102=S7comm/TCP, 8080=HMI HTTP. Other TCP ports
    (21,623,44818 etc.) are other Conpot protocols (FTP, IPMI, EN/IP, BACnet).
    Both Modbus and S7comm are TCP.
  - Deleting logs: Clear-Content ./data/conpot_events.json (or delete the file
    when container is stopped); the file persists across restarts by design.

### 2026-08-26
- Investigated the 9-vs-11 AI comment discrepancy properly (previous "double
  print without newline" explanation was WRONG). Real cause: the 2 "missing"
  comments belong to synthetic fixture session test-session-ai-1 (IP
  203.0.113.50) written straight into the logger/file, never through print().
  So logging is 100% correct: all 9 real AI calls print; 9 real + 2 fixtures
  = 11 in file. No bug.
- Cosmetic fix (committed 6d673a1, pushed): [AI FACTORY MONITOR] print in
  ai_honeypot.py changed from f"\n...\n" (blank-line padded) to a single
  clean line with a leading space, matching [HACKER ACTION] and
  [PHYSICS ENGINE]. Container restarted (files are bind-mounted, so restart
  reloads the module) and verified: clean single-line output in docker logs.
- Verified log integrity programmatically (not by eye): all 49 HMI buffer
  events exist in the file; HMI buffer == file tail; file strictly
  chronological; 20 HACKER ACTION in both terminal and file; 13 sessions all
  present. deque(maxlen=200) in unified_logger.py backs the HMI /api/events.
- Explained VPS sizing for local Llama-3.2-3B, fine-tune size question, and
  ELK-vs-HMI purpose (see this session answer).
### 2026-08-19 — shared S7 process image and local model support

- Added S7 DB1 Read Var/Write Var backed by the Modbus plant state, Ack_Data
  responses, realistic invalid-DB errors, session-aware action logging, and
  cross-protocol live tests.
- Added optional `AI_BASE_URL` support for Ollama, vLLM, and llama.cpp plus
  `OLLAMA.md`; hosted OpenAI behavior remains the default.
- Added `test_s7.py` and bind mounts for S7 runtime files. Verified Modbus/S7
  shared state, sensor/pump writes, DB2 refusal, live HMI, and AI commentary.

### 2026-08-12 — setup, startup race, and environment precedence

- Added/fixed the setup wizard, including safe piped-stdin behavior on Windows,
  model selection, minimal key verification, and gitignored `.env` output.
- Diagnosed the 20–30 second Modbus startup race caused by EN/IP initialization.
- Diagnosed recurring 401s as a stale Windows user environment variable and
  changed Compose to `env_file` so project configuration is authoritative.
- Established that `.env` changes require container recreation, not restart.

### 2026-08-09 — initial AI boiler integration

- Added non-blocking AI refresh, continuous local physics, persistent plant
  state, HMI, Modbus FC fixes, and host Modbus smoke testing.

### 2026-08-29 — opt-in T-Pot-style analytics packaging

- Compared the current T-Pot Compose architecture with AiConpot: separate
  Conpot/Logstash/Elasticsearch/Kibana containers, private networking, mounted
  event storage, and persistent Elasticsearch data remain the adopted pattern.
- Added the `analytics` Compose profile to Elasticsearch, Logstash, and Kibana
  and changed their restart policy from `always` to `"no"`. Plain `docker
  compose up -d` is now laptop mode; `docker compose --profile analytics up
  -d` explicitly starts the deployment-style analytics tier.
- Added `docker-compose.deploy.yml` as an explicit dedicated-host overlay that
  restores T-Pot-style `restart: always` for Elastic without changing laptop
  defaults.
- Documented one-time migration of previously created containers with `docker
  update --restart=no`, safe analytics-only stop commands, and the warning not
  to use `down -v` during normal operation.
- Verification: plain Compose resolves only `conpot`; the analytics profile
  resolves all four services. Docker Desktop was stopped, so live container
  recreation and policy migration remain to be applied the next time it runs.
- Active branch: `codex/elk-observability-stack`.

### 2026-08-29 — local Codex Elastic dashboard-builder MCP

- Installed Elastic's `example-mcp-dashbuilder` from source under the local
  Codex home and added a gitignored, project-scoped `.codex/config.toml` for
  `127.0.0.1:9200` and `127.0.0.1:5601`. No API keys or real passwords were
  written.
- Verified MCP initialization independently: 27 tools and five resources were
  discovered, including ES|QL, index/field discovery, chart creation,
  dashboard import/export, and the inline dashboard resources. The running
  Codex session still needs a reload/new session to receive the new tools.
- Live Elastic calls remain unverified because Docker Desktop 4.50.0 crashes
  while creating Windows Unix-socket reparse points. Two transient-only
  runtime directories were moved to reversible `.stale-20260829` backups; no
  containers, images, volumes, settings, or repository runtime data were
  deleted. Docker recreated the malformed socket, confirming the installed
  version remains the blocker. Winget reports Docker Desktop 4.88.1 available.
- Upstream installation caveats: the published `npx` tarball had no runnable
  executable, the Windows build needed a manual resource copy after Unix `cp`
  failed, and `npm audit` reported 21 dependency findings (13 high). No
  automatic dependency fixes were applied.
- Verification: project TOML parsed successfully, `codex mcp list` reports
  `elastic_dashbuilder` enabled, and the direct MCP handshake passed. Active
  branch: `codex/elk-observability-stack`.

### 2026-08-30 — unified SOC dashboard redesign

- Refocused `conpot-dashboard-unified-operations` as the primary SOC entry
  point and renamed it to `Conpot - Unified SOC Operations`; the three
  specialist dashboards remain unchanged for drill-down analysis.
- Added four top-row metrics for total events, unique attacker IPs, observed
  sessions, and write/tampering activity. Reorganized the 16-panel layout
  around attacker geography/timeline, protocol activity, hacker actions,
  Modbus functions, register/coil targeting, S7 DB/offset access, boiler
  impact, live sessions, AI status, and cache health.
- Removed detailed AI token/latency/commentary panels from the unified view;
  those saved objects remain available in the AI specialist dashboard.
- Updated the version-controlled NDJSON, operator guide, and integration-test
  expectations. Live Kibana verification with mock telemetry showed values in
  all four KPI cards, 16 rendered panels, zero empty-result panels, and zero
  load errors. Active branch: `codex/elk-observability-stack`.

### 2026-08-30/31 — pullable dual-honeypot suite and three-dashboard model

- Replaced the single-honeypot/optional-analytics topology with a complete
  six-service Compose suite: self-contained AiConpot, stock Original Conpot,
  Elasticsearch, Logstash, Kibana, and a one-shot dashboard importer. Preserved
  Compose project name `aihoneypot` so existing Elastic volumes survive the
  upgrade; added dev and dedicated-host overlays.
- Added a reproducible Original image pinned to upstream commit
  `32fc03bbdbbcbbb685c8d7e086210e0ecdcd7044`, isolated host storage/network,
  native JSON logging, and a Python 3.12 `setuptools<81` compatibility pin.
  Added GHCR workflows for AiConpot, Original Conpot, and dashboard importer.
- Normalized Original and Ai events with `deployment.variant`, stable stock
  request/response strings, separate sincedb checkpoints, and preserved the
  historical Ai checkpoint name to avoid replay on upgrade. Added separate
  benchmark mappings/indexes and retained exact-input protection from the
  multi-line plant state file.
- Rebuilt the saved-object source as exactly three dashboards: Original SOC
  (12 panels), AiConpot SOC (16), and comparative benchmark (12), totaling 45
  imported objects. Added deterministic generation and automatic import.
- Added `benchmark_conpot.py`, a dependency-free paired Modbus FC4 runner with
  warm-up exclusion, alternating run order, response validation, latency/error/
  throughput summaries, optional Docker resource samples, and NDJSON output.
- Verification: Compose resolved six services; all three images built locally;
  both honeypots became healthy and returned valid FC4 responses; Original HTTP
  and Ai HMI returned 200; Logstash ran all three inputs with zero observed JSON
  parse failures; paired benchmark rows were indexed for both variants; all
  three Kibana IDs returned HTTP 200 with 12/16/12 panels; 58 focused tests
  passed in the Linux image. Host `uv run pytest` remains blocked by the known
  native `crc16` compiler requirement. Active branch:
  `codex/elk-observability-stack`; nothing was merged or pushed.
- Remaining limitations: the GHCR packages require a successful GitHub run
  before pull-only installs work, the benchmark runner currently covers Modbus
  FC4 only, production Elastic authentication/TLS/retention are not yet
  configured. Four exact duplicate Ai documents from the transient local
  checkpoint migration were retained at this stage and removed only in the
  subsequent user-authorized index cleanup recorded below.

### 2026-08-31 — local dashboard, container, and artifact cleanup

- Kept the three current dashboard IDs and all 42 objects they reference;
  deleted four obsolete Conpot dashboards plus 20 unshared legacy
  visualizations/searches. Kibana now has exactly 45 relevant saved objects.
  Added the same explicit 24-object cleanup to the default importer so an
  upgrade cannot restore or retain the superseded dashboard bundle; unrelated
  Kibana objects are never pruned.
- Removed the stopped legacy `conpot-honeypot` container and unused
  `aihoneypot-conpot:latest` image after verifying `/data` was a host bind. The
  five current long-running services and one-shot importer remain in Compose.
- Per the user's explicit retention choice, deleted the three dated non-mock
  `conpot-events-*` indices and the smoke-test `conpot-benchmarks-*` index. Kept
  `conpot-events-mock-2026.08.30` intact with 224 documents and did not alter
  any system indices or the persistent Elasticsearch volume.
- Removed generated benchmark results, prior Ai/Original event logs, Python and
  pytest caches, empty egg metadata, tracked `_wizard_input.txt`, and the
  ignored project-local `.codex` configuration. Preserved `.env`, `.venv`,
  plant state, `.gitkeep` directories, source tests, and dashboard source.
  Original Conpot recreates zero-byte runtime log files while it is running.
- Verification: Docker lists only the six current Compose services (including
  the exited importer); Kibana lists exactly the three intended dashboards;
  the only `conpot-*` index is the mock dataset; both honeypots and Elastic are
  healthy. The cache-free Linux run passed 60 focused tests. Active branch:
  `codex/elk-observability-stack`; nothing was pushed.

### 2026-08-31 — complete three-dashboard mock preview and E2E repair

- Added `kibana/seed_mock_data.py`, an idempotent Bulk API seeder restricted to
  versioned `-mock-` indices. It creates 224 current-schema Original/Ai SOC
  events and 24 clearly labelled synthetic benchmark summaries while
  preserving the user's historical 224-document Ai mock index. Stable aliases
  point only to the two generated suite indices.
- Changed all three saved dashboards to restore `now-7d` through `now`, and
  expanded Ai tamper/action queries to accept `hacker_action` plus historical
  `ICS_TAMPER_ATTACK` and `ICS_WRITE_ATTACK` names. Regenerated and re-imported
  all 45 saved objects.
- Repaired the legacy E2E suite: nullable `session_id` is accepted for
  background telemetry, and saved-object checks now require the current three
  dashboard IDs instead of the deleted four-dashboard layout. Added mock-data,
  time-range, and compatibility-query integration coverage.
- Live browser verification from each normal direct dashboard URL showed
  Original 96 events, AiConpot 352 events, Benchmark 24,000 represented
  requests, zero empty-result panels, zero load failures, and zero console
  errors. Cache-free Linux verification passed all 77 focused, E2E, and
  adversarial tests. Compose and Elasticsearch remained healthy; every
  retained project index is mock-only. Active branch:
  `codex/elk-observability-stack`; nothing was pushed.

### 2026-09-01 — thesis benchmark hardening and SOC dashboard improvements

- Upgraded `benchmark_conpot.py` to runner contract 2.0: paired validated
  Modbus FC4 and S7comm connection/PDU-negotiation workloads, strict 100%
  default success threshold, AiConpot Modbus/S7 and pressure-coupling preflight,
  failure/quality fields, Docker resource samples, direct Ai-vs-Original
  deltas, and Git/host/container/upstream/AI provenance. Added matching unit,
  schema, Logstash coercion, mapping, and methodology documentation coverage.
- Expanded Original SOC from 12 to 13 panels with request outcomes by
  protocol. Expanded AiConpot SOC from 16 to 20 with alarm events, actual p95
  AI latency, AI errors, token usage, and a full-width investigation stream.
  Expanded Benchmark from 12 to 20 panels with a visible synthetic-evidence
  warning, seven research controls, failure/validation/physics analysis,
  paired latency/throughput/resource deltas, and provenance records.
- Updated the deterministic 24-row benchmark preview to mirror both measured
  protocols, expose visible failures/quality states, mark every row synthetic,
  and supply paired deltas/provenance. Recreated only its exact mock index so
  new keyword/boolean/float mappings applied. The historical mock event index
  and current 224-row event preview were preserved.
- Enabled the Python and XML quality workflows for pull requests as well as
  pushes. Updated `README.md`, `ELK_GUIDE.md`, `BENCHMARKING.md`, and this
  durable context for the release candidate behavior and remaining experiment
  modules.
- Verification: all three dashboard bundles generated and the rebuilt one-shot
  importer installed 58 saved objects; Kibana contains exactly three
  dashboards with 13/20/20 panels, all seven benchmark controls and the warning
  visible, the p95 table populated, and zero empty/load-error panels. Elastic
  was green with zero JSON parse failures and only the three intended mock
  indices. A live four-row paired Modbus/S7 smoke passed at 100% for both
  variants; the disposable live indices/files were then removed. Black passed
  and 83 focused Linux-container tests passed. Python/pytest caches were
  removed; `data/factory_state.json` runtime drift was preserved. Production
  Elastic authentication/TLS/retention and write/persistence/AI-mode benchmark
  matrices remain explicit future work. Active branch:
  `codex/elk-observability-stack`; nothing was committed, merged, or pushed.

### 2026-09-01 — Elastic observability maturation

- Added a migration-safe Elastic bootstrap service: four ILM policies and data
  streams for security, AiConpot telemetry, benchmark summaries, and raw
  request samples; plus continuous session/source transforms. It only creates
  or updates resources and does not delete or reindex existing telemetry.
- Routed Logstash's four fixed NDJSON inputs by ECS dataset, added public-IP ASN
  enrichment and ingestion-delay fields, and kept legacy event/benchmark index
  patterns readable in the three dashboards during migration.
- Added bounded `plant_observation` telemetry (startup, alarm transitions, and
  30-second default interval), process residual/alarm fields, numeric action
  fields, per-request benchmark samples and summary statistics/CI/Cohen's d.
- Regenerated exactly three dashboard bundles with 83 saved objects and
  18/28/28 panels, plus eight disabled-by-default detection rules. Expanded
  mock data includes 248 SOC events, 24 summaries, 384 samples, and entity
  summaries; it remains mock-only.
- Verification: `docker compose config --quiet`, Logstash pipeline config
  validation, template/dashboard JSON integrity checks, seed dry-run, and the
  focused Linux-container regression suite passed. No live Elasticsearch
  resources or telemetry were changed. Active branch:
  `codex/elk-observability-stack`;
  nothing was committed, merged, or pushed.

### 2026-09-01 — Elastic bootstrap and dashboard deployment

- Ran the committed bootstrap and dashboard importer against the local stack.
  Elasticsearch now has the four ILM policies/data-stream templates and the
  `conpot-sessions-v1` and `conpot-sources-v1` transforms running. Kibana
  imported 83 saved objects across the same three dashboard IDs and upserted
  eight disabled detection rules; no telemetry indices were deleted.
- Corrected two Elasticsearch 8.17 bootstrap compatibility issues discovered
  during deployment: ILM policy requests omit unsupported `_meta`, and
  transform/index existence probes use `GET` because transform endpoints reject
  `HEAD`. The correction is included in the local follow-up commit.
