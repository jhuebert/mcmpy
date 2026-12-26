# MicroPython unix-port smoke test for the frozen OTA engine.
import hashlib
import os
import sys

sys.path.insert(0, "sdk")

from mcmpy import _config as config_mod
from mcmpy import _ota
from mcmpy import _ota_format


class FakeBackend:
    def __init__(self):
        self.running = "ota_0"
        self.boot_slot = None
        self.marked = 0
        self.writes = []

    def available(self):
        return True

    def running_label(self):
        return self.running

    def inactive_label(self):
        return "ota_1" if self.running == "ota_0" else "ota_0"

    def slot_size(self, label):
        return 0x280000

    def slot_exists(self, label):
        return label in ("ota_0", "ota_1")

    def write_inactive(self, block_index, data):
        self.writes.append((block_index, bytes(data)))

    def set_boot_inactive(self):
        self.boot_slot = self.inactive_label()

    def set_boot_slot(self, label):
        self.boot_slot = label

    def mark_valid(self):
        self.marked += 1


root = "/tmp/mcmpy-mpy-ota-" + bytes(os.urandom(4)).hex()
os.mkdir(root)
config_mod._CONFIG_ROOT = root + "/config"

payload = bytes([0xE9]) + bytes(range(256)) * 20
digest = hashlib.sha256(payload).digest()
header = _ota_format.pack_header("xiao_s3_wio", "0.5.0", len(payload), digest)
parsed = _ota_format.parse_header(header)
assert parsed["board"] == "xiao_s3_wio"
assert parsed["version"] == "0.5.0"
assert parsed["payload_size"] == len(payload)
assert parsed["sha256"] == digest

backend = FakeBackend()
ota = _ota.FirmwareOta(
    backend=backend, board_id="xiao_s3_wio", version="0.4.0"
)
assert ota.status()["supported"]
ota.begin(header)
result = None
for offset in range(0, len(payload), 1500):
    result = ota.write_chunk(offset, payload[offset:offset + 1500])
assert result["final"]
assert backend.boot_slot == "ota_1"
assert len(backend.writes) == 2
assert ota.status()["pending"]["version"] == "0.5.0"

backend.running = "ota_1"
new_ota = _ota.FirmwareOta(
    backend=backend, board_id="xiao_s3_wio", version="0.5.0"
)
assert new_ota.confirm_boot()
assert backend.marked == 1
assert new_ota.status()["previous"]["version"] == "0.4.0"
assert new_ota.rollback()["reboot_required"]
assert backend.boot_slot == "ota_0"
print("MicroPython OTA smoke test: OK")
