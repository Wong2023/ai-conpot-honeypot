"""Loopback integration using a recorded Modelica reply; never calls an LLM."""

import argparse
import json
import os
from pathlib import Path
import socket
import struct
import time
from types import SimpleNamespace
from urllib.request import urlopen


def run(output):
    output = Path(output).resolve()
    output.mkdir(parents=True, exist_ok=False)
    os.environ.update(
        AI_PLANT_PROFILE="drumboiler-joint-v1",
        AI_SIM_AUTOSTART="0",
        AI_SESSION_SUMMARIES="0",
        CONPOT_EVENTS_LOG_PATH=str(output / "events.ndjson"),
    )
    from migration.api_protocol_scope import activate

    activate()
    from migration.api_integration import instance, s7_client, recv_exact
    from conpot.core.drumboiler_runtime import DrumBoilerStore
    from conpot.core.plant_simulation import SimulationRuntime
    from conpot.core.drumboiler_contract import SENSORS

    fixture = json.loads(
        (
            Path(__file__).resolve().parents[1]
            / "conpot/tests/data/drumboiler_step.json"
        ).read_text(encoding="utf-8")
    )
    clock = [0.0]
    store = DrumBoilerStore(output / "state.private.json", clock=lambda: clock[0])
    backend = SimpleNamespace(
        advance=lambda request: fixture["target"], last_metrics={}
    )
    runtime = SimulationRuntime(store, backend)
    assert runtime.step(15), store.snapshot()
    clock[0] = 15
    checks = []
    with instance(store) as ports:

        def modbus(pdu, unit):
            with socket.create_connection(
                ("127.0.0.1", ports["modbus"]), timeout=3
            ) as sock:
                sock.sendall(struct.pack(">HHHB", 1, 0, len(pdu) + 1, unit) + pdu)
                header = recv_exact(sock, 7)
                return recv_exact(sock, struct.unpack(">HHHB", header)[2] - 1)

        def read():
            started = time.perf_counter()
            mb = modbus(struct.pack(">BHH", 4, 30001, 8), 1)
            assert mb[:2] == b"\x04\x10", mb.hex()
            plc = s7_client(ports["s7"])
            try:
                db = bytes(plc.db_read(1, 0, 64))
            finally:
                plc.disconnect()
                plc.destroy()
            with urlopen(
                f"http://127.0.0.1:{ports['hmi']}/api/state", timeout=3
            ) as response:
                hmi = json.load(response)
            assert mb[2:] == db[:16]
            assert all(
                abs(a - hmi["reported"][k]) < 1e-4
                for a, k in zip(struct.unpack(">ffff", db[:16]), SENSORS)
            )
            assert "actual" not in hmi and "controller_memory" not in hmi
            checks.append(
                {
                    "time": store.state["simulation_time"],
                    "read_ms": (time.perf_counter() - started) * 1000,
                    "reported": hmi["reported"],
                    "modes": hmi["modes"],
                }
            )
            return db, hmi

        read()
        # Modbus float command is visible in the S7 image and latches MANUAL.
        pdu = struct.pack(">BHHBf", 16, 40003, 2, 4, 350)
        assert modbus(pdu, 2) == pdu[:5]
        db, hmi = read()
        assert struct.unpack_from(">f", db, 20)[0] == 350 and not db[40] & 2
        actual = dict(store.state["actual"])
        # S7 sensor manipulation is shared with Modbus/HMI, never actual physics.
        plc = s7_client(ports["s7"])
        try:
            plc.db_write(1, 0, bytearray(struct.pack(">f", 40)))
        finally:
            plc.disconnect()
            plc.destroy()
        db, hmi = read()
        assert (
            hmi["reported"]["temperature_C"] == 40 and store.state["actual"] == actual
        )
        assert modbus(struct.pack(">BHH", 6, 40015, 1), 2) == struct.pack(
            ">BHH", 6, 40015, 1
        )
        db, hmi = read()
        assert hmi["reported"]["temperature_C"] == actual["temperature_C"]
        assert modbus(struct.pack(">BHH", 6, 40013, 7), 2)[0] == 6
        db, hmi = read()
        assert db[40] == 7
        # Partial numeric and read-only writes must fail with no partial update.
        before = store.snapshot()
        assert modbus(struct.pack(">BHH", 6, 40001, 170), 2) == b"\x86\x03"
        assert modbus(struct.pack(">BHH", 6, 40014, 1), 2) == b"\x86\x02"
        assert store.snapshot() == before
        with urlopen(f"http://127.0.0.1:{ports['hmi']}/", timeout=3) as response:
            html = response.read().decode()
        assert "Drum boiler" in html and "Steam valve" in html
        assert store.state["simulation_time"] == 15
    report = {
        "status": "passed",
        "model_calls": 0,
        "reference_fixture_transitions": 1,
        "coherent_network_checks": len(checks),
        "max_combined_read_ms": max(c["read_ms"] for c in checks),
        "checks": checks,
        "scope": "real loopback Modbus/S7/HMI; recorded Modelica output; no trained-model qualification",
    }
    (output / "report.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("output")
    run(parser.parse_args().output)
