# 📘 Документация проекта

Добро пожаловать в документацию!

## 🧠 Основные функции

- Редактор Python и C/C++ с подсветкой синтаксиса  
- Сохранение и конвертация скетчей в .uf2 и .elf  
- Вставка параметров подключения (Wi-Fi, IP, порт)  
- Скачивание прошивок в виде ZIP-архива  
- Просмотр этой документации прямо из веб-интерфейса  

---

## 🔧 Подстановка данных

Вставляйте в код плейсхолдеры:


## Основная информация для написания прошивки на C++

Для быстрого старта в написании программы, стоит использовать шаблон кода, который будет представлен далее.
В данном коде уже реализованы основные функции, которые реализуют соединение МК с Wi-Fi, а также
функции реализующие прошивку беспроводным способом. В представленном коде можно увидеть пример для работы
МК с датчиком освещения и передачей данных с датчика на удалённый компьютер.

````
// C code. main.c

#include <stdio.h>
#include <string.h>
#include <stdbool.h>

#include "pico/stdlib.h"
#include "pico/cyw43_arch.h"
#include "hardware/gpio.h"

#include "lwip/tcp.h"
#include "lwip/ip4_addr.h"

#include "picowota/reboot.h"

// =====================================================================
//                         USER CONFIG (НАСТРОЙКИ)
// =====================================================================

// Данные Wi-Fi (могут подставляться из CMake через PICOWOTA_WIFI_*)
#ifndef WIFI_SSID
#define WIFI_SSID           "asaos"
#endif

#ifndef WIFI_PASSWORD
#define WIFI_PASSWORD       "Osh4CsD8M"
#endif

// IP и порт сервера логов (ПК, где крутится Flask + MCLogServer)
#ifndef SERVER_IP_STR
#define SERVER_IP_STR       "192.168.50.137"   // IP твоего ПК
#endif

#ifndef SERVER_PORT
#define SERVER_PORT         9000               // тот же порт, что в /mc-log-stream
#endif

// Пин светодиода пользователя
#ifndef LED_EXT_PIN
#define LED_EXT_PIN         1                  // GP1
#endif

// Пин кнопки для входа в бутлоадер
#ifndef BUTTON_PIN
#define BUTTON_PIN          15                 // GP15
#endif

#define LIGHT_SENSOR_PIN    16

// Таймауты и интервалы
#define WIFI_CONNECT_TIMEOUT_MS   30000        // Wi-Fi
#define TCP_CONNECT_TIMEOUT_MS    6000        // одна попытка TCP
#define TCP_MAX_ATTEMPTS          5            // всего попыток подключения

// Параметры генерации логов
#define USER_LOG_INTERVAL_MS      100          // раз в 100 мс шлём лог

// =====================================================================
//                         ВСПОМОГАТЕЛЬНЫЕ ФУНКЦИИ LED
// =====================================================================

static void led_ext_init(void) {
    gpio_init(LED_EXT_PIN);
    gpio_set_dir(LED_EXT_PIN, GPIO_OUT);
    gpio_put(LED_EXT_PIN, 0);
}

static inline void led_ext_on(void)  { gpio_put(LED_EXT_PIN, 1); }
static inline void led_ext_off(void) { gpio_put(LED_EXT_PIN, 0); }

static inline void led_ext_toggle(void) {
    gpio_put(LED_EXT_PIN, !gpio_get(LED_EXT_PIN));
}

static void led_blink_pattern(int times, int on_ms, int off_ms) {
    for (int i = 0; i < times; i++) {
        led_ext_on();
        sleep_ms(on_ms);
        led_ext_off();
        sleep_ms(off_ms);
    }
}

// =====================================================================
//                        СЕТЕВОЙ СЛОЙ (Wi-Fi + TCP)
// =====================================================================

typedef struct {
    struct tcp_pcb *pcb;
    bool            connected;
    bool            failed;
} mc_client_state_t;

static mc_client_state_t g_mc = {0};
static ip_addr_t g_srv_addr;  // адрес сервера (заполняем один раз)

// --- Low-level TCP helpers ---

static void mc_client_close(mc_client_state_t *st) {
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
}

static void mc_client_err(void *arg, err_t err) {
    mc_client_state_t *st = (mc_client_state_t *)arg;
    printf("[mc] TCP error: %d\n", err);
    st->failed = true;
    st->connected = false;
    st->pcb = NULL;
}

