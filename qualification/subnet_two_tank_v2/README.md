# SUBNET two-tank development and qualification, version 2

**Status: development and cross-validation are ongoing; this version is not yet
qualified.** A completed training process, a passing individual fold, or an ONNX
file is not a final qualification result. The final selection, fixed-budget full
fit, accuracy checks, stability checks, and export checks below must all succeed.

This work remains an isolated experiment. It does not change Conpot, the shared
Modbus/S7 state engine, HMI, deployed physics, or Llama session summaries. Conpot
migration and runtime integration remain paused. No automatic fallback is added.

The original failed experiment, its thresholds, and its raw evidence remain in
[`../subnet_two_tank`](../subnet_two_tank/README.md) and
`data/subnet-two-tank/runs/run-20261029-01`. Do not overwrite those files or describe
the new recipe as a correction to their recorded result.

## What changed

The first experiment used an unconstrained discrete latent-state transition,
four latent coordinates, a separate learned output network, and 200-sample
training rollouts. Its selected model fit local responses poorly and settled too
quickly. Its full-test and rolling accuracy checks failed. That failure did not
establish that the dataset or the shared honeypot architecture was unusable.

Version 2 retains the pinned deepSI SUBNET calling convention, but changes its
internal representation:

- The first two coordinates are normalized Tank 1 and Tank 2 readings. Two more
  coordinates hold learned hidden state.
- The encoder starts from the last genuine readings and learns a correction
  from the previous 100 command/reading samples. The measured-coordinate
  correction has a scale of 0.05; this is not clipping or a hard output bound.
- The transition is `x[k+1] = x[k] + 0.1 * learned_rate(x[k], u[k])`. The rate
  network initially produces zero. This helps initialize a slowly changing
  system without prescribing the pump response.
- The output selects the two measured coordinates and reverses normalization.
  It does not use a separate learned output network.
- The networks retain two 64-unit tanh layers and learned linear bypasses.
  Identity carry and tanh activations do not guarantee bounded long rollouts.

There are no tank-flow equations, output clamps, hidden observation feedback, or
state resets during a full rollout. Every change after initialization is learned.
The index convention remains `y[k] = h(x[k])`, followed by
`x[k+1] = f(x[k], u[k])`. History ends at `k-1`; future readings are targets only.

The trial-03 development recipe uses Adam at 0.001, batch size 32, two CPU threads,
seed 0, 1, or 2, and this curriculum:

| Updates | Training rollout | Duration at 0.1 s/sample |
| --- | --- | --- |
| 1–500 | 50 samples | 5 seconds |
| 501–1,500 | 200 samples | 20 seconds |
| 1,501–3,500 | 1,200 samples | 120 seconds |

Validation runs every 250 updates. Gradient norm is capped at 10 during training;
the uncapped norm is logged. Early stopping applies only in the last stage, after
at least 3,000 updates, with 12 non-improving checks and a 0.001 relative
improvement criterion. A run has a two-hour ceiling. The selected checkpoint is
the best recorded validation checkpoint, not automatically the last update.

## Data boundaries and provenance

Only the original InTaSet-ID-2T training workbook is available to the development
data API: 21,000 samples at 0.1 seconds, one pump command, and two tank readings.
Its SHA256 is
`2c208062508a74c4887d8e34435cadf492830d3057b9de348a3a510b2e9f15b9`.
The importer rejects changed columns, formulas, missing/non-finite readings,
discontinuous timestamps, or pump commands outside 0–100. Finite negative sensor
observations are retained. Sensor units are the original dataset units; physical
calibration has not been verified.

Each seed is trained independently on all three folds. Intervals are zero-based
and half-open:

| Fold | Validation | Fitting segments | Excluded boundary samples |
| --- | --- | --- | --- |
| 0 | `[0,7000)` | `[7100,21000)` | `[7000,7100)` |
| 1 | `[7000,14000)` | `[0,6900)`, `[14100,21000)` | `[6900,7000)`, `[14000,14100)` |
| 2 | `[14000,21000)` | `[0,13900)` | `[13900,14000)` |

Means and population standard deviations use that fold's fitting samples only.
Normalization may combine segments for statistics; a training history or target
rollout may never cross a segment boundary. Each validation block supplies its
own first 100 genuine history samples, followed by one 6,900-step free rollout.
Rolling forecasts use separate genuine histories at their declared origins.

These complementary blocks cover startup and later operation, but they are
development cross-validation, not untouched test data. Different folds reuse
samples in different roles. The official 3,000-row test recording was already
inspected in the failed first experiment. It is excluded from version-2 fitting
and selection, but its later evaluation must be described as a **reused
benchmark**, not a new independent test. A separate recording is still needed
for a strong generalization claim.

