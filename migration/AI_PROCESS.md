# AI-owned boiler prototype

This replaces the former local-equations-plus-AI-jitter engine on
`conpot-1.0-test`. It is an experimental bounded process model, not a qualified
real-boiler digital twin. Historical migration and model-qualification evidence
remain historical evidence; their older physics/jitter probes do not validate
this transition contract.

## State and control

Hosted qualification now supports opt-in `AI_SIM_PROMPT_VARIANT=F`, with a shared
OpenAI token estimate, semantic input rendering, checked synthetic examples and
additional rejection guards. Variant A remains the default. The 2026-11-03 run
did not qualify F: confirmation passed 20/80 planned checks and integration 4/20.
See [reproduction and limits](API_QUALIFICATION.md). The model still owns physical
evolution and AUTO decisions; guards never synthesize replacement transitions.

Experimental `AI_SIM_PROMPT_VARIANT=G` instead assigns AUTO hysteresis to the
host and asks OpenAI for actual sensor values using fixed pump bits and explicit
elapsed seconds. Requests split at timed control events; sensor overrides affect
controller feedback while the model receives actual starting values. G currently
requires the OpenAI backend. It retains the same state format and continuity
guards. The November 3 GPT-4.1 evaluation passed 79/80 planned behavioral steps,
missing the all-pass gate; frequent movement-limit saturation also prevents a
claim of calibrated physical accuracy. Neither F nor G is the runtime default.

The central plant store owns actual temperature, pressure and level. Protocols
and the HMI see a detached reported snapshot, with active measurement overrides
applied. Changing a measurement does not replace actual physical state. The
model receives both actual state and measured feedback so a false measurement
can influence its controller decisions and subsequent actuator consequences.

The backend supplies all process evolution and automatic pump decisions.
There are no Python heating/cooling/filling equations, pressure formula, noise
adjustments, interpolation, repaired outputs or numerical fallback. Python owns
accepted controls, clocks, validation, persistence and protocol encoding.

Defaults: temperature target 70 C, level target 75%, cooling hysteresis +/-1 C
and feed hysteresis +/-2 percentage points, specified in the model prompt.
Both loops start AUTO. A pump write latches that loop MANUAL; an explicit AUTO
command releases that authority. Pressure has no automatic control loop.

Supported prototype envelopes: 20..95 C, 0..10 bar and 0..100% level. Invalid
writes and invalid model outputs are rejected, never silently clamped.
Controller-policy violations and the predeclared continuity limits are also
rejected. The 15-second limits are 5 C, 1 bar and 5 level percentage points,
scaled by elapsed time. This is validation, not replacement process evolution.

## Shared wire map

Existing Modbus sensor input addresses/encoding and pump coils are retained.
Input registers remain read-only. The current application's legacy raw address
convention is retained: these are the numeric addresses sent on its wire,
not a new conversion to zero-based human-readable 3xxxx/4xxxx labels.

| Field | Modbus unit 2 holding | S7 DB1 |
| --- | --- | --- |
| Temperature target | 40001, tenths C | DBD16 REAL |
| Level target | 40002, tenths % | DBD20 REAL |
| AUTO bits, cooling/feed | 40003 bits 0/1 | DBB13 bits 0/1 |
| Override status, read-only | 40004 | DBB14 |
| Release override command | 40005 | DBB15 |
| Temperature measurement override | 40006, tenths C | DBD0 REAL |
| Pressure measurement override | 40007, hundredths bar | DBD4 REAL |
| Level measurement override | 40008, tenths % | DBD8 REAL |

Mask bits 0/1/2 mean temperature/pressure/level. Release commands read zero.
Writing an override activates it until release. Inactive override-value
holdings read the current reported value. Modbus FC5/FC15 and S7 DBX12.0/12.1
share the same manual pump authority. Status writes are rejected. Multi-register
writes and each S7 item are validated before mutation; partial sensor/setpoint
REAL writes are rejected. Bytes previously reserved at DB1 offsets 13..23 now
have the documented control meanings.

## Timing, storage and providers

Reads never launch plant inference. Normal updates occur every 15 seconds,
including without network activity. Writes wake the producer after a 250 ms
debounce, with a minimum five seconds between starts and one request in flight.
The model advances to an explicit logical time; inference latency is exposed
as sample age. New commands during a call are retained for the next interval,
and an old result cannot undo them. Recovery is processed in at most 60-second
chunks. Long event lists are paginated without dropping controls. Context
fitting removes older history before shortening the event interval.

