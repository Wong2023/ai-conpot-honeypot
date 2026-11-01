# Conpot 1.0 migration: validation and deployment runbook

The current AI-owned process prototype is documented in
[AI_PROCESS.md](AI_PROCESS.md). The architecture-preserving physics/jitter
migration described below is a dated historical validation record.

## Implementation and scope

The migration targets upstream **v1.0.0**, commit
`c9245e6cb0fe7166298068dc983f273ad282f0de`, for both AiConpot and the
Original Conpot comparison sensor. Python 3.14, upstream asyncio supervision,
protocol dependencies, TOML templates, packaging and the frozen dependency lock
replace the 0.6 framework foundation.

AiConpot retains its existing process architecture: one shared boiler state,
two-second local physics, fractional sensor values, history, alarm calculation,
persistence, and the background AI integration. Modbus and S7 observe the same
plant. AI cooldown, bounded adjustments, stale-result protection, telemetry and
session summaries remain. Physics and HMI now start and stop explicitly through
application lifecycle hooks; a reentrant state lock and atomic state-file
replacement protect concurrent protocol access. The saved JSON schema is retained.

The original framework port preserved the local-model image and settings. The
separate hosted release now selects OpenAI; [API_MODEL.md](API_MODEL.md) records
the current provider, validation results and publication gate. Local model
training and AI-only future trajectories remain separate work.
[Earlier trajectory qualification](../qualification/RESULTS.md)
remains preserved as experimental evidence; its failure no longer blocks the
framework migration. It must not be described as successful AI qualification.

The user explicitly confirmed that Original must remain strictly unmodified.
The prepared listener patch is retained as unapplied diagnostic evidence;
AiConpot contains the fix. If the stock baseline still fails validation,
deployment remains on hold. A successful intermittent benchmark does not
erase the deterministic upstream failure described below.

The Original image installs unmodified source from the exact upstream commit.
That release still contains `conpot.__version__ = "0.6.0"` internally. Its native
`conpot_version` field therefore remains `0.6.0`; this is an upstream metadata
inconsistency, not evidence that the old source was installed. Both images carry
`org.conpot.framework-version=1.0.0` and the exact
`org.conpot.upstream-revision` label. AiConpot corrects its own package version.
Native schema-1 records normalize to the pinned deployment's framework release
while retaining `framework.declared_version` and the original `conpot_version`.
Legacy records retain their 0.6 framework attribution.

The HMI layout and `/api/state`, `/api/events`, `/api/ai_metrics` and
`/api/thesis_eval` routes remain. Unsupported comparison scores return null and
render as **Not evaluated**. Old dashboard score constants were not measured
benchmarks. Stock 1.0 includes S7 memory reads/writes; it must not be described as
lacking that upstream capability.

## Validation record

The detailed results below are historical October 25 evidence. Their relative
`data/migration-implementation` links refer to the preserved original migration
worktree, not this fresh release checkout or GitHub. The original archive stays
at `C:/Users/minns/.codex/worktrees/conpot-1-migration/Ai Honeypot/`; private raw
journals, model/dataset files and runtime archives are not copied into the PR.
Fresh hosted-release evidence is separate under ignored `data/migration-api/`.

Current final-source checkpoint: **535 tests and 46 subtests passed** on
Python 3.14.9 in 113.85 seconds, with nine documented skips (three upstream
remote-service tests and six Windows checks covered separately on the host).
The final Ai image is `150798e96817af29865a37fabf9389595648cbe77439fb2b31b7105921549245`.
The earlier a8c82a image passed all 12,000 measured wire requests, but did not
record warmup failures. Runner 3.0.1 now records those separately and treats
them as acceptance failures. Final-image benchmark and hour evidence follow.
The known deterministic stock listener defect remains a deployment hold.


The final-image matched run then passed **12,000/12,000 measured requests and
300/300 retained warmups**, with zero failures. It used ten concurrent clients,
three matched rounds, the controlled AI-response stub and the unchanged timeout
and workload. The real local-model integration was checked separately; its bounded smoke is recorded below.
[Full final benchmark evidence](../data/migration-implementation/results/benchmark-final-lifecycle-warmups-summary.json)
and [image/environment provenance](../data/migration-implementation/results/benchmark-final-lifecycle-warmups-provenance.json)
are preserved alongside every earlier failed attempt.

| Final-image matched workload | AiConpot p95 | Original p95 |
| --- | ---: | ---: |
| Modbus connect/read/close | 256.01 ms | 79.03 ms |
| S7 connection/PDU setup | 51.03 ms | 72.93 ms |

Peak sampled memory was 203.6 MiB / 178.8 MiB (Ai / Original); peak sampled CPU
was 130.36% / 128.97% across multiple cores.

### Final hour result: deployment held

