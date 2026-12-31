#include "mcmpy_radio_loop.h"

#include <stdlib.h>
#include <string.h>

#define RADIO_LOOP_KERNEL_INITIAL 4

static int radio_loop_frame_matches(mcmpy_kernel_t *target, const uint8_t *frame, size_t len) {
    if (len < 2) {
        return 0;
    }
    uint8_t route = frame[0] & 0x03;
    uint8_t ptype = (frame[0] >> 2) & 0x0F;
    size_t off = 1;
    if (route == MCMPY_ROUTE_TRANSPORT_FLOOD || route == MCMPY_ROUTE_TRANSPORT_DIRECT) {
        off += 4;
    }
    if (len <= off) {
        return 0;
    }
    uint8_t path_enc = frame[off++];
    uint8_t hash_size = (uint8_t)((path_enc >> 6) + 1);
    uint8_t count = path_enc & 0x3F;
    int is_direct = (route == MCMPY_ROUTE_DIRECT || route == MCMPY_ROUTE_TRANSPORT_DIRECT);
    if (is_direct && count > 0) {
        if (len < off + hash_size) {
            return 0;
        }
        uint8_t pub[MCMPY_PUBKEY_SIZE];
        mcmpy_kernel_get_pubkey(target, pub);
        return memcmp(pub, frame + off, hash_size) == 0;
    }
    if (!is_direct || count != 0) {
        return 0;
    }
    if (ptype != MCMPY_PAYLOAD_REQ && ptype != MCMPY_PAYLOAD_RESPONSE &&
        ptype != MCMPY_PAYLOAD_TXT_MSG && ptype != MCMPY_PAYLOAD_PATH &&
        ptype != MCMPY_PAYLOAD_ANON_REQ) {
        return 0;
    }
    if (len <= off) {
        return 0;
    }
    uint8_t pub[MCMPY_PUBKEY_SIZE];
    mcmpy_kernel_get_pubkey(target, pub);
    return pub[0] == frame[off];
}

static int radio_loop_tx_reserve(mcmpy_radio_loop_t *loop, uint16_t need) {
    if (need > MCMPY_RADIO_LOOP_TX_QUEUE_MAX) {
        return -1;
    }
    if (loop->tx_cap >= need) {
        return 0;
    }
    uint16_t cap = loop->tx_cap ? loop->tx_cap : MCMPY_RADIO_LOOP_TX_QUEUE_INITIAL;
    if (cap > MCMPY_RADIO_LOOP_TX_QUEUE_MAX) {
        cap = MCMPY_RADIO_LOOP_TX_QUEUE_MAX;
    }
    while (cap < need) {
        uint16_t next = (uint16_t)(cap * 2);
        if (next <= cap || next > MCMPY_RADIO_LOOP_TX_QUEUE_MAX) {
            cap = MCMPY_RADIO_LOOP_TX_QUEUE_MAX;
            break;
        }
        cap = next;
    }
    if (cap < need) {
        cap = need;
    }
    mcmpy_radio_loop_tx_entry_t *grown =
        (mcmpy_radio_loop_tx_entry_t *)calloc(cap, sizeof(*grown));
    if (!grown) {
        return -1;
    }
    if (loop->tx_count) {
        memcpy(grown, loop->tx_entries, (size_t)loop->tx_count * sizeof(*grown));
    }
    free(loop->tx_entries);
    loop->tx_entries = grown;
    loop->tx_cap = cap;
    return 0;
}

static int radio_loop_kernels_reserve(mcmpy_radio_loop_t *loop, uint16_t need) {
    if (loop->kernel_cap >= need) {
        return 0;
    }
    uint16_t cap = loop->kernel_cap ? loop->kernel_cap : RADIO_LOOP_KERNEL_INITIAL;
    while (cap < need) {
        if (cap > 0x7FFF) {
            return -1;
        }
        cap = (uint16_t)(cap * 2);
    }
    mcmpy_kernel_t **kernels = (mcmpy_kernel_t **)calloc(cap, sizeof(*kernels));
    mcmpy_radio_loop_tx_ctx_t **ctxs =
        (mcmpy_radio_loop_tx_ctx_t **)calloc(cap, sizeof(*ctxs));
    if (!kernels || !ctxs) {
        free(kernels);
        free(ctxs);
        return -1;
    }
    if (loop->kernel_count) {
        memcpy(kernels, loop->kernels, (size_t)loop->kernel_count * sizeof(*kernels));
        memcpy(ctxs, loop->tx_ctxs, (size_t)loop->kernel_count * sizeof(*ctxs));
    }
    free(loop->kernels);
    free(loop->tx_ctxs);
    loop->kernels = kernels;
    loop->tx_ctxs = ctxs;
    loop->kernel_cap = cap;
    return 0;
}

