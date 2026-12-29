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

WEATHER_DIR = os.path.join(ROOT, "apps", "weather")


def _load_app():
    if os.path.join(ROOT, "apps") not in sys.path:
        sys.path.insert(0, os.path.join(ROOT, "apps"))
    from weather import main as module

    return module


class OkResult:
    def __init__(self, success=True):
        self.success = success

    def __bool__(self):
        return self.success


def geocode_doc(name="Lake Oswego", admin="Oregon", lat=45.42067, lon=-122.67065):
    return {
        "results": [{
            "name": name,
            "admin1": admin,
            "country_code": "US",
            "latitude": lat,
            "longitude": lon,
            "timezone": "America/Los_Angeles",
        }]
    }


def forecast_doc(offset=-28800, imperial=False):
    return {
        "utc_offset_seconds": offset,
        "current": {
            "temperature_2m": 66 if imperial else 19,
            "weather_code": 0,
            "precipitation_probability": 15,
            "wind_speed_10m": 8,
        },
        "daily": {
            "time": ["2027-01-15", "2027-01-16"],
            "weather_code": [0, 2],
            "temperature_2m_max": [72 if imperial else 22, 74 if imperial else 23],
            "temperature_2m_min": [54 if imperial else 11, 55 if imperial else 12],
            "precipitation_probability_max": [20, 10],
        },
    }


def alert_doc(*alerts):
    features = []
    for item in alerts:
        features.append({
            "id": "https://api.weather.gov/alerts/" + item["id"],
            "properties": {
                "id": "https://api.weather.gov/alerts/" + item["id"],
                "event": item.get("event", "Flood Warning"),
                "severity": item.get("severity", "Severe"),
                "areaDesc": item.get("area", "Portland, OR"),
                "headline": item.get("headline", "Flood Warning"),
                "expires": "2027-01-16T00:00:00Z",
            },
        })
    return {"type": "FeatureCollection", "features": features}


class WeatherFormatTests(unittest.TestCase):
    def setUp(self):
        self.mod = _load_app()
        self.fmt = self.mod.fmt

    def test_codes_bytes_and_geocode(self):
        self.assertEqual(self.fmt.describe_code(0), "clear")
        self.assertEqual(self.fmt.describe_code(63), "rain")
        self.assertEqual(self.fmt.describe_code(123), "code 123")
        self.assertEqual(self.fmt.describe_code(None), "unknown")
        text = "Weather 19C clear"
        self.assertEqual(self.fmt.fit_bytes(text, 100), text)
        fitted = self.fmt.fit_bytes("Portland weather forecast text", 16)
        self.assertLessEqual(len(fitted.encode()), 16)
        self.assertTrue(fitted.endswith("..."))
        # UTF-8 characters are not split.
        utf = self.fmt.fit_bytes("München晴朗天气", 11)
        self.assertLessEqual(len(utf.encode()), 11)
        geo = self.fmt.parse_geocode(geocode_doc())
        self.assertEqual(geo["label"], "Lake Oswego, Oregon")
        self.assertEqual(geo["latitude"], 45.42067)
        with self.assertRaises(ValueError):
            self.fmt.parse_geocode({"results": []})

    def test_render_forecast_metric_and_imperial(self):
        text = self.fmt.render_forecast("Lake Oswego", forecast_doc(), "metric", 160)
        self.assertIn("Lake Oswego:", text)
        self.assertIn("now 19C clear", text)
        self.assertIn("rain 15%", text)
        self.assertIn("today 22/11", text)
        self.assertIn("Sat 23/12", text)
        imperial = self.fmt.render_forecast("Lake Oswego", forecast_doc(imperial=True), "imperial", 160)
        self.assertIn("now 66F clear", imperial)
        self.assertIn("today 72/54", imperial)

    def test_filter_and_render_alerts(self):
        doc = alert_doc(
            {"id": "b", "event": "Flood Warning", "severity": "Severe", "area": "Portland; Vancouver"},
            {"id": "a", "event": "Heat Advisory", "severity": "Moderate", "area": "Salem"},
            {"id": "c", "event": "Tornado Warning", "severity": "Extreme", "area": "Dallas"},
        )
        alerts = self.fmt.filter_alerts(doc, ["Extreme", "Severe"])
        self.assertEqual([a["id"] for a in alerts], [
            "https://api.weather.gov/alerts/c",
            "https://api.weather.gov/alerts/b",
        ])
        self.assertEqual(alerts[1]["area"], "Portland")
        text = self.fmt.render_alert(alerts[1], 160)
        self.assertIn("ALERT Severe: Flood Warning", text)


