# Docker honeypots and Kibana dashboards

## Fresh installation

Install Docker Engine or Docker Desktop with Compose 2.24+ and make about 4 GB
of memory available to Docker. The first build downloads images, dependencies,
and pinned upstream Conpot source; Internet access is required.

```bash
docker compose up -d --build
```

Open http://localhost:5601 once Kibana is healthy. The `elastic-bootstrap` job
installs mappings and retention policies before Logstash starts; the
`dashboard-importer` job installs all three dashboards after Kibana is healthy.
Both jobs should exit with code 0. No manual import or host Python is required.
The `data-init` job prepares writable folders for the non-root honeypots.

The optional `.env` configures the AI provider. Without it, AiConpot continues
with local boiler physics and cached Modbus/S7 replies. For LLM responses, use
`python setup_honeypot.py` or create `.env` as described in `OLLAMA.md`, then
recreate `aiconpot`. Original Conpot never receives AI provider settings.

## Dashboards and sources

| Dashboard | Panels | Data source |
| --- | ---: | --- |
| AiConpot - SOC Operations | 8 | `logs-aiconpot.security-*` and `metrics-aiconpot.telemetry-*` |
| Original Conpot - SOC Operations | 12 | `logs-conpot.original-*` |
| Original Conpot vs AiConpot - Benchmark | 15 | `metrics-conpot.benchmark-*` |

The NDJSON bundles in `kibana/dashboards/` include visualizations, saved searches,
and data views. The importer uses stable IDs and overwrite mode. Rerunning it
updates the same objects and removes only explicit obsolete project objects.
Unrelated user dashboards are retained.

AiConpot records carry `deployment.variant=ai`; Original records carry
`deployment.variant=original`. Their streams are physically separate.
Operational SOC events never become benchmark measurements. A new installation
reproduces the dashboards and collects its own events; it does not inherit
this machine's attack history or private logs.

## Honeypots and persistence

`aiconpot` builds this checkout into its image. `conpot-original` builds
unmodified upstream Conpot v1.0.0 at
`c9245e6cb0fe7166298068dc983f273ad282f0de`. Both images use Python 3.14.
Its config enables native logging without adding the AI boiler to the baseline.
Each honeypot has its own protocol network. AiConpot also joins `conpot-elk-net`;
Original does not. The optional local-model override adds AiConpot to the model
network. AI dependencies come from this checkout's committed `uv.lock`;
Original dependencies are exported from the exact upstream release's `uv.lock`.

The pinned upstream source still declares version `0.6.0` internally. Native
`conpot_version` preserves that declaration, while `framework.version=1.0.0`
and the image labels identify the deployed release; `framework.declared_version`
records the discrepancy. Legacy native/enhanced records keep their original
0.6 attribution. See [migration/README.md](migration/README.md) for the verified
release boundary and deployment/rollback procedure.

| Endpoint | AiConpot | Original Conpot |
| --- | ---: | ---: |
| Modbus/TCP | 5020 | 5021 |
| S7comm | 102 | 1102 |
| Web | 8080 (AI HMI) | 8081 (stock HTTP decoy) |

Other ports and environment overrides are in `docker-compose.yml`.
Kibana 5601, Elasticsearch 9200, and AI HMI 8080 bind to localhost.
On a remote VM, access them through an SSH tunnel or VPN. Honeypot protocol
ports bind to all interfaces by default. Management authentication is disabled;
keep those interfaces private.

Logstash tails these exact files:

| Host file | Purpose | Stream |
| --- | --- | --- |
| `data/conpot_events.json` | AI structured events | AI security or telemetry |
| `data/aiconpot_native.json` | AI native protocol/session events | AI security |
| `data/original/original_conpot.json` | Original protocol/session events | Original security |
| `data/benchmark/benchmark_results.json` | Paired trial summaries | Benchmark summaries |
| `data/benchmark/benchmark_samples.json` | Request measurements | Benchmark samples |

`data/factory_state.json` is plant state, not an event feed. Runtime files are
Git-ignored and excluded from builds. Elasticsearch uses persistent `es_data`;
Logstash offsets and queue use `logstash_sincedb`. The normal Compose project
name stays `aihoneypot`, preserving the existing named-volume identities.
Restarts preserve them. The parser accepts both native schemas: v1 uses
`event_time` for the event clock and `session_time` for session start; older
native records retain their legacy session timestamp and ingestion-time event
clock. Variable request/response/data/error payloads become stable raw text fields
without inferring native request success. Bootstrap installs new templates and
adds missing migration fields to existing backing indices without rewriting
historical records or resetting file offsets.
Retention is 90 days for security, 60 days for AI telemetry, 10 years for
benchmark summaries, and 30 days for request samples. Host logs need separate
rotation/archive planning for long deployments.

## Generate and verify telemetry

Allow about 30 seconds for protocol startup. Attacker connections generate
logs for their respective honeypot. Select a Kibana time range containing
the events. Empty panels on a fresh installation are expected until matching
events exist. Private IP addresses have no public GeoIP location.
The HMI's Thesis Evaluation tab shows **Not evaluated** for unsupported v1
comparisons and returns null scores. Historical illustrative score constants
were not measured benchmarks. New measurements populate only their measured
metrics, and historical 0.6 results remain distinguishable by framework release.

Generate controlled comparison measurements explicitly:

```bash
docker compose run --rm --build benchmark --requests 100 --concurrency 2 --rounds 1
```

The Docker job measures Modbus and S7 negotiation, validates responses, and
writes summaries and samples for Logstash. It does not mount the Docker socket
or sample CPU/memory. Use the host runner in `BENCHMARKING.md` when resource
sampling and Git/image provenance are required. Startup never seeds results.

Check startup and ingestion:

```bash
docker compose ps -a
docker compose logs elastic-bootstrap dashboard-importer
docker compose logs --tail 100 aiconpot conpot-original logstash
```

Reinstall the versioned dashboards after editing:

```bash
docker compose run --rm --build dashboard-importer
```

Use `docker compose stop` to stop while retaining telemetry.
Use `docker compose up -d --build aiconpot conpot-original` for honeypots only.
Change port overrides if a host port is occupied. Inspect bootstrap or Logstash
logs when panels remain empty despite traffic.

For a read-only check of installed panels, references, data views, and source
separation, run `python verify_docker_package.py`. After generating traffic and
measured comparisons, add `--require-events --require-benchmark`.
