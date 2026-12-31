import os
import shutil
import struct
import sys
import tempfile
import unittest

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.join(ROOT, "sdk"))

import mcmpy as mesh
from mcmpy import _config as config_mod
from mcmpy import filtering as flt
from mcmpy import telemetry as lpp
from mcmpy._model import Packet, encode_path_len
from mcmpy._runtime import Runtime  # noqa: E402
from mcmpy._telemetry import (
    LPP_BUDGET_RESPONSE,
    TelemetryOutcome,
)
from mcmpy.messaging import (
    REQ_TYPE_GET_TELEMETRY_DATA,
    REQ_TYPE_SUBSCRIBE,
    REQ_TYPE_UNSUBSCRIBE,
)
from mcmpy.meshcore_companion import (
    CMD_GET_BATT_AND_STORAGE,
    CMD_SEND_TELEMETRY_REQ,
    PUSH_CODE_TELEMETRY_RESPONSE,
    RESP_CODE_BATT_AND_STORAGE,
    RESP_CODE_ERR,
    RESP_CODE_SENT,
    ERR_CODE_UNSUPPORTED_CMD,
    MeshCoreCompanionSession,
    SessionACL,
)
from tests.virtual_mesh import VirtualMesh  # noqa: E402

LIB = os.environ.get("MCMPY_LIB", os.path.join(ROOT, "build", "libmcmpy.so"))


class TelemetryCodecTests(unittest.TestCase):
    def test_roundtrip_all_fixed_size_types(self):
        cases = [
            (mesh.LPP_DIGITAL_INPUT, True, 1),
            (mesh.LPP_DIGITAL_OUTPUT, False, 0),
            (mesh.LPP_ANALOG_INPUT, -1.25, -1.25),
            (mesh.LPP_ANALOG_OUTPUT, 2.5, 2.5),
            (mesh.LPP_GENERIC_SENSOR, 1234567890, 1234567890),
            (mesh.LPP_LUMINOSITY, 1200, 1200),
            (mesh.LPP_PRESENCE, 1, 1),
            (mesh.LPP_TEMPERATURE, -12.5, -12.5),
            (mesh.LPP_RELATIVE_HUMIDITY, 55.0, 55.0),
            (mesh.LPP_ACCELEROMETER, (9.81, -0.2, 0.1), (9.81, -0.2, 0.1)),
            (mesh.LPP_BAROMETRIC_PRESSURE, 1013.2, 1013.2),
            (mesh.LPP_VOLTAGE, 4.1, 4.1),
            (mesh.LPP_CURRENT, 0.25, 0.25),
            (mesh.LPP_FREQUENCY, 433000000, 433000000),
            (mesh.LPP_PERCENTAGE, 75, 75),
            (mesh.LPP_ALTITUDE, -12, -12),
            (mesh.LPP_CONCENTRATION, 400, 400),
            (mesh.LPP_POWER, 1500, 1500),
            (mesh.LPP_DISTANCE, 12.345, 12.345),
            (mesh.LPP_ENERGY, 1.234, 1.234),
            (mesh.LPP_DIRECTION, 270, 270),
            (mesh.LPP_UNIXTIME, 1700000000, 1700000000),
            (mesh.LPP_GYROMETER, (1.25, -2.5, 3.0), (1.25, -2.5, 3.0)),
            (mesh.LPP_COLOUR, (1, 2, 255), (1, 2, 255)),
            (mesh.LPP_GPS, (40.7128, -74.006, 10.5), (40.7128, -74.006, 10.5)),
            (mesh.LPP_SWITCH, True, 1),
        ]
        data = bytearray()
        for i, (kind, value, _expected) in enumerate(cases):
            channel = i + 2
            data.extend(lpp.encode(channel, kind, value))
        sensors = lpp.decode(data)
        self.assertEqual(len(sensors), len(cases))
        for i, (kind, _value, expected) in enumerate(cases):
            item = sensors[i]
            self.assertEqual(item["channel"], i + 2)
            self.assertEqual(item["type"], kind)
            if isinstance(expected, tuple):
                self.assertEqual(len(item["value"]), len(expected))
                for got, want in zip(item["value"], expected):
                    self.assertAlmostEqual(got, want, places=2)
            elif isinstance(expected, float):
                self.assertAlmostEqual(item["value"], expected, places=2)
            else:
                self.assertEqual(item["value"], expected)

    def test_encode_only_accepts_upstream_type_bytes(self):
        self.assertEqual(
            lpp.encode(1, mesh.LPP_VOLTAGE, 3.3),
            bytes((1, mesh.LPP_VOLTAGE, 1, 74)),
        )
        self.assertEqual(
            lpp.encode(2, mesh.LPP_TEMPERATURE, 20.0),
            bytes((2, mesh.LPP_TEMPERATURE, 0, 200)),
        )
        self.assertEqual(
            lpp.encode(3, mesh.LPP_GPS, 1.0, 2.0, 3.0),
            lpp.encode(3, mesh.LPP_GPS, (1.0, 2.0, 3.0)),
        )
        self.assertFalse(hasattr(lpp, "NAME_TO_TYPE"))
        self.assertFalse(hasattr(lpp, "encode_voltage"))
        with self.assertRaises(ValueError):
            lpp.encode(1, "voltage", 3.3)
        with self.assertRaises(ValueError):
            lpp.encode(1, 0x7F, 1)
        with self.assertRaises(ValueError):
            lpp.encode(1, mesh.LPP_POLYLINE, b"\x00" * 8)
        with self.assertRaises(ValueError):
            lpp.decode(bytes((1, mesh.LPP_POLYLINE, 8, 1, 2, 3, 4, 5, 6, 7, 8)))

    def test_out_of_range_values_raise_range_error(self):
        self.assertTrue(issubclass(lpp.LPPRangeError, ValueError))
        bad = [
            (mesh.LPP_VOLTAGE, -0.01),
            (mesh.LPP_VOLTAGE, 655.36),
            (mesh.LPP_TEMPERATURE, 3276.8),
            (mesh.LPP_TEMPERATURE, -3276.9),
            (mesh.LPP_RELATIVE_HUMIDITY, 128.0),
            (mesh.LPP_PERCENTAGE, 256),
            (mesh.LPP_GENERIC_SENSOR, -1),
            (mesh.LPP_ACCELEROMETER, (40.0, 0, 0)),
            (mesh.LPP_GPS, (900.0, 0, 0)),
        ]
        for kind, value in bad:
            with self.assertRaises(lpp.LPPRangeError):
                lpp.encode(2, kind, value)

    def test_accelerometer_negative_encoding(self):
        encoded = lpp.encode(5, mesh.LPP_ACCELEROMETER, (0.1, -0.2, 9.81))
        self.assertEqual(
            encoded,
            bytes((5, mesh.LPP_ACCELEROMETER))
            + bytes((0x00, 0x64, 0xFF, 0x38, 0x26, 0x52)),
        )
        x, y, z = lpp.decode(encoded)[0]["value"]
        self.assertAlmostEqual(x, 0.1, places=3)
        self.assertAlmostEqual(y, -0.2, places=3)
        self.assertAlmostEqual(z, 9.81, places=3)

    def test_malformed_payloads_and_zero_padding(self):
        with self.assertRaises(ValueError):
            lpp.decode(b"\x01")
        with self.assertRaises(ValueError):
            lpp.decode(bytes((1, mesh.LPP_VOLTAGE, 0x01)))
        with self.assertRaises(ValueError):
            lpp.decode(bytes((1, 0x7F, 0, 0)))
        with self.assertRaises(ValueError):
            lpp.decode(bytes((1, mesh.LPP_TEMPERATURE)))
        self.assertEqual(lpp.decode(b""), [])
        encoded = lpp.encode(1, mesh.LPP_VOLTAGE, 4.1)
        self.assertEqual(len(lpp.decode(encoded + b"\x00" * 8)), 1)
        with self.assertRaises(ValueError):
            lpp.parse_entries(bytes((2, mesh.LPP_TEMPERATURE, 0)))
        with self.assertRaises(ValueError):
            lpp.parse_entries(bytes((0, mesh.LPP_TEMPERATURE, 0, 0)))


