import os
import struct
import sys
import unittest

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.join(ROOT, "sdk"))

import mcmpy as mesh
from mcmpy._runtime import Runtime  # noqa: E402
from mcmpy import telemetry as lpp  # noqa: E402
from tests.virtual_mesh import VirtualMesh  # noqa: E402
from mcmpy.meshcore_companion import (  # noqa: E402
    CMD_SEND_TELEMETRY_REQ,
    RESP_CODE_SENT,
    MeshCoreCompanionSession,
)

LIB = os.environ.get("MCMPY_LIB", os.path.join(ROOT, "build", "libmcmpy.so"))


class TelemetryCodecTests(unittest.TestCase):
    def test_roundtrip_sensors(self):
        data = lpp.merge(
            lpp.encode_voltage(1, 4.1),
            lpp.encode_temperature(2, 21.5),
            lpp.encode_humidity(3, 55.0),
            lpp.encode_percentage(4, 75),
            lpp.encode_altitude(5, -12),
            lpp.encode_analog(6, -1.25),
            lpp.encode_digital(7, True),
            lpp.encode_presence(8, 0),
            lpp.encode_illuminance(9, 1200),
            lpp.encode_barometer(10, 1013.2),
            lpp.encode_current(11, 0.25),
            lpp.encode_gps(12, 40.7128, -74.006, 10.5),
            lpp.encode_accelerometer(13, 0.1, -0.2, 9.81),
        )
        sensors = lpp.decode(data)
        by_name = {s["name"]: s for s in sensors}
        self.assertEqual(len(sensors), 13)
        self.assertAlmostEqual(by_name["voltage"]["value"], 4.1, places=2)
        self.assertAlmostEqual(by_name["temperature"]["value"], 21.5, places=1)
        self.assertAlmostEqual(by_name["humidity"]["value"], 55.0, places=1)
        self.assertEqual(by_name["percentage"]["value"], 75)
        self.assertEqual(by_name["altitude"]["value"], -12)
        self.assertAlmostEqual(by_name["analog_input"]["value"], -1.25, places=2)
        self.assertEqual(by_name["digital_input"]["value"], 1)
        self.assertEqual(by_name["presence"]["value"], 0)
        self.assertEqual(by_name["illuminance"]["value"], 1200)
        self.assertAlmostEqual(by_name["barometer"]["value"], 1013.2, places=1)
        self.assertAlmostEqual(by_name["current"]["value"], 0.25, places=3)
        lat, lon, alt = by_name["gps"]["value"]
        self.assertAlmostEqual(lat, 40.7128, places=4)
        self.assertAlmostEqual(lon, -74.006, places=4)
        self.assertAlmostEqual(alt, 10.5, places=2)
        x, y, z = by_name["accelerometer"]["value"]
        self.assertAlmostEqual(x, 0.1, places=3)
        self.assertAlmostEqual(y, -0.2, places=3)
        self.assertAlmostEqual(z, 9.81, places=3)
        self.assertEqual(by_name["temperature"]["channel"], 2)

    def test_encode_by_name_and_type(self):
        self.assertEqual(lpp.encode(1, "voltage", 3.3), lpp.encode_voltage(1, 3.3))
        self.assertEqual(lpp.encode(2, 0x67, 20.0), lpp.encode_temperature(2, 20.0))
        self.assertEqual(lpp.encode(3, 0x88, 1.0, 2.0, 3.0), lpp.encode_gps(3, 1.0, 2.0, 3.0))
        with self.assertRaises(ValueError):
            lpp.encode(1, 0x7F, 1)

    def test_malformed_payloads(self):
        with self.assertRaises(ValueError):
            lpp.decode(b"\x01")
        with self.assertRaises(ValueError):
            lpp.decode(bytes((1, 0x74, 0x01)))  # truncated voltage
        with self.assertRaises(ValueError):
            lpp.decode(bytes((1, 0x7F, 0, 0)))  # unknown type
        with self.assertRaises(ValueError):
            lpp.decode(bytes((1, 0x67)))  # missing value
        self.assertEqual(lpp.decode(b""), [])

    def test_telemetry_request_includes_extra_lpp(self):
        sim = VirtualMesh()
        a = sim.add_node("alice", lib_path=LIB)
        b = sim.add_node("bob", lib_path=LIB)
        a.start(0)
        b.start(0)
        a.add_contact(b.pubkey, "bob", 1, 0)
        b.add_contact(a.pubkey, "alice", 1, 0)
        b.battery_mv = 4000
        b.telemetry_modes = 0b101010  # allow all: base, location, environment
        b.telemetry_lpp = lpp.encode_temperature(2, 22.5) + lpp.encode_humidity(3, 48.0)
        session = MeshCoreCompanionSession(a, None, admin=True)
        f = session.handle_payload(bytes((CMD_SEND_TELEMETRY_REQ,)) + b"\x00\x00\x00" + b.pubkey)[0]
        self.assertEqual(f[0], RESP_CODE_SENT)
        tag = struct.unpack_from("<I", f, 2)[0]
        fut = a.messaging._pending_requests[tag]
        sim.run_for(1500, step_ms=10)
        self.assertTrue(fut.done)
        sensors = lpp.decode(fut.result)
        by_name = {s["name"]: s for s in sensors}
        self.assertAlmostEqual(by_name["voltage"]["value"], 4.0, places=2)
        self.assertAlmostEqual(by_name["temperature"]["value"], 22.5, places=1)
        self.assertAlmostEqual(by_name["humidity"]["value"], 48.0, places=1)


if __name__ == "__main__":
    unittest.main()
