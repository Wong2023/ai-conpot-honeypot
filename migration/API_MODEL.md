# Conpot 1.0 with OpenAI

**Current engine:** the AI-owned process redesign is documented in
[AI_PROCESS.md](AI_PROCESS.md). The dated physics/jitter smoke observations and
commands below describe the earlier migration engine, not the new transition
contract or its qualification.

On 30 October 2026 the user replaced Gemini with **OpenAI** and supplied a new
private credential. The earlier selected OpenAI model, **gpt-4o-mini**, is
retained. Empty `AI_BASE_URL` selects the default OpenAI endpoint. Original
Conpot 1.0 must remain completely unmodified. Historical Gemini failures below
remain evidence; Gemini is no longer the active provider.

Continue development on **`conpot-1.0-test`**, locally and at
[`origin/conpot-1.0-test`](https://github.com/Wong2023/ai-conpot-honeypot/tree/conpot-1.0-test).
The user requested this ongoing branch instead of a separate working/target
branch pair. It preserves the complete implementation previously published on
`codex/conpot-1-api-release`; no merge into another branch is needed to use it.

[**Conpot 1.0 PR #12**](https://github.com/Wong2023/ai-conpot-honeypot/pull/12)
is a historical review record. GitHub records that Wong2023 merged it on
30 October 2026 at 18:46:43 UTC; both earlier 1.0 remote branch refs were later
absent. This supersedes the earlier draft/unmerged status. The original review
publication had been explicitly authorized with the known Original limitation
documented. Deployment remains on hold. The 0.6 checkout, previous migration
evidence and local AI research remain separate.

The former head `46c7953` passed one GitHub code-test run (591 tests and
81 subtests, six skips), then failed a later run only on an FTP connection
reset during login in `test_mdtm` (590 passed, 81 subtests, six skips).
The cause is unconfirmed; Black and template checks passed. Renaming the
branch does not resolve that intermittent failure or the Original hold below.

## OpenAI validation: 30 October 2026

- The supplied OpenAI credential returned HTTP 200 for `gpt-4o-mini` metadata.
  Only the ignored `.env.api` contains the real value; the Gemini credential
  was replaced and no further Gemini requests were made.
- **Real OpenAI integration passed.** The plant request completed in 3,626.44 ms
  with 1,588 prompt tokens and 89 completion tokens. Water-level output was
  accepted; newer temperature/pressure values were preserved by stale-result
  protection. This single request is not a comparative latency benchmark.
- Modbus, S7 and HMI reads were consistent at 14.364/46.551/5.650 ms. Physics
  progressed, exactly one logical plant refresh was recorded, and the model
  authored the verified Modbus session summary. Model accuracy was not evaluated.
- **Controlled invalid-key integration passed.** A separate dummy env file
  produced actual HTTP 401/error telemetry in 795.57 ms, no applied AI output,
  deterministic summary fallback, progressing physics and consistent cached
  replies. The working credential file was not changed for this test.
- Updated OpenAI SDK/config/harness/probe checks passed **49 tests and 35 subtests
  on Linux**, plus **83 tests and 44 subtests on Windows** (overlapping runs).
  The first restricted host run retained four local-socket/Git-Bash permission
  failures; the same suite passed with the required host access, without a code fix.
- Current engine/logger hashes match the unchanged core source that passed the
  full 573-test Linux regression run below. The tested image is
  `sha256:e8d16e7fb00f628beffef66c3aba73a8572b91854be7ed0c3f68ff6914aa9334`,
  Python 3.14.9 / Conpot 1.0.0. The API stack is stopped and recreated with the
  working OpenAI configuration, ready for a later explicit start.
- No credential matches were found in 228 prospective release files. Secrets,
  the thesis directory and runtime evidence were excluded from source commit
  `281cb1c53a996498ed474c54d5c51f9da88d472a` and draft PR #12. No normal
  deployment or local-model training occurred; the Original hold below remains.

Redacted evidence is under ignored `data/migration-api/results/`:
`openai-runtime-provenance.json`, `openai-live-first.json`,
`openai-invalid-key.json`, `openai-invalid-provider-status.json`,
`linux-openai-focused.xml`, `openai-host-regressions-unrestricted.xml` and
`openai-publication-privacy.json`.

## Earlier framework and Gemini checkpoints

- Current Linux source: **573 tests and 54 subtests passed**, with nine skips.
  Six Windows-specific checks pass on the host; three upstream remote-service
  tests remain disabled. The additional SDK request-option class separately
  passed **6 tests and 13 subtests** on Linux with no network.
- Windows wrappers and all hosted configuration/component/harness tests:
  **78 tests and 30 subtests passed**. Whole-source Black and Git whitespace
  checks passed. Eight frozen math/history/prompt functions remain AST-identical
  to the preserved migration implementation.
- The first real Gemini 3.8 plant smoke **failed**: no completion telemetry by
  its 120-second deadline. Cached Modbus/S7/HMI reads were consistent at
  20.8/54.0/6.0 ms. A separate tiny generation request returned HTTP 503 after
  25.078 seconds. Metadata HTTP 200 does not establish generation readiness.
- The user reported rate limiting, then explicitly replaced Gemini with OpenAI.
  OpenAI live validation was pending at that checkpoint. No successful hosted
  refresh, model-authored summary or live provider-error scenario is claimed
  from the historical Gemini smoke. Optional request limits were added/tested
  after that failed smoke.
- The isolated API stack is stopped. No Original, ELK, Ollama, training service
  or normal deployment was started or changed by this validation. No commit,
  push, PR or cutover has been performed. The strict Original hold below remains.
- The bounded-request image was rebuilt as `sha256:40221fc1dce3c74bd9c3236cbcdbf7562990bd683ae0b3e289f05954cab7e3f4`.
  Python 3.14.9, Conpot 1.0.0 and installed engine/logger hashes match the current
  source. This final check used no credentials or network; no successful live
  generation after the rebuild is claimed.

Fresh reports, initial failed attempts, command records, image/source hashes and
host-platform limitations are preserved under ignored `data/migration-api/`.
In particular, see `results/linux-final-v2.xml`, `results/linux-sdk-options.xml`,
`results/windows-final-v2.xml`, `results/gemini-live-first.json` and
`results/gemini-tiny-http-diagnostic.json`. These private evidence files are not
part of a GitHub checkout. Counts above describe separate runs and overlap.

## Private provider configuration

Both plant refreshes and session summaries use the existing OpenAI SDK and
[gpt-4o-mini](https://developers.openai.com/api/docs/models/gpt-4o-mini).
The existing [JSON-object response mode](https://developers.openai.com/api/docs/guides/structured-outputs?api-mode=chat)
is retained for plant responses:

```dotenv
OPENAI_API_KEY=YOUR_OPENAI_API_KEY
AI_MODEL=gpt-4o-mini
AI_BASE_URL=
AI_REQUEST_TIMEOUT_SECONDS=30
AI_MAX_RETRIES=0
```

The hosted file explicitly selects a 30-second request timeout and zero SDK
retries so an outage produces visible telemetry promptly. When these optional
settings are absent, the SDK defaults remain unchanged for existing local use.

`OPENAI_API_KEY` contains an OpenAI credential.
Use the ignored `.env.api`, never tracked examples or chat. Git and Docker
exclude private credentials and `docs/thesis/`. For a fresh checkout only:

```powershell
if (-not (Test-Path -LiteralPath .env.api)) {
    Copy-Item -LiteralPath migration/api.env.example -Destination .env.api
}
```

Edit the private file before use. `start-local.ps1` and the local-model Compose
override select Ollama and must not be added for this hosted configuration.

## Isolated validation

`migration/compose.api.yml` uses its own image/project/runtime and outbound API
network, with localhost HMI 28080, Modbus 25020 and S7 2102. It has no Original,
ELK, Ollama, training service or historical-data mount.

```powershell
docker compose -f migration/compose.api.yml config --quiet
docker compose -f migration/compose.api.yml up -d --build
```

Reads and closed sessions can cause billable requests. Obtain the actual running
image ID, then use a fresh evidence filename:

```powershell
python migration/validate_hosted_api.py --provider openai `
  --model gpt-4o-mini --image-id sha256:ACTUAL_IMAGE_DIGEST `
  --output data/migration-api/results/openai-smoke-UNIQUE.json
```

The bounded harness requires an explicit model sensor value accepted by the
unchanged stale-result merge, a nonempty model-authored session summary,
continuing physics and consistent cached Modbus/S7/HMI reads. Successful HTTP
completion alone cannot pass. Additive `ai_application` and `summary_origin`
fields distinguish applied values, stale discards and local summary fallback;
they do not change equations, prompts, merge conditions or fallback behavior.

To test provider failure, create a separate ignored env file with a deliberately
invalid credential. Set `AICONPOT_API_ENV_FILE` to that file's absolute path,
recreate only this disposable stack, and run the harness with
`--expect-api-error` and another fresh output path. It requires error telemetry,
a fallback summary, cached reads, progressing physics and no refresh storm.
Never overwrite the working credential. Restore the real env-file selection
afterward. Malformed/stale-response regressions use controlled local mocks.

```powershell
docker compose -f migration/compose.api.yml stop
```

The harness verifies the Modbus session summary; S7 may also produce a summary
on its own idle timeout. Polling deadlines do not cancel SDK requests inside the
running service. Capture `docker inspect` separately to verify the image ID
supplied to the harness. Stop the private stack and drain workers afterward.

For a narrower Windows diagnostic without protocol services, the portable
`migration/probe_hosted_engine.py` loads the actual engine, logger and physics
in a fresh child, with one plant request and one summary request maximum. Its
30-second SDK deadlines and zero retries are explicit diagnostic differences.
It never substitutes for the container, wire or full acceptance tests:

```powershell
python migration/probe_hosted_engine.py `
  --output data/migration-api/results/component-UNIQUE.json
```

Stopping this private stack retains its results. Integration checks do not
establish learned physical fidelity, real-plant behavior or attacker engagement.

## Acceptance and release hold

The implemented framework port targets pinned upstream Conpot 1.0.0 and
Python 3.14. Shared boiler physics, state, Modbus/S7, HMI, background cooldown,
bounded AI adjustments and stale-result protection are retained. Local model
training and an AI-only plant are outside this migration.

Historical validation passed 535 tests and 46 subtests and a matched controlled
run of 12,000 measured requests plus 300 warmups. The complete hour soak failed:
**three stock Original connection resets**, with zero Ai failures. Earlier
failures/raw evidence remain in the original migration worktree; this fresh
release worktree does not copy its historical runtime or experiment archives.

The user reconfirmed the strict requirement to keep Original unmodified.
Its known listener defect remains an acceptance/deployment hold. Changing
provider or obtaining a clean retry cannot erase the failure. The user separately
approved opening the unmerged review PR with that limitation explicit. This
publication approval does not authorize applying the Original patch, claiming
all acceptance gates passed, merging into main or cutting over. See
[the migration runbook](README.md).

After acceptance and separately authorized deployment, the full Compose can
select the same ignored API file without local-model overrides:

```powershell
$env:AICONPOT_ENV_FILE = '.env.api'
docker compose config --quiet
```

This only selects an `env_file` path; it does not substitute secrets from shell
variables, start services, replace the 0.6 stack or authorize cutover. Without
this selection, the existing `.env` default is preserved.
