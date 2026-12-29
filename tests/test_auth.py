import json
import os
import shutil
import sys
import tempfile
import unittest

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.join(ROOT, "sdk"))

from mcmpy import _config as config_mod  # noqa: E402
from mcmpy import auth, http  # noqa: E402


class AuthServiceTests(unittest.TestCase):
    def setUp(self):
        self._old_root = config_mod._CONFIG_ROOT
        self.tmp = tempfile.mkdtemp(prefix="mcmpy-auth-")
        config_mod._CONFIG_ROOT = self.tmp

    def tearDown(self):
        config_mod._CONFIG_ROOT = self._old_root
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_password_hash_sessions_and_refresh(self):
        self.assertFalse(auth.required())
        self.assertTrue(auth.verify_password("anything"))
        self.assertEqual(auth.issue_session(), "")
        self.assertTrue(auth.status()["open_access"])

        with self.assertRaises(ValueError):
            auth.set_password("short")
        self.assertTrue(auth.set_password("secret-pass-1"))
        self.assertTrue(auth.required())
        self.assertTrue(auth.verify_password("secret-pass-1"))
        self.assertFalse(auth.verify_password("wrong"))
        self.assertFalse(auth.verify_password(None))

        saved = os.path.join(self.tmp, "manager", "config.json")
        with open(saved, "r") as f:
            doc = json.load(f)
        self.assertNotIn("password", doc)
        self.assertEqual(len(doc["password_salt"]), 32)
        self.assertEqual(len(doc["password_hash"]), 64)
        self.assertNotIn("secret-pass-1", json.dumps(doc))

        now = 1700000000
        token = auth.issue_session(now_s=now)
        self.assertTrue(auth.verify_session(token, now_s=now + 1))
        self.assertEqual(auth.remaining_s(token, now_s=now + 1), 43200 - 1)
        self.assertFalse(auth.verify_session(token, now_s=now + 43200))
        self.assertFalse(auth.verify_session(token + "x", now_s=now))
        # Refresh only near half-life, and returns a new valid token.
        self.assertIsNone(auth.refresh_session(token, now_s=now + 100))
        near = now + 30000
        fresh = auth.refresh_session(token, now_s=near)
        self.assertTrue(fresh and fresh != token)
        self.assertTrue(auth.verify_session(fresh, now_s=near + 1))
        self.assertEqual(auth.remaining_s(fresh, now_s=near + 1), 43199)

        # Password change rotates the signing key and invalidates old tokens.
        auth.set_password("secret-pass-2")
        self.assertFalse(auth.verify_session(token, now_s=now + 1))
        self.assertFalse(auth.verify_session(fresh, now_s=near + 1))
        self.assertTrue(auth.verify_password("secret-pass-2"))
        self.assertFalse(auth.verify_password("secret-pass-1"))
        new_token = auth.issue_session(now_s=now)
        self.assertTrue(auth.verify_session(new_token, now_s=now + 1))

        auth.clear_password()
        self.assertFalse(auth.required())
        self.assertFalse(auth.verify_session(new_token, now_s=now + 1))
        self.assertTrue(auth.status()["open_access"])

    def test_cookie_and_cookie_response_helpers(self):
        self.assertEqual(
            http.cookie({"Cookie": "a=1; mcmpy_session=abc.123; b=2"}, "mcmpy_session"),
            "abc.123",
        )
        self.assertEqual(http.cookie({"cookie": "other=x"}, "mcmpy_session"), "")
        self.assertEqual(http.cookie({}, "mcmpy_session"), "")
        header = http.set_cookie_header("mcmpy_session", "tok", max_age=43200)
        self.assertIn("mcmpy_session=tok", header)
        self.assertIn("Path=/", header)
        self.assertIn("Max-Age=43200", header)
        self.assertIn("HttpOnly", header)
        self.assertIn("SameSite=Strict", header)
        clear = http.clear_cookie_header("mcmpy_session")
        self.assertIn("mcmpy_session=", clear)
        self.assertIn("Max-Age=0", clear)
        status, ctype, body, headers = http.json_response(
            200, {"ok": True}, headers={"Set-Cookie": header}
        )
        self.assertEqual((status, ctype), (200, "application/json"))
        self.assertEqual(json.loads(body), {"ok": True})
        self.assertEqual(headers["Set-Cookie"], header)


if __name__ == "__main__":
    unittest.main()
