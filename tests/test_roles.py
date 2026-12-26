"""Roles: friend, moderator, owner. Who is who (the Google account alone; one key for everybody), and the
role x action matrix: every route and every owner/moderator field, checked on the server."""

import json
import os
import re
import struct
import sys
import time
import unittest

from helpers import CLIENT_ID, MOD_EMAIL, OWNER_EMAIL, FakeCompute, FakeRequest, ROOT, id_token, load_main

KEY = "friend-token"          # the one page key
OLD_OWNER_KEY = "owner-token"  # what the retired owner link carried: now it opens nothing
STRANGER = "stranger@example.com"
WORLD = {"mode": "survival", "difficulty": "normal", "level_type": "normal"}


class Base(unittest.TestCase):
    env = {"MODERATOR_EMAILS": MOD_EMAIL, "OWNER_MINECRAFT_NAME": "TheOwner"}

    def setUp(self):
        self.main = load_main(**self.env)
        self.main.ping_cached = lambda host, port: None
        self.api = FakeCompute(self.main)
        self.main._api = self.api
        self.jwt = sys.modules["google.auth.jwt"]
        self.addCleanup(lambda: [os.environ.pop(k, None) for k in self.env])

    def call(self, method, path, key, email=None, body=None, token=None):
        token = token or (id_token(email=email) if email else None)
        out, code, _ = self.main.page(FakeRequest(method, path, key, body, gtoken=token))
        return code, json.loads(out)

    def status(self, key, email=None):
        return self.call("GET", "/api/status", key, email)[1]

    # The three roles, as (key, Google account): the key is the same, only the account differs.
    WHO = {"friend": (KEY, None), "moderator": (KEY, MOD_EMAIL), "owner": (KEY, OWNER_EMAIL)}

    def as_role(self, role, method, path, body=None):
        key, email = self.WHO[role]
        return self.call(method, path, key, email, body)


class WhoIsWho(Base):
    """caller_role: the key opens the page, the Google account alone decides the role."""

    CASES = [
        # account, role, sign-in state the page is told
        (None, "friend", "needed"),
        (STRANGER, "friend", "denied"),
        (MOD_EMAIL, "moderator", "ok"),
        (OWNER_EMAIL, "owner", "ok"),
    ]

    def test_the_account_decides(self):
        for email, role, state in self.CASES:
            with self.subTest(email=email):
                st = self.status(KEY, email)
                self.assertEqual((st["role"], st["signin"]), (role, {"state": state}))

    def test_the_old_owner_link_opens_nothing(self):
        self.assertFalse(hasattr(self.main, "OWNER_TOKEN"))
        os.environ["OWNER_TOKEN"] = OLD_OWNER_KEY   # even if an old deployment still passed it in
        self.addCleanup(os.environ.pop, "OWNER_TOKEN", None)
        self.main = load_main(**self.env)
        self.main._api, self.main.ping_cached = FakeCompute(self.main), lambda host, port: None
        for email in (None, MOD_EMAIL, OWNER_EMAIL):
            for method, path in (("GET", "/api/status"), ("POST", "/api/stop"), ("POST", "/api/signin/start")):
                code, out = self.call(method, path, OLD_OWNER_KEY, email)
                self.assertEqual((code, out), (404, {"error": "Not found."}))
        self.assertEqual(sys.modules["google.auth.jwt"].calls, [])

    def test_nothing_about_an_owner_key_is_left(self):
        for path in ("functions/main.py", "page.tf", "outputs.tf", "variables.tf", "terraform.tfvars.example"):
            with open(os.path.join(ROOT, path)) as f:
                src = f.read()
            for gone in ("OWNER_TOKEN", "owner_token", "owner_link", "mc-owner-token"):
                self.assertNotIn(gone, src, path)

    def test_no_key_is_nobody_whatever_the_account(self):
        for key in (None, "wrong", "", KEY + "x", KEY[:-1], "x" * 300):
            for email in (None, MOD_EMAIL, OWNER_EMAIL):
                code, out = self.call("GET", "/api/status", key, email)
                self.assertEqual((code, out), (404, {"error": "Not found."}))
        self.assertEqual(self.jwt.calls, [])

    def test_bad_tokens_make_nobody_an_owner(self):
        now = int(time.time())
        for name, token in {
            "forged": id_token(sig="forged"),
            "unsigned": id_token(alg="none"),
            "expired": id_token(exp=now - 60),
            "another app": id_token(aud="x"),
            "wrong issuer": id_token(iss="https://evil.example"),
            "unverified e-mail": id_token(email_verified=False),
            "lookalike": id_token(email=OWNER_EMAIL + ".evil.example"),
            "list": id_token(email=[OWNER_EMAIL]),
        }.items():
            with self.subTest(name):
                code, st = self.call("GET", "/api/status", KEY, token=token)
                self.assertEqual((st["role"], st["can"]), ("friend", ["map.view", "start"]))
                for gone in ("players", "worlds", "budget", "activity", "moderators"):
                    self.assertNotIn(gone, st)
                self.assertEqual(self.call("POST", "/api/stop", KEY, token=token)[0], 403)
                self.assertEqual(self.call("GET", "/api/logs", KEY, token=token)[0], 403)

    def test_bad_tokens_make_nobody_a_moderator(self):
        now = int(time.time())
        for name, token in {
            "forged": id_token(email=MOD_EMAIL, sig="forged"),
            "expired": id_token(email=MOD_EMAIL, exp=now - 60),
            "another app": id_token(email=MOD_EMAIL, aud="x"),
            "wrong issuer": id_token(email=MOD_EMAIL, iss="https://evil.example"),
            "unverified e-mail": id_token(email=MOD_EMAIL, email_verified=False),
            "lookalike": id_token(email=MOD_EMAIL + ".evil.example"),
            "list": id_token(email=[MOD_EMAIL]),
            "junk": "junk",
        }.items():
            with self.subTest(name):
                code, st = self.call("GET", "/api/status", KEY, token=token)
                self.assertEqual(st["role"], "friend")
                self.assertNotIn("players", st)
                self.assertEqual(self.call("POST", "/api/stop", KEY, token=token)[0], 403)

    def test_email_case_does_not_matter(self):
        self.assertEqual(self.status(KEY, "MOD@Example.com")["role"], "moderator")

    def test_an_address_in_both_lists_is_an_owner_not_a_moderator(self):
        main = load_main(MODERATOR_EMAILS=f"{OWNER_EMAIL},{MOD_EMAIL}")
        self.assertEqual(main.MODERATOR_EMAILS, frozenset({MOD_EMAIL}))

    def test_one_place_decides(self):
        with open(os.path.join(ROOT, "functions", "main.py")) as f:
            src = f.read()
        self.assertEqual(src.count("key_ok("), 2)                   # its definition, and caller_role()
        # The key decides nothing but "may this request be answered at all".
        fn = src.split("def caller_role(request):")[1].split("\n\n\n")[0]
        self.assertIn('if not key_ok(request.headers.get("X-Key")):\n        return None, None', fn)
        self.assertEqual(fn.count("X-Key"), 1)
        self.assertNotIn("START_TOKEN", fn)
        self.assertEqual(src.count("caller_role(request)\n"), 1)    # page(): once per request
        # No action or field compares roles itself: everything asks may()/denied().
        body = src.split("def permissions(role, cfg=None):")[1]
        self.assertNotRegex(body, r"role\s*(==|!=|in|not in)\s")
        self.assertNotRegex(src.split("def caller_role(request):")[0], r"\brole\s*(==|!=)\s*\"")


