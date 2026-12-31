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
from mcmpy import _config as config_mod  # noqa: E402
from mcmpy import auth, clock, nodeadmin, system, util, web  # noqa: E402


class UtilHelperTests(unittest.TestCase):
    def test_event_log_ring_queries_and_clear(self):
        with self.assertRaises(ValueError):
            util.EventLog(0)
        log = util.EventLog(3)
        first = log.emit("one", {"v": 1})
        self.assertEqual(first, {"seq": 1, "type": "one", "data": {"v": 1}})
        log.emit("two", {"v": 2})
        third = log.emit("three", {"v": 3})
        fourth = log.emit("four", {"v": 4})
        self.assertEqual(log.seq, 4)
        self.assertEqual(len(log), 3)
        self.assertEqual(log[-1], fourth)
        self.assertEqual(list(log), [
            {"seq": 2, "type": "two", "data": {"v": 2}},
            third,
            fourth,
        ])
        self.assertEqual([e["seq"] for e in log.after(0)], [2, 3, 4])
        self.assertEqual([e["seq"] for e in log.after(0, 2)], [2, 3])
        self.assertEqual([e["seq"] for e in log.after(2, 2)], [3, 4])
        self.assertEqual([e["seq"] for e in log.after(0, 2, latest=True)], [3, 4])
        self.assertEqual([e["seq"] for e in log.after(3, 2, latest=True)], [4])
        self.assertEqual([e["seq"] for e in log.snapshot(2)], [3, 4])
        log.clear()
        self.assertEqual(len(log), 0)
        self.assertEqual(log.seq, 4)
        timed = util.EventLog(2, time_fn=lambda: "12:00")
        event = timed.emit("packet", {})
        self.assertEqual(event["time"], "12:00")

    def test_small_util_helpers(self):
        items = []
        for value in range(5):
            util.ring_append(items, value, 3)
        self.assertEqual(items, [2, 3, 4])
        self.assertEqual(util.hex_value(b"\x0a\xff"), "0AFF")
        self.assertEqual(util.hex_value(None), "")
        self.assertEqual(util.hex_value("bad"), "")
        self.assertEqual(util.hex_bytes("0aff", "x"), b"\x0a\xff")
        self.assertEqual(util.hex_bytes("0a:ff", "x", clean=True), b"\x0a\xff")
        self.assertEqual(util.hex_bytes("", "x", allow_empty=True), b"")
        with self.assertRaises(ValueError):
            util.hex_bytes("zz", "value")
        with self.assertRaises(ValueError):
            util.hex_bytes("00", "value", length=2)
        with self.assertRaises(ValueError) as ctx:
            util.hex_bytes("zz", "value", error="bad value")
        self.assertEqual(str(ctx.exception), "bad value")
        self.assertIsInstance(util.mono_ms(), int)
        start = util.mono_ms()
        self.assertGreaterEqual(util.elapsed_ms(start, start + 5), 5)


class WebHelperTests(unittest.TestCase):
    def setUp(self):
        self._old_root = config_mod._CONFIG_ROOT
        self.tmp = tempfile.mkdtemp(prefix="mcmpy-web-")
        config_mod._CONFIG_ROOT = self.tmp
        clock.set_unix(1700000000)

    def tearDown(self):
        auth.clear_password()
        clock._set_now_ms(None)
        config_mod._CONFIG_ROOT = self._old_root
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_token_extraction_and_session_routes(self):
        self.assertEqual(web.request_token({"cookie": "mcmpy_session=abc"}), "abc")
        self.assertEqual(web.request_token({"authorization": "Bearer tok"}), "tok")
        self.assertEqual(web.request_token({"x-mcmpy-session": "legacy"}), "")
        gate = web.SessionGate()
        self.assertTrue(web.authorized({}))
        self.assertEqual(
            gate.session_route("GET", "/api/session", b"", {})[0], 200
        )
        self.assertIsNone(gate.session_route("GET", "/api/state", b"", {}))

        auth.set_password("secret-pass-1")
        self.assertFalse(gate.authorized({}))
        self.assertFalse(gate.authorized({"authorization": "Bearer wrong"}))
        with self.assertRaises(web.AuthError):
            gate.login({"password": "wrong"})
        body = json.dumps({"password": "secret-pass-1"}).encode()
        status, ctype, payload, headers = gate.session_route(
            "POST", "/api/session", body, {}
        )
        self.assertEqual((status, ctype), (200, "application/json"))
        token = json.loads(payload)["token"]
        self.assertIn("mcmpy_session=" + token, headers["Set-Cookie"])
        self.assertTrue(gate.authorized({"cookie": "mcmpy_session=" + token}))
        self.assertTrue(gate.authorized({"authorization": "Bearer " + token}))
        status, _ctype, _payload, headers = gate.session_route(
            "DELETE", "/api/session", b"", {}
        )
        self.assertEqual(status, 200)
        self.assertIn("Max-Age=0", headers["Set-Cookie"])
        status, _ctype, _payload, headers = gate.session_route(
            "DELETE", "/api/session", b"", {}
        )
        self.assertIn("Max-Age=0", headers["Set-Cookie"])

        # Sliding refresh reissues near half-life and keeps Set-Cookie unique.
        clock.set_unix(1700000000 + 30000)
        result = gate.refresh(
            (200, "application/json", b"{}"),
            {"authorization": "Bearer " + token},
        )
        self.assertEqual(len(result), 4)
        self.assertIn("mcmpy_session=", result[3]["Set-Cookie"])
        self.assertNotIn(token, result[3]["Set-Cookie"])
        existing = (200, "application/json", b"{}", {"Set-Cookie": "keep=1"})
        self.assertEqual(
            gate.refresh(existing, {"cookie": "mcmpy_session=" + token}), existing
        )

    def test_sse_payload_and_invalid_method(self):
        status, ctype, payload = web.sse_payload(
            lambda since, limit: [
                {"seq": 2, "type": "activity", "data": {"n": 1}}
            ]
        )
        self.assertEqual(status, 200)
        self.assertEqual(ctype, "text/event-stream")
        self.assertEqual(
            payload, b"id: 2\nevent: activity\ndata: {\"n\": 1}\n\n"
        )
        gate = web.SessionGate()
        status, _ctype, _payload = gate.session_route(
            "PUT", "/api/session", b"", {}
        )
        self.assertEqual(status, 405)


