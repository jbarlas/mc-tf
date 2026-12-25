import json
import socket
import struct
import threading
import unittest

from helpers import FakeCompute, FakeRequest, id_token, load_agent, load_main

from helpers import FRIEND, OWNER  # the same key; OWNER is also signed in as the owner (helpers.Caller)
SIGNED_IN = object()


def call(main, method, path, key=None, body=None, raw=None, gtoken=SIGNED_IN):
    """One request. OWNER comes with a valid owner Google sign-in unless `gtoken` says otherwise."""
    if gtoken is SIGNED_IN:
        gtoken = id_token() if key is OWNER else None
    out, code, headers = main.page(FakeRequest(method, path, key, body, raw, gtoken=gtoken))
    return code, (json.loads(out) if headers.get("Content-Type") == "application/json" else out), headers


class Base(unittest.TestCase):
    env = {}

    def setUp(self):
        self.main = load_main(**self.env)
        self.main.ping_cached = lambda host, port: None
        self.api = FakeCompute(self.main)
        self.main._api = self.api


class Routing(Base):
    def test_page_and_static_with_strict_headers(self):
        code, body, h = call(self.main, "GET", "/")
        self.assertEqual(code, 200)
        self.assertIn(b"/static/app.js", body)
        self.assertIn("script-src 'self'", h["Content-Security-Policy"])
        self.assertNotIn("unsafe", h["Content-Security-Policy"])
        code, _, h = call(self.main, "GET", "/static/textures/stone.png")
        self.assertEqual(h["Referrer-Policy"], "no-referrer")
        self.assertEqual((code, h["Content-Type"]), (200, "image/png"))
        code, _, h = call(self.main, "GET", "/static/textures/CREDITS.md")
        self.assertEqual(h["Content-Type"], "text/plain; charset=utf-8")

    def test_no_traversal_or_unknown_files(self):
        for p in ("/static/../main.py", "/static/index.html", "/main.py", "/static/", "/static/%2e%2e/main.py"):
            code, _, _ = call(self.main, "GET", p)
            self.assertEqual(code, 404, p)

    def test_bad_key_and_unknown_route_look_the_same(self):
        self.assertEqual(call(self.main, "GET", "/api/status")[0], 404)
        self.assertEqual(call(self.main, "GET", "/api/status", "nope")[0], 404)
        self.assertEqual(call(self.main, "GET", "/api/nothing", OWNER)[0], 404)
        self.assertEqual(self.api.calls, [])

    def test_body_limits(self):
        code, _, _ = call(self.main, "POST", "/api/players", OWNER, raw=b"{" + b" " * 5000 + b"}")
        self.assertEqual(code, 400)
        self.assertEqual(call(self.main, "POST", "/api/players", OWNER, raw=b"[1]")[0], 400)
        self.assertEqual(call(self.main, "POST", "/api/players", OWNER, raw=b"not json")[0], 400)



