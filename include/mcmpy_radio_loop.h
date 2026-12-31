/*
 * mcmpy radio loop: connects the SX1262 radio driver to the C kernel.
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

#define MCMPY_RADIO_LOOP_TX_QUEUE_INITIAL 4
#define MCMPY_RADIO_LOOP_TX_QUEUE_MAX 16

typedef struct mcmpy_radio_loop_s mcmpy_radio_loop_t;

typedef struct {
    mcmpy_radio_loop_t *loop;
    mcmpy_kernel_t *kernel;
} mcmpy_radio_loop_tx_ctx_t;

typedef struct {
    uint8_t frame[MCMPY_MAX_FRAME];
    uint16_t len;
    uint8_t priority;
    uint8_t cad;
    uint8_t retries;
    uint32_t airtime_ms;
    mcmpy_kernel_t *source;
} mcmpy_radio_loop_tx_entry_t;

struct mcmpy_radio_loop_s {
    const mcmpy_radio_ops_t *ops;
    void *radio;
    mcmpy_kernel_t *kernel; /* first attached kernel (compatibility) */
    mcmpy_kernel_t **kernels;
    mcmpy_radio_loop_tx_ctx_t **tx_ctxs;
    uint16_t kernel_count;
    uint16_t kernel_cap;
    mcmpy_radio_loop_tx_entry_t *tx_entries;
    uint16_t tx_cap;
    uint8_t tx_count;
    uint8_t tx_in_flight;
    /* Non-blocking CAD/LBT state (upstream Dispatcher checkSend):
     * a busy verdict defers TX for CAD_FAIL_RETRY_DELAY_MS, and after
     * CAD_FAIL_MAX_DURATION_MS of continuous busy the frame transmits
     * anyway. cad_in_flight marks an outstanding hardware CAD scan;
     * the radio stays untouched (in RX) between retry probes. */
    uint8_t cad_in_flight;
    uint32_t cad_started_ms;
    uint32_t cad_busy_since_ms; /* 0 = channel not busy */
    uint32_t cad_next_ms;       /* earliest next TX attempt */
    uint32_t cad_busy_count;    /* detected scans, upstream diagnostics */
    uint32_t tx_dropped;
    /* In-flight TX deadline and a single retry of a frame whose completion
     * was never reported (chip timeout, invalid IRQ, or loop deadline). */
    uint32_t tx_started_ms;
    uint32_t tx_timeout_ms;
    uint8_t tx_retried;
    uint8_t tx_inflight_frame[MCMPY_MAX_FRAME];
    uint16_t tx_inflight_len;
    uint8_t tx_inflight_priority;
    uint8_t tx_inflight_cad;
    uint32_t tx_inflight_airtime_ms;
    mcmpy_kernel_t *tx_inflight_source;
    uint32_t rx_frames;
    int16_t last_rx_snr_q4;
    int16_t last_rx_rssi;
    /* Noise floor estimate (dBm), sampled from instantaneous RSSI in
     * RX idle like upstream MeshCore; 0 until the first batch publishes. */
    int16_t noise_floor_dbm;
    int32_t noise_floor_sum;
    uint32_t noise_floor_next_ms;
    uint32_t noise_floor_window_end_ms;
    /* Settle delay after RX (re)entry, and periodic continuous-RX calibration
     * while RXPS is armed so the sampler is not permanently skipped. */
    uint32_t noise_floor_settle_until_ms;
    uint32_t noise_floor_calib_deadline_ms;
    uint32_t noise_floor_saved_rx_us;
    uint32_t noise_floor_saved_sleep_us;
    uint8_t noise_floor_samples;
    uint8_t noise_floor_rx_seen;
    uint8_t noise_floor_calibrating;
};

/* Wire the kernel's TX callback to the loop and ensure RX is active.
 * kernel may be NULL for radio-only use (manager mode); kernels can be
 * attached later with mcmpy_radio_loop_add_kernel(). */
int mcmpy_radio_loop_init(mcmpy_radio_loop_t *loop, const mcmpy_radio_ops_t *ops,
                          void *radio, mcmpy_kernel_t *kernel);
/* Add another logical-node kernel to the shared radio fan-out/TX queue. */
int mcmpy_radio_loop_add_kernel(mcmpy_radio_loop_t *loop, mcmpy_kernel_t *kernel);
/* Remove a kernel from the fan-out/TX queue and detach its TX callback. */
int mcmpy_radio_loop_remove_kernel(mcmpy_radio_loop_t *loop, mcmpy_kernel_t *kernel);
/* Detach all kernels, free loop storage, and reset the loop struct. */
void mcmpy_radio_loop_deinit(mcmpy_radio_loop_t *loop);

/* Service radio IRQs, deliver RX frames to the kernel, start queued TX and
 * return to continuous RX when idle. Call after mcmpy_kernel_tick(). */
void mcmpy_radio_loop_poll(mcmpy_radio_loop_t *loop, uint32_t now_ms);

/* Latest published noise floor estimate in dBm (0 if none published yet). */
int16_t mcmpy_radio_loop_noise_floor(const mcmpy_radio_loop_t *loop);

/* Number of CAD scans that detected channel activity (upstream
 * getCADBusyCount, surfaced by the `get cad` CLI reply). */
uint32_t mcmpy_radio_loop_cad_busy_count(const mcmpy_radio_loop_t *loop);


#ifdef __cplusplus
}
#endif

#endif /* MCMPY_RADIO_LOOP_H */
