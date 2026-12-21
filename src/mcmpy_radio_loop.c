#include "mcmpy_radio_loop.h"

#include <string.h>

/* Decide local loopback delivery for a queued TX frame. Every frame is
 * copied to the other attached kernels (they cannot hear the shared radio
 * transmit, so this mirrors over-air reception). Radio TX is suppressed
 * only when the frame is positively addressed to a co-located kernel:
 * a direct packet whose first path hash matches that kernel, or a
 * zero-hop direct datagram whose destination prefix byte matches it. */
static void radio_loop_tx_targets(const mcmpy_radio_loop_t *loop, uint8_t source_idx,
                                  const uint8_t *frame, size_t len, uint8_t *mask_out,
                                  uint8_t *suppress_out) {
    uint8_t all = 0;
    for (uint8_t i = 0; i < loop->kernel_count; i++) {
        if (i != source_idx) {
            all |= (uint8_t)(1u << i);
        }
    }
    *mask_out = all;
    *suppress_out = 0;
    if (len < 2) {
        return;
    }
    uint8_t route = frame[0] & 0x03;
    uint8_t ptype = (frame[0] >> 2) & 0x0F;
    size_t off = 1;
    if (route == MCMPY_ROUTE_TRANSPORT_FLOOD || route == MCMPY_ROUTE_TRANSPORT_DIRECT) {
        off += 4;
    }
    if (len <= off) {
        return;
    }
    uint8_t path_enc = frame[off++];
    uint8_t hash_size = (uint8_t)((path_enc >> 6) + 1);
    uint8_t count = path_enc & 0x3F;
    int is_direct = (route == MCMPY_ROUTE_DIRECT || route == MCMPY_ROUTE_TRANSPORT_DIRECT);
    if (is_direct && count > 0) {
        if (len < off + hash_size) {
            return;
        }
        uint8_t match = 0;
        for (uint8_t i = 0; i < loop->kernel_count; i++) {
            if (i == source_idx || !loop->kernels[i]) {
                continue;
            }
            uint8_t pub[MCMPY_PUBKEY_SIZE];
            mcmpy_kernel_get_pubkey(loop->kernels[i], pub);
            if (memcmp(pub, frame + off, hash_size) == 0) {
                match |= (uint8_t)(1u << i);
            }
        }
        if (match) {
            *mask_out = match;
            *suppress_out = 1;
        }
        return;
    }
    if (!is_direct || count != 0) {
        return;
    }
    if (ptype != MCMPY_PAYLOAD_REQ && ptype != MCMPY_PAYLOAD_RESPONSE &&
        ptype != MCMPY_PAYLOAD_TXT_MSG && ptype != MCMPY_PAYLOAD_PATH &&
        ptype != MCMPY_PAYLOAD_ANON_REQ) {
        return;
    }
    if (len <= off) {
        return;
    }
    uint8_t match = 0;
    for (uint8_t i = 0; i < loop->kernel_count; i++) {
        if (i == source_idx || !loop->kernels[i]) {
            continue;
        }
        uint8_t pub[MCMPY_PUBKEY_SIZE];
        mcmpy_kernel_get_pubkey(loop->kernels[i], pub);
        if (pub[0] == frame[off]) {
            match |= (uint8_t)(1u << i);
        }
    }
    if (match) {
        *mask_out = match;
        *suppress_out = 1;
    }
}

static void radio_loop_tx_cb(void *ctx, const uint8_t *frame, size_t len, uint32_t airtime_ms,
                             uint8_t priority) {
    (void)airtime_ms;
    const mcmpy_radio_loop_tx_ctx_t *tctx = (const mcmpy_radio_loop_tx_ctx_t *)ctx;
    if (!tctx || !tctx->loop || !frame || len == 0 || len > MCMPY_MAX_FRAME) {
        return;
    }
    mcmpy_radio_loop_t *loop = tctx->loop;
    uint8_t idx;
    if (loop->tx_count >= MCMPY_RADIO_LOOP_TX_QUEUE) {
        /* Full: evict the lowest-priority queued frame (newest on ties)
         * only when the newcomer outranks it, else drop the newcomer. */
        idx = 0;
        for (uint8_t i = 1; i < loop->tx_count; i++) {
            if (loop->tx_prios[i] >= loop->tx_prios[idx]) {
                idx = i;
            }
        }
        if (priority >= loop->tx_prios[idx]) {
            loop->tx_dropped++;
            return;
        }
        loop->tx_dropped++;
    } else {
        idx = loop->tx_count++;
    }
    memcpy(loop->tx_frames[idx], frame, len);
    loop->tx_lens[idx] = (uint16_t)len;
    loop->tx_prios[idx] = priority;
    radio_loop_tx_targets(loop, tctx->index, frame, len, &loop->tx_targets[idx],
                          &loop->tx_suppress[idx]);
}

