"""Web chat (functions/chat.py): who may read and send, the status, the token, the polling
fallback, sending and its limits, the owner's switch, the linked Minecraft names, the page's
policy, and tidying up after a server that was taken away. Firestore is helpers.FakeFirestore."""

import json
import os
import time
import unittest

from helpers import MOD_EMAIL, OWNER_EMAIL, FakeCompute, FakeFirestore, FakeGCS, FakeRequest, _unb64, id_token, load_main

KEY = "friend-token"
MOD2 = "second.mod@example.org"          # added on the page
STRANGER = "stranger@example.com"
PAGE_SA = "page@test-project.iam.gserviceaccount.com"
API_KEY = "example-browser-key-0123456789abcdef"
SID = "abcd1234efgh"
PLAYERS = ("OwnerName", "TamsinBee", "Pip_Harlow")
CHAT_ENV = {"CHAT_DATABASE": "mc-chat", "CHAT_API_KEY": API_KEY, "PAGE_SA": PAGE_SA}
ROUTES = (("GET", "/api/chat/token"), ("GET", "/api/chat"), ("POST", "/api/chat/send"), ("POST", "/api/chat/off"))
CONNECT = "connect-src 'self' https://firestore.googleapis.com https://identitytoolkit.googleapis.com"


class Base(unittest.TestCase):
    env = {"MODERATOR_EMAILS": MOD_EMAIL, "OWNER_MINECRAFT_NAME": "OwnerName", **CHAT_ENV}
    status = "RUNNING"

    def setUp(self):
        self.main = load_main(**self.env)
        self.addCleanup(lambda: [os.environ.pop(k, None) for k in self.env])
        self.main.ping_cached = lambda host, port: None
        # A clock the tests move by hand (the time module is shared: put it back afterwards).
        real = time.time
        self.now = [real()]
        self.main.time.time = lambda: self.now[0]
        self.addCleanup(setattr, time, "time", real)
        self.fs = FakeFirestore(self.main)
        self.api = FakeCompute(self.main, status=self.status, firestore=self.fs, items=[
            {"key": "mc-defaults", "value": json.dumps({"world": "world", "players": [
                {"name": n, "op": n == "OwnerName"} for n in PLAYERS]})},
            {"key": "mc-roles", "value": json.dumps({"v": 1, "moderators": [MOD2], "history": []})}])
        self.main._api = self.api
        self.fs.set_session(SID)
        self.printed = []
        self.main.print = self.main.chat.print = lambda *a: self.printed.append(" ".join(map(str, a)))
        self.addCleanup(lambda: self.main.chat.__dict__.pop("print", None))

    NOBODY = ("friend", "stranger", "expired")   # the link alone; an account that is nobody here; a sign-in that ran out
    WHO = {"friend": None, "expired": None, "stranger": STRANGER, "moderator": MOD_EMAIL, "mod2": MOD2, "owner": OWNER_EMAIL}

    def call(self, who, method, path, body=None, args=None, headers=None):
        email = self.WHO.get(who, who)
        token = id_token(email=email) if email else None
        if who == "expired":   # the owner's own sign-in, run out: a friend until they sign in again
            token = id_token(email=OWNER_EMAIL, exp=int(self.now[0]) - 100)
        out, code, headers = self.main.page(FakeRequest(method, path, KEY, body, args=args, headers=headers, gtoken=token))
        return code, json.loads(out)

    def chat(self, who):
        return self.call(who, "GET", "/api/status")[1]["chat"]

    def link(self, email, name):
        return self.call("owner", "POST", "/api/roles", {"action": "link", "email": email, "name": name})

    def send(self, who, text="hello", id=None):
        """As the page sends it: every message with an id of its own (a retry passes the same one)."""
        self.ids = getattr(self, "ids", 0) + 1
        return self.call(who, "POST", "/api/chat/send", {"id": id or f"{self.ids:016x}", "text": text})

    def roles(self):
        items = {i["key"]: i["value"] for i in self.api.inst["metadata"]["items"]}
        return json.loads(items["mc-roles"])

    def set_players(self, *names):
        for item in self.api.inst["metadata"]["items"]:
            if item["key"] == "mc-defaults":
                item["value"] = json.dumps({"world": "world", "players": [{"name": n, "op": False} for n in names]})

    def fs_calls(self, kind=""):
        return [c for c in self.fs.calls if kind in c[1]]


class Permissions(Base):
    def test_all_of_chat_is_behind_sign_in_whatever_the_online_names_setting(self):
        self.fs.add_line("chat", "TamsinBee", "for staff eyes")
        for names_on in (True, False):
            self.main.SHOW_ONLINE_NAMES = names_on
            for who, role, staff in (("friend", "friend", False), ("stranger", "friend", False), ("expired", "friend", False),
                                     ("moderator", "moderator", True), ("mod2", "moderator", True), ("owner", "owner", True)):
                with self.subTest(names_on=names_on, who=who):
                    st = self.call(who, "GET", "/api/status")[1]
                    self.assertEqual(st["role"], role)
                    for perm in ("chat.read", "chat.send"):
                        self.assertEqual(perm in st["can"], staff)
                    self.assertEqual("chat.off" in st["can"], who == "owner")
                    self.assertEqual((st["chat"]["read"], st["chat"]["push"]), (staff, staff))
                    self.assertEqual(self.call(who, "GET", "/api/chat")[0], 200 if staff else 403)
                    self.now[0] += 61   # each asks for one token: stay clear of the token limit
                    self.assertEqual(self.call(who, "GET", "/api/chat/token")[0], 200 if staff else 403)

    def test_the_read_routes_refuse_before_anything_is_read_signed_or_counted(self):
        self.fs.add_line("chat", "TamsinBee", "for staff eyes")
        signed = []
        self.main.sign_blob = lambda payload: signed.append(payload) or b"s"
        states = {"friend": "needed", "stranger": "denied", "expired": "invalid"}
        refused = "Only the owner or a moderator can read the chat."
        for names_on in (True, False):
            self.main.SHOW_ONLINE_NAMES = names_on
            for who in self.NOBODY:
                for path, args in (("/api/chat", None), ("/api/chat", {"after": "0"}), ("/api/chat/token", None)):
                    for _ in range(3):
                        self.assertEqual(self.call(who, "GET", path, args=args),
                                         (403, {"error": refused, "signin": {"state": states[who]}}), (who, path))
        self.assertEqual(self.fs.calls, [])                                      # Firestore was never asked
        self.assertEqual((signed, [c for c in self.api.calls if c[1].endswith(":signBlob")]), ([], []))
        chat = self.main.CHAT
        self.assertEqual((chat._minted, chat._all_minted, chat._meta, chat._feed, chat._window), ({}, [], None, None, None))

    def test_a_friends_status_says_nothing_about_the_chat(self):
        # The same fixed object whatever is going on: no line, no count of lines, no session id, no name.
        self.link(MOD_EMAIL, "TamsinBee")
        fixed = {"read": False, "push": False, "send": False, "name": None, "why": "friend", "off": False, "max": 100, "gap": 2}
        quiet = {who: self.call(who, "GET", "/api/status")[1] for who in self.NOBODY}
        for i in range(7):
            self.fs.add_line("chat", "TamsinBee", f"secret words {i}")
        self.call("moderator", "GET", "/api/chat")          # staff are reading: the lines are held in memory now
        self.send("moderator", "more secret words")
        for names_on in (True, False):
            self.main.SHOW_ONLINE_NAMES = names_on
            for who in self.NOBODY:
                st = self.call(who, "GET", "/api/status")[1]
                self.assertEqual(st["chat"], fixed, who)
                self.assertEqual(st, quiet[who], who)       # byte for byte what it was before anybody spoke
                self.assertNotIn("chat.read", st["can"])
                text = json.dumps(st)
                for word in ("secret", SID, "TamsinBee", "lines", "sid"):
                    self.assertNotIn(word, text, (who, word))
        self.call("owner", "POST", "/api/chat/off", {"off": True})
        self.assertEqual(self.chat("friend"), dict(fixed, off=True))            # the switch is no secret

    def test_friends_still_get_the_online_list_as_before(self):
        # Unchanged from before the chat: names when SHOW_ONLINE_NAMES, else none; never tied to chat.read.
        self.main.guest_stats = lambda: {"at": self.now[0], "day": "2026-01-01", "online": ["TamsinBee", "Nobody_Listed"],
                                         "players": [], "month_seconds": 0, "spark": []}
        self.main.ping_cached = lambda host, port: {"online": 1, "max": 20, "version": "1.20.1"}
        self.api.inst["lastStartTimestamp"] = "2020-01-01T00:00:00+00:00"
        for names_on, want in ((True, ["TamsinBee"]), (False, [])):
            self.main.SHOW_ONLINE_NAMES = names_on
            st = self.call("friend", "GET", "/api/status")[1]
            self.assertEqual((st["online_players"], st["chat"]["read"]), (want, False))
            self.assertEqual(self.call("moderator", "GET", "/api/status")[1]["online_players"], ["TamsinBee"])

    def test_the_table(self):
        self.assertEqual(self.main.PERMS["chat.read"], ("moderator", "owner"))
        self.assertEqual(self.main.PERMS["chat.send"], ("moderator", "owner"))
        self.assertEqual(self.main.PERMS["chat.off"], ("owner",))
        self.assertFalse(self.main.may(None, "chat.read"))

    def test_without_the_key_or_from_another_site_nothing_answers(self):
        for method, path in ROUTES:
            out, code, _ = self.main.page(FakeRequest(method, path, "wrong-key", {} if method == "POST" else None))
            self.assertEqual((code, json.loads(out)), (404, {"error": "Not found."}))
            if method == "POST":
                code, out = self.call("owner", method, path, {"text": "hi", "off": True}, headers={"Origin": "https://evil.example"})
                self.assertEqual((code, out.get("error")), (404, "Not found."))
        self.assertEqual(self.fs.outs(), [])
        self.assertNotIn("chat_off", self.roles())


