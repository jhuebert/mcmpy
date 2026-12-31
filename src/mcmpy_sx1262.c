/* SX1262 LoRa driver for the mcmpy radio HAL. */
#include "mcmpy_radio.h"
#include "mcmpy.h"

#include <math.h>
#include <string.h>

#define SX1262_CMD_SET_STANDBY 0x80
#define SX1262_CMD_SET_SLEEP 0x84
#define SX1262_CMD_SET_TX 0x83
#define SX1262_CMD_SET_RX 0x82
#define SX1262_CMD_SET_RX_DUTY_CYCLE 0x94
#define SX1262_CMD_SET_CAD_PARAMS 0x88
#define SX1262_CMD_SET_CAD 0xC5
#define SX1262_CMD_SET_LORA_SYMB_NUM_TIMEOUT 0xA0
#define SX1262_CMD_CALIBRATE 0x89
#define SX1262_CMD_SET_PACKET_TYPE 0x8A
#define SX1262_CMD_SET_RF_FREQUENCY 0x86
#define SX1262_CMD_SET_PA_CONFIG 0x95
#define SX1262_CMD_SET_TX_PARAMS 0x8E
#define SX1262_CMD_SET_MODULATION_PARAMS 0x8B
#define SX1262_CMD_SET_PACKET_PARAMS 0x8C
#define SX1262_CMD_SET_BUFFER_BASE 0x8F
#define SX1262_CMD_SET_DIO2_RF_SWITCH 0x9D
#define SX1262_CMD_SET_DIO3_TCXO 0x97
#define SX1262_CMD_CFG_DIO_IRQ 0x08
#define SX1262_CMD_CLR_IRQ_STATUS 0x02
#define SX1262_CMD_GET_IRQ_STATUS 0x12
#define SX1262_CMD_GET_RX_BUFFER_STATUS 0x13
#define SX1262_CMD_GET_PACKET_STATUS 0x14
#define SX1262_CMD_GET_RSSI_INST 0x15
#define SX1262_CMD_GET_STATUS 0xC0
#define SX1262_CMD_GET_ERROR 0x17
#define SX1262_CMD_CLR_ERRORS 0x07
#define SX1262_CMD_READ_BUFFER 0x1E
#define SX1262_CMD_WRITE_BUFFER 0x0E
#define SX1262_CMD_READ_REGISTER 0x1D
#define SX1262_CMD_WRITE_REGISTER 0x0D

#define REG_SYNC_WORD_H 0x0740
#define REG_SYNC_WORD_L 0x0741
#define REG_RX_GAIN 0x08AC
#define REG_AGC_LOCKUP 0x08B5
#define REG_LORA_SYNC_TIMEOUT 0x0706

/* IRQMask latches: terminal bits plus preamble/header-valid (read by
 * is_receiving()) and CAD done/detected (read by the radio loop). DIO1
 * stays terminal-only; this driver polls the IRQ register. */
#define IRQ_MASK_ALL                                                                                                   \
    (MCMPY_IRQ_TX_DONE | MCMPY_IRQ_RX_DONE | MCMPY_IRQ_TIMEOUT | MCMPY_IRQ_CRC_ERR | MCMPY_IRQ_HEADER_ERR |            \
     MCMPY_IRQ_PREAMBLE_DETECTED | MCMPY_IRQ_HEADER_VALID | MCMPY_IRQ_CAD_DONE | MCMPY_IRQ_CAD_DETECTED)
#define IRQ_MASK_DIO1 (MCMPY_IRQ_TX_DONE | MCMPY_IRQ_RX_DONE | MCMPY_IRQ_TIMEOUT | MCMPY_IRQ_CRC_ERR)

#define SX1262_BUSY_TIMEOUT_MS 5000
#define SX1262_CONTINUOUS_RX 0xFFFFFFUL

static int set_rx_symbol_timeout(mcmpy_sx1262_t *dev, uint8_t symbols);
static void clear_irq_bits(mcmpy_sx1262_t *dev, uint16_t mask);
static int start_rx_duty_cycle_raw(mcmpy_sx1262_t *dev, uint32_t rx_us, uint32_t sleep_us);
static int start_continuous_rx_raw(mcmpy_sx1262_t *dev, uint32_t timeout_ms);

static int wait_busy(mcmpy_sx1262_t *dev) {
    if (!dev->hal.busy) {
        return MCMPY_RADIO_OK;
    }
    uint32_t start = dev->hal.millis ? dev->hal.millis(dev->hal.ctx) : 0;
    while (dev->hal.busy(dev->hal.ctx)) {
        uint32_t now = dev->hal.millis ? dev->hal.millis(dev->hal.ctx) : 0;
        if ((uint32_t)(now - start) >= SX1262_BUSY_TIMEOUT_MS) {
            return MCMPY_RADIO_ERR_BUSY;
        }
        if (dev->hal.delay_ms) {
            dev->hal.delay_ms(dev->hal.ctx, 1);
        } else {
            break;
        }
    }
    return MCMPY_RADIO_OK;
}

/* Send a command header and optionally clock back read_len response bytes.
 * rx may alias tx only when read_len == 0; header is copied first. */
static int spi_cmd(mcmpy_sx1262_t *dev, const uint8_t *tx, size_t tx_len, uint8_t *rx, size_t rx_len) {
    if (!dev->hal.spi_xfer || !dev->hal.cs) {
        return MCMPY_RADIO_ERR_ARG;
    }
    int rc = wait_busy(dev);
    if (rc != MCMPY_RADIO_OK) {
        return rc;
    }
    uint8_t hdr[16];
    if (tx_len > sizeof(hdr)) {
        return MCMPY_RADIO_ERR_ARG;
    }
    memcpy(hdr, tx, tx_len);
    dev->hal.cs(dev->hal.ctx, 0);
    uint8_t first = 0;
    uint8_t dummy[16];
    uint8_t *hdr_rx = rx_len ? dummy : NULL;
    if (tx_len == 1) {
        uint8_t b = hdr[0];
        dev->hal.spi_xfer(dev->hal.ctx, &b, &first, 1);
    } else {
        /* Transfer header in one go, capturing the status byte during opcode. */
        uint8_t hdr_tx[16];
        memcpy(hdr_tx, hdr, tx_len);
        dev->hal.spi_xfer(dev->hal.ctx, hdr_tx, hdr_rx, tx_len);
        first = hdr_rx ? hdr_rx[0] : 0;
    }
    (void)first;
    if (rx_len) {
        uint8_t zeros[4] = {0, 0, 0, 0};
        dev->hal.spi_xfer(dev->hal.ctx, zeros, rx, rx_len);
    }
    dev->hal.cs(dev->hal.ctx, 1);
    return MCMPY_RADIO_OK;
}

static int cmd_write(mcmpy_sx1262_t *dev, uint8_t opcode, const uint8_t *args, size_t n) {
    uint8_t buf[16];
    if (n + 1 > sizeof(buf)) {
        return MCMPY_RADIO_ERR_ARG;
    }
    buf[0] = opcode;
    if (n) {
        memcpy(&buf[1], args, n);
    }
    return spi_cmd(dev, buf, n + 1, NULL, 0);
}