The full mixed-client interval completed **3,600.074 seconds**, without
interruption, at 21:22:30 UTC on 25 October 2026. Protocol acceptance **failed**:
stock Original reset two S7 connections and one Modbus connection. AiConpot
recorded **16,870 successful operations and zero failures**; Original recorded
**14,236 successful operations and three failures**. These are validation
operations, including accepted-write evidence records, not raw wire-request
counts. All **1,452 accepted writes** and **348 cross-protocol write cycles**
completed without a correctness failure. All nine enabled protocols passed their
positive smoke checks on each sensor.

| Mixed-client operation | p95 | Maximum |
| --- | ---: | ---: |
| Ai Modbus read | 26.612 ms | 3,699.363 ms |
| Ai S7 plant read | 46.620 ms | 4,068.753 ms |
| Original Modbus read | 5.477 ms | 4,206.676 ms |
| Original S7 setup | 7.862 ms | 4,171.982 ms |
| Ai HMI read | 14.206 ms | 1,464.367 ms |
| Cross-protocol write cycle | 514.377 ms | 2,441.205 ms |

These are different workloads, so the soak is not a matched comparison. Its
unchanged socket timeout was five seconds; the matched benchmark used three
seconds. Zero Ai failures does not imply uniformly fast replies. The resource
monitor had zero collection errors, restarts or OOM events. Peak sampled CPU and
memory were **101.63% / 276.4 MiB** for Ai and **4.72% / 213.2 MiB** for Original;
periodic resource samples do not measure every short CPU spike.

The resets occurred at 20:44:39.323402 UTC (Original S7), and
21:21:06.411701 / 21:21:06.411968 UTC (Original S7 / Modbus). Bounded standard logs
for both windows are preserved; they contain no exception explaining the reset.
The earlier deterministic accept-race proof remains separate diagnostic evidence.
The original [hour summary](../data/migration-implementation/results/soak-summary.json)
and [resource/operation record](../data/migration-implementation/results/soak-resource-summary.json)
are immutable evidence; the summary SHA256 is
`6d2d2d594f940a2c17fe37bb122c8550c2059105288bdf8e58b6d9e043e2dfbf`.

The [exact ingestion reconciliation](../data/migration-implementation/results/soak-ingestion.json)
**passed for all 190,120 interval records**: 66,654 enhanced Ai events, 73,660
native Ai records and 49,806 native Original records. There were zero missing,
extra, unmatched, malformed or invalid-field records. All five journal identities
and the existing checkpoint container were preserved; every nonempty checkpoint
reached EOF, the persistent queue was empty, and no dead-letter/indexing failures
were recorded. The complete bounded Logstash log export contained no messages.

The private producers stopped cleanly after a bounded 89-second background-work
drain. Their linked ingestion window extends through 21:24:08.824099 UTC without
changing the hour duration or failed protocol result. Exact source-to-index
agreement proves ingestion of the recorded events; it cannot create handler
records for a connection reset before dispatch, and does not overturn the three
observed protocol failures.

**Normal deployment remains on the old application images.** The user requires
Original to remain strictly unmodified and deployment held if failures remain.
No Original patch, source promotion, consistent stopped-writer backup boundary,
normal Elasticsearch snapshot or cutover was performed. Preparatory source,
configuration, saved-object and rollback-image exports are retained. The
[final normal inventory](../data/migration-implementation/results/normal-final-no-cutover.json)
confirms both old application image IDs and unchanged model/ELK images.

All eight private validation containers are stopped and retained as of
21:30:42 UTC, with journals, indexes and checkpoint volumes preserved. Ai,
Original, Logstash and Kibana exited cleanly. The already-idle controlled-response
stub required Docker's 30-second stop timeout (exit 137, OOM false); its active
request count was zero before shutdown. This happened after reconciliation and
does not change the measured hour. See the
[final private status](../data/migration-implementation/results/validation-final-status.json).
No normal service was stopped during this cleanup.

### Historical implementation checkpoints

The following intermediate records are retained for traceability. Their pending
actions and candidate image IDs describe those checkpoints; the final status
above supersedes them. Earlier failures are not erased by later clean intervals.

This document records an implementation checkpoint on **25 October 2026**.
The pre-performance-fix upstream/adapted Python 3.14 suite passed **403 tests and 33 subtests**,
with **3 upstream skips**. The top-level project suite passed **89 tests and
9 subtests** across Linux and Windows; the three PowerShell wrapper checks
skipped in Linux were run successfully on Windows. The delayed-response mock
contamination was fixed before these final results.

The pre-performance-fix AiConpot image was
`sha256:d5088881521105932a55f4203f8db8f3c669fa68889e5628aff363972560f2b2`.
Its short protocol smoke passed, but the first matched benchmark failed the
concurrent Modbus gate (18 of 1,000 requests timed out in its first AI round).
That benchmark is retained as failure evidence and must not be reported as a
passed comparison. Profiling identified journal open/close costs and repeated
state loads under the global request lock. The subsequent source fix reuses a
watched append handle with synchronous flush per record, and the Modbus engine
uses a single transaction snapshot while preserving existing events. The
[in-process comparison](../data/migration-implementation/results/modbus-path-profile-after.json)
reduced ten-thread p95 from about 1,070 ms to 158 ms; this is diagnostic evidence,
not a replacement for the new matched wire benchmark. The complete post-fix
regression run passed **506 tests and 42 subtests**, with **6 skips**; the three
PowerShell-only skips were already covered on Windows. The rebuilt image and
fresh wire benchmark must be recorded below before acceptance.
The old application image successfully loaded a disposable state file written
by the migration engine. The earlier
Docker I/O incident was recovered without cutting over the normal deployment.
The host disk blocker is resolved with approximately **50 GB free**; image
builds and tests have resumed. Post-performance-fix acceptance is in progress. **The hour-long soak, matched benchmark
record, final ingestion verification and normal cutover remain pending at this
checkpoint.** A short smoke test is not a completed soak.

