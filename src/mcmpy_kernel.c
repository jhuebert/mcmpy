#include "mcmpy.h"

#include <math.h>
#include <string.h>

#include <stdlib.h>

#include "mcmpy_crypto.h"
#include "mcmpy_sha256.h"

#define MCMPY_KERNEL_MAGIC 0x4D434D50u /* "MCMP" */

typedef struct {
    uint8_t used;
    uint32_t due_ms;
    uint32_t queued_ms;
    uint8_t priority;
    uint32_t seq;
    uint16_t len;
    uint8_t frame[MCMPY_MAX_FRAME];
} outbound_t;

typedef struct {
    uint8_t active;
    uint32_t id;
    uint32_t due_ms;
    uint32_t period_ms;
} mcmpy_timer_t;

typedef struct {
    char key[MCMPY_KV_KEY_SIZE];
    uint8_t value[MCMPY_KV_VALUE_SIZE];
    uint16_t len;
} kv_entry_t;

typedef struct {
    char name[MCMPY_NAME_SIZE];
    uint8_t hash;
    uint8_t psk[MCMPY_MAX_PSK];
    uint8_t psk_len;
} channel_entry_t;

typedef struct {
    uint8_t hash[MCMPY_MAX_HASH];
    uint8_t used;
} dedup_slot_t;

#define MCMPY_EVENTS_INITIAL 4
#define MCMPY_OUTBOUND_INITIAL 2
#define MCMPY_DEDUP_INITIAL 16

struct mcmpy_kernel {
    uint32_t magic;

    uint8_t pubkey[MCMPY_PUBKEY_SIZE];
    char name[MCMPY_NAME_SIZE];
    uint8_t seed[32];
    uint8_t ed_priv[MCMPY_CRYPTO_PRIV_SIZE];
    uint8_t has_priv;

    uint32_t freq_khz;
    uint32_t bw_hz;
    uint8_t sf;
    uint8_t cr;
    uint16_t preamble_len;

    mcmpy_tx_fn tx_cb;
    void *tx_ctx;
    mcmpy_gate_fn gate_cb;
    void *gate_ctx;
    mcmpy_gate_fn forward_gate_cb;
    void *forward_gate_ctx;
    uint8_t forwarding_enabled;
    uint32_t rx_event_mask;
    uint8_t tx_events_enabled;
    float airtime_factor;
    uint32_t tx_budget_ms;
    double budget_carry;
    uint32_t budget_last_ms;
    uint8_t budget_init;
    uint8_t flood_max;
    uint8_t flood_max_unscoped;
    uint8_t flood_max_advert;
    uint8_t loop_detect;
    uint8_t cad_enabled;

    mcmpy_stats_t stats;

    dedup_slot_t *dedup;
    uint16_t dedup_cap;
    uint16_t dedup_count;
    uint16_t dedup_next;

    mcmpy_event_t *events;
    uint16_t ev_cap;
    uint16_t ev_head;
    uint16_t ev_tail;
    uint16_t ev_count;

    outbound_t *outbound;
    uint16_t outbound_cap;
    uint32_t tx_seq;

    mcmpy_timer_t *timers;
    uint16_t timer_cap;
    uint16_t timer_count;
    uint32_t next_timer_id;

    mcmpy_contact_t *contacts;
    uint16_t contact_cap;
    uint8_t contact_count;

    channel_entry_t *channels;
    uint16_t channel_cap;
    uint8_t channel_count;

    kv_entry_t *kv;
    uint16_t kv_cap;
    uint8_t kv_count;

};

static void copy_str(char *dst, size_t cap, const char *src) {
    if (!dst || cap == 0) {
        return;
    }
    if (!src) {
        dst[0] = 0;
        return;
    }
    size_t i = 0;
    for (; i + 1 < cap && src[i]; i++) {
        dst[i] = src[i];
    }
    dst[i] = 0;
}

static int events_reserve(mcmpy_kernel_t *k, uint16_t need);
static int outbound_reserve(mcmpy_kernel_t *k, uint16_t need);
static int dedup_reserve(mcmpy_kernel_t *k, uint16_t need);
static int kernel_pools_init(mcmpy_kernel_t *k);

size_t mcmpy_kernel_size(void) {
    return sizeof(struct mcmpy_kernel);
}

mcmpy_kernel_t *mcmpy_kernel_init(void *mem, size_t size) {
    if (!mem || size < sizeof(struct mcmpy_kernel)) {
        return NULL;
    }
    memset(mem, 0, sizeof(struct mcmpy_kernel));
    mcmpy_kernel_t *k = (mcmpy_kernel_t *)mem;
    k->magic = MCMPY_KERNEL_MAGIC;
    copy_str(k->name, sizeof(k->name), "mcmpy");
    k->freq_khz = 869618;
    k->bw_hz = 62500;
    k->sf = 8;
    k->cr = 5;
    k->preamble_len = 32;
    k->forwarding_enabled = 1;
    k->rx_event_mask = 0xFFFF;
    k->tx_events_enabled = 1;
    k->airtime_factor = 0.0f;
    k->flood_max = 64;
    k->flood_max_unscoped = 64;
    k->flood_max_advert = 8;
    k->loop_detect = 1;
    return k;
}

mcmpy_kernel_t *mcmpy_kernel_create(void) {
    void *mem = calloc(1, sizeof(struct mcmpy_kernel));
    if (!mem) {
        return NULL;
    }
    mcmpy_kernel_t *k = mcmpy_kernel_init(mem, sizeof(struct mcmpy_kernel));
    if (!k) {
        free(mem);
        return NULL;
    }
    if (kernel_pools_init(k) != 0) {
        mcmpy_kernel_destroy(k);
        return NULL;
    }
    return k;
}

void mcmpy_kernel_destroy(mcmpy_kernel_t *k) {
    if (!k) {
        return;
    }
    if (k->dedup) {
        free(k->dedup);
        k->dedup = NULL;
        k->dedup_cap = 0;
        k->dedup_count = 0;
        k->dedup_next = 0;
    }
    if (k->events) {
        free(k->events);
        k->events = NULL;
        k->ev_cap = 0;
        k->ev_head = 0;
        k->ev_tail = 0;
        k->ev_count = 0;
    }
    if (k->outbound) {
        free(k->outbound);
        k->outbound = NULL;
        k->outbound_cap = 0;
    }
    if (k->contacts) {
        free(k->contacts);
        k->contacts = NULL;
        k->contact_cap = 0;
    }
    if (k->channels) {
        free(k->channels);
        k->channels = NULL;
        k->channel_cap = 0;
        k->channel_count = 0;
    }
    if (k->kv) {
        free(k->kv);
        k->kv = NULL;
        k->kv_cap = 0;
        k->kv_count = 0;
    }
    if (k->timers) {
        free(k->timers);
        k->timers = NULL;
        k->timer_cap = 0;
        k->timer_count = 0;
    }
    k->magic = 0;
    free(k);
}

static int kernel_valid(const mcmpy_kernel_t *k) {
    return k && k->magic == MCMPY_KERNEL_MAGIC;
}

static void *table_reserve(void *items, uint16_t *cap_ptr, size_t elem_size, uint16_t need,
                           uint16_t max_cap, uint16_t initial, int *ok) {
    *ok = 1;
    if (need > max_cap) {
        *ok = 0;
        return items;
    }
    if (*cap_ptr >= need) {
        return items;
    }
    uint16_t cap = *cap_ptr ? *cap_ptr : initial;
    while (cap < need) {
        uint16_t next = (uint16_t)(cap * 2);
        if (next <= cap || next > max_cap) {
            cap = max_cap;
            break;
        }
        cap = next;
    }
    if (cap < need) {
        cap = need;
    }
    void *grown = realloc(items, (size_t)cap * elem_size);
    if (!grown) {
        *ok = 0;
        return items;
    }
    *cap_ptr = cap;
    return grown;
}

static int contact_reserve(mcmpy_kernel_t *k, uint16_t need) {
    int ok = 0;
    void *grown = table_reserve(k->contacts, &k->contact_cap, sizeof(mcmpy_contact_t), need,
                                MCMPY_MAX_CONTACTS, 4, &ok);
    if (!ok) {
        return -1;
    }
    k->contacts = (mcmpy_contact_t *)grown;
    return 0;
}

static int channel_reserve(mcmpy_kernel_t *k, uint16_t need) {
    int ok = 0;
    void *grown = table_reserve(k->channels, &k->channel_cap, sizeof(channel_entry_t), need,
                                MCMPY_MAX_CHANNELS, 2, &ok);
    if (!ok) {
        return -1;
    }
    k->channels = (channel_entry_t *)grown;
    return 0;
}

static int kv_reserve(mcmpy_kernel_t *k, uint16_t need) {
    int ok = 0;
    void *grown = table_reserve(k->kv, &k->kv_cap, sizeof(kv_entry_t), need,
                                MCMPY_MAX_KV, 4, &ok);
    if (!ok) {
        return -1;
    }
    k->kv = (kv_entry_t *)grown;
    return 0;
}

static int timer_reserve(mcmpy_kernel_t *k, uint16_t need) {
    int ok = 0;
    void *grown = table_reserve(k->timers, &k->timer_cap, sizeof(mcmpy_timer_t), need,
                                MCMPY_MAX_TIMERS, 4, &ok);
    if (!ok) {
        return -1;
    }
    k->timers = (mcmpy_timer_t *)grown;
    return 0;
}

