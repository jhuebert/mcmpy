#include "mcmpy_lr1110.h"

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

#define MAX_LOG 256
#define LR_IRQ_TX_DONE (1u << 2)
#define LR_IRQ_RX_DONE (1u << 3)
#define LR_IRQ_PREAMBLE (1u << 4)
#define LR_IRQ_SYNC (1u << 5)
#define LR_IRQ_HEADER (1u << 6)
#define LR_IRQ_CRC (1u << 7)
#define LR_IRQ_TIMEOUT (1u << 10)
#define LR_IRQ_CAD_DONE (1u << 8)
#define LR_IRQ_CAD_DETECTED (1u << 9)

typedef struct {
    uint16_t op;
    uint8_t args[16];
    int arglen;
    uint8_t data[256];
    int datalen;
} log_entry_t;

typedef struct {
    int cs_active;
    int in_cmd;
    int expect_reply;
    int stat_pending;
    int did_read;
    int direct_reads;
    uint16_t op;
    uint8_t resp[300];
    int resp_len;
    int resp_pos;
    uint8_t rx_buf[256];
    uint8_t rx_len;
    uint8_t rx_ptr;
    uint8_t rssi_raw;
    int8_t snr_raw;
    uint16_t errors;
    uint32_t irq;
    uint8_t direct_stat1;
    uint8_t direct_stat2;
    int reset_low;
    int reset_high;
    uint32_t millis;
    int busy_force;
    int busy_ticks;
    int antenna_last;
    int antenna_calls;
    log_entry_t log[MAX_LOG];
    int log_count;
    int last_log;
} fake_t;

static int is_read_opcode(uint16_t op) {
    switch (op) {
        case 0x0101: /* get version */
        case 0x0106: /* read regmem32 */
        case 0x0108: /* read mem8 */
        case 0x010A: /* read buffer8 */
        case 0x010D: /* get errors */
        case 0x0119: /* get vbat */
        case 0x011A: /* get temp */
        case 0x0123: /* read infopage */
        case 0x0125: /* read uid */
        case 0x0126: /* read join eui */
        case 0x0127: /* read pin */
        case 0x0201: /* get stats */
        case 0x0202: /* get pkt type */
        case 0x0203: /* get rx buffer status */
        case 0x0204: /* get pkt status */
        case 0x0205: /* get rssi inst */
        case 0x0230: /* get lora rx info */
            return 1;
        default:
            return 0;
    }
}

static void prepare_reply(fake_t *f, uint16_t op, const uint8_t *command, size_t len) {
    f->resp_len = 0;
    f->resp_pos = 0;
    memset(f->resp, 0, sizeof(f->resp));
    f->expect_reply = is_read_opcode(op);
    if (!f->expect_reply) {
        return;
    }
    switch (op) {
        case 0x0101: /* version: hw=0, type=LR1110, fw=0x0303 */
            f->resp[0] = 0x00;
            f->resp[1] = 0x01;
            f->resp[2] = 0x03;
            f->resp[3] = 0x03;
            f->resp_len = 4;
            break;
        case 0x010D:
            f->resp[0] = (uint8_t)(f->errors >> 8);
            f->resp[1] = (uint8_t)(f->errors & 0xFF);
            f->resp_len = 2;
            break;
        case 0x0203:
            f->resp[0] = f->rx_len;
            f->resp[1] = f->rx_ptr;
            f->resp_len = 2;
            break;
        case 0x0204:
            f->resp[0] = f->rssi_raw;
            f->resp[1] = (uint8_t)f->snr_raw;
            f->resp[2] = 0;
            f->resp_len = 3;
            break;
        case 0x010A: {
            uint8_t offset = len >= 3 ? command[2] : 0;
            uint8_t length = len >= 4 ? command[3] : 0;
            for (int i = 0; i < length && offset + i < 256; i++) {
                f->resp[i] = f->rx_buf[(offset + i) & 0xFF];
            }
            f->resp_len = length;
            break;
        }
        case 0x0205:
            f->resp[0] = f->rssi_raw;
            f->resp_len = 1;
            break;
        case 0x0230:
            f->resp[0] = 0x11;
            f->resp_len = 1;
            break;
        default:
            f->resp_len = 8;
            break;
    }
}

