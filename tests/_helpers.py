"""Shared helpers for companion frame protocol tests (CPython + MicroPython)."""

import asyncio
import struct


def frame(payload):
    return b"<" + struct.pack("<H", len(payload)) + payload


async def start_on_free_port(start, host, first_port, attempts=16):
    """Start a server on the first port that is not in use."""
    last_error = None
    for port in range(first_port, first_port + attempts):
        try:
            server = await start(host, port)
        except OSError as exc:
            last_error = exc
            continue
        return server, port
    raise last_error


async def read_frame(transport):
    prefix = await asyncio.wait_for(transport.read_exact(1), timeout=2)
    assert prefix == b">", prefix
    n = struct.unpack("<H", await asyncio.wait_for(transport.read_exact(2), timeout=2))[0]
    return await asyncio.wait_for(transport.read_exact(n), timeout=2)


def load_module(path, module_name):
    """Import a script with mesh.run() disabled for example/app tests."""
    import importlib.util
    import os

    import mcmpy as mesh

    root = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
    full_path = path if os.path.isabs(path) else os.path.join(root, path)
    spec = importlib.util.spec_from_file_location(module_name, full_path)
    mod = importlib.util.module_from_spec(spec)
    orig_run = mesh.run
    mesh.run = lambda *a, **k: None
    try:
        spec.loader.exec_module(mod)
    finally:
        mesh.run = orig_run
        mesh.reset()
    return mod


class FakeBLE:
    FLAG_READ = 0x0002
    FLAG_WRITE = 0x0008
    FLAG_WRITE_NO_RESPONSE = 0x0004
    FLAG_NOTIFY = 0x0010
    _IRQ_CENTRAL_CONNECT = 1
    _IRQ_CENTRAL_DISCONNECT = 2
    _IRQ_GATTS_WRITE = 3
    _IRQ_MTU_EXCHANGED = 21
    _IRQ_ENCRYPTION_UPDATE = 28
    _IRQ_GET_SECRET = 29
    _IRQ_SET_SECRET = 30
    _IRQ_PASSKEY_ACTION = 31

    class UUID:
        def __init__(self, value):
            self.value = value

    def __init__(self):
        self.irq_fn = None
        self.services = None
        self.adv_calls = []
        self.notifications = []
        self.pending_reads = {}
        self.disconnects = []
        self.conn_handle = None
        self.active_state = False
        self.active_calls = []
        self.config_calls = []
        self.passkeys = []
        self.buffer_calls = []
        self.notify_failures = 0
        self._next_handle = 10
        self.rx_handle = None
        self.tx_handle = None
        self.auto_disconnect = True

    def active(self, enabled=None):
        if enabled is None:
            return self.active_state
        self.active_state = bool(enabled)
        self.active_calls.append(self.active_state)
        return self.active_state

    def config(self, **kwargs):
        self.config_calls.append(kwargs)

    def gap_passkey(self, conn_handle, action, passkey):
        self.passkeys.append((conn_handle, action, passkey))

    def irq(self, fn):
        self.irq_fn = fn

    def gatts_register_services(self, services):
        self.services = services
        handles = []
        for _svc, chars in services:
            svc_handles = []
            for _uuid, _flags in chars:
                svc_handles.append(self._next_handle)
                self._next_handle += 1
            handles.append(tuple(svc_handles))
        self.rx_handle, self.tx_handle = handles[0]
        return tuple(handles)

    def gatts_read(self, handle):
        return self.pending_reads.pop(handle, b"")

    def gatts_set_buffer(self, handle, length, append):
        self.buffer_calls.append((handle, length, append))

    def gatts_notify(self, conn_handle, value_handle, data):
        if self.notify_failures > 0:
            self.notify_failures -= 1
            raise OSError("insufficient encryption")
        self.notifications.append((conn_handle, value_handle, bytes(data)))

    def gap_advertise(self, interval_us, adv_data=None, resp_data=None):
        self.adv_calls.append((interval_us, adv_data, resp_data))

    def gap_disconnect(self, conn_handle):
        self.disconnects.append(conn_handle)
        if self.auto_disconnect and conn_handle == self.conn_handle:
            self.conn_handle = None
            self.irq_fn(self._IRQ_CENTRAL_DISCONNECT, (conn_handle,))

    def connect(self, conn_handle=1, secured=True):
        self.conn_handle = conn_handle
        self.irq_fn(self._IRQ_CENTRAL_CONNECT, (conn_handle, 0, 0, 0))
        if secured:
            self.irq_fn(self._IRQ_ENCRYPTION_UPDATE, (conn_handle, 1, 1, 1, 16))

    def disconnect(self):
        if self.conn_handle is not None:
            ch = self.conn_handle
            self.conn_handle = None
            self.irq_fn(self._IRQ_CENTRAL_DISCONNECT, (ch,))

    def client_write(self, data, conn_handle=None):
        if conn_handle is None:
            conn_handle = self.conn_handle
        self.pending_reads[self.rx_handle] = bytes(data)
        self.irq_fn(self._IRQ_GATTS_WRITE, (conn_handle, self.rx_handle))