static int events_reserve(mcmpy_kernel_t *k, uint16_t need) {
    if (need > MCMPY_MAX_EVENTS) {
        return -1;
    }
    if (k->ev_cap >= need) {
        return 0;
    }
    uint16_t cap = k->ev_cap ? k->ev_cap : MCMPY_EVENTS_INITIAL;
    if (cap > MCMPY_MAX_EVENTS) {
        cap = MCMPY_MAX_EVENTS;
    }
    while (cap < need) {
        uint16_t next = (uint16_t)(cap * 2);
        if (next <= cap || next > MCMPY_MAX_EVENTS) {
            cap = MCMPY_MAX_EVENTS;
            break;
        }
        cap = next;
    }
    if (cap < need) {
        cap = need;
    }
    mcmpy_event_t *grown = (mcmpy_event_t *)malloc((size_t)cap * sizeof(*grown));
    if (!grown) {
        return -1;
    }
    for (uint16_t i = 0; i < k->ev_count; i++) {
        uint16_t src = (uint16_t)((k->ev_tail + i) % k->ev_cap);
        grown[i] = k->events[src];
    }
    free(k->events);
    k->events = grown;
    k->ev_cap = cap;
    k->ev_tail = 0;
    k->ev_head = (uint16_t)(k->ev_count % cap);
    return 0;
}

static int outbound_reserve(mcmpy_kernel_t *k, uint16_t need) {
    uint16_t old_cap = k->outbound_cap;
    int ok = 0;
    void *grown = table_reserve(k->outbound, &k->outbound_cap, sizeof(outbound_t), need,
                                MCMPY_MAX_OUTBOUND, MCMPY_OUTBOUND_INITIAL, &ok);
    if (!ok) {
        return -1;
    }
    if (k->outbound_cap > old_cap) {
        memset((outbound_t *)grown + old_cap, 0,
               (size_t)(k->outbound_cap - old_cap) * sizeof(outbound_t));
    }
    k->outbound = (outbound_t *)grown;
    return 0;
}

static int dedup_reserve(mcmpy_kernel_t *k, uint16_t need) {
    if (need > MCMPY_DEDUP_SLOTS) {
        return -1;
    }
    if (k->dedup_cap >= need) {
        return 0;
    }
    uint16_t cap = k->dedup_cap ? k->dedup_cap : MCMPY_DEDUP_INITIAL;
    if (cap > MCMPY_DEDUP_SLOTS) {
        cap = MCMPY_DEDUP_SLOTS;
    }
    while (cap < need) {
        uint16_t next = (uint16_t)(cap * 2);
        if (next <= cap || next > MCMPY_DEDUP_SLOTS) {
            cap = MCMPY_DEDUP_SLOTS;
            break;
        }
        cap = next;
    }
    if (cap < need) {
        cap = need;
    }
    dedup_slot_t *grown = (dedup_slot_t *)calloc(cap, sizeof(*grown));
    if (!grown) {
        return -1;
    }
    if (k->dedup_count) {
        uint16_t start = (k->dedup_count >= k->dedup_cap) ? k->dedup_next : 0;
        for (uint16_t i = 0; i < k->dedup_count; i++) {
            uint16_t src = (uint16_t)((start + i) % k->dedup_cap);
            grown[i] = k->dedup[src];
        }
    }
    free(k->dedup);
    k->dedup = grown;
    k->dedup_cap = cap;
    k->dedup_next = (uint16_t)(k->dedup_count % cap);
    return 0;
}

static int kernel_pools_init(mcmpy_kernel_t *k) {
    if (events_reserve(k, MCMPY_EVENTS_INITIAL) != 0) {
        return -1;
    }
    if (outbound_reserve(k, MCMPY_OUTBOUND_INITIAL) != 0) {
        return -1;
    }
    if (dedup_reserve(k, MCMPY_DEDUP_INITIAL) != 0) {
        return -1;
    }
    return 0;
}

void mcmpy_kernel_set_identity(mcmpy_kernel_t *k, const uint8_t pubkey[MCMPY_PUBKEY_SIZE], const char *name) {
    if (!kernel_valid(k)) {
        return;
    }
    if (pubkey) {
        memcpy(k->pubkey, pubkey, MCMPY_PUBKEY_SIZE);
    }
    memset(k->seed, 0, sizeof(k->seed));
    memset(k->ed_priv, 0, sizeof(k->ed_priv));
    k->has_priv = 0;
    copy_str(k->name, sizeof(k->name), name);
}

void mcmpy_kernel_set_identity_seed(mcmpy_kernel_t *k, const uint8_t seed[32], const char *name) {
    if (!kernel_valid(k) || !seed) {
        return;
    }
    memcpy(k->seed, seed, 32);
    mcmpy_crypto_ed25519_keypair(seed, k->pubkey, k->ed_priv);
    k->has_priv = 1;
    copy_str(k->name, sizeof(k->name), name);
}

int mcmpy_kernel_set_identity_private(mcmpy_kernel_t *k, const uint8_t priv[64], const char *name) {
    if (!kernel_valid(k) || !priv) {
        return -1;
    }
    memset(k->seed, 0, sizeof(k->seed));
    memcpy(k->ed_priv, priv, sizeof(k->ed_priv));
    mcmpy_crypto_ed25519_public(k->ed_priv, k->pubkey);
    k->has_priv = 1;
    copy_str(k->name, sizeof(k->name), name);
    return 0;
}

int mcmpy_kernel_export_private_key(mcmpy_kernel_t *k, uint8_t out[64]) {
    if (!kernel_valid(k) || !out || !k->has_priv) {
        return -1;
    }
    memcpy(out, k->ed_priv, sizeof(k->ed_priv));
    return 0;
}

void mcmpy_kernel_get_pubkey(mcmpy_kernel_t *k, uint8_t out[MCMPY_PUBKEY_SIZE]) {
    if (!kernel_valid(k) || !out) {
        return;
    }
    memcpy(out, k->pubkey, MCMPY_PUBKEY_SIZE);
}

int mcmpy_kernel_can_sign(mcmpy_kernel_t *k) {
    return kernel_valid(k) && k->has_priv ? 1 : 0;
}

int mcmpy_kernel_sign(mcmpy_kernel_t *k, const uint8_t *msg, size_t len, uint8_t sig[64]) {
    if (!kernel_valid(k) || !k->has_priv || !sig || (len && !msg)) {
        return -1;
    }
    mcmpy_crypto_ed25519_sign(k->ed_priv, k->pubkey, msg, len, sig);
    return 0;
}

int mcmpy_kernel_shared_secret(mcmpy_kernel_t *k, const uint8_t peer_pub[MCMPY_PUBKEY_SIZE],
                               uint8_t out[32]) {
    if (!kernel_valid(k) || !k->has_priv || !peer_pub || !out) {
        return -1;
    }
    return mcmpy_crypto_ed25519_shared_secret(k->ed_priv, peer_pub, out);
}

void mcmpy_kernel_set_name(mcmpy_kernel_t *k, const char *name) {
    if (kernel_valid(k)) {
        copy_str(k->name, sizeof(k->name), name);
    }
}

const char *mcmpy_kernel_get_name(mcmpy_kernel_t *k) {
    return kernel_valid(k) ? k->name : NULL;
}

void mcmpy_kernel_set_radio(mcmpy_kernel_t *k, uint32_t freq_khz, uint32_t bw_hz, uint8_t sf, uint8_t cr) {
    if (!kernel_valid(k)) {
        return;
    }
    if (freq_khz) {
        k->freq_khz = freq_khz;
    }
    if (bw_hz) {
        k->bw_hz = bw_hz;
    }
    if (sf >= 5 && sf <= 12) {
        k->sf = sf;
        k->preamble_len = (sf <= 8) ? 32 : 16;
    }
    if (cr >= 5 && cr <= 8) {
        k->cr = cr;
    }
}

void mcmpy_kernel_set_preamble(mcmpy_kernel_t *k, uint16_t preamble_len) {
    if (!kernel_valid(k) || preamble_len == 0) {
        return;
    }
    k->preamble_len = preamble_len;
}

void mcmpy_kernel_set_tx_cb(mcmpy_kernel_t *k, mcmpy_tx_fn fn, void *ctx) {
    if (!kernel_valid(k)) {
        return;
    }
    k->tx_cb = fn;
    k->tx_ctx = ctx;
}

void mcmpy_kernel_set_gate_cb(mcmpy_kernel_t *k, mcmpy_gate_fn fn, void *ctx) {
    if (!kernel_valid(k)) {
        return;
    }
    k->gate_cb = fn;
    k->gate_ctx = ctx;
}

void mcmpy_kernel_set_forward_gate_cb(mcmpy_kernel_t *k, mcmpy_gate_fn fn, void *ctx) {
    if (!kernel_valid(k)) {
        return;
    }
    k->forward_gate_cb = fn;
    k->forward_gate_ctx = ctx;
}

void mcmpy_kernel_set_forwarding(mcmpy_kernel_t *k, uint8_t enabled) {
    if (!kernel_valid(k)) {
        return;
    }
    k->forwarding_enabled = enabled ? 1 : 0;
}

void mcmpy_kernel_set_airtime_factor(mcmpy_kernel_t *k, float af) {
    if (!kernel_valid(k)) {
        return;
    }
    if (!(af >= 0.0f)) {
        af = 0.0f;
    }
    if (af > 1000.0f) {
        af = 1000.0f;
    }
    k->airtime_factor = af;
}

void mcmpy_kernel_set_flood_limits(mcmpy_kernel_t *k, uint8_t flood_max, uint8_t flood_max_unscoped,
                                   uint8_t flood_max_advert) {
    if (!kernel_valid(k)) {
        return;
    }
    k->flood_max = flood_max;
    k->flood_max_unscoped = flood_max_unscoped;
    k->flood_max_advert = flood_max_advert;
}

void mcmpy_kernel_set_loop_detect(mcmpy_kernel_t *k, uint8_t mode) {
    if (!kernel_valid(k)) {
        return;
    }
    k->loop_detect = mode > 3 ? 3 : mode;
}

void mcmpy_kernel_set_cad_enabled(mcmpy_kernel_t *k, uint8_t enabled) {
    if (!kernel_valid(k)) {
        return;
    }
    k->cad_enabled = enabled ? 1 : 0;
}

