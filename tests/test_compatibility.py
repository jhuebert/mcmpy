import json
import os
import shutil
import struct
import sys
import tempfile
import unittest

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.join(ROOT, "sdk"))

import mcmpy as mesh  # noqa: E402
from mcmpy import filtering as flt  # noqa: E402
from mcmpy import _config as config_mod  # noqa: E402
from mcmpy._model import build_packet  # noqa: E402
from mcmpy.messaging import REQ_TYPE_GET_ACCESS_LIST, TXT_TYPE_CLI_DATA, TXT_TYPE_PLAIN  # noqa: E402
from mcmpy._runtime import Runtime  # noqa: E402
from mcmpy.meshcore_companion import (  # noqa: E402
    CMD_EXPORT_CONTACT,
    CMD_FACTORY_RESET,
    CMD_EXPORT_PRIVATE_KEY,
    CMD_GET_ADVERT_PATH,
    CMD_IMPORT_CONTACT,
    CMD_IMPORT_PRIVATE_KEY,
    CMD_SEND_ANON_REQ,
    CMD_SEND_BINARY_REQ,
    CMD_SEND_LOGIN,
    CMD_SEND_STATUS_REQ,
    CMD_SEND_TXT_MSG,
    CMD_SEND_TRACE_PATH,
    CMD_SET_ADVERT_NAME,
    RESP_CODE_ADVERT_PATH,
    RESP_CODE_ERR,
    RESP_CODE_OK,
    RESP_CODE_EXPORT_CONTACT,
    RESP_CODE_SENT,
    MeshCoreCompanionSession,
)
from tests.virtual_mesh import VirtualMesh  # noqa: E402

LIB = os.environ.get("MCMPY_LIB", os.path.join(ROOT, "build", "libmcmpy.so"))


