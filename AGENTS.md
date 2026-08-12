# AGENTS.md — persistent session memory for this repo

Read this file first at the start of every session. It is the agent's
long-term memory: the model has no memory between sessions, so everything
important is written down here. Update the "Session log" section after work.

## Project

- Fork of `mushorg/conpot` (ICS honeypot) extended with an AI-driven
  physical process simulation of an industrial boiler.
- Remote: https://github.com/Wong2023/ai-conpot-honeypot (origin)
- Local path: `C:\Users\arsen\conpot`, Windows host, PowerShell.
- Authoring language: all code comments, prompts and docs in English.

## Architecture (what this fork adds)

- `conpot/protocols/modbus/ai_honeypot.py` — simulation engine.
  - Background thread advances boiler physics every 2 s with local math
    (zero OpenAI tokens), so the plant stays alive with no attacker.
  - OpenAI is called at most once per `AI_COOLDOWN = 15 s`, only when an
    attacker polls, always in a background thread; Modbus replies are
    served from cached state in ms (realistic PLC timing).
  - `AI_IN_FLIGHT` flag + marking `last_ai_update` at attempt time prevents
    API request storms during outages.
  - State persisted to `/data/factory_state.json` (override with
    `STATE_FILE_PATH`). Model via `AI_MODEL` env var, falls back to
    `gpt-4o-mini` when empty/unset.
- `conpot/protocols/modbus/slave.py` — HMI dashboard (gauges, alarm bar) on
  container port 9999; FC4 returns full requested quantity; FC1 packs coil
  bits per spec; FC5 maps coil address N to pump N+1.
- `conpot/protocols/modbus/slave_db.py` — routes Modbus unit ids 0–247 so
  template slaves stay reachable (pump write attack path).
- `docker-compose.yml` mounts these 3 files over the installed package for
  fast iteration and `./data` to `/data`; passes `OPENAI_API_KEY` and
  `AI_MODEL` from `.env`; proxies are blanked in the container.

## Plant register map (Modbus, host port 5020, unit id 1)

- Input registers: 30001 temperature degC, 30002 steam pressure bar
  (P = T * 0.04), 30003 water level %.
- Coils: 1 = cooling pump (cools when ON), 2 = water feed pump.
- Physics clamp: temp 25–95, level 0–100; evaporation above 60 degC.

## Tooling scripts (repo root)

- `setup_honeypot.py` — first-run wizard: asks for OpenAI API key (hidden
  input), model choice (gpt-4o-mini / gpt-4.1-nano / gpt-4.1-mini / gpt-4o /
  custom), verifies the key with one tiny `max_tokens=1` request, then writes
  `.env` (`OPENAI_API_KEY=...`, `AI_MODEL=...`). Flags: `--output`,
  `--no-verify`. `.env` is gitignored — never commit it (real sk-proj key).
  - Windows gotcha fixed 2026-08-12: `getpass` reads the console via msvcrt
    and hangs forever when stdin is piped; `ask_secret()` now uses plain
    `input()` when `sys.stdin.isatty()` is False.
  - `_wizard_input.txt` (`sk-test12345` + `2`) is the regression-test input
    for piped mode: `Get-Content _wizard_input.txt | python setup_honeypot.py
    --output .env.wizard_test --no-verify`.
- `test_modbus.py` — end-to-end self-test from the host against the running
  container: reads 30001–30003 (FC4), writes cooling pump coil (FC5), reads
  coils back (FC1). Override target with `CONPOT_HOST` (use `conpot` inside
  the Docker network). Uses pymodbus 3.14 — kwarg is `device_id=`, not
  `slave=` (older pymodbus).

## Environment facts

- Host Python 3.13.7 with `openai`, `httpx`, `pymodbus 3.14.0` installed.
- Docker container: `conpot-conpot-1`, `restart: always`.
- Ports: 5020 Modbus, 8080->9999 HMI dashboard, 102 S7, 161 SNMP,
  47808 BACnet, 623 IPMI, 21 FTP, 69 TFTP, 44818 EN/IP.

