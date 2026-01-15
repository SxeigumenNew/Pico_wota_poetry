# Distributed under the OSI-approved BSD 3-Clause License.  See accompanying
# file Copyright.txt or https://cmake.org/licensing for details.

cmake_minimum_required(VERSION 3.5)

file(MAKE_DIRECTORY
  "/home/sxeigumen/PycharmProjects/PicoAir_wota_vers/pico_c/pico-sdk-wota/tools/elf2uf2"
  "/home/sxeigumen/PycharmProjects/PicoAir_wota_vers/pico_py/project_py/build/elf2uf2"
  "/home/sxeigumen/PycharmProjects/PicoAir_wota_vers/pico_py/project_py/build/elf2uf2"
  "/home/sxeigumen/PycharmProjects/PicoAir_wota_vers/pico_py/project_py/build/elf2uf2/tmp"
  "/home/sxeigumen/PycharmProjects/PicoAir_wota_vers/pico_py/project_py/build/elf2uf2/src/ELF2UF2Build-stamp"
  "/home/sxeigumen/PycharmProjects/PicoAir_wota_vers/pico_py/project_py/build/elf2uf2/src"
  "/home/sxeigumen/PycharmProjects/PicoAir_wota_vers/pico_py/project_py/build/elf2uf2/src/ELF2UF2Build-stamp"
)

set(configSubDirs )
foreach(subDir IN LISTS configSubDirs)
    file(MAKE_DIRECTORY "/home/sxeigumen/PycharmProjects/PicoAir_wota_vers/pico_py/project_py/build/elf2uf2/src/ELF2UF2Build-stamp/${subDir}")
endforeach()
if(cfgdir)
  file(MAKE_DIRECTORY "/home/sxeigumen/PycharmProjects/PicoAir_wota_vers/pico_py/project_py/build/elf2uf2/src/ELF2UF2Build-stamp${cfgdir}") # cfgdir has leading slash
endif()
