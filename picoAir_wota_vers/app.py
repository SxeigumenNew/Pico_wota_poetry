from flask import Flask, render_template, request, jsonify, send_file, Response

from .firmware_server import serve_firmware_once
from . import uf2_create

import os
import io
import zipfile
import socket
import time
from pathlib import Path

import shutil
import subprocess

import threading
import queue

import json
from datetime import datetime
import secrets

BASE_DIR = Path(__file__).resolve().parent          # .../picoAir_wota_vers
PROJECT_ROOT = BASE_DIR.parent                      # .../pico_poetry (корень репы)

app = Flask(
    __name__,
    template_folder=str(BASE_DIR / "templates"),
    static_folder=str(BASE_DIR / "static"),
)

SKETCH_FOLDER = "Sketches"
FIRMWARE_PY = "firmware_py"
FIRMWARE_CPP = "firmware_cpp"
os.makedirs(SKETCH_FOLDER, exist_ok=True)
os.makedirs(FIRMWARE_PY, exist_ok=True)
os.makedirs(FIRMWARE_CPP, exist_ok=True)

PROJECTS_DIR = os.path.join(SKETCH_FOLDER, "projects")
os.makedirs(PROJECTS_DIR, exist_ok=True)

DEVICES_PATH = os.path.join(SKETCH_FOLDER, "devices.json")


def _now_str():
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _ensure_devices_file():
    if not os.path.exists(DEVICES_PATH):
        with open(DEVICES_PATH, "w", encoding="utf-8") as f:
            json.dump([], f, ensure_ascii=False, indent=2)


def load_devices():
    _ensure_devices_file()
    try:
        with open(DEVICES_PATH, "r", encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, list):
            out = []
            for d in data:
                if not isinstance(d, dict):
                    continue
                out.append({
                    "id": str(d.get("id", "")).strip(),
                    "name": str(d.get("name", "")).strip(),
                    "ip": str(d.get("ip", "")).strip(),
                    "port": int(d.get("port", 0) or 0),
                    "created_at": str(d.get("created_at", "")).strip(),
                    "updated_at": str(d.get("updated_at", "")).strip(),
                })
            out = [d for d in out if d["id"]]
            return out
    except Exception:
        pass
    return []


def save_devices(devs):
    _ensure_devices_file()
    with open(DEVICES_PATH, "w", encoding="utf-8") as f:
        json.dump(devs, f, ensure_ascii=False, indent=2)


def _make_device_id():
    return datetime.now().strftime("%Y%m%d_%H%M%S") + "_" + secrets.token_hex(4)


def _validate_port(port_val):
    try:
        p = int(str(port_val).strip())
    except Exception:
        return None
    if p < 1 or p > 65535:
        return None
    return p


# ====================== TCP LOG SERVER (FIXED) ======================

