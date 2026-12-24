"""Owner sign-in: the owner key alone is a friend; owner needs a valid Google ID token too.

google.auth.jwt is stubbed (helpers._fake_jwt): it keeps the library's contract
(signature, key id, expiry, audience) without any crypto or network.
"""

import json
import os
import re
import sys
import time
import unittest

from helpers import CLIENT_ID, FAKE_CERTS, FakeCompute, FakeRequest, ROOT, id_token, load_main

OWNER, FRIEND = "owner-token", "friend-token"
OWNER_POSTS = (("/api/stop", {}), ("/api/world/create", {"name": "new-one", "mode": "survival",
                                                         "difficulty": "normal", "level_type": "normal"}),
               ("/api/world/delete", {"name": "world", "confirm": "world"}),
               ("/api/players", {"action": "add", "name": "Someone"}),
               ("/api/world/switch", {"name": "world"}))


def call(main, method, path, key=None, body=None, gtoken=None):
    out, code, headers = main.page(FakeRequest(method, path, key, body, gtoken=gtoken))
    return code, json.loads(out), headers


class Base(unittest.TestCase):
    env = {}

    def setUp(self):
        self.main = load_main(**self.env)
        self.main.ping_cached = lambda host, port: None
        self.api = FakeCompute(self.main)
        self.main._api = self.api
        self.jwt = sys.modules["google.auth.jwt"]

    def tearDown(self):
        for k in self.env:
            os.environ.pop(k, None)

    def status(self, key, gtoken=None):
        return call(self.main, "GET", "/api/status", key, gtoken=gtoken)[1]

    def signin(self, token):
        """The sign-in state the owner link is told for this token."""
        return self.status(OWNER, token)["signin"]["state"]


class OwnerNeedsBoth(Base):
    def test_owner_key_and_sign_in_is_owner(self):
        st = self.status(OWNER, id_token())
        self.assertEqual((st["role"], st["signin"]), ("owner", {"state": "ok", "prompt": True, "client_id": CLIENT_ID}))
        self.assertIn("players", st)

    def test_owner_key_alone_is_exactly_a_friend(self):
        owner_link, friend = self.status(OWNER), self.status(FRIEND)
        self.assertEqual(owner_link.pop("signin"), {"state": "needed", "prompt": True, "client_id": CLIENT_ID})
        self.assertEqual(owner_link, friend)  # same role, same fields, no owner data
        self.assertEqual(friend["role"], "friend")
        for path, body in OWNER_POSTS:
            code, out, _ = call(self.main, "POST", path, OWNER, body)
            self.assertEqual(code, 403, path)
            self.assertEqual(out["signin"]["state"], "needed")
        self.assertFalse(any(c[1] in ("/setMetadata", "/stop", "/start") for c in self.api.calls))

    def test_owner_key_alone_gets_no_budget_override_and_the_friend_limits(self):
        self.api.inst["labels"] = {"mc-budget-lock": "true"}
        self.assertEqual(call(self.main, "POST", "/api/start", OWNER)[0], 403)
        self.assertEqual(call(self.main, "POST", "/api/start", OWNER, gtoken=id_token())[0], 200)
        self.api.inst.update(status="TERMINATED", labels={},
                             lastStartTimestamp=time.strftime("%Y-%m-%dT%H:%M:%S+00:00", time.gmtime()))
        self.assertEqual(call(self.main, "POST", "/api/start", OWNER)[0], 429)  # cooldown, like any friend

    def test_sign_in_without_the_owner_key_is_nothing(self):
        st = self.status(FRIEND, id_token())
        self.assertEqual(st["role"], "friend")
        self.assertNotIn("signin", st)
        self.assertNotIn("players", st)
        self.assertEqual(call(self.main, "POST", "/api/stop", FRIEND, {}, id_token())[0], 403)
        self.assertEqual(call(self.main, "GET", "/api/status", None, gtoken=id_token())[0], 404)
        self.assertEqual(call(self.main, "GET", "/api/status", "wrong", gtoken=id_token())[0], 404)
        self.assertEqual(self.jwt.calls, [])  # tokens from non-owner links are never even parsed

    def test_friend_link_is_unchanged_and_never_told_about_sign_in(self):
        st = self.status(FRIEND)
        self.assertNotIn("signin", st)
        self.assertNotIn(CLIENT_ID, json.dumps(st))
        code, out, _ = call(self.main, "POST", "/api/start", FRIEND)
        self.assertEqual(code, 200)
        self.assertNotIn("signin", out)

    def test_owner_emails_never_leave_the_server(self):
        for tok in (None, id_token(), id_token(email="someone@example.com"), "junk"):
            for key in (OWNER, FRIEND):
                self.assertNotIn("owner@example.com", json.dumps(self.status(key, tok)))