static void fake_cs(void *ctx, int level) {
    fake_t *f = (fake_t *)ctx;
    if (level == 0) {
        f->cs_active = 1;
        f->in_cmd = 0;
        f->did_read = 0;
    } else {
        f->cs_active = 0;
        f->in_cmd = 0;
        if (f->did_read) {
            f->expect_reply = 0;
            f->stat_pending = 0;
        }
    }
}

static void fake_spi(void *ctx, const uint8_t *tx, uint8_t *rx, size_t len) {
    fake_t *f = (fake_t *)ctx;
    if (!f->cs_active) {
        if (rx) memset(rx, 0, len);
        return;
    }
    if (rx == NULL) {
        if (!f->in_cmd) {
            f->in_cmd = 1;
            uint16_t op = len >= 2 ? (uint16_t)(((uint16_t)tx[0] << 8) | tx[1]) : tx[0];
            f->op = op;
            int idx = f->log_count < MAX_LOG ? f->log_count++ : MAX_LOG - 1;
            f->last_log = idx;
            log_entry_t *e = &f->log[idx];
            memset(e, 0, sizeof(*e));
            e->op = op;
            e->arglen = len > 2 ? (int)len - 2 : 0;
            if (e->arglen > 16) e->arglen = 16;
            for (int i = 0; i < e->arglen; i++) e->args[i] = tx[2 + i];
            prepare_reply(f, op, tx, len);
            f->stat_pending = f->expect_reply;
            if (op == 0x0114 && len >= 6) { /* ClearIrqStatus */
                uint32_t mask = ((uint32_t)tx[2] << 24) | ((uint32_t)tx[3] << 16) |
                                ((uint32_t)tx[4] << 8) | tx[5];
                f->irq &= ~mask;
            }
        } else {
            log_entry_t *e = &f->log[f->last_log];
            for (size_t i = 0; i < len && e->datalen < 256; i++) {
                e->data[e->datalen++] = tx[i];
            }
        }
        return;
    }
    if (f->stat_pending) {
        memset(rx, 0, len);
        if (len > 0) rx[0] = 0x06; /* cmd_status = OK (bits 2:1 = 3) */
        f->stat_pending = 0;
        f->did_read = 1;
        return;
    }
    if (f->expect_reply) {
        memset(rx, 0, len);
        for (size_t i = 0; i < len && f->resp_pos < f->resp_len; i++) {
            rx[i] = f->resp[f->resp_pos++];
        }
        f->did_read = 1;
        return;
    }
    /* Direct read (GetStatus): stat1 + stat2 + 32-bit IRQ mask. */
    memset(rx, 0, len);
    if (len >= 6) {
        rx[0] = f->direct_stat1;
        rx[1] = f->direct_stat2;
        rx[2] = (uint8_t)(f->irq >> 24);
        rx[3] = (uint8_t)(f->irq >> 16);
        rx[4] = (uint8_t)(f->irq >> 8);
        rx[5] = (uint8_t)(f->irq & 0xFF);
    } else if (len > 0) {
        rx[0] = f->direct_stat1;
    }
    f->direct_reads++;
    f->did_read = 1;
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
    } else {
        f->reset_low++;
    }
}

static void fake_antenna(void *ctx, int tx) {
    fake_t *f = (fake_t *)ctx;
    f->antenna_last = tx;
    f->antenna_calls++;
}

static void setup(fake_t *f, mcmpy_lr1110_t *dev, mcmpy_radio_hal_t *hal,
                  mcmpy_lr1110_config_t *cfg) {
    (void)dev;
    memset(f, 0, sizeof(*f));
    f->direct_stat1 = 0x06;
    memset(hal, 0, sizeof(*hal));
    hal->ctx = f;
    hal->spi_xfer = fake_spi;
    hal->cs = fake_cs;
    hal->reset = fake_reset;
    hal->busy = fake_busy;
    hal->millis = fake_millis;
    hal->delay_ms = fake_delay_ms;
    hal->antenna = fake_antenna;
    mcmpy_lr1110_default_config(cfg);
    cfg->freq_hz = 869618000;
    cfg->bw_hz = 62500;
    cfg->sf = 8;
    cfg->cr = 5;
    cfg->preamble_len = 32;
    cfg->tx_power_dbm = 22;
    cfg->tcxo_mv = 1600;
    cfg->tcxo_start_us = 5000;
    cfg->rf_switch_enable = 15;
    cfg->rf_switch_standby = 0;
    cfg->rf_switch_rx = 9;
    cfg->rf_switch_tx = 11;
    cfg->rf_switch_tx_hp = 10;
    cfg->rf_switch_gnss = 4;
}

