"""Waypoints: !save / !unsave / !waypoints in the game (scripts/mc-agent.py), and the page's
three routes and its files (functions/waypoints.py, wired up in functions/main.py).

No network and no GCP: the Compute API, the bucket and the game console are fakes.
"""

import json
import os
import re
import stat
import sys
import tempfile
import time
import unittest

from helpers import MOD_EMAIL, OWNER_EMAIL, FakeCompute, FakeRequest, ROOT, id_token, load_agent, load_main

sys.path.insert(0, os.path.join(ROOT, "functions"))
import waypoints  # noqa: E402 - pure rules, no Google imports

KEY = "friend-token"
STRANGER = "stranger@example.com"
HOSTILE_NAMES = [
    "<b>base</b>", "<script>alert(1)</script>", 'a"b', "a\\b", "a;b", "a/b", "{\"text\":1}", "@a", "a\nb", "a\tb\x00",
    "", " ", "   ", "x" * 25, "a\tb", "tab\t", "caf\u00e9", "\u202eevil", "a\u200bb", "a&amp;b", "a`b", "$(id)", "a=b", "a,b", "a.b",
    "]},{", "100%", "#1", "a+b", "\x1b[31mred", "name\r",
]
GOOD_NAMES = [("base", "base"), ("  cow   pen ", "cow pen"), ("Bob's-place_2", "Bob's-place_2"), ("x" * 24, "x" * 24),
              ("7", "7"), ("a  -  b", "a - b")]


def game_doc(*rows, world="world", at=None):
    return {"v": 1, "world": world, "at": int(at or time.time()), "list": [list(r) if isinstance(r, list) else r for r in rows]}


ROW1 = ["g0000000a", "peaking mountain", "mossy_fox", "overworld", -50, 118, -230, 1700000100]
ROW2 = ["g0000000b", "blaze farm", "kettle99", "the_nether", 120, 70, -64, 1700000200]


# --------------------------------------------------------------------------------------------
# The rules, and that the page and the agent have the same ones
# --------------------------------------------------------------------------------------------

class Rules(unittest.TestCase):
    def setUp(self):
        self.a = load_agent()

    def test_names(self):
        for text, want in GOOD_NAMES:
            self.assertEqual(waypoints.clean_name(text), want, text)
        for text in HOSTILE_NAMES + [None, 7, ["a"], {"a": 1}, True, "x" * 5000]:
            self.assertIsNone(waypoints.clean_name(text), repr(text))

    def test_what_a_name_can_never_contain(self):
        for ch in "<>&\"\\/;:{}[]()@$`%#=+,.!?*|~^\n\r\t\x00\x1b":
            self.assertIsNone(waypoints.NAME_RE.fullmatch("a" + ch + "b"), repr(ch))

    def test_page_and_agent_agree(self):
        a = self.a
        for text, _ in GOOD_NAMES:
            self.assertEqual(a.wp_clean_name(text), waypoints.clean_name(text), text)
        for text in HOSTILE_NAMES + [None, 7, "x" * 5000]:
            self.assertEqual(a.wp_clean_name(text), waypoints.clean_name(text), repr(text))
        self.assertEqual(a.WP_NAME_RE.pattern, waypoints.NAME_RE.pattern)
        self.assertEqual(a.WP_ID_RE.pattern, waypoints.ID_RE.pattern)
        self.assertEqual(tuple(a.WP_DIMS), waypoints.DIMS)
        self.assertEqual((a.WP_MAX_XZ, a.WP_MIN_Y, a.WP_MAX_Y), (waypoints.MAX_XZ, waypoints.MIN_Y, waypoints.MAX_Y))
        self.assertEqual((a.WP_PER_PLAYER, a.WP_PER_WORLD, a.WP_HARD_PER_PLAYER, a.WP_HARD_PER_WORLD),
                         (waypoints.DEFAULT_PER_PLAYER, waypoints.DEFAULT_PER_WORLD,
                          waypoints.HARD_PER_PLAYER, waypoints.HARD_PER_WORLD))
        self.assertEqual((a.WP_MAX_GONE, a.WP_MAX_DOC), (waypoints.MAX_GONE, waypoints.MAX_DOC))
        self.assertEqual(a.WP_RULES, waypoints.NAME_RULES)
        self.assertEqual(a.USER_RE.pattern.lstrip("^"), waypoints.PLAYER_RE.pattern)
        self.assertEqual(a.NAME_RE.pattern.lstrip("^"), waypoints.WORLD_RE.pattern)

    DOCS = [
        game_doc(ROW1, ROW2),
        game_doc(ROW1, ROW1),                                               # the same id twice
        game_doc(ROW1, ["g0000000c", "Peaking Mountain", "MOSSY_FOX", "overworld", 1, 2, 3, 5]),   # same maker and name
        game_doc(["p0000000a"] + ROW1[1:]),                                 # a page id in the game's list
        game_doc(["g1"] + ROW1[1:], ["G0000000A"] + ROW1[1:], [7] + ROW1[1:]),
        game_doc(*[[ROW1[0], n] + ROW1[2:] for n in HOSTILE_NAMES]),
        game_doc(ROW1[:2] + ["a b"] + ROW1[3:], ROW1[:2] + ["<i>"] + ROW1[3:], ROW1[:2] + ["ab"] + ROW1[3:]),
        game_doc(ROW1[:3] + ["minecraft:overworld"] + ROW1[4:], ROW1[:3] + ["twilight"] + ROW1[4:]),
        game_doc(ROW1[:4] + [1.5, 2, 3, 4], ROW1[:4] + [True, 2, 3, 4], ROW1[:4] + ["1", 2, 3, 4],
                 ROW1[:4] + [30_000_001, 2, 3, 4], ROW1[:4] + [1, 5000, 3, 4], ROW1[:4] + [1, None, 3, 4],
                 ROW1[:4] + [1, 2, -30_000_001, 4], ROW1[:4] + [1, 2, 3, 0], ROW1[:4] + [1, 2, 3, 2**41]),
        game_doc(ROW1[:7], ROW1 + [1], "row", None, {"id": "g0000000a"}),
        {"v": 2, "world": "world", "at": 5, "list": [ROW1]},
        {"v": 1, "world": "world", "at": 5, "list": "x"},
        {"v": 1, "world": "world", "at": 5},
        [ROW1], "text", None, 7,
    ]

    def test_stored_lists_are_cleaned_the_same_way(self):
        for doc in self.DOCS:
            page = waypoints.clean_game(doc)
            rows = self.a.clean_waypoints(doc)
            if page is None:
                self.assertIsNone(rows, doc)
            else:
                self.assertEqual(waypoints.game_wire(page)["list"], rows, doc)
        self.assertEqual(self.a.clean_waypoints(self.DOCS[0]), [ROW1, ROW2])
        for i in (3, 4, 5, 6, 7, 8, 9):
            self.assertEqual(self.a.clean_waypoints(self.DOCS[i]), [], i)
        self.assertEqual(self.a.clean_waypoints(self.DOCS[1]), [ROW1])
        self.assertEqual(self.a.clean_waypoints(self.DOCS[2]), [ROW1])

    def test_a_list_must_name_a_world_and_a_time(self):
        for bad in ({"world": "../x"}, {"world": "World"}, {"world": 7}, {"at": 0}, {"at": "5"}, {"at": True}):
            self.assertIsNone(waypoints.clean_game({**game_doc(ROW1), **bad}), bad)

    def test_lists_are_capped(self):
        rows = [["g%08x" % i, f"n{i}", "mossy_fox", "overworld", i, 64, i, 1700000000 + i] for i in range(30)]
        self.assertEqual(len(waypoints.clean_game(game_doc(*rows), most=10)["list"]), 10)
        self.assertEqual(len(self.a.clean_waypoints(game_doc(*rows), most=10)), 10)

    def test_what_the_page_tells_the_agent_is_read_the_same_way(self):
        good = {"v": 1, "worlds": {"world": {"gone": ["g0000000a", "p0000000a", "x", 7, "g0000000b"], "pins": 3},
                                   "../etc": {"gone": [], "pins": 1}, "second": {"gone": "x", "pins": -4},
                                   "third": "x", "fourth": {"pins": True}}}
        want = {"world": {"gone": ["g0000000a", "g0000000b"], "pins": 3, "since": 0},
                "second": {"gone": [], "pins": 0, "since": 0}, "fourth": {"gone": [], "pins": 0, "since": 0}}
        since = json.dumps({"v": 1, "worlds": {"world": {"since": 1700000000}, "second": {"since": -5}, "third": {"since": "x"}}})
        self.assertEqual([e["since"] for e in waypoints.parse_sync(since).values()], [1700000000, 0, 0])
        self.assertEqual(self.a.parse_waypoint_sync(since), waypoints.parse_sync(since))
        for raw in (json.dumps(good), "", None, "not json", "[1]", '{"v":2,"worlds":{}}', "x" * 300000, 7,
                    json.dumps({"v": 1, "worlds": [1]}), "[" * 5000):
            self.assertEqual(self.a.parse_waypoint_sync(raw), waypoints.parse_sync(raw), str(raw)[:30])
        self.assertEqual(waypoints.parse_sync(json.dumps(good)), want)
        many = {"v": 1, "worlds": {"world": {"gone": ["g%08x" % i for i in range(500)], "pins": 0}}}
        self.assertEqual(len(waypoints.parse_sync(json.dumps(many))["world"]["gone"]), waypoints.MAX_GONE)
        self.assertEqual(waypoints.parse_sync(waypoints.sync_wire(want)), want)

    def test_limits(self):
        for raw, want in (("100", 100), (7, 7), ("0", 50), ("-1", 50), ("2001", 50), ("x", 50), (None, 50), ("1.5", 50),
                          ("", 50), ("2000", 2000), (True, 50), (7.9, 50), ([7], 50)):
            self.assertEqual(waypoints.limit(raw, 50, 2000), want, raw)
            self.assertEqual(self.a.wp_limit(raw, 50, 2000), want, raw)
        self.assertEqual(self.a.parse_waypoint_limits('{"per_player":5,"per_world":9}'), (5, 9))
        for bad in (None, "", "x", "[5,9]", '{"per_player":"x","per_world":0}', '{"per_player":99999,"per_world":true}'):
            self.assertEqual(self.a.parse_waypoint_limits(bad), (100, 1000), bad)


# --------------------------------------------------------------------------------------------
# In the game: the agent
# --------------------------------------------------------------------------------------------

