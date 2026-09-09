# AiConpot Dual-Honeypot Elastic Stack Guide

## Architecture

The Compose application runs two independently packaged honeypots and one
shared analytics tier:

```text
Internet or controlled test clients
  ├─ AiConpot protocol ports
  │    ├─ structured NDJSON: /data/conpot_events.json
  │    ├─ native Conpot JSON: /data/aiconpot_native.json
  │    └─ troubleshooting text: /data/aiconpot.log
  └─ Original Conpot alternate protocol ports
       ├─ stock JSON: /data/original/original_conpot.json
       └─ troubleshooting text: /data/original/original_conpot.log

Host ./data (read-only in Logstash)
  ├─ Security logs → logs-conpot.security-default
  │    └─ deployment.variant = ai | original
  ├─ AI/cache/plant observations → metrics-aiconpot.telemetry-default
  ├─ benchmark/benchmark_results.json → metrics-conpot.benchmark-default
  └─ benchmark/benchmark_samples.json → metrics-conpot.benchmark_samples-default

Elasticsearch 8.17.0 with ILM data streams and session/source transforms
  └─ Kibana 8.17.0
       ├─ Original Conpot - SOC Operations
       ├─ AiConpot - SOC Operations
       └─ Original Conpot vs AiConpot - Benchmark
```

The honeypots use separate Docker bridge networks. Logstash does not connect to
either honeypot; it reads their persisted event files. Only Logstash, Kibana,
Elasticsearch, and the one-shot dashboard importer share the analytics network.

## Services and persistence

The current ingestion path uses five exact NDJSON inputs: AiConpot structured
and native events, Original native events, benchmark summaries, and benchmark
request samples. Logstash routes them
to four managed data streams: `logs-conpot.security-default`,
`metrics-aiconpot.telemetry-default`, `metrics-conpot.benchmark-default`, and
`metrics-conpot.benchmark_samples-default`.

| Compose service | Container | Role | Persistence |
| --- | --- | --- | --- |
| `aiconpot` | `aiconpot-honeypot` | AI boiler, Modbus/S7 shared state, other decoys, HMI | `./data:/data` |
| `conpot-original` | `conpot-original` | Pinned unmodified upstream baseline | `./data/original:/data` |
| `elasticsearch` | `conpot-elasticsearch` | Security and benchmark indices | `es_data` |
| `logstash` | `conpot-logstash` | Four exact file inputs, ECS normalization, GeoIP and ASN | `logstash_sincedb` |
| `kibana` | `conpot-kibana` | Saved dashboards and investigations | Elasticsearch |
| `dashboard-importer` | `aiconpot-dashboard-importer` | Installs three version-controlled dashboard bundles and disabled rules | One-shot container |

`elastic-bootstrap` runs once before Logstash. It creates or updates the ILM
policies and data-stream templates. Session/source summary transforms are
optional and are skipped by the normal Compose startup because none of the
dashboards use them. The importer installs the two SOC dashboards and the
Benchmark dashboard plus disabled-by-default Elastic Security rules.

The original image is built from upstream commit
`32fc03bbdbbcbbb685c8d7e086210e0ecdcd7044`. Its JSON logger is enabled by the
packaging configuration, while protocol code remains upstream stock Conpot.
AiConpot uses the same native logger through the mounted `config/aiconpot.cfg`;
its custom structured journal continues alongside it. The two plain-text logs
are retained on the host for troubleshooting and are not indexed, avoiding
duplicate dashboard records and service-startup noise.

## Installation

### Prebuilt images

```bash
git clone https://github.com/Wong2023/ai-conpot-honeypot.git
cd ai-conpot-honeypot
docker compose pull
docker compose up -d
```

If GHCR packages are private, authenticate first with a GitHub package token or
build locally. Anonymous pulls require the three GHCR packages to be public.

### Local image build

```bash
docker compose up -d --build
```

The original image build fetches only the pinned upstream commit. The AiConpot
and dashboard-importer images are built from this checkout.

### Development source mounts

```bash
docker compose -f docker-compose.yml -f docker-compose.dev.yml up -d --build
```