static int cmd_write_u8(mcmpy_sx1262_t *dev, uint8_t opcode, uint8_t a) {
    return cmd_write(dev, opcode, &a, 1);
}

static int read_register(mcmpy_sx1262_t *dev, uint16_t addr, uint8_t *val) {
    uint8_t hdr[3] = {SX1262_CMD_READ_REGISTER, (uint8_t)(addr >> 8), (uint8_t)(addr & 0xFF)};
    return spi_cmd(dev, hdr, sizeof(hdr), val, 1);
}

static int write_register(mcmpy_sx1262_t *dev, uint16_t addr, uint8_t val) {
    uint8_t args[3] = {(uint8_t)(addr >> 8), (uint8_t)(addr & 0xFF), val};
    return cmd_write(dev, SX1262_CMD_WRITE_REGISTER, args, 3);
}

/* Upstream CustomSX1262::applyAgcLockupFix: set register 0x8B5 bit 0 to
 * prevent AGC lockup under strong off-channel interference. */
static int apply_agc_lockup_fix(mcmpy_sx1262_t *dev) {
    uint8_t val = 0;
    int rc = read_register(dev, REG_AGC_LOCKUP, &val);
    if (rc != MCMPY_RADIO_OK) {
        return rc;
    }
    return write_register(dev, REG_AGC_LOCKUP, (uint8_t)(val | 0x01));
}

static int set_standby_mode(mcmpy_sx1262_t *dev, uint8_t mode) {
    return cmd_write_u8(dev, SX1262_CMD_SET_STANDBY, mode);
}

static int set_packet_type_lora(mcmpy_sx1262_t *dev) {
    return cmd_write_u8(dev, SX1262_CMD_SET_PACKET_TYPE, 1);
}

static int set_buffer_base(mcmpy_sx1262_t *dev, uint8_t tx_base, uint8_t rx_base) {
    uint8_t args[2] = {tx_base, rx_base};
    return cmd_write(dev, SX1262_CMD_SET_BUFFER_BASE, args, 2);
}

static int set_packet_params(mcmpy_sx1262_t *dev, uint8_t payload_len) {
    uint8_t args[6] = {
        (uint8_t)(dev->cfg.preamble_len >> 8),
        (uint8_t)(dev->cfg.preamble_len & 0xFF),
        0, /* explicit header */
        payload_len,
        dev->cfg.crc_on ? 1 : 0,
        dev->cfg.invert_iq ? 1 : 0,
    };
    return cmd_write(dev, SX1262_CMD_SET_PACKET_PARAMS, args, sizeof(args));
}

static int bw_code(uint32_t bw_hz) {
    switch (bw_hz) {
        case 7800: return 0x00;
        case 10400: return 0x08;
        case 15600: return 0x01;
        case 20800: return 0x09;
        case 31250: return 0x02;
        case 41700: return 0x0A;
        case 62500: return 0x03;
        case 125000: return 0x04;
        case 250000: return 0x05;
        case 500000: return 0x06;
        default: return -1;
    }
}

static int set_modulation_params(mcmpy_sx1262_t *dev) {
    int code = bw_code(dev->cfg.bw_hz);
    if (code < 0 || dev->cfg.sf < 5 || dev->cfg.sf > 12 || dev->cfg.cr < 5 || dev->cfg.cr > 8) {
        return MCMPY_RADIO_ERR_ARG;
    }
    /* Low data rate optimization is required when symbol time > 16 ms. */
    uint64_t sym_us_x10 = ((uint64_t)1u << dev->cfg.sf) * 10000000ULL / dev->cfg.bw_hz;
    uint8_t ldro = (sym_us_x10 > 160000ULL) ? 1 : 0;
    uint8_t args[4] = {dev->cfg.sf, (uint8_t)code, (uint8_t)(dev->cfg.cr - 4), ldro};
    return cmd_write(dev, SX1262_CMD_SET_MODULATION_PARAMS, args, sizeof(args));
}

static int set_rf_frequency(mcmpy_sx1262_t *dev, uint32_t freq_hz) {
    if (freq_hz == 0) {
        return MCMPY_RADIO_ERR_ARG;
    }
    uint32_t reg = (uint32_t)(((uint64_t)freq_hz << 25) / 32000000ULL);
    uint8_t args[4] = {(uint8_t)(reg >> 24), (uint8_t)(reg >> 16), (uint8_t)(reg >> 8), (uint8_t)reg};
    return cmd_write(dev, SX1262_CMD_SET_RF_FREQUENCY, args, sizeof(args));
}

static int set_tx_params(mcmpy_sx1262_t *dev) {
    int8_t p = dev->cfg.tx_power_dbm;
    if (p > 22) {
        p = 22;
    }
    if (p < -9) {
        p = -9;
    }
    uint8_t duty = 0x04, hp = 0x07;
    int8_t nominal = p;
    switch (p) {
        case 22: duty = 0x04; hp = 0x07; nominal = 22; break;
        case 20: duty = 0x03; hp = 0x05; nominal = 22; break;
        case 17: duty = 0x02; hp = 0x03; nominal = 22; break;
        case 14: duty = 0x02; hp = 0x02; nominal = 22; break;
        default: break;
    }
    uint8_t pa_args[4] = {duty, hp, 0x00, 0x01}; /* SX1262 high-power PA */
    int rc = cmd_write(dev, SX1262_CMD_SET_PA_CONFIG, pa_args, sizeof(pa_args));
    if (rc != MCMPY_RADIO_OK) {
        return rc;
    }
    uint8_t tx_args[2] = {(uint8_t)nominal, 0x02}; /* 40 us ramp */
    return cmd_write(dev, SX1262_CMD_SET_TX_PARAMS, tx_args, sizeof(tx_args));
}

static int set_irq_config(mcmpy_sx1262_t *dev) {
    uint8_t args[8] = {
        (uint8_t)(IRQ_MASK_ALL >> 8), (uint8_t)(IRQ_MASK_ALL & 0xFF),
        (uint8_t)(IRQ_MASK_DIO1 >> 8), (uint8_t)(IRQ_MASK_DIO1 & 0xFF),
        0, 0, 0, 0,
    };
    int rc = cmd_write(dev, SX1262_CMD_CFG_DIO_IRQ, args, sizeof(args));
    if (rc != MCMPY_RADIO_OK) {
        return rc;
    }
    uint8_t clear[2] = {0xFF, 0xFF};
    return cmd_write(dev, SX1262_CMD_CLR_IRQ_STATUS, clear, 2);
}