class MCLogServer:
    def __init__(self, host: str, port: int):
        self.host = host
        self.port = port

        # Ограничиваем очередь, чтобы при отвале браузера не копить бесконечно
        self.queue: "queue.Queue[str]" = queue.Queue(maxsize=5000)

        self._stop_event = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True)

        self._listen_sock: socket.socket | None = None
        self._client_sock: socket.socket | None = None
        self._lock = threading.Lock()

    def start(self):
        self._thread.start()

    def stop(self):
        self._stop_event.set()
        with self._lock:
            if self._client_sock is not None:
                try:
                    self._client_sock.shutdown(socket.SHUT_RDWR)
                except Exception:
                    pass
                try:
                    self._client_sock.close()
                except Exception:
                    pass
                self._client_sock = None

            if self._listen_sock is not None:
                try:
                    self._listen_sock.close()
                except Exception:
                    pass
                self._listen_sock = None

        self._thread.join(timeout=3)

    @property
    def stopped(self) -> bool:
        return self._stop_event.is_set()

    def _qput(self, s: str):
        # Если очередь переполнена — выбрасываем самое старое сообщение
        try:
            self.queue.put_nowait(s)
        except queue.Full:
            try:
                _ = self.queue.get_nowait()
            except Exception:
                pass
            try:
                self.queue.put_nowait(s)
            except Exception:
                pass

    def _run(self):
        try:
            s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            s.bind((self.host, self.port))
            s.listen(1)
            s.settimeout(1.0)

            with self._lock:
                self._listen_sock = s

            self._qput(f"[srv] Ожидание подключения МК на {self.host}:{self.port}")

            while not self._stop_event.is_set():
                try:
                    conn, addr = s.accept()
                except socket.timeout:
                    continue
                except OSError:
                    break

                with self._lock:
                    self._client_sock = conn

                try:
                    # recv будет кидать socket.timeout — это ок, мы к этому готовы
                    conn.settimeout(1.0)
                    self._qput(f"[srv] МК подключился: {addr[0]}:{addr[1]}")

                    buf = b""

                    while not self._stop_event.is_set():
                        try:
                            chunk = conn.recv(2048)
                        except socket.timeout:
                            continue
                        except OSError:
                            break

                        if not chunk:
                            self._qput("[srv] МК отключился")
                            break

                        buf += chunk

                        # режем по \n, поддерживаем \r\n
                        while b"\n" in buf:
                            raw_line, buf = buf.split(b"\n", 1)
                            raw_line = raw_line.rstrip(b"\r")
                            try:
                                text = raw_line.decode("utf-8", errors="replace")
                            except Exception:
                                text = str(raw_line)
                            self._qput(text)

                finally:
                    try:
                        conn.close()
                    except Exception:
                        pass
                    with self._lock:
                        if self._client_sock is conn:
                            self._client_sock = None

        except Exception as e:
            self._qput(f"[srv] Ошибка сервера: {e!r}")
        finally:
            with self._lock:
                if self._listen_sock is not None:
                    try:
                        self._listen_sock.close()
                    except Exception:
                        pass
                    self._listen_sock = None
            self._qput("[srv] Сервер остановлен")


# ====================== CMAKE INJECT WIFI BLOCK ======================

def inject_cmake_wifi_block(cmake_code: str, wifi_ssid: str, wifi_pass: str) -> str:
    marker = "cmake_minimum_required(VERSION 3.13)"
    if marker not in cmake_code:
        return cmake_code

    ssid_esc = (wifi_ssid or "").replace('"', '\\"')
    pass_esc = (wifi_pass or "").replace('"', '\\"')

    insert_block = f"""

set(PICOWOTA_WIFI_SSID "{ssid_esc}" CACHE STRING "SSID for picowota WiFi")
set(PICOWOTA_WIFI_PASS "{pass_esc}"    CACHE STRING "Password for picowota WiFi")

set(PICOWOTA_WIFI_AP   0           CACHE STRING "0 - connect to AP, 1 - create AP")
#set(PICOWOTA_WIFI_SSID "PicoW_OTA" CACHE STRING "")
#set(PICOWOTA_WIFI_PASS "12345678"  CACHE STRING "")


set(PICO_SDK_PATH "../pico-sdk-wota"
    CACHE PATH "Pico SDK path")
"""
    return cmake_code.replace(marker, marker + insert_block, 1)


# ====================== PROJECTS SAVE/LOAD (как было) ======================

def _make_project_id():
    return datetime.now().strftime("%Y%m%d_%H%M%S") + "_" + secrets.token_hex(4)

def _sanitize_id(pid: str) -> str:
    return "".join(ch for ch in (pid or "") if ch.isalnum() or ch in ("_", "-"))

def _project_path(pid: str) -> str:
    pid = _sanitize_id(pid)
    return os.path.join(PROJECTS_DIR, f"{pid}.json")

def save_project_to_disk(name: str, lang: str, code: str, extra: str, pid: str | None):
    if not pid:
        pid = _make_project_id()

    data = {
        "id": pid,
        "name": (name or "Без названия").strip(),
        "lang": lang,
        "code": code or "",
        "extra": extra or "",
        "saved_at": _now_str(),
    }
    with open(_project_path(pid), "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    return data

def load_project_from_disk(pid: str):
    path = _project_path(pid)
    if not os.path.exists(path):
        return None
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)

