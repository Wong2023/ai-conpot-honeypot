"""Replaceable model adapters and the frozen boiler transition contract."""

import json
import copy
import os
import threading
from pathlib import Path

import httpx

from conpot.core.plant_simulation import BOUNDS, PUMPS, SENSORS, number
from conpot.core.plant_prompts import response_format, system_prompt

SYSTEM_PROMPT = """You simulate a bounded industrial boiler and its PLC controllers.
Return JSON only, exactly {\"actual\":{\"30001\":number,\"30002\":number,\"30003\":number},\"pumps\":{\"1\":0_or_1,\"2\":0_or_1}}.
Actual keys mean temperature in degrees C (20..95), steam pressure in bar
(0..10), water level in percent (0..100). Pump 1 is cooling; pump 2 is feedwater.
Predict the actual process at to_time from the supplied actual state at
from_time. No Python physics has advanced it. Preserve elapsed time: do not
invent an instantaneous physical jump from a command, setpoint or sensor write.
Apply timestamped events in order, only from their stated times. Events at
to_time affect controller memory/outputs but have no prior physical duration.
Physical heating, cooling, evaporation and filling are gradual. Cooling ON
reduces temperature compared with the same conditions with cooling OFF;
feedwater ON raises level compared with feedwater OFF. Steam pressure must
evolve consistently with actual temperature and actual process history.
Assume steady nominal heat input and steam draw in this operating region:
cooling OFF permits warming, cooling ON dominates that heating, and feedwater
ON exceeds normal evaporation. These are the synthetic persona assumptions.
Sensor overrides replace measured feedback, NEVER actual physical state.
Unforced feedback tracks the evolving actual state. Pressure overrides change
reporting/alarms only, not physical pressure or a fictitious pressure controller.
For AUTO cooling: turn ON above temperature setpoint+1, OFF below setpoint-1,
otherwise retain its previous output. For AUTO feed: turn ON below level
setpoint-2, OFF above setpoint+2, otherwise retain its previous output.
Use reported (possibly overridden) measurements for those controller decisions.
MANUAL pump commands take precedence until an explicit AUTO event. A pump event
latches MANUAL. A release event removes that sensor override. A setpoint event
changes only the desired target, not the actual process. Do not add keys,
explanations, Markdown, engineer comments, or missing/default sensor values.
"""


def strict_json(text):
    def pairs(items):
        result = {}
        for key, value in items:
            if key in result:
                raise ValueError("duplicate model key")
            result[key] = value
        return result

    return json.loads(
        text,
        object_pairs_hook=pairs,
        parse_constant=lambda value: (_ for _ in ()).throw(
            ValueError("non-finite JSON")
        ),
    )


def validate_transition(value):
    if not isinstance(value, dict) or set(value) != {"actual", "pumps"}:
        raise ValueError("incomplete or unknown transition fields")
    if not isinstance(value["actual"], dict) or set(value["actual"]) != set(SENSORS):
        raise ValueError("all three actual sensors are required")
    if not isinstance(value["pumps"], dict) or set(value["pumps"]) != set(PUMPS):
        raise ValueError("both pump outputs are required")
    actual = {key: number(value["actual"][key], *BOUNDS[key]) for key in SENSORS}
    pumps = value["pumps"]
    if any(type(pumps[key]) is not int or pumps[key] not in (0, 1) for key in PUMPS):
        raise ValueError("pump outputs must be integer bits")
    return {"actual": actual, "pumps": dict(pumps)}


def messages_for(request, variant="A"):
    if variant == "F":
        from conpot.core.plant_contract import model_input

        request = model_input(request)
    elif variant == "G":
        from conpot.core.plant_contract import interval_controls

        bits = interval_controls(request)["coils"]
        request = {
            "elapsed_seconds": request["to_time"] - request["from_time"],
            "physical_start": request["actual"],
            "cooling": bits["1"],
            "feedwater": bits["2"],
        }
    return [
        {"role": "system", "content": system_prompt(variant, SYSTEM_PROMPT)},
        {
            "role": "user",
            "content": json.dumps(request, separators=(",", ":"), allow_nan=False),
        },
    ]


