#include <stdio.h>
#include <string.h>
#include <stdbool.h>

#include "pico/stdlib.h"
#include "pico/cyw43_arch.h"
#include "hardware/gpio.h"

#include "lwip/tcp.h"
#include "lwip/ip4_addr.h"

#include "picowota/reboot.h"

#define WIFI_SSID "asaos"
#define WIFI_PASSWORD "Osh4CsD8M"
#define SERVER_IP_STR "192.168.50.137"
#define SERVER_PORT 9000
#define LED_EXT_PIN 1
#define BUTTON_PIN 15
#define LIGHT_SENSOR_PIN 16

#define WIFI_CONNECT_TIMEOUT_MS 30000
#define TCP_CONNECT_TIMEOUT_MS 6000
#define TCP_MAX_ATTEMPTS 5
#define USER_LOG_INTERVAL_MS 100

typedef struct { struct tcp_pcb *pcb; bool connected; bool failed; } mc_client_state_t;
static mc_client_state_t g_mc = {0};
static ip_addr_t g_srv_addr;

static bool led_state = 0;

static void led_ext_init() {
    led_state = 0;
    gpio_init(LED_EXT_PIN);
    gpio_set_dir(LED_EXT_PIN, GPIO_OUT);
    gpio_put(LED_EXT_PIN, 0);
}

static void led_ext_on() {
    led_state = 1;
    gpio_put(LED_EXT_PIN, 1);
}

static void led_ext_off() {
    led_state = 0;
    gpio_put(LED_EXT_PIN, 0);
}

static void led_ext_toggle() {
    led_state = 1 - led_state;
    gpio_put(LED_EXT_PIN, led_state ? 1 : 0);
}

static void led_blink_pattern(int times, int on_ms, int off_ms) {
    int i;
    for (i = 0; i < times; i++) {
        led_ext_on();
        sleep_ms(on_ms);
        led_ext_off();
        sleep_ms(off_ms);
    }
}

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

static void mc_client_err(void *arg, err_t err);
static err_t mc_client_connected(void *arg, struct tcp_pcb *tpcb, err_t err);

static void mc_client_err(void *arg, err_t err) {
    (void)arg;
    char buf;
    int n = snprintf(buf, sizeof(buf), "[mc] TCP error: %d\n", (int)err);
    if (n > 0 && n < (int)sizeof(buf)) {
        printf("%s", buf);
    }
    g_mc.failed = true;
    g_mc.connected = false;
    g_mc.pcb = NULL;
}

static err_t mc_client_connected(void *arg, struct tcp_pcb *tpcb, err_t err) {
    (void)arg;
    if (err != ERR_OK) {
        char buf;
        int n = snprintf(buf, sizeof(buf), "[mc] connect callback error: %d\n", (int)err);
        if (n > 0 && n < (int)sizeof(buf)) {
            printf("%s", buf);
        }
        g_mc.failed = true;
        g_mc.connected = false;
        return err;
    }
    printf("[mc] TCP connected to server.\n");
    g_mc.pcb = tpcb;
    g_mc.connected = true;
    g_mc.failed = false;
    return ERR_OK;
}

static bool mc_net_send_raw(const char *data, size_t length) {
    if (!(g_mc.connected && g_mc.pcb && !g_mc.failed) || length == 0) {
        return false;
    }
    cyw43_arch_lwip_begin();
    err_t e = tcp_write(g_mc.pcb, data, length, TCP_WRITE_FLAG_COPY);
    if (e == ERR_OK) {
        e = tcp_output(g_mc.pcb);
    }
    cyw43_arch_lwip_end();
    if (e != ERR_OK) {
        printf("[mc] mc_net_send_raw error\n");
        g_mc.failed = true;
        g_mc.connected = false;
        mc_client_close(&g_mc);
        return false;
    }
    return true;
}

static bool mc_net_send_line(const char *line) {
    if (!line || line == '\0') return false;
    char buf;
    int n = snprintf(buf, sizeof(buf), "%s\n", line);
    if (n <= 0 || n >= (int)sizeof(buf)) return false;
    return mc_net_send_raw(buf, (size_t)n);
}

static void mc_net_shutdown() {
    mc_client_close(&g_mc);
}

static bool mc_net_init_wifi_and_addr() {
    printf("[mc] Wi-Fi: SSID=\"%s\"\n", WIFI_SSID);
    if (cyw43_arch_init() != 0) {
        return false;
    }
    cyw43_arch_enable_sta_mode();
    int wifi_err = cyw43_arch_wifi_connect_timeout_ms(WIFI_SSID, WIFI_PASSWORD, CYW43_AUTH_WPA2_AES_PSK, WIFI_CONNECT_TIMEOUT_MS);
    if (wifi_err != 0) {
        return false;
    }
    printf("[mc] Wi-Fi connected.\n");
    ip4_addr_t addr4;
    ip4addr_aton(SERVER_IP_STR, &addr4);
    ip_addr_copy_from_ip4(g_srv_addr, addr4);
    g_mc.pcb = NULL;
    g_mc.connected = false;
    g_mc.failed = false;
    return true;
}

static bool mc_net_is_connected() {
    return g_mc.connected && g_mc.pcb && !g_mc.failed;
}

