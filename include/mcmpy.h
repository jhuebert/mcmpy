/*
 * mcmpy — MeshCore MicroPython kernel
 *
 * Portable C kernel: owns radio-facing packet handling, dedup, forwarding,
 * contacts, channels, key/value storage, timers and the event queue that
 * feeds MicroPython apps. No Arduino, no dynamic allocation in hot paths.
 */
#ifndef MCMPY_H
#define MCMPY_H

#include <stddef.h>
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

#define MCMPY_VERSION "0.4.0"
#define MCMPY_API_VERSION 1

/* Wire / memory limits (MeshCore compatible sizes). */
#define MCMPY_MAX_FRAME 256
#define MCMPY_MAX_PAYLOAD 184
#define MCMPY_MAX_PATH 64
#define MCMPY_MAX_HASH 8
#define MCMPY_PUBKEY_SIZE 32
#define MCMPY_NAME_SIZE 32
#define MCMPY_MAX_CONTACTS 32
#define MCMPY_MAX_CHANNELS 8
#define MCMPY_MAX_PSK 32
#define MCMPY_MAX_KV 48
#define MCMPY_KV_KEY_SIZE 24
#define MCMPY_KV_VALUE_SIZE 128
#define MCMPY_MAX_EVENTS 32
#define MCMPY_MAX_OUTBOUND 16
#define MCMPY_MAX_TIMERS 32
#define MCMPY_DEDUP_SLOTS 160
#define MCMPY_MAX_POLICIES 16
#define MCMPY_POLICY_PREFIX_MAX 8

/* MeshCore wire constants. */
#define MCMPY_ROUTE_TRANSPORT_FLOOD 0x00
#define MCMPY_ROUTE_FLOOD 0x01
#define MCMPY_ROUTE_DIRECT 0x02
#define MCMPY_ROUTE_TRANSPORT_DIRECT 0x03

#define MCMPY_PAYLOAD_REQ 0x00
#define MCMPY_PAYLOAD_RESPONSE 0x01
#define MCMPY_PAYLOAD_TXT_MSG 0x02
#define MCMPY_PAYLOAD_ACK 0x03
#define MCMPY_PAYLOAD_ADVERT 0x04
#define MCMPY_PAYLOAD_GRP_TXT 0x05
#define MCMPY_PAYLOAD_GRP_DATA 0x06
#define MCMPY_PAYLOAD_ANON_REQ 0x07
#define MCMPY_PAYLOAD_PATH 0x08
#define MCMPY_PAYLOAD_TRACE 0x09
#define MCMPY_PAYLOAD_MULTIPART 0x0A
#define MCMPY_PAYLOAD_CONTROL 0x0B
#define MCMPY_PAYLOAD_RAW_CUSTOM 0x0F

#define MCMPY_PH_ROUTE_MASK 0x03
#define MCMPY_PH_TYPE_SHIFT 2
#define MCMPY_PH_TYPE_MASK 0x0F
#define MCMPY_PH_VER_SHIFT 6
#define MCMPY_PH_VER_MASK 0x03

/* Event types. */
#define MCMPY_EVENT_RX 1
#define MCMPY_EVENT_TX 2
#define MCMPY_EVENT_TIMER 3

/* RX event flags. */
#define MCMPY_RX_FLAG_FORWARDED 0x01
#define MCMPY_RX_FLAG_DROPPED_GATE 0x02
#define MCMPY_RX_FLAG_LOCAL 0x04
#define MCMPY_RX_FLAG_DIRECT_FORWARDED 0x08
#define MCMPY_RX_FLAG_DUPLICATE 0x10

/* Declarative C policy rule types. */
#define MCMPY_POLICY_DROP_PREFIX 1
#define MCMPY_POLICY_DROP_TYPE 2
#define MCMPY_POLICY_DROP_CHANNEL 3
#define MCMPY_POLICY_RATE_LIMIT 4
#define MCMPY_POLICY_QUIET_HOURS 5
#define MCMPY_POLICY_BATTERY_GATE 6

