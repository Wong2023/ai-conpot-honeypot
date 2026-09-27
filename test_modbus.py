import os
import time
from pymodbus.client import ModbusTcpClient

# Test client for the AI honeypot.
# Run from the host machine against Docker's published port (default: localhost).
# Inside the Docker network use: set CONPOT_HOST=conpot
HOST = os.environ.get("CONPOT_HOST", "localhost")
client = ModbusTcpClient(HOST, port=5020)

print("[*] Connecting to the honeypot Modbus server in Docker...")
if client.connect():
    print("[+] Connected successfully!")
    try:
        print("[*] Reading analog inputs 30001-30003 (Input Registers, unit 1)...")
        response = client.read_input_registers(address=30001, count=3, device_id=1)
        if not response.isError():
            print(
                f"[+] Temperature={response.registers[0]}  "
                f"Pressure={response.registers[1]}  Level={response.registers[2]}"
            )
        else:
            print(f"[-] Read error: {response}")

        print("[*] Switching the cooling pump ON (Write Coil 1, unit 1)...")
        client.write_coil(address=0, value=True, device_id=1)
        time.sleep(1)

        print("[*] Reading pump status back (Read Coils 1-2, unit 1)...")
        response = client.read_coils(address=0, count=2, device_id=1)
        if not response.isError():
            print(f"[+] Coil states: {response.bits[:2]}")
        else:
            print(f"[-] Read error: {response}")

        print("[*] Switching the cooling pump back OFF...")
        client.write_coil(address=0, value=False, device_id=1)
    except Exception as e:
        print(f"[-] Exception during request: {e}")
    client.close()
else:
    print("[-] Connection failed.")
