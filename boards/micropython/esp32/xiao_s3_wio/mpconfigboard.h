#define MICROPY_HW_BOARD_NAME "Seeed XIAO ESP32S3 + Wio-SX1262"
#define MICROPY_HW_MCU_NAME "ESP32-S3"

// USB Serial/JTAG console instead of TinyUSB CDC, so esptool can
// auto-reset into ROM download mode over CDC line states with no
// BOOT button press. The hardware UART is left free.
#define MICROPY_HW_ENABLE_USBDEV 0
#define MICROPY_HW_USB_CDC 0

#define MICROPY_HW_I2C0_SCL (6)
#define MICROPY_HW_I2C0_SDA (5)

#define MICROPY_HW_SPI1_MOSI (9)
#define MICROPY_HW_SPI1_MISO (8)
#define MICROPY_HW_SPI1_SCK  (7)
