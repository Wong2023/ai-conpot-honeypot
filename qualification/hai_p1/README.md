# HAI / HAIEnd 23.05 readiness audit — 2026-10-30

**FAIL for the proposed 16-control autonomous plant. Do not begin the planned Llama fine-tuning on these normal recordings alone.** The data contain changing physical measurements and useful operating trajectories, but they do not supply evidence for seven required writable controls, nor recorded examples of the proposed 180-second all-commands-held behavior. A separate representation audit also fails the proposed 4,096-token contract. This is a rejection of the current training specification, not a claim that HAI is useless for every process-modeling task or that Llama can never model it.

Only dataset acquisition, deterministic analysis, audit tooling and documentation were performed. No training corpus, model call, training run, Conpot change, service operation, commit, push or deployment was performed. The migration hold remains active.

## Scope and provenance

- Dataset: [icsdataset/hai at pinned commit](https://github.com/icsdataset/hai/tree/2a814cebc9a66b06c9e5cd545e2d72e65d383737), HAI/HAIEnd 23.05.
- Downloaded all eight normal CSVs: four ordinary HAI and four paired HAIEnd files, totaling **1,337,852,449 bytes**. Commit/tree metadata and small source documentation were also preserved. No attack recordings were downloaded.
- Verified Git blob identities for metadata/LFS pointers and SHA-256 + byte size for all eight CSVs against their pinned LFS pointers. Binary verification was repeated after analysis.
- Audited complete paired recordings 1-3: **698,400 canonical one-second rows / 194 hours**, plus the corresponding 698,400 ordinary HAI rows. The paired files describe the same periods; these hours are not additive.
- Recording 1: 280,800 rows / 78 hours. Recording 2: 291,600 rows / 81 hours. These are the proposed fitting partition. Recording 3: 126,000 rows / 35 hours, development partition.
- Recording 4 was downloaded and hashed only; its values were not parsed in this audit. Earlier prefix exposure is disclosed in the frozen policy; do not describe recording 4 as globally untouched.
- Model target remains `AckerHHHH/siemens-s7-honeypot-llama3B-v2` at revision `0ba41ff8b024d4ac475694e8955f99b212acd4a7`. The tokenizer already present locally was used; model weights were not executed or changed.

The [source manifest](source-manifest.json) records each URL, byte count and content hash. The [candidate field manifest](manifest.py) predates this audit and was preserved unchanged. Its addresses are proposals, not a deployed Conpot map.

## What was tested

The candidate comprises 18 numeric measurements, three Boolean feedback signals, seven analogue commands and nine Boolean commands. Thirteen extra mode/context fields were checked separately. All 50 fields received explicit assignments in the detailed audit; unsupported controls were not silently removed or replaced by constants.

The [readiness policy](readiness-policy.json) was frozen before complete transition counts were inspected (SHA-256 `d0763a0b0f9ed412b03d9755925989f5f262e5878c874f41dd4e3706fc471bc2`). These are project qualification criteria, not a published universal standard:

- Meaningful changes: 5 percentage points for analogue demands, 1 Hz for cooling frequency, or a Boolean transition. Threshold crossings use an anchor and reset at invalid values or time gaps; raw changes are reported separately.
- Minimum per direction: three fitting and one development event, including sustained events. A sustained event requires valid 180-second history/future and a 60-second command dwell within 1 percentage point / 0.1 Hz / unchanged Boolean.
- Held-command supervision: all 16 commands unchanged at declared serialization precision for the following 180 seconds, with valid preceding 180 seconds. At least five nonoverlapping fitting and two development windows were required. An approximate-tolerance check is diagnostic only.

Passing these small minimums would be a prerequisite, not proof of causality or sufficient model quality. Seven controls with zero changes fail independently of the chosen thresholds.

## Control coverage

**Seven of nine Boolean commands never change in any of the 194 audited hours:** `DM-PP01A-D=0`, `DM-PP01B-D=1`, `DM-PP02-D=1`, and `DM-SOL01-D` through `DM-SOL04-D=0`. Their opposite-state dynamics cannot be learned or validated from observed switching in these recordings. The corresponding three pump-feedback fields are constant too.

`DM-PCV02-D` is fixed at 12% throughout development; fitting has only one meaningful increase and one decrease. `DM-FCV03-D` lacks a qualifying sustained development decrease. `DM-PP04-AO` has many changes but no qualifying sustained increase under the frozen dwell rule.

Counts below are qualifying sustained **increase/decrease** events, grouped by partition:

| Command | Fitting up/down | Development up/down | Result |
|---|---:|---:|---|
| `DM-FCV01-D` | 182/66 | 56/15 | minimum coverage only |
| `DM-FCV02-D` | 85/54 | 12/12 | minimum coverage only |
| `DM-FCV03-D` | 7/3 | 1/0 | FAIL coverage |
| `DM-LCV01-D` | 63/113 | 16/27 | minimum coverage only |
| `DM-PCV01-D` | 40/50 | 9/10 | minimum coverage only |
| `DM-PCV02-D` | 0/1 | 0/0 | FAIL coverage |
| `DM-PP04-AO` | 0/13 | 0/7 | FAIL coverage |
| `DM-PP01A-D` | 0/0 | 0/0 | fixed at 0 |
| `DM-PP01B-D` | 0/0 | 0/0 | fixed at 1 |
| `DM-PP02-D` | 0/0 | 0/0 | fixed at 1 |
| `DM-PP04-D` | 133/130 | 23/33 | minimum coverage only |
| `DM-HT01-D` | 65/105 | 14/15 | minimum coverage only |
| `DM-SOL01-D` | 0/0 | 0/0 | fixed at 0 |
| `DM-SOL02-D` | 0/0 | 0/0 | fixed at 0 |
| `DM-SOL03-D` | 0/0 | 0/0 | fixed at 0 |
| `DM-SOL04-D` | 0/0 | 0/0 | fixed at 0 |

Six commands pass the minimum event criteria in both partitions. That does **not** approve a six-control plant: shared-control histories, operating coverage, missing driver questions and model evaluation would still need a new explicit specification and audit.

## Dynamics and held-command mismatch

There are **53,921 meaningful command events**, of which **1,360** have the required context and individual dwell. The audit stores starting state distributions and observed sensor changes at 2, 10, 30, 60, 120 and 180 seconds. Every qualifying event also has **3-7 other commands changing** within its future window. These are coupled observations; they cannot be read as isolated effects of the selected control. All 13 audited extra context fields are constant; that does not establish that every relevant physical driver is captured.

There are **zero qualifying all-16-held 180-second windows**, both exact and approximate. A separate sensitivity check removed every sensor-quality filter and tested **697,320** eligible anchors; both counts remained zero. The longest joint unchanged command run at declared precision is only **1 second** in each recording. This failure is therefore not caused solely by the pressure-range exclusions below.

This matters because the requested runtime contract holds direct actuator commands until the next accepted write. Recorded sensors evolve under frequently changing commands. Labeling those future sensor values as responses to constant commands would create incorrect supervision. Learning an automatic controller or predicting under a known future command schedule is a different contract. Neither was substituted here.

The recordings nevertheless contain real variation. Observed ranges, not claimed equipment limits:

| Signal | Observed minimum-maximum | Unit |
|---|---:|---|
| `DM-TIT01` | 27.853395-34.124760 | degC |
| `DM-PIT01` | 0.484619-2.047882 | bar |
| `DM-LIT01` | 283.351410-426.529999 | mm |
| `DM-TIT02` | 32.522579-39.617920 | degC |

This is a low-temperature water/heat-transfer operating regime. It does not validate the existing Conpot boiling/steam equations, arbitrary abnormal states, or attacker-selected control combinations. Normal-data auditing cannot establish autonomous long-run stability or physically correct counterfactual reactions.

## Data quality and tag alignment

Both sources have valid, unique timestamps with uninterrupted one-second cadence within each recording. The audit found no missing, nonnumeric or nonfinite channel values. Required Boolean commands are encoded as 0/1. These checks do not make every value semantically usable.

- `DM-PWIT-03` has **85,574 negative readings** outside its documented 0-10 bar instrument range, with overall observed range **-0.008268 to 0.010319 bar**. This is an unresolved instrument-range/semantics issue. Near-zero noise or calibration could explain it, but the cause was not established. Values were neither clipped nor silently treated as corruption.
- Ordinary HAI `P1_SOL01D`, `P1_SOL03D` and `P1_PIT01_HH` contain **524320 in every audited row**. No undocumented conversion was invented. Canonical HAIEnd was used for the plant fields.
- Paired files have a one-second boundary offset: matching by exact timestamp yields N-1 paired rows, with one unmatched row at each boundary. Even matched values are not always identical. No positional join, implicit time shift or interpolation was used.
- Temperature comparisons support the candidate `DM-TIT02` ↔ `P1_TIT02` and `DM-TWIT-03` ↔ `P1_TIT03` alignment. The manual's alternative swapped aliases differ by about 7.7-8.2 °C on average, whereas the candidate aliases differ by millidegrees on average. This is empirical alignment evidence; documentation still contains the contradiction.
- `DM-PP04-AO` is documented in Hz while ordinary `P1_PP04` is documented as percent; both observed ranges are 0-45. This does not establish a valid unit conversion.
- The pinned README's explicit License section says CC BY-SA 4.0, while embedded metadata links CC BY 4.0. Both statements are preserved in [source notes](source-notes.json); the discrepancy was not resolved by choosing one silently.

## Llama representation check

Used the existing exact tokenizer (SHA-256 `6b9e4e7fb171f92fd137b777cc2714bf87d11576700a1dcd7a399e7bbe39537b`), with a declared Llama-style chat wrapper. The historical author's production template was not reverified. Sample selection was fixed: first scheduled anchor at 180 seconds, then every 1,800 seconds, yielding **388** complete windows (156/162/70).

The state history uses 19 rows over 180 seconds; targets use six future offsets. The tested complete-event formats retain intervening command changes. Each sampled history has 180 change timestamps, and futures have 179-180. All exceed the declared 64-event-timestamp bound. None of the recorded futures match a held-current-command condition.

| Declared format | Input + actual output tokens | Fit in 4,096 |
|---|---:|---:|
| Repeated commands + recorded future schedule | 12,686-16,311 | 0/388 |
| Repeated commands + held-current assumption | 7,933-10,224 | 0/388 |
| Event-compressed commands + recorded future schedule | 11,863-15,488 | 0/388 |
| Event-compressed commands + held-current assumption | 7,110-9,401 | 0/388 |

Outputs alone are **508-520 tokens**, below the 1,536 output cap. Input command histories/schedules dominate the size. All formats fail both actual-completion fit and full-output-reservation fit. Rounding error remains within approximately half the declared resolution; the report separately records range violations in 113 sampled windows.

This is a failure of the declared complete-event format and budget, not proof that every HAI encoding exceeds Llama's architectural context capacity. Coarser commands, a shorter window, a different process interface or another representation would need documented semantics and a fresh test. Dropping intervening controller changes without accounting for them alters the prediction problem. Increasing context would not repair the seven missing switching conditions.

No model learning, causal fidelity, autonomous rollout quality, training duration or sufficiency of 1,024 process examples was measured. This audit supplies no reason to spend compute on the full planned fine-tune yet.

## Verification and evidence

The main auditor passed **19 synthetic tests** covering boundaries, quantization, gaps, evidence validity and failed-control accounting. An independent standard-library streaming checker agreed on all **48 command/recording comparisons** of raw change counts and extrema. The command-only hold sensitivity check reuses the tested main helper and is explicitly not an independent second hold algorithm; four additional longest-run checks passed.

Before documentation updates, all **468 preexisting tracked/untracked files** in the preservation snapshot remained byte-identical, including existing candidate and migration work. Git HEAD and frozen policy were unchanged. The final verification records the subsequent AGENTS session-log-only exception. It does not claim to inventory every ignored runtime file or independently monitor external service activity.

Evidence lives under `data/hai-p1/audit-20261030/` (ignored local data):

- `audit.json`, `recording-1.json` through `recording-3.json`: complete quality, coverage, assignments and descriptive responses.
- `command-events.jsonl`: event-level evidence and concurrent-control counts; not a training corpus.
- `independent-check.json`, `held-command-diagnostic.json`, `representation.json`: verification and representation results.
- `preservation-before.json`, `pre-existing.patch`, `policy-freeze.json`, `run-start.json`, `tests-final.txt`, `verification-before-documentation.json`, `verification-final.json`: provenance and preservation evidence.

[readiness-summary.json](readiness-summary.json) provides a compact repository-level summary and evidence hashes. Raw sources are under `data/hai-p1/sources/`; they are not added to Git. The original candidate manifest and previously existing preservation artifacts remain intact.

To reproduce the main checks from the worktree root, using the existing Python environment (Python 3.12.10, NumPy 2.4.4, pandas 2.3.3, tokenizers):

```powershell
python -B -m unittest qualification.hai_p1.test_audit -v
python -B -m qualification.hai_p1.audit --output data/hai-p1/audit-recheck
python -B -m qualification.hai_p1.independent_check --stdout-only
python -B -m qualification.hai_p1.representation_audit --output data/hai-p1/audit-recheck/representation.json
```

Acquisition is implemented in `qualification.hai_p1.acquire`; it verifies the pinned source identities and existing bytes. Do not redownload to reproduce analysis. Outputs refuse overwrites. The held-command diagnostic uses a fixed protected output path; preserve the existing report before any separately authorized rerun. The dataset and output directories must remain available.

## Decision boundary

Conpot's shared-state architecture can host a different plant, but address mapping cannot create missing intervention evidence. HAI supports investigation of observed normal controlled behavior; **these audited normal recordings do not justify the proposed fully writable 16-control plant model**. Before training, either obtain additional verified intervention evidence for the chosen contract or explicitly redesign the process/control scope and qualify it again. Neither option is implemented or approved by this audit.