def list_projects_from_disk():
    items = []
    for fn in os.listdir(PROJECTS_DIR):
        if not fn.endswith(".json"):
            continue
        path = os.path.join(PROJECTS_DIR, fn)
        try:
            with open(path, "r", encoding="utf-8") as f:
                d = json.load(f)
            items.append({
                "id": d.get("id", fn[:-5]),
                "name": d.get("name", "Без названия"),
                "lang": d.get("lang", ""),
                "saved_at": d.get("saved_at", ""),
            })
        except Exception:
            continue
    items.sort(key=lambda x: x.get("id", ""), reverse=True)
    return items


@app.route('/projects')
def projects_page():
    return render_template("projects.html", projects=list_projects_from_disk())


@app.route('/api/project/get')
def api_project_get():
    pid = (request.args.get("id") or "").strip()
    p = load_project_from_disk(pid)
    if not p:
        return jsonify({"ok": False, "message": "Проект не найден"}), 404
    return jsonify({"ok": True, "project": p})


@app.route('/api/project/save', methods=['POST'])
def api_project_save():
    data = request.get_json() or {}
    pid = (data.get("id") or "").strip() or None
    name = (data.get("name") or "").strip()
    lang = (data.get("lang") or "").strip()
    code = data.get("code") or ""
    extra = data.get("extra") or ""

    if lang not in ("python", "c++"):
        return jsonify({"ok": False, "message": "lang должен быть python или c++"}), 400

    saved = save_project_to_disk(name=name, lang=lang, code=code, extra=extra, pid=pid)
    return jsonify({"ok": True, "project": saved})


@app.route('/api/project/delete', methods=['POST'])
def api_project_delete():
    data = request.get_json() or {}
    pid = _sanitize_id((data.get("id") or "").strip())
    if not pid:
        return jsonify({"ok": False, "message": "Не указан id"}), 400

    path = _project_path(pid)
    if not os.path.exists(path):
        return jsonify({"ok": False, "message": "Проект не найден"}), 404

    try:
        os.remove(path)
    except Exception as e:
        return jsonify({"ok": False, "message": f"Не удалось удалить: {e}"}), 500

    return jsonify({"ok": True})


# ====================== DEVICES PAGE + API ======================

@app.route('/devices')
def devices_page():
    return render_template("devices.html")


@app.route('/api/devices/list')
def api_devices_list():
    return jsonify({"ok": True, "devices": load_devices()})


@app.route('/api/devices/add', methods=['POST'])
def api_devices_add():
    data = request.get_json() or {}
    name = (data.get("name") or "").strip()
    ip = (data.get("ip") or "").strip()
    port = _validate_port(data.get("port"))

    if not name:
        return jsonify({"ok": False, "message": "Имя устройства не указано"}), 400
    if not ip:
        return jsonify({"ok": False, "message": "IP не указан"}), 400
    if port is None:
        return jsonify({"ok": False, "message": "Порт должен быть числом 1..65535"}), 400

    devs = load_devices()
    dev = {
        "id": _make_device_id(),
        "name": name,
        "ip": ip,
        "port": port,
        "created_at": _now_str(),
        "updated_at": _now_str(),
    }
    devs.insert(0, dev)
    save_devices(devs)
    return jsonify({"ok": True, "device": dev})


@app.route('/api/devices/update', methods=['POST'])
def api_devices_update():
    data = request.get_json() or {}
    did = (data.get("id") or "").strip()
    if not did:
        return jsonify({"ok": False, "message": "Не указан id устройства"}), 400

    name = (data.get("name") or "").strip()
    ip = (data.get("ip") or "").strip()
    port = _validate_port(data.get("port"))

    if not name:
        return jsonify({"ok": False, "message": "Имя устройства не указано"}), 400
    if not ip:
        return jsonify({"ok": False, "message": "IP не указан"}), 400
    if port is None:
        return jsonify({"ok": False, "message": "Порт должен быть числом 1..65535"}), 400

    devs = load_devices()
    found = None
    for d in devs:
        if d.get("id") == did:
            d["name"] = name
            d["ip"] = ip
            d["port"] = port
            d["updated_at"] = _now_str()
            found = d
            break

    if not found:
        return jsonify({"ok": False, "message": "Устройство не найдено"}), 404

    save_devices(devs)
    return jsonify({"ok": True, "device": found})


