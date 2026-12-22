"""BLE transport for manager mode.

Exposes a dedicated GATT service (separate from the MeshCore companion NUS
service) with a newline-delimited JSON request/response protocol.  Manager
mode runs instead of an active app, so this service never competes with a
companion connection.  Requests carry ``method``, ``path``, optional
``headers`` and a JSON ``body``; responses carry ``id``, ``status``,
``ctype`` and base64 ``body_b64``.

The service is intentionally simple and host-testable with the same fake
``bluetooth`` / ``ubluepy`` objects used by ``tests/test_ble_companion.py``.
"""

import binascii

try:
    import json
except ImportError:  # pragma: no cover - older MicroPython builds
    import ujson as json

from . import _config
from .ble_companion import BleByteTransport
from .util import _sleep_ms

SERVICE_UUID_STR = "6D630001-B5A3-F393-E0A9-E50E24DCCA9E"
RX_CHAR_UUID_STR = "6D630002-B5A3-F393-E0A9-E50E24DCCA9E"
TX_CHAR_UUID_STR = "6D630003-B5A3-F393-E0A9-E50E24DCCA9E"
DEFAULT_BLE_PIN = 123456
MAX_LINE = 32768


def _b64e(data):
    return binascii.b2a_base64(bytes(data)).decode().strip()


def _json_response(request_id, status, ctype, payload):
    doc = {
        "id": request_id,
        "status": int(status),
        "ctype": ctype,
        "body_b64": _b64e(payload),
    }
    return json.dumps(doc).encode()


class BleManagerService:
    """Serves ManagerService requests over the manager BLE GATT service."""

    def __init__(self, manager, transport=None, name="mcmpy-manager", bt_module=None):
        self.manager = manager
        self.transport = transport
        self.name = name
        self._bt_module = bt_module
        self._stopped = False
        self._requests = 0

    def _make_transport(self):
        try:
            passkey = int(self.manager.config().ble_pin.get() or 0) or DEFAULT_BLE_PIN
        except Exception:
            passkey = DEFAULT_BLE_PIN
        secrets_path = (
            _config._CONFIG_ROOT.rstrip("/") + "/manager/ble_secrets.json"
        )
        transport = BleByteTransport(
            name=self.name,
            passkey=passkey,
            secrets_path=secrets_path,
            service_uuid=SERVICE_UUID_STR,
            rx_uuid=RX_CHAR_UUID_STR,
            tx_uuid=TX_CHAR_UUID_STR,
            framing=False,
            secure=True,
            bt_module=self._bt_module,
        )
        transport.max_rx_buffer = MAX_LINE
        return transport

    def handle_line(self, line):
        """Process one request line and return one JSON response line."""
        if isinstance(line, bytes):
            try:
                line = line.decode()
            except Exception:
                return _json_response(None, 400, "application/json", b'{"error":"request is not valid UTF-8"}')
        line = (line or "").strip()
        if not line:
            return None
        request_id = None
        try:
            req = json.loads(line)
            if not isinstance(req, dict):
                raise ValueError("request must be a JSON object")
            request_id = req.get("id")
            method = req.get("method", "GET")
            path = req.get("path", "")
            headers = req.get("headers") or {}
            if not isinstance(headers, dict):
                headers = {}
            lowered = {}
            for key, value in headers.items():
                lowered[str(key).lower()] = str(value)
            if req.get("password") is not None and "x-mcmpy-password" not in lowered:
                lowered["x-mcmpy-password"] = str(req.get("password"))
            body = b""
            if "body" in req and req.get("body") is not None:
                body_doc = req.get("body")
                body = json.dumps(body_doc).encode()
            self._requests += 1
            status, ctype, payload = self.manager.dispatch(method, path, body, lowered)
            return _json_response(request_id, status, ctype, payload)
        except ValueError as exc:
            return _json_response(request_id, 400, "application/json", json.dumps({"error": str(exc)}).encode())
        except Exception as exc:
            return _json_response(request_id, 500, "application/json", json.dumps({"error": "internal error: %s" % (exc,)}).encode())

    async def _serve_connection(self):
        while not self._stopped and self.transport.is_connected():
            try:
                line = await self.transport.read_line()
            except Exception:
                line = None
            if line is None:
                break
            response = self.handle_line(line)
            if response:
                try:
                    await self.transport.write(response + b"\n")
                except Exception:
                    break
            if self.manager.pending_reboot:
                await _sleep_ms(500)
                self.manager.reboot_now()
                self._stopped = True
                break

    async def run(self):
        if self.transport is None:
            self.transport = self._make_transport()
        self._stopped = False
        self.transport.start()
        while not self._stopped:
            if not self.transport.is_connected():
                if not self.transport.is_advertising():
                    try:
                        self.transport.reset()
                    except Exception:
                        pass
                await _sleep_ms(20)
                continue
            await self._serve_connection()
            if self._stopped:
                break
            await _sleep_ms(20)

    def stop(self):
        self._stopped = True
        if self.transport is not None:
            try:
                self.transport.close()
            except Exception:
                pass