class NoModerators(Base):
    env = {}

    def test_without_moderators_the_owner_still_signs_in_on_the_one_link(self):
        self.assertEqual(self.status(KEY, MOD_EMAIL)["role"], "friend")
        self.assertEqual(self.status(KEY, MOD_EMAIL)["signin"], {"state": "denied"})
        st = self.status(KEY, OWNER_EMAIL)
        self.assertEqual((st["role"], st["moderators"]), ("owner", []))

    def test_without_sign_in_set_up_everybody_is_a_friend(self):
        for env in ({"OWNER_EMAILS": ""}, {"GOOGLE_CLIENT_ID": ""}, {"GOOGLE_CLIENT_ID": "not-a-client-id"}):
            main = load_main(**env)
            main._api, main.ping_cached = FakeCompute(main), lambda host, port: None
            jwt = sys.modules["google.auth.jwt"]
            out, _, _ = main.page(FakeRequest("GET", "/api/status", KEY, gtoken=id_token()))
            st = json.loads(out)
            self.assertEqual((st["role"], st["can"]), ("friend", ["map.view", "start"]), env)
            self.assertNotIn("signin", st)       # nobody is offered sign-in
            self.assertEqual(jwt.calls, [], env)  # and the token wasn't even looked at
            out, code, _ = main.page(FakeRequest("POST", "/api/signin/start", KEY, body={}))
            self.assertEqual(code, 409)
            for k in env:
                os.environ.pop(k, None)

    def test_moderators_need_owner_sign_in_to_be_configured(self):
        for env in ({"OWNER_EMAILS": ""}, {"GOOGLE_CLIENT_ID": ""}):
            main = load_main(MODERATOR_EMAILS=MOD_EMAIL, **env)
            main._api, main.ping_cached = FakeCompute(main), lambda host, port: None
            out, _, _ = main.page(FakeRequest("GET", "/api/status", KEY, gtoken=id_token(email=MOD_EMAIL)))
            st = json.loads(out)
            self.assertEqual((st["role"], main.MODERATOR_EMAILS), ("friend", frozenset()), env)
            self.assertNotIn("signin", st)
            for k in list(env) + ["MODERATOR_EMAILS"]:
                os.environ.pop(k, None)


