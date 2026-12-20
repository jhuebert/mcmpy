# Basic MeshCore companion starter (matches upstream MeshCore firmware defaults).
# Copy to /main.py. TCP/BLE servers start automatically from Companion(...);
# no boot handlers or manual server setup are needed.
#
# Upstream MeshCore defaults mirrored here:
#   869.618 MHz, BW 62.5 kHz, SF 8, CR 5, TX power 22 dBm (EU/default build)
#   preamble automatic by SF (32 symbols for SF<=8, 16 for SF>8)
#   advert type Chat, companion endpoint with no forwarding
# Companions never advertise automatically (clients can request an advert or
# app code can call comp.send_advert() explicitly when desired).
import mcmpy as mesh
from mcmpy import net, radio

WIFI_SSID = ""
WIFI_PASSWORD = ""
AP_SSID = ""              # e.g. "mcmpy-node" to enable SoftAP
AP_PASSWORD = ""          # empty = open AP; WPA needs >= 8 characters

COMPANION_PORT = 5000     # None disables TCP
BLE_ENABLED = True        # at most one BLE-enabled companion per device
COMPANION_ADMIN = False   # True enables the companion CLI extension

radio.settings(freq_khz=869618, bw_hz=62500, sf=8, cr=5, tx_power=22)

# WiFi STA, AP, or both at once (ESP32 supports AP+STA coexistence); starts
# automatically with mesh.run(). Empty SSIDs leave that mode disabled.
net.configure(
    sta_ssid=WIFI_SSID,
    sta_password=WIFI_PASSWORD,
    sta_hostname="mcmpy-node",
    ap_ssid=AP_SSID,
    ap_password=AP_PASSWORD,
)

ccfg = mesh.CompanionConfig("companion")
comp = mesh.Companion(ccfg, port=COMPANION_PORT, ble=BLE_ENABLED, admin=COMPANION_ADMIN)
if ccfg.is_empty():
    comp.name("companion")
    # comp.private_key(bytes.fromhex("..."))  # omit to auto-generate + persist
    # comp.set_position(45.5, -122.5)
    # comp.add_channel("#test")               # hashtag key derived from name
    # comp.add_channel("home", psk=bytes.fromhex("..."))  # private channel
    # comp.multi_acks(True)                   # send two ACKs for DMs (multipart + final)

if __name__ == "__main__":
    mesh.run()