uint8_t mcmpy_kernel_cad_enabled(const mcmpy_kernel_t *k) {
    return kernel_valid(k) ? k->cad_enabled : 0;
}

/* Duty-cycle budget refill, mirroring upstream Dispatcher: window of
 * 3600000 ms scaled by duty = 1/(1+airtime_factor). */
#define MCMPY_DUTY_WINDOW_MS 3600000u

static double duty_cycle_of(const mcmpy_kernel_t *k) {
    return 1.0 / (1.0 + (double)k->airtime_factor);
}

static void duty_refill(mcmpy_kernel_t *k, uint32_t now_ms) {
    double duty = duty_cycle_of(k);
    uint32_t max_budget = (uint32_t)((double)MCMPY_DUTY_WINDOW_MS * duty);
    if (!k->budget_init) {
        k->budget_init = 1;
        k->budget_last_ms = now_ms;
        k->tx_budget_ms = max_budget;
        k->budget_carry = 0.0;
        return;
    }
    uint32_t elapsed = now_ms - k->budget_last_ms;
    if (elapsed == 0) {
        return;
    }
    k->budget_last_ms = now_ms;
    /* Carry the fractional millisecond across updates. Truncating on every
     * short loop tick loses up to 100% of the refill at low duty cycles. */
    double refill = (double)elapsed * duty + k->budget_carry;
    if (refill >= 1.0) {
        uint32_t whole = (uint32_t)refill;
        k->budget_carry = refill - (double)whole;
        uint32_t nb = k->tx_budget_ms + whole;
        k->tx_budget_ms = nb >= max_budget ? max_budget : nb;
    } else {
        k->budget_carry = refill;
    }
}

void mcmpy_kernel_set_event_mask(mcmpy_kernel_t *k, uint32_t rx_type_mask, uint8_t tx_enabled) {
    if (!kernel_valid(k)) {
        return;
    }
    k->rx_event_mask = rx_type_mask & 0xFFFFu;
    k->tx_events_enabled = tx_enabled ? 1 : 0;
}

static int push_event(mcmpy_kernel_t *k, const mcmpy_event_t *ev) {
    if (k->ev_count >= MCMPY_MAX_EVENTS) {
        k->stats.events_dropped++;
        return 0;
    }
    if (k->ev_count >= k->ev_cap && events_reserve(k, (uint16_t)(k->ev_count + 1)) != 0) {
        k->stats.events_dropped++;
        return 0;
    }
    k->events[k->ev_head] = *ev;
    k->ev_head = (uint16_t)((k->ev_head + 1) % k->ev_cap);
    k->ev_count++;
    return 1;
}

int mcmpy_kernel_pop_event(mcmpy_kernel_t *k, mcmpy_event_t *out) {
    if (!kernel_valid(k) || !out || k->ev_count == 0) {
        return 0;
    }
    *out = k->events[k->ev_tail];
    k->ev_tail = (uint16_t)((k->ev_tail + 1) % k->ev_cap);
    k->ev_count--;
    return 1;
}

static void emit_packet_event(mcmpy_kernel_t *k, uint8_t type, uint8_t flags, const mcmpy_packet_t *pkt,
                              const uint8_t *raw, size_t raw_len, int16_t snr_q4, int16_t rssi,
                              uint32_t now_ms, uint32_t detail) {
    uint8_t payload_type = mcmpy_packet_payload_type(pkt);
    if (type == MCMPY_EVENT_RX) {
        if (payload_type >= 32 || (k->rx_event_mask & (1u << payload_type)) == 0) {
            return;
        }
    } else if (type == MCMPY_EVENT_TX) {
        if (!k->tx_events_enabled) {
            return;
        }
    }
    mcmpy_event_t ev;
    memset(&ev, 0, sizeof(ev));
    ev.type = type;
    ev.flags = flags;
    ev.route = mcmpy_packet_route(pkt);
    ev.payload_type = mcmpy_packet_payload_type(pkt);
    ev.snr_q4 = snr_q4;
    ev.rssi = rssi;
    ev.raw_len = (uint16_t)(raw_len > MCMPY_MAX_FRAME ? MCMPY_MAX_FRAME : raw_len);
    ev.timestamp_ms = now_ms;
    ev.detail = detail;
    if (raw && ev.raw_len) {
        memcpy(ev.raw, raw, ev.raw_len);
    }
    push_event(k, &ev);
}

static int dedup_ensure(mcmpy_kernel_t *k) {
    if (k->dedup) {
        return 0;
    }
    return dedup_reserve(k, MCMPY_DEDUP_INITIAL);
}

static int dedup_seen(mcmpy_kernel_t *k, const uint8_t hash[MCMPY_MAX_HASH]) {
    for (uint16_t i = 0; i < k->dedup_cap; i++) {
        if (k->dedup[i].used && memcmp(k->dedup[i].hash, hash, MCMPY_MAX_HASH) == 0) {
            return 1;
        }
    }
    return 0;
}

static void dedup_mark(mcmpy_kernel_t *k, const uint8_t hash[MCMPY_MAX_HASH]) {
    if (!k->dedup || k->dedup_cap == 0) {
        return;
    }
    if (k->dedup_count >= k->dedup_cap && k->dedup_cap < MCMPY_DEDUP_SLOTS) {
        if (dedup_reserve(k, (uint16_t)(k->dedup_cap + 1)) != 0) {
            /* Allocation failed: keep the existing ring and overwrite oldest. */
        }
    }
    uint16_t idx = k->dedup_next;
    if (k->dedup_count < k->dedup_cap) {
        k->dedup_count++;
    }
    memcpy(k->dedup[idx].hash, hash, MCMPY_MAX_HASH);
    k->dedup[idx].used = 1;
    k->dedup_next = (uint16_t)((idx + 1) % k->dedup_cap);
}

static void dedup_clear(mcmpy_kernel_t *k, const uint8_t hash[MCMPY_MAX_HASH]) {
    if (!k->dedup) {
        return;
    }
    for (uint16_t i = 0; i < k->dedup_cap; i++) {
        if (k->dedup[i].used && memcmp(k->dedup[i].hash, hash, MCMPY_MAX_HASH) == 0) {
            k->dedup[i].used = 0;
            return;
        }
    }
}

static int queue_outbound(mcmpy_kernel_t *k, uint32_t now_ms, const uint8_t *frame, size_t len,
                          uint32_t delay_ms, uint8_t priority) {
    if (!kernel_valid(k) || !frame || len == 0 || len > MCMPY_MAX_FRAME) {
        return -1;
    }
    /* Locally originated frames are marked seen too, so an echo of our own
     * packet is not forwarded back into the mesh. */
    mcmpy_packet_t pkt;
    if (mcmpy_packet_parse(frame, len, &pkt) == 0) {
        uint8_t hash[MCMPY_MAX_HASH];
        mcmpy_packet_hash(&pkt, hash);
        if (dedup_ensure(k) == 0 && !dedup_seen(k, hash)) {
            dedup_mark(k, hash);
        }
    }
    for (;;) {
        for (uint16_t i = 0; i < k->outbound_cap; i++) {
            if (!k->outbound[i].used) {
                outbound_t *o = &k->outbound[i];
                o->used = 1;
                o->due_ms = now_ms + delay_ms;
                o->queued_ms = now_ms;
                o->priority = priority;
                o->seq = ++k->tx_seq;
                o->len = (uint16_t)len;
                memcpy(o->frame, frame, len);
                return 0;
            }
        }
        if (k->outbound_cap >= MCMPY_MAX_OUTBOUND) {
            break;
        }
        uint16_t need = k->outbound_cap ? (uint16_t)(k->outbound_cap + 1)
                                        : MCMPY_OUTBOUND_INITIAL;
        if (outbound_reserve(k, need) != 0) {
            break;
        }
    }
    k->stats.tx_queue_drops++;
    return -1;
}

int mcmpy_kernel_send_raw(mcmpy_kernel_t *k, uint32_t now_ms, const uint8_t *frame, size_t len,
                          uint32_t delay_ms, uint8_t priority) {
    if (!kernel_valid(k)) {
        return -1;
    }
    mcmpy_packet_t pkt;
    if (mcmpy_packet_parse(frame, len, &pkt) != 0) {
        return -1;
    }
    return queue_outbound(k, now_ms, frame, len, delay_ms, priority);
}

int mcmpy_kernel_send_packet(mcmpy_kernel_t *k, uint32_t now_ms, uint8_t route, uint8_t payload_type,
                             const uint8_t *payload, size_t payload_len,
                             const uint8_t *path, size_t path_bytes, uint8_t path_hash_size,
                             uint32_t delay_ms) {
    if (!kernel_valid(k) || payload_len > MCMPY_MAX_PAYLOAD || (payload_len && !payload)) {
        return -1;
    }
    mcmpy_packet_t pkt;
    memset(&pkt, 0, sizeof(pkt));
    pkt.header = (uint8_t)((route & MCMPY_PH_ROUTE_MASK) | ((payload_type & MCMPY_PH_TYPE_MASK) << MCMPY_PH_TYPE_SHIFT));
    pkt.payload_len = (uint16_t)payload_len;
    if (payload_len) {
        memcpy(pkt.payload, payload, payload_len);
    }
    if (path_bytes) {
        if (!path || path_hash_size < 1 || path_hash_size > 3 || path_bytes > MCMPY_MAX_PATH ||
            (path_bytes % path_hash_size) != 0) {
            return -1;
        }
        size_t count = path_bytes / path_hash_size;
        if (count > 63) {
            return -1;
        }
        pkt.path_len = (uint8_t)(((path_hash_size - 1) << 6) | count);
        memcpy(pkt.path, path, path_bytes);
    } else if (route == MCMPY_ROUTE_FLOOD || route == MCMPY_ROUTE_TRANSPORT_FLOOD) {
        if (path_hash_size < 1 || path_hash_size > 3) {
            return -1;
        }
        pkt.path_len = (uint8_t)((path_hash_size - 1) << 6);
    }
    uint8_t raw[MCMPY_MAX_FRAME];
    int len = mcmpy_packet_write(&pkt, raw, sizeof(raw));
    if (len < 0) {
        return -1;
    }
    return queue_outbound(k, now_ms, raw, (size_t)len, delay_ms, 0);
}

