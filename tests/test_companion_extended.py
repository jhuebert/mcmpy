import asyncio
import os
import struct
import sys
import unittest

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.join(ROOT, "sdk"))

import mcmpy as mesh
from mcmpy._runtime import Runtime  # noqa: E402
from tests.virtual_mesh import VirtualMesh  # noqa: E402
from mcmpy.meshcore_companion import (  # noqa: E402
    CMD_APP_START,
    CMD_DEVICE_QUERY,
    CMD_GET_ADVERT_PATH,
    CMD_GET_AUTOADD_CONFIG,
    CMD_HAS_CONNECTION,
    CMD_LOGOUT,
    CMD_GET_DEFAULT_FLOOD_SCOPE,
    CMD_GET_TUNING_PARAMS,
    CMD_SEND_ANON_REQ,
    CMD_SEND_CONTROL_DATA,
    CMD_SEND_LOGIN,
    CMD_SEND_PATH_DISCOVERY_REQ,
    CMD_SEND_STATUS_REQ,
    CMD_SEND_TELEMETRY_REQ,
    CMD_SET_AUTOADD_CONFIG,
    CMD_SET_DEFAULT_FLOOD_SCOPE,
    CMD_SET_DEVICE_PIN,
    CMD_SET_FLOOD_SCOPE,
    CMD_SET_OTHER_PARAMS,
    CMD_SET_PATH_HASH_MODE,
    CMD_SET_TUNING_PARAMS,
    ERR_CODE_ILLEGAL_ARG,
    ERR_CODE_NOT_FOUND,
    PUSH_CODE_BINARY_RESPONSE,
    PUSH_CODE_CONTROL_DATA,
    PUSH_CODE_LOGIN_FAIL,
    PUSH_CODE_LOGIN_SUCCESS,
    PUSH_CODE_PATH_DISCOVERY_RESPONSE,
    PUSH_CODE_STATUS_RESPONSE,
    PUSH_CODE_TELEMETRY_RESPONSE,
    RESP_CODE_ADVERT_PATH,
    RESP_CODE_AUTOADD_CONFIG,
    RESP_CODE_DEFAULT_FLOOD_SCOPE,
    RESP_CODE_DEVICE_INFO,
    RESP_CODE_ERR,
    RESP_CODE_SELF_INFO,
    RESP_CODE_SENT,
    RESP_CODE_TUNING_PARAMS,
    MeshCoreCompanionSession,
    MemoryByteTransport,
)

from _helpers import frame, read_frame

LIB = os.environ.get("MCMPY_LIB", os.path.join(ROOT, "build", "libmcmpy.so"))


async def read_non_log_frame(transport):
    for _ in range(20):
        f = await read_frame(transport)
        if f and f[0] not in (0x88, 0x81):
            return f
    raise AssertionError("only log/path frames")


def setup_pair():
    sim = VirtualMesh()
    a = sim.add_node("alice", lib_path=LIB)
    b = sim.add_node("bob", lib_path=LIB)
    a.start(0)
    b.start(0)
    a.add_contact(b.pubkey, "bob", 1, 0)
    b.add_contact(a.pubkey, "alice", 1, 0)
    return sim, a, b


