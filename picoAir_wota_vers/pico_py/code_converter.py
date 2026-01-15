import os
import time
import requests
import sys

BASE_DIR = os.path.dirname(os.path.abspath(__file__))

INPUT_DIR = os.path.join(BASE_DIR, "python_scripts")
OUTPUT_DIR = os.path.join(BASE_DIR, "c_output")
URL = "https://api.perplexity.ai/chat/completions"

os.makedirs(INPUT_DIR, exist_ok=True)
os.makedirs(OUTPUT_DIR, exist_ok=True)


def convert_py_to_c(py_path: str, c_path: str) -> None:
    with open(py_path, "r", encoding="utf-8") as f:
        py_code = f.read()

    headers = {
        "Authorization": f"Bearer {API_KEY}",
        "Content-Type": "application/json"
    }

    prompt = f"""
        Переведи следующий Python код в компилируемый ANSI C / C11 для Raspberry Pi Pico W (Pico SDK + lwIP RAW API + picowota).

        ## КРИТИЧЕСКИ ВАЖНЫЕ ТРЕБОВАНИЯ (ОБЯЗАТЕЛЬНО СЛЕДУЙ):

        ### 1) #include — ТОЧНО в этом порядке (ничего не добавляй/не удаляй):
        #include <stdio.h>
        #include <string.h>
        #include <stdbool.h>

        #include "pico/stdlib.h"
        #include "pico/cyw43_arch.h"
        #include "hardware/gpio.h"

        #include "lwip/tcp.h"
        #include "lwip/ip4_addr.h"

        #include "picowota/reboot.h"

        ### 2) main() — БЕЗ void:
        int main() {'{{ ... }}'}

        ### 3) Строки — ТОЛЬКО snprintf, пример (используй так же):
        char buf[256];
        int n = snprintf(buf, sizeof(buf), "%s\\n", line);
        if (n <= 0 || n >= (int)sizeof(buf)) return false;
        return mc_net_send_raw(buf, (size_t)n);

        ### 4) Wi-Fi — ТОЧНО так:
        cyw43_arch_init();
        cyw43_arch_enable_sta_mode();
        int wifi_err = cyw43_arch_wifi_connect_timeout_ms(WIFI_SSID, WIFI_PASSWORD, CYW43_AUTH_WPA2_AES_PSK, WIFI_CONNECT_TIMEOUT_MS);

        ### 5) TCP/LWIP — ТОЧНО так (ВАЖНО: begin/end вокруг КАЖДОГО lwIP вызова):
        cyw43_arch_lwip_begin(); ... cyw43_arch_lwip_end();
        g_mc.pcb = tcp_new_ip_type(IPADDR_TYPE_V4);
        tcp_arg(g_mc.pcb, &g_mc);
        tcp_err(g_mc.pcb, mc_client_err);
        tcp_connect(g_mc.pcb, &g_srv_addr, SERVER_PORT, mc_client_connected);
        tcp_write(g_mc.pcb, data, len, TCP_WRITE_FLAG_COPY);
        tcp_output(g_mc.pcb);

        ### 6) IP адрес — ТОЧНО так:
        ip4_addr_t addr4;
        ip4addr_aton(SERVER_IP_STR, &addr4);
        ip_addr_copy_from_ip4(g_srv_addr, addr4);

        ### 7) GPIO — ТОЛЬКО реальные вызовы (никакой “симуляции”):
        gpio_init(PIN); gpio_set_dir(PIN, GPIO_IN/OUT);
        gpio_put(PIN, 0/1); gpio_get(PIN); gpio_pull_up(PIN);

        ### 8) Время — ТОЛЬКО так:
        absolute_time_t start = get_absolute_time();
        int32_t elapsed_ms = (int32_t)(to_ms_since_boot(get_absolute_time()) - to_ms_since_boot(start));

        ### 9) Структуры — ТОЧНО так:
        typedef struct {'{{ struct tcp_pcb *pcb; bool connected; bool failed; }}'} mc_client_state_t;
        static mc_client_state_t g_mc = {'{{0}}'};
        static ip_addr_t g_srv_addr;

        ### 10) GPIO датчик — ТОЧНО в user_loop():
        bool light = gpio_get(LIGHT_SENSOR_PIN);
        static uint32_t next_log_time = 0;
        static int log_counter = 0;

        ### 11) Кнопка — ТОЧНО:
        static bool button_pressed_edge()
            static bool prev_pressed = false;
            bool cur_pressed = (gpio_get(BUTTON_PIN) == 0);
            bool edge = cur_pressed && !prev_pressed;
            prev_pressed = cur_pressed;
            return edge;

        ### 12) user_setup() — ТОЧНО:
        gpio_init(LIGHT_SENSOR_PIN);
        gpio_set_dir(LIGHT_SENSOR_PIN, GPIO_IN);
        gpio_pull_up(LIGHT_SENSOR_PIN);

        ### 13) ЗАПРЕЩЁННЫЕ КОНСТРУКЦИИ (если появятся — это ошибка):
        ❌ CYW43_NO_SCAN, sockaddr_in, AF_INET, inet_aton, tcp_new()
        ❌ ручное копирование строк (buf[i] = line[i])
        ❌ int light = 1; (вместо gpio_get)
        ❌ глобальные led_state, button_prev_pressed
        ❌ time_us_64(), PP_HTONS, u16_t

        ### 14) TCP закрытие — ТОЧНО:
        static void mc_client_close(mc_client_state_t *st) 
            if (!st->pcb) return;
            cyw43_arch_lwip_begin();
            tcp_arg(st->pcb, NULL);
            tcp_poll(st->pcb, NULL, 0);
            tcp_sent(st->pcb, NULL);
            tcp_err(st->pcb, NULL);
            tcp_close(st->pcb);
            cyw43_arch_lwip_end();
            st->pcb = NULL;
            st->connected = false;


        ### 15) Сигнатуры колбэков — ТОЧНО:
        static void mc_client_err(void *arg, err_t err);
        static err_t mc_client_connected(void *arg, struct tcp_pcb *tpcb, err_t err);

        НИКАКИХ КОММЕНТАРИЕВ. НИКАКИХ ИЗМЕНЕНИЙ ЛОГИКИ.
        Сохрани все if/while/for точно как в Python.

        PYTHON КОД:
        {py_code}
    """

    data = {
        "model": "sonar-pro",
        "messages": [{"role": "user", "content": prompt}],
        "temperature": 0.1,
        "max_tokens": 8000
    }

    print(f"🔄 Конвертирую Python -> C: {os.path.basename(py_path)} -> {os.path.basename(c_path)}")
    response = requests.post(URL, headers=headers, json=data, timeout=120)

    if response.status_code != 200:
        raise RuntimeError(f"API ошибка {response.status_code}: {response.text}")

    j = response.json()
    c_code = j["choices"][0]["message"]["content"]
    c_code = c_code.replace("```c", "").replace("```", "").strip()

    with open(c_path, "w", encoding="utf-8") as f:
        f.write(c_code)

    print(f"✅ Готово → {c_path}")


