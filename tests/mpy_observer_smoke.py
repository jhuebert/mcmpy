# MicroPython unix-port smoke test for the Observer app.
import json
import os
import sys

sys.path.insert(0, "sdk")
sys.path.insert(0, "apps")

import mcmpy as mesh
from mcmpy import _config as config_mod, clock, mqtt
from mcmpy._model import build_packet

try:
    _suffix = bytes(os.urandom(4)).hex()
except Exception:
    import time

    _suffix = "%d" % int(time.time())
ROOT = "/tmp/mcmpy-mpy-observer-" + _suffix
config_mod._CONFIG_ROOT = ROOT + "/config"


def _mkdirs(path):
    cur = ""
    for part in path.split("/"):
        if not part:
            continue
        cur += "/" + part
        try:
            os.mkdir(cur)
        except OSError:
            pass


_mkdirs(ROOT + "/config")
mesh.reset()
clock.set_unix(1800000000)
from observer import main as observerapp
from observer import observer_protocol as proto


class FakeNode:
    def __init__(self):
        self.pubkey = bytes(range(1, 33))
        self._name = "Observer"
        self.saved = 0

    def name(self, value=None):
        if value is None:
            return self._name
        self._name = value

    def repeat(self, value=None):
        return False

    def configure_headless(self, path_hash_mode=1):
        self.headless_path_hash_mode = path_hash_mode

    def save(self):
        self.saved += 1
        return True

    def sign(self, data):
        return bytes((i & 0xFF for i in range(64)))

    def neighbors(self):
        return []


node = FakeNode()
mgr = observerapp.make_observer(
    state_path=ROOT + "/config/apps/observer/state.json",
    node=node,
    reset_fn=lambda: None,
    asset_dir="apps/observer",
)
assert node.headless_path_hash_mode == 1


def call(method, path, doc=None):
    body = b"" if doc is None else json.dumps(doc).encode()
    return mgr.dispatch(method, path, body, {})


status, ctype, _body = call("GET", "/")[:3]
assert status == 200 and ctype == "text/html"
assert call("GET", "/app.js")[0] == 200

status, _ctype, body = call(
    "POST",
    "/api/settings",
    {"name": "Hill Observer", "origin": "Hilltop", "iata": "sea", "status_interval_s": 30},
)
assert status == 200, body
assert node.name() == "Hill Observer"
state = json.loads(call("GET", "/api/state")[2])
assert state["identity"]["role"] == "companion"
assert state["identity"]["repeat"] is False
assert state["settings"]["iata"] == "SEA"

status, _ctype, body = call(
    "POST",
    "/api/brokers/1",
    {
        "enabled": True,
        "url": "wss://broker.example/mqtt",
        "auth": "password",
        "username": "observer",
        "password": "mpy-secret",
        "verify_tls": False,
    },
)
assert status == 200, body
state = json.loads(call("GET", "/api/state")[2])
assert "mpy-secret" not in json.dumps(state)
assert state["brokers"][0]["password_set"] is True
assert state["brokers"][0]["verify_tls"] is False
assert state["brokers"][0]["enabled"] is True

assert mqtt.parse_endpoint("wss://broker.example/mqtt")["websocket"] is True
raw = build_packet(mesh.Route.FLOOD, mesh.PacketType.RAW_CUSTOM, b"x")
doc = proto.packet_document(mesh.Packet(raw, -4, -80, 1), "rx", "Hilltop", "AABB", 1800000000)
assert doc["type"] == "PACKET" and doc["route"] == "F"
assert doc["timestamp"].endswith(".000000+00:00")
ndoc = proto.neighbors_document("Hilltop", "AABB", 1800000000, [])
assert ndoc["total_neighbors"] == 0 and ndoc["neighbors"] == []
username, token = proto.jwt_token(node.sign, node.pubkey, "aud", 1800000000, "mcmpy/1.0")
assert username.startswith("v1_") and len(token.split(".")) == 3

print("mpy observer smoke ok")
