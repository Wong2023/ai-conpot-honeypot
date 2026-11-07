# Prompt study 02 results

Status: **development comparison and frozen 90-call evaluation complete; qualification failed**. The selected prompt produced 89 structurally valid and 39 usable results, with at least one usable result for 16 of 30 mandatory scenarios. Usability and scenario-coverage gates failed. The final strict integrity audit reports no issues, and the independent review confirms the complete frozen matrix. The behavior recheck agrees with every recorded outcome. Conpot migration remains paused. No application integration, model change, fine-tuning, commit or push has occurred.

## Complete development comparison

Each candidate received the same 12 development contexts with seeds 13, 17 and 23: 36 calls per candidate, 108 calls total. A supported context has at least one usable result among its three seeds. Coverage is usable generated seconds divided by total sequential elapsed time, including failed calls and validation.

| Prompt | Complete calls | Structural | Usable | Contexts supported | Coverage ratio | p95 request-to-validation | Sequential time |
|---|---:|---:|---:|---:|---:|---:|---:|
| Original control | 36/36 | 34/36 | 2/36 | 2/12 | 0.341 | 42.71 s | 1054.76 s |
| Revised | 36/36 | 35/36 | 6/36 | 3/12 | 0.938 | 51.56 s | 1151.27 s |
| Revised with examples | 36/36 | 34/36 | 15/36 | 7/12 | 2.063 | 73.06 s | 1308.79 s |

The predeclared rule selects highest usable count, then supported development contexts, then lowest nearest-rank p95, then lowest sequential time, then the original/revised/examples order. **Revised with examples is selected** by usable count; timing tie-breaks were unnecessary. The independent final comparison audit reports no blocking integrity issues and verifies the predevelopment source archive. Selection is not a qualification pass.

Selected file: `qualification/prompt-v2-examples.txt`.

Frozen prompt SHA-256: `7fe4f242fe746e8c04541d9b010aad44945b64fb565652a75d9fcde314fd75b8`.

The study design remains [PROMPT_STUDY_02.md](PROMPT_STUDY_02.md). Selection evidence is `evidence/prompt-study-02/development-comparison-audit-v2.json`; the evaluation freeze is `evidence/prompt-study-02/frozen.json`.

| Development context | Original usable / 3 | Revised usable / 3 | Examples usable / 3 |
|---|---:|---:|---:|
| d01: quiet cold start | 0 | 0 | 3 |
| d02: pressure easing | 0 | 0 | 0 |
| d03: cooling after an accepted write | 0 | 3 | 0 |
| d04: filling and gentle warming | 0 | 0 | 1 |
| d05: ended cooling pulse | 1 | 0 | 0 |
| d06: feed restored after interruption | 0 | 0 | 0 |
| d07: high temperature replacement | 0 | 0 | 3 |
| d08: low level replacement while filling | 0 | 0 | 0 |
| d09: temperature floor | 1 | 2 | 3 |
| d10: full vessel with balanced flow | 0 | 0 | 1 |
| d11: latest cooling write supersedes narrative | 0 | 1 | 1 |
| d12: last pressure replacement wins | 0 | 0 | 3 |

The exact case IDs have prefix `v2-`. Against the revised candidate, examples gained 12 paired passes, lost three and retained three. All three losses were d03, demonstrating that the gain was not universal. Against the original control, examples gained 14, lost one and retained one.

## What improved and what still failed

All 108 responses completed normally, retained the exact initial sensor anchor and avoided truncation. Input tokens ranged from 580-873 for control, 874-1167 for revised and 1954-2247 for examples; output tokens ranged from 206-293, 199-298 and 192-229 respectively. These results do not implicate the 768-token output cap.

| Failure mechanism, counted by affected run | Original | Revised | Examples |
|---|---:|---:|---:|
| Scenario range violation | 32 | 29 | 5 |
| Required-change violation | 18 | 10 | 19 |
| History-ID mismatch | 2 | 6 | 0 |
| Global sensor-bound violation | 2 | 1 | 2 |

Counts overlap. Scenario checks run after structural validation, so global-bound failures are separate. Every history-ID failure also violated numerical requirements; removing the ID requirement would change none of the three usable totals.

The original control often generated excessive drift. For example, d04/seed 13 warmed 52.65 to 67.00 degrees C, a 14.35-degree increase against an allowed 0.2-3 degrees, and filled 21.8 to 35.2 against an allowed increase of 1-6 points. It also drained after feed restoration. Revised reduced excessive changes in some cases, made all three d03 cooling trials usable, but introduced invented IDs for empty histories and omitted IDs elsewhere.

