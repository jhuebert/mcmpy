import asyncio
import base64
import hashlib
import json
import os
import shutil
import struct
import sys
import tempfile
import unittest
from unittest import mock

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.join(ROOT, "sdk"))

import mcmpy as mesh  # noqa: E402
from mcmpy import _backend, _config as config_mod, auth, clock, http  # noqa: E402
from mcmpy._model import build_packet  # noqa: E402

OBSERVER_DIR = os.path.join(ROOT, "apps", "observer")


def _load_app():
    if os.path.join(ROOT, "apps") not in sys.path:
        sys.path.insert(0, os.path.join(ROOT, "apps"))
    from observer import main as module

    return module


class FakeNode:
    def __init__(self):
        self.seed = bytes(range(1, 33))
        self.pubkey = _backend.ed25519_public(self.seed)
        self._name = "Observer"
        self._repeat = False
        self.saves = 0
        self.neighbor_rows = []

    def name(self, value=None):
        if value is None:
            return self._name
        self._name = value

    def repeat(self, value=None):
        if value is None:
            return self._repeat
        self._repeat = bool(value)

    def configure_headless(self, path_hash_mode=1):
        self._repeat = False
        self.headless_path_hash_mode = path_hash_mode

    def save(self):
        self.saves += 1
        return True

    def sign(self, data):
        return _backend.ed25519_sign(self.seed, bytes(data))

    def neighbors(self):
        return list(self.neighbor_rows)


def _packet(route=mesh.Route.FLOOD, payload=b"xyz", **kwargs):
    raw = build_packet(route, mesh.PacketType.RAW_CUSTOM, payload)
    return mesh.Packet(raw, kwargs.get("snr_q4", -3), kwargs.get("rssi", -87), 12)