@app.route('/api/devices/delete', methods=['POST'])
def api_devices_delete():
    data = request.get_json() or {}
    did = (data.get("id") or "").strip()
    if not did:
        return jsonify({"ok": False, "message": "Не указан id устройства"}), 400

    devs = load_devices()
    before = len(devs)
    devs = [d for d in devs if d.get("id") != did]
    if len(devs) == before:
        return jsonify({"ok": False, "message": "Устройство не найдено"}), 404

    save_devices(devs)
    return jsonify({"ok": True})


# ====================== MAIN PAGES ======================

@app.route('/')
def editor_python():
    return render_template("editor_python.html")


@app.route('/cpp')
def editor_cpp():
    return render_template("editor_cpp.html")


@app.route('/mc-data')
def mc_data():
    return render_template("mc_view.html")


# ====================== SAVE ======================

@app.route('/save', methods=['POST'])
def save_sketch():
    data = request.get_json() or {}
    lang = data.get('lang')

    wifi_ssid = data.get('wifi_ssid', '')
    wifi_pass = data.get('wifi_pass', '')

    if lang == "python":
        base_dir = os.path.dirname(os.path.abspath(__file__))

        # 0) сохраняем main.py и копируем в pico_py/python_scripts
        sketches_py_dir = os.path.join(base_dir, SKETCH_FOLDER, "python")
        os.makedirs(sketches_py_dir, exist_ok=True)

        main_py_path = os.path.join(sketches_py_dir, "main.py")
        python_code = data.get('code', '')

        try:
            with open(main_py_path, "w", encoding="utf-8") as f:
                f.write(python_code)
        except Exception as e:
            return jsonify({"message": f"Ошибка записи {main_py_path}: {e}"}), 500

        pico_py_dir = os.path.join(base_dir, "pico_py")
        py_scripts_dir = os.path.join(pico_py_dir, "python_scripts")
        os.makedirs(py_scripts_dir, exist_ok=True)
        py_in_path = os.path.join(py_scripts_dir, "main.py")

        try:
            shutil.copy2(main_py_path, py_in_path)
        except Exception as e:
            return jsonify({"message": f"Ошибка копирования в {py_in_path}: {e}"}), 500

        # 1) one-shot конвертация Python -> C (main.c)
        conv_script = os.path.join(pico_py_dir, "code_converter.py")
        c_out_dir = os.path.join(pico_py_dir, "c_output")
        os.makedirs(c_out_dir, exist_ok=True)
        c_out_path = os.path.join(c_out_dir, "main.c")

        cmd = ["python3", conv_script, py_in_path, c_out_path]
        logs = []
        logs.append("=== [0] Python сохранён ===")
        logs.append("Sketches/python/main.py -> OK")
        logs.append("pico_py/python_scripts/main.py -> OK")
        logs.append("")
        logs.append("=== [1] Конвертация Python -> C ===")
        logs.append("CMD: " + " ".join(cmd))

        try:
            proc = subprocess.run(
                cmd,
                cwd=pico_py_dir,
                capture_output=True,
                text=True,
                timeout=300
            )
        except subprocess.TimeoutExpired:
            logs.append("ОШИБКА: конвертер завис (timeout 300s).")
            return jsonify({"message": "\n".join(logs)}), 500
        except Exception as e:
            logs.append(f"ОШИБКА запуска конвертера: {e!r}")
            return jsonify({"message": "\n".join(logs)}), 500

        logs.append(f"Return code: {proc.returncode}")
        if proc.stdout.strip():
            logs.append("STDOUT:\n" + proc.stdout)
        if proc.stderr.strip():
            logs.append("STDERR:\n" + proc.stderr)

        if proc.returncode != 0:
            return jsonify({"message": "\n".join(logs)}), 400

        if not os.path.exists(c_out_path):
            logs.append(f"ОШИБКА: не найден выходной файл {c_out_path}")
            return jsonify({"message": "\n".join(logs)}), 500

        # 2) кладём Sketches/python/main.c
        main_c_path = os.path.join(sketches_py_dir, "main.c")
        try:
            shutil.copy2(c_out_path, main_c_path)
        except Exception as e:
            logs.append(f"ОШИБКА: не удалось скопировать {c_out_path} -> {main_c_path}: {e}")
            return jsonify({"message": "\n".join(logs)}), 500

        # берём шаблон CMakeLists.txt из Sketches/python
        cmake_tpl_path = os.path.join(sketches_py_dir, "CMakeLists.txt")
        if not os.path.exists(cmake_tpl_path):
            logs.append(f"ОШИБКА: не найден шаблон {cmake_tpl_path}. Положи туда свой CMakeLists.txt (с main.c).")
            return jsonify({"message": "\n".join(logs)}), 400

        try:
            with open(cmake_tpl_path, "r", encoding="utf-8") as f:
                cmake_code = f.read()
        except Exception as e:
            logs.append(f"ОШИБКА: не удалось прочитать {cmake_tpl_path}: {e}")
            return jsonify({"message": "\n".join(logs)}), 500

        cmake_code = inject_cmake_wifi_block(cmake_code, wifi_ssid, wifi_pass)

        # пишем рабочий CMake
        cmake_work_path = os.path.join(sketches_py_dir, "CMakeLists.work.txt")
        try:
            with open(cmake_work_path, "w", encoding="utf-8") as f:
                f.write(cmake_code)
        except Exception as e:
            logs.append(f"ОШИБКА: не удалось записать {cmake_work_path}: {e}")
            return jsonify({"message": "\n".join(logs)}), 500

        # 3) сборка и выгрузка в firmware_py
        logs.append("")
        logs.append("=== [2-3] Сборка Pico (C) и выгрузка в firmware_py ===")

        try:
            transform_res = uf2_create.py_to_uf2(
                sketches_py_dir=sketches_py_dir,
                cmake_work_filename="CMakeLists.work.txt"
            )
            code, build_log = uf2_create.py_result_handler(transform_res)
        except Exception as e:
            logs.append(f"ОШИБКА py_to_uf2: {e!r}")
            return jsonify({"message": "\n".join(logs)}), 500

        logs.append(build_log)

        if code != 0:
            return jsonify({"message": "\n".join(logs)}), 400

        logs.append("")
        logs.append("Готово: firmware_py/firmware.elf и firmware_py/picowota_firmware.uf2")
        return jsonify({"message": "\n".join(logs)})

    elif lang == "c++":
        cpp_code = data.get('code', '')
        cmake_code = data.get('extra', '')

        cmake_code = inject_cmake_wifi_block(cmake_code, wifi_ssid, wifi_pass)

        cpp_path = os.path.join(SKETCH_FOLDER + "/cpp", "main.c")
        cmake_path = os.path.join(SKETCH_FOLDER + "/cpp", "CMakeLists.txt")
        os.makedirs(os.path.dirname(cpp_path), exist_ok=True)

        with open(cpp_path, "w", encoding="utf-8") as f:
            f.write(cpp_code)
        with open(cmake_path, "w", encoding="utf-8") as f:
            f.write(cmake_code)

        convert_res = uf2_create.cpp_result_handler(
            uf2_create.cpp_to_uf2()
        )

        messeges = ["Convert logs:\n\n" + str(convert_res[1]), "Run code: " + str(convert_res[0]) + "\n"]
        if str(convert_res[0]) == "0":
            messeges.append(f"Файлы main.c и CMakeLists.txt успешно сохранены в {SKETCH_FOLDER}")
            messeges.append(f"Файл picowota_firmware.uf2 успешно сформирован")
            messeges.append(f"Файл firmware.elf успешно сформирован")

        return jsonify({"message": '\n'.join(messeges)})

    return jsonify({"message": "Неизвестный язык"}), 400


