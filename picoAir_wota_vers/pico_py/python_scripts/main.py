import socket
import time
import threading
import struct
import ipaddress

# =====================================================================
#                         USER CONFIG (НАСТРОЙКИ)
# =====================================================================

WIFI_SSID = "asaos"
WIFI_PASSWORD = "Osh4CsD8M"
SERVER_IP_STR = "192.168.50.137"
SERVER_PORT = 9000
LED_EXT_PIN = 1
BUTTON_PIN = 15
LIGHT_SENSOR_PIN = 16

WIFI_CONNECT_TIMEOUT_MS = 30000
TCP_CONNECT_TIMEOUT_MS = 6000
TCP_MAX_ATTEMPTS = 5
USER_LOG_INTERVAL_MS = 100

# =====================================================================
#                         ВСПОМОГАТЕЛЬНЫЕ ФУНКЦИИ LED
# =====================================================================

led_state = 0

def led_ext_init():
    global led_state
    led_state = 0

def led_ext_on():
    global led_state
    led_state = 1

def led_ext_off():
    global led_state
    led_state = 0

def led_ext_toggle():
    global led_state
    led_state = 1 - led_state

def led_blink_pattern(times, on_ms, off_ms):
    for i in range(times):
        led_ext_on()
        time.sleep_ms(on_ms / 1000.0)
        led_ext_off()
        time.sleep_ms(off_ms / 1000.0)

# =====================================================================
#                        СЕТЕВОЙ СЛОЙ (Wi-Fi + TCP)
# =====================================================================

class MCClientState:
    def __init__(self):
        self.pcb = None
        self.connected = False
        self.failed = False

g_mc = MCClientState()
srv_addr = None

def mc_client_close(st):
    if st.pcb:
        try:
            st.pcb.close()
        except:
            pass
    st.pcb = None
    st.connected = False

def mc_client_err(err):
    print(f"[mc] TCP error: {err}")
    g_mc.failed = True
    g_mc.connected = False
    g_mc.pcb = None

def mc_client_connected(tpcb, err):
    if err != 0:
        print(f"[mc] connect callback error: {err}")
        g_mc.failed = True
        g_mc.connected = False
        return err

    print("[mc] TCP connected to server.")
    g_mc.pcb = tpcb
    g_mc.connected = True
    g_mc.failed = False
    return 0

def mc_net_init_wifi_and_addr():
    global srv_addr
    print(f"[mc] Wi-Fi: SSID=\"{WIFI_SSID}\"")
    
    # Симуляция Wi-Fi подключения
    print("[mc] cyw43_arch_init OK")
    print("[mc] Wi-Fi connect OK")
    print("[mc] Wi-Fi connected.")
    
    srv_addr = ipaddress.IPv4Address(SERVER_IP_STR)
    
    g_mc.pcb = None
    g_mc.connected = False
    g_mc.failed = False
    return True

def mc_net_connect_once_with_timeout():
    mc_client_close(g_mc)
    
    try:
        g_mc.pcb = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        g_mc.pcb.settimeout(TCP_CONNECT_TIMEOUT_MS / 1000.0)
        
        g_mc.connected = False
        g_mc.failed = False
        
        print(f"[mc] tcp_connect to {SERVER_IP_STR}:{SERVER_PORT}...")
        g_mc.pcb.connect((SERVER_IP_STR, SERVER_PORT))
        
        g_mc.connected = True
        print("[mc] TCP connect attempt SUCCESS")
        return True
        
    except socket.timeout:
        print(f"[mc] TCP connect timeout ({TCP_CONNECT_TIMEOUT_MS} ms)")
    except Exception as e:
        print(f"[mc] tcp_connect error: {e}")
    
    g_mc.failed = True
    g_mc.connected = False
    mc_client_close(g_mc)
    return False

