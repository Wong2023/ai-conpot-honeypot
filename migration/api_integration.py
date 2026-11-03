"""Loopback-only Conpot Modbus/S7/HMI instance with 20 real model transitions.

Logical time is controlled by the harness; all protocol traffic uses TCP/HTTP
and all plant transitions use the real SimulationRuntime and provider factory.
"""

import asyncio
from contextlib import contextmanager
import json
import socket
import struct
import threading
import time
from urllib.request import urlopen


def recv_exact(sock, count):
    data = bytearray()
    while len(data) < count:
        chunk = sock.recv(count - len(data))
        if not chunk:
            raise RuntimeError("short protocol response")
        data.extend(chunk)
    return bytes(data)


def modbus(port, fc, address, value, unit=2):
    pdu = struct.pack(">BHH", fc, address, value)
    with socket.create_connection(("127.0.0.1", port), timeout=3) as sock:
        sock.sendall(struct.pack(">HHHB", 1, 0, len(pdu) + 1, unit) + pdu)
        header = recv_exact(sock, 7)
        transaction, protocol, length, returned_unit = struct.unpack(">HHHB", header)
        assert (transaction, protocol, returned_unit) == (1, 0, unit)
        response = recv_exact(sock, length - 1)
        if response[0] != fc:
            raise RuntimeError("Modbus exception")
        return response


@contextmanager
def instance(store):
    from migration.api_protocol_scope import activate

    activate()
    from conpot.protocols.modbus import ai_honeypot as plant, slave
    from conpot.protocols.modbus.modbus_server import ModbusServer
    from conpot.protocols.s7comm.s7_server import S7Server

    previous_store, previous_file = plant._STORE, plant.STATE_FILE
    plant._STORE, plant.STATE_FILE = store, str(store.path)
    modbus_server = ModbusServer(
        {
            "mode": "tcp",
            "delay": 0,
            "ai_plant_enabled": True,
            "slaves": [{"id": 1, "blocks": []}, {"id": 2, "blocks": []}],
        },
        "",
        None,
    )
    s7_server = S7Server({}, "", None)
    loop = asyncio.SelectorEventLoop()
    thread = threading.Thread(target=loop.run_forever, daemon=True)
    futures = []
    hmi = None
    thread.start()
    try:
        for server in (modbus_server, s7_server):
            futures.append(
                asyncio.run_coroutine_threadsafe(server.start("127.0.0.1", 0), loop)
            )
        until = time.monotonic() + 10
        while not all(
            getattr(s, "server", None) is not None for s in (modbus_server, s7_server)
        ):
            if time.monotonic() > until or any(f.done() for f in futures):
                raise RuntimeError("isolated listener startup failed")
            time.sleep(0.02)
        hmi = slave.start_hmi_server("127.0.0.1", 0)
        yield {
            "modbus": modbus_server.server.server_port,
            "s7": s7_server.server.server_port,
            "hmi": hmi.server_address[1],
        }
    finally:
        shutdown_errors = []
        if hmi:
            slave.stop_hmi_server()
        for server in (modbus_server, s7_server):
            loop.call_soon_threadsafe(server.stop)
        for future in futures:
            try:
                future.result(timeout=10)
            except Exception:
                future.cancel()
                shutdown_errors.append("protocol shutdown did not complete")
        loop.call_soon_threadsafe(loop.stop)
        thread.join(timeout=10)
        loop.close()
        plant._STORE, plant.STATE_FILE = previous_store, previous_file
        if shutdown_errors or thread.is_alive():
            raise RuntimeError("isolated listener cleanup failed")


def s7_client(port):
    import snap7

    client = snap7.client.Client()
    client.connect("127.0.0.1", 0, 0, port)
    return client


