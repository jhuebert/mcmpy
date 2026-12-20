#include "mcmpy_radio_loop.h"

#include <string.h>

static void radio_loop_tx_cb(void *ctx, const uint8_t *frame, size_t len, uint32_t airtime_ms) {
    (void)airtime_ms;
    mcmpy_radio_loop_t *loop = (mcmpy_radio_loop_t *)ctx;
    if (!loop || !frame || len == 0 || len > MCMPY_MAX_FRAME) {
        return;
    }
    if (loop->tx_count >= MCMPY_RADIO_LOOP_TX_QUEUE) {
        loop->tx_dropped++;
        return;
    }
    uint8_t idx = loop->tx_tail;
    memcpy(loop->tx_frames[idx], frame, len);
    loop->tx_lens[idx] = (uint16_t)len;
    loop->tx_tail = (uint8_t)((idx + 1) % MCMPY_RADIO_LOOP_TX_QUEUE);
    loop->tx_count++;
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

    if (!loop->tx_in_flight && loop->tx_count > 0) {
        uint8_t idx = loop->tx_head;
        uint16_t len = loop->tx_lens[idx];
        int rc = ops->start_tx(radio, loop->tx_frames[idx], len);
        loop->tx_head = (uint8_t)((idx + 1) % MCMPY_RADIO_LOOP_TX_QUEUE);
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
