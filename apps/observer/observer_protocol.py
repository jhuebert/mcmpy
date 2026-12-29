"""MeshCore observer wire formats shared by the app and its tests.

Packet and status documents match the MeshCore observer MQTT schema. JWT
authentication follows MeshCore's v1 convention: Ed25519-signed header and
claim segments, with the 64-byte signature encoded as upper-case hex.
"""

import binascii

try:
    import json
except ImportError:  # pragma: no cover
    import ujson as json

JWT_HEADER = "eyJhbGciOiJFZDI1NTE5IiwidHlwIjoiSldUIn0"
JWT_LIFETIME_S = 86400
DEFAULT_TOPIC = "meshcore/{iata}/{device}/{type}"

_ROUTE_CHARS = {0: "T", 1: "F", 2: "D", 3: "U"}


def _json_bytes(doc):
    return json.dumps(doc).encode()


def iso_timestamp(epoch):
    """UTC ISO timestamp with the six fractional digits expected by analyzers."""
    from mcmpy import clock

    base = clock.iso(int(epoch))
    if base.endswith("+00:00"):
        return base[:-6] + ".000000+00:00"
    return base


def clock_parts(epoch):
    from mcmpy import clock

    return clock.hms(int(epoch)), clock.dmy(int(epoch))


def route_char(route):
    return _ROUTE_CHARS.get(int(route), "?")


def packet_document(packet, direction, origin, origin_id, epoch):
    """Build the PACKET document for one captured radio frame."""
    snr = "%.1f" % packet.snr
    doc = {
        "timestamp": iso_timestamp(epoch),
        "hash": bytes(packet.packet_hash).hex().upper(),
        "origin": origin,
        "type": "PACKET",
        "direction": direction,
        "time": clock_parts(epoch)[0],
        "date": clock_parts(epoch)[1],
        "len": str(len(packet.raw)),
        "packet_type": str(int(packet.payload_type)),
        "route": route_char(packet.route),
        "payload_len": str(int(packet.payload_len)),
        "raw": bytes(packet.raw).hex().upper(),
        "origin_id": origin_id,
    }
    if direction == "rx":
        doc["SNR"] = snr
        doc["RSSI"] = str(int(packet.rssi))
        doc["score"] = str(int(packet.score * 1000))
    if int(packet.route) in (2, 3) and packet.path_hash_count:
        doc["path"] = [bytes(token).hex() for token in packet.path_tokens()]
    return doc


def status_document(
    origin,
    origin_id,
    model,
    firmware_version,
    radio_text,
    epoch,
    uptime_s,
    stats=None,
):
    """Build the online STATUS document for the observer node."""
    client_version = "mcmpy/%s" % firmware_version
    doc = {
        "status": "online",
        "timestamp": iso_timestamp(epoch),
        "origin": origin,
        "origin_id": origin_id,
        "model": model,
        "firmware_version": firmware_version,
        "radio": radio_text,
        "client_version": client_version,
        "repeat": False,
        "role": "companion",
        "stats": {"uptime_secs": int(uptime_s)},
    }
    for key, value in (stats or {}).items():
        if value is not None:
            doc["stats"][key] = int(value)
    return doc


def neighbors_document(origin, origin_id, epoch, neighbors):
    """Build a passive NEIGHBORS snapshot from zero-hop advert metadata.

    Query-only fields such as scopes, queried neighbours and response status
    are deliberately absent: a receive-only observer did not ask for them.
    """
    now = int(epoch)
    entries = []
    for item in neighbors or []:
        pub = bytes(item.get("pubkey") or b"").hex().upper()
        if not pub:
            continue
        heard = item.get("heard_timestamp")
        age = None
        if heard:
            age = max(0, now - int(heard))
        entry = {"pubkey": pub}
        name = item.get("name") or ""
        if name:
            entry["name"] = name
        snr = item.get("snr")
        if snr is not None:
            entry["snr"] = round(float(snr), 2)
        entry["heard_secs_ago"] = age
        entries.append(entry)
    entries.sort(
        key=lambda item: (
            -(item.get("snr") if item.get("snr") is not None else -999.0),
            item.get("pubkey", ""),
        )
    )
    return {
        "timestamp": iso_timestamp(now),
        "origin": origin,
        "origin_id": origin_id,
        "type": "NEIGHBORS",
        "total_neighbors": len(entries),
        "neighbors": entries,
    }


def _b64url(data):
    text = binascii.b2a_base64(data).decode().strip()
    return text.replace("+", "-").replace("/", "_").rstrip("=")


def jwt_token(sign, pubkey, audience, epoch, client_version, owner="", email=""):
    """Return (username, token) for MeshCore observer JWT authentication."""
    public_key = bytes(pubkey).hex().upper()
    claims = {
        "publicKey": public_key,
        "aud": audience,
        "iat": int(epoch),
        "exp": int(epoch) + JWT_LIFETIME_S,
        "client": client_version,
    }
    if owner:
        claims["owner"] = str(owner).upper()
    if email:
        claims["email"] = str(email)
    payload = _b64url(_json_bytes(claims))
    signing_input = (JWT_HEADER + "." + payload).encode()
    signature = bytes(sign(signing_input))
    if len(signature) != 64:
        raise ValueError("observer identity returned an invalid Ed25519 signature")
    token = JWT_HEADER + "." + payload + "." + signature.hex().upper()
    return "v1_" + public_key, token


def build_topic(template, iata, device_id, kind):
    """Expand {iata}, {device} and {type} in a broker topic template."""
    text = template or DEFAULT_TOPIC
    return (
        text.replace("{iata}", iata or "")
        .replace("{device}", device_id or "")
        .replace("{type}", kind or "")
    )
