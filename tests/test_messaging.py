import asyncio
import hashlib
import os
import struct
import sys
import types
import unittest

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.join(ROOT, "sdk"))

import mcmpy as mesh
from mcmpy import filtering as flt
from mcmpy._runtime import Runtime  # noqa: E402
from mcmpy.messaging import (  # noqa: E402
    ADV_TYPE_CHAT,
    TXT_TYPE_PLAIN,
    TXT_TYPE_SIGNED_PLAIN,
    Message,
    Messenger,
    RequestFuture,
    _channel_secret32,
    _frame_timeout_ms,
    _lora_airtime_ms,
    is_valid_utf8_text_and_padding,
)
from tests.virtual_mesh import VirtualMesh  # noqa: E402
from mcmpy.meshcore_companion import (  # noqa: E402
    CMD_APP_START,
    CMD_DEVICE_QUERY,
    CMD_GET_CONTACT_BY_KEY,
    CMD_RESET_PATH,
    CMD_SEND_BINARY_REQ,
    CMD_SEND_CHANNEL_DATA,
    CMD_SEND_CHANNEL_TXT_MSG,
    CMD_SEND_SELF_ADVERT,
    CMD_SEND_TXT_MSG,
    CMD_SET_ADVERT_LATLON,
    CMD_SYNC_NEXT_MESSAGE,
    CMD_ADD_UPDATE_CONTACT,
    ERR_CODE_ILLEGAL_ARG,
    ERR_CODE_NOT_FOUND,
    PUSH_CODE_BINARY_RESPONSE,
    PUSH_CODE_MSG_WAITING,
    PUSH_CODE_NEW_ADVERT,
    PUSH_CODE_PATH_UPDATED,
    PUSH_CODE_SEND_CONFIRMED,
    RESP_CODE_CHANNEL_DATA_RECV,
    RESP_CODE_CHANNEL_MSG_RECV,
    RESP_CODE_CHANNEL_MSG_RECV_V3,
    RESP_CODE_CONTACT_MSG_RECV,
    RESP_CODE_CONTACT_MSG_RECV_V3,
    RESP_CODE_ERR,
    RESP_CODE_NO_MORE_MESSAGES,
    RESP_CODE_OK,
    RESP_CODE_SENT,
    MeshCoreCompanionSession,
    MemoryByteTransport,
)

from _helpers import frame, read_frame

LIB = os.environ.get("MCMPY_LIB", os.path.join(ROOT, "build", "libmcmpy.so"))


def make_node(sim, name, **kwargs):
    return sim.add_node(name, lib_path=LIB, **kwargs)


class CryptoAndIdentityTests(unittest.TestCase):
    def test_identity_sign_verify_and_ecdh(self):
        a = Runtime(name="crypto-a", lib_path=LIB)
        b = Runtime(name="crypto-b", lib_path=LIB)
        self.assertTrue(a.backend.can_sign())
        self.assertNotEqual(a.pubkey, b.pubkey)
        msg = b"mcmpy signed message"
        sig = a.backend.sign(msg)
        self.assertEqual(len(sig), 64)
        self.assertTrue(b.backend.verify(a.pubkey, msg, sig))
        self.assertFalse(b.backend.verify(a.pubkey, msg + b"!", sig))
        ss1 = a.backend.shared_secret(b.pubkey)
        ss2 = b.backend.shared_secret(a.pubkey)
        self.assertEqual(len(ss1), 32)
        self.assertEqual(ss1, ss2)

        # Encrypt-then-MAC roundtrip and tamper rejection.
        secret = bytes(range(32))
        ct = a.backend.encrypt_then_mac(secret, b"hello")
        self.assertEqual(len(ct), 2 + 16)
        self.assertEqual(a.backend.mac_then_decrypt(secret, ct)[:5], b"hello")
        bad = bytearray(ct)
        bad[3] ^= 1
        self.assertIsNone(a.backend.mac_then_decrypt(secret, bytes(bad)))
        self.assertEqual(
            a.backend.hmac_sha256(b"key", b"data"),
            __import__("hmac").new(b"key", b"data", hashlib.sha256).digest(),
        )

    def test_identity_survives_snapshot(self):
        a = Runtime(name="snap-id-a", lib_path=LIB)
        seed = bytes(range(32))
        b = Runtime(name="snap-id-b", seed=seed, lib_path=LIB)
        pub = b.pubkey
        sig = b.backend.sign(b"before")
        data = b.snapshot()
        c = Runtime(name="other", lib_path=LIB)
        self.assertNotEqual(c.pubkey, pub)
        self.assertTrue(c.restore(data))
        self.assertEqual(c.pubkey, pub)
        self.assertEqual(c.name, "snap-id-b")
        self.assertEqual(c.backend.sign(b"before"), sig)
        # Legacy raw-pubkey identities still work but cannot sign.
        legacy = Runtime(name="legacy", pubkey=a.pubkey, lib_path=LIB)
        self.assertEqual(legacy.pubkey, a.pubkey)
        self.assertFalse(legacy.backend.can_sign())
        # Small-order peer keys are refused for calculations and contacts.
        zero = bytes(32)
        self.assertFalse(a.backend.is_small_order(a.pubkey))
        self.assertTrue(a.backend.is_small_order(zero))
        self.assertIsNone(a.backend.shared_secret(zero))
        self.assertFalse(a.backend.verify(zero, b"x", bytes(64)))
        self.assertEqual(a.add_contact(zero, "zero", 1, 0), -1)
        with self.assertRaises(ValueError):
            mesh.Companion("small-contact", port=None, ble=False, lib_path=LIB).add_contact(
                "zero", zero
            )


