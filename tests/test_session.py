"""The page's own 24-hour sign-in session: an HMAC-signed cookie made after a Google sign-in.

Secret Manager is faked (no network): the key is whatever self.key holds.
"""

import base64
import json
import os
import re
import time
import unittest

from helpers import OWNER_EMAIL, ROOT, FakeCompute, FakeRequest, id_token, load_main

KEY = "friend-token"   # the page key
COOKIE = "__session"
SESSION_KEY = b"k" * 20 + b"0123456789abcdefghijklmnopqrstuvwxyzABCDEFGHIJ"   # stands in for 64 random characters


def cookies_of(headers):
    items = headers.items() if isinstance(headers, dict) else headers
    out = {}
    for k, v in items:
        if k == "Set-Cookie":
            first, *attrs = v.split("; ")
            name, _, value = first.partition("=")
            out[name] = (value, set(attrs))
    return out


def payload_of(value):
    part = value[2:].split(".")[0]
    return json.loads(base64.urlsafe_b64decode(part + "=" * (-len(part) % 4)))


class Base(unittest.TestCase):
    env = {"SESSION_KEY_SECRET": "mc-session-key"}

    def setUp(self):
        self.main = m = load_main(**self.env)
        m.ping_cached = lambda host, port: None
        self.api = FakeCompute(m)
        self.key = SESSION_KEY
        self.key_reads = 0
        self.key_error = None

        def api(method, url, timeout=15, **kw):
            if "secretmanager.googleapis.com" in url:
                self.key_reads += 1
                self.assertEqual((method, url), ("GET", "https://secretmanager.googleapis.com/v1/projects/test-project/"
                                                        "secrets/mc-session-key/versions/latest:access"))
                if self.key_error:
                    raise self.key_error
                if self.key is None:
                    raise m.NotFound("no version")
                return {"payload": {"data": base64.b64encode(self.key).decode()}}
            return self.api(method, url, timeout, **kw)
        m._api = api
        self.printed = []
        m.print = lambda *a: self.printed.append(" ".join(map(str, a)))

    def tearDown(self):
        for k in self.env:
            os.environ.pop(k, None)

    def forget_key(self):
        """As if SESSION_KEY_TTL had passed (a fresh instance, or a rotation picked up)."""
        self.main._session_key.update(key=None, at=0.0, tried=0.0, fetching=False)

    def sign_in(self, **claims):
        """A whole sign-in through Google and back; returns (cookie value, its attributes)."""
        out, code, headers = self.main.page(FakeRequest("POST", "/api/signin/start", KEY, {}))
        self.assertEqual(code, 200)
        flow = cookies_of(headers)[COOKIE][0]
        from urllib.parse import parse_qsl, urlencode, urlsplit
        q = dict(parse_qsl(urlsplit(json.loads(out)["url"]).query))
        self.token = id_token(nonce=q["nonce"], **claims)
        raw = urlencode({"id_token": self.token, "state": q["state"]}).encode()
        body, code, headers = self.main.page(FakeRequest("POST", "/signin", raw=raw, cookies={COOKIE: flow}))
        self.assertEqual(code, 303)
        self.assertEqual([k for k, _ in headers].count("Set-Cookie"), 1)
        return cookies_of(headers)[COOKIE]

    def status(self, value):
        out, code, _ = self.main.page(FakeRequest("GET", "/api/status", KEY, cookies={COOKIE: value}))
        self.assertEqual(code, 200)
        st = json.loads(out)
        return st["role"], st["signin"]["state"]