class SkinRoute(Base):
    """POST /api/skin: behind the page key, name in the body, caller address from the trusted hop."""

    def setUp(self):
        super().setUp()
        self.asked = []

        def fake(name, ip, allowlist, **kw):
            self.asked.append((name, ip, allowlist))
            if name == "Has_Skin":
                return 200, {"Content-Type": "image/png", "X-Content-Type-Options": "nosniff"}, b"\x89PNG fake"
            return 404, {"Content-Type": "text/plain; charset=utf-8"}, b"not found\n"
        real = self.main.skin.handle_skin
        self.addCleanup(setattr, self.main.skin, "handle_skin", real)  # the module is shared with test_skin
        self.main.skin.handle_skin = fake
        self.real_handle = real

    def ask(self, key, body=None, method="POST", path="/api/skin", headers=None, raw=None):
        out, code, h = self.main.page(FakeRequest(method, path, key, body, raw, headers))
        return code, out, h

    def test_needs_the_page_key(self):
        missing = call(self.main, "GET", "/api/nothing", FRIEND)
        for key in (None, "nope"):
            code, out, h = self.ask(key, {"name": "Has_Skin"})
            self.assertEqual((code, json.loads(out)), (missing[0], missing[1]))  # the same 404 as any unknown route
        self.assertEqual(self.asked, [])  # the proxy is never reached without a key

    def test_friend_and_owner_get_the_skin_as_png(self):
        for key in (FRIEND, OWNER):
            code, out, h = self.ask(key, {"name": "Has_Skin"})
            self.assertEqual((code, out), (200, b"\x89PNG fake"))
            self.assertEqual(h["Content-Type"], "image/png")  # exact: the page checks for it
            self.assertEqual(h["X-Content-Type-Options"], "nosniff")
            self.assertIn("default-src 'none'", h["Content-Security-Policy"])

    def test_answers_for_any_name_so_a_hit_says_nothing_about_the_allowlist(self):
        self.ask(FRIEND, {"name": "Has_Skin"})
        self.assertIsNone(self.asked[0][2])  # no allowlist is consulted

    def test_name_only_in_the_body_never_in_the_url(self):
        self.assertEqual(self.ask(FRIEND, method="GET", path="/api/skin")[0], 404)
        self.assertEqual(self.ask(FRIEND, method="GET", path="/api/skin?name=Has_Skin")[0], 404)
        self.assertEqual(self.asked, [])
        self.assertEqual(self.ask(FRIEND, raw=b"not json")[0], 400)
        self.assertEqual(self.ask(FRIEND, raw=b"[1]")[0], 400)
        code, out, _ = self.ask(FRIEND, {"name": ["x"]})  # a wrong type is just a miss
        self.assertEqual((code, out), (404, b"not found\n"))

    def test_caller_address_is_the_last_forwarded_hop(self):
        self.ask(FRIEND, {"name": "a_b"}, headers={"X-Forwarded-For": "1.2.3.4, 5.6.7.8,203.0.113.9"})
        self.ask(FRIEND, {"name": "a_b"}, headers={"X-Forwarded-For": "198.51.100.2"})
        self.ask(FRIEND, {"name": "a_b"})
        self.assertEqual([ip for _, ip, _ in self.asked], ["203.0.113.9", "198.51.100.2", "?"])

    def test_real_proxy_through_the_route(self):
        """No fake: the real skin.py with a fake upstream, called through main.page."""
        import test_skin as ts
        skin = self.main.skin
        skin.handle_skin = lambda name, ip, allow: self.real_handle(name, ip, allow, sleep=lambda s: None)
        skin._reset_state()
        self.addCleanup(setattr, skin, "_default_fetch", skin._default_fetch)
        png = ts.make_png()
        table = {skin.PROFILE_URL + "made_up_name": (200, ts.REC_PROFILE), skin.SESSION_URL + ts.REC_UUID: (200, ts.REC_SESSION),
                 "https://textures.minecraft.net/texture/" + ts.REC_TEX: (200, png)}
        skin._default_fetch = lambda url, timeout, max_bytes: table.get(url, (404, ts.REC_NOT_FOUND))
        code, out, h = self.ask(FRIEND, {"name": "Made_Up_Name"})
        self.assertEqual((code, h["Content-Type"]), (200, "image/png"))
        self.assertEqual(skin.pixel_digest(out), skin.pixel_digest(png))
        code, out, h = self.ask(FRIEND, {"name": "nobody_here"})
        self.assertEqual((code, out), (404, b"not found\n"))


