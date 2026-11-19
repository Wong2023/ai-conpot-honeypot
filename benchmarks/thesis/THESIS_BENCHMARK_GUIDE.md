# Conpot 0.6: thesis benchmark kit

Prepared 19 November 2026. Scope: the existing Original Conpot 0.6 versus AI Conpot 0.6 proof of concept. This is a prototype evaluation, not a claim of production readiness or validated industrial physics.

## What to test first

Your central question can be: **Does the AI extension add useful interaction while preserving protocol responsiveness and observable, reliable telemetry?**

| Priority | Test | Measure | Supported conclusion | Script coverage |
| --- | --- | --- | --- | --- |
| 1 | Functional operation | Valid Modbus replies, S7 negotiation, HTTP availability, invalid-function rejection and recovery | The implemented interfaces work for the tested operations | `smoke` |
| 1 | Command effects and shared state | Write acknowledgement, readback, Modbus/S7/HMI agreement, state direction over time | Commands affect the emulated state consistently | `behaviour`: AI cooling coil only |
| 1 | Telemetry delivery | Sent requests matched in raw journal and Elasticsearch; missing/duplicate records; time to searchable result | This tested request type reaches the telemetry pipeline | `telemetry`: AI invalid-function path only |
| 1 | Protocol performance | Success rate, p50/p95/p99 latency, successful operations/s, sampled CPU/RAM | Cost of the modified protocol implementation under a fixed workload | `performance` |
| 1 | AI contribution | Compare stock, modified AI-disabled, modified AI-enabled; completed inference, output application, consistency, tokens and latency | Whether the LLM adds value beyond local code | Controlled manual configurations, reusing the suites |
| 2 | Failure resilience | Continue polling while the model is slow/unavailable; measure failures and recovery | Protocol service tolerates the tested model failure | Manual fault setup plus `soak` |
| 2 | Stability | Failed reads, changing latency, restart counts and memory trend over 30–60 minutes | Sustained operation for the measured interval | `soak` records reads; resources/restarts separately |
| Optional | Deception/realism | Blinded reviewer ratings, identification accuracy, observations from fixed tasks | Relative perceived realism in that study population | Separate participant/reviewer study |

For the seminar, start with functional operation, one command-response demonstration, telemetry delivery, and a small latency comparison. Add the three-condition AI comparison before claiming that the AI itself improved the system.

## A crucial distinction in this implementation

The inspected 0.6 code has a local update loop running about every two seconds and an asynchronous AI worker. Reads normally use cached state. AI requests have a 15-second cooldown, and model adjustments are constrained around locally calculated values. A stale-result check can prevent a returned adjustment from changing a newer state.

Therefore:

- Changing sensor values do not, by themselves, demonstrate successful LLM inference.
- Fast Modbus replies are protocol/cache latency, not LLM generation latency.
- A successful model call does not establish that its suggested values were applied.
- Passing the existing runner's `physics_status` checks demonstrates selected programmed bounds/relationships, not agreement with an independent physical model.
- Structured Modbus/S7 numeric fields are not automatically a prompt-injection text channel. Identify an actual attacker-controlled input reaching the prompt before claiming a live prompt-injection test.

Use three conditions:

| Condition | Purpose | Required evidence |
| --- | --- | --- |
| A: Original Conpot 0.6 | Stock reference | Runtime version, template and image identity |
| B: Modified Conpot, AI disabled | Isolate local state logic and added telemetry | AI client actually disabled, local state loop still operating |
| C: Modified Conpot, AI enabled | Measure incremental LLM contribution | Exact model/endpoint type, completed calls, token usage and evidence of applied effects |

`--ai-mode` and `--ai-model` are labels only. They never enable or disable the server. In this source, AI client creation depends on `OPENAI_API_KEY` and `AI_BASE_URL`; a nonempty base URL can create a local client even without a real key. Configure B in a separate lab configuration with both values empty and the local model overlay removed/overridden. Verify the effective runtime configuration without exporting secrets. Run B and C sequentially, using a documented state reset, and alternate their order across repetitions.

For C, save AI telemetry during the test window: successful calls, errors, inference latency, input/output tokens, and state observations. The existing `ai.jitter_delta` describes proposed/clamped adjustments; inspect the merge path before treating it as proof of a change actually applied. Instrument an explicit applied/skipped indicator in a later application change if required. This kit does not change the application.

## Files and requirements

