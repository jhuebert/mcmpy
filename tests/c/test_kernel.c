#include "mcmpy.h"
#include "mcmpy_crypto.h"
#include "mcmpy_sha256.h"

#include <stdio.h>
#include <stdlib.h>
#include <string.h>

static int failures = 0;
#define CHECK(cond)                                                               \
    do {                                                                          \
        if (!(cond)) {                                                            \
            fprintf(stderr, "FAIL %s:%d: %s\n", __FILE__, __LINE__, #cond);       \
            failures++;                                                           \
        }                                                                         \
    } while (0)

typedef struct {
    int count;
    uint8_t last[MCMPY_MAX_FRAME];
    size_t last_len;
    uint32_t last_airtime;
} tx_capture_t;

static void tx_cb(void *ctx, const uint8_t *frame, size_t len, uint32_t airtime_ms, uint8_t priority) {
    (void)priority;
    tx_capture_t *cap = (tx_capture_t *)ctx;
    cap->count++;
    cap->last_len = len;
    cap->last_airtime = airtime_ms;
    memcpy(cap->last, frame, len);
}

static int drop_gate(void *ctx, const uint8_t *frame, size_t len, int16_t snr_q4, int16_t rssi,
                     uint8_t route, uint8_t payload_type, uint32_t timestamp_ms) {
    (void)frame;
    (void)len;
    (void)snr_q4;
    (void)rssi;
    (void)route;
    (void)payload_type;
    (void)timestamp_ms;
    (*(int *)ctx)++;
    return MCMPY_ACTION_DROP;
}

static size_t build_packet(uint8_t *out, uint8_t route, uint8_t payload_type, const uint8_t *path,
                           size_t path_bytes, uint8_t hash_size, const uint8_t *payload, size_t payload_len) {
    mcmpy_packet_t pkt;
    memset(&pkt, 0, sizeof(pkt));
    pkt.header = (uint8_t)((route & 3) | ((payload_type & 0x0F) << 2));
    pkt.payload_len = (uint16_t)payload_len;
    memcpy(pkt.payload, payload, payload_len);
    if (path_bytes) {
        pkt.path_len = (uint8_t)(((hash_size - 1) << 6) | (path_bytes / hash_size));
        memcpy(pkt.path, path, path_bytes);
    }
    int len = mcmpy_packet_write(&pkt, out, MCMPY_MAX_FRAME);
    return len < 0 ? 0 : (size_t)len;
}

static void test_sha256(void) {
    uint8_t out[32];
    mcmpy_sha256((const uint8_t *)"abc", 3, out);
    const uint8_t expect[32] = {0xba, 0x78, 0x16, 0xbf, 0x8f, 0x01, 0xcf, 0xea, 0x41, 0x41, 0x40, 0xde,
                                0x5d, 0xae, 0x22, 0x23, 0xb0, 0x03, 0x61, 0xa3, 0x96, 0x17, 0x7a, 0x9c,
                                0xb4, 0x10, 0xff, 0x61, 0xf2, 0x00, 0x15, 0xad};
    CHECK(memcmp(out, expect, 32) == 0);
}

static void test_packet(void) {
    uint8_t raw[MCMPY_MAX_FRAME];
    uint8_t path[3] = {0x11, 0x22, 0x33};
    uint8_t payload[4] = {0xDE, 0xAD, 0xBE, 0xEF};
    size_t len = build_packet(raw, MCMPY_ROUTE_FLOOD, MCMPY_PAYLOAD_RAW_CUSTOM, path, 3, 1, payload, 4);
    CHECK(len == 1 + 1 + 3 + 4);
    mcmpy_packet_t pkt;
    CHECK(mcmpy_packet_parse(raw, len, &pkt) == 0);
    CHECK(mcmpy_packet_route(&pkt) == MCMPY_ROUTE_FLOOD);
    CHECK(mcmpy_packet_payload_type(&pkt) == MCMPY_PAYLOAD_RAW_CUSTOM);
    CHECK(mcmpy_packet_path_hash_size(&pkt) == 1);
    CHECK(mcmpy_packet_path_hash_count(&pkt) == 3);
    CHECK(mcmpy_packet_path_bytes(&pkt) == 3);
    CHECK(pkt.payload_len == 4 && memcmp(pkt.payload, payload, 4) == 0);

    /* 2-byte path hashes */
    uint8_t path2[4] = {0xAA, 0xBB, 0xCC, 0xDD};
    len = build_packet(raw, MCMPY_ROUTE_FLOOD, MCMPY_PAYLOAD_TXT_MSG, path2, 4, 2, payload, 4);
    CHECK(len == 1 + 1 + 4 + 4);
    CHECK(mcmpy_packet_parse(raw, len, &pkt) == 0);
    CHECK(mcmpy_packet_path_hash_size(&pkt) == 2);
    CHECK(mcmpy_packet_path_hash_count(&pkt) == 2);

    /* transport codes */
    memset(&pkt, 0, sizeof(pkt));
    pkt.header = (uint8_t)(MCMPY_ROUTE_TRANSPORT_FLOOD | (MCMPY_PAYLOAD_RAW_CUSTOM << 2));
    pkt.transport_codes[0] = 0x1234;
    pkt.transport_codes[1] = 0xABCD;
    pkt.payload_len = 1;
    pkt.payload[0] = 0x42;
    len = (size_t)mcmpy_packet_write(&pkt, raw, sizeof(raw));
    CHECK(len == 1 + 4 + 1 + 1);
    CHECK(mcmpy_packet_parse(raw, len, &pkt) == 0);
    CHECK(pkt.transport_codes[0] == 0x1234 && pkt.transport_codes[1] == 0xABCD);
    CHECK(pkt.payload_len == 1 && pkt.payload[0] == 0x42);

    /* invalid: empty / truncated / bad hash size */
    CHECK(mcmpy_packet_parse(raw, 0, &pkt) != 0);
    CHECK(mcmpy_packet_parse(raw, 3, &pkt) != 0);
    uint8_t bad[3] = {MCMPY_ROUTE_FLOOD, 0xC0, 0x01}; /* hash size 4 is reserved */
    CHECK(mcmpy_packet_parse(bad, sizeof(bad), &pkt) != 0);

    /* hash is deterministic and matches payload type + payload */
    uint8_t h1[MCMPY_MAX_HASH], h2[MCMPY_MAX_HASH];
    mcmpy_packet_t p1;
    memset(&p1, 0, sizeof(p1));
    p1.header = (uint8_t)(MCMPY_ROUTE_FLOOD | (MCMPY_PAYLOAD_RAW_CUSTOM << 2));
    p1.payload_len = 2;
    p1.payload[0] = 1;
    p1.payload[1] = 2;
    mcmpy_packet_hash(&p1, h1);
    p1.path_len = 1; /* path does not affect packet hash for non-TRACE */
    mcmpy_packet_hash(&p1, h2);
    CHECK(memcmp(h1, h2, MCMPY_MAX_HASH) == 0);
    /* Reserved payload versions are rejected. */
    uint8_t ver_raw[4] = {0x40, 0x00, 0x01, 0x02};
    mcmpy_packet_t ver_pkt;
    CHECK(mcmpy_packet_parse(ver_raw, sizeof(ver_raw), &ver_pkt) != 0);
}

static void test_path_ops(void) {
    mcmpy_packet_t pkt;
    memset(&pkt, 0, sizeof(pkt));
    uint8_t h1[1] = {0xA1};
    uint8_t h2[1] = {0xA2};
    CHECK(mcmpy_packet_append_path_hash(&pkt, h1, 1) == 1);
    CHECK(mcmpy_packet_append_path_hash(&pkt, h2, 1) == 1);
    CHECK(mcmpy_packet_path_hash_count(&pkt) == 2);
    CHECK(pkt.path[0] == 0xA1 && pkt.path[1] == 0xA2);
    CHECK(mcmpy_packet_consume_path_hash(&pkt, h1, 1) == 1);
    CHECK(mcmpy_packet_path_hash_count(&pkt) == 1);
    CHECK(pkt.path[0] == 0xA2);
    CHECK(mcmpy_packet_consume_path_hash(&pkt, h1, 1) == 0);

    memset(&pkt, 0, sizeof(pkt));
    pkt.path_len = (2 << 6); /* 3-byte hashes */
    uint8_t h3[3] = {1, 2, 3};
    CHECK(mcmpy_packet_append_path_hash(&pkt, h3, 3) == 1);
    CHECK(mcmpy_packet_append_path_hash(&pkt, h3, 1) == 0);
    CHECK(mcmpy_packet_path_hash_count(&pkt) == 1);
}

static void test_airtime(void) {
    uint32_t t = mcmpy_lora_airtime_ms(62500, 8, 5, 8, 50);
    CHECK(t > 200 && t < 500);
    CHECK(mcmpy_lora_airtime_ms(0, 8, 5, 8, 50) == 0);
    CHECK(mcmpy_lora_airtime_ms(62500, 8, 5, 0, 50) == 0);
    CHECK(mcmpy_lora_airtime_ms(250000, 7, 5, 8, 50) < mcmpy_lora_airtime_ms(62500, 8, 5, 8, 50));
    CHECK(mcmpy_lora_airtime_ms(62500, 8, 5, 16, 50) > mcmpy_lora_airtime_ms(62500, 8, 5, 8, 50));
}

static void test_kernel_forwarding(void) {
    mcmpy_kernel_t *k = mcmpy_kernel_create();
    CHECK(k != NULL);
    uint8_t pub[32];
    memset(pub, 0xAA, sizeof(pub));
    mcmpy_kernel_set_identity(k, pub, "node-a");
    mcmpy_kernel_set_radio(k, 869618, 62500, 8, 5);

    tx_capture_t cap;
    memset(&cap, 0, sizeof(cap));
    mcmpy_kernel_set_tx_cb(k, tx_cb, &cap);

    uint8_t raw[MCMPY_MAX_FRAME];
    uint8_t payload[5] = {'h', 'e', 'l', 'l', 'o'};
    size_t len = build_packet(raw, MCMPY_ROUTE_FLOOD, MCMPY_PAYLOAD_RAW_CUSTOM, NULL, 0, 1, payload, 5);
    int status = mcmpy_kernel_rx_frame(k, 1000, raw, len, -40, -50);
    CHECK(status == MCMPY_RX_OK);

    mcmpy_event_t ev;
    CHECK(mcmpy_kernel_pop_event(k, &ev) == 1);
    CHECK(ev.type == MCMPY_EVENT_RX);
    CHECK(ev.flags == MCMPY_RX_FLAG_FORWARDED);
    CHECK(ev.route == MCMPY_ROUTE_FLOOD);
    CHECK(ev.payload_type == MCMPY_PAYLOAD_RAW_CUSTOM);
    CHECK(ev.raw_len == len);
    uint32_t delay = ev.detail;
    CHECK(delay > 0);

    mcmpy_kernel_tick(k, 1000 + delay - 1);
    CHECK(cap.count == 0);
    mcmpy_kernel_tick(k, 1000 + delay);
    CHECK(cap.count == 1);
    CHECK(cap.last_len == len + 1);
    mcmpy_packet_t forwarded;
    CHECK(mcmpy_packet_parse(cap.last, cap.last_len, &forwarded) == 0);
    CHECK(mcmpy_packet_path_hash_count(&forwarded) == 1);
    CHECK(forwarded.path[0] == 0xAA);
    CHECK(mcmpy_kernel_pop_event(k, &ev) == 1);
    CHECK(ev.type == MCMPY_EVENT_TX);
    CHECK(ev.detail == cap.last_airtime);

    /* duplicate is reported to RX logging/observers, but not forwarded */
    status = mcmpy_kernel_rx_frame(k, 2000, raw, len, -40, -50);
    CHECK(status == MCMPY_RX_DUPLICATE);
    CHECK(mcmpy_kernel_pop_event(k, &ev) == 1);
    CHECK(ev.type == MCMPY_EVENT_RX && ev.flags == MCMPY_RX_FLAG_DUPLICATE);
    CHECK(ev.raw_len == len);
    mcmpy_kernel_tick(k, 40000);
    CHECK(cap.count == 1);

    mcmpy_stats_t st;
    mcmpy_kernel_stats(k, &st);
    CHECK(st.rx_total == 2);
    CHECK(st.rx_valid == 1);
    CHECK(st.rx_dup == 1);
    CHECK(st.rx_forwarded == 1);
    CHECK(st.tx_total == 1);

    /* gate drop */
    int gate_calls = 0;
    mcmpy_kernel_set_gate_cb(k, drop_gate, &gate_calls);
    uint8_t payload2[3] = {1, 2, 3};
    len = build_packet(raw, MCMPY_ROUTE_FLOOD, MCMPY_PAYLOAD_RAW_CUSTOM, NULL, 0, 1, payload2, 3);
    status = mcmpy_kernel_rx_frame(k, 5000, raw, len, 0, -50);
    CHECK(status == MCMPY_RX_DROPPED_GATE);
    CHECK(gate_calls == 1);
    CHECK(mcmpy_kernel_pop_event(k, &ev) == 1);
    CHECK(ev.type == MCMPY_EVENT_RX && ev.flags == MCMPY_RX_FLAG_DROPPED_GATE);
    mcmpy_kernel_tick(k, 60000);
    CHECK(cap.count == 1);

    mcmpy_kernel_destroy(k);
}

static void test_kernel_duty_hops_loop(void) {
    mcmpy_kernel_t *k = mcmpy_kernel_create();
    CHECK(k != NULL);
    uint8_t pub[32];
    memset(pub, 0xAA, sizeof(pub));
    mcmpy_kernel_set_identity(k, pub, "node-a");
    mcmpy_kernel_set_radio(k, 869618, 62500, 8, 5);
    tx_capture_t cap;
    memset(&cap, 0, sizeof(cap));
    mcmpy_kernel_set_tx_cb(k, tx_cb, &cap);

    uint8_t raw[MCMPY_MAX_FRAME];
    uint8_t payload[3] = {1, 2, 3};
    mcmpy_event_t ev;

    /* Flood hop limit: hops >= flood_max (2) is not forwarded. */
    mcmpy_kernel_set_flood_limits(k, 2, 64, 8);
    uint8_t path2[2] = {0x11, 0x22};
    size_t len = build_packet(raw, MCMPY_ROUTE_FLOOD, MCMPY_PAYLOAD_RAW_CUSTOM, path2, 2, 1, payload, 3);
    CHECK(mcmpy_kernel_rx_frame(k, 1000, raw, len, -40, -50) == MCMPY_RX_LOCAL);
    CHECK(mcmpy_kernel_pop_event(k, &ev) == 1 && ev.type == MCMPY_EVENT_RX);
    /* hops=1 still forwards. */
    uint8_t path1[1] = {0x11};
    payload[0] = 2;
    len = build_packet(raw, MCMPY_ROUTE_FLOOD, MCMPY_PAYLOAD_RAW_CUSTOM, path1, 1, 1, payload, 3);
    CHECK(mcmpy_kernel_rx_frame(k, 1100, raw, len, -40, -50) == MCMPY_RX_OK);
    CHECK(mcmpy_kernel_pop_event(k, &ev) == 1);
    mcmpy_kernel_tick(k, 1100 + ev.detail);
    CHECK(cap.count == 1);
    CHECK(mcmpy_kernel_pop_event(k, &ev) == 1 && ev.type == MCMPY_EVENT_TX);

    /* Advert hop limit: advert packets stop at flood_max_advert (1). */
    mcmpy_kernel_set_flood_limits(k, 64, 64, 1);
    len = build_packet(raw, MCMPY_ROUTE_FLOOD, MCMPY_PAYLOAD_ADVERT, path1, 1, 1, payload, 3);
    CHECK(mcmpy_kernel_rx_frame(k, 1200, raw, len, -40, -50) == MCMPY_RX_LOCAL);
    CHECK(mcmpy_kernel_pop_event(k, &ev) == 1);
    mcmpy_kernel_tick(k, 60000);
    CHECK(cap.count == 1);

    /* Loop detection (strict): own hash already in path -> not forwarded. */
    mcmpy_kernel_set_flood_limits(k, 64, 64, 8);
    mcmpy_kernel_set_loop_detect(k, 3);
    uint8_t ownpath[1] = {0xAA};
    payload[0] = 4;
    len = build_packet(raw, MCMPY_ROUTE_FLOOD, MCMPY_PAYLOAD_RAW_CUSTOM, ownpath, 1, 1, payload, 3);
    CHECK(mcmpy_kernel_rx_frame(k, 1300, raw, len, -40, -50) == MCMPY_RX_LOCAL);
    CHECK(mcmpy_kernel_pop_event(k, &ev) == 1);
    /* Off: same shape forwards again (different payload avoids dedup). */
    mcmpy_kernel_set_loop_detect(k, 0);
    payload[0] = 9;
    len = build_packet(raw, MCMPY_ROUTE_FLOOD, MCMPY_PAYLOAD_RAW_CUSTOM, ownpath, 1, 1, payload, 3);
    CHECK(mcmpy_kernel_rx_frame(k, 1400, raw, len, -40, -50) == MCMPY_RX_OK);
    CHECK(mcmpy_kernel_pop_event(k, &ev) == 1);
    mcmpy_kernel_tick(k, 1400 + ev.detail);
    CHECK(cap.count == 2);

    /* Duty-cycle budget: af=3599 gives a 1000 ms budget per hour window.
     * Packets emit until the budget drops below half their airtime, then
     * hold queued until the window refills. */
    mcmpy_kernel_set_airtime_factor(k, 3599.0f);
    int emitted = 0;
    int held = 0;
    for (int i = 0; i < 30; i++) {
        uint8_t p = (uint8_t)(0xC0 + i);
        CHECK(mcmpy_kernel_send_packet(k, 100000, MCMPY_ROUTE_FLOOD, MCMPY_PAYLOAD_RAW_CUSTOM, &p, 1, NULL, 0, 1, 0) == 0);
        int before = cap.count;
        mcmpy_kernel_tick(k, 100000);
        if (cap.count == before) {
            held = 1;
            break;
        }
        emitted++;
    }
    CHECK(held && emitted > 0 && emitted < 30);
    int held_count = cap.count;
    mcmpy_kernel_tick(k, 100000 + 3600000u);
    CHECK(cap.count == held_count); /* stale queued packet expires */
    mcmpy_kernel_set_airtime_factor(k, 0.0f);

    mcmpy_kernel_destroy(k);
}

static void test_kernel_direct_and_limits(void) {
    mcmpy_kernel_t *k = mcmpy_kernel_create();
    uint8_t pub[32];
    memset(pub, 0xBB, sizeof(pub));
    mcmpy_kernel_set_identity(k, pub, "node-b");
    tx_capture_t cap;
    memset(&cap, 0, sizeof(cap));
    mcmpy_kernel_set_tx_cb(k, tx_cb, &cap);

    uint8_t raw[MCMPY_MAX_FRAME];
    uint8_t path[2] = {0xBB, 0xCC};
    uint8_t payload[3] = {9, 8, 7};
    size_t len = build_packet(raw, MCMPY_ROUTE_DIRECT, MCMPY_PAYLOAD_TXT_MSG, path, 2, 1, payload, 3);
    int status = mcmpy_kernel_rx_frame(k, 100, raw, len, 0, -40);
    CHECK(status == MCMPY_RX_OK);
    mcmpy_event_t ev;
    CHECK(mcmpy_kernel_pop_event(k, &ev) == 1);
    CHECK(ev.flags & MCMPY_RX_FLAG_DIRECT_FORWARDED);
    mcmpy_kernel_tick(k, 100);
    CHECK(cap.count == 1);
    CHECK(mcmpy_kernel_pop_event(k, &ev) == 1);
    CHECK(ev.type == MCMPY_EVENT_TX);
    mcmpy_packet_t fwd;
    CHECK(mcmpy_packet_parse(cap.last, cap.last_len, &fwd) == 0);
    CHECK(mcmpy_packet_path_hash_count(&fwd) == 1 && fwd.path[0] == 0xCC);

    /* Transit direct not addressed to us: seen by raw observers, not local. */
    uint8_t path_other[2] = {0xDD, 0xEE};
    uint8_t payload_other[3] = {6, 5, 4};
    len = build_packet(raw, MCMPY_ROUTE_DIRECT, MCMPY_PAYLOAD_TXT_MSG, path_other, 2, 1, payload_other, 3);
    status = mcmpy_kernel_rx_frame(k, 200, raw, len, 0, -40);
    CHECK(status == MCMPY_RX_TRANSIT);
    CHECK(mcmpy_kernel_pop_event(k, &ev) == 1);
    CHECK(ev.flags == MCMPY_RX_FLAG_TRANSIT);
    mcmpy_kernel_tick(k, 300);
    CHECK(cap.count == 1);

    /* Overhearing a longer route variant must not poison dedup for the
     * self-stripped copy this node is the next hop for. */
    uint8_t path_overheard[3] = {0xEE, 0xBB, 0xCC};
    len = build_packet(raw, MCMPY_ROUTE_DIRECT, MCMPY_PAYLOAD_TXT_MSG, path_overheard, 3, 1,
                       payload_other, 3);
    CHECK(mcmpy_kernel_rx_frame(k, 310, raw, len, 0, -40) == MCMPY_RX_TRANSIT);
    CHECK(mcmpy_kernel_pop_event(k, &ev) == 1 && ev.flags == MCMPY_RX_FLAG_TRANSIT);
    uint8_t path_owned[2] = {0xBB, 0xCC};
    len = build_packet(raw, MCMPY_ROUTE_DIRECT, MCMPY_PAYLOAD_TXT_MSG, path_owned, 2, 1,
                       payload_other, 3);
    CHECK(mcmpy_kernel_rx_frame(k, 311, raw, len, 0, -40) == MCMPY_RX_OK);
    CHECK(mcmpy_kernel_pop_event(k, &ev) == 1 && (ev.flags & MCMPY_RX_FLAG_DIRECT_FORWARDED));
    mcmpy_kernel_tick(k, 311);
    CHECK(cap.count == 2);
    CHECK(mcmpy_kernel_pop_event(k, &ev) == 1 && ev.type == MCMPY_EVENT_TX);
    /* A genuine duplicate of the copy we own is still suppressed. */
    CHECK(mcmpy_kernel_rx_frame(k, 312, raw, len, 0, -40) == MCMPY_RX_DUPLICATE);
    CHECK(mcmpy_kernel_pop_event(k, &ev) == 1 && ev.flags == MCMPY_RX_FLAG_DUPLICATE);

    /* send_packet queues and transmits */
    CHECK(mcmpy_kernel_send_packet(k, 400, MCMPY_ROUTE_FLOOD, MCMPY_PAYLOAD_RAW_CUSTOM, payload, 3, NULL, 0, 1, 10) == 0);
    mcmpy_kernel_tick(k, 405);
    CHECK(cap.count == 2);
    mcmpy_kernel_tick(k, 410);
    CHECK(cap.count == 3);
    CHECK(mcmpy_kernel_pop_event(k, &ev) == 1);
    CHECK(ev.type == MCMPY_EVENT_TX);

    /* invalid frame */
    uint8_t junk[2] = {0, 0};
    CHECK(mcmpy_kernel_rx_frame(k, 500, junk, sizeof(junk), 0, 0) == MCMPY_RX_INVALID);
    mcmpy_kernel_destroy(k);
}

static void test_timers_and_state(void) {
    mcmpy_kernel_t *k = mcmpy_kernel_create();
    uint8_t pub[32];
    memset(pub, 0xCC, sizeof(pub));
    mcmpy_kernel_set_identity(k, pub, "node-c");

    uint32_t t1 = mcmpy_kernel_timer_add(k, 1000, 100, 0);
    uint32_t t2 = mcmpy_kernel_timer_add(k, 1000, 50, 200);
    CHECK(t1 != 0 && t2 != 0 && t1 != t2);
    CHECK(mcmpy_kernel_next_due_delay_ms(k, 1000) == 50);
    mcmpy_event_t ev;
    mcmpy_kernel_tick(k, 1049);
    CHECK(mcmpy_kernel_pop_event(k, &ev) == 0);
    mcmpy_kernel_tick(k, 1050);
    CHECK(mcmpy_kernel_pop_event(k, &ev) == 1);
    CHECK(ev.type == MCMPY_EVENT_TIMER && ev.detail == t2);
    mcmpy_kernel_tick(k, 1100);
    CHECK(mcmpy_kernel_pop_event(k, &ev) == 1);
    CHECK(ev.detail == t1);
    mcmpy_kernel_tick(k, 1250);
    CHECK(mcmpy_kernel_pop_event(k, &ev) == 1);
    CHECK(ev.detail == t2);
    mcmpy_kernel_timer_cancel(k, t2);
    mcmpy_kernel_tick(k, 1500);
    CHECK(mcmpy_kernel_pop_event(k, &ev) == 0);
    CHECK(mcmpy_kernel_next_due_delay_ms(k, 1500) == 0xFFFFFFFFu);

    /* Timers and outbound scheduling stay valid across 32-bit wrap. */
    uint32_t tw = mcmpy_kernel_timer_add(k, 0xFFFFFFF0u, 0x40u, 200u);
    CHECK(tw != 0);
    CHECK(mcmpy_kernel_next_due_delay_ms(k, 0xFFFFFFF0u) == 0x40);
    mcmpy_kernel_tick(k, 0x2Fu);
    CHECK(mcmpy_kernel_pop_event(k, &ev) == 0);
    CHECK(mcmpy_kernel_next_due_delay_ms(k, 0x2Fu) == 1);
    mcmpy_kernel_tick(k, 0x30u);
    CHECK(mcmpy_kernel_pop_event(k, &ev) == 1 && ev.detail == tw);
    CHECK(mcmpy_kernel_next_due_delay_ms(k, 0x30u) == 200);
    mcmpy_kernel_timer_cancel(k, tw);
    uint8_t wrap_payload[1] = {1};
    CHECK(mcmpy_kernel_send_packet(k, 0xFFFFFFF0u, MCMPY_ROUTE_FLOOD, MCMPY_PAYLOAD_RAW_CUSTOM,
                                   wrap_payload, 1, NULL, 0, 1, 0x40) == 0);
    CHECK(mcmpy_kernel_next_due_delay_ms(k, 0xFFFFFFF0u) == 0x40);
    mcmpy_kernel_tick(k, 0x2Fu);
    CHECK(mcmpy_kernel_pop_event(k, &ev) == 0);
    CHECK(mcmpy_kernel_next_due_delay_ms(k, 0x2Fu) == 1);
    mcmpy_kernel_tick(k, 0x30u);
    CHECK(mcmpy_kernel_pop_event(k, &ev) == 1 && ev.type == MCMPY_EVENT_TX);

    /* contacts */
    uint8_t cpub[32];
    memset(cpub, 0x12, sizeof(cpub));
    CHECK(mcmpy_kernel_contact_add(k, cpub, "alice", 1, 0, 100) == 0);
    CHECK(mcmpy_kernel_contact_count(k) == 1);
    mcmpy_contact_t c;
    CHECK(mcmpy_kernel_contact_get(k, 0, &c) == 0);
    CHECK(strcmp(c.name, "alice") == 0 && c.pubkey[0] == 0x12);
    uint8_t prefix[3] = {0x12, 0x12, 0x12};
    CHECK(mcmpy_kernel_contact_find_prefix(k, prefix, 3, &c) == 0);
    CHECK(strcmp(c.name, "alice") == 0);
    CHECK(mcmpy_kernel_contact_add(k, cpub, "alice2", 2, 1, 200) == 0);
    CHECK(mcmpy_kernel_contact_count(k) == 1);
    CHECK(mcmpy_kernel_contact_get(k, 0, &c) == 0 && strcmp(c.name, "alice2") == 0);
    CHECK(mcmpy_kernel_contact_remove(k, prefix, 3) == 0);
    CHECK(mcmpy_kernel_contact_count(k) == 0);

    /* channels */
    uint8_t psk[16];
    memset(psk, 0x55, sizeof(psk));
    CHECK(mcmpy_kernel_channel_add(k, "home", 0x42, psk, sizeof(psk)) == 0);
    CHECK(mcmpy_kernel_channel_count(k) == 1);
    mcmpy_channel_t ch;
    CHECK(mcmpy_kernel_channel_find(k, "home", &ch) == 0);
    CHECK(ch.hash == 0x42 && strcmp(ch.name, "home") == 0);
    CHECK(mcmpy_kernel_channel_remove(k, "home") == 0);
    CHECK(mcmpy_kernel_channel_count(k) == 0);

    /* kv */
    CHECK(mcmpy_kernel_kv_set(k, "mqtt.topic", (const uint8_t *)"home/mesh", 9) == 0);
    uint8_t buf[32];
    int n = mcmpy_kernel_kv_get(k, "mqtt.topic", buf, sizeof(buf));
    CHECK(n == 9 && memcmp(buf, "home/mesh", 9) == 0);
    CHECK(mcmpy_kernel_kv_set(k, "mqtt.topic", (const uint8_t *)"x", 1) == 0);
    CHECK(mcmpy_kernel_kv_get(k, "mqtt.topic", buf, sizeof(buf)) == 1);
    CHECK(mcmpy_kernel_kv_count(k) == 1);
    CHECK(mcmpy_kernel_kv_del(k, "mqtt.topic") == 0);
    CHECK(mcmpy_kernel_kv_get(k, "mqtt.topic", buf, sizeof(buf)) == -1);

    mcmpy_kernel_destroy(k);
}


static void test_snapshot(void) {
    mcmpy_kernel_t *k = mcmpy_kernel_create();
    uint8_t pub[32];
    memset(pub, 0x42, sizeof(pub));
    mcmpy_kernel_set_identity(k, pub, "snap-node");
    mcmpy_kernel_set_radio(k, 915000, 125000, 9, 6);
    uint8_t cpub[32];
    memset(cpub, 0x99, sizeof(cpub));
    CHECK(mcmpy_kernel_contact_add(k, cpub, "bob", 2, 1, 12345) == 0);
    uint8_t psk[16];
    memset(psk, 0x7A, sizeof(psk));
    CHECK(mcmpy_kernel_channel_add(k, "home", 0x55, psk, sizeof(psk)) == 0);
    CHECK(mcmpy_kernel_kv_set(k, "mqtt.topic", (const uint8_t *)"mesh/home", 9) == 0);
    CHECK(mcmpy_kernel_kv_set(k, "empty", NULL, 0) == 0);

    int need = mcmpy_kernel_save(k, NULL, 0);
    CHECK(need > 0);
    uint8_t buf[8192];
    CHECK(mcmpy_kernel_save(k, buf, 10) == -1);
    CHECK(mcmpy_kernel_save(k, buf, sizeof(buf)) == need);

    mcmpy_kernel_t *k2 = mcmpy_kernel_create();
    CHECK(mcmpy_kernel_load(k2, buf, (size_t)need) == 0);
    mcmpy_contact_t c;
    CHECK(mcmpy_kernel_contact_count(k2) == 1);
    CHECK(mcmpy_kernel_contact_get(k2, 0, &c) == 0);
    CHECK(strcmp(c.name, "bob") == 0 && c.type == 2 && c.flags == 1 && c.last_seen == 12345);
    mcmpy_channel_t ch;
    CHECK(mcmpy_kernel_channel_find(k2, "home", &ch) == 0 && ch.hash == 0x55);
    uint8_t vbuf[32];
    CHECK(mcmpy_kernel_kv_get(k2, "mqtt.topic", vbuf, sizeof(vbuf)) == 9);
    CHECK(memcmp(vbuf, "mesh/home", 9) == 0);
    CHECK(mcmpy_kernel_kv_get(k2, "empty", vbuf, sizeof(vbuf)) == 0);

    /* A bad snapshot must be rejected without changing existing state. */
    uint8_t bad[64];
    memcpy(bad, buf, 32);
    bad[0] = 'X';
    CHECK(mcmpy_kernel_load(k2, bad, 32) == -1);
    CHECK(mcmpy_kernel_contact_count(k2) == 1);
    CHECK(mcmpy_kernel_load(k2, buf, (size_t)need - 1) == -1);

    mcmpy_kernel_destroy(k2);
    mcmpy_kernel_destroy(k);
}


static void test_contact_limit(void) {
    mcmpy_kernel_t *k = mcmpy_kernel_create();
    CHECK(k != NULL);
    uint8_t seed[32], pub[MCMPY_PUBKEY_SIZE], priv[64];
    char name[16];
    for (int i = 0; i < MCMPY_MAX_CONTACTS; i++) {
        memset(seed, 0, sizeof(seed));
        seed[0] = (uint8_t)(i + 1);
        mcmpy_crypto_ed25519_keypair(seed, pub, priv);
        snprintf(name, sizeof(name), "c%03d", i);
        CHECK(mcmpy_kernel_contact_add(k, pub, name, 1, 0, (uint32_t)i) == i);
    }
    CHECK(mcmpy_kernel_contact_count(k) == MCMPY_MAX_CONTACTS);
    memset(seed, 0, sizeof(seed));
    seed[0] = 0xFF;
    mcmpy_crypto_ed25519_keypair(seed, pub, priv);
    CHECK(mcmpy_kernel_contact_add(k, pub, "overflow", 1, 0, 1) == -1);
    CHECK(mcmpy_kernel_contact_count(k) == MCMPY_MAX_CONTACTS);

    int need = mcmpy_kernel_save(k, NULL, 0);
    /* Snapshot v5 header size and contact record size. */
    const size_t header_len = 181;
    const size_t record_len = 155;
    size_t expected = header_len + (size_t)MCMPY_MAX_CONTACTS * record_len;
    CHECK(need == (int)expected);
    uint8_t *buf = (uint8_t *)malloc(expected);
    CHECK(buf != NULL);
    if (buf) {
        CHECK(mcmpy_kernel_save(k, buf, expected) == need);
        mcmpy_kernel_t *k2 = mcmpy_kernel_create();
        CHECK(k2 != NULL);
        CHECK(mcmpy_kernel_load(k2, buf, (size_t)need) == 0);
        CHECK(mcmpy_kernel_contact_count(k2) == MCMPY_MAX_CONTACTS);
        mcmpy_contact_t last;
        snprintf(name, sizeof(name), "c%03d", MCMPY_MAX_CONTACTS - 1);
        CHECK(mcmpy_kernel_contact_get(k2, MCMPY_MAX_CONTACTS - 1, &last) == 0 &&
              strcmp(last.name, name) == 0);
        /* A snapshot carrying more contacts than the cap is rejected during
         * validation without touching the destination kernel. */
        size_t over_len = expected + record_len;
        uint8_t *over = (uint8_t *)malloc(over_len);
        CHECK(over != NULL);
        if (over) {
            memcpy(over, buf, expected);
            /* Contact count byte precedes the contact records in snapshot v5. */
            over[header_len - 3] = (uint8_t)(MCMPY_MAX_CONTACTS + 1);
            memcpy(over + expected, buf + expected - record_len, record_len);
            CHECK(mcmpy_kernel_load(k2, over, over_len) == -1);
            CHECK(mcmpy_kernel_contact_count(k2) == MCMPY_MAX_CONTACTS);
            mcmpy_contact_t kept;
            CHECK(mcmpy_kernel_contact_get(k2, MCMPY_MAX_CONTACTS - 1, &kept) == 0 &&
                  strcmp(kept.name, name) == 0);
            free(over);
        }
        mcmpy_kernel_destroy(k2);
        free(buf);
    }
    mcmpy_kernel_destroy(k);
}

static int hex_eq(const uint8_t *buf, const char *hex, size_t n) {
    static const char *digits = "0123456789abcdef";
    for (size_t i = 0; i < n; i++) {
        if (digits[buf[i] >> 4] != hex[i * 2] || digits[buf[i] & 15] != hex[i * 2 + 1]) {
            return 0;
        }
    }
    return 1;
}

static void test_crypto(void) {
    /* AES-128 FIPS-197 vector. */
    uint8_t key[16], pt[16], ct[16], back[16];
    for (int i = 0; i < 16; i++) {
        key[i] = (uint8_t)i;
        pt[i] = (uint8_t)(i * 0x11);
    }
    CHECK(mcmpy_crypto_aes128_encrypt_block(key, pt, ct) == 0);
    CHECK(hex_eq(ct, "69c4e0d86a7b0430d8cdb78070b4c55a", 16));
    CHECK(mcmpy_crypto_aes128_decrypt_block(key, ct, back) == 0);
    CHECK(memcmp(back, pt, 16) == 0);

    /* HMAC-SHA256 RFC 4231 test case 2. */
    uint8_t mac[32];
    mcmpy_crypto_hmac_sha256((const uint8_t *)"Jefe", 4, (const uint8_t *)"what do ya want for nothing?", 28, mac);
    CHECK(hex_eq(mac, "5bdcc146bf60754e6a042426089575c75a003f089d2739839dec58b964ec3843", 32));

    /* encryptThenMAC / MACThenDecrypt roundtrip + tamper rejection. */
    uint8_t secret[32], src[21], enc[64], dec[64];
    for (int i = 0; i < 32; i++) {
        secret[i] = (uint8_t)(i + 1);
    }
    for (int i = 0; i < 21; i++) {
        src[i] = (uint8_t)('A' + i);
    }
    int elen = mcmpy_crypto_encrypt_then_mac(secret, src, sizeof(src), enc, sizeof(enc));
    CHECK(elen == 2 + 32);
    int dlen = mcmpy_crypto_mac_then_decrypt(secret, enc, (size_t)elen, dec, sizeof(dec));
    CHECK(dlen == 32 && memcmp(dec, src, sizeof(src)) == 0);
    enc[0] ^= 1;
    CHECK(mcmpy_crypto_mac_then_decrypt(secret, enc, (size_t)elen, dec, sizeof(dec)) == -1);
    enc[0] ^= 1;
    CHECK(mcmpy_crypto_mac_then_decrypt(secret, enc, (size_t)elen - 1, dec, sizeof(dec)) == -1);

    /* Ed25519 RFC 8032 test vector 1 (empty message). */
    uint8_t seed[32], pub[32], priv[64], sig[64];
    const char *seed_hex = "9d61b19deffd5a60ba844af492ec2cc44449c5697b326919703bac031cae7f60";
    for (int i = 0; i < 32; i++) {
        unsigned int b;
        sscanf(seed_hex + i * 2, "%2x", &b);
        seed[i] = (uint8_t)b;
    }
    mcmpy_crypto_ed25519_keypair(seed, pub, priv);
    CHECK(hex_eq(pub, "d75a980182b10ab7d54bfed3c964073a0ee172f3daa62325af021a68f707511a", 32));
    mcmpy_crypto_ed25519_sign(priv, pub, NULL, 0, sig);
    CHECK(hex_eq(sig, "e5564300c360ac729086e2cc806e828a84877f1eb8e5d974d873e06522490155"
                     "5fb8821590a33bacc61e39701cf9b46bd25bf5f0595bbe24655141438e7a100b", 64));
    CHECK(mcmpy_crypto_ed25519_verify(pub, NULL, 0, sig) == 1);
    sig[0] ^= 1;
    CHECK(mcmpy_crypto_ed25519_verify(pub, NULL, 0, sig) == 0);

    /* X25519 shared secret (libsodium reference vector for seeds 0x01*32, 0x02*32). */
    uint8_t seed1[32], seed2[32], pub1[32], pub2[32], priv1[64], priv2[64], ss1[32], ss2[32];
    memset(seed1, 1, 32);
    memset(seed2, 2, 32);
    mcmpy_crypto_ed25519_keypair(seed1, pub1, priv1);
    mcmpy_crypto_ed25519_keypair(seed2, pub2, priv2);
    CHECK(hex_eq(pub1, "8a88e3dd7409f195fd52db2d3cba5d72ca6709bf1d94121bf3748801b40f6f5c", 32));
    CHECK(hex_eq(pub2, "8139770ea87d175f56a35466c34c7ecccb8d8a91b4ee37a25df60f5b8fc9b394", 32));
    CHECK(mcmpy_crypto_ed25519_shared_secret(priv1, pub2, ss1) == 0);
    CHECK(mcmpy_crypto_ed25519_shared_secret(priv2, pub1, ss2) == 0);
    CHECK(hex_eq(ss1, "4181d7302557342bdb6d061c4b1eebea828ecb625c3368b7111680793307220b", 32));
    CHECK(memcmp(ss1, ss2, 32) == 0);
    CHECK(mcmpy_crypto_ed25519_is_small_order(pub1) == 0);

    /* Small-order Ed25519/ZephCore blacklist: signatures and ECDH refuse them. */
    static const char *small_hex[] = {
        "0000000000000000000000000000000000000000000000000000000000000000",
        "0100000000000000000000000000000000000000000000000000000000000000",
        "26e8958fc2b227b045c3f489f2ef98f0d5dfac05d3c63339b13802886d53fc05",
        "c7176a703d4dd84fba3c0b760d10670f2a2053fa2c39ccc64ec7fd7792ac037a",
        "ecffffffffffffffffffffffffffffffffffffffffffffffffffffffffffff7f",
        "edffffffffffffffffffffffffffffffffffffffffffffffffffffffffffff7f",
        "eeffffffffffffffffffffffffffffffffffffffffffffffffffffffffffff7f",
    };
    uint8_t zero_sig[64];
    memset(zero_sig, 0, sizeof(zero_sig));
    for (size_t si = 0; si < sizeof(small_hex) / sizeof(small_hex[0]); si++) {
        uint8_t bad_pub[32];
        for (int i = 0; i < 32; i++) {
            unsigned int b;
            sscanf(small_hex[si] + i * 2, "%2x", &b);
            bad_pub[i] = (uint8_t)b;
        }
        for (int sign = 0; sign < 2; sign++) {
            uint8_t enc[32];
            memcpy(enc, bad_pub, sizeof(enc));
            if (sign) enc[31] |= 0x80;
            CHECK(mcmpy_crypto_ed25519_is_small_order(enc) == 1);
            CHECK(mcmpy_crypto_ed25519_verify(enc, NULL, 0, zero_sig) == 0);
            memset(ss1, 0xAA, sizeof(ss1));
            CHECK(mcmpy_crypto_ed25519_shared_secret(priv1, enc, ss1) == -1);
        }
    }
}

static void test_kernel_identity(void) {
    mcmpy_kernel_t *k = mcmpy_kernel_create();
    uint8_t seed[32], peer_seed[32], peer_pub[32], peer_priv[64], sig[64], ss1[32], ss2[32];
    memset(seed, 0x33, sizeof(seed));
    memset(peer_seed, 0x44, sizeof(peer_seed));
    mcmpy_crypto_ed25519_keypair(peer_seed, peer_pub, peer_priv);
    CHECK(mcmpy_kernel_can_sign(k) == 0);
    mcmpy_kernel_set_identity_seed(k, seed, "signer");
    CHECK(mcmpy_kernel_can_sign(k) == 1);
    uint8_t pub[32], expected_pub[32], expected_priv[64];
    mcmpy_kernel_get_pubkey(k, pub);
    mcmpy_crypto_ed25519_keypair(seed, expected_pub, expected_priv);
    CHECK(memcmp(pub, expected_pub, 32) == 0);
    CHECK(mcmpy_kernel_sign(k, (const uint8_t *)"hello", 5, sig) == 0);
    CHECK(mcmpy_crypto_ed25519_verify(pub, (const uint8_t *)"hello", 5, sig) == 1);
    CHECK(mcmpy_kernel_shared_secret(k, peer_pub, ss1) == 0);
    CHECK(mcmpy_crypto_ed25519_shared_secret(peer_priv, expected_pub, ss2) == 0);
    CHECK(memcmp(ss1, ss2, 32) == 0);

    /* Snapshot preserves the seed so restored nodes can still sign. */
    int need = mcmpy_kernel_save(k, NULL, 0);
    CHECK(need > 0);
    uint8_t buf[8192];
    CHECK(mcmpy_kernel_save(k, buf, sizeof(buf)) == need);
    mcmpy_kernel_t *k2 = mcmpy_kernel_create();
    CHECK(mcmpy_kernel_load(k2, buf, (size_t)need) == 0);
    CHECK(mcmpy_kernel_can_sign(k2) == 1);
    uint8_t sig2[64];
    CHECK(mcmpy_kernel_sign(k2, (const uint8_t *)"hello", 5, sig2) == 0);
    CHECK(memcmp(sig, sig2, 64) == 0);

    /* Contact metadata survives snapshot roundtrip. */
    uint8_t cpub[32];
    memset(cpub, 0x77, 32);
    CHECK(mcmpy_kernel_contact_add(k, cpub, "meta", 1, 2, 50) == 0);
    uint8_t path[2] = {0xAA, 0xBB};
    CHECK(mcmpy_kernel_contact_set_meta(k, cpub, path, sizeof(path), 0x02, 123456, -654321, 777) == 0);
    CHECK(mcmpy_kernel_contact_set_meta(k, cpub, path, 1, 0x02, 123456, -654321, 777) == -1);
    CHECK(mcmpy_kernel_contact_set_sync_since(k, cpub, 888) == 0);
    need = mcmpy_kernel_save(k, NULL, 0);
    CHECK(mcmpy_kernel_save(k, buf, sizeof(buf)) == need);
    CHECK(mcmpy_kernel_load(k2, buf, (size_t)need) == 0);
    mcmpy_contact_t ct;
    CHECK(mcmpy_kernel_contact_find_prefix(k2, cpub, 32, &ct) == 0);
    CHECK(ct.out_path_len == 0x02 && ct.out_path[0] == 0xAA && ct.out_path[1] == 0xBB);
    CHECK(ct.lat == 123456 && ct.lon == -654321 && ct.last_advert == 777 && ct.sync_since == 888);
    mcmpy_kernel_destroy(k2);
    mcmpy_kernel_destroy(k);
}


static void test_lazy_kv_and_timers(void) {
    mcmpy_kernel_t *k = mcmpy_kernel_create();
    CHECK(k != NULL);
    char key[24];
    char val[32];
    uint8_t out[32];
    for (int i = 0; i < MCMPY_MAX_KV; i++) {
        snprintf(key, sizeof(key), "kv-%02d", i);
        snprintf(val, sizeof(val), "value-%02d", i);
        CHECK(mcmpy_kernel_kv_set(k, key, (const uint8_t *)val, strlen(val)) == 0);
    }
    CHECK(mcmpy_kernel_kv_count(k) == MCMPY_MAX_KV);
    CHECK(mcmpy_kernel_kv_set(k, "overflow", (const uint8_t *)"x", 1) == -1);
    CHECK(mcmpy_kernel_kv_set(k, "kv-10", (const uint8_t *)"updated", 7) == 0);
    CHECK(mcmpy_kernel_kv_count(k) == MCMPY_MAX_KV);
    CHECK(mcmpy_kernel_kv_get(k, "kv-10", out, sizeof(out)) == 7 && memcmp(out, "updated", 7) == 0);

    int need = mcmpy_kernel_save(k, NULL, 0);
    CHECK(need > 0);
    uint8_t *buf = (uint8_t *)malloc((size_t)need);
    CHECK(buf != NULL);
    if (buf) {
        CHECK(mcmpy_kernel_save(k, buf, (size_t)need) == need);
        mcmpy_kernel_t *k2 = mcmpy_kernel_create();
        CHECK(k2 != NULL);
        CHECK(mcmpy_kernel_load(k2, buf, (size_t)need) == 0);
        CHECK(mcmpy_kernel_kv_count(k2) == MCMPY_MAX_KV);
        CHECK(mcmpy_kernel_kv_get(k2, "kv-47", out, sizeof(out)) == 8 &&
              memcmp(out, "value-47", 8) == 0);
        CHECK(mcmpy_kernel_kv_del(k2, "kv-10") == 0);
        CHECK(mcmpy_kernel_kv_count(k2) == MCMPY_MAX_KV - 1);
        CHECK(mcmpy_kernel_kv_set(k2, "new-key", (const uint8_t *)"new", 3) == 0);
        CHECK(mcmpy_kernel_kv_count(k2) == MCMPY_MAX_KV);
        CHECK(mcmpy_kernel_kv_key_at(k2, 0, key, sizeof(key)) == 0);
        mcmpy_kernel_destroy(k2);
        free(buf);
    } else {
        mcmpy_kernel_destroy(k);
        return;
    }

    uint32_t tids[MCMPY_MAX_TIMERS];
    for (int i = 0; i < MCMPY_MAX_TIMERS; i++) {
        tids[i] = mcmpy_kernel_timer_add(k, 1000, 100, 0);
        CHECK(tids[i] != 0);
    }
    CHECK(mcmpy_kernel_timer_add(k, 1000, 100, 0) == 0);
    mcmpy_kernel_timer_cancel(k, tids[5]);
    CHECK(tids[5] != 0);
    CHECK(mcmpy_kernel_timer_add(k, 1000, 500, 0) != 0);
    CHECK(mcmpy_kernel_timer_add(k, 1000, 100, 0) == 0);
    mcmpy_kernel_destroy(k);
}

static void test_channel_growth(void) {
    mcmpy_kernel_t *k = mcmpy_kernel_create();
    CHECK(k != NULL);
    uint8_t psk[16];
    memset(psk, 0x3C, sizeof(psk));
    for (int i = 0; i < MCMPY_MAX_CHANNELS; i++) {
        char name[32];
        snprintf(name, sizeof(name), "chan-%03d", i);
        uint8_t hash = (uint8_t)((i * 7) & 0xFF);
        CHECK(mcmpy_kernel_channel_add(k, name, hash, psk, sizeof(psk)) == i);
    }
    CHECK(mcmpy_kernel_channel_count(k) == MCMPY_MAX_CHANNELS);
    CHECK(mcmpy_kernel_channel_add(k, "overflow", 1, psk, sizeof(psk)) == -1);
    mcmpy_channel_t ch;
    CHECK(mcmpy_kernel_channel_find(k, "chan-000", &ch) == 0 && ch.hash == 0);
    CHECK(mcmpy_kernel_channel_find(k, "chan-254", &ch) == 0 && ch.hash == (uint8_t)((254 * 7) & 0xFF));
    /* Updating an existing channel does not grow the table. */
    CHECK(mcmpy_kernel_channel_add(k, "chan-010", 0xEE, psk, sizeof(psk)) == 10);
    CHECK(mcmpy_kernel_channel_count(k) == MCMPY_MAX_CHANNELS);
    CHECK(mcmpy_kernel_channel_remove(k, "chan-010") == 0);
    CHECK(mcmpy_kernel_channel_count(k) == MCMPY_MAX_CHANNELS - 1);
    CHECK(mcmpy_kernel_channel_add(k, "refill", 0xEF, psk, sizeof(psk)) == MCMPY_MAX_CHANNELS - 1);

    int need = mcmpy_kernel_save(k, NULL, 0);
    CHECK(need > 0);
    uint8_t *buf = (uint8_t *)malloc((size_t)need);
    CHECK(buf != NULL);
    if (buf) {
        CHECK(mcmpy_kernel_save(k, buf, (size_t)need) == need);
        mcmpy_kernel_t *k2 = mcmpy_kernel_create();
        CHECK(k2 != NULL);
        CHECK(mcmpy_kernel_load(k2, buf, (size_t)need) == 0);
        CHECK(mcmpy_kernel_channel_count(k2) == MCMPY_MAX_CHANNELS);
        CHECK(mcmpy_kernel_channel_find(k2, "refill", &ch) == 0 && ch.hash == 0xEF);
        uint8_t out_psk[32];
        uint8_t out_len = 0;
        CHECK(mcmpy_kernel_channel_get_at(k2, 254, NULL, 0, NULL, out_psk, sizeof(out_psk), &out_len) == 0);
        CHECK(out_len == sizeof(psk) && memcmp(out_psk, psk, sizeof(psk)) == 0);
        mcmpy_kernel_destroy(k2);
        free(buf);
    }
    mcmpy_kernel_destroy(k);
}

static void test_event_mask(void) {
    mcmpy_kernel_t *k = mcmpy_kernel_create();
    uint8_t pub[32];
    memset(pub, 0xAA, sizeof(pub));
    mcmpy_kernel_set_identity(k, pub, "mask-node");
    tx_capture_t cap;
    memset(&cap, 0, sizeof(cap));
    mcmpy_kernel_set_tx_cb(k, tx_cb, &cap);

    mcmpy_kernel_set_event_mask(k, 0, 0);
    uint8_t raw[MCMPY_MAX_FRAME];
    size_t len = build_packet(raw, MCMPY_ROUTE_FLOOD, MCMPY_PAYLOAD_RAW_CUSTOM, NULL, 0, 1,
                              (const uint8_t *)"quiet", 5);
    CHECK(mcmpy_kernel_rx_frame(k, 0, raw, len, -20, -70) == MCMPY_RX_OK);
    mcmpy_event_t ev;
    CHECK(mcmpy_kernel_pop_event(k, &ev) == 0);
    /* Forwarding still happens even when events are masked. */
    mcmpy_kernel_tick(k, 30000);
    CHECK(cap.count == 1);
    CHECK(mcmpy_kernel_pop_event(k, &ev) == 0);

    /* Enabling a payload-type bit lets only that type through. */
    mcmpy_kernel_set_event_mask(k, 1u << MCMPY_PAYLOAD_GRP_TXT, 1);
    len = build_packet(raw, MCMPY_ROUTE_FLOOD, MCMPY_PAYLOAD_RAW_CUSTOM, NULL, 0, 1,
                       (const uint8_t *)"still-quiet", 11);
    CHECK(mcmpy_kernel_rx_frame(k, 30000, raw, len, -20, -70) == MCMPY_RX_OK);
    CHECK(mcmpy_kernel_pop_event(k, &ev) == 0);
    len = build_packet(raw, MCMPY_ROUTE_FLOOD, MCMPY_PAYLOAD_GRP_TXT, NULL, 0, 1,
                       (const uint8_t *)"\x42hello", 6);
    CHECK(mcmpy_kernel_rx_frame(k, 30000, raw, len, -20, -70) == MCMPY_RX_OK);
    CHECK(mcmpy_kernel_pop_event(k, &ev) == 1 && ev.type == MCMPY_EVENT_RX &&
          ev.payload_type == MCMPY_PAYLOAD_GRP_TXT);
    mcmpy_kernel_destroy(k);
}


static void test_lazy_pools_and_limits(void) {
    /* Caps are bounds for lazy heap tables, not static struct storage. */
    CHECK(mcmpy_kernel_size() < 4096);
    mcmpy_kernel_t *k = mcmpy_kernel_create();
    CHECK(k != NULL);
    uint8_t pub[32];
    memset(pub, 0x5A, sizeof(pub));
    mcmpy_kernel_set_identity(k, pub, "pool-node");
    mcmpy_kernel_set_forwarding(k, 0);
    mcmpy_kernel_set_event_mask(k, 1u << MCMPY_PAYLOAD_RAW_CUSTOM, 0);
    uint8_t raw[MCMPY_MAX_FRAME];

    /* Event ring grows past its initial 4 slots and keeps FIFO order. */
    for (int i = 0; i < 6; i++) {
        uint8_t payload[2] = {0xE0, (uint8_t)i};
        size_t len = build_packet(raw, MCMPY_ROUTE_FLOOD, MCMPY_PAYLOAD_RAW_CUSTOM, NULL, 0, 1, payload, 2);
        CHECK(mcmpy_kernel_rx_frame(k, 100 + (uint32_t)i, raw, len, -20, -70) == MCMPY_RX_LOCAL);
    }
    mcmpy_event_t ev;
    for (int i = 0; i < 6; i++) {
        CHECK(mcmpy_kernel_pop_event(k, &ev) == 1 && ev.type == MCMPY_EVENT_RX &&
              ev.timestamp_ms == 100 + (uint32_t)i);
    }
    CHECK(mcmpy_kernel_pop_event(k, &ev) == 0);

    /* The event ring keeps its ceiling and drops events past MCMPY_MAX_EVENTS. */
    for (int i = 0; i < MCMPY_MAX_EVENTS + 1; i++) {
        uint8_t payload[2] = {0xE1, (uint8_t)i};
        size_t len = build_packet(raw, MCMPY_ROUTE_FLOOD, MCMPY_PAYLOAD_RAW_CUSTOM, NULL, 0, 1, payload, 2);
        CHECK(mcmpy_kernel_rx_frame(k, 500 + (uint32_t)i, raw, len, -20, -70) == MCMPY_RX_LOCAL);
    }
    for (int i = 0; i < MCMPY_MAX_EVENTS; i++) {
        CHECK(mcmpy_kernel_pop_event(k, &ev) == 1 && ev.timestamp_ms == 500 + (uint32_t)i);
    }
    CHECK(mcmpy_kernel_pop_event(k, &ev) == 0);
    mcmpy_stats_t st;
    mcmpy_kernel_stats(k, &st);
    CHECK(st.events_dropped == 1);

    /* Outbound queue grows past its initial 2 slots; all frames stay queued. */
    for (int i = 0; i < 6; i++) {
        uint8_t payload[2] = {0xF0, (uint8_t)i};
        CHECK(mcmpy_kernel_send_packet(k, 200, MCMPY_ROUTE_FLOOD, MCMPY_PAYLOAD_RAW_CUSTOM, payload, 2,
                                       NULL, 0, 1, 500) == 0);
    }
    mcmpy_kernel_stats(k, &st);
    CHECK(st.tx_queue_len == 6);
    tx_capture_t cap;
    memset(&cap, 0, sizeof(cap));
    mcmpy_kernel_set_tx_cb(k, tx_cb, &cap);
    mcmpy_kernel_tick(k, 700);
    CHECK(cap.count == 6);

    /* Outbound queue stops at MCMPY_MAX_OUTBOUND and counts drops. */
    memset(&cap, 0, sizeof(cap));
    for (int i = 0; i < MCMPY_MAX_OUTBOUND + 1; i++) {
        uint8_t payload[2] = {0xF1, (uint8_t)i};
        int rc = mcmpy_kernel_send_packet(k, 2000, MCMPY_ROUTE_FLOOD, MCMPY_PAYLOAD_RAW_CUSTOM, payload, 2,
                                          NULL, 0, 1, 500);
        CHECK(rc == (i < MCMPY_MAX_OUTBOUND ? 0 : -1));
    }
    mcmpy_kernel_stats(k, &st);
    CHECK(st.tx_queue_len == MCMPY_MAX_OUTBOUND && st.tx_queue_drops == 1);
    mcmpy_kernel_tick(k, 2500);
    CHECK(cap.count == MCMPY_MAX_OUTBOUND);

    /* Dedup ring grows past its initial 16 slots and keeps old history. */
    mcmpy_kernel_set_event_mask(k, 0, 0);
    for (int i = 0; i < 20; i++) {
        uint8_t payload[2] = {0xD0, (uint8_t)i};
        size_t len = build_packet(raw, MCMPY_ROUTE_FLOOD, MCMPY_PAYLOAD_RAW_CUSTOM, NULL, 0, 1, payload, 2);
        CHECK(mcmpy_kernel_rx_frame(k, 300, raw, len, -20, -70) == MCMPY_RX_LOCAL);
    }
    uint8_t first_payload[2] = {0xD0, 0};
    size_t first_len = build_packet(raw, MCMPY_ROUTE_FLOOD, MCMPY_PAYLOAD_RAW_CUSTOM, NULL, 0, 1,
                                    first_payload, 2);
    CHECK(mcmpy_kernel_rx_frame(k, 301, raw, first_len, -20, -70) == MCMPY_RX_DUPLICATE);

    /* Dedup stops growing at MCMPY_DEDUP_SLOTS and evicts the oldest hash. */
    for (int i = 0; i < MCMPY_DEDUP_SLOTS + 10; i++) {
        uint8_t payload[2] = {0xEE, (uint8_t)i};
        size_t len = build_packet(raw, MCMPY_ROUTE_FLOOD, MCMPY_PAYLOAD_RAW_CUSTOM, NULL, 0, 1, payload, 2);
        CHECK(mcmpy_kernel_rx_frame(k, 302, raw, len, -20, -70) == MCMPY_RX_LOCAL);
    }
    uint8_t last_payload[2] = {0xEE, (uint8_t)(MCMPY_DEDUP_SLOTS + 9)};
    size_t last_len = build_packet(raw, MCMPY_ROUTE_FLOOD, MCMPY_PAYLOAD_RAW_CUSTOM, NULL, 0, 1,
                                   last_payload, 2);
    CHECK(mcmpy_kernel_rx_frame(k, 303, raw, last_len, -20, -70) == MCMPY_RX_DUPLICATE);
    first_len = build_packet(raw, MCMPY_ROUTE_FLOOD, MCMPY_PAYLOAD_RAW_CUSTOM, NULL, 0, 1,
                             first_payload, 2);
    CHECK(mcmpy_kernel_rx_frame(k, 304, raw, first_len, -20, -70) == MCMPY_RX_LOCAL);

    /* Snapshot load clears transient pools and works with no pools allocated. */
    int need = mcmpy_kernel_save(k, NULL, 0);
    CHECK(need > 0);
    uint8_t *buf = (uint8_t *)malloc((size_t)need);
    CHECK(buf != NULL);
    if (buf) {
        CHECK(mcmpy_kernel_save(k, buf, (size_t)need) == need);
        size_t base = mcmpy_kernel_size();
        mcmpy_kernel_t *k2 = (mcmpy_kernel_t *)malloc(base);
        CHECK(k2 != NULL);
        if (k2) {
            CHECK(mcmpy_kernel_init(k2, base) == k2);
            CHECK(mcmpy_kernel_load(k2, buf, (size_t)need) == 0);
            mcmpy_kernel_set_forwarding(k2, 0);
            mcmpy_kernel_set_event_mask(k2, 1u << MCMPY_PAYLOAD_RAW_CUSTOM, 0);
            mcmpy_event_t ev2;
            uint8_t payload[2] = {0xD0, 0};
            size_t len = build_packet(raw, MCMPY_ROUTE_FLOOD, MCMPY_PAYLOAD_RAW_CUSTOM, NULL, 0, 1,
                                      payload, 2);
            CHECK(mcmpy_kernel_rx_frame(k2, 400, raw, len, -20, -70) == MCMPY_RX_LOCAL);
            CHECK(mcmpy_kernel_pop_event(k2, &ev2) == 1);
            mcmpy_kernel_destroy(k2);
        }
        CHECK(mcmpy_kernel_load(k, buf, (size_t)need) == 0);
        mcmpy_kernel_stats(k, &st);
        CHECK(st.tx_queue_len == 0);
        CHECK(mcmpy_kernel_pop_event(k, &ev) == 0);
        CHECK(mcmpy_kernel_rx_frame(k, 302, raw, first_len, -20, -70) == MCMPY_RX_LOCAL);
        free(buf);
    }
    mcmpy_kernel_destroy(k);
}

static void test_kernel_diag(void) {
    mcmpy_diag_t d;
    mcmpy_kernel_diag(NULL, &d);
    CHECK(d.kernel_bytes == 0 && d.table_bytes == 0);

    mcmpy_kernel_t *k = mcmpy_kernel_create();
    CHECK(k != NULL);
    mcmpy_kernel_diag(k, &d);
    CHECK(d.kernel_bytes == mcmpy_kernel_size());
    CHECK(d.kernel_bytes > 0);
    CHECK(d.table_bytes > 0);
    CHECK(d.contact_count == 0 && d.contact_cap == 0 && d.contact_limit == MCMPY_MAX_CONTACTS);
    CHECK(d.channel_count == 0 && d.channel_cap == 0 && d.channel_limit == MCMPY_MAX_CHANNELS);
    CHECK(d.kv_count == 0 && d.kv_cap == 0 && d.kv_limit == MCMPY_MAX_KV);
    CHECK(d.timer_active == 0 && d.timer_slots == 0 && d.timer_cap == 0 && d.timer_limit == MCMPY_MAX_TIMERS);
    CHECK(d.event_count == 0 && d.event_cap > 0 && d.event_cap <= MCMPY_MAX_EVENTS &&
          d.event_limit == MCMPY_MAX_EVENTS);
    CHECK(d.outbound_count == 0 && d.outbound_cap > 0 && d.outbound_cap <= MCMPY_MAX_OUTBOUND &&
          d.outbound_limit == MCMPY_MAX_OUTBOUND);
    CHECK(d.dedup_count == 0 && d.dedup_cap > 0 && d.dedup_cap <= MCMPY_DEDUP_SLOTS &&
          d.dedup_limit == MCMPY_DEDUP_SLOTS && d.dedup_cursor == 0);

    uint32_t initial_table_bytes = d.table_bytes;
    for (int i = 0; i < 5; i++) {
        uint8_t pub[MCMPY_PUBKEY_SIZE];
        memset(pub, 0, sizeof(pub));
        pub[0] = (uint8_t)(0x10 + i);
        char name[8];
        name[0] = 'c';
        name[1] = (char)('0' + i);
        name[2] = 0;
        CHECK(mcmpy_kernel_contact_add(k, pub, name, 1, 0, 10) == i);
    }
    CHECK(mcmpy_kernel_channel_add(k, "diag", 0x42, NULL, 0) == 0);
    CHECK(mcmpy_kernel_kv_set(k, "diag", (const uint8_t *)"v", 1) == 0);
    uint32_t tid = mcmpy_kernel_timer_add(k, 100, 10, 0);
    CHECK(tid != 0);

    uint8_t raw[MCMPY_MAX_FRAME];
    uint8_t payload[1] = {0x7A};
    CHECK(mcmpy_kernel_send_packet(k, 100, MCMPY_ROUTE_FLOOD, MCMPY_PAYLOAD_RAW_CUSTOM, payload, 1,
                                   NULL, 0, 1, 0) == 0);
    uint8_t rx_payload[1] = {0x7B};
    size_t len = build_packet(raw, MCMPY_ROUTE_FLOOD, MCMPY_PAYLOAD_RAW_CUSTOM, NULL, 0, 1,
                              rx_payload, 1);
    CHECK(len > 0);
    int rx_rc = mcmpy_kernel_rx_frame(k, 100, raw, len, -20, -70);
    CHECK(rx_rc == MCMPY_RX_OK || rx_rc == MCMPY_RX_LOCAL);

    mcmpy_kernel_diag(k, &d);
    CHECK(d.contact_count == 5 && d.contact_cap >= 5);
    CHECK(d.channel_count == 1 && d.channel_cap >= 1);
    CHECK(d.kv_count == 1 && d.kv_cap >= 1);
    CHECK(d.timer_active == 1 && d.timer_slots == 1 && d.timer_cap >= 1);
    CHECK(d.outbound_count >= 1);
    CHECK(d.dedup_count >= 1);
    CHECK(d.table_bytes > initial_table_bytes);

    mcmpy_kernel_timer_cancel(k, tid);
    mcmpy_kernel_diag(k, &d);
    CHECK(d.timer_active == 0 && d.timer_slots == 1);
    mcmpy_kernel_destroy(k);
}


static void test_duty_fractional_and_queue_expiry(void) {
    /* Fractional refill at 50% duty with 5 ms ticks (2.5 ms per tick). */
    mcmpy_kernel_t *k = mcmpy_kernel_create();
    tx_capture_t cap;
    memset(&cap, 0, sizeof(cap));
    mcmpy_kernel_set_tx_cb(k, tx_cb, &cap);
    mcmpy_kernel_set_airtime_factor(k, 1000.0f);
    mcmpy_kernel_tick(k, 0); /* initialize budget to 3596 ms */
    mcmpy_kernel_set_airtime_factor(k, 1.0f); /* 50% duty from here on */
    int sent = 0;
    for (int i = 0; i < 40; i++) {
        uint8_t payload[3] = {0xA1, (uint8_t)i, 0};
        CHECK(mcmpy_kernel_send_packet(k, 10, MCMPY_ROUTE_FLOOD, MCMPY_PAYLOAD_RAW_CUSTOM, payload, 3,
                                       NULL, 0, 1, 0) == 0);
        int before = cap.count;
        mcmpy_kernel_tick(k, 10);
        if (cap.count == before) {
            break;
        }
        sent++;
    }
    CHECK(sent == 16);
    CHECK(cap.count == 16);
    for (int i = 0; i < 24; i++) {
        mcmpy_kernel_tick(k, 10 + (uint32_t)(i + 1) * 5);
    }
    CHECK(cap.count == 16);
    mcmpy_kernel_tick(k, 10 + 25u * 5);
    CHECK(cap.count == 17); /* carry reaches the 111 ms threshold */
    mcmpy_kernel_destroy(k);

    /* Queued packets expire after 60 s and their dedup entry is cleared. */
    k = mcmpy_kernel_create();
    uint8_t pub[32];
    memset(pub, 0xBB, sizeof(pub));
    mcmpy_kernel_set_identity(k, pub, "node-b");
    memset(&cap, 0, sizeof(cap));
    mcmpy_kernel_set_tx_cb(k, tx_cb, &cap);
    mcmpy_kernel_set_event_mask(k, 0xFFFF, 0);
    mcmpy_kernel_set_airtime_factor(k, 1000.0f);
    mcmpy_kernel_tick(k, 0);
    for (int i = 0; i < 16; i++) {
        uint8_t payload[3] = {0xB1, (uint8_t)i, 0};
        CHECK(mcmpy_kernel_send_packet(k, 10, MCMPY_ROUTE_FLOOD, MCMPY_PAYLOAD_RAW_CUSTOM, payload, 3,
                                       NULL, 0, 1, 0) == 0);
        mcmpy_kernel_tick(k, 10);
    }
    CHECK(cap.count == 16);
    uint8_t raw[MCMPY_MAX_FRAME];
    uint8_t rx_payload[3] = {0xC2, 0x11, 0x22};
    size_t len = build_packet(raw, MCMPY_ROUTE_FLOOD, MCMPY_PAYLOAD_RAW_CUSTOM, NULL, 0, 1,
                              rx_payload, 3);
    CHECK(mcmpy_kernel_rx_frame(k, 10, raw, len, 20, -40) == MCMPY_RX_OK);
    mcmpy_event_t ev;
    CHECK(mcmpy_kernel_pop_event(k, &ev) == 1 && (ev.flags & MCMPY_RX_FLAG_FORWARDED));
    mcmpy_kernel_tick(k, 10); /* still budget-starved: forward stays queued */
    mcmpy_stats_t stats;
    mcmpy_kernel_stats(k, &stats);
    CHECK(stats.tx_queue_len == 1);
    CHECK(cap.count == 16);
    mcmpy_kernel_tick(k, 10 + 60001);
    mcmpy_kernel_stats(k, &stats);
    CHECK(stats.tx_queue_len == 0);
    CHECK(cap.count == 16); /* expired, not transmitted later */
    /* Same flood copy can be accepted again after expiry cleared dedup. */
    mcmpy_kernel_set_airtime_factor(k, 0.0f);
    CHECK(mcmpy_kernel_rx_frame(k, 70000, raw, len, 20, -40) == MCMPY_RX_OK);
    CHECK(mcmpy_kernel_pop_event(k, &ev) == 1 && (ev.flags & MCMPY_RX_FLAG_FORWARDED));
    mcmpy_kernel_tick(k, 70000);
    CHECK(cap.count == 17);
    mcmpy_kernel_destroy(k);
}

int main(void) {
    test_crypto();
    test_kernel_identity();
    test_snapshot();
    test_contact_limit();
    test_sha256();
    test_packet();
    test_path_ops();
    test_airtime();
    test_kernel_forwarding();
    test_kernel_duty_hops_loop();
    test_kernel_direct_and_limits();
    test_timers_and_state();
    test_lazy_kv_and_timers();
    test_channel_growth();
    test_event_mask();
    test_lazy_pools_and_limits();
    test_kernel_diag();
    test_duty_fractional_and_queue_expiry();
    if (failures) {
        fprintf(stderr, "%d failure(s)\n", failures);
        return 1;
    }
    printf("C kernel tests: OK\n");
    return 0;
}