| Check | Recorded result and evidence |
| --- | --- |
| Top-level project regressions | **89 passed and 9 subtests**, combining the Linux run with three mocked PowerShell wrapper checks on Windows: [Linux evidence](../data/migration-implementation/results/offline-top-level-bounded2.xml), [Windows evidence](../data/migration-implementation/results/offline-windows-wrapper2.log). |
| Formatting equivalence and helper compatibility | Black 26.10.1 uses targets `py312` and `py314` to preserve syntax shared with the unchanged helper images. Tuple exception parentheses were restored after the initial 3.14-only formatting exposed a 3.12 incompatibility. All 199 Python 3.14 ASTs remain identical; all five model/importer/bootstrap/wizard helpers parse under actual Python 3.12.10: [compatibility and AST proof](../data/migration-implementation/results/black-python312-compat-ast-proof.json). Conpot still runs on Python 3.14. |
| Production Ruby filters | Tested with Logstash 8.17's bundled JRuby, including legacy/native payload shapes, provenance and AI delta normalization. |
| Live mixed-schema ingestion | [ELK result](../data/migration-implementation/results/elk-migration-validation.json): 9 fixtures initially, 9 after restarting only isolated Logstash with the same checkpoint volume, 10 after one new append. All expected timestamps, sessions, outcomes, framework labels and mapped values passed. |
| Kibana objects and queries | [API result](../data/migration-implementation/results/kibana-api-validation.json): 44 saved objects, all three dashboard IDs, four working data views and zero failed query shards. Both 0.6 and 1.0 framework labels are separately queryable. This is API/query validation; visual rendering is a separate check. |
| Pre-performance-fix image short runtime smoke | [Result](../data/migration-implementation/results/final-image-smoke-summary.json): **68 successful operations**, 7 accepted writes and no failures; five-second mixed-client interval. Includes all nine enabled protocol smokes on both sensors. Earlier smoke evidence remains preserved. |
| Known upstream behavior | Missing-file TFTP requests time out in both exact upstream and the fork. Successful fixture transfer is the TFTP smoke gate. Two diagnostic occurrences are explicitly recorded as upstream limitations, not successful transfers. Initial failure evidence is retained. |
| Pre-performance-fix upstream/adapted suite | **403 passed, 3 upstream skips and 33 subtests** on Python 3.14: [final test report](../data/migration-implementation/results/framework-tests-final.xml). Earlier failure evidence is retained. |
| Rollback state compatibility | [Passed](../data/migration-implementation/results/rollback-state-compatibility.json): the unchanged 0.6 deployment image loaded the migration-written disposable state, preserving analog inputs, coils, physics time and both histories. The test verifies the format; deployment ownership still needs checking at cutover. |
| Bounded existing-model smoke | [Result](../data/migration-implementation/results/existing-model-smoke.json): unchanged Ollama 0.40.8/model digest, one background response accepted in about 135 seconds, telemetry emitted, local physics continued and cached reads remained available. This checks integration availability, not model quality. |
| Post-performance-fix combined regressions | **506 passed, 6 skips and 42 subtests**, including the full framework suite and ten offline project modules: [test report](../data/migration-implementation/results/tests-post-throughput-bridge.xml). Three upstream skips remain; the other three are Windows wrapper checks already passed on the host. |
| Final listener-fix combined regressions | **525 passed, 6 documented skips and 42 subtests** in 107.25 seconds on Python 3.14.9: [test summary](../data/migration-implementation/results/tests-post-accept-fix-summary.json). Candidate Ai image `a8c82a51cfee3198802cfb2e0f7638e10c409934040bf97200102482e1d8abfc`; Original remains unmodified `b4be621934967068141d95c1359f443d7853f264e6dfdfe0bebc3a302bfd66dc`. |
| Verification-label helper | All **490** exact isolated short-smoke document IDs labelled and verified; retrying the stale manifest made zero updates and returned **490 expected version conflicts**, with all existing labels still verified: [apply](../data/migration-implementation/results/verification-label-helper-apply.json), [repeat](../data/migration-implementation/results/verification-label-helper-repeat.json). Normal deployment records are untouched. |
| Final acceptance status | Matched benchmark PASS; full hour protocol acceptance FAILED; exact ingestion PASS (190,120 records); normal cutover HELD. |

