"""Sign-in: the page key alone is a friend; the owner is whoever holds a valid Google ID token for an owner account.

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

KEY = "friend-token"   # the one page key; who is who is the Google account
OWNER_POSTS = (("/api/stop", {}), ("/api/world/create", {"name": "new-one", "mode": "survival",
                                                         "difficulty": "normal", "level_type": "normal"}),
               ("/api/world/delete", {"name": "world", "confirm": "world"}),
               ("/api/players", {"action": "add", "name": "Someone"}),
               ("/api/world/switch", {"name": "world"}))


def call(main, method, path, key=None, body=None, gtoken=None, **kw):
    out, code, headers = main.page(FakeRequest(method, path, key, body, gtoken=gtoken, **kw))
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
        """The sign-in state the page is told for this token."""
        return self.status(KEY, token)["signin"]["state"]


class OwnerIsTheGoogleAccount(Base):
    def test_the_key_and_an_owner_sign_in_is_the_owner(self):
        st = self.status(KEY, id_token())
        self.assertEqual((st["role"], st["signin"]), ("owner", {"state": "ok"}))
        self.assertIn("players", st)

    def test_the_key_alone_is_a_friend(self):
        st = self.status(KEY)
        self.assertEqual((st["role"], st["can"], st["signin"]), ("friend", ["map.view", "start"], {"state": "needed"}))
        for gone in ("players", "worlds", "budget", "activity", "moderators"):
            self.assertNotIn(gone, st)
        for path, body in OWNER_POSTS:
            code, out, _ = call(self.main, "POST", path, KEY, body)
            self.assertEqual(code, 403, path)
            self.assertEqual(out["signin"]["state"], "needed")
        self.assertFalse(any(c[1] in ("/setMetadata", "/stop", "/start") for c in self.api.calls))

    def test_the_key_alone_gets_no_budget_override_and_the_friend_limits(self):
        self.api.inst["labels"] = {"mc-budget-lock": "true"}
        self.assertEqual(call(self.main, "POST", "/api/start", KEY)[0], 403)
        self.assertEqual(call(self.main, "POST", "/api/start", KEY, gtoken=id_token(email="someone@example.com"))[0], 403)
        self.assertEqual(call(self.main, "POST", "/api/start", KEY, gtoken=id_token())[0], 200)
        self.api.inst.update(status="TERMINATED", labels={},
                             lastStartTimestamp=time.strftime("%Y-%m-%dT%H:%M:%S+00:00", time.gmtime()))
        self.assertEqual(call(self.main, "POST", "/api/start", KEY)[0], 429)  # cooldown, like any friend

    def test_a_sign_in_without_the_key_is_nothing(self):
        for key in (None, "wrong", "owner-token"):   # "owner-token": what the retired owner link carried
            self.assertEqual(call(self.main, "GET", "/api/status", key, gtoken=id_token())[0], 404)
            self.assertEqual(call(self.main, "POST", "/api/stop", key, {}, id_token())[0], 404)
        self.assertEqual(self.jwt.calls, [])  # without the key a token is never even parsed

    def test_any_other_google_account_is_a_friend(self):
        st = self.status(KEY, id_token(email="someone@example.com"))
        self.assertEqual((st["role"], st["can"], st["signin"]), ("friend", ["map.view", "start"], {"state": "denied"}))
        self.assertEqual(call(self.main, "POST", "/api/stop", KEY, {}, id_token(email="someone@example.com"))[0], 403)
        self.assertEqual(call(self.main, "POST", "/api/start", KEY, gtoken=id_token(email="someone@example.com"))[0], 200)

    def test_the_page_is_told_a_state_and_nothing_else(self):
        self.assertNotIn(CLIENT_ID, json.dumps(self.status(KEY)))
        code, out, _ = call(self.main, "POST", "/api/start", KEY)
        self.assertEqual((code, out["signin"]), (200, {"state": "needed"}))

    def test_owner_emails_never_leave_the_server(self):
        for tok in (None, id_token(), id_token(email="someone@example.com"), "junk"):
            self.assertNotIn("owner@example.com", json.dumps(self.status(KEY, tok)))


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
        for tok in (None, id_token(), id_token(email="someone@example.com"), "junk"):
            body, code, headers = self.skin(KEY, tok)
            self.assertEqual((code, body, headers["Content-Type"]), (200, b"PNG", "image/png"), tok)
        self.assertEqual(len(self.asked), 4)

    def test_no_or_wrong_key_is_the_usual_404(self):
        for key in (None, "wrong", "owner-token"):
            body, code, _ = self.skin(key, id_token())
            self.assertEqual((code, json.loads(body)), (404, {"error": "Not found."}))
        self.assertEqual(self.asked, [])

    def test_the_key_check_has_exactly_one_caller(self):
        with open(os.path.join(ROOT, "functions", "main.py")) as f:
            src = f.read()
        self.assertEqual(src.count("key_ok("), 2)  # its definition, and caller_role()
        self.assertNotIn("role_for", src)
        self.assertEqual(src.count("caller_role(request)\n"), 1)  # page(): one decision per request


class TokenChecks(Base):
    def state(self, token):
        return self.status(KEY, token)["signin"]["state"]

    def assert_friend(self, token, state):
        st = self.status(KEY, token)
        self.assertEqual((st["role"], st["signin"]["state"]), ("friend", state))
        self.assertNotIn("players", st)
        self.assertEqual(call(self.main, "POST", "/api/stop", KEY, {}, token)[0], 403)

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
        st = call(self.main, "GET", "/api/status", KEY, gtoken=id_token())[1]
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
        st = self.status(KEY, id_token())
        self.assertEqual(st["role"], "friend")
        self.assertNotIn("signin", st)   # nobody is offered sign-in
        self.assertEqual(call(self.main, "POST", "/api/stop", KEY, {}, id_token())[0], 403)
        self.assertEqual(self.jwt.calls, [])
        _, code, h = self.main.page(FakeRequest("GET", "/"))
        self.assertNotIn("google", h["Content-Security-Policy"])
        self.assertEqual(h["Referrer-Policy"], "no-referrer")
        self.assertEqual(h["Cross-Origin-Opener-Policy"], "same-origin")


class HalfConfigured(Base):
    def test_either_half_missing_or_malformed_is_off(self):
        for env in ({"OWNER_EMAILS": ""}, {"GOOGLE_CLIENT_ID": ""}, {"OWNER_EMAILS": " , "},
                    {"GOOGLE_CLIENT_ID": "not-a-client-id"},
                    {"GOOGLE_CLIENT_ID": CLIENT_ID + "\nx"}, {"GOOGLE_CLIENT_ID": "https://evil.example/" + CLIENT_ID}):
            main = load_main(**env)
            main._api = FakeCompute(main)
            main.ping_cached = lambda host, port: None
            st = call(main, "GET", "/api/status", KEY, gtoken=id_token())[1]
            self.assertEqual((st["role"], st.get("signin")), ("friend", None), env)
            self.assertNotIn("google", main.CSP)
            for k in env:
                os.environ.pop(k, None)


class Headers(Base):
    def test_sign_in_adds_nothing_to_the_headers(self):
        _, _, h = self.main.page(FakeRequest("GET", "/"))
        csp = dict(d.strip().split(" ", 1) for d in h["Content-Security-Policy"].split(";"))
        self.assertEqual(csp, {
            "default-src": "'none'", "script-src": "'self'", "style-src": "'self'", "img-src": "'self' data:",
            "font-src": "'self'", "connect-src": "'self'", "base-uri": "'none'", "form-action": "'none'",
            "frame-ancestors": "'none'",
        })
        self.assertNotIn("google", h["Content-Security-Policy"])
        self.assertEqual(h["Referrer-Policy"], "no-referrer")   # Google learns nothing about the page it came from
        self.assertEqual(h["Cross-Origin-Opener-Policy"], "same-origin")   # no pop-up to talk to any more
        _, _, h = self.main.page(FakeRequest("GET", "/api/status", KEY, gtoken=id_token()))
        self.assertEqual(h["Referrer-Policy"], "no-referrer")


def cookies_of(headers):
    """{name: (value, set of attributes)} from a response's Set-Cookie header(s)."""
    items = headers.items() if isinstance(headers, dict) else headers
    out = {}
    for k, v in items:
        if k == "Set-Cookie":
            first, *attrs = [x.strip() for x in v.split(";")]
            name, _, value = first.partition("=")
            out[name] = (value, set(attrs))
    return out