static int find_cmd(fake_t *f, uint16_t op, int from) {
    for (int i = from; i < f->log_count; i++) {
        if (f->log[i].op == op) return i;
    }
    return -1;
}

static int cmd_matches(fake_t *f, uint16_t op, const uint8_t *args, int n) {
    for (int i = 0; i < f->log_count; i++) {
        if (f->log[i].op == op && f->log[i].arglen == n &&
            (n == 0 || memcmp(f->log[i].args, args, (size_t)n) == 0)) {
            return 1;
        }
    }
    return 0;
}

static void test_init_sequence(void) {
    fake_t f;
    mcmpy_lr1110_t dev;
    mcmpy_radio_hal_t hal;
    mcmpy_lr1110_config_t cfg;
    setup(&f, &dev, &hal, &cfg);
    CHECK(mcmpy_lr1110_init(&dev, &hal, &cfg) == MCMPY_RADIO_OK);
    CHECK(dev.initialized == 1 && dev.rx_active == 1 && dev.tx_busy == 0);
    CHECK(f.reset_low == 1 && f.reset_high == 1);
    CHECK(f.antenna_last == 0 && f.antenna_calls >= 1);

    int v = find_cmd(&f, 0x0101, 0);
    CHECK(v >= 0 && f.log[v].arglen == 0);
    int tcxo = find_cmd(&f, 0x0117, 0);
    CHECK(tcxo >= 0 && f.log[tcxo].arglen == 4);
    if (tcxo >= 0) {
        uint8_t expect[4] = {0x00, 0x00, 0x00, 0xA2}; /* 1.6V, 162 steps (~5ms) */
        CHECK(memcmp(f.log[tcxo].args, expect, 4) == 0);
    }
    uint8_t rfsw[8] = {15, 0, 9, 11, 10, 0, 4, 0};
    CHECK(cmd_matches(&f, 0x0112, rfsw, 8));
    uint8_t regmode[1] = {1};
    CHECK(cmd_matches(&f, 0x0110, regmode, 1));
    uint8_t calib[1] = {0x3F};
    CHECK(cmd_matches(&f, 0x010F, calib, 1));
    CHECK(find_cmd(&f, 0x0111, 0) >= 0);
    uint8_t pkt[1] = {2};
    CHECK(cmd_matches(&f, 0x020E, pkt, 1));
    uint8_t freq[4] = {0x33, 0xD5, 0x51, 0x50}; /* 869618000 */
    CHECK(cmd_matches(&f, 0x020B, freq, 4));
    uint8_t mod[4] = {8, 3, 1, 0};
    CHECK(cmd_matches(&f, 0x020F, mod, 4));
    uint8_t pktp[6] = {0, 32, 0, 255, 1, 0};
    CHECK(cmd_matches(&f, 0x0210, pktp, 6));
    uint8_t sync[1] = {0x12};
    CHECK(cmd_matches(&f, 0x022B, sync, 1));
    uint8_t pa[4] = {1, 1, 0x04, 0x07};
    CHECK(cmd_matches(&f, 0x0215, pa, 4));
    uint8_t txp[2] = {22, 2};
    CHECK(cmd_matches(&f, 0x0211, txp, 2));
    CHECK(find_cmd(&f, 0x0113, 0) >= 0);
    uint8_t boost[1] = {1};
    CHECK(cmd_matches(&f, 0x0227, boost, 1));
    uint8_t rx[3] = {0xFF, 0xFF, 0xFF};
    CHECK(cmd_matches(&f, 0x0209, rx, 3));
    CHECK(find_cmd(&f, 0x010C, 0) >= 0); /* high-ACP workaround before RX */

    /* No reset pin is rejected; argument validation. */
    mcmpy_radio_hal_t hal2 = hal;
    hal2.reset = NULL;
    CHECK(mcmpy_lr1110_init(&dev, &hal2, &cfg) == MCMPY_RADIO_ERR_ARG);
    mcmpy_lr1110_config_t bad = cfg;
    bad.sf = 4;
    CHECK(mcmpy_lr1110_init(&dev, &hal, &bad) == MCMPY_RADIO_ERR_ARG);
    bad = cfg;
    bad.freq_hz = 100000000;
    CHECK(mcmpy_lr1110_init(&dev, &hal, &bad) == MCMPY_RADIO_ERR_ARG);
    bad = cfg;
    bad.tx_power_dbm = 23;
    CHECK(mcmpy_lr1110_init(&dev, &hal, &bad) == MCMPY_RADIO_ERR_ARG);
    bad = cfg;
    bad.tcxo_mv = 1000;
    CHECK(mcmpy_lr1110_init(&dev, &hal, &bad) == MCMPY_RADIO_ERR_ARG);
}