class SkinRoute(Base):
    """/api/skin (any valid key) sits behind the same caller_role() check as everything else."""

    def setUp(self):
        super().setUp()
        self.asked = []
        real = self.main.skin.handle_skin  # the skin module is shared between tests: put it back
        self.addCleanup(setattr, self.main.skin, "handle_skin", real)
        self.main.skin.handle_skin = lambda name, ip, allow: (
            self.asked.append(name) or (200, {"Content-Type": "image/png"}, b"PNG"))

    def skin(self, key, gtoken=None):
        return self.main.page(FakeRequest("POST", "/api/skin", key, {"name": "Someone"}, gtoken=gtoken))

    def test_any_valid_key_with_or_without_sign_in(self):
        for key, tok in ((FRIEND, None), (OWNER, None), (OWNER, id_token()), (OWNER, "junk")):
            body, code, headers = self.skin(key, tok)
            self.assertEqual((code, body, headers["Content-Type"]), (200, b"PNG", "image/png"), (key, tok))
        self.assertEqual(len(self.asked), 4)

    def test_no_or_wrong_key_is_the_usual_404(self):
        for key in (None, "wrong"):
            body, code, _ = self.skin(key, id_token())
            self.assertEqual((code, json.loads(body)), (404, {"error": "Not found."}))
        self.assertEqual(self.asked, [])

    def test_the_key_check_has_exactly_one_caller(self):
        with open(os.path.join(ROOT, "functions", "main.py")) as f:
            src = f.read()
        self.assertEqual(src.count("_key_role("), 2)  # its definition, and caller_role()
        self.assertNotIn("role_for", src)
        self.assertEqual(src.count("caller_role(request)\n"), 1)  # page(): one decision per request


class TokenChecks(Base):
    def state(self, token):
        return self.status(OWNER, token)["signin"]["state"]

    def assert_friend(self, token, state):
        st = self.status(OWNER, token)
        self.assertEqual((st["role"], st["signin"]["state"]), ("friend", state))
        self.assertNotIn("players", st)
        self.assertEqual(call(self.main, "POST", "/api/stop", OWNER, {}, token)[0], 403)

    def test_rejected_tokens(self):
        now = int(time.time())
        cases = {
            "bad signature": (id_token(sig="forged"), "invalid"),
            "unknown key id": (id_token(kid="someone-elses-key"), "invalid"),
            "alg none": (id_token(alg="none"), "invalid"),
            "alg HS256": (id_token(alg="HS256"), "invalid"),
            "expired": (id_token(exp=now - 60), "invalid"),
            "no exp": (id_token(exp=None), "invalid"),
            "other app's token": (id_token(aud="999999999999-zzzzzzzzzzzzzzzzzzzzzzzzzzzzzzzz.apps.googleusercontent.com"),
                                  "invalid"),
            "aud list": (id_token(aud=[CLIENT_ID]), "invalid"),
            "wrong issuer": (id_token(iss="https://accounts.google.com.evil.example"), "invalid"),
            "no issuer": (id_token(iss=None), "invalid"),
            "another account": (id_token(email="friend@example.com"), "denied"),
            "unverified e-mail": (id_token(email_verified=False), "denied"),
            "email_verified as a string": (id_token(email_verified="true"), "denied"),
            "no email_verified": (id_token(email_verified=None), "denied"),
            "no e-mail": (id_token(email=None), "denied"),
            "e-mail list": (id_token(email=["owner@example.com"]), "denied"),
            "lookalike e-mail": (id_token(email="owner@example.com.evil.example"), "denied"),
            "padded e-mail": (id_token(email=" owner@example.com"), "denied"),
            "not a jwt": ("hello", "invalid"),
            "two parts": ("abc.def", "invalid"),
            "bad characters": ("a.b.c d", "invalid"),
            "trailing newline": (id_token() + "\n", "invalid"),
            "too long": ("a." + "b" * 5000 + ".c", "invalid"),
        }
        for name, (token, state) in cases.items():
            with self.subTest(name):
                self.assert_friend(token, state)

    def test_library_and_own_checks_are_independent(self):
        # Even if the library accepted these, our own aud/iss/exp checks refuse them.
        real = self.jwt.decode
        self.jwt.decode = lambda token, **kw: json.loads(__import__("base64").urlsafe_b64decode(
            token.split(".")[1] + "=="))
        try:
            for token in (id_token(aud="other"), id_token(iss="evil"), id_token(exp=int(time.time()) - 60),
                          id_token(exp="never"), id_token(exp=True)):
                self.assertEqual(self.state(token), "invalid")
            self.assertEqual(self.state(id_token()), "ok")
        finally:
            self.jwt.decode = real

    def test_library_is_asked_for_signature_and_audience(self):
        seen = {}
        real = self.jwt.decode

        def spy(token, **kw):
            seen.update(kw)
            return real(token, **kw)
        self.jwt.decode = spy
        try:
            self.assertEqual(self.state(id_token()), "ok")
        finally:
            self.jwt.decode = real
        self.assertEqual(seen["audience"], CLIENT_ID)
        self.assertEqual(seen["certs"], FAKE_CERTS)
        self.assertNotIn("verify", seen)  # never turned off

    def test_email_case_and_both_issuers(self):
        self.assertEqual(self.state(id_token(email="Owner@Example.COM")), "ok")
        self.assertEqual(self.state(id_token(iss="accounts.google.com")), "ok")


