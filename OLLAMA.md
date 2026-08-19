# Running the AI honeypot on a local model (Ollama)

The honeypot talks to the AI through the standard OpenAI client library. Any
server that speaks the OpenAI API can replace OpenAI itself - the code in
`conpot/protocols/modbus/ai_honeypot.py` reads an optional `AI_BASE_URL`
from the environment. **Nothing changes if you don't set it**: with no
`AI_BASE_URL` the honeypot behaves exactly as before (api.openai.com,
`OPENAI_API_KEY`, `AI_MODEL` from `.env`).

## 1. Install Ollama and pull a model (host machine)

```powershell
# https://ollama.com/download/windows - then:
ollama pull llama3.2:3b
ollama serve            # usually already runs as a background service
```

Ollama exposes an OpenAI-compatible endpoint at `http://localhost:11434/v1`.

## 2. Point the honeypot at it

Edit `.env` (the wizard only knows OpenAI models, so do this by hand):

```ini
OPENAI_API_KEY=ollama            # any non-empty string; Ollama ignores it
AI_MODEL=llama3.2:3b             # the name from `ollama list`
AI_BASE_URL=http://host.docker.internal:11434/v1
```

`host.docker.internal` is how the Docker container reaches Ollama running on
the Windows host. If you run the simulation outside Docker, use
`http://localhost:11434/v1` instead.

## 3. Recreate the container

```powershell
docker compose up -d --force-recreate
```

A plain `docker compose restart` does NOT reload `.env` - always recreate.

## Notes

- **Latency is fine.** Modbus/S7 replies are always served from the cached
  state in milliseconds; the local model only refreshes the cache in the
  background, at most once per `AI_COOLDOWN` (15 s). Even a slow CPU-only
  model is invisible to the attacker except that the "AI jitter" arrives a
  few seconds later.
- **JSON mode.** The engine requests a strict JSON object. Small local
  models occasionally return malformed JSON; the honeypot catches that, logs
  `[!] AI physics error`, and the local physics loop keeps the plant alive.
- **Fine-tuned models.** After fine-tuning (e.g. with Unsloth in Colab),
  export to GGUF, import with `ollama create my-boiler-model -f Modelfile`,
  and set `AI_MODEL=my-boiler-model`.
- **vLLM / llama.cpp** work the same way - point `AI_BASE_URL` at their
  OpenAI-compatible endpoint.