static int set_tcxo(mcmpy_sx1262_t *dev) {
    if (dev->cfg.tcxo_mv == 0) {
        return MCMPY_RADIO_OK;
    }
    if (dev->cfg.tcxo_mv < 1600 || dev->cfg.tcxo_mv > 3300) {
        return MCMPY_RADIO_ERR_ARG;
    }
    static const uint8_t trims[8] = {16, 17, 18, 22, 24, 27, 30, 33};
    int dv = dev->cfg.tcxo_mv / 100;
    int idx = -1;
    for (int i = 0; i < 8; i++) {
        if (trims[i] == dv) {
            idx = i;
            break;
        }
    }
    if (idx < 0) {
        for (int i = 7; i >= 0; i--) {
            if (trims[i] <= dv) {
                idx = i;
                break;
            }
        }
    }
    if (idx < 0) {
        return MCMPY_RADIO_ERR_ARG;
    }
    uint32_t timeout = (dev->cfg.tcxo_start_us * 1000u + 15624u) / 15625u;
    if (timeout > 0xFFFFFFu) {
        timeout = 0xFFFFFFu;
    }
    uint8_t args[4] = {(uint8_t)idx, (uint8_t)(timeout >> 16), (uint8_t)(timeout >> 8), (uint8_t)timeout};
    int rc = cmd_write(dev, SX1262_CMD_SET_DIO3_TCXO, args, sizeof(args));
    if (rc != MCMPY_RADIO_OK) {
        return rc;
    }
    if (dev->hal.delay_ms) {
        dev->hal.delay_ms(dev->hal.ctx, 15);
    }
    /* RadioLib's setTCXO does not recalibrate; redo all calibration blocks
     * against the now-running TCXO, as upstream CustomSX1262 does. */
    uint8_t cal_all = 0x7F;
    rc = cmd_write(dev, SX1262_CMD_CALIBRATE, &cal_all, 1);
    if (rc != MCMPY_RADIO_OK) {
        return rc;
    }
    if (dev->hal.delay_ms) {
        dev->hal.delay_ms(dev->hal.ctx, 50);
    }
    return MCMPY_RADIO_OK;
}

static int set_rx_gain(mcmpy_sx1262_t *dev) {
    return write_register(dev, REG_RX_GAIN, dev->cfg.rx_boost ? 0x96 : 0x94);
}

static int set_sync_word(mcmpy_sx1262_t *dev) {
    int rc = write_register(dev, REG_SYNC_WORD_H, (uint8_t)(dev->cfg.sync_word >> 8));
    if (rc != MCMPY_RADIO_OK) {
        return rc;
    }
    return write_register(dev, REG_SYNC_WORD_L, (uint8_t)(dev->cfg.sync_word & 0xFF));
}

static int apply_radio_config(mcmpy_sx1262_t *dev) {
    int rc = set_rf_frequency(dev, dev->cfg.freq_hz);
    if (rc != MCMPY_RADIO_OK) return rc;
    rc = set_tx_params(dev);
    if (rc != MCMPY_RADIO_OK) return rc;
    rc = set_modulation_params(dev);
    if (rc != MCMPY_RADIO_OK) return rc;
    rc = set_sync_word(dev);
    if (rc != MCMPY_RADIO_OK) return rc;
    rc = set_rx_gain(dev);
    if (rc != MCMPY_RADIO_OK) return rc;
    rc = set_packet_params(dev, 0xFF);
    if (rc != MCMPY_RADIO_OK) return rc;
    return set_buffer_base(dev, 0xFF, 0x00);
}

static void set_antenna(mcmpy_sx1262_t *dev, int tx) {
    if (dev->hal.antenna) {
        dev->hal.antenna(dev->hal.ctx, tx);
    }
}

void mcmpy_sx1262_default_config(mcmpy_sx1262_config_t *cfg) {
    if (!cfg) {
        return;
    }
    memset(cfg, 0, sizeof(*cfg));
    cfg->freq_hz = 869525000;
    cfg->bw_hz = 62500;
    cfg->sf = 8;
    cfg->cr = 5;
    cfg->preamble_len = 32; /* MeshCore default for SF8 */
    cfg->tx_power_dbm = 22;
    cfg->sync_word = 0x1424;
    cfg->crc_on = 1;
    cfg->invert_iq = 0;
    cfg->rx_boost = 1;
    cfg->tcxo_mv = 0;
    cfg->tcxo_start_us = 5000;
    cfg->dio2_rf_switch = 1;
}

int mcmpy_sx1262_init(mcmpy_sx1262_t *dev, const mcmpy_radio_hal_t *hal, const mcmpy_sx1262_config_t *cfg) {
    if (!dev || !hal || !cfg || !hal->spi_xfer || !hal->cs) {
        return MCMPY_RADIO_ERR_ARG;
    }
    memset(dev, 0, sizeof(*dev));
    dev->hal = *hal;
    dev->cfg = *cfg;
    if (dev->cfg.bw_hz == 0 || dev->cfg.sf < 5 || dev->cfg.sf > 12 || dev->cfg.cr < 5 || dev->cfg.cr > 8 ||
        dev->cfg.freq_hz == 0 || dev->cfg.preamble_len == 0) {
        return MCMPY_RADIO_ERR_ARG;
    }
    if (dev->hal.reset) {
        dev->hal.reset(dev->hal.ctx, 0);
        if (dev->hal.delay_ms) dev->hal.delay_ms(dev->hal.ctx, 1);
        dev->hal.reset(dev->hal.ctx, 1);
        if (dev->hal.delay_ms) dev->hal.delay_ms(dev->hal.ctx, 5);
    } else {
        int rc = set_standby_mode(dev, 0);
        if (rc != MCMPY_RADIO_OK) return rc;
    }
    int rc = wait_busy(dev);
    if (rc != MCMPY_RADIO_OK) return rc;
    uint8_t status = 0;
    rc = mcmpy_sx1262_get_status(dev, &status);
    if (rc != MCMPY_RADIO_OK) return rc;
    if (dev->cfg.dio2_rf_switch) {
        rc = cmd_write_u8(dev, SX1262_CMD_SET_DIO2_RF_SWITCH, 1);
        if (rc != MCMPY_RADIO_OK) return rc;
    }
    rc = set_tcxo(dev);
    if (rc != MCMPY_RADIO_OK) return rc;
    rc = mcmpy_sx1262_clear_error(dev);
    if (rc != MCMPY_RADIO_OK) return rc;
    rc = set_packet_type_lora(dev);
    if (rc != MCMPY_RADIO_OK) return rc;
    rc = set_irq_config(dev);
    if (rc != MCMPY_RADIO_OK) return rc;
    rc = apply_radio_config(dev);
    if (rc != MCMPY_RADIO_OK) return rc;
    rc = apply_agc_lockup_fix(dev);
    if (rc != MCMPY_RADIO_OK) return rc;
    dev->initialized = 1;
    return mcmpy_sx1262_start_rx(dev, 0);
}

int mcmpy_sx1262_set_frequency(mcmpy_sx1262_t *dev, uint32_t freq_hz) {
    if (!dev || !dev->initialized || freq_hz == 0) {
        return MCMPY_RADIO_ERR_ARG;
    }
    uint32_t old_freq = dev->cfg.freq_hz;
    dev->cfg.freq_hz = freq_hz;
    int was_rx = dev->rx_active;
    int rc = set_rf_frequency(dev, freq_hz);
    if (rc != MCMPY_RADIO_OK) {
        dev->cfg.freq_hz = old_freq;
        return rc;
    }
    return was_rx ? mcmpy_sx1262_resume_rx(dev) : MCMPY_RADIO_OK;
}

