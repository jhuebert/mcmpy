# MicroPython unix-port smoke test for the SX1262 HAL glue using fake SPI/Pin.
import _mcmpy
import mcmpy as mesh
from mcmpy import filtering as flt
from mcmpy._runtime import Runtime


class Bus:
    def __init__(self):
        self.cs = 1
        self.status = 0xA2
        self.irq = 0
        self.rx_buf = bytearray()
        self.rx_len = 0
        self.rx_ptr = 0
        self.rssi_raw = 80
        self.snr_raw = -20
        self.rx_active = 0
        self.set_rx_count = 0
        self.set_tx_count = 0
        self.duty_count = 0
        self.tx_buf = bytearray()
        self.tx_len = 0
        self.tx_count = 0
        self.have_cmd = 0
        self.opcode = 0
        self.resp = bytearray()
        self.resp_pos = 0
        self.write_active = 0
        self.write_offset = 0
        self.antenna_calls = []
        self.reset_calls = []
        self.freq_reg = 0
        self.mod_params = None
        self.pkt_params = None
        self.cad_count = 0
        self.cad_params = None
        self.calibrate_count = 0
        self.cal_image = b""

    def start_txn(self):
        self.have_cmd = 0
        self.resp_pos = 0
        self.write_active = 0

    def set_rx(self, data, snr_raw=-20, rssi_raw=80):
        self.rx_buf = bytearray(data)
        self.rx_len = len(data)
        self.rx_ptr = 0
        self.snr_raw = snr_raw
        self.rssi_raw = rssi_raw
        self.irq = 0x0002  # RX_DONE

    def xfer(self, tx, rx):
        n = len(tx)
        if self.cs != 0:
            if rx is not None:
                for i in range(len(rx)):
                    rx[i] = 0
            return
        if not self.have_cmd:
            self.have_cmd = 1
            op = tx[0]
            self.opcode = op
            args = tx[1:]
            if rx is not None:
                for i in range(len(rx)):
                    rx[i] = 0
                rx[0] = self.status
            if op == 0x82:  # SetRx
                self.rx_active = 1
                self.set_rx_count += 1
            elif op == 0x94:  # SetRxDutyCycle
                self.rx_active = 1
                self.duty_count += 1
            elif op == 0x83:  # SetTx
                self.rx_active = 0
                self.set_tx_count += 1
            elif op == 0x80 or op == 0x84:  # Standby / Sleep
                self.rx_active = 0
            elif op == 0x0E:  # WriteBuffer
                self.write_active = 1
                self.write_offset = args[0] if len(args) else 0
            elif op == 0x86:  # SetRfFrequency
                if len(args) >= 4:
                    self.freq_reg = (args[0] << 24) | (args[1] << 16) | (args[2] << 8) | args[3]
            elif op == 0x8B:
                self.mod_params = bytes(args[:4])
            elif op == 0x8C:
                self.pkt_params = bytes(args[:6])
            elif op == 0x88:  # SetCadParams
                self.cad_params = bytes(args[:7])
            elif op == 0x89:  # Calibrate
                if args and args[0] == 0x7F:
                    self.calibrate_count += 1
            elif op == 0x98:  # CalibrateImage
                self.cal_image = bytes(args[:2])
            elif op == 0xC5:  # SetCad: scan completes clear on next poll
                self.cad_count += 1
                self.rx_active = 0
                self.irq |= 0x0080  # CAD_DONE
            elif op == 0x12:  # GetIrqStatus
                self.resp = bytearray((self.status, (self.irq >> 8) & 0xFF, self.irq & 0xFF))
            elif op == 0x13:  # GetRxBufferStatus
                self.resp = bytearray((self.status, self.rx_len, self.rx_ptr))
            elif op == 0x14:  # GetPacketStatus
                self.resp = bytearray((self.status, self.rssi_raw, self.snr_raw & 0xFF, 0))
            elif op == 0xC0:  # GetStatus
                self.resp = bytearray((self.status,))
            elif op == 0x17:  # GetError
                self.resp = bytearray((self.status, 0, 0))
            elif op == 0x1D:  # ReadRegister
                self.resp = bytearray((0,))
            elif op == 0x1E:  # ReadBuffer
                off = args[0] if len(args) else 0
                self.resp = bytearray((self.status,)) + self.rx_buf[off : off + self.rx_len]
            elif op == 0x02:  # ClearIrqStatus
                if len(args) >= 2:
                    mask = (args[0] << 8) | args[1]
                    self.irq &= ~mask & 0xFFFF
            return
        if self.write_active:
            for i in range(n):
                pos = self.write_offset + i
                if pos < 256:
                    if pos >= len(self.tx_buf):
                        self.tx_buf.extend(b"\x00" * (pos - len(self.tx_buf) + 1))
                    self.tx_buf[pos] = tx[i]
            end = self.write_offset + n
            if end > self.tx_len:
                self.tx_len = end
            self.tx_count += 1
            if rx is not None:
                for i in range(len(rx)):
                    rx[i] = 0
            return
        if rx is not None:
            for i in range(len(rx)):
                if self.resp_pos < len(self.resp):
                    rx[i] = self.resp[self.resp_pos]
                    self.resp_pos += 1
                else:
                    rx[i] = 0