- `thesis_benchmark.py`: companion runner, Python 3.10 or later, no pip packages.
- `test_thesis_benchmark.py`: offline tests using simulated transports.
- This guide: procedure, interpretation and remaining manual tests.
- `VALIDATION.md`: checks actually performed while preparing the kit.

The runner needs an existing 0.6 repository containing `benchmark_conpot.py` (reviewed version 2.1.0) and `conpot/__init__.py`. Pass it with `--repo`. It checks the source version, imports only the standalone benchmark module, and does not import/start the honeypot. Different benchmark internals may require adaptation.

Both honeypots must already be running for smoke/performance/soak. Behaviour requires AI Conpot and its HMI. Telemetry requires AI Conpot, a readable current journal, Logstash and Elasticsearch. The script does not start Docker, switch branches, change model settings, install dependencies, or clear logs.

The default ports match the repository's standard configuration and the bindings observed in Docker Desktop on 19 November 2026:

| Interface | AI | Original |
| --- | ---: | ---: |
| Modbus/TCP | 5020 | 5021 |
| S7comm | 102 | 1102 |
| HTTP | 8080 | 8081 |

Elasticsearch: `http://127.0.0.1:9200`. Confirm the bindings on the machine running the experiment. For a different installation, override `--ai-port`, `--original-port`, the S7 ports, hosts and URLs. An older local configuration used 15020/15021; those are not the defaults in this repository kit.

Before collecting thesis evidence, independently verify installed container versions:

```powershell
docker exec aiconpot-honeypot python -c "import conpot; print(conpot.__version__)"
docker exec conpot-original python -c "import conpot; print(conpot.__version__)"
docker ps --format '{{.Names}} {{.Status}} {{.Ports}}'
```

Both must report `0.6.0`. Source version checks do not prove the version inside a running image. The manifest explicitly says runtime versions are unverified; keep the command output with the run. Record the branch/commit, dirty files, image IDs, template, protocol delays, Docker allocation, CPU/RAM, model and stack composition. Do not export `.env` or full container environment arrays.

## Run the kit

From the repository root, open the kit folder in PowerShell and resolve the repository location:

```powershell
cd benchmarks/thesis
$repo = (Resolve-Path ../..).Path
python .\thesis_benchmark.py --plan
python .\thesis_benchmark.py --repo $repo --suite smoke
```

`--plan` performs no network operations and creates no results. All other suites generate lab traffic. Even reads can trigger background AI calls if the server is configured for them. Run on the isolated honeypot endpoints you control.

Start with a small pilot on the test machine:

```powershell
python .\thesis_benchmark.py --repo $repo --suite performance --clients 1 --requests 100 --rounds 1 --no-resource-sampling
```

Then use the repeated matrix:

```powershell
python .\thesis_benchmark.py --repo $repo --suite performance --clients 1 5 10 --requests 1000 --warmup 50 --rounds 5 --ai-mode local --ai-model ACTUAL_MODEL_NAME
```

Replace the model label with the actual configured model and choose `hosted` instead if applicable. The full example produces 60,000 measured operations: 3 client levels × 5 rounds × 2 protocols × 2 variants × 1,000. Warm-up and preflight probes are additional. The script defaults are smaller: 300 requests, 3 rounds, 20 warm-up requests. Run only one experiment at a time; keep unrelated workloads idle and the ELK/model background conditions constant.

For command effects:

```powershell
python .\thesis_benchmark.py --repo $repo --suite behaviour --allow-writes --phase-seconds 30 --interval 2
```

This uses unit 1, wire coil address 0: the AI cooling-pump state key `1`. It tests OFF then ON, checks readback and shared state, and samples temperature. It attempts to restore the original coil even after an exception. Check `ai.restore_original_coil` before leaving the test. A terminated interpreter or unreachable server can prevent restoration. Restoring the coil does not restore the previous readings or elapsed state. Prepare a documented reset between scientific trials. A value near its clamp produces `inconclusive`, not a false pass. The fixed OFF/ON sequence is a functional scenario, not a randomized causal experiment. Stock Conpot does not expose the identical AI process contract, so this is an AI capability test, not a paired stock-physics comparison.

For telemetry:

```powershell
python .\thesis_benchmark.py --repo $repo --suite telemetry --telemetry-requests 20 --telemetry-wait 30
```

Each request uses unsupported function 65 plus a unique UUID payload. The expected response is exception `C1 01` (illegal function), which the inspected code journals as an `ics_request`. The payload is the correlation key, so Docker NAT does not break matching. The suite counts only matching request events, avoiding unrelated traffic and other event classes. It queries `logs-aiconpot.security-default`, watches the full configured window for duplicates, and never forces an Elasticsearch refresh.