class RepeaterProtocolTests(unittest.TestCase):
    def setUp(self):
        mesh.reset()
        mesh.clock.set_unix(1700000000)
        mesh.clock._set_now_ms(0)
        self._old_config_root = config_mod._CONFIG_ROOT
        self.tmp = tempfile.mkdtemp(prefix="mcmpy-compat-")
        config_mod._CONFIG_ROOT = self.tmp

    def tearDown(self):
        mesh.reset()
        mesh.clock._set_now_ms(None)
        config_mod._CONFIG_ROOT = self._old_config_root
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _pair(self):
        rpt = mesh.Repeater("rpt", lib_path=LIB)
        rpt.admin_password("secret")
        rpt.guest_password("guest")
        rpt.read_only_password("ro")
        rpt.owner_info("owner here")
        rpt.add_region("#test")
        cli = mesh.Companion(
            "cli", port=None, ble=False, lib_path=LIB
        )
        cli.add_contact("rpt", rpt.pubkey, type=2)
        dev = mesh.get_device()
        dev.simulate_air = True
        dev.start(0)
        events = []
        cli.runtime.messaging.add_listener(lambda k, o: events.append((k, o)))
        session = MeshCoreCompanionSession(cli.runtime, None, admin=True)
        return dev, rpt, cli, session, events

    def _login_req(self, peer, password, ts, is_flood=False):
        data = password.encode() if password else b""
        if data:
            data += b"\x00" * (16 - (len(data) % 16))
        else:
            data = b"\x00" * 12
        return {"peer": peer, "data": data, "tag": ts, "is_flood": is_flood}

    def test_acl_cap_eviction_replay_and_login_reply(self):
        dev, rpt, cli, session, events = self._pair()
        server = rpt.server
        # Failed-login limiter blocks a new client, including the right password.
        now = int(rpt.runtime.now_seconds())
        bad = b"\x10" * 32
        for _ in range(4):
            self.assertIsNone(server.handle_anon_request(self._login_req(bad, "wrong", now + 1)))
        self.assertIsNone(server.handle_anon_request(self._login_req(bad, "secret", now + 1)))
        mesh.clock.set_unix(now + 200)
        self.assertIsNotNone(server.handle_anon_request(self._login_req(bad, "secret", now + 200)))
        # Blank ACL login must clear the replay watermark and reject old copies.
        admin_pub = b"\x20" * 32
        ts = now + 201
        self.assertIsNotNone(server.handle_anon_request(self._login_req(admin_pub, "secret", ts)))
        self.assertIsNone(server.handle_anon_request(self._login_req(admin_pub, "", ts)))
        self.assertIsNotNone(server.handle_anon_request(self._login_req(admin_pub, "", ts + 1)))
        self.assertIsNone(server.handle_anon_request(self._login_req(admin_pub, "secret", ts)))
        # A saved admin logging in with the guest password is told it is admin.
        saved_admin = b"\x21" * 32
        self.assertIsNotNone(server.handle_anon_request(self._login_req(saved_admin, "secret", ts + 2)))
        reply = server.handle_anon_request(self._login_req(saved_admin, "guest", ts + 3))
        self.assertIsNotNone(reply)
        self.assertEqual(reply[6], 1)
        self.assertEqual(reply[7] & 3, 3)
        self.assertEqual(server.clients[saved_admin]["permissions"] & 3, 3)
        # Shared guest login is RAM-only and does not dirty persisted state.
        rpt.runtime.clear_dirty()
        guest = b"\x30" * 32
        self.assertIsNotNone(server.handle_anon_request(self._login_req(guest, "guest", ts + 4)))
        self.assertTrue(server.clients[guest]["shared_login"])
        self.assertFalse(rpt.runtime.is_dirty())
        # Cap: shared logins never evict saved grants; admin grant may evict a
        # non-admin saved entry, and active subscriptions follow removals.
        server.clients = {}
        for i in range(32):
            pub = bytes((0x40 + i,)) + b"\x00" * 31
            client = server._new_client(pub, mesh.PERM_ACL_READ_ONLY if i else mesh.PERM_ACL_ADMIN, i + 1, server._replay_floor)
            server.clients[pub] = client
        self.assertIsNone(server.handle_anon_request(self._login_req(b"\x7f" * 32, "guest", ts + 5)))
        self.assertEqual(len(server.clients), 32)
        self.assertEqual(
            server.execute_cli("setperm " + (b"\x00" * 32).hex() + " 3"),
            "Err - invalid params",
        )
        # Admin grant evicts the oldest non-admin saved entry.
        new_admin = b"\x80" * 32
        self.assertEqual(
            server.execute_cli("setperm " + new_admin.hex() + " 3"), "OK"
        )
        self.assertIn(new_admin, server.clients)
        self.assertNotIn(bytes((0x41,)) + b"\x00" * 31, server.clients)
        # Access-list replies respect the flooded path packet budget.
        raw_req = build_packet(
            mesh.ROUTE_FLOOD, mesh.PAYLOAD_REQ, b"\x00" * 5,
            path=b"\x01" * 10, path_hash_size=1,
        )
        reply = server.handle_request({
            "peer": new_admin,
            "data": bytes((REQ_TYPE_GET_ACCESS_LIST, 0, 0)),
            "tag": server._replay_floor + 100,
            "raw": raw_req,
        })
        self.assertIsNotNone(reply)
        acl_payload = reply[4:]
        self.assertLessEqual(len(acl_payload), 160)
        self.assertEqual(len(acl_payload) % 7, 0)
        # setperm guest clears a live telemetry subscription.
        sub_pub = bytes((0x41,)) + b"\x00" * 31
        server.clients[sub_pub] = server._new_client(sub_pub, mesh.PERM_ACL_READ_ONLY, 1, server._replay_floor)
        rpt.runtime.telemetry.subscriptions[sub_pub] = object()
        self.assertEqual(server.execute_cli("setperm " + sub_pub.hex() + " 0"), "OK")
        self.assertNotIn(sub_pub, rpt.runtime.telemetry.subscriptions)

    def test_neighbor_ages_survive_clock_steps_and_table_is_bounded(self):
        dev, rpt, cli, session, events = self._pair()
        rpt.runtime.neighbors = {}
        pub = b"\x11" * 32
        rpt.runtime.put_neighbor(pub, {
            "pubkey": pub,
            "advert_timestamp": 1700000000,
            "heard_timestamp": 1700000000,
            "heard_uptime_s": 5,
            "snr_q4": -20,
        })
        mesh.clock._set_now_ms(10000)  # uptime 10 s
        reply = rpt.server._neighbours_reply(bytes((0, 1, 0, 0, 0, 4)))
        self.assertIsNotNone(reply)
        self.assertEqual(struct.unpack_from("<I", reply, 8)[0], 5)
        # Clock sync shifts wall time but not the monotonic neighbour age.
        mesh.clock.set_unix(1700005000)
        reply = rpt.server._neighbours_reply(bytes((0, 1, 0, 0, 0, 4)))
        self.assertEqual(struct.unpack_from("<I", reply, 8)[0], 5)
        listed = rpt.neighbors()[0]
        self.assertEqual(
            (int(rpt.runtime.now_seconds()) - listed["heard_timestamp"]) & 0xFFFFFFFF,
            5,
        )
        # The table is capped at 50 and evicts the oldest entry.
        rpt.runtime.neighbors = {}
        for i in range(60):
            p = bytes((i,)) + b"\x00" * 31
            rpt.runtime.put_neighbor(p, {
                "pubkey": p,
                "heard_timestamp": 1700000000 + i,
                "heard_uptime_s": i,
                "advert_timestamp": i,
                "snr_q4": 0,
            })
        self.assertEqual(len(rpt.runtime.neighbors), 50)
        self.assertNotIn(bytes((0,)) + b"\x00" * 31, rpt.runtime.neighbors)
        self.assertIn(bytes((59,)) + b"\x00" * 31, rpt.runtime.neighbors)

    def test_login_requests_cli_and_discovery(self):
        dev, rpt, cli, session, events = self._pair()
        # Admin login over flood; response is PATH-returned and matched by peer.
        f = session.handle_payload(bytes((CMD_SEND_LOGIN,)) + rpt.pubkey + b"secret")[0]
        self.assertEqual(f[0], RESP_CODE_SENT)
        dev.run_for(1500, step_ms=20)
        logins = [o for k, o in events if k == "response" and o.get("kind") == "login"]
        self.assertEqual(len(logins), 1)
        self.assertEqual(logins[0]["data"][0], mesh.RESP_SERVER_LOGIN_OK)
        self.assertEqual(logins[0]["data"][3] & 3, 3)
        self.assertIn(cli.pubkey, rpt.server.clients)
        self.assertEqual(rpt.server.clients[cli.pubkey]["permissions"], 3)
        self.assertTrue(os.path.exists(os.path.join(self.tmp, "rpt", "acl.json")))
        # Status request.
        events.clear()
        f = session.handle_payload(bytes((CMD_SEND_STATUS_REQ,)) + rpt.pubkey)[0]
        self.assertEqual(f[0], RESP_CODE_SENT)
        dev.run_for(1500, step_ms=20)
        statuses = [o for k, o in events if k == "response" and o.get("kind") == "status"]
        self.assertEqual(len(statuses), 1)
        self.assertGreaterEqual(len(statuses[0]["data"]), 56)
        # ACL request (admin only).
        events.clear()
        f = session.handle_payload(
            bytes((CMD_SEND_BINARY_REQ,)) + rpt.pubkey + bytes((5, 0, 0))
        )[0]
        self.assertEqual(f[0], RESP_CODE_SENT)
        dev.run_for(1500, step_ms=20)
        acls = [o["data"] for k, o in events if k == "response" and o.get("kind") == "binary"]
        self.assertEqual(len(acls), 1)
        self.assertIn(cli.pubkey[:6] + bytes((3,)), acls[0])
        # Remote CLI over RF TXT_TYPE_CLI_DATA.
        events.clear()
        cli.runtime.messaging.clear_inbox()
        f = session.handle_payload(
            bytes((CMD_SEND_TXT_MSG, 1, 0))
            + struct.pack("<I", 1234)
            + rpt.pubkey[:6]
            + b"get name"
        )[0]
        self.assertEqual(f[0], RESP_CODE_SENT)
        dev.run_for(2500, step_ms=20)
        msg = cli.runtime.next_message()
        self.assertIsNotNone(msg)
        self.assertEqual(msg.txt_type, mesh.TXT_TYPE_CLI_DATA)
        self.assertEqual(msg.text, "> rpt")
        # CLI config change persists and is reflected by the next get.
        f = session.handle_payload(
            bytes((CMD_SEND_TXT_MSG, 1, 0))
            + struct.pack("<I", 1235)
            + rpt.pubkey[:6]
            + b"set name rpt2"
        )[0]
        dev.run_for(2500, step_ms=20)
        while cli.runtime.next_message() is not None:
            pass
        self.assertEqual(rpt.name(), "rpt2")
        # Anonymous discovery requests (zero-hop direct, reply path 0).
        events.clear()
        f = session.handle_payload(
            bytes((CMD_SEND_ANON_REQ,)) + rpt.pubkey + bytes((2, 0))
        )[0]
        self.assertEqual(f[0], RESP_CODE_SENT)
        self.assertEqual(f[1], 0)
        dev.run_for(1500, step_ms=20)
        replies = [o["data"] for k, o in events if k == "response"]
        self.assertEqual(len(replies), 1)
        self.assertIn(b"rpt2\nowner here", replies[0])
        events.clear()
        session.handle_payload(bytes((CMD_SEND_ANON_REQ,)) + rpt.pubkey + bytes((1, 0)))
        dev.run_for(1500, step_ms=20)
        replies = [o["data"] for k, o in events if k == "response"]
        self.assertEqual(len(replies), 1)
        self.assertIn(b"*,test", replies[0])
        events.clear()
        session.handle_payload(bytes((CMD_SEND_ANON_REQ,)) + rpt.pubkey + bytes((3, 0)))
        dev.run_for(1500, step_ms=20)
        replies = [o["data"] for k, o in events if k == "response"]
        self.assertEqual(len(replies), 1)
        self.assertGreaterEqual(len(replies[0]), 9)  # sender_ts + clock + features (+ padding)

    def _raw_text_frame(self, cli, rpt, body, txt_type=TXT_TYPE_PLAIN, ts=1400):
        secret = cli.runtime.backend.shared_secret(rpt.pubkey)
        flags = (txt_type << 2) & 0xFF
        plaintext = struct.pack("<IB", ts, flags) + bytes(body)
        enc = cli.runtime.backend.encrypt_then_mac(secret, plaintext)
        payload = bytes((rpt.pubkey[0], cli.pubkey[0])) + enc
        return build_packet(mesh.ROUTE_DIRECT, mesh.PAYLOAD_TXT_MSG, payload, b"", 1)

    def test_repeater_text_gate_validation_and_echo_guard(self):
        dev, rpt, cli, session, events = self._pair()
        # Non-admin plain text is refused before validation and ACK.
        cli.runtime.send_raw(self._raw_text_frame(cli, rpt, b"guess\x07", ts=1500))
        dev.run_for(800, step_ms=20)
        self.assertEqual(cli.runtime.messaging.next_message(), None)
        self.assertEqual(rpt.runtime.errors(), [])
        # Login as admin, then malformed text is validated before ACK/reply.
        session.handle_payload(bytes((CMD_SEND_LOGIN,)) + rpt.pubkey + b"secret")
        dev.run_for(1500, step_ms=20)
        for k, _o in events:
            pass
        cli.runtime.messaging.clear_inbox()
        before_errors = len(rpt.runtime.errors())
        cli.runtime.send_raw(self._raw_text_frame(cli, rpt, b"bad\x07", txt_type=TXT_TYPE_CLI_DATA, ts=1600))
        dev.run_for(800, step_ms=20)
        self.assertIsNone(cli.runtime.next_message())
        self.assertGreater(len(rpt.runtime.errors()), before_errors)
        # A captured server reply replayed as an admin command is refused.
        plain = struct.pack("<IB", 1700, (TXT_TYPE_CLI_DATA << 2)) + b"get name"
        rpt.server._reply_echo.note(plain)
        cli.runtime.send_raw(self._raw_text_frame(cli, rpt, b"get name", txt_type=TXT_TYPE_CLI_DATA, ts=1700))
        dev.run_for(1200, step_ms=20)
        self.assertIsNone(cli.runtime.next_message())

    def test_direct_companion_repeater_loopback_no_lora(self):
        dev, rpt, cli, session, events = self._pair()
        # Flood login still works (and still uses the air).
        session.handle_payload(bytes((CMD_SEND_LOGIN,)) + rpt.pubkey + b"secret")
        dev.run_for(1500, step_ms=20)
        logins = [o for k, o in events if k == "response" and o.get("kind") == "login"]
        self.assertEqual(len(logins), 1)

        def direct_transmissions():
            out = []
            for _t, _src, frame, _a in dev.transmissions:
                pkt = mesh.Packet(frame)
                if pkt.route == mesh.Route.DIRECT:
                    out.append(pkt)
            return out

        # Direct CLI request to the co-located repeater: delivered locally,
        # no direct packet is transmitted on LoRa (the flood reply may be).
        dev.transmissions.clear()
        events.clear()
        cli.runtime.messaging.clear_inbox()
        session.handle_payload(
            bytes((CMD_SEND_TXT_MSG, 1, 0))
            + struct.pack("<I", 4321)
            + rpt.pubkey[:6]
            + b"get name"
        )
        dev.run_for(2500, step_ms=20)
        msg = cli.runtime.next_message()
        self.assertIsNotNone(msg)
        self.assertEqual(msg.text, "> rpt")
        self.assertEqual(direct_transmissions(), [])

        # Status request/response between the co-located nodes stays local.
        dev.transmissions.clear()
        events.clear()
        session.handle_payload(bytes((CMD_SEND_STATUS_REQ,)) + rpt.pubkey)
        dev.run_for(2000, step_ms=20)
        statuses = [o for k, o in events if k == "response" and o.get("kind") == "status"]
        self.assertEqual(len(statuses), 1)
        self.assertEqual(direct_transmissions(), [])

        # Trace ending at the co-located repeater reports back to the
        # companion session.
        events.clear()
        session.handle_payload(
            bytes((CMD_SEND_TRACE_PATH,))
            + struct.pack("<IIB", 0x11223344, 0x55667788, 0)
            + rpt.pubkey[:1]
        )
        dev.run_for(2000, step_ms=20)
        traces = [o for k, o in events if k == "trace"]
        self.assertEqual(len(traces), 1)

    def test_direct_companion_dm_loopback_no_lora(self):
        a = mesh.Companion("comp-a", port=None, ble=False, lib_path=LIB)
        b = mesh.Companion("comp-b", port=None, ble=False, lib_path=LIB)
        a.add_contact("b", b.pubkey, type=1, out_path=b"", out_path_len=0)
        b.add_contact("a", a.pubkey, type=1, out_path=b"", out_path_len=0)
        got = []

        @b.listen(
            flt.Events.MESSAGE,
            when=flt.ValueMatch(flt.Field.MESSAGE_KIND, flt.Operator.IS, "contact"),
        )
        def on_dm(ctx):
            msg = ctx.source
            got.append((msg.contact_name, msg.text))

        dev = mesh.get_device()
        dev.simulate_air = True
        dev.start(0)
        res = a.send_dm("b", "hello sibling", timestamp=1234)
        dev.run_for(2500, step_ms=20)
        self.assertTrue(res.success)
        self.assertEqual(got, [("a", "hello sibling")])
        # The DM itself is delivered locally; no TXT_MSG goes on LoRa.
        txt_tx = [
            mesh.Packet(frame)
            for _t, _src, frame, _air in dev.transmissions
            if mesh.Packet(frame).payload_type == mesh.PacketType.TXT
        ]
        self.assertEqual(txt_tx, [])

    def test_repeater_default_password_and_repeat_persistence(self):
        r = mesh.Repeater("defaults", lib_path=LIB)
        r.name("defaults")
        self.assertTrue(r.check_admin_password("password"))
        self.assertTrue(r.repeat())
        self.assertTrue(r.runtime._forwarding_enabled)
        r.repeat(False)
        r.admin_password("newpass")
        self.assertTrue(r.check_admin_password("newpass"))
        self.assertFalse(r.check_admin_password("password"))
        mesh.reset()
        r2 = mesh.Repeater("defaults", lib_path=LIB)
        self.assertFalse(r2.repeat())
        self.assertFalse(r2.runtime._forwarding_enabled)
        self.assertTrue(r2.check_admin_password("newpass"))
        self.assertFalse(r2.check_admin_password("password"))
        # Explicitly clearing the password disables the default too.
        r2.admin_password(None)
        mesh.reset()
        r3 = mesh.Repeater("defaults", lib_path=LIB)
        self.assertFalse(r3.check_admin_password("password"))
        self.assertFalse(r3.check_admin_password(""))

    def test_password_byte_limit_and_direct_flood_login(self):
        dev, rpt, cli, session, events = self._pair()
        password = "fifteen-chars!!"
        self.assertEqual(len(password), 15)
        rpt.admin_password(password)
        self.assertTrue(rpt.check_admin_password(password))
        for bad in ("x" * 16, "é" * 8, "abc\x00def"):
            with self.assertRaises(ValueError):
                rpt.admin_password(bad)
        with self.assertRaises(ValueError):
            rpt.guest_password("x" * 16)
        with self.assertRaises(ValueError):
            rpt.guest_password("é" * 8)
        with self.assertRaises(ValueError):
            rpt.read_only_password("x" * 16)
        self.assertTrue(rpt.check_admin_password(password))
        self.assertEqual(
            rpt.server.execute_cli("password " + "y" * 16),
            "Error, admin password must be at most 15 bytes",
        )
        self.assertTrue(rpt.check_admin_password(password))
        self.assertEqual(
            rpt.server.execute_cli("set guest.password " + "g" * 16),
            "Error, guest password must be at most 15 bytes",
        )
        self.assertEqual(rpt.guest_password(), "guest")
        self.assertEqual(
            rpt.server.execute_cli("set ro.password " + "r" * 16),
            "Error, read-only password must be at most 15 bytes",
        )
        self.assertEqual(rpt.read_only_password(), "ro")

        payload = bytes((CMD_SEND_LOGIN,)) + rpt.pubkey + password.encode()
        cli.runtime.set_contact_meta(rpt.pubkey, out_path=b"", out_path_len=0)
        events.clear()
        self.assertEqual(session.handle_payload(payload)[0][0], RESP_CODE_SENT)
        dev.run_for(1500, step_ms=20)
        logins = [o for k, o in events if k == "response" and o.get("kind") == "login"]
        self.assertEqual(len(logins), 1)
        self.assertEqual(logins[0]["data"][0], mesh.RESP_SERVER_LOGIN_OK)
        self.assertEqual(logins[0]["data"][3] & 3, 3)

        cli.runtime.set_contact_meta(rpt.pubkey, out_path=b"", out_path_len=0xFF)
        events.clear()
        self.assertEqual(session.handle_payload(payload)[0][0], RESP_CODE_SENT)
        dev.run_for(2500, step_ms=20)
        logins = [o for k, o in events if k == "response" and o.get("kind") == "login"]
        self.assertEqual(len(logins), 1)
        self.assertEqual(logins[0]["data"][0], mesh.RESP_SERVER_LOGIN_OK)
        self.assertEqual(logins[0]["data"][3] & 3, 3)

    def test_region_cli_and_discovery_filter(self):
        dev, rpt, cli, session, events = self._pair()
        self.assertEqual(rpt.server.execute_cli("region denyf test"), "OK")
        cli.runtime.set_contact_meta(rpt.pubkey, out_path=b"", out_path_len=0)
        events.clear()
        f = session.handle_payload(
            bytes((CMD_SEND_ANON_REQ,)) + rpt.pubkey + bytes((1, 0))
        )[0]
        self.assertEqual(f[0], RESP_CODE_SENT)
        dev.run_for(1500, step_ms=20)
        replies = [o["data"] for k, o in events if k == "response"]
        self.assertEqual(len(replies), 1)
        self.assertNotIn(b"test", replies[0])
        self.assertEqual(rpt.server.execute_cli("region get test"), " #test")
        self.assertEqual(rpt.server.execute_cli("region list allowed"), "*")
        self.assertEqual(rpt.server.execute_cli("region list denied"), "test")
        self.assertEqual(rpt.server.execute_cli("region allowf test"), "OK")
        self.assertEqual(rpt.server.execute_cli("region get test"), " #test F")
        self.assertEqual(rpt.server.execute_cli("region list allowed"), "*,test")
        self.assertEqual(rpt.server.execute_cli("region list denied"), "-none-")

    def test_repeater_cli_radio_changes_apply_and_persist(self):
        rpt = mesh.Repeater("radio-cli", lib_path=LIB)
        self.assertEqual(rpt.server.execute_cli("set radio 915,125,9,6"), "OK")
        self.assertEqual(
            (rpt.runtime.freq_khz, rpt.runtime.bw_hz, rpt.runtime.sf, rpt.runtime.cr),
            (915000, 125000, 9, 6),
        )
        self.assertEqual(rpt.runtime.preamble, 16)
        self.assertEqual(rpt.server.execute_cli("get radio"), "> 915.0,125,9,6")
        self.assertEqual(rpt.server.execute_cli("set tx 17"), "OK")
        self.assertEqual(rpt.server.execute_cli("get tx"), "> 17")
        cfg = mesh.radio.config()
        self.assertEqual(
            (
                cfg.freq_khz.get(),
                cfg.bw_hz.get(),
                cfg.sf.get(),
                cfg.cr.get(),
                cfg.tx_power.get(),
            ),
            (915000, 125000, 9, 6, 17),
        )
        self.assertTrue(os.path.exists(os.path.join(self.tmp, "radio", "config.json")))
        mesh.reset()
        mesh.radio._radio_config = None
        rpt2 = mesh.Repeater("radio-cli", lib_path=LIB)
        self.assertEqual(
            (
                rpt2.runtime.freq_khz,
                rpt2.runtime.bw_hz,
                rpt2.runtime.sf,
                rpt2.runtime.cr,
                rpt2.runtime.tx_power,
            ),
            (915000, 125000, 9, 6, 17),
        )
        self.assertEqual(rpt2.runtime.preamble, 16)

    def test_repeater_cli_wifi_and_mcmpy_manager_boot(self):
        rpt = mesh.Repeater("power-cli", lib_path=LIB)
        help_text = rpt.server.execute_cli("help")
        self.assertIn("mcmpy", help_text)
        self.assertNotIn("powersaving", help_text)
        self.assertNotIn("wifi_auto_stop", help_text)
        for removed in (
            "powersaving",
            "wifi_auto_stop",
            "poweroff",
            "shutdown",
            "stats-core",
            "stats-radio",
            "stats-packets",
            "log test",
            "tempradio 915,125,9,6",
        ):
            self.assertEqual(rpt.server.execute_cli(removed), "Unknown command")
        self.assertEqual(rpt.server.execute_cli("mcmpy"), "mcmpy commands: manager boot, power")
        self.assertEqual(
            rpt.server.execute_cli("mcmpy manager boot"),
            "OK - manager mode on next boot",
        )
        self.assertTrue(os.path.exists(os.path.join(self.tmp, "manager", "manager.flag")))
        # WiFi CLI edits the persisted NetworkConfig.
        self.assertEqual(rpt.server.execute_cli("set wifi.ssid SolarNet"), "OK")
        self.assertEqual(rpt.server.execute_cli("set wifi.pwd solar-secret"), "OK")
        self.assertEqual(rpt.server.execute_cli("set wifi.mode sta"), "OK")
        self.assertEqual(rpt.server.execute_cli("get wifi.ssid"), "> SolarNet")
        self.assertEqual(rpt.server.execute_cli("get wifi.mode"), "> sta")
        with open(os.path.join(self.tmp, "network", "config.json")) as f:
            doc = json.load(f)
        self.assertEqual(doc["sta_ssid"], "SolarNet")
        self.assertEqual(doc["mode"], "sta")
        mesh.reset()

    def test_companion_private_key_import_validation(self):
        comp = mesh.Companion(
            "keys", port=None, ble=False, lib_path=LIB
        )
        session = MeshCoreCompanionSession(comp.runtime, None, admin=True)
        f = session.handle_payload(bytes((CMD_EXPORT_PRIVATE_KEY,)))[0]
        self.assertEqual(f[0], 14)
        key = f[1:]
        self.assertEqual(len(key), 64)
        pub = comp.pubkey
        bad = bytearray(key)
        bad[0] ^= 1
        f = session.handle_payload(bytes((CMD_IMPORT_PRIVATE_KEY,)) + bytes(bad))[0]
        self.assertEqual(f, bytes((RESP_CODE_ERR, 6)))
        f = session.handle_payload(bytes((CMD_IMPORT_PRIVATE_KEY,)) + key)[0]
        self.assertEqual(f, b"\x00")
        self.assertEqual(comp.pubkey, pub)
        # Local node CLI (owner context) can read the private key.
        self.assertEqual(comp.run_command("get prv.key"), "> " + key.hex())

    def test_companion_ble_pin_live_update(self):
        comp = mesh.Companion("pinlive", port=None, ble=True, lib_path=LIB)

        class _Transport:
            passkey = 123456
            name = "MeshCore-pinlive"

            def set_name(self, name):
                self.name = name

        class _Service:
            transport = _Transport()

        comp._ble_service = _Service()
        comp.ble_pin(234567)
        self.assertEqual(comp.ble_pin(), 234567)
        self.assertEqual(comp.config().ble_pin.get(), 234567)
        self.assertEqual(comp._ble_service.transport.passkey, 234567)
        comp.ble_pin(0)
        self.assertEqual(comp._ble_service.transport.passkey, 123456)
        comp.name("renamed-pin")
        self.assertEqual(comp.name(), "renamed-pin")
        self.assertEqual(comp.ble_name(), "MeshCore-renamed-pin")
        self.assertEqual(comp._ble_service.transport.name, "MeshCore-renamed-pin")

    def test_app_config_persists_across_reload(self):
        comp = mesh.Companion("persist", port=None, ble=False, lib_path=LIB)
        comp.name("mynode")
        session = MeshCoreCompanionSession(comp.runtime, None, admin=True)
        from mcmpy.meshcore_companion import (
            CMD_SET_AUTOADD_CONFIG,
            CMD_SET_DEFAULT_FLOOD_SCOPE,
            CMD_SET_OTHER_PARAMS,
            CMD_SET_PATH_HASH_MODE,
            CMD_SET_RADIO_PARAMS,
            CMD_SET_RADIO_TX_POWER,
        )

        session.handle_payload(
            bytes((CMD_SET_RADIO_PARAMS,)) + struct.pack("<IIBB", 869495, 125000, 9, 6) + b"\x01"
        )
        session.handle_payload(bytes((CMD_SET_RADIO_TX_POWER,)) + bytes((17,)))
        session.handle_payload(bytes((CMD_SET_OTHER_PARAMS, 1, 0b001001, 1, 1)))
        session.handle_payload(bytes((CMD_SET_AUTOADD_CONFIG, 0x1F, 5)))
        session.handle_payload(bytes((CMD_SET_PATH_HASH_MODE, 0, 2)))
        session.handle_payload(
            bytes((CMD_SET_DEFAULT_FLOOD_SCOPE,)) + b"#home".ljust(31, b"\x00") + bytes(range(16))
        )
        self.assertEqual(comp.channels()[0].name, "Public")
        self.assertIsNone(comp.runtime.kv_get("sys.freq"))
        self.assertTrue(os.path.exists(os.path.join(self.tmp, "radio", "config.json")))
        # RadioConfig plus persisted node state survive a reboot.
        mesh.reset()
        mesh.radio._radio_config = None
        comp2 = mesh.Companion("persist", port=None, ble=False, lib_path=LIB)
        rt = comp2.runtime
        self.assertEqual(comp2.name(), "mynode")
        self.assertEqual((rt.freq_khz, rt.bw_hz, rt.sf, rt.cr, rt.tx_power), (869495, 125000, 9, 6, 17))
        self.assertEqual(
            (mesh.radio.config().freq_khz.get(),
             mesh.radio.config().bw_hz.get(),
             mesh.radio.config().sf.get(),
             mesh.radio.config().cr.get(),
             mesh.radio.config().tx_power.get()),
            (869495, 125000, 9, 6, 17),
        )
        self.assertTrue(rt.repeat_en)
        self.assertTrue(rt.multi_acks)
        self.assertEqual(rt.advert_loc_policy, 1)
        self.assertEqual(rt.autoadd_config, 0x1F)
        self.assertEqual(rt.autoadd_max_hops, 5)
        self.assertEqual(rt.path_hash_mode, 2)
        self.assertEqual(rt.default_scope_name, "#home")
        self.assertEqual(rt.default_scope_key, bytes(range(16)))
        self.assertEqual([c.name for c in comp2.channels()], ["Public"])
        self.assertTrue(comp2.runtime._forwarding_enabled)


    def test_imported_advert_blob_persists_across_reboot(self):
        comp = mesh.Companion("blob", port=None, ble=False, lib_path=LIB)
        comp.name("blob")
        blob_path = os.path.join(self.tmp, "blob")
        peer = Runtime(name="peer", lib_path=LIB)
        ts = 1234
        appdata = peer.messaging.encode_advert_data(1, "peer", 0, 0, has_location=False)
        body = peer.pubkey + struct.pack("<I", ts) + appdata
        payload = peer.pubkey + struct.pack("<I", ts) + peer.backend.sign(body) + appdata
        raw = build_packet(1, 0x04, payload)
        session = MeshCoreCompanionSession(comp.runtime, None, admin=True)
        self.assertEqual(
            session.handle_payload(bytes((CMD_IMPORT_CONTACT,)) + raw)[0], b"\x00"
        )
        self.assertIsNotNone(comp.contact_find(peer.pubkey))
        f = session.handle_payload(bytes((CMD_EXPORT_CONTACT,)) + peer.pubkey)[0]
        self.assertEqual(f[0], RESP_CODE_EXPORT_CONTACT)
        self.assertEqual(f[1:], raw)
        self.assertTrue(os.path.exists(os.path.join(blob_path, "config.json")))
        self.assertTrue(os.path.exists(os.path.join(blob_path, "adverts.json")))
        # Reboot: contact + advert blob are restored from config + sidecar.
        mesh.reset()
        comp2 = mesh.Companion("blob", port=None, ble=False, lib_path=LIB)
        self.assertIsNotNone(comp2.contact_find(peer.pubkey))
        session2 = MeshCoreCompanionSession(comp2.runtime, None, admin=True)
        f = session2.handle_payload(bytes((CMD_EXPORT_CONTACT,)) + peer.pubkey)[0]
        self.assertEqual(f[0], RESP_CODE_EXPORT_CONTACT)
        self.assertEqual(f[1:], raw)


