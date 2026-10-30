# Controlled Original Conpot vs AiConpot Benchmarking

The comparative Kibana dashboard is designed for thesis evidence. It must be
fed by controlled paired runs, not by operational SOC event counts or the
synthetic preview data. No preview events are installed by Docker startup.

The current pair uses Conpot v1.0.0 at
`c9245e6cb0fe7166298068dc983f273ad282f0de`. Historical 0.6 measurements are kept
with their original framework labels and must not be presented as v1 results.
Stock v1 supports S7 memory reads/writes; the current matched S7 workload still
measures connection and PDU negotiation only.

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
state, host/Python details, container image identity, framework release and
upstream revision, application source revision, and AiConpot model mode.
The upstream Original source declares `0.6.0` internally despite the v1 release;
use the exact source pin and image framework labels to identify that build.

## Bundled paired runner

With both honeypots running, execute:

```bash
docker compose run --rm --build benchmark --requests 1000 --concurrency 10 --rounds 3
```

This Docker job writes to the same benchmark files that Logstash tails, and
connects directly to both honeypots on their separate Docker networks. It does
not mount the Docker socket; CPU/memory panels remain empty for these runs.
Container/Git provenance is reported as unknown when it cannot be observed.
A configured framework ref is explicitly labelled `configured_build_ref`;
observed image framework labels use `image_labels`. The former alone is not
runtime image verification.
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
and threshold options. For isolated deployments, set `--ai-container` and
`--original-container` to the actual test container names so resource sampling
and image inspection cannot accidentally target the normal deployment.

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

Illustrative current-contract example (invented values, not measured evidence):

```json
{"timestamp":"2026-10-25T12:00:00Z","event_type":"benchmark_result","experiment":{"id":"illustrative-format-only","name":"format example, not a measurement"},"deployment":{"variant":"ai"},"benchmark":{"round":1,"execution_order":2,"protocol":"modbus","operation":"read_input_registers","workload":"tcp_connect_read_close","concurrency":10,"request_count":1000,"successful_request_count":1000,"warmup_count":20,"timeout_seconds":2.0,"success_threshold":100.0,"latency_sample_count":1000,"latency_mean_ms":2.1,"latency_stddev_ms":0.4,"latency_ci95_low_ms":2.08,"latency_ci95_high_ms":2.12,"latency_p50_ms":1.8,"latency_p95_ms":4.2,"latency_p99_ms":7.1,"throughput_rps":648.5,"success_rate":100.0,"failure_rate":0.0,"error_count":0,"validation_status":"pass","physics_status":"pass","synthetic":true},"comparison":{"baseline_variant":"original","pair_complete":true,"latency_p95_overhead_percent":8.4,"latency_mean_overhead_percent":7.2,"latency_cohens_d":0.31,"throughput_change_percent":-2.1},"provenance":{"runner_version":"3.0.0","git_commit":"...","git_dirty":false,"image_digest":"...","upstream_ref":"c9245e6cb0fe7166298068dc983f273ad282f0de","ai_mode":"disabled","ai_model":"not_configured","framework_version":"1.0.0","framework_revision":"c9245e6cb0fe7166298068dc983f273ad282f0de","source_revision":"...","framework_evidence":"configured_build_ref"}}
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
| `provenance.framework_version` / `framework_revision` | keyword | Framework release and exact upstream source revision |
| `provenance.source_revision` | keyword | Application source revision, separate from framework and runner |
| `provenance.framework_evidence` | keyword | `image_labels` when inspected; otherwise `configured_build_ref` |
| `provenance.upstream_ref` | keyword | Compatibility field for the framework revision on both variants |
| Other `provenance.*` | keyword/boolean | Runner Git/dirty state, host, Python, image and AI-mode identity |

Each sample has `event.dataset=conpot.benchmark_samples` and records its
experiment, variant, round, protocol/workload identity, request order,
validated status, latency, and provenance. The sample stream is useful for
distribution and outlier analysis, but expires after 30 days; retain exported
summaries and provenance for thesis evidence.

## Dashboard use

Open `Original Conpot vs AiConpot - Benchmark`. It has 15 focused panels.
For thesis exports:

1. Keep `benchmark.synthetic: false` in the KQL bar.
2. Select one `Experiment` and framework release; exclude experiments named
   smoke, demo or review. The provenance tables show `benchmark.framework_release`;
   historical rows missing the new metadata are labelled legacy 0.6.
3. Select matching protocol, workload and concurrency. The compact chart labels
   use `C1`, `C5`, etc. for concurrent clients; expanded rows retain exact workloads.
4. Confirm zero failed requests and passing validation. Original physics is
   `not_applicable`, because the stock baseline does not implement the Ai plant.
5. Check matching rounds, request counts, warm-up and environment metadata.
6. Export trial results and provenance together. Do not hide failed trials.

Charts compare Original and Ai side by side. Values are **means of per-trial
summaries**, including p50/p95: they are not pooled request percentiles. Grouping
keeps protocols/workloads/concurrency separate, but experiment selection is still
required, as is keeping framework releases separate. HMI comparison scores
remain null/**Not evaluated** unless independently evaluated; benchmark latency
and throughput do not fill deception or physical-realism scores.
CPU and memory include only trials with resource samples; an empty
panel means no eligible samples, not zero resource use. The request-sample stream
remains available for later analysis and retains its existing 30-day policy.

The page covers protocol performance, response validation, the Ai consistency
preflight, resources and provenance. Its final table maps these to RQ1–RQ4 and
identifies evidence still needed: dwell/fingerprinting scenarios, adversarial LLM
tests, operator review, actual billing and a deployment/control checklist.
Dashboards do not establish deception, adversarial robustness or compliance by
themselves. Advanced statistics remain in stored documents, not extra dashboards.

No synthetic-data seeder is packaged. To review populated layouts, run a small
real benchmark using the Docker job above. The Demo rows card identifies any
historical synthetic results in an existing Elasticsearch volume; the default
`benchmark.synthetic: false` filter excludes them. Keep that filter when
collecting/exporting research evidence. Measured data stays in local
Elasticsearch and ignored runtime files; the NDJSON dashboard bundles contain
definitions only.

## Remaining experiment modules

The current runner does not yet benchmark Modbus/S7 writes, persistence after
restart, long-lived sessions, or an automated matrix of AI disabled/successful/
slow/unavailable modes. Those are worthwhile additional thesis experiments,
but must use separate workload names and controlled procedures rather than be
mixed into the current read/negotiation rows.

Do not compare uncontrolled Internet event counts as performance measurements.
Different attackers, exposure periods, and published ports make those counts
observational rather than causal evidence.
