# Copy to /main.py.
import mcmpy as mesh
from mcmpy import net

WIFI_SSID = ""
WIFI_PASSWORD = ""
AP_SSID = ""              # empty disables the AP
AP_PASSWORD = ""          # empty = open AP; WPA needs >= 8 characters

COMPANION_PORT = 5000     # None disables TCP
COMPANION_ADMIN = False   # True enables the companion CLI extension

net.configure(
    sta_ssid=WIFI_SSID,
    sta_password=WIFI_PASSWORD,
    sta_hostname="mcmpy-node",
    ap_ssid=AP_SSID,
    ap_password=AP_PASSWORD,
)

comp = mesh.Companion("companion", port=COMPANION_PORT, admin=COMPANION_ADMIN)

mesh.run()
