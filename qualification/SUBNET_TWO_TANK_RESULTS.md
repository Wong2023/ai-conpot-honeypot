# SUBNET two-tank qualification 01: failed; migration held

The user authorized implementation of the SUBNET/InTaSet two-tank plan, with
runtime integration and the Conpot migration conditional on model qualification.
Only the standalone qualification stage was implemented. The existing shared
engine, protocol addresses, HMI, Llama model and normal deployment were not changed.

## Implemented and verified

- A new offline package under `qualification/subnet_two_tank/`: strict workbook
  import, fitting-only normalization, three-seed training, validation-only model
  selection, one reserved test evaluation, independent audit and gated ONNX export.
- The two original workbooks are checked by exact SHA-256. Their native 0.1-second
  cadence and finite negative readings are retained; engineering units are unverified.
- Pinned deepSI revision `3851ebda19144c658e0efc9beed25d3c916ed8d5`, four latent
  states, two 64-unit Tanh layers, 100-sample history, 200-step training sequences,
  batch 64, Adam 0.001, CPU float32/two threads and seeds 0/1/2.
- All 49 harness tests pass, including synthetic export parity and independent
  audit fixtures. Software-test success is separate from model quality.

## Actual model result

| Accuracy gate | Tank 1 | Tank 2 | Required |
|---|---:|---:|---:|
| Full-test normalized RMSE |0.83033|1.16601|<=0.30|
|30-second RMSE / held-reading baseline |1.36462|2.74066|<=0.80|
|60-second RMSE / held-reading baseline |1.00133|1.75700|<=0.80|

All six checks failed. A ratio above1 means greater error than simply holding
that forecast's last observed reading. Normalization uses fitting-data standard
deviations, not percentages or the test recording's range.

Seed 0 was selected before test access using validation scores 0.79584,0.83312
and 0.86810 for seeds0,1,2. The runs completed through the declared early-stopping
rule after 2000,1200 and 2400 updates, taking approximately 240,206 and 244 seconds.
They did not hit the two-hour budgets. There were no logged non-finite training
or evaluation exceptions. No thresholds, checkpoints or source files were retuned
after inspecting the test result.

The independent audit reports `integrity_passed=true`, `issues=[]`, and
`passed=false`. It recomputed raw predictions, normalization, split boundaries
and seed selection. The full rollout contains 2900 predictions after one 100-sample
initialization; there are 27 thirty-second and 24 sixty-second forecast windows.
No future measured outputs, clipping, repairs or repeated full-run resets were used.

The saved curves show overly rapid settling toward pump-dependent values,
insufficient gradual tank evolution and a high bias in Tank 2. This identifies
the failure pattern; it does not prove a unique model, dataset or hardware cause.

## Gate and deployment outcome

Accuracy failure skipped the six ten-minute stability trials. No stability claim
is made. Export was deliberately attempted as a negative gate check and refused
before creating an export directory. No deployable ONNX bundle was produced.
The two-tank address map and runtime behavior remain proposals, not implemented
features. The framework migration was not resumed, and the earlier stock-Original
connection-reset deployment hold remains active.

Docker Desktop was already stopped at the start and was not started. These are
offline training results, not performance measurements under the monitoring stack.
Corrected worker-tree sampling observed approximately 324MiB peak RSS; initial
launcher-only resource samples are retained and explicitly excluded from resource
conclusions. All experiment workers and the resource monitor have finished.

## Evidence and reproduction

- [Frozen criteria](subnet_two_tank/CONTRACT.md)
- [Training/audit reproduction](subnet_two_tank/README.md)
- [Concise result](results/subnet-two-tank-01-summary.json)
- [Reserved-test report](../data/subnet-two-tank/runs/run-20261029-01/evaluation/report.json)
- [Independent audit](../data/subnet-two-tank/runs/run-20261029-01/evaluation/audit.json)
- [Prediction plot](../data/subnet-two-tank/runs/run-20261029-01/evaluation/test-free-run.png)

The ignored run directory retains all checkpoints, validation/test arrays, logs,
frozen manifests, source archive and resource evidence. Preserve it when moving
or archiving the review worktree. A new run must use a new directory, and future
experiments must disclose the official test's prior use. No commit, push or PR
was made.