static err_t mc_client_connected(void *arg, struct tcp_pcb *tpcb, err_t err) {
    mc_client_state_t *st = (mc_client_state_t *)arg;

    if (err != ERR_OK) {
        printf("[mc] connect callback error: %d\n", err);
        st->failed = true;
        st->connected = false;
        return err;
    }

    printf("[mc] TCP connected to server.\n");
    st->pcb = tpcb;
    st->connected = true;
    st->failed = false;

    tcp_arg(tpcb, st);
    tcp_err(tpcb, mc_client_err);

    return ERR_OK;
}

// --- Wi-Fi и адрес сервера ---

// Поднимаем Wi-Fi и вычисляем IP сервера.
// Возвращает true при успехе, false при ошибке.
static bool mc_net_init_wifi_and_addr(void) {
    printf("[mc] Wi-Fi: SSID=\"%s\"\n", WIFI_SSID);

    if (cyw43_arch_init()) {
        printf("[mc] cyw43_arch_init FAILED\n");
        return false;
    }

    cyw43_arch_enable_sta_mode();

    int wifi_err = cyw43_arch_wifi_connect_timeout_ms(
        WIFI_SSID,
        WIFI_PASSWORD,
        CYW43_AUTH_WPA2_AES_PSK,
        WIFI_CONNECT_TIMEOUT_MS
    );
    if (wifi_err) {
        printf("[mc] Wi-Fi connect FAILED, err=%d\n", wifi_err);
        return false;
    }

    printf("[mc] Wi-Fi connected.\n");

    ip4_addr_t addr4;
    ip4addr_aton(SERVER_IP_STR, &addr4);
    ip_addr_copy_from_ip4(g_srv_addr, addr4);

    g_mc.pcb       = NULL;
    g_mc.connected = false;
    g_mc.failed    = false;

    return true;
}

// Одна попытка TCP-подключения с таймаутом.
// Возвращает true при успехе, false при ошибке/таймауте.
static bool mc_net_connect_once_with_timeout(void) {
    mc_client_close(&g_mc);  // на всякий случай закрываем старый pcb

    cyw43_arch_lwip_begin();
    g_mc.pcb = tcp_new_ip_type(IPADDR_TYPE_V4);
    if (!g_mc.pcb) {
        cyw43_arch_lwip_end();
        printf("[mc] tcp_new_ip_type FAILED\n");
        g_mc.failed    = true;
        g_mc.connected = false;
        return false;
    }

    g_mc.connected = false;
    g_mc.failed    = false;

    tcp_arg(g_mc.pcb, &g_mc);
    tcp_err(g_mc.pcb, mc_client_err);

    printf("[mc] tcp_connect to %s:%d...\n", SERVER_IP_STR, SERVER_PORT);
    err_t err = tcp_connect(g_mc.pcb, &g_srv_addr, SERVER_PORT, mc_client_connected);
    cyw43_arch_lwip_end();

    if (err != ERR_OK) {
        printf("[mc] tcp_connect error (sync): %d\n", err);
        g_mc.failed    = true;
        g_mc.connected = false;
        mc_client_close(&g_mc);
        return false;
    }

    // Ждём либо успешного connect (колбэк поставит connected = true),
    // либо ошибки (failed = true), либо таймаута.
    absolute_time_t start = get_absolute_time();
    while (!g_mc.connected && !g_mc.failed) {
        sleep_ms(50);
        int32_t elapsed_ms =
            to_ms_since_boot(get_absolute_time()) -
            to_ms_since_boot(start);
        if (elapsed_ms > TCP_CONNECT_TIMEOUT_MS) {
            printf("[mc] TCP connect timeout (%d ms)\n", elapsed_ms);
            g_mc.failed = true;
            break;
        }
    }

    if (g_mc.connected && g_mc.pcb && !g_mc.failed) {
        printf("[mc] TCP connect attempt SUCCESS\n");
        return true;
    }

    printf("[mc] TCP connect attempt FAILED\n");
    mc_client_close(&g_mc);
    return false;
}