class TraceAndAdvertPushTests(unittest.TestCase):
    def test_anon_request_to_unknown_peer_zero_hop(self):
        sim = VirtualMesh()
        a = sim.add_node("anon-a", lib_path=LIB)
        b = sim.add_node("anon-b", lib_path=LIB)
        a.start(0)
        b.start(0)
        self.assertIsNone(a.contact_find(b.pubkey))
        events = []
        a.messaging.add_listener(lambda k, o: events.append((k, o)))
        session = MeshCoreCompanionSession(a, None, admin=True)
        f = session.handle_payload(
            bytes((CMD_SEND_ANON_REQ,)) + b.pubkey + bytes((7,))
        )[0]
        self.assertEqual(f[0], RESP_CODE_SENT)
        self.assertEqual(f[1], 0)  # unknown peer -> zero-hop direct
        sim.run_for(2000, step_ms=10)
        responses = [o for k, o in events if k == "response"]
        self.assertEqual(len(responses), 1)
        self.assertTrue(responses[0]["data"].startswith(b"mcmpy "), responses[0]["data"])

    def test_trace_push_frame(self):
        sim = VirtualMesh()
        a = sim.add_node("a", lib_path=LIB)
        b = sim.add_node("b", lib_path=LIB)
        a.start(0)
        b.start(0)
        a.set_forwarding(True)
        b.set_forwarding(1)
        events = []
        a.messaging.add_listener(lambda k, o: events.append((k, o)))
        session = MeshCoreCompanionSession(a, None, admin=True)
        tag = 0x11223344
        auth = 0x55667788
        f = session.handle_payload(
            bytes((CMD_SEND_TRACE_PATH,))
            + struct.pack("<II", tag, auth)
            + bytes((0,))
            + b.pubkey[:1]
        )[0]
        self.assertEqual(f[0], RESP_CODE_SENT)
        sim.run_for(1000, step_ms=10)
        traces = [o for k, o in events if k == "trace"]
        self.assertEqual(len(traces), 1)
        tr = traces[0]
        self.assertEqual(tr["tag"], tag)
        self.assertEqual(tr["auth"], auth)
        self.assertEqual(tr["path_hashes"], b.pubkey[:1])
        self.assertEqual(tr["path_len"], 1)
        self.assertEqual(len(tr["path_snrs"]), 1)
        # The companion push is emitted with the official TRACE_DATA layout.
        session._outbox.clear()
        session._on_message_event("trace", tr)
        frame = session._outbox[0]
        self.assertEqual(frame[0], 0x89)
        self.assertEqual(frame[1], 0)
        self.assertEqual(frame[2], 1)
        self.assertEqual(frame[3], 0)
        self.assertEqual(struct.unpack_from("<II", frame, 4), (tag, auth))
        self.assertEqual(frame[12:13], b.pubkey[:1])
        self.assertEqual(frame[13], tr["path_snrs"][0])
        self.assertEqual(frame[14], tr["final_snr_q4"] & 0xFF)