typedef struct {
    uint8_t type;
    uint8_t payload_type; /* 0xFF = any */
    uint8_t prefix_len;
    uint8_t prefix[MCMPY_POLICY_PREFIX_MAX];
    uint32_t window_ms;
    uint16_t limit;
    uint16_t start_min; /* quiet hours start, minutes since midnight */
    uint16_t end_min;
    uint16_t min_mv; /* battery gate threshold */
} mcmpy_policy_spec_t;

/* Gate actions. */
#define MCMPY_ACTION_DROP 0
#define MCMPY_ACTION_PASS 1

/* RX status codes. */
#define MCMPY_RX_INVALID -2
#define MCMPY_RX_DUPLICATE -1
#define MCMPY_RX_DROPPED_GATE 0
#define MCMPY_RX_OK 1
#define MCMPY_RX_LOCAL 2
#define MCMPY_RX_QUEUE_FULL -3

typedef struct {
    uint8_t header;
    uint16_t payload_len;
    uint8_t path_len; /* encoded: top 2 bits = hash size - 1, low 6 bits = count */
    uint16_t transport_codes[2];
    uint8_t path[MCMPY_MAX_PATH];
    uint8_t payload[MCMPY_MAX_PAYLOAD];
} mcmpy_packet_t;

typedef struct {
    uint8_t type;
    uint8_t flags;
    uint8_t route;
    uint8_t payload_type;
    int16_t snr_q4; /* SNR in quarter-dB units, same convention as MeshCore */
    int16_t rssi;
    uint16_t raw_len;
    uint32_t timestamp_ms;
    uint32_t detail; /* RX: scheduled delay ms, TX: airtime ms, TIMER: timer id */
    uint8_t raw[MCMPY_MAX_FRAME];
} mcmpy_event_t;

typedef struct {
    uint8_t pubkey[MCMPY_PUBKEY_SIZE];
    char name[MCMPY_NAME_SIZE];
    uint8_t type;
    uint8_t flags;
    uint32_t last_seen;
    /* Routing/location metadata learned from adverts or the companion app. */
    uint8_t out_path[MCMPY_MAX_PATH];
    uint8_t out_path_len; /* 0xFF = unknown, otherwise encoded path_len */
    int32_t lat;          /* microdegrees */
    int32_t lon;          /* microdegrees */
    uint32_t last_advert;
    uint32_t sync_since;  /* room-server post sync timestamp */
    uint32_t lastmod;     /* local modification time (epoch s), for contact sync */
} mcmpy_contact_t;

typedef struct {
    char name[MCMPY_NAME_SIZE];
    uint8_t hash;
} mcmpy_channel_t;

typedef struct {
    uint32_t rx_total;
    uint32_t rx_valid;
    uint32_t rx_dup;
    uint32_t rx_dropped_gate;
    uint32_t rx_forwarded;
    uint32_t rx_direct_forwarded;
    uint32_t rx_local;
    uint32_t tx_total;
    uint32_t tx_bytes;
    uint32_t tx_airtime_ms;
    uint32_t events_dropped;
    uint32_t timers_fired;
    uint32_t gate_calls;
    uint32_t gate_drops;
    uint32_t tx_queue_drops;
    uint32_t tx_flood;
    uint32_t tx_direct;
    uint32_t rx_flood;
    uint32_t rx_airtime_ms;
    uint32_t rx_errors;
    uint32_t tx_queue_len;
} mcmpy_stats_t;

typedef struct mcmpy_kernel mcmpy_kernel_t;

typedef struct {
    uint32_t freq_khz;
    uint32_t bw_hz;
    uint8_t sf;
    uint8_t cr;
    uint16_t preamble_len;
    int8_t tx_power_dbm;
} mcmpy_radio_params_t;

typedef void (*mcmpy_tx_fn)(void *ctx, const uint8_t *frame, size_t len, uint32_t airtime_ms,
                            uint8_t priority);