class Status(Base):
    def test_shapes(self):
        self.link(MOD_EMAIL, "TamsinBee")
        base = {"max": 100, "gap": 2, "off": False}
        nobody = {**base, "read": False, "push": False, "send": False, "name": None, "why": "friend"}
        staff = {**base, "read": True, "push": True}
        for who in self.NOBODY:
            self.assertEqual(self.chat(who), nobody, who)
        self.assertEqual(self.chat("mod2"), {**staff, "send": False, "name": None, "why": "no_name"})
        self.assertEqual(self.chat("moderator"), {**staff, "send": True, "name": "TamsinBee", "why": None})
        self.assertEqual(self.chat("owner"), {**staff, "send": True, "name": "OwnerName", "why": None})

    def test_a_name_taken_off_the_allowlist(self):
        self.link(MOD_EMAIL, "TamsinBee")
        self.set_players("OwnerName", "Pip_Harlow")
        self.assertEqual(self.chat("moderator"), {"read": True, "push": True, "send": False, "name": "TamsinBee",
                                                  "why": "not_listed", "off": False, "max": 100, "gap": 2})
        mods = self.call("owner", "GET", "/api/status")[1]["moderators"]
        self.assertEqual(mods, [{"email": MOD_EMAIL, "tfvars": True, "mc": "TamsinBee", "mc_ok": False},
                                {"email": MOD2, "tfvars": False, "mc": None, "mc_ok": False}])
        self.set_players("Pip_Harlow")   # the owner's own entry too
        self.assertEqual((self.chat("owner")["send"], self.chat("owner")["why"]), (False, "not_listed"))

    def test_the_owner_name_is_spelled_as_the_allowlist_spells_it(self):
        self.assertEqual(self.main.OWNER_MC_NAME, "ownername")
        self.assertEqual(self.chat("owner")["name"], "OwnerName")
        self.assertEqual(self.send("owner")[1]["name"], "OwnerName")

    def test_an_owner_without_a_minecraft_name(self):
        self.main.OWNER_MC_NAME = ""
        self.assertEqual((self.chat("owner")["name"], self.chat("owner")["why"]), (None, "no_name"))
        self.assertEqual(self.send("owner"), (403, {"error": self.main.chat.WHY["no_name"], "why": "no_name", "signin": {"state": "ok"}}))

    def test_the_switch(self):
        self.link(MOD_EMAIL, "TamsinBee")
        self.call("owner", "POST", "/api/chat/off", {"off": True})
        for who, why, name in (("friend", "friend", None), ("moderator", "off", "TamsinBee"), ("mod2", "off", None),
                               ("owner", "off", "OwnerName")):
            got = self.chat(who)
            self.assertEqual((got["read"], got["send"], got["off"], got["why"], got["name"]),
                             (who != "friend", False, True, why, name), who)

    def test_friends_and_moderators_never_get_names_or_addresses(self):
        self.link(MOD_EMAIL, "TamsinBee")
        self.assertNotIn("TamsinBee", json.dumps(self.chat("friend")))
        self.assertNotIn("moderators", self.call("moderator", "GET", "/api/status")[1])
        self.assertNotIn("example", json.dumps(self.call("moderator", "GET", "/api/status")[1]["chat"]))

    def test_the_status_never_asks_firestore_while_the_server_runs(self):
        for who in ("friend", "moderator", "owner"):
            self.call(who, "GET", "/api/status")
        self.assertEqual(self.fs.calls, [])


class FeatureOff(Base):
    env = {"MODERATOR_EMAILS": MOD_EMAIL, "OWNER_MINECRAFT_NAME": "OwnerName"}

    def test_status_is_null_and_the_routes_dont_exist(self):
        self.assertFalse(self.main.CHAT.on)
        for who in ("friend", "moderator", "owner"):
            st = self.call(who, "GET", "/api/status")[1]
            self.assertIsNone(st["chat"])
            for method, path in ROUTES:
                self.assertEqual(self.call(who, method, path, {} if method == "POST" else None),
                                 (404, {"error": "Not found."}), path)
        self.assertNotIn("chat.read", self.call("friend", "GET", "/api/status")[1]["can"])   # nothing to read
        self.assertEqual(self.call("friend", "GET", "/api/nothing"), (404, {"error": "Not found."}))
        self.assertEqual(self.fs.calls, [])

    def test_stopped_too_and_nothing_is_tidied(self):
        self.api.inst["status"] = "TERMINATED"
        self.assertIsNone(self.call("owner", "GET", "/api/status")[1]["chat"])
        self.assertEqual(self.fs.calls, [])

    def test_names_can_still_be_linked(self):
        code, st = self.link(MOD_EMAIL, "TamsinBee")
        self.assertEqual((code, st["moderators"][0]["mc"], st["chat"]), (200, "TamsinBee", None))

    def test_the_page_policy_is_untouched(self):
        _, code, headers = self.main.page(FakeRequest("GET", "/"))
        self.assertEqual(headers, self.main.INDEX_HEADERS)
        self.assertEqual(headers["Content-Security-Policy"], self.main.CSP)
        self.assertNotIn("googleapis", json.dumps(headers))

    def test_half_or_malformed_settings_mean_off(self):
        for env in ({"CHAT_DATABASE": "mc-chat"}, {"CHAT_API_KEY": API_KEY}, {"CHAT_DATABASE": "Mc_Chat", "CHAT_API_KEY": API_KEY},
                    {"CHAT_DATABASE": "ab", "CHAT_API_KEY": API_KEY}, {"CHAT_DATABASE": "mc-chat-", "CHAT_API_KEY": API_KEY},
                    {"CHAT_DATABASE": "mc-chat", "CHAT_API_KEY": "short"}, {"CHAT_DATABASE": "mc-chat", "CHAT_API_KEY": API_KEY + '"><'},
                    {"CHAT_DATABASE": "mc-chat/../x", "CHAT_API_KEY": API_KEY}):
            main = load_main(**env)
            [os.environ.pop(k, None) for k in env]
            self.assertFalse(main.CHAT.on, env)
            self.assertEqual(main.CHAT.routes(), set())
            self.assertEqual(main.CHAT.index_headers, {})
            self.assertFalse(any("chat" in p for _, p in main.ROUTES))


class Policy(Base):
    def test_only_the_index_page_may_reach_firestore(self):
        _, code, headers = self.main.page(FakeRequest("GET", "/"))
        csp = headers["Content-Security-Policy"]
        self.assertEqual(csp, self.main.CSP.replace("connect-src 'self'", CONNECT))
        self.assertIn(CONNECT + ";", csp)
        self.assertEqual({k: v for k, v in headers.items() if k != "Content-Security-Policy"},
                         {k: v for k, v in self.main.INDEX_HEADERS.items() if k != "Content-Security-Policy"})
        self.assertNotIn("securetoken", csp)           # the browser asks us again instead of refreshing
        self.assertIn("script-src 'self';", csp)
        for path in ("/privacy", "/seed", "/static/app.js", "/nowhere"):
            other = self.main.page(FakeRequest("GET", path))[2]["Content-Security-Policy"]
            self.assertIn("connect-src 'self';", other, path)
        self.assertIn("connect-src 'self';", self.main.page(FakeRequest("GET", "/api/status", KEY))[2]["Content-Security-Policy"])

    def test_the_routes_are_real_routes(self):
        self.assertLessEqual(set(ROUTES), self.main.ROUTES)
        self.assertFalse(any(p.startswith("/__/") for _, p in ROUTES))   # Firebase Hosting keeps that prefix


class Token(Base):
    def test_claims(self):
        signed = []
        self.main.sign_blob = lambda payload: signed.append(payload) or b"\xfb\xff\x00sig"
        code, out = self.call("moderator", "GET", "/api/chat/token")
        self.assertEqual(code, 200)
        self.assertEqual({k: v for k, v in out.items() if k != "token"},
                         {"until": int(self.now[0] * 1000) + 1200_000, "project": "test-project", "database": "mc-chat",
                          "key": API_KEY, "signin": {"state": "ok"}})
        head, body, sig = out["token"].split(".")
        self.assertRegex(out["token"], r"^[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+$")   # base64url, no padding
        self.assertEqual(signed, [f"{head}.{body}".encode()])
        self.assertEqual(sig, "-_8Ac2ln")
        self.assertEqual(_unb64(head), {"alg": "RS256", "typ": "JWT"})
        iat = int(self.now[0])
        self.assertEqual(_unb64(body), {
            "iss": PAGE_SA, "sub": PAGE_SA,
            "aud": "https://identitytoolkit.googleapis.com/google.identity.identitytoolkit.v1.IdentityToolkit",
            "iat": iat, "exp": iat + 600, "uid": "mc-chat-viewer",
            "claims": {"mc_chat": True, "until": int(self.now[0] * 1000) + 1200_000}})   # twenty minutes

    def test_the_same_token_for_everybody_with_no_trace_of_who_asked(self):
        self.link(MOD_EMAIL, "TamsinBee")
        for who in ("mod2", "moderator", "owner"):
            claims = _unb64(self.call(who, "GET", "/api/chat/token")[1]["token"].split(".")[1])
            self.assertEqual((claims["uid"], set(claims["claims"])), ("mc-chat-viewer", {"mc_chat", "until"}))
            self.assertNotIn("example.com", json.dumps(claims).replace(PAGE_SA, ""))
            self.assertNotIn("TamsinBee", json.dumps(claims))

    def test_through_the_fake_iam_call(self):
        code, out = self.call("owner", "GET", "/api/chat/token")
        self.assertEqual(code, 200)
        (call,) = [c for c in self.api.calls if c[1].endswith(":signBlob")]
        self.assertIn(f"/serviceAccounts/{PAGE_SA}:signBlob", call[1])
        self.assertEqual(self.fs.calls, [])   # a token needs nothing from Firestore

    def test_a_removed_moderator_gets_no_more_tokens(self):
        self.assertEqual(self.call("mod2", "GET", "/api/chat/token")[0], 200)
        self.call("owner", "POST", "/api/roles", {"action": "remove", "email": MOD2})
        self.assertEqual(self.call("mod2", "GET", "/api/chat/token")[0], 403)

    def test_a_ceiling_for_each_account(self):
        most = self.main.chat.TOKENS_ACCOUNT
        for i in range(most):
            self.assertEqual(self.call("moderator", "GET", "/api/chat/token")[0], 200, i)
            self.now[0] += 1
        code, out = self.call("moderator", "GET", "/api/chat/token")
        self.assertEqual((code, out["wait"]), (429, 60 - most))
        self.assertEqual(self.call("owner", "GET", "/api/chat/token")[0], 200)     # another account: its own count
        self.assertEqual(self.call("mod2", "GET", "/api/chat/token")[0], 200)
        self.now[0] += 60 - most
        self.assertEqual(self.call("moderator", "GET", "/api/chat/token")[0], 200)

    def test_a_ceiling_for_the_whole_page(self):
        signed = []
        self.main.sign_blob = lambda payload: signed.append(1) or b"s"
        mods = [f"mod{i}@example.org" for i in range(19)]
        for item in self.api.inst["metadata"]["items"]:
            if item["key"] == "mc-roles":
                item["value"] = json.dumps({"v": 1, "moderators": mods, "history": []})
        self.now[0] += 10   # the role check re-reads the list
        most = self.main.chat.TOKENS_ACCOUNT
        self.main.chat.TOKENS_PAGE = 100
        self.addCleanup(setattr, self.main.chat, "TOKENS_PAGE", 120)
        codes = [self.call(who, "GET", "/api/chat/token")[0] for who in mods for _ in range(most)]
        self.assertEqual((codes[:100], set(codes[100:]), len(signed)), ([200] * 100, {429}, 100))
        self.assertEqual(self.call("owner", "GET", "/api/chat/token")[0], 429)
        self.assertFalse(hasattr(self.main.chat, "TOKENS_ADDRESS"))   # nobody is counted by address any more

    def test_signing_trouble_is_a_502(self):
        def broken(payload):
            raise self.main.ComputeError("POST signBlob: HTTP 403")
        self.main.sign_blob = broken
        code, out = self.call("moderator", "GET", "/api/chat/token")
        self.assertEqual((code, "token" in out), (502, False))
        self.main.PAGE_SA = ""
        self.assertEqual(self.call("owner", "GET", "/api/chat/token")[0], 502)


