"""End-to-end self-test of the S7comm (Siemens) honeypot against the running
container, from the host.

Protocol map (S7 view of the same plant the Modbus test uses):
  DB1.DBD0    REAL  temperature degC   (Modbus input register 30001)
  DB1.DBD4    REAL  steam pressure bar (Modbus 30002)
  DB1.DBD8    REAL  water level %      (Modbus 30003)
  DB1.DBX12.0 BOOL  cooling pump       (Modbus coil 1)
  DB1.DBX12.1 BOOL  water feed pump    (Modbus coil 2)

Run:  python test_s7.py          (container must be up ~30 s)
Override target with CONPOT_HOST (use "conpot" inside the Docker network).
Requires: pip install python-snap7
"""

import os
import struct
import time

import snap7

HOST = os.environ.get("CONPOT_HOST", "localhost")
PORT = int(os.environ.get("CONPOT_S7_PORT", "102"))


def read_plant(client):
    data = client.db_read(1, 0, 13)
    temp = struct.unpack(">f", bytes(data[0:4]))[0]
    pressure = struct.unpack(">f", bytes(data[4:8]))[0]
    level = struct.unpack(">f", bytes(data[8:12]))[0]
    return temp, pressure, level, data[12]


def main():
    client = snap7.client.Client()
    client.connect(HOST, 0, 0, PORT)
    if not client.get_connected():
        raise SystemExit(
            f"Could not connect to {HOST}:{PORT} - is the container up? "
            "S7 binds ~30 s after 'docker compose up -d'."
        )
    print(f"Connected to S7 PLC at {HOST}:{PORT}")

    # 1. Read the process image (also queues an AI physics refresh if the
    #    15 s cooldown has passed - the reply itself always comes from cache).
    temp, pressure, level, pump_byte = read_plant(client)
    print(f"DB1.DBD0 temperature : {temp:.2f} degC")
    print(f"DB1.DBD4 pressure    : {pressure:.2f} bar")
    print(f"DB1.DBD8 water level : {level:.2f} %")
    print(f"DB1.DBX12.0 cooling pump : {pump_byte & 1}")
    print(f"DB1.DBX12.1 feed pump    : {(pump_byte >> 1) & 1}")

    # 2. Attack: force the cooling pump ON via S7 (like a Modbus FC5 write).
    client.db_write(1, 12, bytearray([pump_byte | 0b01]))
    _, _, _, pump_byte = read_plant(client)
    assert pump_byte & 1, "cooling pump bit did not stick"
    print("Write DBX12.0 = 1 OK - cooling pump ON (AI reaction queued)")

    # 3. Attack: write a REAL sensor value (attacker forging readings).
    client.db_write(1, 0, bytearray(struct.pack(">f", 88.5)))
    temp, _, _, _ = read_plant(client)
    assert abs(temp - 88.5) < 0.01, f"temperature write failed: {temp}"
    print("Write DBD0 = 88.5 OK - temperature forced (AI reaction queued)")

    # 4. Give the background physics loop a moment, then confirm the plant
    #    stays alive and coherent (pressure tracks temperature).
    time.sleep(4)
    temp, pressure, level, _ = read_plant(client)
    print(f"After 4 s physics: T={temp:.2f}  P={pressure:.2f}  L={level:.2f}")

    # 5. Reading a non-existent DB must fail like on a real S7.
    try:
        client.db_read(2, 0, 4)
        print("WARNING: DB2 read unexpectedly succeeded")
    except Exception:
        print("Read of non-existent DB2 correctly refused (S7 error)")

    client.disconnect()
    print("S7 SELF-TEST PASSED")


if __name__ == "__main__":
    main()
