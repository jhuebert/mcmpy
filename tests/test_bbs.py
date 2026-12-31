import asyncio
import gzip
import json
import os
import re
import shutil
import sys
import tempfile
import unittest

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.join(ROOT, "sdk"))

import mcmpy as mesh  # noqa: E402
from mcmpy import _config as config_mod  # noqa: E402
from _helpers import load_module  # noqa: E402

PENDING = (
    "Your account is pending validation by an aide.\n"
    "Type H for help, WHOAMI to see your status, or Q to log out."
)


class BbsTestBase(unittest.TestCase):
    def setUp(self):
        mesh.reset()
        self._old_root = config_mod._CONFIG_ROOT
        self.tmp = tempfile.mkdtemp(prefix="mcmpy-bbs-")
        config_mod._CONFIG_ROOT = os.path.join(self.tmp, "config")
        self.mod = load_module("apps/bbs/main.py", "test_bbs_app")
        mesh.clock.set_unix(1700000000)
        mesh.clock._set_now_ms(0)
        self.dev = mesh.get_device()
        self.dev.simulate_air = True
        self.data_dir = os.path.join(self.tmp, "bbs")
        self.asset_dir = os.path.join(ROOT, "apps", "bbs")
        self.resets = []
        self.manager = self.mod.make_bbs(
            data_dir=self.data_dir,
            asset_dir=self.asset_dir,
            reset_fn=lambda: self.resets.append(True),
        )
        self.node = self.manager.node
        self.clients = {}
        self.dev.start(0)

    def tearDown(self):
        mesh.reset()
        mesh.clock._set_now_ms(None)
        config_mod._CONFIG_ROOT = self._old_root
        shutil.rmtree(self.tmp, ignore_errors=True)

    def add_client(self, name):
        client = mesh.Companion(name, port=None, ble=False)
        self.node.add_contact(name, client.pubkey)
        client.add_contact("bbs", self.node.pubkey)
        self.clients[name] = client
        return client

    def ask(self, client, text, max_ms=4000):
        client.runtime.messaging.clear_inbox()
        client.send_dm("bbs", text)
        out = []
        key = client.pubkey.hex()
        cycles = max_ms // 25
        for _ in range(cycles):
            self.dev.run_for(25, step_ms=5)
            while True:
                msg = client.runtime.next_message()
                if msg is None:
                    break
                out.append(msg.text)
            session = self.manager.sessions.get(key)
            if out and (session is None or not session.parts):
                self.dev.run_for(25, step_ms=5)
                while True:
                    msg = client.runtime.next_message()
                    if msg is None:
                        break
                    out.append(msg.text)
                break
        return out

    def text(self, client, text, max_ms=4000):
        return "\n".join(self.ask(client, text, max_ms=max_ms))

    def advance(self, ms):
        self.dev.run_for(ms, step_ms=100)

    def register(self, name, password="pass1234"):
        client = self.add_client(name)
        self.ask(client, "REGISTER %s %s" % (name, password))
        return client

    def register_validated(self, name, password="pass1234"):
        alice = self.clients.get("alice")
        if alice is None:
            alice = self.register("alice")
        client = self.register(name, password)
        self.ask(alice, "V %s" % name)
        return client

    def clear_mail(self, client):
        self.ask(client, "M")
        self.ask(client, ".FF")
        self.ask(client, "C 1")

    def reload_bbs(self):
        seeds = {}
        for name, client in self.clients.items():
            seed = getattr(client, "_seed", None)
            if not seed:
                seed = client._config.private_key.get()
            seeds[name] = seed
        mesh.reset()
        mesh.clock.set_unix(1700000000)
        mesh.clock._set_now_ms(0)
        self.dev = mesh.get_device()
        self.dev.simulate_air = True
        self.manager = self.mod.make_bbs(
            data_dir=self.data_dir,
            asset_dir=self.asset_dir,
            reset_fn=lambda: self.resets.append(True),
        )
        self.node = self.manager.node
        self.clients = {}
        for name, seed in seeds.items():
            client = mesh.Companion(name, port=None, ble=False)
            if seed:
                client.private_key(seed)
            self.node.add_contact(name, client.pubkey)
            client.add_contact("bbs", self.node.pubkey)
            self.clients[name] = client
        self.dev.start(0)


class BbsAccountTests(BbsTestBase):
    def test_registration_validation_login_and_reload_autologin(self):
        alice = self.add_client("alice")
        bob = self.add_client("bob")

        intro = self.ask(alice, "H")
        self.assertIn("Welcome to BBS!", "\n".join(intro))
        self.assertIn("REGISTER <user> <password>", "\n".join(intro))

        reg = self.ask(alice, "REGISTER alice pass1234")
        self.assertIn("Welcome, alice. Type 'H' for commands.", "\n".join(reg))
        self.assertEqual(
            self.ask(alice, "WHOAMI"),
            ["Logged in as alice (sysop). Current room: Lobby"],
        )

        self.assertIn("Welcome to BBS!", "\n".join(self.ask(bob, "H")))
        reg = self.ask(bob, "REGISTER bob")
        self.assertEqual(reg, ["Registering 'bob'. Choose a password (min 8 characters):"])
        self.assertEqual(
            self.ask(bob, "short"),
            ["Password for 'bob' must be at least 8 characters. Try again:"],
        )
        self.assertEqual(self.ask(bob, "pass5678"), ["Confirm the password for 'bob':"])
        self.assertEqual(
            self.ask(bob, "different"),
            ["Passwords didn't match. Choose a password for 'bob':"],
        )
        self.assertEqual(self.ask(bob, "pass5678"), ["Confirm the password for 'bob':"])
        self.assertIn(
            "Welcome, bob. Type 'H' for commands.",
            "\n".join(self.ask(bob, "pass5678")),
        )

        self.assertEqual(self.ask(bob, "K"), [PENDING])

        pending = self.text(alice, "PENDING")
        self.assertIn("You have 1 unread message. Reply 'M' to read.", pending)
        self.assertIn("Pending validation (1):", pending)
        self.assertIn("bob (joined 2023-11-14)", pending)
        self.assertIn("Use V <username> to validate", pending)

        self.assertIn(
            "'bob' validated. Account is now active.",
            "\n".join(self.ask(alice, "V bob")),
        )

        self.advance(11000)
        rooms = self.text(bob, "K")
        self.assertIn("Rooms:", rooms)
        self.assertIn("1.   Lobby [here]", rooms)
        self.assertIn("2. * Mail (1 new)", rooms)

        self.assertEqual(self.ask(bob, "Q"), ["Goodbye. Your session has ended."])
        self.assertEqual(self.ask(alice, "Q"), ["Goodbye. Your session has ended."])

        anon = self.ask(alice, "H")
        self.assertIn("Welcome to BBS!", "\n".join(anon))
        self.assertNotIn("Welcome back", "\n".join(anon))

        self.assertIn(
            "Welcome, bob. Type 'H' for commands.",
            "\n".join(self.ask(bob, "LOGIN bob pass5678")),
        )
        self.assertEqual(self.ask(bob, "E persists"),
                         ["persists\nType . to send, C to cancel"])
        self.assertEqual(self.ask(bob, "."), ["Message posted."])

        self.reload_bbs()
        alice = self.clients["alice"]
        bob = self.clients["bob"]

        auto = self.text(bob, "WHOAMI")
        self.assertIn("Welcome back, bob!", auto)
        self.assertIn("Logged in as bob (user). Current room: Lobby", auto)
        self.assertIn("#3 bob: persists", self.text(bob, "N"))

        anon = self.ask(alice, "H")
        self.assertIn("Welcome to BBS!", "\n".join(anon))
        self.assertNotIn("Welcome back", "\n".join(anon))

        one_shot = self.ask(alice, "LOGIN alice pass1234")
        self.assertIn("Welcome, alice.", "\n".join(one_shot))
        self.advance(11000)
        self.assertEqual(
            self.ask(alice, "LOGIN alice pass1234"),
            ["Error: Already logged in. Use 'logout' first."],
        )

    def test_prompt_login_attempts_and_access_levels(self):
        alice = self.register("alice")
        bogus = self.add_client("bogus")
        self.assertIn("Error: Login failed.",
                      self.text(bogus, "LOGIN nobody pass1234"))

        bob = self.register_validated("bob", "pass5678")
        self.ask(bob, "Q")
        self.assertIn("Enter the password for 'bob':", self.text(bob, "LOGIN bob"))
        self.assertEqual(
            self.ask(bob, "wrong"),
            ["Incorrect password (2 attempt(s) remaining). Try again:"],
        )
        self.assertEqual(
            self.ask(bob, "wrong"),
            ["Incorrect password (1 attempt(s) remaining). Try again:"],
        )
        self.assertEqual(
            self.ask(bob, "wrong"),
            ["Error: Too many failed attempts. Type 'login <username>' to try again."],
        )
        self.assertEqual(self.ask(bob, "LOGIN bob pass5678")[0][:20], "Welcome, bob. Type '")
        self.assertEqual(self.ask(alice, "WHOAMI")[0],
                         "Logged in as alice (sysop). Current room: Lobby")

    def test_help_topics_and_aliases(self):
        alice = self.register("alice")
        overview = self.text(alice, "H all")
        self.assertIn("Help topics:", overview)
        self.assertIn("H AIDE - Moderation", overview)
        self.assertIn("H SYSOP - Admin", overview)
        self.assertIn("Mail (private messages):", self.text(alice, "H mail"))
        self.assertIn("Reading:", self.text(alice, "H reading"))
        self.assertIn("Posting:", self.text(alice, "H p"))
        self.assertIn("Navigation:", self.text(alice, "H navigation"))
        self.assertIn("Account:", self.text(alice, "H a"))
        self.assertIn("N  read new messages", self.text(alice, "H N"))
        self.assertIn("Aide access required.", self.text(self.add_client("anon"), "H AIDE"))

    def test_logout_is_required_before_other_commands_and_pending_blocks_access(self):
        alice = self.register("alice")
        bob = self.register("bob")
        self.assertEqual(self.ask(bob, "N"), [PENDING])
        self.assertEqual(self.ask(bob, "M"), [PENDING])
        self.assertEqual(self.ask(bob, "W"), [PENDING])
        self.assertEqual(self.ask(bob, "U"), [PENDING])
        self.assertEqual(self.ask(bob, "SEARCH b"), [PENDING])
        self.assertEqual(self.ask(bob, "B alice"), [PENDING])
        self.assertEqual(self.ask(bob, "PROFILE"), [PENDING])
        self.assertEqual(self.ask(bob, "WHOAMI"),
                         ["Logged in as bob (unvalidated). Current room: Lobby"])
        # The first account is the sysop and can validate the second.
        self.ask(alice, "V bob")
        self.assertIn("Rooms:", self.text(bob, "K"))