int mcmpy_sx1262_set_modem(mcmpy_sx1262_t *dev, uint32_t bw_hz, uint8_t sf, uint8_t cr) {
    if (!dev || !dev->initialized || bw_code(bw_hz) < 0 || sf < 5 || sf > 12 || cr < 5 || cr > 8) {
        return MCMPY_RADIO_ERR_ARG;
    }
    uint32_t old_bw = dev->cfg.bw_hz;
    uint8_t old_sf = dev->cfg.sf;
    uint8_t old_cr = dev->cfg.cr;
    dev->cfg.bw_hz = bw_hz;
    dev->cfg.sf = sf;
    dev->cfg.cr = cr;
    int was_rx = dev->rx_active;
    int rc = set_modulation_params(dev);
    if (rc != MCMPY_RADIO_OK) {
        dev->cfg.bw_hz = old_bw;
        dev->cfg.sf = old_sf;
        dev->cfg.cr = old_cr;
        return rc;
    }
    return was_rx ? mcmpy_sx1262_resume_rx(dev) : MCMPY_RADIO_OK;
}

int mcmpy_sx1262_set_preamble(mcmpy_sx1262_t *dev, uint16_t preamble_len) {
    if (!dev || !dev->initialized || preamble_len == 0) {
        return MCMPY_RADIO_ERR_ARG;
    }
    int was_rx = dev->rx_active;
    uint16_t old_preamble = dev->cfg.preamble_len;
    dev->cfg.preamble_len = preamble_len;
    int rc = set_packet_params(dev, 0xFF);
    if (rc != MCMPY_RADIO_OK) {
        dev->cfg.preamble_len = old_preamble;
        return rc;
    }
    return was_rx ? mcmpy_sx1262_resume_rx(dev) : MCMPY_RADIO_OK;
}

int mcmpy_sx1262_set_tx_power(mcmpy_sx1262_t *dev, int8_t dbm) {
    if (!dev || !dev->initialized) {
        return MCMPY_RADIO_ERR_ARG;
    }
    int8_t old_power = dev->cfg.tx_power_dbm;
    dev->cfg.tx_power_dbm = dbm;
    int rc = set_tx_params(dev);
    if (rc != MCMPY_RADIO_OK) {
        dev->cfg.tx_power_dbm = old_power;
    }
    return rc;
}

int mcmpy_sx1262_set_rx_boost(mcmpy_sx1262_t *dev, int boost) {
    if (!dev || !dev->initialized) {
        return MCMPY_RADIO_ERR_ARG;
    }
    uint8_t old_boost = dev->cfg.rx_boost;
    dev->cfg.rx_boost = boost ? 1 : 0;
    /* Not receiving (TX, CAD, standby or sleep): keep the setting for the
     * next RX entry, which writes 0x08AC from standby. Writing it during TX
     * would be ignored by the chip. */
    if (!dev->rx_active) {
        return MCMPY_RADIO_OK;
    }
    /* Register 0x08AC is a standby-only write; a live RXPS duty cycle must
     * also be stopped before the gain change can take effect. */
    int rc = set_standby_mode(dev, 1);
    if (rc != MCMPY_RADIO_OK) {
        dev->cfg.rx_boost = old_boost;
        return rc;
    }
    dev->rx_active = 0;
    rc = set_rx_gain(dev);
    if (rc != MCMPY_RADIO_OK) {
        dev->cfg.rx_boost = old_boost;
    }
    int resume_rc = mcmpy_sx1262_resume_rx(dev);
    if (rc == MCMPY_RADIO_OK) {
        rc = resume_rc;
    }
    return rc;
}

static int start_continuous_rx_raw(mcmpy_sx1262_t *dev, uint32_t timeout_ms) {
    if (!dev || !dev->initialized) {
        return MCMPY_RADIO_ERR_ARG;
    }
    int rc = set_standby_mode(dev, 1);
    if (rc != MCMPY_RADIO_OK) return rc;
    rc = set_rx_gain(dev);
    if (rc != MCMPY_RADIO_OK) return rc;
    rc = set_buffer_base(dev, 0xFF, 0x00);
    if (rc != MCMPY_RADIO_OK) return rc;
    rc = set_packet_params(dev, 0xFF);
    if (rc != MCMPY_RADIO_OK) return rc;
    rc = set_rx_symbol_timeout(dev, 0);
    if (rc != MCMPY_RADIO_OK) return rc;
    clear_irq_bits(dev, (uint16_t)0xFFFF);
    uint32_t timeout;
    if (timeout_ms == 0) {
        timeout = SX1262_CONTINUOUS_RX;
    } else {
        timeout = timeout_ms * 64u;
        if (timeout > 0xFFFFFEu) timeout = 0xFFFFFEu;
    }
    uint8_t args[3] = {(uint8_t)(timeout >> 16), (uint8_t)(timeout >> 8), (uint8_t)timeout};
    rc = cmd_write(dev, SX1262_CMD_SET_RX, args, sizeof(args));
    if (rc != MCMPY_RADIO_OK) return rc;
    dev->rx_active = 1;
    dev->tx_busy = 0;
    dev->cad_active = 0;
    dev->rx_activity_at = 0;
    dev->rx_header_seen = 0;
    dev->rx_duty_armed = 0;
    set_antenna(dev, 0);
    return MCMPY_RADIO_OK;
}

int mcmpy_sx1262_start_rx(mcmpy_sx1262_t *dev, uint32_t timeout_ms) {
    if (!dev || !dev->initialized) {
        return MCMPY_RADIO_ERR_ARG;
    }
    dev->rx_duty_rx_us = 0;
    dev->rx_duty_sleep_us = 0;
    dev->rx_duty_armed = 0;
    dev->rx_duty_failures = 0;
    return start_continuous_rx_raw(dev, timeout_ms);
}

#define RXPS_MIN_PERIOD_US 1000u
#define RXPS_MAX_PERIOD_US 30000000u
#define RXPS_TICK_US 15.625

static double rxps_sync_symbols(uint8_t sf) {
    return sf <= 6 ? 6.25 : 4.25;
}

/* Apply the SX1262 RXPS transition/timer rules mirrored from the MeshCore
 * RXPowerSaving guard.  The configured sleep period includes the TCXO wake
 * transition; the command encodes only the remaining sleep ticks. */
static int adjust_rxps_periods(const mcmpy_sx1262_t *dev, uint32_t rx_us, uint32_t sleep_us,
                               uint32_t *effective_rx_us, uint32_t *sleep_ticks_out) {
    const uint32_t max_ticks = 0xFFFFFFu;
    if (!dev || !effective_rx_us || !sleep_ticks_out || dev->cfg.sf < 5 ||
        dev->cfg.sf > 12 || dev->cfg.bw_hz == 0) {
        return MCMPY_RADIO_ERR_ARG;
    }
    uint32_t transition_us = dev->cfg.tcxo_mv ? dev->cfg.tcxo_start_us + 1000u : 1000u;
    if (sleep_us <= transition_us) {
        return MCMPY_RADIO_ERR_ARG;
    }
    uint64_t rx_ticks = (uint64_t)rx_us * 8u / 125u;
    uint64_t sleep_ticks = (uint64_t)(sleep_us - transition_us) * 8u / 125u;
    if (rx_ticks == 0 || rx_ticks > max_ticks || sleep_ticks == 0 || sleep_ticks > max_ticks) {
        return MCMPY_RADIO_ERR_ARG;
    }
    double bw_khz = (double)dev->cfg.bw_hz / 1000.0;
    double need = ceil((32.0 + rxps_sync_symbols(dev->cfg.sf) + 8.0 + 1.0) * 64.0 *
                       (double)(1UL << dev->cfg.sf) / bw_khz);
    if (!(need > 0.0 && need <= (double)max_ticks)) {
        return MCMPY_RADIO_ERR_ARG;
    }
    uint32_t rt = (uint32_t)rx_ticks;
    uint32_t candidate = rt > 64u ? ((rt - 1u) & ~63u) + 1u : ((rt + 62u) & ~63u) + 1u;
    for (; candidate <= max_ticks && (candidate & 63u) <= 62u; candidate++) {
        uint32_t reload = (uint32_t)((sleep_ticks + 2u * (candidate & 0xFFFFu) +
                                      ((candidate & 63u) << 18)) & max_ticks);
        if ((double)reload >= need) {
            *effective_rx_us = (uint32_t)(((uint64_t)candidate * 125u + 7u) / 8u);
            *sleep_ticks_out = (uint32_t)sleep_ticks;
            return MCMPY_RADIO_OK;
        }
    }
    return MCMPY_RADIO_ERR_ARG;
}

