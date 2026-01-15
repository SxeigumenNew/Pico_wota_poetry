import runpy

def main() -> None:
    # Запускаем как модуль пакета => относительные импорты работают
    runpy.run_module("picoAir_wota_vers.app", run_name="__main__")
