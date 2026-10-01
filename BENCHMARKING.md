# Controlled Original Conpot vs AiConpot Benchmarking

The comparative Kibana dashboard is designed for thesis evidence. It must be
fed by controlled paired runs, not by operational SOC event counts or the
synthetic preview data. No preview events are installed by Docker startup.

## Experimental rule

Run the same protocol operation, request count, concurrency, timing, client
host, and container allocation against each variant. The runner executes the
variants sequentially and alternates their order between rounds so they do not
compete for CPU and memory and order bias can be seen.

Default endpoints:

| Variant | Modbus TCP | S7comm |
| --- | ---: | ---: |
| `ai` | `localhost:5020` | `localhost:102` |
| `original` | `localhost:5021` | `localhost:1102` |

Use a warm-up phase and exclude it from recorded percentiles. Keep the
generated provenance with every thesis export: runner and Git version, dirty
state, host/Python details, container image identity, Original upstream ref,
and AiConpot model mode.

## Bundled paired runner

With both honeypots running, execute:

```bash
docker compose run --rm --build benchmark --requests 1000 --concurrency 10 --rounds 3
```

This Docker job writes to the same benchmark files that Logstash tails, and
connects directly to both honeypots on their separate Docker networks. It does
not mount the Docker socket; CPU/memory panels remain empty for these runs.
Container/Git provenance is reported as unknown when it cannot be observed.
Use the host runner below when resource sampling and Git/image provenance are
required, from the repository with Python 3.10+ and the Docker CLI installed:

```powershell
python benchmark_conpot.py --requests 1000 --concurrency 10 --rounds 3
```

The standard-library runner measures both variants with two validated workloads:

- Modbus FC4, unit 2, input registers 30001–30003, using a
  connect/read/close lifecycle;
- S7comm ISO-on-TCP connection plus COTP and S7 PDU negotiation.

Before measuring AiConpot, a read-only preflight compares its Modbus values
with the S7 DB1 process image and checks bounds and the pressure/temperature
relationship. That preflight is validation evidence; it is not included in
latency results. `--skip-correctness-checks` is available for diagnosis, but
such a run should not be used as final evidence.

Every response is validated, warm-up requests are excluded, and Docker CPU and
memory are sampled when available. The runner appends one summary row for each
variant/protocol/round and, by default, a separate sanitized request-latency
sample for every measured operation. Summaries include arithmetic mean,
standard deviation, median absolute deviation, and a normal-approximation 95%
confidence interval. Paired overhead fields are added to the AiConpot row;
the reported Cohen's d is explicitly an independent-sample pooled estimate,
not a claim that individual requests were paired.
The default `--minimum-success-rate 100` makes the command fail if any measured
row is below 100% success or fails validation. Use
`python benchmark_conpot.py --help` for endpoint, protocol, model-mode, timing,
and threshold options.

## Result file

Rows are appended as NDJSON to:

```text
data/benchmark/benchmark_results.json
```

Per-request samples are appended to:

```text
data/benchmark/benchmark_samples.json
```

Logstash tails those exact files into the `metrics-conpot.benchmark-default`
and `metrics-conpot.benchmark_samples-default` data streams. Use
`--no-request-samples` only when the shorter-lived drill-down evidence is not
needed, or `--sample-output` to select another sample file. Reuse the same
`experiment.id` only for rows belonging to one controlled comparison.

Example shape (values abbreviated):

```json
{"timestamp":"2026-09-01T12:00:00Z","event_type":"benchmark_result","experiment":{"id":"thesis-run-001","name":"paired protocol reads"},"deployment":{"variant":"ai"},"benchmark":{"round":1,"execution_order":2,"protocol":"modbus","operation":"read_input_registers","workload":"connect_read_close","concurrency":10,"request_count":1000,"successful_request_count":1000,"warmup_count":20,"timeout_seconds":2.0,"success_threshold":100.0,"latency_sample_count":1000,"latency_mean_ms":2.1,"latency_stddev_ms":0.4,"latency_ci95_low_ms":2.08,"latency_ci95_high_ms":2.12,"latency_p50_ms":1.8,"latency_p95_ms":4.2,"latency_p99_ms":7.1,"throughput_rps":648.5,"success_rate":100.0,"failure_rate":0.0,"error_count":0,"validation_status":"pass","physics_status":"pass","synthetic":false},"comparison":{"baseline_variant":"original","pair_complete":true,"latency_p95_overhead_percent":8.4,"latency_mean_overhead_percent":7.2,"latency_cohens_d":0.31,"throughput_change_percent":-2.1},"provenance":{"runner_version":"2.1.0","git_commit":"...","git_dirty":false,"image_digest":"...","upstream_ref":"...","ai_mode":"disabled","ai_model":"not_configured"}}
```

## Field contract

