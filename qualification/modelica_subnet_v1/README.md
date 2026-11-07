# Modelica + SUBNET offline qualification

This package implements the user-approved first experiment. It does not import
or modify the Conpot application, contact an inference provider, or start Docker.
A completed program or a passing software test is not a qualified boiler model.

The fixed task uses fuel 320/360/400 MW and valve 0.8/0.9/1.0 to predict pressure
in bar and liquid volume in m³ during warm operation. The reference's internal
feedwater PI remains active. The model has four latent coordinates, two 64-unit
Tanh layers, a learned incremental transition, two-second steps and 300 rows of
past controls/readings. Future measured outputs and true simulator hidden state
are never inputs to an autonomous continuation.

## Environment and commands

Reuse the existing verified CPU environment. The known interpreter on this host
is `C:/Users/minns/.codex/worktrees/conpot-1-migration/Ai Honeypot/data/subnet-two-tank/venv/Scripts/python.exe`.
The runner checks PyTorch 2.11.0+cpu, NumPy 2.4.4, ONNX 1.20.1, ONNX Runtime
1.24.3 and the five pinned deepSI source blobs. It verifies all 4,332 extracted
Modelica source files against the original pinned archive and the exact audited
compiler, wrapper, executable, initialization and Jacobian files. No installation
or compilation is needed when these existing artifacts match.

Run from the repository root in PowerShell:

```powershell
$qualificationPython = 'C:/Users/minns/.codex/worktrees/conpot-1-migration/Ai Honeypot/data/subnet-two-tank/venv/Scripts/python.exe'
& $qualificationPython -m pytest qualification/modelica_subnet_v1 -q
& $qualificationPython -m qualification.modelica_subnet_v1.run --prepare-only
& $qualificationPython -m qualification.modelica_subnet_v1.run
```

Every new experiment receives a fresh ignored directory below
`data/modelica-subnet-v1`. The JSON output identifies it. To continue a prepared
run or one stopped at the initial RAM gate, pass that exact directory:

```powershell
& $qualificationPython -m qualification.modelica_subnet_v1.run --run-dir 'data/modelica-subnet-v1/run-REPLACE-WITH-EXACT-ID' --resume
```

The runner refuses to retry a partially executed or final-exposed experiment.
An OS-held exclusive lock prevents multiple qualification runners. A stale
lock-file's existence alone does not block a later run; the kernel releases
the lock when its owner exits. Do not manually restart failed seeds or substitute
another checkpoint after opening final results.

## Stages and resource limits

1. Freeze implementation/configuration, environment and all 112 control schedules;
   hash the preserved application/experiment evidence.
2. Require at least 6 GiB available RAM, then generate six fitting and two
   development mixed episodes with independently checked nominal/refined runs.
3. Within a shared two-hour development budget, profile 100 updates at each
   30/150/450-step horizon and choose batch 16, 8 or 4 solely for memory. Run a
   two-trajectory capacity check requiring at least 50% lower normalized loss.
4. Generate all fitting/development episodes, refit fitting-only normalization,
   and select a causal ridge ARX baseline within the remaining development budget.
   Reference generation does not consume the CPU optimization allowance.
5. Train seeds 0/1/2 sequentially, each capped at two hours including validation:
   500 updates at 60 seconds, 1,500 at 300 seconds and 2,000 at 900 seconds.
   Prediction-quality failures in interim validation are recorded; they do not
   shorten this fixed recipe. Numerical optimization/resource/budget failures do.
6. Require all seeds to finish and at least two seeds to pass development gates.
   Select only update 3,000/4,000 checkpoints, then freeze identities before
   generating or reading final sensor trajectories.
7. Evaluate final data once, independently audit saved predictions, and export
   only a passing checkpoint. Verify ONNX generated trajectories, all original
   gates, JSON restart, CPU timing and numerical endurance.

During generation/training, stop at process-tree RSS above 4 GiB, available RAM
below 2 GiB for 15 seconds, less than 2 GiB free disk, or experiment artifacts
above 2 GiB. Child simulation processes are supervised. Only a failed task's
own children may be stopped; unrelated applications/services are never stopped.
Resource/budget stops are **incomplete**, not model qualification. Checkpoints
and failure records are retained.