## Selection and acceptance rules

All nine seed/fold trials must finish with comparable frozen sources and the same
recipe. Their raw predictions are independently audited. Process exit code zero
means training completed; it does not mean model accuracy passed.

The unchanged accuracy requirements are:

1. Full free-rollout NRMSE is at most 0.30 for each tank, using fitting-only
   population standard deviations.
2. For each tank, both 30-second and 60-second rolling RMSEs are at most 0.80
   times the corresponding persistence RMSE. Persistence holds the last genuine
   reading available at that origin.
3. Rolling errors pool every predicted step of every complete window, with
   origins 100 samples apart. They are not endpoint-only measurements.

A checkpoint's score is the worst of the six normalized gate values:
`max(full_NRMSE / 0.30, rolling_model_to_persistence_ratio / 0.80)`.
Thus a good tank cannot conceal a failing tank. Each run keeps its minimum-score
checkpoint. A seed is eligible only if all three of its folds pass. Among
eligible seeds, selection minimizes the worst fold score, then mean fold score,
then seed number. Other seeds may fail, but their results remain recorded.

The selector writes a new frozen JSON file binding all nine runs and the selected
seed's three folds to their hashes. The full-training update budget is the median
of those three selected checkpoint updates. Its curriculum is the development
curriculum truncated at that budget. The selected seed is then initialized again
and fitted to all 21,000 training samples for exactly that fixed budget; validation
and the reused test do not select a checkpoint during this full fit. A timeout or
incomplete budget cannot qualify.

Before opening the test workbook, the finalizer verifies sources, training data,
normalization, selected checkpoints, all selected fold gates, and reproduction
of their saved predictions. The full-fit test predictions must pass the accuracy
gates using **both** the full-training normalization and the original experiment's
reference standard deviations from training rows `[0,16800)`. The second check
prevents a larger normalization scale from making the original NRMSE requirement
easier. Raw RMSE and persistence comparisons remain visible.

After accuracy passes, all six declared stability trials must pass. Each runs
6,000 steps (ten simulated minutes), with one initial history and no later
observations or resets:

- Constant pump commands 0, 25, 50, 75, and 100.
- Alternating commands 0 and 100, switching every 300 steps (30 seconds).

All states and outputs must be finite. Readings must remain within the actual
fitting sensor minimum/maximum extended by 25% of each sensor's fitting range.
This is an empirical domain check, not a physical safety limit or proof of correct
unobserved responses. Failed accuracy skips stability; it is not reported as a
stability pass. Partial failures remain evidence, without repair or retry.

## ONNX delivery and timing scope

Export is permitted only after the finalizer passes. The exporter verifies its
evidence and creates `encoder.onnx` and `step.onnx`, with fixed batch size one.
The encoder uses 100 genuine past samples to produce `x[k], y[k]`; each subsequent
step accepts `x[k], u[k]` and returns `x[k+1], y[k+1]`. State is carried between
steps; recurring encoder resets are not part of full simulation.

ONNX Runtime uses `CPUExecutionProvider`, two intra-op threads, and one inter-op
thread. Checks cover encoder and identical-input step parity (`atol=1e-5`,
`rtol=1e-5`), accumulated test/stability trajectory parity (`atol=1e-3`,
`rtol=1e-4`), and independent accuracy/stability audits of ONNX outputs. Index
arrays must match exactly. A numerically similar export must still pass the
original acceptance gates.

With `--benchmark`, 100 warmups precede 10,000 repeated state/command calls; the
isolated step-call p99 must be strictly below 50 ms. The benchmark retains raw
timings and checks finite outputs. It does not advance a new plant trial and does
not measure end-to-end protocol latency, HMI activity, shared Llama workloads,
Docker interference, or GPU performance. Passing it does not qualify deployed
runtime performance. The resulting bundle is an artifact, not an integration.

## Reproduce the trial-03 recipe

Run these commands from the review worktree in PowerShell using its prepared
environment. They are documented commands, not a claim that the steps have
already passed. Select a new prefix if reproducing again; the tools refuse to
overwrite existing trial, selection, qualification, or bundle evidence.