Use this overlay only for development. The default deployment deliberately does
not depend on host Python source files.

### Dedicated-host restart policy

```bash
docker compose -f docker-compose.yml -f docker-compose.deploy.yml up -d
```

This changes both honeypots and the three persistent Elastic services from
`unless-stopped` to T-Pot-style `always`. The dashboard importer remains a
successful one-shot job.

Do not run `docker compose down -v` during normal operation; `-v` deletes
Elasticsearch history and Logstash ingestion offsets.

## Access and default ports

Management endpoints:

- Kibana: <http://localhost:5601>
- Elasticsearch: <http://localhost:9200>
- AiConpot HMI: <http://localhost:8080>
- Original Conpot HTTP decoy: <http://localhost:8081>

Kibana, Elasticsearch, and the HMI are loopback-only by default and have no
authentication or TLS. Use SSH tunneling, a VPN, or an authenticated reverse
proxy for remote administration. `AICONPOT_HMI_BIND_ADDRESS` is separate from
the public decoy bind address.

The default protocol port pairs are:

| Protocol | AiConpot host port | Original host port |
| --- | ---: | ---: |
| Modbus TCP | 5020 | 5021 |
| S7comm | 102 | 1102 |
| SNMP/UDP | 161 | 1161 |
| BACnet/UDP | 47808 | 47809 |
| IPMI/UDP | 623 | 1623 |
| FTP | 2120 | 2121 |
| TFTP/UDP | 69 | 6969 |
| EtherNet/IP | 44818 | 44819 |

Every port and bind address is parameterized in `docker-compose.yml`. If the
host has separate public IPs, set `AICONPOT_BIND_ADDRESS` and
`ORIGINAL_CONPOT_BIND_ADDRESS` and reuse standard ports. A single-IP host must
retain distinct ports for services using the same protocol. Set
`AICONPOT_FTP_PORT=21` on a dedicated sensor when standard FTP exposure is
required; the default 2120 avoids common workstation port conflicts.

For a two-IP deployment, use `docker-compose.dual-ip.yml`. It replaces the
base port list and exposes HTTP 80, FTP 21, Modbus 502, S7comm 102, SNMP 161,
BACnet 47808, IPMI 623, TFTP 69 and EtherNet/IP 44818 on each honeypot's own
host IP. Both IP addresses must already be assigned to the Docker host:

```bash
AICONPOT_DEPLOY_IP=192.0.2.10 \
ORIGINAL_CONPOT_DEPLOY_IP=192.0.2.11 \
docker compose -f docker-compose.yml -f docker-compose.dual-ip.yml up -d
```

The overlay refuses to resolve when either address is missing, which prevents
both variants from accidentally claiming the same wildcard host ports.

## Dashboard import

`dashboard-importer` waits for the Kibana healthcheck, imports both bundled
`*.ndjson` files with overwrite enabled, and deletes only explicitly listed
saved objects from superseded dashboard layouts. It never prunes unrelated
Kibana content. Check it with:

```bash
docker compose logs dashboard-importer
```

For development, the same process can be run from the host:

```bash
python kibana/import_dashboards.py --url http://localhost:5601
```

Saved objects are generated deterministically by:

```bash
python kibana/build_dashboards.py
```

The importer also creates or updates eight custom Elastic Security rules. They are disabled by default; review their sources before enabling them.

Any UI-only Kibana edit is not durable. Reproduce the change in the generator,
rebuild the NDJSON, inspect the diff, and re-import it.

## Mock-only dashboard preview

To populate every panel without creating live attack traffic, run:

```bash
python kibana/seed_mock_data.py --url http://localhost:9200
python kibana/import_dashboards.py --url http://localhost:5601
```

The idempotent seeder uses deterministic IDs and the Bulk API. It writes only
to mock-only event, benchmark-summary, benchmark-sample, session-summary, and source-summary indices (all containing `-mock-`), with
non-dashboard aliases `aiconpot-mock-events-current` and
`aiconpot-mock-benchmarks-current`. Existing real indices are never modified.
Use `--dry-run` to validate 248 event documents, 24 benchmark summaries, 384 request samples, and derived entity summaries
without contacting Elasticsearch.