class RoleGating(Base):
    def test_friend_status_has_no_owner_data(self):
        code, st, _ = call(self.main, "GET", "/api/status", FRIEND)
        self.assertEqual((code, st["role"], st["world"]), (200, "friend", "world"))
        for k in ("players", "budget", "disk", "worlds"):
            self.assertNotIn(k, st)
        self.assertNotIn("OwnerName", json.dumps(st))

    def test_owner_status(self):
        st = call(self.main, "GET", "/api/status", OWNER)[1]
        self.assertEqual([p["name"] for p in st["players"]], ["OwnerName", "Friend_1"])
        self.assertEqual(st["budget"]["amount"], 15.0)
        self.assertEqual(st["worlds"][0]["name"], "world")

    def test_friend_cannot_do_owner_things(self):
        for path, body in (("/api/stop", None), ("/api/world/create", {"name": "new-one"}),
                           ("/api/world/delete", {"name": "world", "confirm": "world"}),
                           ("/api/players", {"action": "add", "name": "Someone"}),
                           ("/api/world/switch", {"name": "world"})):
            code, _, _ = call(self.main, "POST", path, FRIEND, body or {})
            self.assertEqual(code, 403, path)
        self.assertFalse(any(c[1] in ("/setMetadata", "/stop", "/start") for c in self.api.calls))


class FriendsCanSwitch(Base):
    env = {"FRIENDS_CAN_SWITCH": "true"}

    def tearDown(self):
        import os
        os.environ["FRIENDS_CAN_SWITCH"] = "false"

    def test_friend_switch_allowed_and_sees_world_names_only(self):
        call(self.main, "POST", "/api/world/create", OWNER, {"name": "second", "mode": "creative",
                                                               "difficulty": "easy", "level_type": "flat"})
        self.api.inst["status"] = "TERMINATED"
        st = call(self.main, "GET", "/api/status", FRIEND)[1]
        self.assertEqual(sorted(w["name"] for w in st["worlds"]), ["second", "world"])
        self.assertNotIn("seed", json.dumps(st["worlds"]))
        code, st, _ = call(self.main, "POST", "/api/world/switch", FRIEND, {"name": "world"})
        self.assertEqual(code, 200)
        self.assertEqual(self.api.config()["world"], "world")