// До TCP_MAX_ATTEMPTS попыток подключения.
// Возвращает true, если удалось подключиться, иначе false.
static bool mc_net_connect_with_retries(void) {
    for (int attempt = 1; attempt <= TCP_MAX_ATTEMPTS; attempt++) {
        printf("[mc] Attempt %d/%d to connect to server...\n",
               attempt, TCP_MAX_ATTEMPTS);

        bool ok = mc_net_connect_once_with_timeout();
        if (ok) {
            printf("[mc] Connected on attempt %d\n", attempt);
            return true;
        }

        // Небольшая пауза между попытками, чтобы не долбить сервер.
        if (attempt < TCP_MAX_ATTEMPTS) {
            printf("[mc] Will retry in 1 second...\n");
            sleep_ms(1000);
        }
    }

    printf("[mc] All %d attempts to connect FAILED\n", TCP_MAX_ATTEMPTS);
    return false;
}

static inline bool mc_net_is_connected(void) {
    return g_mc.connected && g_mc.pcb && !g_mc.failed;
}

static bool mc_net_send_raw(const void *data, size_t len) {
    if (!mc_net_is_connected() || !len) return false;

    cyw43_arch_lwip_begin();
    err_t err = tcp_write(g_mc.pcb, data, len, TCP_WRITE_FLAG_COPY);
    if (err == ERR_OK) {
        err = tcp_output(g_mc.pcb);
    }
    cyw43_arch_lwip_end();

    if (err != ERR_OK) {
        printf("[mc] mc_net_send_raw error: %d\n", err);
        g_mc.failed    = true;
        g_mc.connected = false;
        mc_client_close(&g_mc);
        return false;
    }

    return true;
}

static bool mc_net_send_line(const char *line) {
    if (!line) return false;

    char buf[256];
    int n = snprintf(buf, sizeof(buf), "%s\n", line);
    if (n <= 0 || n >= (int)sizeof(buf)) {
        return false;
    }
    return mc_net_send_raw(buf, (size_t)n);
}

static void mc_net_shutdown(void) {
    mc_client_close(&g_mc);
    cyw43_arch_deinit();
}

// =====================================================================
//                          USER CODE (ЛОГИ + КНОПКА)
// =====================================================================

static void button_init(void) {
    gpio_init(BUTTON_PIN);
    gpio_set_dir(BUTTON_PIN, GPIO_IN);
    gpio_pull_up(BUTTON_PIN);  // кнопка замыкает на GND
}

static bool button_pressed_edge(void) {
    static bool prev_pressed = false;
    bool cur_pressed = (gpio_get(BUTTON_PIN) == 0);  // активный уровень — 0

    bool edge = cur_pressed && !prev_pressed;
    prev_pressed = cur_pressed;
    return edge;
}

// Вызывается один раз после успешного Wi-Fi и TCP
static void user_setup(void) {
    button_init();
    mc_net_send_line("[user] Session start");

    gpio_init(LIGHT_SENSOR_PIN);
    gpio_set_dir(LIGHT_SENSOR_PIN, GPIO_IN);
  	gpio_pull_up(LIGHT_SENSOR_PIN);

}

// Вызывается в бесконечном цикле
static void user_loop(void) {
    bool light = gpio_get(LIGHT_SENSOR_PIN);
    //bool light = !gpio_get(LIGHT_SENSOR_PIN);
    static uint32_t next_log_time = 0;
    static int      log_counter   = 0;

    uint32_t now = to_ms_since_boot(get_absolute_time());

    // 1) Обработка кнопки: нажали → лог + режим бутлоадера
    if (button_pressed_edge()) {
        mc_net_send_line("[user] Button pressed on GP15, rebooting to bootloader...");
        // небольшой таймаут, чтобы сообщение успело уйти
        sleep_ms(200);
        mc_net_shutdown();
        led_blink_pattern(4, 120, 120);
        printf("[user] Jump to bootloader\n");
        sleep_ms(200);
        picowota_reboot(true);
        // дальше код не вернётся
    }

    // 2) Отправка логов
    if (mc_net_is_connected() && now >= next_log_time) {
        char line[128];
        snprintf(line, sizeof(line),
                 "Light status = %d. Log number = %d.",
                 light, log_counter);

        if (mc_net_send_line(line)) {
            led_ext_toggle();  // мигаем при отправке
            log_counter++;
        }

        next_log_time = now + USER_LOG_INTERVAL_MS;
    }
}

// =====================================================================
//                                 MAIN
// =====================================================================