Searchability is measured as a polling interval: the last confirmed absence to the first confirmed presence, relative to client submission. All requests are sent before polling begins, so results may have a wide interval and include that scheduling delay. Do not call the upper bound exact ingestion latency or Kibana rendering latency. This checks the AI error-request path only. For normal reads, writes, S7, AI telemetry, plant observations and Original Conpot's native stream, perform additional session-correlated checks described below.

For stability:

```powershell
python .\thesis_benchmark.py --repo $repo --suite soak --duration 1800 --interval 2
```

This alternates the variant order and reads each endpoint once per cycle. It is a paced availability probe, not a saturation test. Requests are sequential; slow responses reduce the achieved rate. Use the actual timestamps and attempt count. Run resource monitoring separately if claiming no memory growth or no restarts.

## Results and suggested acceptance criteria

Each invocation creates a unique folder under `benchmarks/thesis/benchmark-runs`, next to the script regardless of the working directory. This generated-results folder is Git-ignored. `--output` changes the parent. `--run-id` sets a label; an existing run folder is never overwritten. Interrupted/failed attempts remain evidence.

| File | Contents |
| --- | --- |
| `manifest.json` | Arguments, source/runner version, script hashes, timestamps and exit code |
| `checks.ndjson`, `summary.json` | Individual pass/fail/inconclusive checks and observations |
| `benchmark_results.json` | Existing paired runner's trial summaries; performance suite only |
| `benchmark_samples.json` | Individual measured operation results, including failures |
| `performance.csv` | Per-trial summary table for plotting/spreadsheets |
| `performance-cN.log` | Existing runner's progress/errors for client level N |
| `soak_samples.ndjson` | Every stability probe with its timestamp/status |

The new output folders are not watched by the current Logstash inputs. Results are not automatically added to the existing Kibana benchmark dashboard. After checking the data and provenance, a separate intentional import can append eligible performance rows/samples to the watched files. Never treat offline fixtures or `VALIDATION.md` as live measurements.

Exit code 0 means the selected automatic checks passed; 1 means at least one check failed; 2 means setup failed, execution was interrupted, or a required check was not run/inconclusive. An exit code is not a thesis grade or a statement that all test categories passed. Inspect the errors before interpreting a failure: an operating-system access error such as Windows socket error 10013 means the runner could not connect and is not evidence that the honeypot rejected a request. The runner currently reports these access errors among failed checks; exclude such blocked attempts from response-time and availability conclusions.

Proposed criteria to agree before the final experiment:

| Category | Suggested MVP criterion |
| --- | --- |
| Valid requests | 100% expected responses in the chosen bounded trial; retain all failures |
| Bad function | Correct exception response followed by a successful normal read |
| Shared state | All tested pump states agree; sensor differences within declared encoding/time tolerances |
| Command effect | Expected direction over 30 seconds, at least 0.5 units away from the clamp; boundary trials inconclusive |
| Telemetry | Every uniquely marked request delivered once within the chosen 30-second observation window |
| Performance | Publish latency and throughput results; choose a client timeout/SLO before testing rather than declaring an arbitrary universal PLC threshold |
| AI availability failure | Normal protocol requests remain valid during the deliberately induced model outage; recovery time recorded |
| Stability | No failed probes during the declared duration; separately verify restarts/resource growth |

The stock/AI default templates and intercepted response paths differ. Record artificial protocol delays and template configuration when interpreting speed differences. Do not silently alter one variant just to improve its numbers.

Use these calculations:

- Request success (%) = valid replies / attempted requests × 100.
- Unique telemetry delivery (%) = unique matched requests / sent marked requests × 100.
- AI p95 overhead (%) = (AI p95 − Original p95) / Original p95 × 100, within the same workload/round/client level.
- LLM success (%) = successful completed inference calls / completed inference calls × 100; report in-flight and missing calls separately.

The existing performance workloads are connect/read/close for Modbus and connect/negotiate/close for S7. S7 results are not DB1 read/write throughput. Warm-up is excluded from latency summaries, but preflight/warm-up still affect caches, AI activity and logs. p95 means 95% of successful measured requests were at or below that latency; report failures alongside it. p99 from tiny samples is unstable. Use at least five repeated rounds for the final comparison if resources allow. Keep rounds as the experimental units; avoid treating thousands of dependent requests as thousands of independent experiments. The existing runner's normal-approximation confidence intervals are descriptive, not a complete statistical analysis.

