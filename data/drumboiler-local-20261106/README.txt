Local drum boiler model setup
6 November 2026

The faster GGUF CPU setup is now installed and tested. Use GGUF-README.txt and
test-gguf.ps1 to repeat a numerical case. Its completed study is under
numerical-checks-gguf-01: 46 attempted predictions, zero full joint passes.
See NUMERICAL-REPORT.txt and the PNG figures there for measured results.
The original NF4 setup below is retained for comparison.

This folder contains the declared 4-bit base model, a project-specific Python
environment and an offline CPU inference launcher. The original adapter is in
the sibling data/drumboiler-zip-inspection-20261106 folder. Both folders must
remain present. No model is attached to a running Conpot service.

From the project folder, run one validation example in PowerShell:

  & .\data\drumboiler-local-20261106\test-model.ps1

If local PowerShell policy blocks a script, the equivalent Python command is:

  .\data\drumboiler-local-20261106\venv\Scripts\python.exe -u .\data\drumboiler-local-20261106\run_model.py

Useful options:

  & .\data\drumboiler-local-20261106\test-model.ps1 -Start 7
  & .\data\drumboiler-local-20261106\test-model.ps1 -Start 22
  & .\data\drumboiler-local-20261106\test-model.ps1 -BaseOnly
  & .\data\drumboiler-local-20261106\test-model.ps1 -Count 3 -MaxSeconds 600

Indices are zero-based v2 validation CSV rows. Row 0 is ordinary AUTO, row 7
contains a MANUAL valve command, and row 22 contains temperature spoofing.
Each row starts from its saved reference input. These are independent one-step
checks, not generated-history rollouts. -BaseOnly runs the same base without
the adapter for comparison. The separate final heldout set is never opened.

The runner also accepts --prompt-file PATH for a UTF-8 raw prompt. It does not
apply a chat template. Normal validation prompts are byte-checked against the
v2 JSONL prompts, and each must contain exactly one BOS token after tokenizing.
Defaults are greedy decoding, 8 CPU threads, 384 output tokens, 4096 context
and a 300-second generation budget. Model-specific sampling defaults are
explicitly disabled. The budget and low-memory stop are checked
between generated tokens; the first prompt-processing pass can exceed them.
The base checkpoint uses NF4 with double quantization and selectively unquantized
modules. CPU matrix computation and nonquantized base parameters use float32; the
adapter remains float32. The checkpoint itself retains its original bytes.
The --base-dtype bfloat16 option exists for comparison but was very slow on
this AVX2 CPU. This is not a GGUF conversion.

Each invocation creates a new runs/<UTC timestamp>/ folder containing exact
inputs, raw predictions, token counts, timing, RAM samples, source snapshot and
summary. Schema/MANUAL checks and numerical absolute errors are reported. A
valid JSON reply is not proof of physical or controller accuracy. No failure is
repaired or retried by the inference runner. qualified remains false: full
validation, generated-state rollouts, precision comparison, latency and protocol
qualification are separate tasks.

Allow at least 5 GiB free RAM to start the default float32 CPU setup; 6 GiB
is preferable. This direct NF4 path uses more RAM than the earlier GGUF
planning estimate.
The runner stops generation if available RAM drops below 512 MiB. It does not
close applications, start Docker, change .env, or modify application code.
After a test ends, its process exits and releases the model's memory.
All inference reads local files with offline mode enabled. No OpenAI key or
network connection is required after setup.

Base: unsloth/Llama-3.2-3B-unsloth-bnb-4bit
Pinned download revision: 406ad803b95ec6ea3e4242fab0e6b08147b025c8
All 8 files verified against published Git/LFS hashes (base_manifest.json).
The exact base revision used during training is unrecorded in the adapter.
Adapter weights SHA256:
3d9cbf7b9daaa6c2072b05abbab4153347cf7190143e7b656526f1526b0ce253

The venv reuses the host's existing Python 3.12.10 / PyTorch 2.11.0 and
Transformers 4.57.6. Only PEFT 0.21.2, bitsandbytes 0.50.2 and Accelerate 1.15.0
were installed in the local venv. Global packages were not changed. The host
has unrelated pre-existing dependency conflicts; these are not addressed by
this model setup. install-report.json records the three downloaded wheels.

Primary documentation:
https://huggingface.co/unsloth/Llama-3.2-3B-unsloth-bnb-4bit
https://huggingface.co/docs/peft/main/en/developer_guides/checkpoint
https://huggingface.co/docs/bitsandbytes/v0.50.2/en/installation
https://huggingface.co/docs/transformers/v4.57.6/en/quantization/bitsandbytes
