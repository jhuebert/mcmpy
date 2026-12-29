import asyncio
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
from mcmpy import _app, _config as config_mod, auth, clock, http  # noqa: E402
from mcmpy.messaging import Message  # noqa: E402

TRAIL_DIR = os.path.join(ROOT, "apps", "trail")


def _load_app():
    if os.path.join(ROOT, "apps") not in sys.path:
        sys.path.insert(0, os.path.join(ROOT, "apps"))
    from trail import main as module

    return module


class OkResult:
    def __init__(self, success=True):
        self.success = success

    def __bool__(self):
        return self.success


class TrailAppTests(unittest.TestCase):
    def setUp(self):
        mesh.reset()
        clock.set_unix(1800000000)
        clock._set_now_ms(0)
        self._old_config_root = config_mod._CONFIG_ROOT
        self.tmp = tempfile.mkdtemp(prefix="mcmpy-trail-")
        config_mod._CONFIG_ROOT = self.tmp
        self.mod = _load_app()
        self.node = mesh.Companion("trail", port=None, ble=False)
        self.sent = []
        self.mgr = self.new_manager()

    def tearDown(self):
        try:
            auth.set_password("")
        except Exception:
            pass
        mesh.reset()
        clock._set_now_ms(None)
        config_mod._CONFIG_ROOT = self._old_config_root
        shutil.rmtree(self.tmp, ignore_errors=True)

    def new_manager(self):
        mgr = self.mod.make_trail(
            state_path=os.path.join(self.tmp, "trail", "state.json"),
            node=self.node,
            reset_fn=lambda: None,
            asset_dir=TRAIL_DIR,
        )

        def fake_send(channel, text, **kwargs):
            self.sent.append({
                "channel": channel,
                "text": text,
                "wire": "%s: %s" % (kwargs.get("sender_name") or self.node.name(), text),
                "sender_name": kwargs.get("sender_name"),
            })
            return OkResult(True)

        mgr.node.send_channel_message = fake_send
        return mgr

    def call(self, method, path, doc=None, headers=None):
        body = b"" if doc is None else json.dumps(doc).encode()
        return self.mgr.dispatch(method, path, body, headers or {})

    def json_call(self, method, path, doc=None, headers=None, expect=200):
        result = self.call(method, path, doc, headers)
        self.assertEqual(result[0], expect, result[2])
        return json.loads(result[2])

    def static(self, path, headers=None):
        result = self.mgr.dispatch("GET", path, b"", headers or {})
        status, ctype, payload = result[0], result[1], result[2]
        extra = result[3] if len(result) > 3 else {}
        if isinstance(payload, http.FileBody):
            payload = payload.read()
        return status, ctype, payload, extra

    def configure(self, **extra):
        if "#trail" not in self.mgr._channel_names():
            self.mgr.add_channel({"name": "#trail"})
        doc = {
            "name": "Trail",
            "sender_name": "Trail",
            "channel": "#trail",
            "seats": 2,
            "round_interval_s": 30,
        }
        doc.update(extra)
        return self.mgr.update_settings(doc)

    def message(self, text, sender="Alice", channel="#trail", kind="channel"):
        return Message(
            kind,
            channel_name=channel,
            sender=sender,
            text=text,
            raw=("raw-" + sender + text).encode(),
            path=b"\xaa\xbb",
            snr=5.0,
            rssi=-70,
        )

    def say(self, text, sender="Alice", channel="#trail"):
        return self.mgr.handle_message(self.message(text, sender=sender, channel=channel))

    # -- assets, auth and manifest ----------------------------------------

    def test_assets_manifest_and_shared_auth(self):
        status, ctype, body, headers = self.static("/")
        self.assertEqual(status, 200)
        self.assertEqual(ctype, "text/html")
        self.assertIn(b"mcmpy <b>Trail</b>", body)
        self.assertIn(b"Return to manager", body)
        self.assertEqual(headers["Cache-Control"], "public, no-cache")
        status, _ctype, body = self.static("/style.css")[:3]
        self.assertEqual(status, 200)
        self.assertIn(b".status-line", body)
        status, _ctype, body = self.static("/app.js")[:3]
        self.assertEqual(status, 200)
        self.assertIn(b'credentials: "same-origin"', body)
        self.assertNotIn(b"sessionStorage", body)
        for path in ("/index.html", "/style.css", "/app.js"):
            payload = self.static(path)[2].lower()
            for marker in (b"http://", b"https://", b"googleapis", b"cdn"):
                self.assertNotIn(marker, payload)
        with open(os.path.join(TRAIL_DIR, "app.json")) as fh:
            manifest = json.load(fh)
        self.assertEqual(manifest["id"], "trail")
        self.assertEqual(manifest["entry"], "main")
        paths = [item["path"] for item in manifest["files"]]
        for required in (
            "__init__.py", "main.py", "index.html", "style.css", "app.js",
            "favicon.svg", "fonts/instrument-sans.woff2",
        ):
            self.assertIn(required, paths)

        self.assertTrue(self.json_call("GET", "/api/session")["authenticated"])
        auth.set_password("trail-secret")
        self.assertEqual(self.call("GET", "/api/state")[0], 401)
        login = self.call("POST", "/api/session", {"password": "trail-secret"})
        self.assertEqual(login[0], 200)
        token = json.loads(login[2])["token"]
        state = self.json_call("GET", "/api/state", headers={"x-mcmpy-session": token})
        self.assertEqual(state["app"]["id"], "trail")
        self.assertEqual(state["app"]["port"], 8800)
        self.assertTrue(state["webui_auth"])

    # -- commands, seats and rotation -------------------------------------

    def test_join_helpers_queue_and_active_action_filter(self):
        self.configure()
        self.assertEqual(self.json_call("GET", "/api/state")["game"]["phase"], "idle")
        self.assertIsNone(self.say("hello", "Alice"))
        self.assertEqual(self.say("go", "Alice")["outcome"], "inactive")
        self.assertIsNone(self.mgr.handle_message(self.message("join", "Alice", kind="contact")))
        self.assertIsNone(self.say("join", "Trail"))
        self.assertEqual(self.sent, [])

        job = self.say("help", "Alice")
        self.assertEqual(job["outcome"], "help")
        self.assertEqual(len(self.sent), 1)
        self.assertIn("Commands: join", self.sent[0]["text"])
        # Help cooldown.
        self.assertEqual(self.say("help", "Bob")["outcome"], "help")
        self.assertEqual(len(self.sent), 1)
        self.assertEqual(self.say("status", "Alice")["outcome"], "status")
        self.assertIn("Day 1:", self.sent[-1]["text"])
        self.sent = []

        alice = self.say("JOIN", "Alice")
        self.assertEqual(alice["outcome"], "joined")
        self.assertEqual(self.mgr.active_players(), ["Alice"])
        self.assertEqual(self.mgr._game()["phase"], "running")
        bob = self.say("join", "Bob")
        self.assertEqual(bob["outcome"], "joined")
        carol = self.say("join", "Carol")
        self.assertEqual(carol["outcome"], "joined")
        self.assertEqual(self.mgr.active_players(), ["Alice", "Bob"])
        self.assertEqual(self.mgr.waiting_players(), ["Carol"])
        self.assertIn("queued for a seat", self.sent[-1]["text"])
        self.assertIn("starts the journey", self.sent[0]["text"])
        # Duplicate join does not duplicate the player.
        self.assertEqual(self.say("join", "alice")["outcome"], "already_joined")
        self.assertEqual(self.mgr._game()["party"], ["Alice", "Bob", "Carol"])

        # Watcher action is ignored; active players submit one action each.
        watcher = self.say("go", "Carol")
        self.assertEqual(watcher["outcome"], "spectator")
        self.assertEqual(self.mgr.actions, {})
        accepted = self.say("go", "Alice")
        self.assertEqual(accepted["outcome"], "accepted")
        self.assertEqual(self.mgr.actions, {"alice": "go"})
        self.assertEqual(self.say("hunt", "Alice")["outcome"], "duplicate")
        self.assertEqual(self.say("HUNT", "Bob")["outcome"], "accepted")
        self.assertEqual(self.say("forage", "Someone")["outcome"], "spectator")
        pending = self.json_call("GET", "/api/state")["status"]
        self.assertEqual(pending["pending_actions"], ["go", "hunt"])

        # Leave frees a seat and cancels actions.
        left = self.say("leave", "Bob")
        self.assertEqual(left["outcome"], "left")
        self.assertEqual(self.mgr.active_players(), ["Alice", "Carol"])
        self.assertIn("Bob left", self.sent[-1]["text"])
        self.assertEqual(self.mgr.actions, {"alice": "go"})
        self.assertEqual(self.say("leave", "nobody")["outcome"], "not_joined")

    def test_round_resolution_rotates_seats_and_sends_digest(self):
        self.configure(seats=2, round_interval_s=30)
        for name in ("Alice", "Bob", "Carol"):
            self.say("join", name)
        self.mgr.reset_game(seed=1)
        self.assertEqual(self.mgr._game()["phase"], "running")
        base = self.mod._mono_ms()
        self.mgr._next_round_ms = base + 30000
        self.say("go", "Alice")
        self.say("hunt", "Bob")
        self.sent = []
        self.assertIsNone(self.mgr.tick_game(now_ms=base + 29999, now_s=1800000000))
        self.assertEqual(self.sent, [])
        result = self.mgr.tick_game(now_ms=base + 30000, now_s=1800000030)
        self.assertIsNotNone(result)
        self.assertFalse(result["finished"])
        self.assertEqual(len(self.sent), 1)
        wire = self.sent[0]
        self.assertEqual(wire["channel"], "#trail")
        self.assertEqual(wire["sender_name"], "Trail")
        self.assertLessEqual(len(wire["wire"].encode()), 160)
        self.assertIn("Day 2:", wire["text"])
        self.assertIn("Alice go", wire["text"])
        self.assertIn("Bob hunt", wire["text"])
        game = self.mgr._game()
        self.assertGreater(game["distance"], 0)
        self.assertEqual(game["ammo"], 19)
        self.assertGreaterEqual(game["food"], 0)
        # Roster rotates at the boundary because a player is waiting.
        self.assertEqual(game["party"], ["Bob", "Carol", "Alice"])
        self.assertEqual(self.mgr.active_players(), ["Bob", "Carol"])
        self.assertEqual(self.mgr.waiting_players(), ["Alice"])
        self.assertEqual(self.mgr.actions, {})
        snap = self.json_call("GET", "/api/state")
        self.assertEqual(snap["status"]["rounds"], 1)
        self.assertEqual(snap["status"]["last_round_text"], wire["text"])
        activity = snap["activity"][-1]
        self.assertEqual(activity["kind"], "round")
        self.assertEqual(activity["outcome"], "sent")
        self.assertEqual(activity["active"], ["Alice", "Bob"])
        # Before the next due time nothing happens.
        self.assertIsNone(self.mgr.tick_game(now_ms=base + 59999, now_s=1800000059))
        self.assertEqual(len(self.sent), 1)
        # The new active seats can act; old active is now a watcher.
        self.assertEqual(self.say("rest", "Alice")["outcome"], "spectator")
        self.assertEqual(self.say("rest", "Bob")["outcome"], "accepted")
        self.mgr.tick_game(now_ms=base + 60000, now_s=1800000060)
        self.assertEqual(len(self.sent), 2)
        self.assertEqual(self.mgr._game()["party"], ["Carol", "Alice", "Bob"])

    def test_hunt_forage_rest_supplies_and_failures(self):
        self.configure(seats=4)
        for name in ("Alice", "Bob", "Carol", "Dan"):
            self.mgr._game()["party"].append(name)
        self.mgr.reset_game(seed=7)
        game = self.mgr._game()
        game["phase"] = "running"
        game["food"] = 10
        game["ammo"] = 1
        game["health"] = 2
        game["distance"] = 0
        game["target_distance"] = 100
        self.mgr.actions = {"alice": "hunt", "bob": "forage", "carol": "rest", "dan": "rest"}
        self.mgr.resolve_round(1800000000)
        game = self.mgr._game()
        self.assertEqual(game["ammo"], 0)
        self.assertGreaterEqual(game["food"], 10 - 4 + 4)
        self.assertEqual(game["health"], 4)
        self.assertIn("hunted", self.sent[-1]["text"])
        self.assertIn("foraged", self.sent[-1]["text"])

        # Reaching the destination finishes the game and joins are refused.
        game["distance"] = game["target_distance"] - 1
        game["phase"] = "running"
        game["party"] = ["Alice"]
        self.mgr.actions = {"alice": "go"}
        result = self.mgr.resolve_round(1800000000)
        self.assertEqual(result["finished"], "victory")
        self.assertIn("Destination reached", self.sent[-1]["text"])
        self.assertEqual(game["phase"], "finished")
        self.assertIsNone(self.mgr.tick_game(now_ms=9999999, now_s=1800001000))
        self.assertEqual(self.say("join", "Bob")["outcome"], "finished")
        self.assertIn("Journey finished", self.sent[-1]["text"])

    def test_food_shortage_and_health_loss_finishes_game(self):
        self.configure(seats=2)
        game = self.mgr._game()
        game["party"] = ["Alice"]
        game["phase"] = "running"
        game["food"] = 0
        game["health"] = 1
        self.mgr.actions = {}
        result = self.mgr.resolve_round(1800000000)
        self.assertEqual(result["finished"], "failed")
        self.assertIn("did not make it", self.sent[-1]["text"])
        self.assertEqual(game["health"], 0)
        self.assertEqual(game["phase"], "finished")

    def test_determinism_same_seed_same_round_result(self):
        outcomes = []
        for _ in range(2):
            self.configure(seats=2)
            self.say("join", "Alice")
            self.say("join", "Bob")
            self.mgr.reset_game(seed=42)
            self.mgr.actions = {"alice": "go"}
            result = self.mgr.resolve_round(1800000000)
            outcomes.append((result["text"], self.mgr._game()["distance"], self.mgr._game()["food"], self.mgr._game()["rng_state"]))
            # clear party for next loop
            self.mgr.state["game"]["party"] = []
            self.mgr.state["game"]["phase"] = "idle"
            self.sent = []
        self.assertEqual(outcomes[0], outcomes[1])

    def test_status_cooldown_and_generic_ignores(self):
        self.configure()
        self.say("join", "Alice")
        before = len(self.sent)
        self.assertEqual(self.say("status", "Alice")["outcome"], "status")
        self.assertEqual(len(self.sent), before + 1)
        self.assertIn("Day 1:", self.sent[-1]["text"])
        self.assertEqual(self.say("status", "Alice")["outcome"], "status")
        self.assertEqual(len(self.sent), before + 1)
        self.assertIsNone(self.say("go now", "Alice"))
        self.assertIsNone(self.say("", "Alice"))
        self.assertIsNone(self.say("whatever", "Alice"))
        self.assertIsNone(self.say("join", ""))
        self.assertIsNone(self.say("join", "A" * 32))

    # -- settings, channels, persistence, reset ----------------------------

    def test_settings_channels_validation_persistence_and_reset(self):
        self.mgr.add_channel({"name": "#trail"})
        private_key = "00" * 16
        self.mgr.add_channel({"name": "wagon", "psk": private_key})
        self.assertNotIn(private_key, json.dumps(self.json_call("GET", "/api/state")))
        self.json_call("POST", "/api/channels", {"name": "#trail"}, expect=409)
        self.json_call("POST", "/api/channels", {"name": "bad", "psk": "00"}, expect=400)
        self.json_call("POST", "/api/channels/remove", {"name": "missing"}, expect=404)
        self.configure(name="Hill Trail", sender_name="Wagon")
        self.assertEqual(self.node.name(), "Hill Trail")
        for bad in (
            {"channel": "#missing"},
            {"seats": 0},
            {"seats": 13},
            {"round_interval_s": 1},
            {"round_interval_s": 999999},
            {"sender_name": "bad:name"},
            {"name": ""},
        ):
            self.json_call("POST", "/api/settings", bad, expect=400)
        self.mgr.update_settings({
            "name": "Hill Trail", "sender_name": "Wagon",
            "channel": "#trail", "seats": 2, "round_interval_s": 30,
        })
        self.say("join", "Alice")
        self.say("join", "Bob")
        self.say("join", "Carol")
        self.say("go", "Alice")
        snap = self.json_call("GET", "/api/state")
        self.assertEqual(snap["game"]["phase"], "running")
        self.assertEqual(snap["status"]["pending_actions"], ["go"])
        self.mgr = self.new_manager()
        state = self.json_call("GET", "/api/state")
        self.assertEqual(state["settings"]["name"], "Hill Trail")
        self.assertEqual(state["settings"]["sender_name"], "Wagon")
        self.assertEqual(state["game"]["party"], ["Alice", "Bob", "Carol"])
        self.assertEqual(state["game"]["phase"], "running")
        self.assertEqual(state["status"]["pending_actions"], [])
        self.assertEqual(state["activity"], [])

        # New game keeps the party and resets progress.
        self.mgr.actions = {"alice": "go"}
        self.mgr._game().update({"day": 5, "distance": 50, "food": 3, "health": 2})
        new = self.json_call("POST", "/api/game/new")
        game = new["state"]["game"]
        self.assertEqual(game["party"], ["Alice", "Bob", "Carol"])
        self.assertEqual(game["phase"], "running")
        self.assertEqual(game["day"], 1)
        self.assertEqual(game["distance"], 0)
        self.assertEqual(game["food"], self.mod.START_FOOD)
        self.assertEqual(game["health"], self.mod.MAX_HEALTH)
        self.assertEqual(self.mgr.actions, {})
        self.assertEqual(new["state"]["activity"][-1]["outcome"], "reset")

        # Removing the selected channel clears the selection.
        self.json_call("POST", "/api/channels/remove", {"name": "#trail"})
        self.assertEqual(self.json_call("GET", "/api/state")["settings"]["channel"], "")

    def test_radio_and_return_to_manager(self):
        radio = self.json_call(
            "POST", "/api/radio",
            {"freq_mhz": 915.0, "bw_hz": 125000, "sf": 9, "cr": 5, "tx_power": 14},
        )
        self.assertEqual(radio["radio"]["freq_khz"], 915000)
        self.json_call("POST", "/api/radio", {"sf": 99}, expect=400)
        result = self.json_call("POST", "/api/manager")
        self.assertTrue(result["ok"])
        with mock.patch("mcmpy._apps.request_manager_boot") as boot:
            self.mgr.reboot_now()
        boot.assert_called_once_with(reset=False)

    def test_setup_creates_headless_node_and_worker_lifecycle(self):
        mesh.reset()
        context = _app.AppContext("trail", TRAIL_DIR, "Trail", "1.0.0")
        try:
            manager = self.mod.setup(context)
            self.assertEqual(manager.port, 8800)
            node = mesh.get_device().nodes[0]
            self.assertIsNone(node.port)
            self.assertFalse(node.ble)
            self.assertEqual([c.name for c in node.channels()], [])
            self.assertEqual(len(node.runtime._subscriptions), 1)
            asyncio.run(manager.start())
            self.assertTrue(manager._running)
            asyncio.run(manager.stop())
            self.assertFalse(manager._running)
        finally:
            context._shutdown_hooks = []
            context.dispose()


if __name__ == "__main__":
    unittest.main()