Missing Docker resource samples mean unknown usage, not zero. Existing rows sample the honeypot container only: the model server and ELK are additional resource costs. Short trials may contain very few Docker samples. The existing runner also cannot reliably distinguish every Git-status failure from a clean checkout; keep an independent successful `git status` check with your provenance.

## Manual experiments that complete the thesis

1. **Full telemetry coverage, especially for your contribution.** In an otherwise quiet lab, execute a small fixed batch of normal reads, coil writes and S7 operations. Correlate each protocol/session record across the journal, Logstash-normalized Elasticsearch record, and Kibana. Check timestamp, variant, protocol, source, function, outcome and session ID. Count each event class separately: a write can legitimately produce request, action and state events. Original native records and AI structured records need different denominators. Save exact queries and time filters, excluding old events. The marker suite above is the automated starting point, not full coverage.
2. **Model unavailable/slow.** Use a dedicated local model service or deterministic test endpoint to produce unavailable, delayed and malformed responses. Run protocol probes throughout, record the actual fault start/end, timeout/error metrics, retries/cooldown and later recovery. A label alone is not a fault. A successful run while the model was never invoked cannot establish fault handling. Keep model-serving CPU and honeypot CPU separately.
3. **State continuity and restart.** Save a baseline, issue a command, restart only the isolated test instance, then read state again. Check persistence, any time discontinuity, repeated logs and reconnection time. This kit does not restart services automatically.
4. **Broader protocol robustness.** Add small, controlled invalid quantities, unsupported addresses, invalid coil values and unknown S7 DB requests, followed by a valid request each time. Check documented exception semantics and service recovery. The kit currently exercises unsupported-function rejection only; it is not a fuzzer or a proof of complete standards conformance.
5. **AI robustness and realism.** Use actual prompt inputs from this implementation. Separate offline injected-history tests from remotely reachable inputs. For realism, provide reviewers the same scenario traces in randomized order with variant labels hidden. Score protocol plausibility, command consequences, temporal consistency and contradictory outputs. Do not equate diversity or longer scripted duration with realism.

If measuring attacker engagement, a script with a fixed runtime cannot prove that real attackers stay longer. Use a participant study or carefully qualify observational sessions, exposure duration, bot/manual differences and assignment bias. No engagement improvement, prompt-injection resistance, physical accuracy or regulatory compliance has been measured by this kit.

## Source basis

- Wong2023/ai-conpot-honeypot, `CONPOT-0.6-AI`, reviewed remote commit `6036f7a41fddcffa4619f07f5634c0b089e82200`: [benchmark runner](https://github.com/Wong2023/ai-conpot-honeypot/blob/6036f7a41fddcffa4619f07f5634c0b089e82200/benchmark_conpot.py), [existing methodology](https://github.com/Wong2023/ai-conpot-honeypot/blob/6036f7a41fddcffa4619f07f5634c0b089e82200/BENCHMARKING.md), [AI update logic](https://github.com/Wong2023/ai-conpot-honeypot/blob/6036f7a41fddcffa4619f07f5634c0b089e82200/conpot/protocols/modbus/ai_honeypot.py), [Modbus handler](https://github.com/Wong2023/ai-conpot-honeypot/blob/6036f7a41fddcffa4619f07f5634c0b089e82200/conpot/protocols/modbus/slave.py), [Logstash](https://github.com/Wong2023/ai-conpot-honeypot/blob/6036f7a41fddcffa4619f07f5634c0b089e82200/logstash/pipeline/logstash.conf). Local benchmark and AI engine Git blob hashes exactly matched this branch when checked; this is not a claim that every local file or running container matches it.
- Modbus Organization (2012). [MODBUS Application Protocol Specification V1.1b3](https://www.modbus.org/docs/Modbus_Application_Protocol_V1_1b3.pdf), especially function 01, function 04, function 05 and exception responses. Official [specifications index](https://www.modbus.org/modbus-specifications). Protocol checks are based on this specification and the inspected project mapping; the wire address 30001 is the project's explicit template address, not a universal rule for all Modbus devices.
- Elastic (8.17 documentation). [Near real-time search](https://www.elastic.co/guide/en/elasticsearch/reference/8.17/near-real-time.html). Search visibility depends on refresh; do not equate a successful write or Logstash processing timestamp with immediate query visibility.

The numeric experiment sizes, tolerances and acceptance criteria above are proposed choices for this MVP, not values mandated by these sources.
