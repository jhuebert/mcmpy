import base64
import hashlib
import json
import os
import shutil
import sys
import tempfile
import unittest
from unittest import mock

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.join(ROOT, "sdk"))

import mcmpy as mesh  # noqa: E402
from mcmpy import _apps  # noqa: E402
from mcmpy import _config as config_mod  # noqa: E402
from mcmpy import _manager as manager_mod  # noqa: E402
from mcmpy import _ota  # noqa: E402
from mcmpy import _ota_format  # noqa: E402

BOARD = "xiao_s3_wio"


class FakeOtaBackend:
    def __init__(self, running="ota_0", size=0x280000):
        self.running = running
        self.sizes = {"ota_0": size, "ota_1": size}
        self.writes = {"ota_0": [], "ota_1": []}
        self.boot_slot = None
        self.mark_valid_calls = 0
        self.fail_write = False
        self.fail_boot = False

    def available(self):
        return True

    def running_label(self):
        return self.running

    def inactive_label(self):
        return "ota_1" if self.running == "ota_0" else "ota_0"

    def slot_size(self, label):
        return self.sizes.get(label, 0)

    def slot_exists(self, label):
        return label in self.sizes

    def write_inactive(self, block_index, data):
        if self.fail_write:
            raise OSError("flash write failed")
        if len(data) != _ota.BLOCK_SIZE:
            raise ValueError("bad block size")
        self.writes[self.inactive_label()].append((block_index, bytes(data)))

    def set_boot_inactive(self):
        if self.fail_boot:
            raise OSError("boot select failed")
        self.boot_slot = self.inactive_label()

    def set_boot_slot(self, label):
        if self.fail_boot:
            raise OSError("boot select failed")
        if not self.slot_exists(label):
            raise ValueError("missing slot")
        self.boot_slot = label

    def mark_valid(self):
        self.mark_valid_calls += 1


class UnsupportedBackend:
    def available(self):
        return False

    def running_label(self):
        return ""

    def inactive_label(self):
        return ""

    def slot_size(self, label):
        return 0

    def slot_exists(self, label):
        return False

    def write_inactive(self, block_index, data):
        raise OSError("unavailable")

    def set_boot_inactive(self):
        raise OSError("unavailable")

    def set_boot_slot(self, label):
        raise OSError("unavailable")

    def mark_valid(self):
        return False


def make_payload(size=5000):
    data = bytearray(size)
    data[0] = _ota.ESP_IMAGE_MAGIC
    for i in range(1, size):
        data[i] = i & 0xFF
    return bytes(data)


def make_header(payload, board=BOARD, version="0.5.0", sha256=None, size=None):
    if sha256 is None:
        sha256 = hashlib.sha256(payload).digest()
    if size is None:
        size = len(payload)
    return _ota_format.pack_header(board, version, size, sha256)


class OtaFormatTests(unittest.TestCase):
    def test_header_round_trip_and_validation(self):
        payload = make_payload(123)
        sha = hashlib.sha256(payload).digest()
        header = make_header(payload, version="1.2.3")
        parsed = _ota_format.parse_header(header)
        self.assertEqual(parsed["board"], BOARD)
        self.assertEqual(parsed["version"], "1.2.3")
        self.assertEqual(parsed["payload_size"], 123)
        self.assertEqual(parsed["sha256"], sha)
        self.assertEqual(parsed["header_size"], len(header))

        def bad(data):
            with self.assertRaises(ValueError):
                _ota_format.parse_header(data)

        bad(b"")
        bad(b"X" + header[1:])
        bad(header[:20])
        bad(header + b"extra")
        bad(header[:8] + b"\x02" + header[9:])
        with self.assertRaises(ValueError):
            _ota_format.pack_header("", "1.0", 1, sha)
        with self.assertRaises(ValueError):
            _ota_format.pack_header("x" * 49, "1.0", 1, sha)
        with self.assertRaises(ValueError):
            _ota_format.pack_header(BOARD, "1.0", 0, sha)
        with self.assertRaises(ValueError):
            _ota_format.pack_header(BOARD, "1.0", 1, b"short")
        with self.assertRaises(ValueError):
            _ota_format.pack_header(BOARD, "bad\nversion", 1, sha)