int mcmpy_kernel_rx_frame(mcmpy_kernel_t *k, uint32_t now_ms, const uint8_t *frame, size_t len,
                          int16_t snr_q4, int16_t rssi) {
    if (!kernel_valid(k) || !frame) {
        return MCMPY_RX_INVALID;
    }
    k->stats.rx_total++;

    mcmpy_packet_t pkt;
    if (mcmpy_packet_parse(frame, len, &pkt) != 0) {
        k->stats.rx_errors++;
        return MCMPY_RX_INVALID;
    }

    uint8_t route = mcmpy_packet_route(&pkt);
    uint8_t payload_type = mcmpy_packet_payload_type(&pkt);
    uint8_t path_hash_size = mcmpy_packet_path_hash_size(&pkt);
    uint8_t path_count = mcmpy_packet_path_hash_count(&pkt);
    int is_direct = route == MCMPY_ROUTE_DIRECT || route == MCMPY_ROUTE_TRANSPORT_DIRECT;
    int direct_transit = is_direct && payload_type != MCMPY_PAYLOAD_TRACE && path_count > 0;
    int direct_next_hop = direct_transit && path_hash_size >= 1 && path_hash_size <= 3 &&
                          memcmp(pkt.path, k->pubkey, path_hash_size) == 0;
    /* MeshCore marks routed-direct packets seen only inside the next-hop
     * branch. An overheard longer-path copy must not poison dedup for the
     * self-stripped copy this node is later asked to relay. */
    int skip_dedup = direct_transit && !direct_next_hop;
    uint8_t hash[MCMPY_MAX_HASH];
    mcmpy_packet_hash(&pkt, hash);
    int dedup_ok = dedup_ensure(k) == 0;
    if (!skip_dedup && dedup_ok && dedup_seen(k, hash)) {
        k->stats.rx_dup++;
        /* Duplicates never forward or reach node handlers, but observers and
         * companion RX logging still see every received frame (MeshCore
         * logRxRaw runs before duplicate filtering). */
        emit_packet_event(k, MCMPY_EVENT_RX, MCMPY_RX_FLAG_DUPLICATE, &pkt, frame, len, snr_q4, rssi,
                          now_ms, 0);
        return MCMPY_RX_DUPLICATE;
    }
    if (!skip_dedup && dedup_ok) {
        dedup_mark(k, hash);
    }
    k->stats.rx_valid++;
    if (route == MCMPY_ROUTE_FLOOD || route == MCMPY_ROUTE_TRANSPORT_FLOOD) {
        k->stats.rx_flood++;
    }
    k->stats.rx_airtime_ms += mcmpy_lora_airtime_ms(k->bw_hz, k->sf, k->cr, k->preamble_len, len);

    if (k->gate_cb) {
        k->stats.gate_calls++;
        int action = k->gate_cb(k->gate_ctx, frame, len, snr_q4, rssi, route, payload_type, now_ms);
        if (action == MCMPY_ACTION_DROP) {
            k->stats.gate_drops++;
            k->stats.rx_dropped_gate++;
            emit_packet_event(k, MCMPY_EVENT_RX, MCMPY_RX_FLAG_DROPPED_GATE, &pkt, frame, len, snr_q4, rssi, now_ms, 0);
            return MCMPY_RX_DROPPED_GATE;
        }
    }

    int allow_forward = k->forwarding_enabled ? 1 : 0;
    if (k->forward_gate_cb && (route == MCMPY_ROUTE_FLOOD || route == MCMPY_ROUTE_TRANSPORT_FLOOD ||
                               route == MCMPY_ROUTE_DIRECT || route == MCMPY_ROUTE_TRANSPORT_DIRECT)) {
        k->stats.gate_calls++;
        int action = k->forward_gate_cb(k->forward_gate_ctx, frame, len, snr_q4, rssi, route, payload_type, now_ms);
        if (action == MCMPY_ACTION_DROP) {
            allow_forward = 0;
            k->stats.gate_drops++;
            k->stats.rx_dropped_gate++;
        }
    }

    if (allow_forward && (route == MCMPY_ROUTE_FLOOD || route == MCMPY_ROUTE_TRANSPORT_FLOOD)) {
        uint8_t hash_size = mcmpy_packet_path_hash_size(&pkt);
        uint8_t count = mcmpy_packet_path_hash_count(&pkt);
        /* Hop limits and loop detection, mirroring upstream RoutingPolicy
         * isFloodHopLimitExceeded and repeater isLooped maximums. */
        int over_limit = count >= k->flood_max;
        if (!over_limit && route == MCMPY_ROUTE_FLOOD && count >= k->flood_max_unscoped) {
            over_limit = 1;
        }
        if (!over_limit && route == MCMPY_ROUTE_TRANSPORT_FLOOD && pkt.transport_codes[0] == 0 &&
            count >= k->flood_max_unscoped) {
            over_limit = 1;
        }
        if (!over_limit && payload_type == MCMPY_PAYLOAD_ADVERT && count >= k->flood_max_advert) {
            over_limit = 1;
        }
        if (!over_limit && k->loop_detect != 0 && pkt.header != 0xFF) {
            static const uint8_t max_minimal[4] = {0, 4, 2, 1};
            static const uint8_t max_moderate[4] = {0, 2, 1, 1};
            static const uint8_t max_strict[4] = {0, 1, 1, 1};
            const uint8_t *maximums = k->loop_detect == 1   ? max_minimal
                                      : k->loop_detect == 2 ? max_moderate
                                                            : max_strict;
            uint8_t own = 0;
            for (uint8_t i = 0; i < count; i++) {
                if (memcmp(&pkt.path[(size_t)i * hash_size], k->pubkey, hash_size) == 0) {
                    own++;
                }
            }
            if (hash_size >= 1 && hash_size <= 3 && own >= maximums[hash_size]) {
                over_limit = 1;
            }
        }
        if (!over_limit && pkt.header != 0xFF && (count + 1) * hash_size <= MCMPY_MAX_PATH) {
            if (mcmpy_packet_append_path_hash(&pkt, k->pubkey, hash_size)) {
                uint8_t out_raw[MCMPY_MAX_FRAME];
                int out_len = mcmpy_packet_write(&pkt, out_raw, sizeof(out_raw));
                if (out_len > 0) {
                    uint32_t airtime = mcmpy_lora_airtime_ms(k->bw_hz, k->sf, k->cr, k->preamble_len, len);
                    double snr_db = (double)snr_q4 / 4.0;
                    double score = (snr_db + 20.0) / 25.0;
                    if (score < 0.0) {
                        score = 0.0;
                    } else if (score > 1.0) {
                        score = 1.0;
                    }
                    double d = ((double)powf(10.0f, (float)(0.85 - score)) - 1.0) * (double)airtime;
                    uint32_t delay = d < 0.0 ? 0 : (uint32_t)d;
                    if (delay < 50) {
                        delay = 0;
                    }
                    if (delay > 32000) {
                        delay = 32000;
                    }
                    uint8_t priority = (uint8_t)((count + 1) * hash_size);
                    if (queue_outbound(k, now_ms, out_raw, (size_t)out_len, delay, priority) == 0) {
                        k->stats.rx_forwarded++;
                        emit_packet_event(k, MCMPY_EVENT_RX, MCMPY_RX_FLAG_FORWARDED, &pkt, frame, len, snr_q4, rssi,
                                          now_ms, delay);
                        return MCMPY_RX_OK;
                    }
                    k->stats.rx_local++;
                    emit_packet_event(k, MCMPY_EVENT_RX, MCMPY_RX_FLAG_LOCAL, &pkt, frame, len, snr_q4, rssi, now_ms, 0);
                    return MCMPY_RX_QUEUE_FULL;
                }
            }
        }
        k->stats.rx_local++;
        emit_packet_event(k, MCMPY_EVENT_RX, MCMPY_RX_FLAG_LOCAL, &pkt, frame, len, snr_q4, rssi, now_ms, 0);
        return MCMPY_RX_LOCAL;
    }

    if (direct_transit) {
        if (allow_forward && direct_next_hop &&
            mcmpy_packet_consume_path_hash(&pkt, k->pubkey, path_hash_size)) {
            uint8_t out_raw[MCMPY_MAX_FRAME];
            int out_len = mcmpy_packet_write(&pkt, out_raw, sizeof(out_raw));
            if (out_len > 0 && queue_outbound(k, now_ms, out_raw, (size_t)out_len, 0, 0) == 0) {
                k->stats.rx_forwarded++;
                k->stats.rx_direct_forwarded++;
                emit_packet_event(k, MCMPY_EVENT_RX,
                                  MCMPY_RX_FLAG_FORWARDED | MCMPY_RX_FLAG_DIRECT_FORWARDED |
                                      MCMPY_RX_FLAG_TRANSIT,
                                  &pkt, frame, len, snr_q4, rssi, now_ms, 0);
                return MCMPY_RX_OK;
            }
            emit_packet_event(k, MCMPY_EVENT_RX, MCMPY_RX_FLAG_TRANSIT, &pkt, frame, len, snr_q4, rssi,
                              now_ms, 0);
            return MCMPY_RX_QUEUE_FULL;
        }
        /* Transit direct traffic is not delivered to local payload handlers;
         * direct ACKs are still peeked by the runtime early-ACK path. */
        emit_packet_event(k, MCMPY_EVENT_RX, MCMPY_RX_FLAG_TRANSIT, &pkt, frame, len, snr_q4, rssi,
                          now_ms, 0);
        return MCMPY_RX_TRANSIT;
    }

    k->stats.rx_local++;
    emit_packet_event(k, MCMPY_EVENT_RX, MCMPY_RX_FLAG_LOCAL, &pkt, frame, len, snr_q4, rssi, now_ms, 0);
    return MCMPY_RX_LOCAL;
}

