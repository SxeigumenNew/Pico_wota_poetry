file(REMOVE_RECURSE
  "firmware.bin"
  "firmware_hdr.bin"
  "picowota_firmware.bin"
  "picowota_firmware.elf"
  "picowota_firmware.uf2"
)

# Per-language clean rules from dependency scanning.
foreach(lang )
  include(CMakeFiles/picowota_firmware.dir/cmake_clean_${lang}.cmake OPTIONAL)
endforeach()
