# LLMPot data suitability

LLMPot is a useful methodological and protocol benchmark, but the inspected released examples do not qualify an autonomous, history-dependent plant for our existing Llama 3.2 3B. The relevant distinction is between predicting a PLC response and maintaining a process state that changes correctly after a sequence of controls.

## Verified artifacts

Inspected the complete public repository tree at commit `9568b5ffe6f3626c70078e53eacaac4a9fcf1b9e` (24,118 entries, GitHub reports `truncated=false`). Downloaded three complete small parsed CSVs and six related source/configuration files. `download_manifest.json` records pinned URLs, byte counts and SHA-256 hashes; `raw_audit.json` records schemas and row counts. No downloaded source was executed.

| Complete inspected file | Rows | Representation | Consequence |
|---|---:|---|---|
| Anaerobic process c1 s4096 | 4,096 | Previous write/response plus read request → response, hex text | One input sweep, not a logged multistep process state/history contract |
| Chemical process c1 s4096 | 4,095 | Previous write/response plus read request → response, hex text | Generator uses two perfectly linked inputs, `in_2 = in_1 + 3`; it cannot establish responses to independent changes of these two inputs |
| Desalination testbed sp70 c1 s1600 | 1,600 | Elapsed offset and read request → response | A fixed-setpoint recording; setpoint is conveyed by the file/experiment, not an explicit field in these rows |

The [ICSPatch generator](https://github.com/momalab/LLMPot/blob/9568b5ffe6f3626c70078e53eacaac4a9fcf1b9e/src/dataset_generation/icspatch/icspatch_processes.py) sweeps values, sends a write, waits 0.05 seconds, and reads the PLC output. The [parser](https://github.com/momalab/LLMPot/blob/9568b5ffe6f3626c70078e53eacaac4a9fcf1b9e/src/dataset_generation/parse.py) has separate elapsed-time and request-context forms; its CLI rejects simultaneous time and positive context length. These facts concern the inspected code and samples, not every possible LLMPot configuration.

The [paper](https://arxiv.org/html/2405.05999v3) evaluates ByT5 control-program approximation and a HIL desalination case. It reports difficulties below setpoint 70 and concentrates on 70–85 and steady-state fluctuation distributions. Those results do not demonstrate long autonomous rollouts with this project's Llama checkpoint. The repository tree contains no conventional `.safetensors`, `.gguf`, `.pt`, `.pth`, `.ckpt` or `.bin` weight files; this is not a claim that no external weights exist. The README links a separate Hugging Face model.

## Decision

Retain for related work, protocol examples, and ideas for collecting targeted PLC responses. Do not choose these inspected files as the principal autonomous plant corpus. Recovering physical units, state memory, independent control interventions, timing, and episode boundaries would require further work. A historical model trained on raw packets does not replace the deterministic Modbus/S7 handlers or establish shared-state correctness.

The repository advertises GPL-3.0; check the applicable terms for any selected external data or weights independently. No training, inference, protocol traffic, simulator execution or application change was performed.
