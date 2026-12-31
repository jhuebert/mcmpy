import asyncio
import hashlib
import json
import os
import shutil
import struct
import sys
import tempfile
import types
import unittest
from unittest import mock

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.join(ROOT, "sdk"))

import mcmpy as mesh
from mcmpy import _config as config_mod
from mcmpy._runtime import Runtime  # noqa: E402
from mcmpy.meshcore_companion import (  # noqa: E402
    CMD_ADD_UPDATE_CONTACT,
    CMD_APP_START,
    CMD_DEVICE_QUERY,
    CMD_GET_BATT_AND_STORAGE,
    CMD_GET_CHANNEL,
    CMD_GET_CONTACT_BY_KEY,
    CMD_GET_CONTACTS,
    CMD_GET_CUSTOM_VARS,
    CMD_GET_DEVICE_TIME,
    CMD_GET_STATS,
    CMD_HAS_CONNECTION,
    CMD_LOGOUT,
    CMD_REMOVE_CONTACT,
    CMD_RUN_CLI_COMMAND,
    CMD_SEND_RAW_PACKET,
    CMD_SEND_TXT_MSG,
    CMD_SET_ADVERT_LATLON,
    CMD_SET_ADVERT_NAME,
    CMD_SET_CHANNEL,
    CMD_SET_CUSTOM_VAR,
    CMD_SET_DEVICE_TIME,
    CMD_SET_RADIO_PARAMS,
    CMD_SET_RADIO_TX_POWER,
    CMD_SYNC_NEXT_MESSAGE,
    ERR_CODE_ILLEGAL_ARG,
    ERR_CODE_NOT_FOUND,
    ERR_CODE_UNSUPPORTED_CMD,
    RESP_CODE_BATT_AND_STORAGE,
    RESP_CODE_CHANNEL_INFO,
    RESP_CODE_CLI_REPLY,
    RESP_CODE_CONTACT,
    RESP_CODE_CONTACTS_START,
    RESP_CODE_CUSTOM_VARS,
    RESP_CODE_CURR_TIME,
    RESP_CODE_DEVICE_INFO,
    RESP_CODE_END_OF_CONTACTS,
    RESP_CODE_ERR,
    RESP_CODE_NO_MORE_MESSAGES,
    RESP_CODE_OK,
    RESP_CODE_SELF_INFO,
    RESP_CODE_STATS,
    MeshCoreCompanionSession,
    MemoryByteTransport,
    SessionACL,
    start_meshcore_tcp_server,
)
from mcmpy._model import build_packet  # noqa: E402

from _helpers import frame, read_frame

LIB = os.environ.get("MCMPY_LIB", os.path.join(ROOT, "build", "libmcmpy.so"))


def make_rt(name="mc-companion"):
    return Runtime(name=name, lib_path=LIB)


