#define MICROPY_HW_BOARD_NAME "Heltec LoRa 32 V3"
#define MICROPY_HW_MCU_NAME "ESP32-S3"

// The board uses an external USB-UART bridge, not native USB CDC.
#define MICROPY_HW_ENABLE_UART_REPL (1)

#define MICROPY_HW_I2C0_SCL (18)
#define MICROPY_HW_I2C0_SDA (17)
