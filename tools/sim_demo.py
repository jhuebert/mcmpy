#!/usr/bin/env python3
"""Run a tiny virtual MeshCore mesh on CPython (no hardware needed).

    python3 tools/sim_demo.py

alice sends a packet; bob runs the example bot and filters; carol is two hops
away (alice<->carol disconnected) so bob must forward. A second weak packet is
dropped by bob's SNR gate.
"""
import importlib
import os
import sys

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.join(ROOT, "sdk"))
sys.path.insert(0, ROOT)

import mcmpy as mesh  # noqa: E402
from mcmpy.sim import VirtualMesh  # noqa: E402


def fresh_import(name):
    sys.modules.pop(name, None)
    return importlib.import_module(name)


def main():
    sim = VirtualMesh()
    alice = sim.add_node("alice")
    bob = sim.add_node("bob")
    carol = sim.add_node("carol")
    sim.disconnect("alice", "carol")  # carol only hears bob
    sim.set_link("alice", "bob", -4.0)
    sim.set_link("bob", "carol", -7.0)

    with bob:
        bot = fresh_import("apps.bot")
        flt = fresh_import("apps.filter_demo")
    bob.run_command("set filter.min_snr -8")

    replies = []
    received = []
    with alice:
        @mesh.on("rx", types=mesh.RAW_CUSTOM)
        def alice_rx(pkt):
            replies.append(pkt.payload)

    with carol:
        @mesh.on("rx", types=mesh.RAW_CUSTOM)
        def carol_rx(pkt):
            received.append(pkt.payload)

    alice.send(b"!ping", payload_type=mesh.RAW_CUSTOM)
    # Inject a weak packet straight at bob to show the gate dropping it.
    weak = mesh.build_packet(mesh.FLOOD, mesh.RAW_CUSTOM, b"weak")
    bob.backend.inject_rx(weak, -40, -90, sim.now_ms)  # -10 dB < -8 dB gate

    sim.run_for(4000, step_ms=10)
    print("transmissions:", [(t, node, len(frame)) for t, node, frame, _ in sim.transmissions])
    print("carol received:", received)
    print("alice replies:", replies)
    print("bob stats:", {k: v for k, v in bob.stats().items() if v})
    print("bob gate:", bob.run_command("filter"))
    print("bob config:", bob.run_command("get filter.min_snr"))
    assert replies == [b"pong"]
    assert b"!ping" in received and b"pong" in received
    print("sim demo: OK")


if __name__ == "__main__":
    main()