# ====================== DOWNLOAD ======================

@app.route('/download_firmware', methods=['GET'])
def download_firmware():
    lang = request.args.get('lang', 'python')
    folder = FIRMWARE_PY if lang == "python" else FIRMWARE_CPP

    files = []
    for root, _, filenames in os.walk(folder):
        for name in filenames:
            if name.startswith('.'):
                continue
            files.append(os.path.join(root, name))

    if not files:
        return jsonify({"message": "Прошивок ещё нет: папка пуста."}), 404

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, 'w', zipfile.ZIP_DEFLATED) as zf:
        for f in files:
            arcname = os.path.relpath(f, folder)
            zf.write(f, arcname)
    buf.seek(0)

    filename = f"firmware_{'py' if lang=='python' else 'cpp'}.zip"
    return send_file(buf, as_attachment=True, download_name=filename, mimetype='application/zip')


# ====================== SEND (python/c++ выбираем по lang) ======================

@app.route('/send', methods=['POST'])
def send_sketch():
    data = request.get_json() or {}
    lang = (data.get("lang") or "c++").strip().lower()

    server_ip = data.get('server_ip', '').strip()
    server_port = data.get('server_port', '').strip()

    if not server_ip:
        return jsonify({"message": "IP сервера не указан"}), 400
    if not server_port:
        server_port = "4242"

    base_dir = os.path.dirname(os.path.abspath(__file__))

    src_firmware = os.path.join(base_dir, "firmware_py" if lang == "python" else "firmware_cpp", "firmware.elf")

    serial_flash_dir = os.path.join(base_dir, "firmware_downloader", "serial-flash")
    dst_firmware = os.path.join(serial_flash_dir, "firmware.elf")

    if not os.path.exists(src_firmware):
        return jsonify({"message": f"Файл {src_firmware} не найден. Сначала соберите прошивку."}), 400

    try:
        os.makedirs(serial_flash_dir, exist_ok=True)
        shutil.copy2(src_firmware, dst_firmware)
    except Exception as e:
        return jsonify({"message": f"Ошибка копирования firmware.elf: {e}"}), 500

    cmd = ["./serial-flash", f"tcp:{server_ip}:{server_port}", "firmware.elf"]

    try:
        proc = subprocess.run(cmd, cwd=serial_flash_dir, capture_output=True, text=True)
    except Exception as e:
        if os.path.exists(dst_firmware):
            os.remove(dst_firmware)
        return jsonify({"message": f"Ошибка запуска serial-flash: {e}"}), 500

    try:
        if os.path.exists(dst_firmware):
            os.remove(dst_firmware)
    except Exception as e:
        delete_error = f"Не удалось удалить firmware.elf: {e}"
    else:
        delete_error = None

    msg = [
        f"[lang={lang}] Выполнена команда: {' '.join(cmd)}",
        f"Код возврата: {proc.returncode}",
    ]
    if proc.stdout:
        msg.append("STDOUT:\n" + proc.stdout)
    if proc.stderr:
        msg.append("STDERR:\n" + proc.stderr)
    if delete_error:
        msg.append(delete_error)

    return jsonify({"message": "\n".join(msg)})


