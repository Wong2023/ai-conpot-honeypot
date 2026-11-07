# Qualification scenarios v2: explicit operating envelopes

`scenarios-v2.json` version 2.0.0 contains 12 fresh development contexts and 30 fresh mandatory evaluation contexts. The six categories remain unchanged: steady operation, pump changes, short pulses, sensor overrides, boundaries, and conflicting histories. Each has two development and five evaluation cases. Evaluation seeds remain 13, 17 and 23, yielding 90 calls. No model calls were used to author or validate this dataset, and its author did not read the revised prompts or v2 model outputs.

Dataset SHA-256: `f62ee42da6ed633f3fb60a7703024281390b76c4d0cdf4fa0555faee4af7a0f4`.

The original `scenarios.json`, contract and v1 evidence are retained. All 42 anchor triples are distinct from one another and from the original development and evaluation anchors. Fresh histories and operating contexts accompany them; this is not a relabeling of v1 case IDs.

## What this evaluation measures

V2 measures adherence to explicit synthetic operating contracts. The repository supplies no measured plant dataset or calibrated response parameters establishing these numerical envelopes as real boiler behavior. The intervals are declared test conditions, not empirical physical truth. A pass cannot establish physical fidelity, deception quality, attacker engagement or the ability to infer unknown plant dynamics.

V1's official usable result was 27/90. The later 42/90 numeric-only diagnostic omitted the history-ID requirement and was not a qualification pass. V2 supplies numerical assumptions absent from v1 and uses fresh cases, so neither figure is a directly comparable baseline for a v2 improvement claim. Report each dataset version and information regime separately.

## Public inputs and independent scoring

Every numerical expectation is present verbatim in the case's model input under `operating_envelope`. The separate `expectations` list is the offline scoring representation of the same contract. The model must not receive the rubric, aggregate thresholds, category or title.

- `ranges`: inclusive allowed sensor values at every generated knot between `from_s` and `to_s`, inclusive.
- `changes`: inclusive allowed difference `sensor(to_s) - sensor(from_s)` between the two named offsets.

All intervals have positive width. They describe permitted behavior, not exact future values or a target trajectory. The model still generates all three sensor values at all future knots. No temperature-pressure equation, physics tick, clamping repair, replay substitution or automatic fallback is introduced by this dataset. Pumps remain application-owned.

The unchanged runtime contract requires seven rows at 0, 30, 60, 90, 120, 150 and 180 seconds; finite, bounded numeric sensors; strict fields; an anchor within the existing float32-aware tolerance; and bounded episode context. An accepted anchor is retained exactly. The offline usability check additionally requires all declared envelopes and the ordered current history IDs. Structural validity, request success and usability remain distinct outcomes.

The envelopes do not score every aspect of plausible behavior. For example, two trajectories may obey the same range and endpoint-change conditions while differing in intermediate smoothness. This set is a necessary contract check, not a comprehensive realism benchmark. Two-second linear playback is tested separately by the unchanged contract tests.

## Context and precedence

Histories contain only past observations and accepted writes, with strictly negative ordered offsets. Neutral local IDs `e1`, `e2`, and so on reduce incidental copying burden; the exact ordered-ID requirement is unchanged. IDs from one request are not global session identifiers.

`previous_episode_context` is either null or a summary of at most 300 characters with an empty prior-ID list. These summaries retain no earlier event IDs. Latest accepted writes, the current controls and the anchor take precedence over a stale summary. Output `history_ids` must describe the current input history, not import invented older IDs.

Four evaluation cases have empty histories: e01 and e23 are cold starts without prior episode context; e02 and e25 restore bounded context without timed samples. No measured slope may be inferred from their missing history. Previous context in these cases is an input fixture, not proof of successful live chaining across multiple model-generated segments. Chained continuation and runtime persistence need their separate validation.

## Coverage

| Evaluation IDs | Category | Distinguishing conditions |
| --- | --- | --- |
| e01-e05 | steady | Empty histories, observed noise, and pressure rising or easing independently of a fixed temperature formula |
| e06-e10 | pumpchanges | Cooling on/off, feed on/off, separate two-control reversal, and bounded initial settling |
| e11-e15 | shortpulses | Ended cooling/feed pulses, restored controls, and overlapping opposite pulses |
| e16-e20 | sensoroverrides | High/low temperature, low pressure at high temperature, low level while filling, and three replaced sensors |
| e21-e25 | boundaries | Temperature floor/ceiling, empty/full level, and restored pressure ceiling |
| e26-e30 | conflicting_histories | Latest pump reversals override old trends; repeated sensor writes override earlier replacements and narrative |

The file uses the full prefixes `v2-e01` through `v2-e30`. Development cases are `v2-d01` through `v2-d12`, with two separately authored contexts per category.

## Freeze and unchanged gates

Freeze the selected dataset, prompt, contract, model provenance and runner before evaluation. Develop only on the separate development set. Do not inspect evaluation outputs and then tune the prompt against them. If a material change is needed after evaluation begins, preserve its evidence, retire those cases as held out, and author a fresh version. No retries or repairs may be hidden in the denominator.

The qualification gates remain at least 86/90 structurally valid, at least 81/90 usable, at least one usable result per mandatory scenario, accepted generated coverage divided by all sequential evaluation time at least 1.2, and request-to-validation p95 at most 150 seconds. The separate 300-second hard timeout and uncertain-termination abort remain required. Failed calls and validation time count. Intended CPU allocation and monitoring workload are part of the run conditions. The dataset itself does not claim these gates have passed.

## Offline verification

Run from the review worktree:

```powershell
python -B -m unittest qualification.test_dataset_v2
```

Ten tests verify category counts and seeds, unchanged output contract, fresh anchors, exact equality between public conditions and offline rules, finite nondegenerate intervals, consistent histories and pump controls, bounded context and cold starts, pressure directions and override coverage, and absence of supplied output trajectories.

A difference-constraint feasibility check verifies that each sensor's ranges, anchor and change intervals can all be satisfied together. It returns only a feasibility result: it does not generate a trajectory, encode plant equations or run in the deployed engine. An intentionally contradictory fixture verifies that the check can reject an impossible case. All ten tests passed before handoff.