class OtaControllerTests(unittest.TestCase):
    def setUp(self):
        mesh.reset()
        self._old_root = config_mod._CONFIG_ROOT
        self.root = tempfile.mkdtemp(prefix="mcmpy-ota-")
        config_mod._CONFIG_ROOT = os.path.join(self.root, "config")
        self.backend = FakeOtaBackend()
        self.ota = _ota.FirmwareOta(
            backend=self.backend, board_id=BOARD, version="0.4.0"
        )
        self.state_path = os.path.join(self.root, "config", "firmware", "state.json")

    def tearDown(self):
        mesh.reset()
        config_mod._CONFIG_ROOT = self._old_root
        shutil.rmtree(self.root, ignore_errors=True)

    def _state(self):
        with open(self.state_path) as f:
            return json.load(f)

    def _upload(self, ota=None, payload=None, version="0.5.0", chunks=(1000, 2500, 1500)):
        ota = ota or self.ota
        payload = payload or make_payload()
        header = make_header(payload, version=version)
        ota.begin(header)
        pos = 0
        result = None
        for size in chunks:
            if pos >= len(payload):
                break
            end = min(pos + size, len(payload))
            result = ota.write_chunk(pos, payload[pos:end])
            pos = end
        if pos < len(payload):
            result = ota.write_chunk(pos, payload[pos:])
        return payload, result

    def test_upload_writes_inactive_slot_with_padding_and_state(self):
        payload, result = self._upload()
        self.assertTrue(result["final"])
        self.assertEqual(result["version"], "0.5.0")
        self.assertEqual(result["slot"], "ota_1")
        self.assertEqual(result["sha256"], hashlib.sha256(payload).hexdigest())
        self.assertEqual(self.backend.writes["ota_0"], [])
        blocks = self.backend.writes["ota_1"]
        self.assertEqual(len(blocks), 2)
        self.assertEqual(blocks[0], (0, payload[:4096]))
        second = payload[4096:]
        self.assertEqual(blocks[1][0], 1)
        self.assertEqual(blocks[1][1][:len(second)], second)
        self.assertEqual(blocks[1][1][len(second):], b"\xff" * (4096 - len(second)))
        self.assertEqual(self.backend.boot_slot, "ota_1")
        state = self._state()
        self.assertEqual(state["pending"]["slot"], "ota_1")
        self.assertEqual(state["pending"]["version"], "0.5.0")
        self.assertNotIn("previous", state)
        status = self.ota.status()
        self.assertTrue(status["supported"])
        self.assertEqual(status["version"], "0.4.0")
        self.assertEqual(status["slot"], "ota_0")
        self.assertEqual(status["pending"]["version"], "0.5.0")
        self.assertIsNone(status["previous"])
        with self.assertRaises(ValueError):
            self.ota.begin(make_header(payload, version="0.6.0"))

    def test_exact_block_multiple_does_not_add_extra_block(self):
        payload = make_payload(8192)
        _p, result = self._upload(payload=payload, chunks=(8192,))
        self.assertTrue(result["final"])
        self.assertEqual(len(self.backend.writes["ota_1"]), 2)
        self.assertEqual(self.backend.writes["ota_1"][1][1], payload[4096:])

    def test_abort_and_write_failure_leave_boot_unchanged(self):
        config_mod._CONFIG_ROOT = os.path.join(self.root, "config")
        os.makedirs(os.path.join(self.root, "config", "firmware"))
        with open(self.state_path, "w") as f:
            json.dump({
                "current": {"version": "0.4.0", "slot": "ota_0"},
                "previous": {"version": "0.3.0", "slot": "ota_1"},
            }, f)
        payload = make_payload()
        self.ota.begin(make_header(payload))
        self.ota.write_chunk(0, payload[:100])
        self.assertEqual(self.ota.status()["upload"]["offset"], 100)
        self.assertIsNone(self._state().get("previous"))
        self.ota.abort()
        self.assertIsNone(self.ota.status()["upload"])
        self.assertIsNone(self.backend.boot_slot)

        self.backend.fail_write = True
        self.ota.begin(make_header(payload))
        with self.assertRaises(OSError):
            self.ota.write_chunk(0, payload)
        self.assertIsNone(self.backend.boot_slot)
        self.assertIsNone(self.ota.status()["upload"])

        self.backend.fail_write = False
        _p, result = self._upload(chunks=(len(payload),))
        self.assertTrue(result["final"])
        self.assertEqual(self.backend.boot_slot, "ota_1")

    def test_rejects_bad_packages_and_chunks(self):
        payload = make_payload()
        backend = FakeOtaBackend()
        ota = _ota.FirmwareOta(backend=backend, board_id=BOARD, version="0.4.0")
        with self.assertRaises(ValueError):
            ota.begin(make_header(payload, board="heltec_v3"))
        with self.assertRaises(ValueError):
            ota.begin(make_header(payload, size=backend.slot_size("ota_1") + 1))
        ota.begin(make_header(payload))
        with self.assertRaises(ValueError):
            ota.write_chunk(1, payload[:10])
        with self.assertRaises(ValueError):
            ota.write_chunk(0, b"\x00" + payload[1:])
        with self.assertRaises(ValueError):
            ota.write_chunk(0, b"")
        with self.assertRaises(ValueError):
            ota.write_chunk(0, payload + b"x")
        ota.abort()
        bad_sha = hashlib.sha256(b"different").digest()
        ota.begin(make_header(payload, sha256=bad_sha))
        with self.assertRaises(ValueError):
            ota.write_chunk(0, payload)
        self.assertIsNone(backend.boot_slot)
        self.assertIsNone(ota.status()["upload"])
        bad = _ota.FirmwareOta(backend=UnsupportedBackend(), board_id=BOARD)
        self.assertFalse(bad.status()["supported"])
        with self.assertRaises(ValueError):
            bad.begin(make_header(payload))
        with self.assertRaises(ValueError):
            bad.rollback()
        self.assertFalse(bad.confirm_boot())

    def test_confirm_boot_promotes_and_records_previous(self):
        _payload, _result = self._upload(version="0.5.0")
        self.backend.running = "ota_1"
        new_ota = _ota.FirmwareOta(
            backend=self.backend, board_id=BOARD, version="0.5.0"
        )
        self.assertTrue(new_ota.confirm_boot())
        self.assertEqual(self.backend.mark_valid_calls, 1)
        state = self._state()
        self.assertEqual(state["current"], {"version": "0.5.0", "slot": "ota_1"})
        self.assertEqual(state["previous"], {"version": "0.4.0", "slot": "ota_0"})
        self.assertNotIn("pending", state)
        status = new_ota.status()
        self.assertEqual(status["previous"]["version"], "0.4.0")

    def test_unconfirmed_boot_reconciles_automatic_rollback(self):
        _payload, _result = self._upload(version="0.5.0")
        # The new slot failed before confirming, so the old firmware boots.
        self.backend.running = "ota_0"
        old_ota = _ota.FirmwareOta(
            backend=self.backend, board_id=BOARD, version="0.4.0"
        )
        self.assertFalse(old_ota.confirm_boot())
        state = self._state()
        self.assertEqual(state["current"], {"version": "0.4.0", "slot": "ota_0"})
        self.assertEqual(state["last_failed"]["version"], "0.5.0")
        self.assertEqual(state["last_failed"]["slot"], "ota_1")
        self.assertNotIn("pending", state)
        self.assertNotIn("previous", state)
        self.assertEqual(self.backend.mark_valid_calls, 1)
        status = old_ota.status()
        self.assertEqual(status["last_failed"]["version"], "0.5.0")

    def test_manual_rollback_swaps_slots_after_confirmation(self):
        _payload, _result = self._upload(version="0.5.0")
        self.backend.running = "ota_1"
        new_ota = _ota.FirmwareOta(
            backend=self.backend, board_id=BOARD, version="0.5.0"
        )
        new_ota.confirm_boot()

        res = new_ota.rollback()
        self.assertTrue(res["reboot_required"])
        self.assertEqual(self.backend.boot_slot, "ota_0")
        self.assertEqual(self._state()["pending"]["action"], "rollback")

        self.backend.running = "ota_0"
        old_ota = _ota.FirmwareOta(
            backend=self.backend, board_id=BOARD, version="0.4.0"
        )
        self.assertTrue(old_ota.confirm_boot())
        state = self._state()
        self.assertEqual(state["current"], {"version": "0.4.0", "slot": "ota_0"})
        self.assertEqual(state["previous"], {"version": "0.5.0", "slot": "ota_1"})

        # A rollback target that fails to confirm is recorded and dropped.
        old_ota.rollback()
        self.backend.running = "ota_0"
        self.assertFalse(old_ota.confirm_boot())
        state = self._state()
        self.assertEqual(state["last_failed"]["version"], "0.5.0")
        self.assertNotIn("pending", state)
        self.assertNotIn("previous", state)
        with self.assertRaises(ValueError):
            old_ota.rollback()

    def test_first_boot_records_state_without_pending(self):
        old_ota = _ota.FirmwareOta(
            backend=self.backend, board_id=BOARD, version="0.4.0"
        )
        self.assertFalse(old_ota.confirm_boot())
        self.assertEqual(
            self._state()["current"], {"version": "0.4.0", "slot": "ota_0"}
        )
        self.assertNotIn("pending", self._state())