static int radio_ready(const mcmpy_radio_loop_t *loop) {
    return loop && loop->ops && loop->radio && loop->kernel;
}

int mcmpy_radio_loop_init(mcmpy_radio_loop_t *loop, const mcmpy_radio_ops_t *ops,
                          void *radio, mcmpy_kernel_t *kernel) {
    if (!loop || !ops || !radio || !kernel) {
        return -1;
    }
    memset(loop, 0, sizeof(*loop));
    loop->ops = ops;
    loop->radio = radio;
    loop->kernel = kernel;
    loop->kernels[0] = kernel;
    loop->kernel_count = 1;
    loop->tx_ctxs[0].loop = loop;
    loop->tx_ctxs[0].kernel = kernel;
    loop->tx_ctxs[0].index = 0;
    mcmpy_kernel_set_tx_cb(kernel, radio_loop_tx_cb, &loop->tx_ctxs[0]);
    if (!ops->rx_active(radio)) {
        return ops->resume_rx(radio) == MCMPY_RADIO_OK ? 0 : -1;
    }
    return 0;
}

int mcmpy_radio_loop_add_kernel(mcmpy_radio_loop_t *loop, mcmpy_kernel_t *kernel) {
    if (!loop || !loop->ops || !kernel) {
        return -1;
    }
    for (uint8_t i = 0; i < loop->kernel_count; i++) {
        if (loop->kernels[i] == kernel) {
            return 0;
        }
    }
    if (loop->kernel_count >= MCMPY_RADIO_LOOP_MAX_KERNELS) {
        return -1;
    }
    uint8_t idx = loop->kernel_count++;
    loop->kernels[idx] = kernel;
    loop->tx_ctxs[idx].loop = loop;
    loop->tx_ctxs[idx].kernel = kernel;
    loop->tx_ctxs[idx].index = idx;
    mcmpy_kernel_set_tx_cb(kernel, radio_loop_tx_cb, &loop->tx_ctxs[idx]);
    return 0;
}

/* Noise floor calibration constants mirror upstream MeshCore
 * RadioLibWrapper: 64 accepted samples per batch, samples at or above
 * floor+14 dBm are interference and skipped, publish the average
 * clamped at -120 dBm, recalibrate every 60 s with a 5 s window. */
#define NOISE_FLOOR_SAMPLES 64
#define NOISE_FLOOR_MIN_SAMPLES 16
#define NOISE_FLOOR_THRESHOLD_DB 14
#define NOISE_FLOOR_MIN_DBM (-120)
#define NOISE_FLOOR_INTERVAL_MS 60000u
#define NOISE_FLOOR_WINDOW_MS 5000u

static void radio_loop_sample_noise_floor(mcmpy_radio_loop_t *loop, uint32_t now_ms,
                                          uint16_t irq) {
    const mcmpy_radio_ops_t *ops = loop->ops;
    if (!ops->get_rssi_inst || loop->tx_in_flight || loop->tx_count > 0 || irq != 0) {
        return;
    }
    if (!ops->rx_active(loop->radio)) {
        return;
    }
    if (loop->noise_floor_samples == 0 && (int32_t)(now_ms - loop->noise_floor_next_ms) < 0) {
        return;
    }
    if (loop->noise_floor_samples == 0) {
        loop->noise_floor_window_end_ms = now_ms + NOISE_FLOOR_WINDOW_MS;
    }
    int16_t rssi = 0;
    if (ops->get_rssi_inst(loop->radio, &rssi) != MCMPY_RADIO_OK) {
        return;
    }
    if (rssi < loop->noise_floor_dbm + NOISE_FLOOR_THRESHOLD_DB) {
        loop->noise_floor_sum += rssi;
        loop->noise_floor_samples++;
    }
    if (loop->noise_floor_samples >= NOISE_FLOOR_SAMPLES ||
        (int32_t)(now_ms - loop->noise_floor_window_end_ms) >= 0) {
        if (loop->noise_floor_samples >= NOISE_FLOOR_MIN_SAMPLES) {
            int32_t avg = loop->noise_floor_sum / loop->noise_floor_samples;
            if (avg < NOISE_FLOOR_MIN_DBM) {
                avg = NOISE_FLOOR_MIN_DBM;
            }
            loop->noise_floor_dbm = (int16_t)avg;
        }
        loop->noise_floor_samples = 0;
        loop->noise_floor_sum = 0;
        loop->noise_floor_next_ms = now_ms + NOISE_FLOOR_INTERVAL_MS;
    }
}

