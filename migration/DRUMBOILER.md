# Opt-in drum boiler profile for Conpot 1.0

Implemented profile: `drumboiler-joint-v1`. It keeps the existing background
worker, cached protocol replies, event journal and reported/actual separation,
with a dedicated store, four measurements and three numeric controls. The local
model owns AUTO decisions and physical evolution. The host enforces schemas,
bounds and MANUAL authority; it does not run the offline PI teacher or numerical
boiler as a fallback. Failed replies retain the last valid physical state and
pending events. Offline reference code lives in `qualification/drumboiler_joint_v1`
in the research workspace; no Conpot 0.6 application files were modified.

This change is prepared and tested with recorded simulator replies. It is not
activated, deployed or qualified with a trained Llama model yet.

## Dataset correction on 4 November 2026

Use dataset **drumboiler-dataset-20261104-v2**. The initial v1 corpus is withdrawn:
whole-array previous-error sampling produced inconsistent controller memory
between consecutive rows. Explicit scalar `pre` sampling corrects the teacher;
all 80 episodes were regenerated, with all 10,400 adjacent pairs checked. The
profile identifier and wire addresses remain `drumboiler-joint-v1`.

The bundled initial state and recorded fixture now come from corrected train
episode-100. Windows atomic checkpoint replacement retries only transient
permission/sharing errors, at most six attempts with 310 ms total backoff. Other
errors still propagate and failed writes preserve rollback. No inference is
retried by this file-save repair.

## Activation after model qualification

Use a separate environment file for an isolated Conpot 1.0 instance:

```dotenv
AI_PLANT_PROFILE=drumboiler-joint-v1
AI_MODEL=your-trained-drum-model
AI_SIM_BACKEND=ollama
OLLAMA_URL=http://host.docker.internal:11434
AI_SIM_INTERVAL_SECONDS=15
AI_SESSION_SUMMARIES=0
STATE_FILE_PATH=/data/drumboiler_state.json
```

For host-only execution use `OLLAMA_URL=http://127.0.0.1:11434` and a writable,
separate state path. Rebuild the Conpot 1.0 image to include these files before
using containers. Existing `.env`, services and default profile are unchanged.
The profile rejects a legacy checkpoint rather than reinterpreting its units.
Do not point its state path at the old factory state.