class BbsRoomReadWriteTests(BbsTestBase):
    def test_navigation_inline_post_confirm_cancel_delete_and_scan(self):
        alice = self.register("alice")
        bob = self.register_validated("bob")
        self.clear_mail(alice)
        self.clear_mail(bob)

        self.assertEqual(self.ask(alice, "C Lobby"),
                         ["Now in: Lobby (no new messages)."])
        self.assertEqual(
            self.ask(alice, "E hello world"),
            ["hello world\nType . to send, C to cancel"],
        )
        self.assertEqual(self.ask(alice, "."), ["Message posted."])
        self.assertEqual(self.ask(alice, "."), ["Message posted."])
        self.assertEqual(self.ask(alice, "C"), ["Message posted."])
        self.assertEqual(self.ask(alice, "E second post"),
                         ["second post\nType . to send, C to cancel"])
        self.assertEqual(self.ask(alice, "."), ["Message posted."])
        self.assertEqual(self.ask(alice, "E cancel me"),
                         ["cancel me\nType . to send, C to cancel"])
        self.assertEqual(self.ask(alice, "C"), ["Cancelled. Nothing was sent."])
        self.assertEqual(self.ask(alice, "C"), ["Cancelled. Nothing was sent."])

        page = self.text(alice, "N")
        self.assertIn("[Lobby - new messages]\n#3 alice: hello world", page)
        self.assertIn("#4 alice: second post", page)
        self.assertNotIn("cancel me", page)
        # Duplicate commands within ten seconds are ignored.
        self.assertEqual(self.ask(alice, "N"), [])
        self.advance(11000)
        self.assertEqual(self.ask(alice, "N"), ["No new messages in Lobby."])

        self.assertEqual(self.ask(bob, "C Lobby")[0], "Now in: Lobby (2 new). Type N to read.")
        bob_page = self.text(bob, "N")
        self.assertIn("#3 alice: hello world", bob_page)
        self.assertIn("#4 alice: second post", bob_page)

        intro = self.ask(bob, "F")
        self.assertIn("[Lobby - Reading]", "\n".join(intro))
        self.assertIn("2 message(s)", "\n".join(intro))
        self.assertEqual(
            self.ask(bob, "F"),
            ["#3 alice: hello world\nF - Next  E - Reply"],
        )
        self.assertEqual(
            self.ask(bob, "F"),
            ["#4 alice: second post\nR - Previous  E - Reply"],
        )
        self.assertEqual(
            self.ask(bob, "F"),
            ["No more messages in Lobby.\nR - Backward  H - Help  X - Exit"],
        )
        self.assertEqual(
            self.ask(bob, "R"),
            ["#3 alice: hello world\nF - Next  E - Reply"],
        )
        self.assertEqual(
            self.ask(bob, "R"),
            ["No previous messages in Lobby.\nF - Forward  H - Help  X - Exit"],
        )
        self.assertEqual(
            self.ask(bob, "F 4"),
            ["#4 alice: second post\nR - Previous  E - Reply"],
        )
        self.assertEqual(self.ask(bob, "H"), [self.mod.HELP_READING_MODE])
        self.assertEqual(
            self.ask(bob, "X"),
            ["Exited reading mode. Type H for help."],
        )

        scan = self.text(bob, "S")
        self.assertIn("[Lobby - scan]", scan)
        self.assertIn("#3 alice: hello world", scan)
        self.assertIn("#4 alice: second post", scan)

        self.assertEqual(
            self.ask(bob, "E bob post"),
            ["bob post\nType . to send, C to cancel"],
        )
        self.assertEqual(self.ask(bob, "."), ["Message posted."])
        bob_page = self.text(bob, "N")
        self.assertIn("#5 bob: bob post", bob_page)
        self.assertEqual(self.ask(bob, "D 3"),
                         ["Error: You can only delete your own messages."])
        self.assertEqual(self.ask(alice, "D 5"), ["Message #5 deleted."])
        self.advance(11000)
        self.assertEqual(self.ask(alice, "D 5"),
                         ["Error: Message #5 not found."])
        self.assertEqual(self.ask(bob, "D 5"),
                         ["Error: Message #5 not found."])

    def test_newest_first_g_next_unread_fast_forward_and_room_paging(self):
        alice = self.register("alice")
        bob = self.register_validated("bob")
        self.clear_mail(alice)
        self.clear_mail(bob)

        self.assertEqual(self.ask(alice, ".ER"),
                         ["Room description ('-' to keep, 'clear' to clear):"])
        self.assertEqual(self.ask(alice, "-"),
                         ["Read-only room? yes/no ('-' to keep):"])
        self.assertEqual(self.ask(alice, "-"),
                         ["Read order? oldest/newest ('-' to keep):"])
        self.assertEqual(self.ask(alice, "newest"), ["Room 'Lobby' updated."])

        for i in range(1, 7):
            self.ask(alice, "E message %d" % i)
            self.assertEqual(self.ask(alice, "."), ["Message posted."])

        newest = self.ask(alice, "N")
        joined = "\n".join(newest)
        self.assertIn("[Lobby - new messages]\n#8 alice: message 6", joined)
        self.assertIn("#7 alice: message 5", joined)
        self.assertIn("#4 alice: message 2", joined)
        self.assertNotIn("#3 alice: message 1", joined)
        self.assertIn("(older: R 3 to continue)", joined)

        jump = self.ask(alice, "R 3")
        self.assertIn("#3 alice: message 1", "\n".join(jump))
        # An explicit R <id> jump does not move the read pointer.
        self.assertIn("#4 alice: message 2", self.text(alice, "R 4"))
        self.ask(alice, "X")

        self.assertEqual(self.ask(bob, "C Lobby")[0], "Now in: Lobby (6 new). Type N to read.")
        bob_newest = self.text(bob, "N")
        self.assertIn("#8 alice: message 6", bob_newest)
        self.assertIn("(older: R 3 to continue)", bob_newest)
        self.advance(11000)
        self.assertEqual(self.ask(bob, "N"), ["No new messages in Lobby."])

        # Post in Lobby, then in a new room, and let G walk to the unread room.
        self.ask(alice, "C Lobby")
        self.ask(alice, "E lobby followup")
        self.ask(alice, ".")
        self.assertIn("#9 alice: lobby followup", self.text(bob, "G"))

        self.assertEqual(self.ask(alice, ".C Tech")[0], "Room 'Tech' created (id=6).")
        self.assertEqual(self.ask(alice, "C Tech"),
                         ["Now in: Tech (no new messages)."])
        self.ask(alice, "E tech hello")
        self.ask(alice, ".")
        # Bob has no unread in Lobby, so G moves to Tech.
        self.ask(alice, "C Lobby")
        self.advance(11000)
        self.assertIn("#10 alice: tech hello", self.text(bob, "G"))
        self.assertIn("Current room: Tech", self.text(bob, "WHOAMI"))

        self.ask(alice, "C Tech")
        self.ask(alice, "E tech two")
        self.ask(alice, ".")
        self.assertIn("#11 alice: tech two", self.text(bob, "N"))
        self.ask(alice, "E tech three")
        self.ask(alice, ".")
        self.assertIn("Skipped to latest message (1 unread skipped).",
                      self.text(bob, ".FF"))
        self.assertEqual(self.ask(bob, "N"), ["No new messages in Tech."])

        # Paging K through a list that does not fit in one frame.
        for name in ("Alpha", "Beta", "Gamma", "Delta", "Epsilon", "Zeta"):
            self.ask(alice, ".C %s" % name)
        first = self.ask(alice, "K")
        self.assertIn("press K again for next page", "\n".join(first))
        for part in first:
            self.assertLessEqual(len(part.encode()), 156)
        pages = [first]
        for _ in range(5):
            nxt = self.ask(alice, "K")
            pages.append(nxt)
            for part in nxt:
                self.assertLessEqual(len(part.encode()), 156)
            if "press K again" not in "\n".join(nxt):
                break
        all_pages = "\n".join("\n".join(p) for p in pages)
        self.assertIn("Beta", all_pages)
        self.assertIn("Zeta", all_pages)

        # Room deletion protects built-ins and removes custom rooms.
        self.assertEqual(self.ask(alice, ".DR Lobby"),
                         ["Error: Cannot delete system room 'Lobby'."])
        self.assertEqual(self.ask(alice, ".DR Tech"), ["Room 'Tech' deleted."])
        self.assertEqual(self.ask(alice, "C Tech"),
                         ["Error: Room 'Tech' not found."])


