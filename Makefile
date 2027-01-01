CC ?= gcc
PYTHON ?= python3
CFLAGS ?= -std=c99 -Wall -Wextra -Werror -O2
ED25519_SRC := src/ed25519/fe.c src/ed25519/ge.c src/ed25519/sc.c src/ed25519/sha512.c src/ed25519/keypair.c src/ed25519/sign.c src/ed25519/verify.c src/ed25519/key_exchange.c
CORE_SRC := src/mcmpy_kernel.c src/mcmpy_crypto.c src/mcmpy_packet.c src/mcmpy_sha256.c
CORE_DEPS := $(CORE_SRC) src/mcmpy_sha256.h
RADIO_SRC := src/mcmpy_sx1262.c
BUILD_DIR := build
LIB := $(BUILD_DIR)/libmcmpy.so
C_TEST := $(BUILD_DIR)/test_kernel
SX_TEST := $(BUILD_DIR)/test_sx1262
RADIO_LOOP_TEST := $(BUILD_DIR)/test_radio_loop

.PHONY: all lib test test-c test-sx1262 test-py mpy test-mpy clean

all: lib

lib: $(LIB)

$(LIB): include/mcmpy.h include/mcmpy_crypto.h include/mcmpy_radio.h include/mcmpy_radio_loop.h $(CORE_DEPS) $(RADIO_SRC) src/mcmpy_radio_loop.c $(ED25519_SRC)
	@mkdir -p $(BUILD_DIR)
	$(CC) -shared -fPIC $(CFLAGS) -DED25519_NO_SEED -Iinclude -Isrc $(CORE_SRC) $(RADIO_SRC) src/mcmpy_radio_loop.c $(ED25519_SRC) -lm -o $@

$(C_TEST): include/mcmpy.h include/mcmpy_crypto.h $(CORE_DEPS) tests/c/test_kernel.c $(ED25519_SRC)
	@mkdir -p $(BUILD_DIR)
	$(CC) $(CFLAGS) -DED25519_NO_SEED -Iinclude -Isrc tests/c/test_kernel.c $(CORE_SRC) $(ED25519_SRC) -lm -o $@

$(SX_TEST): include/mcmpy.h include/mcmpy_radio.h src/mcmpy_sx1262.c src/mcmpy_packet.c src/mcmpy_sha256.c tests/c/test_sx1262.c
	@mkdir -p $(BUILD_DIR)
	$(CC) $(CFLAGS) -Iinclude tests/c/test_sx1262.c src/mcmpy_sx1262.c src/mcmpy_packet.c src/mcmpy_sha256.c -lm -o $@

$(RADIO_LOOP_TEST): include/mcmpy.h include/mcmpy_crypto.h include/mcmpy_radio.h include/mcmpy_radio_loop.h $(CORE_DEPS) src/mcmpy_radio_loop.c $(RADIO_SRC) tests/c/test_radio_loop.c $(ED25519_SRC)
	@mkdir -p $(BUILD_DIR)
	$(CC) $(CFLAGS) -DED25519_NO_SEED -Iinclude -Isrc tests/c/test_radio_loop.c src/mcmpy_radio_loop.c $(RADIO_SRC) $(CORE_SRC) $(ED25519_SRC) -lm -o $@

test-c: $(C_TEST) $(SX_TEST) $(RADIO_LOOP_TEST)
	./$(C_TEST)
	./$(SX_TEST)
	./$(RADIO_LOOP_TEST)

test-sx1262: $(SX_TEST)
	./$(SX_TEST)

test-py: $(LIB)
	PYTHONPATH=sdk MCMPY_LIB=$(abspath $(LIB)) $(PYTHON) -m unittest discover -s tests -p 'test_*.py' -v

mpy:
	MICROPYTHON_DIR="$(MICROPYTHON_DIR)" tools/build_mpy_unix.sh

test-mpy: mpy
	$(BUILD_DIR)/micropython tests/mpy_smoke.py
	$(BUILD_DIR)/micropython tests/mpy_nodes_smoke.py
	$(BUILD_DIR)/micropython tests/mpy_filtering_smoke.py
	$(BUILD_DIR)/micropython tests/mpy_radio_smoke.py
	$(BUILD_DIR)/micropython tests/mpy_meshcore_companion_smoke.py
	$(BUILD_DIR)/micropython tests/mpy_messaging_smoke.py
	$(BUILD_DIR)/micropython tests/mpy_ble_smoke.py
	$(BUILD_DIR)/micropython tests/mpy_policy_smoke.py
	$(BUILD_DIR)/micropython tests/mpy_repl_smoke.py
	$(BUILD_DIR)/micropython tests/mpy_simple_smoke.py
	$(BUILD_DIR)/micropython tests/mpy_http_smoke.py
	$(BUILD_DIR)/micropython tests/mpy_net_http_smoke.py
	$(BUILD_DIR)/micropython tests/mpy_examples_smoke.py
	$(BUILD_DIR)/micropython tests/mpy_repeater_smoke.py
	$(BUILD_DIR)/micropython tests/mpy_companions_smoke.py
	$(BUILD_DIR)/micropython tests/mpy_bot_smoke.py
	$(BUILD_DIR)/micropython tests/mpy_bbs_smoke.py
	$(BUILD_DIR)/micropython tests/mpy_observer_smoke.py
	$(BUILD_DIR)/micropython tests/mpy_aichat_smoke.py
	$(BUILD_DIR)/micropython tests/mpy_stats_smoke.py
	$(BUILD_DIR)/micropython tests/mpy_companion_client_smoke.py
	$(BUILD_DIR)/micropython tests/mpy_manager_smoke.py
	$(BUILD_DIR)/micropython tests/mpy_launcher_smoke.py
	$(BUILD_DIR)/micropython tests/mpy_ota_smoke.py
	$(BUILD_DIR)/micropython tests/mpy_multi_app_smoke.py
	$(PYTHON) tests/mpy_app_bundle_smoke.py

test: test-c test-py test-mpy

clean:
	rm -rf $(BUILD_DIR)
