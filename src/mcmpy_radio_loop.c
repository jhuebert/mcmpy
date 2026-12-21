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
    loop->tx_cad[idx] = (tctx->index < loop->kernel_count && loop->kernels[tctx->index])
                             ? mcmpy_kernel_cad_enabled(loop->kernels[tctx->index])
                             : 0;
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

uint32_t mcmpy_radio_loop_cad_busy_count(const mcmpy_radio_loop_t *loop) {
    return loop ? loop->cad_busy_count : 0;
}

/* CAD/LBT timing mirrors upstream Dispatcher: defer 200 ms after a busy
 * verdict, transmit anyway once the channel has been busy over 4 s. A
 * scan that never completes within 500 ms is treated as clear (OpenHop
 * host behavior); start_tx re-standbys the radio either way. */
#define CAD_FAIL_RETRY_DELAY_MS 200u
#define CAD_FAIL_MAX_DURATION_MS 4000u
#define CAD_TIMEOUT_MS 500u

static int cad_busy_expired(const mcmpy_radio_loop_t *loop, uint32_t now_ms) {
    return loop->cad_busy_since_ms != 0 &&
           (int32_t)(now_ms - loop->cad_busy_since_ms) > (int32_t)CAD_FAIL_MAX_DURATION_MS;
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

    /* CAD scan completion: a busy verdict goes back to RX at once (the
     * modem must not sit deaf in standby between LBT probes) and defers
     * TX by the retry delay; a clear verdict falls through to TX below.
     * A scan with no completion inside the timeout counts as clear. */
    int cad_cleared = 0;
    if (loop->cad_in_flight) {
        if (irq & MCMPY_IRQ_CAD_DONE) {
            loop->cad_in_flight = 0;
            if (irq & MCMPY_IRQ_CAD_DETECTED) {
                loop->cad_busy_count++;
                if (loop->cad_busy_since_ms == 0) {
                    loop->cad_busy_since_ms = now_ms;
                }
                if (!cad_busy_expired(loop, now_ms)) {
                    loop->cad_next_ms = now_ms + CAD_FAIL_RETRY_DELAY_MS;
                    ops->resume_rx(radio);
                }
            } else {
                cad_cleared = 1;
            }
        } else if ((int32_t)(now_ms - loop->cad_started_ms) >= (int32_t)CAD_TIMEOUT_MS) {
            loop->cad_in_flight = 0;
            cad_cleared = 1;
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
        if (!suppress && !cad_cleared) {
            int expired = cad_busy_expired(loop, now_ms);
            if (loop->cad_in_flight) {
                break; /* scan outstanding; verdict handled at top next poll */
            }
            if (!expired && (int32_t)(now_ms - loop->cad_next_ms) < 0) {
                break; /* retry delay running; radio stays in RX */
            }
            /* Passive guard first (OpenHop modem, upstream isReceiving):
             * a reception in progress is busy without touching the radio,
             * since standby for CAD/TX would abort the frame. */
            if (!expired && ops->is_receiving && ops->is_receiving(radio)) {
                if (loop->cad_busy_since_ms == 0) {
                    loop->cad_busy_since_ms = now_ms;
                }
                if (!cad_busy_expired(loop, now_ms)) {
                    loop->cad_next_ms = now_ms + CAD_FAIL_RETRY_DELAY_MS;
                    break;
                }
                expired = 1;
            }
            if (!expired && loop->tx_cad[idx] && ops->start_cad) {
                if (ops->start_cad(radio) == MCMPY_RADIO_OK) {
                    loop->cad_in_flight = 1;
                    loop->cad_started_ms = now_ms;
                    break; /* verdict arrives via IRQ in a later poll */
                }
                /* CAD failure: transmit anyway (OpenHop host behavior). */
            }
        }
        uint8_t frame_copy[MCMPY_MAX_FRAME];
        memcpy(frame_copy, loop->tx_frames[idx], len);
        for (uint8_t i = idx; i + 1 < loop->tx_count; i++) {
            memcpy(loop->tx_frames[i], loop->tx_frames[i + 1], sizeof(loop->tx_frames[i]));
            loop->tx_lens[i] = loop->tx_lens[i + 1];
            loop->tx_prios[i] = loop->tx_prios[i + 1];
            loop->tx_targets[i] = loop->tx_targets[i + 1];
            loop->tx_suppress[i] = loop->tx_suppress[i + 1];
            loop->tx_cad[i] = loop->tx_cad[i + 1];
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
        loop->cad_busy_since_ms = 0;
        loop->cad_next_ms = 0;
        int rc = ops->start_tx(radio, frame_copy, len);
        if (rc == MCMPY_RADIO_OK) {
            loop->tx_in_flight = 1;
        } else {
            loop->tx_dropped++;
        }
        break;
    }
    if (loop->tx_count == 0) {
        loop->cad_busy_since_ms = 0;
        loop->cad_next_ms = 0;
    }
    if (!loop->tx_in_flight && !loop->cad_in_flight && !ops->rx_active(radio)) {
        ops->resume_rx(radio);
    }
}
