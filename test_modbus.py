import time
from pymodbus.client import ModbusTcpClient

# Подключаемся напрямую к контейнеру по его внутреннему порту
client = ModbusTcpClient('conpot', port=5020)

print("[*] Подключаемся к промышленному контроллеру внутри Docker...")
if client.connect():
    print("[+] Соединение установлено успешно!")
    try:
        print("[*] Читаем данные датчиков (Holding Registers)...")
        response = client.read_holding_registers(address=0, count=5, slave=1)
        if not response.isError():
            print(f"[+] Полученные значения регистров: {response.registers}")
        else:
            print(f"[-] Ошибка при чтении: {response}")
    except Exception as e:
        print(f"[-] Исключение при работе: {e}")
    client.close()
else:
    print("[-] Не удалось подключиться.")