| Field | Type | Meaning |
| --- | --- | --- |
| `timestamp` | ISO 8601 | Result publication time |
| `experiment.id` / `experiment.name` | keyword | Stable run identifier and name |
| `deployment.variant` | keyword | Exactly `original` or `ai` |
| `benchmark.round` / `benchmark.execution_order` | integer | Paired round and order within it |
| `benchmark.protocol` / `operation` / `workload` | keyword | Exact measured workload identity |
| `benchmark.concurrency` | integer | Active client workers |
| `benchmark.request_count` / `successful_request_count` | integer | Measured attempts and successful responses |
| `benchmark.warmup_count` | integer | Excluded warm-up attempts |
| `benchmark.timeout_seconds` | float | Per-operation client timeout |
| `benchmark.success_threshold` | float | Required success percentage |
| `benchmark.duration_seconds` | float | Measured wall-clock duration |
| `benchmark.latency_sample_count` | integer | Valid measured responses underlying the summary statistics |
| `benchmark.latency_mean_ms` / `stddev` / `mad` | float | Arithmetic mean, sample standard deviation, and median absolute deviation |
| `benchmark.latency_ci95_low_ms` / `high` | float | Normal-approximation 95% confidence interval for mean latency |
| `benchmark.latency_p50_ms` / `p95` / `p99` / `max` | float | End-to-end response latency statistics |
| `benchmark.throughput_rps` | float | All completed attempts per second |
| `benchmark.successful_throughput_rps` | float | Successful operations per second |
| `benchmark.success_rate` / `failure_rate` | float | Percentages from 0–100 |
| `benchmark.error_count` / `timeout_count` / `protocol_error_count` | integer | Failure breakdown |
| `benchmark.cpu_percent` / `memory_mb` | float | Mean sampled container resources |
| `benchmark.resource_sample_count` | integer | Resource observations behind the means |
| `benchmark.consistency_passed` | boolean | Response and cross-protocol checks passed |
| `benchmark.physics_coherence_passed` | boolean | AiConpot physical relationship passed when checked |
| `benchmark.validation_status` / `physics_status` | keyword | Explicit `pass`, `fail`, or `not_applicable` status |
| `benchmark.synthetic` | boolean | `false` for runner evidence; `true` for mock preview |
| `benchmark.notes` | text | Short methodological note |
| `comparison.*` | keyword/boolean/float | Paired baseline identity and Ai latency/resource/throughput deltas |
| `provenance.*` | keyword/boolean | Runner, Git, host, Python, image, upstream, and AI-mode identity |

Each sample has `event.dataset=conpot.benchmark_samples` and records its
experiment, variant, round, protocol/workload identity, request order,
validated status, latency, and provenance. The sample stream is useful for
distribution and outlier analysis, but expires after 30 days; retain exported
summaries and provenance for thesis evidence.

## Dashboard use

Open `Original Conpot vs AiConpot - Benchmark`. It has 15 focused panels.
For thesis exports:

1. Keep `benchmark.synthetic: false` in the KQL bar.
2. Select one `Experiment`; exclude experiments named smoke, demo or review.
3. Select matching protocol, workload and concurrency. The compact chart labels
   use `C1`, `C5`, etc. for concurrent clients; expanded rows retain exact workloads.
4. Confirm zero failed requests and passing validation. Original physics is
   `not_applicable`, because the stock baseline does not implement the Ai plant.
5. Check matching rounds, request counts, warm-up and environment metadata.
6. Export trial results and provenance together. Do not hide failed trials.

Charts compare Original and Ai side by side. Values are **means of per-trial
summaries**, including p50/p95: they are not pooled request percentiles. Grouping
keeps protocols/workloads/concurrency separate, but experiment selection is still
required. CPU and memory include only trials with resource samples; an empty
panel means no eligible samples, not zero resource use. The request-sample stream
remains available for later analysis and retains its existing 30-day policy.

The page covers protocol performance, response validation, the Ai consistency
preflight, resources and provenance. Its final table maps these to RQ1–RQ4 and
identifies evidence still needed: dwell/fingerprinting scenarios, adversarial LLM
tests, operator review, actual billing and a deployment/control checklist.
Dashboards do not establish deception, adversarial robustness or compliance by
themselves. Advanced statistics remain in stored documents, not extra dashboards.

For layout review, run `python kibana/seed_mock_data.py --dashboards-only`, then
replace the benchmark KQL with `benchmark.synthetic: true`. This refreshes only
versioned demo events and the 24 summary rows in `mock-suite-v1`; it does not
create entity-summary or request-sample preview indices. The Demo rows card
makes synthetic results visible. Restore `false` before collecting/exporting
research evidence. Generated data stays in local Elasticsearch and ignored
runtime files; the NDJSON dashboard bundles contain definitions only.

## Remaining experiment modules

The current runner does not yet benchmark Modbus/S7 writes, persistence after
restart, long-lived sessions, or an automated matrix of AI disabled/successful/
slow/unavailable modes. Those are worthwhile additional thesis experiments,
but must use separate workload names and controlled procedures rather than be
mixed into the current read/negotiation rows.

Do not compare uncontrolled Internet event counts as performance measurements.
Different attackers, exposure periods, and published ports make those counts
observational rather than causal evidence.