```powershell
Set-Location 'C:\Users\minns\.codex\worktrees\conpot-1-migration\Ai Honeypot'
$subnetPython = (Resolve-Path 'data/subnet-two-tank/venv/Scripts/python.exe').Path
$subnetRuns = 'data/subnet-two-tank/runs'
$subnetPrefix = 'v2-reproduce-trial03'
$subnetReference = "$subnetRuns/$subnetPrefix-fold1-seed0"

& $subnetPython -B -m qualification.subnet_two_tank_v2.run fit `
  --output $subnetReference --fold 1 --seed 0 --history 100 `
  --stages '500:50,1500:200,3500:1200' --lr 0.001 --batch 32 `
  --val-interval 250 --patience 12 --min-updates 3000 `
  --max-seconds 7200 --grad-norm 10
if ($LASTEXITCODE -ne 0) { throw 'Reference training did not complete' }

& $subnetPython -B -m qualification.run_subnet_two_tank_v2_cv `
  --reference "$subnetReference/manifest.json" `
  --output "$subnetRuns/$subnetPrefix-queue" --prefix $subnetPrefix `
  --jobs '0:0,0:2,1:0,1:1,1:2,2:0,2:1,2:2' `
  --maximum 3 --minimum-free-gib 2
if ($LASTEXITCODE -ne 0) { throw 'Cross-validation queue did not complete' }
```

The queue's job notation is `seed:fold`. Together with the reference run, this
covers all nine pairs exactly once. It waits before starting additional jobs
when its concurrency or available-memory threshold is reached. Its completion
report concerns processes only; selection below checks their actual results.

```powershell
$subnetCandidates = foreach ($subnetSeed in 0..2) {
  foreach ($subnetFold in 0..2) {
    "$subnetRuns/$subnetPrefix-fold$subnetFold-seed$subnetSeed"
  }
}
$subnetSelection = "$subnetRuns/$subnetPrefix-selection.json"
& $subnetPython -B -m qualification.select_subnet_two_tank_v2 `
  --runs @subnetCandidates --output $subnetSelection
if ($LASTEXITCODE -ne 0) { throw 'No seed passed all three audited folds' }
```

Read the frozen selection rather than inventing a final seed, curriculum, or
budget. Every fitting argument below comes from that selection:

```powershell
$subnetFrozen = Get-Content -LiteralPath $subnetSelection -Raw | ConvertFrom-Json
if (-not $subnetFrozen.passed) { throw 'Selection did not pass' }
$subnetFullFit = "$subnetRuns/$subnetPrefix-full-fit"
& $subnetPython -B -m qualification.subnet_two_tank_v2.run fit `
  --output $subnetFullFit --fold -1 --seed $subnetFrozen.selected_seed `
  --history $subnetFrozen.settings.history --stages $subnetFrozen.stages `
  --lr $subnetFrozen.fit_arguments.lr --batch $subnetFrozen.fit_arguments.batch `
  --grad-norm $subnetFrozen.fit_arguments.grad_norm `
  --max-seconds $subnetFrozen.fit_arguments.max_seconds `
  --min-updates $subnetFrozen.fit_arguments.min_updates `
  --val-interval $subnetFrozen.fit_arguments.val_interval `
  --patience $subnetFrozen.fit_arguments.patience
if ($LASTEXITCODE -ne 0) { throw 'Full-training fit did not complete' }

$subnetFinal = "$subnetRuns/$subnetPrefix-final-qualification"
& $subnetPython -B -m qualification.finalize_subnet_two_tank_v2 `
  --run $subnetFullFit --selection $subnetSelection --output $subnetFinal
if ($LASTEXITCODE -ne 0) { throw 'Final qualification failed; do not export or integrate' }

$subnetBundle = "$subnetRuns/$subnetPrefix-onnx"
& $subnetPython -B -m qualification.export_subnet_two_tank_v2 `
  --run $subnetFullFit --selection $subnetSelection `
  --qualification $subnetFinal --output $subnetBundle --benchmark
if ($LASTEXITCODE -ne 0) { throw 'Export, parity, audit, or isolated timing check failed' }
```

The finalizer opens the original test workbook only after its training/CV
preflight passes. The exporter uses the finalizer's saved, hash-checked test
arrays instead of reopening that workbook. Neither helper trains a model or
changes the honeypot runtime.

## Software tests and retained evidence

```powershell
& $subnetPython -B -m pytest `
  qualification/subnet_two_tank_v2 `
  qualification/test_subnet_two_tank_v2_selection.py `
  qualification/test_subnet_two_tank_v2_finalizer.py `
  qualification/test_export_subnet_two_tank_v2.py `
  -q -p no:cacheprovider
```

These are software checks, not model qualification. Keep each run's manifest,
source archive, update/validation log, checkpoints, raw fitting/validation arrays,
predictions, and reports. Keep the failed pilot recipes as development evidence.
The selector, finalizer, and exporter bind their inputs and outputs with hashes;
an integrity pass and an accuracy pass are separate findings.

Core `.py` files in both SUBNET packages are frozen during each trial. The
top-level orchestration/finalization/export helpers have their own recorded
hashes. This README does not alter those live source snapshots. Updating a recipe
requires a new declared run and retained evidence, never editing a completed run
or relaxing a threshold to manufacture a pass.