class Worlds(Base):
    def test_create_saves_config_keeps_other_metadata_and_starts(self):
        code, st, _ = call(self.main, "POST", "/api/world/create", OWNER,
                           {"name": "my-world", "seed": "-123", "mode": "creative", "difficulty": "easy",
                            "level_type": "amplified", "hardcore": True})
        self.assertEqual(code, 200, st)
        cfg = self.api.config()
        self.assertEqual((cfg["rev"], cfg["world"]), (1, "my-world"))
        self.assertEqual(cfg["worlds"]["my-world"]["difficulty"], "hard")  # hardcore forces hard
        items = {i["key"]: i["value"] for i in self.api.inst["metadata"]["items"]}
        self.assertEqual(items["startup-script"], "#!/bin/bash\necho hi")
        self.assertIn(("POST", "/start", None), self.api.calls)
        self.assertEqual(st["world"], "my-world")

    def test_create_rejects_bad_input(self):
        for body in ({"name": "Bad Name"}, {"name": "mods"}, {"name": "x"}, {"name": "ok-name", "seed": "a b"},
                     {"name": "ok-name", "mode": "spectator"}, {"name": "ok-name", "hardcore": "yes"},
                     {"name": "../etc"}, {"name": "world"}):
            code, _, _ = call(self.main, "POST", "/api/world/create", OWNER,
                              {"mode": "survival", "difficulty": "normal", "level_type": "normal", **body})
            self.assertIn(code, (400, 409), body)
        self.assertIsNone(self.api.config())

    def test_switch_unknown_world(self):
        self.assertEqual(call(self.main, "POST", "/api/world/switch", OWNER, {"name": "nope"})[0], 404)

    def test_switch_while_running_does_not_restart_vm(self):
        call(self.main, "POST", "/api/world/create", OWNER, {"name": "two", "mode": "survival",
                                                               "difficulty": "normal", "level_type": "normal"})
        self.api.inst["status"] = "RUNNING"
        self.api.calls.clear()
        code, st, _ = call(self.main, "POST", "/api/world/switch", OWNER, {"name": "world"})
        self.assertEqual(code, 200)
        self.assertEqual(self.api.config()["world"], "world")
        self.assertNotIn("/start", [c[1] for c in self.api.calls])
        self.assertFalse(st["agent"])  # no report from the VM agent yet, so nothing to compare
        self.assertIsNone(st["running_world"])

    def test_delete_rules(self):
        call(self.main, "POST", "/api/world/create", OWNER, {"name": "two", "mode": "survival",
                                                               "difficulty": "normal", "level_type": "normal"})
        self.api.inst["status"] = "TERMINATED"
        self.assertEqual(call(self.main, "POST", "/api/world/delete", OWNER, {"name": "two", "confirm": "two"})[0], 409)
        self.assertEqual(call(self.main, "POST", "/api/world/delete", OWNER, {"name": "world", "confirm": "worl"})[0], 400)
        code, st, _ = call(self.main, "POST", "/api/world/delete", OWNER, {"name": "world", "confirm": "world"})
        self.assertEqual(code, 200)
        cfg = self.api.config()
        self.assertEqual((list(cfg["worlds"]), cfg["delete"]), (["two"], ["world"]))
        self.assertEqual(call(self.main, "POST", "/api/world/create", OWNER, {
            "name": "world", "mode": "survival", "difficulty": "normal", "level_type": "normal"})[0], 409)

    def test_finished_deletions_are_pruned(self):
        import time
        call(self.main, "POST", "/api/world/create", OWNER, {"name": "two", "mode": "survival",
                                                               "difficulty": "normal", "level_type": "normal"})
        self.api.inst["status"] = "TERMINATED"
        call(self.main, "POST", "/api/world/delete", OWNER, {"name": "world", "confirm": "world"})
        self.api.inst["status"] = "RUNNING"
        self.api.guest = {"at": int(time.time()), "rev": 3, "world": "two", "phase": "idle",
                          "worlds": [{"name": "two", "mb": 1, "played": 1}], "disk": None}
        code, st, _ = call(self.main, "POST", "/api/world/create", OWNER, {
            "name": "world", "mode": "survival", "difficulty": "normal", "level_type": "normal"})
        self.assertEqual(code, 200, st)
        self.assertEqual(self.api.config()["delete"], [])

    def test_friend_start_blocked_by_budget_lock(self):
        self.api.inst["labels"] = {"mc-budget-lock": "true"}
        self.assertEqual(call(self.main, "POST", "/api/start", FRIEND)[0], 403)
        self.assertEqual(call(self.main, "POST", "/api/start", OWNER)[0], 200)