static void radio_loop_free_storage(mcmpy_radio_loop_t *loop) {
    if (loop->tx_ctxs) {
        for (uint16_t i = 0; i < loop->kernel_count; i++) {
            free(loop->tx_ctxs[i]);
        }
    }
    free(loop->kernels);
    free(loop->tx_ctxs);
    free(loop->tx_entries);
    loop->kernels = NULL;
    loop->tx_ctxs = NULL;
    loop->tx_entries = NULL;
    loop->kernel_count = 0;
    loop->kernel_cap = 0;
    loop->tx_cap = 0;
    loop->tx_count = 0;
}

static void radio_loop_tx_cb(void *ctx, const uint8_t *frame, size_t len, uint32_t airtime_ms,
                             uint8_t priority) {
    const mcmpy_radio_loop_tx_ctx_t *tctx = (const mcmpy_radio_loop_tx_ctx_t *)ctx;
    if (!tctx || !tctx->loop || !tctx->kernel || !frame || len == 0 || len > MCMPY_MAX_FRAME) {
        return;
    }
    mcmpy_radio_loop_t *loop = tctx->loop;
    if (loop->tx_count >= loop->tx_cap && loop->tx_cap < MCMPY_RADIO_LOOP_TX_QUEUE_MAX) {
        (void)radio_loop_tx_reserve(loop, (uint16_t)(loop->tx_count + 1));
    }
    uint8_t idx;
    if (loop->tx_count < loop->tx_cap) {
        idx = loop->tx_count++;
    } else {
        if (!loop->tx_entries || loop->tx_cap == 0) {
            loop->tx_dropped++;
            return;
        }
        /* Full: evict the lowest-priority queued frame (newest on ties)
         * only when the newcomer outranks it, else drop the newcomer. */
        idx = 0;
        for (uint8_t i = 1; i < loop->tx_count; i++) {
            if (loop->tx_entries[i].priority >= loop->tx_entries[idx].priority) {
                idx = i;
            }
        }
        if (priority >= loop->tx_entries[idx].priority) {
            loop->tx_dropped++;
            return;
        }
        loop->tx_dropped++;
    }
    mcmpy_radio_loop_tx_entry_t *entry = &loop->tx_entries[idx];
    memcpy(entry->frame, frame, len);
    entry->len = (uint16_t)len;
    entry->priority = priority;
    entry->cad = mcmpy_kernel_cad_enabled(tctx->kernel);
    entry->retries = 0;
    entry->airtime_ms = airtime_ms;
    entry->source = tctx->kernel;
}

static int radio_ready(const mcmpy_radio_loop_t *loop) {
    return loop && loop->ops && loop->radio;
}

int mcmpy_radio_loop_init(mcmpy_radio_loop_t *loop, const mcmpy_radio_ops_t *ops,
                          void *radio, mcmpy_kernel_t *kernel) {
    if (!loop || !ops || !radio) {
        return -1;
    }
    memset(loop, 0, sizeof(*loop));
    loop->ops = ops;
    loop->radio = radio;
    if (radio_loop_tx_reserve(loop, MCMPY_RADIO_LOOP_TX_QUEUE_INITIAL) != 0) {
        memset(loop, 0, sizeof(*loop));
        return -1;
    }
    if (kernel && mcmpy_radio_loop_add_kernel(loop, kernel) != 0) {
        radio_loop_free_storage(loop);
        memset(loop, 0, sizeof(*loop));
        return -1;
    }
    if (!ops->rx_active(radio)) {
        if (ops->resume_rx(radio) != MCMPY_RADIO_OK) {
            mcmpy_radio_loop_deinit(loop);
            return -1;
        }
    }
    return 0;
}