# role x action. Y = allowed (the action is carried out), N = 403 and nothing happens.
#           action                  friend moderator owner
MATRIX = [
    ("status",                      "Y", "Y", "Y"),
    ("start",                       "Y", "Y", "Y"),
    ("start past the budget lock",  "N", "N", "Y"),
    ("stop",                        "N", "Y", "Y"),
    ("stop when already stopped",   "N", "Y", "Y"),
    ("switch world",                "N", "Y", "Y"),
    ("switch past the budget lock", "N", "N", "Y"),
    ("switch to a folder on disk",  "N", "N", "Y"),
    ("create world",                "N", "Y", "Y"),
    ("delete world",                "N", "N", "Y"),
    ("rename world",                "N", "Y", "Y"),
    ("add player",                  "N", "Y", "Y"),
    ("remove player",               "N", "Y", "Y"),
    ("remove an operator",          "N", "N", "Y"),
    ("remove the owner's player",   "N", "N", "Y"),
    ("make operator",               "N", "N", "Y"),
    ("remove operator",             "N", "N", "Y"),
    ("read logs",                   "N", "Y", "Y"),
    ("list backups",                "N", "Y", "Y"),
    ("back up now",                 "N", "Y", "Y"),
    ("restore a backup",            "N", "N", "Y"),
    ("zip a world for download",    "N", "Y", "Y"),
    ("get the download link",       "N", "Y", "Y"),
    ("add a moderator",             "N", "N", "Y"),
    ("remove a moderator",          "N", "N", "Y"),
    ("see the map",                 "Y", "Y", "Y"),
    ("fetch a map tile",            "Y", "Y", "Y"),
    ("see waypoints",               "Y", "Y", "Y"),
    ("drop a pin",                  "N", "Y", "Y"),
    ("remove a waypoint",           "N", "Y", "Y"),
    ("change a waypoint",           "N", "Y", "Y"),
    ("change a game waypoint",      "N", "Y", "Y"),
    ("ask a pin's height",          "N", "Y", "Y"),
    ("set a world's presets",       "N", "N", "Y"),
    ("reset a world's presets",     "N", "N", "Y"),
    ("allow spoilers for a world",  "N", "N", "Y"),
    ("stop allowing spoilers",      "N", "N", "Y"),
    ("show positions to friends",   "N", "N", "Y"),
    ("hide positions from friends", "N", "N", "Y"),
]
MAP_PNG = b"\x89PNG\r\n\x1a\n" + b"\0\0\0\rIHDR" + struct.pack(">IIBBBBB", 512, 512, 8, 6, 0, 0, 0) + b"\0" * 48 + b"IEND\xaeB`\x82"
MAP_BUCKET = {
    "maptiles/world/map.json": json.dumps({"v": 1, "at": 5, "dims": {"over": {"at": 5, "tiles": {"0": {"0_0": 7}}}}}).encode(),
    "maptiles/world/markers.json": json.dumps({"v": 1, "at": 5, "spawn": {"x": 1, "y": 64, "z": 2},
                                           "over": {"portals": [[10, 64, 10]], "beds": [[20, 70, 20, "Alex"]],
                                                    "allbeds": [[30, 70, 30]]}}).encode(),
    "maptiles/world/over/0/0_0.png": MAP_PNG,
}
ROLES = ("friend", "moderator", "owner")
SECOND = {"v": 1, "rev": 3, "world": "world", "delete": [],
          "worlds": {n: {"seed": "", "mode": "survival", "difficulty": "normal", "level_type": "normal",
                         "hardcore": False, "created": 0} for n in ("world", "second")},
          # TheOwner is the owner's own player (OWNER_MINECRAFT_NAME) and, here, not an operator.
          "players": [{"name": "OwnerName", "op": True}, {"name": "Friend_1", "op": False},
                      {"name": "theowner", "op": False}]}