int main() {
    stdio_init_all();
    led_ext_init();
    led_blink_pattern(3, 80, 80);   // "я живой"

    // 1) Поднимаем Wi-Fi
    if (!mc_net_init_wifi_and_addr()) {
        led_blink_pattern(8, 80, 80);
        mc_net_shutdown();
        sleep_ms(500);
        picowota_reboot(true);
        return 0;
    }

    // Индикация успешного Wi-Fi
    led_blink_pattern(3, 250, 200);

    // 2) Пробуем до 5 раз подключиться к серверу
    if (!mc_net_connect_with_retries()) {
        // Не удалось подключиться за TCP_MAX_ATTEMPTS попыток → уходим в бутлоадер
        mc_net_send_line("[user] Failed to connect to log server, going to bootloader...");
        sleep_ms(200);
        led_blink_pattern(6, 120, 120);
        mc_net_shutdown();
        sleep_ms(500);
        picowota_reboot(true);
        return 0;
    }

    // Индикация успешного TCP
    led_blink_pattern(2, 200, 200);

    // Старт пользовательской логики
    user_setup();

    while (true) {
        user_loop();
        sleep_ms(10);   // лёгкий отдых
    }

    return 0;
}

````

```
# CMakeLists.txt

cmake_minimum_required(VERSION 3.13)

set(PICOWOTA_WIFI_SSID "asaos" CACHE STRING "SSID for picowota WiFi")
set(PICOWOTA_WIFI_PASS "Osh4CsD8M"    CACHE STRING "Password for picowota WiFi")

set(PICOWOTA_WIFI_AP   0           CACHE STRING "0 - connect to AP, 1 - create AP")
#set(PICOWOTA_WIFI_SSID "PicoW_OTA" CACHE STRING "")
#set(PICOWOTA_WIFI_PASS "12345678"  CACHE STRING "")


set(PICO_SDK_PATH "/home/sxeigumen/PycharmProjects/PicoAir_wota_vers/pico_c/pico-sdk-wota"
    CACHE PATH "Pico SDK path")


include(${PICO_SDK_PATH}/pico_sdk_init.cmake)

project(firmware C CXX ASM)

set(CMAKE_C_STANDARD 11)
set(CMAKE_CXX_STANDARD 17)

pico_sdk_init()

add_executable(firmware
	"main.c"
)

target_include_directories(firmware PRIVATE
    ${CMAKE_CURRENT_LIST_DIR}
)

target_link_libraries(firmware
	hardware_structs
	hardware_watchdog
	pico_cyw43_arch_lwip_threadsafe_background
	pico_stdlib
	pico_stdlib_headers
	picowota_reboot
)

pico_add_extra_outputs(firmware)

set_target_properties(firmware PROPERTIES COMPILE_FLAGS "-Wall")

add_subdirectory(
    ../picowota
    ${CMAKE_BINARY_DIR}/picowota_build
)

picowota_build_combined(firmware)
```

## Использование веб-приложения

### Создание файлов прошивки
Для создания файлов для прошивки необходимо написать нужный вам код, в редакторе кода. Также
необходимо заполнить поля Wi-Fi и SSID Wi-Fi пароль, это необходимо для передачи этих данных бутлоадеру.
В итоге, если код оказался корректным с точки зрения синтаксиса, создаются два файла:
один с расширением .uf2 для первоначальной прошивки по проводу, второй .elf для
прошивки по Wi-Fi. Эти файлы можно скачать прям из веб-приложения, нажав на кнопку Получить файлы.

### Процесс прошивки МК беспроводным способом
Для этого необходимо иметь уже готовые файлы прошивки и прошитый МК с нашим бутлоадером.
Необходимо обязательно заполнить поле IP сервера, это IP адрес МК, найти его можно используя 
различные инструменты для работы с сетью, например nmap. Порт прописывать необязательно, он всегда
будет автоматически выставлен как 4242, кроме тех случаев, когда вы сами прописали другой порт в настройках
бутлоадера.

![img.png](img.png)


### Просмотр данных с МК
Переход на эту страницу происходит по нажатию одноимённой кнопки. Режим подключения необходимо выбрать Беспроводной,
прописать IP компьютера с которого вы хотите просматривать данные (можно не вводить, подтянется)
автоматически) и порт (также подтягивается автоматом). По нажатию кнопки Подключится вы увидите логи с МК.

![img_1.png](img_1.png)


## Основная информация для написания прошивки на Python

## 0) Цели и базовые принципы

