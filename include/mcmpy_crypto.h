/*
 * mcmpy crypto primitives (portable C, no dynamic allocation).
 *
 * Wire-compatible with MeshCore:
 *   - AES-128 ECB with zero padding
 *   - 2-byte truncated HMAC-SHA256 over the ciphertext ("encrypt-then-MAC")
 *   - Ed25519 signatures (orlp/ed25519 expanded private key format)
 *   - Ed25519-keyed X25519 ECDH shared secrets
 */
#ifndef MCMPY_CRYPTO_H
#define MCMPY_CRYPTO_H

#include <stddef.h>
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

#define MCMPY_CRYPTO_MAC_SIZE 2
#define MCMPY_CRYPTO_BLOCK_SIZE 16
#define MCMPY_CRYPTO_SECRET_SIZE 32
#define MCMPY_CRYPTO_PRIV_SIZE 64
#define MCMPY_CRYPTO_SIG_SIZE 64

int mcmpy_crypto_aes128_encrypt_block(const uint8_t key[16], const uint8_t in[16], uint8_t out[16]);
int mcmpy_crypto_aes128_decrypt_block(const uint8_t key[16], const uint8_t in[16], uint8_t out[16]);

void mcmpy_crypto_hmac_sha256(const uint8_t *key, size_t key_len, const uint8_t *data, size_t len,
                              uint8_t out[32]);

/* MeshCore encryptThenMAC / MACThenDecrypt. secret is 32 bytes: first 16 =
 * AES key, all 32 = HMAC key. Returns ciphertext+MAC length or plaintext
 * length (padded to a 16-byte boundary), or -1 on bad args/bad MAC. */
int mcmpy_crypto_encrypt_then_mac(const uint8_t secret[32], const uint8_t *src, size_t src_len,
                                  uint8_t *dst, size_t cap);
int mcmpy_crypto_mac_then_decrypt(const uint8_t secret[32], const uint8_t *src, size_t src_len,
                                  uint8_t *dst, size_t cap);

void mcmpy_crypto_ed25519_keypair(const uint8_t seed[32], uint8_t pub[32], uint8_t priv[64]);
void mcmpy_crypto_ed25519_public(const uint8_t priv[64], uint8_t pub[32]);
void mcmpy_crypto_ed25519_sign(const uint8_t priv[64], const uint8_t pub[32], const uint8_t *msg,
                               size_t len, uint8_t sig[64]);
int mcmpy_crypto_ed25519_verify(const uint8_t pub[32], const uint8_t *msg, size_t len,
                                const uint8_t sig[64]);
int mcmpy_crypto_ed25519_is_small_order(const uint8_t pub[32]);
int mcmpy_crypto_ed25519_shared_secret(const uint8_t priv[64], const uint8_t peer_pub[32],
                                       uint8_t out[32]);

#ifdef __cplusplus
}
#endif

#endif /* MCMPY_CRYPTO_H */
