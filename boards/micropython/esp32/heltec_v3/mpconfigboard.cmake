# MicroPython board definition for Heltec LoRa 32 V3 (ESP32-S3, 8 MB flash,
# no PSRAM). Uses the UART REPL via the onboard CP2102 USB-serial bridge.
set(IDF_TARGET esp32s3)
set(SDKCONFIG_DEFAULTS
    boards/sdkconfig.base
    boards/sdkconfig.ble
    ${CMAKE_CURRENT_LIST_DIR}/sdkconfig.board
    boards/sdkconfig.flash_qio_80m
)