class Matrix(Base):
    env = dict(Base.env, BACKUP_URL="https://backup.example", EXPORT_BUCKET="bkt",
               PAGE_SA="page@p.iam.gserviceaccount.com")

    def fresh(self, status="TERMINATED", labels=None, guest=None):
        self.main = load_main(**self.env)
        self.main.ping_cached = lambda host, port: None
        self.asked = []  # what the page asked the backup function to do
        self.main.call_backup = lambda action, timeout=30, **args: self.asked.append(action) or {"ok": True, "backups": []}
        self.main.kick_backup = lambda: None
        self.main.sign_blob = lambda payload: b"\x01"
        self.main._gcs_bytes = lambda name, limit: MAP_BUCKET.get(name)   # the exports bucket, as the map reads it
        self.api = FakeCompute(self.main, status=status, labels=labels, guest=guest)
        self.api.inst["metadata"]["items"].append({"key": "mc-config", "value": json.dumps(SECOND)})
        self.main._api = self.api

    def running_with_report(self, worlds=(), others=()):
        self.fresh(status="RUNNING", guest={"at": int(time.time()), "rev": 3, "world": "world", "phase": "idle",
                                            "worlds": [{"name": n, "mb": 1, "played": 1} for n in worlds],
                                            "others": list(others)})
        self.api.inst["lastStartTimestamp"] = "2020-01-01T00:00:00+00:00"

    def jwt_calls(self):
        return sys.modules["google.auth.jwt"].calls

    def did(self, *tails):
        return any(c[0] == "POST" and c[1] in tails for c in self.api.calls)

    def attempt(self, action, role):
        """Carry out `action` as `role` on a fresh server; (HTTP code, whether anything was changed)."""
        self.fresh()
        if action == "status":
            return self.as_role(role, "GET", "/api/status")[0], True
        if action == "start":
            return self.as_role(role, "POST", "/api/start")[0], self.did("/start")
        if action == "start past the budget lock":
            self.fresh(labels={"mc-budget-lock": "true"})
            return self.as_role(role, "POST", "/api/start")[0], self.did("/start")
        if action == "stop":
            self.fresh(status="RUNNING")
            return self.as_role(role, "POST", "/api/stop")[0], self.did("/stop")
        if action == "stop when already stopped":
            code = self.as_role(role, "POST", "/api/stop")[0]
            self.assertFalse(self.did("/stop"))
            return code, True
        if action == "switch past the budget lock":
            self.fresh(labels={"mc-budget-lock": "true"})
            code = self.as_role(role, "POST", "/api/world/switch", {"name": "second"})[0]
            return code, self.did("/setMetadata") and self.did("/start")
        if action == "switch world":
            code = self.as_role(role, "POST", "/api/world/switch", {"name": "second"})[0]
            return code, self.did("/setMetadata") and self.api.config()["world"] == "second"
        if action == "switch to a folder on disk":
            self.fresh(status="RUNNING", guest={"at": int(time.time()), "rev": 3, "world": "world", "phase": "idle",
                                                "worlds": [{"name": "found-it", "mb": 1, "played": 1}]})
            code = self.as_role(role, "POST", "/api/world/switch", {"name": "found-it"})[0]
            return (403 if code == 404 else code), self.did("/setMetadata")  # "no such world" is the refusal here
        if action == "create world":   # with the server up and a current report (see Create below for when it's off)
            self.running_with_report()
            code = self.as_role(role, "POST", "/api/world/create", {"name": "brand-new", **WORLD})[0]
            return code, self.did("/setMetadata")
        if action == "delete world":
            code = self.as_role(role, "POST", "/api/world/delete", {"name": "second", "confirm": "second"})[0]
            return code, self.did("/setMetadata")
        if action == "rename world":
            code = self.as_role(role, "POST", "/api/world/rename", {"name": "second", "title": "Dragon Land"})[0]
            return code, self.did("/setMetadata") and self.api.config()["worlds"]["second"].get("title") == "Dragon Land"
        players = {"add player": ("add", "NewPlayer"), "remove player": ("remove", "Friend_1"),
                   "remove an operator": ("remove", "OwnerName"), "remove the owner's player": ("remove", "TheOwner"),
                   "make operator": ("op", "Friend_1"), "remove operator": ("deop", "OwnerName")}
        if action in players:
            verb, name = players[action]
            code = self.as_role(role, "POST", "/api/players", {"action": verb, "name": name})[0]
            return code, self.did("/setMetadata")
        if action == "read logs":
            return self.as_role(role, "GET", "/api/logs")[0], True
        if action == "list backups":
            return self.as_role(role, "GET", "/api/backups")[0], self.asked == ["list"]
        if action == "back up now":
            return self.as_role(role, "POST", "/api/backups/now", {})[0], self.asked == ["snapshot"]
        if action == "restore a backup":
            name = self.main.backups.snap_name("manual", int(time.time()) - 3600)
            code = self.as_role(role, "POST", "/api/backups/restore", {"name": name, "confirm": "world"})[0]
            return code, self.asked == ["restore"] and self.did("/setLabels")
        if action == "add a moderator":
            code = self.as_role(role, "POST", "/api/roles", {"action": "add", "email": "helper@example.org"})[0]
            return code, self.did("/setMetadata")
        if action == "remove a moderator":
            self.api.inst["metadata"]["items"].append({"key": "mc-roles", "value": json.dumps(
                {"v": 1, "moderators": ["helper@example.org"], "history": []})})
            code = self.as_role(role, "POST", "/api/roles", {"action": "remove", "email": "helper@example.org"})[0]
            return code, self.did("/setMetadata")
        if action == "zip a world for download":
            now = int(time.time())
            self.fresh(status="RUNNING", guest={"at": now, "rev": 3, "world": "world", "phase": "idle", "worlds": []})
            self.api.inst["lastStartTimestamp"] = "2020-01-01T00:00:00+00:00"
            code = self.as_role(role, "POST", "/api/backups/export", {})[0]
            return code, self.did("/setMetadata")
        if action == "get the download link":
            # No export exists here, so the owner's answer is "expired" (404): past the gate, which is the point.
            code = self.as_role(role, "POST", "/api/backups/download", {"id": "0123456789abcdef"})[0]
            return (200 if code == 404 else code), True
        if action == "see the map":
            code, out = self.as_role(role, "GET", "/api/map")
            return code, bool(out.get("map") and out["map"]["dims"]["over"]["tiles"]["0"] == {"0_0": 7})
        if action == "fetch a map tile":
            key, email = self.WHO[role]
            out, code, headers = self.main.page(FakeRequest(
                "GET", "/api/map/tile", key, gtoken=id_token(email=email) if email else None,
                args={"d": "over", "l": "0", "x": "0", "z": "0", "v": "7"}))
            return code, out == MAP_PNG and headers["Content-Type"] == "image/png"
        if action in ("set a world's presets", "reset a world's presets"):
            own = [["cabin", "home", "normal", "{player}'s cabin"]]
            if action.startswith("reset"):
                cfg = json.loads(json.dumps(SECOND))
                cfg["worlds"]["second"]["presets"] = own
                self.api.inst["metadata"]["items"][-1]["value"] = json.dumps(cfg)
            code, out = self.as_role(role, "POST", "/api/world/presets",
                                     {"name": "second", "presets": None if action.startswith("reset") else own})
            if code != 200:
                self.assertEqual(out, {"error": "Only the owner can change a world's waypoint presets.",
                                       "signin": {"state": "ok" if role == "moderator" else "needed"}})
            return code, self.did("/setMetadata") and self.api.config()["worlds"]["second"].get("presets") == (
                None if action.startswith("reset") else own)
        if action in ("allow spoilers for a world", "stop allowing spoilers"):
            on = action.startswith("allow")
            if not on:
                cfg = json.loads(json.dumps(SECOND))
                cfg["worlds"]["second"]["map_spoilers"] = True
                self.api.inst["metadata"]["items"][-1]["value"] = json.dumps(cfg)
            code, out = self.as_role(role, "POST", "/api/world/spoilers", {"name": "second", "on": on})
            if code != 200:
                self.assertEqual(out, {"error": "Only the owner can change a world's map settings.",
                                       "signin": {"state": "ok" if role == "moderator" else "needed"}})
            return code, self.did("/setMetadata") and self.api.config()["worlds"]["second"].get("map_spoilers") == (True if on else None)
        if action in ("show positions to friends", "hide positions from friends"):
            on = action.startswith("show")
            if not on:
                cfg = json.loads(json.dumps(SECOND))
                cfg["positions_to_friends"] = True
                self.api.inst["metadata"]["items"][-1]["value"] = json.dumps(cfg)
            code, out = self.as_role(role, "POST", "/api/map/positions", {"on": on})
            if code != 200:
                self.assertEqual(out, {"error": "Only the owner can change the map's settings.",
                                       "signin": {"state": "ok" if role == "moderator" else "needed"}})
            return code, self.did("/setMetadata") and self.api.config().get("positions_to_friends") is on
        if action == "ask a pin's height":
            key, email = self.WHO[role]
            out, code, _ = self.main.page(FakeRequest("GET", "/api/map/height", key, gtoken=id_token(email=email) if email else None,
                                                      args={"dim": "overworld", "x": "5", "z": "6"}))
            # No heights are drawn in this bucket: past the gate the answer is "none here".
            return code, json.loads(out).get("y", "missing") is None
        if action in ("see waypoints", "drop a pin", "remove a waypoint", "change a waypoint", "change a game waypoint"):
            stored, wrote, compute = {}, [], self.api   # the page's file in the bucket

            def cloud(method, url, timeout=15, **kw):
                if "storage.googleapis.com" not in url:
                    return compute(method, url, timeout, **kw)
                if method == "POST":
                    wrote.append(kw["params"]["name"])
                    stored[kw["params"]["name"]] = json.loads(kw["data"])
                    return {}
                name = url.rsplit("/o/", 1)[1].replace("%2F", "/")
                if name not in stored:
                    raise self.main.NotFound(name)
                return stored[name]
            self.main._api = cloud
            if action == "see waypoints":
                return self.as_role(role, "GET", "/api/map/waypoints")[0], True
            if action == "drop a pin":
                code = self.as_role(role, "POST", "/api/map/waypoints/add",
                                    {"name": "swamp hut", "dim": "overworld", "x": -420, "z": 330})[0]
            elif action == "change a game waypoint":
                stored["maps/world/waypoints-game.json"] = {"v": 1, "world": "world", "at": 1700000900, "list": [
                    ["g0000000a", "old oak", "Friend_1", "overworld", 1, 64, 2, 1700000000, "pin", "normal", 0, 0]]}
                code = self.as_role(role, "POST", "/api/map/waypoints/edit", {"id": "g0000000a", "display": "prominent"})[0]
                return code, (wrote == ["maps/world/waypoints-page.json"] and self.did("/setMetadata")
                              and list(stored["maps/world/waypoints-page.json"]["edits"]) == ["g0000000a"])
            else:
                stored["maps/world/waypoints-page.json"] = {"v": 1, "world": "world", "gone": {}, "pins": [
                    ["p0000000a", "swamp hut", "moderator", "overworld", -420, None, 330, 1700000000]]}
                if action == "change a waypoint":
                    code = self.as_role(role, "POST", "/api/map/waypoints/edit", {"id": "p0000000a", "icon": "star"})[0]
                else:
                    code = self.as_role(role, "POST", "/api/map/waypoints/remove", {"id": "p0000000a"})[0]
            return code, wrote == ["maps/world/waypoints-page.json"]
        raise AssertionError(action)

    def test_matrix(self):
        for action, *cells in MATRIX:
            for role, want in zip(ROLES, cells):
                with self.subTest(action=action, role=role):
                    code, changed = self.attempt(action, role)
                    if want == "Y":
                        self.assertEqual(code, 200)
                        self.assertTrue(changed, "allowed, but nothing happened")
                    else:
                        self.assertEqual(code, 403)
                        self.assertFalse(self.did("/setMetadata", "/start", "/stop", "/setLabels"),
                                         "refused, but something was changed")
                        self.assertEqual(self.asked, [], "refused, but the backup function was asked")

    def test_a_moderator_at_the_world_limit_is_told_to_ask_the_owner(self):
        for role, want in (("moderator", "Ask the owner to delete one first."), ("owner", "Delete one first.")):
            self.running_with_report()
            self.main.MAX_WORLDS = 2   # "world" and "second" already exist
            code, out = self.as_role(role, "POST", "/api/world/create", {"name": "brand-new", **WORLD})
            self.assertEqual(code, 409, role)
            self.assertTrue(out["error"].endswith(" " + want), out["error"])
            self.assertFalse(self.did("/setMetadata"))

    def test_a_moderator_cant_adopt_a_folder_by_creating_a_world(self):
        # Server off: the disk can't be checked, so a moderator can't create (the name might be a
        # folder copied in by hand, and creating would adopt it). The owner can: adopting is theirs.
        self.fresh()
        code, out = self.as_role("moderator", "POST", "/api/world/create", {"name": "copied-in", **WORLD})
        self.assertEqual(code, 409)
        self.assertIn("Start the server first", out["error"])
        self.assertFalse(self.did("/setMetadata"))
        self.fresh()
        self.assertEqual(self.as_role("owner", "POST", "/api/world/create", {"name": "copied-in", **WORLD})[0], 200)
        # Server on with a current report: a name that is a folder there is refused either way.
        for kw in ({"worlds": ["copied-in"]}, {"others": ["copied-in"]}):
            self.running_with_report(**kw)
            code, out = self.as_role("moderator", "POST", "/api/world/create", {"name": "copied-in", **WORLD})
            self.assertEqual(code, 409, kw)
            self.assertIn("already", out["error"])   # refused for the folder, not for a missing report
            self.assertFalse(self.did("/setMetadata"))
        # A report from before this boot proves nothing.
        self.running_with_report()
        self.api.inst["lastStartTimestamp"] = "2999-01-01T00:00:00+00:00"
        self.assertEqual(self.as_role("moderator", "POST", "/api/world/create", {"name": "brand-new", **WORLD})[0], 409)

    def test_a_few_downloads_an_hour_for_each_account(self):
        self.running_with_report()
        self.api.inst["metadata"]["items"].append({"key": "mc-roles", "value": json.dumps(
            {"v": 1, "moderators": ["mod2@example.org"], "history": []})})
        for i in range(self.main.EXPORTS_PER_HOUR):
            self.assertEqual(self.as_role("moderator", "POST", "/api/backups/export", {})[0], 200, i)
        code, out = self.as_role("moderator", "POST", "/api/backups/export", {})
        self.assertEqual(code, 429)
        self.assertRegex(out["error"], r"^That's 3 downloads in the last hour\. Try again after \d\d:\d\d UTC\.$")
        # Each account has its own allowance.
        self.assertEqual(self.call("POST", "/api/backups/export", KEY, "mod2@example.org", {})[0], 200)
        self.assertEqual(self.as_role("owner", "POST", "/api/backups/export", {})[0], 200)
        # An hour on, the first account may again.
        self.main._export_starts[self.main.email_key(MOD_EMAIL)] = [t - 3601 for t in self.main._export_starts[self.main.email_key(MOD_EMAIL)]]
        self.assertEqual(self.as_role("moderator", "POST", "/api/backups/export", {})[0], 200)

    def test_a_refused_download_doesnt_count(self):
        self.fresh(status="STOPPING")   # refused before anything is zipped (off, it would be queued: test_queue.py)
        for _ in range(self.main.EXPORTS_PER_HOUR + 1):
            self.assertEqual(self.as_role("moderator", "POST", "/api/backups/export", {})[0], 409)
        self.running_with_report()
        self.assertEqual(self.as_role("moderator", "POST", "/api/backups/export", {})[0], 200)

    def test_matrix_covers_every_route(self):
        covered = {"/api/status", "/api/start", "/api/stop", "/api/world/switch", "/api/world/create",
                   "/api/world/delete", "/api/world/rename", "/api/players", "/api/logs", "/api/backups", "/api/backups/now",
                   "/api/backups/restore", "/api/backups/export", "/api/backups/download", "/api/roles",
                   "/api/map/waypoints", "/api/map/waypoints/add", "/api/map/waypoints/remove",
                   "/api/map/waypoints/edit", "/api/map/height", "/api/world/presets",
                   "/api/world/spoilers", "/api/map/positions",
                   "/api/world/create/cancel", "/api/backups/export/cancel",   # see tests/test_queue.py
                   "/api/skin",  # any valid key; see test_signin.SkinRoute
                   "/api/signin/start", "/api/signout",  # any valid key; see test_signin.Redirect
                   "/api/map", "/api/map/tile",  # any valid key; see test_mappage
                   "/api/map/seed"}  # any valid key, and only while the world's owner allows spoilers; see test_mapseed
        self.assertEqual({p for _, p in self.main.ROUTES}, covered,
                         "a route was added: give it a row in MATRIX (and a permission in PERMS)")

    def test_the_map_routes_are_nothing_without_the_key(self):
        # The same 404 as a route that doesn't exist, whoever is signed in; nothing is read from the bucket.
        self.fresh()
        reads = []
        self.main._gcs_bytes = lambda name, limit: reads.append(name)
        unknown = self.main.page(FakeRequest("GET", "/api/no-such-route", KEY))
        self.assertEqual((unknown[1], json.loads(unknown[0])), (404, {"error": "Not found."}))
        args = {"d": "over", "l": "0", "x": "0", "z": "0", "v": "7"}
        for path in ("/api/map", "/api/map/tile"):
            for key in (None, "wrong", "", KEY + "x", OLD_OWNER_KEY):
                for email in (None, MOD_EMAIL, OWNER_EMAIL):
                    got = self.main.page(FakeRequest("GET", path, key, args=args,
                                                     gtoken=id_token(email=email) if email else None))
                    self.assertEqual(got, unknown, (path, key, email))
            for method in ("POST", "PUT", "DELETE"):   # GET only, with the key or without
                for key in (None, KEY):
                    self.assertEqual(self.main.page(FakeRequest(method, path, key, body={}, args=args)), unknown, (method, path))
        self.assertEqual(reads, [])
        self.assertEqual(self.jwt_calls(), [])

    def test_beds_never_reach_a_friend(self):
        for role, beds in (("friend", False), ("moderator", True), ("owner", True)):
            self.fresh()
            code, out = self.as_role(role, "GET", "/api/map")
            self.assertEqual(code, 200)
            over = out["map"]["markers"]["over"]
            self.assertEqual(over["portals"], [[10, 64, 10]], role)
            self.assertEqual("beds" in over, beds, role)
            self.assertEqual("allbeds" in over, beds, role)
            if beds:
                self.assertEqual((over["beds"], over["allbeds"]), ([[20, 70, 20, "Alex"]], [[30, 70, 30]]))
            else:
                for gone in ("beds", "20, 70, 20", "30, 70, 30", "Alex"):
                    self.assertNotIn(gone, json.dumps(out))

    def test_moderator_switch_warns_players_like_the_owners_does(self):
        # Same code path as the owner: the config is saved and the VM agent does the chat countdown.
        self.fresh(status="RUNNING")
        code, st = self.as_role("moderator", "POST", "/api/world/switch", {"name": "second"})
        self.assertEqual((code, st["world"]), (200, "second"))
        self.assertEqual(self.api.config()["rev"], 4)
        self.assertFalse(self.did("/start", "/stop"))

    def test_moderator_has_no_start_limit_but_friends_do(self):
        now = time.strftime("%Y-%m-%dT%H:%M:%S+00:00", time.gmtime())
        for role, code in (("friend", 429), ("moderator", 200), ("owner", 200)):
            self.fresh()
            self.api.inst["lastStartTimestamp"] = now
            self.assertEqual(self.as_role(role, "POST", "/api/start")[0], code, role)