The synthetic data covers stock lifecycle/protocol evidence, current AiConpot
ICS/AI/cache events, and both benchmark variants. AiConpot panels also accept
the older `ICS_TAMPER_ATTACK` and `ICS_WRITE_ATTACK` event names retained in
historical mock data. SOC dashboards restore the last 24 hours, refresh every
30 seconds, and filter `soc.evidence: recorded` by default. This presentation
field classifies mock-named indices as `demo`; it does not claim that other
traffic is hostile (authorized script traffic is also recorded evidence).
To review stored mock events, use `soc.evidence: demo` and an appropriate time
range. The activity strip always excludes mock indices regardless of that
selection. Benchmark summaries have a dedicated third dashboard, which defaults
to `benchmark.synthetic: false`; mock values are never thesis evidence.

## Dashboard 1: Original Conpot - SOC Operations

ID: `conpot-dashboard-original-soc` — 12 panels.

The baseline view uses native Conpot JSON evidence plus Logstash GeoIP/ASN:
protocol interactions, source IPs, sessions, services, timeline, map, source/ASN
rankings, destination ports, connection events and a seven-column investigation
table. Expand a row for native session start, session ID, source port and full
request/response evidence. The live strip uses a fixed last-five-minute window.
The connection chart excludes protocol interactions and normalizes native and
preview labels into Connection accepted, Connection lost, Closed normally,
Terminated, and Timed out. It counts native JSON events in the selected time
range, not completed connection cycles or a connection success rate.
Both SOC dashboards use the same Protocol Requests Over Time line-chart model:
the horizontal axis is date/time with an automatic interval based on the
dashboard time range, the vertical axis is request-event count, and each
protocol has its own colored line. Connection lifecycle events are excluded;
Original uses native request evidence, while AiConpot uses its structured
Modbus/S7 events plus native evidence for other protocols without double
counting Modbus/S7. Empty buckets remain visible and tooltips provide exact
bucket times.

Original protocol code is unmodified. Its native timestamp repeats session start,
so received-time timelines cannot establish precise attacker dwell time. Original
success/failure is not inferred. Protocol distribution, top sources and destination
ports use the same request-only population as the protocol-interaction KPI;
connection records remain in the dedicated Connection Events panel and raw table.

## Dashboard 2: AiConpot - SOC Operations

ID: `conpot-dashboard-aiconpot-soc` — 20 panels.

Eight readable KPI cards show protocol requests, source IPs, sessions, write operations,
accepted writes, invalid requests, alarm-active samples and physics residuals.
The rest shows GeoIP/ASN, activity over time, Modbus operations and targets,
S7 targets, manipulation, AI errors, cache/provider availability, boiler trends
and a seven-column investigation table with expandable raw evidence.

The general request, source, map and timeline views combine structured Modbus/S7
events with native request evidence from the remaining Conpot protocols. Native
Modbus/S7 request copies are excluded from those counts to prevent duplication.
The investigation stream retains all native records, including connection
lifecycle entries. Native rows fall back to the recorded event action, service
port and response-presence labels while preserving the original payload on expand.

The investigation table's **What changed** column translates recorded pump
values into ON/OFF transitions and sensor values into units plus signed changes.
Water-level differences use percentage points (`pp`). Repeated values are marked
unchanged. Reads show `Read only`; native requests state that no plant delta was
recorded; connection records are labelled as connection events, and rejected
requests are explicit. This presentation does not join separate events or infer
a physical change from an accepted write.

Accepted Writes counts only `ics_request` records with `ics.write_accepted=true`;
related action/state records are excluded. S7 may log per item, so this is not a
packet or incident count. The Current Plant Alarm State card shows the latest
recorded plant observation in range; the fixed activity strip still counts
alarm-active samples in its five-minute window. AI errors alone are not LLM
security failures.

