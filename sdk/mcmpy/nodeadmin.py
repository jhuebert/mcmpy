"""Read-only JSON snapshot helpers shared by node-admin apps.

Repeater and Companions both expose contact, neighbour, region, channel and
node-summary views. These helpers keep the shapes identical without coupling
the apps to each other.
"""

from . import system as _system
from ._model import format_path
from .util import hex_value


def stats_dict(node):
    try:
        stats = node.stats() or {}
    except Exception:
        return {}
    return {key: int(value) for key, value in stats.items() if isinstance(value, int)}


def contact_dict(contact):
    out_len = int(getattr(contact, "out_path_len", 0xFF))
    if out_len == 0xFF:
        hops = None
        hash_size = 1
    else:
        hash_size = (out_len >> 6) + 1
        hops = out_len & 0x3F
    return {
        "pubkey": hex_value(contact.pubkey),
        "name": contact.name or "",
        "type": int(getattr(contact, "type", 0) or 0),
        "last_seen": int(getattr(contact, "last_seen", 0) or 0),
        "last_advert": int(getattr(contact, "last_advert", 0) or 0),
        "out_path": format_path(contact.out_path, hash_size),
        "out_path_len": out_len,
        "out_hops": hops,
        "path_hash_size": hash_size,
    }


def contacts_snapshot(node, limit=256):
    """Return ``(contact_dicts, raw_contacts_by_hex_pubkey)``."""
    contacts = []
    by_pub = {}
    try:
        raw = list(node.contacts())[:limit]
        contacts = [contact_dict(contact) for contact in raw]
        by_pub = {hex_value(contact.pubkey): contact for contact in raw}
    except Exception:
        contacts = []
    return contacts, by_pub


def neighbors_snapshot(node, contact_by_pub):
    neighbors = []
    try:
        for info in node.neighbors():
            pub = hex_value(info.get("pubkey"))
            known = contact_by_pub.get(pub)
            neighbors.append(
                {
                    "pubkey": pub,
                    "name": info.get("name") or (known.name if known else ""),
                    "snr": float(info.get("snr", 0.0) or 0.0),
                    "heard_timestamp": int(info.get("heard_timestamp", 0) or 0),
                    "advert_timestamp": int(info.get("advert_timestamp", 0) or 0),
                    "latitude": float(getattr(known, "latitude", 0) or 0) / 1000000.0
                    if known
                    else 0.0,
                    "longitude": float(getattr(known, "longitude", 0) or 0) / 1000000.0
                    if known
                    else 0.0,
                }
            )
    except Exception:
        neighbors = []
    return neighbors


def regions_snapshot(node):
    try:
        return [{"name": item[0]} for item in node.regions_list]
    except Exception:
        return []


def channels_snapshot(node):
    try:
        return [
            {
                "name": channel.name,
                "hash": int(channel.hash) if channel.hash is not None else None,
            }
            for channel in node.channels()
        ]
    except Exception:
        return []


def node_fields(node):
    """Return the common summary fields shared by live node snapshots."""
    return {
        "name": node.name(),
        "pubkey": hex_value(node.pubkey),
        "live": True,
        "pending": False,
        "stats": stats_dict(node),
        "errors": _system.error_dicts(node.errors()),
        "repeat": bool(node.repeat()) if hasattr(node, "repeat") else False,
        "guest_password": node.guest_password() or "",
        "read_only_password": node.read_only_password() or "",
        "allow_read_only": bool(node.allow_read_only()),
        "advert_loc_policy": int(node.advert_loc_policy()),
        "path_hash_mode": int(node.path_hash_mode()),
        "multi_acks": bool(node.multi_acks()),
    }