typedef int (*mcmpy_gate_fn)(void *ctx, const uint8_t *frame, size_t len,
                             int16_t snr_q4, int16_t rssi,
                             uint8_t route, uint8_t payload_type, uint32_t timestamp_ms);

/* Kernel lifecycle. init() lets embedded callers supply storage (e.g. m_malloc). */
size_t mcmpy_kernel_size(void);
mcmpy_kernel_t *mcmpy_kernel_init(void *mem, size_t size);
mcmpy_kernel_t *mcmpy_kernel_create(void);
void mcmpy_kernel_destroy(mcmpy_kernel_t *k);

void mcmpy_kernel_set_identity(mcmpy_kernel_t *k, const uint8_t pubkey[MCMPY_PUBKEY_SIZE], const char *name);
/* Derive and store an Ed25519 keypair from a 32-byte seed (for signing/ECDH). */
void mcmpy_kernel_set_identity_seed(mcmpy_kernel_t *k, const uint8_t seed[32], const char *name);
/* Import a MeshCore 64-byte private key (clamped scalar + prefix) directly. */
int mcmpy_kernel_set_identity_private(mcmpy_kernel_t *k, const uint8_t priv[64], const char *name);
/* Export the MeshCore 64-byte private key. Returns 0 on success. */
int mcmpy_kernel_export_private_key(mcmpy_kernel_t *k, uint8_t out[64]);
void mcmpy_kernel_get_pubkey(mcmpy_kernel_t *k, uint8_t out[MCMPY_PUBKEY_SIZE]);
int mcmpy_kernel_can_sign(mcmpy_kernel_t *k);
/* Ed25519 sign / ECDH with the kernel-held private key. Return 0 on success. */
int mcmpy_kernel_sign(mcmpy_kernel_t *k, const uint8_t *msg, size_t len, uint8_t sig[64]);
int mcmpy_kernel_shared_secret(mcmpy_kernel_t *k, const uint8_t peer_pub[MCMPY_PUBKEY_SIZE],
                               uint8_t out[32]);
void mcmpy_kernel_set_name(mcmpy_kernel_t *k, const char *name);
const char *mcmpy_kernel_get_name(mcmpy_kernel_t *k);
void mcmpy_kernel_set_radio(mcmpy_kernel_t *k, uint32_t freq_khz, uint32_t bw_hz, uint8_t sf, uint8_t cr);
void mcmpy_kernel_set_preamble(mcmpy_kernel_t *k, uint16_t preamble_len);
void mcmpy_kernel_set_tx_power(mcmpy_kernel_t *k, int8_t dbm);
void mcmpy_kernel_get_radio(const mcmpy_kernel_t *k, mcmpy_radio_params_t *out);
void mcmpy_kernel_set_tx_cb(mcmpy_kernel_t *k, mcmpy_tx_fn fn, void *ctx);
void mcmpy_kernel_set_gate_cb(mcmpy_kernel_t *k, mcmpy_gate_fn fn, void *ctx);
/* Forwarding-only gate: called after the RX gate; DROP skips relay but still
 * delivers the packet locally to the messaging/event layer. */
void mcmpy_kernel_set_forward_gate_cb(mcmpy_kernel_t *k, mcmpy_gate_fn fn, void *ctx);
/* Enable/disable relaying for this kernel (e.g. companion nodes do not relay). */
void mcmpy_kernel_set_forwarding(mcmpy_kernel_t *k, uint8_t enabled);
/* Duty-cycle airtime budget: duty = 1/(1+af) over a 1-hour window, like
 * upstream Dispatcher. af=0 means effectively unlimited. */
void mcmpy_kernel_set_airtime_factor(mcmpy_kernel_t *k, float af);
/* Flood forwarding hop limits (upstream isFloodHopLimitExceeded). */
void mcmpy_kernel_set_flood_limits(mcmpy_kernel_t *k, uint8_t flood_max, uint8_t flood_max_unscoped,
                                   uint8_t flood_max_advert);