static void tick_timers(mcmpy_kernel_t *k, uint32_t now_ms) {
    for (int i = 0; i < k->timer_count; i++) {
        mcmpy_timer_t *t = &k->timers[i];
        if (!t->active || (int32_t)(now_ms - t->due_ms) < 0) {
            continue;
        }
        mcmpy_event_t ev;
        memset(&ev, 0, sizeof(ev));
        ev.type = MCMPY_EVENT_TIMER;
        ev.timestamp_ms = now_ms;
        ev.detail = t->id;
        push_event(k, &ev);
        k->stats.timers_fired++;
        if (t->period_ms > 0) {
            t->due_ms = now_ms + t->period_ms;
        } else {
            t->active = 0;
        }
    }
}

#define MCMPY_MAX_PACKET_QUEUE_AGE_MS 60000u

static int outbound_expired(const outbound_t *o, uint32_t now_ms) {
    return o->used && (int32_t)(now_ms - o->queued_ms) > (int32_t)MCMPY_MAX_PACKET_QUEUE_AGE_MS;
}

static void expire_outbound(mcmpy_kernel_t *k, uint32_t now_ms) {
    for (uint16_t i = 0; i < k->outbound_cap; i++) {
        outbound_t *o = &k->outbound[i];
        if (!outbound_expired(o, now_ms)) {
            continue;
        }
        mcmpy_packet_t pkt;
        if (mcmpy_packet_parse(o->frame, o->len, &pkt) == 0) {
            uint8_t hash[MCMPY_MAX_HASH];
            mcmpy_packet_hash(&pkt, hash);
            dedup_clear(k, hash);
        }
        o->used = 0;
    }
}

static void tick_outbound(mcmpy_kernel_t *k, uint32_t now_ms) {
    duty_refill(k, now_ms);
    expire_outbound(k, now_ms);
    for (;;) {
        int best = -1;
        for (int i = 0; i < k->outbound_cap; i++) {
            outbound_t *o = &k->outbound[i];
            if (!o->used || (int32_t)(now_ms - o->due_ms) < 0) {
                continue;
            }
            if (best < 0) {
                best = i;
            } else {
                outbound_t *b = &k->outbound[best];
                int32_t delta = (int32_t)(o->due_ms - b->due_ms);
                if (delta < 0 ||
                    (delta == 0 && (o->priority < b->priority ||
                                    (o->priority == b->priority && o->seq < b->seq)))) {
                    best = i;
                }
            }
        }
        if (best < 0) {
            break;
        }
        outbound_t o = k->outbound[best];

        uint32_t airtime = mcmpy_lora_airtime_ms(k->bw_hz, k->sf, k->cr, k->preamble_len, o.len);
        /* Duty-cycle budget: hold the packet queued until the budget
         * covers at least half its estimated airtime (upstream rule). */
        if (k->tx_budget_ms < airtime / 2) {
            break;
        }
        k->outbound[best].used = 0;
        k->tx_budget_ms = k->tx_budget_ms >= airtime ? k->tx_budget_ms - airtime : 0;
        k->stats.tx_total++;
        k->stats.tx_bytes += o.len;
        k->stats.tx_airtime_ms += airtime;

        mcmpy_packet_t pkt;
        if (mcmpy_packet_parse(o.frame, o.len, &pkt) == 0) {
            uint8_t route = mcmpy_packet_route(&pkt);
            if (route == MCMPY_ROUTE_FLOOD || route == MCMPY_ROUTE_TRANSPORT_FLOOD) {
                k->stats.tx_flood++;
            } else {
                k->stats.tx_direct++;
            }
            emit_packet_event(k, MCMPY_EVENT_TX, 0, &pkt, o.frame, o.len, 0, 0, now_ms, airtime);
        }

        if (k->tx_cb) {
            k->tx_cb(k->tx_ctx, o.frame, o.len, airtime, o.priority);
        }
    }
}

void mcmpy_kernel_tick(mcmpy_kernel_t *k, uint32_t now_ms) {
    if (!kernel_valid(k)) {
        return;
    }
    tick_timers(k, now_ms);
    tick_outbound(k, now_ms);
}

uint32_t mcmpy_kernel_next_due_delay_ms(const mcmpy_kernel_t *k, uint32_t now_ms) {
    if (!kernel_valid(k)) {
        return 0xFFFFFFFFu;
    }
    uint32_t best = 0xFFFFFFFFu;
    for (int i = 0; i < k->timer_count; i++) {
        const mcmpy_timer_t *t = &k->timers[i];
        if (!t->active) {
            continue;
        }
        if ((int32_t)(now_ms - t->due_ms) >= 0) {
            return 0;
        }
        uint32_t delay = t->due_ms - now_ms;
        if (delay < best) {
            best = delay;
        }
    }
    for (int i = 0; i < k->outbound_cap; i++) {
        const outbound_t *o = &k->outbound[i];
        if (!o->used) {
            continue;
        }
        if ((int32_t)(now_ms - o->due_ms) >= 0 || outbound_expired(o, now_ms)) {
            return 0;
        }
        uint32_t due = o->due_ms;
        uint32_t expire_at = o->queued_ms + MCMPY_MAX_PACKET_QUEUE_AGE_MS;
        if ((int32_t)(expire_at - due) < 0) {
            due = expire_at;
        }
        uint32_t delay = due - now_ms;
        if (delay < best) {
            best = delay;
        }
    }
    return best;
}

uint32_t mcmpy_kernel_timer_add(mcmpy_kernel_t *k, uint32_t now_ms, uint32_t delay_ms, uint32_t period_ms) {
    if (!kernel_valid(k)) {
        return 0;
    }
    for (int i = 0; i < k->timer_count; i++) {
        if (!k->timers[i].active) {
            uint32_t id = ++k->next_timer_id;
            if (id == 0) {
                id = ++k->next_timer_id;
            }
            k->timers[i].active = 1;
            k->timers[i].id = id;
            k->timers[i].due_ms = now_ms + delay_ms;
            k->timers[i].period_ms = period_ms;
            return id;
        }
    }
    if (k->timer_count >= MCMPY_MAX_TIMERS) {
        return 0;
    }
    if (timer_reserve(k, (uint16_t)(k->timer_count + 1)) != 0) {
        return 0;
    }
    mcmpy_timer_t *t = &k->timers[k->timer_count++];
    memset(t, 0, sizeof(*t));
    uint32_t id = ++k->next_timer_id;
    if (id == 0) {
        id = ++k->next_timer_id;
    }
    t->active = 1;
    t->id = id;
    t->due_ms = now_ms + delay_ms;
    t->period_ms = period_ms;
    return id;
}

void mcmpy_kernel_timer_cancel(mcmpy_kernel_t *k, uint32_t timer_id) {
    if (!kernel_valid(k) || timer_id == 0) {
        return;
    }
    for (int i = 0; i < k->timer_count; i++) {
        if (k->timers[i].active && k->timers[i].id == timer_id) {
            k->timers[i].active = 0;
            return;
        }
    }
}

/* Contacts ----------------------------------------------------------------- */

int mcmpy_kernel_contact_add(mcmpy_kernel_t *k, const uint8_t pubkey[MCMPY_PUBKEY_SIZE], const char *name,
                             uint8_t type, uint8_t flags, uint32_t now_ms) {
    if (!kernel_valid(k) || !pubkey || mcmpy_crypto_ed25519_is_small_order(pubkey)) {
        return -1;
    }
    for (int i = 0; i < k->contact_count; i++) {
        if (memcmp(k->contacts[i].pubkey, pubkey, MCMPY_PUBKEY_SIZE) == 0) {
            copy_str(k->contacts[i].name, sizeof(k->contacts[i].name), name);
            k->contacts[i].type = type;
            k->contacts[i].flags = flags;
            k->contacts[i].last_seen = now_ms;
            return i;
        }
    }
    if (contact_reserve(k, (uint16_t)(k->contact_count + 1)) != 0) {
        return -1;
    }
    mcmpy_contact_t *c = &k->contacts[k->contact_count];
    memset(c, 0, sizeof(*c));
    memcpy(c->pubkey, pubkey, MCMPY_PUBKEY_SIZE);
    copy_str(c->name, sizeof(c->name), name);
    c->type = type;
    c->flags = flags;
    c->last_seen = now_ms;
    c->out_path_len = 0xFF;
    return k->contact_count++;
}

int mcmpy_kernel_contact_count(mcmpy_kernel_t *k) {
    return kernel_valid(k) ? k->contact_count : 0;
}

int mcmpy_kernel_contact_get(mcmpy_kernel_t *k, int idx, mcmpy_contact_t *out) {
    if (!kernel_valid(k) || !out || idx < 0 || idx >= k->contact_count) {
        return -1;
    }
    *out = k->contacts[idx];
    return 0;
}

int mcmpy_kernel_contact_find_prefix(mcmpy_kernel_t *k, const uint8_t *prefix, size_t prefix_len,
                                     mcmpy_contact_t *out) {
    if (!kernel_valid(k) || !prefix || prefix_len == 0 || prefix_len > MCMPY_PUBKEY_SIZE) {
        return -1;
    }
    for (int i = 0; i < k->contact_count; i++) {
        if (memcmp(k->contacts[i].pubkey, prefix, prefix_len) == 0) {
            if (out) {
                *out = k->contacts[i];
            }
            return 0;
        }
    }
    return -1;
}

