#include "mcmpy_radio_loop.h"

#include <string.h>

/* --- automatic presets ---------------------------------------------------- */

static int radio_key_equal(const mcmpy_radio_params_t *a, const mcmpy_radio_params_t *b) {
    return a->freq_khz == b->freq_khz && a->bw_hz == b->bw_hz && a->sf == b->sf;
}

static void preset_from_kernel(mcmpy_radio_preset_t *p, const mcmpy_radio_params_t *r) {
    p->freq_khz = r->freq_khz;
    p->bw_hz = r->bw_hz;
    p->sf = r->sf;
    p->cr = r->cr;
    p->max_preamble = r->preamble_len;
}

static int preset_key_equal(const mcmpy_radio_preset_t *a, const mcmpy_radio_preset_t *b) {
    return a->freq_khz == b->freq_khz && a->bw_hz == b->bw_hz && a->sf == b->sf;
}

static int preset_same_rx(const mcmpy_radio_preset_t *a, const mcmpy_radio_preset_t *b) {
    return preset_key_equal(a, b) && a->cr == b->cr && a->max_preamble == b->max_preamble;
}

static int radio_loop_preset_index(const mcmpy_radio_loop_t *loop, uint32_t freq_khz, uint32_t bw_hz,
                                   uint8_t sf) {
    for (uint8_t i = 0; i < loop->preset_count; i++) {
        const mcmpy_radio_preset_t *p = &loop->presets[i];
        if (p->freq_khz == freq_khz && p->bw_hz == bw_hz && p->sf == sf) {
            return i;
        }
    }
    return -1;
}

static void radio_loop_rebuild_presets(mcmpy_radio_loop_t *loop) {
    loop->preset_count = 0;
    loop->preset_overflow = 0;
    for (uint8_t i = 0; i < loop->kernel_count; i++) {
        if (!loop->kernels[i]) {
            memset(&loop->kernel_radio[i], 0, sizeof(loop->kernel_radio[i]));
            continue;
        }
        mcmpy_kernel_get_radio(loop->kernels[i], &loop->kernel_radio[i]);
        int idx = radio_loop_preset_index(loop, loop->kernel_radio[i].freq_khz, loop->kernel_radio[i].bw_hz,
                                          loop->kernel_radio[i].sf);
        if (idx < 0) {
            if (loop->preset_count >= MCMPY_RADIO_LOOP_MAX_PRESETS) {
                loop->preset_overflow = 1;
                continue;
            }
            idx = loop->preset_count++;
            preset_from_kernel(&loop->presets[idx], &loop->kernel_radio[i]);
        }
        mcmpy_radio_preset_t *p = &loop->presets[idx];
        if (loop->kernel_radio[i].preamble_len > p->max_preamble) {
            p->max_preamble = loop->kernel_radio[i].preamble_len;
        }
    }
}

static int radio_loop_kernel_matches(const mcmpy_kernel_t *k, const mcmpy_radio_params_t *source) {
    if (!k || !source) {
        return 0;
    }
    mcmpy_radio_params_t r;
    mcmpy_kernel_get_radio(k, &r);
    return radio_key_equal(&r, source);
}

static int radio_loop_kernel_on_active(const mcmpy_radio_loop_t *loop, uint8_t idx,
                                       const mcmpy_radio_preset_t *active) {
    if (idx >= loop->kernel_count || !loop->kernels[idx] || !active) {
        return 0;
    }
    const mcmpy_radio_params_t *r = &loop->kernel_radio[idx];
    return r->freq_khz == active->freq_khz && r->bw_hz == active->bw_hz && r->sf == active->sf;
}

/* --- TX queue and local loopback ----------------------------------------- */

/* Decide local loopback delivery for a queued TX frame. Every frame is
 * copied to the other attached kernels on the sender's preset (they cannot
 * hear the shared radio transmit, so this mirrors over-air reception).
 * Kernels on a different preset never receive a local copy. Radio TX is
 * suppressed only when the frame is positively addressed to a co-located
 * kernel on that preset: a direct packet whose first path hash matches that
 * kernel, or a zero-hop direct datagram whose destination prefix byte
 * matches it. */