The boiler chart has separate temperature (°C), pressure (bar) and water-level (%)
scales, with dashed alarm thresholds. It shows bucket means of recorded plant
observations; gaps and empty results are not invented as zero. It follows the
dashboard time range but intentionally ignores the dashboard query and all filter
pills so plant-wide impact remains visible during attacker triage. Mock
observations are excluded from this operational context panel. The serving-mode table translates
cache/provider booleans into plain language and makes clear when local physics is
active without an AI client.

Both SOC pages default to their own variant plus `soc.evidence: recorded`.
For preview, change only `recorded` to `demo` in the KQL bar. Private Docker IPs
have no meaningful GeoIP/ASN location; empty attribution panels are expected.
GeoIP identifies the observed network address, not a person behind a proxy/VPN.
Presentation-only runtime fields add readable operation, target, change and result
labels; raw fields remain available in expanded rows.

## Dashboard 3: Original Conpot vs AiConpot - Benchmark

ID: `conpot-dashboard-comparative-benchmark` — 15 panels.

The bachelor-thesis view contains a short evidence guide, measured requests,
trial summaries, failures, demo-row count, side-by-side p50/p95/throughput/success
charts, CPU/memory, validation/physics status, trial results, provenance and
an RQ1–RQ4 evidence-coverage table. SOC performance cards were retired.

The default filter is `benchmark.synthetic: false`. Select one experiment,
protocol/workload and concurrency before interpreting results. Summary cards,
comparison charts and the validation table deduplicate replayed storage copies by
`event.id`; raw tables show that ID so copies remain auditable. The chart values
are means of unique per-trial summaries, including p50/p95, not pooled percentiles.
CPU/memory panels require resource samples. An empty resource panel is not zero.
Smoke/review experiments must also be excluded from thesis exports.

The benchmark data view excludes `conpot-benchmarks-samples-*`, so raw samples
cannot mix into summary charts. Full statistical/sample evidence remains stored
under the existing retention policy without adding visible statistical panels.
See [BENCHMARKING.md](BENCHMARKING.md) for procedures and research limitations.

## Field and leftover-data review

Discover's Available, Empty and Meta fields are field groups, not index counts.
Empty fields may be reserved by the schema, absent in a selected variant/time
range, or depend on an inactive AI provider. They are not automatically obsolete.
Deleting a mapping is not a safe way to clean the Discover sidebar.

The 2026-09-05 review removed one obsolete historical mock index, rebuilt the two
current demo indices with current mappings, and removed two failed, empty,
unused entity transforms/indices after backup. All four real data streams and
system indices were retained. The bootstrap now leaves the optional entity
transforms absent unless `--with-transforms` is passed. Their existing count
mappings still require correction before they should be enabled.

Run `python kibana/audit_dashboard_data.py` for a read-only source/live, field-type,
reference and ingestion audit. Its detailed JSON report goes to ignored
`data/benchmark/dashboard-review-audit.json`.

## Activity warnings and dark presentation

SOC activity strips are native Kibana Vega visualizations, not enabled SIEM
detection rules. They use a fixed `now-5m` to `now` window over non-mock records,
independent of the dashboard's historical time picker and source/protocol filters.
This is stated on the panel. Normal activity is teal, invalid requests amber,
and manipulation/alarm observations red; zero is neutral, not a green health
certificate. AiConpot also displays plant telemetry as fresh when its most
recent recorded observation is at most 90 seconds old, stale when older, and no
data when absent. The HMI independently marks its persisted process state stale
after six seconds without a physics update.
The strip needs an open, refreshing dashboard. Logs continue to be collected
while the browser is closed; no notification, acknowledgement, sound, blocking,
or background alert record is created. All eight detection rules stay disabled.

Enable the native dark theme explicitly for the current Kibana space:

```powershell
python kibana/import_dashboards.py --no-legacy-cleanup --skip-detection-rules --dark-mode
```

This changes only the space theme setting, not other Kibana preferences. New
imports retain short titles, consistent spacing, seven-column investigation
tables, and source/protocol controls. Before overwriting live saved objects,
export a backup if there could be manual UI changes.

