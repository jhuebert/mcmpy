"""Private runtime context handed to each installed application.

An app receives one :class:`AppContext` in its ``setup(app)`` function.  Every
node, config, listener, timer, hook, task and server an app creates goes
through it, so the runtime can scope persistent state to the app and tear down
only that app's resources if setup or startup fails.
"""

try:
    import asyncio as _asyncio
except ImportError:  # pragma: no cover - minimal ports
    _asyncio = None

from . import _config
from . import _device
from .util import _is_coroutine_like


class AppContext:
    """App-scoped view of the shared device and platform services."""

    def __init__(self, app_id, app_dir, name="", version="", description="", port=None):
        self.id = app_id
        self.name = name or app_id
        self.version = version
        self.description = description
        self.port = port
        self.app_dir = app_dir
        self._closers = []
        self._nodes = []
        self._boot_hooks = []
        self._shutdown_hooks = []
        self._tasks = []
        self._servers = []
        self._disposed = False

    # -- identity and persistence ----------------------------------------

    def config_dir(self, name=None):
        """Return this app's private config directory, with trailing slash."""
        return _config.app_config_dir(self.id, name)

    def config(self, name=None, autosave=True, **fields):
        """Create a typed Config rooted in this app's private config volume."""
        return _config.Config(
            name, autosave=autosave, _app_id=self.id, **fields
        )

    # -- nodes -----------------------------------------------------------

    def Repeater(self, config_name="repeater", lib_path=None):
        from .node import Repeater

        for existing in _device.get_device().nodes:
            if isinstance(existing, Repeater):
                raise ValueError("a device may have only one Repeater node")
        node = Repeater(config_name, lib_path=lib_path, _app_id=self.id)
        return self._track_node(node)

    def Companion(
        self,
        config_name="companion",
        port=None,
        ble=False,
        ble_name=None,
        admin=True,
        read_only=False,
        allow_secrets=True,
        idle_timeout_s=28800,
        heartbeat_s=15,
        tls_cert="",
        tls_key="",
        role=None,
        lib_path=None,
        adv_type=None,
        public_channel=True,
    ):
        from .node import Companion

        if ble:
            for existing in _device.get_device().nodes:
                if getattr(existing, "ble", False):
                    raise ValueError("a device may have only one BLE-enabled companion")
        node = Companion(
            config_name,
            port=port,
            ble=ble,
            ble_name=ble_name,
            admin=admin,
            read_only=read_only,
            allow_secrets=allow_secrets,
            idle_timeout_s=idle_timeout_s,
            heartbeat_s=heartbeat_s,
            tls_cert=tls_cert,
            tls_key=tls_key,
            role=role,
            lib_path=lib_path,
            adv_type=adv_type,
            public_channel=public_channel,
            _app_id=self.id,
        )
        return self._track_node(node)

    def _track_node(self, node):
        self._nodes.append(node)
        return node

    # -- device-wide listeners, timers and lifecycle hooks ---------------

    def listen(self, event, handler=None, when=None):
        if handler is None:
            return lambda fn: self.listen(event, fn, when=when)
        sub = _device.get_device().listen(event, handler, when=when)
        self._closers.append(sub.close)
        return sub

    def add_provider(self, event, fields, fn=None, name=None):
        if fn is None:
            return lambda f: self.add_provider(event, fields, f, name=name)
        device = _device.get_device()
        provider = device.add_provider(event, fields, fn=fn, name=name)
        self._closers.append(lambda p=provider: device.remove_provider(p))
        return provider

    def every(self, seconds=None, fn=None):
        if fn is None:
            return lambda f: self.every(seconds, f)
        device = _device.get_device()
        device.every(seconds, fn)
        self._closers.append(lambda f=fn: device.remove_timer(f))
        return fn

    def after(self, seconds=None, fn=None):
        if fn is None:
            return lambda f: self.after(seconds, f)
        device = _device.get_device()
        device.after(seconds, fn)
        self._closers.append(lambda f=fn: device.remove_timer(f))
        return fn

    def boot(self, fn=None):
        if fn is None:
            return lambda f: self.boot(f)
        if fn not in self._boot_hooks:
            self._boot_hooks.append(fn)
        return fn

    def shutdown(self, fn=None):
        if fn is None:
            return lambda f: self.shutdown(f)
        if fn not in self._shutdown_hooks:
            self._shutdown_hooks.append(fn)
        return fn

    # -- async tasks and servers ----------------------------------------

    def create_task(self, coro):
        """Create and track an asyncio task owned by this app."""
        if _asyncio is None:
            raise RuntimeError("asyncio is unavailable on this port")
        try:
            task = _asyncio.create_task(coro)
        except AttributeError:
            task = _asyncio.ensure_future(coro)
        if task is not None:
            self._tasks.append(task)
        return task

    async def start_server(self, host, port, handler):
        """Start and track an asyncio TCP server owned by this app."""
        if _asyncio is None:
            raise RuntimeError("asyncio is unavailable on this port")
        server = await _asyncio.start_server(handler, host, port)
        self.track_server(server)
        return server

    def track_server(self, server):
        if server is not None:
            self._servers.append(server)
        return server

    def errors(self):
        """Return recent errors recorded by the shared device loop."""
        try:
            return list(_device.get_device().errors())
        except Exception:
            return []

    # -- lifecycle -------------------------------------------------------

    async def run_boot_hooks(self):
        for fn in list(self._boot_hooks):
            result = fn()
            if _is_coroutine_like(result):
                await result

    def dispose(self):
        """Remove everything this app registered and close its nodes."""
        if self._disposed:
            return
        self._disposed = True
        for task in list(self._tasks):
            try:
                task.cancel()
            except Exception:
                pass
        self._tasks = []
        for server in list(self._servers):
            try:
                server.close()
            except Exception:
                pass
        self._servers = []
        for close in reversed(self._closers):
            try:
                close()
            except Exception:
                pass
        self._closers = []
        for node in reversed(self._nodes):
            try:
                node._dispose()
            except Exception:
                pass
        self._nodes = []
        for fn in list(self._shutdown_hooks):
            try:
                fn()
            except Exception:
                pass
        self._shutdown_hooks = []
        self._boot_hooks = []

    def __repr__(self):
        return "<AppContext %s>" % self.id
