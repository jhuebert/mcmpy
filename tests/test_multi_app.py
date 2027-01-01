import asyncio
import json
import os
import shutil
import sys
import tempfile
import types
import unittest
from unittest import mock

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.join(ROOT, "sdk"))

import mcmpy as mesh  # noqa: E402
from mcmpy import _apps  # noqa: E402
from mcmpy import _config  # noqa: E402
from mcmpy import filtering as flt  # noqa: E402
from mcmpy import _launcher  # noqa: E402
from mcmpy import net  # noqa: E402


def manifest(app_id):
    return {
        "id": app_id,
        "name": app_id.title(),
        "version": "1.0.0",
        "api_version": 1,
        "entry": "main",
        "files": [{"path": "__init__.py"}, {"path": "main.py"}],
    }


class MultiAppBase(unittest.TestCase):
    def setUp(self):
        mesh.reset()
        self._old_root = _config._CONFIG_ROOT
        self.root = tempfile.mkdtemp(prefix="mcmpy-multi-")
        _config._CONFIG_ROOT = os.path.join(self.root, "config")
        self.apps_dir = os.path.join(self.root, "apps")
        os.makedirs(self.apps_dir)

    def tearDown(self):
        mesh.reset()
        _config._CONFIG_ROOT = self._old_root
        for app_id in os.listdir(self.apps_dir):
            _apps.clear_app_modules(app_id)
        try:
            sys.path.remove(self.apps_dir)
        except ValueError:
            pass
        shutil.rmtree(self.root, ignore_errors=True)

    def write_app(self, app_id, source, extra=None, doc=None):
        app_dir = os.path.join(self.apps_dir, app_id)
        os.makedirs(app_dir, exist_ok=True)
        with open(os.path.join(app_dir, "app.json"), "w") as f:
            json.dump(doc or manifest(app_id), f)
        with open(os.path.join(app_dir, "__init__.py"), "w") as f:
            f.write("")
        with open(os.path.join(app_dir, "main.py"), "w") as f:
            f.write(source)
        for path, text in (extra or {}).items():
            full = os.path.join(app_dir, *path.split("/"))
            os.makedirs(os.path.dirname(full), exist_ok=True)
            with open(full, "w") as f:
                f.write(text)
        return app_dir

    def enable(self, *ids):
        for app_id in ids:
            _apps.set_app_enabled(app_id, True, self.apps_dir)


