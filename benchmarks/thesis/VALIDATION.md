# Validation record

Prepared 19 November 2026. Repository kit version 1.0.1.

- Python used: 3.12.10 on Windows.
- The two Python files were formatted with Black 26.10.1, using its AST-equivalence check. Formatting was checked again after the rewrite.
- 17 offline unit checks passed, including fragmented protocol replies, wrong transaction/unit/function/length rejection, truncated replies, rejected coil-write detection, cleanup after a failed behaviour scenario, write opt-in, clamp/inconclusive handling, exact journal correlation and duplicate detection, incomplete Elasticsearch response rejection, strict JSON/non-finite handling, plan-only behaviour, invalid arguments, 1.0 source rejection, preserving setup failures and CSV failure rows.
- Compatibility check passed against the existing `benchmark_conpot.py` version 2.1.0 and source version 0.6.0. All 17 offline checks were rerun successfully after preparing the repository copy.
- Local benchmark blob `2db272b2c9c73ad24619b8aae52f9c8b5fb7f6d0` and AI engine blob `a8c22729d6b728e3d22f0211e636041c2dce5340` matched the corresponding files on remote `CONPOT-0.6-AI` at `6036f7a41fddcffa4619f07f5634c0b089e82200`.
- `--plan` executed successfully without starting services or generating honeypot traffic.
- Two live smoke attempts were made from the restricted assistant session. The first used an older 15020/15021 port configuration; the second used the confirmed live 5020/5021 bindings. Both were blocked by Windows socket permission error 10013. Docker CLI access was also denied. These attempts are not valid measurements of honeypot responsiveness or failures.
- Docker Desktop independently showed both `aiconpot-honeypot` and `conpot-original` running, with Modbus host ports 5020/5021, S7 ports 102/1102 and HTTP ports 8080/8081. The AI startup banner showed version 0.6.0. The Original container's runtime version and end-to-end protocol/dashboard health were not established by this inspection; verify them before final experiments.
- No valid live performance, telemetry-delivery, command-effect or soak result has been collected by this kit. The script currently reports socket permission errors among failed checks; inspect errors and do not include blocked attempts in thesis latency or availability results.
- The application, Docker configuration, saved state and existing journals were not edited.

Re-run the offline checks from the repository root in PowerShell:

```powershell
$env:CONPOT_BENCHMARK_REPO = (Get-Location).Path
python -m unittest discover -s benchmarks/thesis -p test_thesis_benchmark.py -v
```

Without `CONPOT_BENCHMARK_REPO`, the existing-runner compatibility check is skipped. Simulated transport tests are software checks, not measured honeypot results.