static int start_rx_duty_cycle_raw(mcmpy_sx1262_t *dev, uint32_t rx_us, uint32_t sleep_us) {
    if (rx_us < RXPS_MIN_PERIOD_US || rx_us > RXPS_MAX_PERIOD_US ||
        sleep_us < RXPS_MIN_PERIOD_US || sleep_us > RXPS_MAX_PERIOD_US) {
        return MCMPY_RADIO_ERR_ARG;
    }
    if (dev->rx_duty_failures >= 3) {
        (void)start_continuous_rx_raw(dev, 0);
        return MCMPY_RADIO_ERR_STATE;
    }
    uint32_t effective_rx_us = 0;
    uint32_t sleep_ticks = 0;
    int rc = adjust_rxps_periods(dev, rx_us, sleep_us, &effective_rx_us, &sleep_ticks);
    if (rc != MCMPY_RADIO_OK) return rc;
    dev->rx_duty_armed = 0;
    dev->tx_busy = 0;
    dev->cad_active = 0;
    rc = set_standby_mode(dev, 1);
    if (rc != MCMPY_RADIO_OK) goto fallback;
    rc = set_rx_gain(dev);
    if (rc != MCMPY_RADIO_OK) goto fallback;
    rc = set_buffer_base(dev, 0xFF, 0x00);
    if (rc != MCMPY_RADIO_OK) goto fallback;
    rc = set_packet_params(dev, 0xFF);
    if (rc != MCMPY_RADIO_OK) goto fallback;
    /* False preambles are released by a 96-symbol timeout when the guarded
     * RX window leaves room for a P32 preamble and header. */
    double window_syms = (double)effective_rx_us * (double)dev->cfg.bw_hz /
                         (1000000.0 * (double)(1UL << dev->cfg.sf));
    double sync = dev->cfg.sf <= 6 ? 6.25 : 4.25;
    uint8_t symbols = (window_syms + 32.0 + sync + 8.0 + 1.0 <= 96.0) ? 96 : 0;
    rc = set_rx_symbol_timeout(dev, symbols);
    if (rc != MCMPY_RADIO_OK) goto fallback;
    clear_irq_bits(dev, (uint16_t)0xFFFF);
    uint32_t rx_ticks = (uint32_t)(((uint64_t)effective_rx_us * 8u) / 125u);
    uint8_t args[6] = {
        (uint8_t)(rx_ticks >> 16), (uint8_t)(rx_ticks >> 8), (uint8_t)rx_ticks,
        (uint8_t)(sleep_ticks >> 16), (uint8_t)(sleep_ticks >> 8), (uint8_t)sleep_ticks,
    };
    rc = cmd_write(dev, SX1262_CMD_SET_RX_DUTY_CYCLE, args, sizeof(args));
    if (rc != MCMPY_RADIO_OK) goto fallback;
    dev->rx_active = 1;
    dev->tx_busy = 0;
    dev->cad_active = 0;
    dev->rx_activity_at = 0;
    dev->rx_header_seen = 0;
    dev->rx_duty_armed = 1;
    dev->rx_duty_failures = 0;
    set_antenna(dev, 0);
    return MCMPY_RADIO_OK;

fallback:
    if (dev->rx_duty_failures < 3) {
        dev->rx_duty_failures++;
    }
    dev->rx_duty_armed = 0;
    dev->rx_active = 0;
    int fallback_rc = start_continuous_rx_raw(dev, 0);
    return fallback_rc == MCMPY_RADIO_OK ? rc : fallback_rc;
}

int mcmpy_sx1262_set_rx_duty_cycle(mcmpy_sx1262_t *dev, uint32_t rx_us, uint32_t sleep_us) {
    if (!dev || !dev->initialized) {
        return MCMPY_RADIO_ERR_ARG;
    }
    if (rx_us == 0 || sleep_us == 0) {
        if (rx_us == 0 && sleep_us == 0) {
            return mcmpy_sx1262_start_rx(dev, 0);
        }
        return MCMPY_RADIO_ERR_ARG;
    }
    if (rx_us < RXPS_MIN_PERIOD_US || rx_us > RXPS_MAX_PERIOD_US ||
        sleep_us < RXPS_MIN_PERIOD_US || sleep_us > RXPS_MAX_PERIOD_US) {
        return MCMPY_RADIO_ERR_ARG;
    }
    dev->rx_duty_rx_us = rx_us;
    dev->rx_duty_sleep_us = sleep_us;
    dev->rx_duty_failures = 0;
    return start_rx_duty_cycle_raw(dev, rx_us, sleep_us);
}

int mcmpy_sx1262_resume_rx(mcmpy_sx1262_t *dev) {
    if (!dev || !dev->initialized) {
        return MCMPY_RADIO_ERR_ARG;
    }
    if (dev->rx_duty_rx_us && dev->rx_duty_sleep_us) {
        if (dev->rx_duty_failures >= 3) {
            return start_continuous_rx_raw(dev, 0);
        }
        return start_rx_duty_cycle_raw(dev, dev->rx_duty_rx_us, dev->rx_duty_sleep_us);
    }
    return start_continuous_rx_raw(dev, 0);
}