int mcmpy_radio_loop_add_kernel(mcmpy_radio_loop_t *loop, mcmpy_kernel_t *kernel) {
    if (!loop || !loop->ops || !kernel) {
        return -1;
    }
    for (uint16_t i = 0; i < loop->kernel_count; i++) {
        if (loop->kernels[i] == kernel) {
            return 0;
        }
    }
    uint16_t slot = 0;
    int reuse = 0;
    for (uint16_t i = 0; i < loop->kernel_count; i++) {
        if (!loop->kernels[i]) {
            slot = i;
            reuse = 1;
            break;
        }
    }
    if (!reuse) {
        if (loop->kernel_count >= loop->kernel_cap &&
            radio_loop_kernels_reserve(loop, (uint16_t)(loop->kernel_count + 1)) != 0) {
            return -1;
        }
        slot = loop->kernel_count;
    }
    mcmpy_radio_loop_tx_ctx_t *ctx = (mcmpy_radio_loop_tx_ctx_t *)calloc(1, sizeof(*ctx));
    if (!ctx) {
        return -1;
    }
    ctx->loop = loop;
    ctx->kernel = kernel;
    loop->kernels[slot] = kernel;
    loop->tx_ctxs[slot] = ctx;
    if (!reuse) {
        loop->kernel_count++;
    }
    if (!loop->kernel) {
        loop->kernel = kernel;
    }
    mcmpy_kernel_set_tx_cb(kernel, radio_loop_tx_cb, ctx);
    return 0;
}

int mcmpy_radio_loop_remove_kernel(mcmpy_radio_loop_t *loop, mcmpy_kernel_t *kernel) {
    if (!loop || !loop->ops || !kernel) {
        return -1;
    }
    for (uint16_t i = 0; i < loop->kernel_count; i++) {
        if (loop->kernels[i] != kernel) {
            continue;
        }
        mcmpy_kernel_set_tx_cb(kernel, NULL, NULL);
        free(loop->tx_ctxs[i]);
        loop->kernels[i] = NULL;
        loop->tx_ctxs[i] = NULL;
        uint8_t keep = 0;
        for (uint8_t j = 0; j < loop->tx_count; j++) {
            if (loop->tx_entries[j].source == kernel) {
                continue;
            }
            if (keep != j) {
                loop->tx_entries[keep] = loop->tx_entries[j];
            }
            keep++;
        }
        loop->tx_count = keep;
        while (loop->kernel_count > 0 && !loop->kernels[loop->kernel_count - 1]) {
            loop->kernel_count--;
        }
        if (loop->kernel == kernel) {
            loop->kernel = NULL;
            for (uint16_t j = 0; j < loop->kernel_count; j++) {
                if (loop->kernels[j]) {
                    loop->kernel = loop->kernels[j];
                    break;
                }
            }
        }
        return 0;
    }
    return -1;
}

void mcmpy_radio_loop_deinit(mcmpy_radio_loop_t *loop) {
    if (!loop) {
        return;
    }
    if (loop->kernels) {
        for (uint16_t i = 0; i < loop->kernel_count; i++) {
            if (loop->kernels[i]) {
                mcmpy_kernel_set_tx_cb(loop->kernels[i], NULL, NULL);
            }
        }
    }
    radio_loop_free_storage(loop);
    memset(loop, 0, sizeof(*loop));
}

/* Noise floor calibration constants mirror upstream MeshCore
 * RadioLibWrapper: 64 accepted samples per batch, samples at or above
 * floor+14 dBm are interference and skipped, publish the average
 * clamped at -120 dBm, recalibrate every 60 s with a 5 s window. RSSI read
 * right after RX entry needs a short settle, and while RXPS is armed the
 * sampler is skipped except for a periodic continuous-RX calibration. */
#define NOISE_FLOOR_SAMPLES 64
#define NOISE_FLOOR_MIN_SAMPLES 16
#define NOISE_FLOOR_THRESHOLD_DB 14
#define NOISE_FLOOR_MIN_DBM (-120)
#define NOISE_FLOOR_INTERVAL_MS 60000u
#define NOISE_FLOOR_WINDOW_MS 5000u
#define NOISE_FLOOR_SETTLE_MS 20u

static int radio_loop_rx_activity(const mcmpy_radio_ops_t *ops, void *radio,
                                  uint16_t irq) {
    /* Terminal IRQ bits are a live event; latched preamble/header bits are
     * stale-checked through is_receiving so a stuck flag cannot block the
     * sampler forever. */
    if (irq & (MCMPY_IRQ_RX_DONE | MCMPY_IRQ_TIMEOUT | MCMPY_IRQ_CRC_ERR |
               MCMPY_IRQ_HEADER_ERR)) {
        return 1;
    }
    uint16_t latched = (uint16_t)(MCMPY_IRQ_PREAMBLE_DETECTED | MCMPY_IRQ_SYNC_DETECTED |
                                  MCMPY_IRQ_HEADER_VALID);
    if (irq & (uint16_t)~latched) {
        return 1;
    }
    if (irq && ops->is_receiving && ops->is_receiving(radio)) {
        return 1;
    }
    return 0;
}