static bool mc_net_connect_once_with_timeout() {
    mc_client_close(&g_mc);
    g_mc.pcb = NULL;
    cyw43_arch_lwip_begin();
    g_mc.pcb = tcp_new_ip_type(IPADDR_TYPE_V4);
    cyw43_arch_lwip_end();
    if (!g_mc.pcb) {
        g_mc.failed = true;
        g_mc.connected = false;
        return false;
    }
    g_mc.connected = false;
    g_mc.failed = false;
    char buf;
    int n = snprintf(buf, sizeof(buf), "[mc] tcp_connect to %s:%d...\n", SERVER_IP_STR, SERVER_PORT);
    if (n > 0 && n < (int)sizeof(buf)) {
        printf("%s", buf);
    }
    cyw43_arch_lwip_begin();
    tcp_arg(g_mc.pcb, &g_mc);
    tcp_err(g_mc.pcb, mc_client_err);
    err_t e = tcp_connect(g_mc.pcb, &g_srv_addr, SERVER_PORT, mc_client_connected);
    cyw43_arch_lwip_end();
    if (e != ERR_OK) {
        char buf2;
        int n2 = snprintf(buf2, sizeof(buf2), "[mc] tcp_connect error: %d\n", (int)e);
        if (n2 > 0 && n2 < (int)sizeof(buf2)) {
            printf("%s", buf2);
        }
        g_mc.failed = true;
        g_mc.connected = false;
        mc_client_close(&g_mc);
        return false;
    }
    absolute_time_t start = get_absolute_time();
    while (!g_mc.connected && !g_mc.failed) {
        int32_t elapsed_ms = (int32_t)(to_ms_since_boot(get_absolute_time()) - to_ms_since_boot(start));
        if (elapsed_ms >= TCP_CONNECT_TIMEOUT_MS) {
            printf("[mc] TCP connect timeout (%d ms)\n", TCP_CONNECT_TIMEOUT_MS);
            g_mc.failed = true;
            g_mc.connected = false;
            mc_client_close(&g_mc);
            return false;
        }
        sleep_ms(10);
    }
    if (g_mc.connected) {
        printf("[mc] TCP connect attempt SUCCESS\n");
        return true;
    }
    g_mc.failed = true;
    g_mc.connected = false;
    mc_client_close(&g_mc);
    return false;
}

static bool mc_net_connect_with_retries() {
    int attempt;
    for (attempt = 1; attempt <= TCP_MAX_ATTEMPTS; attempt++) {
        char buf;
        int n = snprintf(buf, sizeof(buf), "[mc] Attempt %d/%d to connect to server...\n", attempt, TCP_MAX_ATTEMPTS);
        if (n > 0 && n < (int)sizeof(buf)) {
            printf("%s", buf);
        }
        bool ok = mc_net_connect_once_with_timeout();
        if (ok) {
            char buf2;
            int n2 = snprintf(buf2, sizeof(buf2), "[mc] Connected on attempt %d\n", attempt);
            if (n2 > 0 && n2 < (int)sizeof(buf2)) {
                printf("%s\n", buf2);
            } else {
                printf("[mc] Connected on attempt %d\n", attempt);
            }
            return true;
        }
        if (attempt < TCP_MAX_ATTEMPTS) {
            printf("[mc] Will retry in 1 second...\n");
            sleep_ms(1000);
        }
    }
    char buf3;
    int n3 = snprintf(buf3, sizeof(buf3), "[mc] All %d attempts to connect FAILED\n", TCP_MAX_ATTEMPTS);
    if (n3 > 0 && n3 < (int)sizeof(buf3)) {
        printf("%s", buf3);
    }
    return false;
}

static void button_init() {
    gpio_init(BUTTON_PIN);
    gpio_set_dir(BUTTON_PIN, GPIO_IN);
    gpio_pull_up(BUTTON_PIN);
}

static bool button_pressed_edge() {
    static bool prev_pressed = false;
    bool cur_pressed = (gpio_get(BUTTON_PIN) == 0);
    bool edge = cur_pressed && !prev_pressed;
    prev_pressed = cur_pressed;
    return edge;
}

static void user_setup() {
    button_init();
    gpio_init(LIGHT_SENSOR_PIN);
    gpio_set_dir(LIGHT_SENSOR_PIN, GPIO_IN);
    gpio_pull_up(LIGHT_SENSOR_PIN);
    mc_net_send_line("[user] Session start");
    printf("[user] Light sensor initialized\n");
}

static void user_loop() {
    static uint32_t next_log_time = 0;
    static int log_counter = 0;
    bool light = gpio_get(LIGHT_SENSOR_PIN);
    uint32_t now = to_ms_since_boot(get_absolute_time());
    if (button_pressed_edge()) {
        mc_net_send_line("[user] Button pressed on GP15, rebooting to bootloader...");
        sleep_ms(200);
        mc_net_shutdown();
        led_blink_pattern(4, 120, 120);
        printf("[user] Jump to bootloader\n");
        sleep_ms(200);
        picowota_reboot(true);
        return;
    }
    if (mc_net_is_connected() && now >= next_log_time) {
        char line;
        int n = snprintf(line, sizeof(line), "Light status = %d. Log number = %d.", light ? 1 : 0, log_counter);
        if (n > 0 && n < (int)sizeof(line)) {
            if (mc_net_send_line(line)) {
                led_ext_toggle();
                log_counter += 1;
            }
        }
        next_log_time = now + USER_LOG_INTERVAL_MS;
    }
}

int main() {
    stdio_init_all();
    printf("stdio_init_all()\n");
    led_ext_init();
    led_blink_pattern(3, 80, 80);
    if (!mc_net_init_wifi_and_addr()) {
        led_blink_pattern(8, 80, 80);
        mc_net_shutdown();
        sleep_ms(500);
        picowota_reboot(true);
        return 0;
    }
    led_blink_pattern(3, 250, 200);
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
        sleep_ms(10);
        cyw43_arch_poll();
    }
    return 0;
}