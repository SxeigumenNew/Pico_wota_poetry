cmake_minimum_required(VERSION 3.13)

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
    ${PICO_SDK_PATH}/../picowota
    ${CMAKE_BINARY_DIR}/picowota_build
)

picowota_build_combined(firmware)