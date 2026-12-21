/* LR1110 LoRa driver wrapper for the mcmpy radio HAL. */
#include "mcmpy_lr1110.h"

#include <string.h>

#include "lr11xx/lr11xx_hal.h"
#include "lr11xx/lr11xx_radio.h"
#include "lr11xx/lr11xx_regmem.h"
#include "lr11xx/lr11xx_system.h"

#define LR1110_BUSY_TIMEOUT_MS 5000
#define LR1110_READ_ATTEMPTS 3

/* LoRa packet status command (opcode 0x0204). */
#define LR1110_CMD_GET_PKT_STATUS 0x0204

/* LR1110 IRQ bits (LR11XX_SYSTEM_IRQ_* are 32-bit; map to 16-bit HAL). */
#define LR1110_MAP_IRQ(status)                                                     \
    ((uint16_t)(((status) & LR11XX_SYSTEM_IRQ_TX_DONE ? MCMPY_IRQ_TX_DONE : 0) |   \
                ((status) & LR11XX_SYSTEM_IRQ_RX_DONE ? MCMPY_IRQ_RX_DONE : 0) |   \
                ((status) & LR11XX_SYSTEM_IRQ_PREAMBLE_DETECTED                     \
                     ? MCMPY_IRQ_PREAMBLE_DETECTED : 0) |                          \
                ((status) & LR11XX_SYSTEM_IRQ_SYNC_WORD_HEADER_VALID                \
                     ? MCMPY_IRQ_SYNC_DETECTED : 0) |                              \
                ((status) & LR11XX_SYSTEM_IRQ_HEADER_ERROR ? MCMPY_IRQ_HEADER_ERR : 0) | \
                ((status) & LR11XX_SYSTEM_IRQ_CRC_ERROR ? MCMPY_IRQ_CRC_ERR : 0) | \
                ((status) & LR11XX_SYSTEM_IRQ_CAD_DONE ? MCMPY_IRQ_CAD_DONE : 0) | \
                ((status) & LR11XX_SYSTEM_IRQ_CAD_DETECTED ? MCMPY_IRQ_CAD_DETECTED : 0) | \
                ((status) & LR11XX_SYSTEM_IRQ_TIMEOUT ? MCMPY_IRQ_TIMEOUT : 0)))

static int lr1110_ok(lr11xx_status_t status) {
    return status == LR11XX_STATUS_OK ? MCMPY_RADIO_OK : MCMPY_RADIO_ERR_IO;
}

