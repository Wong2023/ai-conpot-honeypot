"""Replaceable model adapters and the frozen boiler transition contract."""

import json
import copy
import os
import threading
from pathlib import Path

import httpx

from conpot.core.plant_simulation import BOUNDS, PUMPS, SENSORS, number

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


def messages_for(request):
    return [
        {"role": "system", "content": SYSTEM_PROMPT},
        {
            "role": "user",
            "content": json.dumps(request, separators=(",", ":"), allow_nan=False),
        },
    ]


def prepare_request(request, counter=None):
    """Fit whole events, never silently truncate the context at the provider.

    For the pinned byte-level Llama tokenizer each content token represents at
    least one UTF-8 byte; 64 tokens safely cover its two-message special-token
    template. The comparison uses the exact pinned tokenizer instead.
    """
    request = copy.deepcopy(request)
    counter = counter or (
        lambda messages: sum(len(m["content"].encode("utf-8")) for m in messages) + 64
    )
    while counter(messages_for(request)) > 3072:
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


class OpenAIBackend:
    name = "openai"

    def __init__(self, client, model="gpt-4o-mini", budget=None, token_counter=None):
        self.client, self.model, self.budget = client, model, budget
        self.last_metrics = {}
        self.last_raw = None
        self.token_counter = token_counter

    def prepare(self, request):
        return prepare_request(request, self.token_counter)

    def advance(self, request):
        if self.client is None:
            raise RuntimeError("AI client unavailable")
        messages = messages_for(request)
        if self.budget:
            self.budget.consume()
        response = self.client.with_options(max_retries=0).chat.completions.create(
            model=self.model,
            messages=messages,
            temperature=0,
            max_tokens=512,
            response_format={"type": "json_object"},
        )
        self.last_raw = response.choices[0].message.content
        usage = response.usage
        self.last_metrics = {
            key: getattr(usage, key, 0)
            for key in ("prompt_tokens", "completion_tokens", "total_tokens")
        }
        if response.choices[0].finish_reason != "stop":
            raise ValueError("incomplete generation")
        usage = response.usage
        self.last_metrics = {
            key: getattr(usage, key, 0)
            for key in ("prompt_tokens", "completion_tokens", "total_tokens")
        }
        return validate_transition(
            strict_json(response.choices[0].message.content or "")
        )


class OllamaBackend:
    name = "ollama"

    def __init__(
        self,
        url="http://ollama:11434",
        model="s7-honeypot-v2",
        timeout=30,
        token_counter=None,
    ):
        self.url, self.model, self.timeout = url.rstrip("/"), model, timeout
        self.token_counter = token_counter
        self.last_metrics = {}
        self.last_raw = None

    def prepare(self, request):
        return prepare_request(request, self.token_counter)

    def advance(self, request):
        messages = messages_for(request)
        if self.token_counter and self.token_counter(messages) > 3072:
            raise ValueError("rendered model input exceeds 3072 tokens")
        with httpx.Client(trust_env=False, timeout=self.timeout) as client:
            response = client.post(
                self.url + "/api/chat",
                json={
                    "model": self.model,
                    "messages": messages,
                    "stream": False,
                    "format": "json",
                    "keep_alive": -1,
                    "options": {
                        "temperature": 0,
                        "num_predict": 512,
                        "num_ctx": 4096,
                        "num_thread": 16,
                        "num_gpu": 0,
                    },
                },
            )
            response.raise_for_status()
            value = response.json()
        self.last_raw = value.get("message", {}).get("content", "")
        if not value.get("done") or value.get("done_reason") == "length":
            raise ValueError("incomplete generation")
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
        if self.last_metrics["prompt_eval_count"] > 3072:
            raise ValueError("rendered model input exceeds 3072 tokens")
        return validate_transition(
            strict_json(value.get("message", {}).get("content", ""))
        )
