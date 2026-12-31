#include "mcmpy_radio.h"
#include "mcmpy.h"

#include <stdio.h>
#include <string.h>

static int failures = 0;
#define CHECK(cond)                                                               \
    do {                                                                          \
        if (!(cond)) {                                                            \
            fprintf(stderr, "FAIL %s:%d: %s\n", __FILE__, __LINE__, #cond);       \
            failures++;                                                           \
        }                                                                         \
    } while (0)

#define MAX_LOG 128

typedef struct {
    uint8_t op;
    uint8_t args[16];
    int arglen;
    uint8_t data[256];
    int datalen;
} log_entry_t;

typedef struct {
    uint8_t status;
    uint16_t irq;
    uint16_t errors;
    uint8_t rx_buf[256];
    uint8_t rx_len;
    uint8_t rx_ptr;
    uint8_t rssi_raw;
    uint16_t rssi_inst_raw;
    int8_t snr_raw;
    uint32_t millis;
    int busy_force;
    int busy_ticks;
    int antenna_last;
    int antenna_calls;
    int reset_low;
    int reset_high;
    log_entry_t log[MAX_LOG];
    int log_count;
    int cs_active;
    int have_cmd;
    int cur_log;
    uint8_t resp[300];
    int resp_len;
    int resp_pos;
    int write_active;
    int write_offset;
    uint8_t mod_params[4];
    uint8_t pkt_params[6];
    uint8_t tx_params[2];
    uint8_t pa_params[4];
    uint8_t irq_args[8];
    uint8_t tcxo_args[4];
    uint32_t rx_timeout;
    uint32_t freq_reg;
    uint32_t reg_write_addr;
    uint8_t reg_write_val;
    uint8_t reg_read_val;
} fake_t;

static void fake_cs(void *ctx, int level) {
    fake_t *f = (fake_t *)ctx;
    if (level == 0) {
        f->cs_active = 1;
        f->have_cmd = 0;
        f->resp_len = 0;
        f->resp_pos = 0;
        f->write_active = 0;
    } else {
        f->cs_active = 0;
        f->have_cmd = 0;
        f->write_active = 0;
    }
}

static void fake_spi(void *ctx, const uint8_t *tx, uint8_t *rx, size_t len) {
    fake_t *f = (fake_t *)ctx;
    if (!f->cs_active) {
        if (rx) memset(rx, 0, len);
        return;
    }
    if (!f->have_cmd) {
        f->have_cmd = 1;
        uint8_t op = tx[0];
        int idx = f->log_count < MAX_LOG ? f->log_count++ : MAX_LOG - 1;
        f->cur_log = idx;
        log_entry_t *e = &f->log[idx];
        memset(e, 0, sizeof(*e));
        e->op = op;
        e->arglen = (int)len - 1;
        if (e->arglen > 15) e->arglen = 15;
        for (int i = 0; i < e->arglen; i++) e->args[i] = tx[1 + i];
        if (rx) {
            memset(rx, 0, len);
            rx[0] = f->status;
        }
        switch (op) {
            case 0x86:
                if (len >= 5) {
                    f->freq_reg = ((uint32_t)tx[1] << 24) | ((uint32_t)tx[2] << 16) | ((uint32_t)tx[3] << 8) | tx[4];
                }
                break;
            case 0x8B:
                if (len >= 5) memcpy(f->mod_params, &tx[1], 4);
                break;
            case 0x8C:
                if (len >= 7) memcpy(f->pkt_params, &tx[1], 6);
                break;
            case 0x8E:
                if (len >= 3) memcpy(f->tx_params, &tx[1], 2);
                break;
            case 0x95:
                if (len >= 5) memcpy(f->pa_params, &tx[1], 4);
                break;
            case 0x08:
                if (len >= 9) memcpy(f->irq_args, &tx[1], 8);
                break;
            case 0x97:
                if (len >= 5) memcpy(f->tcxo_args, &tx[1], 4);
                break;
            case 0x82:
                if (len >= 4) f->rx_timeout = ((uint32_t)tx[1] << 16) | ((uint32_t)tx[2] << 8) | tx[3];
                break;
            case 0x02:
                if (len >= 3) f->irq &= (uint16_t)~(((uint16_t)tx[1] << 8) | tx[2]);
                break;
            case 0x0D:
                if (len >= 4) {
                    f->reg_write_addr = ((uint32_t)tx[1] << 8) | tx[2];
                    f->reg_write_val = tx[3];
                }
                break;
            case 0x0E:
                f->write_active = 1;
                f->write_offset = (len >= 2) ? tx[1] : 0;
                break;
            case 0x12:
                f->resp[0] = f->status;
                f->resp[1] = (uint8_t)(f->irq >> 8);
                f->resp[2] = (uint8_t)(f->irq & 0xFF);
                f->resp_len = 3;
                break;
            case 0x13:
                f->resp[0] = f->status;
                f->resp[1] = f->rx_len;
                f->resp[2] = f->rx_ptr;
                f->resp_len = 3;
                break;
            case 0x14:
                f->resp[0] = f->status;
                f->resp[1] = f->rssi_raw;
                f->resp[2] = (uint8_t)f->snr_raw;
                f->resp[3] = 0;
                f->resp_len = 4;
                break;
            case 0x15:
                f->resp[0] = f->status;
                f->resp[1] = (uint8_t)(f->rssi_inst_raw >> 8);
                f->resp[2] = (uint8_t)(f->rssi_inst_raw & 0xFF);
                f->resp_len = 3;
                break;
            case 0xC0:
                f->resp[0] = f->status;
                f->resp_len = 1;
                break;
            case 0x17:
                f->resp[0] = f->status;
                f->resp[1] = (uint8_t)(f->errors >> 8);
                f->resp[2] = (uint8_t)(f->errors & 0xFF);
                f->resp_len = 3;
                break;
            case 0x1D:
                f->resp[0] = f->reg_read_val;
                f->resp_len = 1;
                break;
            case 0x1E: {
                int off = (len >= 2) ? tx[1] : 0;
                f->resp[0] = f->status;
                int n = f->rx_len;
                if (off + n > 256) n = 256 - off;
                for (int i = 0; i < n; i++) f->resp[1 + i] = f->rx_buf[off + i];
                f->resp_len = 1 + n;
                break;
            }
            default:
                break;
        }
        return;
    }
    if (f->write_active) {
        log_entry_t *e = &f->log[f->cur_log];
        for (size_t i = 0; i < len; i++) {
            if (e->datalen < 256) e->data[e->datalen++] = tx[i];
            if (f->write_offset + (int)i < 256) f->rx_buf[f->write_offset + (int)i] = tx[i];
        }
        if (rx) memset(rx, 0, len);
        return;
    }
    if (rx) {
        memset(rx, 0, len);
        for (size_t i = 0; i < len && f->resp_pos < f->resp_len; i++) {
            rx[i] = f->resp[f->resp_pos++];
        }
    }
}

static int fake_busy(void *ctx) {
    fake_t *f = (fake_t *)ctx;
    if (f->busy_force) return 1;
    if (f->busy_ticks > 0) {
        f->busy_ticks--;
        return 1;
    }
    return 0;
}

static uint32_t fake_millis(void *ctx) {
    return ((fake_t *)ctx)->millis;
}

static void fake_delay_ms(void *ctx, uint32_t ms) {
    ((fake_t *)ctx)->millis += ms;
}

static void fake_reset(void *ctx, int level) {
    fake_t *f = (fake_t *)ctx;
    if (level) {
        f->reset_high++;
        f->status = 0xA2;
    } else {
        f->reset_low++;
    }
}

static void fake_antenna(void *ctx, int tx) {
    fake_t *f = (fake_t *)ctx;
    f->antenna_last = tx;
    f->antenna_calls++;
}

static void setup(fake_t *f, mcmpy_sx1262_t *dev, mcmpy_radio_hal_t *hal, mcmpy_sx1262_config_t *cfg,
                  int use_reset) {
    (void)dev;
    memset(f, 0, sizeof(*f));
    f->status = 0xA2; /* STDBY_RC */
    memset(hal, 0, sizeof(*hal));
    hal->ctx = f;
    hal->spi_xfer = fake_spi;
    hal->cs = fake_cs;
    hal->reset = use_reset ? fake_reset : NULL;
    hal->busy = fake_busy;
    hal->millis = fake_millis;
    hal->delay_ms = fake_delay_ms;
    hal->antenna = fake_antenna;
    mcmpy_sx1262_default_config(cfg);
    cfg->freq_hz = 869525000;
    cfg->tcxo_mv = 1800;
    cfg->tcxo_start_us = 5000;
}

static int find_cmd(fake_t *f, uint8_t op, int from) {
    for (int i = from; i < f->log_count; i++) {
        if (f->log[i].op == op) return i;
    }
    return -1;
}

static int cmd_matches(fake_t *f, uint8_t op, const uint8_t *args, int n) {
    for (int i = 0; i < f->log_count; i++) {
        if (f->log[i].op == op && f->log[i].arglen == n && memcmp(f->log[i].args, args, n) == 0) {
            return 1;
        }
    }
    return 0;
}

static void test_init_sequence(void) {
    fake_t f;
    mcmpy_sx1262_t dev;
    mcmpy_radio_hal_t hal;
    mcmpy_sx1262_config_t cfg;
    setup(&f, &dev, &hal, &cfg, 1);
    CHECK(mcmpy_sx1262_init(&dev, &hal, &cfg) == MCMPY_RADIO_OK);
    CHECK(dev.initialized == 1 && dev.rx_active == 1 && dev.tx_busy == 0);
    CHECK(f.reset_low == 1 && f.reset_high == 1);
    CHECK(f.antenna_last == 0 && f.antenna_calls >= 1);

    uint8_t dio2[1] = {1};
    CHECK(cmd_matches(&f, 0x9D, dio2, 1));
    uint8_t tcxo[4] = {0x02, 0x00, 0x01, 0x40}; /* trim idx 2 for 1.8V; 5ms = 320 units */
    CHECK(cmd_matches(&f, 0x97, tcxo, 4));
    uint8_t cal_all[1] = {0x7F};
    CHECK(cmd_matches(&f, 0x89, cal_all, 1));
    int tcxo_i = find_cmd(&f, 0x97, 0);
    int cal_i = find_cmd(&f, 0x89, 0);
    CHECK(tcxo_i >= 0 && cal_i > tcxo_i);
    uint8_t pkttype[1] = {1};
    CHECK(cmd_matches(&f, 0x8A, pkttype, 1));
    uint8_t irq[8] = {0x03, 0xF7, 0x02, 0x43, 0, 0, 0, 0}; /* mask incl. preamble/header/CAD */
    CHECK(cmd_matches(&f, 0x08, irq, 8));
    uint8_t clr[2] = {0xFF, 0xFF};
    CHECK(cmd_matches(&f, 0x02, clr, 2));

    uint32_t reg = (uint32_t)(((uint64_t)cfg.freq_hz << 25) / 32000000ULL);
    CHECK(f.freq_reg == reg);
    uint8_t pa[4] = {0x04, 0x07, 0x00, 0x01};
    CHECK(cmd_matches(&f, 0x95, pa, 4));
    uint8_t txp[2] = {22, 0x02};
    CHECK(cmd_matches(&f, 0x8E, txp, 2));
    uint8_t mod[4] = {8, 0x03, 1, 0};
    CHECK(cmd_matches(&f, 0x8B, mod, 4));
    uint8_t sync_h[3] = {0x07, 0x40, 0x14};
    uint8_t sync_l[3] = {0x07, 0x41, 0x24};
    CHECK(cmd_matches(&f, 0x0D, sync_h, 3));
    CHECK(cmd_matches(&f, 0x0D, sync_l, 3));
    uint8_t gain[3] = {0x08, 0xAC, 0x96};
    CHECK(cmd_matches(&f, 0x0D, gain, 3));
    uint8_t pkt[6] = {0x00, 32, 0x00, 0xFF, 0x01, 0x00};
    CHECK(cmd_matches(&f, 0x8C, pkt, 6));
    uint8_t bufbase[2] = {0xFF, 0x00};
    CHECK(cmd_matches(&f, 0x8F, bufbase, 2));
    CHECK(f.rx_timeout == 0xFFFFFF);

    /* No reset pin: driver issues SetStandby first. */
    setup(&f, &dev, &hal, &cfg, 0);
    CHECK(mcmpy_sx1262_init(&dev, &hal, &cfg) == MCMPY_RADIO_OK);
    uint8_t standby[1] = {0};
    CHECK(cmd_matches(&f, 0x80, standby, 1));
}

static void test_tx_rx(void) {
    fake_t f;
    mcmpy_sx1262_t dev;
    mcmpy_radio_hal_t hal;
    mcmpy_sx1262_config_t cfg;
    setup(&f, &dev, &hal, &cfg, 1);
    CHECK(mcmpy_sx1262_init(&dev, &hal, &cfg) == MCMPY_RADIO_OK);

    f.log_count = 0;
    uint8_t data[5] = {1, 2, 3, 4, 5};
    CHECK(mcmpy_sx1262_start_tx(&dev, data, sizeof(data)) == MCMPY_RADIO_OK);
    CHECK(dev.tx_busy == 1 && dev.rx_active == 0 && f.antenna_last == 1);
    int wb = find_cmd(&f, 0x0E, 0);
    CHECK(wb >= 0 && f.log[wb].datalen == 5 && memcmp(f.log[wb].data, data, 5) == 0);
    int sp = find_cmd(&f, 0x8C, 0);
    CHECK(sp >= 0 && f.log[sp].args[3] == 5);
    int tx_i = find_cmd(&f, 0x83, 0);
    CHECK(tx_i >= 0);
    uint32_t airtime = mcmpy_lora_airtime_ms(cfg.bw_hz, cfg.sf, cfg.cr, cfg.preamble_len, 5);
    uint32_t timeout_ticks = ((2u * airtime + 100u) * 1000u + 15624u) / 15625u;
    CHECK(f.log[tx_i].arglen == 3 && f.log[tx_i].args[0] == (uint8_t)(timeout_ticks >> 16) &&
          f.log[tx_i].args[1] == (uint8_t)(timeout_ticks >> 8) &&
          f.log[tx_i].args[2] == (uint8_t)timeout_ticks);
    CHECK(find_cmd(&f, 0x8F, 0) >= 0);

    f.irq = MCMPY_IRQ_TX_DONE;
    CHECK(mcmpy_sx1262_poll_irq(&dev) == MCMPY_IRQ_TX_DONE);
    CHECK(dev.tx_busy == 0);
    CHECK(f.irq == 0);
    CHECK(mcmpy_sx1262_poll_irq(&dev) == 0);

    /* Mixed TX_DONE bits are not a valid completion; TIMEOUT ends TX. */
    CHECK(mcmpy_sx1262_start_tx(&dev, data, sizeof(data)) == MCMPY_RADIO_OK);
    f.irq = MCMPY_IRQ_TX_DONE | MCMPY_IRQ_RX_DONE;
    CHECK(mcmpy_sx1262_poll_irq(&dev) == (MCMPY_IRQ_TX_DONE | MCMPY_IRQ_RX_DONE));
    CHECK(dev.tx_busy == 1);
    f.irq = MCMPY_IRQ_TIMEOUT;
    CHECK(mcmpy_sx1262_poll_irq(&dev) == MCMPY_IRQ_TIMEOUT);
    CHECK(dev.tx_busy == 0);

    f.log_count = 0;
    CHECK(mcmpy_sx1262_start_rx(&dev, 0) == MCMPY_RADIO_OK);
    CHECK(dev.rx_active == 1 && dev.tx_busy == 0 && f.antenna_last == 0);
    CHECK(f.rx_timeout == 0xFFFFFF);
    CHECK(find_cmd(&f, 0x82, 0) >= 0);
    uint8_t symb_off[1] = {0};
    CHECK(cmd_matches(&f, 0xA0, symb_off, 1));

    uint8_t payload[4] = {0xDE, 0xAD, 0xBE, 0xEF};
    memcpy(f.rx_buf, payload, 4);
    f.rx_len = 4;
    f.rx_ptr = 0;
    f.rssi_raw = 80;
    f.snr_raw = -20;
    f.irq = MCMPY_IRQ_RX_DONE;
    CHECK(mcmpy_sx1262_poll_irq(&dev) == MCMPY_IRQ_RX_DONE);
    CHECK(dev.rx_active == 0);
    uint8_t out[8];
    size_t out_len = 0;
    int16_t snr_q4 = 0, rssi = 0;
    CHECK(mcmpy_sx1262_read_rx(&dev, out, sizeof(out), &out_len, &snr_q4, &rssi) == MCMPY_RADIO_OK);
    CHECK(out_len == 4 && memcmp(out, payload, 4) == 0);
    CHECK(snr_q4 == -20);
    CHECK(rssi == -40);

    /* Too-small buffer reports the length and refuses to copy. */
    f.irq = MCMPY_IRQ_RX_DONE;
    CHECK(mcmpy_sx1262_poll_irq(&dev) == MCMPY_IRQ_RX_DONE);
    out_len = 0;
    CHECK(mcmpy_sx1262_read_rx(&dev, out, 2, &out_len, NULL, NULL) == MCMPY_RADIO_ERR_TOO_LONG);
    CHECK(out_len == 4);

    f.irq = MCMPY_IRQ_TIMEOUT;
    CHECK(mcmpy_sx1262_poll_irq(&dev) == MCMPY_IRQ_TIMEOUT);
    f.irq = MCMPY_IRQ_CRC_ERR | MCMPY_IRQ_HEADER_ERR;
    CHECK(mcmpy_sx1262_poll_irq(&dev) == (MCMPY_IRQ_CRC_ERR | MCMPY_IRQ_HEADER_ERR));
}

static void test_config_and_errors(void) {
    fake_t f;
    mcmpy_sx1262_t dev;
    mcmpy_radio_hal_t hal;
    mcmpy_sx1262_config_t cfg;
    setup(&f, &dev, &hal, &cfg, 1);
    CHECK(mcmpy_sx1262_init(&dev, &hal, &cfg) == MCMPY_RADIO_OK);

    f.log_count = 0;
    CHECK(mcmpy_sx1262_set_modem(&dev, 125000, 11, 8) == MCMPY_RADIO_OK);
    uint8_t mod11[4] = {11, 0x04, 4, 1}; /* 16.384ms symbol -> LDRO on */
    CHECK(cmd_matches(&f, 0x8B, mod11, 4));
    CHECK(find_cmd(&f, 0x82, 0) >= 0); /* RX restarted */

    f.log_count = 0;
    CHECK(mcmpy_sx1262_set_modem(&dev, 62500, 8, 5) == MCMPY_RADIO_OK);
    uint8_t mod8[4] = {8, 0x03, 1, 0};
    CHECK(cmd_matches(&f, 0x8B, mod8, 4));

    CHECK(mcmpy_sx1262_set_modem(&dev, 12345, 8, 5) == MCMPY_RADIO_ERR_ARG);
    CHECK(mcmpy_sx1262_set_modem(&dev, 62500, 4, 5) == MCMPY_RADIO_ERR_ARG);
    CHECK(mcmpy_sx1262_set_modem(&dev, 62500, 8, 9) == MCMPY_RADIO_ERR_ARG);

    CHECK(mcmpy_sx1262_set_frequency(&dev, 915000000) == MCMPY_RADIO_OK);
    uint32_t reg915 = (uint32_t)(((uint64_t)915000000ULL << 25) / 32000000ULL);
    CHECK(f.freq_reg == reg915);

    f.log_count = 0;
    CHECK(mcmpy_sx1262_set_preamble(&dev, 16) == MCMPY_RADIO_OK);
    uint8_t pkt16[6] = {0x00, 16, 0, 0xFF, 1, 0};
    CHECK(cmd_matches(&f, 0x8C, pkt16, 6));
    CHECK(find_cmd(&f, 0x82, 0) >= 0); /* RX restarted */
    CHECK(dev.cfg.preamble_len == 16);
    CHECK(mcmpy_sx1262_set_preamble(&dev, 0) == MCMPY_RADIO_ERR_ARG);

    f.log_count = 0;
    CHECK(mcmpy_sx1262_set_tx_power(&dev, 14) == MCMPY_RADIO_OK);
    uint8_t pa14[4] = {0x02, 0x02, 0x00, 0x01};
    uint8_t tx22[2] = {22, 0x02};
    CHECK(cmd_matches(&f, 0x95, pa14, 4));
    CHECK(cmd_matches(&f, 0x8E, tx22, 2));

    f.log_count = 0;
    CHECK(mcmpy_sx1262_set_tx_power(&dev, 10) == MCMPY_RADIO_OK);
    uint8_t pa_default[4] = {0x04, 0x07, 0x00, 0x01};
    uint8_t tx10[2] = {10, 0x02};
    CHECK(cmd_matches(&f, 0x95, pa_default, 4));
    CHECK(cmd_matches(&f, 0x8E, tx10, 2));

    f.log_count = 0;
    CHECK(mcmpy_sx1262_set_tx_power(&dev, -20) == MCMPY_RADIO_OK);
    uint8_t tx_min[2] = {0xF7, 0x02};
    CHECK(cmd_matches(&f, 0x8E, tx_min, 2));

    /* RX gain changes drop to standby and resume RX with the new gain. */
    f.log_count = 0;
    CHECK(mcmpy_sx1262_set_rx_boost(&dev, 0) == MCMPY_RADIO_OK);
    uint8_t gain_off[3] = {0x08, 0xAC, 0x94};
    CHECK(cmd_matches(&f, 0x0D, gain_off, 3));
    CHECK(find_cmd(&f, 0x80, 0) >= 0 && find_cmd(&f, 0x82, 0) >= 0);
    CHECK(dev.rx_active == 1 && dev.cfg.rx_boost == 0);
    CHECK(mcmpy_sx1262_set_rx_boost(&dev, 1) == MCMPY_RADIO_OK);
    /* A gain change while TX is in flight is remembered and written on the
     * next RX entry, never while the PA is active. */
    f.log_count = 0;
    uint8_t txdata[3] = {1, 2, 3};
    CHECK(mcmpy_sx1262_start_tx(&dev, txdata, sizeof(txdata)) == MCMPY_RADIO_OK);
    f.log_count = 0;
    CHECK(mcmpy_sx1262_set_rx_boost(&dev, 0) == MCMPY_RADIO_OK);
    CHECK(dev.cfg.rx_boost == 0);
    CHECK(find_cmd(&f, 0x0D, 0) < 0 && find_cmd(&f, 0x80, 0) < 0);
    f.log_count = 0;
    CHECK(mcmpy_sx1262_start_rx(&dev, 0) == MCMPY_RADIO_OK);
    uint8_t gain_off_again[3] = {0x08, 0xAC, 0x94};
    CHECK(cmd_matches(&f, 0x0D, gain_off_again, 3));
    CHECK(mcmpy_sx1262_set_rx_boost(&dev, 1) == MCMPY_RADIO_OK);
    f.log_count = 0;

    /* Failed setters leave the cached configuration unchanged. */
    uint32_t old_freq = dev.cfg.freq_hz;
    uint32_t old_bw = dev.cfg.bw_hz;
    f.busy_force = 1;
    CHECK(mcmpy_sx1262_set_frequency(&dev, 915000000) == MCMPY_RADIO_ERR_BUSY);
    CHECK(dev.cfg.freq_hz == old_freq);
    CHECK(mcmpy_sx1262_set_modem(&dev, 125000, 9, 6) == MCMPY_RADIO_ERR_BUSY);
    CHECK(dev.cfg.bw_hz == old_bw && dev.cfg.sf == 8 && dev.cfg.cr == 5);
    f.busy_force = 0;

    f.status = 0xAB;
    uint8_t st = 0;
    CHECK(mcmpy_sx1262_get_status(&dev, &st) == MCMPY_RADIO_OK && st == 0xAB);
    f.errors = 0x0020;
    uint16_t err = 0;
    CHECK(mcmpy_sx1262_get_error(&dev, &err) == MCMPY_RADIO_OK && err == 0x0020);
    CHECK(mcmpy_sx1262_clear_error(&dev) == MCMPY_RADIO_OK);
    f.rssi_inst_raw = 210; /* -105 dBm at -value/2 scale */
    int16_t rssi_inst = 0;
    CHECK(mcmpy_sx1262_get_rssi_inst(&dev, &rssi_inst) == MCMPY_RADIO_OK && rssi_inst == -105);

    f.log_count = 0;
    CHECK(mcmpy_sx1262_sleep(&dev, 1) == MCMPY_RADIO_OK);
    CHECK(dev.rx_active == 0 && dev.tx_busy == 0);
    uint8_t sleep_arg[1] = {0x04};
    CHECK(cmd_matches(&f, 0x84, sleep_arg, 1));
    f.log_count = 0;
    CHECK(mcmpy_sx1262_standby(&dev) == MCMPY_RADIO_OK);
    uint8_t standby_arg[1] = {1};
    CHECK(cmd_matches(&f, 0x80, standby_arg, 1));

    /* Busy timeout */
    f.busy_force = 1;
    uint32_t before = f.millis;
    CHECK(mcmpy_sx1262_get_status(&dev, &st) == MCMPY_RADIO_ERR_BUSY);
    CHECK(f.millis - before >= 5000);
    f.busy_force = 0;

    /* Argument validation */
    CHECK(mcmpy_sx1262_start_tx(&dev, NULL, 0) == MCMPY_RADIO_ERR_ARG);
    uint8_t big[256];
    memset(big, 0, sizeof(big));
    CHECK(mcmpy_sx1262_start_tx(&dev, big, 256) == MCMPY_RADIO_ERR_TOO_LONG);
    CHECK(mcmpy_sx1262_start_rx(NULL, 0) == MCMPY_RADIO_ERR_ARG);
    mcmpy_sx1262_config_t bad = cfg;
    bad.sf = 3;
    CHECK(mcmpy_sx1262_init(&dev, &hal, &bad) == MCMPY_RADIO_ERR_ARG);
}


static void test_rx_duty_cycle(void) {
    fake_t f;
    mcmpy_sx1262_t dev;
    mcmpy_radio_hal_t hal;
    mcmpy_sx1262_config_t cfg;
    setup(&f, &dev, &hal, &cfg, 1);
    CHECK(mcmpy_sx1262_init(&dev, &hal, &cfg) == MCMPY_RADIO_OK);
    CHECK(dev.rx_duty_rx_us == 0 && dev.rx_duty_sleep_us == 0);

    f.log_count = 0;
    CHECK(mcmpy_sx1262_set_rx_duty_cycle(&dev, 100000, 900000) == MCMPY_RADIO_OK);
    CHECK(dev.rx_active == 1 && dev.rx_duty_rx_us == 100000 && dev.rx_duty_sleep_us == 900000);
    uint8_t duty[6] = {0x00, 0x18, 0xC1, 0x00, 0xDF, 0x80};
    CHECK(cmd_matches(&f, 0x94, duty, 6));
    uint8_t symb[1] = {0x60}; /* 96 symbols: mantissa 12, exponent 1 */
    uint8_t sync_reg[3] = {0x07, 0x06, 0x61};
    CHECK(cmd_matches(&f, 0xA0, symb, 1));
    CHECK(cmd_matches(&f, 0x0D, sync_reg, 3));
    int16_t rssi_inst = 0;
    CHECK(mcmpy_sx1262_get_rssi_inst(&dev, &rssi_inst) == MCMPY_RADIO_ERR_BUSY);
    /* Duty-cycle sleep (BUSY high) skips SPI IRQ probes and reception checks. */
    f.log_count = 0;
    f.irq = MCMPY_IRQ_RX_DONE;
    f.busy_force = 1;
    CHECK(mcmpy_sx1262_poll_irq(&dev) == 0);
    CHECK(mcmpy_sx1262_is_receiving(&dev) == 0);
    CHECK(f.log_count == 0);
    f.busy_force = 0;
    f.irq = 0;
    CHECK(find_cmd(&f, 0x82, 0) < 0);
    CHECK(f.antenna_last == 0);

    /* Changing modem params re-enters the duty cycle, not continuous RX. */
    f.log_count = 0;
    CHECK(mcmpy_sx1262_set_modem(&dev, 125000, 9, 6) == MCMPY_RADIO_OK);
    CHECK(find_cmd(&f, 0x94, 0) >= 0);
    CHECK(find_cmd(&f, 0x82, 0) < 0);
    f.log_count = 0;
    CHECK(mcmpy_sx1262_set_frequency(&dev, 915000000) == MCMPY_RADIO_OK);
    CHECK(find_cmd(&f, 0x94, 0) >= 0);
    CHECK(find_cmd(&f, 0x82, 0) < 0);

    /* RX_DONE clears rx_active; resume_rx re-arms the duty cycle. */
    f.irq = MCMPY_IRQ_RX_DONE;
    CHECK(mcmpy_sx1262_poll_irq(&dev) == MCMPY_IRQ_RX_DONE);
    CHECK(dev.rx_active == 0);
    f.log_count = 0;
    CHECK(mcmpy_sx1262_resume_rx(&dev) == MCMPY_RADIO_OK);
    CHECK(find_cmd(&f, 0x94, 0) >= 0 && dev.rx_active == 1);

    /* TX then resume keeps the duty cycle. */
    uint8_t data[3] = {1, 2, 3};
    CHECK(mcmpy_sx1262_start_tx(&dev, data, sizeof(data)) == MCMPY_RADIO_OK);
    CHECK(dev.rx_active == 0);
    f.irq = MCMPY_IRQ_TX_DONE;
    CHECK(mcmpy_sx1262_poll_irq(&dev) == MCMPY_IRQ_TX_DONE);
    f.log_count = 0;
    CHECK(mcmpy_sx1262_resume_rx(&dev) == MCMPY_RADIO_OK);
    CHECK(find_cmd(&f, 0x94, 0) >= 0);

    /* Continuous RX clears the duty cycle config; invalid pairs rejected. */
    f.log_count = 0;
    CHECK(mcmpy_sx1262_set_rx_duty_cycle(&dev, 0, 0) == MCMPY_RADIO_OK);
    CHECK(find_cmd(&f, 0x82, 0) >= 0);
    CHECK(dev.rx_duty_rx_us == 0 && dev.rx_duty_sleep_us == 0);
    f.log_count = 0;
    CHECK(mcmpy_sx1262_resume_rx(&dev) == MCMPY_RADIO_OK);
    CHECK(find_cmd(&f, 0x82, 0) >= 0);
    CHECK(mcmpy_sx1262_set_rx_duty_cycle(&dev, 0, 900000) == MCMPY_RADIO_ERR_ARG);
    CHECK(mcmpy_sx1262_set_rx_duty_cycle(&dev, 100000, 0) == MCMPY_RADIO_ERR_ARG);
    CHECK(mcmpy_sx1262_set_rx_duty_cycle(&dev, 500, 900000) == MCMPY_RADIO_ERR_ARG);
    CHECK(mcmpy_sx1262_set_rx_duty_cycle(&dev, 100000, 900) == MCMPY_RADIO_ERR_ARG);
    CHECK(mcmpy_sx1262_set_rx_duty_cycle(&dev, 31000000, 30000000) == MCMPY_RADIO_ERR_ARG);
    CHECK(mcmpy_sx1262_set_rx_duty_cycle(NULL, 1, 1) == MCMPY_RADIO_ERR_ARG);

    /* TCXO transition is included in the sleep period; higher floors still arm. */
    cfg.tcxo_mv = 1800;
    cfg.tcxo_start_us = 5000;
    CHECK(mcmpy_sx1262_init(&dev, &hal, &cfg) == MCMPY_RADIO_OK);
    CHECK(mcmpy_sx1262_set_rx_duty_cycle(&dev, 100000, 900000) == MCMPY_RADIO_OK);
    CHECK(dev.rx_duty_rx_us == 100000 && dev.rx_duty_sleep_us == 900000);

    /* Arm failures fall back to continuous RX and stop retrying after three
     * consecutive failures; a new config gives the hardware a fresh chance. */
    f.busy_force = 1;
    CHECK(mcmpy_sx1262_set_rx_duty_cycle(&dev, 100000, 900000) == MCMPY_RADIO_ERR_BUSY);
    CHECK(dev.rx_duty_failures == 1 && dev.rx_duty_armed == 0 && dev.rx_active == 0);
    CHECK(mcmpy_sx1262_resume_rx(&dev) == MCMPY_RADIO_ERR_BUSY);
    CHECK(dev.rx_duty_failures == 2);
    CHECK(mcmpy_sx1262_resume_rx(&dev) == MCMPY_RADIO_ERR_BUSY);
    CHECK(dev.rx_duty_failures == 3);
    f.busy_force = 0;
    f.log_count = 0;
    CHECK(mcmpy_sx1262_resume_rx(&dev) == MCMPY_RADIO_OK);
    CHECK(dev.rx_duty_armed == 0 && dev.rx_active == 1);
    CHECK(find_cmd(&f, 0x94, 0) < 0);
    CHECK(mcmpy_sx1262_set_rx_duty_cycle(&dev, 100000, 900000) == MCMPY_RADIO_OK);
    CHECK(dev.rx_duty_failures == 0 && dev.rx_duty_armed == 1);
}

static void test_agc_lockup_fix(void) {
    fake_t f;
    mcmpy_sx1262_t dev;
    mcmpy_radio_hal_t hal;
    mcmpy_sx1262_config_t cfg;
    setup(&f, &dev, &hal, &cfg, 1);
    f.reg_read_val = 0x80;
    CHECK(mcmpy_sx1262_init(&dev, &hal, &cfg) == MCMPY_RADIO_OK);

    uint8_t addr[2] = {0x08, 0xB5};
    CHECK(cmd_matches(&f, 0x1D, addr, 2));
    uint8_t written[3] = {0x08, 0xB5, 0x81};
    CHECK(cmd_matches(&f, 0x0D, written, 3));
    int ri = find_cmd(&f, 0x1D, 0);
    int wi = -1;
    for (int i = ri + 1; i < f.log_count; i++) {
        if (f.log[i].op == 0x0D && f.log[i].arglen == 3 &&
            memcmp(f.log[i].args, written, 3) == 0) {
            wi = i;
            break;
        }
    }
    CHECK(ri >= 0 && wi > ri);
}

static void test_cad_and_receiving(void) {
    fake_t f;
    mcmpy_sx1262_t dev;
    mcmpy_radio_hal_t hal;
    mcmpy_sx1262_config_t cfg;
    setup(&f, &dev, &hal, &cfg, 1);
    CHECK(mcmpy_sx1262_init(&dev, &hal, &cfg) == MCMPY_RADIO_OK);

    /* CAD: standby, OpenHop params for SF8 (2 sym, peak 22, min 10,
     * exit standby, no timeout), then SetCad. */
    f.log_count = 0;
    f.irq = 0;
    CHECK(mcmpy_sx1262_start_cad(&dev) == MCMPY_RADIO_OK);
    CHECK(dev.cad_active == 1 && dev.rx_active == 0 && f.antenna_last == 0);
    CHECK(find_cmd(&f, 0x80, 0) >= 0);
    uint8_t cad_params[7] = {0x01, 22, 10, 0x00, 0, 0, 0};
    CHECK(cmd_matches(&f, 0x88, cad_params, 7));
    CHECK(find_cmd(&f, 0xC5, 0) >= 0);

    /* SF12 peak is 30 in the OpenHop table. */
    CHECK(mcmpy_sx1262_set_modem(&dev, 62500, 12, 5) == MCMPY_RADIO_OK);
    f.log_count = 0;
    CHECK(mcmpy_sx1262_start_cad(&dev) == MCMPY_RADIO_OK);
    uint8_t cad12[2] = {0x01, 30};
    int ci = find_cmd(&f, 0x88, 0);
    CHECK(ci >= 0 && f.log[ci].arglen == 7 && memcmp(f.log[ci].args, cad12, 2) == 0);
    CHECK(mcmpy_sx1262_set_modem(&dev, 62500, 8, 5) == MCMPY_RADIO_OK);

    /* CAD completion IRQ clears cad_active and the CAD bits. */
    f.irq = MCMPY_IRQ_CAD_DONE | MCMPY_IRQ_CAD_DETECTED;
    CHECK(mcmpy_sx1262_poll_irq(&dev) == (MCMPY_IRQ_CAD_DONE | MCMPY_IRQ_CAD_DETECTED));
    CHECK(dev.cad_active == 0);
    CHECK(f.irq == 0);

    /* Reception in progress: latched preamble, then stale-flag expiry. */
    CHECK(mcmpy_sx1262_start_rx(&dev, 0) == MCMPY_RADIO_OK);
    f.millis = 1000;
    f.irq = MCMPY_IRQ_PREAMBLE_DETECTED;
    CHECK(mcmpy_sx1262_is_receiving(&dev) == 1);
    f.millis += 10000; /* beyond the preamble-stage bound */
    CHECK(mcmpy_sx1262_is_receiving(&dev) == 0);
    CHECK((f.irq & MCMPY_IRQ_PREAMBLE_DETECTED) == 0);

    /* Header-valid stage: busy until the payload bound expires. */
    f.irq = MCMPY_IRQ_HEADER_VALID;
    CHECK(mcmpy_sx1262_is_receiving(&dev) == 1);
    f.millis += 10000; /* beyond the payload-stage bound */
    CHECK(mcmpy_sx1262_is_receiving(&dev) == 0);

    /* Header error clears the activity stage immediately. */
    f.irq = MCMPY_IRQ_PREAMBLE_DETECTED | MCMPY_IRQ_HEADER_ERR;
    CHECK(mcmpy_sx1262_is_receiving(&dev) == 0);
    CHECK(f.irq == 0);

    /* Invalid status mode or reserved IRQ bits are rejected and retried. */
    f.status = 0x00;
    f.irq = MCMPY_IRQ_RX_DONE;
    CHECK(mcmpy_sx1262_poll_irq(&dev) == 0);
    CHECK(f.irq == MCMPY_IRQ_RX_DONE);
    f.status = 0xA2;
    f.irq = 0x0400; /* reserved bit */
    CHECK(mcmpy_sx1262_poll_irq(&dev) == 0);
    f.irq = MCMPY_IRQ_RX_DONE;
    CHECK(mcmpy_sx1262_poll_irq(&dev) == MCMPY_IRQ_RX_DONE);

    /* poll_irq keeps preamble/header latched, terminal bits clear all. */
    f.irq = MCMPY_IRQ_PREAMBLE_DETECTED;
    CHECK(mcmpy_sx1262_poll_irq(&dev) == MCMPY_IRQ_PREAMBLE_DETECTED);
    CHECK(f.irq == MCMPY_IRQ_PREAMBLE_DETECTED);
    f.irq = MCMPY_IRQ_RX_DONE | MCMPY_IRQ_PREAMBLE_DETECTED;
    CHECK(mcmpy_sx1262_poll_irq(&dev) == (MCMPY_IRQ_RX_DONE | MCMPY_IRQ_PREAMBLE_DETECTED));
    CHECK(f.irq == 0 && dev.rx_active == 0);
}

int main(void) {
    test_init_sequence();
    test_tx_rx();
    test_config_and_errors();
    test_rx_duty_cycle();
    test_agc_lockup_fix();
    test_cad_and_receiving();
    if (failures) {
        fprintf(stderr, "%d failure(s)\n", failures);
        return 1;
    }
    printf("SX1262 driver tests: OK\n");
    return 0;
}