class TelemetryAndPeerCliPermissionTests(unittest.TestCase):
    def _runtime_with_contact(self, flags):
        rt = Runtime(name="perm-node", lib_path=LIB)
        pub = b"\x22" * 32
        rt.add_contact(pub, "peer", 1, flags, last_seen=100)
        rt.telemetry.add_typed(
            lambda: 22.5,
            kind=mesh.LPP_TEMPERATURE,
            permission=mesh.TELEM_PERM_LOCATION,
            channel=2,
        )
        return rt, rt.contact_find(pub)

    def test_telemetry_permission_gating(self):
        req = bytes((0x03, 0x00, 0, 0, 0))
        extra = mesh.telemetry.encode(2, mesh.LPP_TEMPERATURE, 22.5)
        # telemetry_modes bits 0-1 base, 2-3 loc, 4-5 env (0 deny, 1 flags, 2 all)
        rt, contact = self._runtime_with_contact(0x06)  # base+loc flag bits
        rt.telemetry_modes = 0  # deny all (upstream default)
        self.assertIsNone(rt.messaging._builtin_request_reply(req, contact=contact, tag=7))
        rt.telemetry_modes = 0b000110  # base allow-all, loc allow-flags, env deny
        reply = rt.messaging._builtin_request_reply(req, contact=contact, tag=7)
        self.assertIsNotNone(reply)
        self.assertIn(extra, reply)  # loc flag allows location telemetry
        _, contact_no_flags = self._runtime_with_contact(0)
        reply = rt.messaging._builtin_request_reply(req, contact=contact_no_flags, tag=7)
        self.assertIsNotNone(reply)
        self.assertNotIn(extra, reply)  # base only without loc flag
        # Inverse mask in req_data[1] excluding base suppresses the reply.
        masked = bytes((0x03, 0x01, 0, 0, 0))
        self.assertIsNone(rt.messaging._builtin_request_reply(masked, contact=contact, tag=7))

    def test_peer_cli_requires_remote_cli_flag(self):
        from mcmpy.messaging import TXT_TYPE_CLI_COMMAND, TXT_TYPE_CLI_DATA

        rt, contact = self._runtime_with_contact(0x10)

        @rt.command("pingcli")
        def pingcli(args):
            return "pong"

        self.assertTrue(rt.messaging._handle_peer_cli(contact, TXT_TYPE_CLI_DATA, "pingcli"))
        self.assertTrue(rt.messaging._handle_peer_cli(contact, TXT_TYPE_CLI_COMMAND, "pingcli"))
        _, plain = self._runtime_with_contact(0x01)
        self.assertFalse(rt.messaging._handle_peer_cli(plain, TXT_TYPE_CLI_DATA, "pingcli"))