int16_t mcmpy_radio_loop_noise_floor(const mcmpy_radio_loop_t *loop) {
    return loop ? loop->noise_floor_dbm : 0;
}

void mcmpy_radio_loop_poll(mcmpy_radio_loop_t *loop, uint32_t now_ms) {
    if (!radio_ready(loop)) {
        return;
    }
    const mcmpy_radio_ops_t *ops = loop->ops;
    void *radio = loop->radio;
    uint16_t irq = ops->poll_irq(radio);
    if (irq) {
        if (irq & MCMPY_IRQ_TX_DONE) {
            loop->tx_in_flight = 0;
        }
        if (irq & (MCMPY_IRQ_RX_DONE | MCMPY_IRQ_TIMEOUT | MCMPY_IRQ_CRC_ERR | MCMPY_IRQ_HEADER_ERR)) {
            if ((irq & MCMPY_IRQ_RX_DONE) && !(irq & (MCMPY_IRQ_CRC_ERR | MCMPY_IRQ_HEADER_ERR))) {
                uint8_t buf[MCMPY_SX1262_MAX_PACKET];
                size_t len = 0;
                int16_t snr_q4 = 0;
                int16_t rssi = 0;
                if (ops->read_rx(radio, buf, sizeof(buf), &len, &snr_q4, &rssi) == MCMPY_RADIO_OK) {
                    loop->rx_frames++;
                    loop->last_rx_snr_q4 = snr_q4;
                    loop->last_rx_rssi = rssi;
                    for (uint8_t i = 0; i < loop->kernel_count; i++) {
                        if (loop->kernels[i]) {
                            mcmpy_kernel_rx_frame(loop->kernels[i], now_ms, buf, len, snr_q4, rssi);
                        }
                    }
                }
            }
        }
    }

    radio_loop_sample_noise_floor(loop, now_ms, irq);

    while (!loop->tx_in_flight && loop->tx_count > 0) {
        /* Highest priority first (lowest numeric priority wins), FIFO on ties. */
        uint8_t idx = 0;
        for (uint8_t i = 1; i < loop->tx_count; i++) {
            if (loop->tx_prios[i] < loop->tx_prios[idx]) {
                idx = i;
            }
        }
        uint16_t len = loop->tx_lens[idx];
        uint8_t targets = loop->tx_targets[idx];
        uint8_t suppress = loop->tx_suppress[idx];
        uint8_t frame_copy[MCMPY_MAX_FRAME];
        memcpy(frame_copy, loop->tx_frames[idx], len);
        for (uint8_t i = idx; i + 1 < loop->tx_count; i++) {
            memcpy(loop->tx_frames[i], loop->tx_frames[i + 1], sizeof(loop->tx_frames[i]));
            loop->tx_lens[i] = loop->tx_lens[i + 1];
            loop->tx_prios[i] = loop->tx_prios[i + 1];
            loop->tx_targets[i] = loop->tx_targets[i + 1];
            loop->tx_suppress[i] = loop->tx_suppress[i + 1];
        }
        loop->tx_count--;
        /* Local loopback: co-located kernels cannot hear this radio's own
         * transmissions, so deliver copies like over-air RX first. */
        for (uint8_t i = 0; i < loop->kernel_count; i++) {
            if ((targets & (uint8_t)(1u << i)) && loop->kernels[i]) {
                mcmpy_kernel_rx_frame(loop->kernels[i], now_ms, frame_copy, len,
                                      loop->last_rx_snr_q4, loop->last_rx_rssi);
            }
        }
        if (suppress) {
            /* Addressed to a co-located kernel: no LoRa TX, service the
             * next queued frame in this same poll. */
            continue;
        }
        int rc = ops->start_tx(radio, frame_copy, len);
        if (rc == MCMPY_RADIO_OK) {
            loop->tx_in_flight = 1;
        } else {
            loop->tx_dropped++;
        }
        break;
    }
    if (!loop->tx_in_flight && !ops->rx_active(radio)) {
        ops->resume_rx(radio);
    }
}