class FakeSPI:
    def __init__(self, bus):
        self.bus = bus

    def write(self, data):
        self.bus.xfer(data, None)

    def write_readinto(self, tx, rx):
        self.bus.xfer(tx, rx)


class FakePin:
    def __init__(self, bus, role):
        self.bus = bus
        self.role = role

    def value(self, v=None):
        if self.role == "cs":
            if v is None:
                return self.bus.cs
            self.bus.cs = v
            if v == 0:
                self.bus.start_txn()
        elif self.role == "reset":
            if v is None:
                return 0
            self.bus.reset_calls.append(v)
            if v == 1:
                self.bus.status = 0xA2
        else:  # busy
            return 0


bus = Bus()
spi = FakeSPI(bus)
cs = FakePin(bus, "cs")
busy = FakePin(bus, "busy")
reset = FakePin(bus, "reset")


def antenna(tx):
    bus.antenna_calls.append(tx)


rt = Runtime(name="radio-mpy")
seen = []
tx_seen = []
rt.set_tx_hook(lambda frame, airtime: tx_seen.append((bytes(frame), airtime)))


@rt.listen(
    flt.Events.RX,
    when=flt.ValueMatch(flt.Field.PAYLOAD_TYPE, flt.Operator.IS, mesh.PacketType.RAW_CUSTOM),
)
def on_raw(ctx):
    pkt = ctx.source
    seen.append((pkt.payload, pkt.snr, pkt.rssi, pkt.detail))