def prepare_request(request, counter=None, variant="A", strict_input=False):
    """Fit whole events, never silently truncate the context at the provider.

    For the pinned byte-level Llama tokenizer each content token represents at
    least one UTF-8 byte; 64 tokens safely cover its two-message special-token
    template. The comparison uses the exact pinned tokenizer instead.
    """
    request = copy.deepcopy(request)
    counter = counter or (
        lambda messages: sum(len(m["content"].encode("utf-8")) for m in messages) + 64
    )
    if variant == "G":
        # Model one constant-control interval. End-time events are consumed
        # after evolution and set the pump bits for the next interval.
        for event in request["events"]:
            if request["from_time"] < event["time"] < request["to_time"]:
                request["to_time"] = event["time"]
                request["events"] = [
                    e for e in request["events"] if e["time"] <= event["time"]
                ]
                break
    while counter(messages_for(request, variant)) > 3072:
        if strict_input:
            raise ValueError(
                "experiment input exceeds 3072 tokens; refusing truncation"
            )
        if request["history"]:
            request["history"].pop(0)
        elif request["events"]:
            removed = request["events"].pop()
            request["to_time"] = max(request["from_time"], removed["time"])
        else:
            raise ValueError("model context cannot fit the transition")
    return request


class AttemptBudget:
    """Durably consume attempts BEFORE dispatch. A failed call still costs one."""

    def __init__(self, path, limit=20):
        self.path, self.limit = Path(path), limit
        self.lock = threading.Lock()

    def consume(self):
        with self.lock:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            lock_path = self.path.with_suffix(self.path.suffix + ".lock")
            try:
                descriptor = os.open(
                    lock_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600
                )
            except FileExistsError:
                raise RuntimeError(
                    "budget locked by another process; refusing dispatch"
                ) from None
            try:
                return self._consume_locked()
            finally:
                os.close(descriptor)
                lock_path.unlink()

    def _consume_locked(self):
        stored = (
            json.loads(self.path.read_text())
            if self.path.exists()
            else {"used": 0, "limit": self.limit}
        )
        if stored["limit"] != self.limit:
            raise RuntimeError("refusing to change an existing attempt budget")
        used = stored["used"]
        if used >= self.limit:
            raise RuntimeError("hosted attempt budget exhausted")
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temp = self.path.with_suffix(".tmp")
        with temp.open("w", encoding="utf-8") as handle:
            json.dump({"used": used + 1, "limit": self.limit}, handle)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp, self.path)
        return used + 1


class OpenAITokenCounter:
    """Shared conservative chat/schema estimate; actual API usage is authoritative."""

    def __init__(self, model, variant="A"):
        import tiktoken

        self.encoding = tiktoken.encoding_for_model(model)
        self.format = response_format("openai", variant)

    def __call__(self, messages):
        # Account for chat framing and the schema separately. This is an estimate,
        # not a claim about undocumented provider-side schema serialization.
        content = json.dumps(self.format, separators=(",", ":"))
        return (
            64
            + len(self.encoding.encode(content))
            + sum(
                4 + len(self.encoding.encode(message["content"]))
                for message in messages
            )
        )