class SharedBootTests(MultiAppBase):
    def test_two_apps_share_one_device_with_private_modules_and_configs(self):
        self.write_app(
            "alpha",
            "import mcmpy as mesh\n"
            "from alpha import helper\n"
            "def setup(app):\n"
            "    app.value = helper.VALUE\n"
            "    app.cfg = app.config('settings', label=mesh.Str('a'))\n"
            "    app.cfg.label.set('alpha')\n"
            "    app.node = app.Companion('alpha_bot')\n"
            "    @app.every(2)\n"
            "    def tick():\n"
            "        pass\n"
            "    @app.boot\n"
            "    async def start():\n"
            "        app.cfg.label.set('started-' + app.value)\n"
            "        app.async_path = app.config('late', x=mesh.Int(1)).path\n",
            extra={"helper.py": "VALUE = 'alpha-helper'\n"},
        )
        self.write_app(
            "beta",
            "import mcmpy as mesh\n"
            "from beta import helper\n"
            "def setup(app):\n"
            "    app.value = helper.VALUE\n"
            "    app.cfg = app.config('settings', label=mesh.Str('b'))\n"
            "    app.cfg.label.set('beta')\n"
            "    app.Companion('beta_bot')\n",
            extra={"helper.py": "VALUE = 'beta-helper'\n"},
        )
        self.enable("alpha", "beta")
        decision = _apps.boot_decision(apps_dir=self.apps_dir, check_button=False)
        self.assertEqual(decision["mode"], "apps")
        self.assertEqual([a["app"] for a in decision["apps"]], ["alpha", "beta"])
        loaded = _apps.load_boot_apps(decision)
        self.assertEqual([c.id for c, _ in loaded], ["alpha", "beta"])
        alpha, beta = loaded[0][0], loaded[1][0]
        self.assertEqual(alpha.value, "alpha-helper")
        self.assertEqual(beta.value, "beta-helper")
        self.assertNotEqual(alpha.value, beta.value)
        self.assertEqual(
            alpha.cfg.path,
            os.path.join(self.root, "config", "apps", "alpha", "settings") + "/",
        )
        self.assertEqual(
            beta.cfg.path,
            os.path.join(self.root, "config", "apps", "beta", "settings") + "/",
        )
        self.assertEqual(
            alpha.node.config().path,
            os.path.join(self.root, "config", "apps", "alpha", "alpha_bot") + "/",
        )
        self.assertEqual(sorted(n.name() for n in mesh.get_device().nodes),
                         ["alpha_bot", "beta_bot"])

        async def start():
            return await _apps.start_loaded_apps(loaded)

        started = asyncio.run(start())
        self.assertEqual([c.id for c in started], ["alpha", "beta"])
        self.assertEqual(alpha.cfg.label.get(), "started-alpha-helper")
        self.assertEqual(beta.cfg.label.get(), "beta")
        self.assertEqual(
            alpha.async_path,
            os.path.join(self.root, "config", "apps", "alpha", "late") + "/",
        )
        self.assertFalse(_apps.app_boot_state("alpha")["faulted"])
        self.assertEqual(_apps.app_boot_state("alpha")["failures"], 0)
        alpha.dispose()
        beta.dispose()
        self.assertEqual(mesh.get_device().nodes, [])
        self.assertEqual(mesh.get_device()._subscriptions, [])
        self.assertEqual(mesh.get_device()._timers, {})

    def test_failed_setup_is_skipped_and_other_apps_start(self):
        self.write_app(
            "good",
            "def setup(app):\n"
            "    app.Companion('good_bot')\n",
        )
        self.write_app(
            "bad",
            "def setup(app):\n"
            "    app.Companion('partial')\n"
            "    raise RuntimeError('setup exploded')\n",
        )
        self.enable("good", "bad")
        decision = _apps.boot_decision(apps_dir=self.apps_dir, check_button=False)
        loaded = _apps.load_boot_apps(decision)
        self.assertEqual([c.id for c, _ in loaded], ["good"])
        state = _apps.app_boot_state("bad")
        self.assertEqual(state["failures"], 1)
        self.assertIn("setup exploded", state["error"])
        self.assertFalse(state["faulted"])
        started = asyncio.run(_apps.start_loaded_apps(loaded))
        self.assertEqual([c.id for c in started], ["good"])
        self.assertEqual([n.name() for n in mesh.get_device().nodes], ["good_bot"])

    def test_boot_hook_failure_cleans_up_app_registrations(self):
        self.write_app(
            "failing",
            "import asyncio\n"
            "import mcmpy as mesh\n"
            "from mcmpy import filtering as flt\n"
            "def setup(app):\n"
            "    node = app.Companion('rolled')\n"
            "    app.every(1)\n"
            "    def tick():\n"
            "        pass\n"
            "    app.listen(flt.Events.DEVICE_RX)\n"
            "    def device_rx(ctx):\n"
            "        pass\n"
            "    node.add_telemetry(\n"
            "        lambda: 20.0, kind=mesh.LPP_TEMPERATURE,\n"
            "        permission=mesh.TELEM_PERM_BASE,\n"
            "    )\n"
            "    node.set_policy(\n"
            "        flt.Stages.ADMIT,\n"
            "        flt.AdmissionPolicy(),\n"
            "    )\n"
            "    @node.command('probe', role='admin')\n"
            "    def cmd(ctx):\n"
            "        ctx.reply('ok')\n"
            "    @app.boot\n"
            "    async def start():\n"
            "        app.srv = await app.start_server('127.0.0.1', 0, lambda r, w: None)\n"
            "        app.task = app.create_task(asyncio.sleep(30))\n"
            "    @app.boot\n"
            "    async def fail_start():\n"
            "        raise RuntimeError('startup exploded')\n",
        )
        self.enable("failing")
        decision = _apps.boot_decision(apps_dir=self.apps_dir, check_button=False)
        loaded = _apps.load_boot_apps(decision)
        ctx = loaded[0][0]
        node = mesh.get_device().nodes[0]
        started = asyncio.run(_apps.start_loaded_apps(loaded))
        self.assertEqual(started, [])
        self.assertEqual(mesh.get_device().nodes, [])
        self.assertEqual(mesh.get_device()._subscriptions, [])
        self.assertEqual(mesh.get_device()._timers, {})
        self.assertEqual(ctx._nodes, [])
        self.assertEqual(ctx._servers, [])
        self.assertEqual(ctx._tasks, [])
        self.assertFalse(ctx.srv.is_serving())
        self.assertEqual(node.runtime.telemetry.entries(), [])
        self.assertIsNone(node.runtime.policy(flt.Stages.ADMIT))
        self.assertEqual(node.runtime._commands, {})
        state = _apps.app_boot_state("failing")
        self.assertEqual(state["failures"], 1)
        self.assertIn("startup exploded", state["error"])

    def test_repeated_failures_quarantine_until_reenabled(self):
        self.write_app("flaky", "def setup(app):\n    raise RuntimeError('nope')\n")
        self.enable("flaky")
        for attempt in range(1, _apps.MAX_BOOT_FAILURES + 1):
            decision = _apps.boot_decision(apps_dir=self.apps_dir, check_button=False)
            self.assertEqual(decision["mode"], "apps")
            _apps.load_boot_apps(decision)
            state = _apps.app_boot_state("flaky")
            self.assertEqual(state["failures"], attempt)
        state = _apps.app_boot_state("flaky")
        self.assertTrue(state["faulted"])
        decision = _apps.boot_decision(apps_dir=self.apps_dir, check_button=False)
        self.assertEqual(decision["mode"], "manager")
        self.assertEqual(decision["reason"], "boot_failures")
        # Leaving quarantine requires an explicit enable or reinstall.
        _apps.mark_app_healthy("flaky")
        self.assertFalse(_apps.app_boot_state("flaky")["faulted"])
        _apps.set_app_enabled("flaky", True, self.apps_dir)
        decision = _apps.boot_decision(apps_dir=self.apps_dir, check_button=False)
        self.assertEqual(decision["mode"], "apps")

    def test_app_context_exposes_manifest_port_and_description(self):
        doc = manifest("webui")
        doc.update({"port": 8123, "description": "Test web UI"})
        self.write_app("webui", "def setup(app):\n    pass\n", doc=doc)
        self.enable("webui")
        decision = _apps.boot_decision(apps_dir=self.apps_dir, check_button=False)
        loaded = _apps.load_boot_apps(decision)
        self.assertEqual(loaded[0][0].port, 8123)
        self.assertEqual(loaded[0][0].description, "Test web UI")
        loaded[0][0].dispose()
        self.write_app("headless", "def setup(app):\n    pass\n")
        self.enable("headless")
        decision = _apps.boot_decision(apps_dir=self.apps_dir, check_button=False)
        loaded = _apps.load_boot_apps(decision)
        by_id = {ctx.id: ctx for ctx, _manifest in loaded}
        self.assertIsNone(by_id["headless"].port)
        for ctx, _manifest in loaded:
            ctx.dispose()

    def test_run_apps_starts_launcher_with_started_apps_only(self):
        web_doc = manifest("web")
        web_doc.update({"port": 8123, "description": "Web app"})
        self.write_app("web", "def setup(app):\n    pass\n", doc=web_doc)
        self.write_app("headless", "def setup(app):\n    pass\n")
        self.write_app(
            "bad",
            "def setup(app):\n"
            "    @app.boot\n"
            "    async def start():\n"
            "        raise RuntimeError('bad start')\n",
        )
        self.enable("web", "headless", "bad")
        decision = _apps.boot_decision(apps_dir=self.apps_dir, check_button=False)
        services = []

        async def fake_start(service):
            services.append(service)
            return None

        device = mesh.get_device()

        async def noop(step_ms):
            return None

        with mock.patch.object(_launcher, "start_launcher", fake_start), \
                mock.patch.object(device, "_loop_after_started", noop):
            with self.assertRaises(SystemExit):
                _apps.run_apps(decision)
        self.assertEqual(len(services), 1)
        self.assertEqual(services[0].port, _launcher.LAUNCHER_PORT)
        self.assertEqual(
            [(a["id"], a["port"], a["description"]) for a in services[0].apps],
            [("web", 8123, "Web app"), ("headless", None, "")],
        )
        self.assertNotIn("bad", [a["id"] for a in services[0].apps])
        self.assertTrue(device._running)

    def test_launcher_failure_does_not_stop_apps(self):
        self.write_app("web", "def setup(app):\n    pass\n")
        self.enable("web")
        decision = _apps.boot_decision(apps_dir=self.apps_dir, check_button=False)
        ran = []

        async def fail_start(service):
            raise RuntimeError("port 80 busy")

        device = mesh.get_device()

        async def noop(step_ms):
            ran.append(True)
            return None

        with mock.patch.object(_launcher, "start_launcher", fail_start), \
                mock.patch.object(device, "_loop_after_started", noop):
            with self.assertRaises(SystemExit):
                _apps.run_apps(decision)
        self.assertEqual(ran, [True])
        self.assertTrue(device._running)

    def test_no_enabled_app_falls_back_to_manager(self):
        self.write_app("idle", "def setup(app):\n    pass\n")
        decision = _apps.boot_decision(apps_dir=self.apps_dir, check_button=False)
        self.assertEqual(decision["mode"], "manager")
        self.assertEqual(decision["reason"], "no_app")
        loaded = []
        with mock.patch.object(_apps, "_run_manager_and_exit", side_effect=RuntimeError("manager")):
            with self.assertRaises(RuntimeError):
                _apps.run_apps({"mode": "apps", "apps": [], "apps_dir": self.apps_dir})
        self.assertEqual(loaded, [])

    def test_bundled_repeater_companions_bbs_bot_stats_aichat_and_weather_load_together(self):
        bundled = ("repeater", "companions", "bbs", "bot", "stats", "aichat", "weather")
        for app_id in bundled:
            shutil.copytree(
                os.path.join(ROOT, "apps", app_id),
                os.path.join(self.apps_dir, app_id),
            )
        self.enable(*bundled)
        decision = _apps.boot_decision(apps_dir=self.apps_dir, check_button=False)
        self.assertEqual([a["app"] for a in decision["apps"]], list(bundled))
        loaded = _apps.load_boot_apps(decision)
        self.assertEqual([c.id for c, _ in loaded], list(bundled))
        by_id = {c.id: c for c, _ in loaded}
        nodes = mesh.get_device().nodes
        self.assertTrue(any(type(n).__name__ == "Repeater" for n in nodes))
        self.assertIn("bbs", [n.name() for n in nodes])
        self.assertIn("Bots Station", [n.name() for n in nodes])
        self.assertIn("AI Chat Station", [n.name() for n in nodes])
        self.assertIn("Weather", [n.name() for n in nodes])
        self.assertEqual(
            by_id["repeater"].config_dir(),
            os.path.join(self.root, "config", "apps", "repeater") + "/",
        )
        self.assertEqual(
            by_id["companions"].config_dir(),
            os.path.join(self.root, "config", "apps", "companions") + "/",
        )
        self.assertEqual(by_id["repeater"]._nodes[0].port if hasattr(by_id["repeater"]._nodes[0], "port") else None, None)
        self.assertTrue(mesh.get_device()._subscriptions)
        for context, _manifest in loaded:
            context.dispose()
        self.assertEqual(mesh.get_device().nodes, [])
        self.assertEqual(mesh.get_device()._subscriptions, [])
        self.assertEqual(mesh.get_device()._timers, {})

    def test_bundled_bot_runs_alongside_repeater_and_companions(self):
        for app_id in ("repeater", "companions", "bot"):
            shutil.copytree(
                os.path.join(ROOT, "apps", app_id),
                os.path.join(self.apps_dir, app_id),
            )
        self.enable("repeater", "companions", "bot")
        decision = _apps.boot_decision(apps_dir=self.apps_dir, check_button=False)
        loaded = _apps.load_boot_apps(decision)
        self.assertEqual([c.id for c, _ in loaded], ["repeater", "companions", "bot"])
        by_id = {c.id: c for c, _ in loaded}
        names = sorted(n.name() for n in mesh.get_device().nodes)
        self.assertIn("Bots Station", names)
        self.assertIn("repeater", names)
        bot_nodes = [n for n in by_id["bot"]._nodes if n.name() == "Bots Station"]
        self.assertEqual(len(bot_nodes), 1)
        self.assertIsNone(bot_nodes[0].port)
        self.assertFalse(bot_nodes[0].ble)
        self.assertIsNone(bot_nodes[0].channel("Public"))
        self.assertEqual(
            sorted(str(c.name) for c in bot_nodes[0].channels()), []
        )
        for context, _manifest in loaded:
            context.dispose()
        self.assertEqual(mesh.get_device().nodes, [])

    def test_app_id_must_be_a_python_identifier(self):
        for bad in ("Bad", "my-app", "1app", "app.x", "app/x", ""):
            with self.assertRaises(ValueError):
                _apps.validate_app_id(bad)
        self.assertEqual(_apps.validate_app_id("companions2"), "companions2")
        with open(os.path.join(ROOT, "apps", "companions", "app.json")) as f:
            doc = json.load(f)
        self.assertIn("__init__.py", [item["path"] for item in doc["files"]])