### 0.1 Цели
1) Код пишется “почти как Python”, но **без динамики**.  
2) Конвертер строит **C-код без рантайма Python**, без GC и без объектов.  
3) Все сущности (типы, размеры буферов, сигнатуры функций) **известны на этапе трансляции**.  
4) Доступ к периферии МК осуществляется через **intrinsics** — белый список встроенных функций/типов, которые мапятся на `pico-sdk`/HAL/ваши C-обёртки.

### 0.2 Не-цели
- Совместимость со стандартным Python.
- Классы/ООП, исключения, импорт библиотек.
- Автоматическая работа со строками/коллекциями.

---

## 1) Формат проекта и жизненный цикл

### 1.1 Один файл скетча
Один исходник: `sketch.py2c` (или `.py`, но это ваш “язык”, не CPython).

Структура:
1) директивы (опционально)
2) объявления констант/типов/глобальных переменных
3) функции пользователя
4) обязательные `setup()` и `loop()`

### 1.2 Точки входа
- `def setup() -> None:` вызывается **ровно один раз** при старте.
- `def loop() -> None:` вызывается **в бесконечном цикле**.

Опционально (если вы захотите событийную модель):
- `def on_uart_rx(uart: u8) -> None:`
- `def on_wifi_event(ev: u8) -> None:`
- `def on_timer(id: u8) -> None:`

(Но это уже “Этап 2”, см. раздел 12.)

---

## 2) Лексика и синтаксис (упрощённо)

### 2.1 Отступы
Синтаксис блоков — как в Python: двоеточие + отступ (4 пробела рекомендуется). Табуляция запрещена.

### 2.2 Комментарии
`#` до конца строки.

### 2.3 Идентификаторы
`[A-Za-z_][A-Za-z0-9_]*`  
Зарезервированы: `if, elif, else, while, for, in, range, return, global, True, False, and, or, not`

---

## 3) Типовая система (строгая)

### 3.1 Примитивы
- `bool`
- `u8, u16, u32`
- `i8, i16, i32`
- `f32` (опционально)
- `cstr` (указатель на константную C-строку, только литералы)
- `void` не используется (вместо него `-> None`)

### 3.2 Массивы фиксированной длины
Только фиксированные массивы:
- `u8[256]`, `i16[64]`, `bool[8]`

Срезы запрещены. Длина должна быть **константой**.

### 3.3 Структуры (опционально, “Этап 2”)
Чтобы конвертер был простым, структуры лучше вводить позже. Но если нужно в спецификации:
- `record`/`struct`-описание отдельной секцией с фиксированными полями.

Пока считаем **запрещено**.

---

## 4) Объявления переменных и констант

### 4.1 Аннотированные переменные (рекомендуемый синтаксис)
```py
led_pin: u8 = 1
tick_ms: u32 = 0
flag: bool = False
rx: u8[256]
rx_len: u16 = 0
```

Правила:
- Тип обязателен у **каждой** глобальной переменной.
- Для массивов допускается объявление без инициализации: `rx: u8[256]`

### 4.2 Константы
Константа — это переменная в UPPER_CASE:
```py
UART0: u8 = 0
BAUD: u32 = 115200
BUF_SZ: u16 = 256
```
Константы:
- должны инициализироваться литералом/константным выражением
- **не могут** изменяться

---

## 5) Выражения и операторы

### 5.1 Арифметика и биты
Разрешено:
- `+ - * / %`
- `& | ^ ~ << >>`

Типовые правила:
- операнды приводятся по “C-like” промоушенам (минимум сюрпризов)
- при присваивании к меньшему типу — **явное** приведение (см. 5.4)

### 5.2 Логика и сравнения
- `== != < <= > >=`
- `and or not` → `&& || !`

### 5.3 Индексация массивов
`rx[i]` разрешено.  
Границы по умолчанию не проверяются (как в C). Опционально: режим `#pragma bounds_check on` для debug.

### 5.4 Приведение типов
Вводим intrinsic `cast_*` или синтаксис `as` (берите что проще парсить).

Вариант intrinsic:
```py
x16: u16 = cast_u16(x32)
```

Список:
- `cast_u8, cast_u16, cast_u32, cast_i8, cast_i16, cast_i32, cast_f32, cast_bool`

---

## 6) Управляющие конструкции

### 6.1 if/elif/else
Стандартно:
```py
if a > 0:
    ...
elif a == 0:
    ...
else:
    ...
```

### 6.2 while
```py
while i < 10:
    i = i + 1
```