class TelemetryRegistrationTests(unittest.TestCase):
    def setUp(self):
        mesh.reset()
        mesh.battery.set_voltage_mv(None)
        mesh.clock.set_unix(1700000000)
        mesh.clock._set_now_ms(0)
        self._old_config_root = config_mod._CONFIG_ROOT
        self.tmp = tempfile.mkdtemp(prefix="mcmpy-telemetry-")
        config_mod._CONFIG_ROOT = self.tmp

    def tearDown(self):
        mesh.reset()
        mesh.battery.set_voltage_mv(None)
        mesh.clock._set_now_ms(None)
        config_mod._CONFIG_ROOT = self._old_config_root
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_registration_auto_channels_and_duplicates(self):
        node = mesh.Companion("telem-reg", lib_path=LIB)

        @node.telemetry(kind=mesh.LPP_TEMPERATURE, permission=mesh.TELEM_PERM_ENVIRONMENT)
        def temp():
            return 21.5

        self.assertIsInstance(temp, object)
        self.assertEqual(temp.channel, 2)
        humidity = node.add_telemetry(
            lambda: 50.0,
            kind=mesh.LPP_RELATIVE_HUMIDITY,
            permission=mesh.TELEM_PERM_ENVIRONMENT,
        )
        self.assertEqual(humidity.channel, 3)
        explicit = node.add_telemetry(
            lambda: 4.0,
            channel=5,
            kind=mesh.LPP_VOLTAGE,
            permission=mesh.TELEM_PERM_BASE,
        )
        self.assertEqual(explicit.channel, 5)
        same_channel = node.add_telemetry(
            lambda: 1000,
            channel=5,
            kind=mesh.LPP_LUMINOSITY,
            permission=mesh.TELEM_PERM_BASE,
        )
        self.assertEqual(same_channel.channel, 5)
        with self.assertRaises(ValueError):
            node.add_telemetry(
                lambda: 1.0,
                channel=2,
                kind=mesh.LPP_TEMPERATURE,
                permission=mesh.TELEM_PERM_BASE,
            )
        with self.assertRaises(ValueError):
            node.add_telemetry(
                lambda: 1.0, channel=1, kind=mesh.LPP_VOLTAGE,
                permission=mesh.TELEM_PERM_BASE,
            )
        with self.assertRaises(ValueError):
            node.add_telemetry(
                lambda: 1.0, channel=4, kind=mesh.LPP_TEMPERATURE,
            )
        with self.assertRaises(ValueError):
            node.add_telemetry(
                lambda: 1.0, channel=4, kind=mesh.LPP_TEMPERATURE,
                permission=0x08,
            )
        with self.assertRaises(ValueError):
            node.add_telemetry(
                lambda: 1.0, channel=4, kind=mesh.LPP_TEMPERATURE,
                permission=0,
            )
        with self.assertRaises(ValueError):
            node.add_telemetry(
                lambda: 1.0, channel=4, kind=mesh.LPP_POLYLINE,
                permission=mesh.TELEM_PERM_BASE,
            )
        self.assertTrue(node.remove_telemetry(temp))
        self.assertFalse(node.remove_telemetry(temp))
        self.assertEqual(
            node.add_telemetry(
                lambda: 22.0,
                kind=mesh.LPP_TEMPERATURE,
                permission=mesh.TELEM_PERM_ENVIRONMENT,
            ).channel,
            2,
        )
        self.assertTrue(node.remove_telemetry(humidity))
        self.assertTrue(node.remove_telemetry(channel=5, kind=mesh.LPP_VOLTAGE))
        self.assertFalse(node.remove_telemetry(channel=1, kind=mesh.LPP_VOLTAGE))
        self.assertFalse(explicit.active)
        self.assertTrue(same_channel.active)

    def test_registry_bound_and_raw_api(self):
        node = mesh.Companion("telem-cap", lib_path=LIB)
        self.assertTrue(hasattr(node, "raw_telemetry"))
        self.assertTrue(hasattr(node, "add_raw_telemetry"))

        @node.raw_telemetry(permission=mesh.TELEM_PERM_BASE)
        def raw():
            return lpp.encode(7, mesh.LPP_SWITCH, 1)

        self.assertTrue(raw.raw)
        self.assertIsNone(raw.channel)
        self.assertTrue(node.remove_telemetry(raw.callback))
        for i in range(32):
            node.add_telemetry(
                lambda: 1,
                kind=mesh.LPP_PRESENCE,
                permission=mesh.TELEM_PERM_BASE,
            )
        with self.assertRaises(ValueError):
            node.add_telemetry(
                lambda: 1,
                kind=mesh.LPP_PRESENCE,
                permission=mesh.TELEM_PERM_BASE,
            )

    def test_shared_api_on_repeater_and_companion(self):
        rpt = mesh.Repeater("telem-rpt", lib_path=LIB)
        cmp = mesh.Companion("telem-cmp", lib_path=LIB)
        for node in (rpt, cmp):
            handle = node.add_telemetry(
                lambda: 20.0,
                channel=2,
                kind=mesh.LPP_TEMPERATURE,
                permission=mesh.TELEM_PERM_ENVIRONMENT,
            )
            self.assertEqual(handle.channel, 2)
            self.assertTrue(node.remove_telemetry(handle))
            raw = node.add_raw_telemetry(
                lambda: lpp.encode(2, mesh.LPP_SWITCH, 0),
                permission=mesh.TELEM_PERM_ENVIRONMENT,
            )
            self.assertTrue(node.remove_telemetry(raw))


