# Frozen SUBNET two-tank qualification contract

This qualification precedes any two-tank runtime integration or deployment.
The original Llama trajectory study and its evidence remain unchanged.

- Source: InTaSet Zenodo record 17652851. Preserve dataset units and finite negative readings.
- Training recording: 21,000 samples at 0.1 seconds; fit [0,16800), validation [16800,21000). Official test: 3,000 samples in a separate episode.
- Normalization uses fitting rows only. Windows may not cross episode or split boundaries.
- Architecture: discrete SUBNET, 1 numeric input, 2 outputs, 4 latent states; two 64-unit tanh layers per encoder/transition/output network; no direct input-to-output feedthrough.
- History: 100 genuine past samples (10 seconds). Training rollout: 200 steps, batch 64, Adam learning rate 0.001, float32, CPU, two threads, seeds 0/1/2.
- Per-seed budget: 10,000 updates or two hours, whichever occurs first. Validation every 200 updates. Early stopping after at least 1,000 updates and five checks without 0.1 percent relative improvement.
- Checkpoint and seed selection uses mean full-validation per-channel normalized RMSE only. Official test measurements are unavailable to the training/selection path.
- Rolling 30-second and 60-second evaluations use all complete windows at stride 100. Initialize from the preceding 100 genuine samples. Pool squared errors over every predicted time step and window separately per output. Persistence holds the last observed output of each window.
- Gate 1: each tank, at both horizons, must have RMSE <= 0.8 times the matched persistence RMSE.
- Gate 2: initialize once from the first 100 test samples and simulate the rest using only recorded pump commands. Each tank's full-test RMSE divided by fitting-data standard deviation must be <= 0.30.
- No future measured output inputs, repeated resets, clipping, output repair, hidden retries or threshold changes. Non-finite predictions fail qualification.
- Retain every seed's raw validation predictions, selected checkpoint, selection scores, complete test predictions/targets/inputs, timings, losses and rejection reasons. Independent audit must recompute gates and selection from evidence.
- Numerical stability: six trials of 6,000 steps (ten minutes at 0.1 seconds), each initialized once from the fitting recording startup history. Commands are constant 0/25/50/75/100 and alternating 0/100 every 30 seconds. All predicted readings and latent states must be finite; readings must stay within fitting-data min/max expanded by 25 percent of each fitting range. This empirical support guard is not a physical equipment limit. No observation feedback, clipping or resets are permitted. Retain raw trial arrays and range/drift measurements. These trials do not establish physical accuracy without reference measurements.
- Passing offline gates permits isolated integration only. Runtime p99 <50ms at 100ms cadence, protocol correctness, actual Llama background work, full soak and migration acceptance remain separate gates.
- Stock Original Conpot and normal deployment remain unchanged. Earlier stock listener/reset failures are not cleared by model qualification.
