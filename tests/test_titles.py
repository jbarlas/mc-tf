"""World display names ("title"): validation, the fallback for configs without one, create and
rename on the server, the same rules in the VM agent, and the switch countdown's chat line."""

import json
import os
import sys
import tempfile
import unittest

from helpers import FakeCompute, FakeRequest, MOD_EMAIL, OWNER_EMAIL, id_token, load_agent, load_main

KEY = "friend-token"  # the one page key; the role comes from the Google account
BASE = {"seed": "", "mode": "survival", "difficulty": "normal", "level_type": "normal", "hardcore": False, "created": 0}
WORLD = {"mode": "survival", "difficulty": "normal", "level_type": "normal"}

GOOD = {
    "Dragon Land": "Dragon Land",
    "  padded  ": "padded",
    "a   lot    of space": "a lot of space",
    "x": "x",
    "Spring '27: the return!": "Spring '27: the return!",
    "Café": "Café",
    "Cafe\u0301": "Caf\u00e9",                      # NFC: e + combining acute -> é
    "\U0001f409 Dragons": "\U0001f409 Dragons",
    "\U0001f468\u200d\U0001f469\u200d\U0001f467 family": "\U0001f468\u200d\U0001f469\u200d\U0001f467 family",  # ZWJ
    "\u2764\ufe0f hearts": "\u2764\ufe0f hearts",      # variation selector
    "日本の世界": "日本の世界",
    "non\u00a0breaking": "non breaking",              # any space becomes a plain space
    "<b>not html</b>": "<b>not html</b>",            # allowed: the page only uses textContent
    "a" * 32: "a" * 32,
}
BAD = [
    None, 5, True, ["x"], "", "   ", "a" * 33,
    "line\nbreak", "tab\there", "cr\r", "nul\x00", "bell\x07", "del\x7f", "c1\x85",
    "\u00a7cRed", "colour \u00a7l bold",             # Minecraft formatting codes
    "rtl\u202eoverride", "bidi\u2066iso\u2069", "zero\u200bwidth", "soft\u00adhyphen", "bom\ufeff",
    "line\u2028sep", "para\u2029sep",
    "private\ue000use", "unassigned\U000e0080", "surrogate\ud800",
    "x" * 500,
    "\u3164", "\u3164\u3164 \u3164", "a\u3164b", "\u115f", "\u1160x", "\uffa0", "\u2800", "\u17b4",   # blank-looking
    "\u200d", "\ufe0f", "\u0301\u0301", "\u200d\ufe0f",                           # nothing that shows on its own
    "\u2060", "\u180e",
]


class Validation(unittest.TestCase):
    def setUp(self):
        self.main, self.agent = load_main(), load_agent()

    def test_good(self):
        for raw, want in GOOD.items():
            with self.subTest(raw=raw):
                self.assertEqual(self.main.clean_title(raw), want)
                self.assertEqual(self.agent.clean_title(raw), want)

    def test_bad(self):
        for raw in BAD:
            with self.subTest(raw=raw):
                self.assertIsNone(self.main.clean_title(raw))
                self.assertIsNone(self.agent.clean_title(raw))

    def test_default_title(self):
        for folder, want in (("world", "World"), ("my-world", "My World"), ("spring-2027", "Spring 2027"),
                             ("a--b", "A B"), ("2027", "2027"), ("x9", "X9")):
            self.assertEqual(self.main.default_title(folder), want)
            self.assertEqual(self.agent.default_title(folder), want)

    def test_clean_world_keeps_good_titles_and_drops_bad_ones(self):
        for mod in (self.main, self.agent):
            self.assertEqual(mod.clean_world(dict(BASE, title=" Dragon Land "))["title"], "Dragon Land")
            self.assertNotIn("title", mod.clean_world(BASE))
            # A bad title never costs the world itself: it falls back to the folder name.
            for bad in ("\u00a7k", "", "a\nb", 7, "x" * 40):
                w = mod.clean_world(dict(BASE, title=bad))
                self.assertIsNotNone(w)
                self.assertNotIn("title", w)

    def test_parity_with_agent(self):
        defaults = self.main.parse_defaults(json.dumps({"world": "world"}))
        cases = [json.dumps({"v": 1, "world": "a", "worlds": {
            "a": dict(BASE, title="\U0001f409 Dragons"), "b": dict(BASE, title="bad\u00a7"),
            "c": dict(BASE, title=["x"]), "d": dict(BASE, title="  Spaced   out ")}})]
        for raw in cases:
            self.assertEqual(self.main.effective_config(raw, defaults), self.agent.effective_config(raw, defaults))
        self.assertEqual(self.main.MAX_TITLE, self.agent.MAX_TITLE)