class OtaManagerTests(unittest.TestCase):
    def setUp(self):
        mesh.reset()
        self._old_root = config_mod._CONFIG_ROOT
        self.root = tempfile.mkdtemp(prefix="mcmpy-ota-manager-")
        config_mod._CONFIG_ROOT = os.path.join(self.root, "config")
        self.backend = FakeOtaBackend()
        self.ota = _ota.FirmwareOta(
            backend=self.backend, board_id=BOARD, version="0.4.0"
        )
        self.reset_calls = []
        self.svc = manager_mod.ManagerService(
            root=self.root,
            reset_fn=lambda: self.reset_calls.append(1),
            manager_port=8080,
            ota=self.ota,
        )
        self.password = "secret123"
        self.session_token = ""

    def tearDown(self):
        mesh.reset()
        config_mod._CONFIG_ROOT = self._old_root
        shutil.rmtree(self.root, ignore_errors=True)

    def call(self, method, path, body=None, auth=True):
        raw = b"" if body is None else json.dumps(body).encode()
        headers = {}
        if auth and self.session_token:
            headers["cookie"] = "mcmpy_session=" + self.session_token
        return self.svc.dispatch(method, path, raw, headers)

    def json_call(self, method, path, body=None, auth=True, expect=200):
        result = self.call(method, path, body, auth=auth)
        status, ctype, payload = result[0], result[1], result[2]
        self.assertEqual(status, expect, payload)
        self.assertEqual(ctype, "application/json")
        doc = json.loads(payload)
        if expect == 200 and isinstance(doc, dict) and doc.get("token"):
            self.session_token = doc["token"]
        return doc

    def setup_password(self):
        doc = self.json_call("POST", "/api/setup", {"password": self.password}, auth=False)
        self.session_token = doc["token"]

    def test_manager_firmware_endpoints_and_auth(self):
        self.setup_password()
        self.json_call("GET", "/api/firmware", auth=False, expect=401)
        status = self.json_call("GET", "/api/firmware")
        self.assertTrue(status["supported"])
        self.assertEqual(status["board"], BOARD)
        self.assertEqual(status["version"], "0.4.0")
        self.assertIsNone(status["pending"])

        payload = make_payload()
        header = make_header(payload, version="0.5.0")
        self.json_call("POST", "/api/firmware/begin", {
            "header_b64": base64.b64encode(header).decode()
        })
        final = None
        for offset in range(0, len(payload), 1200):
            chunk = payload[offset:offset + 1200]
            final = self.json_call("POST", "/api/firmware/write", {
                "offset": offset,
                "data_b64": base64.b64encode(chunk).decode(),
            })
        self.assertTrue(final["final"])
        self.assertEqual(self.backend.boot_slot, "ota_1")
        status = self.json_call("GET", "/api/firmware")
        self.assertEqual(status["pending"]["version"], "0.5.0")
        self.json_call("GET", "/api/firmware", auth=False, expect=401)
        self.json_call("POST", "/api/firmware/begin", {
            "header_b64": base64.b64encode(header).decode()
        }, expect=400)
        self.json_call("POST", "/api/firmware/abort", {})
        self.json_call("POST", "/api/firmware/rollback", {}, expect=400)
        self.json_call("POST", "/api/reboot", {})
        self.assertTrue(self.svc.pending_reboot)

    def test_manager_unsupported_and_static_ui_markers(self):
        default_svc = manager_mod.ManagerService(
            root=self.root,
            reset_fn=lambda: self.reset_calls.append(1),
            manager_port=8080,
        )
        self.svc = default_svc
        self.setup_password()
        status = self.json_call("GET", "/api/firmware")
        self.assertFalse(status["supported"])
        self.json_call("POST", "/api/firmware/begin", {
            "header_b64": base64.b64encode(make_header(make_payload())).decode()
        }, expect=400)
        self.json_call("POST", "/api/firmware/rollback", {}, expect=400)

        self.svc = manager_mod.ManagerService(
            root=self.root, manager_port=8080, ota=self.ota
        )
        status, _ct, html, _headers = self.call("GET", "/", auth=False)
        self.assertEqual(status, 200)
        for marker in (
            b'id="firmwareCard"', b'id="firmwareStatus"',
            b'id="firmwareInstallBtn"', b'id="firmwareRollbackBtn"',
            b'id="firmwareInput"', b'accept=".ota"',
        ):
            self.assertIn(marker, html)
        status, _ct, js, _headers = self.call("GET", "/app.js", auth=False)
        self.assertEqual(status, 200)
        for marker in (
            b"function parseOtaHeader", b"MCMPYOTA", b"function installFirmwareFile",
            b"function rollbackFirmware", b"/api/firmware/begin",
            b"/api/firmware/write", b"/api/firmware/rollback",
        ):
            self.assertIn(marker, js)


class OtaBootHookTests(unittest.TestCase):
    def setUp(self):
        self._old_root = config_mod._CONFIG_ROOT
        self.root = tempfile.mkdtemp(prefix="mcmpy-ota-boot-")
        config_mod._CONFIG_ROOT = os.path.join(self.root, "config")

    def tearDown(self):
        config_mod._CONFIG_ROOT = self._old_root
        shutil.rmtree(self.root, ignore_errors=True)

    def test_boot_hook_confirms_pending_firmware_before_manager_fallback(self):
        with mock.patch.object(_apps, "boot_decision", return_value={"mode": "manager", "reason": "flag"}), \
                mock.patch.object(_apps, "_run_manager_and_exit") as manager, \
                mock.patch.object(_ota, "confirm_boot", return_value=True) as confirm:
            _apps.boot_entry()
        self.assertEqual(confirm.call_count, 1)
        self.assertEqual(manager.call_count, 1)


if __name__ == "__main__":
    unittest.main()
