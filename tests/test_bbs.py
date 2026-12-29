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
        self.node = self.mod.make_bbs(data_dir=self.data_dir)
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
            session = self.node._bbs.sessions.get(key)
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
        self.node = self.mod.make_bbs(data_dir=self.data_dir)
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
        self.assertIn(alice_pub_hex, self.node._bbs.state["creds"])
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
