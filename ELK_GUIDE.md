# AiConpot Dual-Honeypot Elastic Stack Guide

## Architecture

The Compose application runs two independently packaged honeypots and one
shared analytics tier:

```text
Internet or controlled test clients
  ├─ AiConpot protocol ports
  │    └─ structured NDJSON: /data/conpot_events.json
  └─ Original Conpot alternate protocol ports
       └─ stock JSON log: /data/original_conpot.json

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

The current ingestion path uses four exact NDJSON inputs: both honeypot security
logs, benchmark summaries, and benchmark request samples. Logstash routes them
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
| `dashboard-importer` | `aiconpot-dashboard-importer` | Installs three version-controlled bundles and disabled rules | One-shot container |

`elastic-bootstrap` runs once before Logstash. It creates or updates the ILM
policies and data-stream templates, creates versioned session/source summary
indices and aliases, then starts the two continuous transforms. It does not
delete, reindex, or roll over existing telemetry. The importer installs the
three dashboards plus disabled-by-default Elastic Security rules.

The original image is built from upstream commit
`32fc03bbdbbcbbb685c8d7e086210e0ecdcd7044`. Its JSON logger is enabled by the
packaging configuration, while protocol code remains upstream stock Conpot.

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

Kibana and Elasticsearch are loopback-only and have no authentication or TLS.
Use SSH tunneling, a VPN, or an authenticated reverse proxy for remote
administration.

The default protocol port pairs are:

| Protocol | AiConpot host port | Original host port |
| --- | ---: | ---: |
| Modbus TCP | 5020 | 5021 |
| S7comm | 102 | 1102 |
| SNMP/UDP | 161 | 1161 |
| BACnet/UDP | 47808 | 47809 |
| IPMI/UDP | 623 | 1623 |
| FTP | 21 | 2121 |
| TFTP/UDP | 69 | 6969 |
| EtherNet/IP | 44818 | 44819 |

Every port and bind address is parameterized in `docker-compose.yml`. If the
host has separate public IPs, set `AICONPOT_BIND_ADDRESS` and
`ORIGINAL_CONPOT_BIND_ADDRESS` and reuse standard ports. A single-IP host must
retain distinct ports for services using the same protocol.

## Dashboard import

`dashboard-importer` waits for the Kibana healthcheck, imports all bundled
`*.ndjson` files with overwrite enabled, and deletes the 24 explicitly known
saved objects from the superseded four-dashboard bundle. It never prunes
unrelated Kibana content. Check it with:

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
historical mock data. Every bundled dashboard restores `now-7d` to `now` when
opened. Mock benchmark values support visualization and layout work only; they
are not controlled experimental evidence.

## Dashboard 1: Original Conpot - SOC Operations

ID: `conpot-dashboard-original-soc`

This is a professional baseline SOC view using evidence stock Conpot genuinely
emits:

- total events, unique attacker IPs, sessions, and targeted services;
- attacker GeoIP map and protocol-split event timeline;
- protocol distribution and top source ranking;
- destination-port targeting and connection lifecycle;
- stock event types grouped by protocol;
- request outcomes by protocol for fast error/denial triage;
- investigation stream with session-start time and normalized raw
  request/response fields.

The upgraded view separates raw lifecycle records from protocol interactions, adds public-source ASN context, and includes continuous session/source summaries. Transform panels may be empty for up to one minute after a fresh deployment.

Stock Conpot places the session-start timestamp on every event in a session.
Logstash preserves it as `event.start` and leaves `@timestamp` as ingestion
time. This avoids modifying the baseline and keeps live event ordering useful.

## Dashboard 2: AiConpot - SOC Operations

ID: `conpot-dashboard-aiconpot-soc`

The AiConpot view retains the same SOC hierarchy and adds the enhanced evidence:

- write/tamper KPIs and hacker-action timeline;
- Modbus function codes and targeted registers/coils;
- S7 DB, offset, and function analysis;
- boiler temperature, pressure, and water-level impact;
- alarm-event count plus AI p95 latency, error count, and token total;
- AI success/error state and plant-state cache hit/miss;
- a full-width correlated attacker, protocol, action, alarm, model, and
  session investigation stream.

The request KPI is deliberately restricted to `ics_request` events, rather than counting operational AI/cache records. New panels cover accepted writes, invalid requests, ASN sources, pipeline p95 ingest delay, low-rate plant observations, physics residual violations, cache-provider availability, and transform-backed attacker sessions/sources.

Queries accept legacy AiConpot events that predate `deployment.variant`; newly
ingested records are explicitly tagged `deployment.variant=ai`.

## Dashboard 3: Original Conpot vs AiConpot - Benchmark

ID: `conpot-dashboard-comparative-benchmark`

This is a research dashboard, not an operational SOC view. It reads controlled
summaries from `metrics-conpot.benchmark-default` (and legacy
`conpot-benchmarks-*` during migration) and compares:

- request count, success rate, and throughput;
- p50, p95, and p99 protocol response latency;
- CPU and memory utilization;
- failed requests, timeouts, protocol errors, and validation/physics status;
- direct paired AiConpot latency, throughput, CPU, and memory deltas;
- run-to-run p95 latency;
- experiment, protocol, operation, workload, and concurrency details;
- runner/Git/host/container/upstream/AI reproducibility provenance.

It also shows arithmetic mean/stddev/95% confidence intervals, mean overhead, and independent-sample Cohen's d. Request-sample panels expose latency distribution, timeline, and individual outcomes; this stream has a shorter retention than summaries.

The dashboard carries a visible synthetic-evidence warning and seven controls:
Experiment, Synthetic, Variant, Protocol, Operation, Workload, and Concurrency.
Set Synthetic to `false` and select one experiment plus matching workload
dimensions before a thesis export. Performance values must come from the
bundled paired workload runner; AI inference latency is not protocol response
latency. The runner measures validated Modbus FC4 and S7comm connection/PDU
negotiation workloads and validates AiConpot's Modbus/S7 process consistency
before measurement. Run `python benchmark_conpot.py --requests 1000
--concurrency 10 --rounds 3` and see `BENCHMARKING.md` for the exact method and
NDJSON contract.

## Ingestion behavior

Logstash tails four exact paths:

1. `/usr/share/logstash/ingest/conpot_events.json`
2. `/usr/share/logstash/ingest/original/original_conpot.json`
3. `/usr/share/logstash/ingest/benchmark/benchmark_results.json`
4. `/usr/share/logstash/ingest/benchmark/benchmark_samples.json`

It must never use `*.json`: `factory_state.json` is a rewritten multi-line
snapshot, not an NDJSON event stream.

AiConpot and Original security evidence enters `logs-conpot.security-default`; low-rate Ai/cache/plant telemetry enters `metrics-aiconpot.telemetry-default`. Common fields
include `deployment.variant`, `service.name`, `observer.*`, `source.*`,
`destination.*`, `network.*`, `session.id`, `event.*`, and `event_type`.

Original request and response values vary between protocol handlers. Logstash
serializes every scalar/object form into `conpot.request_raw` and
`conpot.response_raw`, preventing Elasticsearch mapping conflicts.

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

For original Modbus, point the client at port 5021. For original S7comm, use
port 1102. AiConpot retains 5020 and 102.

For live observability validation, confirm:

1. both NDJSON files contain one JSON object per line;
2. new security documents contain the correct `deployment.variant`;
3. no `_jsonparsefailure` documents appear;
4. both index templates have the expected field types;
5. exactly three dashboards import successfully;
6. `benchmark_conpot.py` supplies validated Original/Ai rows for Modbus and
   S7comm, and paired comparison/provenance panels populate for its
   `experiment.id`.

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