Examples greatly improved quiet ranges and history copying, while often making dynamic episodes almost constant. Nine examples outputs held all three sensors constant at every knot: four were valid quiet continuations, but five failed required movement. Of its 21 failed outputs, two exceeded the global level limit. The other 19 all failed required changes; 14 of those otherwise met every scenario range.

Concrete remaining examples failures, all from development:

- **Missing filling response:** all three d06 trials keep level at 32.65 despite a required increase of 0.8-5.5 points. The d08 trials change level by 0, +0.02 and 0 points against a minimum +0.8. The earlier draining tendency has largely become insufficient movement.
- **Wrong later direction after a pulse:** d05/seeds 13 and 17 cool by 0.10 degrees from 30 to 180 seconds, where warming of 0.25-3 degrees is required; seed 23 stays flat over that interval.
- **Pressure response too small:** d02 retains pressure or reduces it by only 0.03 bar, where the declared decrease is 0.1-0.6 bar.
- **Near misses and larger overshoots coexist:** d04/seed 23 warms 3.05 degrees against a maximum 3.00. By contrast, d03/seed 17 reduces level from 63.2 to 57.3, outside its 62.2-64.2 range, and cools below its allowed temperature floor.
- **Boundary protection remains incomplete:** d10/seed 17 reaches 100.6% level. Seed 23 peaks at 100.3% before returning to 100%; a valid endpoint does not excuse an invalid intermediate row.

Summaries sometimes describe stable or regulated operation while the numeric rows violate the stated conditions. The measured contract results, rather than reassuring generated descriptions, determine acceptance.

## Environment, timing diagnostics and evidence

All six normal containers were restored with identical IDs, images and mount identities. The normal HMI returned HTTP 200. The isolated model and monitoring stack use their existing private volumes; no test traffic is sent to normal protocol ports. The exact locked s7-honeypot-v2 model, Ollama 0.40.8, CPU-only execution, 4096-token context, temperature 0.2, 768-token output cap and seeds 13/17/23 remain in use.

Normal and isolated services share the laptop's 22 logical CPUs; model inference uses 16 threads. Timestamped host/Docker memory and CPU samples are retained. The original control's first production request included 57.06 seconds of reported model load time; it remains counted in that request and sequential duration. Candidate order was fixed and runtime caching differed, so these measured timings do not establish general latency superiority or a causal prompt-only timing effect.

Two revised requests had UTC wall intervals differing from monotonic request-to-validation measurements by -0.610907 seconds (d03/seed 23) and +0.590116 seconds (d04/seed 13). Their cause is unproven; clock adjustment or virtualization is plausible but not established. The original strict audit and raw evidence are preserved.

During development, a versioned change to the ancillary auditor classified finite, nonnegative cross-clock discrepancies as explicit nonblocking diagnostics. The extra 0.5-second cross-clock threshold was not a predeclared model scoring or selection gate. The prescribed monotonic latencies, sequential totals, raw responses, scores, thresholds and ranking rule were not altered. Malformed, nonfinite or negative timing, deadline violations, chronology, component sums, aggregate durations and other integrity checks remain blocking. See `revised-timing-diagnostic.json`, `revised-partial-audit.json`, `auditor-v2-rationale.json` and `development-comparison-audit-v2.json` in the evidence directory.

Evidence under `qualification/evidence/prompt-study-02/` includes the exact predevelopment source and policy archive, hashes, normal restoration checks, runtime image/hardware identity, resource samples, all three candidates' requests/raw responses/results/plans/playback artifacts, partial audits, final comparison audit and selected-input freeze. Partial audits describe their historical incomplete state and are retained rather than overwritten.

## Limits of these findings

These scores measure adherence to explicit synthetic operating envelopes. The intervals are supplied conditions, not measured boiler truth or calibrated dynamics. Better compliance does not establish physical realism, deception quality, attacker engagement, live chained continuation, protocol correctness or the future runtime's one-hour soak.

The three candidates share the same v2 development cases, but new public envelopes, fresh scenarios and shorter history IDs distinguish v2 from the original qualification. Its official 27/90 result, and the later 42/90 numeric-only diagnostic, cannot be used as directly comparable baselines for a pure prompt improvement claim. That diagnostic was not a qualification pass.