class FactoryResetTests(unittest.TestCase):
    def setUp(self):
        mesh.reset()
        self._old_config_root = config_mod._CONFIG_ROOT
        self.tmp = tempfile.mkdtemp(prefix="mcmpy-fr-")
        config_mod._CONFIG_ROOT = self.tmp

    def tearDown(self):
        mesh.reset()
        config_mod._CONFIG_ROOT = self._old_config_root
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_factory_reset_erases_node_files_without_resaving(self):
        node_path = os.path.join(self.tmp, "node")
        config_file = os.path.join(node_path, "config.json")
        comp = mesh.Companion("node", port=None, ble=False, lib_path=LIB)
        comp.name("factory-node")
        comp.save()
        for target in (
            config_file + ".bak",
            config_file + ".tmp",
            os.path.join(node_path, "acl.json"),
            os.path.join(node_path, "adverts.json"),
        ):
            with open(target, "w") as f:
                f.write("stale")
        other = os.path.join(self.tmp, "other")
        os.mkdir(other)
        with open(os.path.join(other, "config.json"), "w") as f:
            f.write("{}")
        self.assertTrue(os.path.exists(config_file))
        session = MeshCoreCompanionSession(comp.runtime, None, admin=True)
        self.assertEqual(session.handle_payload(bytes((CMD_FACTORY_RESET,)))[0][0], RESP_CODE_ERR)
        f = session.handle_payload(bytes((CMD_FACTORY_RESET,)) + b"reset")[0]
        self.assertEqual(f[0], RESP_CODE_OK)
        self.assertFalse(os.path.exists(config_file))
        # The delayed reboot must not flush the old config back to flash.
        mesh.get_device().start(0)
        mesh.get_device().run_for(1500, step_ms=50)
        self.assertFalse(os.path.exists(node_path))
        self.assertTrue(os.path.exists(os.path.join(other, "config.json")))
        # A fresh boot gets a new identity/default name from its config name.
        mesh.reset()
        comp2 = mesh.Companion("node", port=None, ble=False, lib_path=LIB)
        self.assertNotEqual(comp2.pubkey, comp.pubkey)
        self.assertEqual(comp2.name(), "node")


if __name__ == "__main__":
    unittest.main()