class BbsComposeFlowTests(BbsTestBase):
    def test_prompt_compose_mail_prompt_and_reading_delete(self):
        alice = self.register("alice")
        bob = self.register_validated("bob")
        self.clear_mail(alice)
        self.clear_mail(bob)

        self.assertEqual(self.ask(alice, "E"),
                         ["Enter your message for Lobby:"])
        self.assertEqual(self.ask(alice, "prompt body"),
                         ["prompt body\nType . to send, C to cancel"])
        self.assertEqual(self.ask(alice, "."), ["Message posted."])
        self.assertIn("#3 alice: prompt body", self.text(alice, "N"))

        self.assertEqual(self.ask(bob, "C Lobby")[0],
                         "Now in: Lobby (1 new). Type N to read.")
        self.assertEqual(self.ask(bob, "E"),
                         ["Enter your message for Lobby:"])
        self.assertEqual(self.ask(bob, "bob prompt"),
                         ["bob prompt\nType . to send, C to cancel"])
        self.assertEqual(self.ask(bob, "."), ["Message posted."])
        self.assertIn("#4 bob: bob prompt", self.text(bob, "N"))
        self.assertEqual(self.ask(bob, "F 4"),
                         ["#4 bob: bob prompt\nR - Previous  E - Reply"])
        self.assertEqual(self.ask(bob, "D"), ["Message #4 deleted."])
        self.assertIn("#4 is not available; showing #3.",
                      "\n".join(self.ask(bob, "R 4")))
        self.ask(bob, "X")

        self.assertEqual(self.ask(bob, "M")[0][:8], "Now in: ")
        self.assertEqual(self.ask(bob, "E"), ["Enter recipient username:"])
        self.assertEqual(self.ask(bob, "nobody"),
                         ["User 'nobody' not found. Enter recipient username:"])
        self.assertEqual(self.ask(bob, "alice"), ["Enter your message:"])
        self.assertEqual(self.ask(bob, "prompt mail"),
                         ["To alice: prompt mail\nType . to send, C to cancel"])
        self.assertEqual(self.ask(bob, "."), ["Mail sent to alice."])
        alice_mail = self.text(alice, "M") + "\n" + self.text(alice, "N")
        self.assertIn("[DM->alice] bob: prompt mail", alice_mail)
        self.assertNotIn("New user registered", alice_mail)


class BbsMailProfileBlockTests(BbsTestBase):
    def test_mail_reply_profile_password_and_blocking(self):
        alice = self.register("alice")
        bob = self.register_validated("bob", "pass5678")
        self.clear_mail(alice)
        self.clear_mail(bob)

        self.assertEqual(self.ask(bob, "M")[0][:8], "Now in: ")
        self.assertEqual(
            self.ask(bob, "E @alice Hi Alice"),
            ["To alice: Hi Alice\nType . to send, C to cancel"],
        )
        self.assertEqual(self.ask(bob, "."), ["Mail sent to alice."])

        note = self.ask(alice, "H")
        self.assertIn("You have 1 unread message. Reply 'M' to read.",
                      "\n".join(note))
        self.assertIn("Now in: Mail (1 new). Type N to read.",
                      self.text(alice, "M"))
        mail_new = self.text(alice, "N")
        self.assertIn("[DM->alice] bob: Hi Alice", mail_new)

        # Reply from reading mode, newest first.
        self.ask(alice, "R")
        reading = self.ask(alice, "R")
        self.assertIn("[DM->alice] bob: Hi Alice", "\n".join(reading))
        self.assertEqual(
            self.ask(alice, "E Sounds good"),
            ["To bob: Sounds good\nType . to send, C to cancel"],
        )
        self.assertEqual(self.ask(alice, "."), ["Mail sent to bob."])

        bob_new = self.text(bob, "N")
        self.assertIn("[DM->bob] alice: Sounds good", bob_new)
        self.assertNotIn("New user registered", bob_new)

        # Profile.
        self.assertEqual(
            self.ask(alice, "PROFILE"),
            ["Enter your new display name (- to clear, CANCEL to abort):"],
        )
        self.assertEqual(self.ask(alice, "Alice A"),
                         ["Display name updated."])
        self.assertIn("Name: Alice A", self.text(alice, "WHOIS alice"))
        self.ask(alice, "PROFILE")
        self.assertEqual(self.ask(alice, "-"), ["Display name updated."])
        self.assertNotIn("Name:", self.text(alice, "WHOIS alice"))

        # Password change.
        self.assertEqual(self.ask(alice, "PASSWD"), ["Current password:"])
        self.assertEqual(self.ask(alice, "pass1234"),
                         ["New password (min 8 characters):"])
        self.assertEqual(self.ask(alice, "short"),
                         ["Too short (min 8 characters). New password:"])
        self.assertEqual(self.ask(alice, "newpass99"), ["Confirm new password:"])
        self.assertEqual(self.ask(alice, "mismatch"),
                         ["Passwords don't match. New password:"])
        self.assertEqual(self.ask(alice, "newpass99"), ["Confirm new password:"])
        self.assertEqual(self.ask(alice, "newpass99"),
                         ["Password changed successfully."])
        self.ask(alice, "Q")
        self.assertIn("Error: Login failed.", self.text(alice, "LOGIN alice pass1234"))
        self.assertIn("Welcome, alice.", "\n".join(self.ask(alice, "LOGIN alice newpass99")))

        # Blocking hides messages, advances the read pointer, and reports catch-up.
        self.ask(alice, "C Lobby")
        self.ask(alice, ".FF")
        self.ask(bob, "C Lobby")
        self.ask(bob, "E before block")
        self.assertEqual(self.ask(bob, "."), ["Message posted."])
        self.assertIn("#", self.text(alice, "N"))
        self.assertEqual(self.ask(alice, "B bob"), ["'bob' is now blocked."])
        self.assertEqual(self.ask(alice, "B +bob"), ["'bob' is already blocked."])
        self.ask(bob, "E hidden one")
        self.ask(bob, ".")
        self.ask(bob, "E hidden two")
        self.ask(bob, ".")
        self.assertEqual(self.ask(alice, "N"), ["No new messages in Lobby."])
        unblock = self.text(alice, "B -bob")
        self.assertIn("'bob' is no longer blocked.", unblock)
        self.assertIn("2 earlier messages of theirs stayed hidden", unblock)
        match = re.search(r"F (\d+) to read from the oldest", unblock)
        self.assertIsNotNone(match, unblock)
        oldest = int(match.group(1))
        self.assertIn("hidden one", self.text(alice, "F %d" % oldest))
        self.ask(alice, "X")
        self.assertEqual(self.ask(alice, "B -bob"), ["'bob' is not currently blocked."])
        self.assertEqual(self.ask(alice, "B alice"), ["Error: You cannot block yourself."])
        self.assertEqual(self.ask(alice, "B nobody"), ["Error: User not found."])