class ProtocolUnitTests(unittest.TestCase):
    def setUp(self):
        self._old_config_root = config_mod._CONFIG_ROOT
        self.tmp = tempfile.mkdtemp(prefix="mcmpy-mc-unit-")
        config_mod._CONFIG_ROOT = self.tmp
        self.rt = make_rt()
        self.rt.set_radio_params(869525, 62500, 8, 5)
        self.rt.set_tx_power(22)
        self.rt.add_channel("home", psk=b"secret")
        self.rt.add_contact(b"\x11" * 32, "alice", 1, 0, last_seen=100)
        self.rt.start(0)
        self.session = MeshCoreCompanionSession(self.rt, None, admin=True)

    def tearDown(self):
        config_mod._CONFIG_ROOT = self._old_config_root
        shutil.rmtree(self.tmp, ignore_errors=True)

    def cmd(self, cmd, data=b""):
        return self.session.handle_payload(bytes((cmd,)) + data)

    def test_app_start_self_info(self):
        frames = self.session.handle_payload(b"\x01\x03      mccli")
        self.assertEqual(len(frames), 1)
        f = frames[0]
        self.assertEqual(f[0], RESP_CODE_SELF_INFO)
        self.assertEqual(f[1], 1)
        self.assertEqual(f[2], 22)
        self.assertEqual(f[3], 22)
        self.assertEqual(f[4:36], self.rt.pubkey)
        lat, lon = struct.unpack_from("<ii", f, 36)
        self.assertEqual((lat, lon), (0, 0))
        freq_khz, bw_hz = struct.unpack_from("<II", f, 48)
        self.assertEqual((freq_khz, bw_hz), (869525, 62500))
        self.assertEqual(f[56], 8)
        self.assertEqual(f[57], 5)
        self.assertEqual(f[58:], b"mc-companion")

    def test_device_query(self):
        f = self.cmd(CMD_DEVICE_QUERY, b"\x03")[0]
        self.assertEqual(f[0], RESP_CODE_DEVICE_INFO)
        self.assertEqual(f[1], 14)
        self.assertEqual(f[2], 127)
        self.assertEqual(f[3], 40)
        self.assertEqual(len(f), 82)
        self.assertEqual(f[8:20].rstrip(b"\x00"), b"2026-12-18")
        self.assertEqual(f[20:60].rstrip(b"\x00"), b"mcmpy")
        self.assertTrue(f[60:80].rstrip(b"\x00").startswith(b"0."))
        self.assertEqual(f[80:], b"\x00\x00")

    def test_device_query_model_uses_board_profile(self):
        with open(os.path.join(ROOT, "boards", "xiao_s3_wio.json")) as fh:
            profile = json.load(fh)
        fake = types.ModuleType("_mcmpy_board")
        fake.PROFILE = profile
        sys.modules["_mcmpy_board"] = fake
        try:
            f = self.cmd(CMD_DEVICE_QUERY, b"\x03")[0]
        finally:
            del sys.modules["_mcmpy_board"]
        self.assertEqual(
            f[20:60].rstrip(b"\x00"), b"mcmpy Seeed XIAO ESP32-S3 + Wio-SX1262"
        )

    def test_cli_prv_key_pin_and_gps(self):
        # CLI private key access requires allow_secrets at the runtime layer.
        self.assertEqual(self.rt.run_command("get prv.key"), "??: prv.key")
        key_hex = bytes(self.rt.export_private_key()).hex()
        f = self.cmd(CMD_RUN_CLI_COMMAND, ("get prv.key").encode())[0]
        self.assertEqual(f[0], RESP_CODE_CLI_REPLY)
        self.assertEqual(f[1:], ("> " + key_hex).encode())
        f = self.cmd(CMD_RUN_CLI_COMMAND, ("set prv.key " + key_hex).encode())[0]
        self.assertEqual(f[1:], b"OK")
        # Correlation tag prefix is preserved in the reply.
        f = self.cmd(CMD_RUN_CLI_COMMAND, b"A7|get prv.key")[0]
        self.assertTrue(f[1:].startswith(b"A7|> "))
        # Non-admin direct sessions may still read the key when secrets are
        # allowed (mirrors binary CMD_EXPORT_PRIVATE_KEY gating), but no
        # other CLI commands open up.
        plain = MeshCoreCompanionSession(self.rt, None, admin=False)
        f = plain.handle_payload(bytes((CMD_RUN_CLI_COMMAND,)) + b"get prv.key")[0]
        self.assertEqual(f[1:], ("> " + key_hex).encode())
        f = plain.handle_payload(bytes((CMD_RUN_CLI_COMMAND,)) + b"ver")[0]
        self.assertEqual(f, bytes((RESP_CODE_ERR, ERR_CODE_UNSUPPORTED_CMD)))
        locked = MeshCoreCompanionSession(
            self.rt, None, acl=SessionACL(admin=False, allow_secrets=False)
        )
        f = locked.handle_payload(bytes((CMD_RUN_CLI_COMMAND,)) + b"get prv.key")[0]
        self.assertEqual(f, bytes((RESP_CODE_ERR, ERR_CODE_UNSUPPORTED_CMD)))
        # BLE PIN via CLI get/set.
        f = self.cmd(CMD_RUN_CLI_COMMAND, b"get pin")[0]
        self.assertEqual(f[1:], b"> 0")
        f = self.cmd(CMD_RUN_CLI_COMMAND, b"set pin 234567")[0]
        self.assertEqual(f[1:], b"OK")
        self.assertEqual(self.rt.ble_pin, 234567)
        f = self.cmd(CMD_RUN_CLI_COMMAND, b"set pin 42")[0]
        self.assertTrue(f[1:].startswith(b"Error"))
        # Phone-GPS custom variables via CLI.
        f = self.cmd(CMD_RUN_CLI_COMMAND, b"get gps")[0]
        self.assertEqual(f[1:], b"> 0")
        self.assertEqual(self.cmd(CMD_RUN_CLI_COMMAND, b"set gps 1")[0][1:], b"OK")
        self.assertEqual(self.cmd(CMD_RUN_CLI_COMMAND, b"get gps")[0][1:], b"> 1")
        self.assertEqual(self.cmd(CMD_RUN_CLI_COMMAND, b"set gps_interval 60")[0][1:], b"OK")
        self.assertEqual(self.cmd(CMD_RUN_CLI_COMMAND, b"get gps_interval")[0][1:], b"> 60")

    def test_cli_wifi_and_mcmpy_manager_boot(self):
        self.assertEqual(
            self.cmd(CMD_RUN_CLI_COMMAND, b"powersaving")[0][1:],
            b"error: unknown command 'powersaving'",
        )
        self.assertEqual(
            self.cmd(CMD_RUN_CLI_COMMAND, b"poweroff")[0][1:],
            b"error: unknown command 'poweroff'",
        )
        self.assertEqual(
            self.cmd(CMD_RUN_CLI_COMMAND, b"stats-core")[0][1:],
            b"error: unknown command 'stats-core'",
        )
        self.assertEqual(
            self.rt.run_command("set wifi.ssid x", role="client"), "Error, admin required"
        )

        # WiFi settings persist to NetworkConfig and mask secrets without
        # secret access.
        self.assertEqual(self.cmd(CMD_RUN_CLI_COMMAND, b"get wifi.mode")[0][1:], b"> sta_ap")
        self.assertEqual(self.cmd(CMD_RUN_CLI_COMMAND, b"set wifi.ssid FieldNet")[0][1:], b"OK")
        self.assertEqual(self.cmd(CMD_RUN_CLI_COMMAND, b"set wifi.pwd field-secret")[0][1:], b"OK")
        self.assertEqual(self.cmd(CMD_RUN_CLI_COMMAND, b"set wifi.hostname relay-1")[0][1:], b"OK")
        self.assertEqual(self.cmd(CMD_RUN_CLI_COMMAND, b"set wifi.ap.ssid FieldAP")[0][1:], b"OK")
        self.assertEqual(
            self.cmd(CMD_RUN_CLI_COMMAND, b"set wifi.ap.pwd field-ap-secret")[0][1:], b"OK"
        )
        self.assertEqual(self.cmd(CMD_RUN_CLI_COMMAND, b"set wifi.mode sta")[0][1:], b"OK")
        net_saved = os.path.join(self.tmp, "network", "config.json")
        with open(net_saved) as fh:
            doc = json.load(fh)
        self.assertEqual(doc["mode"], "sta")
        self.assertEqual(doc["sta_ssid"], "FieldNet")
        self.assertEqual(doc["sta_password"], "field-secret")
        self.assertEqual(doc["sta_hostname"], "relay-1")
        self.assertEqual(doc["ap_ssid"], "FieldAP")
        self.assertEqual(doc["ap_password"], "field-ap-secret")
        self.assertEqual(self.cmd(CMD_RUN_CLI_COMMAND, b"get wifi.ssid")[0][1:], b"> FieldNet")
        self.assertEqual(self.cmd(CMD_RUN_CLI_COMMAND, b"get wifi.mode")[0][1:], b"> sta")
        self.assertEqual(self.cmd(CMD_RUN_CLI_COMMAND, b"get wifi.ap.ssid")[0][1:], b"> FieldAP")
        self.assertEqual(
            self.cmd(CMD_RUN_CLI_COMMAND, b"get wifi.pwd")[0][1:], b"> field-secret"
        )
        self.assertEqual(
            self.rt.run_command("get wifi.pwd", role="admin"), "> ***"
        )
        self.assertEqual(self.cmd(CMD_RUN_CLI_COMMAND, b"set wifi.mode bogus")[0][1:], b"Error, mode must be ap, sta or sta_ap")
        self.assertEqual(self.cmd(CMD_RUN_CLI_COMMAND, b"set wifi.ap.pwd short")[0][1:], b"Error, ap_password must be at least 8 characters")
        # Runtime wifi enabled starts/stops the saved session.
        with mock.patch.object(mesh.net, "wifi_enable", return_value=True) as enable, \
                mock.patch.object(mesh.net, "schedule_disable", return_value=True) as disable:
            self.assertEqual(self.cmd(CMD_RUN_CLI_COMMAND, b"set wifi.enabled on")[0][1:], b"OK - starting")
            enable.assert_called_once()
            self.assertEqual(self.cmd(CMD_RUN_CLI_COMMAND, b"set wifi.enabled off")[0][1:], b"OK - stopping")
            disable.assert_called_once()
            enable.side_effect = ValueError("WiFi is not configured")
            self.assertEqual(
                self.cmd(CMD_RUN_CLI_COMMAND, b"set wifi.enabled on")[0][1:],
                b"Error, WiFi is not configured",
            )

        # mcmpy manager boot sets the flag without resetting.
        self.assertEqual(self.cmd(CMD_RUN_CLI_COMMAND, b"mcmpy")[0][1:], b"mcmpy commands: manager boot, power")
        power_out = self.rt.run_command("mcmpy power", role="owner")
        self.assertIn("cpu_freq_hz=", power_out)
        self.assertIn("pm_light_sleep=", power_out)
        self.assertTrue(
            self.cmd(CMD_RUN_CLI_COMMAND, b"mcmpy manager bogus")[0][1:].startswith(
                b"error: unknown mcmpy command"
            )
        )
        flag = os.path.join(self.tmp, "manager", "manager.flag")
        with mock.patch.object(mesh.boards, "embedded_profile", return_value={"image": "kernel"}):
            self.assertEqual(
                self.cmd(CMD_RUN_CLI_COMMAND, b"mcmpy manager boot")[0][1:],
                b"error: manager mode not available",
            )
        self.assertFalse(os.path.exists(flag))
        with mock.patch.object(
            mesh.boards, "embedded_profile", return_value={"id": "xiao_s3_wio"}
        ):
            self.assertEqual(
                self.cmd(CMD_RUN_CLI_COMMAND, b"mcmpy manager boot")[0][1:],
                b"OK - manager mode on next boot",
            )
        os.remove(flag)
        self.assertEqual(
            self.cmd(CMD_RUN_CLI_COMMAND, b"mcmpy manager boot")[0][1:],
            b"OK - manager mode on next boot",
        )
        self.assertTrue(os.path.exists(flag))
        self.assertEqual(
            self.rt.run_command("mcmpy manager boot", role="client"), "Error, admin required"
        )

    def test_time_name_latlon(self):
        f = self.cmd(CMD_GET_DEVICE_TIME)[0]
        self.assertEqual(f[0], RESP_CODE_CURR_TIME)
        self.assertEqual(len(f), 5)
        cur = struct.unpack("<I", self.cmd(CMD_GET_DEVICE_TIME)[0][1:5])[0]
        future = (cur + 1000) & 0xFFFFFFFF
        self.assertEqual(self.cmd(CMD_SET_DEVICE_TIME, struct.pack("<I", future))[0], b"\x00")
        f = self.cmd(CMD_GET_DEVICE_TIME)[0]
        got = struct.unpack("<I", f[1:5])[0]
        self.assertTrue(abs(got - future) <= 2, got)
        self.assertEqual(self.cmd(CMD_SET_DEVICE_TIME, struct.pack("<I", cur))[0][0], RESP_CODE_ERR)
        self.assertEqual(self.cmd(CMD_SET_ADVERT_NAME, b"renamed\x00")[0], b"\x00")
        self.assertEqual(self.rt.name, "renamed")
        # Name truncation is on 31 UTF-8 bytes without splitting a codepoint.
        snowman = "a" * 30 + "\u2603" + "b"
        self.assertEqual(self.cmd(CMD_SET_ADVERT_NAME, snowman.encode())[0], b"\x00")
        self.assertEqual(self.rt.name, "a" * 30)
        self.assertEqual(self.cmd(CMD_SET_ADVERT_NAME, b"renamed\x00")[0], b"\x00")
        self.assertTrue(self.cmd(CMD_APP_START, b"\x03" + b"\x00" * 6)[0].endswith(b"renamed"))
        self.assertEqual(self.cmd(CMD_SET_ADVERT_LATLON, struct.pack("<ii", 40712800, -74006000))[0], b"\x00")
        self.assertEqual(self.rt.latitude, 40712800)
        self.assertEqual(self.rt.longitude, -74006000)
        self.assertEqual(self.cmd(CMD_SET_ADVERT_LATLON, b"\x00")[0][0], RESP_CODE_ERR)

    def test_contacts(self):
        frames = self.cmd(CMD_GET_CONTACTS, b"\x00\x00\x00\x00")
        self.assertEqual(len(frames), 3)
        self.assertEqual(frames[0][0], RESP_CODE_CONTACTS_START)
        self.assertEqual(struct.unpack("<I", frames[0][1:5])[0], 1)
        c = frames[1]
        self.assertEqual(c[0], RESP_CODE_CONTACT)
        self.assertEqual(c[1:33], b"\x11" * 32)
        self.assertEqual(c[33], 1)
        self.assertEqual(c[34], 0)
        self.assertEqual(c[35], 0xFF)
        self.assertEqual(c[100:132].rstrip(b"\x00"), b"alice")
        self.assertEqual(frames[2][0], RESP_CODE_END_OF_CONTACTS)
        self.assertEqual(struct.unpack("<I", frames[2][1:5])[0], 100)

        # Add/update contact via protocol
        pub = b"\x22" * 32
        payload = bytearray()
        payload.extend(pub)
        payload.append(1)  # adv type
        payload.append(2)  # flags
        payload.append(0xFF)  # out path len
        payload.extend(b"\x00" * 64)
        payload.extend(b"bob".ljust(32, b"\x00"))
        payload.extend(struct.pack("<IiiI", 555, 0, 0, 555))
        self.assertEqual(self.cmd(CMD_ADD_UPDATE_CONTACT, bytes(payload))[0], b"\x00")
        c = self.cmd(CMD_GET_CONTACT_BY_KEY, pub)[0]
        self.assertEqual(c[0], RESP_CODE_CONTACT)
        self.assertEqual(c[100:132].rstrip(b"\x00"), b"bob")
        # Small-order pubkeys are refused at the companion boundary.
        zero_payload = bytearray(payload)
        zero_payload[0:32] = b"\x00" * 32
        self.assertEqual(
            self.cmd(CMD_ADD_UPDATE_CONTACT, bytes(zero_payload))[0][0], RESP_CODE_ERR
        )
        # Invalid path encoding/length is rejected instead of over-reading.
        bad = bytearray(payload)
        bad[34] = 0x3F  # 63 one-byte hops, but the frame has too few path bytes
        short = bytes(bad[:50])
        self.assertEqual(
            self.cmd(CMD_ADD_UPDATE_CONTACT, short)[0][0], RESP_CODE_ERR
        )
        # A stale app-supplied advert timestamp cannot lower the replay guard.
        stale = bytearray(payload)
        struct.pack_into("<I", stale, 35 + 64 + 32, 100)
        self.assertEqual(self.cmd(CMD_ADD_UPDATE_CONTACT, bytes(stale))[0], b"\x00")
        self.assertEqual(self.rt.contact_find(pub).last_advert, 555)
        # Contact lastmod round-trips separately from last_seen: a since
        # filter at 554 returns bob (lastmod 555) but not alice (100).
        self.assertEqual(struct.unpack_from("<I", c, 144)[0], 555)
        frames = self.cmd(CMD_GET_CONTACTS, struct.pack("<I", 554))
        self.assertEqual(len(frames), 3)
        self.assertEqual(frames[0][0], RESP_CODE_CONTACTS_START)
        self.assertEqual(struct.unpack("<I", frames[0][1:5])[0], 2)
        self.assertEqual(frames[1][100:132].rstrip(b"\x00"), b"bob")
        self.assertEqual(frames[2][0], RESP_CODE_END_OF_CONTACTS)
        self.assertEqual(struct.unpack("<I", frames[2][1:5])[0], 555)
        self.assertEqual(self.cmd(CMD_REMOVE_CONTACT, pub)[0], b"\x00")
        self.assertEqual(self.cmd(CMD_GET_CONTACT_BY_KEY, pub)[0][0], RESP_CODE_ERR)
        self.assertEqual(self.cmd(CMD_GET_CONTACT_BY_KEY, pub)[0][1], ERR_CODE_NOT_FOUND)
        self.assertEqual(self.cmd(CMD_REMOVE_CONTACT, pub)[0][1], ERR_CODE_NOT_FOUND)

    def test_channels(self):
        secret = bytes(range(16))
        name = b"chan1".ljust(32, b"\x00")
        self.assertEqual(self.cmd(CMD_SET_CHANNEL, bytes((1,)) + name + secret)[0], b"\x00")
        f = self.cmd(CMD_GET_CHANNEL, b"\x01")[0]
        self.assertEqual(f[0], RESP_CODE_CHANNEL_INFO)
        self.assertEqual(f[1], 1)
        self.assertEqual(f[2:34].rstrip(b"\x00"), b"chan1")
        self.assertEqual(f[34:50], secret)
        info = self.rt.channel_at(1)
        self.assertEqual(info[0], "chan1")
        self.assertEqual(info[1], hashlib.sha256(secret).digest()[0])
        self.assertEqual(info[2], secret)

        # GET_CHANNEL with no argument returns all 40 MeshCore slots.
        frames = self.cmd(CMD_GET_CHANNEL)
        self.assertEqual(len(frames), 40)
        self.assertEqual(frames[0][2:34].rstrip(b"\x00"), b"home")
        self.assertEqual(frames[2][2:34].rstrip(b"\x00"), b"")

        # Channel indices cover the MeshCore 40-slot protocol range.
        high_secret = bytes(range(16, 32))
        high_name = b"chan39".ljust(32, b"\x00")
        self.assertEqual(self.cmd(CMD_SET_CHANNEL, bytes((39,)) + high_name + high_secret)[0], b"\x00")
        f = self.cmd(CMD_GET_CHANNEL, b"\x27")[0]
        self.assertEqual(f[0], RESP_CODE_CHANNEL_INFO)
        self.assertEqual(f[1], 39)
        self.assertEqual(f[2:34].rstrip(b"\x00"), b"chan39")
        self.assertEqual(f[34:50], high_secret)
        self.assertEqual(self.rt.channel_at(39)[0], "chan39")
        self.assertEqual(self.cmd(CMD_GET_CHANNEL, b"\x28")[0][0], RESP_CODE_ERR)

        # Empty name clears the slot.
        self.assertEqual(self.cmd(CMD_SET_CHANNEL, bytes((1,)) + b"\x00" * 32 + b"\x00" * 16)[0], b"\x00")
        self.assertEqual(self.cmd(CMD_GET_CHANNEL, b"\x01")[0][2:34], b"\x00" * 32)
        self.assertEqual(self.cmd(CMD_SET_CHANNEL, b"\x00")[0][0], RESP_CODE_ERR)
        self.assertEqual(self.cmd(CMD_GET_CHANNEL, b"\xff")[0][1], ERR_CODE_NOT_FOUND)

    def test_radio_params_and_stats(self):
        params = struct.pack("<IIBB", 915000, 125000, 9, 6)
        self.assertEqual(self.cmd(CMD_SET_RADIO_PARAMS, params)[0], b"\x00")
        self.assertEqual((self.rt.freq_khz, self.rt.bw_hz, self.rt.sf, self.rt.cr), (915000, 125000, 9, 6))
        f = self.cmd(CMD_APP_START, b"\x03" + b"\x00" * 6)[0]
        self.assertEqual(struct.unpack_from("<II", f, 48), (915000, 125000))
        self.assertEqual((f[56], f[57]), (9, 6))
        bad = struct.pack("<IIBB", 915000, 125000, 13, 6)
        self.assertEqual(self.cmd(CMD_SET_RADIO_PARAMS, bad)[0][0], RESP_CODE_ERR)
        self.assertEqual(self.cmd(CMD_SET_RADIO_PARAMS, b"\x00")[0][1], ERR_CODE_ILLEGAL_ARG)

        self.assertEqual(self.cmd(CMD_SET_RADIO_TX_POWER, bytes((20,)))[0], b"\x00")
        self.assertEqual(self.rt.tx_power, 20)
        self.assertEqual(self.cmd(CMD_SET_RADIO_TX_POWER, bytes((40,)))[0][0], RESP_CODE_ERR)

        self.rt.battery_mv = 4100
        f = self.cmd(CMD_GET_BATT_AND_STORAGE)[0]
        self.assertEqual(f[0], RESP_CODE_BATT_AND_STORAGE)
        # Storage figures are refreshed live from the filesystem.
        self.assertEqual(struct.unpack_from("<H", f, 1)[0], 4100)
        self.assertEqual(len(f), 11)

        for st_type, expected_len in ((0, 11), (1, 14), (2, 30)):
            f = self.cmd(CMD_GET_STATS, bytes((st_type,)))[0]
            self.assertEqual(f[0], RESP_CODE_STATS)
            self.assertEqual(f[1], st_type)
            self.assertEqual(len(f), expected_len)
        with mock.patch.object(mesh.clock, "uptime_seconds", return_value=12345):
            f = self.cmd(CMD_GET_STATS, b"\x00")[0]
            self.assertEqual(struct.unpack_from("<I", f, 4)[0], 12345)
        self.assertEqual(self.cmd(CMD_GET_STATS, b"\x09")[0][0], RESP_CODE_ERR)

        class FakeRadioMod:
            @staticmethod
            def radio_status():
                return (1, 1, 0, 0, 0, 0, -105)

        old_mod = mesh.radio._mod
        mesh.radio._mod = FakeRadioMod
        try:
            with mock.patch.object(
                self.rt,
                "stats",
                return_value={
                    "rx_total": 10,
                    "rx_valid": 7,
                    "rx_flood": 4,
                    "rx_errors": 2,
                    "tx_total": 8,
                    "tx_flood": 3,
                    "tx_direct": 5,
                    "tx_airtime_ms": 12345,
                    "rx_airtime_ms": 67890,
                    "tx_queue_len": 6,
                },
            ):
                f = self.cmd(CMD_GET_STATS, bytes((1,)))[0]
                self.assertEqual(struct.unpack_from("<h", f, 2)[0], -105)
                self.assertEqual(struct.unpack_from("<II", f, 6), (12, 67))
                f = self.cmd(CMD_GET_STATS, bytes((2,)))[0]
                self.assertEqual(
                    struct.unpack_from("<IIIIIII", f, 2),
                    (10, 8, 3, 5, 4, 3, 2),
                )
                f = self.cmd(CMD_GET_STATS, bytes((0,)))[0]
                self.assertEqual(f[10], 6)
        finally:
            mesh.radio._mod = old_mod

        self.assertEqual(self.cmd(CMD_SYNC_NEXT_MESSAGE)[0], bytes((RESP_CODE_NO_MORE_MESSAGES,)))
        pub = b"\x11" * 32
        self.assertEqual(self.cmd(CMD_HAS_CONNECTION, pub)[0], bytes((RESP_CODE_ERR, ERR_CODE_NOT_FOUND)))
        self.assertEqual(self.cmd(CMD_LOGOUT, pub)[0], b"\x00")

    def test_raw_cli_custom_vars_unsupported(self):
        raw = build_packet(mesh.Route.FLOOD, mesh.PacketType.RAW_CUSTOM, b"raw")
        self.assertEqual(self.cmd(CMD_SEND_RAW_PACKET, b"\x00" + raw)[0], b"\x00")
        self.rt.step(0)  # queued raw packet is transmitted
        self.assertEqual(self.cmd(CMD_SEND_RAW_PACKET, b"\x00\x01")[0][0], RESP_CODE_ERR)

        @self.rt.command("secretcmd", admin=True)
        def secretcmd(ctx):
            ctx.reply("done " + ctx.args)

        f = self.cmd(CMD_RUN_CLI_COMMAND, b"secretcmd x")[0]
        self.assertEqual(f[0], RESP_CODE_CLI_REPLY)
        self.assertEqual(f[1:], b"done x")
        non_admin = MeshCoreCompanionSession(self.rt, None, admin=False)
        f = non_admin.handle_payload(bytes((CMD_RUN_CLI_COMMAND,)) + b"secretcmd x")[0]
        self.assertEqual(f[0], RESP_CODE_ERR)
        self.assertEqual(f[1], ERR_CODE_UNSUPPORTED_CMD)

        # Firmware-style CLI commands, as sent by client apps to a stock
        # companion (MeshChameleon physical allowlist, official app CLI).
        for line in (b"ver", b"board", b"get radio", b"get af", b"get dutycycle", b"get name", b"get rxdelay"):
            f = self.cmd(CMD_RUN_CLI_COMMAND, line)[0]
            self.assertEqual(f[0], RESP_CODE_CLI_REPLY, line)
            self.assertTrue(f[1:], line)
        self.assertEqual(self.cmd(CMD_RUN_CLI_COMMAND, b"set dutycycle 10")[0][1:], b"OK - 10.0%")
        self.assertEqual(self.cmd(CMD_RUN_CLI_COMMAND, b"get af")[0][1:], b"> 9.0")
        self.assertEqual(self.cmd(CMD_RUN_CLI_COMMAND, b"set af 99")[0][1:], b"ERROR: af must be 0-9")
        self.assertEqual(self.cmd(CMD_RUN_CLI_COMMAND, b"set radio 869.525,62.5,8,5")[0][1:], b"OK")
        self.assertIn(b"869.525", self.cmd(CMD_RUN_CLI_COMMAND, b"get radio")[0][1:])

        # CAD/LBT defaults on (OpenHop); set/get roundtrip with busy count.
        self.assertEqual(self.rt.cad_enabled, 1)
        self.assertEqual(self.cmd(CMD_RUN_CLI_COMMAND, b"get cad")[0][1:], b"> on; channel busy: 0")
        self.assertEqual(self.cmd(CMD_RUN_CLI_COMMAND, b"set cad off")[0][1:], b"OK")
        self.assertEqual(self.rt.cad_enabled, 0)
        self.assertEqual(self.cmd(CMD_RUN_CLI_COMMAND, b"get cad")[0][1:], b"> off; channel busy: 0")
        self.assertEqual(self.cmd(CMD_RUN_CLI_COMMAND, b"set cad on")[0][1:], b"OK")
        self.assertEqual(self.rt.cad_enabled, 1)

        self.assertEqual(self.cmd(CMD_SET_CUSTOM_VAR, b"foo:bar")[0], b"\x00")
        f = self.cmd(CMD_GET_CUSTOM_VARS)[0]
        self.assertEqual(f[0], RESP_CODE_CUSTOM_VARS)
        self.assertEqual(f[1:], b"gps:0,gps_interval:0,foo:bar")
        # GPS custom vars roundtrip; wifi vars are not exposed per companion.
        self.assertEqual(self.cmd(CMD_SET_CUSTOM_VAR, b"gps:1")[0], b"\x00")
        self.assertEqual(self.cmd(CMD_SET_CUSTOM_VAR, b"gps_interval:30")[0], b"\x00")
        f = self.cmd(CMD_GET_CUSTOM_VARS)[0]
        self.assertIn(b"gps:1,gps_interval:30", f[1:])
        self.assertEqual(
            self.cmd(CMD_SET_CUSTOM_VAR, b"gps:2")[0],
            bytes((RESP_CODE_ERR, ERR_CODE_ILLEGAL_ARG)),
        )
        self.assertEqual(
            self.cmd(CMD_SET_CUSTOM_VAR, b"wifi.ssid:home")[0],
            bytes((RESP_CODE_ERR, ERR_CODE_ILLEGAL_ARG)),
        )
        # Multi-byte custom vars are bounded by encoded bytes, not characters.
        for i in range(20):
            self.assertTrue(self.rt.kv_set(
                "custom.k%02d" % i, ("\u00e9" * 20).encode("utf-8")
            ))
        f = self.cmd(CMD_GET_CUSTOM_VARS)[0]
        self.assertEqual(f[0], RESP_CODE_CUSTOM_VARS)
        body = f[1:]
        self.assertLessEqual(1 + len(body), 176)
        body.decode("utf-8")
        self.assertGreater(len(body), 140)

        # Sending to an unknown contact is NOT_FOUND; an actually unsupported
        # command still returns UNSUPPORTED_CMD.
        f = self.cmd(CMD_SEND_TXT_MSG, b"\x00" * 12 + b"x")[0]
        self.assertEqual(f[0], RESP_CODE_ERR)
        self.assertEqual(f[1], ERR_CODE_NOT_FOUND)
        f = self.cmd(CMD_SEND_TXT_MSG, b"\x00" * 12)[0]
        self.assertEqual(f[0], RESP_CODE_ERR)
        self.assertEqual(f[1], ERR_CODE_UNSUPPORTED_CMD)
        f = self.cmd(17, b"\x00" * 32)[0]  # EXPORT_CONTACT unknown contact
        self.assertEqual(f[0], RESP_CODE_ERR)
        self.assertEqual(f[1], ERR_CODE_NOT_FOUND)
        f = self.cmd(99)[0]
        self.assertEqual(f[0], RESP_CODE_ERR)
        self.assertEqual(f[1], ERR_CODE_UNSUPPORTED_CMD)
        self.assertEqual(self.session.handle_payload(b"")[0][0], RESP_CODE_ERR)