class Session(Base):
    def test_a_sign_in_gives_our_own_cookie_for_24_hours(self):
        value, attrs = self.sign_in()
        self.assertEqual(attrs, {"Path=/", "Max-Age=86400", "Secure", "HttpOnly", "SameSite=Lax"})
        self.assertRegex(value, r"^a\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]{43}$")
        self.assertNotIn(self.token.split(".")[1], value)              # not the Google token
        self.assertNotIn(SESSION_KEY.decode(), value)
        p = payload_of(value)
        self.assertEqual(set(p), {"v", "sub", "email", "iat", "exp"})
        self.assertEqual((p["v"], p["sub"], p["email"], p["exp"] - p["iat"]), (1, "1", OWNER_EMAIL, 86400))
        self.assertLessEqual(abs(p["iat"] - time.time()), 5)
        self.assertEqual(self.status(value), ("owner", "ok"))
        self.assertEqual(self.key_reads, 1)                            # cached
        # it outlives Google's token: an hour and a half later it is still the owner
        real = self.main.time.time
        try:
            self.main.time.time = lambda: real() + 5400
            self.forget_key()
            self.assertEqual(self.status(value), ("owner", "ok"))
            self.main.time.time = lambda: real() + 86400 + 1
            self.assertEqual(self.status(value), ("friend", "invalid"))   # and ends after 24 h, whatever the browser keeps
        finally:
            self.main.time.time = real
        self.assertEqual(self.printed, [])

    def test_the_role_comes_from_the_current_lists_on_every_request(self):
        roles = {"v": 1, "moderators": ["helper@example.com"], "history": []}
        self.api.inst["metadata"]["items"].append({"key": "mc-roles", "value": json.dumps(roles)})
        value, _ = self.sign_in(email="helper@example.com")
        self.assertEqual(self.status(value), ("moderator", "ok"))
        # the owner removes them: the very same cookie is a friend from the next role check on
        for item in self.api.inst["metadata"]["items"]:
            if item["key"] == "mc-roles":
                item["value"] = json.dumps(dict(roles, moderators=[]))
        self.main._roles_cache[:] = [0.0, None]   # (at most ROLES_CACHE_SECONDS old in real life)
        self.assertEqual(self.status(value), ("friend", "denied"))
        # and an account that is nobody here never became anybody
        stranger, _ = self.sign_in(email="stranger@example.com")
        self.assertEqual(self.status(stranger), ("friend", "denied"))

    def test_an_account_without_a_verified_address_is_nobody(self):
        value, _ = self.sign_in(email_verified=False)
        self.assertEqual(payload_of(value)["email"], "")
        self.assertEqual(self.status(value), ("friend", "denied"))

    def test_the_cookie_alone_is_nothing_and_sign_out_removes_it(self):
        value, _ = self.sign_in()
        out, code, _ = self.main.page(FakeRequest("GET", "/api/status", None, cookies={COOKIE: value}))
        self.assertEqual(code, 404)
        out, code, headers = self.main.page(FakeRequest("POST", "/api/signout", KEY, {}, cookies={COOKIE: value}))
        self.assertEqual((code, cookies_of(headers)),
                         (200, {COOKIE: ("", {"Path=/", "Max-Age=0", "Secure", "HttpOnly", "SameSite=Lax"})}))
        # a signed-in owner can't start another sign-in (the attempt would replace the session)
        out, code, _ = self.main.page(FakeRequest("POST", "/api/signin/start", KEY, {}, cookies={COOKIE: value}))
        self.assertEqual(code, 409)


