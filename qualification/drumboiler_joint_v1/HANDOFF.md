# Drum boiler training handoff â€” 4 November 2026

**Dataset revision 2:** This replaces the original 2026-11-04 v1 package.
The v1 controller memory was inconsistent between consecutive examples; do not
continue training from it or mix its examples with this package. Restart training
from your original pretrained base with v2. All 10,480 examples were regenerated
from the corrected simulator, and all 10,400 adjacent pairs are checked for
actual-state, command and controller-memory continuity. The software profile
identifier remains `drumboiler-joint-v1`; the wire format is unchanged.

This package teaches one Llama model two tasks together: choose the boiler's
control commands and predict the resulting physical readings. It is an initial
synthetic training corpus, not a trained or qualified model.

Give your teammate **drumboiler-training-handoff-v2.zip**. Keep the separate
**drumboiler-heldout-test-v2.zip** for final evaluation after she chooses her model.

## Files and workflow

| File | Purpose |
| --- | --- |
| train.csv / train.jsonl | The same 8,384 training examples, from 64 episodes |
| validation.csv / validation.jsonl | The same 1,048 development examples, from 8 other episodes |
| drumboiler_contract.py | Exact input/output checks and inference prompt |
| controller_audit.py | Independent reference controller for offline checks |
| verify_bundle.py / sequence_audit.py | Checks hashes, controller labels, complete episode continuity and CSV/JSONL equality |
| score_predictions.py | Scores saved model predictions; does not run a model |
| profile.json / dataset_report.json | Units, bounds, counts and observed coverage |
| reference_qualification.json | Simulator/controller qualification evidence |
| DrumBoilerJoint.mo | Adapted physical reference source |
| checksums.json | SHA-256 hashes for the package files |

1. Unzip the training package and run `python verify_bundle.py`.
2. Choose a **pretrained Llama base model**, recording its exact repository ID,
   revision, tokenizer, license and hardware requirements. "Base model" still
   means a particular checkpoint; do not start from random weights or reuse the
   project's older S7 adapter. The checkpoint and GPU have not been selected.
3. Train using `train.jsonl`, and select settings using `validation.jsonl`.
   Each JSONL row contains plain `prompt` and `completion` strings. The CSV has
   readable numeric columns plus lossless `input_json` and `target_json` fields.
   **Do not train both copies**, shuffle rows into new splits, or include targets
   in the inference prompt.
