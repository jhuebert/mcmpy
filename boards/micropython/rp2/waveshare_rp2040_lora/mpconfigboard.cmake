# MicroPython board definition for Waveshare RP2040-LoRa (2 MB flash).
set(PICO_BOARD "pico")
set(PICO_PLATFORM "rp2040")
if(NOT DEFINED MICROPY_HW_FLASH_STORAGE_BYTES)
    set(MICROPY_HW_FLASH_STORAGE_BYTES 1409024)  # 1376 KB LittleFS; rest firmware
endif()