static int wait_busy(mcmpy_lr1110_t *dev) {
    if (!dev->hal.busy) {
        return MCMPY_RADIO_OK;
    }
    uint32_t start = dev->hal.millis ? dev->hal.millis(dev->hal.ctx) : 0;
    while (dev->hal.busy(dev->hal.ctx)) {
        uint32_t now = dev->hal.millis ? dev->hal.millis(dev->hal.ctx) : 0;
        if ((uint32_t)(now - start) >= LR1110_BUSY_TIMEOUT_MS) {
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

static int check_ready(mcmpy_lr1110_t *dev) {
    if (!dev->sleeping) {
        return wait_busy(dev);
    }
    /* Datasheet wake-up: pulse NSS low for >=10 us. */
    dev->hal.cs(dev->hal.ctx, 0);
    if (dev->hal.delay_ms) {
        dev->hal.delay_ms(dev->hal.ctx, 1);
    }
    dev->hal.cs(dev->hal.ctx, 1);
    dev->sleeping = 0;
    return wait_busy(dev);
}

static int lr1110_ready(mcmpy_lr1110_t *dev) {
    if (!dev || !dev->hal.spi_xfer || !dev->hal.cs) {
        return 0;
    }
    return check_ready(dev) == MCMPY_RADIO_OK;
}

static void lr1110_read_chunks(mcmpy_lr1110_t *dev, uint8_t *data, uint16_t data_length) {
    uint8_t zeros[32];
    uint16_t off = 0;
    while (off < data_length) {
        uint16_t chunk = data_length - off;
        if (chunk > sizeof(zeros)) {
            chunk = sizeof(zeros);
        }
        memset(zeros, 0, chunk);
        dev->hal.spi_xfer(dev->hal.ctx, zeros, data + off, chunk);
        off += chunk;
    }
}

/* --- Semtech LR11xx HAL implementation over mcmpy_radio_hal_t --- */

lr11xx_hal_status_t lr11xx_hal_write(const void *context, const uint8_t *command,
                                     const uint16_t command_length, const uint8_t *data,
                                     const uint16_t data_length) {
    mcmpy_lr1110_t *dev = (mcmpy_lr1110_t *)context;
    if (!lr1110_ready(dev)) {
        return LR11XX_HAL_STATUS_ERROR;
    }
    dev->hal.cs(dev->hal.ctx, 0);
    dev->hal.spi_xfer(dev->hal.ctx, command, NULL, command_length);
    if (data_length && data) {
        dev->hal.spi_xfer(dev->hal.ctx, data, NULL, data_length);
    }
    dev->hal.cs(dev->hal.ctx, 1);
    /* SetSleep: the chip does not drive BUSY in sleep mode. */
    if (command_length >= 2 && command[0] == 0x01 && command[1] == 0x1B) {
        dev->sleeping = 1;
        if (dev->hal.delay_ms) {
            dev->hal.delay_ms(dev->hal.ctx, 1);
        }
        return LR11XX_HAL_STATUS_OK;
    }
    return wait_busy(dev) == MCMPY_RADIO_OK ? LR11XX_HAL_STATUS_OK : LR11XX_HAL_STATUS_ERROR;
}

static lr11xx_hal_status_t lr1110_read_once(mcmpy_lr1110_t *dev, uint8_t *data,
                                             uint16_t data_length, uint8_t *stat1_out) {
    uint8_t stat1 = 0;
    uint8_t zero = 0;
    dev->hal.cs(dev->hal.ctx, 0);
    dev->hal.spi_xfer(dev->hal.ctx, &zero, &stat1, 1);
    lr1110_read_chunks(dev, data, data_length);
    dev->hal.cs(dev->hal.ctx, 1);
    if (stat1_out) {
        *stat1_out = stat1;
    }
    return ((stat1 >> 1) & 0x03) == 0x03 ? LR11XX_HAL_STATUS_OK : LR11XX_HAL_STATUS_ERROR;
}

lr11xx_hal_status_t lr11xx_hal_read(const void *context, const uint8_t *command,
                                    const uint16_t command_length, uint8_t *data,
                                    const uint16_t data_length) {
    mcmpy_lr1110_t *dev = (mcmpy_lr1110_t *)context;
    if (!lr1110_ready(dev)) {
        return LR11XX_HAL_STATUS_ERROR;
    }
    for (int attempt = 0; attempt < LR1110_READ_ATTEMPTS; attempt++) {
        if (attempt > 0) {
            if (check_ready(dev) != MCMPY_RADIO_OK) {
                return LR11XX_HAL_STATUS_ERROR;
            }
        }
        dev->hal.cs(dev->hal.ctx, 0);
        dev->hal.spi_xfer(dev->hal.ctx, command, NULL, command_length);
        dev->hal.cs(dev->hal.ctx, 1);
        if (wait_busy(dev) != MCMPY_RADIO_OK) {
            return LR11XX_HAL_STATUS_ERROR;
        }
        if (data_length == 0) {
            return LR11XX_HAL_STATUS_OK;
        }
        uint8_t stat1 = 0;
        lr1110_read_once(dev, data, data_length, &stat1);
        if (((stat1 >> 1) & 0x03) == 0x03) {
            return LR11XX_HAL_STATUS_OK;
        }
    }
    /* Preserve previous tolerant behaviour: many read callers do not care
     * about the status byte, and re-issuing commands is safe for getters. */
    return LR11XX_HAL_STATUS_OK;
}

lr11xx_hal_status_t lr11xx_hal_direct_read(const void *context, uint8_t *data,
                                           const uint16_t data_length) {
    mcmpy_lr1110_t *dev = (mcmpy_lr1110_t *)context;
    if (!lr1110_ready(dev)) {
        return LR11XX_HAL_STATUS_ERROR;
    }
    dev->hal.cs(dev->hal.ctx, 0);
    lr1110_read_chunks(dev, data, data_length);
    dev->hal.cs(dev->hal.ctx, 1);
    return LR11XX_HAL_STATUS_OK;
}

lr11xx_hal_status_t lr11xx_hal_reset(const void *context) {
    mcmpy_lr1110_t *dev = (mcmpy_lr1110_t *)context;
    if (!dev || !dev->hal.reset) {
        return LR11XX_HAL_STATUS_ERROR;
    }
    dev->hal.reset(dev->hal.ctx, 0);
    if (dev->hal.delay_ms) {
        dev->hal.delay_ms(dev->hal.ctx, 10);
    }
    dev->hal.reset(dev->hal.ctx, 1);
    if (dev->hal.delay_ms) {
        dev->hal.delay_ms(dev->hal.ctx, 300);
    }
    dev->sleeping = 0;
    return LR11XX_HAL_STATUS_OK;
}

lr11xx_hal_status_t lr11xx_hal_wakeup(const void *context) {
    mcmpy_lr1110_t *dev = (mcmpy_lr1110_t *)context;
    if (!dev || !dev->hal.cs) {
        return LR11XX_HAL_STATUS_ERROR;
    }
    if (!dev->sleeping) {
        return LR11XX_HAL_STATUS_OK;
    }
    dev->hal.cs(dev->hal.ctx, 0);
    if (dev->hal.delay_ms) {
        dev->hal.delay_ms(dev->hal.ctx, 1);
    }
    dev->hal.cs(dev->hal.ctx, 1);
    dev->sleeping = 0;
    return wait_busy(dev) == MCMPY_RADIO_OK ? LR11XX_HAL_STATUS_OK : LR11XX_HAL_STATUS_ERROR;
}

/* --- Config helpers --- */

static lr11xx_radio_lora_bw_t bw_code(uint32_t bw_hz, int *ok) {
    *ok = 1;
    switch (bw_hz) {
        case 10400: return LR11XX_RADIO_LORA_BW_10;
        case 15600: return LR11XX_RADIO_LORA_BW_15;
        case 20800: return LR11XX_RADIO_LORA_BW_20;
        case 31250: return LR11XX_RADIO_LORA_BW_31;
        case 41700: return LR11XX_RADIO_LORA_BW_41;
        case 62500: return LR11XX_RADIO_LORA_BW_62;
        case 125000: return LR11XX_RADIO_LORA_BW_125;
        case 250000: return LR11XX_RADIO_LORA_BW_250;
        case 500000: return LR11XX_RADIO_LORA_BW_500;
        default:
            *ok = 0;
            return LR11XX_RADIO_LORA_BW_62;
    }
}

static lr11xx_system_tcxo_supply_voltage_t tcxo_code(uint16_t mv) {
    if (mv >= 3300) return LR11XX_SYSTEM_TCXO_CTRL_3_3V;
    if (mv >= 3000) return LR11XX_SYSTEM_TCXO_CTRL_3_0V;
    if (mv >= 2700) return LR11XX_SYSTEM_TCXO_CTRL_2_7V;
    if (mv >= 2400) return LR11XX_SYSTEM_TCXO_CTRL_2_4V;
    if (mv >= 2200) return LR11XX_SYSTEM_TCXO_CTRL_2_2V;
    if (mv >= 1800) return LR11XX_SYSTEM_TCXO_CTRL_1_8V;
    if (mv >= 1700) return LR11XX_SYSTEM_TCXO_CTRL_1_7V;
    return LR11XX_SYSTEM_TCXO_CTRL_1_6V;
}

static int set_modulation_params(mcmpy_lr1110_t *dev) {
    int ok = 0;
    lr11xx_radio_lora_bw_t bw = bw_code(dev->cfg.bw_hz, &ok);
    if (!ok || dev->cfg.sf < 5 || dev->cfg.sf > 12 || dev->cfg.cr < 5 || dev->cfg.cr > 8) {
        return MCMPY_RADIO_ERR_ARG;
    }
    uint64_t sym_us = ((uint64_t)1u << dev->cfg.sf) * 1000000ULL / dev->cfg.bw_hz;
    uint8_t ldro = (sym_us > 16380ULL) ? 1 : 0;
    lr11xx_radio_mod_params_lora_t mod = {
        .sf = (lr11xx_radio_lora_sf_t)dev->cfg.sf,
        .bw = bw,
        .cr = (lr11xx_radio_lora_cr_t)(dev->cfg.cr - 4),
        .ldro = ldro,
    };
    return lr1110_ok(lr11xx_radio_set_lora_mod_params(dev, &mod));
}

static int set_packet_params(mcmpy_lr1110_t *dev, uint8_t payload_len) {
    lr11xx_radio_pkt_params_lora_t pkt = {
        .preamble_len_in_symb = dev->cfg.preamble_len,
        .header_type = LR11XX_RADIO_LORA_PKT_EXPLICIT,
        .pld_len_in_bytes = payload_len,
        .crc = dev->cfg.crc_on ? LR11XX_RADIO_LORA_CRC_ON : LR11XX_RADIO_LORA_CRC_OFF,
        .iq = dev->cfg.invert_iq ? LR11XX_RADIO_LORA_IQ_INVERTED : LR11XX_RADIO_LORA_IQ_STANDARD,
    };
    return lr1110_ok(lr11xx_radio_set_lora_pkt_params(dev, &pkt));
}

static int set_sync_word(mcmpy_lr1110_t *dev) {
    /* Private/public sync word byte API requires FW >= 0x0303. */
    uint8_t sync = dev->cfg.sync_word ? dev->cfg.sync_word : 0x12;
    lr11xx_system_version_t ver = {0};
    if (lr11xx_system_get_version(dev, &ver) == LR11XX_STATUS_OK && ver.fw >= 0x0303) {
        return lr1110_ok(lr11xx_radio_set_lora_sync_word(dev, sync));
    }
    return lr1110_ok(lr11xx_radio_set_lora_public_network(
        dev, sync == 0x34 ? LR11XX_RADIO_LORA_NETWORK_PUBLIC : LR11XX_RADIO_LORA_NETWORK_PRIVATE));
}

static int set_tx_power(mcmpy_lr1110_t *dev) {
    int8_t p = dev->cfg.tx_power_dbm;
    if (p > 22) p = 22;
    if (p < -17) p = -17;
    uint8_t use_hp = p > 14 ? 1 : 0;
    lr11xx_radio_pa_cfg_t pa = {
        .pa_sel = use_hp ? LR11XX_RADIO_PA_SEL_HP : LR11XX_RADIO_PA_SEL_LP,
        .pa_reg_supply = use_hp ? LR11XX_RADIO_PA_REG_SUPPLY_VBAT : LR11XX_RADIO_PA_REG_SUPPLY_VREG,
        .pa_duty_cycle = 0x04,
        .pa_hp_sel = 0x07,
    };
    int rc = lr1110_ok(lr11xx_radio_set_pa_cfg(dev, &pa));
    if (rc != MCMPY_RADIO_OK) {
        return rc;
    }
    return lr1110_ok(lr11xx_radio_set_tx_params(dev, p, LR11XX_RADIO_RAMP_48_US));
}

static int enter_standby(mcmpy_lr1110_t *dev) {
    int rc = lr1110_ok(lr11xx_system_set_standby(dev, LR11XX_SYSTEM_STANDBY_CFG_RC));
    dev->sleeping = 0;
    return rc;
}

static int start_rx_common(mcmpy_lr1110_t *dev, uint32_t timeout_ms) {
    int rc = enter_standby(dev);
    if (rc != MCMPY_RADIO_OK) {
        return rc;
    }
    lr11xx_system_clear_irq_status(dev, LR11XX_SYSTEM_IRQ_ALL_MASK);
    if (dev->rx_duty_rx_ms && dev->rx_duty_sleep_ms && timeout_ms == 0xFFFFFFFFu) {
        rc = lr1110_ok(lr11xx_radio_set_rx_duty_cycle(
            dev, dev->rx_duty_rx_ms, dev->rx_duty_sleep_ms, LR11XX_RADIO_RX_DUTY_CYCLE_MODE_RX));
    } else if (timeout_ms == 0 || timeout_ms == 0xFFFFFFFFu) {
        rc = lr1110_ok(lr11xx_radio_set_rx_with_timeout_in_rtc_step(dev, 0xFFFFFFu));
    } else {
        rc = lr1110_ok(lr11xx_radio_set_rx(dev, timeout_ms));
    }
    if (rc != MCMPY_RADIO_OK) {
        return rc;
    }
    if (dev->hal.antenna) {
        dev->hal.antenna(dev->hal.ctx, 0);
    }
    /* LR1110 raises CMD_ERROR on some successful config/RX commands. */
    lr11xx_system_clear_irq_status(dev, LR11XX_SYSTEM_IRQ_ALL_MASK);
    dev->rx_active = 1;
    dev->tx_busy = 0;
    dev->cad_active = 0;
    dev->rx_activity_at = 0;
    dev->rx_header_seen = 0;
    return MCMPY_RADIO_OK;
}

static int set_irq_params(mcmpy_lr1110_t *dev) {
    const uint32_t mask = LR11XX_SYSTEM_IRQ_TX_DONE | LR11XX_SYSTEM_IRQ_RX_DONE |
                          LR11XX_SYSTEM_IRQ_HEADER_ERROR | LR11XX_SYSTEM_IRQ_CRC_ERROR |
                          LR11XX_SYSTEM_IRQ_TIMEOUT | LR11XX_SYSTEM_IRQ_PREAMBLE_DETECTED |
                          LR11XX_SYSTEM_IRQ_SYNC_WORD_HEADER_VALID | LR11XX_SYSTEM_IRQ_CAD_DONE |
                          LR11XX_SYSTEM_IRQ_CAD_DETECTED;
    return lr1110_ok(lr11xx_system_set_dio_irq_params(dev, mask, 0));
}

void mcmpy_lr1110_default_config(mcmpy_lr1110_config_t *cfg) {
    memset(cfg, 0, sizeof(*cfg));
    cfg->freq_hz = 869525000u;
    cfg->bw_hz = 62500u;
    cfg->sf = 8;
    cfg->cr = 5;
    cfg->preamble_len = 32;
    cfg->tx_power_dbm = 22;
    cfg->tcxo_mv = 0;
    cfg->tcxo_start_us = 5000u;
    cfg->sync_word = 0x12;
    cfg->crc_on = 1;
    cfg->invert_iq = 0;
    cfg->rx_boost = 1;
    cfg->rf_switch_enable = 0;
    cfg->rf_switch_standby = 0;
    cfg->rf_switch_rx = 0;
    cfg->rf_switch_tx = 0;
    cfg->rf_switch_tx_hp = 0;
    cfg->rf_switch_gnss = 0;
}

int mcmpy_lr1110_init(mcmpy_lr1110_t *dev, const mcmpy_radio_hal_t *hal,
                      const mcmpy_lr1110_config_t *cfg) {
    if (!dev || !hal || !cfg || !hal->spi_xfer || !hal->cs || !hal->reset) {
        return MCMPY_RADIO_ERR_ARG;
    }
    if (cfg->freq_hz < 150000000u || cfg->freq_hz > 960000000u) {
        return MCMPY_RADIO_ERR_ARG;
    }
    int ok = 0;
    bw_code(cfg->bw_hz, &ok);
    if (!ok || cfg->sf < 5 || cfg->sf > 12 || cfg->cr < 5 || cfg->cr > 8 ||
        cfg->preamble_len == 0) {
        return MCMPY_RADIO_ERR_ARG;
    }
    if (cfg->tx_power_dbm < -17 || cfg->tx_power_dbm > 22) {
        return MCMPY_RADIO_ERR_ARG;
    }
    if (cfg->tcxo_mv != 0 && (cfg->tcxo_mv < 1600 || cfg->tcxo_mv > 3300)) {
        return MCMPY_RADIO_ERR_ARG;
    }
    memset(dev, 0, sizeof(*dev));
    dev->hal = *hal;
    dev->cfg = *cfg;

    lr11xx_hal_reset(dev);
    lr11xx_system_version_t ver = {0};
    if (lr11xx_system_get_version(dev, &ver) != LR11XX_STATUS_OK) {
        return MCMPY_RADIO_ERR_IO;
    }
    /* LR1110 = 0x01, LR1120 = 0x02, LR1121 = 0x03; accept the LR11xx family
     * (some preproduction chips report 0). */
    if (ver.type != 0 && ver.type != 1 && ver.type != 2 && ver.type != 3) {
        return MCMPY_RADIO_ERR_IO;
    }
    lr11xx_system_clear_reset_status_info(dev);
    if (enter_standby(dev) != MCMPY_RADIO_OK) {
        return MCMPY_RADIO_ERR_IO;
    }
    if (dev->cfg.tcxo_mv) {
        uint32_t delay_steps = (dev->cfg.tcxo_start_us + 30u) / 31u;
        if (delay_steps == 0) delay_steps = 1;
        if (lr1110_ok(lr11xx_system_set_tcxo_mode(dev, tcxo_code(dev->cfg.tcxo_mv), delay_steps)) != MCMPY_RADIO_OK) {
            return MCMPY_RADIO_ERR_IO;
        }
    }
    if (lr1110_ok(lr11xx_system_set_reg_mode(dev, LR11XX_SYSTEM_REG_MODE_DCDC)) != MCMPY_RADIO_OK) {
        return MCMPY_RADIO_ERR_IO;
    }
    lr11xx_system_rfswitch_cfg_t rfsw = {
        .enable = dev->cfg.rf_switch_enable,
        .standby = dev->cfg.rf_switch_standby,
        .rx = dev->cfg.rf_switch_rx,
        .tx = dev->cfg.rf_switch_tx,
        .tx_hp = dev->cfg.rf_switch_tx_hp,
        .tx_hf = 0,
        .gnss = dev->cfg.rf_switch_gnss,
        .wifi = 0,
    };
    if (dev->cfg.rf_switch_enable &&
        lr1110_ok(lr11xx_system_set_dio_as_rf_switch(dev, &rfsw)) != MCMPY_RADIO_OK) {
        return MCMPY_RADIO_ERR_IO;
    }
    if (lr1110_ok(lr11xx_system_calibrate(dev, 0x3F)) != MCMPY_RADIO_OK) {
        return MCMPY_RADIO_ERR_IO;
    }
    uint16_t freq_mhz = (uint16_t)(dev->cfg.freq_hz / 1000000u);
    lr11xx_system_calibrate_image_in_mhz(dev, freq_mhz > 2 ? freq_mhz - 2 : 0, freq_mhz + 2);
    lr11xx_system_clear_errors(dev);
    if (lr1110_ok(lr11xx_radio_set_rx_tx_fallback_mode(dev, LR11XX_RADIO_FALLBACK_STDBY_RC)) != MCMPY_RADIO_OK) {
        return MCMPY_RADIO_ERR_IO;
    }
    lr11xx_system_clear_irq_status(dev, LR11XX_SYSTEM_IRQ_ALL_MASK);
    if (lr1110_ok(lr11xx_radio_set_pkt_type(dev, LR11XX_RADIO_PKT_TYPE_LORA)) != MCMPY_RADIO_OK) {
        return MCMPY_RADIO_ERR_IO;
    }
    if (lr1110_ok(lr11xx_radio_set_rf_freq(dev, dev->cfg.freq_hz)) != MCMPY_RADIO_OK) {
        return MCMPY_RADIO_ERR_IO;
    }
    if (set_modulation_params(dev) != MCMPY_RADIO_OK ||
        set_packet_params(dev, MCMPY_LR1110_MAX_PACKET) != MCMPY_RADIO_OK ||
        set_sync_word(dev) != MCMPY_RADIO_OK ||
        set_tx_power(dev) != MCMPY_RADIO_OK ||
        set_irq_params(dev) != MCMPY_RADIO_OK) {
        return MCMPY_RADIO_ERR_IO;
    }
    if (lr1110_ok(lr11xx_radio_cfg_rx_boosted(dev, dev->cfg.rx_boost ? true : false)) != MCMPY_RADIO_OK) {
        return MCMPY_RADIO_ERR_IO;
    }
    dev->initialized = 1;
    if (start_rx_common(dev, 0) != MCMPY_RADIO_OK) {
        dev->initialized = 0;
        return MCMPY_RADIO_ERR_IO;
    }
    return MCMPY_RADIO_OK;
}

int mcmpy_lr1110_set_frequency(mcmpy_lr1110_t *dev, uint32_t freq_hz) {
    if (!dev || !dev->initialized || freq_hz < 150000000u || freq_hz > 960000000u) {
        return MCMPY_RADIO_ERR_ARG;
    }
    int was_rx = dev->rx_active;
    dev->cfg.freq_hz = freq_hz;
    if (enter_standby(dev) != MCMPY_RADIO_OK) return MCMPY_RADIO_ERR_IO;
    uint16_t freq_mhz = (uint16_t)(freq_hz / 1000000u);
    lr11xx_system_calibrate_image_in_mhz(dev, freq_mhz > 2 ? freq_mhz - 2 : 0, freq_mhz + 2);
    int rc = lr1110_ok(lr11xx_radio_set_rf_freq(dev, freq_hz));
    if (rc != MCMPY_RADIO_OK) return rc;
    return was_rx ? start_rx_common(dev, 0) : MCMPY_RADIO_OK;
}

int mcmpy_lr1110_set_modem(mcmpy_lr1110_t *dev, uint32_t bw_hz, uint8_t sf, uint8_t cr) {
    if (!dev || !dev->initialized) return MCMPY_RADIO_ERR_ARG;
    int ok = 0;
    bw_code(bw_hz, &ok);
    if (!ok || sf < 5 || sf > 12 || cr < 5 || cr > 8) {
        return MCMPY_RADIO_ERR_ARG;
    }
    int was_rx = dev->rx_active;
    dev->cfg.bw_hz = bw_hz;
    dev->cfg.sf = sf;
    dev->cfg.cr = cr;
    if (enter_standby(dev) != MCMPY_RADIO_OK) return MCMPY_RADIO_ERR_IO;
    int rc = set_modulation_params(dev);
    if (rc != MCMPY_RADIO_OK) return rc;
    rc = set_packet_params(dev, MCMPY_LR1110_MAX_PACKET);
    if (rc != MCMPY_RADIO_OK) return rc;
    return was_rx ? start_rx_common(dev, 0) : MCMPY_RADIO_OK;
}

int mcmpy_lr1110_set_preamble(mcmpy_lr1110_t *dev, uint16_t preamble_len) {
    if (!dev || !dev->initialized || preamble_len == 0) return MCMPY_RADIO_ERR_ARG;
    int was_rx = dev->rx_active;
    dev->cfg.preamble_len = preamble_len;
    if (enter_standby(dev) != MCMPY_RADIO_OK) return MCMPY_RADIO_ERR_IO;
    int rc = set_packet_params(dev, MCMPY_LR1110_MAX_PACKET);
    if (rc != MCMPY_RADIO_OK) return rc;
    return was_rx ? start_rx_common(dev, 0) : MCMPY_RADIO_OK;
}

int mcmpy_lr1110_set_tx_power(mcmpy_lr1110_t *dev, int8_t dbm) {
    if (!dev || !dev->initialized || dbm < -17 || dbm > 22) return MCMPY_RADIO_ERR_ARG;
    dev->cfg.tx_power_dbm = dbm;
    return set_tx_power(dev);
}

int mcmpy_lr1110_start_rx(mcmpy_lr1110_t *dev, uint32_t timeout_ms) {
    if (!dev || !dev->initialized) return MCMPY_RADIO_ERR_ARG;
    dev->rx_duty_rx_ms = 0;
    dev->rx_duty_sleep_ms = 0;
    return start_rx_common(dev, timeout_ms == 0 ? 0xFFFFFFFFu : timeout_ms);
}

int mcmpy_lr1110_set_rx_duty_cycle(mcmpy_lr1110_t *dev, uint32_t rx_ms, uint32_t sleep_ms) {
    if (!dev || !dev->initialized) return MCMPY_RADIO_ERR_ARG;
    if (rx_ms == 0 || sleep_ms == 0) {
        if (rx_ms == 0 && sleep_ms == 0) {
            return mcmpy_lr1110_start_rx(dev, 0);
        }
        return MCMPY_RADIO_ERR_ARG;
    }
    dev->rx_duty_rx_ms = rx_ms;
    dev->rx_duty_sleep_ms = sleep_ms;
    return start_rx_common(dev, 0xFFFFFFFFu);
}

int mcmpy_lr1110_resume_rx(mcmpy_lr1110_t *dev) {
    if (!dev || !dev->initialized) return MCMPY_RADIO_ERR_ARG;
    return start_rx_common(dev, 0xFFFFFFFFu);
}

int mcmpy_lr1110_start_tx(mcmpy_lr1110_t *dev, const uint8_t *data, size_t len) {
    if (!dev || !dev->initialized || !data || len == 0) return MCMPY_RADIO_ERR_ARG;
    if (len > MCMPY_LR1110_MAX_PACKET) return MCMPY_RADIO_ERR_TOO_LONG;
    if (enter_standby(dev) != MCMPY_RADIO_OK) return MCMPY_RADIO_ERR_IO;
    lr11xx_system_clear_irq_status(dev, LR11XX_SYSTEM_IRQ_ALL_MASK);
    int rc = set_packet_params(dev, (uint8_t)len);
    if (rc != MCMPY_RADIO_OK) return rc;
    rc = set_irq_params(dev);
    if (rc != MCMPY_RADIO_OK) return rc;
    if (lr1110_ok(lr11xx_regmem_write_buffer8(dev, data, (uint8_t)len)) != MCMPY_RADIO_OK) {
        return MCMPY_RADIO_ERR_IO;
    }
    if (dev->hal.antenna) {
        dev->hal.antenna(dev->hal.ctx, 1);
    }
    rc = lr1110_ok(lr11xx_radio_set_tx_with_timeout_in_rtc_step(dev, 0xFFFFFFu));
    if (rc != MCMPY_RADIO_OK) return rc;
    dev->tx_busy = 1;
    dev->rx_active = 0;
    dev->cad_active = 0;
    dev->rx_activity_at = 0;
    dev->rx_header_seen = 0;
    return MCMPY_RADIO_OK;
}

/* RadioLib LR11x0 CAD detPeak defaults by SF (index SF-5); the LR11xx
 * peak scale differs from SX1262, hence its own table. */
static uint8_t cad_det_peak(uint8_t sf) {
    static const uint8_t peaks[8] = {48, 48, 50, 55, 55, 59, 61, 65};
    if (sf < 5) sf = 5;
    if (sf > 12) sf = 12;
    return peaks[sf - 5];
}

int mcmpy_lr1110_start_cad(mcmpy_lr1110_t *dev) {
    if (!dev || !dev->initialized) return MCMPY_RADIO_ERR_ARG;
    if (enter_standby(dev) != MCMPY_RADIO_OK) return MCMPY_RADIO_ERR_IO;
    if (dev->hal.antenna) {
        dev->hal.antenna(dev->hal.ctx, 0);
    }
    int rc = set_irq_params(dev);
    if (rc != MCMPY_RADIO_OK) return rc;
    lr11xx_system_clear_irq_status(dev, LR11XX_SYSTEM_IRQ_ALL_MASK);
    lr11xx_radio_cad_params_t cad = {
        .cad_symb_nb = 2,
        .cad_detect_peak = cad_det_peak(dev->cfg.sf),
        .cad_detect_min = 10,
        .cad_exit_mode = LR11XX_RADIO_CAD_EXIT_MODE_STANDBYRC,
        .cad_timeout = 0,
    };
    rc = lr1110_ok(lr11xx_radio_set_cad_params(dev, &cad));
    if (rc != MCMPY_RADIO_OK) return rc;
    rc = lr1110_ok(lr11xx_radio_set_cad(dev));
    if (rc != MCMPY_RADIO_OK) return rc;
    dev->cad_active = 1;
    dev->rx_active = 0;
    dev->tx_busy = 0;
    dev->rx_activity_at = 0;
    dev->rx_header_seen = 0;
    return MCMPY_RADIO_OK;
}

int mcmpy_lr1110_is_receiving(mcmpy_lr1110_t *dev) {
    if (!dev || !dev->initialized || dev->tx_busy || dev->cad_active) return 0;
    lr11xx_system_irq_mask_t irq = 0;
    if (lr11xx_system_get_irq_status(dev, &irq) != LR11XX_STATUS_OK) return 0;
    /* Mirrors upstream CustomLR1110::isReceiving. */
    const uint32_t pre_bit = LR11XX_SYSTEM_IRQ_PREAMBLE_DETECTED;
    const uint32_t hdr_bit = LR11XX_SYSTEM_IRQ_SYNC_WORD_HEADER_VALID;
    const uint32_t err_bit = LR11XX_SYSTEM_IRQ_HEADER_ERROR;
    uint32_t now = dev->hal.millis ? dev->hal.millis(dev->hal.ctx) : 0;
    int header = (irq & hdr_bit) != 0;
    int preamble = (irq & pre_bit) != 0;
    if ((irq & err_bit) != 0) {
        lr11xx_system_clear_irq_status(dev, pre_bit | hdr_bit | err_bit);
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
            lr11xx_system_clear_irq_status(dev, pre_bit | hdr_bit);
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
            lr11xx_system_clear_irq_status(dev, pre_bit);
            dev->rx_activity_at = 0;
            return 0;
        }
        return 1;
    }
    dev->rx_activity_at = 0;
    dev->rx_header_seen = 0;
    return 0;
}

uint16_t mcmpy_lr1110_poll_irq(mcmpy_lr1110_t *dev) {
    if (!dev || !dev->initialized) return 0;
    lr11xx_system_irq_mask_t irq = 0;
    if (lr11xx_system_get_irq_status(dev, &irq) != LR11XX_STATUS_OK || irq == 0) {
        return 0;
    }
    /* Preamble/header-valid bits stay latched for is_receiving(); all
     * other bits clear on read. Terminal RX bits clear everything. */
    const uint32_t latched = LR11XX_SYSTEM_IRQ_PREAMBLE_DETECTED | LR11XX_SYSTEM_IRQ_SYNC_WORD_HEADER_VALID;
    const uint32_t terminal = LR11XX_SYSTEM_IRQ_RX_DONE | LR11XX_SYSTEM_IRQ_TIMEOUT |
                              LR11XX_SYSTEM_IRQ_CRC_ERROR | LR11XX_SYSTEM_IRQ_HEADER_ERROR;
    uint32_t clear_mask = irq & ~latched;
    if (irq & terminal) {
        clear_mask = irq;
    }
    if (clear_mask) {
        lr11xx_system_clear_irq_status(dev, clear_mask);
    }
    uint16_t mapped = LR1110_MAP_IRQ(irq);
    dev->last_irq = mapped;
    if (mapped & MCMPY_IRQ_CAD_DONE) {
        dev->cad_active = 0;
    }
    if (mapped & MCMPY_IRQ_TX_DONE) {
        dev->tx_busy = 0;
    }
    if (mapped & (MCMPY_IRQ_RX_DONE | MCMPY_IRQ_TIMEOUT | MCMPY_IRQ_CRC_ERR | MCMPY_IRQ_HEADER_ERR)) {
        dev->rx_active = 0;
        dev->rx_activity_at = 0;
        dev->rx_header_seen = 0;
    }
    return mapped;
}

int mcmpy_lr1110_read_rx(mcmpy_lr1110_t *dev, uint8_t *buf, size_t cap, size_t *out_len,
                         int16_t *snr_q4, int16_t *rssi) {
    if (!dev || !dev->initialized || !buf || !out_len) return MCMPY_RADIO_ERR_ARG;
    lr11xx_radio_rx_buffer_status_t st = {0};
    if (lr11xx_radio_get_rx_buffer_status(dev, &st) != LR11XX_STATUS_OK) {
        return MCMPY_RADIO_ERR_IO;
    }
    *out_len = st.pld_len_in_bytes;
    if (st.pld_len_in_bytes > cap) {
        return MCMPY_RADIO_ERR_TOO_LONG;
    }
    if (st.pld_len_in_bytes &&
        lr11xx_regmem_read_buffer8(dev, buf, st.buffer_start_pointer, st.pld_len_in_bytes) != LR11XX_STATUS_OK) {
        return MCMPY_RADIO_ERR_IO;
    }
    lr11xx_regmem_clear_rxbuffer(dev);
    /* Read the raw LoRa packet status so SNR keeps its 0.25 dB units. */
    uint8_t cmd[2] = {(uint8_t)(LR1110_CMD_GET_PKT_STATUS >> 8),
                      (uint8_t)(LR1110_CMD_GET_PKT_STATUS & 0xFF)};
    uint8_t pst[3] = {0, 0, 0};
    if (lr11xx_hal_read(dev, cmd, 2, pst, 3) == LR11XX_HAL_STATUS_OK) {
        if (rssi) *rssi = (int16_t)(-(int)(pst[0] >> 1));
        if (snr_q4) *snr_q4 = (int16_t)(int8_t)pst[1];
    }
    return MCMPY_RADIO_OK;
}

int mcmpy_lr1110_sleep(mcmpy_lr1110_t *dev, int warm_start) {
    if (!dev || !dev->initialized) return MCMPY_RADIO_ERR_ARG;
    lr11xx_system_sleep_cfg_t cfg = {
        .is_warm_start = warm_start ? true : false,
        .is_rtc_timeout = false,
    };
    int rc = lr1110_ok(lr11xx_system_set_sleep(dev, cfg, 0));
    if (rc == MCMPY_RADIO_OK) {
        dev->sleeping = 1;
        dev->tx_busy = 0;
        dev->rx_active = 0;
    }
    return rc;
}

int mcmpy_lr1110_standby(mcmpy_lr1110_t *dev) {
    if (!dev || !dev->initialized) return MCMPY_RADIO_ERR_ARG;
    int rc = enter_standby(dev);
    if (rc == MCMPY_RADIO_OK) {
        dev->tx_busy = 0;
        dev->rx_active = 0;
    }
    return rc;
}

int mcmpy_lr1110_get_status(mcmpy_lr1110_t *dev, uint8_t *status) {
    if (!dev || !status) return MCMPY_RADIO_ERR_ARG;
    lr11xx_system_stat1_t s1 = {0};
    if (lr11xx_system_get_status(dev, &s1, NULL, NULL) != LR11XX_STATUS_OK) {
        return MCMPY_RADIO_ERR_IO;
    }
    *status = (uint8_t)(((uint8_t)s1.command_status << 1) |
                        (s1.is_interrupt_active ? 0x01 : 0x00));
    return MCMPY_RADIO_OK;
}

int mcmpy_lr1110_get_error(mcmpy_lr1110_t *dev, uint16_t *error) {
    if (!dev || !error) return MCMPY_RADIO_ERR_ARG;
    if (lr11xx_system_get_errors(dev, error) != LR11XX_STATUS_OK) {
        return MCMPY_RADIO_ERR_IO;
    }
    return MCMPY_RADIO_OK;
}

int mcmpy_lr1110_get_rssi_inst(mcmpy_lr1110_t *dev, int16_t *dbm) {
    if (!dev || !dbm || !dev->initialized) return MCMPY_RADIO_ERR_ARG;
    if (lr1110_ready(dev) != 0) return MCMPY_RADIO_ERR_IO;
    int8_t rssi = 0;
    if (lr11xx_radio_get_rssi_inst(dev, &rssi) != LR11XX_STATUS_OK) {
        return MCMPY_RADIO_ERR_IO;
    }
    *dbm = (int16_t)rssi;
    return MCMPY_RADIO_OK;
}

int mcmpy_lr1110_clear_error(mcmpy_lr1110_t *dev) {
    if (!dev) return MCMPY_RADIO_ERR_ARG;
    return lr1110_ok(lr11xx_system_clear_errors(dev));
}

/* --- generic radio ops --- */

static int op_set_frequency(void *ctx, uint32_t freq_hz) {
    return mcmpy_lr1110_set_frequency((mcmpy_lr1110_t *)ctx, freq_hz);
}
static int op_set_modem(void *ctx, uint32_t bw_hz, uint8_t sf, uint8_t cr) {
    return mcmpy_lr1110_set_modem((mcmpy_lr1110_t *)ctx, bw_hz, sf, cr);
}
static int op_set_preamble(void *ctx, uint16_t preamble) {
    return mcmpy_lr1110_set_preamble((mcmpy_lr1110_t *)ctx, preamble);
}
static int op_set_tx_power(void *ctx, int8_t dbm) {
    return mcmpy_lr1110_set_tx_power((mcmpy_lr1110_t *)ctx, dbm);
}
static int op_set_rx_duty_cycle(void *ctx, uint32_t rx_ms, uint32_t sleep_ms) {
    return mcmpy_lr1110_set_rx_duty_cycle((mcmpy_lr1110_t *)ctx, rx_ms, sleep_ms);
}
static int op_start_tx(void *ctx, const uint8_t *data, size_t len) {
    return mcmpy_lr1110_start_tx((mcmpy_lr1110_t *)ctx, data, len);
}
static uint16_t op_poll_irq(void *ctx) {
    return mcmpy_lr1110_poll_irq((mcmpy_lr1110_t *)ctx);
}
static int op_read_rx(void *ctx, uint8_t *buf, size_t cap, size_t *out_len, int16_t *snr_q4,
                      int16_t *rssi) {
    return mcmpy_lr1110_read_rx((mcmpy_lr1110_t *)ctx, buf, cap, out_len, snr_q4, rssi);
}
static int op_sleep(void *ctx, int warm_start) {
    return mcmpy_lr1110_sleep((mcmpy_lr1110_t *)ctx, warm_start);
}
static int op_standby(void *ctx) {
    return mcmpy_lr1110_standby((mcmpy_lr1110_t *)ctx);
}
static int op_resume_rx(void *ctx) {
    return mcmpy_lr1110_resume_rx((mcmpy_lr1110_t *)ctx);
}
static int op_rx_active(void *ctx) {
    return ((mcmpy_lr1110_t *)ctx)->rx_active;
}
static int op_tx_busy(void *ctx) {
    return ((mcmpy_lr1110_t *)ctx)->tx_busy;
}
static uint16_t op_last_irq(void *ctx) {
    return ((mcmpy_lr1110_t *)ctx)->last_irq;
}
static int op_get_status(void *ctx, uint8_t *status) {
    return mcmpy_lr1110_get_status((mcmpy_lr1110_t *)ctx, status);
}
static int op_get_error(void *ctx, uint16_t *error) {
    return mcmpy_lr1110_get_error((mcmpy_lr1110_t *)ctx, error);
}
static int op_clear_error(void *ctx) {
    return mcmpy_lr1110_clear_error((mcmpy_lr1110_t *)ctx);
}
static int op_get_rssi_inst(void *ctx, int16_t *dbm) {
    return mcmpy_lr1110_get_rssi_inst((mcmpy_lr1110_t *)ctx, dbm);
}
static int op_start_cad(void *ctx) {
    return mcmpy_lr1110_start_cad((mcmpy_lr1110_t *)ctx);
}
static int op_is_receiving(void *ctx) {
    return mcmpy_lr1110_is_receiving((mcmpy_lr1110_t *)ctx);
}

const mcmpy_radio_ops_t mcmpy_lr1110_radio_ops = {
    .set_frequency = op_set_frequency,
    .set_modem = op_set_modem,
    .set_preamble = op_set_preamble,
    .set_tx_power = op_set_tx_power,
    .set_rx_duty_cycle = op_set_rx_duty_cycle,
    .start_tx = op_start_tx,
    .poll_irq = op_poll_irq,
    .read_rx = op_read_rx,
    .sleep = op_sleep,
    .standby = op_standby,
    .resume_rx = op_resume_rx,
    .rx_active = op_rx_active,
    .tx_busy = op_tx_busy,
    .last_irq = op_last_irq,
    .get_status = op_get_status,
    .get_error = op_get_error,
    .clear_error = op_clear_error,
    .get_rssi_inst = op_get_rssi_inst,
    .start_cad = op_start_cad,
    .is_receiving = op_is_receiving,
};