class Server(unittest.TestCase):
    def setUp(self):
        self.main = load_main(MODERATOR_EMAILS=MOD_EMAIL)
        self.addCleanup(lambda: os.environ.pop("MODERATOR_EMAILS", None))
        self.main.ping_cached = lambda host, port: None
        self.main.kick_backup = lambda: None

    def server(self, cfg=None, status="TERMINATED", guest=None):
        self.api = FakeCompute(self.main, status=status, guest=guest)
        if cfg is not None:
            self.api.inst["metadata"]["items"].append({"key": "mc-config", "value": json.dumps(cfg)})
        self.main._api = self.api

    def call(self, method, path, body=None, role="owner"):
        key, email = KEY, {"owner": OWNER_EMAIL, "moderator": MOD_EMAIL, "friend": None}[role]
        out, code, _ = self.main.page(FakeRequest(method, path, key, body, gtoken=id_token(email=email) if email else None))
        return code, json.loads(out)

    def writes(self):
        return [c for c in self.api.calls if c[0] == "POST" and c[1] == "/setMetadata"]

    # ---- fallback ----
    def test_old_config_without_titles_falls_back_to_the_capitalised_folder(self):
        self.server({"v": 1, "rev": 4, "world": "my-world", "worlds": {"my-world": BASE, "world": BASE},
                     "players": [], "delete": []})
        st = self.call("GET", "/api/status")[1]
        self.assertEqual(st["world_title"], "My World")
        self.assertEqual({w["name"]: w["title"] for w in st["worlds"]}, {"my-world": "My World", "world": "World"})

    def test_no_config_at_all(self):
        self.server()
        for role in ("owner", "moderator", "friend"):
            st = self.call("GET", "/api/status", role=role)[1]
            self.assertEqual((st["world"], st["world_title"]), ("world", "World"), role)

    def test_stored_title_everywhere_in_status(self):
        cfg = {"v": 1, "rev": 1, "world": "world", "worlds": {"world": dict(BASE, title="Home Base"),
               "other": dict(BASE, title="\U0001f409 Dragons")}, "players": [], "delete": []}
        guest = {"at": 2**31, "rev": 1, "world": "other", "phase": "idle",
                 "worlds": [{"name": "world", "mb": 1, "played": 1}, {"name": "other", "mb": 1, "played": 1},
                            {"name": "found-it", "mb": 1, "played": 1}]}
        self.server(cfg, status="RUNNING", guest=guest)
        self.main.time.time = lambda: 2**31 + 5
        st = self.call("GET", "/api/status")[1]
        self.assertEqual((st["world_title"], st["running_world_title"]), ("Home Base", "\U0001f409 Dragons"))
        self.assertEqual({w["name"]: w["title"] for w in st["worlds"]},
                         {"world": "Home Base", "other": "\U0001f409 Dragons", "found-it": "Found It"})
        mod = self.call("GET", "/api/status", role="moderator")[1]
        self.assertEqual({w["name"]: w["title"] for w in mod["worlds"]}, {"world": "Home Base", "other": "\U0001f409 Dragons"})
        friend = self.call("GET", "/api/status", role="friend")[1]
        self.assertEqual(friend["world_title"], "Home Base")
        self.assertNotIn("worlds", friend)

    # ---- create ----
    def test_create_with_a_title(self):
        self.server()
        code, st = self.call("POST", "/api/world/create", {"name": "dragons", "title": "  \U0001f409 Dragon  Land ", **WORLD})
        self.assertEqual(code, 200, st)
        self.assertEqual(self.api.config()["worlds"]["dragons"]["title"], "\U0001f409 Dragon Land")
        self.assertEqual(st["world_title"], "\U0001f409 Dragon Land")
        self.assertIn("\U0001f409 Dragon Land", st["message"])

    def test_create_without_a_title_stores_the_default(self):
        for body in ({}, {"title": ""}, {"title": "   "}, {"title": None}):
            self.server()
            code, st = self.call("POST", "/api/world/create", {"name": "spring-2027", **WORLD, **body})
            self.assertEqual(code, 200, (body, st))
            self.assertEqual(self.api.config()["worlds"]["spring-2027"]["title"], "Spring 2027")

    def test_create_refuses_a_bad_title(self):
        for bad in ("x" * 33, "a\nb", "\u00a7cRed", 12, ["x"]):
            self.server()
            code, st = self.call("POST", "/api/world/create", {"name": "dragons", "title": bad, **WORLD})
            self.assertEqual(code, 400, bad)
            self.assertIn("Display names", st["error"])
            self.assertEqual(self.writes(), [])

    # ---- rename ----
    def test_rename_changes_only_the_title(self):
        cfg = {"v": 1, "rev": 7, "world": "world", "worlds": {"world": BASE, "second": dict(BASE, seed="42")},
               "players": [{"name": "Abc", "op": True}], "delete": []}
        self.server(cfg)
        code, st = self.call("POST", "/api/world/rename", {"name": "second", "title": " The  Second One "})
        self.assertEqual(code, 200, st)
        saved = self.api.config()
        self.assertEqual(saved["worlds"]["second"], dict(BASE, seed="42", title="The Second One"))
        self.assertEqual((saved["world"], saved["rev"], saved["players"], saved["worlds"]["world"]),
                         ("world", 8, cfg["players"], BASE))
        self.assertEqual(st["message"], "Renamed to The Second One.")
        # No restart, no start, no folder change.
        self.assertFalse([c for c in self.api.calls if c[0] == "POST" and c[1] in ("/start", "/stop")])
        self.assertEqual({w["name"]: w["title"] for w in st["worlds"]}, {"world": "World", "second": "The Second One"})

    def test_rename_current_world_updates_the_status_title(self):
        self.server()
        code, st = self.call("POST", "/api/world/rename", {"name": "world", "title": "Home"})
        self.assertEqual((code, st["world_title"], st["world"]), (200, "Home", "world"))

    def test_rename_to_empty_goes_back_to_the_default(self):
        self.server({"v": 1, "rev": 1, "world": "my-world", "worlds": {"my-world": dict(BASE, title="Fancy")},
                     "players": [], "delete": []})
        code, st = self.call("POST", "/api/world/rename", {"name": "my-world", "title": "  "})
        self.assertEqual(code, 200)
        self.assertNotIn("title", self.api.config()["worlds"]["my-world"])
        self.assertEqual(st["world_title"], "My World")

    def test_rename_same_title_writes_nothing(self):
        self.server({"v": 1, "rev": 1, "world": "world", "worlds": {"world": dict(BASE, title="Home")},
                     "players": [], "delete": []})
        code, st = self.call("POST", "/api/world/rename", {"name": "world", "title": " Home "})
        self.assertEqual((code, st["message"]), (200, "No change."))
        self.assertEqual(self.writes(), [])

    def test_rename_refusals(self):
        self.server()
        for body, want in (({"name": "world", "title": "a\nb"}, 400), ({"name": "world", "title": "\u00a7l"}, 400),
                           ({"name": "world", "title": "x" * 33}, 400), ({"name": "world"}, 400),
                           ({"name": "world", "title": 3}, 400), ({"name": "../etc", "title": "x"}, 400),
                           ({"name": "nope", "title": "x"}, 404)):
            code, st = self.call("POST", "/api/world/rename", body)
            self.assertEqual(code, want, body)
        for role in ("moderator", "friend"):
            code, st = self.call("POST", "/api/world/rename", {"name": "world", "title": "Mine now"}, role=role)
            self.assertEqual(code, 403, role)
            self.assertIn("Only the owner can rename worlds.", st["error"])
        self.assertEqual(self.writes(), [])

    def test_rename_of_a_world_being_deleted_is_refused(self):
        self.server({"v": 1, "rev": 1, "world": "world", "worlds": {"world": BASE}, "players": [], "delete": ["gone"]})
        self.assertEqual(self.call("POST", "/api/world/rename", {"name": "gone", "title": "Back"})[0], 404)

    def test_switch_message_uses_the_title(self):
        self.server({"v": 1, "rev": 1, "world": "world", "worlds": {"world": BASE, "second": dict(BASE, title="Dragons")},
                     "players": [], "delete": []})
        code, st = self.call("POST", "/api/world/switch", {"name": "second"})
        self.assertEqual(code, 200, st)
        self.assertTrue(st["message"].startswith("Switching to Dragons."), st["message"])
        self.assertEqual(self.api.config()["worlds"]["second"]["title"], "Dragons")  # carried through the switch


