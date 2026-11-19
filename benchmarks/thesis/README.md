# Conpot 0.6 thesis benchmark kit

Use this kit to evaluate the existing Original Conpot 0.6 and AI Conpot 0.6 deployments. It reuses the repository's `benchmark_conpot.py` and adds functional, command-effect, telemetry and stability scenarios. Python 3.10+ is sufficient for this standalone kit; the full application has its own requirements. No pip packages are needed for the kit.

## Continue on another PC

For a new checkout:

```console
git clone --branch CONPOT-0.6-AI https://github.com/Wong2023/ai-conpot-honeypot.git
cd ai-conpot-honeypot
```

For an existing checkout, preserve any uncommitted work, then:

```console
git fetch origin
git switch CONPOT-0.6-AI
git pull --ff-only origin CONPOT-0.6-AI
```

Configure and start the 0.6 services using the main [README](../../README.md) and [local model instructions](../../OLLAMA.md). Git does not transfer your local `.env`, model weights, Docker containers or collected runtime data. The benchmark script does not start services or change model configuration.

From the repository root:

```console
python benchmarks/thesis/thesis_benchmark.py --repo . --plan
python benchmarks/thesis/thesis_benchmark.py --repo . --suite smoke
```

Use `python3` if that is your Python command. The default endpoints are localhost: AI Modbus 5020, Original Modbus 5021; S7 102/1102; HTTP 8080/8081. Confirm them with `docker ps` and override the CLI arguments if needed. The source guard requires Conpot 0.6; verify both running container versions separately before using results in the thesis.

After the smoke checks pass, run a small pilot:

```console
python benchmarks/thesis/thesis_benchmark.py --repo . --suite performance --clients 1 --requests 100 --rounds 1 --no-resource-sampling
```

This pilot checks that measurement works. Use repeated trials and the study controls in the [full guide](THESIS_BENCHMARK_GUIDE.md) for thesis comparisons. The pilot above deliberately does not measure container resource usage.

## Test suites

| Suite | Purpose |
| --- | --- |
| `smoke` | Modbus responses, S7 negotiation, HTTP, shared-state consistency, invalid-function rejection and recovery |
| `performance` | Paired protocol response times, success rates and throughput at chosen client counts |
| `behaviour --allow-writes` | AI cooling-coil changes, readback and temperature direction; attempts to restore the original coil |
| `telemetry` | Unique AI invalid-function requests matched in the journal and Elasticsearch |
| `soak` | Paced, alternating Modbus probes over a specified duration |

Results are written under `benchmarks/thesis/benchmark-runs/`, which is Git-ignored. Each run has its own directory. Keep the raw files with your experiment records; results are not automatically imported into Kibana.

## Software validation and live-test status

From the repository root, run the offline tests in PowerShell:

```powershell
$env:CONPOT_BENCHMARK_REPO = (Get-Location).Path
python -m unittest discover -s benchmarks/thesis -p test_thesis_benchmark.py -v
```

On Linux/macOS:

```sh
CONPOT_BENCHMARK_REPO="$PWD" python3 -m unittest discover -s benchmarks/thesis -p test_thesis_benchmark.py -v
```

The offline checks validate the runner, not the honeypots. Live attempts on 19 November 2026 were blocked by socket permissions in the assistant session, although Docker Desktop showed both containers running. No valid live benchmark result is included. See [VALIDATION.md](VALIDATION.md) for the evidence and limitations.

Read the [full guide](THESIS_BENCHMARK_GUIDE.md) before command-write tests or final experiments. Compare AI enabled and disabled under controlled configurations before attributing a benefit to the LLM. A fast cached protocol reply is not an inference-latency measurement.