class ObserverProtocolTests(unittest.TestCase):
    def setUp(self):
        self.mod = _load_app()
        self.proto = self.mod.proto
        self.clock_offset = clock._offset_s
        clock.set_unix(1800000000)

    def tearDown(self):
        clock._offset_s = self.clock_offset

    def test_packet_documents_match_observer_schema(self):
        pkt = _packet(snr_q4=-6, rssi=-91)
        doc = self.proto.packet_document(
            pkt, "rx", "Ridge", "AABB", 1800000000
        )
        self.assertEqual(doc["timestamp"], "2027-01-15T08:00:00.000000+00:00")
        self.assertEqual(doc["time"], "08:00:00")
        self.assertEqual(doc["date"], "15/01/2027")
        self.assertEqual(doc["type"], "PACKET")
        self.assertEqual(doc["direction"], "rx")
        self.assertEqual(
            doc["hash"],
            hashlib.sha256(bytes((int(mesh.PacketType.RAW_CUSTOM),)) + pkt.payload)
            .hexdigest()[:16]
            .upper(),
        )
        self.assertEqual(doc["raw"], bytes(pkt.raw).hex().upper())
        self.assertEqual(doc["origin"], "Ridge")
        self.assertEqual(doc["origin_id"], "AABB")
        self.assertEqual(doc["route"], "F")
        self.assertEqual(doc["len"], str(len(pkt.raw)))
        self.assertEqual(doc["payload_len"], "3")
        self.assertEqual(doc["packet_type"], str(mesh.PacketType.RAW_CUSTOM))
        self.assertEqual(doc["SNR"], "-1.5")
        self.assertEqual(doc["RSSI"], "-91")
        self.assertEqual(doc["score"], str(int(pkt.score * 1000)))
        self.assertNotIn("path", doc)

        tx = self.proto.packet_document(pkt, "tx", "Ridge", "AABB", 1800000000)
        self.assertEqual(tx["direction"], "tx")
        for field in ("SNR", "RSSI", "score"):
            self.assertNotIn(field, tx)

        raw = build_packet(mesh.Route.DIRECT, mesh.PacketType.RAW_CUSTOM, b"x", path=b"\xaa\xbb", path_hash_size=1)
        direct = self.proto.packet_document(
            mesh.Packet(raw, -4, -70, 1), "rx", "Ridge", "AABB", 1800000000
        )
        self.assertEqual(direct["route"], "D")
        self.assertEqual(direct["path"], ["aa", "bb"])

    def test_status_reports_companion_and_passive_neighbors(self):
        status = self.proto.status_document(
            "Ridge", "AABB", "heltec_v4", "0.9",
            1800000000, 77,
            {"battery_mv": 4100, "noise_floor": None, "packets_received": 3},
        )
        self.assertEqual(status["status"], "online")
        self.assertEqual(status["role"], "companion")
        self.assertIs(status["repeat"], False)
        self.assertEqual(status["client_version"], "mcmpy/0.9")
        self.assertEqual(status["stats"]["battery_mv"], 4100)
        self.assertEqual(status["stats"]["uptime_secs"], 77)
        self.assertNotIn("noise_floor", status["stats"])
        self.assertNotIn("radio", status)
        self.assertIn("packets_received", status["stats"])

        doc = self.proto.neighbors_document(
            "Ridge", "AABB", 1800000100, [
                {"pubkey": b"\x02" * 32, "name": "Low", "snr": 2.0,
                 "heard_timestamp": 1800000080},
                {"pubkey": b"\x01" * 32, "name": "Near", "snr": 9.75,
                 "heard_timestamp": 1800000060},
                {"pubkey": b"\x03" * 32, "snr": 4.0, "heard_timestamp": 0},
            ]
        )
        self.assertEqual(doc["type"], "NEIGHBORS")
        self.assertEqual(doc["total_neighbors"], 3)
        self.assertEqual(doc["neighbors"][0]["name"], "Near")
        self.assertEqual(doc["neighbors"][0]["snr"], 9.75)
        self.assertEqual(doc["neighbors"][0]["heard_secs_ago"], 40)
        unknown_age = [n for n in doc["neighbors"] if n["pubkey"] == "03" * 32][0]
        self.assertIsNone(unknown_age["heard_secs_ago"])
        for forbidden in ("queried_neighbors", "truncated", "self"):
            self.assertNotIn(forbidden, doc)
        self.assertNotIn("status", doc["neighbors"][0])
        self.assertNotIn("scopes", doc["neighbors"][0])

    def test_jwt_uses_meshcore_v1_hex_signature_and_claims(self):
        node = FakeNode()
        username, token = self.proto.jwt_token(
            node.sign, node.pubkey, "https://analyzer.example", 1800000000,
            "mcmpy/1.0", "OwnerName", "owner@example.com",
        )
        pub = bytes(node.pubkey).hex().upper()
        self.assertEqual(username, "v1_" + pub)
        header_b64, payload_b64, sig_hex = token.split(".")
        self.assertEqual(len(sig_hex), 128)
        signature = bytes.fromhex(sig_hex)
        self.assertTrue(
            _backend.ed25519_verify(
                node.pubkey, (header_b64 + "." + payload_b64).encode(), signature
            )
        )
        header = json.loads(base64.urlsafe_b64decode(header_b64 + "=="))
        self.assertEqual(header, {"alg": "Ed25519", "typ": "JWT"})
        padding = "=" * (-len(payload_b64) % 4)
        claims = json.loads(base64.urlsafe_b64decode(payload_b64 + padding))
        self.assertEqual(claims["publicKey"], pub)
        self.assertEqual(claims["aud"], "https://analyzer.example")
        self.assertEqual(claims["iat"], 1800000000)
        self.assertEqual(claims["exp"], 1800000000 + self.proto.JWT_LIFETIME_S)
        self.assertEqual(claims["owner"], "OWNERNAME")
        self.assertEqual(claims["email"], "owner@example.com")
        self.assertEqual(claims["client"], "mcmpy/1.0")

    def test_topic_expansion(self):
        self.assertEqual(
            self.proto.build_topic(None, "SEA", "AABB", "packets"),
            "meshcore/SEA/AABB/packets",
        )
        self.assertEqual(
            self.proto.build_topic("custom/{type}/{device}", "SEA", "AABB", "status"),
            "custom/status/AABB",
        )


