#include "mcmpy_radio_loop.h"

#include <string.h>

static void radio_loop_tx_cb(void *ctx, const uint8_t *frame, size_t len, uint32_t airtime_ms,
                             uint8_t priority) {
    (void)airtime_ms;
    mcmpy_radio_loop_t *loop = (mcmpy_radio_loop_t *)ctx;
    if (!loop || !frame || len == 0 || len > MCMPY_MAX_FRAME) {
        return;
    }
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
    mcmpy_kernel_set_tx_cb(kernel, radio_loop_tx_cb, loop);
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
    loop->kernels[loop->kernel_count++] = kernel;
    mcmpy_kernel_set_tx_cb(kernel, radio_loop_tx_cb, loop);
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

    if (!loop->tx_in_flight && loop->tx_count > 0) {
        /* Highest priority first (lowest numeric priority wins), FIFO on ties. */
        uint8_t idx = 0;
        for (uint8_t i = 1; i < loop->tx_count; i++) {
            if (loop->tx_prios[i] < loop->tx_prios[idx]) {
                idx = i;
            }
        }
        uint16_t len = loop->tx_lens[idx];
        int rc = ops->start_tx(radio, loop->tx_frames[idx], len);
        for (uint8_t i = idx; i + 1 < loop->tx_count; i++) {
            memcpy(loop->tx_frames[i], loop->tx_frames[i + 1], sizeof(loop->tx_frames[i]));
            loop->tx_lens[i] = loop->tx_lens[i + 1];
            loop->tx_prios[i] = loop->tx_prios[i + 1];
        }
        loop->tx_count--;
        if (rc == MCMPY_RADIO_OK) {
            loop->tx_in_flight = 1;
        } else {
            loop->tx_dropped++;
        }
        return;
    }
    if (!loop->tx_in_flight && !ops->rx_active(radio)) {
        ops->resume_rx(radio);
    }
}
