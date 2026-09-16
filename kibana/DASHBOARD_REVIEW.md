# Dashboard review — 2026-09-14

Branch: `codex/elk-observability-stack`. Work is local and uncommitted; nothing
was pushed. The user confirmed the four existing thesis research areas.

## Review links

| Dashboard | Panels | Purpose |
|---|---:|---|
| [Original Conpot SOC](http://localhost:5601/app/dashboards#/view/conpot-dashboard-original-soc) | 12 | Native stock JSON evidence, unified IP/ASN/geography, services, lifecycle and investigation |
| [AiConpot SOC](http://localhost:5601/app/dashboards#/view/conpot-dashboard-aiconpot-soc) | 18 | Unified plant/operator workflow: latest boiler state, selected-range history with write markers, control changes, source/service/ICS triage, serving mode, recaps and raw evidence |
| [Original vs AiConpot Benchmark](http://localhost:5601/app/dashboards#/view/conpot-dashboard-comparative-benchmark) | 15 | Controlled performance, reliability, resources, validation, provenance and research coverage |

The suite contains 51 saved objects: three dashboards, three data views and
45 referenced visualization/search objects. The dashboards start directly with
their operational content; use Kibana's dashboard list to switch pages.

SOC defaults show recorded evidence over 24 hours, refreshing every 30 seconds.
For demo preview, replace `recorded` with `demo` in the KQL bar. Preserve the
variant condition. The fixed five-minute activity strips always show recorded
traffic regardless of preview/history filters. The AiConpot latest-boiler card
also uses a fixed recorded-only operational query, so it correctly stays empty
when only demo data is selected.

Benchmark defaults show `benchmark.synthetic: false` over seven days. For its
preview, use `benchmark.synthetic: true`; the Demo rows card shows 24. Restore
`false` for research and select one experiment. Smoke/review runs also need
excluding from thesis exports. All current recorded runs are verification runs,
not a completed thesis dataset.

The 2026-09-09 SOC refinement was followed by removal of the shared navigation
panels. The 2026-09-14 consolidation then folded the former plant-first preview
into the AiConpot SOC, leaving 12 Original, 18 AiConpot and 15 Benchmark panels.
Benchmark
summary cards, comparison charts and validation counts collapse repeated storage
copies by `event.id`; raw trial and provenance rows expose that ID. No historical
record was removed.

The unified AiConpot page starts with a fixed recent-activity strip, compact
security KPIs and the latest boiler snapshot. It then moves from protocol/source
triage to selected-range process history, recorded control changes, shared
Modbus/S7 targets, serving mode, session recaps and raw evidence. The process
markers are labelled as recorded writes, not causal conclusions.

## Corrections made

| Finding | Result |
|---|---|
| Performance cards mixed into both SOC pages | Restored the dedicated comparison dashboard and retired 13 former SOC benchmark objects |
| Accepted Writes counted both a write and its action record | Restricted to `ics_request` with `ics.write_accepted=true` |
| Long benchmark labels consumed chart space; default series stacked variants | Short workload/client labels and explicit side-by-side series |
| Summary data-view wildcard could include request samples | Added an explicit sample-index exclusion |
| Old demo mappings conflicted with current keyword/numeric fields | Backed up and rebuilt only the two current mock indices from current templates |
| Unused display helpers cluttered benchmark/telemetry views | Kept only evidence/condition helpers appropriate to each view |
| Mock writes lacked acceptance flags and realistic coil addresses | Refreshed the fixture with accepted/rejected Modbus/S7 writes and valid coil targets |
| AI availability was unclear | Restored the cache decision/provider availability table |
| Different boiler units shared a scale | Three aligned trends with separate °C/bar/% scales and alarm thresholds |
| Isolated manipulation events disappeared in an area chart | Changed the timeline to visible per-bucket bars |
| Dashboard filters removed unattributed plant observations | Kept the recorded boiler trend and current alarm state plant-wide while retaining the dashboard time range |
| Native Ai rows lacked triage context | Added recorded action, service-port, connection and response-presence fallbacks |
| Alarm sample totals resembled incident counts | Replaced the KPI with the latest recorded plant alarm state; the activity strip retains its clearly labelled sample count |
| Original protocol charts mixed request and lifecycle populations | Scoped geography, protocol distribution, top sources and destination ports to request evidence |
| Replayed benchmark summaries doubled or biased results | Deduplicated summary cards, comparison means and validation counts by `event.id`; exposed IDs in raw rows |
| High-value manipulation and investigation evidence sat below overview panels | Moved the manipulation timeline beside request activity and the investigation table directly below |
| Importer could accept a partial import | Requires success without reported import errors |
| Plant status and generic SOC counts competed for attention | Folded the live boiler-state card, selected-range process history, write markers and explicit control-change evidence into one AiConpot SOC workflow; retired the separate V2 preview |

Original's protocol-interaction KPI, protocol distribution, top-source and
destination-port panels count request evidence. Connection lifecycle has its own
panel and remains in the raw table. No new Original outcome or industrial-state
evidence is invented. S7 Ai write counts can be per item, not packets or incidents.
The latest boiler card reports the most recent recorded plant state from its
fixed operational window; alarm activity counts remain samples, not unique alarms.

## Indices and fields

The screenshot showed Discover field groups, not index counts. A mapped field
can be empty in a time range or variant, or depend on a disabled AI provider.
This is normal; deleting such mappings would not be a sound cleanup method.
[Elastic's data-view documentation](https://www.elastic.co/guide/en/kibana/current/data-views.html)
describes data views and their presentation fields.

| Resource | Decision |
|---|---|
| `logs-conpot.security-default` | Retained: real native and structured security evidence |
| `metrics-aiconpot.telemetry-default` | Retained: real plant, cache and optional AI telemetry |
| `metrics-conpot.benchmark-default` | Retained: controlled summary evidence |
| `metrics-conpot.benchmark_samples-default` | Retained: request-level verification/research evidence; existing 30-day retention applies |
| `conpot-events-mock-suite-v1` | Rebuilt with correct mappings, 248 labelled demo events |
| `conpot-benchmarks-mock-suite-v1` | Rebuilt with correct mappings, 24 synthetic summaries |
| `conpot-events-mock-2026.08.30` | Backed up and removed: obsolete 224-row preview |
| `conpot-sessions-v1`, `conpot-sources-v1` transforms and destinations | Backed up and removed: failed, zero-document derived indices, unused by the dashboard suite |
| Elastic/Kibana system indices and disabled rules | Preserved |

The final data-view audit found **zero effective mapping conflicts**. Across the
full retained view contents: Security 125 populated / 52 empty; Telemetry 111
populated / 60 empty; Benchmark 94 populated / 2 empty.
These are not expected to equal Discover's sampled, time-filtered counts.
Complete field names, types and document presence counts are in ignored
`data/benchmark/dashboard-review-audit.json`.

One retained 2026-09-06 backing index stores the compatibility fields `outcome`
and `cache.result` as text. Current templates store them as keywords. The data
views now shadow those two source values with keyword runtime fields, and the
audit evaluates field capabilities with the same runtime definitions. Historical
documents were not deleted, rewritten or hidden.

No real telemetry index, host log, data stream or mapped field was deleted.
No unused sample/entity demo indices were created. Backup location on this
review host: `C:\Users\minns\AppData\Local\Temp\aiconpot-dashboard-review-r_lh92di`.
It contains the prior saved-object export, changed-file copies and removed
demo/transform/index definitions and documents. Keep it until review is accepted.

## Verification

- **49 ELK integration tests and 9 end-to-end pipeline tests passed** in the
  existing dependency-complete Linux image with a read-only source mount. The
  host lacks some Conpot native dependencies, so the standard-library unittest
  runner was used inside that image.
- **Live Modbus/S7 verification passed** for both variants, including native
  Original evidence, an invalid request, runtime labels and activity queries.
  The cooling pump was restored after the test.
- **Paired smoke benchmark passed all 80 requests**: four summary rows, both
  variants and both protocols; zero failures; Ai consistency/physics preflight
  passed. All four summaries and 80 samples were verified in Elasticsearch under
  `dashboard-review-smoke-20260905`, explicitly named NOT thesis results.
- **Source/live API audit passed**: all 51 definitions matched, all references
  resolved, all three data views had compatible fields, cluster health was green
  and there were no recent JSON parse failures or Logstash indexing errors.
- **Live duplicate handling passed**: 16 retained raw benchmark rows represented
  eight event IDs. The dashboard aggregation produced eight trials and 120
  measured requests instead of the raw 16/240, with zero failures.
- The unified AiConpot page keeps source attribution, cache availability, latest
  boiler state, selected-range boiler history, recorded control changes, session
  recaps and raw evidence in one investigation flow. Recorded private-IP
  attribution and unsampled CPU/memory empty states are expected. No live model
  inference is claimed from a demo preview.
- **Consolidation deployment check passed**: imported the three retained bundles
  (14 Original, 20 AiConpot, and 17 Benchmark saved objects), then audited the
  live Kibana API. All 15 retired V2 object IDs are absent; the resulting three
  dashboards have 12/18/15 panels. A browser check loaded all 18 unified
  AiConpot panels without dashboard errors. The live boiler card correctly
  reports no recent data when the AiConpot runtime is stopped rather than
  fabricating a process value.
- Python compilation and `git diff --check` were checked for the dashboard work.
  Pre-existing edits and drifting plant state were preserved.

Repeat the read-only audit:

```powershell
python kibana/audit_dashboard_data.py
```

Rebuild/import dashboard definitions:

```powershell
python kibana/build_dashboards.py
python kibana/import_dashboards.py --skip-detection-rules
```

Refresh only the local demo datasets:

```powershell
python kibana/seed_mock_data.py --dashboards-only
```

Generated reports and benchmark results are ignored under `data/benchmark/*.json`.
Synthetic telemetry lives in local Elasticsearch. The version-controlled NDJSON
bundles contain dashboard definitions, not telemetry. Nothing was staged or pushed.

## 2026-09-06 reliability follow-up

The review suggestions that affected normal operation were implemented. AiConpot
now uses host FTP port 2120 by default after port 21 prevented startup, while a
dedicated sensor can explicitly restore port 21. Its unauthenticated HMI has a
separate loopback bind. The HMI reports process-state freshness, and the existing
Ai SOC activity strip reports fresh/stale/missing plant observations without a
new panel. Invalid and unconfigured Modbus unit IDs emit structured failures in
both TCP and serial modes.

Unused session/source transforms are now skipped unless `--with-transforms` is
passed. Logstash has bounded persistent/dead-letter queues and retains its bundled
JVM/logging configuration; honeypot stdout has bounded Docker rotation. The three
dashboard counts and 57-object total remain unchanged. Focused regression tests,
isolated Logstash validation, live HMI/Kibana checks, and a real invalid-unit
request indexed with failure outcome all passed. Raw host NDJSON still requires a
deployment archive and disk-capacity policy.

## Thesis interpretation and code-owner suggestions

The design follows the separate honeypot/log-ingestion/dashboard pattern described
by [T-Pot](https://github.com/telekom-security/tpotce), while remaining a focused
three-dashboard suite. On-screen activity warnings are enabled by the layout;
the eight background detection rules remain disabled as previously agreed.

| Research area | Supported now | Further evidence required |
|---|---|---|
| RQ1: deception / physical consistency | Response validation, Ai cross-protocol/physics preflight and observable manipulation | Controlled dwell, fingerprinting, write/persistence scenarios and expert feedback |
| RQ2: LLM security | Relevant Ai error/raw evidence can be investigated | Separate LLM01/02/05 cases with expected results and pass/fail records; model availability/errors alone are not adversarial security results |
| RQ3: operator threat visibility | Source-to-request investigation and additional Ai action/process context | A consistent investigation checklist and reviewer survey; do not compare raw Internet event counts as causal evidence |
| RQ4: practical deployment | Matched protocol performance, CPU/memory when sampled, provenance | Actual provider billing/model configuration and a deployment/control checklist; no dashboard establishes compliance |

The following source changes are suggestions only and were **not implemented**:

1. Extend the benchmark runner with separate write/persistence, fingerprinting,
   dwell and adversarial LLM workloads before answering those research questions.
   Current S7 timing covers connection/PDU setup, not process-image read/write.
2. Record model-aware API cost and controlled AI modes. The present recorded cache
   evidence has `ai_available=false`; no live model security/cost result was tested.
3. If needed, ingest native logs for other enabled Ai protocols. The current
   custom Ai evidence stream focuses on Modbus/S7; an empty chart does not prove
   other decoy services had no traffic.
4. Decide whether long `event.original` values need an indexed keyword subfield;
   the current `.keyword` can be ignored for length while the full raw value
   remains stored. This is storage/mapping work, not required for these dashboards.

The benchmark bars show means of trial summaries, including p50/p95. They are
not pooled percentiles. Resource panels omit trials without samples rather than
showing fabricated zeros. Original's repeated native session-start timestamp
also limits precise dwell-time claims from its ingestion timeline.