## Data and scoring contract

Mixed episodes use fitting seeds 61000–61023, development 62000–62007 and final
63000–63007. All repeat the complete stock startup, then 1,800 seconds of varied
preconditioning and two scored hours. Data before second 9,000 are excluded from
training windows; scoring starts at second 10,800. The first nine scored commands
visit every pair with 300-second holds, followed by seeded 120/300/600/900-second
holds. The final hold extends to the endpoint. Each partition additionally has
three paired prehistory groups (unchanged and four intervention branches), with
1,800-second interventions and 1,800-second returns, plus nine one-hour holds.
Related branches and refinements never cross partitions. The first two fitting
mixed episodes are used for the capacity diagnostic.

Retain raw event rows and take the last raw row within one microsecond of each
integer timestamp. The two-second representation must reconstruct one-second
pressure/volume within 0.02 bar/0.002 m³, with peak displacement at most two
seconds. Interpolation is used only in that reference-sampling diagnostic.
Every episode must also pass solver completion, raw finiteness/domain, schedule,
hash and all four original nominal/refined convergence checks. Failures are not
repaired or replaced by a different seed.

The index convention is `y[k]=h(x[k])`, then `x[k+1]=f(x[k],u[k])`; the encoder
uses `[k-300:k]`. Forecast horizon H includes H+1 points and exactly H transitions.
Full trajectories initialize once; rolling forecasts are separate experiments.
Batch-one exports provide `encode([1,300,2],[1,300,2])->[1,4]` and
`step([1,4],[1,2])->([1,4],[1,2])`, where step returns the following readings.

Acceptance requires each episode/family NRMSE ≤0.30 using fitting standard
deviations, RMSE ≤2 bar/0.5 m³, and event forecast errors at 60/180/600 seconds
≤0.80 times persistence and no greater than the development-selected linear
baseline. When persistence error is below 0.05 bar/0.01 m³, use those absolute
limits and disclose the excluded ratio. Linear orders 1/10/60/300 and ridge
penalties 1e-6/1e-3/1/100 are selected by development autonomous worst NRMSE,
then mean, order and penalty. Linear models receive no future measured outputs.

Paired meaningful effects (≥1 bar/0.25 m³) require the correct sign, effect error
≤max(20% of reference peak,0.5 bar/0.1 m³), and peak-time error
≤max(10 seconds,20% of reference peak time). Peak time is the first sample at
99% of maximum absolute effect. Smaller effects use maximum absolute paired
trajectory error. Recovery bands are max(5% of peak,0.1 bar/0.02 m³), sustained
for 120 seconds; timing error must be ≤max(30 seconds,20% of reference recovery).
Censored meaningful recovery is inconclusive and cannot pass.

There are no output clamps, recorded-output replacements, repeated state resets
or runtime physics corrections. Export parity uses normalized one-step
atol/rtol 1e-5 and maximum trajectory difference 1e-3. Following 100 warmups,
10,000 sequential CPU calls must have p99 <50 ms and maximum <200 ms.
The 24-simulated-hour endurance run checks finite/domain behavior only, not
24-hour accuracy. These thresholds are project requirements, not achieved
measurements or real-equipment certification.

## Results and boundaries

Each run retains sources, manifests, nominal/refined raw CSVs, split-normalization
evidence, checkpoints, all seed outcomes, raw predictions, independent audit,
plots, timings, restart snapshot and status. Final exposure forbids retuning or
replacement-checkpoint selection. Failed or incomplete runs retain a diagnosis.

The JSON snapshot remains a valid persistence design: it stores latent memory,
controls, simulation tick and model/normalization identity, with weights in
separate ONNX artifacts. The restart fixture uses an isolated file; it never
loads or changes an existing Conpot `factory_state.json`.

Success means **qualified offline for this synthetic reference and domain**.
Conpot 1.0 backend integration, register mapping, HMI adaptation, target-container
compatibility, deployment and attacker-engagement evaluation remain separate.