/* Flood loop detection mode: 0 off, 1 minimal, 2 moderate, 3 strict. */
void mcmpy_kernel_set_loop_detect(mcmpy_kernel_t *k, uint8_t mode);
/* Hardware CAD (channel activity detection) before radio TX for frames
 * originating from this kernel; the shared radio loop reads this back
 * when queueing. Mirrors upstream Mesh `getCADEnabled()` preference. */
void mcmpy_kernel_set_cad_enabled(mcmpy_kernel_t *k, uint8_t enabled);
uint8_t mcmpy_kernel_cad_enabled(const mcmpy_kernel_t *k);
/* C-side event subscription: bit n of rx_type_mask enables RX events for
 * payload type n; tx_enabled controls TX events. Forwarding is unaffected. */
void mcmpy_kernel_set_event_mask(mcmpy_kernel_t *k, uint32_t rx_type_mask, uint8_t tx_enabled);

/* Time is supplied by the caller; no hidden clock in the kernel. */
int mcmpy_kernel_rx_frame(mcmpy_kernel_t *k, uint32_t now_ms, const uint8_t *frame, size_t len,
                          int16_t snr_q4, int16_t rssi);
void mcmpy_kernel_tick(mcmpy_kernel_t *k, uint32_t now_ms);
int mcmpy_kernel_send_raw(mcmpy_kernel_t *k, uint32_t now_ms, const uint8_t *frame, size_t len,
                          uint32_t delay_ms, uint8_t priority);
int mcmpy_kernel_send_packet(mcmpy_kernel_t *k, uint32_t now_ms, uint8_t route, uint8_t payload_type,
                             const uint8_t *payload, size_t payload_len,
                             const uint8_t *path, size_t path_bytes, uint8_t path_hash_size,
                             uint32_t delay_ms);

int mcmpy_kernel_pop_event(mcmpy_kernel_t *k, mcmpy_event_t *out);

uint32_t mcmpy_kernel_timer_add(mcmpy_kernel_t *k, uint32_t now_ms, uint32_t delay_ms, uint32_t period_ms);
void mcmpy_kernel_timer_cancel(mcmpy_kernel_t *k, uint32_t timer_id);

/* Declarative RX policy engine (runs in C before the Python gate callback). */
int mcmpy_kernel_policy_add(mcmpy_kernel_t *k, const mcmpy_policy_spec_t *spec);
void mcmpy_kernel_policy_clear(mcmpy_kernel_t *k);
int mcmpy_kernel_policy_count(mcmpy_kernel_t *k);
void mcmpy_kernel_set_battery_mv(mcmpy_kernel_t *k, uint16_t mv);
void mcmpy_kernel_set_time_of_day(mcmpy_kernel_t *k, uint32_t seconds);

/* Core-owned state. */
int mcmpy_kernel_contact_add(mcmpy_kernel_t *k, const uint8_t pubkey[MCMPY_PUBKEY_SIZE], const char *name,
                             uint8_t type, uint8_t flags, uint32_t now_ms);
int mcmpy_kernel_contact_count(mcmpy_kernel_t *k);
int mcmpy_kernel_contact_get(mcmpy_kernel_t *k, int idx, mcmpy_contact_t *out);
int mcmpy_kernel_contact_find_prefix(mcmpy_kernel_t *k, const uint8_t *prefix, size_t prefix_len,
                                     mcmpy_contact_t *out);
int mcmpy_kernel_contact_remove(mcmpy_kernel_t *k, const uint8_t *prefix, size_t prefix_len);
int mcmpy_kernel_contact_set_meta(mcmpy_kernel_t *k, const uint8_t pubkey[MCMPY_PUBKEY_SIZE],
                                  const uint8_t *out_path, uint8_t out_path_len, int32_t lat, int32_t lon,
                                  uint32_t last_advert);