int mcmpy_sx1262_start_tx(mcmpy_sx1262_t *dev, const uint8_t *data, size_t len) {
    if (!dev || !dev->initialized || !data || len == 0) {
        return MCMPY_RADIO_ERR_ARG;
    }
    if (len > MCMPY_SX1262_MAX_PACKET) {
        return MCMPY_RADIO_ERR_TOO_LONG;
    }
    dev->rx_duty_armed = 0;
    int rc = set_standby_mode(dev, 1);
    if (rc != MCMPY_RADIO_OK) return rc;
    rc = set_packet_params(dev, (uint8_t)len);
    if (rc != MCMPY_RADIO_OK) return rc;
    rc = set_buffer_base(dev, 0x00, 0xFF);
    if (rc != MCMPY_RADIO_OK) return rc;
    set_antenna(dev, 1);
    uint8_t hdr[2] = {SX1262_CMD_WRITE_BUFFER, 0x00};
    rc = wait_busy(dev);
    if (rc != MCMPY_RADIO_OK) return rc;
    dev->hal.cs(dev->hal.ctx, 0);
    uint8_t status = 0;
    dev->hal.spi_xfer(dev->hal.ctx, hdr, &status, 2);
    dev->hal.spi_xfer(dev->hal.ctx, data, NULL, len);
    dev->hal.cs(dev->hal.ctx, 1);
    clear_irq_bits(dev, (uint16_t)0xFFFF);
    uint32_t airtime = mcmpy_lora_airtime_ms(dev->cfg.bw_hz, dev->cfg.sf, dev->cfg.cr,
                                             dev->cfg.preamble_len, len);
    uint32_t timeout_ms = 2u * airtime + 100u;
    uint64_t timeout_ticks64 = (uint64_t)timeout_ms * 64u; /* 1 tick = 15.625 us */
    uint32_t timeout_ticks = timeout_ticks64 > 0xFFFFFFu ? 0xFFFFFFu
                                                         : (uint32_t)timeout_ticks64;
    uint8_t tx_args[3] = {(uint8_t)(timeout_ticks >> 16), (uint8_t)(timeout_ticks >> 8),
                          (uint8_t)timeout_ticks};
    rc = cmd_write(dev, SX1262_CMD_SET_TX, tx_args, sizeof(tx_args));
    if (rc != MCMPY_RADIO_OK) return rc;
    dev->tx_busy = 1;
    dev->rx_active = 0;
    dev->cad_active = 0;
    dev->rx_activity_at = 0;
    dev->rx_header_seen = 0;
    return MCMPY_RADIO_OK;
}

/* OpenHop SX1262 CAD thresholds: 2 detection symbols, detMin 10,
 * detPeak by SF (SF7/8: 22, SF9: 24, SF10: 25, SF11: 26, SF12: 30). */
static uint8_t cad_det_peak(uint8_t sf) {
    switch (sf) {
        case 9: return 24;
        case 10: return 25;
        case 11: return 26;
        case 12: return 30;
        default: return 22;
    }
}

int mcmpy_sx1262_start_cad(mcmpy_sx1262_t *dev) {
    if (!dev || !dev->initialized) {
        return MCMPY_RADIO_ERR_ARG;
    }
    dev->rx_duty_armed = 0;
    int rc = set_standby_mode(dev, 1);
    if (rc != MCMPY_RADIO_OK) return rc;
    set_antenna(dev, 0);
    /* Re-assert IRQ masks (now including CAD bits) and clear flags. */
    rc = set_irq_config(dev);
    if (rc != MCMPY_RADIO_OK) return rc;
    uint8_t args[7] = {
        0x01, /* CAD_ON_2_SYMB */
        cad_det_peak(dev->cfg.sf),
        10, /* detMin (Semtech AN1200.48 recommendation) */
        0x00, /* exit mode: goto standby RC */
        0, 0, 0, /* no CAD timeout */
    };
    rc = cmd_write(dev, SX1262_CMD_SET_CAD_PARAMS, args, sizeof(args));
    if (rc != MCMPY_RADIO_OK) return rc;
    rc = cmd_write(dev, SX1262_CMD_SET_CAD, NULL, 0);
    if (rc != MCMPY_RADIO_OK) return rc;
    dev->cad_active = 1;
    dev->rx_active = 0;
    dev->tx_busy = 0;
    dev->rx_activity_at = 0;
    dev->rx_header_seen = 0;
    return MCMPY_RADIO_OK;
}

static int status_mode_valid(uint8_t status) {
    switch (status & 0x70) {
        case 0x20: /* STDBY_RC */
        case 0x30: /* STDBY_XOSC */
        case 0x40: /* FS */
        case 0x50: /* RX */
        case 0x60: /* TX */
            return 1;
        default:
            return 0;
    }
}

static int read_irq_status(mcmpy_sx1262_t *dev, uint16_t *irq_out) {
    uint8_t hdr[1] = {SX1262_CMD_GET_IRQ_STATUS};
    uint8_t res[3] = {0, 0, 0};
    int rc = spi_cmd(dev, hdr, 1, res, 3);
    if (rc != MCMPY_RADIO_OK) return rc;
    if (!status_mode_valid(res[0])) return MCMPY_RADIO_ERR_IO;
    uint16_t irq = (uint16_t)((res[1] << 8) | res[2]);
    if (irq & (uint16_t)~0x03FFu) return MCMPY_RADIO_ERR_IO;
    *irq_out = irq;
    return MCMPY_RADIO_OK;
}

static int set_rx_symbol_timeout(mcmpy_sx1262_t *dev, uint8_t symbols) {
    uint8_t mantissa = ((symbols > 248 ? 248 : symbols) + 1) >> 1;
    uint8_t exponent = 0;
    while (mantissa > 31) {
        mantissa = (mantissa + 3) >> 2;
        exponent++;
    }
    uint8_t count = symbols ? (uint8_t)(mantissa << (2 * exponent + 1)) : 0;
    uint8_t rc = cmd_write_u8(dev, SX1262_CMD_SET_LORA_SYMB_NUM_TIMEOUT, count);
    if (rc != MCMPY_RADIO_OK) return rc;
    if (!symbols) return MCMPY_RADIO_OK;
    uint8_t reg = (uint8_t)((mantissa << 3) | exponent);
    return write_register(dev, REG_LORA_SYNC_TIMEOUT, reg);
}

static void clear_irq_bits(mcmpy_sx1262_t *dev, uint16_t mask) {
    uint8_t clear[2] = {(uint8_t)(mask >> 8), (uint8_t)(mask & 0xFF)};
    cmd_write(dev, SX1262_CMD_CLR_IRQ_STATUS, clear, 2);
}