static void radio_loop_tx_targets(const mcmpy_radio_loop_t *loop, uint8_t source_idx,
                                  const mcmpy_radio_params_t *source, const uint8_t *frame, size_t len,
                                  uint8_t *mask_out, uint8_t *suppress_out) {
    uint8_t all = 0;
    for (uint8_t i = 0; i < loop->kernel_count; i++) {
        if (i != source_idx && loop->kernels[i] && radio_loop_kernel_matches(loop->kernels[i], source)) {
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
            if (i == source_idx || !loop->kernels[i] ||
                !radio_loop_kernel_matches(loop->kernels[i], source)) {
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
        if (i == source_idx || !loop->kernels[i] ||
            !radio_loop_kernel_matches(loop->kernels[i], source)) {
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
    if (tctx->index >= loop->kernel_count || !loop->kernels[tctx->index]) {
        return;
    }
    mcmpy_radio_params_t source;
    mcmpy_kernel_get_radio(loop->kernels[tctx->index], &source);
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
    loop->tx_params[idx] = source;
    loop->tx_cad[idx] = mcmpy_kernel_cad_enabled(loop->kernels[tctx->index]);
    radio_loop_tx_targets(loop, tctx->index, &source, frame, len, &loop->tx_targets[idx],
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
    radio_loop_rebuild_presets(loop);
    if (loop->preset_count > 0) {
        loop->active_valid = 1;
        loop->active_preset = loop->presets[0];
        loop->active_mode = 0;
    }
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

/* --- noise floor and CAD helpers ----------------------------------------- */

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

void mcmpy_radio_loop_status(const mcmpy_radio_loop_t *loop, mcmpy_radio_loop_status_t *out) {
    if (!out) {
        return;
    }
    memset(out, 0, sizeof(*out));
    if (!loop) {
        return;
    }
    out->preset_count = loop->preset_count;
    out->active_preset = 0xFF;
    out->time_sharing = loop->preset_count > 1 ? 1 : 0;
    out->lossy = loop->lossy;
    out->overflow = loop->preset_overflow;
    out->visit_ms = loop->visit_ms;
    out->retune_count = loop->retune_count;
    out->retune_failures = loop->retune_failures;
    if (loop->active_valid) {
        int idx = radio_loop_preset_index(loop, loop->active_preset.freq_khz, loop->active_preset.bw_hz,
                                          loop->active_preset.sf);
        out->active_preset = idx >= 0 ? (uint8_t)idx : 0xFF;
        out->active_freq_khz = loop->active_preset.freq_khz;
        out->active_bw_hz = loop->active_preset.bw_hz;
        out->active_sf = loop->active_preset.sf;
        out->active_cr = loop->active_preset.cr;
        out->active_preamble = loop->active_preset.max_preamble;
    }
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

/* --- tuning and RX scheduler --------------------------------------------- */

static int radio_loop_hw_matches(const mcmpy_radio_loop_t *loop, const mcmpy_radio_preset_t *p) {
    return loop->hw_valid && loop->hw.freq_khz == p->freq_khz && loop->hw.bw_hz == p->bw_hz &&
           loop->hw.sf == p->sf && loop->hw.cr == p->cr && loop->hw.preamble_len == p->max_preamble;
}

static int radio_loop_retune(mcmpy_radio_loop_t *loop, const mcmpy_radio_preset_t *p) {
    const mcmpy_radio_ops_t *ops = loop->ops;
    int rc = MCMPY_RADIO_ERR_STATE;
    loop->hw_valid = 0;
    if (ops->retune) {
        rc = ops->retune(loop->radio, p->freq_khz * 1000u, p->bw_hz, p->sf, p->cr, p->max_preamble);
    }
    if (rc == MCMPY_RADIO_OK) {
        loop->hw.freq_khz = p->freq_khz;
        loop->hw.bw_hz = p->bw_hz;
        loop->hw.sf = p->sf;
        loop->hw.cr = p->cr;
        loop->hw.preamble_len = p->max_preamble;
        loop->hw.valid = 1;
        loop->hw_valid = 1;
        loop->retune_count++;
        return 0;
    }
    loop->retune_failures++;
    return -1;
}

static int radio_loop_apply_rx(mcmpy_radio_loop_t *loop, const mcmpy_radio_preset_t *p, uint8_t mode) {
    const mcmpy_radio_ops_t *ops = loop->ops;
    if (!radio_loop_hw_matches(loop, p)) {
        if (radio_loop_retune(loop, p) != 0) {
            return -1;
        }
    }
    int rc;
    if (mode == 2 && ops->rx_continuous) {
        rc = ops->rx_continuous(loop->radio);
    } else {
        rc = ops->resume_rx(loop->radio);
    }
    return rc == MCMPY_RADIO_OK ? 0 : -1;
}

static uint32_t radio_loop_visit_ms(mcmpy_radio_loop_t *loop) {
    if (loop->preset_count < 2) {
        loop->lossy = 0;
        return 0;
    }
    uint64_t min_half = UINT64_MAX;
    uint64_t max_capture = 0;
    uint64_t min_upper = UINT64_MAX;
    uint64_t retune_us = (uint64_t)MCMPY_RADIO_LOOP_RETUNE_MS * 1000ULL;
    for (uint8_t i = 0; i < loop->preset_count; i++) {
        const mcmpy_radio_preset_t *p = &loop->presets[i];
        uint64_t sym_us = ((uint64_t)1u << p->sf) * 1000000ULL / p->bw_hz;
        if (sym_us < 1) {
            sym_us = 1;
        }
        uint64_t pre_us = sym_us * p->max_preamble;
        uint64_t half = pre_us / 2;
        if (half < min_half) {
            min_half = half;
        }
        uint64_t capture_symbols = p->sf <= 6 ? 12u : 8u;
        uint64_t capture_us = capture_symbols * sym_us;
        if (capture_us > max_capture) {
            max_capture = capture_us;
        }
        /* A preamble arriving just after leaving this preset must still
         * leave a capture window when the visit returns. */
        uint64_t upper = pre_us > (2u * retune_us + capture_us)
                             ? pre_us - 2u * retune_us - capture_us
                             : 0;
        if (upper < min_upper) {
            min_upper = upper;
        }
    }
    uint64_t visit_us;
    if (max_capture <= min_upper) {
        visit_us = min_half;
        if (visit_us < max_capture) {
            visit_us = max_capture;
        }
        if (visit_us > min_upper) {
            visit_us = min_upper;
        }
        loop->lossy = 0;
    } else {
        visit_us = max_capture;
        loop->lossy = 1;
    }
    uint64_t min_visit_us = (uint64_t)MCMPY_RADIO_LOOP_MIN_VISIT_MS * 1000ULL;
    if (visit_us < min_visit_us) {
        visit_us = min_visit_us;
    }
    uint32_t ms = (uint32_t)((visit_us + 999ULL) / 1000ULL);
    return ms < MCMPY_RADIO_LOOP_MIN_VISIT_MS ? MCMPY_RADIO_LOOP_MIN_VISIT_MS : ms;
}

static void radio_loop_set_active(mcmpy_radio_loop_t *loop, const mcmpy_radio_preset_t *p, uint32_t now_ms) {
    loop->active_valid = 1;
    loop->active_preset = *p;
    loop->active_mode = 0;
    loop->visit_start_ms = now_ms;
    loop->visit_end_ms = loop->preset_count > 1 ? now_ms + loop->visit_ms : 0;
}

static void radio_loop_service_rx(mcmpy_radio_loop_t *loop, uint32_t now_ms) {
    const mcmpy_radio_ops_t *ops = loop->ops;
    if (loop->preset_count == 0) {
        loop->active_valid = 0;
        loop->active_mode = 0;
        loop->visit_ms = 0;
        loop->lossy = 0;
        return;
    }
    loop->visit_ms = radio_loop_visit_ms(loop);

    /* Do not retune away from a reception in progress; finish the packet
     * first, at the cost of extending the current preset's visit. */
    if (ops->rx_active(loop->radio) && ops->is_receiving && ops->is_receiving(loop->radio)) {
        return;
    }

    if (loop->preset_count == 1) {
        const mcmpy_radio_preset_t *p = &loop->presets[0];
        int changed = !loop->active_valid || !preset_same_rx(&loop->active_preset, p);
        int mode_changed = loop->active_mode != 1;
        if (!changed && !mode_changed && radio_loop_hw_matches(loop, p) && ops->rx_active(loop->radio)) {
            return;
        }
        if (changed) {
            radio_loop_set_active(loop, p, now_ms);
        }
        if (radio_loop_apply_rx(loop, p, 1) == 0) {
            loop->active_mode = 1;
        }
        return;
    }

    /* Two presets: equal visits split between them. */
    int idx = loop->active_valid
                  ? radio_loop_preset_index(loop, loop->active_preset.freq_khz,
                                            loop->active_preset.bw_hz, loop->active_preset.sf)
                  : -1;
    if (idx < 0) {
        radio_loop_set_active(loop, &loop->presets[0], now_ms);
        if (radio_loop_apply_rx(loop, &loop->presets[0], 2) == 0) {
            loop->active_mode = 2;
        }
        return;
    }
    const mcmpy_radio_preset_t *cur = &loop->presets[idx];
    if (!preset_same_rx(&loop->active_preset, cur)) {
        radio_loop_set_active(loop, cur, now_ms);
        if (radio_loop_apply_rx(loop, cur, 2) == 0) {
            loop->active_mode = 2;
        }
        return;
    }
    if (!radio_loop_hw_matches(loop, cur) || !ops->rx_active(loop->radio) || loop->active_mode != 2) {
        int initial = loop->active_mode != 2 || loop->visit_end_ms == 0;
        if (radio_loop_apply_rx(loop, cur, 2) == 0) {
            loop->active_mode = 2;
            if (initial) {
                loop->visit_start_ms = now_ms;
                loop->visit_end_ms = now_ms + loop->visit_ms;
            }
        }
        return;
    }
    if ((int32_t)(now_ms - loop->visit_end_ms) < 0) {
        return;
    }
    const mcmpy_radio_preset_t *next = &loop->presets[idx == 0 ? 1 : 0];
    if (radio_loop_retune(loop, next) != 0) {
        loop->visit_end_ms = now_ms + loop->visit_ms;
        return;
    }
    if (radio_loop_apply_rx(loop, next, 2) == 0) {
        loop->active_mode = 2;
    }
    radio_loop_set_active(loop, next, now_ms);
    /* radio_loop_set_active cleared mode; apply_rx already started RX. */
    if (ops->rx_active(loop->radio)) {
        loop->active_mode = 2;
    }
}

static int radio_loop_tx_tuning(mcmpy_radio_loop_t *loop, const mcmpy_radio_params_t *params) {
    mcmpy_radio_preset_t p;
    p.freq_khz = params->freq_khz;
    p.bw_hz = params->bw_hz;
    p.sf = params->sf;
    p.cr = params->cr;
    p.max_preamble = params->preamble_len;
    if (radio_loop_hw_matches(loop, &p)) {
        return 0;
    }
    return radio_loop_retune(loop, &p);
}

void mcmpy_radio_loop_poll(mcmpy_radio_loop_t *loop, uint32_t now_ms) {
    if (!radio_ready(loop)) {
        return;
    }
    const mcmpy_radio_ops_t *ops = loop->ops;
    void *radio = loop->radio;
    radio_loop_rebuild_presets(loop);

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
                        if (loop->kernels[i] &&
                            radio_loop_kernel_on_active(loop, i,
                                                        loop->active_valid ? &loop->active_preset : NULL)) {
                            mcmpy_kernel_rx_frame(loop->kernels[i], now_ms, buf, len, snr_q4, rssi);
                        }
                    }
                }
            }
        }
    }

    /* CAD scan completion: a busy verdict goes back through the RX
     * scheduler (which restores the current visit or resumes single-preset
     * RX) and defers TX by the retry delay; a clear verdict falls through
     * to TX below. A scan with no completion in the timeout counts clear. */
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
        if (loop->cad_in_flight) {
            break;
        }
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
        mcmpy_radio_params_t frame_params = loop->tx_params[idx];
        if (!suppress && !cad_cleared) {
            int expired = cad_busy_expired(loop, now_ms);
            if (!expired && (int32_t)(now_ms - loop->cad_next_ms) < 0) {
                break; /* retry delay running; scheduler keeps visits alive */
            }
            /* Passive guard first (OpenHop modem, upstream isReceiving):
             * a reception in progress is busy without touching the radio,
             * since standby for CAD/TX would abort the frame. */
            if (!expired && ops->rx_active(radio) && ops->is_receiving &&
                ops->is_receiving(radio)) {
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
                if (radio_loop_tx_tuning(loop, &frame_params) != 0) {
                    loop->tx_dropped++;
                    /* Drop the frame that cannot reach its tuning. */
                    for (uint8_t i = idx; i + 1 < loop->tx_count; i++) {
                        memcpy(loop->tx_frames[i], loop->tx_frames[i + 1], sizeof(loop->tx_frames[i]));
                        loop->tx_lens[i] = loop->tx_lens[i + 1];
                        loop->tx_prios[i] = loop->tx_prios[i + 1];
                        loop->tx_targets[i] = loop->tx_targets[i + 1];
                        loop->tx_suppress[i] = loop->tx_suppress[i + 1];
                        loop->tx_cad[i] = loop->tx_cad[i + 1];
                        loop->tx_params[i] = loop->tx_params[i + 1];
                    }
                    loop->tx_count--;
                    continue;
                }
                if (ops->start_cad(radio) == MCMPY_RADIO_OK) {
                    loop->cad_in_flight = 1;
                    loop->cad_started_ms = now_ms;
                    break; /* verdict arrives via IRQ in a later poll */
                }
                /* CAD failure: transmit anyway (OpenHop host behavior). */
            }
        }
        if (!suppress) {
            if (radio_loop_tx_tuning(loop, &frame_params) != 0) {
                loop->tx_dropped++;
                for (uint8_t i = idx; i + 1 < loop->tx_count; i++) {
                    memcpy(loop->tx_frames[i], loop->tx_frames[i + 1], sizeof(loop->tx_frames[i]));
                    loop->tx_lens[i] = loop->tx_lens[i + 1];
                    loop->tx_prios[i] = loop->tx_prios[i + 1];
                    loop->tx_targets[i] = loop->tx_targets[i + 1];
                    loop->tx_suppress[i] = loop->tx_suppress[i + 1];
                    loop->tx_cad[i] = loop->tx_cad[i + 1];
                    loop->tx_params[i] = loop->tx_params[i + 1];
                }
                loop->tx_count--;
                continue;
            }
            if (ops->set_tx_power) {
                ops->set_tx_power(radio, frame_params.tx_power_dbm);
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
            loop->tx_params[i] = loop->tx_params[i + 1];
        }
        loop->tx_count--;
        /* Local loopback: co-located kernels on the sender's preset cannot
         * hear the shared radio's own transmissions, so deliver copies like
         * over-air RX first. */
        for (uint8_t i = 0; i < loop->kernel_count; i++) {
            if ((targets & (uint8_t)(1u << i)) && loop->kernels[i] &&
                radio_loop_kernel_matches(loop->kernels[i], &frame_params)) {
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
    if (loop->tx_count == 0 && !loop->cad_in_flight) {
        loop->cad_busy_since_ms = 0;
        loop->cad_next_ms = 0;
    }
    if (!loop->tx_in_flight && !loop->cad_in_flight) {
        radio_loop_service_rx(loop, now_ms);
    }
}
