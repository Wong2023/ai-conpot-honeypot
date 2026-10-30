"""Controlled AI scenarios against the private running final image only."""

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import socket
import statistics
import struct
import sys
import time
import uuid
from urllib.request import ProxyHandler, build_opener

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from benchmark_conpot import (
    Target,
    _pack_s7_job,
    _parse_s7_response,
    _recv_exact,
    _recv_tpkt,
    _s7_connect_and_negotiate,
)

opener = build_opener(ProxyHandler({}))
LIVE_DIRECTORY = (
    Path(__file__).resolve().parents[1] / "data/migration-implementation/runtime"
)


def http(path):
    with opener.open("http://ai-stub:8000" + path, timeout=3) as response:
        return json.load(response)


def state():
    return json.loads((LIVE_DIRECTORY / "factory_state.json").read_text())


def events_since(offset):
    with (LIVE_DIRECTORY / "conpot_events.json").open("rb") as handle:
        handle.seek(offset)
        lines = handle.read().splitlines()
    events = []
    for line in lines:
        try:
            events.append(json.loads(line))
        except json.JSONDecodeError:
            pass  # A writer may still be appending its final line.
    return events


class Modbus:
    def __init__(self):
        self.sock = socket.create_connection(("aiconpot", 5020), timeout=3)
        self.request_id = 0
        self.port = self.sock.getsockname()[1]

    def request(self, payload):
        self.request_id += 1
        start = time.perf_counter()
        self.sock.sendall(
            struct.pack(">HHHB", self.request_id, 0, len(payload) + 1, 1) + payload
        )
        header = _recv_exact(self.sock, 7)
        tid, protocol, length, unit = struct.unpack(">HHHB", header)
        assert (tid, protocol, unit) == (self.request_id, 0, 1)
        reply = _recv_exact(self.sock, length - 1)
        assert reply[0] == payload[0], reply.hex()
        return reply, (time.perf_counter() - start) * 1000

    def analog(self):
        reply, elapsed = self.request(struct.pack(">BHH", 4, 30001, 3))
        assert reply[:2] == bytes.fromhex("0406") and len(reply) == 8
        return struct.unpack(">3H", reply[2:]), elapsed

    def keepalive(self):
        reply, elapsed = self.request(bytes.fromhex("0100000002"))
        assert reply[:2] == bytes.fromhex("0101")
        return elapsed

    def invalidate(self):
        command = struct.pack(">BHH", 5, 0, 0)
        reply, elapsed = self.request(command)
        assert reply == command
        return elapsed


