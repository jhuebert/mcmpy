# Repeater + companion sharing one radio (ESP32 connected image).
# The repeater core relays MeshCore traffic and runs its own periodic advert
# schedule; the companion exposes TCP/BLE automatically (no advert timers).
import mcmpy as mesh
from mcmpy import net, radio

WIFI_SSID = ""
WIFI_PASSWORD = ""
AP_SSID = ""
AP_PASSWORD = ""
COMPANION_PORT = 5000     # None disables TCP
BLE_ENABLED = False
COMPANION_ADMIN = False

radio.settings(freq_khz=869618, bw_hz=62500, sf=8, cr=5, tx_power=22)

rcfg = mesh.RepeaterConfig("repeater")
rpt = mesh.Repeater(rcfg)
if rcfg.is_empty():
    rpt.name("repeater")
    # rpt.set_position(45.5, -122.5)
    # rpt.add_region("#your-region")

ccfg = mesh.CompanionConfig("companion")
comp = mesh.Companion(ccfg, port=COMPANION_PORT, ble=BLE_ENABLED, admin=COMPANION_ADMIN)
if ccfg.is_empty():
    comp.name("companion")
    # comp.add_channel("#test")

net.configure(
    sta_ssid=WIFI_SSID,
    sta_password=WIFI_PASSWORD,
    sta_hostname="mcmpy-node",
    ap_ssid=AP_SSID,
    ap_password=AP_PASSWORD,
)

# Repeater core advert timers (zero-hop default 120 s, flood default 47 h):
#   rpt.advert_interval(120)
#   rpt.flood_advert_interval(47 * 3600)

# Optional forwarding policy: drop weak packets, relay everything else.
# @rpt.gate("forward")
# def weak_filter(pkt):
#     return mesh.DROP if pkt.snr < -15.0 else mesh.PASS

if __name__ == "__main__":
    mesh.run()
