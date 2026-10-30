"""One bounded inference against the existing model, using disposable plant state.

Run in the frozen AiConpot runtime image on the private migration network. The
Ollama test service mounts the existing model volume read-only; no pull/import
or model-setting change is performed. Model quality is deliberately unscored.
"""

from datetime import datetime, timezone
import json
import os
from pathlib import Path
import platform
import statistics
import tempfile
import time
import threading
import urllib.request
import uuid


def get_json(url):
    with urllib.request.urlopen(url, timeout=10) as response:
        return json.load(response)


def main():
    output = Path(os.environ.get("MODEL_SMOKE_RESULTS", "/results"))
    output.mkdir(parents=True, exist_ok=True)
    endpoint = os.environ.get("AI_BASE_URL", "http://ollama:11434/v1")
    base = endpoint.removesuffix("/v1")
    model_name = os.environ["AI_MODEL"]
    model_metadata = get_json(base + "/api/tags")
    model = next(
        value
        for value in model_metadata["models"]
        if value["name"] in (model_name, model_name + ":latest")
    )
    version = get_json(base + "/api/version")
    run_id = "migration-existing-model-" + str(uuid.uuid4())
    started = datetime.now(timezone.utc).isoformat()
    with tempfile.TemporaryDirectory(prefix="conpot-model-smoke-") as temporary:
        os.environ["STATE_FILE_PATH"] = str(Path(temporary) / "factory_state.json")
        os.environ["CONPOT_EVENTS_LOG_PATH"] = str(Path(temporary) / "events.ndjson")
        os.environ.pop("CONPOT_DISABLE_PHYSICS_THREAD", None)
        import conpot
        from conpot.protocols.modbus import ai_honeypot as plant
        from conpot.core.unified_logger import unified_logger

        # Only the diagnostic request deadline differs; prompts, model, context,
        # sampling parameters, schema, and physics remain the deployed behavior.
        plant.client = plant.client.with_options(timeout=150.0, max_retries=0)
        transport = {"requests": 0, "status": "not_started", "response_returned": False}
        transport_lock = threading.Lock()
        original_create = plant.client.chat.completions.create

        def observe_completion(*args, **kwargs):
            request_started = time.monotonic()
            with transport_lock:
                transport["requests"] += 1
                transport["status"] = "in_flight"
            try:
                response = original_create(*args, **kwargs)
                with transport_lock:
                    transport["status"] = "success"
                    transport["response_returned"] = True
                return response
            except Exception as error:
                with transport_lock:
                    transport["status"] = (
                        "timeout"
                        if "timeout" in type(error).__name__.lower()
                        else "error"
                    )
                    transport["error_type"] = type(error).__name__
                raise
            finally:
                with transport_lock:
                    transport["elapsed_seconds"] = round(
                        time.monotonic() - request_started, 3
                    )

        # Observe the existing SDK call without modifying its arguments or response.
        plant.client.chat.completions.create = observe_completion
        initial = plant._normalize_state(
            {
                "analog_inputs": {"30001": 70.0, "30002": 2.8, "30003": 75.0},
                "coils": {"1": 0, "2": 0},
            }
        )
        plant.save_permanent_state(initial)
        context = {
            "session_id": run_id,
            "src_ip": "192.0.2.50",
            "src_port": 45000,
            "dst_ip": "192.0.2.60",
            "dst_port": 502,
            "protocol": "modbus",
        }
        timings, readings, samples = [], [], []
        inference_started = time.monotonic()
        deadline = inference_started + 170.0
        plant.start_physics_engine()

        def read_cached():
            begin = time.perf_counter()
            readings.append(
                plant.process_hacker_action(
                    "READ_ANALOG", "30001", session_context=context
                )
            )
            timings.append((time.perf_counter() - begin) * 1000)

        try:
            read_cached()
            while (
                plant.AI_IN_FLIGHT or time.monotonic() - inference_started < 4.2
            ) and time.monotonic() < deadline:
                if len(timings) < 16:
                    read_cached()
                if (
                    not samples
                    or time.monotonic() - inference_started - samples[-1]["elapsed_s"]
                    >= 1
                ):
                    state = plant.load_permanent_state()
                    samples.append(
                        {
                            "elapsed_s": round(time.monotonic() - inference_started, 3),
                            "temperature": state["analog_inputs"]["30001"],
                            "last_physics_update": state["last_physics_update"],
                        }
                    )
                time.sleep(0.25)
            bounded_out = plant.AI_IN_FLIGHT
            elapsed = time.monotonic() - inference_started
            final_state = plant.load_permanent_state()
        finally:
            plant.stop_background_workers(timeout=5.0)
        events = unified_logger.get_recent_events(limit=200)
        ai_events = [
            event for event in events if event.get("event_type") == "ai_telemetry"
        ]
        cache_events = [
            event for event in events if event.get("event_type") == "cache_telemetry"
        ]
        one_request = (
            sum(
                bool(event.get("cache", {}).get("refresh_triggered"))
                for event in cache_events
            )
            == 1
        )
        physics_times = sorted(
            {
                value
                for value in [
                    *(sample["last_physics_update"] for sample in samples),
                    final_state["last_physics_update"],
                ]
                if isinstance(value, (int, float))
            }
        )
        physics_progress = (
            len(physics_times) >= 2 and physics_times[-1] > physics_times[0]
        )
        response_accepted = (
            len(ai_events) == 1
            and ai_events[0].get("ai", {}).get("status") == "success"
        )
        with transport_lock:
            transport_report = dict(transport)
        request_bounded = not bounded_out and transport_report["status"] != "in_flight"
        telemetry_emitted = len(ai_events) == 1
        no_request_storm = one_request and transport_report["requests"] == 1
        migration_passed = (
            request_bounded
            and telemetry_emitted
            and no_request_storm
            and physics_progress
            and max(timings) < 1000
        )
        report = {
            "run_id": run_id,
            "traffic_class": "migration_validation",
            "started_at": started,
            "finished_at": datetime.now(timezone.utc).isoformat(),
            "framework_version": conpot.__version__,
            "python_version": platform.python_version(),
            "runtime_image_id": os.environ.get("RUNTIME_IMAGE_ID"),
            "ollama_version": version["version"],
            "model_name": model_name,
            "model_digest": model["digest"],
            "endpoint": endpoint,
            "model_volume_readonly": True,
            "state_and_journal_disposable": True,
            "request_timeout_seconds": 150,
            "request_retries": 0,
            "diagnostic_deadline_seconds": 170,
            "model_quality_evaluated": False,
            "one_background_request": no_request_storm,
            "diagnostic_deadline_exceeded": bounded_out,
            "request_completed_within_bound": request_bounded,
            "transport": transport_report,
            "response_accepted_by_existing_engine": response_accepted,
            "telemetry_emitted": telemetry_emitted,
            "elapsed_seconds": round(elapsed, 3),
            "cached_engine_read_count": len(timings),
            "cached_engine_read_ms": {
                "min": round(min(timings), 3),
                "median": round(statistics.median(timings), 3),
                "max": round(max(timings), 3),
            },
            "physics_progress_during_smoke": physics_progress,
            "observed_physics_timestamps": physics_times,
            "initial_sensors": initial["analog_inputs"],
            "final_sensors": final_state["analog_inputs"],
            "physics_samples": samples,
            "ai_telemetry": [event.get("ai") for event in ai_events],
            "passed": migration_passed,
        }
        (output / "existing-model-smoke.json").write_text(
            json.dumps(report, indent=2) + "\n", encoding="utf-8"
        )
        with (output / "existing-model-smoke.ndjson").open(
            "w", encoding="utf-8"
        ) as handle:
            for event in events:
                handle.write(
                    json.dumps(dict(event, traffic_class="migration_validation")) + "\n"
                )
        print(json.dumps(report, indent=2), flush=True)
        return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