class Feed(Base):
    def feed(self, who="moderator", after=None):
        return self.call(who, "GET", "/api/chat", args={} if after is None else {"after": after})

    def test_lines_oldest_first(self):
        self.fs.add_line("join", "TamsinBee", t=1000)
        self.fs.add_line("chat", "TamsinBee", "hello there", t=2000)
        self.fs.add_line("web", "Pip_Harlow", "hi from the page", t=3000, id="0123456789abcdef")
        self.fs.add_line("death", "TamsinBee", "was slain by Zombie", t=4000)
        self.fs.add_line("adv", "TamsinBee", "has made the advancement [Acquire Hardware]", t=5000)
        self.fs.add_line("leave", "TamsinBee", t=6000)
        code, out = self.feed()
        self.assertEqual(code, 200)
        self.assertEqual(out, {"sid": SID, "signin": {"state": "ok"}, "lines": [
            {"n": 1, "t": 1000, "k": "join", "who": "TamsinBee", "text": ""},
            {"n": 2, "t": 2000, "k": "chat", "who": "TamsinBee", "text": "hello there"},
            {"n": 3, "t": 3000, "k": "web", "who": "Pip_Harlow", "text": "hi from the page", "id": "0123456789abcdef"},
            {"n": 4, "t": 4000, "k": "death", "who": "TamsinBee", "text": "was slain by Zombie"},
            {"n": 5, "t": 5000, "k": "adv", "who": "TamsinBee", "text": "has made the advancement [Acquire Hardware]"},
            {"n": 6, "t": 6000, "k": "leave", "who": "TamsinBee", "text": ""}]})

    def test_after(self):
        for i in range(5):
            self.fs.add_line("chat", "TamsinBee", f"line {i + 1}")
        self.assertEqual([x["n"] for x in self.feed(after="3")[1]["lines"]], [4, 5])
        self.assertEqual(self.feed(after="5")[1]["lines"], [])
        for odd in ("-1", "x", "1.5", "", "9" * 40, " 2"):
            self.assertEqual(len(self.feed(after=odd)[1]["lines"]), 5, odd)

    def test_only_the_newest_200(self):
        for i in range(1, 231):
            self.fs.put(f"sessions/{SID}/lines/{i:010d}", {"n": i, "t": i, "k": "chat", "who": "TamsinBee", "text": "x"})
        lines = self.feed()[1]["lines"]
        self.assertEqual((len(lines), lines[0]["n"], lines[-1]["n"]), (200, 31, 230))
        (query,) = [c for c in self.fs.calls if c[1].endswith(":runQuery")]
        self.assertEqual(query[1], f"/sessions/{SID}:runQuery")
        self.assertEqual(self.fs.queries[0]["limit"], 200)

    def test_hostile_documents(self):
        good = {"n": 950, "t": 5, "k": "chat", "who": "TamsinBee", "text": "fine"}
        bad = [
            dict(good, k="system"), dict(good, k="CHAT"), dict(good, k=""), dict(good, k=7),     # not one of the kinds
            dict(good, who="Tamsin Bee"), dict(good, who="ab"), dict(good, who="<b>bold</b>"), dict(good, who="x" * 17),
            dict(good, who="TamsinBee\n"), dict(good, n=0), dict(good, n=-4), dict(good, n="7"), dict(good, t=-1),
            dict(good, n=2**60), dict(good, text=""), dict(good, text="\x07\u202e"),            # nothing left to show
            dict(good, text="x" * 5000),                                                        # absurdly long: not a chat line
            dict(good, k="join", text="joined with words"),
            dict(good, k="web"), dict(good, k="web", id="0123456789ABCDEF"), dict(good, k="web", id="0123456789abcdef0"),
            dict(good, k="web", id="../../meta/curren"),
            {k: v for k, v in good.items() if k != "n"}, {k: v for k, v in good.items() if k != "t"},
            {k: v for k, v in good.items() if k != "k"}, {k: v for k, v in good.items() if k != "who"}, {},
        ]
        for i, fields in enumerate(bad):
            self.fs.put(f"sessions/{SID}/lines/bad{i:03d}", {**fields, "n": 800 + i} if fields.get("n") == 950 else fields)
        # Values of the wrong type altogether, as only a raw write could make them.
        self.fs.put(f"sessions/{SID}/lines/raw1", {"n": {"integerValue": "900"}, "t": {"integerValue": "1"},
                                                   "k": {"stringValue": "chat"}, "who": {"stringValue": "TamsinBee"},
                                                   "text": {"mapValue": {"fields": {}}}}, raw=True)
        self.fs.put(f"sessions/{SID}/lines/raw2", {"n": {"integerValue": "9e9"}, "t": {"doubleValue": 1.5}, "k": {"nullValue": None},
                                                   "who": {"arrayValue": {}}, "text": {"stringValue": "x"}}, raw=True)
        self.fs.put(f"sessions/{SID}/lines/raw3", {"n": {"doubleValue": 901.5}, "t": "5", "k": None}, raw=True)
        self.fs.put(f"sessions/{SID}/lines/0000000950", good)
        code, out = self.feed()
        self.assertEqual((code, out["lines"]), (200, [good]))

    def test_a_system_line_has_no_name(self):
        self.fs.add_line("sys", "", "[Server] Restarting in 5 minutes", t=1000)
        self.fs.add_line("chat", "TamsinBee", "ok", t=2000)
        self.fs.add_line("sys", "", "<Pip_Harlow> not really Pip_Harlow", t=3000)       # stays the server's, as written
        self.fs.add_line("sys", "", "* TamsinBee waves", t=4000)
        code, out = self.feed()
        self.assertEqual((code, out["lines"]), (200, [
            {"n": 1, "t": 1000, "k": "sys", "who": "", "text": "[Server] Restarting in 5 minutes"},
            {"n": 2, "t": 2000, "k": "chat", "who": "TamsinBee", "text": "ok"},
            {"n": 3, "t": 3000, "k": "sys", "who": "", "text": "<Pip_Harlow> not really Pip_Harlow"},
            {"n": 4, "t": 4000, "k": "sys", "who": "", "text": "* TamsinBee waves"}]))
        self.assertIn("sys", self.main.chat.KINDS)

    def test_a_system_line_with_a_name_or_without_text_is_dropped(self):
        good = {"n": 50, "t": 5, "k": "sys", "who": "", "text": "[Server] hello"}
        bad = [dict(good, who="TamsinBee"), dict(good, who="Server"), dict(good, who=" "), dict(good, who="System"),
               dict(good, who=0), dict(good, text=""), dict(good, text="   "), dict(good, text="\x07\u202e"), dict(good, text=7),
               dict(good, text="x" * 5000), {k: v for k, v in good.items() if k != "who"},
               {k: v for k, v in good.items() if k != "text"}, dict(good, k="SYS"), dict(good, k="system")]
        for i, fields in enumerate(bad):
            self.fs.put(f"sessions/{SID}/lines/bad{i:03d}", dict(fields, n=10 + i))
        # No other kind may go without a name.
        for i, kind in enumerate(("chat", "join", "leave", "death", "adv", "web")):
            self.fs.put(f"sessions/{SID}/lines/anon{i}", {"n": 30 + i, "t": 5, "k": kind, "who": "", "id": "0123456789abcdef",
                                                          "text": "" if kind in ("join", "leave") else "words"})
        self.fs.put(f"sessions/{SID}/lines/0000000050", dict(good, id="0123456789abcdef", html="<b>"))   # extras aren't passed on
        code, out = self.feed()
        self.assertEqual((code, out["lines"]), (200, [good]))

    def test_system_text_is_cleaned_like_any_other(self):
        self.fs.add_line("sys", "", "  \u00a7c[Server]\x1b[0m from 203.0.113.9 <b>hi</b>\n" + "x" * 300, t=1)
        (line,) = self.feed()[1]["lines"]
        self.assertEqual((line["who"], len(line["text"])), ("", 256))
        self.assertTrue(line["text"].startswith("[Server] from [ip] <b>hi</b>x"))

    def test_friends_get_no_system_lines_either(self):
        self.fs.add_line("sys", "", "[Server] for staff eyes")
        self.fs.calls.clear()
        for who in self.NOBODY:
            self.assertEqual(self.call(who, "GET", "/api/chat")[0], 403)
            self.assertNotIn("staff eyes", json.dumps(self.call(who, "GET", "/api/status")[1]))
        self.assertEqual(self.fs.calls, [])

    def test_text_is_cleaned_but_stays_text(self):
        cases = [
            ("<img src=x onerror=alert(1)>", "<img src=x onerror=alert(1)>"),     # text: the page writes it with textContent
            ("a\x00b\x1b[31mc\x7f", "abc"), ("line\nbreak\rhere", "linebreakhere"), ("tab\there", "tab here"),
            ("\u202eevil\u2066 \u200bzero", "evil zero"), ("\u00a7cred \u00a7lbold\u00a7", "red bold"),
            ("from 203.0.113.9:25565 ok", "from [ip]:25565 ok"), ("  padded  ", "padded"),
            ("x" * 300, "x" * 256), ("\u00e9\u4e2d\U0001f600 ok", "\u00e9\u4e2d\U0001f600 ok"),
        ]
        for i, (raw, _) in enumerate(cases):
            self.fs.add_line("chat", "TamsinBee", raw, n=i + 1, t=1)
        self.assertEqual([x["text"] for x in self.feed()[1]["lines"]], [want for _, want in cases])

    def test_an_id_only_on_a_web_line_and_extra_fields_are_not_passed_on(self):
        self.fs.add_line("chat", "TamsinBee", "hi", t=1, id="0123456789abcdef", html="<b>", expireAt=5, role="owner")
        self.assertEqual(self.feed()[1]["lines"], [{"n": 1, "t": 1, "k": "chat", "who": "TamsinBee", "text": "hi"}])

    def test_one_read_a_second_for_everybody(self):
        self.fs.add_line("chat", "TamsinBee", "one")
        for who in ("mod2", "moderator", "owner", "mod2"):
            self.assertEqual(len(self.feed(who)[1]["lines"]), 1)
        self.assertEqual([c[:2] for c in self.fs.calls], [("GET", "/meta/current"), ("POST", f"/sessions/{SID}:runQuery")])
        self.fs.add_line("chat", "TamsinBee", "two")
        self.now[0] += 0.9
        self.assertEqual(len(self.feed()[1]["lines"]), 1)            # still the kept answer
        self.now[0] += 0.2
        self.assertEqual(len(self.feed()[1]["lines"]), 2)
        self.assertEqual(len(self.fs_calls(":runQuery")), 2)
        self.assertEqual(len(self.fs_calls("/meta/current")), 1)     # the session itself: every 5 s
        self.now[0] += 4
        self.feed()
        self.assertEqual(len(self.fs_calls("/meta/current")), 2)
        self.assertTrue(all(timeout <= 5 for _, _, timeout in self.fs.calls))

    def test_nothing_a_caller_sends_costs_a_read(self):
        # Whatever is asked and however fast, Firestore sees one bounded query a second, and the whole
        # window is read once.
        for i in range(200):
            self.fs.add_line("chat", "TamsinBee", f"line {i + 1}")
        self.feed()
        self.assertEqual((len(self.fs.queries), self.fs.read), (1, 201))
        tries = [{"after": a} for a in ("0", "-1", "199", "200", "999999", "x", "", "0 ", "00", "1e3", "9" * 40)] + [
            {"after": "0", "sid": "othersession1"}, {"sid": ""}, {"full": "1", "limit": "100000", "reset": "true"},
            {"after": "0", "v": "123"}, {"after": ["0", "5"]}, {}]
        for who in ("mod2", "moderator", "owner"):
            for args in tries:
                for headers in (None, {"Cache-Control": "no-cache", "Pragma": "no-cache", "X-Forwarded-For": "198.51.100.7"}):
                    code, out = self.call(who, "GET", "/api/chat", args=args, headers=headers)
                    self.assertEqual((code, out["sid"]), (200, SID), args)
        self.assertEqual((len(self.fs.queries), self.fs.read), (1, 201))          # all from the kept answer
        self.assertEqual(len(self.feed(after="0")[1]["lines"]), 200)
        # A minute of hammering with every trick: sixty queries, each for "newer than line 200", one read each.
        for _ in range(60):
            self.now[0] += 1.01
            for args in tries:
                self.call("mod2", "GET", "/api/chat", args=args)
        self.assertEqual(len(self.fs.queries), 61)
        self.assertTrue(all(q["where"]["fieldFilter"]["value"] == {"integerValue": "200"} and q["limit"] == 200
                            for q in self.fs.queries[1:]))
        self.assertEqual(self.fs.read, 201 + 60 + len(self.fs_calls("/meta/current")) - 1)
        self.assertLessEqual(len(self.fs_calls("/meta/current")), 14)
        self.assertLessEqual(3600 // self.main.chat.FEED_CACHE, 3600)             # the bound in chat.py: reads an hour, idle

    def test_a_refresh_asks_only_for_lines_newer_than_the_ones_held(self):
        newer = lambda n: {"fieldFilter": {"field": {"fieldPath": "n"}, "op": "GREATER_THAN", "value": {"integerValue": str(n)}}}  # noqa: E731
        for i in range(200):
            self.fs.add_line("chat", "TamsinBee", f"line {i + 1}")
        self.assertEqual(len(self.feed()[1]["lines"]), 200)
        self.assertNotIn("where", self.fs.queries[0])                # a session not seen before: the whole window, once
        self.assertEqual(self.fs.read, 201)                          # 200 lines and meta/current
        # Nothing new: the next refresh is bounded by n > the newest line held, and costs one read.
        self.now[0] += 1.1
        self.assertEqual(len(self.feed()[1]["lines"]), 200)
        self.assertEqual(self.fs.queries[1]["where"], newer(200))
        self.assertEqual(self.fs.queries[1]["orderBy"], [{"field": {"fieldPath": "n"}, "direction": "DESCENDING"}])
        self.assertEqual(self.fs.read, 202)
        # Polling on with nothing said: one read a refresh, never the window again.
        for _ in range(50):
            self.now[0] += 1.1
            self.feed()
        self.assertTrue(all(q["where"] == newer(200) for q in self.fs.queries[1:]))
        self.assertLessEqual(self.fs.read, 202 + 50 + 25)            # + meta/current every 5 s
        # New lines are read alone, and the window slides as the agent's does.
        self.fs.add_line("chat", "Pip_Harlow", "two hundred and one")
        self.fs.add_line("leave", "Pip_Harlow")
        before = self.fs.read
        self.now[0] += 1.1
        lines = self.feed()[1]["lines"]
        self.assertEqual((len(lines), lines[0]["n"], lines[-1]["n"], lines[-2]["text"]), (200, 3, 202, "two hundred and one"))
        self.assertLessEqual(self.fs.read - before, 3)
        self.now[0] += 1.1
        self.feed()
        self.assertEqual(self.fs.queries[-1]["where"], newer(202))
        self.assertEqual([x["n"] for x in self.feed(after="200")[1]["lines"]], [201, 202])

    def test_a_bad_line_is_read_once_not_at_every_refresh(self):
        self.fs.add_line("chat", "TamsinBee", "fine")
        self.fs.add_line("system", "TamsinBee", "not a kind")
        self.assertEqual(len(self.feed()[1]["lines"]), 1)
        self.now[0] += 1.1
        self.feed()
        self.assertEqual(self.fs.queries[-1]["where"]["fieldFilter"]["value"], {"integerValue": "2"})

    def test_a_failed_refresh_keeps_the_window(self):
        self.fs.add_line("chat", "TamsinBee", "one")
        self.feed()
        self.fs.fail = lambda method, path: path.endswith(":runQuery")
        self.now[0] += 1.1
        self.assertEqual(self.feed("owner")[0], 502)
        self.fs.fail = None
        self.fs.add_line("chat", "TamsinBee", "two")
        self.now[0] += 1.1
        self.assertEqual([x["text"] for x in self.feed()[1]["lines"]], ["one", "two"])
        self.assertIn("where", self.fs.queries[-1])

    def test_no_session(self):
        for make in (lambda: self.fs.set_session(""), lambda: self.fs.docs.clear(),
                     lambda: self.fs.put("meta/current", {"sid": "../../x"}), lambda: self.fs.put("meta/current", {"sid": 12345678})):
            self.main.CHAT._meta = None
            self.fs.calls.clear()
            make()
            self.assertEqual(self.feed(), (200, {"sid": "", "lines": [], "signin": {"state": "ok"}}))
            self.assertEqual(self.fs_calls(":runQuery"), [])

    def test_a_new_session_is_read_whole_and_never_mixed_with_the_old_one(self):
        for i in range(3):
            self.fs.add_line("chat", "TamsinBee", "old")
        self.assertEqual(len(self.feed()[1]["lines"]), 3)
        self.fs.set_session("newsession99")
        self.fs.add_line("join", "Pip_Harlow")
        self.now[0] += 5.1
        out = self.feed()[1]
        self.assertEqual((out["sid"], [(x["n"], x["k"]) for x in out["lines"]]), ("newsession99", [(1, "join")]))
        self.assertNotIn("where", self.fs.queries[-1])
        self.assertTrue(self.fs.calls[-1][1].startswith("/sessions/newsession99:"))

    def test_firestore_down(self):
        self.fs.fail = True
        code, out = self.feed("owner")
        self.assertEqual((code, set(out)), (502, {"error", "signin"}))
        self.assertEqual(self.feed("moderator"), (502, {"error": self.main.FRIEND_ERROR, "signin": {"state": "ok"}}))
        self.assertEqual(len(self.fs.calls), 1)        # the failure is kept too: one wait, not one per caller
        self.fs.fail = None
        self.now[0] += 5.1
        self.assertEqual(self.feed()[0], 200)

    def test_a_timeout_is_a_502_not_a_crash(self):
        self.fs.fail = self.main.requests.RequestException("read timed out")
        self.assertEqual(self.feed("owner")[0], 502)

    def test_only_document_gets_queries_and_commits(self):
        # The function's role has no more than that on the database: no transactions, no listing collections.
        self.fs.add_line("chat", "TamsinBee", "one")
        self.feed()
        self.link(MOD_EMAIL, "TamsinBee")
        self.send("moderator")
        self.api.inst["status"] = "TERMINATED"
        self.call("friend", "GET", "/api/status")
        kinds = {(m, "/meta/current" if p == "/meta/current" else p.rsplit(":", 1)[-1]) for m, p, _ in self.fs.calls}
        self.assertEqual(kinds, {("GET", "/meta/current"), ("POST", "runQuery"), ("POST", "commit")})
        with open(os.path.join(os.path.dirname(self.main.chat.__file__), "chat.py")) as f:
            src = f.read()
        for word in (":beginTransaction", ":rollback", ":batchGet", ":listCollectionIds", "transaction\":", "newTransaction"):
            self.assertNotIn(word, src)


class Send(Base):
    def setUp(self):
        super().setUp()
        self.link(MOD_EMAIL, "TamsinBee")
        self.link(MOD2, "Pip_Harlow")
        self.printed.clear()

    def test_a_message_goes_out(self):
        code, out = self.send("moderator", "  hello everyone  ")
        self.assertEqual(code, 200)
        self.assertRegex(out["id"], r"^[0-9a-f]{16}$")
        self.assertEqual(out, {"id": out["id"], "name": "TamsinBee", "text": "hello everyone", "signin": {"state": "ok"}})
        ms = int(self.now[0] * 1000)
        self.assertEqual(self.fs.outs(), [{"id": out["id"], "name": "TamsinBee", "text": "hello everyone", "t": ms,
                                           "expireAt": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(int(self.now[0]) + 3600))}])
        self.assertIn(f"sessions/{SID}/out/{out['id']}", self.fs.docs)
        # Exactly the REST shape the agent reads.
        self.assertEqual(self.fs.docs[f"sessions/{SID}/out/{out['id']}"]["t"], {"integerValue": str(ms)})
        self.assertEqual(self.fs.docs[f"sessions/{SID}/out/{out['id']}"]["text"], {"stringValue": "hello everyone"})

    def test_the_log_line_has_the_name_and_role_but_not_the_words_or_the_address(self):
        self.send("moderator", "a secret plan")
        (line,) = [p for p in self.printed if p.startswith("chat:")]
        self.assertEqual(line, "chat: TamsinBee (moderator) sent a message from the page (13 characters)")
        self.assertNotIn("secret", " ".join(self.printed))
        self.assertNotIn("example", " ".join(self.printed))

    def test_the_sender_never_chooses_the_name(self):
        code, out = self.call("moderator", "POST", "/api/chat/send", {"text": "hi", "name": "OwnerName", "who": "OwnerName", "id": "00000000000000aa"})
        self.assertEqual((code, out["name"]), (200, "TamsinBee"))
        self.assertEqual(self.fs.outs()[0]["name"], "TamsinBee")

    def test_friends_are_refused(self):
        for who in ("friend", "stranger"):
            code, out = self.send(who)
            self.assertEqual((code, out["why"], out["error"]), (403, "friend", "Only the owner or a moderator can send chat messages."))
        self.assertEqual(self.fs.outs(), [])
        self.assertEqual(self.fs.calls, [])

    def test_no_linked_name(self):
        self.link(MOD2, "")
        code, out = self.send("mod2")
        self.assertEqual((code, out["why"]), (403, "no_name"))
        self.assertEqual(self.fs.outs(), [])

    def test_the_name_is_checked_against_the_allowlist_at_every_send(self):
        self.assertEqual(self.send("moderator")[0], 200)
        self.set_players("OwnerName", "Pip_Harlow")
        self.now[0] += 10
        code, out = self.send("moderator")
        self.assertEqual((code, out["why"]), (403, "not_listed"))
        self.set_players("OwnerName", "tamsinbee")        # back, spelled differently: the allowlist's spelling goes out
        code, out = self.send("moderator")
        self.assertEqual((code, out["name"]), (200, "tamsinbee"))
        self.assertEqual([o["name"] for o in self.fs.outs()], ["TamsinBee", "tamsinbee"])

    def test_a_removed_moderator_cant_send(self):
        self.assertEqual(self.send("mod2")[0], 200)
        self.call("owner", "POST", "/api/roles", {"action": "remove", "email": MOD2})
        self.now[0] += 10
        code, out = self.send("mod2")
        self.assertEqual((code, out["why"]), (403, "friend"))

    def test_text(self):
        ok = [("x" * 100, "x" * 100), ("/op TamsinBee", "/op TamsinBee"), ("@a hello @e[type=cow]", "@a hello @e[type=cow]"),
              ("\u00a7cred \u00a7kalert", "red alert"), ("two\nlines\r\nhere", "two lines here"), ("tab\tbed", "tab bed"),
              ("a  b   c", "a  b   c"), ("\u202egnp.exe\u202c", "gnp.exe"), ("\x1b[2Jclear", "clear"), ("bell\x07\x00", "bell"),
              ('say "hi" \\ {json}', 'say "hi" \\ {json}'), ("<b>bold</b>", "<b>bold</b>"), ("\u00e9\u4e2d\U0001f600", "\u00e9\u4e2d\U0001f600"),
              ("  " + "y" * 100 + " \n", "y" * 100), ("1.2.3.4 is my address", "1.2.3.4 is my address")]
        for raw, want in ok:
            self.now[0] += 61
            code, out = self.send("owner", raw)
            self.assertEqual((code, out.get("text")), (200, want), repr(raw))
            self.assertEqual(self.fs.outs()[-1]["text"], want)
        sent = len(self.fs.outs())
        self.now[0] += 61
        bad = ["", " ", "   \t \n ", "\u00a7c", "\u200b\u200e", "\x00\x1f", "x" * 101, " " + "x" * 101 + " ", "\ud83d", "ok \udc00",
               None, 7, ["hi"], {"text": "hi"}, True, "x" * 3000]
        for raw in bad:
            code, out = self.send("owner", raw)
            self.assertEqual((code, set(out)), (400, {"error", "signin"}), repr(raw))
        self.assertEqual(self.call("owner", "POST", "/api/chat/send", {"id": "00000000000000ab"})[0], 400)
        self.assertEqual(len(self.fs.outs()), sent)
        # Too long is refused, never cut; and none of those tries counted against the limits.
        self.assertIn("101 characters", self.send("owner", "x" * 101)[1]["error"])
        self.assertEqual(self.send("owner", "fine")[0], 200)

    def test_one_message_every_two_seconds(self):
        self.assertEqual(self.chat("moderator")["gap"], 2)
        self.assertEqual(self.send("moderator")[0], 200)
        code, out = self.send("moderator")
        self.assertEqual((code, out), (429, {"error": "One message every 2 seconds. Try again in 2 seconds.", "wait": 2,
                                             "limit": "gap", "signin": {"state": "ok"}}))
        self.now[0] += 0.5
        self.assertEqual(self.send("moderator")[1]["wait"], 2)        # whole seconds, rounded up
        self.now[0] += 0.6
        code, out = self.send("moderator")
        self.assertEqual((code, out["wait"], out["error"]), (429, 1, "One message every 2 seconds. Try again in 1 second."))
        self.assertEqual(self.send("mod2")[0], 200)                   # each account has its own
        self.assertEqual(self.send("owner")[0], 200)
        self.now[0] += 0.9
        # Being refused was not held against them: two seconds after the message, not after the last try.
        self.assertEqual(self.send("moderator")[0], 200)
        self.assertEqual(len(self.fs.outs()), 4)

    def test_a_queue_sent_as_fast_as_allowed(self):
        # What the page does with messages typed in a row: send, and after a 429 wait exactly "wait" seconds.
        start, sent = self.now[0], []
        for i in range(12):
            code, out = self.send("moderator", f"queued {i}")
            while code == 429:
                self.now[0] += out["wait"]
                code, out = self.send("moderator", f"queued {i}")
            self.assertEqual(code, 200, i)                            # one wait is always enough
            sent.append(round(self.now[0] - start))
        self.assertEqual(sent, [0, 2, 4, 6, 8, 10, 12, 14, 16, 18, 60, 62])
        self.assertEqual([o["text"] for o in self.fs.outs()], [f"queued {i}" for i in range(12)])   # in order

    def test_ten_a_minute(self):
        start = self.now[0]
        for i in range(10):
            self.assertEqual(self.send("moderator", f"message {i}")[0], 200, i)
            self.now[0] += 5
        code, out = self.send("moderator")                            # 50 s after the first
        self.assertEqual((code, out), (429, {"error": "That's 10 messages in a minute. Try again in 10 seconds.", "wait": 10,
                                             "limit": "account", "signin": {"state": "ok"}}))
        self.assertEqual(self.send("mod2")[0], 200)
        self.now[0] = start + 59.5
        self.assertEqual(self.send("moderator")[1]["wait"], 1)
        self.now[0] = start + 60
        self.assertEqual(self.send("moderator")[0], 200)
        self.assertEqual(len(self.fs.outs()), 12)

    def test_wait_is_the_longest_of_the_limits_in_the_way(self):
        for i in range(10):                                           # ten in 18 s: the gap and the minute both apply
            self.assertEqual(self.send("moderator")[0], 200, i)
            self.now[0] += 2
        self.now[0] -= 1                                              # 1 s after the tenth, 19 s after the first
        code, out = self.send("moderator")
        self.assertEqual((code, out["limit"], out["wait"]), (429, "account", 41))
        # The page-wide limit, hit by others, while this account is also inside its own gap.
        self.main.CHAT._all_sent = [self.now[0] - 30] * 30
        self.main.CHAT._sent = {self.main.email_key(MOD2): [self.now[0] - 1]}
        code, out = self.send("mod2")
        self.assertEqual((code, out["limit"], out["wait"]), (429, "page", 30))
        self.main.CHAT._all_sent = [self.now[0] - 59.5] * 30
        code, out = self.send("mod2")
        self.assertEqual((code, out["limit"], out["wait"]), (429, "gap", 1))

    def test_thirty_a_minute_for_the_whole_page(self):
        # Many moderators, each well inside their own limits.
        mods = [f"mod{i}@example.org" for i in range(8)]
        names = [f"Player_{i}" for i in range(8)]
        self.set_players(*PLAYERS, *names)
        for item in self.api.inst["metadata"]["items"]:
            if item["key"] == "mc-roles":
                item["value"] = json.dumps({"v": 1, "moderators": mods, "history": [], "names": dict(zip(mods, names))})
        self.now[0] += 10   # the role check re-reads the list
        start = self.now[0]
        for i in range(30):
            self.assertEqual(self.send(mods[i % 8], f"m{i}")[0], 200, i)
            self.now[0] += 1
        code, out = self.send("owner")
        self.assertEqual((code, out["wait"], out["limit"]), (429, 30, "page"))
        self.assertEqual(out["error"], "The page is sending a lot right now. Try again in 30 seconds.")
        self.assertEqual(len(self.fs.outs()), 30)
        self.now[0] = start + 60
        self.assertEqual(self.send("owner")[0], 200)

    def test_the_switch_blocks_everybody(self):
        self.assertEqual(self.call("owner", "POST", "/api/chat/off", {"off": True})[0], 200)
        for who in ("moderator", "mod2", "owner"):
            self.assertEqual(self.send(who), (409, {"error": "The owner has turned off sending from the page.", "why": "off",
                                                    "signin": {"state": "ok"}}))
        self.assertEqual(self.send("friend")[1]["why"], "friend")
        self.assertEqual(self.fs.outs(), [])
        self.assertEqual(self.call("mod2", "GET", "/api/chat")[0], 200)            # reading stays
        self.now[0] += 61
        self.assertEqual(self.call("moderator", "GET", "/api/chat/token")[0], 200)
        self.call("owner", "POST", "/api/chat/off", {"off": False})
        self.assertEqual(self.send("moderator")[0], 200)

    def test_stopped_server(self):
        stopped = (409, {"error": "The server isn't running.", "why": "stopped", "signin": {"state": "ok"}})
        for status in ("TERMINATED", "STOPPING", "PROVISIONING", "STAGING", "SUSPENDED"):
            self.api.inst["status"] = status
            self.assertEqual(self.send("moderator"), stopped, status)
        self.api.inst["status"] = "RUNNING"
        self.fs.set_session("")                    # running, but the agent hasn't opened a session
        self.main.CHAT._meta = None
        for _ in range(3):
            self.assertEqual(self.send("moderator"), stopped)
        self.fs.set_session(SID)
        self.main.CHAT._meta = None
        self.assertEqual(self.send("moderator")[0], 200)      # none of the refusals counted
        self.assertEqual(len(self.fs.outs()), 1)

    def test_firestore_down_is_a_502_and_nothing_counts(self):
        self.fs.fail = lambda method, path: path == ":commit"
        for _ in range(12):
            code, out = self.send("moderator")
            self.assertEqual((code, set(out)), (502, {"error", "signin"}))
        self.assertEqual(self.send("owner")[0], 502)
        self.fs.fail = self.main.requests.RequestException("timed out")
        self.main.CHAT._meta = None
        self.assertEqual(self.send("moderator")[0], 502)
        self.fs.fail = None
        self.now[0] += 5.1
        self.assertEqual(self.send("moderator")[0], 200)
        self.assertEqual(self.send("owner")[0], 200)
        self.assertEqual(len(self.fs.outs()), 2)
        self.assertEqual(self.main.CHAT._all_sent, [self.now[0]] * 2)

    def test_the_order_of_the_checks(self):
        # Everything wrong at once: each fix reveals the next refusal.
        self.call("owner", "POST", "/api/chat/off", {"off": True})
        self.link(MOD2, "")
        self.api.inst["status"] = "TERMINATED"
        self.assertEqual(self.send("friend", "")[1]["why"], "friend")
        self.assertEqual(self.send("mod2", "")[1]["why"], "off")
        self.call("owner", "POST", "/api/chat/off", {"off": False})
        self.assertEqual(self.send("mod2", "")[1]["why"], "no_name")
        self.link(MOD2, "Pip_Harlow")
        self.set_players("OwnerName")
        self.assertEqual(self.send("mod2", "")[1]["why"], "not_listed")
        self.set_players(*PLAYERS)
        self.assertEqual(self.send("mod2", "")[0], 400)
        self.assertEqual(self.send("mod2", "hi")[1]["why"], "stopped")
        self.assertEqual(self.fs_calls(":commit"), [])

    def test_bad_bodies(self):
        for raw in (b"not json", b"[1]", b'"text"', b"x" * 5000):
            out, code, _ = self.main.page(FakeRequest("POST", "/api/chat/send", KEY, raw=raw, gtoken=id_token(email=OWNER_EMAIL)))
            self.assertEqual(code, 400, raw[:20])
        self.assertEqual(self.fs.outs(), [])

    # -- one message, however often it is asked for ----------------------------------------------

    ID = "0123456789abcdef"

    def test_the_document_and_the_answer_carry_the_browsers_id(self):
        code, out = self.send("moderator", "hi", id=self.ID)
        self.assertEqual((code, out), (200, {"id": self.ID, "name": "TamsinBee", "text": "hi", "signin": {"state": "ok"}}))
        self.assertEqual(list(self.fs.docs), ["meta/current", f"sessions/{SID}/out/{self.ID}"])
        self.assertEqual(self.fs.outs()[0]["id"], self.ID)
        (commit,) = [c for c in self.api.firestore.calls if c[1] == ":commit"]
        self.assertEqual(self.fs.commits[-1]["writes"][0]["currentDocument"], {"exists": False})   # create, never overwrite
        self.assertEqual(self.fs.take_out()[0]["id"], self.ID)                                    # and so does the web line

    def test_an_id_is_needed(self):
        for bad in (None, "", "x", "0123456789abcde", "0123456789abcdef0", "0123456789ABCDEF", "0123456789abcdeg", " 123456789abcdef",
                    "0123456789abcdef\n", "../../meta/curren", 1234567890123456, ["0123456789abcdef"], {"a": 1}, True):
            code, out = self.call("moderator", "POST", "/api/chat/send", {"id": bad, "text": "hi"})
            self.assertEqual((code, out), (400, {"error": "Bad request.", "signin": {"state": "ok"}}), repr(bad))
        self.assertEqual(self.call("moderator", "POST", "/api/chat/send", {"text": "hi"})[0], 400)
        self.assertEqual((self.fs.outs(), self.fs.calls), ([], []))
        self.assertEqual(self.send("moderator")[0], 200)              # and none of it counted

    def test_the_same_id_twice_is_one_message(self):
        first = self.send("moderator", "only once", id=self.ID)
        again = self.send("moderator", "only once", id=self.ID)       # the first answer was lost: the browser asks again
        self.assertEqual(first, (200, {"id": self.ID, "name": "TamsinBee", "text": "only once", "signin": {"state": "ok"}}))
        self.assertEqual(again, (200, {**first[1], "again": True}))
        self.assertEqual([o["text"] for o in self.fs.outs()], ["only once"])
        self.assertEqual(len(self.fs_calls(":commit")), 1)            # nothing written the second time
        self.assertEqual(len(self.main.CHAT._all_sent), 1)            # and counted once
        self.assertEqual(len([p for p in self.printed if "sent a message" in p]), 1)
        for _ in range(20):                                           # however often
            self.assertEqual(self.send("moderator", "only once", id=self.ID), again)
        self.assertEqual((len(self.fs.outs()), len(self.main.CHAT._all_sent)), (1, 1))

    def test_a_repeat_is_answered_even_while_the_sender_is_limited(self):
        self.assertEqual(self.send("moderator", "one", id=self.ID)[0], 200)
        self.assertEqual(self.send("moderator", "two")[0], 429)       # a new message: inside the gap
        code, out = self.send("moderator", "one", id=self.ID)         # the old one again: no limit applies
        self.assertEqual((code, out["again"], "wait" in out), (200, True, False))
        self.now[0] += 2
        for i in range(9):                                            # now at ten a minute
            self.assertEqual(self.send("moderator", f"more {i}")[0], 200)
            self.now[0] += 2
        self.assertEqual(self.send("moderator", "eleven")[1]["limit"], "account")
        self.assertEqual(self.send("moderator", "one", id=self.ID)[0], 200)
        self.assertEqual(len(self.fs.outs()), 10)
        # A repeat doesn't push the sender's next message back either.
        self.assertEqual(self.main.CHAT._sent[self.main.email_key(MOD_EMAIL)][-1], self.now[0] - 2)

    def test_a_repeat_after_the_agent_took_the_message_writes_nothing(self):
        self.send("moderator", "taken", id=self.ID)
        self.fs.take_out()                                            # said in the game; the document is gone
        self.assertEqual(self.fs.outs(), [])
        self.now[0] += 119
        code, out = self.send("moderator", "taken", id=self.ID)
        self.assertEqual((code, out["again"]), (200, True))
        self.assertEqual(self.fs.outs(), [])                          # not written again: players see it once
        self.assertEqual(len(self.fs_calls(":commit")), 1)
        self.assertEqual([x["text"] for x in self.fs.lines()], ["taken"])

    def test_a_new_id_is_a_new_message(self):
        self.send("moderator", "same words", id=self.ID)
        self.now[0] += 2
        code, out = self.send("moderator", "same words", id="fedcba9876543210")   # TRY AGAIN, or said twice on purpose
        self.assertEqual((code, "again" in out), (200, False))
        self.assertEqual([o["id"] for o in self.fs.outs()], [self.ID, "fedcba9876543210"])
        self.assertEqual(len(self.main.CHAT._all_sent), 2)

    def test_an_id_is_forgotten_after_two_minutes_and_the_memory_is_bounded(self):
        chat = self.main.CHAT
        self.send("moderator", "old", id=self.ID)
        self.fs.take_out()
        self.now[0] += 121
        self.assertEqual(self.send("owner")[0], 200)
        self.assertNotIn(self.ID, chat._done)                         # pruned
        chat._done = {f"a{i:015x}": (self.now[0] - 60 + i / 100, "somebody", {}) for i in range(600)}
        self.now[0] += 1
        self.assertEqual(self.send("mod2")[0], 200)
        self.assertEqual(len(chat._done), self.main.chat.SENT_KEPT)
        self.assertNotIn(f"a{0:015x}", chat._done)                     # the oldest went
        self.assertIn(f"a{599:015x}", chat._done)

    def test_another_accounts_id_is_a_plain_refusal(self):
        self.send("moderator", "mine", id=self.ID)
        code, out = self.send("mod2", "theirs", id=self.ID)
        self.assertEqual((code, out), (409, {"error": "That message couldn't be sent. Try again.", "signin": {"state": "ok"}}))
        self.assertNotIn("mine", json.dumps(out))
        self.assertNotIn("TamsinBee", json.dumps(out))
        self.assertEqual([o["text"] for o in self.fs.outs()], ["mine"])
        self.assertEqual(self.send("mod2", "theirs")[0], 200)         # it didn't count against them

    def test_a_fresh_instance_cant_write_a_waiting_message_twice(self):
        # The write went through, the answer was lost, and the instance that remembered is gone.
        self.send("moderator", "once", id=self.ID)
        chat = self.main.CHAT
        chat._done, chat._sent, chat._all_sent = {}, {}, []
        code, out = self.send("moderator", "once", id=self.ID)
        self.assertEqual((code, out), (200, {"id": self.ID, "name": "TamsinBee", "text": "once", "again": True,
                                             "signin": {"state": "ok"}}))
        self.assertEqual([o["text"] for o in self.fs.outs()], ["once"])
        self.assertEqual((chat._all_sent, chat._sent[self.main.email_key(MOD_EMAIL)]), ([], []))   # nothing went out: nothing counted
        self.assertEqual(self.send("moderator", "next")[0], 200)
        self.assertEqual(self.send("moderator", "once", id=self.ID)[1]["again"], True)            # remembered from here on
        self.assertEqual(len(self.fs_calls(":commit")), 3)

    def test_a_failed_send_can_be_tried_again_with_the_same_id(self):
        self.fs.fail = lambda method, path: path == ":commit"
        self.assertEqual(self.send("moderator", "third time lucky", id=self.ID)[0], 502)
        self.assertEqual(self.send("moderator", "third time lucky", id=self.ID)[0], 502)
        self.api.inst["status"], self.fs.fail = "TERMINATED", None
        self.assertEqual(self.send("moderator", "third time lucky", id=self.ID)[1]["why"], "stopped")
        self.api.inst["status"] = "RUNNING"
        code, out = self.send("moderator", "third time lucky", id=self.ID)
        self.assertEqual((code, "again" in out), (200, False))        # nothing was remembered for the failures
        self.assertEqual((len(self.fs.outs()), len(self.main.CHAT._all_sent)), (1, 1))

    def test_what_the_agent_does_next_shows_in_the_feed(self):
        sent = self.send("moderator", "over to you")[1]
        self.fs.take_out()
        self.assertEqual(self.fs.outs(), [])
        (line,) = self.call("owner", "GET", "/api/chat")[1]["lines"]
        self.assertEqual((line["k"], line["who"], line["text"], line["id"]), ("web", "TamsinBee", "over to you", sent["id"]))


