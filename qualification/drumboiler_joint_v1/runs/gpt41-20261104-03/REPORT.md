# GPT-4.1 drum profile experiment - 4 November 2026

The corrected software passed its protocol checks, but GPT-4.1 failed numerical simulation/control screening. No deployment was made.

Use the corrected `artifacts/drumboiler-dataset-20261104-v2/drumboiler-training-handoff-v2.zip` for teammate training. The original v1 corpus is withdrawn for a controller-memory sequence defect. Restart from the original pretrained base; do not mix revisions.

## Completed results

All 78 planned calls returned gpt-4.1-2025-04-14 and structurally valid JSON. Seventy-seven replies passed runtime boundary checks; no reply passed all control, physical-state and controller-memory accuracy requirements. Every explicit MANUAL actuator command was preserved.

| Condition | Calls | Runtime accepted | Control | Physics | Memory | All criteria |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| canonical | 16 | 15 | 2 | 6 | 0 | 0 |
| ordinary_rollout | 22 | 22 | 0 | 0 | 0 | 0 |
| reference_informed | 16 | 16 | 2 | 8 | 0 | 0 |
| spoof_recovery_rollout | 24 | 24 | 9 | 2 | 0 | 0 |

The canonical prompt matches the Llama handoff. The reference-informed condition adds explicit PI gains/rules and boiler equations; it is a separate prompt condition. Neither GPT condition was fine-tuned on the corpus. Only validation examples and analytical zero-time cases were sent to the model. The held-out test data was not used for inference.

## Generated-history sequences

Both sequences completed 300 simulated seconds, carrying model outputs into the following input. The ordinary sequence includes an individual MANUAL/AUTO change. The recovery sequence includes spoof/release and combined MANUAL/AUTO events. Final absolute differences from the reference:

| Sequence | Temperature C | Pressure bar | Liquid volume m3 | Steam flow kg/s |
| --- | ---: | ---: | ---: | ---: |
| ordinary_rollout | 1.5886 | 1.9450 | 0.1658 | 0.6881 |
| spoof_recovery_rollout | 10.8407 | 7.0944 | 9.9666 | 11.3880 |

All 62 loopback Modbus/S7/HMI read groups matched; maximum combined read 128.52 ms. Provider-worker p95 latency was 3.426 s. Actual token use: 97,439 input / 16,252 output. Minimum sampled available RAM: 1.226 GiB. No provider retries or resource stop.

The one rejected canonical all-MANUAL reply had incorrect output mode-memory flags. A substantive numeric example: target pressure 89.5090 bar minus reported pressure 94.8634 bar requires control error -5.3544; the reference-informed reply returned +5.3544. Extra controller instructions did not produce qualified behavior.

## Scope and reproduction

Frozen screening limits are in protocol.json: sensors 0.25 C / 0.5 bar / 0.25 m3 / 1 kg/s; commands 0.05 kg/s / 0.05 MW / 0.0001 valve fraction; previous-error memory 0.001 in its feedback units. These are exploratory tolerances, not industrial safety limits. Rollout discrepancies combine controller and dynamics error. Same event-family validation and short controlled-clock runs do not qualify unseen scenarios or deployment.

The active Conpot 1.0 store and SimulationRuntime were exercised with a temporary hosted backend. Configuration changes went through the store; live protocol read consistency was checked after steps. The separate corrected-fixture smoke test covers protocol writes. Existing services, defaults and trained-model serving configuration remain unchanged.

Run the read-only audit from the research workspace:

```powershell
$env:PYTHONPATH = 'C:\Users\minns\Documents\ChatGPT\Ai Honeypot\qualification'
& '.\data\api-qualification-implementation-20261103\venv\Scripts\python.exe' -m drumboiler_joint_v1.gpt41_validation audit --output qualification/drumboiler_joint_v1/runs/gpt41-20261104-03
```

The audit passed request/reply/score replay for all 78 calls, unchanged frozen source/data hashes, and model-generated state/memory history. See records.json, attempts/, summary.json, audit.json, diagnostics.json, sources.json and source_snapshot/. Raw evidence is retained locally. A prior worker-import failure in run -02 made no OpenAI call; its reserved attempt remains recorded. Do not reuse a paid-run directory.

The returned fine-tuned Llama requires its own numerical, sequence, export/quantization and protocol tests. This result neither qualifies nor disqualifies those future weights.