class Redirect(Base):
    """Signing in: to Google and back with a form POST; the token ends up in an HttpOnly cookie.

    There is ONE cookie, "__session" (the only name Firebase Hosting lets through): "f." + a
    random value while a sign-in is under way, then "s." + the ID token."""
    env = {"MODERATOR_EMAILS": "mod@example.com"}
    COOKIE = "__session"
    GONE = ("", {"Path=/", "Max-Age=0", "Secure", "HttpOnly", "SameSite=Lax"})

    def start(self, key=KEY, **kw):
        out, code, headers = self.main.page(FakeRequest("POST", "/api/signin/start", key, {}, **kw))
        return code, json.loads(out), headers

    def begin(self, key=KEY):
        """Start a sign-in. Returns (the attempt cookie's value, Google's query parameters)."""
        code, out, headers = self.start(key)
        self.assertEqual(code, 200)
        from urllib.parse import parse_qsl, urlsplit
        url = urlsplit(out["url"])
        self.assertEqual((url.scheme, url.netloc, url.path, url.fragment), ("https", "accounts.google.com", "/o/oauth2/v2/auth", ""))
        self.assertEqual(set(cookies_of(headers)), {self.COOKIE})
        return cookies_of(headers)[self.COOKIE][0], dict(parse_qsl(url.query))

    def finish(self, flow, form, **kw):
        from urllib.parse import urlencode
        cookies = {self.COOKIE: flow} if flow is not None else {}
        raw = form if isinstance(form, bytes) else urlencode(form).encode()
        body, code, headers = self.main.page(FakeRequest("POST", "/signin", raw=raw, cookies=cookies, **kw))
        return code, headers, cookies_of(headers)

    def test_start_sends_the_browser_to_google_with_nothing_secret(self):
        code, out, headers = self.start()
        flow, q = self.begin()
        self.assertEqual({k: q[k] for k in ("client_id", "response_type", "response_mode", "scope", "redirect_uri", "prompt")},
                         {"client_id": CLIENT_ID, "response_type": "id_token", "response_mode": "form_post",
                          "scope": "openid email", "redirect_uri": "https://page.example/signin", "prompt": "select_account"})
        self.assertEqual(set(q), {"client_id", "response_type", "response_mode", "scope", "redirect_uri", "prompt", "state", "nonce"})
        for secret in (KEY, KEY, flow[2:], "owner@example.com"):
            self.assertNotIn(secret, out["url"])
        self.assertRegex(q["state"], r"^[0-9a-f]{64}$")
        self.assertRegex(q["nonce"], r"^[0-9a-f]{64}$")
        self.assertNotEqual(q["state"], q["nonce"])
        value, attrs = cookies_of(headers)[self.COOKIE]
        self.assertRegex(value, r"^f\.[A-Za-z0-9_-]{43}$")
        # SameSite=None: Google's POST back is cross-site, and a Lax cookie would not come with it.
        self.assertEqual(attrs, {"Path=/", "Max-Age=600", "Secure", "HttpOnly", "SameSite=None"})
        self.assertNotEqual(self.begin()[0], self.begin()[0])   # fresh every time

    def test_start_needs_the_key_and_sign_in_set_up(self):
        self.assertEqual(self.start(None)[0], 404)
        self.assertEqual(self.start("wrong")[0], 404)
        self.assertEqual(self.start("owner-token")[0], 404)
        self.assertEqual(self.start(KEY)[0], 200)               # the one link, whoever it is
        main = load_main(GOOGLE_CLIENT_ID="", OWNER_EMAILS="")   # not set up: nothing to start
        out, code, headers = main.page(FakeRequest("POST", "/api/signin/start", KEY, {}))
        self.assertEqual(code, 409)
        self.assertNotIn("Set-Cookie", headers)
        for k in ("GOOGLE_CLIENT_ID", "OWNER_EMAILS"):
            os.environ.pop(k, None)
        self.main = load_main(**self.env)
        for host in ("evil.example/x", "a b", "", "x" * 300, "page.example@evil.example"):
            self.assertEqual(self.start(host=host)[0], 409, host)
        self.assertEqual(self.begin.__func__ and self.main.signin_redirect_uri(FakeRequest("POST", "/", host="127.0.0.1:8080")),
                         "http://127.0.0.1:8080/signin")       # local testing only; everything else is https

    def test_round_trip_makes_an_owner(self):
        flow, q = self.begin()
        token = id_token(nonce=q["nonce"])
        code, headers, cookies = self.finish(flow, {"id_token": token, "state": q["state"]})
        self.assertEqual((code, dict(headers)["Location"]), (303, "/"))
        self.assertEqual(dict(headers)["Cache-Control"], "private, no-store")
        # the attempt is replaced by the session: one cookie, one Set-Cookie header
        self.assertEqual([k for k, _ in headers].count("Set-Cookie"), 1)
        self.assertEqual(cookies, {self.COOKIE: ("s." + token, {"Path=/", "Max-Age=3600", "Secure", "HttpOnly", "SameSite=Lax"})})
        for k, v in headers:
            if k != "Set-Cookie":
                self.assertNotIn(token, v)                       # never in an address
        code, st, _ = call(self.main, "GET", "/api/status", KEY, cookies={self.COOKIE: cookies[self.COOKIE][0]})
        self.assertEqual((st["role"], st["signin"]), ("owner", {"state": "ok"}))
        # an attempt cookie is not a session, and neither is a bare token
        for value in (flow, token, "f." + token, "s." + flow[2:]):
            st = call(self.main, "GET", "/api/status", KEY, cookies={self.COOKIE: value})[1]
            self.assertEqual(st["role"], "friend", value[:12])
        # the cookie without the key is nothing
        out, code, _ = self.main.page(FakeRequest("GET", "/api/status", None, gtoken=token))
        self.assertEqual(code, 404)

    def test_only_the_browser_that_started_it_and_only_this_attempt(self):
        flow, q = self.begin()
        other_flow, other_q = self.begin()
        good = {"id_token": id_token(nonce=q["nonce"]), "state": q["state"]}
        refused = {
            "another browser's attempt": (other_flow, good),
            "wrong state": (flow, dict(good, state="0" * 64)),
            "no state": (flow, {"id_token": good["id_token"]}),
            "malformed cookie": ("f." + "x" * 43 + "!", good),
            "not a form": (flow, b"\xff\xfe"),
            "too big": (flow, b"state=" + q["state"].encode() + b"&id_token=" + b"a" * 9000),
        }
        for why, (cookie, form) in refused.items():
            code, headers, cookies = self.finish(cookie, form)
            # on to the page, not signed in, and told nothing (a slow or doubled sign-in ends here too)
            self.assertEqual((code, dict(headers)["Location"], cookies), (303, "/", {self.COOKIE: self.GONE}), why)
        # No attempt came with it (none, a session, or anything else): nothing is set, so a form
        # another site posts here can't sign anybody out.
        for why, cookie in (("no cookie", None), ("a session", "s." + id_token()), ("junk", "x" * 43), ("old name", None)):
            kw = {"cookies": {"__Host-mc-signin": flow[2:]}} if why == "old name" else {}
            code, headers, cookies = self.finish(cookie, good, **kw) if not kw else (
                lambda r: (r[1], r[2], cookies_of(r[2])))(self.main.page(FakeRequest("POST", "/signin", raw=b"state=" + q["state"].encode(), **kw)))
            self.assertEqual((code, dict(headers)["Location"], cookies), (303, "/", {}), why)
        # a body of unknown or zero length is never read
        for length in (None, 0, 9000):
            req = FakeRequest("POST", "/signin", raw=b"x" * 20000, cookies={self.COOKIE: flow})
            req.content_length = length
            req.get_data = lambda cache=True: self.fail("the body was read")
            self.assertEqual(self.main.page(req)[1], 303, length)
        not_signed_in = {
            "token from another attempt (nonce)": id_token(nonce=other_q["nonce"]),
            "no nonce": id_token(),
            "nonce of the wrong type": id_token(nonce=5),
            "forged": id_token(sig="bad", nonce=q["nonce"]),
            "for another site": id_token(aud="someone-else.apps.googleusercontent.com", nonce=q["nonce"]),
            "expired": id_token(exp=int(time.time()) - 100, nonce=q["nonce"]),
            "wrong issuer": id_token(iss="https://evil.example", nonce=q["nonce"]),
            "missing": "",
        }
        for why, token in not_signed_in.items():
            code, headers, cookies = self.finish(flow, {"id_token": token, "state": q["state"]})
            self.assertEqual((code, cookies), (303, {self.COOKIE: self.GONE}), why)   # back to the page, no session
        # and the real one still works: none of the above used anything up on the server
        self.assertEqual(self.finish(flow, good)[2][self.COOKIE][0], "s." + good["id_token"])

    def test_unverified_or_unknown_accounts_are_signed_in_as_nobody(self):
        flow, q = self.begin()
        for token, state in ((id_token(email="stranger@example.com", nonce=q["nonce"]), "denied"),
                             (id_token(email_verified=False, nonce=q["nonce"]), "denied")):
            code, headers, cookies = self.finish(flow, {"id_token": token, "state": q["state"]})
            self.assertEqual(code, 303)
            st = call(self.main, "GET", "/api/status", KEY, cookies={self.COOKIE: cookies[self.COOKIE][0]})[1]
            self.assertEqual((st["role"], st["signin"]["state"]), ("friend", state))

    def test_made_up_answers_never_reach_the_owners_log(self):
        # Anyone can POST /signin without a key, with a cookie and state of their own making.
        flow = "f." + "A" * 43
        state = self.main._flow_hash("state", flow[2:], "page.example")
        self.main.log_event("warn", "a real problem")
        before, printed = list(self.main._events), []
        self.main.print = lambda *a: printed.append(a)
        try:
            for i in range(self.main.PAGE_EVENTS * 3):
                code, headers, cookies = self.finish(flow, {"id_token": "x.y.z", "state": state})
                self.assertEqual((code, set(cookies)), (303, {self.COOKIE}))
        finally:
            del self.main.print
        self.assertEqual(list(self.main._events), before)   # nothing added, nothing pushed out
        self.assertLessEqual(len(printed), 1)                # and at most one line a minute in Cloud Logging
        self.assertEqual(call(self.main, "GET", "/api/logs", KEY, gtoken=id_token())[1]["lines"][-1][2][-14:], "a real problem")

    def test_unknown_addresses_get_one_fixed_page(self):
        pages = [self.main.page(FakeRequest(m, p, cookies={self.COOKIE: "f." + "A" * 43}))
                 for m, p in (("GET", "/signin"), ("GET", "/nope"), ("POST", "/nope"), ("GET", "/static/nope.js"), ("PUT", "/signin"))]
        for body, code, headers in pages:
            self.assertEqual((code, body, headers["Content-Type"]), (404, self.main.NOT_FOUND_PAGE, "text/html; charset=utf-8"))
            self.assertEqual((headers["Cache-Control"], headers["X-Content-Type-Options"]), ("private, no-store", "nosniff"))
            self.assertNotIn("Set-Cookie", headers)
        for word in (b"signin", b"google", b"key", b"<script>", b"<style", b" style="):
            self.assertNotIn(word, self.main.NOT_FOUND_PAGE.lower())
        body, code, headers = self.main.page(FakeRequest("GET", "/api/nope"))   # the API keeps its JSON 404
        self.assertEqual((code, json.loads(body)), (404, {"error": "Not found."}))

    def test_callback_is_post_only_and_off_without_sign_in(self):
        flow, q = self.begin()
        form = {"id_token": id_token(nonce=q["nonce"]), "state": q["state"]}
        out, code, headers = self.main.page(FakeRequest("GET", "/signin", cookies={self.COOKIE: flow}))
        self.assertEqual(code, 404)
        main = load_main(GOOGLE_CLIENT_ID="")
        from urllib.parse import urlencode
        out, code, headers = main.page(FakeRequest("POST", "/signin", raw=urlencode(form).encode(), cookies={self.COOKIE: flow}))
        self.assertEqual((code, out), (404, main.NOT_FOUND_PAGE))
        self.assertNotIn("Set-Cookie", headers)
        self.assertEqual(main.page(FakeRequest("POST", "/api/signin/start", KEY, {}))[1], 409)

    def test_sign_out_removes_the_cookie(self):
        out, code, headers = self.main.page(FakeRequest("POST", "/api/signout", KEY, {}, gtoken=id_token()))
        self.assertEqual(code, 200)
        self.assertEqual(cookies_of(headers), {self.COOKIE: self.GONE})
        self.assertEqual(self.main.page(FakeRequest("POST", "/api/signout", None, {}))[1], 404)

    def test_the_token_is_read_from_the_cookie_only(self):
        out, code, _ = self.main.page(FakeRequest("GET", "/api/status", KEY, headers={"X-Google-Token": id_token()}))
        self.assertEqual(json.loads(out)["role"], "friend")
        out, code, _ = self.main.page(FakeRequest("GET", "/api/status", KEY, cookies={"mc-g": id_token(), "__Secure-mc-g": id_token(),
                                                                                 "__Host-mc-g": id_token(), "session": "s." + id_token()}))
        self.assertEqual(json.loads(out)["role"], "friend")

    def test_requests_from_another_site_are_refused_even_with_everything_else(self):
        token = id_token()
        for origin, code in (("https://page.example", 200), (None, 200), ("https://evil.example", 404), ("null", 404),
                             ("http://page.example", 404), ("https://page.example.evil.example", 404)):
            headers = {"Origin": origin} if origin else {}
            for method, path, body in (("POST", "/api/stop", {}), ("GET", "/api/status", None), ("POST", "/api/signout", {}),
                                       ("POST", "/api/signin/start", {})):
                self.fresh() if hasattr(self, "fresh") else None
                got = self.main.page(FakeRequest(method, path, KEY, body, headers=headers, gtoken=token))[1]
                self.assertEqual(got == 404, code == 404, (origin, path, got))