### 6.3 for range
Только `range`, только целые:
- `for i in range(N):`
- `for i in range(a, b):`
- `for i in range(a, b, step):` (step ≠ 0, желательно константа)

Пример:
```py
for i in range(0, 100, 2):
    ...
```

### 6.4 break/continue
Для упрощения первой версии **запрещено**.  
(Можно добавить позже, но тогда генератору C придётся аккуратно управлять блоками.)

---

## 7) Функции

### 7.1 Сигнатуры
Типы аргументов обязательны. Возврат обязателен (`-> None` тоже тип).
```py
def add(a: i32, b: i32) -> i32:
    return a + b
```

### 7.2 global
Изменение глобальных переменных требует `global`:
```py
tick: u32 = 0

def loop() -> None:
    global tick
    tick = tick + 1
```

### 7.3 Ограничения
- рекурсия запрещена
- значения по умолчанию запрещены
- variadic запрещён
- функции высшего порядка запрещены

---

## 8) Строки и форматирование логов

### 8.1 Строки
- “Python str” как тип отсутствует.
- Разрешены **только строковые литералы** `"..."` как `cstr`.
- Конкатенация строк запрещена.

### 8.2 Логи
Только через intrinsics:
- `log("text")`
- `log_u32(x)`, `log_i32(x)`, `log_hex_u32(x)`, `log_bytes(buf, n)`

Так вы избегаете `printf`-форматирования в языке и держите конвертер простым.

---

## 9) Intrinsics: общий принцип

### 9.1 Что такое intrinsic
Intrinsic — это вызов функции, который:
- валидируется по имени/сигнатуре на стороне конвертера
- генерируется в конкретный C-вызов вашей обёртки/SDK

Правило: **любой вызов функции должен быть**:
1) либо user-defined (есть `def` в файле),
2) либо intrinsic из белого списка.

### 9.2 Ошибки компиляции (примерный набор кодов)
- `E001 UnknownFunction`
- `E002 BadArgsCount`
- `E003 BadArgType`
- `E004 BadReturnType`
- `E010 ForbiddenSyntax` (try/import/class/...)
- `E020 NonConstArraySize`
- `E030 AssignToConst`
- `E040 GlobalWriteWithoutGlobal`

---

## 10) Встроенные возможности МК: спецификация API

Ниже — “канонический” API, который удобно мапить на pico-sdk (и аналогичные HAL). Вы можете реализовать его как C-обёртки, а конвертер просто вставит вызовы.

Сигнатуры — в стиле Py2C-Sketch.

---

### 10.1 Время и таймеры

#### 10.1.1 Delay
```py
sleep_ms(ms: u32) -> None
sleep_us(us: u32) -> None
```

#### 10.1.2 Монотонное время
```py
time_ms() -> u32      # монотонные миллисекунды (wrap допустим)
time_us() -> u64      # если хотите, но u64 надо добавить
```

#### 10.1.3 Программные таймеры (опционально, Этап 2)
```py
timer_start(id: u8, period_ms: u32) -> None
timer_stop(id: u8) -> None
```
И колбэк:
```py
def on_timer(id: u8) -> None:
    ...
```

---

### 10.2 GPIO

#### 10.2.1 Режимы и подтяжки
```py
gpio_init(pin: u8) -> None
gpio_set_dir(pin: u8, is_output: bool) -> None
gpio_pull_up(pin: u8) -> None
gpio_pull_down(pin: u8) -> None
gpio_disable_pulls(pin: u8) -> None
```

#### 10.2.2 Чтение/запись
```py
gpio_write(pin: u8, v: bool) -> None
gpio_read(pin: u8) -> bool
gpio_toggle(pin: u8) -> None
```

#### 10.2.3 Прерывания GPIO (опционально, Этап 2)
```py
gpio_irq_enable(pin: u8, rising: bool, falling: bool) -> None
gpio_irq_disable(pin: u8) -> None
```
Колбэк:
```py
def on_gpio_irq(pin: u8, level: bool) -> None:
    ...
```

Пример: мигание LED
```py
LED: u8 = 1
state: bool = False

def setup() -> None:
    gpio_init(LED)
    gpio_set_dir(LED, True)
    gpio_write(LED, False)

def loop() -> None:
    global state
    state = not state
    gpio_write(LED, state)
    sleep_ms(200)
```

---

### 10.3 UART