class Certs(Base):
    def test_cached_and_refetched_only_rarely(self):
        fetches = []
        self.main._fetch_google_certs = lambda: fetches.append(1) or dict(FAKE_CERTS)
        for _ in range(5):
            self.assertEqual(self.signin(id_token()), "ok")
        self.assertEqual(len(fetches), 1)
        for _ in range(5):  # a flood of bad tokens can't make us hammer Google
            self.assertEqual(self.signin(id_token(kid="nope")), "invalid")
        self.assertEqual(len(fetches), 1)

    def test_rotation_picks_up_a_new_key(self):
        certs = [{"old": "pem"}]
        self.main._fetch_google_certs = lambda: dict(certs[0])
        self.assertEqual(self.signin(id_token(kid="old")), "ok")
        certs[0] = {"kid-2": "pem"}
        self.assertEqual(self.signin(id_token(kid="kid-2")), "invalid")  # too soon to refetch
        self.main._certs["tried"] -= self.main.CERTS_MIN_REFETCH + 1
        self.assertEqual(self.signin(id_token(kid="kid-2")), "ok")

    def test_unreachable_google_fails_closed(self):
        def down():
            raise ValueError("HTTP 503")
        self.main._fetch_google_certs = down
        st = call(self.main, "GET", "/api/status", OWNER, gtoken=id_token())[1]
        self.assertEqual((st["role"], st["signin"]["state"]), ("friend", "error"))

    def test_certificate_list_is_validated(self):
        req = sys.modules["requests"]

        class Resp:
            status_code = 200

            def __init__(self, data):
                self.data = data

            def json(self):
                return self.data
        for bad in ([], {}, {"k": 1}, "x", {str(i): "pem" for i in range(40)}):
            req.get = lambda url, **kw: Resp(bad)
            with self.assertRaises(ValueError):
                self._real_fetch()
        seen = {}

        def good(url, **kw):
            seen.update(kw, url=url)
            return Resp({"kid": "pem"})
        req.get = good
        self.assertEqual(self._real_fetch(), {"kid": "pem"})
        self.assertEqual(seen["url"], "https://www.googleapis.com/oauth2/v1/certs")
        self.assertIs(seen["allow_redirects"], False)
        self.assertTrue(seen["timeout"])

    def _real_fetch(self):
        with open(os.path.join(ROOT, "functions", "main.py")) as f:
            src = f.read()
        body = re.search(r"def _fetch_google_certs\(\):\n(?:    .*\n|\n)+", src).group(0)
        ns = {"requests": sys.modules["requests"], "GOOGLE_CERTS_URL": self.main.GOOGLE_CERTS_URL}
        exec(body, ns)  # noqa: S102 - our own source: helpers replace this function on the module
        return ns["_fetch_google_certs"]()


class NotConfigured(Base):
    env = {"GOOGLE_CLIENT_ID": "", "OWNER_EMAILS": ""}

    def test_nobody_is_owner_and_page_keeps_the_same_origin_csp(self):
        st = self.status(OWNER, id_token())
        self.assertEqual((st["role"], st["signin"]), ("friend", {"state": "off", "prompt": True, "client_id": None}))
        self.assertEqual(call(self.main, "POST", "/api/stop", OWNER, {}, id_token())[0], 403)
        self.assertEqual(self.jwt.calls, [])
        _, code, h = self.main.page(FakeRequest("GET", "/"))
        self.assertNotIn("google", h["Content-Security-Policy"])
        self.assertEqual(h["Referrer-Policy"], "no-referrer")
        self.assertNotIn("Cross-Origin-Opener-Policy", h)