static void radio_loop_noise_floor_sample(mcmpy_radio_loop_t *loop,
                                          const mcmpy_radio_ops_t *ops) {
    int16_t rssi = 0;
    if (ops->get_rssi_inst(loop->radio, &rssi) != MCMPY_RADIO_OK) {
        return;
    }
    if (rssi < loop->noise_floor_dbm + NOISE_FLOOR_THRESHOLD_DB) {
        loop->noise_floor_sum += rssi;
        loop->noise_floor_samples++;
    }
}

static void radio_loop_noise_floor_publish(mcmpy_radio_loop_t *loop) {
    if (loop->noise_floor_samples >= NOISE_FLOOR_MIN_SAMPLES) {
        int32_t avg = loop->noise_floor_sum / loop->noise_floor_samples;
        if (avg < NOISE_FLOOR_MIN_DBM) {
            avg = NOISE_FLOOR_MIN_DBM;
        }
        loop->noise_floor_dbm = (int16_t)avg;
    }
}

static void radio_loop_noise_floor_end_calib(mcmpy_radio_loop_t *loop, uint32_t now_ms,
                                             int publish) {
    if (publish) {
        radio_loop_noise_floor_publish(loop);
    }
    uint32_t rx_us = loop->noise_floor_saved_rx_us;
    uint32_t sleep_us = loop->noise_floor_saved_sleep_us;
    loop->noise_floor_calibrating = 0;
    loop->noise_floor_saved_rx_us = 0;
    loop->noise_floor_saved_sleep_us = 0;
    loop->noise_floor_samples = 0;
    loop->noise_floor_sum = 0;
    loop->noise_floor_next_ms = now_ms + NOISE_FLOOR_INTERVAL_MS;
    if (rx_us && sleep_us && loop->ops->set_rx_duty_cycle) {
        (void)loop->ops->set_rx_duty_cycle(loop->radio, rx_us, sleep_us);
    }
}

