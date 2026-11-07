# Level-and-rate SUBNET candidate, version 3

Status: candidate preparation only; no accuracy or stability qualification yet.
The shared Conpot Modbus/S7 engine and Llama summaries remain unchanged.
Migration, runtime integration and deployment remain paused.

The saved v2 evidence shows two weaknesses: an almost stationary startup can
be encoded into an immediate artificial drift, and similar levels with the same
pump setting can have different measured trends. This candidate carries measured
levels and estimates of their recent rates. A neural network learns how the rates
change. The level/rate integration is a state representation, not a tank-flow law.
No tank geometry, hydraulic equations, output clipping or output repairs are used.

Only genuine past readings initialize rates. The original training workbook,
three blocked folds, fit-only normalization, 100-sample history, native 0.1-second
clock and all six accuracy gates remain as in v2. A changed representation does
not establish success. The same full accuracy, long stability and export checks
will be required before promotion. The official test was already inspected in v1;
future evaluation is a reused benchmark, never an untouched generalization test.

Preparation of this candidate does not invalidate or replace the ongoing v2
seeded comparison. Interrupted v2 trials and the explicit recovery record are
preserved separately.

The rate timescale is fixed at10 seconds and recorded in the model recipe, not
a configurable or fitted sensor unit. Initial0.1/s velocity damping is only
initialization: its coefficients are trainable. With explicit Euler timing,
a command changes the next velocity before it changes the following level.
This introduces a0.2-second command-to-level structural delay at0.1s cadence;
it is not a measured actuator delay. No stability guarantee is claimed.

## Reproducible development commands

These commands are prepared, not evidence that training has run or passed.
The queue refuses a live v2 queue/trial, refuses existing output folders, and
starts at most three two-thread jobs with at least2GiB available before a start.
Complete and audit the current v2 comparison before deciding whether v3 is needed.
The frozen candidate configuration is stored locally in
`data/subnet-two-tank/v3-dev-01-configuration.json`.

```powershell
& 'data/subnet-two-tank/venv/Scripts/python.exe' -B -m qualification.run_subnet_two_tank_v3_cv `
  --reference data/subnet-two-tank/v3-dev-01-configuration.json `
  --prior-selection data/subnet-two-tank/development-continuation-01/v2_selection.json `
  --output data/subnet-two-tank/runs/v3-dev-01-cv-queue `
  --prefix v3-dev-01 --maximum 3 --minimum-free-gib 2
```

The nine declared jobs cover seeds0/1/2
and folds0/1/2 once each; no hidden retries or result overwrites are permitted.
A completed process is not an accuracy pass.

The versioned top-level `select_subnet_two_tank_v3`,
`finalize_subnet_two_tank_v3` and `export_subnet_two_tank_v3` helpers preserve the
v2 data/auditor, six accuracy gates, full-fit budget rule, two normalization
audits, six ten-minute stability trials and export parity requirements. Their
source bindings are tested against an explicit allowlist; no threshold changed.

Synthetic checks so far:26 model/runner checks,16 helper-binding checks,
one actual untrained encoder/step ONNX graph check and17 queue guards pass.
These verify software contracts, not the ability to simulate the recorded plant.
No v3 model has been trained, selected, evaluated on the reused official test,
or promoted to a runtime bundle.

The launcher now requires a completed failed v2 selection and rechecks its
nine trial artifact sets, selector/source hashes and absence of an eligible
seed. It checks for a live v2 phase before each start; if one reappears, new
starts pause while existing children remain monitored. It never retries a run.

`qualification.continue_subnet_qualification` observes the existing v2 queue,
runs the full independent selection, and starts this frozen v3 comparison only
after audited v2 refusal. It stops at selection success for separate full-fit
and final qualification, or preserves failure for another approach. It never
opens the official test, exports a model or resumes Conpot migration.
Twelve synthetic continuation tests cover these boundaries.