def monitor_folder(stop_on_success: bool = True):
    processed = set()

    print("🚀 PYTHON → C КОНВЕРТЕР ЗАПУЩЕН (monitor)")
    print(f"📁 Вход:  {os.path.abspath(INPUT_DIR)}")
    print(f"📁 Выход: {os.path.abspath(OUTPUT_DIR)}")
    print("-" * 60)

    while True:
        try:
            for file in os.listdir(INPUT_DIR):
                if not file.endswith(".py"):
                    continue
                if file in processed:
                    continue

                py_path = os.path.join(INPUT_DIR, file)
                base_name = os.path.splitext(os.path.basename(py_path))[0]
                c_path = os.path.join(OUTPUT_DIR, base_name + ".c")

                convert_py_to_c(py_path, c_path)
                processed.add(file)
                print("-" * 60)

                if stop_on_success:
                    print("🛑 Успешно конвертировано — останавливаюсь.")
                    return

            time.sleep(2)

        except KeyboardInterrupt:
            print("\n🛑 Остановлено пользователем")
            return
        except Exception as e:
            print(f"❌ Ошибка цикла: {e}")
            time.sleep(5)


def main():
    # one-shot режим:
    # python3 code_converter.py input.py output.c
    if len(sys.argv) == 3:
        py_in = sys.argv[1]
        c_out = sys.argv[2]
        try:
            convert_py_to_c(py_in, c_out)
            return 0
        except Exception as e:
            print(f"❌ Ошибка: {e}")
            return 1

    # иначе — мониторинг, останавливаемся после первого успеха
    monitor_folder(stop_on_success=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