class BbsAdminTests(BbsTestBase):
    def test_user_admin_levels_timeout_and_password_reset(self):
        alice = self.register("alice")
        bob = self.register_validated("bob", "pass5678")
        self.clear_mail(alice)
        self.clear_mail(bob)
        charlie = self.register("charlie", "pass9999")

        self.assertIn("charlie", self.text(alice, "PENDING"))
        online = self.text(alice, "W")
        self.assertIn("Online (3 users):", online)
        self.assertIn("alice [sysop]", online)
        self.assertIn("bob [user]", online)
        self.assertIn("charlie [unvalidated]", online)

        users = self.text(alice, "U")
        self.assertIn("Users (active, 3):", users)
        self.assertIn("alice [sysop]", users)
        self.assertEqual(self.ask(bob, "U all"),
                         ["Error: Sysop access required for that filter."])
        self.assertEqual(self.ask(bob, "SEARCH al"),
                         ["Error: Aide access required."])
        self.assertEqual(self.ask(bob, "BAN alice"),
                         ["Error: Aide access required."])

        self.assertEqual(self.ask(alice, "TIMEOUT bob 9"),
                         ["Error: Usage: TIMEOUT <user> <days> (1-5)."])

        # Promote to Aide: moderation commands work and live level updates apply.
        self.assertEqual(self.ask(alice, ".EU bob"),
                         ["Editing user 'bob'. New display name ('-' to keep, 'clear' to clear):"])
        self.assertEqual(self.ask(alice, "Bobby"),
                         ["Permission level? unvalidated/user/aide/sysop ('-' to keep):"])
        self.assertEqual(self.ask(alice, "aide"), ["User 'bob' updated."])
        whois = self.text(alice, "WHOIS bob")
        self.assertIn("User: bob", whois)
        self.assertIn("Level: aide  Status: active", whois)
        self.assertIn("Name: Bobby", whois)
        self.assertIn("Online (1 session)", whois)
        self.assertEqual(self.ask(bob, "WHOAMI"),
                         ["Logged in as bob (aide). Current room: Lobby"])
        self.assertIn("charlie [unval]", self.text(bob, "SEARCH char"))
        self.assertIn("charlie", self.text(bob, "PENDING"))
        aide_rooms = self.text(bob, "K")
        self.assertIn("Aides", aide_rooms)
        self.assertNotIn("Sysop", aide_rooms)
        self.assertNotIn("System", aide_rooms)
        self.assertEqual(self.ask(bob, "BAN alice"),
                         ["Error: Cannot ban 'alice' - equal or higher permission tier."])
        self.assertEqual(self.ask(bob, ".C BadRoom"),
                         ["Error: Sysop access required."])
        self.assertEqual(self.ask(bob, ".EU alice"),
                         ["Error: Cannot edit 'alice' - equal or higher permission tier."])
        self.assertEqual(self.ask(bob, "UNBAN alice"),
                         ["Error: Sysop access required."])
        self.assertEqual(self.ask(alice, ".EU alice"),
                         ["Error: Use PROFILE to change your own account."])

        # Sysop restrictions and live demotion.
        self.assertEqual(self.ask(alice, ".SYSOP alice"),
                         ["Error: You can't change your own level."])
        self.assertEqual(self.ask(alice, ".AIDE bob"),
                         ["Error: 'bob' is already aide."])
        self.assertEqual(self.ask(alice, ".USER bob"), ["'bob' is now user."])
        self.assertEqual(self.ask(bob, "WHOAMI"),
                         ["Logged in as bob (user). Current room: Lobby"])

        # Suspension and unban.
        self.assertEqual(self.ask(alice, "TIMEOUT bob 2"),
                         ["'bob' has been suspended for 2 day(s)."])
        self.assertIn("Welcome to BBS!", "\n".join(self.ask(bob, "H")))
        self.assertEqual(
            self.ask(bob, "LOGIN bob pass5678"),
            ["Error: You have been suspended for 2 more day(s)."],
        )
        banned = self.text(alice, "U banned")
        self.assertIn("Users (banned, 1):", banned)
        self.assertIn("bob [user]", banned)
        self.assertIn("Users (all, 3):", self.text(alice, "U all"))
        self.assertEqual(self.ask(alice, "UNBAN bob"), ["'bob' has been unbanned."])
        self.advance(11000)
        self.assertIn("Welcome, bob.", "\n".join(self.ask(bob, "LOGIN bob pass5678")))

        # .PW temporary password forces a change at next login.
        reset = self.text(alice, ".PW bob")
        match = re.search(r"Temporary password for 'bob': ([0-9A-F]{10})", reset)
        self.assertIsNotNone(match, reset)
        temp = match.group(1)
        self.ask(bob, "Q")
        forced = self.ask(bob, "LOGIN bob %s" % temp)
        self.assertIn("Your password was reset by an operator.", "\n".join(forced))
        self.assertIn("Choose a new password (min 8 characters):", "\n".join(forced))
        self.assertEqual(
            self.ask(bob, "short"),
            ["Too short (min 8 characters). Choose a new password:"],
        )
        self.assertEqual(self.ask(bob, "newpass99"), ["Confirm new password:"])
        self.assertEqual(
            self.ask(bob, "otherpass"),
            ["Passwords don't match. Choose a new password:"],
        )
        self.assertEqual(self.ask(bob, "newpass99"), ["Confirm new password:"])
        self.assertIn("Welcome, bob.", "\n".join(self.ask(bob, "newpass99")))
        self.ask(bob, "Q")
        self.assertIn("Error: Login failed.", self.text(bob, "LOGIN bob %s" % temp))
        self.assertIn("Welcome, bob.", "\n".join(self.ask(bob, "LOGIN bob newpass99")))

        # Delete purges the account and frees the username and slot.
        self.assertEqual(self.ask(alice, ".DU charlie"), ["'charlie' has been deleted."])
        self.assertEqual(self.ask(charlie, "H")[0][:3], "Wel")
        self.assertEqual(self.ask(charlie, "LOGIN charlie pass9999"), ["Error: Login failed."])
        self.assertIn("Welcome, charlie.", "\n".join(self.ask(charlie, "REGISTER charlie pass9999")))
        self.assertIn(
            "Error: Cannot delete 'alice' - equal or higher permission tier.",
            self.text(alice, ".DU alice"),
        )

    def test_rooms_access_policy_guest_room_and_limits(self):
        alice = self.register("alice")
        bob = self.register_validated("bob")

        self.assertEqual(self.ask(alice, ".C Tech")[0], "Room 'Tech' created (id=6).")
        self.assertEqual(self.ask(alice, ".C Lobby"),
                         ["Error: Room 'Lobby' already exists."])
        self.assertIn("Now in: Tech", self.text(alice, "C Tech"))
        self.assertEqual(self.ask(alice, ".ER"),
                         ["Room name ('-' to keep):"])
        self.assertEqual(self.ask(alice, "-"),
                         ["Room description ('-' to keep, 'clear' to clear):"])
        self.assertEqual(self.ask(alice, "Tech talk"),
                         ["Read-only room? yes/no ('-' to keep):"])
        self.assertEqual(self.ask(alice, "no"),
                         ["Minimum level? unvalidated/user/aide/sysop ('-' to keep):"])
        self.assertEqual(self.ask(alice, "user"),
                         ["Read order? oldest/newest ('-' to keep):"])
        self.assertEqual(self.ask(alice, "newest"), ["Room 'Tech' updated."])
        self.assertIn("Now in: Tech", self.text(bob, "C Tech"))
        self.ask(alice, ".ER")
        # Custom room prompts: name, desc, readonly, min, order.
        self.assertEqual(self.ask(alice, "-"),
                         ["Room description ('-' to keep, 'clear' to clear):"])
        self.assertEqual(self.ask(alice, "-"),
                         ["Read-only room? yes/no ('-' to keep):"])
        self.assertEqual(self.ask(alice, "-"),
                         ["Minimum level? unvalidated/user/aide/sysop ('-' to keep):"])
        self.assertEqual(self.ask(alice, "aide"),
                         ["Read order? oldest/newest ('-' to keep):"])
        self.assertEqual(self.ask(alice, "-"), ["Room 'Tech' updated."])
        self.ask(alice, "C Lobby")
        self.ask(bob, "C Lobby")
        self.assertEqual(self.ask(bob, "C Tech"),
                         ["Error: You don't have permission to enter 'Tech'."])

        # Open access drops verification, close access restores it.
        self.assertEqual(
            self.ask(alice, "OPENACCESS"),
            ["Open access enabled. New registrations no longer require verification."],
        )
        dave = self.add_client("dave")
        self.assertIn("Welcome, dave.", "\n".join(self.ask(dave, "REGISTER dave pass1234")))
        self.assertIn("Rooms:", self.text(dave, "K"))
        self.assertIn(
            "Verification requirement restored. New accounts must be validated.",
            self.text(alice, "CLOSEACCESS"),
        )
        self.assertEqual(self.ask(dave, "K"), [PENDING])

        # Guest room confines unvalidated users to that room.
        self.assertEqual(self.ask(alice, "GUESTROOM Guests"), ["Guest room set to 'Guests'."])
        erin = self.add_client("erin")
        self.assertIn("Welcome, erin.", "\n".join(self.ask(erin, "REGISTER erin pass1234")))
        self.assertIn("Logged in as erin (unvalidated). Current room: Guests",
                      self.text(erin, "WHOAMI"))
        rooms = self.text(erin, "K")
        self.assertIn("Guests", rooms)
        self.assertNotIn("Lobby", rooms)
        self.assertEqual(self.ask(erin, "C Lobby"),
                         ["You must be verified to access that room."])
        self.assertEqual(self.ask(erin, "M"),
                         ["Error: You don't have permission to enter 'Mail'."])
        self.assertEqual(self.ask(erin, "E hello guests"),
                         ["hello guests\nType . to send, C to cancel"])
        self.assertEqual(self.ask(erin, "."), ["Message posted."])
        self.assertIn("hello guests", self.text(erin, "N"))
        self.assertIn("'erin' validated. Account is now active.",
                      self.text(alice, "V erin"))
        self.assertIn("Now in: Lobby", self.text(erin, "C Lobby"))
        self.assertEqual(self.ask(alice, "GUESTROOM OFF"), ["Guest room disabled."])

        # Rooms cannot exceed the configured cap; built-ins are protected.
        self.mod.MAX_ROOMS = 7
        self.assertEqual(self.ask(alice, ".C Overfull"),
                         ["Error: Room limit reached (max 7)."])
        self.assertEqual(self.ask(alice, ".DR System"),
                         ["Error: Cannot delete system room 'System'."])
        self.ask(alice, "C Tech")
        self.assertEqual(self.ask(alice, ".DR Tech"), ["Room 'Tech' deleted."])


