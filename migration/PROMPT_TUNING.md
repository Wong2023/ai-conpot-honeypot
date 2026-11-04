# Isolated prompt tuning

This experiment compares A (unchanged baseline), B (ordered instructions), C
(B plus four exact zero-duration examples) and D (C plus provider JSON schema).
It retains the synthetic boiler contract. It does not train a model, establish
physical accuracy, change the runtime default, or deploy a winning prompt.

Run offline tests first with simulation/session workers disabled:

```text
python -m pytest -q test_prompt_comparison.py test_process_comparison.py conpot/tests/test_ai_process.py conpot/tests/test_plant_controls.py
```

The existing comparison Docker image includes the pinned tokenizer dependency.
Host environments without that dependency can run those tests in the image with
network disabled. No installation or image download is implicit.

From the Conpot 1.0 checkout, launch with PowerShell 7:

```powershell
./migration/run_prompt_comparison.ps1 -OutputDirectory "$PWD/data/prompt-comparison/run-20261102-01" -TokenizerPath '<existing pinned tokenizer.json>'
```

Use `-PreflightOnly` for source/model-file verification and token/example checks
without model calls. `-CredentialFile` overrides the default `.env.api` location;
its contents are never recorded. Output directories must be new and under data.
The launcher refuses concurrent studies and reused budgets. Interrupted runs are
not resumed automatically; preserve their artifacts and obtain a new bounded
experiment instruction before dispatching another run.

Use `-HostedOnly` to evaluate OpenAI exclusively. This excludes local-model cache
mounts, weight verification, image requirements, admission checks and service
startup; the pinned tokenizer is still used for consistent prompt accounting.
The API call cap, deadlines and two-sample 1 GiB host memory stop remain unchanged.
The frozen provider scope also rejects attempts to invoke the local runner later.

Each provider gets at most 200 attempts: 80 development, 112 confirmation and up
to 8 probes (currently only 2 are used). The baseline and selected B/C/D each get
8 independent confirmation cases twice and 2 autonomous 20-step rollouts. Steps
are 15 seconds, except explicit zero-duration confirmation cases. Selection uses
passes, critical failures, median latency, then prompt length. Frozen confirmation
cases cannot be edited after development. All calls, including probes/failures,
consume the durable ledger before dispatch. There are no retries or repairs.

The launcher runs providers sequentially, allows two CPU threads, keeps 4096
local context and 512 output tokens, and refuses inputs over 3072 tokens rather
than changing history or event duration. Host samples arrive every five seconds;
two readings below 1 GiB abort execution. Local model loading requires 6 GiB
available RAM. The overall deadline is two hours, each request 120 seconds.
The dedicated Ollama service has no published ports, no restart policy, and
read-only model caches. Cleanup touches only this experiment's resources.

Raw behavior and runtime acceptance are reported separately. A rejected output
ends its rollout; remaining planned steps are failures/skips. A behavioral error
that is accepted by the runtime remains a failed step, and its generated state
continues the autonomous rollout. The pressure-only pair must produce identical
actual state and pumps; this is a strict deterministic invariance test, not a
calibrated physical error metric. Mid-interval causality checks use the existing
continuity envelope to exclude evolution as if a late command acted earlier.
Unobservable intra-step trajectories are not claimed to have been verified.

Qualification requires development >=18/20, confirmation 16/16 independent and
40/40 rollout steps, no critical/schema failures, and strict improvement over the
new baseline. Latency readiness is reported separately (p95 <15 seconds).
No winner is promoted automatically. If both baseline and candidate pass all
confirmation steps, the strict-improvement criterion is not satisfied.

Artifacts include source.zip, freeze.json, model/template/tokenizer identities,
preflight.json, persistent budgets, selection.json, raw per-case evidence,
independent scores, rejection records, provider reports, REPORT.md, resource
samples and before/after container inventories. Evidence belongs under ignored
data; personal findings belong in the private thesis Page. Update AGENTS.md with
implemented changes and measured outcomes. Do not commit credentials or evidence.

API format references: https://developers.openai.com/api/docs/guides/structured-outputs
and https://docs.ollama.com/capabilities/structured-outputs . Format constraints do
not ensure correct values. The previous 3/20 results used an earlier guard version
and are historical context rather than the new baseline.