class ObserverAppTests(unittest.TestCase):
    def setUp(self):
        mesh.reset()
        self._old_config_root = config_mod._CONFIG_ROOT
        self.tmp = tempfile.mkdtemp(prefix="mcmpy-observer-")
        config_mod._CONFIG_ROOT = self.tmp
        self.mod = _load_app()
        self.node = FakeNode()
        self.mgr = self.new_manager()

    def tearDown(self):
        try:
            auth.set_password("")
        except Exception:
            pass
        mesh.reset()
        config_mod._CONFIG_ROOT = self._old_config_root
        shutil.rmtree(self.tmp, ignore_errors=True)

    def new_manager(self):
        return self.mod.make_observer(
            state_path=os.path.join(self.tmp, "config", "apps", "observer", "state.json"),
            node=self.node,
            reset_fn=lambda: None,
            asset_dir=OBSERVER_DIR,
        )

    def call(self, method, path, doc=None, headers=None):
        body = b"" if doc is None else json.dumps(doc).encode()
        return self.mgr.dispatch(method, path, body, headers or {})

    def json_call(self, method, path, doc=None, headers=None, expect=200):
        result = self.call(method, path, doc, headers)
        self.assertEqual(result[0], expect, result[2])
        return json.loads(result[2])

    def test_static_assets_and_shared_auth(self):
        status, ctype, payload = self.call("GET", "/")[:3]
        body = payload.read() if isinstance(payload, http.FileBody) else payload
        self.assertEqual(status, 200)
        self.assertEqual(ctype, "text/html")
        self.assertIn(b'id="mcTopbar"', body)
        self.assertIn(b'id="mcNav"', body)
        self.assertIn(b"/mcmpy-ui.css", body)
        self.assertIn(b"/mcmpy-ui.js", body)
        self.assertEqual(self.call("GET", "/app.js")[0], 200)
        self.assertEqual(self.call("GET", "/style.css")[0], 200)
        self.assertEqual(self.call("GET", "/mcmpy-ui.js")[0], 200)
        self.assertEqual(self.call("GET", "/mcmpy-ui.css")[0], 200)

        auth.set_password("observer-secret")
        self.assertEqual(self.call("GET", "/api/state")[0], 401)
        login = self.json_call("POST", "/api/session", {"password": "bad"}, expect=401)
        self.assertIn("Incorrect", login["error"])
        result = self.call("POST", "/api/session", {"password": "observer-secret"})
        self.assertEqual(result[0], 200)
        token = json.loads(result[2])["token"]
        headers = {"authorization": "Bearer " + token}
        state = self.json_call("GET", "/api/state", headers=headers)
        self.assertEqual(state["identity"]["role"], "companion")
        self.assertIs(state["identity"]["repeat"], False)

    def test_broker_configuration_validation_and_secret_masking(self):
        self.json_call("POST", "/api/settings", {"iata": "SEA", "origin": "Ridge"})
        self.assertEqual(self.json_call("GET", "/api/state")["settings"]["iata"], "SEA")
        self.json_call(
            "POST", "/api/brokers/1",
            {
                "enabled": True,
                "url": "wss://broker.example/mqtt",
                "auth": "password",
                "username": "observer",
                "password": "top-secret-password",
                "verify_tls": False,
                "iata": "pdx",
            },
        )
        state = self.json_call("GET", "/api/state")
        raw = json.dumps(state)
        self.assertNotIn("top-secret-password", raw)
        self.assertNotIn('"password":', raw)
        broker = state["brokers"][0]
        self.assertTrue(broker["enabled"])
        self.assertEqual(broker["iata"], "PDX")
        self.assertTrue(broker["password_set"])
        self.assertIs(broker["verify_tls"], False)
        self.assertEqual(broker["topic"], "meshcore/{iata}/{device}/{type}")

        # Omitted password keeps the saved one; an explicit empty value clears it.
        self.json_call("POST", "/api/brokers/1", {"owner": "Owner"})
        self.assertTrue(self.json_call("GET", "/api/state")["brokers"][0]["password_set"])
        self.json_call("POST", "/api/brokers/1", {"password": ""})
        self.assertFalse(self.json_call("GET", "/api/state")["brokers"][0]["password_set"])

        bad = self.json_call(
            "POST", "/api/brokers/2",
            {"enabled": True, "url": "http://bad.example", "auth": "none"},
            expect=400,
        )
        self.assertIn("scheme", bad["error"])
        bad = self.json_call(
            "POST", "/api/brokers/2",
            {"enabled": True, "url": "mqtt://host", "auth": "password"},
            expect=400,
        )
        self.assertIn("username", bad["error"])
        bad = self.json_call(
            "POST", "/api/brokers/2",
            {"enabled": True, "url": "mqtt://host", "auth": "jwt"},
            expect=400,
        )
        self.assertIn("audience", bad["error"])
        bad = self.json_call(
            "POST", "/api/brokers/2",
            {"enabled": True, "url": "mqtt://host", "auth": "none", "topic": "fixed"},
            expect=400,
        )
        self.assertIn("{type}", bad["error"])

        # Clearing the default region is refused while an enabled topic uses it.
        self.json_call("POST", "/api/brokers/1", {"iata": ""})
        bad = self.json_call("POST", "/api/settings", {"iata": ""}, expect=400)
        self.assertIn("region", bad["error"])

        for slot in range(2, 7):
            self.json_call(
                "POST", "/api/brokers/%d" % slot,
                {
                    "enabled": True,
                    "url": "mqtt://broker-%d.local:1883" % slot,
                    "auth": "none",
                    "topic": "custom/{device}/{type}",
                },
            )
        state = self.json_call("GET", "/api/state")
        self.assertEqual(len([b for b in state["brokers"] if b["enabled"]]), 6)
        self.json_call("DELETE", "/api/brokers/1")
        state = self.json_call("GET", "/api/state")
        self.assertFalse(state["brokers"][0]["enabled"])
        self.assertEqual(state["brokers"][0]["url"], "")
        self.assertFalse(state["brokers"][0]["password_set"])

    def test_setup_captures_duplicate_device_frames(self):
        from mcmpy import _app

        context = _app.AppContext("observer", OBSERVER_DIR, "Observer", "1.0.0", port=8499)
        manager = self.mod.setup(context)
        try:
            self.assertEqual(manager.port, 8499)
            raw = build_packet(mesh.Route.FLOOD, mesh.PacketType.RAW_CUSTOM, b"duplicate")
            device = mesh.get_device()
            device.inject_rx(raw, -5, -62)
            device.inject_rx(raw, -5, -62)
            self.assertEqual(len(manager.records), 2)
            self.assertEqual([r["direction"] for r in manager.records], ["rx", "rx"])
            self.assertEqual(manager.snapshot()["identity"]["role"], "companion")
            self.assertEqual(manager.port, 8499)
            self.assertEqual(manager.node.manual_add_contacts(), 1)
            self.assertEqual(manager.node.autoadd_config(), 0)
            self.assertEqual(manager.node.path_hash_mode(), 1)
            self.assertTrue(manager.node.runtime.suppress_requests)
        finally:
            context._shutdown_hooks = []
            context.dispose()

    def test_settings_update_name_and_radio(self):
        result = self.json_call(
            "POST", "/api/settings",
            {
                "name": "Hill Observer",
                "origin": "Hilltop",
                "status_interval_s": 30,
                "neighbors_interval_s": 600,
                "neighbors_enabled": False,
            },
        )
        self.assertEqual(result["settings"]["name"], "Hill Observer")
        self.assertEqual(self.node.name(), "Hill Observer")
        self.assertEqual(self.node.saves, 1)
        state = self.json_call("GET", "/api/state")
        self.assertEqual(state["settings"]["origin"], "Hilltop")
        self.assertIs(state["settings"]["neighbors_enabled"], False)

        self.assertNotIn("radio", self.json_call("GET", "/api/state"))
        self.json_call("POST", "/api/radio", {"sf": 9}, expect=404)