int mcmpy_sx1262_is_receiving(mcmpy_sx1262_t *dev) {
    if (!dev || !dev->initialized || dev->tx_busy || dev->cad_active) {
        return 0;
    }
    /* During duty-cycle sleep BUSY marks the sleep phase; probing IRQ flags
     * over SPI there could wake the chip and break the cycle. A sleeping
     * duty cycle is not receiving, so CAD/TX may wake it via standby. */
    if (dev->rx_duty_armed && dev->hal.busy && dev->hal.busy(dev->hal.ctx)) {
        return 0;
    }
    uint16_t irq = 0;
    if (read_irq_status(dev, &irq) != MCMPY_RADIO_OK) {
        return 1; /* unknown radio state must defer TX, not fail open */
    }
    /* Mirrors upstream CustomSX1262::isReceiving: latched preamble or
     * header-valid flags mean a frame is arriving; stale flags expire
     * on their stage bounds. */
    uint32_t now = dev->hal.millis ? dev->hal.millis(dev->hal.ctx) : 0;
    int header = (irq & MCMPY_IRQ_HEADER_VALID) != 0;
    int preamble = (irq & MCMPY_IRQ_PREAMBLE_DETECTED) != 0;
    if ((irq & MCMPY_IRQ_HEADER_ERR) != 0) {
        clear_irq_bits(dev, (uint16_t)(MCMPY_IRQ_PREAMBLE_DETECTED | MCMPY_IRQ_HEADER_VALID |
                                       MCMPY_IRQ_HEADER_ERR | MCMPY_IRQ_SYNC_DETECTED));
        dev->rx_activity_at = 0;
        dev->rx_header_seen = 0;
        return 0;
    }
    if (!header && dev->rx_header_seen) {
        dev->rx_activity_at = 0;
        dev->rx_header_seen = 0;
        return 0;
    }
    uint32_t pre_bound = 0, payload_bound = 0;
    if (header || preamble) {
        mcmpy_radio_rx_activity_bounds(dev->cfg.bw_hz, dev->cfg.sf, dev->cfg.cr, dev->cfg.preamble_len,
                                       &pre_bound, &payload_bound);
    }
    if (header) {
        if (!dev->rx_header_seen) {
            dev->rx_header_seen = 1;
            dev->rx_activity_at = now;
        }
        if ((uint32_t)(now - dev->rx_activity_at) > payload_bound) {
            clear_irq_bits(dev, (uint16_t)(MCMPY_IRQ_PREAMBLE_DETECTED | MCMPY_IRQ_HEADER_VALID |
                                           MCMPY_IRQ_SYNC_DETECTED));
            dev->rx_activity_at = 0;
            dev->rx_header_seen = 0;
            return 0;
        }
        return 1;
    }
    if (preamble) {
        if (dev->rx_activity_at == 0) {
            dev->rx_activity_at = now;
        }
        if ((uint32_t)(now - dev->rx_activity_at) > pre_bound) {
            clear_irq_bits(dev, (uint16_t)MCMPY_IRQ_PREAMBLE_DETECTED);
            dev->rx_activity_at = 0;
            return 0;
        }
        return 1;
    }
    dev->rx_activity_at = 0;
    dev->rx_header_seen = 0;
    return 0;
}

uint16_t mcmpy_sx1262_poll_irq(mcmpy_sx1262_t *dev) {
    if (!dev || !dev->initialized) {
        return 0;
    }
    /* Skip SPI probes while RX duty-cycle sleep is active (BUSY high). */
    if (dev->rx_duty_armed && dev->hal.busy && dev->hal.busy(dev->hal.ctx)) {
        return 0;
    }
    uint16_t irq = 0;
    if (read_irq_status(dev, &irq) != MCMPY_RADIO_OK || irq == 0) {
        return 0;
    }
    /* Preamble/header-valid bits stay latched for is_receiving(); all
     * other bits clear on read. Terminal RX bits clear everything. */
    uint16_t terminal = (uint16_t)(MCMPY_IRQ_RX_DONE | MCMPY_IRQ_TIMEOUT | MCMPY_IRQ_CRC_ERR |
                                   MCMPY_IRQ_HEADER_ERR);
    uint16_t clear_mask = irq & (uint16_t)~(MCMPY_IRQ_PREAMBLE_DETECTED | MCMPY_IRQ_HEADER_VALID);
    if (irq & terminal) {
        clear_mask = irq;
    }
    if (clear_mask) {
        uint8_t clear[2] = {(uint8_t)(clear_mask >> 8), (uint8_t)(clear_mask & 0xFF)};
        cmd_write(dev, SX1262_CMD_CLR_IRQ_STATUS, clear, 2);
    }
    dev->last_irq = irq;
    if (irq & MCMPY_IRQ_CAD_DONE) {
        dev->cad_active = 0;
    }
    if (irq == MCMPY_IRQ_TX_DONE) {
        dev->tx_busy = 0;
    } else if ((irq & MCMPY_IRQ_TIMEOUT) && dev->tx_busy) {
        dev->tx_busy = 0;
    }
    if (irq & terminal) {
        dev->rx_active = 0;
        dev->rx_activity_at = 0;
        dev->rx_header_seen = 0;
    }
    return irq;
}

int mcmpy_sx1262_read_rx(mcmpy_sx1262_t *dev, uint8_t *buf, size_t cap, size_t *out_len, int16_t *snr_q4,
                         int16_t *rssi) {
    if (!dev || !dev->initialized || !buf || !out_len) {
        return MCMPY_RADIO_ERR_ARG;
    }
    uint8_t hdr[1] = {SX1262_CMD_GET_RX_BUFFER_STATUS};
    uint8_t res[3] = {0, 0, 0};
    int rc = spi_cmd(dev, hdr, 1, res, 3);
    if (rc != MCMPY_RADIO_OK) return rc;
    uint8_t len = res[1];
    uint8_t ptr = res[2];
    *out_len = len;
    if (len > cap) {
        return MCMPY_RADIO_ERR_TOO_LONG;
    }
    uint8_t read_hdr[2] = {SX1262_CMD_READ_BUFFER, ptr};
    rc = wait_busy(dev);
    if (rc != MCMPY_RADIO_OK) return rc;
    dev->hal.cs(dev->hal.ctx, 0);
    uint8_t status = 0;
    dev->hal.spi_xfer(dev->hal.ctx, read_hdr, &status, 2);
    uint8_t sb = 0;
    dev->hal.spi_xfer(dev->hal.ctx, &sb, &sb, 1); /* status byte before data */
    if (len) {
        uint8_t zeros[16];
        size_t off = 0;
        while (off < len) {
            size_t chunk = len - off;
            if (chunk > sizeof(zeros)) chunk = sizeof(zeros);
            memset(zeros, 0, chunk);
            dev->hal.spi_xfer(dev->hal.ctx, zeros, &buf[off], chunk);
            off += chunk;
        }
    }
    dev->hal.cs(dev->hal.ctx, 1);

    uint8_t pkt_hdr[1] = {SX1262_CMD_GET_PACKET_STATUS};
    uint8_t pst[4] = {0, 0, 0, 0};
    rc = spi_cmd(dev, pkt_hdr, 1, pst, 4);
    if (rc != MCMPY_RADIO_OK) return rc;
    if (rssi) {
        *rssi = (int16_t)(-(int)pst[1] / 2);
    }
    if (snr_q4) {
        *snr_q4 = (int16_t)(int8_t)pst[2];
    }
    return MCMPY_RADIO_OK;
}

int mcmpy_sx1262_sleep(mcmpy_sx1262_t *dev, int warm_start) {
    if (!dev || !dev->initialized) {
        return MCMPY_RADIO_ERR_ARG;
    }
    int rc = cmd_write_u8(dev, SX1262_CMD_SET_SLEEP, warm_start ? 0x04 : 0x00);
    if (rc == MCMPY_RADIO_OK) {
        dev->tx_busy = 0;
        dev->rx_active = 0;
        dev->rx_duty_armed = 0;
    }
    return rc;
}

int mcmpy_sx1262_standby(mcmpy_sx1262_t *dev) {
    if (!dev || !dev->initialized) {
        return MCMPY_RADIO_ERR_ARG;
    }
    dev->rx_duty_armed = 0;
    int rc = set_standby_mode(dev, 1);
    if (rc == MCMPY_RADIO_OK) {
        dev->tx_busy = 0;
        dev->rx_active = 0;
    }
    return rc;
}

int mcmpy_sx1262_get_status(mcmpy_sx1262_t *dev, uint8_t *status) {
    if (!dev || !status) {
        return MCMPY_RADIO_ERR_ARG;
    }
    uint8_t hdr[1] = {SX1262_CMD_GET_STATUS};
    uint8_t res = 0;
    int rc = spi_cmd(dev, hdr, 1, &res, 1);
    if (rc == MCMPY_RADIO_OK) {
        *status = res;
    }
    return rc;
}

