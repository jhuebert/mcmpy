/*
 * mcmpy radio HAL + SX1262 driver.
 *
 * The HAL is deliberately tiny so the same driver runs on ESP32 or a
 * simulated SPI device in tests. All timing comes from the HAL.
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
    uint8_t cad_active;
    uint32_t rx_duty_rx_us;    /* configured periods; 0 = continuous RX */
    uint32_t rx_duty_sleep_us;
    uint8_t rx_duty_armed;     /* duty cycle is currently armed */
    uint8_t rx_duty_failures;  /* consecutive arm failures (cap 3) */
    /* Reception-in-progress tracking for is_receiving() (upstream
     * CustomSX1262::isReceiving state). */
    uint32_t rx_activity_at;
    uint8_t rx_header_seen;
} mcmpy_sx1262_t;

/* Staleness bounds for latched preamble/header IRQ flags, mirroring
 * upstream calcMaxPacketMillis usage: a lone preamble must turn into a
 * valid header within about the preamble airtime, and a valid header
 * into a frame within a generous worst-case payload bound. These only
 * retire stuck flags; they are not airtime estimates. */
static inline void mcmpy_radio_rx_activity_bounds(uint32_t bw_hz, uint8_t sf, uint8_t cr,
                                                  uint16_t preamble_len, uint32_t *preamble_ms,
                                                  uint32_t *payload_ms) {
    uint64_t sym_us = bw_hz ? (((uint64_t)1u << sf) * 1000000ULL) / bw_hz : 0;
    uint64_t pre_us = (uint64_t)(preamble_len + 12) * sym_us;
    uint32_t pre = (uint32_t)(pre_us / 1000u);
    /* Upper bound: 255 payload bytes at the SF/BW bit rate, padded x2
     * for coding rate and header overhead. */
    uint64_t payload_bound = pre;
    if (bw_hz && sf) {
        payload_bound += (((uint64_t)255u * 8u * ((uint64_t)1u << sf) * 1000ULL) /
                          ((uint64_t)bw_hz * sf)) *
                         2u;
    }
    (void)cr;
    if (preamble_ms) {
        *preamble_ms = pre * 3u / 2u + 100u;
    }
    if (payload_ms) {
        *payload_ms = (uint32_t)payload_bound * 3u / 2u + 100u;
    }
}

/* Generic radio operations implemented by the SX1262 driver. */
typedef struct {
    int (*set_frequency)(void *ctx, uint32_t freq_hz);
    int (*set_modem)(void *ctx, uint32_t bw_hz, uint8_t sf, uint8_t cr);
    int (*set_preamble)(void *ctx, uint16_t preamble_len);
    int (*set_tx_power)(void *ctx, int8_t dbm);
    int (*set_rx_duty_cycle)(void *ctx, uint32_t rx_us, uint32_t sleep_us);
    /* Report armed duty-cycle periods; returns 1 when duty cycling is armed.
     * Optional: NULL means the driver has no RXPS state to query. */
    int (*get_rx_duty_cycle)(void *ctx, uint32_t *rx_us, uint32_t *sleep_us);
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
    /* Start a hardware CAD scan (exit to standby when done); completion
     * arrives as MCMPY_IRQ_CAD_DONE, activity as MCMPY_IRQ_CAD_DETECTED.
     * Optional: NULL means CAD unsupported, TX proceeds without it. */
    int (*start_cad)(void *ctx);
    /* True while a frame reception is in progress (preamble/header
     * latched IRQ flags, bounded against stale flags). Optional. */
    int (*is_receiving)(void *ctx);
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
/* Select boosted (1) or power-saving (0) RX gain while preserving RX mode. */
int mcmpy_sx1262_set_rx_boost(mcmpy_sx1262_t *dev, int boost);

/* timeout_ms == 0 means continuous RX (0xFFFFFF). */
int mcmpy_sx1262_start_rx(mcmpy_sx1262_t *dev, uint32_t timeout_ms);
/* Low-power RX power saving: receive for rx_us, sleep for sleep_us, repeat.
 * Periods are the configured RXPS periods; the driver applies the SX1262
 * transition and timer workarounds. Passing 0 for both restores continuous RX. */
int mcmpy_sx1262_set_rx_duty_cycle(mcmpy_sx1262_t *dev, uint32_t rx_us, uint32_t sleep_us);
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
/* Start a hardware CAD scan: standby, clear IRQs, SetCadParams with
 * OpenHop thresholds (2 symbols, SF-table detPeak, detMin 10, exit to
 * standby), then SetCad. Completion via poll_irq CAD_DONE/DETECTED. */
int mcmpy_sx1262_start_cad(mcmpy_sx1262_t *dev);
/* 1 while a reception is in progress per latched preamble/header IRQs. */
int mcmpy_sx1262_is_receiving(mcmpy_sx1262_t *dev);
int mcmpy_sx1262_get_rssi_inst(mcmpy_sx1262_t *dev, int16_t *dbm);
int mcmpy_sx1262_get_status(mcmpy_sx1262_t *dev, uint8_t *status);
int mcmpy_sx1262_get_error(mcmpy_sx1262_t *dev, uint16_t *error);
int mcmpy_sx1262_clear_error(mcmpy_sx1262_t *dev);

#ifdef __cplusplus
}
#endif

#endif /* MCMPY_RADIO_H */
