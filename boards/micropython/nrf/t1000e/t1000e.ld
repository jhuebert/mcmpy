/* Linker layout for Seeed T1000-E with S140 v7 + Adafruit/Seeed UF2 bootloader.
 * Flash: MBR+SoftDevice 0x0-0x27000 | app | LittleFS 128 KiB at 0xD4000-0xF4000
 *        | UF2 bootloader 48 KiB at 0xF4000-0x100000.
 * App slot: 0x27000-0xD4000 (~676 KiB); RAM app starts after 0xE000 SD RAM. */
_flash_size = 1M;
_ram_size = 256K;
_micropy_hw_romfs_part0_size = 0;
_stack_size = 8K;
_minimum_heap_size = 64K;
_bootloader_head_size = 0;
_bootloader_tail_size = 0xC000;
_sd_size = 0x27000;
_sd_ram = 0xE000;
INCLUDE memory.ld
INCLUDE common.ld
