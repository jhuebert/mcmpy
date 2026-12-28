# mcmpy app: Remote Admin Repeater.
# Each app is a standalone package; setup(app) receives the app context.
from mcmpy import battery
from mcmpy import filtering as flt


def setup(app):
    r = app.Repeater("repeater")

    @r.listen(
        flt.Events.MESSAGE,
        when=flt.ValueMatch(flt.Field.MESSAGE_KIND, flt.Operator.IS, "contact"),
    )
    def direct_admin(ctx):
        msg = ctx.source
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