static void test_config_and_status(void) {
    fake_t f;
    mcmpy_lr1110_t dev;
    mcmpy_radio_hal_t hal;
    mcmpy_lr1110_config_t cfg;
    setup(&f, &dev, &hal, &cfg);
    CHECK(mcmpy_lr1110_init(&dev, &hal, &cfg) == MCMPY_RADIO_OK);

    f.log_count = 0;
    CHECK(mcmpy_lr1110_set_frequency(&dev, 915000000) == MCMPY_RADIO_OK);
    uint8_t f915[4] = {0x36, 0x89, 0xCA, 0xC0}; /* 915000000 */
    CHECK(cmd_matches(&f, 0x020B, f915, 4));
    CHECK(find_cmd(&f, 0x0209, 0) >= 0); /* RX restarted */

    f.log_count = 0;
    CHECK(mcmpy_lr1110_set_modem(&dev, 125000, 11, 8) == MCMPY_RADIO_OK);
    uint8_t mod11[4] = {11, 0x04, 4, 1};
    CHECK(cmd_matches(&f, 0x020F, mod11, 4));
    f.log_count = 0;
    CHECK(mcmpy_lr1110_set_modem(&dev, 62500, 8, 5) == MCMPY_RADIO_OK);
    uint8_t mod8[4] = {8, 0x03, 1, 0};
    CHECK(cmd_matches(&f, 0x020F, mod8, 4));
    CHECK(mcmpy_lr1110_set_modem(&dev, 12345, 8, 5) == MCMPY_RADIO_ERR_ARG);
    CHECK(mcmpy_lr1110_set_modem(&dev, 62500, 4, 5) == MCMPY_RADIO_ERR_ARG);
    CHECK(mcmpy_lr1110_set_modem(&dev, 62500, 8, 9) == MCMPY_RADIO_ERR_ARG);
    CHECK(mcmpy_lr1110_set_frequency(&dev, 100000000) == MCMPY_RADIO_ERR_ARG);

    f.log_count = 0;
    CHECK(mcmpy_lr1110_set_preamble(&dev, 16) == MCMPY_RADIO_OK);
    int pre = find_cmd(&f, 0x0210, 0);
    CHECK(pre >= 0 && f.log[pre].args[0] == 0 && f.log[pre].args[1] == 16);
    CHECK(dev.cfg.preamble_len == 16);
    CHECK(mcmpy_lr1110_set_preamble(&dev, 0) == MCMPY_RADIO_ERR_ARG);

    f.log_count = 0;
    CHECK(mcmpy_lr1110_set_tx_power(&dev, 14) == MCMPY_RADIO_OK);
    uint8_t pa_lp[4] = {0, 0, 0x04, 0x07};
    uint8_t tx14[2] = {14, 2};
    CHECK(cmd_matches(&f, 0x0215, pa_lp, 4));
    CHECK(cmd_matches(&f, 0x0211, tx14, 2));
    f.log_count = 0;
    CHECK(mcmpy_lr1110_set_tx_power(&dev, 22) == MCMPY_RADIO_OK);
    uint8_t pa_hp[4] = {1, 1, 0x04, 0x07};
    uint8_t tx22[2] = {22, 2};
    CHECK(cmd_matches(&f, 0x0215, pa_hp, 4));
    CHECK(cmd_matches(&f, 0x0211, tx22, 2));
    CHECK(mcmpy_lr1110_set_tx_power(&dev, -18) == MCMPY_RADIO_ERR_ARG);
    CHECK(mcmpy_lr1110_set_tx_power(&dev, 23) == MCMPY_RADIO_ERR_ARG);

    f.direct_stat1 = 0x05;
    uint8_t st = 0;
    CHECK(mcmpy_lr1110_get_status(&dev, &st) == MCMPY_RADIO_OK && st == 0x05);
    f.errors = 0x0020;
    uint16_t err = 0;
    CHECK(mcmpy_lr1110_get_error(&dev, &err) == MCMPY_RADIO_OK && err == 0x0020);
    f.log_count = 0;
    CHECK(mcmpy_lr1110_clear_error(&dev) == MCMPY_RADIO_OK);
    CHECK(find_cmd(&f, 0x010E, 0) >= 0);

    f.log_count = 0;
    CHECK(mcmpy_lr1110_sleep(&dev, 1) == MCMPY_RADIO_OK);
    CHECK(dev.rx_active == 0 && dev.tx_busy == 0);
    uint8_t sleep_args[5] = {1, 0, 0, 0, 0};
    CHECK(cmd_matches(&f, 0x011B, sleep_args, 5));
    CHECK(dev.sleeping == 1);
    int direct_before = f.direct_reads;
    CHECK(mcmpy_lr1110_get_status(&dev, &st) == MCMPY_RADIO_OK && dev.sleeping == 0);
    CHECK(f.direct_reads == direct_before + 1);
    f.log_count = 0;
    CHECK(mcmpy_lr1110_standby(&dev) == MCMPY_RADIO_OK);
    CHECK(find_cmd(&f, 0x011C, 0) >= 0);

    /* Busy timeout maps to ERR_BUSY and advances the millisecond clock. */
    f.busy_force = 1;
    uint32_t before = f.millis;
    CHECK(mcmpy_lr1110_standby(&dev) != MCMPY_RADIO_OK);
    CHECK(f.millis - before >= 5000);
    f.busy_force = 0;
}