#### 10.3.1 Инициализация
```py
uart_init(uart: u8, baud: u32, tx_pin: u8, rx_pin: u8) -> None
uart_set_format(uart: u8, data_bits: u8, stop_bits: u8, parity: u8) -> None
```

Parity как константы:
- `PARITY_NONE=0`, `PARITY_EVEN=1`, `PARITY_ODD=2`

#### 10.3.2 IO
```py
uart_available(uart: u8) -> u16
uart_read(uart: u8) -> u8
uart_read_into(uart: u8, buf: u8[], n: u16) -> u16
uart_write(uart: u8, b: u8) -> None
uart_write_buf(uart: u8, buf: u8[], n: u16) -> None
```

#### 10.3.3 Чтение строк (high-level intrinsic)
```py
uart_readline(uart: u8, buf: u8[], max_n: u16, timeout_ms: u32) -> u16
```

Пример: мост UART → log
```py
UART: u8 = 0
BAUD: u32 = 115200
BUF: u16 = 256

rx: u8[256]
n: u16 = 0

def setup() -> None:
    uart_init(UART, BAUD, 0, 1)  # TX=GP0 RX=GP1 (пример)

def loop() -> None:
    global n
    n = uart_readline(UART, rx, BUF, 100)
    if n > 0:
        log_bytes(rx, n)
```

---

### 10.4 I2C

#### 10.4.1 Инициализация
```py
i2c_init(bus: u8, freq_hz: u32, sda_pin: u8, scl_pin: u8) -> None
```

#### 10.4.2 Транзакции
```py
i2c_write(bus: u8, addr7: u8, buf: u8[], n: u16, stop: bool) -> bool
i2c_read(bus: u8, addr7: u8, buf: u8[], n: u16, stop: bool) -> bool
```

#### 10.4.3 Register read/write
```py
i2c_reg_write8(bus: u8, addr7: u8, reg: u8, val: u8) -> bool
i2c_reg_read8(bus: u8, addr7: u8, reg: u8) -> u8
```

Пример: чтение датчика
```py
I2C0: u8 = 0
ADDR: u8 = 0x76
reg_id: u8 = 0xD0
id: u8 = 0

def setup() -> None:
    i2c_init(I2C0, 400000, 4, 5)

def loop() -> None:
    global id
    id = i2c_reg_read8(I2C0, ADDR, reg_id)
    log_hex_u32(cast_u32(id))
    sleep_ms(1000)
```

---

### 10.5 SPI (если нужно)
```py
spi_init(bus: u8, freq_hz: u32, sck: u8, mosi: u8, miso: u8) -> None
spi_write(bus: u8, buf: u8[], n: u16) -> None
spi_read(bus: u8, buf: u8[], n: u16) -> None
spi_transfer(bus: u8, tx: u8[], rx: u8[], n: u16) -> None
```

---

### 10.6 PWM

#### 10.6.1 Настройка PWM на пине
```py
pwm_init_pin(pin: u8, freq_hz: u32) -> None
pwm_set_duty_u16(pin: u8, duty: u16) -> None     # 0..65535
pwm_set_duty_f32(pin: u8, duty: f32) -> None     # 0.0..1.0 (опционально)
pwm_enable_pin(pin: u8, en: bool) -> None
```

Пример: плавная яркость
```py
LED_PWM: u8 = 15
d: u16 = 0
up: bool = True

def setup() -> None:
    pwm_init_pin(LED_PWM, 1000)
    pwm_enable_pin(LED_PWM, True)

def loop() -> None:
    global d, up
    pwm_set_duty_u16(LED_PWM, d)

    if up:
        d = d + 512
        if d >= 65000:
            up = False
    else:
        d = d - 512
        if d <= 512:
            up = True

    sleep_ms(10)
```

---

### 10.7 ADC
```py
adc_init() -> None
adc_read_u16(channel: u8) -> u16
adc_read_mv(channel: u8) -> u16
```

---

### 10.8 Wi‑Fi (Pico W) + TCP/UDP

Критично: **не тащить сетевой стек внутрь языка**, а дать несколько предсказуемых intrinsics. Минимально полезная модель: “подключиться → открыть сокет → писать/читать”.

#### 10.8.1 Режим и подключение
```py
wifi_init() -> None
wifi_set_mode(mode: u8) -> None      # 0=STA, 1=AP
wifi_connect(ssid: cstr, passw: cstr, timeout_ms: u32) -> bool
wifi_is_connected() -> bool
wifi_disconnect() -> None
wifi_get_ip_u32() -> u32
```

