# Prompt study 02: exact-model requalification

Status: **complete; qualification failed** on 24 October 2026. The predeclared comparison selected `qualification/prompt-v2-examples.txt` (15/36 usable versus 6/36 revised and 2/36 original). The fresh frozen 90-call evaluation produced 89 structurally valid and 39 usable results, supporting 16/30 required scenarios. The strict evidence audit is complete with no integrity issues. Conpot migration remains paused; normal application architecture is unchanged. The private test stack is stopped and all six normal containers remain running. See [PROMPT_STUDY_02_RESULTS.md](PROMPT_STUDY_02_RESULTS.md) for full findings.

## Scope and preserved baseline

This study changes qualification inputs and prompt wording only. It uses the existing managed review worktree and locked s7-honeypot-v2 weights, author chat template, Ollama 0.40.8, CPU execution, 4096-token context, temperature 0.2, 768-token output cap, 16 inference threads, and seeds 13/17/23. The application's shared engine, physics, protocols, HMI, logging, normal Compose files and model lock are not modified.

The original 90-call evaluation remains a failed historical result (88 structural, 27 usable). Its sources, raw outputs and archive are preserved. The new dataset exposes numerical operating envelopes that were previously hidden, includes fresh scenarios and empty histories, and supplies bounded prior episode context. Its score measures conditional behavior adherence, not physical accuracy, and is not directly comparable to 27/90 as a pure prompt improvement. All three prompt candidates receive the same new inputs so their development comparison isolates prompt wording. A future runtime still needs a justified source or policy for these operating conditions and envelopes; supplying scenario constraints does not demonstrate that the model learned autonomous plant dynamics. This retest does not authorize application integration or automatic migration even if its gates pass.

## Predeclared comparison

Use the same 12 development inputs and three seeds for each of:
1. qualification/prompt.txt (unchanged original control)
2. qualification/prompt-v2.txt (joint generation, temporal precedence, operating envelopes)
3. qualification/prompt-v2-examples.txt (the same instructions plus two fixed worked examples)

The two fixed examples are manually authored demonstration continuations. They are not evaluation inputs, replay outputs or a runtime fallback. Their exact anchors, IDs, ranges and change envelopes passed the independent contract before any inference.

Complete all 36 calls per candidate unless an uncertain timeout, transport failure or monitoring failure requires abort. No output repair or retries. An aborted comparison cannot select a winner. Rank complete candidates by usable count, then number of development scenarios with at least one usable result, then lower p95 validation latency, then lower total sequential time. Exact ties favor the simpler candidate in the numbered order above. Report structural results, behavior failures and history-reference failures separately.

Do not tune prompts using fresh held-out outputs. The selected candidate receives one new freeze and a complete 30-scenario x 3-seed evaluation. The developer of the prompts does not inspect held-out scenario values while authoring prompts; independent dataset/runner/auditor checks are permitted.

## Qualification

Retain all original aggregate requirements: 86/90 structural, 81/90 usable, every mandatory scenario supported, accepted coverage/time >=1.2, p95 <=150 seconds, 300-second hard timeout, and healthy monitoring workload. Keep all seven rows, strict anchor validation, global bounds, pump ownership and all-or-nothing rejection. The current contract still checks exact history IDs; separate reporting must not silently remove that requirement.

The new prompt explains both operating_envelope.ranges and operating_envelope.changes. No code computes future sensor values or substitutes a pressure equation. Cases with prior episode context test conditioning on that input; this independent-case evaluation does not establish chained online continuity or a one-hour soak. Scored envelopes constrain endpoints and time windows, not every step direction or engineering smoothness. Independent review found all 42 cases feasible and consistent; 21 of the 30 evaluation cases require movement, so copying a constant anchor cannot qualify. Compared with v1, the new data also use shorter history IDs, which is another reason to avoid attributing a cross-version score difference solely to prompt wording.

## Resources and evidence

The normal deployment was running at preparation start. A later read-only check found all six normal containers stopped, with their identities intact; this preparation did not stop them. User explicitly chose to restore normal containers before testing so the background workload matches the previous experiment. User subsequently confirmed memory readiness. A fresh resource check preceded restoration and inference; all six normal containers retain their original IDs, images and mounts. Use only the private qualification model store, ingestion, monitoring and results volumes; no protocol traffic is directed to normal services.

Preserve a before/after normal container identity and mount snapshot, model hashes, effective configuration, per-call request/raw response/result/playback, tokens/timings, monitor history and resource samples. Archive exact frozen source before any later formatting. Update findings and AGENTS.md after work; no commit, push or migration is authorized by this retest request.

A passing result is a model gate result, not completion of the Conpot port. A failed or incomplete result leaves migration paused.