class Countdown(unittest.TestCase):
    """The agent's chat countdown says the display name, never a formatting code or a line break."""

    def setUp(self):
        self.a = load_agent()
        self.cmds = []

        class R:
            returncode, stdout, stderr = 0, "", ""

        def fake_run(args, timeout=120):
            self.cmds.append(args)
            r = R()
            if args[:3] == ["docker", "inspect", "-f"]:
                r.stdout = "running\n"
            if "mc-monitor" in args:
                r.stdout = "localhost:25565 : version=1.20.1 online=2 max=20 motd='x'"
            return r
        self.a.run = fake_run
        self.a.time.sleep = lambda s: None
        self.a.report = lambda *a, **k: None
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        for attr, name in (("WORLD_ENV", "world.env"), ("BUSY", "busy"), ("APPLIED", "applied.json")):
            setattr(self.a, attr, os.path.join(self.tmp.name, name))
        self.a.RUN_DIR = self.a.DATA = self.tmp.name

    def says(self, worlds):
        cfg = {"rev": 2, "world": "two", "worlds": worlds, "players": [], "delete": []}
        self.a.apply(cfg, {"rev": 1, "world": "one", "players": []})
        return [c[5] for c in self.cmds if c[4:5] == ["say"]]

    def test_title(self):
        says = self.says({"two": dict(BASE, title="\U0001f409 Dragon Land")})
        self.assertEqual(says[0], "Switching to \U0001f409 Dragon Land in 30 seconds")
        self.assertTrue(all(c[4:5] != ["say"] or len(c) == 6 for c in self.cmds), "one argument per say")

    def test_fallback(self):
        self.assertEqual(self.says({"two": BASE})[0], "Switching to Two in 30 seconds")

    def test_chat_title_sanitises_even_unvalidated_input(self):
        # The config is validated before it gets here; chat_title makes sure again.
        cfg = {"worlds": {"two": {"title": "\u00a7cRed\nLine\x00 \u202e  x"}, "three": {"title": "\u00a7\n"},
                          "four": {"title": "Hi @a and @p, @e[type=x]"}}}
        self.assertEqual(self.a.chat_title(cfg, "two"), "cRed Line x")
        self.assertEqual(self.a.chat_title(cfg, "four"), "Hi a and p, e[type=x]")
        self.assertEqual(self.a.chat_title(cfg, "three"), "three")
        self.assertEqual(self.a.chat_title(cfg, "my-world"), "My World")


if __name__ == "__main__":
    unittest.main()
