# Returned drum boiler adapter verification — 5 November 2026

The uploaded adapter was downloaded completely and passes file-integrity, tensor-structure and tokenizer checks. Boiler prediction accuracy remains untested. No model inference, merge, conversion, deployment or application configuration change was performed.

## Artifact identity

- Repository: [AckerHHHH/honeypot-llama3B-drumboiler](https://huggingface.co/AckerHHHH/honeypot-llama3B-drumboiler/tree/17497bda50d9ed9acf7ad91d2f8156f6f5168b41).
- Pinned revision: `17497bda50d9ed9acf7ad91d2f8156f6f5168b41`.
- All six repository files downloaded: 114,576,091 bytes (114.58 MB).
- Local files: `snapshot/17497bda50d9ed9acf7ad91d2f8156f6f5168b41/` beside this report.
- Adapter weights SHA-256: `3d9cbf7b9daaa6c2072b05abbab4153347cf7190143e7b656526f1526b0ce253`.
- Every file matches its published LFS SHA-256 or Git blob hash; a local SHA-256 is recorded for every file in `download_manifest.json`.

This is a PEFT LoRA adapter, not a complete model or GGUF. Its configuration names `unsloth/Llama-3.2-3B-unsloth-bnb-4bit` as the base. It contains rank-16 LoRA weights with alpha 16 and dropout 0 across seven projection modules in every layer. Adapter files need the original base model to perform inference; see [Hugging Face PEFT checkpoint documentation](https://huggingface.co/docs/peft/main/en/developer_guides/checkpoint).

The user confirmed the corrected v2 dataset was used. This is user-reported provenance, not a conclusion recoverable from the weights. The repository model card is an unfilled template and contains no training notebook, dataset hashes, training logs or predictions. The adapter configuration leaves the base revision null. Architecture and tokenizer checks below use the currently published base revision `406ad803b95ec6ea3e4242fab0e6b08147b025c8`; that is not evidence of which base revision was used during training.

## Completed checks

| Check | Result |
| --- | --- |
| Downloaded repository | Six of six files; sizes and published hashes match |
| Safetensors | All 392 tensors readable, finite and nonzero |
| Adapter dimensions | All expected A/B matrices match the declared base architecture: 28 layers, seven modules per layer, rank 16 |
| Adapter parameters | 24,313,856 values, stored in float32 |
| Tokenizer identity | `tokenizer.json` exactly matches the checked base's published SHA-256 |
| Vocabulary and special tokens | 128,256 entries; BOS 128000, EOS 128001, padding 128004 match base configuration |
| Prompt contract | Current Conpot 1.0 contract is byte-identical to the corrected v2 handoff contract |
| Handoff examples | All 8,384 train and 1,048 validation prompts match the formatter; all corresponding targets pass the contract |
| Prompt tokenization | No prompt-prefix mismatch when tokenizing prompt plus answer; no prompt roundtrip failures |
| Context allowance | All checked prompts plus 1,024 reserved output tokens fit 4,096 |

Nonzero LoRA B matrices are consistent with adaptation, but do not establish what was learned or its accuracy. The separate held-out test split was not inspected or used for model selection.

## Token lengths

Counts use the uploaded tokenizer, no truncation or padding, one automatic BOS, and one explicitly appended EOS for complete examples. These checks show that a matching training pipeline can fit the data; the actual training notebook is still needed to verify that it used these settings and completion-only loss.

| Split | Rows | Prompt range including BOS | Answer range including EOS | Complete example range |
| --- | ---: | ---: | ---: | ---: |
| Train | 8,384 | 601–659 | 206–221 | 809–878 |
| Validation | 1,048 | 604–658 | 209–221 | 817–876 |

Every constructed complete example contains exactly one BOS and one EOS. No example exceeds the intended context/output allowances. No chat template is included, which is consistent with the handoff's raw prompt format; the absence of a template does not prove how training was actually formatted.

## Local tokenizer compatibility issue

The uploaded `tokenizer_config.json` declares `tokenizer_class: TokenizersBackend`. The installed Transformers 4.57.6 fails `AutoTokenizer.from_pretrained(..., local_files_only=True, trust_remote_code=False)` with:

> Tokenizer class TokenizersBackend does not exist or is not currently imported.

Loading the same JSON with `tokenizers.Tokenizer` succeeds. Explicit `PreTrainedTokenizerFast(tokenizer_file=..., bos_token="<|begin_of_text|>", eos_token="<|end_of_text|>", pad_token="<|finetune_right_pad_id|>")` also succeeds and matches the sample prompt's token IDs. This is a local loader compatibility issue, not demonstrated corruption. Original downloaded files and installed packages were not modified.

## What remains before judging accuracy

Base weights are not included in the upload or present in this verification folder. The installed PyTorch reports no CUDA available, and initial available system memory was about 2.35 GB; this was not a suitable full-model loading environment. No generated response or accuracy score is claimed.

Record the exact training base revision and obtain the notebook/settings, logs and validation predictions. Run the base-plus-adapter on the frozen v2 validation prompts, score commands, physical readings and controller memory separately, and then test sequences carrying generated state forward. Preserve the final holdout for final evaluation. A merged/GGUF export for the prepared Ollama backend needs its own comparison against the original base-plus-adapter predictions before activation.

Evidence files: `repository.json`, `download_manifest.json`, `base_metadata/`, `tensor_inventory.json`, `verification.json`. `verify_artifacts.py` reproduces the offline artifact checks without loading model weights or performing inference.