class _Broker:
    """Small local MQTT broker for observer worker integration tests."""

    def __init__(self):
        self.server = None
        self.port = 0
        self.connects = []
        self.published = []
        self.writers = []

    @staticmethod
    async def read_packet(reader):
        head = await reader.readexactly(1)
        remaining = 0
        mult = 1
        while True:
            b = (await reader.readexactly(1))[0]
            remaining += (b & 0x7F) * mult
            if not (b & 0x80):
                break
            mult <<= 7
        body = await reader.readexactly(remaining) if remaining else b""
        return head[0] >> 4, head[0] & 0x0F, body

    async def handle(self, reader, writer):
        self.writers.append(writer)
        try:
            while True:
                ptype, _flags, body = await self.read_packet(reader)
                if ptype == 1:
                    self.connects.append(_decode_connect(body))
                    writer.write(b"\x20\x02\x00\x00")
                    await writer.drain()
                elif ptype == 3:
                    tlen = struct.unpack(">H", body[:2])[0]
                    topic = body[2:2 + tlen].decode()
                    payload = body[2 + tlen:]
                    self.published.append((topic, json.loads(payload)))
                elif ptype == 12:
                    writer.write(b"\xd0\x00")
                    await writer.drain()
                elif ptype == 14:
                    return
        except Exception:
            pass
        finally:
            try:
                writer.close()
            except Exception:
                pass

    async def start(self):
        self.server = await asyncio.start_server(self.handle, "127.0.0.1", 0)
        self.port = self.server.sockets[0].getsockname()[1]

    async def stop(self):
        if self.server is not None:
            self.server.close()
            await self.server.wait_closed()

    async def drop_clients(self):
        writers, self.writers = self.writers, []
        for writer in writers:
            try:
                writer.close()
            except Exception:
                pass
        await asyncio.sleep(0.05)

    async def wait_for(self, predicate, timeout=5.0):
        deadline = asyncio.get_running_loop().time() + timeout
        while asyncio.get_running_loop().time() < deadline:
            if predicate(self.published):
                return True
            await asyncio.sleep(0.02)
        return False


