# Repeater + companion sharing one radio (ESP32 connected image).
# The repeater core relays MeshCore traffic and runs its own periodic advert
# schedule; the companion exposes TCP/BLE automatically (no advert timers).
import mcmpy as mesh
from mcmpy import net

WIFI_SSID = ""
WIFI_PASSWORD = ""
AP_SSID = ""
AP_PASSWORD = ""
COMPANION_PORT = 5000     # None disables TCP
BLE_ENABLED = True
COMPANION_ADMIN = False

rpt = mesh.Repeater("repeater")
# rpt.admin_password("change-me")             # default repeater login password is "password"
# rpt.name("repeater")                        # defaults to the config name
# rpt.set_position(45.5, -122.5)
# rpt.add_region("#your-region")

comp = mesh.Companion("companion", port=COMPANION_PORT, ble=BLE_ENABLED, admin=COMPANION_ADMIN)
# comp.name("companion")                      # defaults to the config name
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

mesh.run()