static void test_tx_rx_and_irq(void) {
    fake_t f;
    mcmpy_lr1110_t dev;
    mcmpy_radio_hal_t hal;
    mcmpy_lr1110_config_t cfg;
    setup(&f, &dev, &hal, &cfg);
    CHECK(mcmpy_lr1110_init(&dev, &hal, &cfg) == MCMPY_RADIO_OK);

    f.log_count = 0;
    uint8_t data[5] = {1, 2, 3, 4, 5};
    CHECK(mcmpy_lr1110_start_tx(&dev, data, sizeof(data)) == MCMPY_RADIO_OK);
    CHECK(dev.tx_busy == 1 && dev.rx_active == 0 && f.antenna_last == 1);
    int wb = find_cmd(&f, 0x0109, 0);
    CHECK(wb >= 0 && f.log[wb].datalen == 5 && memcmp(f.log[wb].data, data, 5) == 0);
    int sp = find_cmd(&f, 0x0210, 0);
    CHECK(sp >= 0 && f.log[sp].args[3] == 5);
    CHECK(find_cmd(&f, 0x020A, 0) >= 0);
    CHECK(find_cmd(&f, 0x010C, 0) >= 0); /* high-ACP workaround before TX */

    f.irq = LR_IRQ_TX_DONE;
    CHECK(mcmpy_lr1110_poll_irq(&dev) == MCMPY_IRQ_TX_DONE);
    CHECK(dev.tx_busy == 0 && f.irq == 0);
    CHECK(mcmpy_lr1110_poll_irq(&dev) == 0);

    f.log_count = 0;
    CHECK(mcmpy_lr1110_start_rx(&dev, 0) == MCMPY_RADIO_OK);
    CHECK(dev.rx_active == 1 && dev.tx_busy == 0 && f.antenna_last == 0);
    uint8_t rx_all[3] = {0xFF, 0xFF, 0xFF};
    CHECK(cmd_matches(&f, 0x0209, rx_all, 3));

    uint8_t payload[4] = {0xDE, 0xAD, 0xBE, 0xEF};
    memcpy(&f.rx_buf[1], payload, 4);
    f.rx_len = 4;
    f.rx_ptr = 1;
    f.rssi_raw = 80;
    f.snr_raw = -20;
    f.irq = LR_IRQ_RX_DONE;
    CHECK(mcmpy_lr1110_poll_irq(&dev) == MCMPY_IRQ_RX_DONE);
    CHECK(dev.rx_active == 0);
    uint8_t out[8];
    size_t out_len = 0;
    int16_t snr_q4 = 0, rssi = 0;
    CHECK(mcmpy_lr1110_read_rx(&dev, out, sizeof(out), &out_len, &snr_q4, &rssi) ==
          MCMPY_RADIO_OK);
    CHECK(out_len == 4 && memcmp(out, payload, 4) == 0);
    CHECK(snr_q4 == -20 && rssi == -40);

    /* Too-small buffer reports the length and refuses to copy. */
    f.irq = LR_IRQ_RX_DONE;
    CHECK(mcmpy_lr1110_poll_irq(&dev) == MCMPY_IRQ_RX_DONE);
    out_len = 0;
    CHECK(mcmpy_lr1110_read_rx(&dev, out, 2, &out_len, NULL, NULL) ==
          MCMPY_RADIO_ERR_TOO_LONG);
    CHECK(out_len == 4);

    /* IRQ mapping covers error/timeout flags. */
    f.log_count = 0;
    f.irq = LR_IRQ_HEADER | LR_IRQ_CRC;
    uint16_t mapped = mcmpy_lr1110_poll_irq(&dev);
    CHECK((mapped & (MCMPY_IRQ_HEADER_ERR | MCMPY_IRQ_CRC_ERR)) ==
          (MCMPY_IRQ_HEADER_ERR | MCMPY_IRQ_CRC_ERR));
    f.irq = LR_IRQ_PREAMBLE | LR_IRQ_SYNC;
    mapped = mcmpy_lr1110_poll_irq(&dev);
    CHECK(mapped == (MCMPY_IRQ_PREAMBLE_DETECTED | MCMPY_IRQ_SYNC_DETECTED));
    f.irq = LR_IRQ_TIMEOUT;
    CHECK(mcmpy_lr1110_poll_irq(&dev) == MCMPY_IRQ_TIMEOUT);
}

