import serial
import time
from dataclasses import dataclass


@dataclass
class SensorData:
    temperature: float
    humidity: float


def parse_sensor_line(line: str) -> SensorData | None:
    """
    Ожидаемый формат от МК:
    TEMP=23.5;HUM=45.2
    """
    try:
        parts = line.strip().split(";")
        temp = float(parts[0].split("=")[1])
        hum = float(parts[1].split("=")[1])
        return SensorData(temperature=temp, humidity=hum)
    except (IndexError, ValueError):
        return None


def send_command(ser: serial.Serial, command: str):
    ser.write((command + "\n").encode("utf-8"))
    print(f">>> Отправлено: {command}")


def main():
    port = "/dev/ttyUSB0"   # COM3 на Windows
    baudrate = 9600

    ser = serial.Serial(port, baudrate, timeout=1)
    time.sleep(2)  # ожидание инициализации МК

    print("UART соединение установлено")

    try:
        send_command(ser, "START")

        while True:
            if ser.in_waiting > 0:
                line = ser.readline().decode("utf-8").strip()
                print(f"<<< Получено: {line}")

                data = parse_sensor_line(line)
                if data:
                    print(
                        f"Температура: {data.temperature:.1f} C, "
                        f"Влажность: {data.humidity:.1f} %"
                    )

                    if data.temperature > 30.0:
                        send_command(ser, "LED_ON")
                    else:
                        send_command(ser, "LED_OFF")

            time.sleep(0.1)

    except KeyboardInterrupt:
        print("Остановка программы")

    finally:
        send_command(ser, "STOP")
        ser.close()
        print("UART закрыт")


if __name__ == "__main__":
    main()

