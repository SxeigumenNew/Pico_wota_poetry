# firmware_server.py
import socket
import time
from typing import Optional, Dict

ACK_TOKEN = b"Ready"

def _recv_until_token(conn: socket.socket, token: bytes, deadline_s: float) -> bool:
    """Ждём появления подпоследовательности token в TCP-потоке до deadline_s.
    Устойчиво к склейке/фрагментации пакетов. Возвращает True, если найдено."""
    conn.settimeout(0.5)  # мелкий квант опроса
    buf = b""
    end = time.time() + deadline_s
    while time.time() < end:
        try:
            part = conn.recv(256)
            if not part:
                return False  # peer закрылся
            buf += part
            if token in buf:
                return True
            # не разрастаемся бесконечно
            if len(buf) > 4096:
                buf = buf[-(len(token) + 1):]
        except socket.timeout:
            pass
    return False


def serve_firmware_once(
    host: str,
    port: int,
    file_path: str,
    accept_timeout_s: float = 10.0,     # таймаут ожидания подключения клиента
    chunk_size: int = 1024,             # ДОЛЖЕН делиться на 256
    first_ack_timeout_s: float = 15.0,  # сколько ждём начальный ACK от Pico
    ack_timeout_s: float = 10.0,        # сколько ждём ACK за каждый отправленный чанк
    ack_token: bytes = ACK_TOKEN,
) -> Dict[str, Optional[int]]:
    """
    Стартует TCP-сервер, отдаёт прошивку и завершает работу.
    Возвращает словарь с итогами: {'bytes_total', 'bytes_sent', 'client_addr', 'timed_out', 'ok'}.
    """
    if chunk_size % 256 != 0:
        raise ValueError("chunk_size должен быть кратен 256 (для 256-байтового выравнивания прошивки)")

    # читаем файл заранее
    with open(file_path, "rb") as f:
        data = f.read()
    total = len(data)
    print(f"📦 Firmware size: {total} bytes")

    result = {
        "bytes_total": total,
        "bytes_sent": 0,
        "client_addr": None,
        "timed_out": False,
        "ok": False,
    }

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as srv:
        srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        # На некоторых системах полезно также отключить задержку Nagle на уровне сервера,
        # но корректнее включать её на соединении с клиентом.
        srv.bind((host, port))
        srv.listen(1)
        srv.settimeout(accept_timeout_s)

        print(f"📡 Listening on {host}:{port} (timeout {accept_timeout_s:.1f}s)...")

        try:
            conn, addr = srv.accept()
        except socket.timeout:
            print(f"⏳ No client within {accept_timeout_s:.1f}s — stopping server.")
            result["timed_out"] = True
            return result

    # Работаем с клиентом и закрываем сервер (single-shot)
    result["client_addr"] = addr
    print(f"🔗 Client connected: {addr}")

    with conn:
        # уменьшить задержки TCP для маленьких сообщений
        conn.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)

        # ждём первый ACK от Pico (bootstrap)
        if not _recv_until_token(conn, ack_token, first_ack_timeout_s):
            print(f"⏳ Timeout {first_ack_timeout_s:.1f}s waiting for first ACK; closing.")
            return result
        print("⬅️ First ACK from client")

        off = 0
        while off < total:
            # отправляем чанк
            chunk = data[off: off + chunk_size]
            try:
                conn.sendall(chunk)
            except OSError as e:
                print(f"⚠️ sendall() failed at {off}/{total}: {e}")
                break
            off += len(chunk)
            print(f"➡️ Sent {off}/{total} bytes")

            # ждём подтверждение именно за этот чанк
            if not _recv_until_token(conn, ack_token, ack_timeout_s):
                print(f"⏳ Timeout {ack_timeout_s:.1f}s waiting for ACK at {off}/{total}")
                print("⚠️ Stopped; closing.")
                break

        result["bytes_sent"] = off
        result["ok"] = (off >= total)
        if result["ok"]:
            print("✅ Firmware transfer complete")

    return result
