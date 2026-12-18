#ifndef MCMPY_SHA256_H
#define MCMPY_SHA256_H

#include <stddef.h>
#include <stdint.h>

typedef struct {
    uint32_t state[8];
    uint64_t bitlen;
    uint8_t data[64];
    size_t datalen;
} mcmpy_sha256_ctx_t;

void mcmpy_sha256_init(mcmpy_sha256_ctx_t *ctx);
void mcmpy_sha256_update(mcmpy_sha256_ctx_t *ctx, const uint8_t *data, size_t len);
void mcmpy_sha256_final(mcmpy_sha256_ctx_t *ctx, uint8_t out[32]);
void mcmpy_sha256(const uint8_t *data, size_t len, uint8_t out[32]);

#endif /* MCMPY_SHA256_H */