# ====================== USB SEND (python/c++ выбираем по lang) ======================

def find_rp2040_mount_points():
    candidates = []
    user = os.environ.get("USER") or ""

    roots = [f"/media/{user}", f"/run/media/{user}", "/media", "/run/media", "/mnt"]

    for root in roots:
        if not os.path.isdir(root):
            continue
        try:
            for name in os.listdir(root):
                p = os.path.join(root, name)
                if os.path.isdir(p):
                    candidates.append(p)
        except Exception:
            continue

    good = []
    for p in candidates:
        info = os.path.join(p, "INFO_UF2.TXT")
        index = os.path.join(p, "INDEX.HTM")
        if os.path.basename(p).upper() == "RPI-RP2" or os.path.isfile(info) or os.path.isfile(index):
            good.append(p)

    uniq, seen = [], set()
    for p in good:
        if p not in seen:
            seen.add(p)
            uniq.append(p)
    return uniq


def wait_until_pico_reboots(mount_path: str, timeout_s: float = 12.0) -> bool:
    t0 = time.time()
    info = os.path.join(mount_path, "INFO_UF2.TXT")
    index = os.path.join(mount_path, "INDEX.HTM")

    while time.time() - t0 < timeout_s:
        alive = os.path.ismount(mount_path) or os.path.exists(info) or os.path.exists(index)
        if not alive:
            return True
        time.sleep(0.2)
    return False