These are small, fixed-order development trials on one laptop. The selected prompt still fails 21/36 calls and has no usable result for five development contexts. Selection identifies the best of the three tested candidates; it does not establish sufficient reliability or authorize integration. No thresholds are relaxed and no replay, alternate model or old physics engine substitutes for a failed AI result.

## Separate frozen qualification: complete, failed

The selected examples prompt was frozen before the fresh 30-scenario, three-seed evaluation launched at approximately 18:15 Helsinki time on 24 October 2026. All 90 calls completed without an abort. This section was prepared only after the full export was available; the prompt, scenarios, scoring and gate thresholds were not changed using evaluation outputs.

| Qualification requirement | Required | Recorded result | Outcome |
|---|---:|---:|---|
| Complete frozen matrix | 90 calls | 90 | Pass |
| Structurally valid | At least 86/90 | 89/90 | Pass |
| Usable continuations | At least 81/90 | 39/90 | **Fail** |
| Mandatory scenarios supported | All 30 | 16/30 | **Fail** |
| Accepted coverage / sequential time | At least 1.2 | 2.704087 | Pass |
| Request-to-validation p95 | At most 150 s | 45.144 s | Pass |
| Separate hard timeout | 300 s | No timeout or uncertain-termination abort | Completed normally |
| Monitoring workload | Valid throughout scored run | Recorded valid; final audit reports no issues | Pass |

Usable coverage was 7020 seconds, divided by 2596.071 seconds of total sequential evaluation time (approximately 43 minutes 16 seconds). Failed calls and validation remain in that denominator. Timing and throughput success do not compensate for failed behavioral gates. Seed 13 produced 13/30 usable results, seed 17 produced 12/30, and seed 23 produced 14/30.

| Category | Structural / 15 | Usable / 15 | Scenarios supported / 5 |
|---|---:|---:|---:|
| Steady operation | 15 | 10 | 4 |
| Pump changes | 15 | 3 | 2 |
| Short pulses | 15 | 5 | 2 |
| Sensor overrides | 15 | 9 | 3 |
| Boundaries | 14 | 11 | 4 |
| Conflicting histories | 15 | 1 | 1 |
| **Total** | **89/90** | **39/90** | **16/30** |

The 14 unsupported scenarios are e04, e06, e08, e10, e12, e14, e15, e18, e19, e23, e26, e27, e28 and e29, each with the full prefix `v2-`. The strongest categories were quiet operation, sensor replacements that could remain quiet, and boundaries. Reliable response to changed controls and conflicting old histories remains the main limitation.

### Final failure mechanisms

Of the 51 failed calls, one failed the global sensor bounds and 50 passed structural validation but failed usability. Across those 50, 42 calls failed a declared change, 11 violated a scenario range, and three had wrong history IDs; these counts overlap. **Thirty-nine calls failed only the required-change checks**, while satisfying the other contract and range checks.

The 58 failed individual change checks consisted of 26 changes with insufficient magnitude, 22 zero changes and 10 changes in the wrong direction. Some calls fail more than one check. None of these failed change checks was classified as excessive magnitude in the required direction. Excess movement still occurred in other sensor ranges or restricted early intervals, so this does not mean all readings stayed within their envelopes.

Concrete examples from the completed evaluation:

- **Feed response almost absent:** e08/seed 17 changes level from 12.6 to 12.7, only +0.1 against a declared +1.2 to +7.5. Its other seeds keep level unchanged. All three e18 low-level-override trials keep level at 8.4 despite the specified +0.8 to +6.6 fill.
- **Cooling too weak:** e06/seed 13 cools from 82.35 to 82.20, a 0.15-degree decrease against a required 0.4-5.5-degree decrease. The other seeds decrease only 0.05 degrees. Conflicting-history cooling cases show similar insufficient response.
- **Wrong direction despite a valid range:** e29/seed 17 decreases level from 24.6 to 24.2 after feed is enabled, while the stated episode requires an increase of 0.9-7.8. Its readings remain inside the range, but the direction contradicts the declared continuation.
- **Other sensors can invalidate successful filling:** e23/seed 23 fills from zero to 5.7, meeting its filling requirement, but temperature rises from 49.65 to 55.7 despite an allowed 48.65-50.65 range. It also invents `system-initialization` as a history ID although the history is empty. All three e23 trials have both numerical and history failures; removing history checks would still leave 39/90 usable.
- **An acceptable endpoint can hide an early error:** e28/seed 17 achieves a permitted total level decrease, but its 30-second level is 90.8 against the first-interval minimum 91.2, and temperature later falls below its quiet range.
- **The global-bound failure occurs between endpoints:** e21/seed 13 reaches 19.9 degrees C at 150 seconds, below the 20-degree floor, then returns to 20.0 at 180 seconds. Checking all seven rows correctly rejects the whole proposal.

