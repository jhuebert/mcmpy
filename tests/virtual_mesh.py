"""Deterministic virtual mesh test helper (CPython only; not part of the SDK).

Every node is a real mcmpy Runtime backed by the C kernel via ctypes; the
virtual medium simply delivers transmitted frames to other nodes after their
airtime with a configurable SNR. No RF hardware required.
"""

from mcmpy._runtime import Runtime, _yield


class VirtualMesh:
    def __init__(self, step_ms=5):
        self.step_ms = step_ms
        self.now_ms = 0
        self.nodes = {}
        self.transmissions = []
        self._deliveries = []
        self._seq = 0
        self._links = {}
        self._default_snr = -5.0

    def add_node(self, name, pubkey=None, **kwargs):
        if name in self.nodes:
            raise ValueError("duplicate node %r" % (name,))
        rt = Runtime(name=name, pubkey=pubkey, **kwargs)
        rt.set_tx_hook(lambda frame, airtime, _n=name: self._on_tx(_n, frame, airtime))
        rt.start(self.now_ms)
        self.nodes[name] = rt
        return rt

    def set_link(self, a, b, snr_db):
        """Set link SNR in dB; use None to disconnect (no delivery)."""
        self._links[(a, b)] = snr_db
        self._links[(b, a)] = snr_db

    def disconnect(self, a, b):
        self.set_link(a, b, None)

    def snr_for(self, src, dst):
        if (src, dst) in self._links:
            return self._links[(src, dst)]
        return self._default_snr

    def _radio_key(self, name):
        rt = self.nodes[name]
        return (int(rt.freq_khz), int(rt.bw_hz), int(rt.sf))

    def _on_tx(self, name, frame, airtime_ms):
        airtime = airtime_ms if airtime_ms > 0 else 1
        self.transmissions.append((self.now_ms, name, frame, airtime))
        source_key = self._radio_key(name)
        for other in self.nodes:
            if other == name:
                continue
            if self._radio_key(other) != source_key:
                continue
            snr = self.snr_for(name, other)
            if snr is None:
                continue
            self._seq += 1
            self._deliveries.append(
                (self.now_ms + airtime, self._seq, name, other, frame, int(snr * 4), -80)
            )

    def inject(self, name, frame, snr_db=-5.0, rssi=-60):
        rt = self.nodes[name]
        status = rt.backend.inject_rx(frame, int(snr_db * 4), rssi, self.now_ms)
        rt.step(self.now_ms)
        return status

    def _deliver_due(self, now_ms):
        due = [d for d in self._deliveries if d[0] <= now_ms]
        if not due:
            return
        self._deliveries = [d for d in self._deliveries if d[0] > now_ms]
        due.sort(key=lambda d: (d[0], d[1]))
        for _, _, src, dst, frame, snr_q4, rssi in due:
            self.nodes[dst].backend.inject_rx(frame, snr_q4, rssi, now_ms)

    def _step_nodes(self, now_ms):
        for rt in self.nodes.values():
            rt.step(now_ms)

    def run_for(self, duration_ms, step_ms=None):
        step = step_ms or self.step_ms
        target = self.now_ms + duration_ms
        while self.now_ms < target:
            self.now_ms += step
            self._deliver_due(self.now_ms)
            self._step_nodes(self.now_ms)
        return self.now_ms

    async def run_for_async(self, duration_ms, step_ms=None):
        step = step_ms or self.step_ms
        target = self.now_ms + duration_ms
        while self.now_ms < target:
            self.now_ms += step
            self._deliver_due(self.now_ms)
            for rt in self.nodes.values():
                rt.step(self.now_ms)
                rt._drain_pending()
            await _yield()
        for rt in self.nodes.values():
            rt._drain_pending()
        await _yield()
        return self.now_ms