HEADS = ["[12:00:00] [Server thread/INFO]: ",                                       # vanilla
         "[24Dec2026 12:00:00.123] [Server thread/INFO] [net.minecraft.server.MinecraftServer/]: "]   # Forge
PLAYERS = [{"name": n, "op": False} for n in ("mossy_fox", "Tindra", "kettle99")]


class Game(unittest.TestCase):
    def setUp(self):
        self.a = a = load_agent()
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        a.RUN_DIR = os.path.join(self.tmp.name, "run")
        self.cmds, self.guest = [], {}
        self.place = {"mossy_fox": ("minecraft:overworld", "-50.5d, 118.0d, -230.3d"),
                      "Tindra": ("minecraft:the_nether", "120.99d, 70.5d, -64.0d"),
                      "kettle99": ("minecraft:the_end", "0.0d, 65.0d, 0.3d")}

        class R:
            def __init__(self, out="", code=0):
                self.returncode, self.stdout, self.stderr = code, out, ""

        def fake_run(args, timeout=120):
            self.cmds.append(args)
            if args[4:7] == ["data", "get", "entity"]:
                where = self.place.get(args[7])
                if not where:
                    return R("No entity was found\n", 0)
                answer = f'"{where[0]}"' if args[8] == "Dimension" else f"[{where[1]}]"
                return R(f"{self.answer_name(args[7])} has the following entity data: {answer}\n")
            return R()
        self.answer_name = lambda name: name
        a.run = fake_run
        a.put_guest = lambda key, value, timeout=10: self.guest.__setitem__(key, json.loads(json.dumps(value))) or True
        self.book = a.WaypointBook(os.path.join(self.tmp.name, "mc-waypoints"))
        self.book.open_world("world")
        self.book.allowed = frozenset(p["name"].lower() for p in PLAYERS)
        self.now = 1000.0

    def say(self, player, text, head=HEADS[0], gap=6):
        """One chat line reaches the book, `gap` seconds after the last; what the player was told."""
        self.now += gap
        self.cmds.clear()
        self.book.handle_line(f"{head}<{player}> {text}", self.now)
        return self.told()

    def told(self):
        out = []
        for c in self.cmds:
            if c[4] == "tellraw":
                self.assertEqual(len(c), 7)
                msg = json.loads(c[6])
                self.assertEqual((set(msg), msg["color"]), ({"text", "color"}, "yellow"))
                self.assertTrue(c[6].isascii() and len(c[6]) < 400)
                out.append((c[5], msg["text"]))
        return out

    def stored(self, world="world"):
        with open(os.path.join(self.tmp.name, "mc-waypoints", world + ".json")) as f:
            return json.load(f)

    def names(self, by=None):
        return [r[1] for r in self.book.rows if by is None or r[2] == by]

    def test_save_marks_where_the_player_stands(self):
        told = self.say("mossy_fox", "!save peaking mountain")
        self.assertEqual(told, [("mossy_fox", '[Map] Saved "peaking mountain" at -51, 118, -231 in the Overworld. 1 of 100.')])
        (row,) = self.book.rows
        self.assertRegex(row[0], r"^g[0-9a-f]{8}$")
        self.assertEqual(row[1:7], ["peaking mountain", "mossy_fox", "overworld", -51, 118, -231])   # the block: floor
        self.assertEqual(self.stored()["list"], [row])
        self.assertEqual((self.guest["waypoints"]["world"], self.guest["waypoints"]["list"]), ("world", [row]))
        self.assertEqual(waypoints.clean_game(self.guest["waypoints"])["list"][0]["name"], "peaking mountain")
        self.assertEqual(self.cmds[0][4:], ["data", "get", "entity", "mossy_fox", "Pos"])
        self.assertEqual(self.cmds[1][4:], ["data", "get", "entity", "mossy_fox", "Dimension"])
        self.assertEqual(self.say("Tindra", "!save blaze farm"),
                         [("Tindra", '[Map] Saved "blaze farm" at 120, 70, -64 in the Nether. 1 of 100.')])
        self.assertEqual(self.say("kettle99", "!save  the   gateway ")[0][1],
                         '[Map] Saved "the gateway" at 0, 65, 0 in the End. 1 of 100.')

    def test_every_log_format_and_the_not_secure_mark(self):
        for i, head in enumerate(HEADS):
            self.assertIn("Saved", self.say("mossy_fox", f"!save a{i}", head)[0][1], head)
            self.assertIn("Saved", self.say("mossy_fox", f"!save b{i}", head + "[Not Secure] ")[0][1], head)
        self.assertEqual(len(self.book.rows), 4)

    def test_a_line_from_any_other_logger_never_speaks_for_a_player(self):
        """A mod that copies text into the server log (a chat bridge, a console echo) writes under its
        own logger name. Only the game's own chat line counts: vanilla's, or Forge's from the server's logger."""
        self.say("mossy_fox", "!save home")
        self.say("Tindra", "!save home")
        t = "[24Dec2026 12:00:00.123] [Server thread/INFO] "
        for line in (t + "[discordbridge/]: <mossy_fox> !unsave home",
                     t + "[com.example.ChatBridge/]: <mossy_fox> !unsave home",
                     t + "[net.minecraft.server.MinecraftServer/CHAT]: <mossy_fox> !unsave home",
                     t + "[net.minecraft.server.MinecraftServer]: <mossy_fox> !unsave home",
                     t + "[net.minecraft.server.MinecraftServerX/]: <mossy_fox> !unsave home",
                     t + "[net.minecraft.server.dedicated.DedicatedServer/]: <mossy_fox> !unsave home",
                     t + "[net.minecraft.network.chat.Component/]: <mossy_fox> !save x",
                     t + "[STDOUT/]: <mossy_fox> !unsave home",
                     t + "[minecraft/MinecraftServer]: <mossy_fox> !waypoints",
                     t + "[net.minecraft.server.MinecraftServer/] [x]: <mossy_fox> !unsave home",
                     t + "[x] [net.minecraft.server.MinecraftServer/]: <mossy_fox> !unsave home",
                     "[12:00:00 INFO]: <mossy_fox> !unsave home",                     # no thread, no logger
                     "[12:00:00] [Server thread/INFO] [Bridge]: <mossy_fox> !unsave home",
                     "[x]] [Server thread/INFO]: <mossy_fox> !unsave home",
                     "[12:00:00] [Server thread/INFO]: [Discord] <mossy_fox> !unsave home",
                     "[12:00:00] [Async Chat Thread - #1/INFO]: <mossy_fox> !unsave home"):
            self.now += 60
            self.cmds.clear()
            self.book.handle_line(line, self.now)
            self.assertEqual((self.cmds, self.names()), ([], ["home", "home"]), line)
        self.assertIsNone(self.a.CHAT_WP_RE.fullmatch(t + "[" + "a" * 4000 + "/]: <mossy_fox> !unsave home"))

    def test_only_players_on_the_allowlist_and_for_unsave_only_one_who_is_online(self):
        self.say("mossy_fox", "!save home")
        for text in ("!save x", "!unsave home", "!waypoints"):
            self.assertEqual(self.say("Stranger_1", text), [])               # not on the page's allowlist
            self.assertEqual(self.cmds, [])
        del self.place["mossy_fox"]                                          # the server doesn't have them online
        self.assertEqual(self.say("mossy_fox", "!unsave home"), [])
        self.assertEqual(self.cmds, [["docker", "exec", "mc", "rcon-cli", "data", "get", "entity", "mossy_fox", "Dimension"]])
        self.place["mossy_fox"] = ("minecraft:overworld", "1.0d, 2.0d, 3.0d")
        self.answer_name = lambda name: "Tindra"                             # an answer about somebody else
        self.assertEqual(self.say("mossy_fox", "!unsave home"), [])
        self.assertEqual(self.names(), ["home"])
        self.answer_name = lambda name: name
        self.assertEqual(self.say("mossy_fox", "!unsave home"), [("mossy_fox", '[Map] Removed "home".')])
        self.sync()                                                          # the allowlist follows the page's settings
        self.assertEqual(self.book.allowed, {"mossy_fox", "tindra", "kettle99"})
        self.book.sync({}, {"worlds": {}}, {"world": "world", "players": [{"name": "Tindra", "op": True}]})
        self.assertEqual(self.say("mossy_fox", "!waypoints"), [])
        self.assertTrue(self.say("Tindra", "!waypoints"))

    def test_only_a_whole_chat_line_by_a_player_counts(self):
        h = HEADS[0]
        for line in (h + "* mossy_fox !save x",                          # /me
                     h + "[mossy_fox] !save x",                          # /say
                     h + "[Server] <mossy_fox> !save x",
                     h + "<Tindra> hello <mossy_fox> !save x",           # typed by somebody else
                     h + "<Tindra> look: " + h + "<mossy_fox> !save x",
                     h + "<mossy_fox>  !save x", h + "<mossy_fox> !SAVE x", h + "<mossy_fox> !saved x",
                     h + "<mossy_fox> !savex", h + "<mossy_fox> say !save x", h + "<[Team] mossy_fox> !save x",
                     h + "<mo> !save x", h + "<mossy fox> !save x", h + "<mossy_fox> !waypoints now",
                     "<mossy_fox> !save x", "[12:00:00] [Server thread/WARN]: <mossy_fox> !save x",
                     "[12:00:00] [Netty IO #1/INFO]: <mossy_fox> !save x", "[12:00:00 INFO]: <mossy_fox> !save x",
                     h + "mossy_fox joined the game", h + "<mossy_fox> !save x\n" + h + "<Tindra> !save y"):
            self.now += 60
            self.cmds.clear()
            self.book.handle_line(line, self.now)
            self.assertEqual((self.cmds, self.book.rows), ([], []), line)

    def test_a_hostile_name_is_refused_and_never_repeated_or_sent_to_the_console(self):
        for bad in HOSTILE_NAMES:
            if "\n" in bad or "\r" in bad:
                continue   # can't be in one log line
            told = self.say("Tindra", "!save " + bad)
            self.assertEqual(told, [("Tindra", "[Map] Not saved. A name is 1 to 24 letters, numbers, spaces, - _ or '.")], bad)
            self.assertEqual(len(self.cmds), 1, bad)                    # no position asked, nothing else run
            self.assertEqual(self.book.rows, [])
        self.assertEqual(self.say("Tindra", "!save")[0][1][:16], "[Map] Not saved.")
        self.assertEqual(self.say("Tindra", "!unsave <b>")[0][1], "[Map] A name is 1 to 24 letters, numbers, spaces, - _ or '.")
        self.assertFalse(os.path.exists(os.path.join(self.tmp.name, "mc-waypoints", "world.json")))

    def test_only_fixed_console_commands_are_ever_run(self):
        for text in ("!save one", "!save two", "!waypoints", "!unsave one", "!unsave nope", "!save " + "x" * 30,
                     "!save it's-ok_1"):
            self.say("mossy_fox", text)
            for c in self.cmds:
                self.assertEqual(c[:4], ["docker", "exec", "mc", "rcon-cli"])
                self.assertRegex(c[5] if c[4] == "tellraw" else c[7], r"^[A-Za-z0-9_]{3,16}$")
                self.assertIn(c[4:7] if c[4] == "data" else c[4:5], (["data", "get", "entity"], ["tellraw"]))
                self.assertIn(len(c), (7, 9))
                if c[4] == "data":
                    self.assertIn(c[8], ("Pos", "Dimension"))
        for bad in ("a b", "@a", "x", "name;stop", ""):
            with self.assertRaises(AssertionError):
                self.a.tell(bad, "hi")
            with self.assertRaises(AssertionError):
                self.a.rcon_ask(bad, "Pos")
        with self.assertRaises(AssertionError):
            self.a.rcon_ask("mossy_fox", "Inventory")

    def test_one_name_once_per_player_whatever_the_case(self):
        self.say("mossy_fox", "!save Cow Pen")
        self.assertEqual(self.say("mossy_fox", "!save cow pen")[0][1],
                         '[Map] Not saved. You already have "cow pen". Remove it first with !unsave.')
        self.assertIn("Saved", self.say("Tindra", "!save cow pen")[0][1])           # another player may
        self.assertEqual(self.names(), ["Cow Pen", "cow pen"])

    def test_unsave_removes_only_your_own(self):
        self.say("mossy_fox", "!save cow pen")
        self.say("Tindra", "!save cow pen")
        self.assertEqual(self.say("kettle99", "!unsave cow pen"), [("kettle99", '[Map] You have no waypoint called "cow pen".')])
        self.assertEqual(self.say("mossy_fox", "!unsave COW PEN"), [("mossy_fox", '[Map] Removed "COW PEN".')])
        self.assertEqual([r[2] for r in self.book.rows], ["Tindra"])
        self.assertEqual([r[2] for r in self.stored()["list"]], ["Tindra"])
        self.assertEqual([r[2] for r in self.guest["waypoints"]["list"]], ["Tindra"])

    def test_waypoints_lists_yours(self):
        self.assertEqual(self.say("mossy_fox", "!waypoints"),
                         [("mossy_fox", "[Map] You have none yet. Save one with !save <name>. 0 on this world.")])
        for n in ("peaking mountain", "cow pen", "old oak"):
            self.say("mossy_fox", "!save " + n)
        self.say("Tindra", "!save skeleton farm")
        self.book.pins = 3   # pins dropped on the page count
        self.assertEqual(self.say("mossy_fox", "!waypoints"),
                         [("mossy_fox", "[Map] Yours: cow pen, old oak, peaking mountain. 7 on this world.")])
        self.assertEqual(len(self.cmds), 1)

    def test_a_long_list_is_cut_short(self):
        self.book.rows = [["g%08x" % i, "a long waypoint name %03d" % i, "mossy_fox", "overworld", i, 64, i, 1700000000]
                          for i in range(100)]
        (who, text), = self.say("mossy_fox", "!waypoints")
        self.assertLess(len(text), self.a.WP_REPLY + 6)
        self.assertRegex(text, r" and 9\d more\. 100 on this world\.$")

    def test_limits(self):
        self.book.per_player, self.book.per_world = 2, 4
        self.say("mossy_fox", "!save a")
        self.say("mossy_fox", "!save b")
        self.assertEqual(self.say("mossy_fox", "!save c")[0][1],
                         "[Map] Not saved. You have 2 waypoints, the most a player can have. Remove one with !unsave.")
        self.say("Tindra", "!save a")
        self.book.pins = 1                                   # one pin on the page: the world is full
        self.assertEqual(self.say("Tindra", "!save b")[0][1],
                         "[Map] Not saved. This world has 4 waypoints, the most it can have.")
        self.assertEqual(len(self.cmds), 1)                  # refused before the console is asked anything
        self.assertEqual(len(self.book.rows), 3)
        self.say("mossy_fox", "!unsave a")
        self.assertIn("Saved", self.say("Tindra", "!save b")[0][1])

    def test_faster_than_one_command_in_five_seconds_is_dropped_without_an_answer(self):
        self.assertTrue(self.say("mossy_fox", "!save a"))
        for text in ("!save b", "!waypoints", "!unsave a", "!save <bad>"):
            self.assertEqual(self.say("mossy_fox", text, gap=1), [])
            self.assertEqual(self.cmds, [])
        self.assertIn("Saved", self.say("Tindra", "!save a", gap=0)[0][1])          # each player has their own
        self.assertEqual(self.say("MOSSY_FOX", "!waypoints", gap=0), [])            # the same player, any case
        self.assertTrue(self.say("mossy_fox", "!waypoints", gap=2))
        self.assertEqual(self.names("mossy_fox"), ["a"])

    def test_places_the_map_does_not_have_and_answers_that_are_not_answers(self):
        self.place["mossy_fox"] = ("twilightforest:twilight_forest", "1.0d, 2.0d, 3.0d")
        self.assertEqual(self.say("mossy_fox", "!save a")[0][1],
                         "[Map] Not saved. Waypoints work in the Overworld, the Nether and the End.")
        self.place["mossy_fox"] = ("mymod:overworld", "1.0d, 2.0d, 3.0d")
        self.assertIn("Waypoints work in", self.say("mossy_fox", "!save a")[0][1])
        nope = "[Map] Not saved. The server didn't say where you are. Try again."
        for where in (None,                                                  # offline: "No entity was found"
                      ("minecraft:overworld", "1.0d, 2.0d"), ("minecraft:overworld", "1.0d, 2.0d, 3.0d, 4.0d"),
                      ("minecraft:overworld", "1.0, 2.0, 3.0"), ("minecraft:overworld", "NaNd, 2.0d, 3.0d"),
                      ("minecraft:overworld", "1.0d, 2.0d, 3.0E99d"), ("minecraft:overworld", "40000000.0d, 2.0d, 3.0d"),
                      ("minecraft:overworld", "1.0d, 9000.0d, 3.0d"), ("minecraft:overworld", '1.0d, 2.0d, 3.0d] "x'),
                      ("Minecraft:Overworld", "1.0d, 2.0d, 3.0d"), ('minecraft:overworld" x "', "1.0d, 2.0d, 3.0d")):
            self.place = {"mossy_fox": where} if where else {}
            self.assertEqual(self.say("mossy_fox", "!save a"), [("mossy_fox", nope)], where)
        self.place = {"mossy_fox": ("minecraft:overworld", "1.0d, 2.0d, 3.0d")}
        self.answer_name = lambda name: "Tindra"                             # an answer about somebody else
        self.assertEqual(self.say("mossy_fox", "!save a"), [("mossy_fox", nope)])
        self.assertEqual(self.book.rows, [])

    def test_negative_and_exact_coordinates(self):
        for raw, want in (("-0.5d, -64.0d, 0.0d", (-1, -64, 0)), ("29999999.9d, 319.99d, -29999999.2d", (29999999, 319, -30000000)),
                          ("1.5E1d, 6.4E1d, -2.5E-4d", (15, 64, -1)), ("7d, 8d, 9d", (7, 8, 9))):
            self.place["mossy_fox"] = ("minecraft:overworld", raw)
            self.assertEqual(self.a.player_place("mossy_fox"), ("overworld",) + want, raw)

    def test_the_file_is_private_and_a_broken_or_hostile_one_is_cleaned(self):
        self.say("mossy_fox", "!save a")
        folder = os.path.join(self.tmp.name, "mc-waypoints")
        self.assertEqual(stat.S_IMODE(os.stat(os.path.join(folder, "world.json")).st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(os.stat(folder).st_mode), 0o700)
        with open(os.path.join(folder, "second.json"), "w") as f:
            json.dump(game_doc(ROW1, ROW1[:1] + ["<b>"] + ROW1[2:], ["g0000000c", "x", "a b"] + ROW1[3:], world="second"), f)
        with open(os.path.join(folder, "third.json"), "w") as f:
            f.write("{not json")
        self.book.open_world("second")
        self.assertEqual(self.book.rows, [ROW1])
        self.book.open_world("third")
        self.assertEqual(self.book.rows, [])
        self.assertIn("Saved", self.say("mossy_fox", "!save b")[0][1])

    def test_each_world_has_its_own_and_a_new_world_starts_empty(self):
        self.say("mossy_fox", "!save a")
        self.book.open_world("second")
        self.assertEqual(self.book.rows, [])
        self.say("mossy_fox", "!save b")
        self.book.publish()
        self.assertEqual((self.guest["waypoints"]["world"], [r[1] for r in self.guest["waypoints"]["list"]]), ("second", ["b"]))
        self.book.open_world("world")
        self.assertEqual(self.names(), ["a"])
        # "world" is deleted and a new world takes its name: what the old one held is not shown again.
        self.book.open_world("world", created=int(time.time()) + 100)
        self.assertEqual(self.book.rows, [])

    def sync(self, attrs=None, world="world", created=0):
        cfg = {"worlds": {world: {"created": created}}}
        self.book.sync(attrs or {}, cfg, {"world": world, "rev": 1, "players": PLAYERS})

    def test_what_the_page_removed_is_dropped_and_pins_count(self):
        for n in ("a", "b", "c"):
            self.say("mossy_fox", "!save " + n)
        ids = [r[0] for r in self.book.rows]
        self.sync({"mc-waypoints": waypoints.sync_wire({"world": {"gone": [ids[1], "g99999999"], "pins": 4},
                                                         "second": {"gone": [ids[0]], "pins": 9}}),
                   "mc-waypoint-limits": '{"per_player": 3, "per_world": 6}'})
        self.assertEqual((self.names(), self.book.pins), (["a", "c"], 4))
        self.assertEqual([r[1] for r in self.stored()["list"]], ["a", "c"])
        self.assertEqual([r[1] for r in self.guest["waypoints"]["list"]], ["a", "c"])
        self.assertEqual((self.book.per_player, self.book.per_world), (3, 6))
        self.assertEqual(self.say("mossy_fox", "!save b")[0][1], "[Map] Not saved. This world has 6 waypoints, the most it can have.")
        self.sync({"mc-waypoints": "garbage"})
        self.assertEqual((self.names(), self.book.pins, self.book.per_player), (["a", "c"], 0, 100))

    def test_an_entry_written_for_an_earlier_world_of_the_same_name_is_ignored(self):
        self.say("mossy_fox", "!save a")
        wid = self.book.rows[0][0]
        old = waypoints.sync_wire({"world": {"gone": [wid], "pins": 900, "since": 0}})
        self.sync({"mc-waypoints": old}, created=0)
        self.assertEqual((self.book.rows, self.book.pins), ([], 900))
        # "world" was deleted and made again; the page hasn't written the key since.
        created = int(time.time()) - 10
        self.sync({"mc-waypoints": old}, created=created)
        self.assertEqual(self.book.pins, 0)
        self.assertIn("Saved", self.say("mossy_fox", "!save a")[0][1])
        self.sync({"mc-waypoints": waypoints.sync_wire({"world": {"gone": [], "pins": 2, "since": created}})}, created=created)
        self.assertEqual((self.names(), self.book.pins), (["a"], 2))

    def test_sync_follows_the_world_and_republishes_every_minute(self):
        self.sync(world="second")
        self.assertEqual(self.guest["waypoints"]["world"], "second")
        self.guest.clear()
        self.sync(world="second")
        self.assertEqual(self.guest, {})                       # nothing changed, published a moment ago
        self.book.published -= 61
        self.sync(world="second")
        self.assertEqual(self.guest["waypoints"]["list"], [])
        self.book.sync({}, {"worlds": {}}, {"world": "../x", "players": PLAYERS})
        self.assertEqual(self.book.world, "second")

    def test_a_failed_save_changes_nothing(self):
        self.say("mossy_fox", "!save a")
        self.a.write_atomic = lambda *a, **k: (_ for _ in ()).throw(OSError("disk full"))
        self.assertEqual(self.say("mossy_fox", "!save b")[0][1], "[Map] Not saved: something went wrong. Try again.")
        self.assertEqual(self.say("mossy_fox", "!unsave a")[0][1], "[Map] Not removed: something went wrong. Try again.")
        self.assertEqual(self.names(), ["a"])

    def test_the_log_watch_passes_lines_on_and_survives_anything(self):
        a = self.a
        watch = a.BackupWatch(os.path.join(self.tmp.name, "latest.log"), os.path.join(self.tmp.name, "chg"))
        watch.handle_line(HEADS[0] + "<mossy_fox> !save a", 50.0)        # no book yet (tests, `render`): ignored
        self.assertEqual(self.book.rows, [])
        a.WAYPOINTS = self.book
        watch.handle_line(HEADS[0] + "<mossy_fox> !save a", 100.0)
        self.assertEqual(self.names(), ["a"])
        self.book.command = lambda *a, **k: 1 / 0
        watch.handle_line(HEADS[0] + "<mossy_fox> !save b", 200.0)      # logged, not raised
        watch.set_ops([{"name": "mossy_fox", "op": True}])
        self.cmds.clear()
        watch.handle_line(HEADS[0] + "<mossy_fox> !backup", 5000.0)      # !backup still works
        self.assertIn(["docker", "exec", "mc", "rcon-cli", "say", a.SAY_BACKUP_OK], self.cmds)

    def test_the_published_list_fits_a_guest_attribute_at_the_highest_limits(self):
        self.book.rows = [["g%08x" % i, "W" * 24, "P" * 16, "the_nether", -29999984, -2048, -29999984, 1798172040]
                          for i in range(self.a.WP_HARD_PER_WORLD)]
        self.assertLess(len(json.dumps(self.book.doc())), self.a.WP_MAX_DOC)


# --------------------------------------------------------------------------------------------
# On the page
# --------------------------------------------------------------------------------------------

def now():
    """The clock the code under test sees (another test file leaves time.time patched)."""
    return int(time.time())


CONFIG = {"v": 1, "rev": 3, "world": "world", "delete": [],
          "worlds": {n: {"seed": "", "mode": "survival", "difficulty": "normal", "level_type": "normal",
                         "hardcore": False, "created": 0} for n in ("world", "second")},
          "players": [{"name": "OwnerName", "op": True}]}


class Cloud:
    """The Compute fake, plus the bucket and the mc/waypoints guest attribute."""

    def __init__(self, main, status="RUNNING", bucket="bkt"):
        self.main, self.bucket = main, bucket
        self.compute = FakeCompute(main, status=status, guest={"at": now(), "rev": 3, "world": "world", "phase": "idle",
                                                               "worlds": [{"name": "world", "mb": 1, "played": 1}]})
        self.compute.inst["metadata"]["items"].append({"key": "mc-config", "value": json.dumps(CONFIG)})
        self.compute.inst["lastStartTimestamp"] = "2020-01-01T00:00:00+00:00"
        self.game = None            # the guest attribute, as the agent wrote it (a dict or raw text)
        self.objects, self.writes, self.fail = {}, [], None

    def __call__(self, method, url, timeout=15, **kw):
        if self.fail and self.fail in url:
            raise self.main.ComputeError("HTTP 503")
        if "storage.googleapis.com" in url:
            if method == "POST":
                assert url == f"https://storage.googleapis.com/upload/storage/v1/b/{self.bucket}/o", url
                assert kw["params"]["uploadType"] == "media" and kw["headers"] == {"Content-Type": "application/json"}
                self.writes.append(kw["params"]["name"])
                self.objects[kw["params"]["name"]] = json.loads(kw["data"])
                return {}
            head = f"https://storage.googleapis.com/storage/v1/b/{self.bucket}/o/"
            assert method == "GET" and url.startswith(head) and kw["params"] == {"alt": "media"}, url
            name = url[len(head):]
            assert "/" not in name
            name = name.replace("%2F", "/")
            if name not in self.objects:
                raise self.main.NotFound(name)
            if isinstance(self.objects[name], str):
                raise ValueError("not JSON")
            return json.loads(json.dumps(self.objects[name]))
        if url.endswith("/getGuestAttributes?variableKey=mclog%2Ftail"):
            raise self.main.NotFound("none")
        if url.endswith("/getGuestAttributes?variableKey=mc%2Fwaypoints"):
            if self.game is None:
                raise self.main.NotFound("none")
            return {"variableValue": self.game if isinstance(self.game, str) else json.dumps(self.game)}
        out = self.compute(method, url, timeout, **kw)
        if "/getGuestAttributes" in url and self.game is not None:
            out["queryValue"]["items"].append({"namespace": "mc", "key": "waypoints", "value":
                                               self.game if isinstance(self.game, str) else json.dumps(self.game)})
        return out

    def meta(self, key="mc-waypoints"):
        items = {i["key"]: i["value"] for i in self.compute.inst["metadata"]["items"]}
        return json.loads(items[key]) if key in items else None


class PageBase(unittest.TestCase):
    env = {"MODERATOR_EMAILS": MOD_EMAIL, "EXPORT_BUCKET": "bkt"}
    WHO = {"friend": None, "stranger": STRANGER, "moderator": MOD_EMAIL, "owner": OWNER_EMAIL}

    def setUp(self):
        self.start()

    def start(self, status="RUNNING", **env):
        env = {**self.env, **env}
        self.main = load_main(**env)
        self.addCleanup(lambda: [os.environ.pop(k, None) for k in env])
        self.main.ping_cached = lambda host, port: None
        self.cloud = Cloud(self.main, status=status)
        self.main._api = self.cloud
        self.wp = self.main.WAYPOINTS

    def call(self, who, method, path, body=None, args=None, key=KEY):
        email = self.WHO[who]
        req = FakeRequest(method, path, key, body, gtoken=id_token(email=email) if email else None, args=args)
        out, code, _ = self.main.page(req)
        return code, json.loads(out)

    def list(self, who="friend", **args):
        self.main._guest_cache[0] = 0    # a new guest attribute read
        self.wp._copy.clear()
        code, out = self.call(who, "GET", "/api/map/waypoints", args=args or None)
        self.assertEqual(code, 200, out)
        return out

    def add(self, who, name="swamp hut", **more):
        return self.call(who, "POST", "/api/map/waypoints/add", {"name": name, "dim": "overworld", "x": -420, "z": 330, **more})

    def remove(self, who, wid, **more):
        return self.call(who, "POST", "/api/map/waypoints/remove", {"id": wid, **more})

    def names(self, out):
        return [w["name"] for w in out["waypoints"]]

    def page_file(self, world="world"):
        return self.cloud.objects.get(f"maps/{world}/waypoints-page.json")


class Reading(PageBase):
    def test_a_friend_sees_the_list_and_can_change_nothing(self):
        self.cloud.game = game_doc(ROW1, ROW2)
        self.cloud.objects["maps/world/waypoints-page.json"] = {"v": 1, "world": "world", "gone": {}, "pins": [
            ["p0000000a", "swamp hut", "moderator", "overworld", -420, None, 330, 1700000150]]}
        out = self.list("friend")
        self.assertEqual(set(out), {"world", "live", "at", "limits", "can", "waypoints", "signin"})
        self.assertEqual((out["world"], out["live"], out["at"]), ("world", True, self.cloud.game["at"]))
        self.assertEqual(out["limits"], {"per_player": 100, "per_world": 1000, "name_max": 24})
        self.assertEqual(out["can"], {"add": False, "remove": False})
        self.assertEqual(out["waypoints"], [
            {"id": "g0000000a", "name": "peaking mountain", "by": "mossy_fox", "via": "game", "role": None,
             "dim": "overworld", "x": -50, "y": 118, "z": -230, "at": 1700000100, "removable": False},
            {"id": "p0000000a", "name": "swamp hut", "by": "a moderator", "via": "page", "role": "moderator",
             "dim": "overworld", "x": -420, "y": None, "z": 330, "at": 1700000150, "removable": False},
            {"id": "g0000000b", "name": "blaze farm", "by": "kettle99", "via": "game", "role": None,
             "dim": "the_nether", "x": 120, "y": 70, "z": -64, "at": 1700000200, "removable": False}])
        self.assertEqual(self.cloud.writes, [])
        self.assertEqual(self.list("stranger")["can"], {"add": False, "remove": False})   # signed in, but nobody here

    def test_the_contract_in_the_module_text_names_every_field(self):
        self.cloud.game = game_doc(ROW1)
        out = self.list("owner")
        for key in list(out) + list(out["waypoints"][0]) + list(out["limits"]) + list(out["can"]):
            if key != "signin":
                self.assertIn(f'"{key}"', waypoints.__doc__, key)

    def test_player_names_follow_the_owners_setting_for_friends(self):
        self.cloud.game = game_doc(ROW1, ROW2)
        self.cloud.objects["maps/world/waypoints-page.json"] = {"v": 1, "world": "world", "gone": {}, "pins": [
            ["p0000000a", "swamp hut", "moderator", "overworld", -420, None, 330, 1700000150]]}
        # who, show_online_names_to_friends -> may they see who saved a waypoint
        for setting, seen in (("true", {"friend": True, "stranger": True, "moderator": True, "owner": True}),
                              ("false", {"friend": False, "stranger": False, "moderator": True, "owner": True})):
            game, objects = self.cloud.game, self.cloud.objects
            self.start(SHOW_ONLINE_NAMES_TO_FRIENDS=setting)
            self.cloud.game, self.cloud.objects = game, objects
            for who, may in seen.items():
                out = self.list(who)
                by = {w["name"]: w["by"] for w in out["waypoints"]}
                self.assertEqual(by, {"peaking mountain": "mossy_fox" if may else None, "swamp hut": "a moderator",
                                      "blaze farm": "kettle99" if may else None}, (setting, who))
                text = json.dumps(out)
                self.assertEqual(("mossy_fox" in text, "kettle99" in text), (may, may), (setting, who))
                self.assertEqual(len(out["waypoints"]), 3)                    # the places themselves are still shown
        self.start(status="TERMINATED", SHOW_ONLINE_NAMES_TO_FRIENDS="false")   # the saved copy is treated the same
        self.cloud.objects["maps/world/waypoints-game.json"] = game_doc(ROW1)
        self.assertEqual([w["by"] for w in self.list("friend")["waypoints"]], [None])
        self.assertEqual([w["by"] for w in self.list("moderator")["waypoints"]], ["mossy_fox"])
        os.environ.pop("SHOW_ONLINE_NAMES_TO_FRIENDS", None)

    def test_staff_are_told_they_may_change_things(self):
        self.cloud.game = game_doc(ROW1)
        for who in ("moderator", "owner"):
            out = self.list(who)
            self.assertEqual((out["can"], out["waypoints"][0]["removable"]), ({"add": True, "remove": True}, True))

    def test_no_key_no_answer(self):
        for key in (None, "wrong"):
            for method, path in (("GET", "/api/map/waypoints"), ("POST", "/api/map/waypoints/add"),
                                 ("POST", "/api/map/waypoints/remove")):
                code, out = self.call("owner", method, path, {"id": "g0000000a"}, key=key)
                self.assertEqual((code, out), (404, {"error": "Not found."}))
        self.assertEqual(self.cloud.compute.calls, [])
        out, code, _ = self.main.page(FakeRequest("POST", "/api/map/waypoints/add", KEY, {"name": "x"},
                                                  gtoken=id_token(email=OWNER_EMAIL),
                                                  headers={"Origin": "https://evil.example"}))
        self.assertEqual(code, 404)                                           # another site's page
        for method, path in (("POST", "/api/map/waypoints"), ("GET", "/api/map/waypoints/add"),
                             ("GET", "/api/map/waypoints/remove"), ("DELETE", "/api/map/waypoints")):
            self.assertEqual(self.call("owner", method, path)[0], 404)

    def test_what_the_vm_says_is_cleaned(self):
        rows = [ROW1] + [["g%08x" % (i + 16), n, "Tindra", "overworld", 1, 2, 3, 1700000300 + i]
                         for i, n in enumerate(HOSTILE_NAMES)]
        rows += [["g000000f0", "ok", "<img src=x>", "overworld", 1, 2, 3, 1700000400],
                 ["g000000f1", "ok", "Tindra", "overworld", "1", 2, 3, 1700000400],
                 ["g000000f2", "fine", "Tindra", "the_end", 1, 2, 3, 1700000500]]
        self.cloud.game = game_doc(*rows)
        self.assertEqual(self.names(self.list()), ["peaking mountain", "fine"])
        for bad in ("not json", "[1,2]", json.dumps(game_doc(ROW1, world="../../x")), "x" * 300000,
                    json.dumps({"v": 1, "world": "world", "at": now(), "list": [ROW1] * 3 + ["x" * 262144]}),
                    "[" * 100000):
            self.cloud.game = bad
            out = self.list()
            self.assertEqual((out["waypoints"], out["live"]), ([], False), bad[:20])

    def test_the_world_limit_caps_what_is_read(self):
        self.start(WAYPOINTS_PER_WORLD="3", WAYPOINTS_PER_PLAYER="2")
        self.cloud.game = game_doc(*[["g%08x" % i, f"n{i}", "Tindra", "overworld", i, 2, 3, 1700000000 + i] for i in range(9)])
        out = self.list()
        self.assertEqual((len(out["waypoints"]), out["limits"]), (3, {"per_player": 2, "per_world": 3, "name_max": 24}))

    def test_a_list_for_another_world_or_from_before_this_boot_is_not_live(self):
        self.cloud.objects["maps/world/waypoints-game.json"] = game_doc(ROW2, at=1700000900)
        self.cloud.game = game_doc(ROW1, world="second")
        out = self.list()
        self.assertEqual((self.names(out), out["live"], out["at"]), (["blaze farm"], False, 1700000900))
        self.cloud.game = game_doc(ROW1, at=now() - 3600)                       # the agent stopped reporting
        self.assertEqual(self.list()["live"], False)
        self.cloud.game = game_doc(ROW1)
        self.cloud.compute.inst["lastStartTimestamp"] = "2099-01-01T00:00:00+00:00"
        self.assertEqual(self.list()["live"], False)

    def test_while_the_vm_is_off_the_saved_copy_is_shown(self):
        self.start(status="TERMINATED")
        self.cloud.game = game_doc(ROW1)                                      # can't be read: the VM is off
        self.assertEqual(self.list()["waypoints"], [])
        self.cloud.objects["maps/world/waypoints-game.json"] = game_doc(ROW1, ROW1[:1] + ["<b>"] + ROW1[2:], at=1700000900)
        out = self.list()
        self.assertEqual((self.names(out), out["live"], out["at"]), (["peaking mountain"], False, 1700000900))
        self.cloud.objects["maps/world/waypoints-game.json"] = game_doc(ROW1, world="second")   # filed under the wrong world
        self.assertEqual(self.list()["waypoints"], [])
        self.cloud.objects["maps/world/waypoints-game.json"] = "<html>"
        self.assertEqual(self.list()["waypoints"], [])

    def test_the_saved_copy_is_read_at_most_every_half_minute(self):
        self.start(status="TERMINATED")
        self.cloud.objects["maps/world/waypoints-game.json"] = game_doc(ROW1)
        seen = []
        real = self.cloud.__call__
        self.main._api = lambda method, url, timeout=15, **kw: seen.append(url) or real(method, url, timeout, **kw)
        for _ in range(5):
            self.assertEqual(self.call("friend", "GET", "/api/map/waypoints")[0], 200)
        self.assertEqual(len([u for u in seen if "waypoints-game" in u]), 1)
        self.assertEqual(len([u for u in seen if "waypoints-page" in u]), 1)

    def test_another_world_is_for_the_owner(self):
        self.cloud.objects["maps/second/waypoints-game.json"] = game_doc(ROW2, world="second")
        out = self.list("owner", world="second")
        self.assertEqual((out["world"], self.names(out), out["live"]), ("second", ["blaze farm"], False))
        for who in ("friend", "stranger", "moderator"):
            code, out = self.call(who, "GET", "/api/map/waypoints", args={"world": "second"})
            self.assertEqual((code, out["error"]), (403, "Only the owner can look at another world's waypoints."))
            self.assertEqual(self.list(who, world="world")["world"], "world")     # naming the current one is fine
        for bad in ("nope", "../x", "World", ""):
            self.assertEqual(self.call("owner", "GET", "/api/map/waypoints", args={"world": bad})[0], 404, bad)
        self.assertEqual(self.add("moderator", world="second")[0], 403)
        self.assertEqual(self.add("owner", world="second")[0], 200)
        self.assertEqual(self.page_file("second")["pins"][0][1], "swamp hut")
        self.assertIsNone(self.page_file("world"))

    def test_a_new_world_with_an_old_name_starts_empty(self):
        self.cloud.game = game_doc(ROW1)
        self.cloud.objects["maps/world/waypoints-page.json"] = {"v": 1, "world": "world", "gone": {}, "pins": [
            ["p0000000a", "swamp hut", "owner", "overworld", 1, None, 2, 1700000150]]}
        self.assertEqual(len(self.list()["waypoints"]), 2)
        cfg = json.loads(json.dumps(CONFIG))
        cfg["worlds"]["world"]["created"] = 1700000500           # deleted and made again after those were saved
        for i in self.cloud.compute.inst["metadata"]["items"]:
            if i["key"] == "mc-config":
                i["value"] = json.dumps(cfg)
        self.assertEqual(self.list()["waypoints"], [])
        self.assertEqual(self.add("owner", "swamp hut")[0], 200)                 # the old pin's name is free
        self.assertEqual([p[0] != "p0000000a" for p in self.page_file()["pins"]], [True])

    def test_without_a_bucket_the_live_list_still_shows_and_nothing_can_be_changed(self):
        self.start(EXPORT_BUCKET="")
        self.cloud.game = game_doc(ROW1)
        out = self.list("owner")
        self.assertEqual((self.names(out), out["can"], out["waypoints"][0]["removable"]),
                         (["peaking mountain"], {"add": False, "remove": False}, False))
        for code, body in (self.add("owner"), self.remove("owner", "g0000000a")):
            self.assertEqual((code, body["error"]), (409, "Waypoints can't be changed on the page: its storage isn't set up."))
        self.assertEqual(self.add("friend")[0], 403)

    def test_a_bucket_that_cannot_be_read_fails_the_request_rather_than_forget_removals(self):
        self.cloud.game = game_doc(ROW1)
        self.cloud.fail = "waypoints-page"
        self.main._guest_cache[0] = 0
        self.assertEqual(self.call("friend", "GET", "/api/map/waypoints")[0], 502)
        self.assertEqual(self.add("owner")[0], 502)
        self.assertEqual(self.cloud.writes, [])


class Changing(PageBase):
    def test_friends_cannot_add_or_remove(self):
        self.cloud.game = game_doc(ROW1)
        self.cloud.objects["maps/world/waypoints-page.json"] = before = {"v": 1, "world": "world", "gone": {}, "pins": [
            ["p0000000a", "swamp hut", "moderator", "overworld", -420, None, 330, 1700000150]]}
        for who in ("friend", "stranger"):
            for code, out in (self.add(who, "mine"), self.remove(who, "p0000000a"), self.remove(who, "g0000000a")):
                self.assertEqual(code, 403)
                self.assertRegex(out["error"], r"^Only the owner or a moderator can ")
        self.assertEqual((self.cloud.writes, self.page_file(), self.cloud.meta()), ([], before, None))
        self.assertEqual(len(self.list()["waypoints"]), 2)

    def test_the_role_is_checked_on_every_request(self):
        self.assertEqual(self.add("moderator", "one")[0], 200)
        self.main.SEED_KEYS = frozenset()                     # no longer a moderator
        self.assertEqual(self.add("moderator", "two")[0], 403)
        self.assertEqual(self.remove("moderator", self.page_file()["pins"][0][0])[0], 403)
        expired = id_token(email=OWNER_EMAIL, exp=now() - 100)
        out, code, _ = self.main.page(FakeRequest("POST", "/api/map/waypoints/add", KEY,
                                                  {"name": "x", "dim": "overworld", "x": 1, "z": 2}, gtoken=expired))
        self.assertEqual(code, 403)                           # the owner's sign-in ran out
        self.assertEqual(len(self.page_file()["pins"]), 1)

    def test_drop_a_pin(self):
        self.cloud.game = game_doc(ROW1)
        code, out = self.add("moderator", "  swamp   hut ", y=None)
        self.assertEqual((code, out["message"]), (200, "Saved."))
        pin = out["waypoint"]
        self.assertRegex(pin["id"], r"^p[0-9a-f]{8}$")
        self.assertEqual({k: pin[k] for k in ("name", "by", "via", "role", "dim", "x", "y", "z", "removable")},
                         {"name": "swamp hut", "by": "a moderator", "via": "page", "role": "moderator", "dim": "overworld",
                          "x": -420, "y": None, "z": 330, "removable": True})
        self.assertLessEqual(abs(pin["at"] - time.time()), 5)
        self.assertEqual(self.names(out), ["peaking mountain", "swamp hut"])
        self.assertEqual(self.page_file(), {"v": 1, "world": "world", "gone": {}, "pins": [
            [pin["id"], "swamp hut", "moderator", "overworld", -420, None, 330, pin["at"]]]})
        self.assertEqual(self.cloud.meta(), {"v": 1, "worlds": {"world": {"gone": [], "pins": 1, "since": 0}}})   # counts toward the world limit
        code, out = self.add("owner", "the gateway", dim="the_end", x=0, z=0, y=65)
        self.assertEqual((out["waypoint"]["by"], out["waypoint"]["role"], out["waypoint"]["y"]), ("the owner", "owner", 65))
        self.assertEqual(self.names(self.list("friend")), ["peaking mountain", "swamp hut", "the gateway"])
        self.assertEqual(self.cloud.meta()["worlds"]["world"]["pins"], 2)

    def test_a_pin_works_while_the_server_is_off(self):
        self.start(status="TERMINATED")
        self.assertEqual(self.add("owner")[0], 200)
        self.assertEqual(self.names(self.list()), ["swamp hut"])

    def test_no_address_is_stored_or_shown(self):
        self.cloud.game = game_doc(ROW1)
        self.add("moderator", "one")
        self.add("owner", "two")
        self.remove("owner", "g0000000a")
        everything = json.dumps([self.cloud.objects, self.cloud.compute.inst["metadata"]["items"][2:],
                                 self.list("friend"), self.list("owner")])
        for secret in (MOD_EMAIL, OWNER_EMAIL, "example.com", "@"):
            self.assertNotIn(secret, everything)

    def test_what_a_pin_must_be(self):
        ok = {"name": "x", "dim": "overworld", "x": 1, "z": 2}
        for name in HOSTILE_NAMES + [None, 7, ["x"], {"a": 1}, True]:
            code, out = self.call("owner", "POST", "/api/map/waypoints/add", {**ok, "name": name})
            self.assertEqual((code, out["error"]), (400, "A name is 1 to 24 letters, numbers, spaces, - _ or '."), repr(name))
        for bad in ({"dim": "minecraft:overworld"}, {"dim": "over"}, {"dim": None}, {"dim": 0}, {"x": 1.5}, {"x": "1"},
                    {"x": True}, {"x": None}, {"z": None}, {"x": 30_000_001}, {"z": -30_000_001}, {"y": 1.5}, {"y": "64"},
                    {"y": 5000}, {"y": -3000}, {"y": False}, {"x": [1]}, {"z": {"a": 1}}, {"x": 1e400}):
            code, out = self.call("owner", "POST", "/api/map/waypoints/add", {**ok, **bad})
            self.assertEqual(code, 400, bad)
        del ok["z"]
        self.assertEqual(self.call("owner", "POST", "/api/map/waypoints/add", ok)[0], 400)
        for raw in (b"[1]", b"not json", b'"x"', b"x" * 5000):
            out, code, _ = self.main.page(FakeRequest("POST", "/api/map/waypoints/add", KEY, raw=raw,
                                                      gtoken=id_token(email=OWNER_EMAIL)))
            self.assertEqual(code, 400)
        self.assertEqual(self.cloud.writes, [])

    def test_one_name_once_per_role(self):
        self.assertEqual(self.add("moderator", "Swamp Hut")[0], 200)
        code, out = self.add("moderator", "swamp hut")
        self.assertEqual((code, out["error"]), (409, "There is already a pin called that."))
        self.assertEqual(self.add("owner", "swamp hut")[0], 200)
        self.assertEqual(len(self.page_file()["pins"]), 2)

    def test_the_world_limit_counts_the_game_and_the_page(self):
        self.start(WAYPOINTS_PER_WORLD="3")
        self.cloud.game = game_doc(ROW1, ROW2)
        self.assertEqual(self.add("owner", "one")[0], 200)
        code, out = self.add("owner", "two")
        self.assertEqual((code, out["error"]), (409, "This world has 3 waypoints. Remove one first."))
        self.assertEqual(self.remove("moderator", "g0000000a")[0], 200)       # one fewer: there is room again
        self.assertEqual(self.add("owner", "two")[0], 200)

    def test_remove_a_pin(self):
        self.add("moderator", "one")
        self.add("owner", "two")
        first, second = [p[0] for p in self.page_file()["pins"]]
        code, out = self.remove("moderator", second)                          # a moderator removes the owner's
        self.assertEqual((code, out["message"], self.names(out)), (200, "Removed.", ["one"]))
        self.assertEqual(self.remove("owner", second)[0], 404)
        self.assertEqual(self.remove("owner", first)[0], 200)
        self.assertEqual((self.page_file()["pins"], self.list()["waypoints"]), ([], []))
        self.assertIsNone(self.cloud.meta().get("worlds", {}).get("world"))

    def test_remove_a_waypoint_saved_in_the_game(self):
        self.cloud.game = game_doc(ROW1, ROW2)
        code, out = self.remove("moderator", "g0000000a")
        self.assertEqual((code, self.names(out)), (200, ["blaze farm"]))
        self.assertEqual(list(self.page_file()["gone"]), ["g0000000a"])
        self.assertEqual(self.cloud.meta(), {"v": 1, "worlds": {"world": {"gone": ["g0000000a"], "pins": 0, "since": 0}}})
        self.assertEqual(self.names(self.list("friend")), ["blaze farm"])     # hidden at once, whatever the VM still says
        self.assertEqual(self.remove("owner", "g0000000a")[0], 404)
        # The agent reads the key the same way and drops it.
        a = load_agent()
        items = {i["key"]: i["value"] for i in self.cloud.compute.inst["metadata"]["items"]}
        self.assertEqual(a.parse_waypoint_sync(items["mc-waypoints"]), {"world": {"gone": ["g0000000a"], "pins": 0, "since": 0}})
        # Once its list no longer has it, the next change here forgets the removal.
        self.cloud.game = game_doc(ROW2, at=time.time() + 60)
        self.list()
        self.assertEqual(self.add("owner", "one")[0], 200)
        self.assertEqual(self.page_file()["gone"], {})
        self.assertEqual(self.cloud.meta(), {"v": 1, "worlds": {"world": {"gone": [], "pins": 1, "since": 0}}})

    def test_a_removal_is_kept_while_the_vm_still_lists_it(self):
        self.cloud.game = game_doc(ROW1, ROW2)
        self.remove("owner", "g0000000a")
        self.cloud.game = game_doc(ROW1, ROW2, at=time.time() + 60)           # the agent hasn't acted yet
        self.list()
        self.add("owner", "one")
        self.assertEqual(list(self.page_file()["gone"]), ["g0000000a"])
        self.assertEqual(self.names(self.list()), ["blaze farm", "one"])

    def test_a_list_dated_in_the_future_is_not_believed(self):
        self.cloud.game = game_doc(ROW1, ROW2)
        self.remove("owner", "g0000000a")
        for at in (time.time() + 3600, 2**39):
            self.cloud.game = game_doc(at=at)             # "everything is gone, and this is newer than any removal"
            out = self.list()
            self.assertEqual((out["live"], [w for w in out["waypoints"] if w["via"] == "game"]), (False, []))
            self.add("owner", f"pin {int(at) % 7}")
            self.assertEqual(list(self.page_file()["gone"]), ["g0000000a"])       # the removal is not forgotten
            self.assertEqual(self.cloud.meta()["worlds"]["world"]["gone"], ["g0000000a"])
        self.assertEqual(waypoints.Page._tidy(self.wp, {"pins": [], "gone": {"g0000000a": 5}},
                                              {"at": 2**39, "list": []})["gone"], {"g0000000a": 5})

    def test_the_agent_is_told_which_world_an_entry_was_written_for(self):
        cfg = json.loads(json.dumps(CONFIG))
        cfg["worlds"]["world"]["created"] = 1700000500
        for i in self.cloud.compute.inst["metadata"]["items"]:
            if i["key"] == "mc-config":
                i["value"] = json.dumps(cfg)
        self.add("owner", "one")
        self.assertEqual(self.cloud.meta()["worlds"]["world"], {"gone": [], "pins": 1, "since": 1700000500})

    def test_a_removal_made_while_the_vm_is_off(self):
        self.start(status="TERMINATED")
        self.cloud.objects["maps/world/waypoints-game.json"] = game_doc(ROW1, ROW2, at=1700000900)
        self.assertEqual(self.remove("moderator", "g0000000b")[0], 200)
        self.assertEqual(self.names(self.list()), ["peaking mountain"])
        self.assertEqual(self.cloud.meta()["worlds"]["world"]["gone"], ["g0000000b"])   # waiting for the next start

    def test_what_cannot_be_removed(self):
        self.cloud.game = game_doc(ROW1)
        for wid in ("g0000000f", "p0000000f"):
            self.assertEqual(self.remove("owner", wid), (404, {"error": "That waypoint is already gone.", "signin": {"state": "ok"}}))
        for wid in (None, 7, "", "g1", "x0000000a", "g0000000a ", "../x", ["g0000000a"], "G0000000A", "g0000000a\n"):
            self.assertEqual(self.remove("owner", wid)[0], 400, repr(wid))
        self.assertEqual(self.cloud.writes, [])

    def test_ten_changes_a_minute_for_each_account(self):
        for i in range(10):
            self.assertEqual(self.add("moderator", f"pin {i}")[0], 200)
        code, out = self.add("moderator", "one more")
        self.assertEqual((code, out["error"]), (429, "That's 10 tries in a minute. Wait a moment."))
        self.assertEqual(self.remove("moderator", self.page_file()["pins"][0][0])[0], 429)
        self.assertEqual(self.add("owner", "one more")[0], 200)                # another account
        key = self.main.email_key(MOD_EMAIL)
        self.wp._changes[key] = [t - 61 for t in self.wp._changes[key]]
        self.assertEqual(self.add("moderator", "one more now")[0], 200)
        self.assertEqual(len(self.page_file()["pins"]), 12)

    def test_the_page_file_is_cleaned_when_read(self):
        self.cloud.objects["maps/world/waypoints-page.json"] = {"v": 1, "world": "world", "pins": [
            ["p0000000a", "ok", "owner", "overworld", 1, None, 2, 1700000000],
            ["p0000000b", "<b>", "owner", "overworld", 1, None, 2, 1700000000],
            ["p0000000c", "ok2", "admin", "overworld", 1, None, 2, 1700000000],
            ["p0000000d", "ok3", "someone@example.com", "overworld", 1, None, 2, 1700000000],
            ["g0000000e", "ok4", "owner", "overworld", 1, None, 2, 1700000000],
            ["p0000000f", "OK", "owner", "overworld", 1, None, 2, 1700000000],
            ["p00000010", "ok5", "owner", "overworld", 1.5, None, 2, 1700000000], "x", None],
            "gone": {"g0000000a": 5, "p0000000a": 5, "x": 5, "g0000000b": "x"}}
        self.assertEqual(self.names(self.list()), ["ok"])
        self.assertEqual(waypoints.clean_page(self.cloud.objects["maps/world/waypoints-page.json"])["gone"], {"g0000000a": 5})
        for junk in ("text", [1], {"v": 2, "pins": [["p0000000a", "ok", "owner", "overworld", 1, None, 2, 5]]}, None):
            self.assertEqual(waypoints.clean_page(junk), {"pins": [], "gone": {}})

    def test_if_the_agent_cannot_be_told_the_change_still_stands(self):
        self.cloud.game = game_doc(ROW1)
        self.cloud.fail = "/setMetadata"
        code, out = self.remove("owner", "g0000000a")
        self.assertEqual((code, out["message"]), (200, "Removed. The game hears about it within a few minutes."))
        self.assertEqual(self.names(self.list()), [])
        self.cloud.fail = None
        self.assertEqual(self.add("owner", "one")[1]["message"], "Saved.")
        self.assertEqual(self.cloud.meta(), {"v": 1, "worlds": {"world": {"gone": ["g0000000a"], "pins": 1, "since": 0}}})

    def writes(self):
        return len([c for c in self.cloud.compute.calls if c[1] == "/setMetadata"])

    def test_a_failed_update_for_the_agent_is_tried_again_when_the_list_is_read(self):
        self.cloud.game = game_doc(ROW1, ROW2)
        self.cloud.fail = "/setMetadata"
        self.remove("moderator", "g0000000a")
        self.assertIsNone(self.cloud.meta())
        self.cloud.fail = None
        self.assertEqual(self.names(self.list("friend")), ["blaze farm"])     # anybody's read brings it up to date
        self.assertEqual(self.cloud.meta(), {"v": 1, "worlds": {"world": {"gone": ["g0000000a"], "pins": 0, "since": 0}}})
        n = self.writes()
        for _ in range(3):
            self.list("friend")
        self.assertEqual(self.writes(), n)                                    # up to date: nothing more is written

    def test_catching_up_is_tried_at_most_once_a_minute(self):
        self.cloud.game = game_doc(ROW1)
        self.cloud.fail = "/setMetadata"
        self.remove("owner", "g0000000a")
        seen = []
        real = self.wp._tell_agent
        self.wp._tell_agent = lambda *a: seen.append(a[0]) or real(*a)
        for _ in range(4):
            self.list()
        self.assertEqual(seen, ["world"])
        self.wp._caught_up["world"] -= 61
        self.cloud.fail = None
        self.list()
        self.assertEqual((seen, self.cloud.meta()["worlds"]["world"]["gone"]), (["world", "world"], ["g0000000a"]))

    def test_past_two_hundred_removals_the_rest_follow_as_the_agent_works_through_them(self):
        self.start(status="TERMINATED")
        rows = [["g%08x" % i, f"n{i}", "Tindra", "overworld", i, 64, i, 1700000000 + i] for i in range(260)]
        self.cloud.objects["maps/world/waypoints-game.json"] = game_doc(*rows, at=1700000900)
        self.cloud.objects["maps/world/waypoints-page.json"] = {"v": 1, "world": "world", "pins": [],
                                                              "gone": {r[0]: 1700001000 + i for i, r in enumerate(rows)}}
        self.assertEqual(self.list()["waypoints"], [])
        first = self.cloud.meta()["worlds"]["world"]["gone"]
        self.assertEqual(first, [r[0] for r in rows[:200]])                   # the oldest 200
        # The server starts; the agent drops those and publishes what it has left.
        self.cloud.compute.inst["status"] = "RUNNING"
        self.cloud.game = game_doc(*rows[200:])
        self.wp._caught_up.clear()
        self.assertEqual(self.list()["waypoints"], [])
        self.assertEqual(self.cloud.meta()["worlds"]["world"]["gone"], [r[0] for r in rows[200:]])

    def test_only_the_pages_own_metadata_key_can_be_written(self):
        self.assertEqual(waypoints.SYNC_KEY, "mc-waypoints")
        with self.assertRaises(AssertionError):
            self.main.set_metadata_key(self.cloud.compute.inst, "startup-script", "x")
        with open(os.path.join(ROOT, "functions", "waypoints.py")) as f:
            src = f.read()
        self.assertNotIn("setMetadata", src.split('"""', 2)[2])              # only through main.set_metadata_key
        self.assertIn("m.set_metadata_key(inst, SYNC_KEY,", src)

    def test_telling_the_agent_keeps_every_other_metadata_item_and_other_worlds(self):
        items = self.cloud.compute.inst["metadata"]["items"]
        items.append({"key": "mc-waypoints", "value": waypoints.sync_wire(
            {"second": {"gone": ["g0000000c"], "pins": 2}, "deleted-world": {"gone": [], "pins": 5}})})
        before = {i["key"]: i["value"] for i in items if i["key"] != "mc-waypoints"}
        self.add("owner", "one")
        after = {i["key"]: i["value"] for i in self.cloud.compute.inst["metadata"]["items"]}
        self.assertEqual({k: v for k, v in after.items() if k != "mc-waypoints"}, before)
        self.assertEqual(self.cloud.meta()["worlds"], {"second": {"gone": ["g0000000c"], "pins": 2, "since": 0},
                                                       "world": {"gone": [], "pins": 1, "since": 0}})
        calls = len([c for c in self.cloud.compute.calls if c[1] == "/setMetadata"])
        self.remove("owner", "p0000000f")                                     # refused: nothing written
        self.assertEqual(len([c for c in self.cloud.compute.calls if c[1] == "/setMetadata"]), calls)

    def test_only_two_object_names_are_ever_touched(self):
        self.cloud.game = game_doc(ROW1)
        seen = []
        real = self.cloud.__call__
        self.main._api = lambda method, url, timeout=15, **kw: seen.append((method, url, kw.get("params"))) or real(method, url, timeout, **kw)
        self.add("owner", "one")
        self.remove("moderator", "g0000000a")
        self.list("friend")
        self.main._api = self.cloud
        self.start(status="TERMINATED")
        real2 = self.cloud.__call__
        self.main._api = lambda method, url, timeout=15, **kw: seen.append((method, url, kw.get("params"))) or real2(method, url, timeout, **kw)
        self.list("friend")
        names = {(m, (p or {}).get("name") or u.rsplit("/o/", 1)[1].replace("%2F", "/"))
                 for m, u, p in seen if "storage.googleapis.com" in u}
        self.assertEqual(names, {("GET", "maps/world/waypoints-page.json"), ("POST", "maps/world/waypoints-page.json"),
                                 ("GET", "maps/world/waypoints-game.json")})


class Status(PageBase):
    def test_the_status_lists_the_two_permissions_for_staff_only(self):
        for who, want in (("friend", False), ("stranger", False), ("moderator", True), ("owner", True)):
            can = self.call(who, "GET", "/api/status")[1]["can"]
            self.assertEqual(("waypoints.add" in can, "waypoints.remove" in can), (want, want), who)
        self.assertEqual(self.main.PERMS["waypoints.add"], ("moderator", "owner"))
        self.assertEqual(self.main.PERMS["waypoints.remove"], ("moderator", "owner"))


# --------------------------------------------------------------------------------------------
# The copy for when the VM is off (the backup function)
# --------------------------------------------------------------------------------------------

class Copy(unittest.TestCase):
    def setUp(self):
        self.main = load_main(DISK="minecraft-world", LOGS_BUCKET="bkt")
        self.cloud = Cloud(self.main)
        self.main._api = self.cloud
        self.start = now() - 3600
        self.inst = {"status": "RUNNING", "lastStartTimestamp": time.strftime("%Y-%m-%dT%H:%M:%S+00:00", time.gmtime(self.start))}
        self.cloud.compute.inst.update(self.inst)

    def save(self):
        return waypoints.save_copy(vars(self.main), self.main._saved_waypoints, self.inst)

    def test_copied_once_per_change_and_cleaned(self):
        self.assertFalse(self.save())                                          # nothing published yet
        self.cloud.game = game_doc(ROW1, ROW1[:1] + ["<b>"] + ROW1[2:], ["g0000000c", "x", "a b"] + ROW1[3:])
        self.assertTrue(self.save())
        self.assertEqual(self.cloud.objects, {"maps/world/waypoints-game.json":
                                              {"v": 1, "world": "world", "at": self.cloud.game["at"], "list": [ROW1]}})
        self.cloud.game = game_doc(ROW1, at=now() + 60)                          # republished, nothing new
        self.assertFalse(self.save())
        self.cloud.game = game_doc(ROW1, ROW2)
        self.assertTrue(self.save())
        self.assertEqual(self.cloud.writes, ["maps/world/waypoints-game.json"] * 2)
        self.assertEqual(len(self.cloud.objects["maps/world/waypoints-game.json"]["list"]), 2)

    def test_not_while_off_not_from_before_this_boot_not_garbage(self):
        self.cloud.game = game_doc(ROW1, at=self.start - 5)
        self.assertFalse(self.save())
        for bad in ("not json", "x" * 300000, json.dumps(game_doc(ROW1, world="../x")), "[1]"):
            self.cloud.game = bad
            self.assertFalse(self.save(), bad[:20])
        self.cloud.game = game_doc(ROW1)
        for status in ("TERMINATED", "STAGING", "PROVISIONING"):
            self.inst["status"] = status
            self.assertFalse(self.save())
        self.assertEqual(self.cloud.writes, [])
        self.inst["status"] = "STOPPING"                                       # the end of a session counts
        self.assertTrue(self.save())

    def test_the_vm_speaks_only_for_the_current_world_and_the_present(self):
        self.cloud.objects["maps/second/waypoints-game.json"] = before = game_doc(ROW2, world="second")
        for world in ("second", "brand-new", "world-2"):                       # the VM can't write another world's copy,
            self.cloud.game = game_doc(ROW1, world=world)                      # or make objects under names of its choosing
            self.assertFalse(self.save(), world)
        self.cloud.game = game_doc(ROW1, at=time.time() + 3600)                # a time from the future
        self.assertFalse(self.save())
        self.cloud.game = game_doc(ROW1, at=2**39)
        self.assertFalse(self.save())
        self.assertEqual((self.cloud.writes, self.cloud.objects), ([], {"maps/second/waypoints-game.json": before}))
        cfg = json.loads(json.dumps(CONFIG))
        cfg["world"] = "second"                                                # after a switch, that world is the current one
        self.inst["metadata"] = {"items": [{"key": "mc-config", "value": json.dumps(cfg)}]}
        self.cloud.game = game_doc(ROW1, world="second")
        self.assertTrue(self.save())
        self.assertEqual(self.cloud.writes, ["maps/second/waypoints-game.json"])

    def test_it_rides_with_the_log_save_and_never_fails_it(self):
        self.cloud.game = game_doc(ROW1)
        out, code, _ = self.main.backup(FakeRequest("POST", "/", body={"action": "savelogs"}))
        self.assertEqual((code, json.loads(out)), (200, {"ok": True, "saved": False}))
        self.assertEqual(self.cloud.writes, ["maps/world/waypoints-game.json"])
        self.cloud.game = game_doc(ROW1, ROW2)
        self.cloud.fail = "/upload/"
        out, code, _ = self.main.backup(FakeRequest("POST", "/", body={"action": "savelogs"}))
        self.assertEqual(code, 200)

    def test_off_without_a_bucket(self):
        main = load_main(DISK="minecraft-world")
        main._api = self.cloud
        self.cloud.game = game_doc(ROW1)
        self.assertFalse(waypoints.save_copy(vars(main), {}, self.inst))
        self.assertEqual(self.cloud.writes, [])


# --------------------------------------------------------------------------------------------
# The whole path: a player saves, the page shows, a moderator removes, the game forgets
# --------------------------------------------------------------------------------------------

class EndToEnd(PageBase):
    def test_round_trip(self):
        a = load_agent()
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        a.RUN_DIR = tmp.name

        class R:
            returncode, stderr = 0, ""

            def __init__(self, out):
                self.stdout = out
        told = []

        def run(args, timeout=120):
            if args[4] == "tellraw":
                told.append(json.loads(args[6])["text"])
                return R("")
            return R(f'{args[7]} has the following entity data: ' + ('"minecraft:overworld"' if args[8] == "Dimension" else "[-50.5d, 118.0d, -230.3d]"))
        a.run = run
        a.put_guest = lambda key, value, timeout=10: setattr(self.cloud, "game", json.loads(json.dumps(value))) or True
        book = a.WaypointBook(os.path.join(tmp.name, "wp"))

        def agent_tick():
            attrs = {i["key"]: i["value"] for i in self.cloud.compute.inst["metadata"]["items"]}
            book.published = 0
            book.sync(attrs, a.load_cfg(attrs), {"world": "world", "rev": 3, "players": PLAYERS})
        agent_tick()
        book.handle_line(HEADS[1] + "[Not Secure] <mossy_fox> !save rude name", 100.0)
        book.handle_line(HEADS[1] + "<Tindra> !save old oak", 100.0)
        out = self.list("friend")
        self.assertEqual((self.names(out), out["live"]), (["rude name", "old oak"], True))
        rude = out["waypoints"][0]["id"]
        self.assertEqual(self.remove("friend", rude)[0], 403)
        self.assertEqual(self.remove("moderator", rude)[0], 200)
        self.assertEqual(self.add("owner", "meeting point")[0], 200)
        agent_tick()                                                       # the agent hears of it through the metadata
        self.assertEqual([r[1] for r in book.rows], ["old oak"])
        self.assertEqual(book.pins, 1)
        book.handle_line(HEADS[1] + "<mossy_fox> !waypoints", 200.0)
        self.assertEqual(told[-1], "[Map] You have none yet. Save one with !save <name>. 2 on this world.")
        book.handle_line(HEADS[1] + "<mossy_fox> !save rude name", 300.0)     # the name is free again, as a new waypoint
        self.assertEqual(sorted(self.names(self.list("friend"))), ["meeting point", "old oak", "rude name"])


# --------------------------------------------------------------------------------------------
# Terraform and the docs say the same
# --------------------------------------------------------------------------------------------

class Wiring(unittest.TestCase):
    def read(self, name):
        with open(os.path.join(ROOT, name)) as f:
            return f.read()

    def docs(self):
        """README.md and everything in docs/, as one text."""
        names = ["README.md"] + [os.path.join("docs", n) for n in sorted(os.listdir(os.path.join(ROOT, "docs"))) if n.endswith(".md")]
        return "\n".join(self.read(n) for n in names)

    def test_limits_are_settings_with_the_same_bounds_everywhere(self):
        tf = self.read("waypoints.tf")
        for name, default, hard in (("waypoints_per_player", waypoints.DEFAULT_PER_PLAYER, waypoints.HARD_PER_PLAYER),
                                    ("waypoints_per_world", waypoints.DEFAULT_PER_WORLD, waypoints.HARD_PER_WORLD)):
            block = tf.split(f'variable "{name}"')[1].split("\nvariable ")[0].split("\nlocals")[0]
            self.assertRegex(block, rf"default\s+= {default}\n")
            self.assertIn(f"var.{name} <= {hard}", block)
            self.assertIn(f"{name.upper()}", self.read("page.tf"))
            self.assertIn(f"# {name}", self.read("terraform.tfvars.example"))
            self.assertIn(f"`{name}`", self.docs())
        self.assertIn("mc-waypoint-limits = local.waypoint_limits", self.read("vm.tf"))
        self.assertIn('metadata["mc-waypoints"]', self.read("vm.tf"))          # an apply never wipes what the page told the agent

    def test_each_identity_gets_one_object_name(self):
        tf = self.read("waypoints.tf")
        members = re.findall(r'resource "google_storage_bucket_iam_member" "(\w+)" \{(.*?)\n\}', tf, re.S)
        self.assertEqual([m[0] for m in members], ["page_waypoints", "page_waypoints_game", "backup_waypoints_game"])
        want = {"page_waypoints": ("waypoint_objects.id", "page.email", "/waypoints-page.json"),
                "page_waypoints_game": ("waypoint_objects_read.id", "page.email", "/waypoints-game.json"),
                "backup_waypoints_game": ("waypoint_objects.id", "backup.email", "/waypoints-game.json")}
        for name, body in members:
            role, member, suffix = want[name]
            self.assertIn(f"google_project_iam_custom_role.{role}", body)
            self.assertIn(f"google_service_account.{member}", body)
            self.assertIn("resource.name.startsWith(", body)
            self.assertIn(f'resource.name.endsWith(\\"{suffix}\\")', body)
        self.assertNotIn("storage.objects.list", tf)
        self.assertNotIn("service_account {", self.read("vm.tf"))               # the VM still has none
        self.assertEqual(waypoints.page_object("w1"), "maps/w1/waypoints-page.json")
        self.assertEqual(waypoints.game_object("w1"), "maps/w1/waypoints-game.json")

    def test_the_docs_cover_it(self):
        docs = self.docs()
        for words in ("!save", "!unsave", "!waypoints", "waypoints-page.json", "waypoints-game.json", "mc-waypoints",
                      "/api/map/waypoints", "show_online_names_to_friends", "`waypoints.add`"):
            self.assertIn(words, docs)
        ops = self.read(os.path.join("docs", "OPERATIONS.md"))
        self.assertIn("## Waypoints", ops)
        self.assertNotIn("aypoint", self.read("README.md").replace("docs/OPERATIONS.md#waypoints", ""))


if __name__ == "__main__":
    unittest.main()