int mcmpy_kernel_contact_set_meta(mcmpy_kernel_t *k, const uint8_t pubkey[MCMPY_PUBKEY_SIZE],
                                  const uint8_t *out_path, size_t out_path_cap, uint8_t out_path_len,
                                  int32_t lat, int32_t lon, uint32_t last_advert) {
    if (!kernel_valid(k) || !pubkey) {
        return -1;
    }
    mcmpy_contact_t *found = NULL;
    for (int i = 0; i < k->contact_count; i++) {
        if (memcmp(k->contacts[i].pubkey, pubkey, MCMPY_PUBKEY_SIZE) == 0) {
            found = &k->contacts[i];
            break;
        }
    }
    if (!found) {
        return -1;
    }
    if (out_path_len == 0xFF) {
        found->out_path_len = 0xFF;
        memset(found->out_path, 0, sizeof(found->out_path));
    } else {
        if (out_path_len >= 0xC0) {
            return -1;
        }
        size_t hash_size = (size_t)(out_path_len >> 6) + 1;
        size_t count = (size_t)(out_path_len & 0x3F);
        size_t bytes = hash_size * count;
        if (bytes > MCMPY_MAX_PATH || bytes > out_path_cap || (bytes && !out_path)) {
            return -1;
        }
        found->out_path_len = out_path_len;
        memset(found->out_path, 0, sizeof(found->out_path));
        if (bytes) {
            memcpy(found->out_path, out_path, bytes);
        }
    }
    found->lat = lat;
    found->lon = lon;
    found->last_advert = last_advert;
    return 0;
}

int mcmpy_kernel_contact_set_sync_since(mcmpy_kernel_t *k, const uint8_t pubkey[MCMPY_PUBKEY_SIZE],
                                        uint32_t sync_since) {
    if (!kernel_valid(k) || !pubkey || mcmpy_crypto_ed25519_is_small_order(pubkey)) {
        return -1;
    }
    for (int i = 0; i < k->contact_count; i++) {
        if (memcmp(k->contacts[i].pubkey, pubkey, MCMPY_PUBKEY_SIZE) == 0) {
            k->contacts[i].sync_since = sync_since;
            return 0;
        }
    }
    return -1;
}

int mcmpy_kernel_contact_set_lastmod(mcmpy_kernel_t *k, const uint8_t pubkey[MCMPY_PUBKEY_SIZE],
                                     uint32_t lastmod) {
    if (!kernel_valid(k) || !pubkey || mcmpy_crypto_ed25519_is_small_order(pubkey)) {
        return -1;
    }
    for (int i = 0; i < k->contact_count; i++) {
        if (memcmp(k->contacts[i].pubkey, pubkey, MCMPY_PUBKEY_SIZE) == 0) {
            k->contacts[i].lastmod = lastmod;
            return 0;
        }
    }
    return -1;
}

int mcmpy_kernel_contact_remove(mcmpy_kernel_t *k, const uint8_t *prefix, size_t prefix_len) {
    if (!kernel_valid(k) || !prefix || prefix_len == 0 || prefix_len > MCMPY_PUBKEY_SIZE) {
        return -1;
    }
    for (int i = 0; i < k->contact_count; i++) {
        if (memcmp(k->contacts[i].pubkey, prefix, prefix_len) == 0) {
            if (i + 1 < k->contact_count) {
                memmove(&k->contacts[i], &k->contacts[i + 1],
                        (size_t)(k->contact_count - i - 1) * sizeof(k->contacts[0]));
            }
            k->contact_count--;
            return 0;
        }
    }
    return -1;
}

/* Channels ----------------------------------------------------------------- */

int mcmpy_kernel_channel_add(mcmpy_kernel_t *k, const char *name, uint8_t hash, const uint8_t *psk, size_t psk_len) {
    if (!kernel_valid(k) || !name || !name[0] || psk_len > MCMPY_MAX_PSK || (psk_len && !psk)) {
        return -1;
    }
    for (int i = 0; i < k->channel_count; i++) {
        if (strncmp(k->channels[i].name, name, MCMPY_NAME_SIZE) == 0) {
            k->channels[i].hash = hash;
            k->channels[i].psk_len = (uint8_t)psk_len;
            if (psk_len) {
                memcpy(k->channels[i].psk, psk, psk_len);
            }
            return i;
        }
    }
    if (k->channel_count >= MCMPY_MAX_CHANNELS) {
        return -1;
    }
    if (channel_reserve(k, (uint16_t)(k->channel_count + 1)) != 0) {
        return -1;
    }
    channel_entry_t *c = &k->channels[k->channel_count];
    memset(c, 0, sizeof(*c));
    copy_str(c->name, sizeof(c->name), name);
    c->hash = hash;
    c->psk_len = (uint8_t)psk_len;
    if (psk_len) {
        memcpy(c->psk, psk, psk_len);
    }
    return k->channel_count++;
}

int mcmpy_kernel_channel_count(mcmpy_kernel_t *k) {
    return kernel_valid(k) ? k->channel_count : 0;
}

int mcmpy_kernel_channel_get(mcmpy_kernel_t *k, int idx, mcmpy_channel_t *out) {
    if (!kernel_valid(k) || !out || idx < 0 || idx >= k->channel_count) {
        return -1;
    }
    memset(out, 0, sizeof(*out));
    copy_str(out->name, sizeof(out->name), k->channels[idx].name);
    out->hash = k->channels[idx].hash;
    return 0;
}

int mcmpy_kernel_channel_find(mcmpy_kernel_t *k, const char *name, mcmpy_channel_t *out) {
    if (!kernel_valid(k) || !name) {
        return -1;
    }
    for (int i = 0; i < k->channel_count; i++) {
        if (strncmp(k->channels[i].name, name, MCMPY_NAME_SIZE) == 0) {
            if (out) {
                memset(out, 0, sizeof(*out));
                copy_str(out->name, sizeof(out->name), k->channels[i].name);
                out->hash = k->channels[i].hash;
            }
            return 0;
        }
    }
    return -1;
}

int mcmpy_kernel_channel_remove(mcmpy_kernel_t *k, const char *name) {
    if (!kernel_valid(k) || !name) {
        return -1;
    }
    for (int i = 0; i < k->channel_count; i++) {
        if (strncmp(k->channels[i].name, name, MCMPY_NAME_SIZE) == 0) {
            if (i + 1 < k->channel_count) {
                memmove(&k->channels[i], &k->channels[i + 1],
                        (size_t)(k->channel_count - i - 1) * sizeof(k->channels[0]));
            }
            k->channel_count--;
            return 0;
        }
    }
    return -1;
}


int mcmpy_kernel_channel_get_at(mcmpy_kernel_t *k, int idx, char *name, size_t name_cap, uint8_t *hash,
                                uint8_t *psk, size_t psk_cap, uint8_t *psk_len) {
    if (!kernel_valid(k) || idx < 0 || idx >= MCMPY_MAX_CHANNELS) {
        return -1;
    }
    if (idx >= k->channel_count) {
        if (name && name_cap) {
            name[0] = 0;
        }
        if (hash) {
            *hash = 0;
        }
        if (psk_len) {
            *psk_len = 0;
        }
        return -1;
    }
    channel_entry_t *c = &k->channels[idx];
    if (name && name_cap) {
        copy_str(name, name_cap, c->name);
    }
    if (hash) {
        *hash = c->hash;
    }
    if (psk_len) {
        *psk_len = c->psk_len;
    }
    if (psk && psk_cap) {
        size_t n = c->psk_len < psk_cap ? c->psk_len : psk_cap;
        if (n) {
            memcpy(psk, c->psk, n);
        }
    }
    return 0;
}

int mcmpy_kernel_channel_set_at(mcmpy_kernel_t *k, int idx, const char *name, const uint8_t *psk, size_t psk_len) {
    if (!kernel_valid(k) || idx < 0 || idx >= MCMPY_MAX_CHANNELS || !name ||
        psk_len > MCMPY_MAX_PSK || (psk_len && !psk)) {
        return -1;
    }
    if (channel_reserve(k, (uint16_t)(idx + 1)) != 0) {
        return -1;
    }
    while (k->channel_count <= idx) {
        channel_entry_t *blank = &k->channels[k->channel_count];
        memset(blank, 0, sizeof(*blank));
        blank->name[0] = 0;
        k->channel_count++;
    }
    channel_entry_t *c = &k->channels[idx];
    memset(c, 0, sizeof(*c));
    if (!name[0]) {
        return 0; /* clear slot */
    }
    copy_str(c->name, sizeof(c->name), name);
    c->psk_len = (uint8_t)psk_len;
    if (psk_len) {
        memcpy(c->psk, psk, psk_len);
        uint8_t digest[32];
        mcmpy_sha256(psk, psk_len, digest);
        c->hash = digest[0];
    } else {
        c->hash = 0;
    }
    return 0;
}

/* Key/value store ---------------------------------------------------------- */

int mcmpy_kernel_kv_set(mcmpy_kernel_t *k, const char *key, const uint8_t *val, size_t len) {
    if (!kernel_valid(k) || !key || !key[0] || strlen(key) >= MCMPY_KV_KEY_SIZE || len > MCMPY_KV_VALUE_SIZE ||
        (len && !val)) {
        return -1;
    }
    for (int i = 0; i < k->kv_count; i++) {
        if (strcmp(k->kv[i].key, key) == 0) {
            if (len) {
                memcpy(k->kv[i].value, val, len);
            }
            k->kv[i].len = (uint16_t)len;
            return 0;
        }
    }
    if (k->kv_count >= MCMPY_MAX_KV) {
        return -1;
    }
    if (kv_reserve(k, (uint16_t)(k->kv_count + 1)) != 0) {
        return -1;
    }
    kv_entry_t *e = &k->kv[k->kv_count++];
    memset(e, 0, sizeof(*e));
    copy_str(e->key, sizeof(e->key), key);
    if (len) {
        memcpy(e->value, val, len);
    }
    e->len = (uint16_t)len;
    return 0;
}

