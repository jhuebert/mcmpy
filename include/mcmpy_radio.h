/*
 * mcmpy radio HAL + SX1262 driver.
 *
 * The HAL is deliberately tiny so the same driver runs on ESP32, RP2, STM32
 * or a simulated SPI device in tests. All timing comes from the HAL.
 */
#ifndef MCMPY_RADIO_H
#define MCMPY_RADIO_H

#include <stddef.h>
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

#define MCMPY_RADIO_OK 0
#define MCMPY_RADIO_ERR_ARG -1
#define MCMPY_RADIO_ERR_BUSY -2
#define MCMPY_RADIO_ERR_IO -3
#define MCMPY_RADIO_ERR_STATE -4
#define MCMPY_RADIO_ERR_TOO_LONG -5

/* SX1262 IRQ bits (also used as poll_irq result bits). */
#define MCMPY_IRQ_TX_DONE 0x0001
#define MCMPY_IRQ_RX_DONE 0x0002
#define MCMPY_IRQ_PREAMBLE_DETECTED 0x0004
#define MCMPY_IRQ_SYNC_DETECTED 0x0008
#define MCMPY_IRQ_HEADER_VALID 0x0010
#define MCMPY_IRQ_HEADER_ERR 0x0020
#define MCMPY_IRQ_CRC_ERR 0x0040
#define MCMPY_IRQ_CAD_DONE 0x0080
#define MCMPY_IRQ_CAD_DETECTED 0x0100
#define MCMPY_IRQ_TIMEOUT 0x0200

#define MCMPY_SX1262_MAX_PACKET 255

typedef struct {
    void *ctx;
    /* SPI transfer; CS is driven separately. rx may be NULL to discard. */
    void (*spi_xfer)(void *ctx, const uint8_t *tx, uint8_t *rx, size_t len);
    void (*cs)(void *ctx, int level);
    void (*reset)(void *ctx, int level); /* optional */
    int (*busy)(void *ctx);
    uint32_t (*millis)(void *ctx);
    void (*delay_ms)(void *ctx, uint32_t ms);
    void (*antenna)(void *ctx, int tx); /* optional RX/TX switch control */
} mcmpy_radio_hal_t;

typedef struct {
    uint32_t freq_hz;
    uint32_t bw_hz;
    uint8_t sf; /* 5..12 */
    uint8_t cr; /* 5..8 (4/5 .. 4/8) */
    uint16_t preamble_len;
    int8_t tx_power_dbm; /* clamped to -9..22 */
    uint16_t sync_word;  /* SX126x register value, default 0x1424 (private) */
    uint8_t crc_on;
    uint8_t invert_iq;
    uint8_t rx_boost;
    uint16_t tcxo_mv;       /* 0 = no TCXO; 1600..3300 supported */
    uint32_t tcxo_start_us; /* default 5000 */
    uint8_t dio2_rf_switch;
} mcmpy_sx1262_config_t;

typedef struct {
    mcmpy_radio_hal_t hal;
    mcmpy_sx1262_config_t cfg;
    uint16_t last_irq;
    uint8_t tx_busy;
    uint8_t rx_active;
    uint8_t initialized;
    uint8_t reserved;
    uint32_t rx_duty_rx_ms;    /* 0 = continuous RX */
    uint32_t rx_duty_sleep_ms;
} mcmpy_sx1262_t;