class TelemetryPayloadTests(unittest.TestCase):
    def setUp(self):
        mesh.reset()
        mesh.battery.set_voltage_mv(None)
        mesh.clock.set_unix(1700000000)
        mesh.clock._set_now_ms(0)
        self.rt = Runtime(name="telemetry-payload", lib_path=LIB)

    def tearDown(self):
        mesh.reset()
        mesh.battery.set_voltage_mv(None)

    def test_battery_refresh_and_builtin_first(self):
        mesh.battery.set_voltage_mv(3900)
        self.rt.battery_mv = 4100
        payload = self.rt.telemetry.build_payload(0)
        self.assertEqual(payload[:4], bytes((1, mesh.LPP_VOLTAGE, 0x01, 0x86)))
        self.assertEqual(self.rt.battery_mv, 3900)
        self.assertAlmostEqual(lpp.decode(payload)[0]["value"], 3.9, places=2)

    def test_permissions_filter_before_callbacks(self):
        calls = []
        self.rt.telemetry.add_typed(
            lambda: (calls.append("base") or 21.5),
            channel=2, kind=mesh.LPP_TEMPERATURE,
            permission=mesh.TELEM_PERM_BASE,
        )
        self.rt.telemetry.add_typed(
            lambda: (calls.append("loc") or (47.6, -122.3, 10.0)),
            channel=3, kind=mesh.LPP_GPS,
            permission=mesh.TELEM_PERM_LOCATION,
        )
        self.rt.telemetry.add_typed(
            lambda: (calls.append("env") or 55.0),
            channel=4, kind=mesh.LPP_RELATIVE_HUMIDITY,
            permission=mesh.TELEM_PERM_ENVIRONMENT,
        )
        self.rt.telemetry.add_typed(
            lambda: (calls.append("both") or 1.0),
            channel=5, kind=mesh.LPP_PRESENCE,
            permission=mesh.TELEM_PERM_BASE | mesh.TELEM_PERM_LOCATION,
        )
        payload = self.rt.telemetry.build_payload(mesh.TELEM_PERM_BASE)
        types = [item["type"] for item in lpp.decode(payload)]
        self.assertEqual(types, [mesh.LPP_VOLTAGE, mesh.LPP_TEMPERATURE])
        self.assertEqual(calls, ["base"])
        calls.clear()
        payload = self.rt.telemetry.build_payload(mesh.TELEM_PERM_ENVIRONMENT)
        types = [item["type"] for item in lpp.decode(payload)]
        self.assertEqual(types, [mesh.LPP_VOLTAGE, mesh.LPP_RELATIVE_HUMIDITY])
        self.assertEqual(calls, ["env"])
        calls.clear()
        payload = self.rt.telemetry.build_payload(
            mesh.TELEM_PERM_BASE | mesh.TELEM_PERM_LOCATION | mesh.TELEM_PERM_ENVIRONMENT
        )
        self.assertEqual(len(lpp.decode(payload)), 5)
        self.assertEqual(calls, ["base", "loc", "env", "both"])

    def test_errors_none_range_and_raw(self):
        def boom():
            raise RuntimeError("sensor offline")

        self.rt.telemetry.add_typed(
            boom, channel=2, kind=mesh.LPP_TEMPERATURE,
            permission=mesh.TELEM_PERM_BASE,
        )
        self.rt.telemetry.add_typed(
            lambda: 999999.0, channel=3, kind=mesh.LPP_TEMPERATURE,
            permission=mesh.TELEM_PERM_BASE,
        )
        self.rt.telemetry.add_typed(
            lambda: None, channel=4, kind=mesh.LPP_PRESENCE,
            permission=mesh.TELEM_PERM_BASE,
        )
        self.rt.telemetry.add_raw(
            lambda: lpp.encode(7, mesh.LPP_SWITCH, 1),
            channel=8, permission=mesh.TELEM_PERM_BASE,
        )
        self.rt.telemetry.add_raw(
            lambda: lpp.encode(1, mesh.LPP_VOLTAGE, 9.9),
            channel=9, permission=mesh.TELEM_PERM_BASE,
        )
        payload = self.rt.telemetry.build_payload(mesh.TELEM_PERM_BASE)
        decoded = lpp.decode(payload)
        self.assertEqual(
            [(item["channel"], item["type"]) for item in decoded],
            [(1, mesh.LPP_VOLTAGE), (7, mesh.LPP_SWITCH)],
        )
        errors = [e for e in self.rt.errors() if e[0] == "telemetry"]
        self.assertGreaterEqual(len(errors), 3)
        self.assertTrue(any("sensor offline" in e[1] for e in errors))
        self.assertTrue(any("raw telemetry cannot override channel 1" in e[1] for e in errors))

    def test_budget_skips_and_continues(self):
        calls = []
        self.rt.telemetry.add_typed(
            lambda: (calls.append(2) or 20.0),
            channel=2, kind=mesh.LPP_TEMPERATURE,
            permission=mesh.TELEM_PERM_BASE,
        )
        self.rt.telemetry.add_typed(
            lambda: (calls.append(3) or (1.0, 2.0, 3.0)),
            channel=3, kind=mesh.LPP_GPS,
            permission=mesh.TELEM_PERM_BASE,
        )
        self.rt.telemetry.add_typed(
            lambda: (calls.append(4) or 30.0),
            channel=4, kind=mesh.LPP_TEMPERATURE,
            permission=mesh.TELEM_PERM_BASE,
        )
        payload = self.rt.telemetry.build_payload(mesh.TELEM_PERM_BASE, budget=12)
        self.assertEqual(len(payload), 12)
        decoded = lpp.decode(payload)
        self.assertEqual([item["channel"] for item in decoded], [1, 2, 4])
        self.assertEqual(calls, [2, 4])
        self.assertEqual(
            self.rt.telemetry.response_budget(mesh.ROUTE_DIRECT), LPP_BUDGET_RESPONSE
        )
        self.assertEqual(
            self.rt.telemetry.response_budget(mesh.ROUTE_FLOOD, 8), 162
        )

    def test_companion_request_permission_modes(self):
        contact_pub = b"\x22" * 32
        self.rt.add_contact(contact_pub, "peer", 1, 0, last_seen=100)
        self.rt.telemetry_modes = 0
        self.rt.telemetry.add_typed(
            lambda: 20.0, channel=2, kind=mesh.LPP_TEMPERATURE,
            permission=mesh.TELEM_PERM_BASE,
        )
        self.rt.telemetry.add_typed(
            lambda: (1.0, 2.0, 3.0), channel=3, kind=mesh.LPP_GPS,
            permission=mesh.TELEM_PERM_LOCATION,
        )
        self.rt.telemetry.add_typed(
            lambda: 55.0, channel=4, kind=mesh.LPP_RELATIVE_HUMIDITY,
            permission=mesh.TELEM_PERM_ENVIRONMENT,
        )
        req = bytes((REQ_TYPE_GET_TELEMETRY_DATA, 0))
        contact = self.rt.contact_find(contact_pub)
        self.assertIsNone(
            self.rt.messaging._builtin_request_reply(req, contact=contact, tag=7)
        )
        # Base allow-all, location allow-flags, environment deny.
        self.rt.telemetry_modes = (
            (mesh.TELEM_MODE_ALLOW_ALL << 0)
            | (mesh.TELEM_MODE_ALLOW_FLAGS << 2)
            | (mesh.TELEM_MODE_DENY << 4)
        )
        reply = self.rt.messaging._builtin_request_reply(req, contact=contact, tag=7)
        self.assertEqual(struct.unpack_from("<I", reply, 0)[0], 7)
        types = [item["type"] for item in lpp.decode(reply[4:])]
        self.assertEqual(types, [mesh.LPP_VOLTAGE, mesh.LPP_TEMPERATURE])
        self.rt.remove_contact(contact_pub)
        self.rt.add_contact(contact_pub, "peer", 1, 0x04, last_seen=100)
        contact = self.rt.contact_find(contact_pub)
        reply = self.rt.messaging._builtin_request_reply(req, contact=contact, tag=8)
        types = [item["type"] for item in lpp.decode(reply[4:])]
        self.assertEqual(
            types,
            [mesh.LPP_VOLTAGE, mesh.LPP_TEMPERATURE, mesh.LPP_GPS],
        )
        # All categories allowed, inverse mask excludes location.
        self.rt.telemetry_modes = 0b101010
        masked = bytes((REQ_TYPE_GET_TELEMETRY_DATA, mesh.TELEM_PERM_LOCATION))
        reply = self.rt.messaging._builtin_request_reply(masked, contact=contact, tag=9)
        types = [item["type"] for item in lpp.decode(reply[4:])]
        self.assertEqual(
            types,
            [mesh.LPP_VOLTAGE, mesh.LPP_TEMPERATURE, mesh.LPP_RELATIVE_HUMIDITY],
        )
        # Inverse mask excluding base suppresses the reply entirely.
        masked = bytes((REQ_TYPE_GET_TELEMETRY_DATA, mesh.TELEM_PERM_BASE))
        self.assertIsNone(
            self.rt.messaging._builtin_request_reply(masked, contact=contact, tag=10)
        )

    def test_node_facts_share_battery_refresh(self):
        mesh.battery.set_voltage_mv(3777)
        self.rt.battery_mv = 4200
        facts = flt.Facts()
        self.rt._add_node_facts(facts)
        self.assertEqual(facts.get(flt.Field.NODE_BATTERY_MV), 3777)
        self.assertEqual(self.rt.battery_mv, 3777)


