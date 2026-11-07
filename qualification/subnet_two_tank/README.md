# InTaSet two-tank SUBNET qualification

This standalone package trains and qualifies a numerical process model. It does
not import the honeypot engine, change protocols, start containers, or replace
the existing Llama model. Passing this experiment permits a separate review of
runtime integration; it does not establish that integration has passed.

## Data and model

The original two-tank workbooks from
[InTaSet](https://zenodo.org/records/17652851) contain one pump command and two
sensor channels sampled every 0.1 seconds. Their exact SHA-256 hashes are checked
before preparation. Their native units remain unverified. Negative sensor
readings are preserved, and no temperature, pressure, centimetre or percentage
meaning is invented for the tank channels.

The 21,000-row training recording is divided chronologically into 16,800 fitting
rows and 4,200 validation rows. Only the fitting rows determine normalization.
The 3,000-row official test recording is hashed before training but is not opened
by the training or seed-selection commands. Every window remains inside one
partition. Recording clocks restart at zero, so recordings are not concatenated.

The implementation uses upstream deepSI at commit
`3851ebda19144c658e0efc9beed25d3c916ed8d5`. Installed Python source blobs are
checked against that revision. The model is discrete-time SUBNET with four
latent states, two hidden layers of 64 Tanh units, 100 past samples and a
200-sample training simulation. Its networks include the upstream linear residual
connections. Training uses Adam, learning rate 0.001, batch size 64, CPU FP32,
two compute threads, and seeds 0, 1 and 2.

## Reproduction

Run from the attached review worktree using its dedicated environment. The
following PowerShell example leaves all generated evidence under the ignored
`data/subnet-two-tank` directory. Choose a new run directory; existing runs and
evaluation attempts cannot be overwritten.

```powershell
$subnetPython = '.\data\subnet-two-tank\venv\Scripts\python.exe'
$subnetData = '.\data\subnet-two-tank\dataset'
$subnetRun = '.\data\subnet-two-tank\runs\qualification-01'

& $subnetPython -m qualification.subnet_two_tank.run prepare `
  --training "$subnetData\InTaSet-ID-2T_training.xlsx" `
  --testing "$subnetData\InTaSet-ID-2T_testing.xlsx" --output $subnetRun

& $subnetPython -m qualification.subnet_two_tank.run train --run $subnetRun --seed 0
& $subnetPython -m qualification.subnet_two_tank.run train --run $subnetRun --seed 1
& $subnetPython -m qualification.subnet_two_tank.run train --run $subnetRun --seed 2
& $subnetPython -m qualification.subnet_two_tank.run select --run $subnetRun
& $subnetPython -m qualification.subnet_two_tank.run evaluate --run $subnetRun
& $subnetPython -m qualification.subnet_two_tank.audit_run $subnetRun `
  --output "$subnetRun\evaluation\audit.json"

# Run only after the reported qualification and independent audit pass.
& $subnetPython -m qualification.subnet_two_tank.run export --run $subnetRun
```

Dependencies are CPU PyTorch, NumPy, openpyxl, the pinned deepSI source and its
dependencies, ONNX and ONNX Runtime. Pytest is needed for the software checks.
The exact installed versions, Python version and platform are recorded at freeze
and must remain identical throughout a run.

## Selection and acceptance

Each seed stops after 10,000 updates or its two-hour wall-time budget. Validation
runs every 200 updates. Early stopping uses five validation checks without a
0.1% relative improvement, after at least 1,000 updates. Every strictly better
validation checkpoint is retained, even when the improvement is too small to
reset early-stopping patience. Budgets are upper limits, not completion estimates.
Deadline checks occur between optimizer updates and at every validation step;
a single native optimizer operation cannot be interrupted by the Python timer.

Checkpoint and seed selection use only mean per-tank full-validation NRMSE.
All three approved seeds need completed finite validation evidence. Ties select
the lower seed. Selection closes training and is frozen before test access.

The official test gates require all of the following:

- Per-tank pooled RMSE at both 300- and 600-step horizons is at most 80% of
  held-last-value persistence RMSE. The persistence reference must have positive
  error. Origins start at sample 100 and advance by 100 samples while the entire
  forecast fits inside the recording.
- Full-test NRMSE is at most 0.30 for each tank, divided by the fitting-only
  population standard deviation.
- Each full simulation is initialized once from the first 100 past samples.
  Future sensor observations, state resets, output clipping and repairs are
  excluded. Rolling-origin forecasts are separate explicitly initialized trials.

If accuracy passes, six 600-second simulations test commands 0, 25, 50, 75 and
100 held constant, plus alternating 0/100 every 30 seconds. Each starts once
from the first 100 fitting samples. Every predicted sensor value must remain
finite and inside fitting sensor minima/maxima extended by 25% of the fitting
range. This is an empirical operating-domain guard, not a thermodynamic limit.
Complete commands, predictions and latent states are retained. On a non-finite
result, the unrepaired partial evidence is retained and qualification fails.
Range and drift measurements are descriptive; these artificial command trials
do not have observed physical reference trajectories.

## Evidence and exports

`freeze.json` binds configuration, manifest and fitting/validation arrays. The
manifest includes exact source hashes, workbook hashes, split boundaries,
installed package versions and upstream provenance. Per-seed directories retain
all update/validation logs, the selected checkpoint and its raw validation
predictions. Evaluation is single-use, including failed attempts.

The independent auditor recomputes normalization, scores, seed selection and
stability bounds from saved observations and predictions. Export requires both
the frozen accuracy/stability gates and this independent audit. The exported
ONNX implementation must also reproduce the complete PyTorch test rollout
within declared float tolerances and retain the full-test accuracy gate.

The runtime bundle consists of an encoder and one recurrent step:

- Encoder: 100 past command/sensor samples ending at `k-1` produce `x[k]` and
  `y[k]`.
- Step: `x[k]` and command `u[k]` produce `x[k+1]` and `y[k+1]`.

Runtime must carry latent state. Re-encoding on every tick would change the
qualified system. The bundle includes a startup history, file hashes and
empirical sensor bounds. Runtime latency under normal monitoring load, restart
behavior, concurrent writes and cross-protocol consistency remain separate
integration checks. A failed model must not silently switch to physics, replay
or a different model.

## Software checks

```powershell
& $subnetPython -m pytest qualification/subnet_two_tank -q
```

The focused tests use synthetic recurrences and fixtures, not real model
training. They check split boundaries, fitting-only normalization, independence
from future sensor observations, state/command timing, non-finite rejection,
the empirical stability gate and ONNX parity. Software test success is not model
qualification.