# role x field of the status. Y = present.
FIELDS = [
    #  field          friend moderator owner
    ("players",       "N", "Y", "Y"),
    ("agent_error",   "N", "Y", "Y"),
    ("activity",      "N", "Y", "Y"),
    ("worlds",        "N", "Y", "Y"),
    ("disk",          "N", "N", "Y"),
    ("budget",        "N", "N", "Y"),
    ("moderators",    "N", "N", "Y"),
    ("backups",       "N", "Y", "Y"),   # is the backups feature on
    ("export",        "N", "Y", "Y"),   # progress of a world download
    ("positions",     "N", "Y", "Y"),   # where online players are (friends: only with SHOW_POSITIONS_TO_FRIENDS)
]


class Fields(Base):
    def test_status_fields(self):
        for field, *cells in FIELDS:
            for role, want in zip(ROLES, cells):
                with self.subTest(field=field, role=role):
                    st = self.as_role(role, "GET", "/api/status")[1]
                    self.assertEqual(field in st, want == "Y")

    def test_moderator_sees_world_names_only_and_no_roles_or_money(self):
        st = self.as_role("moderator", "GET", "/api/status")[1]
        self.assertEqual(st["worlds"], [{"name": "world", "title": "World", "played": None}])
        text = json.dumps(st)
        for secret in ("seed", MOD_EMAIL, OWNER_EMAIL, "spent_cents", "amount"):
            self.assertNotIn(secret, text)

    def test_owner_sees_moderators_but_owner_addresses_are_never_sent(self):
        st = self.as_role("owner", "GET", "/api/status")[1]
        self.assertEqual(st["moderators"], [{"email": MOD_EMAIL, "tfvars": True, "mc": None, "mc_ok": False}])
        self.assertNotIn(OWNER_EMAIL, json.dumps(st))
        for role in ("friend", "moderator"):
            self.assertNotIn("example.com", json.dumps(self.as_role(role, "GET", "/api/status")[1]))

    def test_players_a_moderator_cannot_touch_are_marked(self):
        main = self.main
        api = FakeCompute(main)
        api.inst["metadata"]["items"].append({"key": "mc-config", "value": json.dumps(SECOND)})
        main._api = api
        mod = {p["name"]: p.get("protected", False) for p in self.as_role("moderator", "GET", "/api/status")[1]["players"]}
        self.assertEqual(mod, {"OwnerName": True, "Friend_1": False, "theowner": True})
        owner = self.as_role("owner", "GET", "/api/status")[1]["players"]
        self.assertFalse(any("protected" in p for p in owner))

    def test_moderator_cannot_reach_operator_by_any_player_action(self):
        # Adding never makes an operator, and "op" in the body is ignored.
        for body in ({"action": "add", "name": "NewOne", "op": True}, {"action": "add", "name": "NewTwo", "verify": False}):
            self.assertEqual(self.as_role("moderator", "POST", "/api/players", body)[0], 200)
        cfg = self.api.config()
        self.assertEqual({p["name"]: p["op"] for p in cfg["players"]}["NewOne"], False)
        for verb in ("op", "deop"):
            for name in ("NewOne", "OwnerName", "Nobody_here"):
                code, out = self.as_role("moderator", "POST", "/api/players", {"action": verb, "name": name})
                self.assertEqual((code, out["error"]), (403, "Only the owner can change operators."))
        self.assertEqual(self.api.config(), cfg)

    def test_without_owner_minecraft_name_operators_are_still_protected(self):
        main = load_main(MODERATOR_EMAILS=MOD_EMAIL, OWNER_MINECRAFT_NAME="not a name!")
        self.assertEqual(main.OWNER_MC_NAME, "")
        self.assertTrue(main.player_protected("moderator", {"name": "Anyone", "op": True}))
        self.assertFalse(main.player_protected("moderator", {"name": "Anyone", "op": False}))
        self.assertFalse(main.player_protected("owner", {"name": "Anyone", "op": True}))

    def test_can_lists(self):
        can = {r: set(self.as_role(r, "GET", "/api/status")[1]["can"]) for r in ROLES}
        self.assertEqual(can["friend"], {"start", "map.view"})
        self.assertEqual(can["moderator"], {"start", "start.unlimited", "stop", "world.switch", "players",
                                            "online.names", "logs", "activity", "backup.list", "backup.now",
                                            "world.create", "world.rename", "backup.export",
                                            "map.view", "map.beds", "map.positions",
                                            "waypoints.add", "waypoints.remove", "waypoints.edit", "chat.read", "chat.send"})
        self.assertEqual(can["owner"], set(self.main.PERMS))
        self.assertLess(can["friend"], can["moderator"])
        self.assertLess(can["moderator"], can["owner"])
        # What the brief says a moderator must never have.
        for perm in ("world.delete", "backup.restore", "budget.override", "budget.view", "roles.view", "chat.off",
                     "world.adopt", "worlds.detail", "players.ops", "errors.detail", "waypoints.presets.set"):
            self.assertEqual([r for r in ROLES if self.main.may(r, perm)], ["owner"], perm)

    def test_unknown_permission_or_role_is_refused(self):
        with self.assertRaises(KeyError):
            self.main.may("owner", "no.such.permission")
        for role in (None, "", "admin", "Owner", "moderator "):
            self.assertEqual([p for p in self.main.PERMS if self.main.may(role, p)], [], role)

    def test_map_permissions(self):
        for perm, who in (("map.view", list(ROLES)), ("map.beds", ["moderator", "owner"]),
                          ("map.positions", ["moderator", "owner"])):
            self.assertEqual([r for r in ROLES if self.main.may(r, perm)], who, perm)
            self.assertFalse(self.main.may(None, perm))

    def test_positions_reach_a_friend_only_with_the_setting(self):
        self.addCleanup(lambda: [os.environ.pop(k, None) for k in ("SHOW_POSITIONS_TO_FRIENDS", "SHOW_ONLINE_NAMES_TO_FRIENDS")])
        for env, friend in (({}, False),
                            ({"SHOW_POSITIONS_TO_FRIENDS": "true"}, True),
                            # never without the names: a position is a name too
                            ({"SHOW_POSITIONS_TO_FRIENDS": "true", "SHOW_ONLINE_NAMES_TO_FRIENDS": "false"}, False)):
            for k in ("SHOW_POSITIONS_TO_FRIENDS", "SHOW_ONLINE_NAMES_TO_FRIENDS"):
                os.environ.pop(k, None)
            self.main = load_main(**self.env, **env)
            self.main.ping_cached = lambda host, port: None
            self.main._api = FakeCompute(self.main)
            self.assertEqual(self.main.may("friend", "map.positions", {"v": 1}), friend, env)
            self.assertFalse(self.main.may("friend", "map.positions"), env)       # without the settings at hand: no
            self.assertEqual("positions" in self.as_role("friend", "GET", "/api/status")[1], friend, env)
            self.assertEqual("map.positions" in self.as_role("friend", "GET", "/api/status")[1]["can"], friend, env)
            # The setting gives a friend nothing else: beds stay with the staff.
            self.assertFalse(self.main.may("friend", "map.beds"))
            self.assertFalse(self.main.may(None, "map.positions"))
            for role in ("moderator", "owner"):
                self.assertIn("positions", self.as_role(role, "GET", "/api/status")[1])

    def test_friend_switch_setting_still_works(self):
        main = load_main(FRIENDS_CAN_SWITCH="true", **self.env)
        os.environ["FRIENDS_CAN_SWITCH"] = "false"
        self.assertTrue(main.may("friend", "world.switch"))
        self.assertFalse(main.may("friend", "world.adopt"))
        self.assertFalse(main.may(None, "world.switch"))