class RepeaterTelemetryTests(unittest.TestCase):
    def setUp(self):
        mesh.reset()
        mesh.battery.set_voltage_mv(None)
        mesh.clock.set_unix(1700000000)
        mesh.clock._set_now_ms(0)
        self._old_config_root = config_mod._CONFIG_ROOT
        self.tmp = tempfile.mkdtemp(prefix="mcmpy-repeater-telemetry-")
        config_mod._CONFIG_ROOT = self.tmp
        self.rpt = mesh.Repeater("rpt-telem", lib_path=LIB)
        self.rpt.admin_password("secret")
        self.rpt.add_region("#oma")
        self.calls = {"base": 0, "loc": 0, "env": 0}
        self.rpt.runtime.telemetry.add_typed(
            lambda: (self.calls.__setitem__("base", self.calls["base"] + 1) or 20.0),
            channel=2, kind=mesh.LPP_TEMPERATURE,
            permission=mesh.TELEM_PERM_BASE,
        )
        self.rpt.runtime.telemetry.add_typed(
            lambda: (self.calls.__setitem__("loc", self.calls["loc"] + 1) or (1.0, 2.0, 3.0)),
            channel=3, kind=mesh.LPP_GPS,
            permission=mesh.TELEM_PERM_LOCATION,
        )
        self.rpt.runtime.telemetry.add_typed(
            lambda: (self.calls.__setitem__("env", self.calls["env"] + 1) or 55.0),
            channel=4, kind=mesh.LPP_RELATIVE_HUMIDITY,
            permission=mesh.TELEM_PERM_ENVIRONMENT,
        )

    def tearDown(self):
        mesh.reset()
        mesh.battery.set_voltage_mv(None)
        mesh.clock._set_now_ms(None)
        config_mod._CONFIG_ROOT = self._old_config_root
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _client(self, pubkey, permissions):
        client = self.rpt.server._new_client(pubkey, permissions, 0)
        self.rpt.server.clients[pubkey] = client
        if self.rpt.runtime.contact_find(pubkey) is None:
            self.rpt.runtime.add_contact(pubkey, "cli", 1, 0)
        return pubkey

    def test_get_telemetry_permissions_and_guest(self):
        mesh.battery.set_voltage_mv(4100)
        pub = self._client(b"\x22" * 32, mesh.PERM_ACL_ADMIN)
        self.rpt.runtime.battery_mv = 3500
        req = {
            "peer": pub,
            "data": bytes((REQ_TYPE_GET_TELEMETRY_DATA, 0)),
            "tag": 10,
        }
        reply = self.rpt.server.handle_request(req)
        self.assertEqual(struct.unpack_from("<I", reply, 0)[0], 10)
        types = [item["type"] for item in lpp.decode(reply[4:])]
        self.assertEqual(
            types,
            [
                mesh.LPP_VOLTAGE,
                mesh.LPP_TEMPERATURE,
                mesh.LPP_GPS,
                mesh.LPP_RELATIVE_HUMIDITY,
            ],
        )
        self.assertEqual(self.rpt.runtime.battery_mv, 4100)
        self.assertEqual(self.calls, {"base": 1, "loc": 1, "env": 1})
        # Inverse mask keeps location and environment, excludes base sensors.
        req = {
            "peer": pub,
            "data": bytes((REQ_TYPE_GET_TELEMETRY_DATA, mesh.TELEM_PERM_BASE)),
            "tag": 11,
        }
        reply = self.rpt.server.handle_request(req)
        types = [item["type"] for item in lpp.decode(reply[4:])]
        self.assertEqual(
            types,
            [mesh.LPP_VOLTAGE, mesh.LPP_GPS, mesh.LPP_RELATIVE_HUMIDITY],
        )
        # Guest gets only the built-in battery voltage.
        guest = self._client(b"\x33" * 32, mesh.PERM_ACL_GUEST)
        req = {
            "peer": guest,
            "data": bytes((REQ_TYPE_GET_TELEMETRY_DATA, 0)),
            "tag": 12,
        }
        reply = self.rpt.server.handle_request(req)
        types = [item["type"] for item in lpp.decode(reply[4:])]
        self.assertEqual(types, [mesh.LPP_VOLTAGE])

    def test_subscribe_validation_and_unsubscribe(self):
        self.rpt.runtime.start(0)
        pub = self._client(b"\x44" * 32, mesh.PERM_ACL_READ_ONLY)
        md = lpp.encode(2, mesh.LPP_TEMPERATURE, 0.1)
        tag = 0x11223344

        def subscribe_req(push_tag, timeout, reserved, data, declared=None):
            body = struct.pack(
                "<IHBB", push_tag, timeout, reserved,
                len(data) if declared is None else declared,
            ) + bytes(data)
            return bytes((REQ_TYPE_SUBSCRIBE,)) + body

        reply = self.rpt.server.handle_request({
            "peer": pub, "data": subscribe_req(tag, 7200, 0, md), "tag": 1,
        })
        self.assertEqual(struct.unpack_from("<I", reply, 0)[0], 1)
        self.assertEqual(struct.unpack_from("<H", reply, 4)[0], 3600)
        self.assertEqual(reply[8:], b"#oma")
        sub = self.rpt.runtime.telemetry.subscriptions[pub]
        self.assertEqual(sub.push_tag, tag)
        self.assertEqual(sub.scope_name, "#oma")
        self.assertEqual(
            sub.scope_key,
            self.rpt.runtime.default_scope_key,
        )
        timer = self.rpt.runtime.telemetry._sampler_timer
        self.assertIsNotNone(timer)
        self.assertEqual(len(self.rpt.runtime._internal_timers), 1)
        self.assertFalse(self.rpt.runtime.remove_timer(self.rpt.runtime.telemetry._sample_tick))
        self.assertIsNotNone(self.rpt.runtime.telemetry._sampler_timer)

        for i, (bad_data, declared) in enumerate((
            (b"\x02\x67", None),
            (b"\x00" * 15, None),
            (b"\x00\x67\x00\x00", None),
        )):
            bad_tag = 2 + i
            reply = self.rpt.server.handle_request({
                "peer": pub,
                "data": subscribe_req(tag, 10, 0, bad_data, declared=declared),
                "tag": bad_tag,
            })
            self.assertEqual(
                reply, struct.pack("<I", bad_tag) + b"\x00" * 4
            )
        self.assertIn(pub, self.rpt.runtime.telemetry.subscriptions)
        self.assertEqual(
            self.rpt.runtime.telemetry.subscriptions[pub].min_deltas, md
        )
        # Firmware-sized records, declared-length zero padding and unknown
        # types are accepted by the subscription parser.
        for i, (edge_data, declared) in enumerate((
            (b"\x02\x67\x00", None),
            (b"\x02\x67\x00\x00", 5),
            (b"\x02\x67\x00\x00", 3),
            (b"\x02\x7f\x00\x00", None),
        )):
            edge_tag = 9 + i
            reply = self.rpt.server.handle_request({
                "peer": pub,
                "data": subscribe_req(tag, 10, 0, edge_data, declared=declared),
                "tag": edge_tag,
            })
            self.assertEqual(reply[4:8], struct.pack("<H", 10) + b"\x00\x00")
        # Restore the canonical subscription before unsubscribe checks.
        reply = self.rpt.server.handle_request({
            "peer": pub, "data": subscribe_req(tag, 10, 0, md), "tag": 19,
        })
        self.assertEqual(reply[8:], b"#oma")
        self.assertEqual(
            self.rpt.runtime.telemetry.subscriptions[pub].min_deltas, md
        )
        # Guests cannot subscribe.
        guest = self._client(b"\x55" * 32, mesh.PERM_ACL_GUEST)
        self.assertIsNone(self.rpt.server.handle_request({
            "peer": guest, "data": subscribe_req(tag, 60, 0, md), "tag": 3,
        }))
        self.assertNotIn(guest, self.rpt.runtime.telemetry.subscriptions)
        # Unsubscribe clears state and stops the internal sampler timer.
        reply = self.rpt.server.handle_request({
            "peer": pub, "data": bytes((REQ_TYPE_UNSUBSCRIBE,)), "tag": 20,
        })
        self.assertEqual(struct.unpack_from("<I", reply, 0)[0], 20)
        self.assertEqual(reply[4:12], b"\x00" * 8)
        self.assertEqual(len(reply), 14)
        self.assertNotIn(pub, self.rpt.runtime.telemetry.subscriptions)
        self.assertIsNone(self.rpt.runtime.telemetry._sampler_timer)
        self.assertEqual(self.rpt.runtime._internal_timers, {})
        self.assertIsNone(self.rpt.server.handle_request({
            "peer": guest, "data": bytes((REQ_TYPE_UNSUBSCRIBE,)), "tag": 5,
        }))

    def test_subscription_firmware_widths_and_scope_required(self):
        self.rpt.runtime.start(0)
        pub = self._client(b"\x67" * 32, mesh.PERM_ACL_READ_ONLY)
        delivered = []

        def capture(identity, push_tag, timestamp, payload, scope_key):
            delivered.append((identity, push_tag, timestamp, payload, scope_key))
            return True

        # Relative humidity subscription threshold is encoded at firmware's
        # 2-byte width (20 -> 2.0 %) while telemetry carries 1-byte humidity.
        md = bytes((6, mesh.LPP_RELATIVE_HUMIDITY, 0x00, 0x14))
        body = struct.pack("<IHBB", 0x22334455, 600, 0, len(md)) + md
        outcome = self.rpt.runtime.telemetry.handle_request(
            bytes((REQ_TYPE_SUBSCRIBE,)) + body,
            tag=22,
            repeater=True,
            identity=pub,
            permissions=mesh.PERM_ACL_READ_ONLY,
            scope=("#oma", self.rpt.runtime.default_scope_key),
            deliver=capture,
        )
        self.assertTrue(outcome.is_reply and outcome.payload[8:] == b"#oma")
        # No telemetry has humidity on channel1 yet; zero baseline is not a change.
        self.rpt.runtime.step(60000)
        self.assertEqual(delivered, [])
        self.rpt.runtime.telemetry.add_typed(
            lambda: 50.0, channel=6, kind=mesh.LPP_RELATIVE_HUMIDITY,
            permission=mesh.TELEM_PERM_ENVIRONMENT,
        )
        self.rpt.runtime.step(120000)
        self.assertEqual(len(delivered), 1)  # 50.0 > 2.0 against zero baseline
        self.rpt.runtime.step(180000)
        self.assertEqual(len(delivered), 1)
        # No concrete region scope rejects SUBSCRIBE instead of subscribing
        # and pushing unscoped.
        self.rpt.remove_region("#oma")
        pub2 = self._client(b"\x68" * 32, mesh.PERM_ACL_READ_ONLY)
        body = struct.pack("<IHBB", 1, 60, 0, len(md)) + md
        reply = self.rpt.server.handle_request({
            "peer": pub2,
            "data": bytes((REQ_TYPE_SUBSCRIBE,)) + body,
            "tag": 23,
        })
        self.assertEqual(reply[4:8], b"\x00" * 4)
        self.assertNotIn(pub2, self.rpt.runtime.telemetry.subscriptions)

    def test_subscription_sampling_deltas_and_expiry(self):
        mesh.battery.set_voltage_mv(4000)
        self.rpt.runtime.start(0)
        temp = [22.5]
        self.rpt.runtime.telemetry.add_typed(
            lambda: temp[0], channel=5, kind=mesh.LPP_TEMPERATURE,
            permission=mesh.TELEM_PERM_ENVIRONMENT,
        )
        pub = self._client(b"\x66" * 32, mesh.PERM_ACL_READ_ONLY)
        delivered = []

        def capture(identity, push_tag, timestamp, payload, scope_key):
            delivered.append((identity, push_tag, timestamp, payload, scope_key))
            return True

        md = lpp.encode(5, mesh.LPP_TEMPERATURE, 0.5)
        body = struct.pack("<IHBB", 0x55667788, 600, 0, len(md)) + md
        outcome = self.rpt.runtime.telemetry.handle_request(
            bytes((REQ_TYPE_SUBSCRIBE,)) + body,
            tag=20,
            repeater=True,
            identity=pub,
            permissions=mesh.PERM_ACL_READ_ONLY,
            scope=("#oma", self.rpt.runtime.default_scope_key),
            deliver=capture,
        )
        self.assertIsInstance(outcome, TelemetryOutcome)
        self.assertTrue(outcome.handled)
        self.assertTrue(outcome.is_reply)
        self.rpt.runtime.step(60000)
        self.assertEqual(len(delivered), 1)
        identity, push_tag, timestamp, payload, scope_key = delivered[0]
        self.assertEqual(identity, pub)
        self.assertEqual(push_tag, 0x55667788)
        self.assertEqual(scope_key, self.rpt.runtime.default_scope_key)
        self.assertNotEqual(timestamp, 0)
        values = {item["channel"]: item["value"] for item in lpp.decode(payload)}
        self.assertEqual(values[1], 4.0)
        self.assertEqual(values[5], 22.5)
        self.rpt.runtime.step(120000)
        self.assertEqual(len(delivered), 1)
        temp[0] = 22.8
        self.rpt.runtime.step(180000)
        self.assertEqual(len(delivered), 1)
        temp[0] = 23.3
        self.rpt.runtime.step(240000)
        self.assertEqual(len(delivered), 2)
        # Expiry clears subscription state and cancels the internal timer.
        mesh.clock.adjust(601)
        self.rpt.runtime.step(300000)
        self.assertEqual(len(delivered), 2)
        self.assertEqual(self.rpt.runtime.telemetry.subscriptions, {})
        self.assertIsNone(self.rpt.runtime.telemetry._sampler_timer)
        self.assertEqual(self.rpt.runtime._internal_timers, {})

    def test_subscription_first_sample_zero_and_snapshot(self):
        self.rpt.runtime.start(0)
        temp = [0.0]
        humidity = [50.0]
        self.rpt.runtime.telemetry.add_typed(
            lambda: temp[0], channel=5, kind=mesh.LPP_TEMPERATURE,
            permission=mesh.TELEM_PERM_ENVIRONMENT,
        )
        self.rpt.runtime.telemetry.add_typed(
            lambda: humidity[0], channel=6, kind=mesh.LPP_RELATIVE_HUMIDITY,
            permission=mesh.TELEM_PERM_ENVIRONMENT,
        )
        pub = self._client(b"\x77" * 32, mesh.PERM_ACL_ADMIN)
        delivered = []
        md = lpp.merge(
            lpp.encode(5, mesh.LPP_TEMPERATURE, 0.5),
            lpp.encode(6, mesh.LPP_RELATIVE_HUMIDITY, 60.0),
        )
        body = struct.pack("<IHBB", 0x12345678, 3600, 0, len(md)) + md
        self.rpt.runtime.telemetry.handle_request(
            bytes((REQ_TYPE_SUBSCRIBE,)) + body,
            tag=21,
            repeater=True,
            identity=pub,
            permissions=mesh.PERM_ACL_ADMIN,
            scope=None,
            deliver=lambda *args: delivered.append(args),
        )
        # First sample compares against zero; 0.0 is not larger than 0.5.
        self.rpt.runtime.step(60000)
        self.assertEqual(delivered, [])
        # A later change triggers a push and snapshots all monitored entries.
        temp[0] = 0.6
        humidity[0] = 50.9
        self.rpt.runtime.step(120000)
        self.assertEqual(len(delivered), 1)
        # Humidity changed by less than its minimum; next sample is unchanged.
        temp[0] = 0.6
        humidity[0] = 50.9
        self.rpt.runtime.step(180000)
        self.assertEqual(len(delivered), 1)
        # A later small humidity change is below the snapshotted threshold.
        humidity[0] = 51.1
        self.rpt.runtime.step(240000)
        self.assertEqual(len(delivered), 1)
        temp[0] = 1.2
        self.rpt.runtime.step(300000)
        self.assertEqual(len(delivered), 2)

    def test_two_subscribers_share_one_timer(self):
        self.rpt.runtime.start(0)
        deliv = []
        md = lpp.encode(2, mesh.LPP_TEMPERATURE, 0.1)
        body = struct.pack("<IHBB", 1, 3600, 0, len(md)) + md
        for i, pub in enumerate((b"\x88" * 32, b"\x99" * 32)):
            self._client(pub, mesh.PERM_ACL_ADMIN)
            self.rpt.runtime.telemetry.handle_request(
                bytes((REQ_TYPE_SUBSCRIBE,)) + body,
                tag=30 + i,
                repeater=True,
                identity=pub,
                permissions=mesh.PERM_ACL_ADMIN,
                scope=None,
                deliver=lambda *args: deliv.append(args),
            )
        self.assertEqual(len(self.rpt.runtime._internal_timers), 1)
        self.assertTrue(
            self.rpt.runtime.telemetry.clear_subscriber(b"\x88" * 32)
        )
        self.assertIsNotNone(self.rpt.runtime.telemetry._sampler_timer)
        self.assertEqual(len(self.rpt.runtime.telemetry.subscriptions), 1)
        self.assertTrue(
            self.rpt.runtime.telemetry.clear_subscriber(b"\x99" * 32)
        )
        self.assertIsNone(self.rpt.runtime.telemetry._sampler_timer)
        self.assertEqual(self.rpt.runtime._internal_timers, {})
        # Removing the ACL client also clears any subscription state.
        pub = b"\xAA" * 32
        self._client(pub, mesh.PERM_ACL_ADMIN)
        self.rpt.runtime.telemetry.handle_request(
            bytes((REQ_TYPE_SUBSCRIBE,)) + body,
            tag=32,
            repeater=True,
            identity=pub,
            permissions=mesh.PERM_ACL_ADMIN,
            scope=None,
            deliver=lambda *args: None,
        )
        self.assertTrue(self.rpt.server.remove_acl_client(pub))
        self.assertEqual(self.rpt.runtime.telemetry.subscriptions, {})
        self.assertIsNone(self.rpt.runtime.telemetry._sampler_timer)

    def test_request_scope_and_push_delivery_routes(self):
        key = b"\x11" * 16
        self.rpt.runtime._regions["#ridge"] = key
        self.rpt.runtime.default_scope_name = "#ridge"
        self.rpt.runtime.default_scope_key = key
        payload = b"\x00"
        code = self.rpt.runtime._transport_code(key, mesh.PAYLOAD_REQ, payload)
        header = (mesh.ROUTE_TRANSPORT_FLOOD & 0x03) | ((mesh.PAYLOAD_REQ & 0x0F) << 2)
        raw = (
            bytes((header,))
            + struct.pack("<HH", code, 0)
            + bytes((encode_path_len(1, 0),))
            + payload
        )
        self.assertEqual(
            self.rpt.server._telemetry_scope({"raw": raw}),
            ("#ridge", key),
        )
        self.assertEqual(
            self.rpt.server._telemetry_scope({}),
            ("#ridge", key),
        )
        pub = self._client(b"\xBB" * 32, mesh.PERM_ACL_ADMIN)
        frames = []
        self.rpt.runtime.set_tx_hook(lambda frame, airtime: frames.append(frame))
        lpp_payload = lpp.encode(2, mesh.LPP_TEMPERATURE, 22.0)
        self.assertTrue(
            self.rpt.runtime.messaging._send_response_push(
                pub, 0x01020304, 1000, lpp_payload, scope_key=b""
            )
        )
        self.rpt.runtime.step(10)
        pkt = Packet(frames.pop(0))
        self.assertEqual(pkt.route, mesh.ROUTE_FLOOD)
        self.assertTrue(
            self.rpt.runtime.messaging._send_response_push(
                pub, 0x01020304, 1001, lpp_payload, scope_key=key
            )
        )
        self.rpt.runtime.step(20)
        pkt = Packet(frames.pop(0))
        self.assertEqual(pkt.route, mesh.ROUTE_TRANSPORT_FLOOD)
        self.assertEqual(
            struct.unpack_from("<H", pkt.transport, 0)[0],
            self.rpt.runtime._transport_code(key, pkt.payload_type, pkt.payload),
        )
        self.rpt.runtime.set_contact_meta(pub, out_path=b"\x22", out_path_len=1)
        self.assertTrue(
            self.rpt.runtime.messaging._send_response_push(
                pub, 0x01020304, 1002, lpp_payload, scope_key=key
            )
        )
        self.rpt.runtime.step(30)
        pkt = Packet(frames.pop(0))
        self.assertEqual(pkt.route, mesh.ROUTE_DIRECT)
        self.assertEqual(pkt.path, b"\x22")
        # Decrypt and verify push tag, timestamp and full LPP.
        contact = self.rpt.runtime.contact_find(pub)
        secret = self.rpt.runtime.backend.shared_secret(contact.pubkey)
        dec = self.rpt.runtime.backend.mac_then_decrypt(secret, pkt.payload[2:])
        self.assertEqual(struct.unpack_from("<II", dec, 0), (0x01020304, 1002))
        self.assertEqual(lpp.decode(dec[8:])[0]["channel"], 2)


