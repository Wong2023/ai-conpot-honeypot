# Conpot 1.0 model qualification

**Original evaluation:** qualification failed (27/90 usable). Its historical result and exact evidence remain in [RESULTS.md](RESULTS.md).

**Completed prompt retest:** the selected prompt achieved 39/90 usable and 89/90 structurally valid results, with 16/30 required scenarios supported. Qualification failed; Conpot migration remains paused. See [findings](PROMPT_STUDY_02_RESULTS.md) and [reproduction](PROMPT_STUDY_02.md). The new dataset exposes operating envelopes, so 39/90 versus the historical 27/90 is not a pure prompt comparison. The matched development comparison was 2/36 original, 6/36 revised and 15/36 revised with examples. The normal application is unchanged; private test services are stopped and normal services remain running.

This review branch implements the prerequisite model gate for the approved migration. The existing application remains at project commit `c860b98cb9072639f5aae19a234acf5424a406b3`. The planned upstream foundation is `c9245e6cb0fe7166298068dc983f273ad282f0de`; it must only be ported after a complete passing qualification. No engine, protocol, HMI, normal Compose, dashboard or historical-data migration is implemented by this harness.

## Contract and evidence

`contract.py` strictly accepts seven rows at 0, 30, 60, 90, 120, 150 and 180 seconds, with generated temperature, pressure and level. Every number must be finite and in its agreed bounds. The initial row must match the supplied anchor within `max(1e-5, 2 * float32 ULP)` and is then replaced with that exact anchor. Unknown keys, duplicate JSON keys, actuator fields, incomplete responses and any invalid row reject the whole proposal. Playback uses linear interpolation at two-second offsets; expiry is explicit and never extrapolates. This standalone helper is not yet connected to the live engine. Files named `.validated-plan.json` and `.playback.json` are saved after structural validation, including when later semantic checks fail. They are offline inspection artifacts; only `usable = true` contributes coverage, and this harness activates no plant trajectory.

`scenarios.json` contains 30 frozen mandatory evaluation cases and two separate development examples. Seeds are 13, 17 and 23. The model sees only the input context and output instructions, never the numerical scoring rules. A `required_first_row` copy of the anchor is also supplied; the decoder schema contains no trend expectations. Structural validity includes bounds and anchor matching; usability additionally requires exact ordered history references and every predefined trend rule. Those scenario rules are conditional behavioral tests, not physical ground truth. See `SCENARIOS.md` for the frozen dataset hash and its scope.

The evaluator uses the locked author's model template and weights, Ollama 0.40.8, CPU execution, 4096 context, temperature 0.2 and a 768-token output cap. It verifies downloaded SHA-256 hashes, installed model digest/template/parameters, CPU use and runner CPU allocation before inference. Each request, raw response, token count, timing, rejection, validated plan and two-second playback is saved. Requests use Ollama schema-constrained output: exact row fields/offsets and a copied first-row anchor; future values remain model choices. The independent validator rejects any remaining violation. Raw output is never repaired. The initial development runs used plain JSON and failed anchor/row-shape checks; their responses and source snapshots are retained separately. Schema guidance comes from the [official Ollama documentation](https://docs.ollama.com/capabilities/structured-outputs). Development calls are never counted in evaluation.

Pass requires all of: 90 completed calls; at least 86 structural passes; at least 81 usable continuations; at least one usable continuation in every mandatory case; usable generated seconds divided by total sequential evaluation time at least 1.2; nearest-rank request-to-validation p95 at most 150 seconds; and a monitoring workload that remains healthy at its recorded probes throughout. Failed calls, validation and inter-request recording overhead count in sequential time. Setup, model import, initial warmup and hash checks are explicitly outside that interval. All individual attempt timings, including failures, enter p95. Each usable independent trial contributes 180 seconds of generated coverage.

The separate 300-second deadline is enforced by a subprocess supervisor. A client timeout, worker crash or missing completion evidence leaves server-side termination uncertain, so the evaluator stops without launching another request. It does not automatically retry, reset Ollama, switch models, replay old plans or use deterministic physics. An interrupted run is incomplete and cannot pass. Preserve its evidence; confirm termination or reset only the isolated model service before a separately labelled new run.

## Resource allocation and isolation

The declared test allocation is the laptop's 22 shared logical CPUs, cpuset `0-21`, for Ollama, evaluation and ELK. Services have no extra CPU quota within that fixed cpuset, and the model request uses 16 inference threads, matching the Intel Core Ultra 7 155H's 16 physical cores. The user selected the current laptop allocation; the later server with a GPU requires separate qualification. An initial four-CPU development run was retained separately after timing out and is not an evaluation result. Other workstation activity can affect results. Docker has a 12 GB WSL memory ceiling on this 16 GB host after the user's approved change. Normal services also remain running; record their resource use alongside the trial.

`compose.yaml` is standalone. Do not combine it with the normal Compose files. It uses project `conpot1-qualification`, private model/data/results/Elasticsearch/Kibana/checkpoint volumes, an internal network, and no published ports. Only the initializer has a second network for optional model downloads. The optional cache seed job mounts the normal download cache read-only, verifies both immutable artifacts and copies them into the private cache. The normal mutable Ollama store is never mounted.

The monitoring workload appends labelled synthetic events to private inputs at 10 AiConpot and 5 Original records per second. At roughly five-second intervals it checks Logstash, real Elasticsearch indexing and aggregation, Kibana aggregation query results and the presence of the imported dashboard saved objects. This verifies API activity and saved-object availability, not rendered dashboard correctness. The evaluator checks a fresh heartbeat and cumulative failure counters. An observed transient monitoring failure or workload restart invalidates the run even if it recovers before the next model response. Failures shorter than the probe interval may not be observed. These are synthetic monitoring-load records, not experimental attacker observations or evidence that the future Conpot 1.0 parser works.

