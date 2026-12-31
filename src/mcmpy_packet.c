#include "mcmpy.h"

#include <math.h>
#include <string.h>

#include "mcmpy_sha256.h"

static int has_transport(uint8_t route) {
    return route == MCMPY_ROUTE_TRANSPORT_FLOOD || route == MCMPY_ROUTE_TRANSPORT_DIRECT;
}

uint8_t mcmpy_packet_route(const mcmpy_packet_t *pkt) {
    return pkt->header & MCMPY_PH_ROUTE_MASK;
}

uint8_t mcmpy_packet_payload_type(const mcmpy_packet_t *pkt) {
    return (pkt->header >> MCMPY_PH_TYPE_SHIFT) & MCMPY_PH_TYPE_MASK;
}

uint8_t mcmpy_packet_path_hash_size(const mcmpy_packet_t *pkt) {
    return (uint8_t)((pkt->path_len >> 6) + 1);
}

uint8_t mcmpy_packet_path_hash_count(const mcmpy_packet_t *pkt) {
    return (uint8_t)(pkt->path_len & 63);
}

uint16_t mcmpy_packet_path_bytes(const mcmpy_packet_t *pkt) {
    return (uint16_t)(mcmpy_packet_path_hash_count(pkt) * mcmpy_packet_path_hash_size(pkt));
}

int mcmpy_packet_parse(const uint8_t *raw, size_t len, mcmpy_packet_t *out) {
    if (!raw || !out || len < 2 || len > MCMPY_MAX_FRAME) {
        return -1;
    }
    memset(out, 0, sizeof(*out));
    size_t i = 0;
    out->header = raw[i++];
    if (((out->header >> MCMPY_PH_VER_SHIFT) & MCMPY_PH_VER_MASK) != 0) {
        return -1;
    }
    uint8_t route = mcmpy_packet_route(out);
    if (has_transport(route)) {
        if (i + 4 > len) {
            return -1;
        }
        out->transport_codes[0] = (uint16_t)(raw[i] | (raw[i + 1] << 8));
        out->transport_codes[1] = (uint16_t)(raw[i + 2] | (raw[i + 3] << 8));
        i += 4;
    }
    if (i >= len) {
        return -1;
    }
    out->path_len = raw[i++];
    uint8_t hash_size = mcmpy_packet_path_hash_size(out);
    if (hash_size == 4) {
        return -1;
    }
    uint8_t count = mcmpy_packet_path_hash_count(out);
    uint16_t path_bytes = (uint16_t)(count * hash_size);
    if (path_bytes > MCMPY_MAX_PATH || i + path_bytes >= len) {
        return -1;
    }
    memcpy(out->path, &raw[i], path_bytes);
    i += path_bytes;
    size_t payload_len = len - i;
    if (payload_len > MCMPY_MAX_PAYLOAD) {
        return -1;
    }
    out->payload_len = (uint16_t)payload_len;
    memcpy(out->payload, &raw[i], payload_len);
    return 0;
}

int mcmpy_packet_write(const mcmpy_packet_t *pkt, uint8_t *out, size_t cap) {
    if (!pkt || !out) {
        return -1;
    }
    uint8_t route = mcmpy_packet_route(pkt);
    uint16_t path_bytes = mcmpy_packet_path_bytes(pkt);
    size_t total = 1 + (has_transport(route) ? 4 : 0) + 1 + path_bytes + pkt->payload_len;
    if (total > cap || total > MCMPY_MAX_FRAME || pkt->payload_len > MCMPY_MAX_PAYLOAD || path_bytes > MCMPY_MAX_PATH) {
        return -1;
    }
    size_t i = 0;
    out[i++] = pkt->header;
    if (has_transport(route)) {
        out[i++] = (uint8_t)(pkt->transport_codes[0] & 0xFF);
        out[i++] = (uint8_t)(pkt->transport_codes[0] >> 8);
        out[i++] = (uint8_t)(pkt->transport_codes[1] & 0xFF);
        out[i++] = (uint8_t)(pkt->transport_codes[1] >> 8);
    }
    out[i++] = pkt->path_len;
    if (path_bytes) {
        memcpy(&out[i], pkt->path, path_bytes);
        i += path_bytes;
    }
    if (pkt->payload_len) {
        memcpy(&out[i], pkt->payload, pkt->payload_len);
        i += pkt->payload_len;
    }
    return (int)i;
}

