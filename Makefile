CC ?= gcc
PYTHON ?= python3
CFLAGS ?= -std=c99 -Wall -Wextra -Werror -O2
BUILD_DIR := build
LIB := $(BUILD_DIR)/libmcmpy.so
C_TEST := $(BUILD_DIR)/test_kernel

.PHONY: all lib test test-c test-py mpy test-mpy clean

all: lib

lib: $(LIB)

$(LIB): include/mcmpy.h src/mcmpy_kernel.c src/mcmpy_packet.c src/mcmpy_sha256.c src/mcmpy_sha256.h
	@mkdir -p $(BUILD_DIR)
	$(CC) -shared -fPIC $(CFLAGS) -Iinclude src/mcmpy_kernel.c src/mcmpy_packet.c src/mcmpy_sha256.c -lm -o $@

$(C_TEST): include/mcmpy.h src/mcmpy_kernel.c src/mcmpy_packet.c src/mcmpy_sha256.c src/mcmpy_sha256.h tests/c/test_kernel.c
	@mkdir -p $(BUILD_DIR)
	$(CC) $(CFLAGS) -Iinclude -Isrc tests/c/test_kernel.c src/mcmpy_kernel.c src/mcmpy_packet.c src/mcmpy_sha256.c -lm -o $@

test-c: $(C_TEST)
	./$(C_TEST)

test-py: $(LIB)
	PYTHONPATH=sdk MCMPY_LIB=$(abspath $(LIB)) $(PYTHON) -m unittest discover -s tests -p 'test_*.py' -v

mpy:
	MICROPYTHON_DIR="$(MICROPYTHON_DIR)" tools/build_mpy_unix.sh

test-mpy: mpy
	$(BUILD_DIR)/micropython tests/mpy_smoke.py

test: test-c test-py test-mpy

clean:
	rm -rf $(BUILD_DIR)