The backend uses Ollama `/api/generate` with `raw:true`, JSON output, temperature
zero, context 4,096 and output limit 1,024. Its prompt is byte-for-byte the same
formatter shipped in the dataset. A chosen tokenizer must still be checked for
BOS/EOS handling and context fit before training/serving. Ollama documents the
[raw completion and JSON options](https://docs.ollama.com/api/generate).

Public snapshots and HMI contain reported values, commands, modes, setpoints,
status and sample age. Actual state and controller memory stay in the local
checkpoint and private transition audit. The initial state is an exported
training-episode state, included as a package resource. No model is loaded by
the offline tests. Legacy session AI summaries are disabled for this profile;
the normal event journal and model telemetry remain.

## Modbus wire map

All addresses below are literal PDU addresses, retaining this project's 30001 /
40001 convention. Float32 values use big-endian bytes and high word first.
Do not apply an extra 30001/40001 offset in the client. All float writes require
two complete registers in FC16; FC6 is only for mode/release masks.

| Unit / function | Address | Value |
| --- | --- | --- |
| 1 / FC4 | 30001–30002 | Drum temperature, °C |
| 1 / FC4 | 30003–30004 | Pressure, bar |
| 1 / FC4 | 30005–30006 | Liquid volume, m³ |
| 1 / FC4 | 30007–30008 | Steam flow, kg/s |
| 2 / FC3, FC16 | 40001–40002 | Feedwater command, kg/s |
| 2 / FC3, FC16 | 40003–40004 | Heater command, MW |
| 2 / FC3, FC16 | 40005–40006 | Valve fraction |
| 2 / FC3, FC16 | 40007–40008 | Volume setpoint, m³ |
| 2 / FC3, FC16 | 40009–40010 | Pressure setpoint, bar |
| 2 / FC3, FC16 | 40011–40012 | Steam-flow setpoint, kg/s |
| 2 / FC3, FC6, FC16 | 40013 | AUTO bits 0 feedwater, 1 heat, 2 valve |
| 2 / FC3 | 40014 | Active sensor-override mask, read-only |
| 2 / FC6, FC16 | 40015 | Write-one release mask; reads zero |
| 2 / FC3 | 40016 | Reserved, reads zero |
| 2 / FC3, FC16 | 40017–40024 | Four reported float32 readings; writes set overrides |

Unit 1 FC4 also accepts zero-based addresses 0–7. Unit 1 coils 0–2 are AUTO mode
bits for the three controls, exposed by FC1/FC5/FC15; they are not old cooling /
feed pump ON/OFF coils. A command write latches that actuator into MANUAL. Setting
MANUAL through a mode bit holds its current command. Mixed writes are validated
before any field changes; read-only/partial floats are rejected.

## S7 DB1 map

DB1 is 64 bytes. Every float32 write must contain all four bytes.

| Offset | Type | Meaning |
| --- | --- | --- |
| 0, 4, 8, 12 | REAL | Reported temperature, pressure, volume, flow; writable overrides |
| 16, 20, 24 | REAL | Feedwater, heat and valve commands; writes latch MANUAL |
| 28, 32, 36 | REAL | Volume, pressure and steam-flow setpoints |
| 40 | BYTE | Three AUTO bits; individual BIT writes supported |
| 41 | BYTE | Read-only override mask |
| 42 | BYTE | Write-one sensor release mask |
| 43 | BYTE | Reserved, read-only |
| 44 | DWORD | Read-only profile version 1 |
| 48 | LREAL | Read-only simulation seconds |
| 56–63 | BYTE | Reserved, read-only |

Sensor bits are 0 temperature, 1 pressure, 2 volume, 3 flow. Temperature spoofing
only changes reporting; the other readings feed their respective AUTO loops.
Unit/DB values and HMI share the same store. Native addresses outside the mapped
profile continue through Conpot's native handlers. Existing benchmark scripts
for the old 3-sensor/2-pump layout are not measurements of this profile.

## Validation and next gate

Final offline validation passed 84 tests plus 13 subtests, including 28 new drum-profile cases. Black and whitespace checks passed. A local wheel build includes all new modules and the initial-state JSON resource. The isolated smoke test ran one
recorded Modelica transition and five coherent real Modbus/S7/HMI read groups,
including MANUAL command, spoof, release and AUTO return. No model calls occurred.
The maximum combined network read time was 125.4 ms. Snap7 disconnects logged the
existing unexpected-COTP messages after successful transactions; all assertions
and listener shutdown completed. The initial attempt used an environment lacking
pymodbus; the passing run used the existing complete qualification environment.

Run `python -m migration.api_protocol_scope conpot/tests/test_drumboiler_profile.py`
and `python -m migration.drumboiler_smoke PATH_TO_NEW_EVIDENCE_DIRECTORY` in the
prepared protocol-test environment. The latter binds only loopback ephemeral
ports and uses a recorded fixture. Full Linux Docker/image qualification and
all-protocol deployment testing remain future work, alongside trained-model
accuracy, generated-history rollouts, recovery, latency and exported-weight tests.


## Hosted GPT-4.1 screening on 4 November 2026

An isolated experiment on corrected dataset v2 completed 78 GPT-4.1 calls:
16 canonical-prompt cases, the same 16 with reference equations, and two
five-minute sequences using generated state and memory. All replies had valid
JSON; 77 passed runtime boundary checks and zero met all frozen numerical
control/physics/memory tolerances. Explicit MANUAL commands were retained.
All 62 Modbus/S7/HMI read groups matched, maximum 128.52 ms; provider-worker
p95 latency was 3.426 s. Both sequences completed but accumulated numerical
error. This does not qualify GPT-4.1 or establish future Llama performance.

Research evidence: qualification/drumboiler_joint_v1/runs/gpt41-20261104-03
in the research workspace, including REPORT.md, raw replies, audit and frozen
source snapshots. Test-only hosted transport was injected into SimulationRuntime;
production serving configuration and existing services were not changed.
The experiment launcher must use PYTHONPATH pointing to the research
qualification directory and `python -m drumboiler_joint_v1.gpt41_validation`,
so the active checkout's separate qualification package does not shadow it.