int mcmpy_kernel_kv_get(mcmpy_kernel_t *k, const char *key, uint8_t *out, size_t cap) {
    if (!kernel_valid(k) || !key) {
        return -1;
    }
    for (int i = 0; i < k->kv_count; i++) {
        if (strcmp(k->kv[i].key, key) == 0) {
            size_t len = k->kv[i].len;
            if (out && cap) {
                size_t n = len < cap ? len : cap;
                if (n) {
                    memcpy(out, k->kv[i].value, n);
                }
            }
            return (int)len;
        }
    }
    return -1;
}

int mcmpy_kernel_kv_del(mcmpy_kernel_t *k, const char *key) {
    if (!kernel_valid(k) || !key) {
        return -1;
    }
    for (int i = 0; i < k->kv_count; i++) {
        if (strcmp(k->kv[i].key, key) == 0) {
            if (i + 1 < k->kv_count) {
                memmove(&k->kv[i], &k->kv[i + 1], (size_t)(k->kv_count - i - 1) * sizeof(k->kv[0]));
            }
            k->kv_count--;
            return 0;
        }
    }
    return -1;
}

int mcmpy_kernel_kv_count(mcmpy_kernel_t *k) {
    return kernel_valid(k) ? k->kv_count : 0;
}

int mcmpy_kernel_kv_key_at(mcmpy_kernel_t *k, int idx, char *out, size_t cap) {
    if (!kernel_valid(k) || !out || cap == 0 || idx < 0 || idx >= k->kv_count) {
        return -1;
    }
    copy_str(out, cap, k->kv[idx].key);
    return 0;
}

void mcmpy_kernel_stats(mcmpy_kernel_t *k, mcmpy_stats_t *out) {
    if (!out) {
        return;
    }
    if (!kernel_valid(k)) {
        memset(out, 0, sizeof(*out));
        return;
    }
    *out = k->stats;
    uint32_t queued = 0;
    for (uint16_t i = 0; i < k->outbound_cap; i++) {
        if (k->outbound[i].used) {
            queued++;
        }
    }
    out->tx_queue_len = queued;
}

void mcmpy_kernel_reset_stats(mcmpy_kernel_t *k) {
    if (kernel_valid(k)) {
        memset(&k->stats, 0, sizeof(k->stats));
    }
}

void mcmpy_kernel_diag(const mcmpy_kernel_t *k, mcmpy_diag_t *out) {
    if (!out) {
        return;
    }
    memset(out, 0, sizeof(*out));
    if (!kernel_valid(k)) {
        return;
    }
    uint32_t timer_active = 0;
    for (uint16_t i = 0; i < k->timer_count; i++) {
        if (k->timers[i].active) {
            timer_active++;
        }
    }
    uint32_t outbound_used = 0;
    for (uint16_t i = 0; i < k->outbound_cap; i++) {
        if (k->outbound[i].used) {
            outbound_used++;
        }
    }
    out->kernel_bytes = (uint32_t)sizeof(struct mcmpy_kernel);
    out->table_bytes = (uint32_t)(
        (size_t)k->contact_cap * sizeof(mcmpy_contact_t) +
        (size_t)k->channel_cap * sizeof(channel_entry_t) +
        (size_t)k->kv_cap * sizeof(kv_entry_t) +
        (size_t)k->timer_cap * sizeof(mcmpy_timer_t) +
        (size_t)k->ev_cap * sizeof(mcmpy_event_t) +
        (size_t)k->outbound_cap * sizeof(outbound_t) +
        (size_t)k->dedup_cap * sizeof(dedup_slot_t));
    out->contact_count = k->contact_count;
    out->contact_cap = k->contact_cap;
    out->contact_limit = MCMPY_MAX_CONTACTS;
    out->channel_count = k->channel_count;
    out->channel_cap = k->channel_cap;
    out->channel_limit = MCMPY_MAX_CHANNELS;
    out->kv_count = k->kv_count;
    out->kv_cap = k->kv_cap;
    out->kv_limit = MCMPY_MAX_KV;
    out->timer_active = timer_active;
    out->timer_slots = k->timer_count;
    out->timer_cap = k->timer_cap;
    out->timer_limit = MCMPY_MAX_TIMERS;
    out->event_count = k->ev_count;
    out->event_cap = k->ev_cap;
    out->event_limit = MCMPY_MAX_EVENTS;
    out->outbound_count = outbound_used;
    out->outbound_cap = k->outbound_cap;
    out->outbound_limit = MCMPY_MAX_OUTBOUND;
    out->dedup_count = k->dedup_count;
    out->dedup_cap = k->dedup_cap;
    out->dedup_cursor = k->dedup_next;
    out->dedup_limit = MCMPY_DEDUP_SLOTS;
}

/* State snapshot ----------------------------------------------------------- */

#define MCMPY_SNAP_VERSION 5
#define MCMPY_SNAP_MAGIC "MCMP"

typedef struct {
    uint8_t *buf;
    const uint8_t *src;
    size_t len;
    size_t pos;
    size_t cap;
    int writing;
} snap_cursor_t;

static int snap_put(snap_cursor_t *c, const void *data, size_t n) {
    if (c->writing) {
        if (c->buf) {
            if (c->pos + n > c->cap) {
                return -1;
            }
            memcpy(c->buf + c->pos, data, n);
        }
    }
    c->pos += n;
    return 0;
}

static int snap_u8(snap_cursor_t *c, uint8_t v) {
    return snap_put(c, &v, 1);
}

static int snap_u16(snap_cursor_t *c, uint16_t v) {
    uint8_t b[2] = {(uint8_t)(v & 0xFF), (uint8_t)(v >> 8)};
    return snap_put(c, b, 2);
}

static int snap_u32(snap_cursor_t *c, uint32_t v) {
    uint8_t b[4] = {(uint8_t)(v & 0xFF), (uint8_t)((v >> 8) & 0xFF), (uint8_t)((v >> 16) & 0xFF),
                    (uint8_t)(v >> 24)};
    return snap_put(c, b, 4);
}

static int snap_get(snap_cursor_t *c, void *out, size_t n) {
    if (c->writing) {
        return -1;
    }
    if (c->pos + n > c->len) {
        return -1;
    }
    if (out) {
        memcpy(out, c->src + c->pos, n);
    }
    c->pos += n;
    return 0;
}

static int snap_get_u8(snap_cursor_t *c, uint8_t *v) {
    return snap_get(c, v, 1);
}

static int snap_get_u16(snap_cursor_t *c, uint16_t *v) {
    uint8_t b[2];
    if (snap_get(c, b, 2) != 0) {
        return -1;
    }
    *v = (uint16_t)(b[0] | (b[1] << 8));
    return 0;
}

static int snap_get_u32(snap_cursor_t *c, uint32_t *v) {
    uint8_t b[4];
    if (snap_get(c, b, 4) != 0) {
        return -1;
    }
    *v = (uint32_t)b[0] | ((uint32_t)b[1] << 8) | ((uint32_t)b[2] << 16) | ((uint32_t)b[3] << 24);
    return 0;
}

static int snap_i32(snap_cursor_t *c, int32_t v) {
    return snap_u32(c, (uint32_t)v);
}

static int snap_get_i32(snap_cursor_t *c, int32_t *v) {
    uint32_t tmp;
    if (snap_get_u32(c, &tmp) != 0) {
        return -1;
    }
    *v = (int32_t)tmp;
    return 0;
}

static int valid_out_path_len(uint8_t encoded) {
    if (encoded == 0xFF) {
        return 1;
    }
    if (encoded >= 0xC0) {
        return 0;
    }
    size_t hash_size = (size_t)(encoded >> 6) + 1;
    size_t count = (size_t)(encoded & 0x3F);
    return hash_size * count <= MCMPY_MAX_PATH;
}