class Off(Base):
    def off(self, who, value):
        return self.call(who, "POST", "/api/chat/off", {"off": value})

    def test_owner_only(self):
        for who in ("friend", "stranger", "moderator", "mod2"):
            code, out = self.off(who, True)
            self.assertEqual((code, out["error"]), (403, "Only the owner can turn web chat off or on."))
        self.assertNotIn("chat_off", self.roles())
        self.assertFalse(self.chat("owner")["off"])

    def test_on_and_off_and_the_fresh_status_comes_back(self):
        code, st = self.off("owner", True)
        self.assertEqual((code, st["message"], st["chat"]["off"], st["chat"]["why"], st["role"]),
                         (200, "Sending from the page is off.", True, "off", "owner"))
        self.assertIs(self.roles()["chat_off"], True)
        self.assertEqual(self.roles()["moderators"], [MOD2])          # the rest of the key is kept
        writes = len([c for c in self.api.calls if c[1] == "/setMetadata"])
        self.off("owner", True)                                       # already off: nothing written
        self.assertEqual(len([c for c in self.api.calls if c[1] == "/setMetadata"]), writes)
        code, st = self.off("owner", False)
        self.assertEqual((code, st["message"], st["chat"]["off"], st["chat"]["send"]), (200, "Sending from the page is on.", False, True))
        self.assertNotIn("chat_off", self.roles())
        self.assertEqual(self.fs.calls, [])
        self.assertNotIn("example", " ".join(self.printed))

    def test_only_true_or_false(self):
        for value in ("true", 1, 0, None, "off", [True]):
            self.assertEqual(self.off("owner", value)[0], 400, value)
        self.assertEqual(self.call("owner", "POST", "/api/chat/off", {})[0], 400)
        self.assertNotIn("chat_off", self.roles())

    def test_only_a_real_true_in_the_stored_key_counts(self):
        for stored, want in ((True, True), ("true", False), (1, False), (None, False), ({"a": 1}, False)):
            got = self.main.parse_roles(json.dumps({"v": 1, "moderators": [], "history": [], "chat_off": stored}))
            self.assertIs(got["chat_off"], want, stored)