_mcmpy.radio_init(
    spi,
    cs,
    busy,
    reset=reset,
    antenna=antenna,
    freq_hz=869525000,
    bw_hz=62500,
    sf=8,
    cr=5,
    preamble=32,
    tx_power=22,
    tcxo_mv=1800,
    tcxo_start_us=5000,
    rx_boost=1,
)
st = _mcmpy.radio_status()
assert len(st) == 16 and st[0] == 1 and st[1] == 1 and st[2] == 0 and st[7] == 0, st
assert st[8] == 0 and st[9] == 4 and st[10] == 16, st  # TX queue use, capacity, ceiling
assert st[11] == 1 and st[12] == 4 and st[13] == 0, st  # attached kernels, capacity, in-flight
assert bus.set_rx_count >= 1 and bus.antenna_calls[-1] == 0
assert bus.reset_calls[:2] == [0, 1]
assert bus.mod_params == bytes((8, 3, 1, 0)), bus.mod_params
assert bus.pkt_params[0:2] == bytes((0, 32)), bus.pkt_params
assert bus.freq_reg == ((869525000 << 25) // 32000000) & 0xFFFFFFFF
assert isinstance(_mcmpy.usb_console_connected(), bool)

# Kernel deadline query mirrors active C timers.
rt.step(0)
_tid = _mcmpy.timer_add(0, 500, 0)
assert _tid != 0
assert _mcmpy.next_due_ms(0) == 500
_mcmpy.timer_cancel(_tid)
assert _mcmpy.next_due_ms(0) == -1

# RX frame -> kernel -> handler, then delayed forwarding through fake SX1262.
frame = mesh.build_packet(mesh.Route.FLOOD, mesh.PacketType.RAW_CUSTOM, b"hello")
bus.set_rx(frame)
rt.step(1000)
assert len(seen) == 1, seen
payload, snr, rssi, delay = seen[0]
assert payload == b"hello" and snr == -5.0 and rssi == -40 and delay > 0, seen[0]
assert bus.rx_active == 1

rt.step(1000 + delay)  # CAD scan starts (default on, OpenHop style)
assert bus.cad_count == 1 and bus.cad_params == bytes((1, 22, 10, 0, 0, 0, 0)), bus.cad_params
rt.step(1000 + delay)  # fake CAD_DONE arrives: clear -> TX starts
st = _mcmpy.radio_status()
assert st[2] == 1 and st[1] == 0, st  # TX in flight
assert bus.set_tx_count == 1 and bus.tx_count == 1
fwd = mesh.Packet(bus.tx_buf[: bus.tx_len])
assert fwd.payload == b"hello"
assert fwd.path_hash_count == 1 and fwd.path[0] == rt.pubkey[0]
assert len(tx_seen) == 1 and tx_seen[0][0] == bytes(bus.tx_buf[: bus.tx_len])
assert tx_seen[0][1] > 0

# TX done -> back to RX.
bus.irq = 0x0001
rt.step(1000 + delay + 10)
st = _mcmpy.radio_status()
assert st[2] == 0 and st[1] == 1, st

# Locally originated packet.
tx_seen[:] = []
bus.tx_buf = bytearray()
bus.tx_len = 0
bus.tx_count = 0
rt.step(2000)
assert rt.send(b"ping", payload_type=mesh.PacketType.RAW_CUSTOM) == 0
rt.step(2000)  # starts CAD scan
rt.step(2000)  # CAD clear -> TX
st = _mcmpy.radio_status()
assert st[2] == 1, st
out = mesh.Packet(bus.tx_buf[: bus.tx_len])
assert out.payload == b"ping"
assert len(tx_seen) == 1 and tx_seen[0][0] == bytes(bus.tx_buf[: bus.tx_len])
bus.irq = 0x0001
rt.step(2010)
assert _mcmpy.radio_status()[1] == 1

# CRC error frame is ignored.
seen[:] = []
bus.set_rx(mesh.build_packet(mesh.Route.FLOOD, mesh.PacketType.RAW_CUSTOM, b"bad"))
bus.irq |= 0x0040  # CRC_ERR
rt.step(3000)
assert seen == []
assert _mcmpy.radio_status()[1] == 1

# Runtime radio configuration calls.
assert _mcmpy.radio_set_frequency(915000000) == 0
assert bus.freq_reg == ((915000000 << 25) // 32000000) & 0xFFFFFFFF
assert _mcmpy.radio_set_modem(125000, 11, 8) == 0
assert bus.mod_params == bytes((11, 4, 4, 1)), bus.mod_params
assert _mcmpy.radio_set_preamble(16) == 0
assert bus.pkt_params[0:2] == bytes((0, 16)), bus.pkt_params
assert _mcmpy.radio_set_tx_power(14) == 0

# Low-power RX duty cycle primitive.
assert _mcmpy.radio_set_rx_duty_cycle(100000, 900000) == 0
assert bus.duty_count == 1 and _mcmpy.radio_status()[1] == 1
assert _mcmpy.radio_set_rx_duty_cycle(0, 100000) != 0
assert _mcmpy.radio_set_rx_duty_cycle(0, 0) == 0
assert _mcmpy.radio_status()[1] == 1

# Global interference threshold and AGC reset interval module hooks.
assert _mcmpy.radio_set_int_thresh(10) == 0
assert _mcmpy.radio_set_int_thresh(256) == -1
assert _mcmpy.radio_set_int_thresh(0) == 0
assert _mcmpy.radio_set_agc_reset_interval(1021) == -1
assert _mcmpy.radio_set_agc_reset_interval(2) == 0
bus.calibrate_count = 0
bus.cal_image = b""
rt.step(5000)  # first reset is due immediately
assert bus.calibrate_count == 1 and bus.cal_image == bytes((0xE1, 0xE9))
assert _mcmpy.radio_status()[1] == 1
rt.step(6999)
assert bus.calibrate_count == 1
rt.step(7000)
assert bus.calibrate_count == 2
assert _mcmpy.radio_set_agc_reset_interval(0) == 0

_mcmpy.radio_deinit()
assert _mcmpy.radio_status()[0] == 0

# Radio-only init works without any attached kernel (manager mode).
rt.dispose()
_mcmpy.radio_init(
    spi,
    cs,
    busy,
    reset=reset,
    antenna=antenna,
    freq_hz=869525000,
    bw_hz=62500,
    sf=8,
    cr=5,
    preamble=32,
    tx_power=22,
    tcxo_mv=1800,
    tcxo_start_us=5000,
    rx_boost=1,
)
st = _mcmpy.radio_status()
assert st[0] == 1 and st[11] == 0 and st[12] == 0, st
assert _mcmpy.radio_set_frequency(915000000) == 0
assert bus.freq_reg == ((915000000 << 25) // 32000000) & 0xFFFFFFFF
_mcmpy.radio_deinit()
assert _mcmpy.radio_status()[0] == 0
print("MicroPython radio smoke test: OK")