All 90 outputs copied the supplied initial sensor anchor exactly and completed with normal stop metadata. There was no output truncation: input tokens ranged from 1963 to 2310 and output tokens from 177 to 226, below the 768-token output cap. The all-row diagnostic inspected 630 rows and 1890 sensor values; the 19.9-degree reading above was the sole global-bound violation. Three history-ID errors were confined to the empty-history e23 scenario.

Nine model proposals held all three sensors exactly constant at every knot; five were usable quiet continuations and four failed required movement. Water level was exactly constant throughout 54 of the 90 proposals. Constant behavior can be appropriate under a quiet declared episode, but cannot substitute for a required response to a control change. These are properties of model-generated proposals, not an implemented runtime hold mechanism.

### Evidence, review status and conclusion

Raw final evidence is in `qualification/evidence/prompt-study-02/evaluation/`. The readable diagnostic is `qualification/evidence/prompt-study-02/evaluation-behavior-analysis.json`, generated by `analyze_evaluation.py`. It verifies that the imported contract source matches the frozen manifest, reuses its unchanged validation and assessment functions, preserves recorded outcomes, and reports no disagreements. It is an explanatory check, not a replacement for the independent full integrity audit. The final strict audit, `qualification/evidence/prompt-study-02/evaluation-strict-audit.json`, reports no issues; independent review confirms the complete 90-call matrix and exact frozen source/input identities. An integrity pass confirms the validity of the failed qualification result, not successful model qualification.

**Final recorded qualification outcome: failed. The combined Conpot/AI migration remains paused.** No fallback, model substitution, deterministic plant equations, replay replacement or loosened thresholds are introduced. Timing readiness and reliable syntax do not establish reliable AI-only process continuation.

The conclusion is limited to this pinned model, prompt, configuration, machine, workload and declared synthetic operating contracts. Public numerical envelopes are test conditions, not measured boiler dynamics. The v2 result of 39/90 is not directly comparable to the original 27/90 or the posthoc numeric-only 42/90 as a pure prompt improvement: their inputs and information regimes differ. Passing these contracts would not itself prove physical fidelity; failing them demonstrates that the tested generator cannot yet reliably follow the conditions explicitly supplied here.


## Final environment and delivery

All 18 private qualification containers are stopped; their volumes and evidence are retained. The six normal containers remain running with the same IDs, images, mounts and networks, and their port bindings match the restored running baseline. The normal HMI returned HTTP 200. The private monitor run marker is absent from all three normal event/native journals; normal background writes continued normally. These checks are recorded in `normal-data-isolation-check.json`.

The final evaluation has 77 resource snapshots, approximately 34 seconds apart. Minimum sampled Windows available RAM was 244.9 MiB, and 46/77 samples (59.74%) were below 1 GiB. Memory pressure therefore remained material despite freeing memory beforehand. Snapshots do not establish continuous peaks or prove a causal explanation for model behavior. The evaluation container was not OOM-killed; its exit code 1 records failed qualification. Full resource data and limitations are in `resource-summary-final.json`; the earlier summary before exit-code classification is retained.

The 128 preparation tests passed on host Python 3.12.10 and isolated Python 3.14. Independent final review verifies that all 26 frozen runtime files still match their archived bytes, all 90 actual requests match the selected inputs/options, all tokenizer counts match, and every required raw/result/plan/playback artifact is present. The final strict audit has no clock diagnostics or integrity issues. No model, runtime, protocol, HMI, logging or normal deployment changes were made during this retest.

Changes remain uncommitted in local review branch `codex/conpot-1-migration`; nothing was pushed or merged. Both project memory files record the result. Concise summaries, audits, manifest and environment proof are under `qualification/results/`. The complete evidence archive and SHA-256 are recorded in `qualification/results/prompt-study-02-evidence-archive.json`. Preserve that archive before moving or archiving the worktree.

Reproduction uses the commands in [PROMPT_STUDY_02.md](PROMPT_STUDY_02.md). Use new output names and preserve existing evidence. Any future prompt or training change needs a separately declared study; these now-observed evaluation cases must not be presented as fresh held-out evidence again. This result does not prove that prompting can never work or that fine-tuning is guaranteed to fix the model. It does show that the three tested prompts, including the selected examples prompt, are insufficient for the agreed prototype gate.