def force_s7_temperature():
    sock = _s7_connect_and_negotiate(
        Target("ai", "aiconpot", 10201, "isolated"), 3, 100
    )
    payload = struct.pack(">f", 80.25)
    spec = bytes.fromhex("120a1002") + struct.pack(">HHB", 4, 1, 0x84) + bytes(3)
    data = struct.pack(">BBH", 0, 4, 32) + payload
    sock.sendall(_pack_s7_job(101, bytes((5, 1)) + spec, data))
    parameters, reply = _parse_s7_response(_recv_tpkt(sock), 101)
    assert parameters == bytes((5, 1)) and reply == b"\xff"
    return sock


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--image-id", required=True)
    args = parser.parse_args()
    if args.output.exists():
        parser.error("Use a new output path; evidence is never overwritten")
    report = {
        "run_id": "migration-live-ai-" + str(uuid.uuid4()),
        "traffic_class": "migration_validation",
        "started_at": datetime.now(timezone.utc).isoformat(),
        "runtime_image_id": args.image_id,
        "model_quality_evaluated": False,
        "scenarios": [],
    }
    connection = Modbus()
    report["client_source_port"] = connection.port
    s7 = None
    try:
        http("/control?mode=normal")
        for mode, minimum_duration, expected_status in (
            ("normal", 6, "success"),
            ("error", 14, "error"),
            ("malformed", 4, "error"),
            ("slow", 20.3, "success"),
        ):
            baseline = http("/control?mode=" + mode)
            assert baseline["active"] == 0, baseline
            offset = (LIVE_DIRECTORY / "conpot_events.json").stat().st_size
            initial = state()
            latencies = [connection.invalidate()]
            started = time.monotonic()
            analog_count = 0
            stale_write = None
            active_peak = 0
            while True:
                elapsed = time.monotonic() - started
                if mode == "slow" and elapsed >= 18 and stale_write is None:
                    s7 = force_s7_temperature()
                    immediate, latency = connection.analog()
                    latencies.append(latency)
                    assert immediate[0] == 80, immediate
                    stale_write = {
                        "elapsed_s": round(elapsed, 3),
                        "written_temperature": 80.25,
                        "immediate_modbus_temperature": immediate[0],
                    }
                if stale_write is None:
                    _, latency = connection.analog()
                    analog_count += 1
                else:
                    latency = connection.keepalive()
                latencies.append(latency)
                status = http("/status")
                active_peak = max(active_peak, status["active"])
                new_events = events_since(offset)
                ai_events = [
                    event
                    for event in new_events
                    if event.get("event_type") == "ai_telemetry"
                ]
                if elapsed >= minimum_duration and ai_events and status["active"] == 0:
                    break
                assert elapsed < 30, (mode, "response did not finish within 30 seconds")
                time.sleep(0.2)
            final = state()
            cache = [
                event
                for event in new_events
                if event.get("event_type") == "cache_telemetry"
            ]
            refreshes = sum(
                bool(event.get("cache", {}).get("refresh_triggered")) for event in cache
            )
            requests = status["started"] - baseline["started"]
            assert len(ai_events) == 1, (mode, ai_events)
            assert ai_events[0]["ai"]["status"] == expected_status, (mode, ai_events)
            assert refreshes == 1, (mode, refreshes)
            assert requests == (3 if mode == "error" else 1), (mode, requests)
            assert active_peak <= 1, (mode, active_peak)
            assert final["last_physics_update"] > initial["last_physics_update"]
            assert max(latencies) < 1000, (mode, max(latencies))
            if stale_write is not None:
                assert final["analog_inputs"]["30001"] >= 80.25, final
                stale_write["temperature_after_delayed_result"] = final[
                    "analog_inputs"
                ]["30001"]
            report["scenarios"].append(
                {
                    "mode": mode,
                    "passed": True,
                    "elapsed_s": round(time.monotonic() - started, 3),
                    "logical_refreshes": refreshes,
                    "http_attempts": requests,
                    "sdk_retry_attempts": requests - 1,
                    "maximum_observed_active_requests": active_peak,
                    "analog_reads": analog_count,
                    "protocol_operations": len(latencies),
                    "response_ms": {
                        "median": round(statistics.median(latencies), 3),
                        "max": round(max(latencies), 3),
                    },
                    "physics_time_before": initial["last_physics_update"],
                    "physics_time_after": final["last_physics_update"],
                    "ai_telemetry": ai_events[0]["ai"],
                    "stale_write": stale_write,
                }
            )
            print(json.dumps(report["scenarios"][-1]), flush=True)
        report["passed"] = True
    except Exception as error:
        report["passed"] = False
        report["error"] = {"type": type(error).__name__, "message": str(error)}
        raise
    finally:
        http("/control?mode=normal")
        if s7 is not None:
            s7.close()
        connection.sock.close()
        # Closing each persistent session can legitimately queue one summary.
        time.sleep(1)
        deadline = time.monotonic() + 10
        while http("/status")["active"] and time.monotonic() < deadline:
            time.sleep(0.2)
        report["stub_restored"] = http("/status")
        report["finished_at"] = datetime.now(timezone.utc).isoformat()
        args.output.write_text(json.dumps(report, indent=2) + "\n")
    print(
        json.dumps({"passed": report["passed"], "scenarios": len(report["scenarios"])})
    )


if __name__ == "__main__":
    main()
