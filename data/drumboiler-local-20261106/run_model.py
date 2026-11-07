"""Offline CPU inference for the downloaded NF4 base and local drum adapter.

Defaults to one v2 validation example. This is a setup smoke, not qualification.
"""
import argparse
import csv
from datetime import datetime, timezone
import hashlib
import importlib.metadata
import importlib.util
import json
import os
from pathlib import Path
import threading
import time
import traceback

ROOT = Path(__file__).resolve().parent
PROJECT = ROOT.parent.parent
BASE_REVISION = "406ad803b95ec6ea3e4242fab0e6b08147b025c8"
BASE = ROOT / "base" / BASE_REVISION
ADAPTER = PROJECT / "data/drumboiler-zip-inspection-20261106/oneypot-llama3B-drumboiler"
HANDOFF = PROJECT / "artifacts/drumboiler-dataset-20261104-v2/handoff"
os.environ["HF_HUB_OFFLINE"] = "1"
os.environ["TRANSFORMERS_OFFLINE"] = "1"
os.environ["TOKENIZERS_PARALLELISM"] = "false"
os.environ["HF_HOME"] = str(ROOT / "cache")
os.environ["PYTORCH_ENABLE_MPS_FALLBACK"] = "0"


def save(path, value):
    path.write_text(json.dumps(value, indent=2, allow_nan=False) + "\n", encoding="utf-8")


def sha(path):
    with path.open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