class ProtocolTransportTests(unittest.IsolatedAsyncioTestCase):
    async def test_memory_framing_and_advert_push(self):
        rt = make_rt("transport")
        rt.start(0)
        server_t, client_t = MemoryByteTransport.pair()
        session = MeshCoreCompanionSession(rt, server_t, admin=False)
        task = asyncio.create_task(session.run())
        try:
            # Leading junk + two concatenated frames in one write.
            await client_t.write(b"\x99\x88" + frame(bytes((CMD_APP_START, 3)) + b"\x00" * 6) + frame(bytes((CMD_DEVICE_QUERY, 3))))
            r1 = await read_frame(client_t)
            r2 = await read_frame(client_t)
            self.assertEqual(r1[0], RESP_CODE_SELF_INFO)
            self.assertEqual(r2[0], RESP_CODE_DEVICE_INFO)

            # Raw RX log push (0x88) is emitted for every received frame.
            pub = b"\xAB" * 32
            raw = build_packet(mesh.Route.FLOOD, mesh.PacketType.ADVERT, pub + b"\x00" * 8)
            rt.backend.inject_rx(raw, 0, -50, 0)
            rt.step(0)
            push = await read_frame(client_t)
            self.assertEqual(push[0], 0x88)
            self.assertEqual(push[3:], raw)
        finally:
            client_t.close()
            try:
                await asyncio.wait_for(task, timeout=1)
            except Exception:
                task.cancel()

    async def test_tcp_loopback(self):
        rt = make_rt("tcp-mc")
        rt.start(0)
        server = await start_meshcore_tcp_server(rt, "127.0.0.1", 0, admin=False)
        port = server.sockets[0].getsockname()[1]
        reader, writer = await asyncio.open_connection("127.0.0.1", port)
        try:
            writer.write(frame(bytes((CMD_APP_START, 3)) + b"\x00" * 6))
            await writer.drain()
            prefix = await asyncio.wait_for(reader.readexactly(1), timeout=2)
            self.assertEqual(prefix, b">")
            length = struct.unpack("<H", await asyncio.wait_for(reader.readexactly(2), timeout=2))[0]
            payload = await asyncio.wait_for(reader.readexactly(length), timeout=2)
            self.assertEqual(payload[0], RESP_CODE_SELF_INFO)
            self.assertEqual(payload[4:36], rt.pubkey)

            writer.write(frame(bytes((CMD_GET_CHANNEL, 0))))
            await writer.drain()
            self.assertEqual(await asyncio.wait_for(reader.readexactly(1), timeout=2), b">")
            length = struct.unpack("<H", await asyncio.wait_for(reader.readexactly(2), timeout=2))[0]
            payload = await asyncio.wait_for(reader.readexactly(length), timeout=2)
            self.assertEqual(payload[0], RESP_CODE_CHANNEL_INFO)
        finally:
            writer.close()
            try:
                await writer.wait_closed()
            except Exception:
                pass
            server.close()
            await server.wait_closed()


if __name__ == "__main__":
    unittest.main()