Для AP:
```py
wifi_ap_start(ssid: cstr, passw: cstr, channel: u8) -> bool
wifi_ap_stop() -> None
```

#### 10.8.2 TCP клиент (модель “handle”)
Используем `sock: i32` как дескриптор.
```py
tcp_connect(ip: u32, port: u16, timeout_ms: u32) -> i32
tcp_close(sock: i32) -> None
tcp_write(sock: i32, buf: u8[], n: u16) -> i16
tcp_read(sock: i32, buf: u8[], max_n: u16) -> i16
tcp_available(sock: i32) -> u16
```

#### 10.8.3 UDP (если нужно)
```py
udp_open(local_port: u16) -> i32
udp_send(sock: i32, ip: u32, port: u16, buf: u8[], n: u16) -> bool
udp_recv(sock: i32, buf: u8[], max_n: u16) -> i16
udp_close(sock: i32) -> None
```

#### 10.8.4 DNS (опционально)
```py
dns_resolve(host: cstr, timeout_ms: u32) -> u32    # 0 если fail
```

Пример: Wi‑Fi + TCP лог-стрим на сервер
```py
SSID: cstr = "asaos"
PASS: cstr = "Osh4CsD8M"

SERVER_IP: u32 = ip4(192,168,50,137)   # intrinsic для сборки IPv4
PORT: u16 = 9000

sock: i32 = -1
buf: u8[256]
n: u16 = 0

def setup() -> None:
    wifi_init()
    if not wifi_connect(SSID, PASS, 15000):
        reboot_to_bootloader()

def loop() -> None:
    global sock, n

    if sock < 0:
        sock = tcp_connect(SERVER_IP, PORT, 3000)
        if sock < 0:
            sleep_ms(500)
            return

    # допустим, буфер заполнен из UART (как в примерах выше)
    # n = uart_readline(...)

    if n > 0:
        if tcp_write(sock, buf, n) < 0:
            tcp_close(sock)
            sock = -1
```

Интринсики, которые полезны именно под вашу задачу:
- `ip4(a,b,c,d) -> u32`
- `reboot_to_bootloader() -> None`

---

### 10.9 Watchdog / reboot / bootloader
```py
wdt_enable(timeout_ms: u32) -> None
wdt_kick() -> None

reboot() -> None
reboot_to_bootloader() -> None
```

---

## 11) Связь с вашим C-шаблоном (встраивание)

### 11.1 Генерация файлов
Конвертер генерирует:
- `sketch_gen.h` — прототипы `setup/loop`, extern-глобалы (если нужно)
- `sketch_gen.c` — реализация функций и глобальных переменных

Ваш шаблон:
- включает `sketch_gen.h`
- вызывает `setup()`
- крутит `loop()` в основном цикле
- предоставляет реализацию intrinsics (или маппинг на pico-sdk)

### 11.2 Intrinsics как слой HAL
Реализация intrinsics делается:
- либо в `intrinsics.c/h` (ваш HAL-слой),
- либо через прямые вызовы SDK.

Важно: язык **не знает** про `pico-sdk`. Он знает только белый список.

---

## 12) Расширения (следующий уровень), если захотите

### 12.1 События/колбэки
Чтобы не усложнять компилятор “замыканиями”, разрешаем только фиксированные имена обработчиков:
- `on_timer(id)`
- `on_gpio_irq(pin, level)`
- `on_uart_rx(uart)`
- `on_wifi_event(ev)`

И соответствующие intrinsics включения.

### 12.2 Структуры record
Можно добавить:
```py
record Point:
    x: i16
    y: i16
```
Но это потребует генерации `typedef struct`.

### 12.3 bounds check и debug pragmas
```py
#pragma debug on
#pragma bounds_check on
```
Конвертер вставляет проверки/ассерты в C.

---

## 13) “Золотые правила” написания кода под конвертер

1) **Каждая переменная имеет тип.**
2) **Никаких списков/строк/словарей.** Только фикс-массивы и `cstr`-литералы.
3) **Нет импорта, нет классов, нет исключений.**
4) Вызовы наружу — **только intrinsics**.
5) Буферы — фиксированные, длины — в `u16`, не `int`.
6) Никакой рекурсии, никаких default args.
7) Любое изменение глобальной переменной — `global`.