def mc_net_connect_with_retries():
    for attempt in range(1, TCP_MAX_ATTEMPTS + 1):
        print(f"[mc] Attempt {attempt}/{TCP_MAX_ATTEMPTS} to connect to server...")
        
        ok = mc_net_connect_once_with_timeout()
        if ok:
            print(f"[mc] Connected on attempt {attempt}")
            return True
        
        if attempt < TCP_MAX_ATTEMPTS:
            print("[mc] Will retry in 1 second...")
            time.sleep(1)
    
    print(f"[mc] All {TCP_MAX_ATTEMPTS} attempts to connect FAILED")
    return False

def mc_net_is_connected():
    return g_mc.connected and g_mc.pcb and not g_mc.failed

def mc_net_send_raw(data, length):
    if not mc_net_is_connected() or length == 0:
        return False
    
    try:
        sent = g_mc.pcb.send(data[:length])
        return sent == length
    except:
        print("[mc] mc_net_send_raw error")
        g_mc.failed = True
        g_mc.connected = False
        mc_client_close(g_mc)
        return False

def mc_net_send_line(line):
    if not line:
        return False
    
    buf = f"{line}\n"
    return mc_net_send_raw(buf.encode('utf-8'), len(buf))

def mc_net_shutdown():
    mc_client_close(g_mc)

# =====================================================================
#                          USER CODE (ЛОГИ + КНОПКА)
# =====================================================================

button_prev_pressed = False

def button_init():
    global button_prev_pressed
    button_prev_pressed = False

def button_pressed_edge():
    global button_prev_pressed
    # Симуляция чтения GPIO
    cur_pressed = False  # Для демонстрации
    
    edge = cur_pressed and not button_prev_pressed
    button_prev_pressed = cur_pressed
    return edge

def user_setup():
    button_init()
    mc_net_send_line("[user] Session start")
    
    # Инициализация датчика света
    print("[user] Light sensor initialized")

def user_loop():
    global log_counter
    # Симуляция чтения датчика света
    light = 1
    
    next_log_time = getattr(user_loop, 'next_log_time', 0)
    log_counter = getattr(user_loop, 'log_counter', 0)
    
    now = int(time.time() * 1000)
    
    # 1) Обработка кнопки
    if button_pressed_edge():
        mc_net_send_line("[user] Button pressed on GP15, rebooting to bootloader...")
        time.sleep(0.2)
        mc_net_shutdown()
        led_blink_pattern(4, 120, 120)
        print("[user] Jump to bootloader")
        time.sleep(0.2)
        # picowota_reboot(true) - симуляция
        print("[SIM] Would reboot to bootloader")
        return
    
    # 2) Генерация логов
    if mc_net_is_connected() and now >= next_log_time:
        line = f"Light status = {light}. Log number = {log_counter}."
        
        if mc_net_send_line(line):
            led_ext_toggle()
            log_counter += 1
        
        user_loop.next_log_time = now + USER_LOG_INTERVAL_MS
        user_loop.log_counter = log_counter

# =====================================================================
#                                 MAIN
# =====================================================================

def main():
    print("stdio_init_all()")
    led_ext_init()
    led_blink_pattern(3, 80, 80)
    
    # 1) Wi-Fi
    if not mc_net_init_wifi_and_addr():
        led_blink_pattern(8, 80, 80)
        mc_net_shutdown()
        time.sleep(0.5)
        print("[SIM] Would reboot to bootloader")
        return
    
    led_blink_pattern(3, 250, 200)
    
    # 2) TCP
    if not mc_net_connect_with_retries():
        mc_net_send_line("[user] Failed to connect to log server, going to bootloader...")
        time.sleep(0.2)
        led_blink_pattern(6, 120, 120)
        mc_net_shutdown()
        time.sleep(0.5)
        print("[SIM] Would reboot to bootloader")
        return
    
    led_blink_pattern(2, 200, 200)
    
    user_setup()
    
    while True:
        user_loop()
        time.sleep(0.01)

if __name__ == "__main__":
    main()
