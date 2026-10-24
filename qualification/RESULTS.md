# Conpot 1.0 migration qualification result

**Decision: pause the combined migration.** The complete 90-call qualification failed the predefined usability and mandatory-scenario gates. The existing Conpot application, shared engine, protocol hooks, HMI, normal Compose deployment and monitoring configuration have not been migrated. No replacement model, replay mode or physics fallback was used in qualification.

The work is isolated on `codex/conpot-1-migration`, based on project commit `c860b98cb9072639f5aae19a234acf5424a406b3`. The intended upstream foundation remains `c9245e6cb0fe7166298068dc983f273ad282f0de`; that port is pending. Existing project history and accumulated AGENTS.md notes are preserved.

## Frozen experiment

Evaluation ran on 24 October 2026 from **14:29:33 to 15:28:06 Europe/Helsinki** (11:29:33 to 12:28:06 UTC). The timed sequential interval was **3,513.37 seconds (58.56 minutes)**. Setup, import, warmup and preflight hashing were excluded explicitly; every evaluation request, failure, validation and inter-request evidence write was included. There were 90 unique scenario/seed pairs, no missing trials, no retries, no repairs and no timeout or transport abort.

- Model: `s7-honeypot-v2`, the locked 3B Q4_K_M model from `AckerHHHH/siemens-s7-honeypot-llama3B-v2`, revision `0ba41ff8b024d4ac475694e8955f99b212acd4a7`.
- Weight SHA-256: `aa7aabffb32db8ebd1ab40c9455361010885148d7dbf12708e0aa818149d250b`. The exact author template and import parameters were verified against the lock; recorded request overrides were applied.
- Ollama 0.40.8, CPU only, 4,096 context, temperature 0.2, output cap 768, seeds 13/17/23, 16 inference threads. Requests used schema-constrained decoding; future sensor values remained model-generated and independently validated.
- Laptop: Intel Core Ultra 7 155H, 16 physical cores / 22 logical CPUs, approximately 16 GB host RAM. All 22 logical CPUs were shared with monitoring and the normal deployment, without an extra CPU quota. Docker's approved WSL memory setting was raised to 12 GB; Docker reported 11.68 GiB usable.
- Thirty frozen mandatory scenarios, three seeds each; two separate development examples. Seven rows at 0/30/60/90/120/150/180 seconds, followed by offline two-second linear playback. Pump controls remained supplied application state.
- Actual manifest: `evidence/frozen-schema.json`, copied into `evidence/evaluation-01/manifest.json`. The earlier `evidence/frozen.json` belongs to an earlier development configuration and is deliberately retained.
- Dataset SHA-256: `f2dc2812faabb307897af69a51717aca30e7317f910a2eaf4d397e6a0eb6960e`. All 25 frozen source/configuration files matched the manifest in the worktree at completion and in `evaluation-01-source.zip`. The exact evaluated archive remains unchanged. The final review copy was formatted after evaluation, as recorded below.

## Results

| Gate | Required | Measured | Result |
| --- | ---: | ---: | --- |
| Complete evaluation | 90 unique calls | 90 | Pass |
| Structurally valid | At least 86/90 | **88/90** | Pass |
| Usable continuation | At least 81/90 | **27/90 (30%)** | **Fail** |
| Mandatory scenario coverage | All 30 have at least one usable seed | **13/30** | **Fail** |
| Accepted coverage / sequential time | At least 1.2 | **1.3833** | Pass |
| Request-to-validation p95 | At most 150 seconds | **75.59 seconds** | Pass |
| Hard request timeout | 300 seconds | Maximum **100.20 seconds**; zero timeouts | Pass |
| Monitoring workload | Healthy throughout observed samples | No new unhealthy samples or restarts | Pass |

Accepted generated coverage was 4,860 seconds: 27 independently usable proposals times 180 seconds. This aggregate measure does not establish uninterrupted online operation. Median request-to-validation latency was 33.09 seconds. All 90 responses supplied token counts: **62,499 input and 21,233 output tokens**.

| Category | Structurally valid / 15 | Usable / 15 |
| --- | ---: | ---: |
| Steady operation | 15 | 1 |
| Pump changes | 15 | 4 |
| Short pulses | 15 | 9 |
| Sensor overrides | 15 | 3 |
| Boundaries | 13 | 10 |
| Conflicting histories | 15 | 0 |

Seventeen mandatory scenarios had no usable result across their three seeds. Six scenarios passed all three seeds. Exclusive rejection counts were **39 numerical trend/envelope failures, 15 history-reference failures, seven failures of both, and two structural failures**. As a diagnostic only, ignoring history-reference failures would yield 42/90 usable results; the numerical behavior would still fail the 81/90 threshold. The official result remains 27/90.

Concrete retained examples:

- `pumpchanges-05-seed-17`: with cooling and feed both ON, temperature moved from 81.3 to 78.5 degrees C, while level fell from 24.8 to 20.0 percent. The level change was -4.8 percentage points; the declared scenario required +2 to +15 under feed exceeding withdrawal. Its history references were correct.
- `sensoroverrides-01-seed-17`: the temperature continuation from 84.25 to 81.1 degrees C passed its envelopes. It failed only because returned references used `sensorOverrides-01-H1` through `H4`, instead of the exact supplied `sensoroverrides-01-h1` through `h4`. This is a traceability failure, not a failed temperature continuation.
- `boundaries-01-seed-13`: from the 20-degree floor, the proposal generated 19.7 degrees C at 30 seconds and 18.9 at 180 seconds. The global minimum was 20. The whole proposal was rejected without clipping or replacement.

## Evidence and validation

The independent offline auditor re-read raw responses and reproduced every structural/usable flag, trajectory/playback check, matrix count, token total, p95 and coverage calculation. Its result is **`audit_status: complete`, `issues: []`, `qualification_status: failed`**. The auditor's exit code 1 is expected for this clean qualification failure.

All **95 qualification tests pass on host Python 3.12.10 and container Python 3.14**, including reruns against the final formatted review copy. These cover the trajectory contract, exact anchor retention, expiry, schema, timeout uncertainty, no subsequent request after an uncertain failure, failure-inclusive accounting, monitoring continuity and independent evidence auditing. They are harness tests; the later application/Conpot integration tests have not been run or claimed as passed.

Post-evaluation formatting used Black 26.10.1 to satisfy the existing repository check: all 159 Python files pass. Executable ASTs are unchanged; one playback docstring gained indentation, and Compose lost trailing blank lines. [results/post-evaluation-formatting.json](results/post-evaluation-formatting.json) records before/after hashes and the AST checks. No prompt, scenario, generated output or scoring rule changed. The old manifest intentionally identifies the archived evaluated bytes rather than the formatted checkout; use that source archive for the exact historical manifest, or make a new explicit freeze for a new experiment. Compose validation and staged whitespace checks pass.

The private monitoring stack used unchanged ELK 8.17.0 images and existing pipeline/dashboard definitions. It generated approximately 10 AiConpot plus 5 Original synthetic events per second, queried Logstash/Elasticsearch/Kibana, and checked the three imported dashboard saved objects. During evaluation, indexed records grew from 13,269 to 64,968, with 650 additional successful health/query samples. The one cumulative unhealthy sample preceded evaluation and did not increase. The probe interval was approximately five seconds; shorter outages may be unobserved. This establishes the monitoring load and API/saved-object checks, not rendered dashboard correctness or future Conpot 1.0 parser compatibility.

Complete local evidence is under `qualification/evidence/`: request bodies, exact HTTP response bytes, generated text, per-attempt results, structural plans, 91-point playback samples, provenance, frozen sources, monitoring history, selected Docker image/resource metadata and test outputs. `.validated-plan.json` and `.playback.json` are structural-inspection artifacts even for semantically rejected proposals; no offline proposal was activated in the live plant. Concise summary, manifest and audit are retained under `qualification/results/`. The complete [evidence archive](evidence/conpot1-qualification-evidence-20261024.zip) contains 723 files (1,209,242 bytes); SHA-256 is `4d018e1230239d50b537baac0d1add6b3e0bec927a2a5cab685f8e42689055ca`. Its contents and individual inventory hashes were verified after packaging. Raw evidence is gitignored, so keep this archive when transferring or archiving the worktree.

Development evidence remains separate and does not enter the 90-call result: the four-CPU trial timed out and its isolated server termination was confirmed before reset; laptop plain-JSON trials failed anchor/schema checks; a decoder compatibility trial returned HTTP 400; the final schema development trial had one usable cooling result and one unusable feed result. No frozen evaluation input, expectation or runtime file was tuned after evaluation started.

## Deployment preservation and remaining scope

All six normal containers retain their before-run IDs, image IDs and mount identities. They are running; their configured health checks pass (Logstash has no health check). The qualification stack is stopped and its private volumes/evidence retained. No qualification protocol traffic or synthetic events were directed to the normal deployment. Normal physics, logs and persistence continued ordinary runtime writes; this is not a claim that active data files stayed byte-for-byte static. The earlier Docker/WSL restart required to apply the approved memory increase did restart the normal services, preserving their container/data identities.

No application engine, Modbus/S7 hook, HMI, unified logger, normal Compose file, dependency lock, template or dashboard was ported. Python 3.14 was used for qualification testing only. The shared-state redesign, lifecycle/concurrency integration, native 1.0 log parser, wire checks, paired trials, one-hour online soak and real legacy/1.0 ingestion validation remain pending behind the failed model gate. No extension package or PlantService abstraction was introduced.

This result applies to the pinned model, prompt/schema, settings and conditional scenario rubric on this laptop. It does not measure real boiler accuracy, attacker deception, human evaluation or future server performance. A GPU may improve latency; behavior still requires separate qualification. Any revision informed by these held-out outputs must disclose that use and freeze a fresh evaluation set. The current result must not be reclassified by relaxing thresholds or substituting another engine.

See [README.md](README.md) for reproducible commands, [SCENARIOS.md](SCENARIOS.md) for the predeclared rubric, and [results/evaluation-01-audit.json](results/evaluation-01-audit.json) for the machine-readable audit.