int mcmpy_kernel_contact_set_sync_since(mcmpy_kernel_t *k, const uint8_t pubkey[MCMPY_PUBKEY_SIZE],
                                        uint32_t sync_since);
int mcmpy_kernel_contact_set_lastmod(mcmpy_kernel_t *k, const uint8_t pubkey[MCMPY_PUBKEY_SIZE],
                                     uint32_t lastmod);

int mcmpy_kernel_channel_add(mcmpy_kernel_t *k, const char *name, uint8_t hash, const uint8_t *psk, size_t psk_len);
int mcmpy_kernel_channel_count(mcmpy_kernel_t *k);
int mcmpy_kernel_channel_get(mcmpy_kernel_t *k, int idx, mcmpy_channel_t *out);
int mcmpy_kernel_channel_find(mcmpy_kernel_t *k, const char *name, mcmpy_channel_t *out);
int mcmpy_kernel_channel_remove(mcmpy_kernel_t *k, const char *name);
/* Index-addressed channel access for companion protocol compatibility. */
int mcmpy_kernel_channel_get_at(mcmpy_kernel_t *k, int idx, char *name, size_t name_cap, uint8_t *hash,
                                uint8_t *psk, size_t psk_cap, uint8_t *psk_len);
int mcmpy_kernel_channel_set_at(mcmpy_kernel_t *k, int idx, const char *name, const uint8_t *psk, size_t psk_len);

int mcmpy_kernel_kv_set(mcmpy_kernel_t *k, const char *key, const uint8_t *val, size_t len);
int mcmpy_kernel_kv_get(mcmpy_kernel_t *k, const char *key, uint8_t *out, size_t cap);
int mcmpy_kernel_kv_del(mcmpy_kernel_t *k, const char *key);
int mcmpy_kernel_kv_count(mcmpy_kernel_t *k);
int mcmpy_kernel_kv_key_at(mcmpy_kernel_t *k, int idx, char *out, size_t cap);

void mcmpy_kernel_stats(mcmpy_kernel_t *k, mcmpy_stats_t *out);
void mcmpy_kernel_reset_stats(mcmpy_kernel_t *k);

/* State snapshots (identity, radio config, contacts, channels, KV).
 * save(NULL, 0) returns the required buffer size. load() validates the whole
 * snapshot before modifying the kernel and returns 0 on success. */
int mcmpy_kernel_save(const mcmpy_kernel_t *k, uint8_t *buf, size_t cap);
int mcmpy_kernel_load(mcmpy_kernel_t *k, const uint8_t *buf, size_t len);

/* Packet helpers (exposed for SDK and tests). */
int mcmpy_packet_parse(const uint8_t *raw, size_t len, mcmpy_packet_t *out);
int mcmpy_packet_write(const mcmpy_packet_t *pkt, uint8_t *out, size_t cap);
int mcmpy_packet_hash(const mcmpy_packet_t *pkt, uint8_t out[MCMPY_MAX_HASH]);
uint8_t mcmpy_packet_route(const mcmpy_packet_t *pkt);
uint8_t mcmpy_packet_payload_type(const mcmpy_packet_t *pkt);
uint8_t mcmpy_packet_path_hash_size(const mcmpy_packet_t *pkt);
uint8_t mcmpy_packet_path_hash_count(const mcmpy_packet_t *pkt);
uint16_t mcmpy_packet_path_bytes(const mcmpy_packet_t *pkt);
int mcmpy_packet_append_path_hash(mcmpy_packet_t *pkt, const uint8_t *hash, uint8_t hash_size);
int mcmpy_packet_consume_path_hash(mcmpy_packet_t *pkt, const uint8_t *hash, uint8_t hash_size);

/* LoRa airtime estimate (ms) for the configured modem parameters. */
uint32_t mcmpy_lora_airtime_ms(uint32_t bw_hz, uint8_t sf, uint8_t cr, uint16_t preamble_len, size_t payload_len);

#ifdef __cplusplus
}
#endif

#endif /* MCMPY_H */