class Link(Base):
    def test_linking_and_clearing(self):
        code, st = self.link(MOD2, "Pip_Harlow")
        self.assertEqual((code, st["message"]), (200, f"{MOD2} chats as Pip_Harlow."))
        self.assertEqual(st["moderators"], [{"email": MOD_EMAIL, "tfvars": True, "mc": None, "mc_ok": False},
                                            {"email": MOD2, "tfvars": False, "mc": "Pip_Harlow", "mc_ok": True}])
        self.assertEqual(self.roles()["names"], {MOD2: "Pip_Harlow"})
        self.assertEqual(self.chat("mod2")["name"], "Pip_Harlow")
        code, st = self.link(MOD2, "TamsinBee")                       # one name for each account: the new one replaces it
        self.assertEqual((code, self.roles()["names"]), (200, {MOD2: "TamsinBee"}))
        code, st = self.link(MOD2, "")
        self.assertEqual((code, st["message"], st["moderators"][1]["mc"]), (200, f"{MOD2} has no Minecraft name now.", None))
        self.assertNotIn("names", self.roles())
        self.assertEqual(self.link(MOD2, "")[0], 200)                 # clearing nothing is fine
        self.assertEqual(self.chat("mod2")["why"], "no_name")
        self.assertNotIn("example", " ".join(self.printed))

    def test_a_moderator_from_tfvars(self):
        code, st = self.link(MOD_EMAIL.upper(), "tamsinbee")          # stored as the allowlist spells it
        self.assertEqual((code, st["moderators"][0]), (200, {"email": MOD_EMAIL, "tfvars": True, "mc": "TamsinBee", "mc_ok": True}))
        self.assertEqual(self.roles()["names"], {MOD_EMAIL: "TamsinBee"})
        self.assertEqual(self.roles()["moderators"], [MOD2])          # still not a page-added moderator
        self.assertEqual(self.chat("moderator")["name"], "TamsinBee")

    def test_gmail_addresses_match_the_way_role_checks_do(self):
        self.call("owner", "POST", "/api/roles", {"action": "add", "email": "some.body@gmail.com"})
        self.assertEqual(self.link("SomeBody@googlemail.com", "Pip_Harlow")[0], 200)
        self.assertEqual(self.roles()["names"], {"some.body@gmail.com": "Pip_Harlow"})
        self.now[0] += 10
        self.assertEqual(self.chat("s.o.m.e.body@gmail.com")["name"], "Pip_Harlow")
        self.assertEqual(self.send("somebody@gmail.com")[1]["name"], "Pip_Harlow")

    def test_owner_only(self):
        for who in ("friend", "stranger", "moderator", "mod2"):
            code, out = self.call(who, "POST", "/api/roles", {"action": "link", "email": MOD2, "name": "Pip_Harlow"})
            self.assertEqual(code, 403, who)
        self.assertNotIn("names", self.roles())

    def test_the_rules(self):
        self.link(MOD_EMAIL, "TamsinBee")
        for email, name, code, say in (
                (MOD2, "Not_Listed", 409, "Not_Listed isn't on the allowlist. Add the player first."),
                (MOD2, "TamsinBee", 409, "TamsinBee is already linked to another moderator."),
                (MOD2, "TAMSINBEE", 409, "TamsinBee is already linked to another moderator."),
                (MOD2, "OwnerName", 409, "That's the owner's own name."),
                (MOD2, "ownername", 409, "That's the owner's own name."),
                (MOD2, "no", 400, "That doesn't look like a Minecraft name."),
                (MOD2, "has space", 400, "That doesn't look like a Minecraft name."),
                (MOD2, "x" * 17, 400, "That doesn't look like a Minecraft name."),
                (MOD2, "<script>", 400, "That doesn't look like a Minecraft name."),
                (MOD2, None, 400, "That doesn't look like a Minecraft name."),
                (MOD2, 7, 400, "That doesn't look like a Minecraft name."),
                (STRANGER, "Pip_Harlow", 404, "That address isn't a moderator."),
                (STRANGER, "", 404, "That address isn't a moderator."),
                ("not an address", "Pip_Harlow", 400, "That doesn't look like an e-mail address."),
                (None, "Pip_Harlow", 400, "That doesn't look like an e-mail address."),
                (OWNER_EMAIL, "Pip_Harlow", 400, "That's an owner's address. The owner's name is owner_minecraft_name in terraform.tfvars.")):
            got, out = self.link(email, name)
            self.assertEqual((got, out.get("error")), (code, say), (email, name))
        self.assertEqual(self.roles()["names"], {MOD_EMAIL: "TamsinBee"})
        self.assertEqual(self.link(MOD_EMAIL, "tamsinbee")[0], 200)   # their own name again: fine

    def test_names_survive_adding_and_removing_moderators_and_the_switch(self):
        self.link(MOD_EMAIL, "TamsinBee")
        self.link(MOD2, "Pip_Harlow")
        self.call("owner", "POST", "/api/chat/off", {"off": True})
        self.assertEqual(self.call("owner", "POST", "/api/roles", {"action": "add", "email": "third@example.org"})[0], 200)
        self.assertEqual(self.roles()["names"], {MOD_EMAIL: "TamsinBee", MOD2: "Pip_Harlow"})
        self.assertIs(self.roles()["chat_off"], True)
        self.assertEqual(self.call("owner", "POST", "/api/roles", {"action": "remove", "email": "third@example.org"})[0], 200)
        self.assertEqual(self.roles()["names"], {MOD_EMAIL: "TamsinBee", MOD2: "Pip_Harlow"})
        self.assertIs(self.roles()["chat_off"], True)
        self.assertEqual(len(self.roles()["history"]), 2)

    def test_removing_a_moderator_drops_their_name(self):
        self.link(MOD_EMAIL, "TamsinBee")
        self.link(MOD2, "Pip_Harlow")
        code, st = self.call("owner", "POST", "/api/roles", {"action": "remove", "email": MOD2})
        self.assertEqual(code, 200)
        self.assertEqual(self.roles()["names"], {MOD_EMAIL: "TamsinBee"})
        self.assertNotIn("Pip_Harlow", json.dumps(st["moderators"]))
        # Added again later, they start without a name, and the name is free for somebody else.
        self.call("owner", "POST", "/api/roles", {"action": "add", "email": MOD2})
        self.now[0] += 10
        self.assertEqual(self.chat("mod2")["why"], "no_name")

    def test_the_stored_names_are_checked_again_on_every_read(self):
        doc = {"v": 1, "moderators": [MOD2], "history": [], "names": {
            MOD2: "Pip_Harlow", MOD2.upper(): "TamsinBee",            # the same account twice: the first stays
            MOD_EMAIL: "pip_harlow",                                  # somebody else's name already
            STRANGER: "TamsinBee", OWNER_EMAIL: "TamsinBee",          # not moderators
            "not an address": "TamsinBee", "x@example.org": 7}}
        self.assertEqual(self.main.parse_roles(json.dumps(doc))["names"], {MOD2: "Pip_Harlow"})
        for names in ({MOD2: "OwnerName"}, {MOD2: "has space"}, {MOD2: ""}, {MOD2: None}, {MOD2: ["Pip_Harlow"]},
                      {MOD2: "x" * 17}, [MOD2, "Pip_Harlow"], "Pip_Harlow", None, 5):
            self.assertEqual(self.main.parse_roles(json.dumps(dict(doc, names=names)))["names"], {}, names)
        self.assertEqual(self.main.parse_roles(json.dumps(dict(doc, names={MOD_EMAIL: "TamsinBee"})))["names"],
                         {MOD_EMAIL: "TamsinBee"})                    # a moderator from tfvars
        self.assertEqual(self.main.parse_roles("{broken"), {"moderators": [], "history": [], "names": {}, "chat_off": False})


