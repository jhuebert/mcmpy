# Lightweight channel BBS bot built as a headless Companion.
#
# Users join the shared hashtag channel (default #bbs) and send commands:
#   post <text>     add a post
#   read [id]       read a post (or the latest 3)
#   latest          read the newest post
#   del <id>        delete your own post
#   help            show commands
#
# Posts persist in a small JSON file (default /bbs/posts.json). The bot never
# auto-advertises; clients simply add the #bbs channel. Admin CLI commands
# bbs.post <text> and bbs.clear are also available (for example through a
# companion with admin=True and RUN_CLI_COMMAND, or node.run_command()).
import json

import mcmpy as mesh
from mcmpy import clock, storage

CHANNEL = "#bbs"
MAX_POSTS = 32
MAX_POST_TEXT = 120
REPLY_MAX = 130
POSTS_PATH = "/bbs/posts.json"


def _save_posts(path, posts):
    if path:
        storage.atomic_write(path, json.dumps(posts).encode() + b"\n")


def _load_posts(path):
    if not path or not storage._exists(path):
        return []
    try:
        raw = storage.read_file(path)
        data = json.loads(raw.decode())
    except Exception:
        return []
    if not isinstance(data, list):
        return []
    out = []
    for item in data[-MAX_POSTS:]:
        try:
            out.append(
                {
                    "id": int(item["id"]),
                    "author": str(item["author"]),
                    "text": str(item["text"]),
                    "time": int(item.get("time", 0)),
                }
            )
        except Exception:
            continue
    return out


def make_bbs(config_path=None, posts_path=POSTS_PATH, channel=CHANNEL):
    cfg = mesh.CompanionConfig("bbs", path=config_path)
    node = mesh.Companion(cfg, port=None, ble=False)
    if cfg.is_empty():
        node.name("bbs")
    if node.channel(channel) is None:
        node.add_channel(channel)

    posts = _load_posts(posts_path)
    state = {"next_id": max([p["id"] for p in posts] + [0]) + 1}

    def save():
        _save_posts(posts_path, posts)

    def _find(post_id):
        for post in posts:
            if post["id"] == post_id:
                return post
        return None

    def _format(post):
        return "#%d %s: %s" % (post["id"], post["author"], post["text"])

    def _add(author, text):
        text = (text or "").replace("\r", " ").replace("\n", " ").strip()
        if not text:
            return None
        text = text[:MAX_POST_TEXT]
        post = {
            "id": state["next_id"],
            "author": author,
            "text": text,
            "time": int(clock.now_seconds()) & 0xFFFFFFFF,
        }
        state["next_id"] += 1
        posts.append(post)
        if len(posts) > MAX_POSTS:
            del posts[0 : len(posts) - MAX_POSTS]
        save()
        return post

    def _delete(post_id, author):
        post = _find(post_id)
        if post is None:
            return "not found"
        if post["author"] != author:
            return "not yours"
        posts.remove(post)
        save()
        return "deleted #%d" % post_id

    def _handle(msg, author):
        raw = (msg.text or "").strip()
        if not raw:
            return None
        parts = raw.split(None, 1)
        cmd = parts[0].lower()
        arg = parts[1].strip() if len(parts) > 1 else ""
        if cmd in ("help", "?"):
            return "bbs: post <text> | read [id] | latest | del <id>"
        if cmd == "post":
            post = _add(author, arg)
            if post is None:
                return "usage: post <text>"
            return "posted #%d" % post["id"]
        if cmd == "read":
            if arg:
                try:
                    post_id = int(arg, 10)
                except ValueError:
                    return "usage: read [id]"
                post = _find(post_id)
                return _format(post) if post is not None else "not found"
            if not posts:
                return "no posts"
            return "\n".join(_format(p) for p in posts[-3:])[:REPLY_MAX]
        if cmd in ("latest", "last"):
            return _format(posts[-1]) if posts else "no posts"
        if cmd in ("del", "delete"):
            if not arg:
                return "usage: del <id>"
            try:
                post_id = int(arg, 10)
            except ValueError:
                return "usage: del <id>"
            return _delete(post_id, author)
        if getattr(msg, "kind", None) == "contact":
            return "bbs: help"
        return None

    @node.on("message", channel=channel)
    def on_channel(msg):
        reply = _handle(msg, msg.sender or "unknown")
        if reply is not None:
            msg.reply(reply[:REPLY_MAX])

    @node.on("message", kind="contact")
    def on_contact(msg):
        reply = _handle(msg, msg.sender or (msg.pubkey[:4].hex() or "unknown"))
        if reply is not None:
            msg.reply(reply[:REPLY_MAX])

    @node.command("bbs.post", role="admin")
    def bbs_post(args):
        post = _add(node.name(), args)
        return ("posted #%d" % post["id"]) if post is not None else "usage: bbs.post <text>"

    @node.command("bbs.clear", role="admin")
    def bbs_clear(args):
        del posts[:]
        save()
        return "cleared"

    return node


if __name__ == "__main__":
    make_bbs()
    mesh.run()