Raw evidence is under `data/migration-implementation/`, which is ignored runtime
data. Preserve it locally together with the tracked tests and this report.
[The source/qualification manifest](../data/migration-implementation/pre-migration-manifest.json)
records hashes of the pre-migration source and existing qualification archives.

`benchmark_conpot.py` keeps identical Modbus FC4 connect/read/close and S7
connection/PDU-negotiation workloads for the two variants. It separates the
framework revision, application source revision, runner commit, image identity
and framework-evidence source. Its S7 timings do not measure process reads or
writes; it does not produce physical-realism, deception or LLM-security scores.
The mixed-client soak exercises additional behaviors and is not a matched
performance comparison. Report its latencies separately.

### Reproduce isolated checks

Use only [compose.validation.yml](compose.validation.yml), project
`aiconpot-migration-v1`, with disposable runtime data, ES data and checkpoints.
Never combine it with the normal Compose files. The default private network does
not expose its published ES port on this Docker Desktop host; run backend jobs
through the `runner` service using `http://elasticsearch:9200` and
`http://kibana:5601`. The separate preview network enables loopback HMI/Kibana UI
inspection. The normal ports 9200 and 5601 are not validation targets.

- Bootstrap templates with `elasticsearch/setup_resources.py` against isolated ES
  before starting isolated Logstash.
- `test_migration_elk_live.py --directory <new-empty-dir> --prepare` creates nine
  marked fixtures. Mount that directory as the isolated ingest directory; run
  `--verify <isolated-ES-URL>`, restart only that project's Logstash without
  replacing its checkpoint volume, verify again, then `--append` and verify ten.
  The prepared runtime directory must not be prepared again or overwritten.
- Import dashboard bundles only into isolated Kibana with
  `kibana/import_dashboards.py --url <isolated-Kibana-URL> --no-legacy-cleanup`.
  `test_migration_kibana_live.py` verifies imported identities and executes data
  view runtime-field queries. Its mixed-version check expects the fixtures.
- `validate_runtime.py` accepts explicit isolated sensor names, duration and
  evidence destinations. A completed soak requires `actual_soak_seconds >= 3600`,
  `interrupted: false`, and no unexpected request or correctness failures.
  Collect resource use separately and preserve the final tested image IDs.

After the full soak, send no further test traffic. Allow a bounded drain of the
private AI and session-summary workers with the controlled stub in normal mode,
then stop only the isolated producers. Preserve the original soak summary. Create
a separate ingestion-window manifest with the same run ID and start time, a
reference to the unchanged soak summary and its actual soak duration, and an
extended `finished_at` captured after producer shutdown. This includes AI and
session-summary events created after the clients finish; merely waiting for
Logstash does not extend the checker's event-time window. Allow isolated Logstash
to drain, and export that container's logs from the soak start through the
completed drain. Run `migration/verify_soak_ingestion.py` with explicit
`--directory`, `--summary`, `--elasticsearch`, `--logstash-log` and `--output`
paths. In the runner, use `/workspace/data/migration-implementation/runtime`,
`/results/<ingestion-window-manifest>.json`, `http://elasticsearch:9200`,
`/results/<bounded-logstash-export>.log` and `/results/soak-ingestion.json`.
The helper does not stop services or force a flush. It checks all complete
journal records for valid JSON, compares the inclusive millisecond interval
from the summary with Elasticsearch, detects missing/duplicate/changed records,
checks normalized field types and rejects Logstash mapping/parse failures.
Native records have no generated event ID; the check preserves source
multiplicity and compares every retained source field after documented pipeline
normalization. It does not substitute fixture counts for a real soak result.
Eight host-only Python 3.14 regression tests pass; see the final hour section
for the live ingestion result. A Logstash export containing earlier unrelated failures must not be
used as evidence for a later clean run.

[Normal recovery health](../data/migration-implementation/results/normal-recovery-health.json)
was checked read-only after the Docker I/O recovery: Elasticsearch was green,
Kibana 8.17 available, 23,126 historical documents searchable with zero failed
shards, and all complete lines in the three normal journals parsed. This check
sent no honeypot protocol traffic and changed no normal records or checkpoints.

### Docker recovery and checkpoint identity limitation

The ordinary isolated Logstash restart preserved the same checkpoint identity:
fixture counts remained 9, then became 10 after one append. A later Docker I/O
recovery changed the bind filesystem device from **0:67 to 0:66**, while paths
and inodes stayed the same. Logstash keys file offsets by device and inode, so
it read the retained journals again; the original ten fixtures then appeared
as twenty indexed records. [Checkpoint evidence](../data/migration-implementation/results/docker-recovery-checkpoint-identity.json)
records both device identities. Read-only inspection found the same remount
identity change in the normal deployment's existing checkpoints. Those replayed
historical records are retained; no reset, deletion or deduplication is included
in this migration. Post-recovery health proves availability, not duplicate-free
historical ingestion.

