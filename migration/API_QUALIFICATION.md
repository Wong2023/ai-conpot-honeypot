# Hosted API qualification for the AI Conpot 1.0 boiler

The research goal is longer attacker engagement through convincing process
responses to pump commands and sensor manipulation. This stage tests the software
and the synthetic behavioral contract. It does not measure attacker engagement,
Modelica trajectory error or real-boiler accuracy.

## Runtime selection

Set `AI_SIM_BACKEND=openai`, `AI_MODEL=gpt-4o-mini` and
`AI_SIM_PROMPT_VARIANT=F` in an isolated development instance. The default remains
variant A; A–E prompts and old evidence are preserved. F is not promoted by a run.
The existing API key is read from the environment or the runner's `--env-file`;
never put it in a command argument, report or committed file.

F uses named physical inputs, explicit elapsed seconds, feedback overrides,
ordered events and synthetic worked examples. Reporting-only pressure overrides
are excluded from the model view, while the original host request retains their
acknowledgements and reporting behavior. The model still produces all physical
values and AUTO pump outputs. Additional F guards reject provable direction,
controller-memory and causal-timing violations; they do not replace predictions.

The runtime and runner share `make_backend`, request preparation, strict JSON
output, the OpenAI token estimate and semantic validation. Token estimates use
pinned tiktoken; actual provider usage is recorded separately. Input preparation
retains the existing history-first trimming/event-pagination policy. Cases are
small enough to fit without changing their event horizons.

## Bounded execution

Use Python 3.14 with the pinned project dependencies. The focused host harness
needs OpenAI/httpx/tiktoken, psutil, pytest, pymodbus, python-snap7 and the Conpot
core dependencies. `migration.api_protocol_scope` loads the real target protocol
modules without the package initializer's unrelated all-protocol dependencies.
This is not a test of the complete Conpot CLI or Docker image.

For the Windows host harness, the tested dependency subset is pinned separately:

```powershell
uv venv --python 3.14.6 data/api-qualification/host-env
uv pip install --python data/api-qualification/host-env/Scripts/python.exe -r migration/api_qualification_host_requirements.txt
data/api-qualification/host-env/Scripts/Activate.ps1
```

Run commands from the Conpot 1.0 repository root. This subset intentionally omits
unrelated protocol dependencies; it is not a production installation. The complete
project install on this laptop stopped at `crc16` because MSVC build tools were
unavailable. Docker Desktop was stopped and was left stopped.

```powershell
python -m migration.api_protocol_scope test_api_qualification.py conpot/tests/test_ai_process.py conpot/tests/test_plant_controls.py conpot/tests/test_plant_timing_history.py conpot/tests/test_modbus_migration.py conpot/tests/test_s7_plant_migration.py
python -m migration.api_qualification --run-dir data/api-qualification/NEW-RUN --stage prepare
python -m migration.api_qualification --run-dir data/api-qualification/NEW-RUN --stage development --revision 1 --env-file .env.api
```

Review development failures before revising F. At most three revisions are allowed
(`--revision 2` and `--revision 3`), with 20 cases each. Never edit a stage's frozen
source, rubric, cases or results. New input/wording changes must pass offline
checks before the next revision. The independent rubric and reserved confirmation
cases remain fixed throughout development.

Select the revision with the most passing cases, then lowest p95, then earliest
revision. If it is not the current source, restore the selected revision's exact
changed prompt module from its preserved source copy before confirmation. The
runner checks every selected source hash. Do not overwrite unrelated work.

```powershell
python -m migration.api_qualification --run-dir data/api-qualification/NEW-RUN --stage confirmation --env-file .env.api
python -m migration.api_qualification --run-dir data/api-qualification/NEW-RUN --stage integration --env-file .env.api
python -m migration.audit_api_qualification data/api-qualification/NEW-RUN
```

One durable budget covers all stages: 60 development, 80 confirmation and 20
integration attempts, 160 total. A failed or uncertain attempt is charged before
dispatch. The two-hour deadline starts at the first attempt and is never reset.
The SDK uses no retries and a 30-second operation timeout; each request has a
120-second supervising-process deadline. Only one request runs at a time.

Available RAM is sampled every five seconds. Admission requires at least 1 GiB;
two consecutive samples below 1 GiB, a failed/stale monitor, authentication/rate
limit/connection failures, uncertain timeout or changing model identity halt the
run. A persistent halt cannot be bypassed by starting another stage. No existing
budget is reset and no unrelated application is stopped to free memory.

## Qualification and integration

Confirmation comprises 20 unseen parameterized scenarios repeated twice and two
20-step generated-history rollouts (normal and attack/recovery). A rejected or
incorrect rollout step stops that rollout; remaining steps count as failures.
No reference trajectory is substituted. Exact controller labels are used only
when determined by the input; uncertain positive-duration deadband histories are
not guessed. Pressure reporting independence is a deterministic input-isolation
check, not equality between separate generative responses.

Integration starts actual Conpot Modbus, S7 and HMI servers on dynamically chosen
loopback ports in one isolated Python process. It uses the real plant store,
SimulationRuntime and provider factory, with a controlled logical clock and 20
transitions. Pump, mode and release writes use Modbus; sensor overrides use S7.
Reads during inference and after each transition check coherent reported values
with Modbus integer, S7 REAL and HMI two-decimal encoding. A commit between separate
reads is allowed; mixed values within one snapshot are not. All listeners stop
after the run. Docker, Ollama, Original and ELK are not started by this harness.

Every confirmation and integration check must pass, both rollouts must complete,
and p95 backend inference must be below the existing 15-second update interval.
Worker process startup is not included in backend latency. Integration uses
controlled time; it is not a continuous real-time endurance test. Software tests
separately exercise periodic scheduling, concurrent writes, restart and failures.

Raw replies, independent scores, guard acceptance, sample age, simulated progress,
usage, memory samples, source snapshots and immutable case definitions are stored
under the ignored run directory. Rejections remain model failures even when guards
work correctly. `qualification.json` stays false unless all gates pass.

## Later Modelica and Llama work

Modelica can generate supervised training targets, but the existing fuel/steam
valve dataset does not exercise this cooling/feed pump and spoofed-feedback task.
A matched reference must first expose those controls and controller outputs.
Fine-tuning would then be tested on separate episodes and autonomous trajectories;
it does not guarantee accuracy. This runner performs no training or simulation.

## Recorded 2026-11-03 result

`data/api-qualification/run-20261103-01/REPORT.md` records an **unqualified** run:
125 API attempts, development 7/20, 5/20 and 8/20; confirmation 20/80 planned
checks (17/40 independent and 3/40 rollout steps), and integration 4/20 model
transitions. All 20 integration protocol consistency checks passed. There were
35 skipped rollout steps, counted as failures. No candidate was promoted.

The archived run's final offline suite passed 172 tests. A Windows connection-shutdown
repair was made after live evaluation and verified offline; the run's archived
source is preserved, with the exact difference listed in `final_source.json`.
That cleanup repair left the evaluated prompt, model adapter, store, rubric and
protocol processing unchanged. Later work simplified F and added the experimental
host-controlled AUTO variant G; current source is not the frozen source for this
historical run. See [current variant behavior](AI_PROCESS.md) and the dated
AGENTS.md records for subsequent evaluations and their limits.