## Reproduce

The startup, development, freeze and inference commands below describe a **new** experiment. No new model calls, development run or repeated evaluation are required to inspect the retained completed run. Its archived evidence can be tested and audited offline using the commands after the export example.

Run from this review worktree in PowerShell. Docker Desktop must have sufficient memory available. No API key or `.env` is needed. The frozen allocation is the selected 22-logical-CPU laptop; a different CPU topology requires an explicit configuration change and a newly labelled qualification.

```powershell
python -m unittest qualification.test_contract qualification.test_runner qualification.test_report

docker compose -f qualification/compose.yaml --profile reuse-model-cache run --rm --no-deps seed-model-cache
docker compose -f qualification/compose.yaml up -d --build ollama model-init elasticsearch elastic-bootstrap logstash kibana dashboard-importer monitor-workload

docker compose -f qualification/compose.yaml --profile runner run --rm --no-deps --entrypoint python evaluator -m unittest qualification.test_contract qualification.test_runner qualification.test_report
```

Wait until model-init exits successfully and monitor-workload is healthy. If no verified local download cache exists, omit the seed job; the existing model initializer downloads and verifies the locked artifacts. Do not seed while model-init is writing the destination.

```powershell
docker compose -f qualification/compose.yaml ps -a
docker compose -f qualification/compose.yaml logs --tail 20 model-init monitor-workload

# Optional development run: a separate, new evidence directory.
docker compose -f qualification/compose.yaml --profile runner run --name conpot1-qualification-development-01 --no-deps evaluator --phase develop --output /results/development-01

# Capture a distinct pre-evaluation environment snapshot.
New-Item -ItemType Directory -Force qualification/evidence | Out-Null
./qualification/capture_environment.ps1 -OutputPath qualification/evidence/environment-before.json

# Freeze code, prompt, cases and configuration before held-out inference.
docker compose -f qualification/compose.yaml --profile runner run --rm --no-deps evaluator --freeze /results/frozen.json

# Sequential 90-call evaluation. Keep the container and results for inspection.
docker compose -f qualification/compose.yaml --profile runner run -d --name conpot1-qualification-evaluation-01 --no-deps evaluator --phase evaluate --manifest /results/frozen.json --output /results/evaluation-01

docker logs -f conpot1-qualification-evaluation-01
```

Use new explicit artifact and container names for a new experiment. Freeze files and result directories refuse overwrite. Editing the frozen source, scenarios, prompt or configuration requires a new freeze and a new complete evaluation; retain the earlier evidence. A freeze does not itself establish approval or qualification. Optional summaries are checked for bounded structure and history references; their prose is not independently validated for physical accuracy.

```powershell
# After evaluation: preserve a separate post-evaluation environment snapshot.
./qualification/capture_environment.ps1 -OutputPath qualification/evidence/environment-after.json

# Copy all results, including complete raw outputs and monitor history.
New-Item -ItemType Directory -Force qualification/evidence | Out-Null
docker cp conpot1-qualification-monitor-workload-1:/results/. qualification/evidence/

# Stop only review services when finished, retaining evidence and volumes.
docker compose -f qualification/compose.yaml stop
```

The two environment snapshots must use distinct paths; the capture script writes its requested output and does not refuse overwrite. It records container ID, local image ID, configured image tag, cpuset, CPU quota, GPU device requests, mount identities, networks and published ports. It does **not** record registry `RepoDigests` or actual CPU/memory consumption. Separately retain selected image metadata (`Id`, `RepoDigests`, `RepoTags`, architecture and OS), host CPU/Docker memory details, and timestamped Docker CPU/memory samples for the qualification and normal services. Keep before/after files; never replace the pre-run evidence with a later snapshot. Do not dump environment variables or keys.

Normal container IDs/images/mounts must match, and normal data must not receive synthetic test traffic. Normal background physics and service restarts may append ordinary runtime records. Archive the exact source/configuration files named by the frozen manifest with their relative paths, and verify their SHA-256 values before formatting or editing those files. Keep this frozen source snapshot, the review-branch source snapshot, raw model outputs, monitor history, selected resource evidence and the independent audit together.

The delivered review source was formatted after evaluation. The exact evaluated bytes remain in `evidence/evaluation-01-source.zip`; the original manifest must be used with those bytes. Formatting equivalence and final tests are recorded in `results/post-evaluation-formatting.json` and `RESULTS.md`. A new experiment with the formatted checkout needs its own new freeze.

The following checks make no model or network calls. Use the full frozen dataset matching the run manifest; if the working dataset has changed, point `--dataset` at its archived exact copy. The audit output must be a new path.

```powershell
python -m unittest qualification.test_contract qualification.test_runner qualification.test_report
python -m qualification.report qualification/evidence/evaluation-01 --dataset qualification/scenarios.json --output qualification/evidence/evaluation-01-audit.json
```

The auditor exits with code 1 for a complete, internally consistent qualification failure as well as for incomplete or inconsistent evidence. Inspect `audit_status`, `issues` and `qualification_status` separately: `audit_status = complete`, `issues = []`, and `qualification_status = failed` describe valid evidence of a failed model gate. A successful integrity audit does not qualify the model or authorize continuing the migration.

## Migration boundary

A failed or incomplete gate pauses the combined migration. There is no automatic fallback. A future passing gate permits adapting the existing shared `ai_honeypot.py` internals and current Modbus, S7, HMI and logging hooks to the pinned Conpot 1.0 source. Both AiConpot and stock Original must use that same foundation. The later wire-format, concurrency, one-hour soak, paired benchmark and real legacy/1.0 ingestion checks remain required before deployment. This harness does not claim those checks have passed.
