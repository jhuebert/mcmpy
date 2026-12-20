import importlib
import os
import sys
import unittest

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.join(ROOT, "sdk"))
sys.path.insert(0, ROOT)

import mcmpy as mesh  # noqa: E402
from mcmpy.sim import VirtualMesh  # noqa: E402

LIB = os.environ.get("MCMPY_LIB", os.path.join(ROOT, "build", "libmcmpy.so"))


def fresh_import(name):
    sys.modules.pop(name, None)
    return importlib.import_module(name)


class AppTests(unittest.TestCase):
    def test_bot_ping(self):
        sim = VirtualMesh()
        a = sim.add_node("alice")
        b = sim.add_node("bob")
        with b:
            bot = fresh_import("apps.bot")
        replies = []
        with a:
            @mesh.on("rx", types=mesh.RAW_CUSTOM)
            def got(pkt):
                replies.append(pkt.payload)

        a.send(b"!ping", payload_type=mesh.RAW_CUSTOM)
        sim.run_for(3000, step_ms=10)
        self.assertEqual(replies, [b"pong"])
        self.assertEqual(b.run_command("get bot.trigger"), "!ping")

    def test_filter_app_gate(self):
        sim = VirtualMesh()
        b = sim.add_node("bob")
        with b:
            flt = fresh_import("apps.filter_demo")
        b.run_command("set filter.min_snr -5")
        self.assertEqual(flt.CONFIG.min_snr, -5.0)
        raw = mesh.build_packet(mesh.FLOOD, mesh.RAW_CUSTOM, b"weak")
        status = b.backend.inject_rx(raw, -40, -50, b.now_ms)  # -10 dB < -5
        b.step(b.now_ms)
        self.assertEqual(status, mesh.RX_DROPPED_GATE)
        self.assertEqual(b.stats()["rx_dropped_gate"], 1)
        self.assertIn("gate_drops=1", b.run_command("filter"))

    def test_mqtt_discovery_and_publish(self):
        sim = VirtualMesh()
        b = sim.add_node("bob")
        with b:
            mqtt = fresh_import("apps.mqtt_bridge")
        topic, payload = mqtt.ha_discovery_payload("node1", "meshcore/events")
        self.assertEqual(topic, "homeassistant/sensor/node1/mesh_rx/config")
        self.assertIn('"unique_id": "node1_mesh_rx"', payload)

        published = []

        class FakeClient:
            def publish(self, topic, payload):
                published.append((topic, payload))

        mqtt.attach(FakeClient())
        b.backend.inject_rx(mesh.build_packet(mesh.FLOOD, mesh.RAW_CUSTOM, b"hi"), -20, -50, b.now_ms)
        b.step(b.now_ms)
        self.assertTrue(any(t == "meshcore/events/packet" for t, _ in published))
        self.assertEqual(b.run_command("mqtt"), "attached")
        mqtt.detach()
        self.assertEqual(b.run_command("mqtt"), "detached")

    def test_mqtt_publishes_messages_and_adverts(self):
        sim = VirtualMesh()
        a = sim.add_node("alice")
        b = sim.add_node("bob")
        a.add_channel("home", psk=b"0123456789abcdef")
        b.add_channel("home", psk=b"0123456789abcdef")
        a.start(0)
        b.start(0)
        with b:
            mqtt = fresh_import("apps.mqtt_bridge")
        published = []

        class FakeClient:
            def publish(self, topic, payload):
                if isinstance(payload, (bytes, bytearray)):
                    payload = payload.decode()
                published.append((topic, payload))

        mqtt.attach(FakeClient())
        a.send_channel_message("home", "hello mqtt", timestamp=123)
        a.send_advert(timestamp=456)
        sim.run_for(1500, step_ms=10)
        topics = [t for t, _ in published]
        self.assertIn("meshcore/events/message", topics)
        msg_payload = [p for t, p in published if t == "meshcore/events/message"][-1]
        self.assertIn('"text": "hello mqtt"', msg_payload)
        self.assertIn('"sender": "alice"', msg_payload)
        self.assertIn('"channel": "home"', msg_payload)
        self.assertIn("meshcore/events/advert", topics)
        adv_payload = [p for t, p in published if t == "meshcore/events/advert"][-1]
        self.assertIn('"name": "alice"', adv_payload)
        topic, payload = mqtt.ha_discovery_message_payload("node1", "meshcore/events")
        self.assertEqual(topic, "homeassistant/sensor/node1/mesh_message/config")
        self.assertIn("meshcore/events/message", payload)
        mqtt.detach()


if __name__ == "__main__":
    unittest.main()
