CC ?= gcc
PYTHON ?= python3
CFLAGS ?= -std=c99 -Wall -Wextra -Werror -O2
BUILD_DIR := build
LIB := $(BUILD_DIR)/libmcmpy.so
C_TEST := $(BUILD_DIR)/test_kernel
SX_TEST := $(BUILD_DIR)/test_sx1262
RADIO_LOOP_TEST := $(BUILD_DIR)/test_radio_loop

.PHONY: all lib test test-c test-sx1262 test-py mpy test-mpy clean

all: lib

lib: $(LIB)

$(LIB): include/mcmpy.h include/mcmpy_radio.h include/mcmpy_radio_loop.h src/mcmpy_kernel.c src/mcmpy_packet.c src/mcmpy_sha256.c src/mcmpy_sha256.h src/mcmpy_sx1262.c src/mcmpy_radio_loop.c
	@mkdir -p $(BUILD_DIR)
	$(CC) -shared -fPIC $(CFLAGS) -Iinclude src/mcmpy_kernel.c src/mcmpy_packet.c src/mcmpy_sha256.c src/mcmpy_sx1262.c src/mcmpy_radio_loop.c -lm -o $@

$(C_TEST): include/mcmpy.h src/mcmpy_kernel.c src/mcmpy_packet.c src/mcmpy_sha256.c src/mcmpy_sha256.h tests/c/test_kernel.c
	@mkdir -p $(BUILD_DIR)
	$(CC) $(CFLAGS) -Iinclude -Isrc tests/c/test_kernel.c src/mcmpy_kernel.c src/mcmpy_packet.c src/mcmpy_sha256.c -lm -o $@

$(SX_TEST): include/mcmpy_radio.h src/mcmpy_sx1262.c tests/c/test_sx1262.c
	@mkdir -p $(BUILD_DIR)
	$(CC) $(CFLAGS) -Iinclude tests/c/test_sx1262.c src/mcmpy_sx1262.c -o $@

$(RADIO_LOOP_TEST): include/mcmpy.h include/mcmpy_radio.h include/mcmpy_radio_loop.h src/mcmpy_radio_loop.c src/mcmpy_sx1262.c src/mcmpy_kernel.c src/mcmpy_packet.c src/mcmpy_sha256.c tests/c/test_radio_loop.c
	@mkdir -p $(BUILD_DIR)
	$(CC) $(CFLAGS) -Iinclude tests/c/test_radio_loop.c src/mcmpy_radio_loop.c src/mcmpy_sx1262.c src/mcmpy_kernel.c src/mcmpy_packet.c src/mcmpy_sha256.c -lm -o $@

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
	$(BUILD_DIR)/micropython tests/mpy_companion_smoke.py
	$(BUILD_DIR)/micropython tests/mpy_supervisor_smoke.py
	$(BUILD_DIR)/micropython tests/mpy_radio_smoke.py
	$(BUILD_DIR)/micropython tests/mpy_meshcore_companion_smoke.py

test: test-c test-py test-mpy

clean:
	rm -rf $(BUILD_DIR)