int mcmpy_sx1262_get_error(mcmpy_sx1262_t *dev, uint16_t *error) {
    if (!dev || !error) {
        return MCMPY_RADIO_ERR_ARG;
    }
    uint8_t hdr[1] = {SX1262_CMD_GET_ERROR};
    uint8_t res[3] = {0, 0, 0};
    int rc = spi_cmd(dev, hdr, 1, res, 3);
    if (rc == MCMPY_RADIO_OK) {
        *error = (uint16_t)((res[1] << 8) | res[2]);
    }
    return rc;
}

int mcmpy_sx1262_get_rssi_inst(mcmpy_sx1262_t *dev, int16_t *dbm) {
    if (!dev || !dbm || !dev->initialized) {
        return MCMPY_RADIO_ERR_ARG;
    }
    if (dev->rx_duty_armed) {
        return MCMPY_RADIO_ERR_BUSY;
    }
    uint8_t hdr[1] = {SX1262_CMD_GET_RSSI_INST};
    uint8_t res[3] = {0, 0, 0};
    int rc = spi_cmd(dev, hdr, 1, res, 3);
    if (rc == MCMPY_RADIO_OK) {
        /* Datasheet scale: RSSI result is -value/2 dBm, like packet RSSI.
         * res[0] is the status byte clocked on the first NOP. */
        uint16_t value = (uint16_t)((res[1] << 8) | res[2]);
        *dbm = (int16_t)(-(int)(value / 2));
    }
    return rc;
}

int mcmpy_sx1262_clear_error(mcmpy_sx1262_t *dev) {
    uint8_t args[2] = {0, 0};
    return cmd_write(dev, SX1262_CMD_CLR_ERRORS, args, 2);
}

/* --- generic radio ops --- */

static int sx_op_set_frequency(void *ctx, uint32_t freq_hz) {
    return mcmpy_sx1262_set_frequency((mcmpy_sx1262_t *)ctx, freq_hz);
}
static int sx_op_set_modem(void *ctx, uint32_t bw_hz, uint8_t sf, uint8_t cr) {
    return mcmpy_sx1262_set_modem((mcmpy_sx1262_t *)ctx, bw_hz, sf, cr);
}
static int sx_op_set_preamble(void *ctx, uint16_t preamble) {
    return mcmpy_sx1262_set_preamble((mcmpy_sx1262_t *)ctx, preamble);
}
static int sx_op_set_tx_power(void *ctx, int8_t dbm) {
    return mcmpy_sx1262_set_tx_power((mcmpy_sx1262_t *)ctx, dbm);
}
static int sx_op_set_rx_duty_cycle(void *ctx, uint32_t rx_us, uint32_t sleep_us) {
    return mcmpy_sx1262_set_rx_duty_cycle((mcmpy_sx1262_t *)ctx, rx_us, sleep_us);
}
static int sx_op_get_rx_duty_cycle(void *ctx, uint32_t *rx_us, uint32_t *sleep_us) {
    mcmpy_sx1262_t *dev = (mcmpy_sx1262_t *)ctx;
    if (!dev || !rx_us || !sleep_us || !dev->initialized || !dev->rx_duty_armed ||
        !dev->rx_duty_rx_us || !dev->rx_duty_sleep_us) {
        return 0;
    }
    *rx_us = dev->rx_duty_rx_us;
    *sleep_us = dev->rx_duty_sleep_us;
    return 1;
}
static int sx_op_start_tx(void *ctx, const uint8_t *data, size_t len) {
    return mcmpy_sx1262_start_tx((mcmpy_sx1262_t *)ctx, data, len);
}
static uint16_t sx_op_poll_irq(void *ctx) {
    return mcmpy_sx1262_poll_irq((mcmpy_sx1262_t *)ctx);
}
static int sx_op_read_rx(void *ctx, uint8_t *buf, size_t cap, size_t *out_len, int16_t *snr_q4,
                         int16_t *rssi) {
    return mcmpy_sx1262_read_rx((mcmpy_sx1262_t *)ctx, buf, cap, out_len, snr_q4, rssi);
}
static int sx_op_sleep(void *ctx, int warm_start) {
    return mcmpy_sx1262_sleep((mcmpy_sx1262_t *)ctx, warm_start);
}
static int sx_op_standby(void *ctx) {
    return mcmpy_sx1262_standby((mcmpy_sx1262_t *)ctx);
}
static int sx_op_resume_rx(void *ctx) {
    return mcmpy_sx1262_resume_rx((mcmpy_sx1262_t *)ctx);
}
static int sx_op_rx_active(void *ctx) {
    return ((mcmpy_sx1262_t *)ctx)->rx_active;
}
static int sx_op_tx_busy(void *ctx) {
    return ((mcmpy_sx1262_t *)ctx)->tx_busy;
}
static uint16_t sx_op_last_irq(void *ctx) {
    return ((mcmpy_sx1262_t *)ctx)->last_irq;
}
static int sx_op_get_status(void *ctx, uint8_t *status) {
    return mcmpy_sx1262_get_status((mcmpy_sx1262_t *)ctx, status);
}
static int sx_op_get_error(void *ctx, uint16_t *error) {
    return mcmpy_sx1262_get_error((mcmpy_sx1262_t *)ctx, error);
}
static int sx_op_clear_error(void *ctx) {
    return mcmpy_sx1262_clear_error((mcmpy_sx1262_t *)ctx);
}
static int sx_op_get_rssi_inst(void *ctx, int16_t *dbm) {
    return mcmpy_sx1262_get_rssi_inst((mcmpy_sx1262_t *)ctx, dbm);
}
static int sx_op_start_cad(void *ctx) {
    return mcmpy_sx1262_start_cad((mcmpy_sx1262_t *)ctx);
}
static int sx_op_is_receiving(void *ctx) {
    return mcmpy_sx1262_is_receiving((mcmpy_sx1262_t *)ctx);
}

const mcmpy_radio_ops_t mcmpy_sx1262_radio_ops = {
    .set_frequency = sx_op_set_frequency,
    .set_modem = sx_op_set_modem,
    .set_preamble = sx_op_set_preamble,
    .set_tx_power = sx_op_set_tx_power,
    .set_rx_duty_cycle = sx_op_set_rx_duty_cycle,
    .get_rx_duty_cycle = sx_op_get_rx_duty_cycle,
    .start_tx = sx_op_start_tx,
    .poll_irq = sx_op_poll_irq,
    .read_rx = sx_op_read_rx,
    .sleep = sx_op_sleep,
    .standby = sx_op_standby,
    .resume_rx = sx_op_resume_rx,
    .rx_active = sx_op_rx_active,
    .tx_busy = sx_op_tx_busy,
    .last_irq = sx_op_last_irq,
    .get_status = sx_op_get_status,
    .get_error = sx_op_get_error,
    .clear_error = sx_op_clear_error,
    .get_rssi_inst = sx_op_get_rssi_inst,
    .start_cad = sx_op_start_cad,
    .is_receiving = sx_op_is_receiving,
};