class StateBucket(Base):
    """With a state bucket the names and the switch live in roles.json beside the moderators, saved
    with its generation like every roles change; nothing about them is on the VM."""
    env = {**Base.env, "STATE_BUCKET": "mc-state-test"}

    def setUp(self):
        super().setUp()
        self.gcs = FakeGCS("mc-state-test")
        self.main._gcs_request = self.gcs

    def record(self):
        return self.gcs.live("roles.json")

    def meta(self):
        return {i["key"]: i["value"] for i in self.api.inst["metadata"]["items"]}

    def set_old_roles(self, doc):
        for item in self.api.inst["metadata"]["items"]:
            if item["key"] == "mc-roles":
                item["value"] = json.dumps(doc)

    def wrote_roles_to_the_vm(self):
        return [c for c in self.api.calls if c[1] == "/setMetadata" and any(i["key"] == "mc-roles" for i in c[2]["items"])]

    def moved(self):
        """After the one-time move: the record exists and mc-roles is off the VM."""
        self.call("owner", "GET", "/api/status")
        self.call("owner", "GET", "/api/status")
        self.assertNotIn("mc-roles", self.meta())
        self.api.calls.clear()

    def test_the_move_from_mc_roles_carries_the_names_and_the_switch(self):
        history = [{"at": 1700000000, "op": "add", "email": MOD2}]
        self.set_old_roles({"v": 1, "moderators": [MOD2], "history": history, "chat_off": True, "names": {
            MOD2: "Pip_Harlow", MOD_EMAIL: "TamsinBee", "gone@example.org": "Friend_1", "x": 5}})
        st = self.call("owner", "GET", "/api/status")[1]
        self.assertEqual(self.record(), {"v": 1, "moderators": [MOD2], "history": history, "chat_off": True,
                                         "names": {MOD2: "Pip_Harlow", MOD_EMAIL: "TamsinBee"}})   # and nothing invalid
        self.assertEqual((st["chat"]["off"], [m["mc"] for m in st["moderators"]]), (True, ["TamsinBee", "Pip_Harlow"]))
        self.call("owner", "GET", "/api/status")              # the next status check takes the old key off the VM
        self.assertNotIn("mc-roles", self.meta())
        self.assertEqual(self.chat("mod2"), {"read": True, "push": True, "send": False, "name": "Pip_Harlow", "why": "off",
                                             "off": True, "max": 100, "gap": 2})

    def test_a_move_with_no_names_stores_exactly_what_it_did_before_the_chat(self):
        self.call("owner", "GET", "/api/status")
        self.assertEqual(self.record(), {"v": 1, "moderators": [MOD2], "history": []})

    def test_names_and_the_switch_are_saved_in_the_record_and_never_on_the_vm(self):
        self.moved()
        self.assertEqual(self.link(MOD2, "Pip_Harlow")[0], 200)
        self.assertEqual(self.link(MOD_EMAIL, "tamsinbee")[0], 200)
        code, st = self.call("owner", "POST", "/api/chat/off", {"off": True})
        self.assertEqual((code, st["chat"]["off"]), (200, True))
        self.assertEqual(self.record(), {"v": 1, "moderators": [MOD2], "history": [], "chat_off": True,
                                         "names": {MOD2: "Pip_Harlow", MOD_EMAIL: "TamsinBee"}})
        self.assertNotIn("mc-roles", self.meta())
        self.assertEqual(self.wrote_roles_to_the_vm(), [])
        for word in ("chat_off", "names", "moderators", MOD2, MOD_EMAIL):   # (the names themselves are on the allowlist)
            self.assertNotIn(word, json.dumps(self.meta()))
        # They take effect at once, for the people they are about.
        self.assertEqual((self.chat("mod2")["name"], self.chat("mod2")["why"]), ("Pip_Harlow", "off"))
        self.call("owner", "POST", "/api/chat/off", {"off": False})
        self.assertNotIn("chat_off", self.record())
        self.assertEqual(self.send("mod2")[1]["name"], "Pip_Harlow")
        self.assertEqual(self.send("moderator")[1]["name"], "TamsinBee")
        self.assertEqual(self.link(MOD2, "")[0], 200)
        self.assertEqual(self.record()["names"], {MOD_EMAIL: "TamsinBee"})
        self.assertEqual(self.send("mod2")[1]["why"], "no_name")
        self.assertEqual(self.wrote_roles_to_the_vm(), [])

    def test_adding_keeps_them_and_removing_a_moderator_drops_their_name(self):
        self.moved()
        self.link(MOD2, "Pip_Harlow")
        self.link(MOD_EMAIL, "TamsinBee")
        self.call("owner", "POST", "/api/chat/off", {"off": True})
        self.assertEqual(self.call("owner", "POST", "/api/roles", {"action": "add", "email": "third@example.org"})[0], 200)
        self.assertEqual((self.record()["names"], self.record()["chat_off"], self.record()["moderators"]),
                         ({MOD2: "Pip_Harlow", MOD_EMAIL: "TamsinBee"}, True, [MOD2, "third@example.org"]))
        code, st = self.call("owner", "POST", "/api/roles", {"action": "remove", "email": MOD2})
        self.assertEqual(code, 200, st)
        self.assertEqual((self.record()["names"], self.record()["chat_off"]), ({MOD_EMAIL: "TamsinBee"}, True))
        self.assertNotIn("Pip_Harlow", json.dumps(self.record()))
        self.assertEqual(self.chat("mod2")["why"], "friend")          # at once
        self.assertEqual(self.wrote_roles_to_the_vm(), [])
        self.assertNotIn("mc-roles", self.meta())

    def test_a_change_from_elsewhere_in_between_is_the_settings_conflict(self):
        self.moved()
        self.link(MOD2, "Pip_Harlow")
        real = self.gcs.__call__

        def racing(method, url, **kw):
            if method == "POST" and kw.get("params", {}).get("name") == "roles.json":
                self.gcs.put("roles.json", {"v": 1, "moderators": [MOD2, "elsewhere@example.org"], "history": []})
            return real(method, url, **kw)
        conflict = "The settings changed somewhere else at the same moment, so nothing was changed. Check them and try again."
        for body, path in (({"action": "link", "email": MOD2, "name": "TamsinBee"}, "/api/roles"), ({"off": True}, "/api/chat/off")):
            self.main._gcs_request = racing
            code, out = self.call("owner", "POST", path, body)
            self.assertEqual((code, out["error"]), (409, conflict), path)
            self.main._gcs_request = self.gcs
            # Nothing of ours was written over the other change, and the next look shows theirs.
            self.assertEqual(self.record(), {"v": 1, "moderators": [MOD2, "elsewhere@example.org"], "history": []})
            self.now[0] += 6
            st = self.call("owner", "GET", "/api/status")[1]
            self.assertEqual((st["chat"]["off"], [m["mc"] for m in st["moderators"]]), (False, [None, None, None]))
        self.assertEqual(self.link(MOD2, "TamsinBee")[0], 200)        # tried again, it goes through
        self.assertEqual(self.record()["names"], {MOD2: "TamsinBee"})

    def test_a_record_that_cant_be_reached_changes_nothing(self):
        self.moved()
        self.link(MOD2, "Pip_Harlow")
        self.gcs.fail = 503
        for body, path in (({"action": "link", "email": MOD2, "name": ""}, "/api/roles"), ({"off": True}, "/api/chat/off")):
            code, out = self.call("owner", "POST", path, body)
            self.assertEqual((code, set(out)), (503, {"error", "signin"}), path)
        self.gcs.fail = None
        self.assertEqual(self.record()["names"], {MOD2: "Pip_Harlow"})
        self.assertNotIn("chat_off", self.record())
        self.assertEqual(self.wrote_roles_to_the_vm(), [])

    def test_the_agent_reads_nothing_about_roles(self):
        with open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts", "mc-agent.py")) as f:
            src = f.read()
        for word in ("mc-roles", "roles.json", "chat_off"):
            self.assertNotIn(word, src)