class BbsStorageAndOnboardingTests(BbsTestBase):
    def test_message_account_block_caps_and_contact_auto_add_prune(self):
        alice = self.register("alice")
        bob = self.register_validated("bob")
        self.ask(alice, "M")
        self.ask(alice, ".FF")
        self.ask(alice, "C Lobby")
        self.ask(bob, "M")
        self.ask(bob, ".FF")
        self.ask(bob, "C Lobby")

        # Room message cap keeps the newest messages.
        self.mod.MAX_ROOM_MESSAGES = 3
        for i in range(1, 5):
            self.ask(alice, "E msg %d" % i)
            self.ask(alice, ".")
        room_path = os.path.join(self.data_dir, "msgs", "1.json")
        with open(room_path, "r") as f:
            stored = json.load(f)
        self.assertEqual([m["body"] for m in stored], ["msg 2", "msg 3", "msg 4"])

        # Mail cap likewise keeps the newest mail.
        self.mod.MAX_MAIL_MESSAGES = 2
        for i in range(1, 4):
            self.ask(bob, "M")
            self.ask(bob, "E @alice mail %d" % i)
            self.ask(bob, ".")
        mail_path = os.path.join(self.data_dir, "msgs", "2.json")
        with open(mail_path, "r") as f:
            stored = json.load(f)
        self.assertEqual(len(stored), 2)
        self.assertEqual(stored[-1]["body"], "mail 3")

        # Block list cap and account cap.
        charlie = self.register("charlie", "pass9999")
        self.clear_mail(alice)
        self.mod.MAX_BLOCKS = 1
        self.assertEqual(self.ask(alice, "B bob"), ["'bob' is now blocked."])
        self.assertEqual(self.ask(alice, "B charlie"),
                         ["Error: Block list is full (max 1)."])
        self.mod.MAX_USERS = 3
        dave = self.add_client("dave")
        self.assertIn(
            "Error: This BBS is full (max 3 accounts).",
            self.text(dave, "REGISTER dave pass1234"),
        )
        self.ask(alice, ".DU charlie")
        self.advance(11000)
        self.assertIn("Welcome, dave.", "\n".join(self.ask(dave, "REGISTER dave pass1234")))

        # A chat advert is auto-added to the contact table.
        erin = mesh.Companion("erin", port=None, ble=False)
        erin.add_contact("bbs", self.node.pubkey)
        self.assertIsNone(self.node.contact_find(erin.pubkey))
        erin.send_advert()
        self.dev.run_for(2000, step_ms=20)
        self.assertIsNotNone(self.node.contact_find(erin.pubkey))
        erin.runtime.messaging.clear_inbox()
        erin.send_dm("bbs", "H")
        self.dev.run_for(1500, step_ms=20)
        reply = []
        while True:
            msg = erin.runtime.next_message()
            if msg is None:
                break
            reply.append(msg.text)
        self.assertIn("Welcome to BBS!", "\n".join(reply))

        # Fill the contact table, then ensure a new chat advert prunes the
        # oldest non-account contact and keeps the account's bound contact.
        runtime = self.node.runtime
        # Make Alice a protected account contact via the stored credential.
        alice_pub_hex = self.clients["alice"].pubkey.hex()
        self.assertIn(alice_pub_hex, self.manager.state["creds"])
        existing = {c.pubkey for c in self.node.contacts()}
        idx = 0
        while len(self.node.contacts()) < self.mod.MAX_CONTACTS:
            pub = (b"\xEE" + idx.to_bytes(31, "big")) if idx < 2 ** 248 else b""
            idx += 1
            if pub in existing:
                continue
            runtime.backend.contact_add(pub, "old%d" % idx, 1, 0, 1)
            existing.add(pub)
        self.assertEqual(len(self.node.contacts()), self.mod.MAX_CONTACTS)
        frank = mesh.Companion("frank", port=None, ble=False)
        frank.add_contact("bbs", self.node.pubkey)
        frank.send_advert()
        self.dev.run_for(2000, step_ms=20)
        self.assertIsNotNone(self.node.contact_find(frank.pubkey))
        self.assertIsNotNone(self.node.contact_find(self.clients["alice"].pubkey))
        self.assertEqual(len(self.node.contacts()), self.mod.MAX_CONTACTS)


