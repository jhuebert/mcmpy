# Direct-message BBS bot app built as a headless Companion.
# Install as the "bbs" app from manager mode (app.json + this main.py).
#
# Users send direct messages (DMs) to the BBS companion:
#   post <text>     add a post
#   read [id]       read a post (or the latest 3)
#   latest          read the newest post
#   del <id>        delete your own post
#   help            show commands
#
# DMs require the sender to be in the BBS contact table so their encrypted
# messages can be decrypted. Contacts are added automatically from signed named
# adverts, or provision them explicitly with node.add_contact(name, pubkey)
# (and users add the BBS pubkey as a contact on their side). Replies use
# msg.reply() (a DM back to the sender) and outgoing messages get normal
# MeshCore DM ACKs.
#
# Posts persist in a small JSON file under the app-scoped config directory
# (default /config/apps/bbs/bbs/posts.json when installed as the bbs app). The
# bot never auto-advertises; call node.send_advert() or add a timer when it
# should be discoverable. Admin CLI commands bbs.post <text> and bbs.clear are
# also available (companion admin RUN_CLI_COMMAND or node.run_command()).
import mcmpy as mesh
from mcmpy import filtering as flt
from mcmpy import clock, storage

MAX_POSTS = 32
MAX_POST_TEXT = 120
REPLY_MAX = 130


def _save_posts(path, posts):
    if path:
        storage.save_json(path, posts)


def _load_posts(path):
    if not path:
        return []
    data = storage.load_json(path, None)
    if not isinstance(data, list):
        return []
    out = []
    for item in data[-MAX_POSTS:]:
        try:
            out.append(
                {
                    "id": int(item["id"]),
                    "author": str(item["author"]),
                    "key": str(item.get("key", "")),
                    "text": str(item["text"]),
                    "time": int(item.get("time", 0)),
                }
            )
        except Exception:
            continue
    return out


def make_bbs(posts_path=None, app=None):
    if posts_path is None:
        if app is not None:
            posts_path = app.config_dir("bbs") + "posts.json"
        else:
            posts_path = "/config/apps/bbs/bbs/posts.json"
    node = app.Companion("bbs") if app is not None else mesh.Companion("bbs")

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

    def _add(author, key, text):
        text = (text or "").replace("\r", " ").replace("\n", " ").strip()
        if not text:
            return None
        text = text[:MAX_POST_TEXT]
        post = {
            "id": state["next_id"],
            "author": author,
            "key": key,
            "text": text,
            "time": int(clock.now_seconds()) & 0xFFFFFFFF,
        }
        state["next_id"] += 1
        posts.append(post)
        if len(posts) > MAX_POSTS:
            del posts[0 : len(posts) - MAX_POSTS]
        save()
        return post

    def _delete(post_id, key):
        post = _find(post_id)
        if post is None:
            return "not found"
        if post["key"] != key:
            return "not yours"
        posts.remove(post)
        save()
        return "deleted #%d" % post_id

    def _handle(msg, author, key):
        raw = (msg.text or "").strip()
        if not raw:
            return None
        parts = raw.split(None, 1)
        cmd = parts[0].lower()
        arg = parts[1].strip() if len(parts) > 1 else ""
        if cmd in ("help", "?"):
            return "bbs: post <text> | read [id] | latest | del <id>"
        if cmd == "post":
            post = _add(author, key, arg)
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
            return _delete(post_id, key)
        return "bbs: help"

    @node.listen(
        flt.Events.MESSAGE,
        when=flt.ValueMatch(flt.Field.MESSAGE_KIND, flt.Operator.IS, "contact"),
    )
    def on_dm(ctx):
        msg = ctx.source
        key = msg.pubkey.hex() if msg.pubkey else ""
        author = msg.sender or (msg.contact_name or key or "unknown")
        reply = _handle(msg, author, key)
        if reply is not None:
            msg.reply(reply[:REPLY_MAX])

    @node.command("bbs.post", role="admin")
    def bbs_post(ctx):
        key = node.pubkey.hex()
        post = _add(node.name(), key, ctx.args)
        ctx.reply(("posted #%d" % post["id"]) if post is not None else "usage: bbs.post <text>")

    @node.command("bbs.clear", role="admin")
    def bbs_clear(ctx):
        del posts[:]
        save()
        ctx.reply("cleared")

    return node



def setup(app):
    make_bbs(app=app)