class OpenAIBackend:
    name = "openai"

    def __init__(
        self,
        client,
        model="gpt-4o-mini",
        budget=None,
        token_counter=None,
        *,
        variant="A",
        strict_input=False,
    ):
        self.client, self.model, self.budget = client, model, budget
        self.last_metrics = {}
        self.last_raw = None
        self.token_counter = token_counter or OpenAITokenCounter(model, variant)
        self.variant, self.strict_input = variant, strict_input
        self.last_finish = self.last_model = self.last_refusal = None
        response_format("openai", variant)

    def prepare(self, request):
        return prepare_request(
            request, self.token_counter, self.variant, self.strict_input
        )

    def advance(self, request):
        self.last_raw = None
        self.last_metrics = {}
        self.last_finish = self.last_model = self.last_refusal = None
        if self.client is None:
            raise RuntimeError("AI client unavailable")
        messages = messages_for(request, self.variant)
        # Runtime and experiments must both pass an already-prepared request.
        # Never silently fit a different horizon than the one the store commits.
        if self.token_counter(messages) > 3072:
            raise ValueError("OpenAI input estimate exceeds 3072 tokens")
        if self.budget:
            self.budget.consume()
        response = self.client.with_options(max_retries=0).chat.completions.create(
            model=self.model,
            messages=messages,
            temperature=0,
            max_tokens=512,
            response_format=response_format("openai", self.variant),
        )
        self.last_raw = response.choices[0].message.content
        self.last_finish = response.choices[0].finish_reason
        self.last_model = getattr(response, "model", None)
        self.last_refusal = bool(getattr(response.choices[0].message, "refusal", None))
        usage = response.usage
        self.last_metrics = {
            key: getattr(usage, key, 0)
            for key in ("prompt_tokens", "completion_tokens", "total_tokens")
        }
        if self.last_refusal or response.choices[0].finish_reason != "stop":
            raise ValueError("incomplete generation")
        usage = response.usage
        self.last_metrics = {
            key: getattr(usage, key, 0)
            for key in ("prompt_tokens", "completion_tokens", "total_tokens")
        }
        payload = strict_json(self.last_raw or "")
        if self.variant == "G":
            from conpot.core.plant_contract import plant_only_result

            if not isinstance(payload, dict) or set(payload) != {"actual"}:
                raise ValueError("plant-only output must contain actual values")
            return plant_only_result(request, payload["actual"])
        result = validate_transition(payload)
        if self.variant == "F":
            from conpot.core.plant_contract import validate_behavior

            result = validate_behavior(request, result)
        return result


class OllamaBackend:
    name = "ollama"

    def __init__(
        self,
        url="http://ollama:11434",
        model="s7-honeypot-v2",
        timeout=30,
        token_counter=None,
        *,
        variant="A",
        strict_input=False,
        num_thread=16,
        budget=None,
    ):
        self.url, self.model, self.timeout = url.rstrip("/"), model, timeout
        self.token_counter = token_counter
        self.last_metrics = {}
        self.last_raw = None
        self.variant, self.strict_input = variant, strict_input
        self.num_thread, self.budget = num_thread, budget
        self.last_finish = self.last_model = self.last_refusal = None
        response_format("ollama", variant)

    def prepare(self, request):
        return prepare_request(
            request, self.token_counter, self.variant, self.strict_input
        )

    def advance(self, request):
        messages = messages_for(request, self.variant)
        if self.strict_input:
            self.prepare(request)
        if self.token_counter and self.token_counter(messages) > 3072:
            raise ValueError("rendered model input exceeds 3072 tokens")
        with httpx.Client(trust_env=False, timeout=self.timeout) as client:
            if self.budget:
                self.budget.consume()
            response = client.post(
                self.url + "/api/chat",
                json={
                    "model": self.model,
                    "messages": messages,
                    "stream": False,
                    "format": response_format("ollama", self.variant),
                    "keep_alive": -1,
                    "options": {
                        "temperature": 0,
                        "num_predict": 512,
                        "num_ctx": 4096,
                        "num_thread": self.num_thread,
                        "num_gpu": 0,
                    },
                },
            )
            response.raise_for_status()
            value = response.json()
        self.last_raw = value.get("message", {}).get("content", "")
        self.last_finish = value.get("done_reason")
        self.last_model = value.get("model")
        self.last_metrics = {
            key: value.get(key, 0)
            for key in (
                "prompt_eval_count",
                "eval_count",
                "load_duration",
                "eval_duration",
                "total_duration",
            )
        }
        if not value.get("done") or value.get("done_reason") == "length":
            raise ValueError("incomplete generation")
        if self.last_metrics["prompt_eval_count"] > 3072:
            raise ValueError("rendered model input exceeds 3072 tokens")
        return validate_transition(
            strict_json(value.get("message", {}).get("content", ""))
        )