class Tidy(Base):
    """A Spot VM that is taken away can't wipe its session: the status poll does, while the VM is off."""
    status = "TERMINATED"

    def setUp(self):
        super().setUp()
        for i in range(1, 6):
            self.fs.add_line("chat", "TamsinBee", f"line {i}")
        self.fs.put(f"sessions/{SID}/out/0123456789abcdef", {"id": "0123456789abcdef", "name": "TamsinBee", "text": "x", "t": 1})
        self.fs.put("sessions/othersession1/lines/0000000001", {"n": 1, "t": 1, "k": "chat", "who": "TamsinBee", "text": "x"})

    def poll(self, who="friend"):
        return self.call(who, "GET", "/api/status")

    def test_the_left_over_session_is_wiped(self):
        code, st = self.poll()
        self.assertEqual((code, st["chat"]["read"]), (200, False))   # anybody's poll tidies up; it shows them nothing
        self.assertEqual(sorted(self.fs.docs), ["meta/current", "sessions/othersession1/lines/0000000001"])
        self.assertEqual(FakeFirestore.decode(self.fs.docs["meta/current"]), {"sid": "", "at": int(self.now[0])})
        self.assertEqual([c[:2] for c in self.fs.calls], [
            ("GET", "/meta/current"), ("POST", f"/sessions/{SID}:runQuery"), ("POST", f"/sessions/{SID}:runQuery"), ("POST", ":commit")])
        self.assertTrue(all(timeout <= 5 for _, _, timeout in self.fs.calls))
        self.assertEqual(self.call("owner", "GET", "/api/chat")[1], {"sid": "", "lines": [], "signin": {"state": "ok"}})

    def test_the_page_stops_showing_the_old_lines(self):
        self.api.inst["status"] = "RUNNING"
        self.assertEqual(len(self.call("owner", "GET", "/api/chat")[1]["lines"]), 5)
        self.api.inst["status"] = "TERMINATED"                 # taken away
        self.poll()
        self.assertEqual(self.call("owner", "GET", "/api/chat")[1]["lines"], [])

    def test_at_most_one_look_a_minute(self):
        self.fs.set_session("")
        for _ in range(5):
            self.poll()
            self.now[0] += 5
        self.assertEqual([c[:2] for c in self.fs.calls], [("GET", "/meta/current")])
        self.now[0] += 40
        self.poll()
        self.assertEqual(len(self.fs.calls), 2)
        self.assertEqual(len(self.fs_calls(":commit")), 0)     # no session: nothing to wipe

    def test_never_while_the_server_runs_and_only_on_the_regular_poll(self):
        self.api.inst["status"] = "RUNNING"
        self.poll()
        self.assertEqual(self.fs.calls, [])
        self.api.inst["status"] = "TERMINATED"
        self.call("owner", "POST", "/api/chat/off", {"off": True})     # answers with a status, but isn't the poll
        self.assertEqual(self.fs.calls, [])
        self.assertEqual(len(self.fs.lines()), 5)

    def test_firestore_trouble_never_reaches_the_status(self):
        for fail in (True, self.main.requests.RequestException("timed out"), lambda method, path: path == ":commit",
                     RuntimeError("anything at all")):
            self.fs.fail = fail
            self.now[0] += 61
            code, st = self.poll()
            self.assertEqual((code, st["status"], st["chat"]["read"]), (200, "TERMINATED", False))
            self.assertEqual(len(self.fs.lines()), 5)
        self.assertTrue(any("couldn't tidy up" in p for p in self.printed))
        self.fs.fail = None
        self.poll()                                            # not before the minute is up
        self.assertEqual(len(self.fs.lines()), 5)
        self.now[0] += 61
        self.poll()
        self.assertEqual(self.fs.lines(SID), [])

    def test_a_server_that_started_meanwhile_keeps_its_new_session(self):
        # Between our read of meta/current and our commit, the agent of a new run names its session.
        def race(method, path):
            if path == ":commit" and self.fs.sid == SID:
                self.fs.set_session("brandnew1234")
            return None
        self.fs.fail = race
        self.poll()
        self.assertEqual(FakeFirestore.decode(self.fs.docs["meta/current"])["sid"], "brandnew1234")

    def test_other_states_that_arent_running(self):
        for status in ("STOPPING", "PROVISIONING", "STAGING", "SUSPENDED"):
            self.fs.set_session(SID)
            self.api.inst["status"] = status
            self.now[0] += 61
            self.poll()
            self.assertEqual(self.fs.sid, "", status)


class Fake(Base):
    """helpers.FakeFirestore itself (the preview server uses it too)."""

    def test_it_keeps_the_newest_200_and_refuses_a_second_create(self):
        for i in range(205):
            self.fs.add_line("chat", "TamsinBee", f"{i}")
        self.assertEqual([len(self.fs.lines()), self.fs.lines()[0]["n"]], [200, 6])
        write = {"update": {"name": f"{self.fs.root}/sessions/{SID}/out/aa", "fields": {}}, "currentDocument": {"exists": False}}
        url = "https://firestore.googleapis.com/v1/" + self.fs.root + ":commit"
        self.api("POST", url, json={"writes": [write]})
        with self.assertRaises(self.main.ComputeError):
            self.api("POST", url, json={"writes": [write]})
        with self.assertRaises(self.main.NotFound):
            self.api("GET", "https://firestore.googleapis.com/v1/" + self.fs.root + "/meta/nothing")

    def test_without_one_attached_a_firestore_call_is_a_test_failure(self):
        self.api.firestore = None
        with self.assertRaises(AssertionError):
            self.api("GET", "https://firestore.googleapis.com/v1/" + self.fs.root + "/meta/current")


if __name__ == "__main__":
    unittest.main()
