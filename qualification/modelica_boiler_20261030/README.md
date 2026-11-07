# Modelica DrumBoiler: SUBNET data-generation pilot

Date: 2026-10-30. **PASS for generating useful local control-response data. SUBNET accuracy, training readiness over a wider domain, and Conpot integration are not established.**

The user authorized testing DrumBoiler as a source of SUBNET training examples. No model was trained, no neural-model inference was performed, and no Conpot application, configuration or service was changed. Migration and previous SUBNET holds remain active. No commit, push or deployment occurred.

## What actually ran

The official Modelica Standard Library 4.0.0 source was pinned to commit `6626538a236a34a390655b55d5e8c906bfe31772`. OpenModelica 1.27.1 was downloaded from its official release server, checksum verified, and extracted into this task folder. Its installer was not executed. No global PATH or registry configuration was added. The compiler's user-data directory was redirected into the task folder for the successful build. Docker was not started.

The stock model and an external-input wrapper compiled and ran. The wrapper instantiates the upstream boiler unchanged and supplies scheduled fuel heat and steam-valve commands. The stock internal feedwater PI controller remains active.

| Check | Measured result |
|---|---|
| Completed simulations | 24/24 accepted runs reached their requested end with successful solver logs |
| Data | 435,618 raw rows, including event rows; 435,024 regular one-second samples; approximately 159 MB of CSV |
| Simulated duration | 120.83 hours including repeats, common startup and refined reruns; **not 120.83 hours of independent training data** |
| Mixed-control pilot | Three independent random seeds, 13.17 hours total after their common 9,000-second prefix |
| Operating commands after startup | Fuel 320, 360, 400 MW; valve opening 0.8, 0.9, 1.0; all nine pairs in each mixed episode |
| Mixed-control timing | Holds selected from 120, 300, 600 and 900 seconds, plus final recovery |
| Repeatability | Stock repeat outputs identical numerically |
| Wrapper equivalence | Maximum stock/wrapper difference below 2e-9 in all four public outputs |
| Numerical comparisons | 12/12 passed: stock repeat, wrapper equivalence, seven step/center and three mixed-sequence refinements |
| Domain and completeness | No missing grid samples, nonfinite values, dry/overfull drum volumes, or pressure-domain violations in accepted runs |
| Runtime | 63.78 seconds total subprocess wall time for the 24 simulations; excludes download, extraction, compilation and auditing |

The frozen nominal settings were DASSL, tolerance 1e-7, maximum internal step 2 seconds and one-second output. Refined runs used tolerance 1e-8 and maximum internal step 1 second. Maximum differences across the matched comparisons were:

| Output | Maximum absolute difference | Frozen acceptance threshold |
|---|---:|---:|
| Steam sensor temperature | 0.00002246 °C | 0.02 °C |
| Pressure | 0.00002781 bar | 0.02 bar |
| Steam flow | 0.00005393 kg/s | 0.05 kg/s |
| Liquid volume | 0.00001501 m³ | 0.002 m³ |

These are simulator convergence results, not prediction errors from a trained model.

An independent data review reproduced all 24 run checks and 12 comparisons and
verified raw CSV hashes against their run manifests. All 13 audit tests passed,
including the observed shifted-event timestamp regression.

## Why the data is useful

We can change one control while holding the other fixed, start from the same complete history, and compare against a no-change run. All six paired intervention runs had identical public-output histories before the intervention. This supplies the intervention evidence that passive recordings often cannot provide.

For example, at the center operating point of 360 MW and 90% valve opening:

- Raising fuel to 400 MW increased pressure by 6.12 bar after one minute and about 10.74 bar near the end of the changed hour, compared with the unchanged run.
- Opening the valve from 90% to 100% immediately increased steam flow by 17.83 kg/s; after one minute pressure was 4.60 bar lower. The eventual flow response differs from the immediate jump, so learning only a static sign rule would be inadequate.
- Water volume moved temporarily, then the internal controller restored it toward 67 m³. Returning the commands restored the original operating point.

![Measured paired responses](control-responses.png)

Mixed episodes produced post-prefix pressure approximately 69.64–117.54 bar, steam sensor temperature 285.46–323.10 °C, steam flow 112.74–227.50 kg/s, and liquid volume 62.67–70.72 m³. These are observed ranges, not certified operating limits. The mixed episodes did not exercise feedwater saturation at 0 or 500 kg/s after the prefix.

Independent source/CSV checks confirmed the mass, energy, PI and valve identities. The largest accumulated trapezoidal diagnostic residuals were approximately 0.251 kg for mass and 0.315 MJ for energy in the expanded-output runs; these integrate sampled data and are not exact solver residuals. Raw values were retained without target clipping, replay substitution or repairs. The upstream feedwater limiter is an intentional part of the simulated plant.

## Important contract choices before any training

