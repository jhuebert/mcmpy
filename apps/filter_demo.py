"""Drop weak packets before the C kernel schedules forwarding.

Install as /apps/filter_demo.py and import it from main.py, or copy the gate
into your own app. Common filters can run in C later; this is the Python gate
path for custom policy.
"""
import mcmpy as mesh

CONFIG = mesh.Config(
    "filter",
    min_snr=mesh.Float(-12.0, min=-30.0, max=20.0, help="drop RX below this SNR (dB)"),
)


@mesh.gate("rx", types={mesh.TXT, mesh.GRP_TXT, mesh.GRP_DATA, mesh.RAW_CUSTOM}, budget_ms=2)
def snr_gate(pkt):
    if pkt.snr < CONFIG.min_snr.get():
        return mesh.DROP
    return mesh.PASS


@mesh.command("filter")
def filter_status(args):
    st = mesh.stats()
    return "gate_calls=%d gate_drops=%d rx_dropped=%d" % (
        st["gate_calls"],
        st["gate_drops"],
        st["rx_dropped_gate"],
    )