class MessagingTests(unittest.TestCase):
    def setUp(self):
        self.sim = VirtualMesh()
        self.a = make_node(self.sim, "alice")
        self.b = make_node(self.sim, "bob")
        self.a.add_channel("home", psk=b"0123456789abcdef")
        self.b.add_channel("home", psk=b"0123456789abcdef")
        self.a.start(0)
        self.b.start(0)
        self.a.add_contact(self.b.pubkey, "bob", 1, 0)
        self.b.add_contact(self.a.pubkey, "alice", 1, 0)

    def test_channel_text_roundtrip(self):
        res = self.a.send_channel_message("home", "hello mesh", timestamp=1234)
        self.assertTrue(res.success)
        self.sim.run_for(1000, step_ms=10)
        msg = self.b.next_message()
        self.assertIsNotNone(msg)
        self.assertEqual(msg.kind, "channel")
        self.assertEqual(msg.channel_name, "home")
        self.assertEqual(msg.timestamp, 1234)
        self.assertEqual(msg.text, "hello mesh")
        self.assertEqual(msg.sender, "alice")
        self.assertEqual(msg.txt_type, TXT_TYPE_PLAIN)
        # Wrong PSK must not decrypt.
        c = make_node(self.sim, "carol")
        c.add_channel("home", psk=b"fedcba9876543210")
        c.start(self.sim.now_ms)
        self.a.send_channel_message("home", "secret", timestamp=1235)
        self.sim.run_for(1000, step_ms=10)
        self.assertIsNone(c.next_message())

    def test_contact_flood_ack_path_and_direct(self):
        contact = self.a.contact_find(self.b.pubkey)
        res = self.a.send_message(contact, "hello bob", timestamp=2000)
        self.assertTrue(res.success)
        self.assertTrue(res.is_flood)
        self.assertNotEqual(res.ack, 0)
        self.sim.run_for(1000, step_ms=10)
        msg = self.b.next_message()
        self.assertEqual(msg.kind, "contact")
        self.assertEqual(msg.contact_name, "alice")
        self.assertEqual(msg.text, "hello bob")
        self.assertEqual(msg.timestamp, 2000)
        self.assertEqual(self.a.messaging.acks_received, 1)
        self.assertNotIn(res.ack, self.a.messaging._pending_acks)
        # Path return from bob taught alice a zero-hop direct path.
        learned = self.a.contact_find(self.b.pubkey)
        self.assertEqual(learned.out_path_len, 0)
        self.assertEqual(learned.out_path, b"")
        # Sending with the stale handle still re-resolves fresh metadata.
        res2 = self.a.send_message(contact, "direct now", timestamp=2001)
        self.assertFalse(res2.is_flood)
        self.sim.run_for(1000, step_ms=10)
        msg2 = self.b.next_message()
        self.assertEqual(msg2.text, "direct now")
        self.assertEqual(self.a.messaging.acks_received, 2)

    def test_double_ack_multi_acks_direct(self):
        contact = self.a.contact_find(self.b.pubkey)
        # First flood message learns a direct (zero-hop) path.
        res = self.a.send_message(contact, "learn path", timestamp=3500)
        self.assertTrue(res.is_flood)
        self.sim.run_for(1000, step_ms=10)
        self.b.next_message()
        self.assertEqual(self.a.messaging.acks_received, 1)
        # Bob learns Alice's direct route (zero-hop) before direct replies.
        self.b.set_contact_meta(self.a.pubkey, out_path=b"", out_path_len=0)
        self.b.multi_acks = 1
        before = len(self.sim.transmissions)
        res2 = self.a.send_message(contact, "two acks", timestamp=3501)
        self.assertTrue(res2.success)
        self.assertFalse(res2.is_flood)
        self.sim.run_for(1400, step_ms=10)
        self.b.next_message()
        tx = []
        for t, name, frame, _air in self.sim.transmissions[before:]:
            if name != "bob":
                continue
            pkt = mesh.Packet(frame)
            if pkt.payload_type in (mesh.PacketType.MULTIPART, mesh.PacketType.ACK):
                tx.append((t, pkt))
        self.assertEqual([p.payload_type for _t, p in tx], [mesh.PacketType.MULTIPART, mesh.PacketType.ACK])
        self.assertEqual(tx[0][1].route, mesh.ROUTE_DIRECT)
        self.assertEqual(tx[1][1].route, mesh.ROUTE_DIRECT)
        self.assertEqual(len(tx[0][1].payload), 7)
        self.assertEqual(len(tx[1][1].payload), 6)
        self.assertEqual(tx[0][1].payload[0], (1 << 4) | mesh.PAYLOAD_ACK)
        self.assertEqual(tx[0][1].payload[1:5], tx[1][1].payload[:4])
        self.assertEqual(res2.ack, struct.unpack("<I", tx[1][1].payload[:4])[0])
        self.assertGreaterEqual(tx[1][0] - tx[0][0], 290)
        self.assertNotIn(res2.ack, self.a.messaging._pending_acks)
        self.assertEqual(self.a.messaging.acks_received, 3)

    def test_direct_ack_uses_contact_path_or_flood(self):
        b = self.b
        a = self.a
        # Bob holds a one-hop route to Alice. An inbound direct packet may
        # carry a different path; the ACK must use Bob's contact route.
        b.set_contact_meta(a.pubkey, out_path=b"\x66", out_path_len=1)
        pkt = mesh.Packet(mesh.build_packet(
            mesh.ROUTE_DIRECT, mesh.PAYLOAD_TXT_MSG, b"payload",
            path=b"\xaa\xbb", path_hash_size=1,
        ))
        before = len(self.sim.transmissions)
        ok = b.messaging._send_ack(pkt, b.contact_find(a.pubkey), b"\x11" * 32, b"\x01\x02\x03\x04\x05\x06")
        self.assertTrue(ok)
        self.sim.run_for(500, step_ms=10)
        acks = [mesh.Packet(frame) for _t, name, frame, _air in self.sim.transmissions[before:] if name == "bob" and mesh.Packet(frame).payload_type == mesh.PAYLOAD_ACK]
        self.assertTrue(acks)
        self.assertEqual(acks[0].route, mesh.ROUTE_DIRECT)
        self.assertEqual(acks[0].path, b"\x66")
        # Unknown contact route falls back to a flooded ACK.
        b.set_contact_meta(a.pubkey, out_path=b"", out_path_len=0xFF)
        before = len(self.sim.transmissions)
        ok = b.messaging._send_ack(pkt, b.contact_find(a.pubkey), b"\x11" * 32, b"\x01\x02\x03\x04\x05\x06")
        self.assertTrue(ok)
        self.sim.run_for(500, step_ms=10)
        acks = [mesh.Packet(frame) for _t, name, frame, _air in self.sim.transmissions[before:] if name == "bob" and mesh.Packet(frame).payload_type == mesh.PAYLOAD_ACK]
        self.assertTrue(acks)
        self.assertEqual(acks[0].route, mesh.ROUTE_FLOOD)

    def _encrypted_text_packet(self, sender, receiver, body, txt_type=TXT_TYPE_PLAIN, ts=3800):
        secret = sender.backend.shared_secret(receiver.pubkey)
        flags = (txt_type << 2) & 0xFF
        plaintext = struct.pack("<IB", ts, flags) + bytes(body)
        enc = sender.backend.encrypt_then_mac(secret, plaintext)
        payload = bytes((receiver.pubkey[0], sender.pubkey[0])) + enc
        raw = mesh.build_packet(mesh.ROUTE_DIRECT, mesh.PAYLOAD_TXT_MSG, payload, b"", 1)
        return mesh.Packet(raw)

    def test_text_validation_and_response_correlation(self):
        # Invalid control byte is dropped before delivery or ACK.
        bad = self._encrypted_text_packet(self.a, self.b, b"bad\x07")
        self.b.messaging.on_rx_packet(bad)
        self.assertIsNone(self.b.next_message())
        self.assertEqual(self.b.messaging.decrypted_messages, 0)
        self.assertFalse(is_valid_utf8_text_and_padding(b"bad\x07"))
        self.assertTrue(is_valid_utf8_text_and_padding(b"hello\x00\x05"))
        # Extended attempt byte after NUL is valid and produces a 6-byte ACK.
        self.b.set_contact_meta(self.a.pubkey, out_path=b"", out_path_len=0)
        before = len(self.sim.transmissions)
        self.b.messaging.on_rx_packet(
            self._encrypted_text_packet(self.a, self.b, b"hello\x00\x05", ts=3801)
        )
        msg = self.b.next_message()
        self.assertIsNotNone(msg)
        self.assertEqual(msg.text, "hello")
        self.sim.run_for(500, step_ms=10)
        acks = [
            mesh.Packet(frame)
            for _t, name, frame, _air in self.sim.transmissions[before:]
            if name == "bob" and mesh.Packet(frame).payload_type == mesh.PAYLOAD_ACK
        ]
        self.assertTrue(acks)
        self.assertEqual(len(acks[0].payload), 6)

        # A pending login must not swallow a normal request response from the
        # same peer; peer mismatch and tag matching are both checked.
        contact_b = self.a.contact_find(self.b.pubkey)
        req = self.a.messaging._register_request(4242, "status", self.b.pubkey)
        login = RequestFuture(4243, 0, "login", self.b.pubkey)
        self.a.messaging._pending_logins[self.b.pubkey] = {"tag": 4243, "fut": login}
        self.a.messaging._pending_anon[4243] = {
            "pubkey": self.b.pubkey, "secret": b"\x00" * 32, "fut": login,
        }
        self.a.messaging._handle_response(contact_b, struct.pack("<I", 4242) + b"status-ok")
        self.assertTrue(req.done)
        self.assertEqual(req.result, b"status-ok")
        self.assertFalse(login.done)
        self.assertIn(self.b.pubkey, self.a.messaging._pending_logins)
        # A response from another peer with the same tag does not resolve it.
        other = b"\x77" * 32
        self.a.add_contact(other, "other", 1, 0)
        wrong = self.a.contact_find(other)
        req2 = self.a.messaging._register_request(4244, "status", self.b.pubkey)
        self.a.messaging._handle_response(wrong, struct.pack("<I", 4244) + b"wrong")
        self.assertFalse(req2.done)
        # Login replies are matched by peer because they carry server time.
        self.a.messaging._handle_response(contact_b, struct.pack("<I", 9999) + b"login-ok")
        self.assertTrue(login.done)
        self.assertEqual(login.result, b"login-ok")
        self.assertNotIn(self.b.pubkey, self.a.messaging._pending_logins)

    def test_inbound_channel_scan_covers_companion_slots(self):
        from mcmpy._runtime import Runtime as _Runtime
        rt = _Runtime(name="channels-scan", lib_path=LIB)
        for i in range(8):
            rt.add_channel("empty%d" % i, psk=b"0" * 16)
        rt.add_channel("high", psk=b"1" * 16)
        pairs = list(rt.messaging._iter_channels())
        self.assertIn((8, "high"), [(idx, name) for idx, name, _h, _psk in pairs])

    def test_transit_direct_delivered_once_after_relay(self):
        sim = VirtualMesh()
        a = make_node(sim, "a")
        relay = make_node(sim, "relay")
        b = make_node(sim, "b")
        a.start(0)
        relay.start(0)
        b.start(0)
        a.add_contact(b.pubkey, "b", 1, 0)
        b.add_contact(a.pubkey, "a", 1, 0)
        a.set_contact_meta(b.pubkey, out_path=relay.pubkey[:1], out_path_len=1)
        res = a.send_message(a.contact_find(b.pubkey), "via relay", timestamp=3700)
        self.assertTrue(res.success)
        self.assertFalse(res.is_flood)
        sim.run_for(1000, step_ms=10)
        msg = b.next_message()
        self.assertIsNotNone(msg)
        self.assertEqual(msg.text, "via relay")
        self.assertIsNone(b.next_message())
        self.assertEqual(b.messaging.decrypted_messages, 1)

    def test_reciprocal_and_flood_response_return_paths(self):
        # A flood message makes Bob send a PATH return; Alice teaches Bob her
        # route back when she receives that PATH.
        contact = self.a.contact_find(self.b.pubkey)
        self.a.send_message(contact, "flood hello", timestamp=3600)
        self.sim.run_for(2000, step_ms=10)
        alice_paths = [
            mesh.Packet(frame)
            for _t, name, frame, _air in self.sim.transmissions
            if name == "alice" and mesh.Packet(frame).payload_type == mesh.PAYLOAD_PATH
        ]
        self.assertTrue(alice_paths)
        self.assertTrue(any(p.route == mesh.ROUTE_DIRECT for p in alice_paths))

        # A direct request whose reply comes back flooded teaches the peer
        # a direct return path as well.
        sim = VirtualMesh()
        a = make_node(sim, "alice2")
        b = make_node(sim, "bob2")
        a.start(0)
        b.start(0)
        a.add_contact(b.pubkey, "bob2", 1, 0)
        b.add_contact(a.pubkey, "alice2", 1, 0)
        a.set_contact_meta(b.pubkey, out_path=b"", out_path_len=0)
        before = len(sim.transmissions)
        res = a.send_request(b.pubkey, bytes((0x07,)), timeout_ms=2000)
        self.assertIsNotNone(res)
        sim.run_for(4200, step_ms=10)
        paths = [
            mesh.Packet(frame)
            for _t, name, frame, _air in sim.transmissions[before:]
            if name == "alice2" and mesh.Packet(frame).payload_type == mesh.PAYLOAD_PATH
        ]
        self.assertTrue(paths)
        self.assertTrue(any(p.route == mesh.ROUTE_DIRECT for p in paths))

    def test_signed_text(self):
        contact = self.a.contact_find(self.b.pubkey)
        res = self.a.send_message(contact, "signed hi", txt_type=TXT_TYPE_SIGNED_PLAIN, timestamp=3000)
        self.assertTrue(res.success)
        self.assertNotEqual(res.ack, 0)
        self.sim.run_for(1000, step_ms=10)
        msg = self.b.next_message()
        self.assertEqual(msg.txt_type, TXT_TYPE_SIGNED_PLAIN)
        self.assertEqual(msg.text, "signed hi")
        self.assertEqual(msg.data, self.a.pubkey[:4])
        self.assertEqual(self.a.messaging.acks_received, 1)

    def test_signed_text_custom_author_prefix(self):
        contact = self.a.contact_find(self.b.pubkey)
        res = self.a.send_message(
            contact, "room post", txt_type=TXT_TYPE_SIGNED_PLAIN,
            timestamp=3001, signed_prefix=b"\x11\x22\x33\x44",
        )
        self.assertTrue(res.success)
        self.sim.run_for(1000, step_ms=10)
        msg = self.b.next_message()
        self.assertEqual(msg.txt_type, TXT_TYPE_SIGNED_PLAIN)
        self.assertEqual(msg.text, "room post")
        self.assertEqual(msg.data, b"\x11\x22\x33\x44")
        self.assertEqual(self.a.messaging.acks_received, 1)

    def test_channel_data(self):
        res = self.a.send_channel_data("home", 0xFFFF, b"\x01\x02\x03")
        self.assertTrue(res.success)
        self.sim.run_for(1000, step_ms=10)
        msg = self.b.next_message()
        self.assertEqual(msg.kind, "channel_data")
        self.assertEqual(msg.data_type, 0xFFFF)
        self.assertEqual(msg.data, b"\x01\x02\x03")
        self.assertEqual(msg.channel_name, "home")
        # Reserved type and oversize payload are rejected.
        self.assertFalse(self.a.send_channel_data("home", 0, b"x").success)
        self.assertFalse(self.a.send_channel_data("home", 1, b"x" * 166).success)

    def test_advert_sign_verify_and_auto_contact(self):
        self.a.latitude = 40712800
        self.a.longitude = -74006000
        self.a.set_name("alice-node")
        res = self.a.send_advert(timestamp=5000)
        self.assertTrue(res.success)
        adv = Messenger.parse_advert(res.payload)
        self.assertEqual(adv["name"], "alice-node")
        self.assertEqual(adv["lat"], 40712800)
        self.assertEqual(adv["lon"], -74006000)
        self.assertTrue(self.a.messaging.verify_advert(adv))
        # Tampered payload fails verification.
        tampered = bytearray(res.payload)
        tampered[101] ^= 1
        self.assertFalse(self.a.messaging.verify_advert(bytes(tampered)))

        events = []
        self.b.messaging.add_listener(lambda kind, obj: events.append((kind, obj)))
        self.sim.run_for(1000, step_ms=10)
        self.assertEqual(self.b.messaging.received_adverts, 1)
        contact = self.b.contact_find(self.a.pubkey)
        self.assertIsNotNone(contact)
        self.assertEqual(contact.name, "alice-node")
        self.assertEqual(contact.type, ADV_TYPE_CHAT)
        self.assertEqual(contact.latitude, 40712800)
        self.assertEqual(contact.longitude, -74006000)
        self.assertEqual(contact.last_advert, 5000)
        kinds = [k for k, _ in events]
        self.assertIn("advert", kinds)

    def test_headless_contact_writes_suppressed(self):
        self.b.suppress_contact_writes = True
        before = self.b.contact_find(self.a.pubkey)
        self.assertIsNotNone(before)
        self.a.set_name("alice-renamed")
        res = self.a.send_advert(timestamp=5000)
        self.assertTrue(res.success)
        self.sim.run_for(1000, step_ms=10)
        after = self.b.contact_find(self.a.pubkey)
        self.assertEqual(after.name, "alice")
        self.assertEqual(after.last_advert, before.last_advert)
        self.assertNotIn(self.a.pubkey, self.b.messaging._advert_blobs)

    def test_airtime_based_timeout_estimates(self):
        contact = self.a.contact_find(self.b.pubkey)
        self.assertGreater(
            _lora_airtime_ms(types.SimpleNamespace(
                bw_hz=62500, sf=10, cr=5, preamble=16
            ), 40),
            _lora_airtime_ms(types.SimpleNamespace(
                bw_hz=62500, sf=7, cr=5, preamble=32
            ), 40),
        )
        res = self.a.send_message(contact, "hello", timestamp=3900)
        self.assertTrue(res.is_flood)
        expected = _frame_timeout_ms(
            self.a, res.payload, res.path, True, contact.out_path_len
        )
        self.assertEqual(res.timeout_ms, expected)
        self.assertGreater(res.timeout_ms, 500)
        # Direct timeout uses the per-hop formula and learned path count.
        self.a.set_contact_meta(self.b.pubkey, out_path=b"", out_path_len=0)
        res2 = self.a.send_message(contact, "short", timestamp=3901)
        self.assertFalse(res2.is_flood)
        self.assertEqual(res2.timeout_ms, 500 + int((_lora_airtime_ms(
            self.a, 2 + len(res2.payload)
        ) * 6.0 + 250)))

    def test_request_response_future(self):
        contact = self.a.contact_find(self.b.pubkey)

        async def run():
            task = asyncio.ensure_future(self.a.request(contact, bytes((7,)), timeout_ms=3000))
            await self.sim.run_for_async(1500, step_ms=10)
            result = await task
            self.assertIsNotNone(result)
            self.assertTrue(result.startswith(b"mcmpy "))
            self.assertIn(b"bob", result)
            self.assertEqual(self.a.messaging.acks_received, 0)
            # Direct request after path learned.
            fresh = self.a.contact_find(self.b.pubkey)
            self.assertEqual(fresh.out_path_len, 0)
            res = self.a.send_request(fresh, bytes((7,)))
            self.assertIsNotNone(res)
            self.assertFalse(res.is_flood)
            await self.sim.run_for_async(1000, step_ms=10)

        asyncio.run(run())

    def test_application_events(self):
        seen = []

        @self.b.listen(flt.Events.MESSAGE)
        def on_msg(ctx):
            msg = ctx.source
            seen.append((msg.kind, msg.text))

        @self.b.listen(flt.Events.ADVERT)
        def on_adv(ctx):
            seen.append(("advert", ctx.source["name"]))

        self.a.send_channel_message("home", "evented", timestamp=10)
        self.a.send_advert(timestamp=11)
        self.sim.run_for(1000, step_ms=10)
        self.assertIn(("channel", "evented"), seen)
        self.assertIn(("advert", "alice"), seen)


