#include <stdio.h>
#include <string.h>
#include <stdbool.h>

#include "pico/stdlib.h"
#include "pico/cyw43_arch.h"
#include "hardware/gpio.h"
#include "hardware/i2c.h"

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

// IP и порт сервера логов
#ifndef SERVER_IP_STR
#define SERVER_IP_STR       "192.168.50.137"
#endif

#ifndef SERVER_PORT
#define SERVER_PORT         9000
#endif

// Служебный светодиод (мигает при отправке по TCP)
#ifndef LED_EXT_PIN
#define LED_EXT_PIN         1                  // GP1
#endif

// Кнопка для входа в бутлоадер
#ifndef BUTTON_PIN
#define BUTTON_PIN          15                 // GP15
#endif

// =====================================================================
//                    НОВАЯ ЗАДАЧА: MOD 9 CALC + LCD1602 + 7SEG
// =====================================================================

// Кнопки
#define BTN_MODE_PIN        10  // GP10: переключение режима SUM/MULT
#define BTN_INC_PIN         11  // GP11: выбор числа 0..8 (инкремент)
#define BTN_STEP_PIN        12  // GP12: шаги (A -> B -> RESULT(с точкой) -> A ...)
#define BTN_SEND_PIN        13  // GP13: отправить результат + имя операции на сервер

// 7-seg 5161AS (общий анод) — пины сегментов на Pico
// Порядок: a b c d e f g dp
static const uint SEG_PINS[8] = {
    2, // a
    3, // b
    4, // c
    5, // d
    6, // e
    7, // f
    8, // g
    9  // dp
};

// LCD1602A по I2C (обычно через "платку" PCF8574)
#define LCD_I2C             i2c1
#define LCD_SDA_PIN         18
#define LCD_SCL_PIN         19
#define LCD_ADDR            0x27  // часто 0x27 или 0x3F
#define LCD_I2C_BAUD        100000

// =====================================================================
//                         ВСПОМОГАТЕЛЬНЫЕ ФУНКЦИИ LED (служебный GP1)
// =====================================================================

static void led_ext_init(void) {
    gpio_init(LED_EXT_PIN);
    gpio_set_dir(LED_EXT_PIN, GPIO_OUT);
    gpio_put(LED_EXT_PIN, 0);
}

static inline void led_ext_toggle(void) {
    gpio_put(LED_EXT_PIN, !gpio_get(LED_EXT_PIN));
}

