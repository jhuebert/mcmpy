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

#define MCMPY_RADIO_LOOP_TX_QUEUE 4
#define MCMPY_RADIO_LOOP_MAX_KERNELS 8
#define MCMPY_RADIO_LOOP_MAX_PRESETS 2
#define MCMPY_RADIO_LOOP_RETUNE_MS 5u
#define MCMPY_RADIO_LOOP_MIN_VISIT_MS 10u

typedef struct mcmpy_radio_loop_s mcmpy_radio_loop_t;

typedef struct {
    uint32_t freq_khz;
    uint32_t bw_hz;
    uint8_t sf;
    uint8_t cr;
    uint16_t max_preamble;
} mcmpy_radio_preset_t;

typedef struct {
    uint32_t freq_khz;
    uint32_t bw_hz;
    uint8_t sf;
    uint8_t cr;
    uint16_t preamble_len;
    uint8_t valid;
} mcmpy_radio_hw_t;

typedef struct {
    uint8_t preset_count;
    uint8_t active_preset;
    uint8_t time_sharing;
    uint8_t lossy;
    uint8_t overflow;
    uint32_t visit_ms;
    uint32_t retune_count;
    uint32_t retune_failures;
    uint32_t active_freq_khz;
    uint32_t active_bw_hz;
    uint16_t active_preamble;
    uint8_t active_sf;
    uint8_t active_cr;
} mcmpy_radio_loop_status_t;

typedef struct {
    mcmpy_radio_loop_t *loop;
    mcmpy_kernel_t *kernel;
    uint8_t index;
} mcmpy_radio_loop_tx_ctx_t;

struct mcmpy_radio_loop_s {
    const mcmpy_radio_ops_t *ops;
    void *radio;
    mcmpy_kernel_t *kernel; /* first kernel (compatibility) */
    mcmpy_kernel_t *kernels[MCMPY_RADIO_LOOP_MAX_KERNELS];
    mcmpy_radio_loop_tx_ctx_t tx_ctxs[MCMPY_RADIO_LOOP_MAX_KERNELS];
    uint8_t kernel_count;
    uint8_t tx_frames[MCMPY_RADIO_LOOP_TX_QUEUE][MCMPY_MAX_FRAME];
    uint16_t tx_lens[MCMPY_RADIO_LOOP_TX_QUEUE];
    uint8_t tx_prios[MCMPY_RADIO_LOOP_TX_QUEUE];
    /* Per-frame tuning captured from the sending kernel at queue time. */
    mcmpy_radio_params_t tx_params[MCMPY_RADIO_LOOP_TX_QUEUE];
    /* Local loopback delivery mask (bit i = kernels[i]) and radio-TX
     * suppression flag per queued frame. Co-located kernels cannot hear
     * the shared radio's own transmissions, so queued frames are also
     * delivered directly to the other attached kernels like over-air RX;
     * frames positively addressed to a co-located kernel (direct first
     * hop, or zero-hop direct datagram destination) skip LoRa TX entirely. */
    uint8_t tx_targets[MCMPY_RADIO_LOOP_TX_QUEUE];
    uint8_t tx_suppress[MCMPY_RADIO_LOOP_TX_QUEUE];
    /* Per-frame CAD requirement, latched at queue time from the source
     * kernel's cad_enabled preference (upstream getCADEnabled). */
    uint8_t tx_cad[MCMPY_RADIO_LOOP_TX_QUEUE];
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
    uint32_t rx_frames;
    int16_t last_rx_snr_q4;
    int16_t last_rx_rssi;
    /* Noise floor estimate (dBm), sampled from instantaneous RSSI in
     * RX idle like upstream MeshCore; 0 until the first batch publishes. */
    int16_t noise_floor_dbm;
    int32_t noise_floor_sum;
    uint32_t noise_floor_next_ms;
    uint32_t noise_floor_window_end_ms;
    uint8_t noise_floor_samples;

    /* Derived presets and automatic time-sharing scheduler. */
    mcmpy_radio_params_t kernel_radio[MCMPY_RADIO_LOOP_MAX_KERNELS];
    mcmpy_radio_preset_t presets[MCMPY_RADIO_LOOP_MAX_PRESETS];
    uint8_t preset_count;
    uint8_t preset_overflow;
    uint8_t active_valid;
    mcmpy_radio_preset_t active_preset;
    uint8_t active_mode; /* 0 none, 1 resume_rx (duty), 2 continuous RX */
    uint32_t visit_start_ms;
    uint32_t visit_end_ms;
    uint32_t visit_ms;
    uint8_t lossy;
    uint32_t retune_count;
    uint32_t retune_failures;
    mcmpy_radio_hw_t hw;
    uint8_t hw_valid;
};

/* Wire the kernel's TX callback to the loop and ensure RX is active. */
int mcmpy_radio_loop_init(mcmpy_radio_loop_t *loop, const mcmpy_radio_ops_t *ops,
                          void *radio, mcmpy_kernel_t *kernel);
/* Add another logical-node kernel to the shared radio fan-out/TX queue. */
int mcmpy_radio_loop_add_kernel(mcmpy_radio_loop_t *loop, mcmpy_kernel_t *kernel);

/* Service radio IRQs, deliver RX frames to the kernel, start queued TX and
 * return to continuous RX when idle. Call after mcmpy_kernel_tick(). */
void mcmpy_radio_loop_poll(mcmpy_radio_loop_t *loop, uint32_t now_ms);

/* Latest published noise floor estimate in dBm (0 if none published yet). */
int16_t mcmpy_radio_loop_noise_floor(const mcmpy_radio_loop_t *loop);

/* Number of CAD scans that detected channel activity (upstream
 * getCADBusyCount, surfaced by the `get cad` CLI reply). */
uint32_t mcmpy_radio_loop_cad_busy_count(const mcmpy_radio_loop_t *loop);

/* Automatic preset scheduler diagnostics. */
void mcmpy_radio_loop_status(const mcmpy_radio_loop_t *loop, mcmpy_radio_loop_status_t *out);

#ifdef __cplusplus
}
#endif

#endif /* MCMPY_RADIO_LOOP_H */