Checkpoint schema 2 stores actual state and overrides separately. A legacy
checkpoint is backed up once as `.v1.bak`. Restarts exclude stopped time while
retaining pending commands. `plant_transitions.private.ndjson` records actual
transitions locally and is not part of the public event buffer or summaries.
Unparseable checkpoints fail without overwriting the original file.

The public `/api/state` adds modes, setpoints, override mask and simulation
status/sample age. These fields contain no hidden actual sensor values.

`AI_SIM_BACKEND=openai` uses the existing OpenAI configuration and defaults to
`gpt-4o-mini`; `AI_SIM_BACKEND=ollama` uses the pinned `s7-honeypot-v2` through
Ollama's native chat API, with CPU-only/16-thread/4096-context options.
`OLLAMA_URL` optionally selects its root endpoint. Existing local Compose
`AI_PROVIDER=ollama` and `AI_BASE_URL=http://ollama:11434/v1` remain supported.
The deployment defaults to 30-second request-operation timeouts; plant SDK
retries are disabled. Backoff is 15/30/60 seconds, extended by Retry-After.

Timing settings: `AI_SIM_INTERVAL_SECONDS=15`,
`AI_SIM_MIN_INTERVAL_SECONDS=5`, `AI_SIM_DEBOUNCE_SECONDS=0.25`.
`AI_SIM_AUTOSTART=0` disarms the producer. The historical
`CONPOT_DISABLE_PHYSICS_THREAD=1` test flag remains a compatibility alias for
disabling the model worker. `AI_SESSION_SUMMARIES=0` disables summary inference.

API mode makes calls while idle. Stop development instances when finished.

## Matched comparison and shutdown

`run_process_comparison.ps1` stops other project application instances, freezes
the source and 20 fresh cases, and runs hosted then local evaluation. The
hosted budget is durably consumed before dispatch and cannot exceed 20 attempts.
Errors count; SDK retries and summaries are disabled. Each request is supervised
for 120 seconds, with a 512-output-token cap. An uncertain termination ends that
provider's run. The local warm-up is separately recorded. CPU/RAM samples,
provider usage, raw model output, logical prompts, exact tokenizer counts and
source hashes are retained in ignored `data` results. No checkpoint is selected
or deployed automatically.

Pass/fail covers the disclosed controller/direction/continuity rubric, not
physical ground truth. Continuity criteria at 15 seconds are maximum changes
of 5 C, 1 bar and 5 level percentage points, frozen before evaluation. Report
the two autonomous rollouts separately from independent cases and never replace
an invalid generated state with a reference state to continue a rollout.

The wrapper requires the exact pinned tokenizer JSON (SHA256
`6b9e4e7fb171f92fd137b777cc2714bf87d11576700a1dcd7a399e7bbe39537b`).
The optional comparison image adds tokenizers 0.22.0 to the existing validation
image; it does not modify the host environment or production dependencies.

The 2026-10-31 frozen comparison preceded enforcement of controller/continuity
checks in the runtime. Both models passed only 3/20 planned behavioral cases.
The final guards were checked offline against retained outputs; no new model
calls were made and the original source ZIP/manifest and results remain intact.
Neither model is qualified for autonomous boiler simulation. See the ignored
run's comparison report for counts, failures, latency and source-version limits.

Cleanup runs in `finally`: stop all project AiConpot and Original containers,
disable their restart policies, stop comparison runners/Ollama, and verify
container states and comparison endpoints. Preserve volumes, caches, ELK and
Docker. `migration/stop_development.ps1` also performs this shutdown independently.

## Development startup

Original is now opt-in (`original` or explicit `benchmark` profile) and has
restart policy `no`. Default Windows/Linux local startup omits it. Explicit
`-WithOriginal` / `--with-original` enables it; combining that with
`-HoneypotOnly` / `--honeypot-only` is rejected. For minimum development RAM,
use the honeypot-only option, which also omits ELK. Original's application,
upstream pin, images and stored experiment data are preserved.

A future learned backend must be qualified for this controller/process contract;
the earlier proposed Modelica/SUBNET controls and outputs are not automatically
interchangeable with these pump/temperature/pressure/level inputs and outputs.