static void led_blink_pattern(int times, int on_ms, int off_ms) {
    for (int i = 0; i < times; i++) {
        gpio_put(LED_EXT_PIN, 1);
        sleep_ms(on_ms);
        gpio_put(LED_EXT_PIN, 0);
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
static ip_addr_t g_srv_addr;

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
        30000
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

static bool mc_net_connect_once_with_timeout(void) {
    mc_client_close(&g_mc);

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

    absolute_time_t start = get_absolute_time();
    while (!g_mc.connected && !g_mc.failed) {
        sleep_ms(50);
        int32_t elapsed_ms =
            to_ms_since_boot(get_absolute_time()) -
            to_ms_since_boot(start);
        if (elapsed_ms > 6000) {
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

static bool mc_net_connect_with_retries(void) {
    for (int attempt = 1; attempt <= 5; attempt++) {
        printf("[mc] Attempt %d/%d to connect to server...\n", attempt, 5);

        bool ok = mc_net_connect_once_with_timeout();
        if (ok) {
            printf("[mc] Connected on attempt %d\n", attempt);
            return true;
        }

        if (attempt < 5) {
            printf("[mc] Will retry in 1 second...\n");
            sleep_ms(1000);
        }
    }

    printf("[mc] All attempts to connect FAILED\n");
    return false;
}

static inline bool mc_net_is_connected(void) {
    return g_mc.connected && g_mc.pcb && !g_mc.failed;
}

static bool mc_net_send_raw(const void *data, size_t len) {
    if (!mc_net_is_connected() || !len) return false;

    cyw43_arch_lwip_begin();
    err_t err = tcp_write(g_mc.pcb, data, len, TCP_WRITE_FLAG_COPY);
    if (err == ERR_OK) err = tcp_output(g_mc.pcb);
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
    if (n <= 0 || n >= (int)sizeof(buf)) return false;
    return mc_net_send_raw(buf, (size_t)n);
}

static void mc_net_shutdown(void) {
    mc_client_close(&g_mc);
    cyw43_arch_deinit();
}

// =====================================================================
//                              7-SEG (5161AS, CA)
// =====================================================================

static const uint8_t DIGITS[10][8] = {
    {1,1,1,1,1,1,0,0}, // 0
    {0,1,1,0,0,0,0,0}, // 1
    {1,1,0,1,1,0,1,0}, // 2
    {1,1,1,1,0,0,1,0}, // 3
    {0,1,1,0,0,1,1,0}, // 4
    {1,0,1,1,0,1,1,0}, // 5
    {1,0,1,1,1,1,1,0}, // 6
    {1,1,1,0,0,0,0,0}, // 7
    {1,1,1,1,1,1,1,0}, // 8
    {1,1,1,1,0,1,1,0}  // 9
};

static void seg_init(void) {
    for (int i = 0; i < 8; i++) {
        gpio_init(SEG_PINS[i]);
        gpio_set_dir(SEG_PINS[i], GPIO_OUT);
        gpio_put(SEG_PINS[i], 1); // OFF (общий анод)
    }
}

static void seg_display_digit_dp(int d, bool dp_on) {
    if (d < 0) d = 0;
    if (d > 9) d = 9;

    for (int i = 0; i < 7; i++) {
        // общий анод: сегмент включён => GPIO=0
        gpio_put(SEG_PINS[i], DIGITS[d][i] ? 0 : 1);
    }
    // dp:
    gpio_put(SEG_PINS[7], dp_on ? 0 : 1);
}

// =====================================================================
//                           LCD1602 I2C (PCF8574)
// =====================================================================
//
// Раскладка битов PCF8574 (очень типовая):
//  P0=RS, P1=RW, P2=E, P3=Backlight, P4=D4, P5=D5, P6=D6, P7=D7
//
#define LCD_RS  (1u << 0)
#define LCD_RW  (1u << 1)
#define LCD_E   (1u << 2)
#define LCD_BL  (1u << 3)
#define LCD_D4  (1u << 4)

static uint8_t g_lcd_backlight = LCD_BL;

static void lcd_i2c_write_byte(uint8_t v) {
    i2c_write_blocking(LCD_I2C, LCD_ADDR, &v, 1, false);
}

static void lcd_pulse_enable(uint8_t v) {
    lcd_i2c_write_byte(v | LCD_E | g_lcd_backlight);
    sleep_us(1);
    lcd_i2c_write_byte((v & (uint8_t)~LCD_E) | g_lcd_backlight);
    sleep_us(50);
}

static void lcd_write4(uint8_t nibble_with_ctrl) {
    lcd_i2c_write_byte(nibble_with_ctrl | g_lcd_backlight);
    lcd_pulse_enable(nibble_with_ctrl);
}

static void lcd_send(uint8_t val, bool rs) {
    uint8_t ctrl = rs ? LCD_RS : 0; // RW всегда 0
    uint8_t hi = (uint8_t)((val & 0xF0) | ctrl);
    uint8_t lo = (uint8_t)(((val << 4) & 0xF0) | ctrl);

    // hi nibble -> D4..D7 == P4..P7 (мы уже кладём в верхнюю тетрадку)
    lcd_write4(hi);
    lcd_write4(lo);
}

static void lcd_cmd(uint8_t cmd) { lcd_send(cmd, false); }
static void lcd_data(uint8_t dat) { lcd_send(dat, true); }

static void lcd_clear(void) {
    lcd_cmd(0x01);
    sleep_ms(2);
}

static void lcd_goto(uint8_t col, uint8_t row) {
    static const uint8_t row_addr[] = {0x00, 0x40, 0x14, 0x54};
    lcd_cmd((uint8_t)(0x80 | (row_addr[row] + col)));
}

static void lcd_print(const char *s) {
    while (s && *s) lcd_data((uint8_t)*s++);
}

static void lcd_init(void) {
    i2c_init(LCD_I2C, LCD_I2C_BAUD);
    gpio_set_function(LCD_SDA_PIN, GPIO_FUNC_I2C);
    gpio_set_function(LCD_SCL_PIN, GPIO_FUNC_I2C);
    gpio_pull_up(LCD_SDA_PIN);
    gpio_pull_up(LCD_SCL_PIN);

    sleep_ms(50);

    // Входим в 4-bit режим по даташиту HD44780 (через экспандер)
    // Шлём 0x03 три раза, потом 0x02
    lcd_write4(0x30);
    sleep_ms(5);
    lcd_write4(0x30);
    sleep_us(150);
    lcd_write4(0x30);
    sleep_us(150);
    lcd_write4(0x20); // 4-bit
    sleep_us(150);

    lcd_cmd(0x28); // 4-bit, 2 lines, 5x8
    lcd_cmd(0x0C); // display ON, cursor OFF
    lcd_cmd(0x06); // entry mode
    lcd_clear();
}

// =====================================================================
//                                BUTTONS (edge + debounce)
// =====================================================================

typedef struct {
    uint pin;
    bool prev_pressed;
    uint32_t last_ms;
} btn_t;

static void btn_init(btn_t *b, uint pin) {
    b->pin = pin;
    b->prev_pressed = false;
    b->last_ms = 0;

    gpio_init(pin);
    gpio_set_dir(pin, GPIO_IN);
    gpio_pull_up(pin); // активный 0 (на GND)
}

static bool btn_edge(btn_t *b) {
    // debounce ~30ms
    uint32_t now = to_ms_since_boot(get_absolute_time());
    bool pressed = (gpio_get(b->pin) == 0);

    bool edge = false;
    if (pressed && !b->prev_pressed) {
        if (now - b->last_ms >= 30) {
            edge = true;
            b->last_ms = now;
        }
    }
    b->prev_pressed = pressed;
    return edge;
}

// =====================================================================
//                          USER LOGIC: MOD9 CALC
// =====================================================================

typedef enum { MODE_SUM = 0, MODE_MULT = 1 } op_mode_t;
typedef enum { STEP_A = 0, STEP_B = 1, STEP_RESULT = 2 } step_t;

static btn_t g_btn_boot;
static btn_t g_btn_mode;
static btn_t g_btn_inc;
static btn_t g_btn_step;
static btn_t g_btn_send;

static op_mode_t g_mode = MODE_SUM;
static step_t    g_step = STEP_A;

static int g_a = 0;
static int g_b = 0;
static int g_r = 0;

static int mod9_sum(int a, int b)  { return (a + b) % 9; }
static int mod9_mult(int a, int b) { return (a * b) % 9; }

static void lcd_show_mode(void) {
    lcd_goto(0, 0);
    lcd_print("MODE:           "); // очистка хвоста
    lcd_goto(6, 0);
    if (g_mode == MODE_MULT) lcd_print("MULT");
    else                    lcd_print("SUM ");

    // (вторая строка — чисто для удобства; не мешает требованиям)
    char line[17];
    memset(line, ' ', 16);
    line[16] = 0;

    // STEP marker
    if (g_step == STEP_A) {
        snprintf(line, 17, "A=%d         ", g_a);
    } else if (g_step == STEP_B) {
        snprintf(line, 17, "B=%d         ", g_b);
    } else {
        snprintf(line, 17, "R=%d (mod9)   ", g_r);
    }

    lcd_goto(0, 1);
    lcd_print(line);
}

static void recompute_result(void) {
    if (g_mode == MODE_MULT) g_r = mod9_mult(g_a, g_b);
    else                    g_r = mod9_sum(g_a, g_b);
}

static void show_7seg_current(void) {
    if (g_step == STEP_A) {
        seg_display_digit_dp(g_a, false);
    } else if (g_step == STEP_B) {
        seg_display_digit_dp(g_b, false);
    } else {
        seg_display_digit_dp(g_r, true); // результат с точкой
    }
}

// Вызывается один раз после успешного Wi-Fi и TCP
static void user_setup(void) {
    // init 7seg + lcd
    seg_init();
    lcd_init();

    // buttons
    btn_init(&g_btn_boot, BUTTON_PIN);   // бутлоадер GP15
    btn_init(&g_btn_mode, BTN_MODE_PIN); // режим
    btn_init(&g_btn_inc,  BTN_INC_PIN);  // числа
    btn_init(&g_btn_step, BTN_STEP_PIN); // шаги
    btn_init(&g_btn_send, BTN_SEND_PIN); // отправка

    g_mode = MODE_SUM;
    g_step = STEP_A;
    g_a = 0; g_b = 0; g_r = 0;

    lcd_show_mode();
    show_7seg_current();

    mc_net_send_line("[user] Session start (MOD9 calc)");
}

// Вызывается в бесконечном цикле
static void user_loop(void) {
    // 1) Бутлоадер по GP15 (как раньше)
    if (btn_edge(&g_btn_boot)) {
        mc_net_send_line("[user] Boot button pressed, rebooting to bootloader...");
        sleep_ms(200);
        mc_net_shutdown();
        led_blink_pattern(4, 120, 120);
        sleep_ms(200);
        picowota_reboot(true);
    }

    // 2) Переключение режима (GP10)
    if (btn_edge(&g_btn_mode)) {
        g_mode = (g_mode == MODE_SUM) ? MODE_MULT : MODE_SUM;
        if (g_step == STEP_RESULT) recompute_result();
        lcd_show_mode();
        show_7seg_current();
    }

    // 3) Инкремент числа (GP11) — только на шагах выбора A/B
    if (btn_edge(&g_btn_inc)) {
        if (g_step == STEP_A) {
            g_a = (g_a + 1) % 9; // 0..8
        } else if (g_step == STEP_B) {
            g_b = (g_b + 1) % 9;
        }
        if (g_step == STEP_RESULT) recompute_result();
        lcd_show_mode();
        show_7seg_current();
    }

    // 4) Шаги (GP12): A -> B -> RESULT -> A ...
    if (btn_edge(&g_btn_step)) {
        if (g_step == STEP_A) {
            g_step = STEP_B;
        } else if (g_step == STEP_B) {
            g_step = STEP_RESULT;
            recompute_result();
        } else {
            // STEP_RESULT -> STEP_A (сброс выбора на первый)
            g_step = STEP_A;
        }
        lcd_show_mode();
        show_7seg_current();
    }

    // 5) Отправка результата и операции (GP13)
    if (btn_edge(&g_btn_send)) {
        // по смыслу отправляем только когда результат уже показан
        if (g_step == STEP_RESULT && mc_net_is_connected()) {
            char line[128];
            const char *op = (g_mode == MODE_MULT) ? "MULT" : "SUM";
            // формат: "SUM 3 7 = 1 (mod 9)"
            snprintf(line, sizeof(line), "%s %d %d = %d (mod 9)", op, g_a, g_b, g_r);
            if (mc_net_send_line(line)) {
                led_ext_toggle();
            }
        } else if (g_step != STEP_RESULT && mc_net_is_connected()) {
            // если нажали раньше времени — всё равно не молчим
            mc_net_send_line("[user] Send pressed, but result not selected (press GP12 until result)");
            led_ext_toggle();
        }
    }

    sleep_ms(5);
}

// =====================================================================
//                                 MAIN
// =====================================================================

int main() {
    stdio_init_all();
    led_ext_init();
    led_blink_pattern(3, 80, 80);

    // 1) Wi-Fi
    if (!mc_net_init_wifi_and_addr()) {
        led_blink_pattern(8, 80, 80);
        mc_net_shutdown();
        sleep_ms(500);
        picowota_reboot(true);
        return 0;
    }
    led_blink_pattern(3, 250, 200);

    // 2) TCP connect with retries
    if (!mc_net_connect_with_retries()) {
        mc_net_send_line("[user] Failed to connect to log server, going to bootloader...");
        sleep_ms(200);
        led_blink_pattern(6, 120, 120);
        mc_net_shutdown();
        sleep_ms(500);
        picowota_reboot(true);
        return 0;
    }
    led_blink_pattern(2, 200, 200);

    user_setup();

    while (true) {
        user_loop();
    }

    return 0;
}
