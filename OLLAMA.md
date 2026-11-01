# Running the AI honeypot with its local model

For the current AI-owned process engine, shared override/control map and capped
API/Llama comparison, see [migration/AI_PROCESS.md](migration/AI_PROCESS.md).
Original is opt-in during development; default local startup omits it. Use
`-WithOriginal` or `--with-original` only when explicitly wanted.

The recommended local deployment runs Ollama beside AiConpot in Docker.
Ollama loads the published fine-tuned GGUF. The plant transition adapter uses
its native chat API; existing OpenAI-compatible configuration remains available
for session summaries. Protocol reads use the published measurement snapshot.

## Start everything with one command

Prerequisites are Docker Engine / Docker Desktop using Linux containers,
Compose 2.24 or newer, and Internet access for the first installation.
Download and extract the repository, open its folder, then run:

```powershell
# Windows PowerShell
powershell -ExecutionPolicy Bypass -File .\start-local.ps1
```

```sh
# Linux / macOS
sh ./start-local.sh
```

No host Ollama or Python installation is needed. The public model requires no
Hugging Face token, and the locally built honeypot requires no Docker Hub
account. The scripts use `docker-compose.yml` plus
`docker-compose.local.yml`. They build images, start Ollama, download and
verify the model, import and warm it, and wait for the services and dashboard
bootstrap jobs. AiConpot starts after model initialization succeeds.

The default starts AiConpot, Elasticsearch, Logstash, Kibana and bootstrap jobs.
Original is started only with the explicit option. Open:

- [AiConpot HMI](http://localhost:8080).
- [Kibana dashboards](http://localhost:5601).
- Modbus clients: `localhost:5020` (AI), `localhost:5021` (Original).
- S7 clients: `localhost:102` (AI), `localhost:1102` (Original).

These are default addresses; existing port settings in `.env` still apply.
Management web interfaces remain bound to localhost by default. On a remote
VM, view them through an SSH tunnel or VPN.

The first run downloads about 2 GB of model weights plus Docker images and
build dependencies. Allow enough disk space for the download cache and the
imported model, and enough RAM for inference plus the selected services.
The default deployment uses CPU-compatible settings without GPU setup.
Local networking removes the external inference round trip; actual generation
speed still depends on hardware, model load time, and prompt size.

### Startup options

| Purpose | PowerShell option | Shell option |
| --- | --- | --- |
| Start AiConpot and its local model without Original/ELK | `-HoneypotOnly` | `--honeypot-only` |
| Reuse existing application images | `-NoBuild` | `--no-build` |
| Change the readiness wait, in seconds (default 1800) | `-WaitTimeout 3600` | `--timeout 3600` |

For example:

```powershell
powershell -ExecutionPolicy Bypass -File .\start-local.ps1 -HoneypotOnly
```

```sh
sh ./start-local.sh --honeypot-only
```

On a fresh deployment this starts only AiConpot and its required model/data
initializers. It does not stop Original Conpot or ELK services that are already
running; stop the full stack first if switching to this mode. `--no-build`
requires images from a previous successful build. Use `--no-build` (PowerShell
`-NoBuild`) for an offline restart with cached images; initial builds and any
missing images still require Internet access.

## Model and configuration

The packaged model is the author's Llama 3.2 3B Instruct GGUF in
`Q4_K_M` quantization from
[AckerHHHH/siemens-s7-honeypot-llama3B-v2](https://huggingface.co/AckerHHHH/siemens-s7-honeypot-llama3B-v2).
The model card describes Unsloth fine-tuning. This deployment imports the
published GGUF; it does not retrain the model or establish the correctness of
its conversion or its answer quality.

For repeatable installations, model initialization pins:

- Repository revision: `0ba41ff8b024d4ac475694e8955f99b212acd4a7`.
- Weight file: `Llama-3.2-3B-Instruct.Q4_K_M.gguf`.
- Size: `2,019,377,472` bytes.
- SHA-256: `aa7aabffb32db8ebd1ab40c9455361010885148d7dbf12708e0aa818149d250b`.
- Ollama model alias: `s7-honeypot-v2`.

The initializer downloads the source `Modelfile` from the same revision,
preserves its prompt template and generation parameters, and applies a local
context window of 4096 tokens. Set `LOCAL_MODEL_CONTEXT` before startup to
adjust that window; a larger value can increase memory use. The Ollama runtime
keeps the model loaded and processes one generation at a time. A short warmup
loads the model before initialization finishes; startup readiness does not
measure answer quality.

The local Compose override gives AiConpot these values:

```dotenv
AI_MODEL=s7-honeypot-v2
AI_BASE_URL=http://ollama:11434/v1
OPENAI_API_KEY=local-model-no-auth
```

`ollama` is the Docker service name, so Conpot connects within Docker rather
than through the host. The token is a placeholder for the API client; no
external model provider is called. Ollama publishes no host port in this
deployment. Existing `.env` provider settings are preserved on disk and
overridden only for AiConpot in local mode.

## Restart, inspect, and stop

Run the same startup script again to reuse downloaded weights and imported
models. The `local_model_downloads` and `ollama_data` named volumes retain
the verified source files and Ollama storage respectively. Plant state and
events remain in the existing host-mounted `data` directory. The scripts do
not erase these stores.

Use both Compose files for local deployment commands:

```sh
# Check services and completed one-shot initializers.
docker compose -f docker-compose.yml -f docker-compose.local.yml ps -a

# Follow model download/import and inference logs.
docker compose -f docker-compose.yml -f docker-compose.local.yml logs -f model-init ollama aiconpot

# List the imported model inside Ollama.
docker compose -f docker-compose.yml -f docker-compose.local.yml exec ollama ollama list

# Stop the full local stack, preserving volumes and logs.
docker compose -f docker-compose.yml -f docker-compose.local.yml down
```

An initializer exiting with status 0 is expected. A model download, hash check,
or import failure prevents AiConpot from starting with an incomplete model.
Check `model-init` logs, resolve network/disk/runtime errors, and rerun the
startup script. Completed verified downloads are reused. If readiness times
out on a slow first installation, inspect the logs before increasing the
wait limit. Check for host port conflicts if a container cannot start.

To generate controlled paired benchmark traffic with the local model:

```sh
docker compose -f docker-compose.yml -f docker-compose.local.yml run --rm --build benchmark --requests 100 --concurrency 2
```

This creates test events; ordinary startup does not run the benchmark. See
[BENCHMARKING.md](BENCHMARKING.md) for the comparison's scope and resource
measurements. Verify real model behavior separately using protocol requests
and the AI telemetry/session-summary events, including error and fallback
outcomes.

## Deployment verification

The offline installer and startup-wrapper tests run in CI without downloading
weights or calling a model. Developers can run them with:

```sh
python -m unittest -v test_local_model_startup test_elk_ai_delta_normalization
```

The delta-normalization checks execute the production Logstash Ruby filter;
they use Ruby in CI and can use the running Logstash container's JRuby locally.
Normal startup requires neither host Ruby nor host Python.

The October 22, 2026 validation used Docker Desktop's Linux/amd64 engine and
CPU inference. It covered both startup scripts, a clean model download/import,
the application's actual sensor-JSON and SOC-summary prompts, Modbus/S7 shared
state, all 44 dashboard saved objects, and ingestion into the three isolated
SOC/telemetry streams. Cached model startup also succeeded from an internal
Docker network with no Internet route. A forced initializer failure prevented
the AI honeypot from starting. GPU execution and model-answer accuracy were
not evaluated by these deployment checks.

## AI behavior and fallbacks

Python advances the boiler physics independently of inference. Qualifying
Modbus/S7 reads can trigger a background sensor-adjustment request, normally
subject to a 15-second cooldown. Writes invalidate that cooldown, and
session-close summaries use separate requests. Protocol handlers reply from
the shared cached state without waiting for the model.

Sensor requests use JSON mode and Python validates/bounds the proposed
adjustments. A model can still produce invalid output or exceed a timeout;
the honeypot logs inference errors and continues its deterministic physics.
Successful startup and a downloaded model are not evidence that every sensor
or summary response is useful. Evaluate inference latency, failures, and answer
quality for thesis claims.

## Use a hosted or separately managed model instead

Stop the local stack with the two-file `down` command above. Configure `.env`
for the provider, then start only the base Compose deployment:

```sh
docker compose up -d --build
```

Without an API configuration, the base deployment runs deterministic physics
without LLM generation. For hosted AI, use `python setup_honeypot.py` or edit
the provider settings in `.env`. A changed environment requires container
recreation; `docker compose restart` does not reload it.

A separately managed OpenAI-compatible server can also be used with
`AI_MODEL`, `AI_BASE_URL`, and `OPENAI_API_KEY`. For example, if Ollama is
already installed on the Docker host and the model has been imported there:

```dotenv
AI_MODEL=my-imported-model
AI_BASE_URL=http://host.docker.internal:11434/v1
OPENAI_API_KEY=ollama
```

The host's Ollama listener must accept connections from Docker. When running
Conpot outside Docker on the same machine as Ollama, use
`http://localhost:11434/v1` instead. vLLM or llama.cpp servers can be used if
their endpoint supports the chat-completion and JSON behavior expected by
the application; deploy the actual fine-tuned artifact rather than assuming
an uploaded model repository is already a running API.
