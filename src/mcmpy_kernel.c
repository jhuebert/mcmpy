#include "mcmpy.h"

#include <math.h>
#include <stdlib.h>
#include <string.h>

#define MCMPY_KERNEL_MAGIC 0x4D434D50u /* "MCMP" */
#define MCMPY_MAX_PSK 32

typedef struct {
    uint8_t used;
    uint32_t due_ms;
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

struct mcmpy_kernel {
    uint32_t magic;

    uint8_t pubkey[MCMPY_PUBKEY_SIZE];
    char name[MCMPY_NAME_SIZE];

    uint32_t freq_khz;
    uint32_t bw_hz;
    uint8_t sf;
    uint8_t cr;

    mcmpy_tx_fn tx_cb;
    void *tx_ctx;
    mcmpy_gate_fn gate_cb;
    void *gate_ctx;

    mcmpy_stats_t stats;

    uint8_t dedup[MCMPY_DEDUP_SLOTS][MCMPY_MAX_HASH];
    uint8_t dedup_used[MCMPY_DEDUP_SLOTS];
    uint16_t dedup_next;

    mcmpy_event_t events[MCMPY_MAX_EVENTS];
    uint16_t ev_head;
    uint16_t ev_tail;
    uint16_t ev_count;

    outbound_t outbound[MCMPY_MAX_OUTBOUND];
    uint32_t tx_seq;

    mcmpy_timer_t timers[MCMPY_MAX_TIMERS];
    uint32_t next_timer_id;

    mcmpy_contact_t contacts[MCMPY_MAX_CONTACTS];
    uint8_t contact_count;

    channel_entry_t channels[MCMPY_MAX_CHANNELS];
    uint8_t channel_count;

    kv_entry_t kv[MCMPY_MAX_KV];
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
    }
    return k;
}

void mcmpy_kernel_destroy(mcmpy_kernel_t *k) {
    if (!k) {
        return;
    }
    k->magic = 0;
    free(k);
}

static int kernel_valid(const mcmpy_kernel_t *k) {
    return k && k->magic == MCMPY_KERNEL_MAGIC;
}

void mcmpy_kernel_set_identity(mcmpy_kernel_t *k, const uint8_t pubkey[MCMPY_PUBKEY_SIZE], const char *name) {
    if (!kernel_valid(k)) {
        return;
    }
    if (pubkey) {
        memcpy(k->pubkey, pubkey, MCMPY_PUBKEY_SIZE);
    }
    copy_str(k->name, sizeof(k->name), name);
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
    }
    if (cr >= 5 && cr <= 8) {
        k->cr = cr;
    }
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

static int push_event(mcmpy_kernel_t *k, const mcmpy_event_t *ev) {
    if (k->ev_count >= MCMPY_MAX_EVENTS) {
        k->stats.events_dropped++;
        return 0;
    }
    k->events[k->ev_head] = *ev;
    k->ev_head = (uint16_t)((k->ev_head + 1) % MCMPY_MAX_EVENTS);
    k->ev_count++;
    return 1;
}

int mcmpy_kernel_pop_event(mcmpy_kernel_t *k, mcmpy_event_t *out) {
    if (!kernel_valid(k) || !out || k->ev_count == 0) {
        return 0;
    }
    *out = k->events[k->ev_tail];
    k->ev_tail = (uint16_t)((k->ev_tail + 1) % MCMPY_MAX_EVENTS);
    k->ev_count--;
    return 1;
}