class Forgery(Base):
    def setUp(self):
        super().setUp()
        self.value, _ = self.sign_in(email="stranger@example.com")
        self.part, self.mac = self.value[2:].split(".")

    def make(self, key=SESSION_KEY, **payload):
        p = {"v": 1, "sub": "1", "email": OWNER_EMAIL, "iat": int(time.time()), "exp": int(time.time()) + 86400}
        p.update(payload)
        part = self.main._b64url(json.dumps({k: v for k, v in p.items() if v is not None}).encode())
        return f"a.{part}.{self.main._b64url(self.main._session_mac(key, part))}"

    def respelled(self):
        """The same 32 signature bytes in a non-canonical spelling: the last character's two unused bits changed."""
        alphabet = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_"
        other = self.mac[:-1] + alphabet[alphabet.index(self.mac[-1]) ^ 1]
        self.assertEqual(self.main._unb64url(other), self.main._unb64url(self.mac))
        return other

    def test_a_correctly_signed_one_is_accepted(self):   # (the helper below makes real ones)
        self.assertEqual(self.status(self.make()), ("owner", "ok"))

    def test_changing_anything_breaks_it(self):
        b64 = self.main._b64url
        owner_part = b64(json.dumps(dict(payload_of(self.value), email=OWNER_EMAIL)).encode())
        flipped = self.mac[:-2] + ("A" if self.mac[-2] != "A" else "B") + self.mac[-1]
        forged = {
            "someone else's address, old signature": f"a.{owner_part}.{self.mac}",
            "signature changed": f"a.{self.part}.{flipped}",
            "signed with another key": self.make(key=b"x" * 64),
            "signed without the context": f"a.{owner_part}." + b64(__import__("hmac").new(
                SESSION_KEY, owner_part.encode(), "sha256").digest()),
            "no signature": f"a.{owner_part}.",
            "truncated signature": f"a.{owner_part}.{self.mac[:42]}",
            "signature spelled another way": f"a.{self.part}.{self.respelled()}",
            "an ID token in the session tag": "a." + id_token(),
            "the Google token's tag on our session": "s." + self.value[2:],
            "the attempt tag": "f." + self.value[2:],
            "too long": f"a.{'A' * 1200}.{self.mac}",
            "junk": "a.!!.??",
            "empty": "a.",
        }
        for why, value in forged.items():
            self.assertEqual(self.status(value)[0], "friend", why)
        self.assertEqual(self.status(self.value), ("friend", "denied"))   # the real one is still itself

    def test_the_server_enforces_the_expiry_and_the_lifetime(self):
        now = int(time.time())
        refused = {
            "expired": self.make(iat=now - 86401, exp=now - 1),
            "just expired": self.make(iat=now - 86400, exp=now),
            "longer than 24 hours": self.make(iat=now, exp=now + 86401),
            "issued in the future": self.make(iat=now + 3600, exp=now + 3600 + 86400),
            "another version": self.make(v=2),
            "version as true": self.make(v=True),
            "version as text": self.make(v="1"),
            "times as text": self.make(exp=str(now + 100)),
            "times as floats": self.make(exp=now + 100.5),
            "no expiry": self.make(exp=None),
            "no account id": self.make(sub=None),
            "address not text": self.make(email=["owner@example.com"]),
            "not an object": "a." + self.main._b64url(b"[1]") + "." + self.main._b64url(
                self.main._session_mac(SESSION_KEY, self.main._b64url(b"[1]"))),
        }
        for why, value in refused.items():
            self.assertEqual(self.status(value), ("friend", "invalid"), why)
        self.assertEqual(self.status(self.make(iat=now - 86000, exp=now + 400)), ("owner", "ok"))

    def test_signatures_are_compared_in_constant_time(self):
        src = open(os.path.join(ROOT, "functions", "main.py"), encoding="utf-8").read()
        body = re.search(r"def _session_payload\(.*?\n(?=def )", src, re.S).group(0)
        self.assertIn("hmac.compare_digest(_b64url(_session_mac(key, part)).encode(\"ascii\"), mac.encode(\"ascii\"))", body)
        self.assertLess(body.index("compare_digest"), body.index("json.loads"))   # nothing decoded before it
        self.assertNotRegex(body, r"mac\s*[!=]=")
        self.assertNotIn("_unb64url(mac", body)

    def test_forged_cookies_cant_make_the_key_be_read_over_and_over(self):
        before = self.key_reads
        for i in range(50):
            self.status(self.make(key=b"y" * 64))
        self.assertLessEqual(self.key_reads - before, 1)


