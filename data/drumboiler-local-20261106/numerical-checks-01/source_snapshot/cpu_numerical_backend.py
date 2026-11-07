"""Single loaded local model, bounded output and memory, no wall-time cutoff."""
import importlib.metadata
import json
import os
from pathlib import Path
import threading
import time

ROOT = Path(__file__).resolve().parent
PROJECT = ROOT.parent.parent
BASE = ROOT / "base/406ad803b95ec6ea3e4242fab0e6b08147b025c8"
ADAPTER = PROJECT / "data/drumboiler-zip-inspection-20261106/oneypot-llama3B-drumboiler"
for key in ["HF_HUB_OFFLINE", "TRANSFORMERS_OFFLINE"]:
    os.environ[key] = "1"
os.environ["TOKENIZERS_PARALLELISM"] = "false"
os.environ["HF_HOME"] = str(ROOT / "cache")


class CPUBackend:
    def __init__(self, directory, settings):
        import psutil
        from numerical_suite import dump
        self.directory, self.settings, self.dump = directory, settings, dump
        if psutil.virtual_memory().available < settings["startup_minimum_free_gib"] * 1024**3:
            raise RuntimeError("Insufficient available RAM for startup; at least 5 GiB required")
        self.psutil, self.process = psutil, psutil.Process()
        self.stopped = threading.Event()
        self.stage = "importing model libraries"
        self.minimum_available = psutil.virtual_memory().available
        self.peak_rss = 0
        self.low_samples = 0
        self.low_memory = False
        self.thread = threading.Thread(target=self.monitor, daemon=True)
        self.thread.start()
        import torch
        from peft import PeftModel
        from safetensors import safe_open
        from transformers import AutoConfig, AutoModelForCausalLM, PreTrainedTokenizerFast
        self.torch = torch
        torch.set_num_threads(settings["threads"])
        torch.set_num_interop_threads(1)
        torch.manual_seed(settings["seed"])
        self.stage = "loading NF4 base and adapter"
        configuration = AutoConfig.from_pretrained(BASE, local_files_only=True, trust_remote_code=False)
        configuration.quantization_config["bnb_4bit_compute_dtype"] = "float32"
        model = AutoModelForCausalLM.from_pretrained(
            BASE, config=configuration, local_files_only=True, trust_remote_code=False,
            device_map={"": "cpu"}, dtype=torch.float32, low_cpu_mem_usage=True, attn_implementation="sdpa")
        model = PeftModel.from_pretrained(model, ADAPTER, local_files_only=True,
                                         is_trainable=False, device_map={"": "cpu"})
        loaded = {k.replace(".default.weight", ".weight"): v for k,v in model.named_parameters() if ".lora_" in k}
        with safe_open(ADAPTER / "adapter_model.safetensors", framework="pt", device="cpu") as source:
            assert set(loaded) == set(source.keys())
            for key, parameter in loaded.items():
                assert torch.equal(parameter.detach(), source.get_tensor(key)), key
        assert model.active_adapters == ["default"]
        assert all(p.device.type == "cpu" for p in model.parameters())
        model.eval()
        self.model = model
        self.tokenizer = PreTrainedTokenizerFast(
            tokenizer_file=str(ADAPTER / "tokenizer.json"), bos_token="<|begin_of_text|>",
            eos_token="<|end_of_text|>", pad_token="<|finetune_right_pad_id|>", model_max_length=4096)
        runtime_quantization = configuration.quantization_config
        self.environment = {"versions": {p: importlib.metadata.version(p) for p in [
            "torch", "transformers", "peft", "bitsandbytes", "accelerate", "tokenizers", "safetensors", "psutil"]},
            "cpu_capability": torch.backends.cpu.get_cpu_capability(), "verified_adapter_tensors": len(loaded),
            "active_adapters": model.active_adapters, "parameter_dtypes": sorted({str(p.dtype) for p in model.parameters()}),
            "model_memory_footprint_bytes": model.get_memory_footprint(),
            "runtime_quantization_config": runtime_quantization.to_dict() if hasattr(runtime_quantization,"to_dict") else runtime_quantization}
        self.stage = "ready"

    def monitor(self):
        last_print = 0
        with (self.directory / "resources.jsonl").open("w",encoding="utf-8") as stream:
            while not self.stopped.is_set():
                available = self.psutil.virtual_memory().available
                rss = self.process.memory_info().rss
                self.minimum_available = min(self.minimum_available, available)
                self.peak_rss = max(self.peak_rss, rss)
                self.low_samples = self.low_samples + 1 if available < self.settings["minimum_free_mib"] * 1024**2 else 0
                self.low_memory = self.low_samples >= self.settings["minimum_free_samples"]
                stream.write(json.dumps({"time":time.time(),"stage":self.stage,"available_bytes":available,
                                         "process_rss_bytes":rss,"low_memory":self.low_memory})+"\n")
                stream.flush()
                if time.monotonic()-last_print>=30:
                    print("MEMORY",self.stage,round(available/2**30,2),round(rss/2**30,2),flush=True)
                    last_print=time.monotonic()
                self.stopped.wait(1)

    def generate(self, prompt, number, stage, case_id):
        from transformers import GenerationConfig, StoppingCriteria, StoppingCriteriaList
        if self.low_memory:
            raise RuntimeError("Available memory is below the frozen resource guard")
        inputs = self.tokenizer(prompt, return_tensors="pt", add_special_tokens=True, return_token_type_ids=False)
        prompt_ids = inputs["input_ids"][0].tolist()
        assert prompt_ids.count(128000)==1
        if len(prompt_ids)+self.settings["max_new_tokens"]>self.settings["context_tokens"]:
            raise ValueError("Context overflow; no truncation permitted")
        self.stage=f"{number} {stage} {case_id}"
        started=time.perf_counter()
        backend=self

        class Monitor(StoppingCriteria):
            def __init__(self):
                self.last=started
                self.reason=None

            def __call__(self,input_ids,scores,**kwargs):
                if time.perf_counter()-self.last>=20:
                    generated=input_ids[0,len(prompt_ids):].tolist()
                    backend.dump(backend.directory/"progress.json",{
                        "state":"generating","attempt":number,"stage":stage,"case":case_id,
                        "generated_tokens":len(generated),"elapsed_seconds":time.perf_counter()-started,
                        "available_bytes":backend.psutil.virtual_memory().available,
                        "partial_response":backend.tokenizer.decode(generated,skip_special_tokens=True)})
                    self.last=time.perf_counter()
                if backend.low_memory:
                    self.reason="Available RAM below 512 MiB for three samples"
                return self.reason is not None

        monitor=Monitor()
        with self.torch.inference_mode():
            output=self.model.generate(**inputs,generation_config=GenerationConfig(
                do_sample=False,max_new_tokens=self.settings["max_new_tokens"],
                bos_token_id=128000,eos_token_id=128001,pad_token_id=128004,use_cache=True),
                use_model_defaults=False,stopping_criteria=StoppingCriteriaList([monitor]))
        elapsed=time.perf_counter()-started
        generated=output[0,len(prompt_ids):].tolist()
        response=self.tokenizer.decode(generated,skip_special_tokens=True)
        result={"response":response,"prompt_ids":prompt_ids,"generated_ids":generated,
                "prompt_tokens":len(prompt_ids),"generated_tokens":len(generated),"generation_seconds":elapsed,
                "ended_with_eos":bool(generated and generated[-1]==128001),"resource_stop":monitor.reason}
        self.dump(self.directory/"progress.json",{"state":"reply_complete","attempt":number,"stage":stage,"case":case_id,
                                                   "generated_tokens":len(generated),"elapsed_seconds":elapsed})
        del output,inputs
        return result

    def close(self):
        self.stopped.set()
        self.thread.join(timeout=5)
        self.dump(self.directory/"resource_summary.json",{"minimum_available_ram_bytes":self.minimum_available,
                                                        "peak_process_rss_bytes":self.peak_rss})