## Reproduction commands for this study

Run from this review worktree only after the resource readiness check. Use the existing standalone `qualification/compose.yaml`; no normal Compose file is included. Complete one candidate before starting the next so only one inference can run at a time. The three explicit output directories must be new. See `README.md` for private stack startup, model verification, environment capture, raw evidence export and cleanup.

```powershell
python -m unittest qualification.test_contract qualification.test_runner qualification.test_report qualification.test_dataset_v2

# Original prompt control: 12 development cases x 3 seeds.
docker compose -f qualification/compose.yaml --profile runner run -d --name conpot1-prompt-study-02-baseline --no-deps evaluator --phase develop --development-seeds all --dataset qualification/scenarios-v2.json --prompt qualification/prompt.txt --output /results/prompt-study-02/baseline

# Start only after the preceding candidate has completed.
docker compose -f qualification/compose.yaml --profile runner run -d --name conpot1-prompt-study-02-revised --no-deps evaluator --phase develop --development-seeds all --dataset qualification/scenarios-v2.json --prompt qualification/prompt-v2.txt --output /results/prompt-study-02/revised

# Start only after the preceding candidate has completed.
docker compose -f qualification/compose.yaml --profile runner run -d --name conpot1-prompt-study-02-examples --no-deps evaluator --phase develop --development-seeds all --dataset qualification/scenarios-v2.json --prompt qualification/prompt-v2-examples.txt --output /results/prompt-study-02/examples
```

Check all three complete result matrices and compare them by the ranking above. Development success is not qualification. Record the selected prompt path in a comparison report, then use that same path for both freeze and evaluation:

```powershell
# Assign only after the complete development comparison selects the candidate.
$selectedPrompt = '<selected project-relative prompt path>'
docker compose -f qualification/compose.yaml --profile runner run --rm --no-deps evaluator --dataset qualification/scenarios-v2.json --prompt $selectedPrompt --freeze /results/prompt-study-02/frozen.json

# Archive all exact files named in the new manifest before proceeding.
docker compose -f qualification/compose.yaml --profile runner run -d --name conpot1-prompt-study-02-evaluation --no-deps evaluator --phase evaluate --dataset qualification/scenarios-v2.json --prompt $selectedPrompt --manifest /results/prompt-study-02/frozen.json --output /results/prompt-study-02/evaluation

# After export from the private results volume; audit uses the archived inputs.
python -m qualification.report qualification/evidence/prompt-study-02/evaluation --output qualification/evidence/prompt-study-02/evaluation-audit.json
```

The runner stores actual selected paths and SHA-256 values, the exact full dataset bytes, and the exact prompt bytes in every new run. The auditor checks those snapshots against the manifest and provenance and verifies the system prompt in every request. Defaults and legacy evidence auditing are preserved. Tokenizer metadata under `evidence/prompt-study-02/` is used only for an offline context budget check; it does not change model weights or the runtime chat template. The requested 768 output tokens are reserved when checking the 4096-token context.

## Offline context-size check

The tokenizer metadata comes from the exact pinned Hugging Face model revision; its URL and SHA-256 are saved in `evidence/prompt-study-02/tokenizer-provenance.json`. No weights were downloaded or changed. Explicit rendering of the pinned two-message chat template reproduces all 90 original recorded input token counts exactly. The script and aggregate evidence are preserved as `evidence/prompt-study-02/check_context_budget.py` and `context-budget.json`.

All 42 new inputs fit with each candidate. Maximum input sizes are 936 tokens for the original, 1230 for revised instructions, and 2310 for revised instructions plus examples. Adding the full 768-token output allowance and a further 128-token margin gives maximum totals of 1832, 2126 and 3206, respectively, below 4096. The evidence binds these checks to exact dataset and prompt hashes. Actual inference still needs to record runtime token counts and verify the same template/configuration; a context-size check says nothing about generated behavior or latency.

## Preparation validation

All 128 qualification tests pass on Windows Python 3.12.10 and in the existing Python 3.14 image, using a disposable read-only, network-disabled container capped at 256 MB. Black 26.10.1 passes all five changed Python files. Temporary CLI freezes succeeded for all three candidates. The original evaluation still audits as complete with no integrity issues and remains failed. Concise evidence and source hashes are recorded in `results/prompt-study-02-preparation.json`.

Preparation was completed before inference. After user readiness, all 108 development calls and 90 fresh evaluation calls completed. The selected prompt failed qualification; exact frozen sources and raw outputs are retained. No application integration, migration, commit or push has occurred. Passing software tests and winning the development comparison do not establish an AI qualification pass. The original predevelopment policy bytes are preserved in `evidence/prompt-study-02/source-before-development.zip`; these status updates do not change selection or qualification requirements.