class CompanionMessagingTests(unittest.IsolatedAsyncioTestCase):
    async def test_send_channel_txt_and_sync_frames(self):
        sim = VirtualMesh()
        a = make_node(sim, "alice")
        b = make_node(sim, "bob")
        a.add_channel("home", psk=b"0123456789abcdef")
        b.add_channel("home", psk=b"0123456789abcdef")
        a.start(0)
        b.start(0)
        session = MeshCoreCompanionSession(b, None, admin=True)
        session.handle_payload(bytes((CMD_DEVICE_QUERY, 3)))
        self.assertEqual(session.app_target_ver, 3)

        # Bob sends a channel message via the companion command.
        ts = 4242
        payload = bytes((CMD_SEND_CHANNEL_TXT_MSG, 0, 0)) + struct.pack("<I", ts) + b"from bob"
        self.assertEqual(session.handle_payload(payload), [b"\x00"])
        sim.run_for(1000, step_ms=10)
        msg = a.next_message()
        self.assertEqual(msg.sender, "bob")
        self.assertEqual(msg.text, "from bob")
        self.assertEqual(msg.timestamp, ts)

        # Alice replies via channel; Bob polls SYNC_NEXT_MESSAGE (V3 frame).
        a.send_channel_message("home", "reply text", timestamp=ts + 1)
        sim.run_for(1000, step_ms=10)
        frame = session.handle_payload(bytes((CMD_SYNC_NEXT_MESSAGE,)))[0]
        self.assertEqual(frame[0], RESP_CODE_CHANNEL_MSG_RECV_V3)
        self.assertEqual(frame[4], 0)  # channel index
        self.assertEqual(frame[6], 0)  # txt type
        self.assertEqual(struct.unpack_from("<I", frame, 7)[0], ts + 1)
        self.assertEqual(frame[11:], b"alice: reply text")
        self.assertEqual(session.handle_payload(bytes((CMD_SYNC_NEXT_MESSAGE,)))[0], bytes((RESP_CODE_NO_MORE_MESSAGES,)))

        # A non-V3 client gets the classic frame layout.
        legacy = MeshCoreCompanionSession(b, None, admin=True)
        a.send_channel_message("home", "legacy frame", timestamp=ts + 2)
        sim.run_for(1000, step_ms=10)
        frame = legacy.handle_payload(bytes((CMD_SYNC_NEXT_MESSAGE,)))[0]
        self.assertEqual(frame[0], RESP_CODE_CHANNEL_MSG_RECV)
        self.assertEqual(frame[1], 0)
        self.assertEqual(struct.unpack_from("<I", frame, 4)[0], ts + 2)
        self.assertEqual(frame[8:], b"alice: legacy frame")

    async def test_send_txt_contact_and_binary_req(self):
        sim = VirtualMesh()
        a = make_node(sim, "alice")
        b = make_node(sim, "bob")
        a.start(0)
        b.start(0)
        a.add_contact(b.pubkey, "bob", 1, 0)
        b.add_contact(a.pubkey, "alice", 1, 0)
        session = MeshCoreCompanionSession(a, None, admin=True)

        data = (
            bytes((CMD_SEND_TXT_MSG, 0, 0))
            + struct.pack("<I", 7777)
            + b.pubkey[:6]
            + b"hello from companion"
        )
        f = session.handle_payload(data)[0]
        self.assertEqual(f[0], RESP_CODE_SENT)
        self.assertEqual(f[1], 1)  # flood
        ack, timeout = struct.unpack_from("<II", f, 2)
        self.assertNotEqual(ack, 0)
        self.assertGreater(timeout, 0)
        sim.run_for(1000, step_ms=10)
        msg = b.next_message()
        self.assertEqual(msg.text, "hello from companion")
        self.assertEqual(msg.timestamp, 7777)
        self.assertNotIn(ack, a.messaging._pending_acks)

        # Unknown prefix -> NOT_FOUND.
        bad = bytes((CMD_SEND_TXT_MSG, 0, 0)) + struct.pack("<I", 1) + b"\x99" * 6 + b"x"
        f = session.handle_payload(bad)[0]
        self.assertEqual((f[0], f[1]), (RESP_CODE_ERR, ERR_CODE_NOT_FOUND))

        # Binary request (owner info) from companion -> SENT + response future.
        f = session.handle_payload(bytes((CMD_SEND_BINARY_REQ,)) + b.pubkey + bytes((7,)))[0]
        self.assertEqual(f[0], RESP_CODE_SENT)
        tag = struct.unpack_from("<I", f, 2)[0]
        fut = a.messaging._pending_requests.get(tag)
        self.assertIsNotNone(fut)
        sim.run_for(1500, step_ms=10)
        self.assertTrue(fut.done)
        self.assertTrue(fut.result.startswith(b"mcmpy "))

    async def test_channel_data_and_advert_commands(self):
        sim = VirtualMesh()
        a = make_node(sim, "alice")
        b = make_node(sim, "bob")
        a.add_channel("home", psk=b"0123456789abcdef")
        b.add_channel("home", psk=b"0123456789abcdef")
        a.start(0)
        b.start(0)
        session = MeshCoreCompanionSession(a, None, admin=True)

        f = session.handle_payload(bytes((CMD_SEND_CHANNEL_DATA, 0, 0xFF, 0xFF, 0xFF, 1, 2, 3)))[0]
        self.assertEqual(f, b"\x00")
        sim.run_for(1000, step_ms=10)
        # Poll frame on bob's session (do not pop the inbox first).
        bsession = MeshCoreCompanionSession(b, None, admin=True)
        frame = bsession.handle_payload(bytes((CMD_SYNC_NEXT_MESSAGE,)))[0]
        self.assertEqual(frame[0], RESP_CODE_CHANNEL_DATA_RECV)
        self.assertEqual(frame[4], 0)
        self.assertEqual(struct.unpack_from("<H", frame, 6)[0], 0xFFFF)
        self.assertEqual(frame[9:], b"\x01\x02\x03")
        # Invalid data type / missing channel.
        self.assertEqual(
            session.handle_payload(bytes((CMD_SEND_CHANNEL_DATA, 0, 0xFF, 0, 0)))[0][1],
            ERR_CODE_ILLEGAL_ARG,
        )
        self.assertEqual(
            session.handle_payload(bytes((CMD_SEND_CHANNEL_DATA, 7, 0xFF, 1, 0, 1)))[0][1],
            ERR_CODE_NOT_FOUND,
        )

        # Signed self advert via companion, including lat/lon.
        session.handle_payload(bytes((CMD_SET_ADVERT_LATLON,)) + struct.pack("<ii", 111, 222))
        self.assertEqual(session.handle_payload(bytes((CMD_SEND_SELF_ADVERT, 1))), [b"\x00"])
        sim.run_for(1000, step_ms=10)
        self.assertEqual(b.messaging.received_adverts, 1)
        c = b.contact_find(a.pubkey)
        self.assertEqual((c.name, c.latitude, c.longitude), ("alice", 111, 222))
        adv = b.messaging.received_adverts
        self.assertEqual(adv, 1)

    async def test_pushes_over_memory_transport(self):
        sim = VirtualMesh()
        a = make_node(sim, "alice")
        b = make_node(sim, "bob")
        a.add_channel("home", psk=b"0123456789abcdef")
        b.add_channel("home", psk=b"0123456789abcdef")
        a.start(0)
        b.start(0)
        a.add_contact(b.pubkey, "bob", 1, 0)
        b.add_contact(a.pubkey, "alice", 1, 0)

        server_t, client_t = MemoryByteTransport.pair()
        session = MeshCoreCompanionSession(b, server_t, admin=True)
        task = asyncio.create_task(session.run())
        try:
            await client_t.write(frame(bytes((CMD_APP_START, 3)) + b"\x00" * 6))
            self.assertEqual((await read_frame(client_t))[0], 5)  # SELF_INFO
            # Alice sends a message -> bob pushes LOG_RX_DATA then MSG_WAITING.
            a.send_message(a.contact_find(b.pubkey), "wake up", timestamp=99)
            sim.run_for(1000, step_ms=10)
            push = await read_frame(client_t)
            self.assertEqual(push[0], 0x88)
            push = await read_frame(client_t)
            self.assertEqual(push[0], PUSH_CODE_MSG_WAITING)
            # Alice's ACK push arrives on a separate session for alice.
            # Bob's queue returns the contact message frame.
            await client_t.write(frame(bytes((CMD_SYNC_NEXT_MESSAGE,))))
            f = await read_frame(client_t)
            self.assertEqual(f[0], RESP_CODE_CONTACT_MSG_RECV)
            self.assertEqual(f[1:7], a.pubkey[:6])
            self.assertEqual(f[8], 0)
            self.assertEqual(struct.unpack_from("<I", f, 9)[0], 99)
            self.assertEqual(f[13:], b"wake up")
            # Existing contact advert -> LOG_RX_DATA then 0x80 pubkey push.
            a.send_advert(timestamp=123)
            sim.run_for(1000, step_ms=10)
            codes = []
            for _ in range(10):
                f = await read_frame(client_t)
                codes.append(f[0])
                if f[0] == 0x80:
                    p2 = f
                    break
            self.assertIn(0x88, codes)
            self.assertEqual(p2[1:33], a.pubkey)
        finally:
            client_t.close()
            try:
                await asyncio.wait_for(task, timeout=1)
            except Exception:
                task.cancel()

    async def test_duplicate_rx_logs_without_reprocessing(self):
        rt = Runtime(name="dup-rx", lib_path=LIB)
        seen = []

        @rt.listen(
            flt.Events.RX,
            when=flt.ValueMatch(flt.Field.PAYLOAD_TYPE, flt.Operator.IS, mesh.PacketType.RAW_CUSTOM),
        )
        def on_raw(ctx):
            seen.append(ctx.source.raw)

        rt.start(0)
        server_t, client_t = MemoryByteTransport.pair()
        session = MeshCoreCompanionSession(rt, server_t, admin=True)
        task = asyncio.create_task(session.run())
        try:
            await client_t.write(frame(bytes((CMD_APP_START, 3)) + b"\x00" * 6))
            self.assertEqual((await read_frame(client_t))[0], 5)
            raw = mesh.build_packet(
                mesh.Route.FLOOD, mesh.PacketType.RAW_CUSTOM, b"repeat-me",
                path=b"\x11", path_hash_size=1,
            )
            self.assertEqual(rt.backend.inject_rx(raw, -20, -50, 10), mesh.RX_OK)
            self.assertEqual(rt.backend.inject_rx(raw, -30, -60, 20), mesh.RX_DUPLICATE)
            rt.step(10)
            rt.step(20)
            push1 = await read_frame(client_t)
            push2 = await read_frame(client_t)
            self.assertEqual(push1[0], 0x88)
            self.assertEqual(push2[0], 0x88)
            self.assertEqual(push1[3:], raw)
            self.assertEqual(push2[3:], raw)
            # Node handlers only see the non-duplicate frame.
            self.assertEqual(len(seen), 1)
        finally:
            client_t.close()
            try:
                await asyncio.wait_for(task, timeout=1)
            except Exception:
                task.cancel()

    async def test_ack_and_path_pushes(self):
        sim = VirtualMesh()
        a = make_node(sim, "alice")
        b = make_node(sim, "bob")
        a.start(0)
        b.start(0)
        a.add_contact(b.pubkey, "bob", 1, 0)
        b.add_contact(a.pubkey, "alice", 1, 0)
        server_t, client_t = MemoryByteTransport.pair()
        session = MeshCoreCompanionSession(a, server_t, admin=True)
        task = asyncio.create_task(session.run())
        try:
            await client_t.write(frame(bytes((CMD_APP_START, 3)) + b"\x00" * 6))
            await read_frame(client_t)
            res = a.send_message(a.contact_find(b.pubkey), "push me", timestamp=5)
            sim.run_for(1000, step_ms=10)
            # Expect PATH_UPDATED (path learned) then SEND_CONFIRMED (ACK).
            got = []
            for _ in range(10):
                try:
                    f = await asyncio.wait_for(read_frame(client_t), timeout=0.3)
                except Exception:
                    break
                if f and f[0] != 0x88:
                    got.append(f)
            codes = [g[0] for g in got]
            self.assertIn(PUSH_CODE_PATH_UPDATED, codes)
            self.assertIn(PUSH_CODE_SEND_CONFIRMED, codes)
            confirmed = [g for g in got if g[0] == PUSH_CODE_SEND_CONFIRMED][0]
            self.assertEqual(struct.unpack_from("<I", confirmed, 1)[0], res.ack)
        finally:
            client_t.close()
            try:
                await asyncio.wait_for(task, timeout=1)
            except Exception:
                task.cancel()


if __name__ == "__main__":
    unittest.main()
