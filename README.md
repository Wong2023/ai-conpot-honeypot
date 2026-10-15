# Conpot

![Test Status](https://github.com/mushorg/conpot/workflows/Code%20tests/badge.svg)
[![Docs](https://readthedocs.org/projects/conpot/badge/?version=latest)](https://conpot.readthedocs.io/en/latest/)
[![Coverage Status](https://coveralls.io/repos/github/mushorg/conpot/badge.svg?branch=main)](https://coveralls.io/github/mushorg/conpot?branch=main)
[![Docker Build Status](https://img.shields.io/docker/build/honeynet/conpot.svg)](https://hub.docker.com/r/honeynet/conpot)

## About

Conpot is an ICS honeypot with the goal to collect intelligence about the motives and methods of adversaries targeting industrial control systems.

## Documentation

The documentation can be found [here](https://conpot.readthedocs.io/). If you are just checking out conpot, we suggest that you go for [quick install](https://conpot.readthedocs.io/en/latest/installation/quick_install.html). 

If you want to tinker around and write your own template, change ports etc., use a [host install](https://conpot.readthedocs.io/en/latest/installation/install.html). From a git checkout, dependencies are managed with [uv](https://docs.astral.sh/uv/) (`uv sync --group dev`); details are in that guide.

The FAQ is [here](https://conpot.readthedocs.io/en/latest/faq.html).

## AI-Driven Industrial Physics (this fork)

### Quickstart

    docker compose up -d --build

Requires Docker Engine / Docker Desktop with Compose 2.24 or newer, Internet
access for the first build, and about 4 GB of RAM available to Docker. This
builds this checkout's AI honeypot and the Original Conpot baseline pinned to
upstream commit `32fc03bbdbbcbbb685c8d7e086210e0ecdcd7044`, then starts both
with Elasticsearch, Logstash, and Kibana 8.17.0. Bootstrap jobs install the
data mappings and all three version-controlled dashboards automatically.

Open http://localhost:5601 and select Dashboards:

- **AiConpot - SOC Operations**: the modified AI honeypot's logs and telemetry.
- **Original Conpot - SOC Operations**: the pinned original honeypot's logs.
- **Original Conpot vs AiConpot - Benchmark**: controlled paired measurements.

The layouts, panels, searches, and data views reproduce the packaged dashboards.
A new installation starts with its own telemetry, not this machine's historical
events. The benchmark dashboard is initially empty; generate real measurements
using `docker compose run --rm --build benchmark --requests 100 --concurrency 2`.
That job needs no host Python and does not sample Docker resource usage. See
[BENCHMARKING.md](BENCHMARKING.md) for controlled trials and host resource sampling.

The AI HMI is at http://localhost:8080. AI Modbus/S7 ports are 5020/102;
Original Modbus/S7 ports are 5021/1102 (its stock HTTP decoy is on 8081).
Watch `docker compose logs -f aiconpot conpot-original` for activity. Startup
can take several minutes. The completed bootstrap jobs exiting with code 0
is normal. See [ELK_GUIDE.md](ELK_GUIDE.md) for verification and troubleshooting.

An API key is optional: without `.env`, the modified honeypot runs its local
physics and cached protocol responses. For LLM replies, run
`python setup_honeypot.py` or create `.env` with the provider settings before
startup; after changing it, recreate `aiconpot`. Secrets and runtime logs are
excluded from Git and Docker build contexts. To run only the honeypots, use
`docker compose up -d --build aiconpot conpot-original`.

This fork extends the Modbus honeypot with an AI-driven physical process
simulation of an industrial boiler (temperature, steam pressure, water level
and two pumps).

- `conpot/protocols/modbus/ai_honeypot.py` — simulation engine. A background
  thread advances the physics every 2 seconds using local math (no tokens).
  OpenAI (`gpt-4o-mini`) is called at most once every 15 seconds, only while an
  attacker is actively polling, and always in the background — Modbus responses
  are served from the cached state in milliseconds, keeping timing realistic.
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
- `OPENAI_API_KEY` enables hosted AI (via the wizard or a hand-written `.env`
  file, which is gitignored). `AI_MODEL` defaults to `gpt-4o-mini`.
