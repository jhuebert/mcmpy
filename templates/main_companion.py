# Basic MeshCore companion starter (matches upstream MeshCore firmware defaults).
# Copy to /main.py and set WIFI_SSID/WIFI_PASSWORD if you want TCP access.
#
# Upstream MeshCore defaults mirrored here:
#   869.618 MHz, BW 62.5 kHz, SF 8, CR 5, TX power 22 dBm (EU/default build)
#   preamble automatic by SF (32 symbols for SF<=8, 16 for SF>8)
#   advert type Chat, companion endpoint with no forwarding
import mcmpy as mesh
from mcmpy import net, radio

WIFI_SSID = ""
WIFI_PASSWORD = ""
COMPANION_PORT = 5000
BLE_ENABLED = True        # at most one BLE-enabled companion per device
COMPANION_ADMIN = False   # True enables the companion CLI extension

radio.settings(freq_khz=869618, bw_hz=62500, sf=8, cr=5, tx_power=22)

ccfg = mesh.CompanionConfig("companion")
comp = mesh.Companion(ccfg, port=COMPANION_PORT, ble=BLE_ENABLED, admin=COMPANION_ADMIN)
if ccfg.is_empty():
    comp.name("companion")
    # comp.private_key(bytes.fromhex("..."))  # omit to auto-generate + persist
    # comp.set_position(45.5, -122.5)
    # comp.add_channel("#test")               # hashtag key derived from name
    # comp.add_channel("home", psk=bytes.fromhex("..."))  # private channel


@mesh.boot
async def network_up():
    if WIFI_SSID:
        await net.connect_wifi(WIFI_SSID, WIFI_PASSWORD, hostname="mcmpy-node")


@mesh.boot
def boot_advert():
    # Upstream companions advertise once on boot (zero-hop); clients can also
    # request an advert later.
    comp.send_advert(flood=False, delay_ms=1200)


if __name__ == "__main__":
    mesh.run()