class KeyRotation(Base):
    def test_a_new_key_signs_everybody_out(self):
        old, _ = self.sign_in()
        self.assertEqual(self.status(old), ("owner", "ok"))
        self.key = b"n" * 64                     # session-key.sh stored a new one
        self.forget_key()                        # picked up (SESSION_KEY_TTL, or a new instance)
        self.assertEqual(self.status(old), ("friend", "invalid"))   # the page says: sign in again
        new, _ = self.sign_in()
        self.assertEqual(self.status(new), ("owner", "ok"))

    def test_a_session_signed_with_a_key_this_instance_hasnt_seen_yet(self):
        self.key = b"n" * 64
        self.main._session_key.update(key=SESSION_KEY, at=time.time(), tried=0.0)   # still caching the old one
        new = self.main.make_session(b"n" * 64, "1", OWNER_EMAIL)
        self.assertEqual(self.status(new), ("owner", "ok"))                         # re-read once, then accepted
        self.assertEqual(self.main._session_key["key"], b"n" * 64)

    def test_a_sign_in_right_after_a_rotation_uses_the_new_key(self):
        self.sign_in()
        self.key = b"n" * 64
        self.main._session_key["tried"] -= self.main.SESSION_KEY_MIN_REFETCH + 1
        value, _ = self.sign_in()               # the cached key is a few seconds old: re-read before signing
        self.assertEqual(self.main._session_payload(value, b"n" * 64)["email"], OWNER_EMAIL)

    def test_one_read_at_a_time(self):
        self.main._session_key.update(key=SESSION_KEY, at=time.time() - 400, tried=0.0, fetching=True)
        self.assertEqual(self.main.session_key(), SESSION_KEY)   # another request is reading it: use the cached one
        self.assertEqual(self.key_reads, 0)

    def test_the_key_must_be_long_enough(self):
        self.key = b"short" * 6                  # 30 bytes
        value, attrs = self.sign_in()
        self.assertTrue(value.startswith("s."))  # no key: Google's token, for its hour, as before
        self.assertIn("Max-Age=3600", attrs)


class Rollout(Base):
    def test_before_the_key_is_stored_sign_in_works_as_before(self):
        self.key = None
        value, attrs = self.sign_in()
        self.assertEqual((value, attrs), ("s." + self.token, {"Path=/", "Max-Age=3600", "Secure", "HttpOnly", "SameSite=Lax"}))
        self.assertEqual(self.status(value), ("owner", "ok"))
        self.key = SESSION_KEY                   # the owner runs session-key.sh
        self.forget_key()
        self.assertEqual(self.status(value), ("owner", "ok"))          # the old cookie keeps working...
        self.assertEqual(self.status("s." + id_token(exp=int(time.time()) - 60)), ("friend", "invalid"))   # ...for its hour
        self.assertTrue(self.sign_in()[0].startswith("a."))            # and the next sign-in gets a session

    def test_without_the_secret_configured_nothing_is_read(self):
        os.environ.pop("SESSION_KEY_SECRET")
        self.main = load_main()
        self.main._api = lambda *a, **k: self.fail("nothing to read")  # noqa
        self.assertIsNone(self.main.session_key())

    def test_an_unreadable_key_fails_closed_and_logs_no_secret(self):
        value, _ = self.sign_in()
        self.forget_key()
        self.key_error = self.main.ComputeError(f"HTTP 403 for {SESSION_KEY.decode()}")
        self.assertEqual(self.status(value), ("friend", "error"))      # nobody's role without a key
        self.assertEqual(self.printed, ["session key: couldn't read it (ComputeError)"])
        # with a key cached, a failed re-read keeps using it
        self.key_error = None
        self.forget_key()
        self.assertEqual(self.status(value), ("owner", "ok"))
        self.main._session_key["at"] = time.time() - self.main.SESSION_KEY_TTL - 1
        self.main._session_key["tried"] = 0.0
        self.key_error = self.main.ComputeError("HTTP 503")
        self.assertEqual(self.status(value), ("owner", "ok"))
        # ...but not for ever: a key that can't be re-read (disabled, destroyed, access taken away)
        # stops being used SESSION_KEY_MAX_STALE after the last good read
        self.main._session_key.update(at=time.time() - self.main.SESSION_KEY_MAX_STALE - 1, tried=0.0)
        self.key_error = self.main.ComputeError("HTTP 400 FAILED_PRECONDITION")
        self.assertEqual(self.status(value), ("friend", "error"))
        self.assertIsNone(self.main._session_key["key"])
        for line in self.printed:
            for secret in (SESSION_KEY.decode(), value, value[2:40], self.token):
                self.assertNotIn(secret, line)

    def test_sign_in_off_ignores_sessions(self):
        value, _ = self.sign_in()
        for k in ("GOOGLE_CLIENT_ID", "OWNER_EMAILS"):
            os.environ.pop(k, None)
        main = load_main(GOOGLE_CLIENT_ID="", OWNER_EMAILS="", SESSION_KEY_SECRET="mc-session-key")
        main._api = lambda *a, **k: self.fail("nothing to read")  # noqa
        main.ping_cached = lambda host, port: None
        self.assertEqual(main.read_session(value), ("off", None))