static void test_duty_cycle_and_validation(void) {
    fake_t f;
    mcmpy_lr1110_t dev;
    mcmpy_radio_hal_t hal;
    mcmpy_lr1110_config_t cfg;
    setup(&f, &dev, &hal, &cfg);
    CHECK(mcmpy_lr1110_init(&dev, &hal, &cfg) == MCMPY_RADIO_OK);

    f.log_count = 0;
    CHECK(mcmpy_lr1110_set_rx_duty_cycle(&dev, 500, 4500) == MCMPY_RADIO_OK);
    CHECK(dev.rx_duty_rx_ms == 500 && dev.rx_duty_sleep_ms == 4500 && dev.rx_active == 1);
    uint8_t duty[7] = {0x00, 0x40, 0x00, 0x02, 0x40, 0x00, 0};
    CHECK(cmd_matches(&f, 0x0214, duty, 7));
    CHECK(find_cmd(&f, 0x0209, 0) < 0);

    uint8_t data[2] = {9, 8};
    CHECK(mcmpy_lr1110_start_tx(&dev, data, sizeof(data)) == MCMPY_RADIO_OK);
    CHECK(dev.rx_active == 0);
    f.irq = LR_IRQ_TX_DONE;
    CHECK(mcmpy_lr1110_poll_irq(&dev) == MCMPY_IRQ_TX_DONE);
    f.log_count = 0;
    CHECK(mcmpy_lr1110_resume_rx(&dev) == MCMPY_RADIO_OK);
    CHECK(find_cmd(&f, 0x0214, 0) >= 0 && find_cmd(&f, 0x0209, 0) < 0);

    f.log_count = 0;
    CHECK(mcmpy_lr1110_set_rx_duty_cycle(&dev, 0, 0) == MCMPY_RADIO_OK);
    CHECK(dev.rx_duty_rx_ms == 0 && dev.rx_duty_sleep_ms == 0);
    CHECK(find_cmd(&f, 0x0209, 0) >= 0);
    CHECK(mcmpy_lr1110_set_rx_duty_cycle(&dev, 0, 100) == MCMPY_RADIO_ERR_ARG);
    CHECK(mcmpy_lr1110_set_rx_duty_cycle(&dev, 100, 0) == MCMPY_RADIO_ERR_ARG);
    CHECK(mcmpy_lr1110_set_rx_duty_cycle(NULL, 1, 1) == MCMPY_RADIO_ERR_ARG);
    CHECK(mcmpy_lr1110_start_tx(&dev, NULL, 0) == MCMPY_RADIO_ERR_ARG);
    uint8_t big[256];
    memset(big, 0, sizeof(big));
    CHECK(mcmpy_lr1110_start_tx(&dev, big, 256) == MCMPY_RADIO_ERR_TOO_LONG);
    CHECK(mcmpy_lr1110_start_rx(NULL, 0) == MCMPY_RADIO_ERR_ARG);
    CHECK(mcmpy_lr1110_standby(NULL) == MCMPY_RADIO_ERR_ARG);
    CHECK(mcmpy_lr1110_read_rx(&dev, big, sizeof(big), NULL, NULL, NULL) ==
          MCMPY_RADIO_ERR_ARG);
    CHECK(mcmpy_lr1110_get_status(&dev, NULL) == MCMPY_RADIO_ERR_ARG);
}