## How to run

    python setup_honeypot.py   # once: creates .env
    docker compose up -d       # build + start (recreate to apply new .env)
    python test_modbus.py      # self-test; also triggers the AI path
    docker compose logs -f     # attacker activity + [AI FACTORY MONITOR]
    http://localhost:8080      # HMI dashboard

Raw HEX instead of the test script also works (standard Modbus/TCP on
5020), e.g. read 30001–30003: MBAP `00 01 00 00 00 06 01` + PDU
`04 75 31 00 03`. The script exists to avoid hand-crafting frames and to
exercise FC4/FC5/FC1 plus the AI reaction in one shot.

## Session log

### 2026-08-09 (session before, reconstructed from git)
- Commit `ec404fa`: non-blocking AI refresh, HMI dashboard, Modbus FC fixes.
- Commits `bd1c45b`, `387fbba`: test_modbus.py localhost/CONPOT_HOST and
  pymodbus 3.14 `device_id=` fixes. test_modbus.py is DONE and verified.

### 2026-08-12
- Branch topology: local `main` and `Api_key_integration` existed and were
  identical (both at 387fbba, same as origin/main); only main was on GitHub.
- Restored context; found the interruption point: wizard testing with piped
  stdin hung because getpass blocks on the Windows console. Fixed
  `ask_secret()` in setup_honeypot.py (isatty check).
- Verified wizard end-to-end: piped mode writes key+model; real run
  regenerated `.env` (key unchanged) adding `AI_MODEL=gpt-4o-mini` after a
  successful live OpenAI verification request.
- Verified test_modbus.py against the live container: T=95, P=4, L=0;
  coil write/read OK.
- Diagnosed a user-reported failure: test_modbus.py right after
  `docker compose up -d` gets "Connection unexpectedly closed" — startup
  race. Docker publishes port 5020 immediately, but conpot's Modbus server
  binds ~20-30 s later (EN/IP cpppo init delays it; see timestamps in
  `docker compose logs`). Not a bug: wait ~30 s and retry.
- Diagnosed 401 "Incorrect API key" (sk-dc9d...2d8d) in container logs: the
  RUNNING container keeps the env vars it was CREATED with; the .env on disk
  already had a valid key. Lesson: after every .env change the container must
  be RECREATED (`docker compose up -d` auto-detects, or
  `docker compose up -d --force-recreate`). Plain `docker compose restart`
  does NOT reload env vars. Verify with:
  `docker exec conpot-conpot-1 printenv OPENAI_API_KEY`.
- Committed as aceda9c on `Api_key_integration`, pushed the branch, then
  fast-forwarded `main` and pushed it too; both branches now identical on
  GitHub. `data/factory_state.json` runtime drift intentionally uncommitted.
- User picked `gpt-4o` via the interactive wizard (wizard key verification
  passed live). Recreated the container and verified the whole chain:
  test_modbus.py OK, [HACKER ACTION] logged, no 401, and a real
  `[AI FACTORY MONITOR]` engineer comment from gpt-4o appeared in logs.
- ROOT CAUSE of the recurring 401s finally found and fixed: a stale Windows
  USER environment variable `OPENAI_API_KEY=sk-dc9d...2d8d` (invalid key) was
  set on the host. Docker Compose variable substitution precedence is
  shell env > .env file, so `OPENAI_API_KEY=${OPENAI_API_KEY}` in compose
  silently took the Windows var — every user recreate re-poisoned the
  container while .env stayed correct. Two-part fix: (1) deleted the stale
  var via `[Environment]::SetEnvironmentVariable('OPENAI_API_KEY',$null,'User')`
  (already-open terminals keep their in-memory copy — new terminals are clean);
  (2) docker-compose.yml now uses `env_file: .env` instead of `${VAR}`
  interpolation, so the file is authoritative and shell env can no longer
  override it. Verified: container has the sk-proj key, test_modbus.py OK,
  AI comment appears, zero 401s.

## Possible next steps
- Commit the wizard + AI_MODEL changes (ask user first).
- `docker compose up -d` recreate to inject AI_MODEL explicitly.
- Decide whether to keep `_wizard_input.txt` as a permanent test fixture.