class SharedNetworkTests(unittest.IsolatedAsyncioTestCase):
    async def test_ensure_started_runs_once_for_concurrent_apps(self):
        old_network = sys.modules.get("network")
        old_config = net.config
        old_state = (net._ensure_state, net._ensure_error, net._configured,
                     net._sta_iface, net._ap_iface, net._auto_registered)
        calls = []

        class Field:
            def __init__(self, value):
                self.value = value

            def get(self):
                return self.value

        cfg = types.SimpleNamespace(
            mode=Field("sta"), sta_ssid=Field("home"),
            sta_password=Field("pw"), sta_hostname=Field("node"),
            ap_ssid=Field(""), ap_password=Field(""),
        )

        class FakeWLAN:
            def __init__(self, iface):
                self.iface = iface
                self._active = False
                self._connected = False

            def active(self, value=None):
                if value is None:
                    return self._active
                self._active = bool(value)
                return True

            def connect(self, *args):
                calls.append(("connect", self.iface, args))
                self._connected = True

            def disconnect(self):
                self._connected = False

            def isconnected(self):
                return self._connected

            def ifconfig(self):
                return ("192.0.2.30", "255.255.255.0", "192.0.2.1", "192.0.2.1")

            def config(self, **kwargs):
                pass

        fake = types.SimpleNamespace(
            STA_IF=0, AP_IF=1, AUTH_WPA_WPA2_PSK=4, AUTH_OPEN=0,
            WLAN=FakeWLAN, hostname=lambda name: None,
        )
        sys.modules["network"] = fake
        net.config = lambda: cfg
        net._ensure_state = "idle"
        net._ensure_error = ""
        net._configured = None
        net._sta_iface = None
        net._ap_iface = None
        net._auto_registered = False
        try:
            results = await asyncio.gather(
                net.ensure_started(hostname="node", timeout_ms=100, sync_ntp=False),
                net.ensure_started(hostname="node", timeout_ms=100, sync_ntp=False),
            )
            self.assertEqual(len(results), 2)
            self.assertEqual([r["sta"]["ip"] for r in results], ["192.0.2.30", "192.0.2.30"])
            connects = [c for c in calls if c[0] == "connect"]
            self.assertEqual(len(connects), 1)
            # Later callers reuse the ready network state.
            third = await net.ensure_started(timeout_ms=100, sync_ntp=False)
            self.assertEqual(third["sta"]["ip"], "192.0.2.30")
            self.assertEqual(len([c for c in calls if c[0] == "connect"]), 1)
        finally:
            net.stop_wifi()
            net.config = old_config
            (net._ensure_state, net._ensure_error, net._configured,
             net._sta_iface, net._ap_iface, net._auto_registered) = old_state
            if old_network is None:
                sys.modules.pop("network", None)
            else:
                sys.modules["network"] = old_network


    async def test_ensure_started_shares_failure_across_callers(self):
        old_state = (net._ensure_state, net._ensure_error, net._configured)
        old_config = net.config
        old_connect = net._connect_cfg_sta
        old_prepare = net._prepare_config
        old_stop = net._stop_supervisor
        old_start = net._start_supervisor
        calls = []

        class Field:
            def __init__(self, value):
                self.value = value

            def get(self):
                return self.value

        cfg = types.SimpleNamespace(
            mode=Field("sta"), sta_ssid=Field("home"),
            sta_password=Field("pw"), sta_hostname=Field("node"),
            ap_ssid=Field(""), ap_password=Field(""),
        )

        async def fail_connect(_cfg):
            calls.append(1)
            raise OSError("home network offline")

        net.config = lambda: cfg
        net._prepare_config = lambda _cfg: None
        net._stop_supervisor = lambda: None
        net._start_supervisor = lambda: None
        net._connect_cfg_sta = fail_connect
        net._ensure_state = "idle"
        net._ensure_error = ""
        net._configured = None
        try:
            results = await asyncio.gather(
                net.ensure_started(sync_ntp=False),
                net.ensure_started(sync_ntp=False),
                return_exceptions=True,
            )
            self.assertEqual(len(results), 2)
            for exc in results:
                self.assertIsInstance(exc, OSError)
                self.assertIn("home network offline", str(exc))
            self.assertEqual(len(calls), 1)
            with self.assertRaises(OSError) as ctx:
                await net.ensure_started(sync_ntp=False)
            self.assertIn("home network offline", str(ctx.exception))
            self.assertEqual(len(calls), 1)
        finally:
            net.config = old_config
            net._connect_cfg_sta = old_connect
            net._prepare_config = old_prepare
            net._stop_supervisor = old_stop
            net._start_supervisor = old_start
            (net._ensure_state, net._ensure_error, net._configured) = old_state


if __name__ == "__main__":
    unittest.main()