def _decode_utf8(body, pos):
    length = struct.unpack(">H", body[pos:pos + 2])[0]
    value = body[pos + 2:pos + 2 + length].decode()
    return value, pos + 2 + length


def _decode_connect(body):
    _proto, pos = _decode_utf8(body, 0)
    pos += 4  # protocol level, flags, keepalive
    client_id, pos = _decode_utf8(body, pos)
    username = None
    password = None
    if pos < len(body):
        username, pos = _decode_utf8(body, pos)
    if pos < len(body):
        password, pos = _decode_utf8(body, pos)
    return {"client_id": client_id, "username": username, "password": password}


class ObserverRuntimeTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        mesh.reset()
        self._old_config_root = config_mod._CONFIG_ROOT
        self._old_offset = clock._offset_s
        self.tmp = tempfile.mkdtemp(prefix="mcmpy-observer-rt-")
        config_mod._CONFIG_ROOT = self.tmp
        clock.set_unix(1800000000)
        self.mod = _load_app()
        self.node = FakeNode()
        self.mgr = self.new_manager()

    def tearDown(self):
        mesh.reset()
        clock._offset_s = self._old_offset
        config_mod._CONFIG_ROOT = self._old_config_root
        shutil.rmtree(self.tmp, ignore_errors=True)

    def new_manager(self):
        return self.mod.make_observer(
            state_path=os.path.join(self.tmp, "config", "apps", "observer", "state.json"),
            node=self.node,
            reset_fn=lambda: None,
            asset_dir=OBSERVER_DIR,
        )

    async def test_worker_publishes_status_packet_neighbors_and_checks_jwt(self):
        broker = _Broker()
        await broker.start()
        self.mgr.update_settings({"iata": "SEA", "origin": "Ridge Test"})
        self.mgr.update_broker(
            1,
            {
                "enabled": True,
                "url": "mqtt://127.0.0.1:%d" % broker.port,
                "auth": "jwt",
                "audience": "https://analyzer.example",
            },
        )
        # A wall clock before 2025 keeps the uplink idle without publishing.
        clock.set_unix(1700000000)
        await self.mgr.start()
        try:
            await asyncio.sleep(0.15)
            self.assertEqual(self.mgr._runtime[0]["state"], "waiting_clock")
            self.assertEqual(broker.connects, [])

            clock.set_unix(1800000000)
            self.node.neighbor_rows = [{
                "pubkey": b"\xaa" * 32,
                "name": "Hill Repeater",
                "snr": 7.5,
                "heard_timestamp": 1800000000 - 25,
            }]
            ok = await broker.wait_for(
                lambda rows: any(t.endswith("/status") for t, _ in rows)
                and any(t.endswith("/neighbors") for t, _ in rows)
            )
            self.assertTrue(ok, broker.published)
            pub = bytes(self.node.pubkey).hex().upper()
            base = "meshcore/SEA/%s/" % pub
            packet = _packet(snr_q4=20, rssi=-55)
            self.mgr.capture(packet, "rx")
            self.mgr.capture(packet, "rx")
            ok = await broker.wait_for(
                lambda rows: len([1 for t, _ in rows if t == base + "packets"]) == 2
            )
            self.assertTrue(ok, broker.published)
            self.assertTrue(all(t.startswith(base) for t, _ in broker.published))
            docs = {t.rsplit("/", 1)[-1]: doc for t, doc in broker.published}
            self.assertEqual(docs["status"]["role"], "companion")
            self.assertIs(docs["status"]["repeat"], False)
            self.assertEqual(docs["status"]["origin"], "Ridge Test")
            self.assertIn("stats", docs["status"])
            self.assertEqual(docs["neighbors"]["total_neighbors"], 1)
            self.assertEqual(docs["neighbors"]["neighbors"][0]["name"], "Hill Repeater")
            self.assertIn(docs["neighbors"]["neighbors"][0]["heard_secs_ago"], (25, 26))
            packets = [doc for t, doc in broker.published if t == base + "packets"]
            self.assertEqual(len(packets), 2)  # duplicate frames are observer data
            self.assertEqual(packets[0]["SNR"], "5.0")
            self.assertEqual(packets[0]["direction"], "rx")
            self.assertTrue(broker.connects[0]["username"].startswith("v1_"))
            token = broker.connects[0]["password"]
            header, payload, sig = token.split(".")
            self.assertEqual(len(sig), 128)
            padding = "=" * (-len(payload) % 4)
            claims = json.loads(base64.urlsafe_b64decode(payload + padding))
            self.assertEqual(claims["aud"], "https://analyzer.example")
            self.assertEqual(claims["publicKey"], pub)
            self.assertTrue(
                _backend.ed25519_verify(
                    self.node.pubkey, (header + "." + payload).encode(), bytes.fromhex(sig)
                )
            )

            self.mgr.check_broker(1)
            deadline = asyncio.get_running_loop().time() + 5
            while asyncio.get_running_loop().time() < deadline:
                if self.mgr._runtime[0]["check"]["state"] == "ok":
                    break
                await asyncio.sleep(0.02)
            self.assertEqual(self.mgr._runtime[0]["check"]["state"], "ok")
        finally:
            await self.mgr.stop()
            await broker.stop()

    async def test_idle_broker_waits_for_packets_without_polling(self):
        broker = _Broker()
        await broker.start()
        self.mgr.update_settings({
            "iata": "SEA",
            "status_interval_s": 3600,
            "neighbors_enabled": False,
        })
        self.mgr.update_broker(
            1,
            {
                "enabled": True,
                "url": "mqtt://127.0.0.1:%d" % broker.port,
                "auth": "none",
            },
        )
        await self.mgr.start()
        sleeps = []
        original = self.mod.util.sleep_ms

        async def tracking_sleep(ms):
            sleeps.append(ms)
            await original(ms)

        try:
            ok = await broker.wait_for(
                lambda rows: len([1 for t, _ in rows if t.endswith("/status")]) >= 1
            )
            self.assertTrue(ok)
            with mock.patch.object(self.mod.util, "sleep_ms", tracking_sleep):
                await asyncio.sleep(0.35)
                self.assertEqual(sleeps, [])
                self.mgr.capture(_packet(), "rx")
                ok = await broker.wait_for(
                    lambda rows: any(t.endswith("/packets") for t, _ in rows)
                )
                self.assertTrue(ok, broker.published)
                self.assertEqual(sleeps, [])
        finally:
            await self.mgr.stop()
            await broker.stop()

    async def test_worker_reconnects_after_connection_loss(self):
        old_ping = self.mod.PING_INTERVAL_MS
        old_timeout = self.mod.PING_TIMEOUT_MS
        self.mod.PING_INTERVAL_MS = 150
        self.mod.PING_TIMEOUT_MS = 100
        broker = _Broker()
        await broker.start()
        self.mgr.update_settings({
            "iata": "SEA",
            "status_interval_s": 3600,
            "neighbors_enabled": False,
        })
        self.mgr.update_broker(
            1,
            {
                "enabled": True,
                "url": "mqtt://127.0.0.1:%d" % broker.port,
                "auth": "none",
            },
        )
        await self.mgr.start()
        try:
            ok = await broker.wait_for(
                lambda rows: len([1 for t, _ in rows if t.endswith("/status")]) >= 1
            )
            self.assertTrue(ok)
            self.assertEqual(len(broker.connects), 1)
            await broker.drop_clients()
            ok = await broker.wait_for(
                lambda rows: len([1 for t, _ in rows if t.endswith("/status")]) >= 2,
                timeout=5,
            )
            self.assertTrue(ok, broker.published)
            self.assertGreaterEqual(len(broker.connects), 2)
            self.assertEqual(self.mgr._runtime[0]["state"], "connected")
            self.assertEqual(self.mgr._runtime[0]["last_error"], "")
        finally:
            self.mod.PING_INTERVAL_MS = old_ping
            self.mod.PING_TIMEOUT_MS = old_timeout
            await self.mgr.stop()
            await broker.stop()

    async def test_six_shared_slots_skip_old_frames_per_broker(self):
        brokers = [_Broker(), _Broker()]
        for broker in brokers:
            await broker.start()
        self.mgr.update_settings({
            "iata": "SEA",
            "status_interval_s": 3600,
            "neighbors_interval_s": 86400,
        })
        for index, broker in enumerate(brokers):
            self.mgr.update_broker(
                index + 1,
                {
                    "enabled": True,
                    "url": "mqtt://127.0.0.1:%d" % broker.port,
                    "auth": "none",
                },
            )
        await self.mgr.start()
        try:
            deadline = asyncio.get_running_loop().time() + 5
            while asyncio.get_running_loop().time() < deadline:
                if all(r["state"] == "connected" for r in self.mgr._runtime[:2]):
                    break
                await asyncio.sleep(0.02)
            self.assertTrue(all(r["state"] == "connected" for r in self.mgr._runtime[:2]))

            # Fill and overwrite the shared ring before either broker gets to run.
            for i in range(80):
                self.mgr.capture(_packet(payload=bytes((i,))), "rx")
            self.assertEqual(len(self.mgr.records), self.mod.PACKET_RING)
            self.assertEqual(self.mgr.queue_drops, 16)

            for index, broker in enumerate(brokers):
                ok = await broker.wait_for(
                    lambda rows: len([1 for t, _ in rows if t.endswith("/packets")]) >= 64
                )
                self.assertTrue(ok, (index, len(broker.published)))
                packet_docs = [doc for t, doc in broker.published if t.endswith("/packets")]
                self.assertEqual(len(packet_docs), 64)
                self.assertEqual(packet_docs[0]["raw"][-2:], "10")
                self.assertEqual(self.mgr._runtime[index]["published"], 64)
                self.assertEqual(self.mgr._runtime[index]["skipped"], 16)
        finally:
            await self.mgr.stop()
            for broker in brokers:
                await broker.stop()


if __name__ == "__main__":
    unittest.main()