The final-image short smoke still has an exact [491-record comparison](../data/migration-implementation/results/final-image-smoke-ingestion.json)
with zero missing, extra, changed or invalid documents. The later hour-long
window independently passed the same exact comparison for 190,120 records, as
recorded above. [Pre-soak readiness](../data/migration-implementation/results/elk-pre-soak-readiness.json)
records a drained persistent queue and no dead-letter errors.

At normal cutover, retain and restart the **same Logstash container** and its
existing primary data/config directory binds. Do not recreate it or restart
Docker Desktop. Promoted parser files will appear through the existing directory
bind. Capture identities after writers stop and ingestion drains, before stopping
Logstash; compare immediately after restarting that container and before writers
resume:

```powershell
python migration/inspect_ingestion_identity.py --container conpot-logstash --require-drained --output <backup-dir>/ingestion-identity-before.json
# Gracefully stop this existing Logstash container, promote source and back up.
# Restart this same container after compatible templates/mappings are installed.
python migration/inspect_ingestion_identity.py --container conpot-logstash --require-drained --baseline <backup-dir>/ingestion-identity-before.json --output <backup-dir>/ingestion-identity-after.json
```

The read-only helper checks container ID, input/checkpoint mounts, all five
journal device/inode pairs, file sizes and current offsets. At this stopped-writer
boundary, `--require-drained` additionally requires every nonempty journal's
checkpoint offset to equal its file size. Wait for the checkpoint write interval
as well as a drained persistent queue; an unchanged offset alone is insufficient.
Ordinary identity inspection can omit this flag while writers are active.

The after-start check detects replay risk; it cannot undo records Logstash may
already have read. If Docker restarts or a bind remount occurs during downtime,
**abort before starting Logstash**. Keep both applications and Logstash stopped
pending a deliberate, backup-based path/inode/offset reconciliation. Never reset
checkpoints to make a check pass. The helper does not stop services or repair
offsets itself. Seven offline identity checks now cover remount, replacement,
offset regression and the explicit EOF boundary. Together with backup, labeling
and disposable Windows promotion tests, **26 host-only checks pass**: [test log](../data/migration-implementation/results/cutover-guard-tests.log).

The isolated Logstash log records failed external GeoIP update DNS lookups
because the private network blocks external access. Bundled City/ASN databases
load successfully; no fixture indexing or mapping failures occurred.

## Normal deployment inventory and backup boundary

Read-only inspection before cutover found project **`aihoneypot`** rooted at
`C:\Users\minns\Documents\ChatGPT\Ai Honeypot`. Its application containers use
that checkout's `docker-compose.yml` plus `docker-compose.local.yml`.
[The recorded inventory](../data/migration-implementation/normal-deployment-before.json)
is the source of truth; refresh sanitized image/mount/port metadata before the
actual cutover. Never print or commit complete container environment values.

| Resource | Existing identity / path to retain |
| --- | --- |
| AiConpot container | `aiconpot-honeypot`; old image `sha256:5cd5aee8adf08389483f4013bcfa62d3239d6598ffd73a4e1ce90f8f66094a35` |
| Original container | `conpot-original`; old image `sha256:829f8a5c135b370f6105cf7ad3dd7ad99923a8a0bc90e27c9d71d43003f12579` |
| AiConpot state/journals | Primary checkout `data` mounted at `/data`; primary `config/aiconpot.cfg` mounted read-only |
| Original journal | Primary checkout `data/original` mounted at `/data` |
| Elasticsearch | Container `conpot-elasticsearch`, image 8.17.0, named volume `aihoneypot_es_data` |
| Logstash | Container `conpot-logstash`, image 8.17.0, checkpoint/persistent-queue/dead-letter volume `aihoneypot_logstash_sincedb` |
| Logstash input/config | Primary `data` to `/usr/share/logstash/ingest`, primary `logstash/pipeline` and `logstash/config` read-only |
| Kibana | Container `conpot-kibana`, image 8.17.0; saved objects persist in Elasticsearch |
| Local model | `aihoneypot-ollama-1`, `ollama/ollama:0.40.8`; retain `aihoneypot_ollama_data` and `aihoneypot_local_model_downloads` |
| Secret/operator configuration | Primary `.env` and local Compose override; keep private and unchanged |

Keep all inspected host binds, including Ai Modbus 5020/S7 102/HMI 8080,
Original Modbus 5021/S7 1102/HTTP 8081, and every configured UDP/FTP/ENIP port.
Do not substitute isolated ports or copied test data. Existing management binds
remain loopback-only.

Suggested private backup destination is a new timestamped subdirectory of the
**migration worktree's** `data/migration-implementation/backups/`. This is separate
from the primary checkout's source data and avoids recursive backup inclusion.
Preserve old image IDs under dedicated rollback tags and export them with
`docker image save`; record hashes of exports, config copies and journal/state
copies. A source ZIP alone is not a deployment or data backup.

## Cutover procedure (pending execution)

1. Finish all acceptance gates and record the exact tested image IDs. Build
   bootstrap/importer tooling from the migration worktree before downtime. Capture
   the current primary deployment's sanitized inventory and private copies of
   Compose/config files, `.env`, dashboards and the selected image manifests.
   Export Kibana saved objects with deep references as an additional audit copy.