/* Generic radio operations shared by SX1262 and LR1110 drivers. */
typedef struct {
    int (*set_frequency)(void *ctx, uint32_t freq_hz);
    int (*set_modem)(void *ctx, uint32_t bw_hz, uint8_t sf, uint8_t cr);
    int (*set_preamble)(void *ctx, uint16_t preamble_len);
    int (*set_tx_power)(void *ctx, int8_t dbm);
    int (*set_rx_duty_cycle)(void *ctx, uint32_t rx_ms, uint32_t sleep_ms);
    int (*start_tx)(void *ctx, const uint8_t *data, size_t len);
    uint16_t (*poll_irq)(void *ctx);
    int (*read_rx)(void *ctx, uint8_t *buf, size_t cap, size_t *out_len, int16_t *snr_q4,
                   int16_t *rssi);
    int (*sleep)(void *ctx, int warm_start);
    int (*standby)(void *ctx);
    int (*resume_rx)(void *ctx);
    int (*rx_active)(void *ctx);
    int (*tx_busy)(void *ctx);
    uint16_t (*last_irq)(void *ctx);
    int (*get_status)(void *ctx, uint8_t *status);
    int (*get_error)(void *ctx, uint16_t *error);
    int (*clear_error)(void *ctx);
    /* Instantaneous RSSI in dBm (whole dB), valid in RX. Optional. */
    int (*get_rssi_inst)(void *ctx, int16_t *dbm);
} mcmpy_radio_ops_t;

extern const mcmpy_radio_ops_t mcmpy_sx1262_radio_ops;

void mcmpy_sx1262_default_config(mcmpy_sx1262_config_t *cfg);

/* Reset/configure the radio, enable IRQs and enter continuous RX. */
int mcmpy_sx1262_init(mcmpy_sx1262_t *dev, const mcmpy_radio_hal_t *hal, const mcmpy_sx1262_config_t *cfg);

/* Update frequency/modem/power and restart RX if the radio was receiving. */
int mcmpy_sx1262_set_frequency(mcmpy_sx1262_t *dev, uint32_t freq_hz);
int mcmpy_sx1262_set_modem(mcmpy_sx1262_t *dev, uint32_t bw_hz, uint8_t sf, uint8_t cr);
int mcmpy_sx1262_set_preamble(mcmpy_sx1262_t *dev, uint16_t preamble_len);
int mcmpy_sx1262_set_tx_power(mcmpy_sx1262_t *dev, int8_t dbm);

/* timeout_ms == 0 means continuous RX (0xFFFFFF). */
int mcmpy_sx1262_start_rx(mcmpy_sx1262_t *dev, uint32_t timeout_ms);
/* Low-power RX duty cycle: receive for rx_ms, sleep for sleep_ms, repeat.
 * Passing 0 for both restores continuous RX. */
int mcmpy_sx1262_set_rx_duty_cycle(mcmpy_sx1262_t *dev, uint32_t rx_ms, uint32_t sleep_ms);
/* Re-enter the configured RX mode (duty cycle if set, else continuous). */
int mcmpy_sx1262_resume_rx(mcmpy_sx1262_t *dev);
int mcmpy_sx1262_start_tx(mcmpy_sx1262_t *dev, const uint8_t *data, size_t len);

/* Read and clear pending IRQs; returns MCMPY_IRQ_* bits (0 if none). */
uint16_t mcmpy_sx1262_poll_irq(mcmpy_sx1262_t *dev);

/* Read the payload from the RX buffer after an RX_DONE IRQ. */
int mcmpy_sx1262_read_rx(mcmpy_sx1262_t *dev, uint8_t *buf, size_t cap, size_t *out_len, int16_t *snr_q4,
                         int16_t *rssi);

int mcmpy_sx1262_sleep(mcmpy_sx1262_t *dev, int warm_start);
int mcmpy_sx1262_standby(mcmpy_sx1262_t *dev);
int mcmpy_sx1262_get_rssi_inst(mcmpy_sx1262_t *dev, int16_t *dbm);
int mcmpy_sx1262_get_status(mcmpy_sx1262_t *dev, uint8_t *status);
int mcmpy_sx1262_get_error(mcmpy_sx1262_t *dev, uint16_t *error);
int mcmpy_sx1262_clear_error(mcmpy_sx1262_t *dev);

#ifdef __cplusplus
}
#endif

#endif /* MCMPY_RADIO_H */
