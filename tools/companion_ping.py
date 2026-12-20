#!/usr/bin/env python3
"""Quick host-side MeshCore companion TCP smoke test.

Usage:
    python3 tools/companion_ping.py <host> [--port 5000] [--cli COMMAND]

Connects with the companion binary protocol (`<` + u16 LE len + payload,
`>` + u16 LE len + payload), sends APP_START and DEVICE_QUERY, prints the
node summary, and optionally runs a companion CLI command (requires
admin=True on the Companion node).
"""
import argparse
import socket
import struct
import sys

FRAME_IN = 0x3C
FRAME_OUT = 0x3E

CMD_APP_START = 1
CMD_DEVICE_QUERY = 22
CMD_RUN_CLI_COMMAND = 66

RESP_SELF_INFO = 5
RESP_ERR = 1
RESP_DEVICE_INFO = 13
RESP_CLI_REPLY = 29


def send_frame(sock, payload):
    sock.sendall(bytes((FRAME_IN,)) + struct.pack("<H", len(payload)) + payload)


def recv_exact(sock, n):
    buf = bytearray()
    while len(buf) < n:
        chunk = sock.recv(n - len(buf))
        if not chunk:
            raise EOFError("connection closed")
        buf.extend(chunk)
    return bytes(buf)


def recv_frame(sock):
    prefix = recv_exact(sock, 1)[0]
    while prefix != FRAME_OUT:
        prefix = recv_exact(sock, 1)[0]
    length = struct.unpack("<H", recv_exact(sock, 2))[0]
    return recv_exact(sock, length)


def request(sock, payload, expected, timeout=3.0):
    sock.settimeout(timeout)
    send_frame(sock, payload)
    while True:
        frame = recv_frame(sock)
        if not frame:
            continue
        if frame[0] == expected:
            return frame
        if frame[0] == RESP_ERR:
            raise RuntimeError("companion error response: code=%d" % (frame[1] if len(frame) > 1 else -1))
        # Ignore asynchronous pushes (adverts/messages) while waiting.
        if frame[0] < 0x80:
            return frame


def parse_self_info(frame):
    if len(frame) < 58:
        raise ValueError("short SELF_INFO frame")
    pubkey = frame[4:36]
    lat, lon = struct.unpack("<ii", frame[36:44])
    freq_khz, bw_hz = struct.unpack("<II", frame[48:56])
    name = frame[58:].split(b"\x00", 1)[0].decode("utf-8", "replace")
    return {
        "adv_type": frame[1],
        "tx_power": struct.unpack("<b", frame[2:3])[0],
        "max_tx_power": frame[3],
        "pubkey": pubkey.hex(),
        "lat": lat / 1e6,
        "lon": lon / 1e6,
        "freq_khz": freq_khz,
        "bw_hz": bw_hz,
        "sf": frame[56],
        "cr": frame[57],
        "name": name,
    }


def parse_device_info(frame):
    if len(frame) < 82:
        raise ValueError("short DEVICE_INFO frame")
    return {
        "firmware_code": frame[1],
        "max_contacts": frame[2] * 2,
        "max_channels": frame[3],
        "pin": struct.unpack("<I", frame[4:8])[0],
        "build": frame[8:20].split(b"\x00", 1)[0].decode(),
        "model": frame[20:60].split(b"\x00", 1)[0].decode(),
        "version": frame[60:80].split(b"\x00", 1)[0].decode(),
        "path_hash_mode": frame[81],
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("host")
    parser.add_argument("--port", type=int, default=5000)
    parser.add_argument("--timeout", type=float, default=3.0)
    parser.add_argument("--cli", dest="cli_command", default=None,
                        help="run a companion CLI command (needs admin=True)")
    args = parser.parse_args(argv)

    try:
        sock = socket.create_connection((args.host, args.port), timeout=args.timeout)
    except OSError as exc:
        print("connect failed: %s" % exc, file=sys.stderr)
        return 2
    try:
        info = parse_self_info(request(sock, bytes((CMD_APP_START, 3)) + b"\x00" * 6, RESP_SELF_INFO, args.timeout))
        dev = parse_device_info(request(sock, bytes((CMD_DEVICE_QUERY, 3)), RESP_DEVICE_INFO, args.timeout))
        print("connected: %s (%s)" % (info["name"], info["pubkey"]))
        print("radio: %d kHz bw=%d sf=%d cr=%d tx=%d dBm" % (
            info["freq_khz"], info["bw_hz"], info["sf"], info["cr"], info["tx_power"]))
        print("firmware: %s %s (code %d, max %d contacts, %d channels)" % (
            dev["model"], dev["version"], dev["firmware_code"], dev["max_contacts"], dev["max_channels"]))
        if args.cli_command:
            reply = request(
                sock,
                bytes((CMD_RUN_CLI_COMMAND,)) + args.cli_command.encode("utf-8"),
                RESP_CLI_REPLY,
                args.timeout,
            )
            text = reply[1:].decode("utf-8", "replace")
            print(text if text else "(empty reply)")
    except Exception as exc:
        print("companion request failed: %s" % exc, file=sys.stderr)
        return 1
    finally:
        sock.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