2. Stop only normal AiConpot and Original writers. Allow normal Logstash to finish
   ingestion; require its event counters to settle, persistent queue to drain,
   and no indexing failures. Capture the read-only checkpoint identity baseline,
   then stop the existing Logstash container gracefully so its file offsets and
   queue state are flushed. Stop Kibana before the cluster snapshot to avoid
   saved-object changes during the backup boundary. Leave Ollama unchanged.
3. Copy the now-stable primary state, NDJSON journals and text logs; preserve
   directory structure, sizes and hashes. Archive the stopped
   `aihoneypot_logstash_sincedb` volume, including its persistent queue and dead
   letters, through a separate helper container with the source mounted read-only.
   Keep the live original volume in place; this archive is recovery evidence.
4. Take an **Elasticsearch snapshot**, not a promised-restorable copy of its raw
   data directory. If no snapshot repository is configured, recreate only ES
   using the same 8.17 image and `aihoneypot_es_data` volume, adding `path.repo`
   and a separate writable snapshot-directory bind via an explicit backup
   override. Do not delete or recreate the data volume. Register/verify an `fs`
   repository, take a uniquely named snapshot with all regular indices/data
   streams, global state and feature states (including Kibana), and require
   `SUCCESS` with zero failed shards. Record the repository definition and
   snapshot manifest privately. Keep that repository intact for recovery.
5. Keep both application writers stopped. First run the migrated ES bootstrap
   to install templates and add missing provenance/raw-field mappings to existing
   backing indices. Promote the compatible parser into the primary checkout's
   existing pipeline directory. If no Docker/remount incident occurred, restart
   the **same** Logstash container with its original checkpoint volume and input
   paths, and require the drained identity comparison above to pass. Only then
   start the two tested application images with project identity `aihoneypot`,
   primary data paths, original `.env` and the local-model override. Use targeted
   services with `--no-build --no-deps` so this step cannot rebuild an image or
   recreate Ollama, Logstash or other dependencies. Verify the separately prepared
   data ownership before startup; `--no-deps` does not run data-init.
6. Start Kibana at the unchanged version. Import only the reviewed dashboard
   changes with `--no-legacy-cleanup`; retain IDs and historical objects. The
   ordinary Compose dashboard-importer command now includes that preservation
   flag as well, so later standard starts do not remove legacy objects. Verify
   old index counts/known record IDs, saved objects and stream identities remain
   available. Confirm new enhanced and native records have the intended release
   provenance and are ingested without mapping failures.
7. Verify saved-state continuity before generating labelled deployment checks.
   Confirm both image revisions, application/HMI health, Modbus/S7 wire behavior,
   cross-protocol writes and continuing local physics. Use a recorded validation
   source/time window and run ID; do not present these checks as observed attacks.
   Record final state, resource use, image IDs and any limitations in the final
   migration results and `AGENTS.md`.

**Path handling matters:** launching the worktree's Compose files with their
normal relative paths would bind the worktree's disposable `data`, not the
existing primary journal. After acceptance and backup, the reviewed
`migration/promote_source.ps1` promotes migration source into the primary
checkout while protecting `AGENTS.md`, `.env`, `data` and `artifacts`. Inspect its
plan before applying it. Apply first persists `source-promotion-intent.json`
with every planned path and old/new hash, then flushes per-file start/completion
records to `source-promotion-progress.ndjson`. The final applied manifest is
created only after every operation succeeds. Existing intent/progress or applied
manifests are never overwritten by another apply. If interrupted, reconcile
actual hashes with the intent, progress and source backup before taking another
action; do not silently rerun the promotion. Three disposable-repository tests
verify protected paths, interruption evidence and refusal to overwrite an existing
audit. Deploy from that primary checkout using the existing
`aihoneypot` identity and image overrides selecting the tested builds. Keep the
existing Logstash container and its pipeline directory bind; no worktree bind
override or Logstash recreation is needed. Verify resolved application mounts,
ports and image IDs without printing secrets before targeted `up` commands.