class Fixes(Base):
    def test_trailing_newline_rejected(self):
        m = self.main
        self.assertFalse(m.valid_world_name("world\n"))
        self.assertIsNone(m.clean_world({"seed": "123\n"}))
        self.assertEqual(m.clean_players([{"name": "bob\n"}]), [])
        for body in ({"action": "add", "name": "bob\n"},):
            self.assertEqual(call(m, "POST", "/api/players", OWNER, body)[0], 400)
        self.assertEqual(call(m, "POST", "/api/world/create", OWNER, {
            "name": "abc\n", "mode": "survival", "difficulty": "normal", "level_type": "normal"})[0], 400)

    def _running(self, **guest):
        import time
        self.api.inst["status"] = "RUNNING"
        self.api.guest = {"at": int(time.time()), "rev": 0, "world": "world", "phase": "idle",
                          "worlds": [{"name": "world", "mb": 1, "played": 1}], "disk": None, **guest}
        self.main._guest_cache[0] = 0

    def test_create_refuses_existing_non_world_folder(self):
        self._running(others=["journeymap"])
        code, body, _ = call(self.main, "POST", "/api/world/create", OWNER, {
            "name": "journeymap", "mode": "survival", "difficulty": "normal", "level_type": "normal"})
        self.assertEqual(code, 409, body)
        self.assertIsNone(self.api.config())

    def test_switch_progress_is_not_pending_and_shows_countdown(self):
        call(self.main, "POST", "/api/world/create", OWNER, {"name": "two", "mode": "survival",
                                                               "difficulty": "normal", "level_type": "normal"})
        rev = self.api.config()["rev"]
        self._running(rev=rev, world="world", phase="warn", seconds=20)
        st = call(self.main, "GET", "/api/status", OWNER)[1]
        self.assertEqual((st["pending"], st["phase"], st["running_world"], st["world"]),
                         (False, {"name": "warn", "seconds": 20}, "world", "two"))

    def test_agent_error_and_fallback_world_reach_the_owner_only(self):
        call(self.main, "POST", "/api/world/create", OWNER, {"name": "two", "mode": "survival",
                                                               "difficulty": "normal", "level_type": "normal"})
        self._running(rev=self.api.config()["rev"], world="world", phase="error", error="world_refused")
        st = call(self.main, "GET", "/api/status", OWNER)[1]
        self.assertTrue(st["agent_error"].startswith("Two wasn't started"))   # by its display name, never the folder
        self.assertEqual((st["running_world"], st["world"], st["pending"]), ("world", "two", False))
        # Free text from the VM is never passed on, only the fixed messages.
        self._running(rev=9, phase="error", error="click http://evil.example to fix")
        self.assertIsNone(call(self.main, "GET", "/api/status", OWNER)[1]["agent_error"])
        friend = call(self.main, "GET", "/api/status", FRIEND)[1]
        self.assertNotIn("agent_error", friend)

    def test_last_world_report_is_kept_while_the_server_is_off(self):
        import time
        st = call(self.main, "GET", "/api/status", OWNER)[1]
        self.assertIsNone(st["worlds_report"])                       # nothing seen yet: the page says so, not "never played"
        self.assertEqual((st["worlds"][0]["mb"], st["worlds"][0]["played"], st["disk"]), (None, None, None))
        at = int(time.time()) - 30
        self._running(at=at, worlds=[{"name": "world", "mb": 1800, "played": 1700000000},
                                     {"name": "old-map", "mb": 5, "played": 3}],
                      disk={"used_mb": 2000, "total_mb": 10000})
        st = call(self.main, "GET", "/api/status", OWNER)[1]
        self.assertEqual(st["worlds_report"], {"at": at, "live": True})
        self.assertEqual([w["name"] for w in st["worlds"]], ["world", "old-map"])
        # The VM stops and its report goes away: the figures stay, marked with their time.
        self.api.inst["status"], self.api.guest = "TERMINATED", None
        self.main._guest_cache[0] = 0
        st = call(self.main, "GET", "/api/status", OWNER)[1]
        self.assertEqual(st["worlds_report"], {"at": at, "live": False})
        self.assertEqual((st["worlds"][0]["mb"], st["worlds"][0]["played"]), (1800, 1700000000))
        self.assertEqual(st["disk"], {"used_mb": 2000, "total_mb": 10000})
        # A kept report never lists a world to act on: folders found on disk show only while it's live.
        self.assertEqual([w["name"] for w in st["worlds"]], ["world"])
        code, _, _ = call(self.main, "POST", "/api/world/switch", OWNER, {"name": "old-map"})
        self.assertEqual(code, 404)
        # Friends get neither the figures nor the report time.
        friend = call(self.main, "GET", "/api/status", FRIEND)[1]
        self.assertNotIn("worlds_report", friend)
        self.assertNotIn("1800", json.dumps(friend))

    def test_no_agent_report_does_not_block_ready(self):
        self.api.inst["status"] = "RUNNING"
        self.main.ping_cached = lambda h, p: {"online": 0, "max": 20, "version": "1.20.1"}
        st = call(self.main, "GET", "/api/status", FRIEND)[1]
        self.assertEqual((st["ready"], st["pending"], st["agent"]), (True, False, False))


