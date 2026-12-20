MCU_SERIES = m4
MCU_VARIANT = nrf52
MCU_SUB_VARIANT = nrf52840
SOFTDEV_VERSION = 7.3.0
SD=s140
LD_FILE = $(BOARD_DIR)/t1000e.ld

NRF_DEFINES += -DNRF52840_XXAA

MICROPY_VFS_LFS2 = 1
FS_SIZE = 128k

uf2: hex
	python3 $(TOP)/tools/uf2conv.py -c -o $(BUILD)/firmware.uf2 -f 0xADA52840 $(BUILD)/firmware.hex
# The portable C kernel uses double for airtime/delay math; silence the port's
# single-precision promotion warning (CFLAGS_EXTRA is appended after port flags).
CFLAGS_EXTRA += -Wno-double-promotion -DMCMPY_TRACKED_ALLOC=1