class HalfConfigured(Base):
    def test_either_half_missing_or_malformed_is_off(self):
        for env in ({"OWNER_EMAILS": ""}, {"GOOGLE_CLIENT_ID": ""}, {"OWNER_EMAILS": " , "},
                    {"GOOGLE_CLIENT_ID": "not-a-client-id"},
                    {"GOOGLE_CLIENT_ID": CLIENT_ID + "\nx"}, {"GOOGLE_CLIENT_ID": "https://evil.example/" + CLIENT_ID}):
            main = load_main(**env)
            main._api = FakeCompute(main)
            main.ping_cached = lambda host, port: None
            st = call(main, "GET", "/api/status", OWNER, gtoken=id_token())[1]
            self.assertEqual((st["role"], st["signin"]["state"]), ("friend", "off"), env)
            self.assertNotIn("google", main.CSP)
            for k in env:
                os.environ.pop(k, None)


class Headers(Base):
    def test_csp_adds_only_googles_documented_sources(self):
        _, _, h = self.main.page(FakeRequest("GET", "/"))
        csp = dict(d.strip().split(" ", 1) for d in h["Content-Security-Policy"].split(";"))
        self.assertEqual(csp, {
            "default-src": "'none'",
            "script-src": "'self' https://accounts.google.com/gsi/client",
            "style-src": "'self' https://accounts.google.com/gsi/style",
            "img-src": "'self' data:",
            "font-src": "'self'",
            "connect-src": "'self' https://accounts.google.com/gsi/",
            "frame-src": "https://accounts.google.com/gsi/",
            "base-uri": "'none'",
            "form-action": "'none'",
            "frame-ancestors": "'none'",
        })
        self.assertNotIn("unsafe", h["Content-Security-Policy"])
        # Google's button must learn the page's origin (only): the key is in the fragment, never in a referrer.
        self.assertEqual(h["Referrer-Policy"], "strict-origin-when-cross-origin")
        self.assertEqual(h["Cross-Origin-Opener-Policy"], "same-origin-allow-popups")
        _, _, h = self.main.page(FakeRequest("GET", "/api/status", OWNER, gtoken=id_token()))
        self.assertEqual(h["Referrer-Policy"], "no-referrer")


class PageSource(unittest.TestCase):
    """The page: Google's script only on demand, token only to this origin, nothing as HTML."""

    def setUp(self):
        with open(os.path.join(ROOT, "functions", "static", "app.js")) as f:
            self.js = f.read()
        with open(os.path.join(ROOT, "functions", "static", "index.html")) as f:
            self.html = f.read()

    def test_no_third_party_script_in_the_html(self):
        for host in ("google.com", "gstatic", "googleapis", "/gsi/", "//"):  # no address of anyone else's
            self.assertNotIn(host, self.html.lower().replace("https://creativecommons.org/", ""))
        srcs = re.findall(r"<script([^>]*)>", self.html)
        self.assertTrue(srcs)
        for attrs in srcs:  # every script is one of our own files
            self.assertRegex(attrs, r'^ src="/static/[a-z]+\.js" defer$')
        self.assertNotIn('name="referrer"', self.html)  # the header decides (a meta tag would override it)

    def test_google_script_is_one_fixed_url_loaded_only_for_the_owner_link(self):
        self.assertEqual(re.findall(r"https://[^\"' ]+", self.js.split("const CMDS")[0]),
                         ["https://accounts.google.com/gsi/client"])
        self.assertEqual(self.js.count("loadGsi("), 2)  # the definition and one call, inside renderSignin
        self.assertRegex(self.js, r"const si = st && st\.signin")
        self.assertNotIn("innerHTML", self.js)

    def test_key_leaves_the_url_before_googles_script_is_added(self):
        fn = re.search(r"function loadGsi\(clientId\) \{(.*?)\n\}", self.js, re.S).group(1)
        self.assertLess(fn.index("if (!hideKey())"), fn.index("createElement(\"script\")"))
        self.assertEqual(self.js.count("GSI_SRC"), 2)  # defined once, used once: inside loadGsi
        hide = re.search(r"function hideKey\(\) \{(.*?)\n\}", self.js, re.S).group(1)
        self.assertIn("history.replaceState(null, \"\", location.pathname)", hide)
        self.assertIn("location.hash === \"\"", hide)

    def test_token_goes_only_in_the_header_and_session_storage(self):
        self.assertEqual(self.js.count('"X-Google-Token"'), 1)
        self.assertNotIn("localStorage.setItem(\"mc-gid\"", self.js)
        self.assertNotRegex(self.js, r"console\.\w+\(.*gToken")


if __name__ == "__main__":
    unittest.main()
