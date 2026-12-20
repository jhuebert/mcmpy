/*
 * mcmpy radio loop: connects a radio driver (SX1262/LR1110) to the C kernel.
 *
 * Main loop pattern:
 *   mcmpy_kernel_tick(kernel, now_ms);
 *   mcmpy_radio_loop_poll(loop, now_ms);
 */
#ifndef MCMPY_RADIO_LOOP_H
#define MCMPY_RADIO_LOOP_H

#include "mcmpy.h"
#include "mcmpy_radio.h"

#ifdef __cplusplus
extern "C" {
#endif

#define MCMPY_RADIO_LOOP_TX_QUEUE 4
#define MCMPY_RADIO_LOOP_MAX_KERNELS 8

typedef struct {
    const mcmpy_radio_ops_t *ops;
    void *radio;
    mcmpy_kernel_t *kernel; /* first kernel (compatibility) */
    mcmpy_kernel_t *kernels[MCMPY_RADIO_LOOP_MAX_KERNELS];
    uint8_t kernel_count;
    uint8_t tx_frames[MCMPY_RADIO_LOOP_TX_QUEUE][MCMPY_MAX_FRAME];
    uint16_t tx_lens[MCMPY_RADIO_LOOP_TX_QUEUE];
    uint8_t tx_head;
    uint8_t tx_tail;
    uint8_t tx_count;
    uint8_t tx_in_flight;
    uint32_t tx_dropped;
    uint32_t rx_frames;
} mcmpy_radio_loop_t;

/* Wire the kernel's TX callback to the loop and ensure RX is active. */
int mcmpy_radio_loop_init(mcmpy_radio_loop_t *loop, const mcmpy_radio_ops_t *ops,
                          void *radio, mcmpy_kernel_t *kernel);
/* Add another logical-node kernel to the shared radio fan-out/TX queue. */
int mcmpy_radio_loop_add_kernel(mcmpy_radio_loop_t *loop, mcmpy_kernel_t *kernel);

/* Service radio IRQs, deliver RX frames to the kernel, start queued TX and
 * return to continuous RX when idle. Call after mcmpy_kernel_tick(). */
void mcmpy_radio_loop_poll(mcmpy_radio_loop_t *loop, uint32_t now_ms);

#ifdef __cplusplus
}
#endif

#endif /* MCMPY_RADIO_LOOP_H */
