# AiConpot Security Analytics Suite

AiConpot is a cyber-physical industrial boiler honeypot based on
[MushMush Foundation Conpot](https://github.com/mushorg/conpot). This repository
packages a reproducible stock Conpot baseline, the AI-augmented fork, and a
shared Elastic/Kibana analytics tier as one Docker Compose application.

The default installation creates three Kibana dashboards:

1. **Original Conpot - SOC Operations** — native stock JSON evidence, source IPs,
   sessions, protocols, services, connection lifecycle, GeoIP/ASN and investigation.
2. **AiConpot - SOC Operations** — the unified operator page: latest boiler
   state, selected-range plant history with recorded-write markers, control
   changes, source/service/ICS-target triage, serving mode, session recaps and
   raw evidence.
3. **Original Conpot vs AiConpot - Benchmark** — controlled response time,
   reliability, throughput, CPU/memory, validation and reproducibility evidence,
   with a practical guide to the four thesis research areas.

SOC views default to recorded evidence; the benchmark defaults to non-synthetic
results. Demo data is optional and is never a thesis result. See
[kibana/DASHBOARD_REVIEW.md](kibana/DASHBOARD_REVIEW.md) for the current review.

## One-command deployment

Docker Compose 2.24 or newer is required for the optional `.env` file syntax.

```bash
git clone https://github.com/Wong2023/ai-conpot-honeypot.git
cd ai-conpot-honeypot
docker compose pull
docker compose up -d
```

To run the dashboard version in this checkout, including branch changes that
have not yet been published as GHCR images, build locally:

```bash
docker compose up -d --build
```

The dashboard importer waits for Kibana, installs all three saved-object bundles,
and removes only explicitly listed objects from superseded dashboard layouts.
Unrelated Kibana content is left untouched. AI
credentials are optional: without `.env`, AiConpot runs deterministic local
physics and serves cached protocol responses normally. Run
`python setup_honeypot.py` before Compose only when model enrichment is wanted.

Open:

- Kibana: <http://localhost:5601>
- AiConpot HMI: <http://localhost:8080>
- Original Conpot HTTP decoy: <http://localhost:8081>
- Elasticsearch health: <http://localhost:9200/_cluster/health>

Elasticsearch, Kibana, and the unauthenticated HMI bind only to loopback by
default. Do not expose ports 5601, 9200, or 8080 publicly.

## Default protocol endpoints

| Protocol | AiConpot | Original Conpot |
| --- | ---: | ---: |
| Modbus TCP | `5020/tcp` | `5021/tcp` |
| Siemens S7comm | `102/tcp` | `1102/tcp` |
| HTTP/HMI | `8080/tcp` | `8081/tcp` |
| SNMP | `161/udp` | `1161/udp` |
| BACnet | `47808/udp` | `47809/udp` |
| IPMI | `623/udp` | `1623/udp` |
| FTP | `2120/tcp` | `2121/tcp` |
| TFTP | `69/udp` | `6969/udp` |
| EtherNet/IP | `44818/tcp` | `44819/tcp` |

Every host port and bind address can be overridden through Compose environment
variables. `AICONPOT_HMI_BIND_ADDRESS` controls the HMI separately. A dedicated
sensor can set `AICONPOT_FTP_PORT=21`; the high default avoids collisions with
host FTP services during laptop development. On a server with two public IP
addresses, bind each honeypot to its own address and use standard protocol ports
for both. On one IP, the alternate baseline ports prevent collisions.

## Images and deployment modes

The repository publishes or builds three project images:

- `ghcr.io/wong2023/aiconpot-honeypot:latest`
- `ghcr.io/wong2023/conpot-original:latest`
- `ghcr.io/wong2023/aiconpot-dashboard-importer:latest`

The stock baseline is built from pinned upstream Conpot commit
`32fc03bbdbbcbbb685c8d7e086210e0ecdcd7044`. Pinning prevents upstream changes
from silently altering thesis results.

The default Compose file uses immutable image contents. Developers who need
hot-reloaded source mounts can run:

```bash
docker compose -f docker-compose.yml -f docker-compose.dev.yml up -d --build
```

A dedicated host can additionally apply T-Pot-style `restart: always` policy:

```bash
docker compose -f docker-compose.yml -f docker-compose.deploy.yml up -d
```

## Run a paired comparison

After both honeypots are ready, populate the compact benchmark sections with a
controlled paired experiment:

```bash
python benchmark_conpot.py --requests 1000 --concurrency 10 --rounds 3
```

The runner measures the same validated Modbus FC4 and S7comm connection/PDU
negotiation workloads against each variant, alternates execution order between
rounds, excludes warm-up traffic, performs AiConpot cross-protocol/physics
preflight checks, and appends paired summaries, per-request latency samples,
and provenance for Logstash. It requires 100% successful validated responses
by default.

## Preview the dashboards with mock data

For dashboard design or screenshots without generating live attacks or thesis
measurements, seed the deterministic mock-only suite:

```bash
python kibana/seed_mock_data.py --url http://localhost:9200
python kibana/import_dashboards.py --url http://localhost:5601
```

This upserts 248 SOC events spanning Original Conpot and AiConpot, 24 paired
benchmark summaries, 384 request samples, and derived session/source summaries.
It writes only versioned indices containing `-mock-` in their names and leaves
real telemetry untouched. The SOC dashboards open on the last 24 hours and
refresh every 30 seconds. Embedded benchmark cards are hard-filtered to
`benchmark.synthetic: false`, so mock benchmark rows never populate the
thesis-facing values. Compare only matched experiment, protocol, workload,
concurrency, request-count, and round records.

## Telemetry

- AiConpot structured NDJSON: `data/conpot_events.json`
- AiConpot native Conpot NDJSON: `data/aiconpot_native.json`
- AiConpot troubleshooting log: `data/aiconpot.log`
- Original Conpot NDJSON: `data/original/original_conpot.json`
- Original troubleshooting log: `data/original/original_conpot.log`
- Paired benchmark results: `data/benchmark/benchmark_results.json`
- Paired benchmark request samples: `data/benchmark/benchmark_samples.json`
- Elasticsearch security data stream: `logs-conpot.security-default`
- Elasticsearch AiConpot telemetry stream: `metrics-aiconpot.telemetry-default`
- Elasticsearch thesis streams: `metrics-conpot.benchmark-default` and
  `metrics-conpot.benchmark_samples-default`

An idempotent startup bootstrap installs ILM retention (90 days for security,
60 days for operational telemetry, 10 years for benchmark summaries, and 30
days for raw request samples) plus mappings. Optional session/source transforms
are installed only with `elasticsearch/setup_resources.py --with-transforms`;
the dashboards do not require them. Legacy `conpot-events-*` and
`conpot-benchmarks-*` remain readable during migration.

See [ELK_GUIDE.md](ELK_GUIDE.md) for operation and dashboard details,
[LOGGING_SCHEMA.md](LOGGING_SCHEMA.md) for normalized security fields, and
[BENCHMARKING.md](BENCHMARKING.md) for the controlled-result contract and
`benchmark_conpot.py` command.

## Safety

This stack intentionally exposes honeypot services. Deploy it only on an
isolated host or network segment with appropriate firewalling. Keep management
interfaces behind loopback, a VPN, or an authenticated reverse proxy. Configure
retention, backups, monitoring, and disk limits before continuous Internet use.

## AI agent project context

Before changing this fork, coding agents must read [AGENTS.md](AGENTS.md)
completely and update its durable project context after material changes.

## License

GPL-2.0-only, matching upstream Conpot.
