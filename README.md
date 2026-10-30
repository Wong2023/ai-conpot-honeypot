# Conpot

![Test Status](https://github.com/mushorg/conpot/workflows/Code%20tests/badge.svg)
[![Docs](https://readthedocs.org/projects/conpot/badge/?version=latest)](https://conpot.readthedocs.io/en/latest/)
[![Coverage Status](https://coveralls.io/repos/github/mushorg/conpot/badge.svg?branch=main)](https://coveralls.io/github/mushorg/conpot?branch=main)

## About

Conpot is an ICS honeypot with the goal to collect intelligence about the motives and methods of adversaries targeting industrial control systems.

## Documentation

The documentation can be found [here](https://conpot.readthedocs.io/). If you are just checking out conpot, we suggest that you go for [quick install](https://conpot.readthedocs.io/en/latest/installation/quick_install.html). 

If you want to tinker around and write your own template, change ports etc., use a [host install](https://conpot.readthedocs.io/en/latest/installation/install.html). From a git checkout, dependencies are managed with [uv](https://docs.astral.sh/uv/) (`uv sync --group dev`); details are in that guide.

The FAQ is [here](https://conpot.readthedocs.io/en/latest/faq.html).

## AI-Driven Industrial Physics (this fork)

This separate release ports the enhanced honeypot to Conpot **1.0.0** and
Python **3.14**. The hosted OpenAI setup and its current acceptance status are
documented in [migration/API_MODEL.md](migration/API_MODEL.md). Original Conpot
remains stock upstream. The existing 0.6 branch and local-model research are
separate; this release does not replace or merge into `main`.

### Quickstart with the packaged local model

Install Docker Engine with Compose 2.24 or newer, or Docker Desktop using its
Linux engine. Download and extract this repository, then run one command from
the project folder:

```powershell
# Windows PowerShell
powershell -ExecutionPolicy Bypass -File .\start-local.ps1
```

```sh
# Linux / macOS
sh ./start-local.sh
```

The script builds this checkout's AI honeypot and downloads Ollama, the
teammate's fine-tuned [S7 honeypot model](https://huggingface.co/AckerHHHH/siemens-s7-honeypot-llama3B-v2),
and the other required images. It imports the model, waits for initialization,
then starts AiConpot, Original Conpot, Elasticsearch, Logstash, and Kibana 8.17.0.
Bootstrap jobs install the data mappings and all three version-controlled
dashboards automatically. No host Python, Ollama installation, API key,
Hugging Face token, or Docker Hub account is required.

The first run needs Internet access and downloads about 2 GB of model weights
in addition to Docker images and build dependencies. Allocate memory for the
model as well as both honeypots and ELK. The default setup works on CPUs;
generation speed depends on the machine and must be measured. Run the same
script again to reuse the downloaded model and persistent application data.
It leaves any existing `.env` file intact and overrides AI settings only in
the local deployment. See [OLLAMA.md](OLLAMA.md) for model provenance,
startup options, and troubleshooting.

Open [Kibana](http://localhost:5601) and select Dashboards:

- **AiConpot - SOC Operations**: the modified AI honeypot's logs and telemetry.
- **Original Conpot - SOC Operations**: the pinned original honeypot's logs.
- **Original Conpot vs AiConpot - Benchmark**: controlled paired measurements.

The layouts, panels, searches, and data views reproduce the packaged dashboards.
A new installation starts with its own telemetry, not this machine's historical
events. Both applications use Conpot **v1.0.0**, pinned to upstream commit
`c9245e6cb0fe7166298068dc983f273ad282f0de`, on Python 3.14. Original Conpot
installs that release's unmodified source; AiConpot keeps its shared plant
physics, background AI, HMI and logging extensions. The upstream release still
self-reports version `0.6.0`, so image framework labels and the pinned source
revision identify the Original build. See the [migration record](migration/README.md)
for validation status, existing-deployment cutover and rollback instructions.
Model replacement and fine-tuning remain separate work.

The benchmark dashboard is initially empty; generate real measurements using:

```sh
docker compose -f docker-compose.yml -f docker-compose.local.yml run --rm --build benchmark --requests 100 --concurrency 2
```

That job needs no host Python and does not sample Docker resource usage. See
[BENCHMARKING.md](BENCHMARKING.md) for controlled trials and host resource sampling.
Historical 0.6 results retain their framework labels; select a single release
and experiment when comparing measurements. Unsupported HMI comparison scores
show **Not evaluated** until corresponding evidence exists.

The [AI HMI](http://localhost:8080) is at port 8080. AI Modbus/S7 ports are 5020/102;
Original Modbus/S7 ports are 5021/1102 (its stock HTTP decoy is on 8081).
Watch activity and stop the local stack with:

```sh
docker compose -f docker-compose.yml -f docker-compose.local.yml logs -f aiconpot ollama model-init
docker compose -f docker-compose.yml -f docker-compose.local.yml down
```

Stopping preserves model volumes and host-mounted logs. Completed bootstrap
jobs exiting with code 0 is normal. For just AiConpot and its local model, use
`sh ./start-local.sh --honeypot-only` or add `-HoneypotOnly` to the PowerShell
command. This omits Original Conpot and ELK on a fresh deployment. See
[ELK_GUIDE.md](ELK_GUIDE.md) for monitoring verification and troubleshooting.

### Hosted AI or deterministic physics only

The original base deployment remains available:

```sh
docker compose up -d --build
```

Without an API configuration in `.env`, it runs local Python physics and
cached protocol responses without LLM generation. For hosted AI, run
`python setup_honeypot.py` or create `.env` with the provider settings before
startup. After changing `.env`, recreate `aiconpot`; a restart does not reload
environment variables. If switching from the local deployment, first stop it
with the two-file `down` command above, then start the base deployment.
Secrets and runtime logs are excluded from Git and Docker build contexts.
To run only the two honeypots in base mode, use
`docker compose up -d --build aiconpot conpot-original`.

### How AI fits into the simulation

This fork extends the Modbus honeypot with an AI-driven physical process
simulation of an industrial boiler (temperature, steam pressure, water level
and two pumps).

- `conpot/protocols/modbus/ai_honeypot.py` is the simulation engine. A background
  thread advances the physics every 2 seconds using local math (no tokens).
  Qualifying attacker reads can trigger a background model request, normally
  subject to a 15-second cooldown. Writes invalidate that cooldown; session
  summaries are separate requests. Modbus/S7 replies use the shared cached
  state without waiting for generation. Python bounds AI sensor adjustments
  and continues the deterministic simulation if inference fails.
- Plant state is persisted to `/data/factory_state.json` (override with the
  `STATE_FILE_PATH` environment variable).
  Physics measures elapsed time independently of file saves. After restart,
  it resumes the saved readings without simulating the downtime.
  `sensor_history` records a reading every 6 seconds and keeps the latest
  90 seconds (up to 16 readings), separately from the last 15 command/AI events.
  AI receives both histories and reviews the current snapshot without applying
  the same elapsed physics time again.
- An HMI-style live dashboard is served on container port `9999`
  (mapped to `http://localhost:8080` by `docker-compose.yml`).
- Local startup serves `s7-honeypot-v2` through Ollama at
  `http://ollama:11434/v1` inside Docker; no Ollama host port is published.
  Downloaded model files and imported weights persist in named volumes.
- In base mode, `OPENAI_API_KEY`, `AI_MODEL`, and optional `AI_BASE_URL` select
  the provider (via the wizard or a hand-written gitignored `.env` file).
  `AI_MODEL` defaults to `gpt-4o-mini` when unset. The packaged GGUF is
  described by its author as fine-tuned; deployment does not retrain it or
  establish its answer quality.
