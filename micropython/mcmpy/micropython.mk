MCMPY_MOD_DIR := $(USERMOD_DIR)
MCMPY_ROOT := $(abspath $(MCMPY_MOD_DIR)/../..)

SRC_USERMOD += $(MCMPY_MOD_DIR)/mcmpy_module.c
SRC_USERMOD += $(MCMPY_ROOT)/src/mcmpy_kernel.c
SRC_USERMOD += $(MCMPY_ROOT)/src/mcmpy_crypto.c
SRC_USERMOD += $(MCMPY_ROOT)/src/mcmpy_packet.c
SRC_USERMOD += $(MCMPY_ROOT)/src/mcmpy_sha256.c
SRC_USERMOD += $(MCMPY_ROOT)/src/mcmpy_sx1262.c
SRC_USERMOD += $(MCMPY_ROOT)/src/mcmpy_radio_loop.c
SRC_USERMOD += $(MCMPY_ROOT)/src/ed25519/fe.c $(MCMPY_ROOT)/src/ed25519/ge.c $(MCMPY_ROOT)/src/ed25519/sc.c $(MCMPY_ROOT)/src/ed25519/sha512.c $(MCMPY_ROOT)/src/ed25519/keypair.c $(MCMPY_ROOT)/src/ed25519/sign.c $(MCMPY_ROOT)/src/ed25519/verify.c $(MCMPY_ROOT)/src/ed25519/key_exchange.c

CFLAGS_USERMOD += -I$(MCMPY_ROOT)/include -I$(MCMPY_ROOT)/src -DED25519_NO_SEED -Wno-double-promotion
