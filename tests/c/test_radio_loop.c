#include "mcmpy_radio_loop.h"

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

typedef struct {
    uint8_t status;
    uint16_t irq;
    uint8_t rx_buf[256];
    uint8_t rx_len;
    uint8_t rx_ptr;
    uint8_t rssi_raw;
    uint16_t rssi_inst_raw;
    int8_t snr_raw;
    uint8_t tx_buf[256];
    int tx_len;
    int tx_count;
    int rx_active;
    int cs_active;
    int have_cmd;
    int write_active;
    int write_offset;
    uint8_t resp[300];
    int resp_len;
    int resp_pos;
    int set_rx_count;
    int set_tx_count;
    int duty_count;
    uint32_t millis;
} fake_t;

static void cs(void *ctx, int level) {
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

static void xfer(void *ctx, const uint8_t *tx, uint8_t *rx, size_t len) {
    fake_t *f = (fake_t *)ctx;
    if (!f->cs_active) {
        if (rx) memset(rx, 0, len);
        return;
    }
    if (!f->have_cmd) {
        f->have_cmd = 1;
        uint8_t op = tx[0];
        if (rx) {
            memset(rx, 0, len);
            rx[0] = f->status;
        }
        switch (op) {
            case 0x82: /* SetRx */
                f->rx_active = 1;
                f->set_rx_count++;
                break;
            case 0x94: /* SetRxDutyCycle */
                f->rx_active = 1;
                f->duty_count++;
                break;
            case 0x83: /* SetTx */
                f->rx_active = 0;
                f->set_tx_count++;
                break;
            case 0x0E: /* WriteBuffer */
                f->write_active = 1;
                f->write_offset = (len >= 2) ? tx[1] : 0;
                break;
            case 0x12: /* GetIrqStatus */
                f->resp[0] = f->status;
                f->resp[1] = (uint8_t)(f->irq >> 8);
                f->resp[2] = (uint8_t)(f->irq & 0xFF);
                f->resp_len = 3;
                break;
            case 0x13: /* GetRxBufferStatus */
                f->resp[0] = f->status;
                f->resp[1] = f->rx_len;
                f->resp[2] = f->rx_ptr;
                f->resp_len = 3;
                break;
            case 0x14: /* GetPacketStatus */
                f->resp[0] = f->status;
                f->resp[1] = f->rssi_raw;
                f->resp[2] = (uint8_t)f->snr_raw;
                f->resp[3] = 0;
                f->resp_len = 4;
                break;
            case 0x15: /* GetRssiInst */
                f->resp[0] = f->status;
                f->resp[1] = (uint8_t)(f->rssi_inst_raw >> 8);
                f->resp[2] = (uint8_t)(f->rssi_inst_raw & 0xFF);
                f->resp_len = 3;
                break;
            case 0xC0: /* GetStatus */
                f->resp[0] = f->status;
                f->resp_len = 1;
                break;
            case 0x17: /* GetError */
                f->resp[0] = f->status;
                f->resp[1] = 0;
                f->resp[2] = 0;
                f->resp_len = 3;
                break;
            case 0x1D: /* ReadRegister */
                f->resp[0] = 0;
                f->resp_len = 1;
                break;
            case 0x1E: { /* ReadBuffer */
                int off = (len >= 2) ? tx[1] : 0;
                f->resp[0] = f->status;
                int n = f->rx_len;
                if (off + n > 256) n = 256 - off;
                for (int i = 0; i < n; i++) f->resp[1 + i] = f->rx_buf[off + i];
                f->resp_len = 1 + n;
                break;
            }
            case 0x02: /* ClearIrqStatus */
                if (len >= 3) {
                    f->irq &= (uint16_t)~(((uint16_t)tx[1] << 8) | tx[2]);
                }
                break;
            default:
                break;
        }
        return;
    }
    if (f->write_active) {
        for (size_t i = 0; i < len; i++) {
            int pos = f->write_offset + (int)i;
            if (pos < 256) f->tx_buf[pos] = tx[i];
        }
        if (f->write_offset + (int)len > f->tx_len) f->tx_len = f->write_offset + (int)len;
        f->tx_count++;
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

static int busy(void *ctx) {
    (void)ctx;
    return 0;
}

static uint32_t millis_fn(void *ctx) {
    return ((fake_t *)ctx)->millis;
}

static void delay_ms(void *ctx, uint32_t ms) {
    ((fake_t *)ctx)->millis += ms;
}

static void fake_set_rx(fake_t *f, const uint8_t *data, size_t len, int8_t snr_raw, uint8_t rssi_raw) {
    memcpy(f->rx_buf, data, len);
    f->rx_len = (uint8_t)len;
    f->rx_ptr = 0;
    f->snr_raw = snr_raw;
    f->rssi_raw = rssi_raw;
    f->irq = MCMPY_IRQ_RX_DONE;
}

int main(void) {
    fake_t f;
    memset(&f, 0, sizeof(f));
    f.status = 0xA2;

    mcmpy_radio_hal_t hal;
    memset(&hal, 0, sizeof(hal));
    hal.ctx = &f;
    hal.spi_xfer = xfer;
    hal.cs = cs;
    hal.busy = busy;
    hal.millis = millis_fn;
    hal.delay_ms = delay_ms;

    mcmpy_sx1262_config_t cfg;
    mcmpy_sx1262_default_config(&cfg);
    cfg.tcxo_mv = 0;

    mcmpy_sx1262_t radio;
    CHECK(mcmpy_sx1262_init(&radio, &hal, &cfg) == MCMPY_RADIO_OK);
    CHECK(f.rx_active == 1);

    mcmpy_kernel_t *k = mcmpy_kernel_create();
    uint8_t pub[32];
    memset(pub, 0xAA, sizeof(pub));
    mcmpy_kernel_set_identity(k, pub, "radio-node");

    mcmpy_radio_loop_t loop;
    CHECK(mcmpy_radio_loop_init(NULL, &mcmpy_sx1262_radio_ops, &radio, k) == -1);
    CHECK(mcmpy_radio_loop_init(&loop, &mcmpy_sx1262_radio_ops, &radio, k) == 0);
    CHECK(loop.radio == &radio && loop.kernel == k);

    /* RX frame -> kernel -> scheduled forwarding -> TX through the radio. */
    mcmpy_packet_t pkt;
    memset(&pkt, 0, sizeof(pkt));
    pkt.header = (uint8_t)(MCMPY_ROUTE_FLOOD | (MCMPY_PAYLOAD_RAW_CUSTOM << 2));
    uint8_t payload[5] = {'h', 'e', 'l', 'l', 'o'};
    pkt.payload_len = 5;
    memcpy(pkt.payload, payload, 5);
    uint8_t frame[MCMPY_MAX_FRAME];
    int flen = mcmpy_packet_write(&pkt, frame, sizeof(frame));
    CHECK(flen > 0);

    fake_set_rx(&f, frame, (size_t)flen, -20, 80); /* -5 dB, -40 dBm */
    mcmpy_kernel_tick(k, 1000);
    mcmpy_radio_loop_poll(&loop, 1000);
    CHECK(loop.rx_frames == 1);
    CHECK(f.rx_active == 1); /* returned to RX while forwarding is delayed */
    mcmpy_event_t ev;
    CHECK(mcmpy_kernel_pop_event(k, &ev) == 1);
    CHECK(ev.type == MCMPY_EVENT_RX && (ev.flags & MCMPY_RX_FLAG_FORWARDED));
    uint32_t delay = ev.detail;
    CHECK(delay > 0);
    mcmpy_stats_t st;
    mcmpy_kernel_stats(k, &st);
    CHECK(st.rx_valid == 1 && st.rx_forwarded == 1 && st.tx_total == 0);

    /* Advance to the forwarding due time: kernel tick invokes the TX callback
     * (queues the frame), then the radio loop starts SX1262 TX. */
    f.tx_len = 0;
    f.tx_count = 0;
    mcmpy_kernel_tick(k, 1000 + delay);
    CHECK(f.set_tx_count == 0); /* loop hasn't serviced the queue yet */
    mcmpy_radio_loop_poll(&loop, 1000 + delay);
    CHECK(f.set_tx_count == 1 && f.tx_count == 1);
    CHECK(f.rx_active == 0);
    CHECK(loop.tx_in_flight == 1);
    CHECK(f.tx_len == flen + 1);
    mcmpy_packet_t fwd;
    CHECK(mcmpy_packet_parse(f.tx_buf, (size_t)f.tx_len, &fwd) == 0);
    CHECK(mcmpy_packet_path_hash_count(&fwd) == 1 && fwd.path[0] == 0xAA);
    CHECK(fwd.payload_len == 5 && memcmp(fwd.payload, payload, 5) == 0);

    /* TX complete -> back to RX. */
    f.irq = MCMPY_IRQ_TX_DONE;
    mcmpy_kernel_tick(k, 1000 + delay + 10);
    mcmpy_radio_loop_poll(&loop, 1000 + delay + 10);
    CHECK(loop.tx_in_flight == 0);
    CHECK(f.rx_active == 1);
    CHECK(mcmpy_kernel_pop_event(k, &ev) == 1 && ev.type == MCMPY_EVENT_TX);

    /* CRC error frame is not delivered to the kernel. */
    mcmpy_kernel_stats(k, &st);
    uint32_t valid_before = st.rx_valid;
    fake_set_rx(&f, frame, (size_t)flen, 0, 0);
    f.irq |= MCMPY_IRQ_CRC_ERR;
    mcmpy_radio_loop_poll(&loop, 2000);
    mcmpy_kernel_stats(k, &st);
    CHECK(st.rx_valid == valid_before);
    CHECK(f.rx_active == 1);

    /* Locally originated packet: kernel -> queue -> radio TX. */
    uint8_t payload2[3] = {7, 8, 9};
    f.tx_len = 0;
    f.tx_count = 0;
    f.set_tx_count = 0;
    CHECK(mcmpy_kernel_send_packet(k, 3000, MCMPY_ROUTE_FLOOD, MCMPY_PAYLOAD_RAW_CUSTOM, payload2, 3, NULL, 0, 1, 0) == 0);
    mcmpy_kernel_tick(k, 3000);
    mcmpy_radio_loop_poll(&loop, 3000);
    CHECK(f.set_tx_count == 1 && f.tx_count == 1 && loop.tx_in_flight == 1);
    CHECK(mcmpy_packet_parse(f.tx_buf, (size_t)f.tx_len, &fwd) == 0);
    CHECK(fwd.payload_len == 3 && memcmp(fwd.payload, payload2, 3) == 0);

    /* TX queue overflow: the radio is busy with payload2, so a burst of 6
     * due frames fills the 4-slot queue and drops the rest. */
    for (int i = 0; i < 6; i++) {
        uint8_t b = (uint8_t)i;
        CHECK(mcmpy_kernel_send_packet(k, 3100, MCMPY_ROUTE_FLOOD, MCMPY_PAYLOAD_RAW_CUSTOM, &b, 1, NULL, 0, 1, 0) == 0);
    }
    mcmpy_kernel_tick(k, 3100);
    CHECK(loop.tx_dropped == 2);
    CHECK(loop.tx_count == 4);

    /* Drain the in-flight + queued frames from the burst test first. */
    for (int i = 0; i < 5; i++) {
        f.irq = MCMPY_IRQ_TX_DONE;
        mcmpy_radio_loop_poll(&loop, 3500 + (uint32_t)i * 10);
    }
    CHECK(loop.tx_in_flight == 0 && loop.tx_count == 0);

    /* Low-power RX duty cycle: loop re-arms via 0x94 after RX and TX. */
    CHECK(mcmpy_sx1262_set_rx_duty_cycle(&radio, 100, 900) == MCMPY_RADIO_OK);
    CHECK(radio.rx_active == 1 && f.duty_count == 1);
    int duty_before = f.duty_count;
    fake_set_rx(&f, frame, (size_t)flen, -20, 80);
    mcmpy_radio_loop_poll(&loop, 4000);
    CHECK(loop.rx_frames >= 2);
    CHECK(f.duty_count == duty_before + 1);
    CHECK(f.rx_active == 1);
    /* Local TX -> TX_DONE -> duty cycle re-armed. */
    uint8_t payload3[2] = {0xAA, 0xBB};
    CHECK(mcmpy_kernel_send_packet(k, 5000, MCMPY_ROUTE_FLOOD, MCMPY_PAYLOAD_RAW_CUSTOM, payload3, 2, NULL, 0, 1, 0) == 0);
    mcmpy_kernel_tick(k, 5000);
    mcmpy_radio_loop_poll(&loop, 5000);
    CHECK(loop.tx_in_flight == 1 && f.rx_active == 0);
    f.irq = MCMPY_IRQ_TX_DONE;
    duty_before = f.duty_count;
    mcmpy_radio_loop_poll(&loop, 5010);
    CHECK(loop.tx_in_flight == 0 && f.duty_count == duty_before + 1 && f.rx_active == 1);
    /* Back to continuous RX. */
    CHECK(mcmpy_sx1262_set_rx_duty_cycle(&radio, 0, 0) == MCMPY_RADIO_OK);
    int rx_before = f.set_rx_count;
    f.irq = MCMPY_IRQ_RX_DONE;
    fake_set_rx(&f, frame, (size_t)flen, -20, 80);
    mcmpy_radio_loop_poll(&loop, 6000);
    CHECK(f.set_rx_count == rx_before + 1);

    /* Noise floor: 64 accepted idle-RSSI samples publish their average. */
    loop.noise_floor_dbm = 0;
    loop.noise_floor_sum = 0;
    loop.noise_floor_samples = 0;
    loop.noise_floor_next_ms = 0;
    f.irq = 0;
    f.rssi_inst_raw = 210; /* -105 dBm */
    for (int i = 0; i < 70; i++) {
        mcmpy_radio_loop_poll(&loop, 10000 + (uint32_t)i * 10);
    }
    CHECK(mcmpy_radio_loop_noise_floor(&loop) == -105);
    /* Loud samples at/above floor+14 dBm are rejected as interference. */
    loop.noise_floor_samples = 0;
    loop.noise_floor_sum = 0;
    loop.noise_floor_next_ms = 0;
    f.rssi_inst_raw = 20; /* -10 dBm */
    for (int i = 0; i < 10; i++) {
        mcmpy_radio_loop_poll(&loop, 20000 + (uint32_t)i * 10);
    }
    CHECK(mcmpy_radio_loop_noise_floor(&loop) == -105);
    CHECK(loop.noise_floor_samples == 0);

    /* Co-located loopback: a second kernel on the same loop cannot hear
     * the shared radio transmit, so queued TX frames are delivered to it
     * directly; frames addressed to it skip LoRa TX entirely. */
    mcmpy_kernel_t *k2 = mcmpy_kernel_create();
    uint8_t pub2[32];
    memset(pub2, 0xBB, sizeof(pub2));
    mcmpy_kernel_set_identity(k2, pub2, "radio-node2");
    CHECK(mcmpy_radio_loop_add_kernel(&loop, k2) == 0);

    /* Flood TX: copied to k2 locally and still transmitted on LoRa. */
    f.tx_len = 0;
    f.tx_count = 0;
    f.set_tx_count = 0;
    f.irq = 0;
    CHECK(mcmpy_kernel_send_packet(k, 30000, MCMPY_ROUTE_FLOOD, MCMPY_PAYLOAD_RAW_CUSTOM, payload2, 3, NULL, 0, 1, 0) == 0);
    mcmpy_kernel_tick(k, 30000);
    mcmpy_radio_loop_poll(&loop, 30000);
    CHECK(f.set_tx_count == 1 && f.tx_count == 1);
    CHECK(mcmpy_kernel_pop_event(k2, &ev) == 1 && ev.type == MCMPY_EVENT_RX);
    f.irq = MCMPY_IRQ_TX_DONE;
    mcmpy_radio_loop_poll(&loop, 30010);
    f.irq = 0;
    CHECK(loop.tx_in_flight == 0);

    /* Zero-hop direct datagram to k2: local only, no LoRa TX. */
    uint8_t dm[3] = {0xBB, 'h', 'i'};
    f.tx_len = 0;
    f.tx_count = 0;
    f.set_tx_count = 0;
    CHECK(mcmpy_kernel_send_packet(k, 31000, MCMPY_ROUTE_DIRECT, MCMPY_PAYLOAD_TXT_MSG, dm, 3, NULL, 0, 1, 0) == 0);
    mcmpy_kernel_tick(k, 31000);
    mcmpy_radio_loop_poll(&loop, 31000);
    CHECK(f.set_tx_count == 0 && loop.tx_count == 0);
    CHECK(mcmpy_kernel_pop_event(k2, &ev) == 1 && ev.type == MCMPY_EVENT_RX &&
          ev.payload_type == MCMPY_PAYLOAD_TXT_MSG);

    /* Direct with first hop k2: local only, no LoRa TX. */
    uint8_t dm2[2] = {0xBB, 'x'};
    uint8_t hop[1] = {0xBB};
    f.set_tx_count = 0;
    CHECK(mcmpy_kernel_send_packet(k, 32000, MCMPY_ROUTE_DIRECT, MCMPY_PAYLOAD_TXT_MSG, dm2, 2, hop, 1, 1, 0) == 0);
    mcmpy_kernel_tick(k, 32000);
    mcmpy_radio_loop_poll(&loop, 32000);
    CHECK(f.set_tx_count == 0 && loop.tx_count == 0);
    CHECK(mcmpy_kernel_pop_event(k2, &ev) == 1 && ev.type == MCMPY_EVENT_RX);

    /* Zero-hop direct to an external node: radio TX plus a local copy. */
    uint8_t dm3[2] = {0xCC, 'y'};
    f.tx_len = 0;
    f.tx_count = 0;
    f.set_tx_count = 0;
    CHECK(mcmpy_kernel_send_packet(k, 33000, MCMPY_ROUTE_DIRECT, MCMPY_PAYLOAD_TXT_MSG, dm3, 2, NULL, 0, 1, 0) == 0);
    mcmpy_kernel_tick(k, 33000);
    mcmpy_radio_loop_poll(&loop, 33000);
    CHECK(f.set_tx_count == 1 && f.tx_count == 1);
    CHECK(mcmpy_kernel_pop_event(k2, &ev) == 1 && ev.type == MCMPY_EVENT_RX);
    f.irq = MCMPY_IRQ_TX_DONE;
    mcmpy_radio_loop_poll(&loop, 33010);
    f.irq = 0;

    mcmpy_kernel_set_tx_cb(k2, NULL, NULL);
    mcmpy_kernel_destroy(k2);

    mcmpy_kernel_set_tx_cb(k, NULL, NULL);
    mcmpy_kernel_destroy(k);

    if (failures) {
        fprintf(stderr, "%d failure(s)\n", failures);
        return 1;
    }
    printf("Radio loop tests: OK\n");
    return 0;
}