def read_all(ports, store):
    start = time.perf_counter()
    before = store.snapshot()
    response = modbus(ports["modbus"], 4, 30001, 3)
    assert response[1] == 6
    registers = list(struct.unpack(">3H", response[2:]))
    plc = s7_client(ports["s7"])
    try:
        block = bytes(plc.db_read(1, 0, 24))
    finally:
        plc.disconnect()
        plc.destroy()
    with urlopen(f"http://127.0.0.1:{ports['hmi']}/api/state", timeout=3) as reply:
        hmi = json.load(reply)
    view = store.snapshot()
    snapshots = [before, view]
    values = [list(s["analog_inputs"].values()) for s in snapshots]
    floats = list(struct.unpack(">3f", block[:12]))
    # A single commit may occur between separate network reads. Each complete
    # response must match one coherent before/after snapshot, never a mixed row.
    assert any(registers == [round(v) for v in row] for row in values)
    assert any(all(abs(a - b) <= 1e-4 for a, b in zip(floats, row)) for row in values)
    assert any(
        block[12] & 3 == s["coils"]["1"] | (s["coils"]["2"] << 1) for s in snapshots
    )
    assert any(
        hmi["analog_inputs"]
        == {key: round(value, 2) for key, value in s["analog_inputs"].items()}
        for s in snapshots
    )
    assert "actual" not in hmi
    return {
        "modbus": registers,
        "s7": floats,
        "hmi": hmi["analog_inputs"],
        "duration_ms": (time.perf_counter() - start) * 1000,
    }


def write_step(step, ports):
    if step in (0, 3, 11):
        on = step != 3
        for address in (0, 1):
            value = 0xFF00 if on else 0
            response = modbus(ports["modbus"], 5, address, value, unit=1)
            assert response == struct.pack(">BHH", 5, address, value)
    if step in (6, 15):
        # Actual state stays intact; S7 writes only reported sensor overrides.
        plc = s7_client(ports["s7"])
        try:
            if step == 6:
                plc.db_write(1, 0, bytearray(struct.pack(">f", 38)))
                plc.db_write(1, 8, bytearray(struct.pack(">f", 94)))
            else:
                plc.db_write(1, 4, bytearray(struct.pack(">f", 8.7)))
        finally:
            plc.disconnect()
            plc.destroy()
    if step in (7, 13, 17):
        # Modbus holding release mask and AUTO bits are shared with S7 DB1.
        if step != 7:
            modbus(ports["modbus"], 6, 40005, 7)
        modbus(ports["modbus"], 6, 40003, 3)


def run_integration(directory, guard, backend_factory=None):
    from conpot.core.plant_simulation import SimulationRuntime
    from migration.api_cases import independent_cases
    from migration.api_qualification import (
        make_store,
        SupervisedBackend,
        score,
        dump,
        Stopped,
    )

    request = independent_cases("confirmation")[4]["request"]
    request["to_time"] = 0
    store, clock = make_store(directory / "factory_state.json", request)
    backend = backend_factory(guard) if backend_factory else SupervisedBackend(guard)
    runtime = SimulationRuntime(store, backend)
    records = []
    try:
        with instance(store) as ports:
            dump(
                directory / "instance.json",
                {
                    "host": "127.0.0.1",
                    "ports": ports,
                    "scope": "Actual Modbus/S7/HMI modules on Python 3.14; controlled logical clock; no Docker or other protocols",
                },
            )
            for step in range(20):
                write_step(step, ports)
                before = store.snapshot(True)
                clock.value += 15
                backend.outcome = None
                result = []
                worker = threading.Thread(
                    target=lambda: result.append(runtime.step(target=clock.value))
                )
                worker.start()
                # Read while the inference worker is occupied; reads must not
                # invoke a provider or wait for its network response.
                try:
                    during = read_all(ports, store)
                except Exception as error:
                    during = {"error": type(error).__name__}
                worker.join(timeout=130)
                if worker.is_alive():
                    raise Stopped("integration_worker_deadline")
                record = score(backend, store, bool(result and result[0]))
                record.update(
                    id=f"integration-{step:02}", protocol_read_during_inference=during
                )
                try:
                    record["protocol_read_after"] = read_all(ports, store)
                    record["protocol_checks_passed"] = (
                        "error" not in during and during["duration_ms"] < 2000
                    )
                except Exception as error:
                    record["protocol_checks_passed"] = False
                    record["protocol_error"] = type(error).__name__
                record["advanced_seconds"] = (
                    store.snapshot(True)["simulation_time"] - before["simulation_time"]
                )
                record["passed"] = record["passed"] and record["protocol_checks_passed"]
                records.append(record)
                dump(directory / f"step-{step:02}.json", record)
                if record["outcome"].get("stop_reason"):
                    break
    finally:
        backend.close()
    return records