static int snap_walk(snap_cursor_t *c, const mcmpy_kernel_t *k, mcmpy_kernel_t *dst) {
    static const uint8_t magic[4] = {'M', 'C', 'M', 'P'};
    if (c->writing) {
        if (snap_put(c, magic, 4) != 0 || snap_u8(c, MCMPY_SNAP_VERSION) != 0 ||
            snap_put(c, k->seed, 32) != 0 || snap_u8(c, k->has_priv) != 0 ||
            snap_put(c, k->pubkey, MCMPY_PUBKEY_SIZE) != 0 ||
            snap_put(c, k->ed_priv, MCMPY_CRYPTO_PRIV_SIZE) != 0 ||
            snap_put(c, k->name, MCMPY_NAME_SIZE) != 0 || snap_u32(c, k->freq_khz) != 0 ||
            snap_u32(c, k->bw_hz) != 0 || snap_u8(c, k->sf) != 0 || snap_u8(c, k->cr) != 0 ||
            snap_u16(c, k->preamble_len) != 0 ||
            snap_u8(c, k->contact_count) != 0 || snap_u8(c, k->channel_count) != 0 ||
            snap_u8(c, k->kv_count) != 0) {
            return -1;
        }
        for (int i = 0; i < k->contact_count; i++) {
            const mcmpy_contact_t *ct = &k->contacts[i];
            if (snap_put(c, ct->pubkey, MCMPY_PUBKEY_SIZE) != 0 ||
                snap_put(c, ct->name, MCMPY_NAME_SIZE) != 0 || snap_u8(c, ct->type) != 0 ||
                snap_u8(c, ct->flags) != 0 || snap_u32(c, ct->last_seen) != 0 ||
                snap_put(c, ct->out_path, MCMPY_MAX_PATH) != 0 || snap_u8(c, ct->out_path_len) != 0 ||
                snap_i32(c, ct->lat) != 0 || snap_i32(c, ct->lon) != 0 ||
                snap_u32(c, ct->last_advert) != 0 || snap_u32(c, ct->sync_since) != 0 ||
                snap_u32(c, ct->lastmod) != 0) {
                return -1;
            }
        }
        for (int i = 0; i < k->channel_count; i++) {
            const channel_entry_t *ch = &k->channels[i];
            if (snap_put(c, ch->name, MCMPY_NAME_SIZE) != 0 || snap_u8(c, ch->hash) != 0 ||
                snap_u8(c, ch->psk_len) != 0 || snap_put(c, ch->psk, ch->psk_len) != 0) {
                return -1;
            }
        }
        for (int i = 0; i < k->kv_count; i++) {
            const kv_entry_t *e = &k->kv[i];
            size_t klen = strlen(e->key);
            if (snap_u8(c, (uint8_t)klen) != 0 || snap_put(c, e->key, klen) != 0 ||
                snap_u16(c, e->len) != 0 || snap_put(c, e->value, e->len) != 0) {
                return -1;
            }
        }
        return 0;
    }

    uint8_t got_magic[4], version;
    uint8_t seed[32], has_priv, pubkey[MCMPY_PUBKEY_SIZE], ed_priv[MCMPY_CRYPTO_PRIV_SIZE];
    uint8_t name[MCMPY_NAME_SIZE];
    uint32_t freq = 0, bw = 0, last_seen = 0, last_advert = 0, sync_since = 0, lastmod = 0;
    int32_t lat = 0, lon = 0;
    uint8_t sf = 0, cr = 0, cc = 0, hc = 0, kc = 0;
    uint16_t preamble = 0;
    if (snap_get(c, got_magic, 4) != 0 || memcmp(got_magic, magic, 4) != 0 ||
        snap_get_u8(c, &version) != 0 || version != MCMPY_SNAP_VERSION ||
        snap_get(c, seed, 32) != 0 || snap_get_u8(c, &has_priv) != 0 || has_priv > 1 ||
        snap_get(c, pubkey, MCMPY_PUBKEY_SIZE) != 0 || snap_get(c, ed_priv, sizeof(ed_priv)) != 0 ||
        snap_get(c, name, MCMPY_NAME_SIZE) != 0 ||
        snap_get_u32(c, &freq) != 0 || snap_get_u32(c, &bw) != 0 || snap_get_u8(c, &sf) != 0 ||
        snap_get_u8(c, &cr) != 0 || snap_get_u16(c, &preamble) != 0 ||
        snap_get_u8(c, &cc) != 0 || snap_get_u8(c, &hc) != 0 || snap_get_u8(c, &kc) != 0) {
        return -1;
    }
    if (cc > MCMPY_MAX_CONTACTS || kc > MCMPY_MAX_KV ||
        bw == 0 || sf < 5 || sf > 12 || cr < 5 || cr > 8 || preamble == 0) {
        return -1;
    }
    if (has_priv) {
        uint8_t derived_pub[MCMPY_PUBKEY_SIZE];
        mcmpy_crypto_ed25519_public(ed_priv, derived_pub);
        if (memcmp(derived_pub, pubkey, MCMPY_PUBKEY_SIZE) != 0) {
            return -1;
        }
    }
    /* First pass: validate every entry and the exact total length. */
    for (int i = 0; i < cc; i++) {
        uint8_t tmp[MCMPY_PUBKEY_SIZE + MCMPY_NAME_SIZE + MCMPY_MAX_PATH];
        uint8_t t, f, out_len;
        if (snap_get(c, tmp, MCMPY_PUBKEY_SIZE + MCMPY_NAME_SIZE) != 0 || snap_get_u8(c, &t) != 0 ||
            snap_get_u8(c, &f) != 0 || snap_get_u32(c, &last_seen) != 0 ||
            snap_get(c, tmp, MCMPY_MAX_PATH) != 0 || snap_get_u8(c, &out_len) != 0 ||
            !valid_out_path_len(out_len) || snap_get_i32(c, &lat) != 0 || snap_get_i32(c, &lon) != 0 ||
            snap_get_u32(c, &last_advert) != 0 || snap_get_u32(c, &sync_since) != 0 ||
            snap_get_u32(c, &lastmod) != 0) {
            return -1;
        }
    }
    for (int i = 0; i < hc; i++) {
        uint8_t chname[MCMPY_NAME_SIZE], hash, psk_len;
        if (snap_get(c, chname, sizeof(chname)) != 0 || snap_get_u8(c, &hash) != 0 ||
            snap_get_u8(c, &psk_len) != 0 || psk_len > MCMPY_MAX_PSK || snap_get(c, NULL, psk_len) != 0) {
            return -1;
        }
    }
    for (int i = 0; i < kc; i++) {
        uint8_t klen = 0;
        uint16_t vlen = 0;
        if (snap_get_u8(c, &klen) != 0 || klen == 0 || klen >= MCMPY_KV_KEY_SIZE ||
            snap_get(c, NULL, klen) != 0 || snap_get_u16(c, &vlen) != 0 || vlen > MCMPY_KV_VALUE_SIZE ||
            snap_get(c, NULL, vlen) != 0) {
            return -1;
        }
    }
    if (c->pos != c->len) {
        return -1;
    }
    if (!dst) {
        return 0;
    }
    /* Second pass: apply to the destination kernel. */
    c->pos = 0;
    if (snap_get(c, got_magic, 4) != 0 || snap_get_u8(c, &version) != 0 ||
        snap_get(c, dst->seed, 32) != 0 || snap_get_u8(c, &dst->has_priv) != 0 ||
        snap_get(c, dst->pubkey, MCMPY_PUBKEY_SIZE) != 0 ||
        snap_get(c, dst->ed_priv, sizeof(dst->ed_priv)) != 0 ||
        snap_get(c, dst->name, MCMPY_NAME_SIZE) != 0 ||
        snap_get_u32(c, &dst->freq_khz) != 0 || snap_get_u32(c, &dst->bw_hz) != 0 ||
        snap_get_u8(c, &dst->sf) != 0 || snap_get_u8(c, &dst->cr) != 0 ||
        snap_get_u16(c, &dst->preamble_len) != 0 ||
        snap_get_u8(c, &dst->contact_count) != 0 || snap_get_u8(c, &dst->channel_count) != 0 ||
        snap_get_u8(c, &dst->kv_count) != 0) {
        return -1;
    }
    dst->name[MCMPY_NAME_SIZE - 1] = 0;
    if (!dst->has_priv) {
        memset(dst->ed_priv, 0, sizeof(dst->ed_priv));
    }
    if (contact_reserve(dst, dst->contact_count) != 0) {
        return -1;
    }
    if (channel_reserve(dst, dst->channel_count) != 0) {
        return -1;
    }
    if (kv_reserve(dst, dst->kv_count) != 0) {
        return -1;
    }
    for (int i = 0; i < dst->contact_count; i++) {
        mcmpy_contact_t *ct = &dst->contacts[i];
        if (snap_get(c, ct->pubkey, MCMPY_PUBKEY_SIZE) != 0 ||
            snap_get(c, ct->name, MCMPY_NAME_SIZE) != 0 || snap_get_u8(c, &ct->type) != 0 ||
            snap_get_u8(c, &ct->flags) != 0 || snap_get_u32(c, &ct->last_seen) != 0 ||
            snap_get(c, ct->out_path, MCMPY_MAX_PATH) != 0 || snap_get_u8(c, &ct->out_path_len) != 0 ||
            snap_get_i32(c, &ct->lat) != 0 || snap_get_i32(c, &ct->lon) != 0 ||
            snap_get_u32(c, &ct->last_advert) != 0 || snap_get_u32(c, &ct->sync_since) != 0 ||
            snap_get_u32(c, &ct->lastmod) != 0) {
            return -1;
        }
        ct->name[MCMPY_NAME_SIZE - 1] = 0;
    }
    for (int i = 0; i < dst->channel_count; i++) {
        channel_entry_t *ch = &dst->channels[i];
        if (snap_get(c, ch->name, MCMPY_NAME_SIZE) != 0 || snap_get_u8(c, &ch->hash) != 0 ||
            snap_get_u8(c, &ch->psk_len) != 0 || snap_get(c, ch->psk, ch->psk_len) != 0) {
            return -1;
        }
        ch->name[MCMPY_NAME_SIZE - 1] = 0;
    }
    for (int i = 0; i < dst->kv_count; i++) {
        kv_entry_t *e = &dst->kv[i];
        uint8_t klen = 0;
        uint16_t vlen = 0;
        if (snap_get_u8(c, &klen) != 0 || snap_get(c, e->key, klen) != 0 || snap_get_u16(c, &vlen) != 0 ||
            snap_get(c, e->value, vlen) != 0) {
            return -1;
        }
        e->key[klen] = 0;
        e->len = vlen;
    }
    return 0;
}

int mcmpy_kernel_save(const mcmpy_kernel_t *k, uint8_t *buf, size_t cap) {
    if (!kernel_valid(k)) {
        return -1;
    }
    snap_cursor_t c;
    memset(&c, 0, sizeof(c));
    c.writing = 1;
    c.buf = buf;
    c.cap = cap;
    if (snap_walk(&c, k, NULL) != 0) {
        return -1;
    }
    if (!buf) {
        return (int)c.pos;
    }
    return (int)c.pos;
}

int mcmpy_kernel_load(mcmpy_kernel_t *k, const uint8_t *buf, size_t len) {
    if (!kernel_valid(k) || !buf || len == 0) {
        return -1;
    }
    snap_cursor_t c;
    memset(&c, 0, sizeof(c));
    c.src = buf;
    c.len = len;
    if (snap_walk(&c, NULL, NULL) != 0) {
        return -1;
    }
    c.pos = 0;
    if (snap_walk(&c, NULL, k) != 0) {
        return -1;
    }
    /* Restoring replaces node state; drop transient dedup/outbound/event data
     * from whatever identity was active before the load. */
    if (k->dedup) {
        memset(k->dedup, 0, (size_t)k->dedup_cap * sizeof(*k->dedup));
    }
    k->dedup_count = 0;
    k->dedup_next = 0;
    if (k->outbound) {
        memset(k->outbound, 0, (size_t)k->outbound_cap * sizeof(*k->outbound));
    }
    k->ev_head = 0;
    k->ev_tail = 0;
    k->ev_count = 0;
    return 0;
}