class SystemAndNodeadminTests(unittest.TestCase):
    def setUp(self):
        self._old_root = config_mod._CONFIG_ROOT
        self.tmp = tempfile.mkdtemp(prefix="mcmpy-system-")
        config_mod._CONFIG_ROOT = self.tmp

    def tearDown(self):
        config_mod._CONFIG_ROOT = self._old_root
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_system_snapshot_shapes_errors_and_boot_flag(self):
        self.assertEqual(
            system.error_dicts([("loop", "boom"), "plain"]),
            [
                {"where": "loop", "error": "boom"},
                {"where": "error", "error": "plain"},
            ],
        )

        class App:
            def errors(self):
                return [("start", RuntimeError("failed"))]

        self.assertEqual(
            system.recent_errors(App()),
            [{"where": "start", "error": "failed"}],
        )
        self.assertEqual(
            set(system.memory_info()),
            {"free_bytes", "used_bytes", "total_bytes"},
        )
        self.assertEqual(
            set(system.storage_info()), {"used_kb", "total_kb", "free_kb"}
        )
        self.assertIn("mode", system.wifi_info())
        self.assertIn("sta", system.wifi_info())
        self.assertIn("mode", system.network_snapshot())
        self.assertIn("board", system.board_info())
        with mock.patch("mcmpy.radio.status", side_effect=AssertionError("duplicate")):
            board = system.board_info(radio_status={"board": "cached-board"})
        self.assertEqual(board["board"], "cached-board")
        self.assertTrue(system.request_manager_boot(reset=False))
        self.assertTrue(
            os.path.exists(os.path.join(self.tmp, "manager", "manager.flag"))
        )

    def test_nodeadmin_snapshot_helpers(self):
        class Contact:
            pubkey = b"\x01" * 32
            name = "Alice"
            type = 2
            last_seen = 10
            last_advert = 20
            out_path = b"\xaa\xbb\xcc\xdd"
            out_path_len = 0x42  # hash size 2, 2 hops

        class Channel:
            name = "#home"
            hash = 7

        class Node:
            pubkey = b"\x02" * 32

            def name(self):
                return "Node"

            def stats(self):
                return {"rx_total": 4, "bad": "skip"}

            def errors(self):
                return [("handler", "oops")]

            def repeat(self):
                return True

            def guest_password(self):
                return "guest"

            def read_only_password(self):
                return ""

            def allow_read_only(self):
                return True

            def advert_loc_policy(self):
                return 2

            def path_hash_mode(self):
                return 1

            def multi_acks(self):
                return False

            def contacts(self):
                return [Contact()]

            def neighbors(self):
                return [{
                    "pubkey": b"\x01" * 32,
                    "name": "",
                    "snr": 6.5,
                    "heard_timestamp": 30,
                    "advert_timestamp": 25,
                }]

            def channels(self):
                return [Channel()]

            regions_list = [("#oma", b"\x00" * 16)]

        node = Node()
        contacts, by_pub = nodeadmin.contacts_snapshot(node, 100)
        self.assertEqual(len(contacts), 1)
        self.assertEqual(contacts[0]["pubkey"], "01" * 32)
        self.assertEqual(contacts[0]["name"], "Alice")
        self.assertEqual(contacts[0]["out_hops"], 2)
        self.assertEqual(contacts[0]["path_hash_size"], 2)
        self.assertEqual(contacts[0]["out_path"], "AABB CCDD")
        self.assertIn("01" * 32, by_pub)
        neighbors = nodeadmin.neighbors_snapshot(node, by_pub)
        self.assertEqual(neighbors[0]["name"], "Alice")
        self.assertEqual(neighbors[0]["snr"], 6.5)
        self.assertEqual(nodeadmin.channels_snapshot(node), [
            {"name": "#home", "hash": 7}
        ])
        self.assertEqual(nodeadmin.regions_snapshot(node), [{"name": "#oma"}])
        fields = nodeadmin.node_fields(node)
        self.assertEqual(fields["name"], "Node")
        self.assertEqual(fields["pubkey"], "02" * 32)
        self.assertTrue(fields["live"])
        self.assertEqual(fields["stats"], {"rx_total": 4})
        self.assertEqual(fields["errors"], [{"where": "handler", "error": "oops"}])
        self.assertTrue(fields["repeat"])
        self.assertEqual(fields["guest_password"], "guest")
        self.assertTrue(fields["allow_read_only"])
        self.assertEqual(fields["advert_loc_policy"], 2)
        self.assertEqual(fields["path_hash_mode"], 1)
        self.assertFalse(fields["multi_acks"])
        self.assertEqual(nodeadmin.stats_dict(object()), {})


if __name__ == "__main__":
    unittest.main()