class PageSource(unittest.TestCase):
    def setUp(self):
        with open(os.path.join(ROOT, "functions", "static", "app.js")) as f:
            self.js = f.read()
        with open(os.path.join(ROOT, "functions", "static", "index.html")) as f:
            self.html = f.read()
        with open(os.path.join(ROOT, "functions", "static", "app.css")) as f:
            self.css = f.read()

    def test_every_hidden_control_names_a_real_permission(self):
        main = load_main()
        used = set(re.findall(r'data-can="([^"]+)"', self.html)) | set(re.findall(r'\bcan\("([^"]+)"\)', self.js))
        self.assertTrue(used)
        self.assertLessEqual(used, set(main.PERMS))
        self.assertIn("[data-can]:not(.can) { display: none !important; }", self.css)

    def test_what_moderators_must_not_see_is_marked(self):
        for element, perm in (('id="delBtn"', "world.delete"), ('id="renBtn"', "world.rename"), ('data-tab="create"', "world.create"),
                              ('data-tab="budget"', "budget.view"), ('data-tab="roles"', "roles.view"),
                              ('class="disk"', "worlds.detail"), ('id="stopBtn"', "stop"),
                              ('data-tab="players"', "players"), ('data-tab="logs"', "logs"),
                              ('data-tab="activity"', "activity")):
            tag = re.search(r"<[^>]*" + re.escape(element) + r"[^>]*>", self.html).group(0)
            self.assertIn(f'data-can="{perm}"', tag, element)

    def test_a_refused_key_is_said_plainly_and_the_tab_forgets_it(self):
        fn = re.search(r"function badLink\(\) \{(.*?)\n\}", self.js, re.S).group(1)
        for needed in ('sessionStorage.removeItem("mc-st")', 'sessionStorage.removeItem("mc-k")', '"LINK NOT VALID"',
                       'showStart(false)', "st = null"):
            self.assertIn(needed, fn)
        # only the status poll decides it (that route always exists), and polling stops there
        self.assertEqual(self.js.count("badLink()"), 2)
        self.assertIn("if (e.status === 404) { badLink(); return; }", self.js)

    def test_one_sign_in_button_and_google_only_on_a_press(self):
        fn = re.search(r"function renderSignin\(\) \{(.*?)\n\}", self.js, re.S).group(1)
        self.assertIn('setCls($("gSignBtn"), "hide", !open);', fn)
        # Going to Google happens only on a press: the definition, and the one button's handler.
        self.assertEqual(self.js.count("goSignin"), 2)
        self.assertIn('$("gSignBtn").onclick = goSignin;', self.js)
        # Nothing on the page knows of two links, or asks which one it was opened with.
        for gone in ("modSignBtn", "wantSignin", "mc-mod", ".prompt", "Owner link", "owner link", "MODERATOR SIGN-IN"):
            self.assertNotIn(gone, self.js + self.html, gone)
        self.assertEqual(self.html.count('id="gSignBtn"'), 1)
        self.assertEqual(self.html.count('aria-label="Sign in with Google"'), 1)


if __name__ == "__main__":
    unittest.main()