class Terraform(unittest.TestCase):
    def read(self, name):
        with open(os.path.join(ROOT, name), encoding="utf-8") as f:
            return f.read()

    def test_the_key_is_never_in_terraform(self):
        tf = "".join(self.read(n) for n in os.listdir(ROOT) if n.endswith(".tf"))
        self.assertIn('resource "google_secret_manager_secret" "session_key"', tf)
        self.assertIn('secret_id = "mc-session-key"', tf)
        # no version (the value would be in state), no random value made here
        self.assertNotRegex(tf, r'google_secret_manager_secret_version"\s+"session')
        self.assertNotRegex(tf, r'random_[a-z]+"\s+"session')
        # the page may read this one secret, and add to no secret
        block = re.search(r'resource "google_secret_manager_secret_iam_member" "page_session_key" \{(.*?)\n\}', tf, re.S).group(1)
        self.assertIn("session_key[0].id", block)
        self.assertIn('"roles/secretmanager.secretAccessor"', block)
        self.assertNotIn("secretVersionAdder", tf)
        self.assertNotIn("secretmanager.admin", tf)
        self.assertIn("SESSION_KEY_SECRET", self.read("page.tf"))
        self.assertIn("./scripts/session-key.sh --project", self.read("outputs.tf"))

    def test_the_script_never_shows_the_key(self):
        path = os.path.join(ROOT, "scripts", "session-key.sh")
        self.assertTrue(os.access(path, os.X_OK))
        src = self.read("scripts/session-key.sh")
        # made by Python's secrets module and piped straight into gcloud: never in a variable or file
        self.assertRegex(src, r"python3 -c 'import secrets, sys; sys\.stdout\.write\(secrets\.token_urlsafe\(48\)\)' \\\n"
                              r"\s+\| g secrets versions add \"\$SECRET\" --data-file=-")
        self.assertIn("set +x", src)
        self.assertNotIn("versions access", src)
        self.assertNotRegex(src, r"(?m)^\s*(KEY|SECRET_VALUE)=")
        self.assertNotIn("tee ", src)
        self.assertNotRegex(src, r">(?!/dev/null|&2)")   # nothing written to a file (>/dev/null and >&2 only)

    def test_docs_say_24_hours(self):
        privacy = self.read("PRIVACY.md")
        self.assertIn("24 hours", privacy)
        self.assertNotIn("about an hour", privacy)
        arch = self.read("docs/ARCHITECTURE.md")
        self.assertIn("Signing everyone out", arch)
        self.assertIn("session-key.sh", arch)
        self.assertIn("24 hours", self.read("docs/OPERATIONS.md"))


if __name__ == "__main__":
    unittest.main()