Elastic documents that raw data-directory copies are not a supported cluster
backup even when nodes are stopped; use its snapshot API for the ES portion of
this procedure. [Elastic snapshot/restore documentation](https://www.elastic.co/docs/deploy-manage/tools/snapshot-and-restore).

### Backup helper actions

`migration/backup_elasticsearch.py` is a host-only standard-library helper. Each
command requires a **new private output directory**, so previous backup evidence
cannot be silently replaced. Capture is read-only: it records the exact count,
physical index UUID and up to three known document IDs for each application data
index, and exports Kibana objects with deep references. System indices are
inventoried and protected through the snapshot's feature states. Run capture at
the stopped-writer, drained-ingestion boundary while Kibana is still available:

```powershell
python migration/backup_elasticsearch.py --elasticsearch http://127.0.0.1:9200 --kibana http://127.0.0.1:5601 --capture --output-directory "$backupDirectory/elastic-baseline"
```

After configuring the ES snapshot bind and `path.repo`, stop Kibana and use the
explicit snapshot action. `--writers-stopped` is an operator assertion; the
helper does not stop services. It checks unchanged data counts and known IDs,
cluster identity, permitted repository path and repository verification before
creating a uniquely named snapshot. It will not repoint an existing repository.

```powershell
python migration/backup_elasticsearch.py --elasticsearch http://127.0.0.1:9200 --snapshot --writers-stopped --baseline "$backupDirectory/elastic-baseline/history-baseline.json" --output-directory "$backupDirectory/elastic-snapshot"
```

The fixed repository is `aiconpot-migration-backup`, at
`/migration-snapshots/repository`. The snapshot includes all regular indices,
global state and all feature states. Acceptance requires `SUCCESS`, zero failed
shards, every baseline index and the Kibana feature state. The request manifest
is written before submission; after a timeout or unknown HTTP outcome, recover
with `--check-snapshot <recorded-name>`, the same baseline and another new output
directory. That action only reads the existing snapshot; do not submit a new one
to hide an unknown result. No snapshot deletion or restore is automated.

After cutover, run the separate read-only history check:

```powershell
python migration/backup_elasticsearch.py --elasticsearch http://127.0.0.1:9200 --verify-history --baseline "$backupDirectory/elastic-baseline/history-baseline.json" --output-directory "$backupDirectory/elastic-history-after"
```

It requires the same cluster/index identities, all sampled IDs and counts at
least as large as the baseline. Nine mocked tests pass on Python 3.12 and 3.14;
actual normal capture/snapshot/history verification remains pending. Kibana's
export is an additional review copy; the Elasticsearch snapshot is the cluster
backup. Snapshot request semantics follow the [Elasticsearch 8.17 API](https://www.elastic.co/guide/en/elasticsearch/reference/8.17/create-snapshot-api.html),
and the [filesystem repository documentation](https://www.elastic.co/guide/en/elasticsearch/reference/8.17/snapshots-filesystem-repository.html)
explains the required path configuration.

## Labelling deployment verification traffic

Modbus and S7 have no field for the verification run ID. Keep a dedicated verifier
container's source IPs reserved while checks and the bounded late-AI/session drain
run. Record the run ID, source IP on each normal sensor network, wire-check start
and finish, event-window end and ingestion-drain end in a sidecar manifest beside
the preserved journals. Delayed model replies/session summaries can arrive after
the wire checks finish (the bounded model smoke took about 135 seconds), so keep
the IP reservation until the selected event window closes. Events outside that
window are intentionally not labelled.

Both native and enhanced ingestion normalize source addresses to `source.ip`,
sessions to `session.id`/`session_id`, event time to `@timestamp`, and arrival to
`event.ingested`. The read-only capture below additionally requires the pinned
framework version/ref and one of the four current native/enhanced datasets. It
excludes unrelated records and source-less global physics observations. Use a
second `--source-ip` argument when the verifier has two sensor-network addresses:

```powershell
python migration/label_verification_records.py --elasticsearch http://127.0.0.1:9200 --capture --source-ip $verificationSourceIp --run-id $verificationRunId --start $verificationStartUtc --end $verificationEventEndUtc --ingested-until $verificationDrainEndUtc --output "$backupDirectory/verification-record-manifest.json"
```

Review the bounded candidate count and stored source/session/event IDs. Apply
only that manifest after deployment checks, using the same endpoint:

```powershell
python migration/label_verification_records.py --elasticsearch http://127.0.0.1:9200 --apply-manifest "$backupDirectory/verification-record-manifest.json" --output "$backupDirectory/verification-label-result.json"
```

Apply adds `deployment_verification` to `tags` and the run ID to
`labels.validation_run_id`. It updates only exact backing-index/document IDs with
captured sequence numbers/primary terms, never upserts, and reads those same IDs
back to verify the labels. Existing tags and unrelated source fields are retained.
Only missing label keyword mappings are added; incompatible mappings or existing
labels belonging to another run are refused. No journal is rewritten. Seven
offline regression tests pass. In the isolated stack, all 490 captured short-smoke
records were labelled and verified. Reapplying the same stale manifest made zero
updates, returned 490 expected version conflicts, and verified the existing labels
unchanged. Capture/apply against the normal deployed stack remains part of
deployment verification, not a completed action at this checkpoint.

## Application rollback

Rollback is an application-image/configuration change, not a reset of history.
Stop the migrated application writers, let Logstash drain, preserve all
post-cutover journals and record the failure. Recreate AiConpot and Original from
the saved old image IDs/tags with their previous commands and configuration.
When selecting saved Compose files from the backup directory, pass
`--project-directory "C:\Users\minns\Documents\ChatGPT\Ai Honeypot"` explicitly
with project `-p aihoneypot`, or restore the prior application configuration into
that primary directory. Otherwise relative `./data` binds resolve under the
backup tree. Before the targeted `up --no-build --no-deps`, inspect resolved
application mounts, ports, environment-source paths and old image IDs against the
saved inventory without printing secret values. Do not restore the entire source
archive over the running parser directory.

Retain the migrated parser, additive mappings, original data paths and current
checkpoint volume: that parser accepts both schemas and must continue ingesting
post-cutover v1 records. Keep current ES indexes and saved-object history.

Before cutover, demonstrate that the old engine can load a copied new-format
state using a disposable path and without starting background workers. The
migration retains the JSON shape, but validation is required. Normally roll back
using the latest compatible plant state; restore the pre-cutover state only if
necessary, after preserving the newer file and recording the discontinuity.

Do not reset sincedb, truncate journals, delete indexes, run `down -v`, or copy
old checkpoint files over a still-advanced index. Restoring checkpoints to an
earlier position without a coordinated data restore can replay historical
records. A cluster disaster recovery, if ever needed, uses the verified ES
snapshot and a separately planned reconciliation of later journals; it is not
part of routine application rollback. Model volumes and the model version are
unchanged by either migration or rollback.

## Transient native-logging pause investigation (2026-10-25)

Two matched benchmark attempts remain preserved as failed evidence: the first
had 18 AiConpot Modbus timeouts; after the measured cached-read/journal throughput
fix, the second had 10 Original and 20 AiConpot Modbus timeouts. Those second-run
failures occurred only in the first round. Later rounds and all S7 negotiation
rows passed, but they do not erase the failed observations.

A bounded read-only CPython remote-stack probe on freshly recreated private
containers captured a 2.2-second interval in which AiConpot's native-log worker
owned the GIL at `json.encoder._make_iterencode` entry, called by `json.dump`.
Protocol replies in that interval took up to 2.858 seconds. This identifies the
blocking thread and allocation context; it does **not** establish that the JSON
encoding body or garbage collection caused the entire pause. JIT was unavailable
and disabled. Resource samples continued during the earlier failures, excluding
a complete Docker pause as their explanation.

A separate temporary GC callback probe, with GC settings unchanged, measured one
AiConpot generation-2 collection lasting 202.710 ms alongside a 584 ms reply peak.
Original's longest measured collection was 4.47 ms. Neither probe reproduced a
three-second failure: both diagnostic runs completed 2,050 requests each without
failure, including 25 warmups plus 1,000 measured requests per variant. These
instrumented runs are diagnostic evidence, not acceptance benchmarks.

All callbacks were removed and the private application containers were recreated.
No speculative serializer change or GC tuning was applied. The exact stack/GC
records and interpretation are in
[the diagnostic summary](../data/migration-implementation/results/native-logger-pause-diagnostic-summary.json).
At this historical checkpoint, a fresh unchanged-image benchmark and the complete
hour remained required. Final results are recorded above; this diagnostic run
was not acceptance evidence.


The subsequent uninstrumented full benchmark also failed: ten AiConpot S7
negotiation requests timed out in round2. Its complete samples remain under
`benchmark-matched-conpot1-after-diagnostic`. During the next instrumented full
12,000-request run, one Original S7 request reset; an additional AiConpot Modbus
warmup reset is recorded separately. Root discovered that the private HMI preview
had continued its automatic polling during earlier runs and the beginning of this
probe, and closed all preview tabs at about19:53UTC. Those earlier timings must
not be described as free of extra HMI traffic.

The full probe established a specific failure mechanism. Original's generation-2
GC paused the interpreter for 994.438 ms from 19:52:53.714641 to 19:52:54.709078 UTC,
with the active thread at a `logging.Logger.makeRecord` allocation. The failed
S7 client connected immediately before this pause and received a reset immediately
afterward; no protocol handler entry exists for its source port. AiConpot's
862.788ms generation-2 collection similarly matched a1.05s Modbus latency peak,
with the active thread at the previously observed native JSON allocation point.
These captures establish GC for these intervals, not exact GC durations for the
older uninstrumented three-second stalls.

A disposable real-socket reproduction then demonstrated the shared upstream
accept-loop race: a650ms event-loop pause caused all three clients to reset before
handler dispatch in both upstream and AiConpot. Removing only the500ms
`wait_for(sock_accept)` polling deadline made every corresponding client succeed;
explicit accept-task cancellation still handles shutdown. AiConpot now contains
that minimal fix with pause, deadline-boundary and idle-shutdown regressions.
The identical upstream-only patch is prepared in
`migration/patches/conpot-c9245e6-accept-cancellation.patch`; applying it to Original
was declined by the user, who requires the stock baseline and a deployment hold
if failures remain. No GC tuning or serializer change was
introduced. All diagnostic callbacks were removed and sampler helpers exited.
See [the full correlation](../data/migration-implementation/results/benchmark-full-gc-correlation-summary.json)
and [the deterministic proof](../data/migration-implementation/results/accept-timeout-race-proof.json).
Final acceptance results are recorded above: the matched benchmark passed, but
the full hour failed because stock Original reset three connections. Deployment
remains held and the Original patch remains unapplied.