4. Preserve the exact plain prompt from `drumboiler_contract.render_prompt`.
   Use supervised prompt/completion training with loss on the completion.
   Add the model's proper EOS once, preserve its required BOS behavior, and
   verify that the prompt token IDs match at training and inference. This
   profile does not use the old ChatML/S7 template or a conversational wrapper.
   [TRL documents standard prompt/completion datasets](https://huggingface.co/docs/trl/en/sft_trainer).
5. Count tokens with the **chosen tokenizer** before training. The planned
   serving context is 4,096 tokens with up to 1,024 generated tokens. Do not
   silently truncate an example; verify every prompt fits with that output
   allowance. Hardware, LoRA/QLoRA settings, learning rate and epoch count must
   be selected after the exact model and GPU are known. Those settings have not
   been tested by this package.
6. Compare the base and fine-tuned model on the same validation inputs. Save
   one prediction per row as
   `{"episode_id":"episode-116","step":0,"response":{...}}`, then run
   `python score_predictions.py validation.csv predictions.jsonl`.
7. Return the exact base ID/revision, tokenizer and special-token configuration,
   adapter or merged weights, training configuration, software versions, run
   seed, logs and validation predictions. If exporting GGUF, also return its
   quantization type and checksum. Compare the trainable and exported versions;
   conversion or quantization can change behavior.
8. On this PC, import the returned model into Ollama and run isolated model and
   protocol qualification before enabling the new profile. Fine-tuning success
   or low training loss alone is not a passing result.

## What one example means

Input: actual starting temperature, pressure, liquid volume and steam flow;
reported readings (possibly spoofed); manual commands; AUTO/MANUAL modes;
setpoints; prior commands; controller memory; and elapsed simulation seconds.

Output: three commands chosen **at the start**, four actual readings **at the
end before the next command**, and controller memory just after the starting
decision. Commands stay fixed over that interval. Every control event splits
the time interval; a command at the end cannot change the preceding evolution.

The four readings are drum temperature in Â°C, pressure in bar, liquid volume in
mÂ³ and steam flow in kg/s. The controls are one feedwater source in kg/s, heater
power in MW and a steam-valve fraction. There is no cooling pump. Volume is not
percentage, and the drum temperature differs from the stock steam-port sensor.

AUTO uses reported volume for feedwater, reported pressure for heat, and
reported flow for the valve. The sampled PI rule integrates the previous error,
prevents outward integration when saturated, and transfers MANUAL to AUTO
without an immediate command jump. Its gains and limits are in `profile.json`;
the exact replay is in `controller_audit.py`. The integral, previous error,
previous mode and previous decision time are included explicitly, so the model
is not expected to infer hidden controller state.

MANUAL holds the accepted command. Sensor manipulation changes reported values;
it never teleports the actual plant. Release exposes the current actual reading.
Temperature spoofing is reporting-only in this version. The other readings can
affect AUTO control and therefore later physical behavior. Steam flow is an
algebraic reading and can jump when the valve moves; temperature, pressure and
volume cannot jump at zero elapsed time.

## Evidence and limits

The physical source is MSL 4.0.0 at commit
`6626538a236a34a390655b55d5e8c906bfe31772`, using the equilibrium drum model,
ideal feedwater source, furnace and steam valve. The stock continuous feed PI
was replaced after warmup by the documented sampled controller. OpenModelica
1.27.1/DASSL generated the labels; no LLM generated target values.
[Official DrumBoiler documentation](https://doc.modelica.org/Modelica%204.0.0/Resources/helpDymola/Modelica_Fluid_Examples_DrumBoiler.html)
describes the original physical components and units.

The pilot audited 1,048 transitions across eight episodes and four tighter
solver reruns. Every exported example also passed schema, bounds, finite-number
and independent controller checks. Tighter-run endpoint differences were below
0.00006 in each sensor's units. These checks establish reproducible synthetic
labels; they do not establish accuracy against a real boiler.

The 80 export episodes contain 30 usable simulated minutes each, following a
9,000-second common warmup and 600-second independently varied conditioning
period. Those prefixes and all pilot/refinement rows are excluded. Groups were
assigned before windowing: 64 training, 8 validation and 8 held-out test episodes.
No exact duplicate prompt occurs across the export. Adjacent rows remain
correlated; 10,480 rows are not 10,480 independent experiments.

The current corpus covers ordinary operation, setpoint changes, individual and
combined manual commands, AUTO return, spoof/hold/release and recovery. It uses
approximately 5, 10 and 15 second intervals. Tiny event-time roundoff is retained
from the solver. All splits share the same event-order family with different
parameters and conditioned starting states. Unseen event orders, subsecond
commands, longer outages, extreme saturation and shutdown/startup require
additional qualification and probably more data.

Observed training endpoints span roughly 290â€“322 Â°C, 74â€“117 bar, 58â€“78 mÂ³ and
135â€“187 kg/s. The schema's wider validity bounds are **not** evidence of training
coverage. The wrapper still produced initialization/alias warnings at compile
time; successful initialization and the pilot refinements were checked. No
physical calibration, GPU training or deployment was performed. No model
inference was used to generate these labels.

Final testing must cover schema validity, exact MANUAL authority, AUTO decisions,
controller-memory error, sensor prediction error, spoof/release causality and
multi-step rollouts using the model's own previous predictions. Test speed and
memory use on this PC, plus live Modbus/S7/HMI consistency. Freeze error thresholds
before examining the held-out results, and report failed/missing outputs rather
than dropping them. The supplied scorer reports one-step errors; it cannot by
itself qualify a model for activation.
