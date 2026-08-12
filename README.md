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

    python setup_honeypot.py    # wizard: asks for your OpenAI API key and model
    docker compose up -d        # builds and starts the honeypot
    python test_modbus.py       # optional: end-to-end Modbus self-test

Then open http://localhost:8080 for the HMI dashboard and watch
`docker compose logs -f` for attacker activity and AI comments.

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
- An HMI-style live dashboard is served on container port `9999`
  (mapped to `http://localhost:8080` by `docker-compose.yml`).
- `OPENAI_API_KEY` must be set (via the wizard or a hand-written `.env` file,
  which is gitignored). `AI_MODEL` is optional and defaults to `gpt-4o-mini`.
