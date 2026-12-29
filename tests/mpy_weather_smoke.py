# MicroPython unix-port smoke test for the Weather app.
import asyncio
import json
import os
import sys

sys.path.insert(0, "sdk")
sys.path.insert(0, "apps")

import mcmpy as mesh
from mcmpy import _config as config_mod, clock
from mcmpy.messaging import Message

try:
    _suffix = bytes(os.urandom(4)).hex()
except Exception:
    import time

    _suffix = "%d" % int(time.time())
ROOT = "/tmp/mcmpy-mpy-weather-" + _suffix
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
clock._set_now_ms(0)

from weather import main as weatherapp

sends = []
calls = []


async def fake_get_json(url, headers=None, timeout_ms=15000, verify_tls=True):
    calls.append(url)
    if "geocoding-api" in url:
        return {"results": [{
            "name": "Lake Oswego",
            "admin1": "Oregon",
            "country_code": "US",
            "latitude": 45.42067,
            "longitude": -122.67065,
            "timezone": "America/Los_Angeles",
        }]}
    if "api.open-meteo.com" in url:
        return {
            "utc_offset_seconds": -28800,
            "current": {
                "temperature_2m": 19,
                "weather_code": 0,
                "precipitation_probability": 15,
            },
            "daily": {
                "time": ["2027-01-15", "2027-01-16"],
                "weather_code": [0, 2],
                "temperature_2m_max": [22, 23],
                "temperature_2m_min": [11, 12],
                "precipitation_probability_max": [20, 10],
            },
        }
    if "api.weather.gov" in url:
        return {"features": []}
    raise OSError("unexpected " + url)


node = mesh.Companion("weather", port=None, ble=False, public_channel=False)
mgr = weatherapp.make_weather(
    state_path=ROOT + "/config/apps/weather/state.json",
    node=node,
    reset_fn=lambda: None,
    asset_dir="apps/weather",
    get_json=fake_get_json,
)


class OkResult:
    def __init__(self, success=True):
        self.success = success

    def __bool__(self):
        return self.success


def fake_send(channel, text, **kwargs):
    sends.append({
        "channel": channel,
        "text": text,
        "wire": "%s: %s" % (kwargs.get("sender_name") or node.name(), text),
    })
    return OkResult(True)


mgr.node.send_channel_message = fake_send


def dispatch(method, path, doc=None, headers=None):
    body = b"" if doc is None else json.dumps(doc).encode()
    return mgr.dispatch(method, path, body, headers or {})


def static(path):
    result = dispatch("GET", path)
    status, ctype, body = result[0], result[1], result[2]
    headers = result[3] if len(result) > 3 else {}
    if hasattr(body, "read"):
        body = body.read()
    return status, ctype, body, headers


status, ctype, body, headers = static("/")
assert status == 200 and ctype == "text/html"
assert b"mcmpy Weather" in body and b"mcTopbar" in body and b"mcNav" in body and b"/app.js" in body
status, ctype, body, headers = static("/style.css")
assert status == 200 and ctype == "text/css" and b".stat-grid" in body
assert headers["Cache-Control"] == "public, no-cache" and "ETag" in headers
app_js = static("/app.js")[2]
assert b"McmpyUI.authFlow(" in app_js and b"sessionStorage" not in app_js
assert static("/mcmpy-ui.js")[0] == 200
assert static("/mcmpy-ui.css")[0] == 200

status, _ctype, body = dispatch("GET", "/api/state")
assert status == 200, body
state = json.loads(body)
assert state["app"]["id"] == "weather" and state["app"]["port"] == 8700
assert state["channels"] == []
assert state["identity"]["role"] == "companion"
assert state["manager_managed_auth"] is True and state["webui_auth"] is False
assert "radio" not in state

status, _ctype, body = dispatch("POST", "/api/channels", {"name": "#weather"})
assert status == 200, body
status, _ctype, body = dispatch(
    "POST", "/api/settings",
    {
        "channel": "#weather",
        "location_query": "Portland, OR",
        "schedule_enabled": True,
        "schedule_interval_s": 300,
        "alerts_enabled": True,
        "alert_interval_s": 300,
    },
)
assert status == 200, body

msg = Message(
    "channel",
    channel_name="#weather",
    sender="Alice",
    text="wx 97035",
    raw=b"smoke-wx",
)
job = mgr.handle_message(msg)
assert job is not None and job["query"] == "97035"
asyncio.run(mgr.process_pending())
assert len(sends) == 1
assert sends[0]["channel"] == "#weather"
assert "Lake Oswego, Oregon" in sends[0]["text"]
assert "now 19C clear" in sends[0]["text"]
assert len(sends[0]["wire"].encode()) <= 160
assert len([u for u in calls if "geocoding" in u]) == 1

status, _ctype, body = dispatch("POST", "/api/post-now")
assert status == 200, body
asyncio.run(mgr.process_pending())
assert len(sends) == 2

status, _ctype, body = dispatch("POST", "/api/alerts/check")
assert status == 200, body
asyncio.run(mgr.process_pending())
assert len(sends) == 2
assert mgr.alert_initialized is True

status, _ctype, body = dispatch("POST", "/api/channels/remove", {"name": "#weather"})
assert status == 200, body
assert json.loads(dispatch("GET", "/api/state")[2])["settings"]["channel"] == ""

print("mpy weather smoke ok")
