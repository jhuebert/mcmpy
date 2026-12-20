#define MICROPY_HW_BOARD_NAME "Heltec LoRa 32 V4 R8"
#define MICROPY_HW_MCU_NAME "ESP32-S3"

// Native USB-CDC is used for the REPL; UART0 pins 43/44 stay free.

#define MICROPY_HW_I2C0_SCL (18)
#define MICROPY_HW_I2C0_SDA (17)

#define MICROPY_HW_SPI1_MOSI (10)
#define MICROPY_HW_SPI1_MISO (11)
#define MICROPY_HW_SPI1_SCK  (9)