class ExtendedCompanionTests(unittest.IsolatedAsyncioTestCase):
    def test_anon_request_without_contact(self):
        sim = VirtualMesh()
        a = sim.add_node("anon-a", lib_path=LIB)
        b = sim.add_node("anon-b", lib_path=LIB)
        a.start(0)
        b.start(0)
        self.assertIsNone(a.contact_find(b.pubkey))
        res = a.messaging.send_anon_request(b.pubkey, bytes((7,)), timeout_ms=3000)
        self.assertIsNotNone(res)
        self.assertTrue(res.is_flood)
        fut = a.messaging._pending_requests[res.tag]
        sim.run_for(2000, step_ms=10)
        self.assertTrue(fut.done)
        self.assertTrue(fut.result.startswith(b"mcmpy "), fut.result)
        # Anonymous request also works when the peer is not a contact.
        self.assertIsNone(b.contact_find(a.pubkey))

    def test_plain_companion_ignores_anon_discovery_types(self):
        sim = VirtualMesh()
        a = sim.add_node("anon-discovery-a", lib_path=LIB)
        b = sim.add_node("anon-discovery-b", lib_path=LIB)
        a.start(0)
        b.start(0)
        for payload in (b"\x01\x00", b"\x02\x00", b"\x03\x00"):
            res = a.messaging.send_anon_request(b.pubkey, payload, timeout_ms=1000)
            self.assertIsNotNone(res)
            fut = a.messaging._pending_requests[res.tag]
            sim.run_for(800, step_ms=10)
            self.assertFalse(fut.done, payload)
            a.messaging._pending_requests.pop(res.tag, None)

    def test_suppress_requests_ignores_anonymous_requests(self):
        sim = VirtualMesh()
        a = sim.add_node("suppress-a", lib_path=LIB)
        b = sim.add_node("suppress-b", lib_path=LIB)
        a.start(0)
        b.start(0)
        b.suppress_requests = True
        res = a.messaging.send_anon_request(b.pubkey, bytes((7,)), timeout_ms=500)
        self.assertIsNotNone(res)
        fut = a.messaging._pending_requests[res.tag]
        sim.run_for(500, step_ms=10)
        self.assertFalse(fut.done)
        # Direct messages are also ignored when the headless opt-out is active.
        sim2, na, nb = setup_pair()
        nb.suppress_requests = True
        res = na.messaging.send_contact_text(nb.pubkey, "hello dm", timestamp=1)
        self.assertTrue(res.success)
        sim2.run_for(800, step_ms=10)
        self.assertIsNone(nb.next_message())
        self.assertEqual(na.messaging.acks_received, 0)

    def test_status_telemetry_and_path_discovery(self):
        sim, a, b = setup_pair()
        b.battery_mv = 4100
        b.telemetry_modes = 0b101010  # allow all: base, location, environment
        session = MeshCoreCompanionSession(a, None, admin=True)
        # Status request
        f = session.handle_payload(bytes((CMD_SEND_STATUS_REQ,)) + b.pubkey)[0]
        self.assertEqual(f[0], RESP_CODE_SENT)
        self.assertEqual(f[1], 1)
        tag = struct.unpack_from("<I", f, 2)[0]
        fut = a.messaging._pending_requests[tag]
        self.assertEqual(fut.kind, "status")
        sim.run_for(1500, step_ms=10)
        self.assertTrue(fut.done)
        self.assertGreaterEqual(len(fut.result), 56)
        self.assertEqual(struct.unpack_from("<H", fut.result, 0)[0], 4100)

        # Telemetry request: reserved(3) + pubkey
        f = session.handle_payload(bytes((CMD_SEND_TELEMETRY_REQ,)) + b"\x00\x00\x00" + b.pubkey)[0]
        self.assertEqual(f[0], RESP_CODE_SENT)
        tag = struct.unpack_from("<I", f, 2)[0]
        fut = a.messaging._pending_requests[tag]
        self.assertEqual(fut.kind, "telemetry")
        sim.run_for(1500, step_ms=10)
        self.assertTrue(fut.done)
        self.assertTrue(fut.result.startswith(bytes((1, 0x74)) + struct.pack(">H", 410)), fut.result)

        # Path discovery request: subtype(0) + pubkey
        f = session.handle_payload(bytes((CMD_SEND_PATH_DISCOVERY_REQ, 0)) + b.pubkey)[0]
        self.assertEqual(f[0], RESP_CODE_SENT)
        self.assertEqual(f[1], 1)  # forced flood
        tag = struct.unpack_from("<I", f, 2)[0]
        fut = a.messaging._pending_requests[tag]
        self.assertEqual(fut.kind, "path_discovery")
        sim.run_for(1500, step_ms=10)
        self.assertTrue(fut.done)
        self.assertTrue(fut.result.startswith(b"\x01\x74"))

        # Unknown contact / bad args
        f = session.handle_payload(bytes((CMD_SEND_STATUS_REQ,)) + b"\x99" * 32)[0]
        self.assertEqual((f[0], f[1]), (RESP_CODE_ERR, ERR_CODE_NOT_FOUND))
        f = session.handle_payload(bytes((CMD_SEND_PATH_DISCOVERY_REQ, 1)) + b.pubkey)[0]
        self.assertEqual((f[0], f[1]), (RESP_CODE_ERR, 1))

    def test_config_commands_and_self_info(self):
        sim, a, b = setup_pair()
        session = MeshCoreCompanionSession(a, None, admin=True)
        self.assertEqual(session.handle_payload(bytes((CMD_SET_AUTOADD_CONFIG, 0x1F))), [b"\x00"])
        f = session.handle_payload(bytes((CMD_GET_AUTOADD_CONFIG,)))[0]
        self.assertEqual(f, bytes((RESP_CODE_AUTOADD_CONFIG, 0x1F, 0)))
        self.assertEqual(
            session.handle_payload(bytes((CMD_SET_PATH_HASH_MODE, 0, 2))), [b"\x00"]
        )
        self.assertEqual(session.handle_payload(bytes((CMD_SET_PATH_HASH_MODE, 1, 0)))[0][1], 1)
        self.assertEqual(
            session.handle_payload(bytes((CMD_SET_OTHER_PARAMS, 1, 0b10101, 1, 1))), [b"\x00"]
        )
        f = session.handle_payload(bytes((CMD_DEVICE_QUERY, 3)))[0]
        self.assertEqual(f[0], RESP_CODE_DEVICE_INFO)
        self.assertEqual(f[81], 2)  # path hash mode
        f = session.handle_payload(bytes((CMD_APP_START, 3)) + b"\x00" * 6)[0]
        self.assertEqual(f[0], RESP_CODE_SELF_INFO)
        # multi_acks, loc policy, telemetry packed (env=1, loc=1, base=1), manual_add
        self.assertEqual(f[44], 1)
        self.assertEqual(f[45], 1)
        self.assertEqual(f[46], (1 << 4) | (1 << 2) | 1)
        self.assertEqual(f[47], 1)

    def test_pin_tuning_advert_path_and_flood_scope(self):
        sim, a, b = setup_pair()
        session = MeshCoreCompanionSession(a, None, admin=True)
        # Device PIN is reflected in DEVICE_INFO.
        self.assertEqual(session.handle_payload(bytes((CMD_SET_DEVICE_PIN,)) + struct.pack("<I", 123456)), [b"\x00"])
        f = session.handle_payload(bytes((CMD_DEVICE_QUERY, 3)))[0]
        self.assertEqual(struct.unpack_from("<I", f, 4)[0], 123456)
        # Tuning params roundtrip.
        self.assertEqual(session.handle_payload(bytes((CMD_SET_TUNING_PARAMS,)) + struct.pack("<II", 1000, 500)), [b"\x00"])
        f = session.handle_payload(bytes((CMD_GET_TUNING_PARAMS,)))[0]
        self.assertEqual(f[0], RESP_CODE_TUNING_PARAMS)
        self.assertEqual(struct.unpack_from("<II", f, 1), (1000, 500))
        # GET_ADVERT_PATH only returns paths from received adverts (matches
        # MeshCore's RAM advert_paths cache), not contact out_path metadata.
        a.set_contact_meta(b.pubkey, out_path=b"\x11\x22", out_path_len=0x02)
        a.set_contact_meta(b.pubkey, last_advert=555)
        f = session.handle_payload(bytes((CMD_GET_ADVERT_PATH, 0)) + b.pubkey)[0]
        self.assertEqual((f[0], f[1]), (RESP_CODE_ERR, ERR_CODE_NOT_FOUND))
        appdata = b.messaging.encode_advert_data(1, "bob", 0, 0, has_location=False)
        body = b.pubkey + struct.pack("<I", 556) + appdata
        payload = b.pubkey + struct.pack("<I", 556) + b.backend.sign(body) + appdata
        raw = mesh.build_packet(mesh.Route.FLOOD, mesh.PacketType.ADVERT, payload, b"\x11\x22", 1)
        sim.inject("alice", raw)
        f = session.handle_payload(bytes((CMD_GET_ADVERT_PATH, 0)) + b.pubkey)[0]
        self.assertEqual(f[0], RESP_CODE_ADVERT_PATH)
        self.assertEqual(f[5], 0x02)
        self.assertEqual(f[6:8], b"\x11\x22")
        f = session.handle_payload(bytes((CMD_GET_ADVERT_PATH, 0)) + b"\x99" * 32)[0]
        self.assertEqual((f[0], f[1]), (RESP_CODE_ERR, ERR_CODE_NOT_FOUND))
        # Flood scope + default flood scope.
        self.assertEqual(session.handle_payload(bytes((CMD_SET_FLOOD_SCOPE, 0)) + bytes(range(16))), [b"\x00"])
        self.assertEqual(a.flood_scope_key, bytes(range(16)))
        self.assertEqual(session.handle_payload(bytes((CMD_SET_FLOOD_SCOPE, 0))), [b"\x00"])
        self.assertEqual(a.flood_scope_key, b"\x00" * 16)
        f = session.handle_payload(bytes((CMD_GET_DEFAULT_FLOOD_SCOPE,)))[0]
        self.assertEqual(f, bytes((RESP_CODE_DEFAULT_FLOOD_SCOPE,)))
        payload = b"home".ljust(31, b"\x00") + bytes(range(16))
        self.assertEqual(session.handle_payload(bytes((CMD_SET_DEFAULT_FLOOD_SCOPE,)) + payload), [b"\x00"])
        f = session.handle_payload(bytes((CMD_GET_DEFAULT_FLOOD_SCOPE,)))[0]
        self.assertEqual(f[0], RESP_CODE_DEFAULT_FLOOD_SCOPE)
        self.assertEqual(f[1:32].rstrip(b"\x00"), b"home")
        self.assertEqual(f[32:48], bytes(range(16)))
        self.assertEqual(session.handle_payload(bytes((CMD_SET_DEFAULT_FLOOD_SCOPE,))), [b"\x00"])
        self.assertEqual(session.handle_payload(bytes((CMD_GET_DEFAULT_FLOOD_SCOPE,))), [bytes((RESP_CODE_DEFAULT_FLOOD_SCOPE,))])
        bad = b"".ljust(31, b"\x00") + bytes(16)
        f = session.handle_payload(bytes((CMD_SET_DEFAULT_FLOOD_SCOPE,)) + bad)[0]
        self.assertEqual((f[0], f[1]), (RESP_CODE_ERR, ERR_CODE_ILLEGAL_ARG))

    def test_control_data_send_and_receive(self):
        sim, a, b = setup_pair()
        session = MeshCoreCompanionSession(a, None, admin=True)
        f = session.handle_payload(bytes((CMD_SEND_CONTROL_DATA, 0x80, 1, 2, 3)))[0]
        self.assertEqual(f, b"\x00")
        events = []
        b.messaging.add_listener(lambda kind, obj: events.append((kind, obj)))
        sim.run_for(1000, step_ms=10)
        controls = [obj for kind, obj in events if kind == "control"]
        self.assertEqual(len(controls), 1)
        self.assertEqual(controls[0]["data"], bytes((0x80, 1, 2, 3)))
        # Invalid control data (no high bit).
        f = session.handle_payload(bytes((CMD_SEND_CONTROL_DATA, 0x01, 2)))[0]
        self.assertEqual((f[0], f[1]), (RESP_CODE_ERR, 1))

    def test_login_command_and_push_frames(self):
        sim, a, b = setup_pair()
        session = MeshCoreCompanionSession(a, None, admin=True)
        f = session.handle_payload(bytes((CMD_SEND_LOGIN,)) + b.pubkey + b"password")[0]
        self.assertEqual(f[0], RESP_CODE_SENT)
        tag = struct.unpack_from("<I", f, 2)[0]
        self.assertEqual(tag, struct.unpack("<I", b.pubkey[:4])[0])
        fut = a.messaging._pending_logins[b.pubkey]["fut"]
        self.assertEqual(fut.kind, "login")
        sim.run_for(1000, step_ms=10)
        # Bob receives the anonymous login payload as a request event.
        # (Built-in login server replies are application-level; test push frames directly.)
        session._on_message_event(
            "response", {"kind": "login", "peer": b.pubkey, "tag": 123, "data": b"OK"}
        )
        f = session._outbox.pop(0)
        self.assertEqual(f[0], PUSH_CODE_LOGIN_SUCCESS)
        self.assertEqual(f[1], 0)
        self.assertEqual(f[2:8], b.pubkey[:6])
        self.assertEqual(len(f), 8)
        session._on_message_event(
            "response", {"kind": "login", "peer": b.pubkey, "tag": 124, "data": b"NO"}
        )
        f = session._outbox.pop(0)
        self.assertEqual(f[0], PUSH_CODE_LOGIN_FAIL)
        self.assertEqual(f[2:8], b.pubkey[:6])
        # MeshCore room login response: RESP_SERVER_LOGIN_OK, keepalive,
        # admin/guest flag, ACL permissions, random blob, firmware level.
        session._on_message_event(
            "response",
            {"kind": "login", "peer": b.pubkey, "tag": 555,
             "data": bytes((0, 0, 1, 3, 1, 2, 3, 4, 1))},
        )
        f = session._outbox.pop(0)
        self.assertEqual(f[0], PUSH_CODE_LOGIN_SUCCESS)
        self.assertEqual(f[1], 1)  # admin/guest flag
        self.assertEqual(f[2:8], b.pubkey[:6])
        self.assertEqual(struct.unpack_from("<I", f, 8)[0], 555)
        self.assertEqual(f[12], 3)  # ACL permissions
        self.assertEqual(f[13], 1)  # firmware level
        # keepalive=0 -> no active connection; logout works with pubkey
        self.assertEqual(session.handle_payload(bytes((CMD_HAS_CONNECTION,)) + b.pubkey)[0][1], ERR_CODE_NOT_FOUND)
        self.assertEqual(session.handle_payload(bytes((CMD_LOGOUT,)) + b.pubkey), [b"\x00"])

    async def test_extended_pushes_over_memory_transport(self):
        sim, a, b = setup_pair()
        b.battery_mv = 4100
        b.telemetry_modes = 0b101010  # allow all: base, location, environment
        server_t, client_t = MemoryByteTransport.pair()
        session = MeshCoreCompanionSession(a, server_t, admin=True)
        task = asyncio.create_task(session.run())
        try:
            await client_t.write(frame(bytes((CMD_APP_START, 3)) + b"\x00" * 6))
            self.assertEqual((await read_frame(client_t))[0], RESP_CODE_SELF_INFO)

            # Status request -> SENT then STATUS_RESPONSE push.
            await client_t.write(frame(bytes((CMD_SEND_STATUS_REQ,)) + b.pubkey))
            f = await read_frame(client_t)
            self.assertEqual(f[0], RESP_CODE_SENT)
            tag = struct.unpack_from("<I", f, 2)[0]
            sim.run_for(1500, step_ms=10)
            push = await read_non_log_frame(client_t)
            self.assertEqual(push[0], PUSH_CODE_STATUS_RESPONSE)
            self.assertEqual(push[2:8], b.pubkey[:6])
            self.assertEqual(struct.unpack_from("<H", push, 8)[0], 4100)

            # Telemetry request -> TELEMETRY_RESPONSE push.
            await client_t.write(
                frame(bytes((CMD_SEND_TELEMETRY_REQ,)) + b"\x00\x00\x00" + b.pubkey)
            )
            f = await read_frame(client_t)
            self.assertEqual(f[0], RESP_CODE_SENT)
            sim.run_for(1500, step_ms=10)
            push = await read_non_log_frame(client_t)
            self.assertEqual(push[0], PUSH_CODE_TELEMETRY_RESPONSE)
            self.assertEqual(push[2:8], b.pubkey[:6])
            self.assertTrue(push[8:].startswith(bytes((1, 0x74)) + struct.pack(">H", 410)), push)

            # Path discovery -> PATH_DISCOVERY_RESPONSE push.
            await client_t.write(
                frame(bytes((CMD_SEND_PATH_DISCOVERY_REQ, 0)) + b.pubkey)
            )
            f = await read_frame(client_t)
            self.assertEqual(f[0], RESP_CODE_SENT)
            sim.run_for(1500, step_ms=10)
            push = await read_non_log_frame(client_t)
            self.assertEqual(push[0], PUSH_CODE_PATH_DISCOVERY_RESPONSE)
            self.assertEqual(push[2:8], b.pubkey[:6])

            # Control data from bob -> CONTROL_DATA push on alice's session.
            b.send(bytes((0x80, 9, 8, 7)), route=2, payload_type=mesh.PacketType.CONTROL)
            sim.run_for(1000, step_ms=10)
            push = await read_non_log_frame(client_t)
            self.assertEqual(push[0], PUSH_CODE_CONTROL_DATA)
            self.assertEqual(push[4:], bytes((0x80, 9, 8, 7)))

            # Anonymous request -> BINARY_RESPONSE push.
            await client_t.write(
                frame(bytes((CMD_SEND_ANON_REQ,)) + b.pubkey + bytes((7,)))
            )
            f = await read_frame(client_t)
            self.assertEqual(f[0], RESP_CODE_SENT)
            sim.run_for(1500, step_ms=10)
            push = await read_non_log_frame(client_t)
            self.assertEqual(push[0], PUSH_CODE_BINARY_RESPONSE)
            self.assertEqual(struct.unpack_from("<I", push, 2)[0], struct.unpack_from("<I", f, 2)[0])
            self.assertTrue(push[6:].startswith(b"mcmpy "))
        finally:
            client_t.close()
            try:
                await asyncio.wait_for(task, timeout=1)
            except Exception:
                task.cancel()


if __name__ == "__main__":
    unittest.main()
