# mcmpy app template: Remote Admin Repeater
# Copy this folder as a starting point for your own app, then edit
# app.json (id, name, version, description, features) and main.py.
# Zip the folder contents (app.json at the zip root) and upload the
# zip in manager mode, or package it with tools/package_app.py.
#
import mcmpy as mesh
from mcmpy import battery

r = mesh.Repeater("repeater")

@r.on("message", kind="contact")
def direct_admin(msg):
    text = (msg.text or "").strip()
    if " " not in text:
        return
    password, command = text.split(None, 1)
    if not r.check_admin_password(password):
        return
    command = command.strip().lower()
    if command == "ping":
        msg.reply("pong")
    elif command == "status" or command == "stats":
        st = r.stats()
        msg.reply(
            "name=%s bat=%s mV rx=%d tx=%d fwd=%d"
            % (
                r.name(),
                battery.voltage_mv(),
                st["rx_total"],
                st["tx_total"],
                st["rx_forwarded"],
            )
        )
    elif command == "advert":
        r.send_advert()
        msg.reply("advert sent")
    else:
        msg.reply("unknown command")


mesh.run()