static void radio_loop_sample_noise_floor(mcmpy_radio_loop_t *loop, uint32_t now_ms,
                                          uint16_t irq) {
    const mcmpy_radio_ops_t *ops = loop->ops;
    if (!ops->get_rssi_inst) {
        return;
    }
    if (loop->noise_floor_calibrating) {
        /* Activity or an RX exit aborts calibration; restore the configured
         * duty cycle before the radio loop handles TX or resumes RX. */
        if (radio_loop_rx_activity(ops, loop->radio, irq) || loop->tx_in_flight ||
            loop->tx_count > 0 || !ops->rx_active(loop->radio)) {
            radio_loop_noise_floor_end_calib(loop, now_ms, 0);
            return;
        }
        if ((int32_t)(now_ms - loop->noise_floor_settle_until_ms) < 0) {
            return;
        }
        radio_loop_noise_floor_sample(loop, ops);
        if (loop->noise_floor_samples >= NOISE_FLOOR_SAMPLES ||
            (int32_t)(now_ms - loop->noise_floor_calib_deadline_ms) >= 0) {
            radio_loop_noise_floor_end_calib(loop, now_ms, 1);
        }
        return;
    }
    if (loop->tx_in_flight || loop->tx_count > 0 ||
        radio_loop_rx_activity(ops, loop->radio, irq)) {
        return;
    }
    if (!ops->rx_active(loop->radio)) {
        loop->noise_floor_rx_seen = 0;
        return;
    }
    if (!loop->noise_floor_rx_seen) {
        loop->noise_floor_rx_seen = 1;
        loop->noise_floor_settle_until_ms = now_ms + NOISE_FLOOR_SETTLE_MS;
    }
    uint32_t rx_us = 0, sleep_us = 0;
    int rxps = ops->get_rx_duty_cycle &&
               ops->get_rx_duty_cycle(loop->radio, &rx_us, &sleep_us);
    if (rxps) {
        if (loop->noise_floor_samples > 0) {
            loop->noise_floor_samples = 0;
            loop->noise_floor_sum = 0;
            loop->noise_floor_next_ms = now_ms + NOISE_FLOOR_INTERVAL_MS;
            return;
        }
        if ((int32_t)(now_ms - loop->noise_floor_next_ms) < 0) {
            return;
        }
        if (!ops->set_rx_duty_cycle ||
            ops->set_rx_duty_cycle(loop->radio, 0, 0) != MCMPY_RADIO_OK) {
            return;
        }
        loop->noise_floor_saved_rx_us = rx_us;
        loop->noise_floor_saved_sleep_us = sleep_us;
        loop->noise_floor_calibrating = 1;
        loop->noise_floor_settle_until_ms = now_ms + NOISE_FLOOR_SETTLE_MS;
        loop->noise_floor_calib_deadline_ms = now_ms + NOISE_FLOOR_WINDOW_MS;
        loop->noise_floor_samples = 0;
        loop->noise_floor_sum = 0;
        return;
    }
    if (loop->noise_floor_samples == 0 &&
        (int32_t)(now_ms - loop->noise_floor_next_ms) < 0) {
        return;
    }
    if (loop->noise_floor_samples == 0) {
        loop->noise_floor_window_end_ms = now_ms + NOISE_FLOOR_WINDOW_MS;
    }
    if ((int32_t)(now_ms - loop->noise_floor_settle_until_ms) < 0) {
        return;
    }
    radio_loop_noise_floor_sample(loop, ops);
    if (loop->noise_floor_samples >= NOISE_FLOOR_SAMPLES ||
        (int32_t)(now_ms - loop->noise_floor_window_end_ms) >= 0) {
        radio_loop_noise_floor_publish(loop);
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
    int was_tx = loop->tx_in_flight;
    int tx_failed = 0;
    if (was_tx) {
        if (irq == MCMPY_IRQ_TX_DONE) {
            loop->tx_in_flight = 0;
            loop->tx_retried = 0;
            loop->tx_inflight_len = 0;
        } else if (irq != 0) {
            /* Anything other than an exact, valid TX_DONE (including a chip
             * timeout or mixed IRQ bits) does not complete the frame. */
            tx_failed = 1;
            loop->tx_in_flight = 0;
        }
    }
    if (loop->tx_in_flight && loop->tx_timeout_ms &&
        (uint32_t)(now_ms - loop->tx_started_ms) >= loop->tx_timeout_ms) {
        tx_failed = 1;
        loop->tx_in_flight = 0;
    }
    if (tx_failed) {
        int requeued = 0;
        if (!loop->tx_retried && loop->tx_inflight_len > 0) {
            if (loop->tx_count >= loop->tx_cap &&
                loop->tx_cap < MCMPY_RADIO_LOOP_TX_QUEUE_MAX) {
                (void)radio_loop_tx_reserve(loop, (uint16_t)(loop->tx_count + 1));
            }
            if (loop->tx_count < loop->tx_cap && loop->tx_entries && loop->tx_cap > 0) {
                if (loop->tx_count == loop->tx_cap) {
                    loop->tx_count--;
                    loop->tx_dropped++;
                }
                if (loop->tx_count > 0) {
                    memmove(&loop->tx_entries[1], &loop->tx_entries[0],
                            (size_t)loop->tx_count * sizeof(*loop->tx_entries));
                }
                mcmpy_radio_loop_tx_entry_t *entry = &loop->tx_entries[0];
                memcpy(entry->frame, loop->tx_inflight_frame, loop->tx_inflight_len);
                entry->len = loop->tx_inflight_len;
                entry->priority = loop->tx_inflight_priority;
                entry->cad = loop->tx_inflight_cad;
                entry->retries = 1;
                entry->airtime_ms = loop->tx_inflight_airtime_ms;
                entry->source = loop->tx_inflight_source;
                loop->tx_count++;
                requeued = 1;
            }
        }
        if (!requeued) {
            loop->tx_dropped++;
        }
        loop->tx_retried = 0;
        loop->tx_inflight_len = 0;
    }

    if (!was_tx && irq) {
        if (irq & (MCMPY_IRQ_RX_DONE | MCMPY_IRQ_TIMEOUT | MCMPY_IRQ_CRC_ERR |
                   MCMPY_IRQ_HEADER_ERR)) {
            if ((irq & MCMPY_IRQ_RX_DONE) &&
                !(irq & (MCMPY_IRQ_CRC_ERR | MCMPY_IRQ_HEADER_ERR))) {
                uint8_t buf[MCMPY_SX1262_MAX_PACKET];
                size_t len = 0;
                int16_t snr_q4 = 0;
                int16_t rssi = 0;
                if (ops->read_rx(radio, buf, sizeof(buf), &len, &snr_q4, &rssi) ==
                    MCMPY_RADIO_OK) {
                    loop->rx_frames++;
                    loop->last_rx_snr_q4 = snr_q4;
                    loop->last_rx_rssi = rssi;
                    for (uint16_t i = 0; i < loop->kernel_count; i++) {
                        if (loop->kernels[i]) {
                            mcmpy_kernel_rx_frame(loop->kernels[i], now_ms, buf, len,
                                                  snr_q4, rssi);
                        }
                    }
                }
            }
        }
    }

    /* CAD scan completion: a busy verdict goes back to RX at once (the
     * modem must not sit deaf in standby between LBT probes) and defers
     * TX by the retry delay; a clear verdict falls through to TX below.
     * Only a clean CAD_DONE(+DETECTED) result counts; a scan with no
     * completion inside the timeout counts as clear. */
    int cad_cleared = 0;
    if (loop->cad_in_flight) {
        if ((irq & MCMPY_IRQ_CAD_DONE) &&
            !(irq & (uint16_t)~(MCMPY_IRQ_CAD_DONE | MCMPY_IRQ_CAD_DETECTED))) {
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
            if (loop->tx_entries[i].priority < loop->tx_entries[idx].priority) {
                idx = i;
            }
        }
        uint16_t len = loop->tx_entries[idx].len;
        uint8_t suppress = 0;
        int unicast = 0;
        for (uint16_t i = 0; i < loop->kernel_count; i++) {
            if (!loop->kernels[i] || loop->kernels[i] == loop->tx_entries[idx].source) {
                continue;
            }
            if (radio_loop_frame_matches(loop->kernels[i], loop->tx_entries[idx].frame, len)) {
                unicast = 1;
                break;
            }
        }
        suppress = (uint8_t)unicast;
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
            if (!expired && loop->tx_entries[idx].cad && ops->start_cad) {
                if (ops->start_cad(radio) == MCMPY_RADIO_OK) {
                    loop->cad_in_flight = 1;
                    loop->cad_started_ms = now_ms;
                    break; /* verdict arrives via IRQ in a later poll */
                }
                /* CAD failure: transmit anyway (OpenHop host behavior). */
            }
        }
        uint8_t frame_copy[MCMPY_MAX_FRAME];
        memcpy(frame_copy, loop->tx_entries[idx].frame, len);
        mcmpy_kernel_t *source = loop->tx_entries[idx].source;
        uint8_t retries = loop->tx_entries[idx].retries;
        uint8_t entry_cad = loop->tx_entries[idx].cad;
        uint8_t entry_priority = loop->tx_entries[idx].priority;
        uint32_t entry_airtime_ms = loop->tx_entries[idx].airtime_ms;
        if (idx + 1 < loop->tx_count) {
            memmove(&loop->tx_entries[idx], &loop->tx_entries[idx + 1],
                    (size_t)(loop->tx_count - idx - 1) * sizeof(*loop->tx_entries));
        }
        loop->tx_count--;
        /* Local loopback: co-located kernels cannot hear this radio's own
         * transmissions, so deliver copies like over-air RX first. A retried
         * frame was already copied when it was first queued. */
        if (!retries) {
            for (uint16_t i = 0; i < loop->kernel_count; i++) {
                mcmpy_kernel_t *target = loop->kernels[i];
                if (!target || target == source) {
                    continue;
                }
                if (unicast && !radio_loop_frame_matches(target, frame_copy, len)) {
                    continue;
                }
                mcmpy_kernel_rx_frame(target, now_ms, frame_copy, len, loop->last_rx_snr_q4,
                                      loop->last_rx_rssi);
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
            memcpy(loop->tx_inflight_frame, frame_copy, len);
            loop->tx_inflight_len = len;
            loop->tx_inflight_priority = entry_priority;
            loop->tx_inflight_cad = entry_cad;
            loop->tx_inflight_airtime_ms = entry_airtime_ms;
            loop->tx_inflight_source = source;
            loop->tx_started_ms = now_ms;
            loop->tx_timeout_ms = 2u * entry_airtime_ms + 600u;
            loop->tx_retried = retries;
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
