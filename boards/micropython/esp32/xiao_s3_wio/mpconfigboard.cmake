# MicroPython board definition for Seeed XIAO ESP32-S3 + Wio-SX1262.
# 8 MB flash (auto-detected; also supports 16 MB XIAO ESP32S3 Plus), 8 MB
# octal PSRAM, native USB-CDC REPL, Wi-Fi + BLE.
set(IDF_TARGET esp32s3)
set(SDKCONFIG_DEFAULTS
    boards/sdkconfig.base
    boards/sdkconfig.ble
    boards/sdkconfig.spiram_quad
    boards/sdkconfig.flash_qio_80m
    boards/sdkconfig.240mhz
    boards/sdkconfig.spiram_oct
    ${CMAKE_CURRENT_LIST_DIR}/sdkconfig.board
)

# 3 MB factory app partition (connected image ~1.9 MB) for growth headroom;
# LittleFS expands to all remaining physical flash (8 MB or 16 MB).
file(WRITE "${CMAKE_BINARY_DIR}/sdkconfig.mcmpy_partition"
    "CONFIG_PARTITION_TABLE_CUSTOM_FILENAME=\"${CMAKE_CURRENT_LIST_DIR}/partitions.csv\"\n")
list(APPEND SDKCONFIG_DEFAULTS "${CMAKE_BINARY_DIR}/sdkconfig.mcmpy_partition")