static void test_cad_and_receiving(void) {
    fake_t f;
    mcmpy_lr1110_t dev;
    mcmpy_radio_hal_t hal;
    mcmpy_lr1110_config_t cfg;
    setup(&f, &dev, &hal, &cfg);
    CHECK(mcmpy_lr1110_init(&dev, &hal, &cfg) == MCMPY_RADIO_OK);

    /* CAD: RadioLib LR11xx defaults for SF8 (2 symbols, peak 55,
     * min 10, exit standby RC, no timeout), then SetCad. */
    f.log_count = 0;
    f.irq = 0;
    CHECK(mcmpy_lr1110_start_cad(&dev) == MCMPY_RADIO_OK);
    CHECK(dev.cad_active == 1 && dev.rx_active == 0 && f.antenna_last == 0);
    uint8_t cad_params[7] = {2, 55, 10, 0x00, 0, 0, 0};
    CHECK(cmd_matches(&f, 0x020D, cad_params, 7));
    CHECK(find_cmd(&f, 0x0218, 0) >= 0);

    f.irq = LR_IRQ_CAD_DONE | LR_IRQ_CAD_DETECTED;
    CHECK(mcmpy_lr1110_poll_irq(&dev) == (MCMPY_IRQ_CAD_DONE | MCMPY_IRQ_CAD_DETECTED));
    CHECK(dev.cad_active == 0);
    CHECK(f.irq == 0);

    /* Reception in progress via latched preamble, with stale expiry. */
    CHECK(mcmpy_lr1110_start_rx(&dev, 0) == MCMPY_RADIO_OK);
    f.millis = 5000;
    f.irq = LR_IRQ_PREAMBLE;
    CHECK(mcmpy_lr1110_is_receiving(&dev) == 1);
    f.millis += 10000;
    CHECK(mcmpy_lr1110_is_receiving(&dev) == 0);
    CHECK((f.irq & LR_IRQ_PREAMBLE) == 0);

    f.irq = LR_IRQ_SYNC;
    CHECK(mcmpy_lr1110_is_receiving(&dev) == 1);
    f.millis += 10000;
    CHECK(mcmpy_lr1110_is_receiving(&dev) == 0);

    /* poll_irq keeps preamble latched; terminal bits clear everything. */
    f.irq = LR_IRQ_PREAMBLE;
    CHECK(mcmpy_lr1110_poll_irq(&dev) == MCMPY_IRQ_PREAMBLE_DETECTED);
    CHECK(f.irq == LR_IRQ_PREAMBLE);
    f.irq |= LR_IRQ_RX_DONE;
    CHECK(mcmpy_lr1110_poll_irq(&dev) == (MCMPY_IRQ_RX_DONE | MCMPY_IRQ_PREAMBLE_DETECTED));
    CHECK(f.irq == 0 && dev.rx_active == 0);
}

int main(void) {
    test_init_sequence();
    test_config_and_status();
    test_tx_rx_and_irq();
    test_duty_cycle_and_validation();
    test_cad_and_receiving();
    if (failures) {
        fprintf(stderr, "%d failure(s)\n", failures);
        return 1;
    }
    printf("LR1110 driver tests: OK\n");
    return 0;
}