class Resources:
    def __init__(self, path):
        import psutil
        self.psutil = psutil
        self.process = psutil.Process()
        self.path = path
        self.stop = threading.Event()
        self.stage = "starting"
        self.minimum_available = psutil.virtual_memory().available
        self.peak_rss = 0
        self.low_memory = False
        self.thread = threading.Thread(target=self.run, daemon=True)

    def run(self):
        last_print = 0
        with self.path.open("w", encoding="utf-8") as stream:
            while not self.stop.is_set():
                available = self.psutil.virtual_memory().available
                rss = self.process.memory_info().rss
                self.minimum_available = min(self.minimum_available, available)
                self.peak_rss = max(self.peak_rss, rss)
                self.low_memory = available < 512 * 1024**2
                record = {"time": time.time(), "stage": self.stage,
                          "available_bytes": available, "process_rss_bytes": rss}
                stream.write(json.dumps(record) + "\n")
                stream.flush()
                if time.monotonic() - last_print >= 15:
                    print(f"STATUS {self.stage}: free {available / 2**30:.2f} GiB, process {rss / 2**30:.2f} GiB", flush=True)
                    last_print = time.monotonic()
                self.stop.wait(1)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--count", type=int, default=1)
    parser.add_argument("--start", type=int, default=0, help="Zero-based validation row")
    parser.add_argument("--max-new-tokens", type=int, default=384)
    parser.add_argument("--max-seconds", type=float, default=300)
    parser.add_argument("--threads", type=int, default=8)
    parser.add_argument("--base-dtype", choices=["float32", "bfloat16"], default="float32")
    parser.add_argument("--base-only", action="store_true")
    parser.add_argument("--prompt-file", type=Path, help="UTF-8 raw prompt instead of validation rows")
    args = parser.parse_args()
    if not 1 <= args.count <= 1048 or args.start < 0:
        parser.error("Invalid count or start")
    if not 1 <= args.max_new_tokens <= 1024 or args.max_seconds <= 0 or not 1 <= args.threads <= 16:
        parser.error("Invalid generation limits")
    import psutil
    required_gib = 5 if args.base_dtype == "float32" else 3
    if psutil.virtual_memory().available < required_gib * 1024**3:
        raise RuntimeError(f"At least {required_gib} GiB free RAM is required for this CPU setting; 6 GiB is preferable")
    run = ROOT / "runs" / datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    run.mkdir(parents=True)
    (run / "run_model.py").write_bytes(Path(__file__).read_bytes())
    print("RUN_DIRECTORY", run, flush=True)
    resources = Resources(run / "resources.jsonl")
    resources.thread.start()
    result = {"qualified": False, "scope": "local setup smoke / selected validation only",
              "settings": vars(args) | {"prompt_file": str(args.prompt_file) if args.prompt_file else None},
              "base_revision": BASE_REVISION, "training_base_revision_confirmed": False,
              "runner_sha256": sha(Path(__file__)),
              "results": []}
    try:
        import torch
        from peft import PeftModel
        from safetensors import safe_open
        from transformers import (AutoConfig, AutoModelForCausalLM, GenerationConfig,
                                  PreTrainedTokenizerFast, StoppingCriteria, StoppingCriteriaList)
        torch.set_num_threads(args.threads)
        torch.set_num_interop_threads(1)
        torch.manual_seed(0)
        result["versions"] = {p: importlib.metadata.version(p) for p in
                              ["torch", "transformers", "peft", "bitsandbytes", "accelerate", "tokenizers", "safetensors"]}
        result["cpu_capability"] = torch.backends.cpu.get_cpu_capability()
        resources.stage = "verifying files"
        manifest = json.loads((ROOT / "base_manifest.json").read_text())
        for entry in manifest["files"]:
            file = BASE / entry["file"]
            if file.stat().st_size != entry["bytes"] or sha(file) != entry["sha256"]:
                raise RuntimeError("Base checksum mismatch: " + entry["file"])
        result["base_manifest_sha256"] = sha(ROOT / "base_manifest.json")
        expected_adapter_sha = "3d9cbf7b9daaa6c2072b05abbab4153347cf7190143e7b656526f1526b0ce253"
        if sha(ADAPTER / "adapter_model.safetensors") != expected_adapter_sha:
            raise RuntimeError("Unexpected adapter weights")
        result["adapter_sha256"] = expected_adapter_sha
        spec = importlib.util.spec_from_file_location("drum_smoke_contract", HANDOFF / "drumboiler_contract.py")
        contract = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(contract)
        result["contract_sha256"] = sha(HANDOFF / "drumboiler_contract.py")
        if args.prompt_file:
            examples = [{"prompt": args.prompt_file.read_text(encoding="utf-8")}]
        else:
            with (HANDOFF / "validation.csv").open(newline="", encoding="utf-8") as handle:
                selected = list(csv.DictReader(handle))[args.start:args.start + args.count]
            with (HANDOFF / "validation.jsonl").open(encoding="utf-8") as handle:
                raw_selected = [json.loads(line) for line in handle][args.start:args.start + args.count]
            if len(selected) != args.count:
                raise ValueError("Requested rows exceed validation dataset")
            examples = []
            for row, raw in zip(selected, raw_selected, strict=True):
                request, target = json.loads(row["input_json"]), json.loads(row["target_json"])
                prompt = contract.render_prompt(request)
                assert prompt == raw["prompt"]
                assert target == json.loads(raw["completion"])
                examples.append({"episode_id": row["episode_id"], "step": int(row["step"]),
                                 "request": request, "target": target, "prompt": prompt})
            result["validation_csv_sha256"] = sha(HANDOFF / "validation.csv")
        save(run / "examples.json", examples)
        tokenizer = PreTrainedTokenizerFast(
            tokenizer_file=str(ADAPTER / "tokenizer.json"),
            bos_token="<|begin_of_text|>", eos_token="<|end_of_text|>",
            pad_token="<|finetune_right_pad_id|>", model_max_length=4096,
        )
        resources.stage = "loading NF4 base on CPU"
        started = time.perf_counter()
        # Change only the in-memory compute setting; preserve the checkpoint's
        # selective quantization map and all downloaded configuration bytes.
        configuration = AutoConfig.from_pretrained(BASE, local_files_only=True, trust_remote_code=False)
        configuration.quantization_config["bnb_4bit_compute_dtype"] = "float32"
        model = AutoModelForCausalLM.from_pretrained(
            BASE, local_files_only=True, trust_remote_code=False, device_map={"": "cpu"},
            dtype=getattr(torch, args.base_dtype), config=configuration,
            low_cpu_mem_usage=True, attn_implementation="sdpa",
        )
        result["base_load_seconds"] = time.perf_counter() - started
        if not args.base_only:
            resources.stage = "attaching adapter"
            started = time.perf_counter()
            model = PeftModel.from_pretrained(model, ADAPTER, local_files_only=True,
                                             is_trainable=False, device_map={"": "cpu"})
            loaded = {k.replace(".default.weight", ".weight"): v for k, v in model.named_parameters() if ".lora_" in k}
            with safe_open(ADAPTER / "adapter_model.safetensors", framework="pt", device="cpu") as source:
                assert set(loaded) == set(source.keys()), "Adapter tensor keys differ"
                for key, parameter in loaded.items():
                    assert torch.equal(parameter.detach().float(), source.get_tensor(key).float()), key
            result["verified_adapter_tensors"] = len(loaded)
            result["adapter_load_seconds"] = time.perf_counter() - started
        model.eval()
        assert not any(p.device.type != "cpu" for p in model.parameters())
        result["model_memory_footprint_bytes"] = model.get_memory_footprint()
        result["parameter_dtypes"] = sorted({str(p.dtype) for p in model.parameters()})
        result["nf4_compute_dtypes"] = sorted({str(m.compute_dtype) for m in model.modules()
                                               if m.__class__.__name__ == "Linear4bit" and hasattr(m, "compute_dtype")})
        runtime_quantization = configuration.quantization_config
        result["runtime_quantization_config"] = (runtime_quantization.to_dict()
            if hasattr(runtime_quantization, "to_dict") else runtime_quantization)
        save(run / "summary.json", result)
        print("MODEL_READY", json.dumps({k: v for k, v in result.items() if k not in {"results", "settings"}}), flush=True)

        class StopBudget(StoppingCriteria):
            def __init__(self, started):
                self.started = started
                self.reason = None
                self.last_print = started

            def __call__(self, input_ids, scores, **kwargs):
                if time.perf_counter() - self.last_print >= 15:
                    print(f"TOKENS {input_ids.shape[1] - length}, elapsed {time.perf_counter() - self.started:.1f}s", flush=True)
                    self.last_print = time.perf_counter()
                if resources.low_memory:
                    self.reason = "available RAM below 512 MiB"
                elif time.perf_counter() - self.started > args.max_seconds:
                    self.reason = "generation time budget exceeded"
                return self.reason is not None

        for index, example in enumerate(examples):
            if resources.low_memory:
                raise RuntimeError("Insufficient RAM before inference")
            inputs = tokenizer(example["prompt"], return_tensors="pt", add_special_tokens=True,
                               return_token_type_ids=False)
            length = inputs["input_ids"].shape[1]
            assert inputs["input_ids"][0].tolist().count(tokenizer.bos_token_id) == 1
            if length + args.max_new_tokens > 4096:
                raise ValueError("Prompt exceeds context; truncation is disabled")
            resources.stage = f"generating example {index + 1}/{len(examples)}"
            started = time.perf_counter()
            stop = StopBudget(started)
            with torch.inference_mode():
                output = model.generate(
                    **inputs, generation_config=GenerationConfig(
                        do_sample=False, max_new_tokens=args.max_new_tokens,
                        bos_token_id=128000, eos_token_id=128001, pad_token_id=128004, use_cache=True),
                    use_model_defaults=False,
                    stopping_criteria=StoppingCriteriaList([stop]),
                )
            elapsed = time.perf_counter() - started
            generated = output[0, length:].tolist()
            response = tokenizer.decode(generated, skip_special_tokens=True)
            record = {"episode_id": example.get("episode_id"), "step": example.get("step"),
                      "response": response, "prompt_tokens": length, "generated_tokens": len(generated),
                      "generation_seconds": elapsed, "tokens_per_second": len(generated) / elapsed,
                      "ended_with_eos": bool(generated and generated[-1] == 128001),
                      "budget_stop_reason": stop.reason, "schema_and_manual_valid": False}
            if "request" in example:
                try:
                    parsed = json.loads(response)
                    valid = contract.validate_result(example["request"], parsed)
                    record["schema_and_manual_valid"] = True
                    target = example["target"]
                    record["absolute_errors"] = {section: {k: abs(valid[section][k] - target[section][k])
                        for k in keys} for section, keys in [("actual", contract.SENSORS), ("commands", contract.ACTUATORS)]}
                    record["memory_absolute_errors"] = {section: {k: abs(valid["controller_memory"][section][k] - target["controller_memory"][section][k])
                        for k in contract.ACTUATORS} for section in ["integral", "previous_error"]}
                except (ValueError, TypeError, KeyError) as exc:
                    record["validation_error"] = f"{type(exc).__name__}: {exc}"
            result["results"].append(record)
            with (run / "predictions.jsonl").open("a", encoding="utf-8") as handle:
                handle.write(json.dumps(record, allow_nan=False) + "\n")
            save(run / "summary.json", result)
            print("PREDICTION", json.dumps(record, allow_nan=False), flush=True)
        result["completed"] = True
    except Exception as exc:
        result["completed"] = False
        result["error"] = f"{type(exc).__name__}: {exc}"
        (run / "error.txt").write_text(traceback.format_exc(), encoding="utf-8")
        raise
    finally:
        resources.stage = "finished"
        resources.stop.set()
        resources.thread.join(timeout=5)
        result["minimum_available_ram_bytes"] = resources.minimum_available
        result["peak_process_rss_bytes"] = resources.peak_rss
        save(run / "summary.json", result)
        print("SAVED", run / "summary.json", flush=True)


if __name__ == "__main__":
    main()