class BbsWebTests(BbsTestBase):
    @property
    def mgr(self):
        return self.manager

    def dispatch(self, method, path, doc=None, headers=None):
        if doc is None:
            body = b""
        elif isinstance(doc, (bytes, bytearray)):
            body = bytes(doc)
        else:
            body = json.dumps(doc).encode()
        result = self.mgr.dispatch(method, path, body, headers or {})
        out_headers = result[3] if len(result) == 4 else {}
        payload = result[2]
        if hasattr(payload, "read"):
            payload = payload.read()
        return result[0], result[1], payload, out_headers

    def json_call(self, method, path, doc=None, headers=None):
        status, ctype, payload, out_headers = self.dispatch(
            method, path, doc, headers
        )
        self.assertEqual(ctype, "application/json", payload)
        return status, json.loads(payload), out_headers

    def login(self, password="secret-pass-1"):
        mesh.auth.set_password(password)
        status, doc, headers = self.json_call(
            "POST", "/api/session", {"password": password}
        )
        self.assertEqual(status, 200, doc)
        token = doc["token"]
        self.assertIn("Set-Cookie", headers)
        return {"cookie": "mcmpy_session=" + token}

    def validate_via_dm(self, name):
        alice = self.clients.get("alice")
        if alice is None:
            alice = self.register("alice")
        self.ask(alice, "V %s" % name)

    def find_user(self, snapshot, name):
        for item in snapshot["users"]:
            if item["name"] == name:
                return item
        self.fail("user not found: " + name)

    def test_assets_are_offline_served_with_etags_and_packaged(self):
        status, ctype, body, headers = self.dispatch("GET", "/")
        self.assertEqual(status, 200)
        self.assertEqual(ctype, "text/html")
        self.assertIn(b"mcmpy BBS", body)
        self.assertIn(b"/mcmpy-ui.css", body)
        self.assertIn(b"/mcmpy-ui.js", body)
        self.assertIn(b"/style.css", body)
        self.assertIn(b"/app.js", body)
        self.assertIn(b"Return to manager", body)
        self.assertEqual(headers["Cache-Control"], "public, no-cache")
        self.assertIn("ETag", headers)
        status, _ctype, body304, headers304 = self.dispatch(
            "GET", "/", headers={"if-none-match": headers["ETag"]}
        )
        self.assertEqual(status, 304)
        self.assertEqual(body304, b"")
        self.assertEqual(headers304["ETag"], headers["ETag"])

        status, ctype, body, _ = self.dispatch("GET", "/style.css")
        self.assertEqual(status, 200)
        self.assertEqual(ctype, "text/css")
        self.assertIn(b".room-layout", body)
        self.assertIn(b".data-table", body)
        shared = self.dispatch("GET", "/mcmpy-ui.js")
        self.assertEqual(shared[0], 200)
        shared_body = gzip.decompress(shared[2]) if shared[2][:2] == b"\x1f\x8b" else shared[2]
        self.assertIn(b'credentials: "same-origin"', shared_body)
        self.assertIn(b"/api/session", shared_body)
        status, _ctype, js, _ = self.dispatch("GET", "/app.js")
        self.assertEqual(status, 200)
        self.assertNotIn(b"Access and sign-in", js)
        self.assertNotIn(b"settings-logout", js)
        self.assertNotIn(b"Access and sign-in", self.dispatch("GET", "/")[2])
        self.assertIn(b".mail-note", body)
        status, ctype, body, _ = self.dispatch("GET", "/app.js")
        self.assertEqual(status, 200)
        self.assertEqual(ctype, "application/javascript")
        self.assertIn(b"McmpyUI", body)
        self.assertIn(b"/api/rooms/", body)
        self.assertIn(b"Mail contents are hidden here", body)
        self.assertNotIn(b"sessionStorage", body)
        self.assertNotIn(b"http://", body.lower())
        self.assertNotIn(b"https://", body.lower())
        status, ctype, body, _ = self.dispatch("GET", "/favicon.svg")
        self.assertEqual(status, 200)
        self.assertEqual(ctype, "image/svg+xml")
        status, ctype, body, _ = self.dispatch("GET", "/fonts/instrument-sans.woff2")
        self.assertEqual(status, 200)
        self.assertEqual(ctype, "font/woff2")
        self.assertEqual(body[:4], b"wOF2")
        for path in ("/index.html", "/style.css", "/app.js"):
            _s, _ct, payload, _h = self.dispatch("GET", path)
            self.assertNotIn(b"http://", payload.lower())
            self.assertNotIn(b"https://", payload.lower())

        from mcmpy import _apps

        app_dir = os.path.join(ROOT, "apps", "bbs")
        manifest = _apps.validate_manifest(_apps.load_manifest(app_dir), "bbs")
        self.assertEqual(manifest["entry"], "main")
        self.assertEqual(manifest["version"], "2.1.0")
        paths = {item["path"]: item for item in manifest["files"]}
        for required in (
            "__init__.py", "main.py", "index.html", "style.css", "app.js",
            "favicon.svg", "fonts/instrument-sans.woff2",
            "fonts/plex-mono-400.woff2", "fonts/plex-mono-500.woff2",
            "fonts/LICENSE-instrument-sans.txt", "fonts/LICENSE-ibm-plex-mono.txt",
        ):
            self.assertIn(required, paths)
        for compressed in ("index.html", "style.css", "app.js"):
            self.assertTrue(paths[compressed].get("compress"))

    def test_shared_auth_sessions_lockout_and_open_access(self):
        status, snap, _ = self.json_call("GET", "/api/state")
        self.assertEqual(status, 200)
        self.assertTrue(snap["open_access"])
        self.assertFalse(snap["password_set"])
        status, doc, _ = self.json_call(
            "POST", "/api/security", {"password": "secret-pass-1"}
        )
        self.assertEqual(status, 400, doc)

        mesh.auth.set_password("secret-pass-1")
        self.assertEqual(self.dispatch("GET", "/api/state")[0], 401)
        self.assertEqual(self.dispatch("GET", "/api/events")[0], 401)
        self.assertEqual(self.dispatch("GET", "/")[0], 200)
        self.assertEqual(self.dispatch("GET", "/api/session")[1], "application/json")
        status, doc, _ = self.json_call("GET", "/api/session")
        self.assertTrue(doc["auth_required"])
        self.assertFalse(doc["authenticated"])

        status, doc, headers = self.json_call(
            "POST", "/api/session", {"password": "wrong-password"}
        )
        self.assertEqual(status, 401)
        for _ in range(4):
            self.json_call("POST", "/api/session", {"password": "wrong-password"})
        status, doc, _ = self.json_call(
            "POST", "/api/session", {"password": "wrong-password"}
        )
        self.assertEqual(status, 401)
        self.assertIn("Too many", doc["error"])
        mesh.clock.adjust(31)
        cookie_headers = self.login("secret-pass-1")
        status, snap, _ = self.json_call("GET", "/api/state", headers=cookie_headers)
        self.assertEqual(status, 200)
        self.assertTrue(snap["password_set"])
        self.assertFalse(snap["open_access"])
        status, doc, _ = self.json_call("GET", "/api/session", headers=cookie_headers)
        self.assertTrue(doc["authenticated"])
        self.assertEqual(doc["expires_in_s"], 43200)

        token = cookie_headers["cookie"].split("=", 1)[1]
        status, snap, _ = self.json_call(
            "GET", "/api/state", headers={"authorization": "Bearer " + token}
        )
        self.assertEqual(status, 200)
        status, _doc, out_headers = self.json_call(
            "DELETE", "/api/session", headers=cookie_headers
        )
        self.assertEqual(status, 200)
        self.assertIn("Max-Age=0", out_headers["Set-Cookie"])

        # Changing the shared password invalidates old sessions.
        old_headers = cookie_headers
        mesh.auth.set_password("secret-pass-2")
        self.assertEqual(self.dispatch("GET", "/api/state", headers=old_headers)[0], 401)
        new_headers = self.login("secret-pass-2")
        self.assertEqual(self.dispatch("GET", "/api/state", headers=new_headers)[0], 200)

        # Sessions expire after twelve idle hours.
        current = int(mesh.clock.now_seconds())
        mesh.clock.set_unix(current + 12 * 3600 + 1)
        self.assertEqual(self.dispatch("GET", "/api/state", headers=new_headers)[0], 401)
        mesh.auth.clear_password()
        self.assertEqual(self.dispatch("GET", "/api/state")[0], 200)

    def test_snapshot_redacts_secrets_and_hides_mail_contents(self):
        alice = self.register("alice", "alice-secret-123")
        bob = self.register("bob", "bob-secret-123")
        self.ask(alice, "V bob")
        self.ask(bob, "N")
        self.ask(alice, "E public hello")
        self.ask(alice, ".")
        self.ask(alice, "M")
        self.assertEqual(self.ask(alice, "E @bob top secret mail")[0][:7], "To bob:")
        self.assertEqual(self.ask(alice, "."), ["Mail sent to bob."])
        # Leave a draft body in Bob's RAM session. It must never reach the API.
        self.ask(bob, "E")
        self.ask(bob, "draft secret body")
        headers = self.login()

        status, snap, _ = self.json_call("GET", "/api/state", headers=headers)
        self.assertEqual(status, 200)
        text = json.dumps(snap)
        for leaked in (
            "alice-secret-123", "bob-secret-123", "top secret mail",
            "draft secret body", alice.pubkey.hex(), bob.pubkey.hex(),
        ):
            self.assertNotIn(leaked, text)
        for key in ("pw", "salt", "creds", "wdata", "workflow"):
            self.assertNotIn('"' + key + '"', text)
        for user in snap["users"]:
            self.assertEqual(
                set(user.keys()),
                {
                    "id", "name", "display", "level", "level_name", "status",
                    "until", "remaining_days", "joined", "last_login",
                    "must_change", "blocks", "online",
                },
            )
        for item in snap["sessions"]:
            self.assertEqual(
                set(item.keys()),
                {
                    "user", "display", "level", "level_name", "anonymous",
                    "status", "room_id", "room", "state", "idle_ms", "queued",
                },
            )
        self.assertTrue(any(s["user"] == "bob" and s["state"] == "Writing" for s in snap["sessions"]))
        self.assertIn("Private Mail sent", [a["text"] for a in snap["activity"]])

        mail_room = [r for r in snap["rooms"] if r["is_mail"]][0]
        mail_count = mail_room["message_count"]
        self.assertGreaterEqual(mail_count, 1)
        status, doc, _ = self.json_call(
            "GET", "/api/rooms/2/messages", headers=headers
        )
        self.assertEqual(status, 403)
        self.assertIn("hidden", doc["error"])
        status, doc, _ = self.json_call(
            "DELETE", "/api/rooms/2/messages/1", headers=headers
        )
        self.assertEqual(status, 403)
        # Mail count is unchanged by the rejected deletion.
        status, snap, _ = self.json_call("GET", "/api/state", headers=headers)
        self.assertEqual(
            [r for r in snap["rooms"] if r["is_mail"]][0]["message_count"],
            mail_count,
        )

        # Public messages are readable, but Mail bodies never appear in SSE.
        status, lobby, _ = self.json_call(
            "GET", "/api/rooms/1/messages", headers=headers
        )
        self.assertEqual(status, 200)
        self.assertEqual(lobby["messages"][0]["body"], "public hello")
        status, ctype, payload, _ = self.dispatch(
            "GET", "/api/events?since=0", headers=headers
        )
        self.assertEqual(status, 200)
        self.assertEqual(ctype, "text/event-stream")
        self.assertIn(b"event: state", payload)
        self.assertIn(b"event: activity", payload)
        for leaked in (b"top secret mail", b"draft secret body", b"alice-secret-123", b"bob-secret-123"):
            self.assertNotIn(leaked, payload)

    def test_room_api_mutations_and_dm_interoperability(self):
        alice = self.register("alice")
        headers = self.login()

        status, doc, _ = self.json_call(
            "POST",
            "/api/rooms",
            {
                "name": "Tech",
                "description": "Tech talk",
                "read_only": False,
                "min_level": 10,
                "read_order": "newest",
            },
            headers=headers,
        )
        self.assertEqual(status, 200, doc)
        tech = doc["room"]
        self.assertEqual(tech["name"], "Tech")
        self.assertEqual(tech["read_order"], "newest")
        self.assertFalse(tech["builtin"])
        rid = tech["id"]
        self.assertIn("Tech", [r["name"] for r in doc["state"]["rooms"]])

        status, doc, _ = self.json_call(
            "PUT",
            "/api/rooms/%d" % rid,
            {
                "name": "TechTalk",
                "description": "Updated",
                "read_only": True,
                "min_level": 0,
                "read_order": "oldest",
            },
            headers=headers,
        )
        self.assertEqual(status, 200, doc)
        self.assertEqual(doc["room"]["name"], "TechTalk")
        self.assertTrue(doc["room"]["read_only"])
        self.assertEqual(doc["room"]["min_level"], 0)
        self.assertEqual(doc["room"]["read_order"], "oldest")

        # Built-in restrictions and validation.
        status, doc, _ = self.json_call(
            "PUT", "/api/rooms/1", {"name": "Lobby2"}, headers=headers
        )
        self.assertEqual(status, 400)
        self.assertIn("Built-in", doc["error"])
        status, doc, _ = self.json_call(
            "PUT", "/api/rooms/2", {"read_order": "newest"}, headers=headers
        )
        self.assertEqual(status, 400)
        self.assertIn("Mail", doc["error"])
        status, doc, _ = self.json_call(
            "DELETE", "/api/rooms/1", headers=headers
        )
        self.assertEqual(status, 400)
        self.assertIn("Cannot delete", doc["error"])
        status, doc, _ = self.json_call(
            "POST", "/api/rooms", {"name": "BadLevel", "min_level": 70}, headers=headers
        )
        self.assertEqual(status, 400)
        status, doc, _ = self.json_call(
            "POST", "/api/rooms", {"name": "TechTalk"}, headers=headers
        )
        self.assertEqual(status, 400)
        self.assertIn("already exists", doc["error"])

        # Make the room writable again, post over DM, then moderate via HTTP.
        self.json_call(
            "PUT", "/api/rooms/%d" % rid, {"read_only": False}, headers=headers
        )
        self.assertIn("Now in: TechTalk", self.text(alice, "C TechTalk"))
        self.assertEqual(
            self.ask(alice, "E from radio"), ["from radio\nType . to send, C to cancel"]
        )
        self.assertEqual(self.ask(alice, "."), ["Message posted."])
        status, doc, _ = self.json_call(
            "GET", "/api/rooms/%d/messages" % rid, headers=headers
        )
        self.assertEqual(status, 200)
        self.assertEqual(len(doc["messages"]), 1)
        self.assertEqual(doc["messages"][0]["sender"], "alice")
        self.assertEqual(doc["messages"][0]["body"], "from radio")
        message_id = doc["messages"][0]["id"]
        status, doc, _ = self.json_call(
            "DELETE", "/api/rooms/%d/messages/%d" % (rid, message_id), headers=headers
        )
        self.assertEqual(status, 200, doc)
        status, doc, _ = self.json_call(
            "GET", "/api/rooms/%d/messages" % rid, headers=headers
        )
        self.assertEqual(doc["messages"], [])
        self.assertIn("No new messages", self.text(alice, "N"))

        # Room edits and deletions persist and update DM sessions.
        self.assertEqual(self.ask(alice, "C TechTalk")[0], "Now in: TechTalk (no new messages).")
        status, doc, _ = self.json_call(
            "DELETE", "/api/rooms/%d" % rid, headers=headers
        )
        self.assertEqual(status, 200, doc)
        self.assertEqual(doc["deleted"], "TechTalk")
        self.assertNotIn("TechTalk", [r["name"] for r in doc["state"]["rooms"]])
        self.assertFalse(os.path.exists(os.path.join(self.data_dir, "msgs", "%d.json" % rid)))

        # Fill the remaining room slots and verify the hard cap.
        for idx in range(self.mod.MAX_ROOMS - len(doc["state"]["rooms"])):
            status, doc, _ = self.json_call(
                "POST", "/api/rooms", {"name": "Extra%d" % idx}, headers=headers
            )
            self.assertEqual(status, 200, doc)
        status, doc, _ = self.json_call(
            "POST", "/api/rooms", {"name": "TooMany"}, headers=headers
        )
        self.assertEqual(status, 400)
        self.assertIn("Room limit", doc["error"])

    def test_account_api_moderation_passwords_and_last_sysop_guard(self):
        alice = self.register("alice")
        bob = self.register("bob", "bob-pass-123")
        charlie = self.register("charlie")
        headers = self.login()
        status, snap, _ = self.json_call("GET", "/api/state", headers=headers)
        alice_row = self.find_user(snap, "alice")
        bob_row = self.find_user(snap, "bob")
        charlie_row = self.find_user(snap, "charlie")
        self.assertEqual(bob_row["status"], "active")
        self.assertEqual(bob_row["level"], 0)
        # Bob is currently logged in; Charlie too. Validation keeps sessions.
        status, doc, _ = self.json_call(
            "POST", "/api/users/%d/validate" % bob_row["id"], {}, headers=headers
        )
        self.assertEqual(status, 200, doc)
        self.assertIn("validated", doc["message"])
        self.assertIn("Logged in as bob (user)", self.text(bob, "WHOAMI"))

        status, doc, _ = self.json_call(
            "PUT",
            "/api/users/%d" % bob_row["id"],
            {"display_name": "Bobby", "level": 50},
            headers=headers,
        )
        self.assertEqual(status, 200, doc)
        bob_row = self.find_user(doc["state"], "bob")
        self.assertEqual(bob_row["display"], "Bobby")
        self.assertEqual(bob_row["level"], 50)
        self.assertEqual(bob_row["level_name"], "aide")
        self.advance(11000)
        self.assertIn("Logged in as bob (aide)", self.text(bob, "WHOAMI"))

        # Invalid updates do not partially apply.
        status, doc, _ = self.json_call(
            "PUT",
            "/api/users/%d" % bob_row["id"],
            {"display_name": "Changed", "level": 999},
            headers=headers,
        )
        self.assertEqual(status, 400, doc)
        bob_row = self.find_user(self.mgr.snapshot(), "bob")
        self.assertEqual(bob_row["display"], "Bobby")

        # Password reset returns a one-time secret and is not logged or stored in snapshots/events.
        status, doc, _ = self.json_call(
            "POST", "/api/users/%d/password-reset" % bob_row["id"], {}, headers=headers
        )
        self.assertEqual(status, 200, doc)
        temp = doc["temp_password"]
        self.assertEqual(len(temp), 10)
        self.assertNotIn(temp, json.dumps(doc["state"]))
        status, events = self.dispatch("GET", "/api/events?since=0", headers=headers)[0:3:2]
        self.assertEqual(status, 200)
        self.assertNotIn(temp.encode(), events)
        self.assertIn("Temporary password reset for 'bob'", [
            a["text"] for a in self.mgr.snapshot()["activity"]
        ])
        self.assertTrue(self.find_user(self.mgr.snapshot(), "bob")["must_change"])
        self.ask(bob, "Q")
        self.assertIn(
            "Your password was reset by an operator. Choose a new password (min 8 characters):",
            "\n".join(self.ask(bob, "LOGIN bob " + temp)),
        )
        self.assertEqual(self.ask(bob, "new-pass-123"), ["Confirm new password:"])
        self.assertIn("Welcome, bob. Type 'H' for commands.", self.text(bob, "new-pass-123"))
        self.assertFalse(self.find_user(self.mgr.snapshot(), "bob")["must_change"])

        # Suspension and ban end live sessions and block login until lifted.
        bob = self.clients["bob"]
        status, doc, _ = self.json_call(
            "POST",
            "/api/users/%d/timeout" % bob_row["id"],
            {"days": 2},
            headers=headers,
        )
        self.assertEqual(status, 200, doc)
        bob_row = self.find_user(doc["state"], "bob")
        self.assertEqual(bob_row["status"], "timeout")
        self.assertEqual(bob_row["remaining_days"], 2)
        self.assertFalse(any(s["user"] == "bob" for s in doc["state"]["sessions"]))
        self.advance(11000)
        self.assertIn(
            "suspended", "\n".join(self.ask(bob, "LOGIN bob new-pass-123"))
        )
        status, doc, _ = self.json_call(
            "POST", "/api/users/%d/unban" % bob_row["id"], {}, headers=headers
        )
        self.assertEqual(status, 200, doc)
        self.assertEqual(self.find_user(doc["state"], "bob")["status"], "active")
        self.advance(11000)
        self.assertIn("Welcome, bob", self.text(bob, "LOGIN bob new-pass-123"))
        status, doc, _ = self.json_call(
            "POST", "/api/users/%d/ban" % bob_row["id"], {}, headers=headers
        )
        self.assertEqual(status, 200, doc)
        self.assertEqual(self.find_user(doc["state"], "bob")["status"], "banned")
        self.advance(11000)
        self.assertIn("Error: Login failed.", self.text(bob, "LOGIN bob new-pass-123"))
        status, doc, _ = self.json_call(
            "POST", "/api/users/%d/unban" % bob_row["id"], {}, headers=headers
        )
        self.assertEqual(status, 200, doc)
        status, doc, _ = self.json_call(
            "POST",
            "/api/users/%d/timeout" % bob_row["id"],
            {"days": 6},
            headers=headers,
        )
        self.assertEqual(status, 400)

        # The last active Sysop cannot be demoted, banned, suspended or deleted.
        for path, method, payload, expected in (
            ("/api/users/%d" % alice_row["id"], "PUT", {"level": 10}, "last Sysop"),
            ("/api/users/%d" % alice_row["id"], "DELETE", None, "last active Sysop"),
            ("/api/users/%d/ban" % alice_row["id"], "POST", {}, "last active Sysop"),
            ("/api/users/%d/timeout" % alice_row["id"], "POST", {"days": 1}, "last active Sysop"),
        ):
            status, doc, _ = self.json_call(method, path, payload, headers=headers)
            self.assertEqual(status, 400, doc)
            self.assertIn(expected, doc["error"])
        # With a second Sysop, web operators can demote the first one.
        status, doc, _ = self.json_call(
            "PUT",
            "/api/users/%d" % bob_row["id"],
            {"level": 100},
            headers=headers,
        )
        self.assertEqual(status, 200, doc)
        self.assertEqual(self.find_user(doc["state"], "bob")["level"], 100)
        status, doc, _ = self.json_call(
            "PUT",
            "/api/users/%d" % alice_row["id"],
            {"level": 10},
            headers=headers,
        )
        self.assertEqual(status, 200, doc)
        self.assertEqual(self.find_user(doc["state"], "alice")["level"], 10)
        status, doc, _ = self.json_call(
            "DELETE", "/api/users/%d" % bob_row["id"], headers=headers
        )
        self.assertEqual(status, 400)
        self.assertIn("last active Sysop", doc["error"])

        # Deleting an account frees its name and session; a deleted user cannot be patched.
        charlie_id = charlie_row["id"]
        status, doc, _ = self.json_call(
            "DELETE", "/api/users/%d" % charlie_id, headers=headers
        )
        self.assertEqual(status, 200, doc)
        self.assertNotIn("charlie", [u["name"] for u in doc["state"]["users"]])
        self.assertFalse(any(s["user"] == "charlie" for s in doc["state"]["sessions"]))
        status, doc, _ = self.json_call(
            "PUT", "/api/users/%d" % charlie_id, {"display_name": "X"}, headers=headers
        )
        self.assertEqual(status, 404)

    def test_policy_guest_room_manual_advert_and_validation(self):
        alice = self.register("alice")
        bob = self.register("bob")
        headers = self.login()

        status, doc, _ = self.json_call(
            "POST", "/api/policy", {"require_verify": False}, headers=headers
        )
        self.assertEqual(status, 200, doc)
        self.assertFalse(doc["state"]["policy"]["require_verify"])
        self.assertIn("Logged in as bob (user)", self.text(bob, "WHOAMI"))
        status, doc, _ = self.json_call(
            "POST", "/api/policy", {"require_verify": True}, headers=headers
        )
        self.assertEqual(status, 200, doc)
        self.assertTrue(doc["state"]["policy"]["require_verify"])

        # Verification rules still apply to sessions; creating a guest room moves unvalidated ones.
        status, doc, _ = self.json_call(
            "POST", "/api/policy", {"guest_room": "Guest Lounge"}, headers=headers
        )
        self.assertEqual(status, 200, doc)
        self.assertEqual(doc["state"]["policy"]["guest_room"], "Guest Lounge")
        guest = [r for r in doc["state"]["rooms"] if r["name"] == "Guest Lounge"][0]
        self.assertEqual(guest["min_level"], 0)
        self.assertEqual(guest["description"], "Guest room")
        bob_session = [s for s in doc["state"]["sessions"] if s["user"] == "bob"][0]
        self.assertEqual(bob_session["room"], "Guest Lounge")
        # Existing guest room name is reused, and clearing it resets guest sessions to Lobby.
        status, doc, _ = self.json_call(
            "POST", "/api/policy", {"guest_room": "Guest Lounge"}, headers=headers
        )
        self.assertEqual(status, 200, doc)
        self.assertEqual(len([r for r in doc["state"]["rooms"] if r["name"] == "Guest Lounge"]), 1)
        status, doc, _ = self.json_call(
            "POST", "/api/policy", {"guest_room": ""}, headers=headers
        )
        self.assertEqual(status, 200, doc)
        self.assertEqual(doc["state"]["policy"]["guest_room"], "")
        bob_session = [s for s in doc["state"]["sessions"] if s["user"] == "bob"][0]
        self.assertEqual(bob_session["room"], "Lobby")

        status, doc, _ = self.json_call(
            "POST", "/api/policy", {"require_verify": "yes"}, headers=headers
        )
        self.assertEqual(status, 400)
        status, doc, _ = self.json_call("POST", "/api/policy", {}, headers=headers)
        self.assertEqual(status, 400)

        # A failed guest-room creation must not change verification policy.
        # Create rooms until full, then attempt a combined policy change that fails as a unit.
        current_rooms = len(self.mgr.state["rooms"])
        for idx in range(self.mod.MAX_ROOMS - current_rooms):
            status, doc, _ = self.json_call(
                "POST", "/api/rooms", {"name": "Full%d" % idx}, headers=headers
            )
            self.assertEqual(status, 200, doc)
        status, doc, _ = self.json_call(
            "POST",
            "/api/policy",
            {"require_verify": False, "guest_room": "NoRoomLeft"},
            headers=headers,
        )
        self.assertEqual(status, 400, doc)
        self.assertTrue(self.mgr.state["policy"]["require_verify"])
        self.assertEqual(self.mgr.state["policy"]["guest_room"], "")

        # Manual advert action calls send_advert(flood=True) and is audited.
        calls = []

        class FakeResult:
            success = True

        def fake_advert(**kwargs):
            calls.append(kwargs)
            return FakeResult()

        self.mgr.node.send_advert = fake_advert
        status, doc, _ = self.json_call("POST", "/api/advert", {}, headers=headers)
        self.assertEqual(status, 200, doc)
        self.assertTrue(doc["success"])
        self.assertEqual(calls, [{"flood": True}])
        self.assertIn("Manual chat advert sent", [
            a["text"] for a in doc["state"]["activity"]
        ])

    def test_activity_sessions_sse_and_clear(self):
        alice = self.register("alice")
        bob = self.register("bob")
        anon = self.add_client("anon")
        self.ask(anon, "H")
        self.ask(alice, "V bob")
        self.ask(alice, "E hello lobby")
        self.ask(alice, ".")
        self.ask(alice, "Q")
        headers = self.login()

        status, snap, _ = self.json_call("GET", "/api/state", headers=headers)
        self.assertEqual(status, 200)
        users = {u["name"]: u for u in snap["users"]}
        self.assertEqual(users["bob"]["online"], 1)
        self.assertEqual(users["alice"]["online"], 0)
        texts = [a["text"] for a in snap["activity"]]
        for expected in (
            "Account registered: alice", "User 'alice' logged in",
            "Account registered: bob", "User 'bob' logged in",
            "User 'bob' validated", "alice posted in Lobby",
            "User 'alice' logged out",
        ):
            self.assertIn(expected, texts)
        self.assertFalse(any(s["user"] == "alice" for s in snap["sessions"]))
        self.assertTrue(any(s["anonymous"] for s in snap["sessions"]))
        self.assertNotIn(anon.pubkey.hex(), json.dumps(snap))
        self.assertNotIn(bob.pubkey.hex(), json.dumps(snap))

        status, doc, _ = self.json_call("GET", "/api/activity", headers=headers)
        self.assertEqual(status, 200)
        self.assertEqual(len(doc["activity"]), len(snap["activity"]))
        before_seq = snap["event_seq"]
        status, doc, _ = self.json_call(
            "POST", "/api/rooms", {"name": "Events"}, headers=headers
        )
        self.assertEqual(status, 200, doc)
        status, ctype, payload, _ = self.dispatch(
            "GET", "/api/events?since=%d" % before_seq, headers=headers
        )
        self.assertEqual(status, 200)
        self.assertIn(b"event: state", payload)
        self.assertIn(b"event: activity", payload)

        # Activity stays bounded and can be cleared without touching core state.
        for idx in range(self.mod.MAX_ACTIVITY + 10):
            self.mgr._record_activity("message", "bounded %d" % idx)
        self.assertLessEqual(len(self.mgr.activity), self.mod.MAX_ACTIVITY)
        status, doc, _ = self.json_call("DELETE", "/api/activity", headers=headers)
        self.assertEqual(status, 200, doc)
        self.assertEqual(doc["state"]["activity"], [])
        self.assertEqual(self.mgr.events[-1]["type"], "activity_cleared")

    def test_http_errors_manager_action_and_server_end_to_end(self):
        headers = self.login()
        self.assertEqual(self.dispatch("GET", "/api/rooms/nope/messages", headers=headers)[0], 404)
        self.assertEqual(self.dispatch("GET", "/api/rooms/99/messages", headers=headers)[0], 404)
        self.assertEqual(self.dispatch("PUT", "/api/rooms/1", b"{bad", headers=headers)[0], 400)
        self.assertEqual(self.dispatch("GET", "/api/not-a-route", headers=headers)[0], 404)
        self.assertEqual(self.dispatch("GET", "/api/rooms", headers=headers)[0], 405)
        status, doc, _ = self.json_call(
            "PUT", "/api/users/999", {"display_name": "X"}, headers=headers
        )
        self.assertEqual(status, 404)

        status, doc, _ = self.json_call("POST", "/api/manager", {}, headers=headers)
        self.assertEqual(status, 200, doc)
        self.assertTrue(self.mgr.pending_manager)
        self.mgr.reboot_now()
        self.assertEqual(self.resets, [True])
        self.assertFalse(self.mgr.pending_manager)
        self.assertFalse(self.mgr.pending_reboot)

        token = headers["cookie"].split("=", 1)[1]
        mgr = self.mgr

        async def run():
            server = await asyncio.start_server(
                lambda r, w: self.mod.handle_client(mgr, r, w), "127.0.0.1", 0
            )
            port = server.sockets[0].getsockname()[1]

            async def request(raw, close_after=True):
                reader, writer = await asyncio.open_connection("127.0.0.1", port)
                writer.write(raw)
                await writer.drain()
                data = await reader.read()
                writer.close()
                return data

            try:
                data = await request(b"GET / HTTP/1.1\r\nHost: x\r\n\r\n")
                self.assertIn(b"200 OK", data)
                self.assertIn(b"mcmpy BBS", data)
                data = await request(b"GET /api/state HTTP/1.1\r\nHost: x\r\n\r\n")
                self.assertIn(b"401 Unauthorized", data)
                authed = (
                    b"GET /api/state HTTP/1.1\r\nHost: x\r\nCookie: mcmpy_session="
                    + token.encode() + b"\r\n\r\n"
                )
                data = await request(authed)
                self.assertIn(b"200 OK", data)
                self.assertIn(b'"open_access": false', data)

                mgr._record_activity("auth", "test event")
                reader, writer = await asyncio.open_connection("127.0.0.1", port)
                writer.write(
                    b"GET /api/events?since=0 HTTP/1.1\r\nHost: x\r\nCookie: mcmpy_session="
                    + token.encode() + b"\r\n\r\n"
                )
                await writer.drain()
                first = await asyncio.wait_for(reader.readline(), 3)
                self.assertIn(b"200 OK", first)
                headers_out = b""
                while True:
                    hline = await asyncio.wait_for(reader.readline(), 3)
                    if hline in (b"\r\n", b"\n", b""):
                        break
                    headers_out += hline
                self.assertIn(b"text/event-stream", headers_out)
                saw_activity = False
                for _ in range(60):
                    line = await asyncio.wait_for(reader.readline(), 3)
                    if line.startswith(b"event: activity"):
                        saw_activity = True
                        break
                self.assertTrue(saw_activity)
                writer.close()
                try:
                    await writer.wait_closed()
                except Exception:
                    pass
            finally:
                server.close()
                try:
                    await asyncio.wait_for(server.wait_closed(), 3)
                except Exception:
                    pass

        asyncio.run(run())

    def test_reload_persists_web_mutations_and_policy(self):
        self.register("alice")
        headers = self.login()
        status, doc, _ = self.json_call(
            "POST", "/api/rooms", {"name": "Persist", "description": "Kept"}, headers=headers
        )
        self.assertEqual(status, 200, doc)
        status, doc, _ = self.json_call(
            "POST", "/api/policy", {"guest_room": "Persist"}, headers=headers
        )
        self.assertEqual(status, 200, doc)
        rid = [r for r in doc["state"]["rooms"] if r["name"] == "Persist"][0]["id"]
        self.reload_bbs()
        headers = self.login()
        status, snap, _ = self.json_call("GET", "/api/state", headers=headers)
        self.assertEqual(status, 200)
        names = [r["name"] for r in snap["rooms"]]
        self.assertIn("Persist", names)
        self.assertEqual(snap["policy"]["guest_room"], "Persist")
        status, msgs, _ = self.json_call(
            "GET", "/api/rooms/%d/messages" % rid, headers=headers
        )
        self.assertEqual(status, 200)
        self.assertEqual(msgs["messages"], [])


class BbsMicroPyCompatTests(unittest.TestCase):
    def test_source_avoids_em_dash_and_has_manifest_entry(self):
        with open(os.path.join(ROOT, "apps", "bbs", "main.py"), "r") as f:
            source = f.read()
        self.assertNotIn("\u2014", source)
        self.assertIn("def setup(app):", source)
        self.assertNotIn("bbs.post", source)
        self.assertNotIn("bbs.clear", source)


if __name__ == "__main__":
    unittest.main()