class FriendNoAdopt(Base):
    env = {"FRIENDS_CAN_SWITCH": "true"}

    def tearDown(self):
        import os
        os.environ["FRIENDS_CAN_SWITCH"] = "false"

    def test_friend_cannot_adopt_disk_world(self):
        import time
        self.api.inst["status"] = "RUNNING"
        self.api.guest = {"at": int(time.time()), "rev": 0, "world": "world", "phase": "idle",
                          "worlds": [{"name": "world"}, {"name": "copied-in"}], "disk": None}
        self.assertEqual(call(self.main, "POST", "/api/world/switch", FRIEND, {"name": "copied-in"})[0], 404)
        self.assertEqual(call(self.main, "POST", "/api/world/switch", OWNER, {"name": "copied-in"})[0], 200)


class Players(Base):
    def test_add_op_remove(self):
        code, st, _ = call(self.main, "POST", "/api/players", OWNER, {"action": "add", "name": "New_Guy"})
        self.assertEqual(code, 200, st)
        self.assertEqual(call(self.main, "POST", "/api/players", OWNER, {"action": "add", "name": "new_guy"})[0], 409)
        call(self.main, "POST", "/api/players", OWNER, {"action": "op", "name": "new_guy"})
        self.assertIn({"name": "New_Guy", "op": True}, self.api.config()["players"])
        call(self.main, "POST", "/api/players", OWNER, {"action": "remove", "name": "OwnerName"})
        self.assertEqual([p["name"] for p in self.api.config()["players"]], ["Friend_1", "New_Guy"])

    def test_bad_names_and_actions(self):
        for body in ({"action": "add", "name": "a"}, {"action": "add", "name": "x;rm -rf"},
                     {"action": "add", "name": "has space"}, {"action": "kick", "name": "Friend_1"},
                     {"action": "remove", "name": "NotThere"}):
            self.assertIn(call(self.main, "POST", "/api/players", OWNER, body)[0], (400, 404), body)

    def test_verify_uses_canonical_name(self):
        self.main.mojang_lookup = lambda n: "CamelCase"
        call(self.main, "POST", "/api/players", OWNER, {"action": "add", "name": "camelcase", "verify": True})
        self.assertIn("CamelCase", [p["name"] for p in self.api.config()["players"]])
        self.main.mojang_lookup = lambda n: None
        self.assertEqual(call(self.main, "POST", "/api/players", OWNER,
                              {"action": "add", "name": "Ghost", "verify": True})[0], 404)


class StatusFromGuest(Base):
    def test_phase_pending_and_disk(self):
        import time
        self.api.inst["status"] = "RUNNING"
        self.api.inst["lastStartTimestamp"] = "2020-01-01T00:00:00+00:00"
        self.api.guest = {"at": int(time.time()), "rev": 0, "world": "world", "phase": "warn", "seconds": 20,
                          "worlds": [{"name": "world", "mb": 120, "played": 1}, {"name": "../x", "mb": 1}],
                          "disk": {"used_mb": 500, "total_mb": 20000}}
        st = call(self.main, "GET", "/api/status", OWNER)[1]
        self.assertEqual(st["phase"], {"name": "warn", "seconds": 20})
        self.assertFalse(st["pending"])
        self.assertFalse(st["ready"])
        self.assertEqual(st["disk"]["total_mb"], 20000)
        self.assertEqual([w["name"] for w in st["worlds"]], ["world"])

    def test_guest_reads_are_cached(self):
        self.api.inst["status"] = "RUNNING"
        for _ in range(5):
            call(self.main, "GET", "/api/status", FRIEND)
        self.assertEqual(sum(1 for c in self.api.calls if c[1].startswith("/getGuestAttributes")), 1)


