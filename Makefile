CC ?= gcc
PYTHON ?= python3
CFLAGS ?= -std=c99 -Wall -Wextra -Werror -O2
ED25519_SRC := src/ed25519/fe.c src/ed25519/ge.c src/ed25519/sc.c src/ed25519/sha512.c src/ed25519/keypair.c src/ed25519/sign.c src/ed25519/verify.c src/ed25519/key_exchange.c
BUILD_DIR := build
LIB := $(BUILD_DIR)/libmcmpy.so
C_TEST := $(BUILD_DIR)/test_kernel
SX_TEST := $(BUILD_DIR)/test_sx1262
LR1110_TEST := $(BUILD_DIR)/test_lr1110
RADIO_LOOP_TEST := $(BUILD_DIR)/test_radio_loop

.PHONY: all lib test test-c test-sx1262 test-py mpy test-mpy clean

all: lib

lib: $(LIB)

$(LIB): include/mcmpy.h include/mcmpy_crypto.h include/mcmpy_radio.h include/mcmpy_radio_loop.h src/mcmpy_kernel.c src/mcmpy_crypto.c src/mcmpy_packet.c src/mcmpy_sha256.c src/mcmpy_sha256.h src/mcmpy_sx1262.c src/mcmpy_lr1110.c src/lr11xx/lr11xx_radio.c src/lr11xx/lr11xx_radio_timings.c src/lr11xx/lr11xx_system.c src/lr11xx/lr11xx_regmem.c src/mcmpy_radio_loop.c $(ED25519_SRC)
	@mkdir -p $(BUILD_DIR)
	$(CC) -shared -fPIC $(CFLAGS) -DED25519_NO_SEED -DLR11XX_DISABLE_WARNINGS -Iinclude -Isrc src/mcmpy_kernel.c src/mcmpy_crypto.c src/mcmpy_packet.c src/mcmpy_sha256.c src/mcmpy_sx1262.c src/mcmpy_lr1110.c src/lr11xx/lr11xx_radio.c src/lr11xx/lr11xx_radio_timings.c src/lr11xx/lr11xx_system.c src/lr11xx/lr11xx_regmem.c src/mcmpy_radio_loop.c $(ED25519_SRC) -lm -o $@

$(C_TEST): include/mcmpy.h include/mcmpy_crypto.h src/mcmpy_kernel.c src/mcmpy_crypto.c src/mcmpy_packet.c src/mcmpy_sha256.c src/mcmpy_sha256.h tests/c/test_kernel.c $(ED25519_SRC)
	@mkdir -p $(BUILD_DIR)
	$(CC) $(CFLAGS) -DED25519_NO_SEED -DLR11XX_DISABLE_WARNINGS -Iinclude -Isrc tests/c/test_kernel.c src/mcmpy_kernel.c src/mcmpy_crypto.c src/mcmpy_packet.c src/mcmpy_sha256.c $(ED25519_SRC) -lm -o $@

$(SX_TEST): include/mcmpy_radio.h src/mcmpy_sx1262.c tests/c/test_sx1262.c
	@mkdir -p $(BUILD_DIR)
	$(CC) $(CFLAGS) -Iinclude tests/c/test_sx1262.c src/mcmpy_sx1262.c -o $@

$(LR1110_TEST): include/mcmpy_radio.h include/mcmpy_lr1110.h src/mcmpy_lr1110.c src/lr11xx/lr11xx_radio.c src/lr11xx/lr11xx_radio_timings.c src/lr11xx/lr11xx_system.c src/lr11xx/lr11xx_regmem.c tests/c/test_lr1110.c
	@mkdir -p $(BUILD_DIR)
	$(CC) $(CFLAGS) -DLR11XX_DISABLE_WARNINGS -Iinclude -Isrc tests/c/test_lr1110.c src/mcmpy_lr1110.c src/lr11xx/lr11xx_radio.c src/lr11xx/lr11xx_radio_timings.c src/lr11xx/lr11xx_system.c src/lr11xx/lr11xx_regmem.c -lm -o $@

$(RADIO_LOOP_TEST): include/mcmpy.h include/mcmpy_crypto.h include/mcmpy_radio.h include/mcmpy_radio_loop.h src/mcmpy_radio_loop.c src/mcmpy_sx1262.c src/mcmpy_kernel.c src/mcmpy_crypto.c src/mcmpy_packet.c src/mcmpy_sha256.c tests/c/test_radio_loop.c $(ED25519_SRC)
	@mkdir -p $(BUILD_DIR)
	$(CC) $(CFLAGS) -DED25519_NO_SEED -DLR11XX_DISABLE_WARNINGS -Iinclude -Isrc tests/c/test_radio_loop.c src/mcmpy_radio_loop.c src/mcmpy_sx1262.c src/mcmpy_lr1110.c src/lr11xx/lr11xx_radio.c src/lr11xx/lr11xx_radio_timings.c src/lr11xx/lr11xx_system.c src/lr11xx/lr11xx_regmem.c src/mcmpy_kernel.c src/mcmpy_crypto.c src/mcmpy_packet.c src/mcmpy_sha256.c $(ED25519_SRC) -lm -o $@

test-c: $(C_TEST) $(SX_TEST) $(LR1110_TEST) $(RADIO_LOOP_TEST)
	./$(C_TEST)
	./$(SX_TEST)
	./$(LR1110_TEST)
	./$(RADIO_LOOP_TEST)

test-sx1262: $(SX_TEST)
	./$(SX_TEST)

test-py: $(LIB)
	PYTHONPATH=sdk MCMPY_LIB=$(abspath $(LIB)) $(PYTHON) -m unittest discover -s tests -p 'test_*.py' -v

mpy:
	MICROPYTHON_DIR="$(MICROPYTHON_DIR)" tools/build_mpy_unix.sh

test-mpy: mpy
	$(BUILD_DIR)/micropython tests/mpy_smoke.py
	$(BUILD_DIR)/micropython tests/mpy_radio_smoke.py
	$(BUILD_DIR)/micropython tests/mpy_meshcore_companion_smoke.py
	$(BUILD_DIR)/micropython tests/mpy_messaging_smoke.py
	$(BUILD_DIR)/micropython tests/mpy_ble_smoke.py
	$(BUILD_DIR)/micropython tests/mpy_policy_smoke.py
	$(BUILD_DIR)/micropython tests/mpy_repl_smoke.py
	$(BUILD_DIR)/micropython tests/mpy_simple_smoke.py
	$(BUILD_DIR)/micropython tests/mpy_http_smoke.py
	$(BUILD_DIR)/micropython tests/mpy_examples_smoke.py
	$(BUILD_DIR)/micropython tests/mpy_webui_smoke.py
	$(BUILD_DIR)/micropython tests/mpy_manager_smoke.py

test: test-c test-py test-mpy

clean:
	rm -rf $(BUILD_DIR)