class PageSource(unittest.TestCase):
    """The page: nothing of Google's on it; it only ever sends the browser to Google's sign-in address."""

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
        self.assertNotIn('name="referrer"', self.html)

    def test_no_google_script_anywhere(self):
        self.assertEqual(re.findall(r"https://[^\"' ]+", self.js.split("const CMDS")[0]),
                         ["https://accounts.google.com/o/oauth2/v2/auth?"])
        for gone in ("gsi", "createElement(\"script\")", "google.accounts", "X-Google-Token", "mc-gid", "gToken", "postMessage"):
            self.assertNotIn(gone, self.js)
        self.assertRegex(self.js, r"const si = st && st\.signin")
        self.assertNotIn("innerHTML", self.js)

    def test_key_is_kept_and_hidden_before_the_browser_leaves(self):
        fn = re.search(r"async function goSignin\(\) \{(.*?)\n\}", self.js, re.S).group(1)
        self.assertLess(fn.index("r.url.startsWith(GOOGLE_SIGNIN)"), fn.index("location.assign(r.url)"))
        self.assertIn("r.url.includes(KEY)", fn)
        self.assertLess(fn.index("if (!hideKey())"), fn.index("location.assign(r.url)"))
        self.assertEqual(self.js.count("location.assign("), 1)
        hide = re.search(r"function hideKey\(\) \{(.*?)\n\}", self.js, re.S).group(1)
        self.assertIn('sessionStorage.setItem("mc-k", KEY)', hide)
        self.assertIn("history.replaceState(null, \"\", location.pathname)", hide)
        self.assertIn("location.hash === \"\"", hide)
        # The trip to Google itself is unchanged by the key being remembered per device (tests/test_tools.py,
        # RememberedKey): the address is still stripped first, and the tab's copy is what the way back uses.
        self.assertNotIn("localStorage", hide)

    def test_sign_in_buttons_are_our_own_with_googles_mark_unaltered(self):
        with open(os.path.join(ROOT, "functions", "static", "google-g.svg"), "rb") as f:
            svg = f.read()
        import hashlib
        # Google's "G" exactly as Google publishes it: four paths, four colours, nothing else.
        self.assertEqual(hashlib.sha256(svg).hexdigest(), "fc6f20c2f91e7da3ebf423a4ed710cc6ca05c0f5cc0f1b6382774b5409b5f541")
        self.assertEqual(re.findall(rb'fill="(#[0-9A-F]{6})"', svg), [b"#EA4335", b"#4285F4", b"#FBBC05", b"#34A853"])
        for banned in (b"<script", b"href", b"<style", b"<image", b"onload"):
            self.assertNotIn(banned, svg)
        mark = '<span class="gmark"><img src="/static/google-g.svg" alt="" width="18" height="18"></span>'
        self.assertIn(f'<button class="btn iconbtn gsign hide" id="gSignBtn" type="button" aria-label="Sign in with Google" data-tip="Owner or moderator? Sign in with Google">{mark}<span class="ilabel">Sign in</span></button>', self.html)
        self.assertEqual(self.html.count("google-g.svg"), 1)
        main = load_main()
        body, code, h = main.page(FakeRequest("GET", "/static/google-g.svg"))
        self.assertEqual((code, h["Content-Type"], body), (200, "image/svg+xml", svg))

    def test_the_page_never_touches_the_token(self):
        self.assertNotIn("document.cookie", self.js)
        self.assertNotIn("id_token", self.js)


if __name__ == "__main__":
    unittest.main()