def copy_uf2_to_pico_and_wait(uf2_path: str, timeout_reboot_s: float = 12.0):
    mounts = find_rp2040_mount_points()
    if not mounts:
        return False, "Pico не найден. Переведи плату в BOOTSEL режим, чтобы появился диск RPI-RP2."

    uf2_path = os.path.abspath(uf2_path)
    if not os.path.exists(uf2_path):
        return False, f"UF2 файл не найден: {uf2_path}"

    mnt = mounts[0]
    dst = os.path.join(mnt, os.path.basename(uf2_path))

    try:
        shutil.copy2(uf2_path, dst)
        if hasattr(os, "sync"):
            try:
                os.sync()
            except Exception:
                pass

        accepted = wait_until_pico_reboots(mnt, timeout_s=timeout_reboot_s)
        if accepted:
            return True, f"UF2 скопирован на {dst}\nПлата перезагрузилась — прошивка принята."
        return True, f"UF2 скопирован на {dst}\nНо диск не исчез за {timeout_reboot_s:.0f} c."
    except PermissionError as e:
        return False, f"Нет прав на запись в {mnt}: {e}"
    except Exception as e:
        return False, f"Ошибка копирования UF2 на {mnt}: {e!r}"


@app.route('/send-usb', methods=['POST'])
def send_sketch_usb():
    data = request.get_json() or {}
    lang = (data.get("lang") or "c++").strip().lower()

    base_dir = os.path.dirname(os.path.abspath(__file__))
    uf2_path = os.path.join(base_dir, "firmware_py" if lang == "python" else "firmware_cpp", "picowota_firmware.uf2")

    ok, msg = copy_uf2_to_pico_and_wait(uf2_path, timeout_reboot_s=12.0)
    if not ok:
        return jsonify({"message": msg}), 400
    return jsonify({"message": msg})


@app.route('/docs')
def docs():
    return render_template('docs.html')


# ====================== /mc-log-stream (FIXED SSE) ======================

_active_server_lock = threading.Lock()
_active_server = None  # type: MCLogServer | None


@app.route('/mc-log-stream')
def mc_log_stream():
    global _active_server

    mode = request.args.get('mode', 'wired')
    ip = request.args.get('ip', '0.0.0.0')
    port_str = request.args.get('port', '9000')

    try:
        port = int(port_str)
    except ValueError:
        port = 9000

    with _active_server_lock:
        if _active_server is not None and not _active_server.stopped:
            _active_server.stop()
        _active_server = MCLogServer(ip, port)
        server = _active_server
        server.start()

    def sse_pack_data(msg: str) -> str:
        lines = (msg or "").splitlines() or [""]
        out = []
        for ln in lines:
            out.append(f"data: {ln}")
        out.append("")  # пустая строка завершает event
        return "\n".join(out) + "\n"

    def generate():
        global _active_server

        # просим браузер переподключаться при обрывах
        yield "retry: 2000\n\n"

        yield sse_pack_data(f"Начало сеанса логирования (режим={mode}, сервер={ip}:{port})")

        last_ping = time.time()

        try:
            while not server.stopped:
                try:
                    line = server.queue.get(timeout=1.0)
                    yield sse_pack_data(line)
                except queue.Empty:
                    pass

                # heartbeat раз в 10 сек, чтобы соединение не “умирало”
                now = time.time()
                if now - last_ping >= 10.0:
                    yield ": ping\n\n"
                    last_ping = now

        except GeneratorExit:
            pass
        finally:
            with _active_server_lock:
                if not server.stopped:
                    server.stop()
                if _active_server is server:
                    _active_server = None

    resp = Response(generate(), mimetype='text/event-stream')
    resp.headers['Cache-Control'] = 'no-cache'
    resp.headers['X-Accel-Buffering'] = 'no'
    resp.headers['Connection'] = 'keep-alive'
    return resp


if __name__ == '__main__':
    # debug=False меньше ломает SSE/потоки
    app.run(debug=False, threaded=True, use_reloader=False)
