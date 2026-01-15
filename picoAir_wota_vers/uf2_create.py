import os
import subprocess
from pathlib import Path
import shutil

BASE_DIR = Path(__file__).parent.resolve()
SKETCHES_DIR = BASE_DIR / "Sketches"
PICO_C_DIR = BASE_DIR / "pico_c"
PICO_PY_DIR = BASE_DIR / "pico_py"


def cpp_to_uf2():
    os_env = os.environ.copy()
    os_env["PICO_SDK_PATH"] = str(PICO_C_DIR / "pico-sdk-wota")

    project_dir = PICO_C_DIR / "project_c"
    build_dir = project_dir / "build"

    firmware_dst_app_uf2 = BASE_DIR / "firmware_cpp" / "picowota_firmware.uf2"
    firmware_dst_app_elf = BASE_DIR / "firmware_cpp" / "firmware.elf"

    build_dir.mkdir(parents=True, exist_ok=True)

    shutil.copy(SKETCHES_DIR / "cpp" / "main.c", project_dir)
    shutil.copy(SKETCHES_DIR / "cpp" / "CMakeLists.txt", project_dir)

    try:
        cmake_res = subprocess.run(
            ["/usr/bin/cmake", "-DPICO_BOARD=pico_w", ".."],
            cwd=build_dir, env=os_env,
            check=True, capture_output=True, text=True
        )
    except subprocess.CalledProcessError as e:
        return ["Error_cmake", f"Команда: {e.cmd}\nКод: {e.returncode}\nSTDOUT:\n{e.stdout}\nSTDERR:\n{e.stderr}"]

    try:
        make_res = subprocess.run(
            ["make"],
            cwd=build_dir,
            check=True, capture_output=True, text=True
        )
    except subprocess.CalledProcessError as e:
        return ["Error_make", f"Команда: {e.cmd}\nКод: {e.returncode}\nSTDOUT:\n{e.stdout}\nSTDERR:\n{e.stderr}"]

    firmware_src_uf2 = build_dir / "picowota_firmware.uf2"
    firmware_src_elf = build_dir / "firmware.elf"

    if not firmware_src_uf2.exists():
        return ["Error_C", "Файл picowota_firmware.uf2 не найден"]
    if not firmware_src_elf.exists():
        return ["Error_C", "Файл firmware.elf не найден"]

    shutil.copy(firmware_src_uf2, firmware_dst_app_uf2)
    shutil.copy(firmware_src_elf, firmware_dst_app_elf)

    return [[cmake_res.stdout, cmake_res.stderr],
            [make_res.stdout, make_res.stderr]]


def py_to_uf2(sketches_py_dir: str | Path, cmake_work_filename: str = "CMakeLists.txt"):
    """
    Собирает прошивку из Sketches/python:
      - main.c
      - CMakeLists.work.txt (или указанный файл)
    Результаты кладёт в firmware_py/.
    """
    sketches_py_dir = Path(sketches_py_dir)

    os_env = os.environ.copy()
    os_env["PICO_SDK_PATH"] = str(PICO_C_DIR / "pico-sdk-wota")

    project_dir = PICO_PY_DIR / "project_py"
    build_dir = project_dir / "build"

    firmware_dst_app_uf2 = BASE_DIR / "firmware_py" / "picowota_firmware.uf2"
    firmware_dst_app_elf = BASE_DIR / "firmware_py" / "firmware.elf"

    build_dir.mkdir(parents=True, exist_ok=True)
    (BASE_DIR / "firmware_py").mkdir(parents=True, exist_ok=True)

    main_c = sketches_py_dir / "main.c"
    cmake_path = sketches_py_dir / cmake_work_filename

    if not main_c.exists():
        return ["Error_Py", f"Не найден файл: {main_c}"]
    if not cmake_path.exists():
        return ["Error_Py", f"Не найден файл: {cmake_path}"]

    try:
        shutil.copy(main_c, project_dir / "main.c")
        shutil.copy(cmake_path, project_dir / "CMakeLists.txt")
    except Exception as e:
        return ["Error_Py", f"Ошибка копирования исходников: {e!r}"]

    try:
        cmake_res = subprocess.run(
            ["/usr/bin/cmake", "-DPICO_BOARD=pico_w", ".."],
            cwd=build_dir,
            env=os_env,
            check=True,
            capture_output=True,
            text=True
        )
    except subprocess.CalledProcessError as e:
        return ["Error_Py", f"[cmake] cmd={e.cmd}\ncode={e.returncode}\nSTDOUT:\n{e.stdout}\nSTDERR:\n{e.stderr}"]

    try:
        make_res = subprocess.run(
            ["make"],
            cwd=build_dir,
            check=True,
            capture_output=True,
            text=True
        )
    except subprocess.CalledProcessError as e:
        return ["Error_Make", f"[make] cmd={e.cmd}\ncode={e.returncode}\nSTDOUT:\n{e.stdout}\nSTDERR:\n{e.stderr}"]

    firmware_src_uf2 = build_dir / "picowota_firmware.uf2"
    firmware_src_elf = build_dir / "firmware.elf"

    if not firmware_src_uf2.exists():
        return ["Error_Py", "Файл picowota_firmware.uf2 не найден после сборки"]
    if not firmware_src_elf.exists():
        return ["Error_Py", "Файл firmware.elf не найден после сборки"]

    try:
        shutil.copy(firmware_src_uf2, firmware_dst_app_uf2)
        shutil.copy(firmware_src_elf, firmware_dst_app_elf)
    except Exception as e:
        return ["Error_Py", f"Ошибка копирования артефактов: {e!r}"]

    res_str = (
        "=== CMake ===\n" + (cmake_res.stdout or "") + "\n" + (cmake_res.stderr or "") +
        "\n=== Make ===\n" + (make_res.stdout or "") + "\n" + (make_res.stderr or "")
    )
    return ["OK", res_str]


def cpp_result_handler(transform_res):
    if transform_res[0] == "Error_cmake":
        return 1, transform_res[1] + "\ncmake command Error"
    elif transform_res[0] == "Error_make":
        return 1, transform_res[1] + "\nmake command Error"
    elif transform_res[0] == "Error_C_File":
        return 1, str(transform_res[1][0][0]) + "\nsketch have Error"
    res_str = transform_res[0][0] + "\n" + transform_res[1][0]
    return 0, res_str


def py_result_handler(transform_res):
    if transform_res[0] == "Error_Py":
        return 1, str(transform_res[1])
    elif transform_res[0] == "Error_Make":
        return 1, str(transform_res[1]) + "\nmake command Error"
    return 0, transform_res[1]
