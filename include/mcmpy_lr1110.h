/*
 * mcmpy LR1110 LoRa driver (nRF52840 T1000-E and other LR1110 boards).
 *
 * Uses the Clear BSD Semtech LR11xx radio/system/regmem driver in
 * src/lr11xx/ behind the same tiny mcmpy_radio_hal_t as the SX1262 driver.
 */
#ifndef MCMPY_LR1110_H
#define MCMPY_LR1110_H

#include <stddef.h>
#include <stdint.h>

#include "mcmpy_radio.h"

#ifdef __cplusplus
extern "C" {
#endif

#define MCMPY_LR1110_MAX_PACKET 255

typedef struct {
    void *ctx;
    void (*spi_xfer)(void *ctx, const uint8_t *tx, uint8_t *rx, size_t len);
    void (*cs)(void *ctx, int level);
    void (*reset)(void *ctx, int level); /* optional */
    int (*busy)(void *ctx);
    uint32_t (*millis)(void *ctx);
    void (*delay_ms)(void *ctx, uint32_t ms);
    void (*antenna)(void *ctx, int tx); /* optional */
} mcmpy_lr1110_hal_t;

typedef struct {
    uint32_t freq_hz;
    uint32_t bw_hz;
    uint8_t sf; /* 5..12 */
    uint8_t cr; /* 5..8 */
    uint16_t preamble_len;
    int8_t tx_power_dbm; /* -17..22 */
    uint16_t tcxo_mv;    /* 0 = no TCXO; 1600..3300 */
    uint32_t tcxo_start_us;
    uint8_t sync_word;   /* LoRa sync word byte: 0x12 private, 0x34 public */
    uint8_t crc_on;
    uint8_t invert_iq;
    uint8_t rx_boost;
    /* LR1110 internal DIO RF switch truth values (bits DIO5..DIO8) */
    uint8_t rf_switch_enable;
    uint8_t rf_switch_standby;
    uint8_t rf_switch_rx;
    uint8_t rf_switch_tx;
    uint8_t rf_switch_tx_hp;
    uint8_t rf_switch_gnss;
} mcmpy_lr1110_config_t;

typedef struct {
    mcmpy_radio_hal_t hal;
    mcmpy_lr1110_config_t cfg;
    uint16_t last_irq;
    uint8_t tx_busy;
    uint8_t rx_active;
    uint8_t initialized;
    uint8_t sleeping;
    uint8_t cad_active;
    uint32_t rx_duty_rx_ms;
    uint32_t rx_duty_sleep_ms;
    /* Reception-in-progress tracking for is_receiving() (upstream
     * CustomLR1110::isReceiving state). */
    uint32_t rx_activity_at;
    uint8_t rx_header_seen;
} mcmpy_lr1110_t;

void mcmpy_lr1110_default_config(mcmpy_lr1110_config_t *cfg);

int mcmpy_lr1110_init(mcmpy_lr1110_t *dev, const mcmpy_radio_hal_t *hal,
                      const mcmpy_lr1110_config_t *cfg);

int mcmpy_lr1110_set_frequency(mcmpy_lr1110_t *dev, uint32_t freq_hz);
int mcmpy_lr1110_set_modem(mcmpy_lr1110_t *dev, uint32_t bw_hz, uint8_t sf, uint8_t cr);
int mcmpy_lr1110_set_preamble(mcmpy_lr1110_t *dev, uint16_t preamble_len);
int mcmpy_lr1110_set_tx_power(mcmpy_lr1110_t *dev, int8_t dbm);
int mcmpy_lr1110_start_rx(mcmpy_lr1110_t *dev, uint32_t timeout_ms);
int mcmpy_lr1110_set_rx_duty_cycle(mcmpy_lr1110_t *dev, uint32_t rx_ms, uint32_t sleep_ms);
int mcmpy_lr1110_resume_rx(mcmpy_lr1110_t *dev);
int mcmpy_lr1110_start_tx(mcmpy_lr1110_t *dev, const uint8_t *data, size_t len);
uint16_t mcmpy_lr1110_poll_irq(mcmpy_lr1110_t *dev);
int mcmpy_lr1110_read_rx(mcmpy_lr1110_t *dev, uint8_t *buf, size_t cap, size_t *out_len,
                         int16_t *snr_q4, int16_t *rssi);
int mcmpy_lr1110_sleep(mcmpy_lr1110_t *dev, int warm_start);
int mcmpy_lr1110_standby(mcmpy_lr1110_t *dev);
/* Start a hardware CAD scan: standby, clear IRQs, SetCadParams with
 * RadioLib LR11xx defaults (2 symbols, SF-table detPeak, detMin 10,
 * exit to standby RC), then SetCad. Completion via CAD_DONE IRQ. */
int mcmpy_lr1110_start_cad(mcmpy_lr1110_t *dev);
/* 1 while a reception is in progress per latched preamble/header IRQs. */
int mcmpy_lr1110_is_receiving(mcmpy_lr1110_t *dev);
int mcmpy_lr1110_get_rssi_inst(mcmpy_lr1110_t *dev, int16_t *dbm);
int mcmpy_lr1110_get_status(mcmpy_lr1110_t *dev, uint8_t *status);
int mcmpy_lr1110_get_error(mcmpy_lr1110_t *dev, uint16_t *error);
int mcmpy_lr1110_clear_error(mcmpy_lr1110_t *dev);

extern const mcmpy_radio_ops_t mcmpy_lr1110_radio_ops;

#ifdef __cplusplus
}
#endif

#endif /* MCMPY_LR1110_H */
