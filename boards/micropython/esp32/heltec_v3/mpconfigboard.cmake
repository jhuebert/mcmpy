# MicroPython board definition for Heltec LoRa 32 V3 (ESP32-S3, 8 MB flash,
# no PSRAM). Uses the UART REPL via the onboard CP2102 USB-serial bridge.
set(IDF_TARGET esp32s3)
set(SDKCONFIG_DEFAULTS
    boards/sdkconfig.base
    boards/sdkconfig.ble
    ${CMAKE_CURRENT_LIST_DIR}/sdkconfig.board
    boards/sdkconfig.flash_qio_80m
)

# 3 MB factory app partition (connected image ~1.9 MB) for growth headroom;
# LittleFS expands to all remaining physical flash.
file(WRITE "${CMAKE_BINARY_DIR}/sdkconfig.mcmpy_partition"
    "CONFIG_PARTITION_TABLE_CUSTOM_FILENAME=\"${CMAKE_CURRENT_LIST_DIR}/partitions.csv\"\n")
list(APPEND SDKCONFIG_DEFAULTS "${CMAKE_BINARY_DIR}/sdkconfig.mcmpy_partition")
