MCMPY_MOD_DIR := $(USERMOD_DIR)
MCMPY_ROOT := $(abspath $(MCMPY_MOD_DIR)/../..)

SRC_USERMOD += $(MCMPY_MOD_DIR)/mcmpy_module.c
SRC_USERMOD += $(MCMPY_ROOT)/src/mcmpy_kernel.c
SRC_USERMOD += $(MCMPY_ROOT)/src/mcmpy_packet.c
SRC_USERMOD += $(MCMPY_ROOT)/src/mcmpy_sha256.c

CFLAGS_USERMOD += -I$(MCMPY_ROOT)/include