1. **The controls are fuel heat and steam-valve opening.** Feedwater is controlled internally. This preserves a boiler scenario but is not a direct replacement for the current cooling/feed-pump controls or its 25–95 °C gauges. No interface changes were made.
2. **The plant has memory.** Pressure, liquid volume and the PI integrator affect its evolution. Each episode repeats full initialization and startup. A future SUBNET encoder needs sufficient prior controls and outputs; resetting only visible sensors would not recreate the same state. Diagnostic hidden state must not silently become an unavailable runtime input.
3. **Steam flow responds immediately to the valve.** The existing local SUBNET configurations use `feedthrough=False`. A same-timestamp post-command steam-flow target does not fit that contract automatically. Use explicit pre/post command timing, select continuous outputs for a first model, or later approve a decoder with direct input dependence. This pilot changes none of those implementations.
4. **The stock steam-temperature sensor has a startup artifact.** At zero flow its stream-enthalpy calculation gives 163.18 °C while the drum itself is 99.61 °C. The difference rapidly falls, but small property-evaluation differences persist. Do not assert exact equality between `T_S` and saturation temperature. For a future drum-temperature target, the proposed signal is `plant.evaporator.T - 273.15`; keep the original sensor separately. This is a proposed training contract, not an implemented Conpot change.
5. **The tested range is deliberately limited.** Closed-valve heating, dryout, feed-pump failures, reverse flow, new controller settings, uncertain physical parameters and arbitrary attacks are not qualified. The example does not establish how a real boiler would behave in those cases.
6. **Fresh evaluation episodes are still needed.** These inspected pilot runs are development evidence. Do not call them untouched model tests or randomly split overlapping time windows across training/test. New seeds, initial conditions and held-out command sequences must be assigned before a later learning experiment.

A useful initial SUBNET experiment would predict pressure and water volume from fuel/valve history, optionally adding true drum temperature. Four public output columns do not imply four independent dynamic states. Autonomous rollouts on fresh control sequences must establish accuracy and drift before any integration decision. Synthetic-source agreement would still not validate a real boiler or prove improved attacker engagement.

## Event sampling and setup failures retained

The raw solver emits before/after rows at a control event, sometimes slightly after its nominal second. A nominal return event appeared at `12600.00000012605`. The initial 0.1-microsecond timestamp matcher selected the before-event row, falsely mismatching the controls against the refined run. `audit-before-event-alignment.json` preserves that result. The final matcher explicitly selects the last raw row within **1 microsecond** of each integer second; it does not interpolate missing seconds or change values. All frozen output-error thresholds remain unchanged.

The initial compile failed because MSYS synchronization-object creation was denied by the sandbox. Automatic review permitted the scoped native compile retry. A wrapper that extended a top-level model also overconstrained its external input connectors; composition fixed it. The first runtime invocation used old override syntax and lacked the local Jacobian support file; it failed before generating usable data. Its log is retained under `runs/stock_setup_failure`. These setup attempts are excluded from the 24 accepted simulations.

The successful compilation retained upstream warnings about unpatched ModelicaServices and redundant/conflicting alias start/nominal values. Pinned source was preserved; successful initialization, stock/wrapper agreement, independent consistency checks and numerical refinement provide measured evidence for this pilot. They do not establish every other ModelicaServices feature works.

## Evidence and reproduction

- `pilot-policy.json`: output thresholds and scope frozen before simulation.
- `BoilerExperiment.mo`, `compile_models.py`, `run_pilot.py`: wrapper, build and prescribed scenarios.
- `runs/<name>/controls.txt`, `run.json`, `simulation.log`, `result.csv`: commands, settings, execution and raw data, with per-run hashes.
- `audit-summary.json`, `response-summary.json`: aggregate results and paired effects.
- `independent_review/audit_csv.py`: separate finite/domain/grid/PI/input/convergence checker.
- `independent_review/findings.json`, `actual-data-review.json`: independent review of actual data and the future SUBNET contract.
- `source_review/run_consistency.json`: independent source identities and balance diagnostics.
- `preservation-after.json`: all 316 inventoried project files and 4,332 extracted source files remained byte-identical to their references. AGENTS.md and preexisting .gitignore edits were excluded from the project inventory.
- `runtime-download.json`, `runtime-assembly.json`, `sources/manifest.json`: provenance. The source manifest's no-execution field describes the earlier download stage; the pinned source was subsequently compiled and executed as documented above.

Runtime, sources and raw runs are locally ignored by this qualification folder's `.gitignore`. Existing evidence is not overwritten by the scenario runner. Reproduction should use a fresh isolated task folder; compile once, run `baseline`, `steps`, then `mixed`, followed by `audit_pilot.py`, `summarize_responses.py` and `verify_preservation.py`.

Primary sources: [pinned DrumBoiler source](https://github.com/modelica/ModelicaStandardLibrary/blob/6626538a236a34a390655b55d5e8c906bfe31772/Modelica/Fluid/Examples/DrumBoiler.mo), [Modelica 4.0.0 documentation](https://doc.modelica.org/Modelica%204.0.0/Resources/helpDymola/Modelica_Fluid_Examples_DrumBoiler.html), [OpenModelica 1.27.1 release](https://github.com/OpenModelica/OpenModelica/releases/tag/v1.27.1), [SUBNET paper](https://proceedings.mlr.press/v144/beintema21a.html).