class CompanionTelemetryTests(unittest.TestCase):
    def setUp(self):
        mesh.reset()
        mesh.battery.set_voltage_mv(None)
        mesh.clock.set_unix(1700000000)
        mesh.clock._set_now_ms(0)
        self.rt = Runtime(name="companion-telemetry", lib_path=LIB)

    def tearDown(self):
        mesh.reset()
        mesh.battery.set_voltage_mv(None)

    def test_self_telemetry_grants_all_categories_after_acl(self):
        mesh.battery.set_voltage_mv(4100)
        self.rt.battery_mv = 3000
        self.rt.telemetry_modes = 0  # deny ordinary requests
        self.rt.telemetry.add_typed(
            lambda: 21.5, channel=2, kind=mesh.LPP_TEMPERATURE,
            permission=mesh.TELEM_PERM_BASE,
        )
        self.rt.telemetry.add_typed(
            lambda: (47.6, -122.3, 10.0), channel=3, kind=mesh.LPP_GPS,
            permission=mesh.TELEM_PERM_LOCATION,
        )
        self.rt.telemetry.add_typed(
            lambda: 55.0, channel=4, kind=mesh.LPP_RELATIVE_HUMIDITY,
            permission=mesh.TELEM_PERM_ENVIRONMENT,
        )
        session = MeshCoreCompanionSession(self.rt, None, admin=True)
        frame = session.handle_payload(
            bytes((CMD_SEND_TELEMETRY_REQ,)) + b"\x00\x00\x00"
        )[0]
        self.assertEqual(frame[0], PUSH_CODE_TELEMETRY_RESPONSE)
        self.assertEqual(frame[1], 0)
        self.assertEqual(frame[2:8], self.rt.pubkey[:6])
        decoded = lpp.decode(frame[8:])
        self.assertEqual(decoded[0]["type"], mesh.LPP_VOLTAGE)
        self.assertEqual(decoded[0]["value"], 4.1)
        self.assertEqual(len(decoded), 4)
        self.assertEqual(self.rt.battery_mv, 4100)
        denied = MeshCoreCompanionSession(
            self.rt,
            None,
            acl=SessionACL(admin=False, allow_writes=False),
        )
        f = denied.handle_payload(
            bytes((CMD_SEND_TELEMETRY_REQ,)) + b"\x00\x00\x00"
        )[0]
        self.assertEqual(f[0], RESP_CODE_ERR)
        self.assertEqual(f[1], ERR_CODE_UNSUPPORTED_CMD)

    def test_self_telemetry_respects_frame_budget(self):
        self.rt.telemetry.add_raw(
            lambda: lpp.encode(2, mesh.LPP_GPS, 1.0, 2.0, 3.0),
            permission=mesh.TELEM_PERM_BASE,
        )
        for i in range(20):
            self.rt.telemetry.add_typed(
                lambda i=i: (1.0 + i / 1000.0, 2.0, 3.0),
                channel=3 + i,
                kind=mesh.LPP_GPS,
                permission=mesh.TELEM_PERM_ENVIRONMENT,
            )
        session = MeshCoreCompanionSession(self.rt, None, admin=True)
        frame = session.handle_payload(
            bytes((CMD_SEND_TELEMETRY_REQ,)) + b"\x00\x00\x00"
        )[0]
        self.assertLessEqual(len(frame), 176)
        decoded = lpp.decode(frame[8:])
        self.assertEqual(decoded[0]["type"], mesh.LPP_VOLTAGE)
        self.assertGreater(len(decoded), 1)
        self.assertLess(len(decoded), 21)

    def test_get_batt_refreshes_battery_service(self):
        mesh.battery.set_voltage_mv(3950)
        self.rt.battery_mv = 4200
        session = MeshCoreCompanionSession(self.rt, None, admin=True)
        frame = session.handle_payload(bytes((CMD_GET_BATT_AND_STORAGE,)))[0]
        self.assertEqual(frame[0], RESP_CODE_BATT_AND_STORAGE)
        self.assertEqual(struct.unpack_from("<H", frame, 1)[0], 3950)
        self.assertEqual(self.rt.battery_mv, 3950)

    def test_remote_telemetry_request_includes_registered_sensors(self):
        sim = VirtualMesh()
        a = sim.add_node("alice", lib_path=LIB)
        b = sim.add_node("bob", lib_path=LIB)
        a.add_contact(b.pubkey, "bob", 1, 0)
        b.add_contact(a.pubkey, "alice", 1, 0)
        mesh.battery.set_voltage_mv(4000)
        b.battery_mv = 4000
        b.telemetry_modes = 0b101010
        b.telemetry.add_typed(
            lambda: 22.5, channel=2, kind=mesh.LPP_TEMPERATURE,
            permission=mesh.TELEM_PERM_ENVIRONMENT,
        )
        b.telemetry.add_typed(
            lambda: 48.0, channel=3, kind=mesh.LPP_RELATIVE_HUMIDITY,
            permission=mesh.TELEM_PERM_ENVIRONMENT,
        )
        session = MeshCoreCompanionSession(a, None, admin=True)
        f = session.handle_payload(
            bytes((CMD_SEND_TELEMETRY_REQ,)) + b"\x00\x00\x00" + b.pubkey
        )[0]
        self.assertEqual(f[0], RESP_CODE_SENT)
        tag = struct.unpack_from("<I", f, 2)[0]
        fut = a.messaging._pending_requests[tag]
        sim.run_for(1500, step_ms=10)
        self.assertTrue(fut.done)
        sensors = lpp.decode(fut.result)
        by_type = {s["type"]: s["value"] for s in sensors}
        self.assertAlmostEqual(by_type[mesh.LPP_VOLTAGE], 4.0, places=2)
        self.assertAlmostEqual(by_type[mesh.LPP_TEMPERATURE], 22.5, places=1)
        self.assertAlmostEqual(by_type[mesh.LPP_RELATIVE_HUMIDITY], 48.0, places=1)


if __name__ == "__main__":
    unittest.main()