class WeatherAppTests(unittest.TestCase):
    def setUp(self):
        mesh.reset()
        clock.set_unix(1800000000)
        clock._set_now_ms(0)
        self._old_config_root = config_mod._CONFIG_ROOT
        self.tmp = tempfile.mkdtemp(prefix="mcmpy-weather-")
        config_mod._CONFIG_ROOT = self.tmp
        self.mod = _load_app()
        self.node = mesh.Companion("weather", port=None, ble=False, public_channel=False)
        self.mgr = self.new_manager()
        self.sent = []
        self.get_json_calls = []
        self.geocode_result = geocode_doc()
        self.forecast_result = forecast_doc()
        self.alerts_result = alert_doc()
        self.fail_contains = None

    def tearDown(self):
        try:
            auth.set_password("")
        except Exception:
            pass
        mesh.reset()
        clock._set_now_ms(None)
        config_mod._CONFIG_ROOT = self._old_config_root
        shutil.rmtree(self.tmp, ignore_errors=True)

    async def fake_get_json(self, url, headers=None, timeout_ms=15000, verify_tls=True):
        self.get_json_calls.append({"url": url, "headers": headers or {}, "timeout_ms": timeout_ms, "verify_tls": verify_tls})
        if self.fail_contains and self.fail_contains in url:
            raise OSError("connection refused")
        if "geocoding-api.open-meteo.com" in url:
            if "97035" in url or "Portland" in url:
                return self.geocode_result
            return {"results": []}
        if "api.open-meteo.com/v1/forecast" in url:
            return self.forecast_result
        if "api.weather.gov" in url:
            return self.alerts_result
        raise OSError("unexpected url " + url)

    def new_manager(self):
        mgr = self.mod.make_weather(
            state_path=os.path.join(self.tmp, "weather", "state.json"),
            node=self.node,
            reset_fn=lambda: None,
            asset_dir=WEATHER_DIR,
            get_json=self.fake_get_json,
        )

        def fake_send(channel, text, **kwargs):
            self.sent.append({
                "channel": channel,
                "text": text,
                "wire": ("%s: %s" % (kwargs.get("sender_name") or self.node.name(), text)),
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
        if extra.get("Content-Encoding") == "gzip" and payload:
            import gzip

            payload = gzip.decompress(payload)
        return status, ctype, payload, extra

    def configure(self, **extra):
        if "#weather" not in self.mgr._channel_names():
            self.mgr.add_channel({"name": "#weather"})
        doc = {
            "name": "Weather",
            "sender_name": "Weather",
            "channel": "#weather",
            "location_query": "Portland, OR",
            "units": "metric",
            "commands_enabled": True,
            "error_replies": True,
            "schedule_enabled": False,
            "schedule_interval_s": 3600,
            "quiet_enabled": False,
            "quiet_start": 22,
            "quiet_end": 7,
            "alerts_enabled": False,
            "alerts_channel": "",
            "alert_interval_s": 300,
            "alert_severities": ["Extreme", "Severe"],
        }
        doc.update(extra)
        return self.mgr.update_settings(doc)

    def message(self, text="wx 97035", sender="Alice", channel="#weather"):
        return Message(
            "channel",
            channel_name=channel,
            sender=sender,
            text=text,
            raw=("raw-" + text).encode(),
            path=b"\xaa\xbb",
            snr=5.0,
            rssi=-70,
        )

    def run_pending(self):
        asyncio.run(self.mgr.process_pending())

    # -- assets, auth and manifest ----------------------------------------

    def test_assets_manifest_and_shared_auth(self):
        status, ctype, body, headers = self.static("/")
        self.assertEqual(status, 200)
        self.assertEqual(ctype, "text/html")
        self.assertIn(b"mcmpy Weather", body)
        self.assertIn(b"/mcmpy-ui.css", body)
        self.assertIn(b"/mcmpy-ui.js", body)
        self.assertIn(b'id="mcTopbar"', body)
        self.assertIn(b'id="mcNav"', body)
        self.assertEqual(headers["Cache-Control"], "public, no-cache")
        self.assertIn("ETag", headers)
        self.assertEqual(self.static("/", {"if-none-match": headers["ETag"]})[0], 304)
        status, _ctype, body = self.static("/style.css")[:3]
        self.assertEqual(status, 200)
        self.assertIn(b".stat-grid", body)
        status, _ctype, body = self.static("/app.js")[:3]
        self.assertEqual(status, 200)
        for marker in (
            b"McmpyUI.authFlow(", b"McmpyUI.topbar(", b"McmpyUI.nav(",
            b"McmpyUI.confirm(", b"McmpyUI.poll(", b"McmpyUI.request(",
            b"/api/settings", b"/api/channels", b"/api/post-now",
            b"/api/alerts/check",
        ):
            self.assertIn(marker, body)
        for forbidden in (b"sessionStorage", b'id="loginForm"', b'id="boot"'):
            self.assertNotIn(forbidden, body)
        shared = self.static("/mcmpy-ui.js")
        self.assertEqual(shared[0], 200)
        self.assertIn(b"McmpyUI", shared[2])
        self.assertEqual(self.static("/mcmpy-ui.css")[0], 200)
        self.assertEqual(self.static("/mcmpy-icons.svg")[1], "image/svg+xml")
        for path in ("/index.html", "/style.css", "/app.js"):
            payload = self.static(path)[2].lower()
            for marker in (b"http://", b"https://", b"googleapis", b"cdn", b"@font-face"):
                self.assertNotIn(marker, payload)
        with open(os.path.join(WEATHER_DIR, "app.json")) as fh:
            manifest = json.load(fh)
        self.assertEqual(manifest["id"], "weather")
        self.assertEqual(manifest["entry"], "main")
        self.assertEqual(manifest["port"], 8700)
        self.assertEqual(manifest["api_version"], 2)
        self.assertEqual(manifest["network"], "required")
        paths = [item["path"] for item in manifest["files"]]
        for required in (
            "__init__.py", "main.py", "weather_format.py", "index.html",
            "style.css", "app.js", "favicon.svg",
        ):
            self.assertIn(required, paths)
        self.assertNotIn("fonts/instrument-sans.woff2", paths)

        self.assertTrue(self.json_call("GET", "/api/session")["authenticated"])
        auth.set_password("weather-secret")
        self.assertEqual(self.call("GET", "/api/state")[0], 401)
        self.assertEqual(
            self.call("POST", "/api/session", {"password": "wrong"})[0], 401
        )
        login = self.call("POST", "/api/session", {"password": "weather-secret"})
        self.assertEqual(login[0], 200)
        token = json.loads(login[2])["token"]
        cookie = {"cookie": "mcmpy_session=" + token}
        state = self.json_call("GET", "/api/state", headers=cookie)
        self.assertEqual(state["app"]["id"], "weather")
        self.assertEqual(state["app"]["port"], 8700)
        self.assertTrue(state["webui_auth"])
        self.assertTrue(state["manager_managed_auth"])
        self.assertNotIn("radio", state)
        bearer = self.json_call(
            "GET", "/api/state", headers={"authorization": "Bearer " + token}
        )
        self.assertEqual(bearer["settings"]["name"], "Weather")

    # -- settings and channels --------------------------------------------

    def test_settings_validation_channels_and_persistence(self):
        self.assertEqual(self.mgr._list_channels(), [])
        self.mgr.add_channel({"name": "#weather"})
        private_key = "00" * 16
        self.mgr.add_channel({"name": "team", "psk": private_key})
        state = self.json_call("GET", "/api/state")
        self.assertNotIn(private_key, json.dumps(state))
        self.assertEqual(len(state["channels"]), 2)
        self.json_call("POST", "/api/channels", {"name": "#weather"}, expect=409)
        self.json_call("POST", "/api/channels", {"name": "bad", "psk": "00"}, expect=400)
        self.json_call("POST", "/api/channels/remove", {"name": "missing"}, expect=404)

        self.configure(name="Hill Weather", sender_name="HillWx", units="imperial")
        self.assertEqual(self.node.name(), "Hill Weather")
        state = self.json_call("GET", "/api/state")
        self.assertEqual(state["settings"]["units"], "imperial")
        self.assertEqual(state["identity"]["name"], "Hill Weather")
        for bad in (
            {"schedule_enabled": True, "channel": "", "location_query": ""},
            {"schedule_interval_s": 1},
            {"alert_interval_s": 99999},
            {"units": "kelvin"},
            {"channel": "#missing"},
            {"alerts_channel": "#missing"},
            {"alert_severities": ["Nope"]},
            {"alert_severities": []},
            {"sender_name": "bad:name"},
            {"name": ""},
            {"quiet_start": 24},
            {"alerts_enabled": True, "location_query": ""},
            {"alerts_enabled": True, "location_query": "Portland", "channel": "", "alerts_channel": ""},
        ):
            self.json_call("POST", "/api/settings", bad, expect=400)
        self.json_call("POST", "/api/channels/remove", {"name": "#weather"})
        state = self.json_call("GET", "/api/state")
        self.assertEqual(state["settings"]["channel"], "")
        # Settings, channels and identity survive a reload.
        self.mgr = self.new_manager()
        state = self.json_call("GET", "/api/state")
        self.assertEqual(state["settings"]["name"], "Hill Weather")
        self.assertEqual(state["settings"]["sender_name"], "HillWx")
        self.assertEqual(state["settings"]["units"], "imperial")
        self.assertEqual([c["name"] for c in state["channels"]], ["team"])
        self.assertEqual(self.node.name(), "Hill Weather")
        self.assertEqual(state["status"]["worker"], "stopped")

    def test_return_to_manager_and_shared_lifecycle(self):
        state = self.json_call("GET", "/api/state")
        self.assertNotIn("radio", state)
        self.json_call("POST", "/api/radio", {"sf": 9}, expect=404)
        error = self.json_call(
            "POST", "/api/security", {"password": "x"}, expect=400
        )
        self.assertIn("managed in manager mode", error["error"])
        result = self.json_call("POST", "/api/manager")
        self.assertTrue(result["ok"])
        self.assertTrue(result["reboot"])
        self.assertTrue(result["manager"])
        self.assertTrue(self.mgr.pending_manager)
        with mock.patch("mcmpy.system.request_manager_boot") as boot:
            self.mgr.reboot_now()
        boot.assert_called_once_with(reset=False)
        self.assertFalse(self.mgr.pending_reboot)
        self.assertFalse(self.mgr.pending_manager)
        reboot = self.json_call("POST", "/api/reboot")
        self.assertTrue(reboot["reboot"])
        self.assertNotIn("manager", reboot)

    # -- wx commands and formatting ---------------------------------------

    def test_wx_command_geocodes_replies_and_caches(self):
        self.configure()
        job = self.mgr.handle_message(self.message("wx 97035"))
        self.assertEqual(job["query"], "97035")
        self.run_pending()
        self.assertEqual(len(self.sent), 1)
        msg = self.sent[0]
        self.assertEqual(msg["channel"], "#weather")
        self.assertEqual(msg["sender_name"], "Weather")
        self.assertIn("Lake Oswego, Oregon:", msg["text"])
        self.assertIn("now 19C clear", msg["text"])
        self.assertIn("rain 15%", msg["text"])
        self.assertLessEqual(len(msg["wire"].encode("utf-8")), 160)
        self.assertTrue(self.node.send_channel_message)
        self.assertEqual(len([c for c in self.get_json_calls if "geocoding" in c["url"]]), 1)
        self.assertEqual(len([c for c in self.get_json_calls if "forecast" in c["url"]]), 1)
        url = [c["url"] for c in self.get_json_calls if "forecast" in c["url"]][0]
        self.assertIn("timezone=auto", url)
        self.assertIn("forecast_days=3", url)
        self.assertNotIn("temperature_unit=fahrenheit", url)

        # Per-sender cooldown blocks a second immediate command.
        self.assertIsNone(self.mgr.handle_message(self.message("wx Portland", sender="Alice")))
        self.assertEqual(self.mgr.activity[-1]["outcome"], "cooldown")
        # A different sender gets the cached geocode and forecast.
        clock.set_unix(1800000000 + 21)
        self.assertIsNotNone(self.mgr.handle_message(self.message("wx 97035", sender="Bob")))
        self.run_pending()
        self.assertEqual(len(self.sent), 2)
        self.assertEqual(len([c for c in self.get_json_calls if "geocoding" in c["url"]]), 1)
        self.assertEqual(len([c for c in self.get_json_calls if "forecast" in c["url"]]), 1)

    def test_wx_defaults_help_imperial_and_ignored_messages(self):
        self.configure(location_query="Portland, OR", units="imperial")
        self.forecast_result = forecast_doc(imperial=True)
        job = self.mgr.handle_message(self.message("wx", sender="Alice"))
        self.assertEqual(job["query"], "Portland, OR")
        self.run_pending()
        self.assertEqual(len(self.sent), 1)
        self.assertIn("now 66F clear", self.sent[0]["text"])
        self.assertIn("temperature_unit=fahrenheit", self.get_json_calls[-1]["url"])
        self.assertIn("precipitation_unit=inch", self.get_json_calls[-1]["url"])

        self.assertIsNotNone(self.mgr.handle_message(self.message("wx help", sender="Bob")))
        self.run_pending()
        self.assertEqual(len(self.sent), 2)
        self.assertIn("Send wx city or zip", self.sent[1]["text"])

        # Non-command text, DMs, own sender and disabled commands are ignored.
        self.assertIsNone(self.mgr.handle_message(self.message("hello", sender="Carol")))
        dm = self.message("wx 97035", sender="Carol")
        dm.kind = "contact"
        self.assertIsNone(self.mgr.handle_message(dm))
        self.assertIsNone(self.mgr.handle_message(self.message("wx 97035", sender="Weather")))
        self.configure(commands_enabled=False)
        self.assertIsNone(self.mgr.handle_message(self.message("wx 97035", sender="Dan")))
        self.assertIsNone(self.mgr.handle_message(self.message("wx", sender="Dan")))

    def test_command_failure_graceful_and_error_reply(self):
        self.configure()
        self.fail_contains = "geocoding"
        self.mgr.handle_message(self.message("wx 97035", sender="Alice"))
        self.run_pending()
        self.assertEqual(len(self.sent), 1)
        self.assertEqual(self.sent[0]["text"], "Weather unavailable")
        status = self.json_call("GET", "/api/state")["status"]
        self.assertEqual(status["state"], "error")
        self.assertIn("connection refused", status["last_error"])
        self.assertEqual(self.mgr.activity[-1]["outcome"], "error")

        self.mgr.update_settings({"error_replies": False})
        clock.set_unix(1800000000 + 30)
        self.mgr.handle_message(self.message("wx 97035", sender="Bob"))
        self.run_pending()
        self.assertEqual(len(self.sent), 1)
        self.assertEqual(self.mgr.activity[-1]["outcome"], "error")

    def test_worker_waits_for_valid_clock(self):
        self.configure()
        clock.set_unix(0)
        job = self.mgr.handle_message(self.message("wx 97035", sender="Alice"))
        self.run_pending()
        self.assertEqual(len(self.sent), 1)
        self.assertEqual(self.sent[0]["text"], "Weather unavailable")
        self.assertIn("clock", self.mgr.activity[-1]["error"])

    # -- scheduled forecasts ----------------------------------------------

    def test_manual_post_and_schedule_quiet_hours(self):
        self.configure()
        self.json_call("POST", "/api/post-now")
        self.run_pending()
        self.assertEqual(len(self.sent), 1)
        self.assertIn("Lake Oswego, Oregon:", self.sent[0]["text"])

        # Scheduled automatic post respects quiet hours in local time.
        # 1800000000 UTC is 08:00; offset -28800 puts local hour at 00:00.
        self.mgr.update_settings({
            "quiet_enabled": True,
            "quiet_start": 23,
            "quiet_end": 7,
            "schedule_enabled": True,
            "schedule_interval_s": 300,
        })
        self.mgr._next_schedule_ms = self.mod.util.mono_ms() - 1
        asyncio.run(self.mgr.tick())
        self.run_pending()
        self.assertEqual(len(self.sent), 1)
        self.assertEqual(self.mgr.activity[-1]["outcome"], "quiet_hours")
        # Manual post now ignores quiet hours.
        self.json_call("POST", "/api/post-now")
        self.run_pending()
        self.assertEqual(len(self.sent), 2)

        # Outside quiet hours the scheduled job posts.
        self.mgr.update_settings({"quiet_start": 1, "quiet_end": 5})
        self.mgr._next_schedule_ms = self.mod.util.mono_ms() - 1
        asyncio.run(self.mgr.tick())
        self.run_pending()
        self.assertEqual(len(self.sent), 3)
        self.assertEqual(self.mgr.activity[-1]["outcome"], "sent")

    def test_schedule_failure_does_not_post_stale_or_burst(self):
        self.configure(schedule_enabled=True, schedule_interval_s=300)
        self.fail_contains = "forecast"
        self.json_call("POST", "/api/post-now")
        self.run_pending()
        self.assertEqual(len(self.sent), 0)
        self.assertEqual(self.mgr.activity[-1]["outcome"], "error")
        self.assertIn("connection refused", self.mgr.activity[-1]["error"])
        self.assertEqual(self.json_call("GET", "/api/state")["status"]["state"], "error")
        self.fail_contains = None
        self.json_call("POST", "/api/post-now")
        self.run_pending()
        self.assertEqual(len(self.sent), 1)

    # -- alerts ------------------------------------------------------------

    def test_alerts_baseline_dedupe_filter_and_channel(self):
        self.configure(alerts_enabled=True, alerts_channel="")
        self.alerts_result = alert_doc(
            {"id": "one", "event": "Flood Warning", "severity": "Severe", "area": "Portland"},
            {"id": "mod", "event": "Frost Advisory", "severity": "Moderate", "area": "Salem"},
        )
        self.json_call("POST", "/api/alerts/check")
        self.run_pending()
        self.assertEqual(len(self.sent), 0)
        self.assertEqual(self.mgr.activity[-1]["outcome"], "baseline")
        self.assertEqual(self.mgr.activity[-1]["active"], 1)
        state = self.json_call("GET", "/api/state")
        self.assertTrue(state["status"]["alert_initialized"])
        # Same alert again is not re-sent.
        self.json_call("POST", "/api/alerts/check")
        self.run_pending()
        self.assertEqual(len(self.sent), 0)
        self.assertEqual(self.mgr.activity[-1]["outcome"], "none")
        # New severe alert posts once to the schedule channel fallback.
        self.alerts_result = alert_doc(
            {"id": "one", "event": "Flood Warning", "severity": "Severe", "area": "Portland"},
            {"id": "two", "event": "Tornado Warning", "severity": "Extreme", "area": "Dallas"},
        )
        self.json_call("POST", "/api/alerts/check")
        self.run_pending()
        self.assertEqual(len(self.sent), 1)
        self.assertEqual(self.sent[0]["channel"], "#weather")
        self.assertIn("ALERT Extreme: Tornado Warning", self.sent[0]["text"])
        self.assertLessEqual(len(self.sent[0]["wire"].encode()), 160)
        self.json_call("POST", "/api/alerts/check")
        self.run_pending()
        self.assertEqual(len(self.sent), 1)

        # Explicit alerts channel and severity change resets the baseline.
        self.mgr.add_channel({"name": "#alerts"})
        self.mgr.update_settings({"alerts_channel": "#alerts"})
        self.assertFalse(self.mgr.alert_initialized)
        self.mgr.update_settings({"alert_severities": ["Extreme", "Severe", "Moderate"]})
        self.json_call("POST", "/api/alerts/check")
        self.run_pending()
        self.assertEqual(len(self.sent), 1)  # baseline silent in new severity set
        self.alerts_result = alert_doc(
            {"id": "three", "event": "Frost Advisory", "severity": "Moderate", "area": "Salem"},
        )
        self.json_call("POST", "/api/alerts/check")
        self.run_pending()
        self.assertEqual(len(self.sent), 2)
        self.assertEqual(self.sent[1]["channel"], "#alerts")
        self.assertIn("ALERT Moderate: Frost Advisory", self.sent[1]["text"])

    def test_alerts_disabled_manual_rejected_and_failure_recovery(self):
        self.configure(alerts_enabled=False)
        self.json_call("POST", "/api/alerts/check", expect=400)
        self.configure(alerts_enabled=True)
        self.fail_contains = "api.weather.gov"
        self.json_call("POST", "/api/alerts/check")
        self.run_pending()
        self.assertEqual(len(self.sent), 0)
        self.assertIn("connection refused", self.json_call("GET", "/api/state")["status"]["last_alert_error"])
        self.assertFalse(self.mgr.alert_initialized)
        self.fail_contains = None
        self.alerts_result = alert_doc({"id": "x", "event": "Storm Warning", "severity": "Severe"})
        self.json_call("POST", "/api/alerts/check")
        self.run_pending()
        self.assertEqual(self.mgr.activity[-1]["outcome"], "baseline")
        self.assertTrue(self.mgr.alert_initialized)

    def test_alerts_non_us_or_no_features_is_not_error(self):
        self.configure(alerts_enabled=True)
        self.alerts_result = {"features": []}
        self.json_call("POST", "/api/alerts/check")
        self.run_pending()
        self.assertEqual(self.mgr.activity[-1]["outcome"], "baseline")
        self.assertEqual(self.mgr.activity[-1]["active"], 0)
        self.assertEqual(self.sent, [])

    # -- setup lifecycle ---------------------------------------------------

    def test_setup_creates_headless_node_without_default_channel(self):
        mesh.reset()
        context = _app.AppContext("weather", WEATHER_DIR, "Weather", "1.0.0")
        try:
            manager = self.mod.setup(context)
            self.assertEqual(manager.port, 8700)
            node = mesh.get_device().nodes[0]
            self.assertIsNone(node.port)
            self.assertFalse(node.ble)
            self.assertEqual([c.name for c in node.channels()], [])
            self.assertEqual(len(node.runtime._subscriptions), 1)
        finally:
            context._shutdown_hooks = []
            context.dispose()


if __name__ == "__main__":
    unittest.main()