## Ingestion behavior

Logstash tails five exact NDJSON paths:

1. `/usr/share/logstash/ingest/conpot_events.json`
2. `/usr/share/logstash/ingest/aiconpot_native.json`
3. `/usr/share/logstash/ingest/original/original_conpot.json`
4. `/usr/share/logstash/ingest/benchmark/benchmark_results.json`
5. `/usr/share/logstash/ingest/benchmark/benchmark_samples.json`

It must never use `*.json`: `factory_state.json` is a rewritten multi-line
snapshot, not an NDJSON event stream. Logstash uses a bounded 512 MB persistent
queue and 256 MB dead-letter queue in its existing data volume. Both honeypot
containers also rotate their Docker stdout logs at 10 MB with three files.

AiConpot structured/native and Original native security evidence enters `logs-conpot.security-default`; low-rate Ai/cache/plant telemetry enters `metrics-aiconpot.telemetry-default`. Common fields
include `deployment.variant`, `service.name`, `observer.*`, `source.*`,
`destination.*`, `network.*`, `session.id`, `event.*`, and `event_type`.

Native Conpot request and response values vary between protocol handlers. Logstash
serializes every scalar/object form into `conpot.request_raw` and
`conpot.response_raw`, preventing Elasticsearch mapping conflicts.

The ordinary text journals remain available at `data/aiconpot.log` and
`data/original/original_conpot.log`. Use them for startup failures, protocol
parser messages and service-level troubleshooting. They are intentionally not
sent to Elasticsearch because much of that content overlaps the native JSON
events and does not carry reliable session fields.

Benchmark summaries enter `metrics-conpot.benchmark-default`; per-request samples enter `metrics-conpot.benchmark_samples-default`. Data streams retain security evidence for 90 days, operational telemetry for 60 days, summaries for 10 years, and samples for 30 days.

## Verification

Static and focused verification:

```bash
docker compose config --quiet
python kibana/build_dashboards.py
python -m pytest conpot/tests/test_unified_logger.py conpot/tests/test_hmi_dashboard.py test_elk_integration.py test_benchmark_conpot.py -q
```

If native Windows dependencies are incomplete, run tests inside the AiConpot
image:

```bash
docker compose run --rm --no-deps --user root \
  --volume '.:/src' --workdir /src --entrypoint sh aiconpot \
  -lc "uv pip install --system pytest && python -m pytest conpot/tests/test_unified_logger.py test_elk_integration.py -q"
```

After startup:

```bash
docker compose ps -a
docker compose logs dashboard-importer
python test_modbus.py
```

For a bounded wire-to-dashboard smoke with pump restoration:

```powershell
python -B kibana/verify_live_dashboards.py
```

It creates real authorized Modbus test traffic to both local honeypots, rejects
an unsupported register write, restores the prior cooling-pump setting, verifies
fresh ingestion and display fields, and checks the activity-strip queries. Test
events are retained; do not call them Internet attacks. Invalid or unconfigured
Modbus unit IDs now emit structured error evidence in both TCP and serial modes.

For original Modbus, point the client at port 5021. For original S7comm, use
port 1102. AiConpot retains 5020 and 102.

For live observability validation, confirm:

1. both NDJSON files contain one JSON object per line;
2. new security documents contain the correct `deployment.variant`;
3. no `_jsonparsefailure` documents appear;
4. both index templates have the expected field types;
5. exactly three dashboards import successfully;
6. `benchmark_conpot.py` supplies validated, non-synthetic Original/Ai rows for
   Modbus and S7comm, and the compact cards populate on the matching SOC views.

## Production hardening

The bundled stack is appropriate for development, demonstration, and isolated
research deployments. Before continuous Internet exposure:

- place management ports behind authentication and TLS;
- review the bundled ILM retention periods against your research, legal, and disk requirements before exposure;
- monitor free disk space and container health;
- back up Elasticsearch and raw event files;
- isolate decoy networks from trusted systems;
- use separate public IPs for a cleaner two-honeypot comparison;
- never place real credentials, documents, or production data in a honeypot.
