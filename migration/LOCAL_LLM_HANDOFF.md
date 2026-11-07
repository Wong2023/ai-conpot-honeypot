# Conpot 1.0 local model handoff

The opt-in `drumboiler-joint-v1` profile is documented in
[DRUMBOILER.md](DRUMBOILER.md). Keep its evaluation separate from the default
boiler profile and from any running deployment.

## Start from a fresh checkout

```powershell
git clone --branch LocalLLM-conpot-1.0-test https://github.com/Wong2023/ai-conpot-honeypot.git
Set-Location ai-conpot-honeypot
```

Conpot 1.0 uses Python 3.14 and the dependencies in `uv.lock`. The standalone
Windows model evaluation used Python 3.12 and its own virtual environment.
For the offline scorer and the first CPU GGUF case, run these commands from
the repository root in PowerShell with Python 3.12 installed:

```powershell
$dataset = 'artifacts/drumboiler-dataset-20261104-v2'
$run = 'data/drumboiler-local-20261106'
$snapshot = 'data/drumboiler-model-verification-20261105'
$adapter = 'data/drumboiler-zip-inspection-20261106/oneypot-llama3B-drumboiler'
$revision = '17497bda50d9ed9acf7ad91d2f8156f6f5168b41'
$training = "$dataset/drumboiler-training-handoff-v2.zip"
$expected = 'E3AB5004085F3B61204293A9A9A26556528CB1E8120818E5563E549726CF39FC'
if ((Get-FileHash $training -Algorithm SHA256).Hash -ne $expected) {
    throw 'Training archive hash mismatch'
}
Expand-Archive -LiteralPath $training -DestinationPath "$dataset/handoff"
py -3.12 -m venv "$run/venv"
$python = "$run/venv/Scripts/python.exe"
& $python -m pip install psutil==7.2.2 tokenizers==0.22.2
& $python "$dataset/handoff/verify_bundle.py"
& $python "$run/test_numerical_suite.py"
& $python "$snapshot/download_snapshot.py"
New-Item -ItemType Directory -Force $adapter | Out-Null
Copy-Item -LiteralPath "$snapshot/snapshot/$revision/tokenizer.json" -Destination $adapter
& $python "$run/download_gguf.py"
& $python "$run/install_llama_cpu.py"
& "$run/test-gguf.ps1" -CaseIndex 0
```

The download scripts check pinned file sizes and hashes. The GGUF is about
2.02 GB. Its downloader requires another 5 GiB of disk headroom before a fresh
download and writes a machine-specific `gguf-manifest.json`. The launcher
requires at least 3.5 GiB free RAM and uses the original CPU backend and Windows
process memory cap. The restored CPU adapter path is described in
[`data/drumboiler-local-20261106/README.txt`](../data/drumboiler-local-20261106/README.txt).
It also needs the pinned base and the three remaining adapter files
(`adapter_config.json`, `adapter_model.safetensors`, `tokenizer_config.json`)
copied from the same snapshot into `$adapter`. The historical full GGUF
`prepare` command also checks the NF4 setup when preparing its case plan.

## Compare a new GPU run

The checked-in launcher reproduces a CPU baseline. Start a separate run
directory for a GPU backend. Retain the raw training prompt, BOS/EOS behavior,
context and output limits, validation cases, numerical thresholds and generated
history. Record the model checksum, runtime/build, GPU settings and memory
usage alongside each raw reply. The case plan and scoring settings are under
`data/drumboiler-local-20261106/numerical-checks-gguf-01/`.
Historical source ledgers refer to the original host's absolute paths. Keep
them as run evidence and create new ledgers on the new host.

- [GGUF report](../data/drumboiler-local-20261106/numerical-checks-gguf-01/NUMERICAL-REPORT.txt) —
  46 predictions and zero joint numerical passes. Missing controller memory
  stopped both rollouts. The final 16 planned steps were unattempted.
- [NF4 report](../data/drumboiler-local-20261106/nf4-user-stopped-results/NUMERICAL-REPORT.txt) —
  29 completed predictions before the user-directed stop.
- [Hosted GPT-4.1 report](../qualification/drumboiler_joint_v1/runs/gpt41-20261104-03/REPORT.md) —
  78 predictions and zero joint numerical passes.

The publisher did not record the GGUF export and merge lineage. Preserve the
distinction between the measured CPU speedup, the artifact comparison and
numerical qualification.

## Files to transfer privately

The v2 archive on this branch contains training and validation only. Keep
`artifacts/drumboiler-dataset-20261104-v2/drumboiler-heldout-test-v2.zip`
separate until the model and evaluation choices are frozen. Its SHA-256 is
`34A309A7441DCB5252C88D6E8713DD124E03D19583405B05147ACEFE698D85D5`.
The original LoRA ZIP is optional for offline setup. The four adapter files
used by the evaluator byte-match the pinned snapshot.

Set up fresh local credentials if needed. The original PC retains its local
thesis notes, service and attacker data, unpublished raw evidence, downloaded
third-party datasets and hardware-specific environments.