class Budget(Base):
    def test_labels(self):
        out = self.main.budget_labels({"mc-budget-lock": "true", "x": "y"}, 7.456, False, 1000)
        self.assertEqual(out, {"x": "y", "mc-spend-cents": "746", "mc-spend-at": "1000"})
        out = self.main.budget_labels({}, 16, True, 5)
        self.assertEqual(out["mc-budget-lock"], "true")

    def test_owner_panel(self):
        self.api.inst["labels"] = {"mc-spend-cents": "820", "mc-spend-at": "1700000000"}
        b = call(self.main, "GET", "/api/status", OWNER)[1]["budget"]
        self.assertEqual((b["spent_cents"], b["at"], b["locked"]), (820, 1700000000, False))


class Ping(Base):
    def _serve(self, payload):
        srv = socket.socket()
        srv.bind(("127.0.0.1", 0))
        srv.listen(1)

        def handle():
            c, _ = srv.accept()
            c.recv(4096)
            c.sendall(payload)
            c.close()
            srv.close()
        threading.Thread(target=handle, daemon=True).start()
        return srv.getsockname()[1]

    def test_parses_status(self):
        m = self.main
        js = json.dumps({"version": {"name": "1.20.1"}, "players": {"online": 2, "max": 10}}).encode()
        body = m._varint(0) + m._varint(len(js)) + js
        port = self._serve(m._varint(len(body)) + body)
        self.assertEqual(m.mc_ping("127.0.0.1", port), {"online": 2, "max": 10, "version": "1.20.1"})

    def test_rejects_garbage_and_oversize(self):
        m = self.main
        self.assertIsNone(m.mc_ping("127.0.0.1", self._serve(b"\xff\xff\xff\xff\x7f")))
        self.assertIsNone(m.mc_ping("127.0.0.1", self._serve(m._varint(1 << 20) + b"x")))
        self.assertIsNone(m.mc_ping("127.0.0.1", self._serve(b"\x03\x00\x01{")))

    def test_closed_port(self):
        s = socket.socket()
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
        s.close()
        self.assertIsNone(self.main.mc_ping("127.0.0.1", port, timeout=0.5))


class SameRules(unittest.TestCase):
    """main.py and mc-agent.py must validate identically."""

    def test_parity(self):
        main, agent = load_main(), load_agent()
        for attr in ("RESERVED", "MODES", "DIFFICULTIES", "LEVEL_TYPES", "MAX_WORLDS", "MAX_PLAYERS", "MAX_DELETE"):
            self.assertEqual(getattr(main, attr), getattr(agent, attr), attr)
        for attr in ("NAME_RE", "SEED_RE", "USER_RE"):
            self.assertEqual(getattr(main, attr).pattern, getattr(agent, attr).pattern, attr)
        defaults = main.parse_defaults(json.dumps({"world": "world", "players": [{"name": "Abc", "op": True}]}))
        self.assertEqual(defaults, agent.parse_defaults(json.dumps({"world": "world", "players": [{"name": "Abc", "op": True}]})))
        cases = [None, "", "garbage", "[]", json.dumps({"v": 2}),
                 json.dumps({"v": 1, "rev": 3, "world": "b", "worlds": {"a": {}, "b": {"mode": "creative"}},
                             "players": [{"name": "Ok_1"}, {"name": "bad name"}, {"name": "ok_1"}],
                             "delete": ["c", "b", "../x", "mods"]}),
                 json.dumps({"v": 1, "world": "zzz", "worlds": {"Bad": {}, "logs": {}, "fine": {"seed": "x y"}}}),
                 json.dumps({"v": 1, "rev": True, "worlds": {"q1": {"hardcore": 1}}, "players": "x"})]
        for raw in cases:
            self.assertEqual(main.effective_config(raw, defaults), agent.effective_config(raw, defaults), raw)


if __name__ == "__main__":
    unittest.main()