int mcmpy_packet_hash(const mcmpy_packet_t *pkt, uint8_t out[MCMPY_MAX_HASH]) {
    if (!pkt || !out) {
        return -1;
    }
    mcmpy_sha256_ctx_t ctx;
    mcmpy_sha256_init(&ctx);
    uint8_t type = mcmpy_packet_payload_type(pkt);
    mcmpy_sha256_update(&ctx, &type, 1);
    if (type == MCMPY_PAYLOAD_TRACE) {
        uint8_t pl[2] = {(uint8_t)(pkt->path_len & 0xFF), (uint8_t)(pkt->path_len >> 8)};
        mcmpy_sha256_update(&ctx, pl, 2);
    }
    mcmpy_sha256_update(&ctx, pkt->payload, pkt->payload_len);
    uint8_t full[32];
    mcmpy_sha256_final(&ctx, full);
    memcpy(out, full, MCMPY_MAX_HASH);
    return 0;
}

int mcmpy_packet_append_path_hash(mcmpy_packet_t *pkt, const uint8_t *hash, uint8_t hash_size) {
    if (!pkt || !hash || hash_size < 1 || hash_size > 3) {
        return 0;
    }
    uint8_t cur_size = mcmpy_packet_path_hash_size(pkt);
    if (cur_size != hash_size) {
        return 0;
    }
    uint8_t count = mcmpy_packet_path_hash_count(pkt);
    if (count >= 63) {
        return 0;
    }
    uint16_t offset = (uint16_t)(count * cur_size);
    if (offset + cur_size > MCMPY_MAX_PATH) {
        return 0;
    }
    memcpy(&pkt->path[offset], hash, cur_size);
    pkt->path_len = (uint8_t)((pkt->path_len & 0xC0) | (count + 1));
    return 1;
}

int mcmpy_packet_consume_path_hash(mcmpy_packet_t *pkt, const uint8_t *hash, uint8_t hash_size) {
    if (!pkt || !hash || hash_size < 1 || hash_size > 3) {
        return 0;
    }
    if (mcmpy_packet_path_hash_size(pkt) != hash_size) {
        return 0;
    }
    uint8_t count = mcmpy_packet_path_hash_count(pkt);
    if (count == 0 || memcmp(pkt->path, hash, hash_size) != 0) {
        return 0;
    }
    uint16_t bytes = (uint16_t)((count - 1) * hash_size);
    if (bytes) {
        memmove(pkt->path, &pkt->path[hash_size], bytes);
    }
    memset(&pkt->path[bytes], 0, hash_size);
    pkt->path_len = (uint8_t)((pkt->path_len & 0xC0) | (count - 1));
    return 1;
}

uint32_t mcmpy_lora_airtime_ms(uint32_t bw_hz, uint8_t sf, uint8_t cr, uint16_t preamble_len, size_t payload_len) {
    if (bw_hz == 0 || sf < 5 || sf > 12 || preamble_len == 0) {
        return 0;
    }
    if (cr < 5 || cr > 8) {
        cr = 5;
    }
    double tsym_ms = ((double)(1u << sf) * 1000.0) / (double)bw_hz;
    int de = (tsym_ms > 16.0) ? 1 : 0;
    double num = 8.0 * (double)payload_len - 4.0 * (double)sf + 28.0 + 16.0; /* explicit header, CRC on */
    double den = 4.0 * (double)(sf - 2 * de);
    double payload_syms = 0.0;
    if (num > 0.0) {
        payload_syms = (double)ceilf((float)(num / den)) * (double)cr;
    }
    double total_syms = (double)preamble_len + 4.25 + 8.0 + payload_syms;
    return (uint32_t)(total_syms * tsym_ms + 0.5);
}