static void emit_packet_event(mcmpy_kernel_t *k, uint8_t type, uint8_t flags, const mcmpy_packet_t *pkt,
                              const uint8_t *raw, size_t raw_len, int16_t snr_q4, int16_t rssi,
                              uint32_t now_ms, uint32_t detail) {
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

static int dedup_seen(mcmpy_kernel_t *k, const uint8_t hash[MCMPY_MAX_HASH]) {
    for (uint16_t i = 0; i < MCMPY_DEDUP_SLOTS; i++) {
        if (k->dedup_used[i] && memcmp(k->dedup[i], hash, MCMPY_MAX_HASH) == 0) {
            return 1;
        }
    }
    return 0;
}

static void dedup_mark(mcmpy_kernel_t *k, const uint8_t hash[MCMPY_MAX_HASH]) {
    uint16_t idx = k->dedup_next;
    memcpy(k->dedup[idx], hash, MCMPY_MAX_HASH);
    k->dedup_used[idx] = 1;
    k->dedup_next = (uint16_t)((idx + 1) % MCMPY_DEDUP_SLOTS);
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
        if (!dedup_seen(k, hash)) {
            dedup_mark(k, hash);
        }
    }
    for (int i = 0; i < MCMPY_MAX_OUTBOUND; i++) {
        if (!k->outbound[i].used) {
            outbound_t *o = &k->outbound[i];
            o->used = 1;
            o->due_ms = now_ms + delay_ms;
            o->priority = priority;
            o->seq = ++k->tx_seq;
            o->len = (uint16_t)len;
            memcpy(o->frame, frame, len);
            return 0;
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
        return MCMPY_RX_INVALID;
    }

    uint8_t hash[MCMPY_MAX_HASH];
    mcmpy_packet_hash(&pkt, hash);
    if (dedup_seen(k, hash)) {
        k->stats.rx_dup++;
        return MCMPY_RX_DUPLICATE;
    }
    dedup_mark(k, hash);
    k->stats.rx_valid++;

    uint8_t route = mcmpy_packet_route(&pkt);
    uint8_t payload_type = mcmpy_packet_payload_type(&pkt);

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

    if (route == MCMPY_ROUTE_FLOOD || route == MCMPY_ROUTE_TRANSPORT_FLOOD) {
        uint8_t hash_size = mcmpy_packet_path_hash_size(&pkt);
        uint8_t count = mcmpy_packet_path_hash_count(&pkt);
        if (pkt.header != 0xFF && (count + 1) * hash_size <= MCMPY_MAX_PATH) {
            if (mcmpy_packet_append_path_hash(&pkt, k->pubkey, hash_size)) {
                uint8_t out_raw[MCMPY_MAX_FRAME];
                int out_len = mcmpy_packet_write(&pkt, out_raw, sizeof(out_raw));
                if (out_len > 0) {
                    uint32_t airtime = mcmpy_lora_airtime_ms(k->bw_hz, k->sf, k->cr, len);
                    double snr_db = (double)snr_q4 / 4.0;
                    double score = (snr_db + 20.0) / 25.0;
                    if (score < 0.0) {
                        score = 0.0;
                    } else if (score > 1.0) {
                        score = 1.0;
                    }
                    double d = (pow(10.0, 0.85 - score) - 1.0) * (double)airtime;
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

    if (route == MCMPY_ROUTE_DIRECT || route == MCMPY_ROUTE_TRANSPORT_DIRECT) {
        uint8_t hash_size = mcmpy_packet_path_hash_size(&pkt);
        if (mcmpy_packet_consume_path_hash(&pkt, k->pubkey, hash_size)) {
            uint8_t out_raw[MCMPY_MAX_FRAME];
            int out_len = mcmpy_packet_write(&pkt, out_raw, sizeof(out_raw));
            if (out_len > 0 && queue_outbound(k, now_ms, out_raw, (size_t)out_len, 0, 0) == 0) {
                k->stats.rx_forwarded++;
                k->stats.rx_direct_forwarded++;
                emit_packet_event(k, MCMPY_EVENT_RX, MCMPY_RX_FLAG_FORWARDED | MCMPY_RX_FLAG_DIRECT_FORWARDED, &pkt, frame,
                                  len, snr_q4, rssi, now_ms, 0);
                return MCMPY_RX_OK;
            }
            k->stats.rx_local++;
            emit_packet_event(k, MCMPY_EVENT_RX, MCMPY_RX_FLAG_LOCAL, &pkt, frame, len, snr_q4, rssi, now_ms, 0);
            return MCMPY_RX_QUEUE_FULL;
        }
        k->stats.rx_local++;
        emit_packet_event(k, MCMPY_EVENT_RX, MCMPY_RX_FLAG_LOCAL, &pkt, frame, len, snr_q4, rssi, now_ms, 0);
        return MCMPY_RX_LOCAL;
    }

    k->stats.rx_local++;
    emit_packet_event(k, MCMPY_EVENT_RX, MCMPY_RX_FLAG_LOCAL, &pkt, frame, len, snr_q4, rssi, now_ms, 0);
    return MCMPY_RX_LOCAL;
}

static void tick_timers(mcmpy_kernel_t *k, uint32_t now_ms) {
    for (int i = 0; i < MCMPY_MAX_TIMERS; i++) {
        mcmpy_timer_t *t = &k->timers[i];
        if (!t->active || t->due_ms > now_ms) {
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

static void tick_outbound(mcmpy_kernel_t *k, uint32_t now_ms) {
    for (;;) {
        int best = -1;
        for (int i = 0; i < MCMPY_MAX_OUTBOUND; i++) {
            outbound_t *o = &k->outbound[i];
            if (!o->used || o->due_ms > now_ms) {
                continue;
            }
            if (best < 0) {
                best = i;
            } else {
                outbound_t *b = &k->outbound[best];
                if (o->due_ms < b->due_ms ||
                    (o->due_ms == b->due_ms && (o->priority < b->priority ||
                                                (o->priority == b->priority && o->seq < b->seq)))) {
                    best = i;
                }
            }
        }
        if (best < 0) {
            break;
        }
        outbound_t o = k->outbound[best];
        k->outbound[best].used = 0;

        uint32_t airtime = mcmpy_lora_airtime_ms(k->bw_hz, k->sf, k->cr, o.len);
        k->stats.tx_total++;
        k->stats.tx_bytes += o.len;
        k->stats.tx_airtime_ms += airtime;

        if (k->tx_cb) {
            k->tx_cb(k->tx_ctx, o.frame, o.len, airtime);
        }

        mcmpy_packet_t pkt;
        if (mcmpy_packet_parse(o.frame, o.len, &pkt) == 0) {
            emit_packet_event(k, MCMPY_EVENT_TX, 0, &pkt, o.frame, o.len, 0, 0, now_ms, airtime);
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

uint32_t mcmpy_kernel_timer_add(mcmpy_kernel_t *k, uint32_t now_ms, uint32_t delay_ms, uint32_t period_ms) {
    if (!kernel_valid(k)) {
        return 0;
    }
    for (int i = 0; i < MCMPY_MAX_TIMERS; i++) {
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
    return 0;
}

void mcmpy_kernel_timer_cancel(mcmpy_kernel_t *k, uint32_t timer_id) {
    if (!kernel_valid(k) || timer_id == 0) {
        return;
    }
    for (int i = 0; i < MCMPY_MAX_TIMERS; i++) {
        if (k->timers[i].active && k->timers[i].id == timer_id) {
            k->timers[i].active = 0;
            return;
        }
    }
}

/* Contacts ----------------------------------------------------------------- */

int mcmpy_kernel_contact_add(mcmpy_kernel_t *k, const uint8_t pubkey[MCMPY_PUBKEY_SIZE], const char *name,
                             uint8_t type, uint8_t flags, uint32_t now_ms) {
    if (!kernel_valid(k) || !pubkey) {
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
    if (k->contact_count >= MCMPY_MAX_CONTACTS) {
        return -1;
    }
    mcmpy_contact_t *c = &k->contacts[k->contact_count];
    memset(c, 0, sizeof(*c));
    memcpy(c->pubkey, pubkey, MCMPY_PUBKEY_SIZE);
    copy_str(c->name, sizeof(c->name), name);
    c->type = type;
    c->flags = flags;
    c->last_seen = now_ms;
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
}

void mcmpy_kernel_reset_stats(mcmpy_kernel_t *k) {
    if (kernel_valid(k)) {
        memset(&k->stats, 0, sizeof(k->stats));
    }
}
