"""Waypoints: !save / !home / !wp / !unsave / !waypoints in the game (scripts/mc-agent.py), and the
page's routes and its files (functions/waypoints.py, wired up in functions/main.py). Each has an
icon and a display; a world's presets (+home) fill them in.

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
# ROW1 and ROW2 are rows as they were stored before icons (eight long). They are read as:
NEW1, NEW2 = ROW1 + ["pin", "normal", 0, 0], ROW2 + ["pin", "normal", 0, 0]
PIN_LOOKS = {"icon": "pin", "display": "normal"}


def row(wid, name, by="mossy_fox", icon="pin", display="normal", auto=0, edited=0, dim="overworld", at=1700000100):
    """A game row in today's form (twelve long)."""
    return [wid, name, by, dim, 1, 64, 2, at, icon, display, auto, edited]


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
        self.assertEqual(self.a.clean_waypoints(self.DOCS[0]), [NEW1, NEW2])
        for i in (3, 4, 5, 6, 7, 8, 9):
            self.assertEqual(self.a.clean_waypoints(self.DOCS[i]), [], i)
        self.assertEqual(self.a.clean_waypoints(self.DOCS[1]), [NEW1])
        self.assertEqual(self.a.clean_waypoints(self.DOCS[2]), [NEW1])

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
        want = {"world": {"gone": ["g0000000a", "g0000000b"], "pins": 3, "since": 0, "set": []},
                "second": {"gone": [], "pins": 0, "since": 0, "set": []}, "fourth": {"gone": [], "pins": 0, "since": 0, "set": []}}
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

    # ---- icons, displays, presets ----

    def test_icons_displays_and_preset_rules_are_the_same_on_both_sides(self):
        a = self.a
        self.assertEqual(waypoints.ICONS, ("pin", "home", "base", "portal", "farm", "mine", "village", "loot",
                                           "star", "heart", "skull", "tree", "fish", "gem"))
        self.assertEqual(a.WP_ICONS, waypoints.ICONS)
        self.assertEqual((a.WP_DISPLAYS, waypoints.DISPLAYS), (("normal", "prominent"),) * 2)
        self.assertEqual((a.WP_DISPLAY_WORDS, waypoints.DISPLAY_WORDS), ({"big": "prominent", "normal": "normal"},) * 2)
        self.assertEqual(a.WP_WORD_RE.pattern, waypoints.WORD_RE.pattern)
        self.assertEqual((a.WP_MAX_PRESETS, a.WP_OWNED, a.WP_PRESET_NAME_MAX),
                         (waypoints.MAX_PRESETS, waypoints.OWNED, waypoints.PRESET_NAME_MAX))
        self.assertEqual((waypoints.MAX_PRESETS, waypoints.OWNED, waypoints.PRESET_NAME_MAX), (12, "{player}'s ", 20))
        self.assertEqual(a.WP_DEFAULT_PRESETS, waypoints.DEFAULT_PRESETS)
        self.assertEqual(waypoints.DEFAULT_PRESETS[0], ("home", "home", "prominent", "{player}'s home"))
        self.assertEqual([p[0] for p in waypoints.DEFAULT_PRESETS], ["home", "base", "portal", "farm", "mine", "village", "loot"])
        for word, icon, display, name in waypoints.DEFAULT_PRESETS[1:]:
            self.assertEqual((icon, display, name), (word, "normal", word))
        # Every icon and display word is itself an option word, and no icon is a display word.
        for word in waypoints.ICONS + tuple(waypoints.DISPLAY_WORDS):
            self.assertTrue(waypoints.WORD_RE.fullmatch(word), word)
        self.assertEqual(set(waypoints.ICONS) & set(waypoints.DISPLAY_WORDS), set())
        self.assertEqual(set(waypoints.DISPLAY_WORDS.values()), set(waypoints.DISPLAYS))
        self.assertEqual(len(set(waypoints.ICONS)), 14)
        self.assertIn(waypoints.HIDDEN_ICON, waypoints.ICONS)
        self.assertEqual(waypoints.HIDDEN_ICON, "home")
        # The longest name a preset can make ("name 999") is still a name.
        self.assertLessEqual(waypoints.PRESET_NAME_MAX + len(" 999"), waypoints.NAME_MAX)

    def test_what_an_option_word_can_never_contain(self):
        for bad in ("", "Home", "HOME", "a b", "a-b", "a_b", "a'b", "+a", "a+", "a" * 13, "caf\u00e9", "\u0661", "a\n", "a\t", "\x00",
                    "a;b", "<b>", "{a}", '"', "a.b", "a/b", " a", "a "):
            self.assertIsNone(waypoints.WORD_RE.fullmatch(bad), repr(bad))
            self.assertIsNone(self.a.WP_WORD_RE.fullmatch(bad), repr(bad))
        for good in ("a", "home", "a1", "0", "a" * 12, "2fast"):
            self.assertTrue(waypoints.WORD_RE.fullmatch(good) and self.a.WP_WORD_RE.fullmatch(good), good)

    DEFAULTS = [list(p) for p in waypoints.DEFAULT_PRESETS]
    GOOD_PRESETS = [
        ([], []),                                                             # an owner may want none
        (DEFAULTS, DEFAULTS),
        (waypoints.DEFAULT_PRESETS, DEFAULTS),                                # tuples are read too
        ([["cabin", "home", "normal", "{player}'s cabin"]], None),
        ([["home", "skull", "normal", "grave"]], None),                       # a word may mean another icon here
        ([["star", "star", "prominent", "star"]], None),                      # or be an icon's own name
        ([["a1", "gem", "prominent", "x" * 20]], None),
        ([["a" * 12, "gem", "prominent", "{player}'s " + "x" * 20]], None),
        ([["spot", "pin", "normal", "  the   spot "]], [["spot", "pin", "normal", "the spot"]]),   # spaces made one, as in a name
        ([["den", "home", "normal", "{player}'s   big  den"]], [["den", "home", "normal", "{player}'s big den"]]),
        ([["p%d" % i, "pin", "normal", "n%d" % i] for i in range(12)], None),
        ([["0", "fish", "normal", "It's-a_pond 2"]], None),
    ]
    ONE = ["cabin", "home", "normal", "cabin"]
    BAD_PRESETS = [
        None, "x", 7, 7.5, True, {"a": 1}, {"0": ONE}, "abcd", [None], ["cabin"], [7], [{"word": "cabin"}], ["abcd"],
        [["p%d" % i, "pin", "normal", "n%d" % i] for i in range(13)],          # one too many
        [ONE, ONE], [ONE, ["cabin", "pin", "prominent", "other"]],            # a word twice
        [["big"] + ONE[1:]], [["normal"] + ONE[1:]],                          # the two display words
        [["Cabin"] + ONE[1:]], [["CABIN"] + ONE[1:]], [[""] + ONE[1:]], [["a" * 13] + ONE[1:]], [["a b"] + ONE[1:]],
        [["a-b"] + ONE[1:]], [["+cabin"] + ONE[1:]], [["caf\u00e9"] + ONE[1:]], [["a\n"] + ONE[1:]], [["<b>"] + ONE[1:]],
        [[" cabin"] + ONE[1:]], [["a;b"] + ONE[1:]], [["{player}"] + ONE[1:]],
        [ONE[:1] + ["boat"] + ONE[2:]], [ONE[:1] + ["Home"] + ONE[2:]], [ONE[:1] + [""] + ONE[2:]],
        [ONE[:1] + ["home "] + ONE[2:]], [ONE[:1] + ["<img src=x>"] + ONE[2:]], [ONE[:1] + ["prominent"] + ONE[2:]],
        [ONE[:2] + ["big", "cabin"]], [ONE[:2] + ["Prominent", "cabin"]], [ONE[:2] + ["", "cabin"]], [ONE[:2] + ["home", "cabin"]],
        [ONE[:3] + ["<b>"]], [ONE[:3] + ['a"b']], [ONE[:3] + ["{x}"]], [ONE[:3] + ["a+b"]], [ONE[:3] + [""]], [ONE[:3] + [" "]],
        [ONE[:3] + ["x" * 21]], [ONE[:3] + ["{player}'s " + "x" * 21]], [ONE[:3] + ["x" * 5000]],
        [ONE[:3] + ["my {player}'s home"]], [ONE[:3] + ["home of {player}'s "]],   # only at the start
        [ONE[:3] + ["{player}'s"]], [ONE[:3] + ["{player}'s "]], [ONE[:3] + ["{player}'s    "]],
        [ONE[:3] + ["{player}'s {player}'s home"]], [ONE[:3] + ["{Player}'s home"]], [ONE[:3] + ["{player}s home"]],
        [ONE[:3] + ["{player}'shome"]], [ONE[:3] + ["{player} home"]], [ONE[:3] + ["{}'s home"]], [ONE[:3] + ["{0}'s home"]],
        [ONE[:3] + ["a\tb"]], [ONE[:3] + ["a\nb"]], [ONE[:3] + ["a;b"]], [ONE[:3] + ["a/b"]], [ONE[:3] + ["a\\b"]],
        [ONE[:3] + ["&amp;"]], [ONE[:3] + ["caf\u00e9"]], [ONE[:3] + ["\u202eevil"]], [ONE[:3] + ["$(id)"]], [ONE[:3] + ["%s"]],
        [ONE[:3]], [ONE + ["x"]], [[]], [ONE[:3] + [None]], [ONE[:3] + [7]], [[7] + ONE[1:]], [[None] + ONE[1:]],
        [[True] + ONE[1:]], [[["cabin"]] + ONE[1:]], [ONE[:1] + [7] + ONE[2:]], [ONE[:1] + [None] + ONE[2:]],
        [ONE[:2] + [1, "cabin"]], [ONE[:2] + [None, "cabin"]], [ONE[:2] + [True, "cabin"]], [ONE[:2] + [["normal"], "cabin"]],
        [ONE, None], [ONE, "x"], [DEFAULTS], [[ONE]],
    ]

    def test_presets_are_read_the_same_way_and_refused_whole(self):
        for given, want in self.GOOD_PRESETS:
            want = [list(p) for p in given] if want is None else want
            self.assertEqual(waypoints.clean_presets(given), want, given)
            self.assertEqual(self.a.wp_clean_presets(given), want, given)
            self.assertEqual(waypoints.clean_presets(want), want)                # cleaning again changes nothing
        for bad in self.BAD_PRESETS:
            self.assertIsNone(waypoints.clean_presets(bad), repr(bad)[:80])
            self.assertIsNone(self.a.wp_clean_presets(bad), repr(bad)[:80])
        # One bad preset among good ones refuses the list: nothing is repaired or left out.
        for bad in self.BAD_PRESETS:
            if isinstance(bad, list) and len(bad) == 1:
                self.assertIsNone(waypoints.clean_presets(self.DEFAULTS[:3] + bad), repr(bad)[:80])
                self.assertIsNone(self.a.wp_clean_presets(self.DEFAULTS[:3] + bad), repr(bad)[:80])

    def test_a_cleaned_preset_holds_only_safe_text(self):
        for given, want in self.GOOD_PRESETS:
            for word, icon, display, name in waypoints.clean_presets(given):
                self.assertRegex(word, r"\A[a-z0-9]{1,12}\Z")
                self.assertIn(icon, waypoints.ICONS)
                self.assertIn(display, waypoints.DISPLAYS)
                self.assertRegex(name, r"\A(\{player\}'s )?[A-Za-z0-9 _'\-]{1,20}\Z")

    def test_a_worlds_presets_are_its_own_or_the_starting_ones(self):
        own = [["cabin", "home", "normal", "{player}'s cabin"]]
        for settings, want in (({}, self.DEFAULTS), ({"created": 5}, self.DEFAULTS), ({"presets": own}, own),
                               ({"presets": []}, []), ({"presets": None}, self.DEFAULTS), ({"presets": "x"}, self.DEFAULTS),
                               ({"presets": [["big", "home", "normal", "x"]]}, self.DEFAULTS),
                               ({"presets": own + [["boat", "boat", "normal", "boat"]]}, self.DEFAULTS),
                               (None, self.DEFAULTS), ("x", self.DEFAULTS), ([own], self.DEFAULTS), (7, self.DEFAULTS)):
            self.assertEqual(waypoints.presets_of(settings), want, settings)
            self.assertEqual(self.a.wp_presets_of(settings), want, settings)
        got = waypoints.presets_of({})
        got[0][1] = "skull"                                                   # a copy: the starting ones can't be changed through it
        self.assertEqual(waypoints.presets_of({})[0][1], "home")
        self.assertEqual(self.a.wp_presets_of({})[0][1], "home")

    def test_preset_names(self):
        for text, want in (("home", ("home", False)), ("{player}'s home", ("home", True)), ("x" * 20, ("x" * 20, False)),
                           ("{player}'s " + "x" * 20, ("x" * 20, True)), (" a   b ", ("a b", False))):
            self.assertEqual(waypoints.clean_preset_name(text), want, text)
            self.assertEqual(self.a.wp_clean_preset_name(text), want, text)
        for bad in HOSTILE_NAMES + [None, 7, ["home"], True, "x" * 21, "{player}'s ", "{player}'s " + "x" * 21, "a {player}'s b"]:
            self.assertIsNone(waypoints.clean_preset_name(bad), repr(bad))
            self.assertIsNone(self.a.wp_clean_preset_name(bad), repr(bad))

    NEW_DOCS = [
        game_doc(row("g0000000a", "home", icon="home", display="prominent", auto=1),
                 row("g0000000b", "wheat", by="kettle99", icon="farm", edited=1700000500)),
        game_doc(*[row("g%08x" % i, f"n{i}", icon=icon, display=d) for i, (icon, d) in enumerate(
            (i, d) for i in waypoints.ICONS for d in waypoints.DISPLAYS)]),                      # every icon, both displays
        game_doc(*[row("g%08x" % i, f"n{i}", icon=bad) for i, bad in enumerate(
            ("boat", "Home", "", None, 7, True, ["home"], {"a": 1}, "home ", "<b>", "prominent", "big", "x" * 5000))]),
        game_doc(*[row("g%08x" % i, f"n{i}", display=bad) for i, bad in enumerate(
            ("big", "Prominent", "", None, 1, 0, True, False, ["normal"], "home", "<b>", "normal "))]),
        game_doc(*[row("g%08x" % i, f"n{i}", auto=bad) for i, bad in enumerate(
            (2, -1, True, False, "1", None, 1.0, 0.5, [1], 2**40))]),
        game_doc(*[row("g%08x" % i, f"n{i}", edited=bad) for i, bad in enumerate(
            (-1, -1700000000, 2**40 + 1, 2**41, True, False, "5", None, 1.5, [1], {"a": 1}))]),
        game_doc(NEW1[:9], NEW1[:10], NEW1[:11], NEW1 + [0], NEW1 + [0, 0], NEW1[:7], NEW1[:1], []),   # 9, 10, 11, 13... long
        game_doc(ROW1, row("g0000000b", "wheat", icon="farm", auto=1, edited=2**40)),             # old and new rows together
        game_doc(row("g0000000a", "home", auto=1), row("g0000000b", "HOME", auto=0), row("g0000000a", "other")),
    ]

    def test_rows_with_an_icon_are_cleaned_the_same_way(self):
        for i, doc in enumerate(self.NEW_DOCS):
            page, rows = waypoints.clean_game(doc), self.a.clean_waypoints(doc)
            self.assertEqual(waypoints.game_wire(page)["list"], rows, i)
            for r in rows:
                self.assertEqual(len(r), 12)
                self.assertIn(r[8], waypoints.ICONS)
                self.assertIn(r[9], waypoints.DISPLAYS)
                self.assertIn(r[10], (0, 1))
                self.assertTrue(type(r[10]) is int and type(r[11]) is int and 0 <= r[11] <= 2**40)
        clean = self.a.clean_waypoints
        self.assertEqual(clean(self.NEW_DOCS[0]), self.NEW_DOCS[0]["list"])
        self.assertEqual(len(clean(self.NEW_DOCS[1])), 28)
        for i in (2, 3, 4, 5, 6):
            self.assertEqual(clean(self.NEW_DOCS[i]), [], i)
        self.assertEqual(clean(self.NEW_DOCS[7]), [NEW1, row("g0000000b", "wheat", icon="farm", auto=1, edited=2**40)])
        self.assertEqual([r[0] for r in clean(self.NEW_DOCS[8])], ["g0000000a"])
        got = waypoints.clean_game(self.NEW_DOCS[0])["list"][0]
        self.assertEqual({k: got[k] for k in ("icon", "display", "auto", "edited")},
                         {"icon": "home", "display": "prominent", "auto": 1, "edited": 0})

    def test_a_row_stored_before_icons_is_a_pin_shown_normal(self):
        doc = game_doc(ROW1, ROW2)
        self.assertEqual(self.a.clean_waypoints(doc), [ROW1 + ["pin", "normal", 0, 0], ROW2 + ["pin", "normal", 0, 0]])
        page = waypoints.clean_game(doc)
        self.assertEqual([(w["icon"], w["display"], w["auto"], w["edited"]) for w in page["list"]], [("pin", "normal", 0, 0)] * 2)
        self.assertEqual(waypoints.game_wire(page)["list"], [NEW1, NEW2])       # and written back in today's form
        self.assertEqual(waypoints.clean_game(waypoints.game_wire(page)), page)

    def test_changes_from_the_page_are_read_the_same_way(self):
        good = ["g0000000a", "star", "prominent", 1700000500]
        entries = [good, ["g0000000b", "home", "normal", 1],
                   ["g0000000a", "skull", "normal", 1700000900],                # a second change for the same waypoint
                   ["p0000000a", "star", "normal", 5], ["g1", "star", "normal", 5], ["G0000000C", "star", "normal", 5],
                   [7, "star", "normal", 5], [None, "star", "normal", 5], ["g0000000c", "boat", "normal", 5],
                   ["g0000000c", "Home", "normal", 5], ["g0000000c", None, "normal", 5], ["g0000000c", 7, "normal", 5],
                   ["g0000000c", ["home"], "normal", 5], ["g0000000c", "<b>", "normal", 5], ["g0000000c", "star", "big", 5],
                   ["g0000000c", "star", None, 5], ["g0000000c", "star", 1, 5], ["g0000000c", "star", "<b>", 5],
                   ["g0000000c", "star", "normal", 0], ["g0000000c", "star", "normal", -5], ["g0000000c", "star", "normal", True],
                   ["g0000000c", "star", "normal", "5"], ["g0000000c", "star", "normal", 1.5], ["g0000000c", "star", "normal", None],
                   ["g0000000c", "star", "normal", 2**40 + 1], ["g0000000c", "star", "normal"], ["g0000000c", "star", "normal", 5, 6],
                   [], "g0000000c", None, 7, {"id": "g0000000c"}, [["g0000000c", "star", "normal", 5]]]
        raw = json.dumps({"v": 1, "worlds": {"world": {"gone": [], "pins": 0, "since": 7, "set": entries},
                                             "second": {"set": "x"}, "third": {"set": {"g0000000a": good}}, "fourth": {"set": None},
                                             "fifth": {"set": [good, good]}}})
        want = {"world": {"gone": [], "pins": 0, "since": 7, "set": [good, ["g0000000b", "home", "normal", 1]]},
                "second": {"gone": [], "pins": 0, "since": 0, "set": []}, "third": {"gone": [], "pins": 0, "since": 0, "set": []},
                "fourth": {"gone": [], "pins": 0, "since": 0, "set": []}, "fifth": {"gone": [], "pins": 0, "since": 0, "set": [good]}}
        self.assertEqual(waypoints.parse_sync(raw), want)
        self.assertEqual(self.a.parse_waypoint_sync(raw), want)
        many = json.dumps({"v": 1, "worlds": {"world": {"set": [["g%08x" % i, "star", "normal", 5] for i in range(500)]}}})
        self.assertEqual(len(waypoints.parse_sync(many)["world"]["set"]), waypoints.MAX_GONE)
        self.assertEqual(self.a.parse_waypoint_sync(many), waypoints.parse_sync(many))
        # What the page writes is what both read; an entry with no changes carries no "set" at all.
        wire = waypoints.sync_wire(want)
        self.assertEqual(waypoints.parse_sync(wire), want)
        self.assertEqual(self.a.parse_waypoint_sync(wire), want)
        self.assertEqual(wire.count('"set"'), 2)
        self.assertNotIn("set", waypoints.sync_wire({"world": {"gone": [], "pins": 1, "since": 0, "set": []}}))
        for i in range(len(entries)):                                         # each entry alone, the same on both sides
            one = json.dumps({"v": 1, "worlds": {"world": {"set": [entries[i]]}}})
            self.assertEqual(self.a.parse_waypoint_sync(one), waypoints.parse_sync(one), entries[i])

    def test_names_as_they_are_shown(self):
        for name, by, auto, names, want in (("home", "mossy_fox", 1, True, "mossy_fox's home"), ("home", "mossy_fox", 0, True, "home"),
                                            ("home", "mossy_fox", 1, False, "home"), ("home 2", "mossy_fox", 1, True, "mossy_fox's home 2"),
                                            ("pin", "mossy_fox", 1, False, "pin"), ("home", None, 1, True, "home"),
                                            ("home", "", 1, True, "home")):
            self.assertEqual(waypoints.shown_name(name, by, auto, names), want)
        self.assertEqual(self.a.wp_shown(row("g0000000a", "home", auto=1)), "mossy_fox's home")
        self.assertEqual(self.a.wp_shown(row("g0000000a", "home", auto=0)), "home")
        for r in (row("g0000000a", "home", auto=1), row("g0000000a", "x" * 24, by="P" * 16, auto=1), row("g0000000a", "a", auto=0)):
            self.assertEqual(self.a.wp_shown(r), waypoints.shown_name(r[1], r[2], r[10]))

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


class GameBase(unittest.TestCase):
    """The agent's book with a fake console: what a player types, and what they are told."""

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
                self.assertTrue(c[6].isascii() and len(msg["text"]) <= self.a.WP_REPLY + len("[Map] "), c[6])
                self.assertLess(len(c[6]), 600)                              # an RCON command stays short
                out.append((c[5], msg["text"]))
        return out

    def stored(self, world="world"):
        with open(os.path.join(self.tmp.name, "mc-waypoints", world + ".json")) as f:
            return json.load(f)

    def names(self, by=None):
        return [r[1] for r in self.book.rows if by is None or r[2] == by]

    def sync(self, attrs=None, world="world", created=0, **settings):
        cfg = {"worlds": {world: {"created": created, **settings}}}
        self.book.sync(attrs or {}, cfg, {"world": world, "rev": 1, "players": PLAYERS})

    def looks(self):
        """{stored name: [icon, display, auto, edited]}"""
        return {r[1]: r[8:] for r in self.book.rows}

    def one(self, player, text, **kw):
        """The one line `player` is told for `text`, without the "[Map] " in front."""
        (who, line), = self.say(player, text, **kw)
        self.assertEqual((who, line[:6]), (player, "[Map] "))
        return line[6:]


WHERE = "at -51, 118, -231 in the Overworld."        # where mossy_fox stands in these tests
OPTIONS = ("Presets: +home +base +portal +farm +mine +village +loot. "
           "Icons: +pin +star +heart +skull +tree +fish +gem. Display: +big +normal.")
NOT_A_WORD = "An option is + and a word, like +home. " + OPTIONS
# What a player might type after a + that is not a word of small letters and digits.
HOSTILE_OPTIONS = ["+<b>", "++", "+", "+a\tb", "+" + "a" * 13, "+home;stop", "+hom\u00e9", '+"', "+{}", "+a+b", "+$(id)",
                   "+home/..", "+a.b", "+a_b", "+a-b", "+@a", "+\\", "+home,star", "+big!", "+\x1b[31m", "+%s", "+'"]


class Game(GameBase):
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
            for cmd in ("!home", "!home +star", "!wp home +star +big", "!wp", "!save +home"):   # the new commands the same
                self.now += 60
                self.book.handle_line(line.split("!")[0] + cmd, self.now)
                self.assertEqual((self.cmds, self.looks()), ([], {"home": ["pin", "normal", 0, 0]}), (line, cmd))
                self.assertEqual(len(self.book.rows), 2)
        self.assertIsNone(self.a.CHAT_WP_RE.fullmatch(t + "[" + "a" * 4000 + "/]: <mossy_fox> !unsave home"))
        self.assertIsNone(self.a.CHAT_WP_RE.fullmatch(t + "[" + "a" * 4000 + "/]: <mossy_fox> !wp home +star"))

    def test_only_players_on_the_allowlist_and_for_unsave_only_one_who_is_online(self):
        self.say("mossy_fox", "!save home")
        for text in ("!save x", "!unsave home", "!waypoints", "!home", "!home x +big", "!wp", "!wp home +star", "!wp home",
                     "!save +home", "!save x +boat", "!wp +<b>"):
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
                     h + "<mossy_fox> !homes", h + "<mossy_fox> !homex", h + "<mossy_fox> !home\t", h + "<mossy_fox> !home\tx",
                     h + "<mossy_fox> !HOME", h + "<mossy_fox> !Home x", h + "<mossy_fox>  !home", h + "<mossy_fox> ! home",
                     h + "<mossy_fox> !home+big", h + "<mossy_fox> !save+home", h + "<mossy_fox> !home\n",
                     h + "* mossy_fox !home", h + "[mossy_fox] !home", h + "[Server] <mossy_fox> !home",
                     h + "<Tindra> hello <mossy_fox> !home", h + "<[Team] mossy_fox> !home", h + "<mossy_fox> say !home",
                     "<mossy_fox> !home", "[12:00:00] [Server thread/WARN]: <mossy_fox> !home",
                     "[12:00:00] [Netty IO #1/INFO]: <mossy_fox> !home +star", "[12:00:00 INFO]: <mossy_fox> !home",
                     h + "<mossy_fox> !home\n" + h + "<Tindra> !home",
                     "<mossy_fox> !save x", "[12:00:00] [Server thread/WARN]: <mossy_fox> !save x",
                     "[12:00:00] [Netty IO #1/INFO]: <mossy_fox> !save x", "[12:00:00 INFO]: <mossy_fox> !save x",
                     h + "mossy_fox joined the game", h + "<mossy_fox> !save x\n" + h + "<Tindra> !save y"):
            self.now += 60
            self.cmds.clear()
            self.book.handle_line(line, self.now)
            self.assertEqual((self.cmds, self.book.rows), ([], []), line)

    def test_a_hostile_name_is_refused_and_never_repeated_or_sent_to_the_console(self):
        for cmd, no in (("!save ", "Not saved. "), ("!home ", "Not saved. "), ("!wp ", "Not changed. "), ("!unsave ", "")):
            for bad in HOSTILE_NAMES:
                if "\n" in bad or "\r" in bad:
                    continue   # can't be in one log line
                if cmd == "!wp " and "=" in bad:
                    continue      # "!wp a=b" renames a to b (Rename, below)
                if not bad.strip(" "):
                    continue   # no name at all: not hostile, and !save and !home may go without one (below)
                told = self.say("Tindra", cmd + bad)
                self.assertEqual(told, [("Tindra", f"[Map] {no}A name is 1 to 24 letters, numbers, spaces, - _ or '.")], (cmd, bad))
                self.assertEqual(len(self.cmds), 1, bad)                    # no position asked, nothing else run
                self.assertEqual(self.book.rows, [])
        for blank in ("!unsave", "!unsave ", "!unsave    "):
            self.assertEqual(self.say("Tindra", blank), [("Tindra", "[Map] A name is 1 to 24 letters, numbers, spaces, - _ or '.")])
        self.assertEqual(self.say("Tindra", "!unsave <b>")[0][1], "[Map] A name is 1 to 24 letters, numbers, spaces, - _ or '.")
        self.assertFalse(os.path.exists(os.path.join(self.tmp.name, "mc-waypoints", "world.json")))
        # No name is not a bad name: it is the player's pin.
        self.assertEqual(self.say("Tindra", "!save   ")[0][1], '[Map] Saved "Tindra\'s pin" at 120, 70, -64 in the Nether. 1 of 100.')
        self.assertEqual(self.book.rows[0][1:3] + self.book.rows[0][8:], ["pin", "Tindra", "pin", "normal", 1, 0])

    def test_only_fixed_console_commands_are_ever_run(self):
        for text in ["!save one", "!save two", "!waypoints", "!unsave one", "!unsave nope", "!save " + "x" * 30,
                     "!save it's-ok_1", "!save", "!home", "!home Beach house +normal", "!save +star +big", "!wp", "!wp two",
                     "!wp two +gem +big", "!wp nope +gem", "!wp +big", "!save x +boat", "!wp two +boat", "!unsave home",
                     "!unsave mossy_fox's pin", "!waypoints"] + ["!save x " + o for o in HOSTILE_OPTIONS] + [
                     "!wp two " + o for o in HOSTILE_OPTIONS] + ["!home " + o for o in HOSTILE_OPTIONS]:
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
                         '[Map] Not saved. You already have "Cow Pen". Remove it first with !unsave.')
        self.assertIn("Saved", self.say("Tindra", "!save cow pen")[0][1])           # another player may
        self.assertEqual(self.names(), ["Cow Pen", "cow pen"])

    def test_unsave_removes_only_your_own(self):
        self.say("mossy_fox", "!save cow pen")
        self.say("Tindra", "!save cow pen")
        self.assertEqual(self.say("kettle99", "!unsave cow pen"), [("kettle99", '[Map] You have no waypoint called "cow pen".')])
        self.assertEqual(self.say("mossy_fox", "!unsave COW PEN"), [("mossy_fox", '[Map] Removed "cow pen".')])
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
                         [("mossy_fox", "[Map] Yours: cow pen [pin], old oak [pin], peaking mountain [pin]. 7 on this world.")])
        self.assertEqual(len(self.cmds), 1)

    def test_a_long_list_is_cut_short(self):
        self.book.rows = [["g%08x" % i, "a long waypoint name %03d" % i, "mossy_fox", "overworld", i, 64, i, 1700000000,
                           "village", "prominent", 0, 0] for i in range(100)]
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
        for text in ("!save b", "!waypoints", "!unsave a", "!save <bad>", "!home", "!home b", "!wp", "!wp a +star", "!wp a",
                     "!save +boat", "!save b +<b>"):
            self.assertEqual(self.say("mossy_fox", text, gap=0.4), [])                # eleven of them, all inside the five seconds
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
        self.assertEqual(self.book.rows, [NEW1])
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

    def test_the_published_list_fits_a_guest_attribute_at_the_usual_limits(self):
        self.book.rows = [["g%08x" % i, "W" * 24, "P" * 16, "the_nether", -29999984, -2048, -29999984, 1798172040,
                           "village", "prominent", 1, 1798172040] for i in range(self.a.WP_PER_WORLD)]
        self.assertLess(len(json.dumps(self.book.doc())), self.a.WP_MAX_DOC)
        self.guest.clear()
        self.book.publish(force=True)
        self.assertEqual(len(self.guest["waypoints"]["list"]), self.a.WP_PER_WORLD)

    def test_the_published_list_fits_a_guest_attribute_at_the_highest_limits(self):
        self.book.rows = [["g%08x" % i, "W" * 24, "P" * 16, "the_nether", -29999984, -2048, -29999984, 1798172040,
                           "village", "prominent", 1, 1798172040] for i in range(self.a.WP_HARD_PER_WORLD)]
        self.assertLess(len(json.dumps(self.book.doc())), self.a.WP_MAX_DOC)


class Options(GameBase):
    """Icons and displays in chat: every row of the design's command table, and what is refused."""

    def saved(self, name):
        """[icon, display, auto, edited] of the row stored under `name`."""
        return self.looks()[name]

    # ---- !save ----

    def test_save_with_no_name_is_the_players_pin(self):
        self.assertEqual(self.one("mossy_fox", "!save"), f'Saved "mossy_fox\'s pin" {WHERE} 1 of 100.')
        (r,) = self.book.rows
        self.assertEqual(r[1:], ["pin", "mossy_fox", "overworld", -51, 118, -231, r[7], "pin", "normal", 1, 0])
        self.assertEqual(self.stored()["list"], [r])
        self.assertEqual(self.guest["waypoints"]["list"], [r])
        # The page puts the name together the same way, and only for someone who may see the maker.
        page = waypoints.clean_game(self.guest["waypoints"])["list"][0]
        self.assertEqual(waypoints.shown_name(page["name"], page["by"], page["auto"]), "mossy_fox's pin")
        self.assertEqual(waypoints.shown_name(page["name"], page["by"], page["auto"], names=False), "pin")
        self.assertEqual(self.one("mossy_fox", "!save "), f'Saved "mossy_fox\'s pin 2" {WHERE} 2 of 100.')
        self.assertEqual(self.one("Tindra", "!save"), '''Saved "Tindra's pin" at 120, 70, -64 in the Nether. 1 of 100.''')
        self.assertEqual(self.names(), ["pin", "pin 2", "pin"])

    def test_save_with_a_name_is_a_plain_pin(self):
        self.assertEqual(self.one("mossy_fox", "!save Nether hub"), f'Saved "Nether hub" {WHERE} 1 of 100.')
        self.assertEqual(self.saved("Nether hub"), ["pin", "normal", 0, 0])

    def test_save_home_is_the_players_home_shown_big(self):
        self.assertEqual(self.one("mossy_fox", "!save +home"), f'Saved "mossy_fox\'s home" (home, big) {WHERE} 1 of 100.')
        self.assertEqual(self.saved("home"), ["home", "prominent", 1, 0])
        self.assertEqual(self.book.rows[0][1:3], ["home", "mossy_fox"])          # only the plain part is stored

    def test_a_second_home_with_a_name_is_fine(self):
        self.one("mossy_fox", "!save +home")
        self.assertEqual(self.one("mossy_fox", "!save Beach house +home"), f'Saved "Beach house" (home, big) {WHERE} 2 of 100.')
        self.assertEqual(self.looks(), {"home": ["home", "prominent", 1, 0], "Beach house": ["home", "prominent", 0, 0]})

    def test_a_preset_and_a_display(self):
        self.assertEqual(self.one("mossy_fox", "!save Nether hub +portal +big"), f'Saved "Nether hub" (portal, big) {WHERE} 1 of 100.')
        self.assertEqual(self.one("mossy_fox", "!save Guest hut +home +normal"), f'Saved "Guest hut" (home) {WHERE} 2 of 100.')
        self.assertEqual(self.looks(), {"Nether hub": ["portal", "prominent", 0, 0], "Guest hut": ["home", "normal", 0, 0]})

    def test_an_icon_by_its_name(self):
        self.assertEqual(self.one("mossy_fox", "!save Pond +fish"), f'Saved "Pond" (fish) {WHERE} 1 of 100.')
        self.assertEqual(self.saved("Pond"), ["fish", "normal", 0, 0])
        for i, icon in enumerate(self.a.WP_ICONS):
            self.one("Tindra", f"!save n{i} +{icon}")
            self.assertEqual(self.saved(f"n{i}")[0], icon)
            self.assertEqual(self.saved(f"n{i}")[1], "prominent" if icon == "home" else "normal")   # +home is the preset
        self.assertEqual(self.one("kettle99", "!save +star"), '''Saved "kettle99's star" (star) at 0, 65, 0 in the End. 1 of 100.''')
        self.assertEqual(self.one("kettle99", "!save +big"), '''Saved "kettle99's pin" (pin, big) at 0, 65, 0 in the End. 2 of 100.''')
        self.assertEqual(self.one("kettle99", "!save +portal"), '''Saved "portal" (portal) at 0, 65, 0 in the End. 3 of 100.''')
        self.assertEqual([r[8:11] for r in self.book.rows if r[2] == "kettle99"],
                         [["star", "normal", 1], ["pin", "prominent", 1], ["portal", "normal", 0]])

    def test_options_anywhere_in_the_line_in_any_capitals(self):
        for i, text in enumerate(("+portal Nether hub", "Nether +portal hub", "Nether hub +portal", "+PORTAL Nether hub",
                                  "Nether  +Portal   hub", "  +portal  Nether hub ", "Nether hub +pOrTaL +BIG")):
            self.book.rows = []
            told = self.one("mossy_fox", "!save " + text)
            self.assertEqual(self.names(), ["Nether hub"], text)
            self.assertEqual(self.saved("Nether hub")[0], "portal", text)
            self.assertIn('Saved "Nether hub" (portal', told)
        self.book.rows = []
        self.one("mossy_fox", "!save +HOME")
        self.assertEqual(self.looks(), {"home": ["home", "prominent", 1, 0]})

    def test_later_options_win(self):
        for text, want in (("a +portal +star", ["star", "normal"]), ("b +star +portal", ["portal", "normal"]),
                           ("c +big +normal", ["pin", "normal"]), ("d +normal +big", ["pin", "prominent"]),
                           ("e +home +normal", ["home", "normal"]), ("f +normal +home", ["home", "prominent"]),
                           ("g +big +portal", ["portal", "normal"]), ("h +home +star", ["star", "prominent"]),
                           ("i +star +big +gem +normal +skull", ["skull", "normal"]), ("j +fish +fish", ["fish", "normal"])):
            self.one("mossy_fox", "!save " + text)
            self.assertEqual(self.saved(text[0])[:2], want, text)

    def test_an_unknown_option_saves_nothing_and_lists_the_valid_ones(self):
        told = self.one("mossy_fox", "!save Dock +boat")
        self.assertEqual(told, "Not saved. There is no +boat. " + OPTIONS)
        for part in ("Presets:", "Icons:", "Display:", "+boat"):
            self.assertEqual(told.count(part), 1, part)
        for word in [p[0] for p in self.a.WP_DEFAULT_PRESETS] + list(self.a.WP_ICONS) + ["big", "normal"]:
            self.assertEqual(len(re.findall(rf"\+{word}(?![a-z0-9])", told)), 1, word)   # each valid option named once
        self.assertEqual((self.book.rows, len(self.cmds)), ([], 1))             # nothing saved, the position not even asked
        self.assertFalse(os.path.exists(os.path.join(self.tmp.name, "mc-waypoints", "world.json")))
        for text, word in (("!save Dock +home +boat", "boat"), ("!save +boat Dock +home", "boat"), ("!save +prominent", "prominent"),
                           ("!save Dock +homes", "homes"), ("!home +boat", "boat"), ("!home Dock +x +y", "x"),
                           ("!save +0", "0"), ("!save Dock +" + "z" * 12, "z" * 12), ("!save Dock +BOAT", "boat")):
            self.assertEqual(self.one("mossy_fox", text), f"Not saved. There is no +{word}. " + OPTIONS, text)
            self.assertEqual((self.book.rows, len(self.cmds)), ([], 1), text)

    def test_a_hostile_option_saves_nothing_and_is_never_repeated_or_sent_to_the_console(self):
        self.one("mossy_fox", "!save two")
        before = json.dumps(self.book.rows)
        for bad in HOSTILE_OPTIONS:
            for cmd, no in (("!save x ", "Not saved. "), ("!save ", "Not saved. "), ("!home ", "Not saved. "),
                            ("!home x ", "Not saved. "), ("!save x +home ", "Not saved. "), ("!wp two ", "Not changed. "),
                            ("!wp ", "Not changed. "), ("!wp two +big ", "Not changed. ")):
                told = self.say("mossy_fox", cmd + bad)
                # The whole answer is fixed text: nothing the player typed is in it.
                self.assertEqual(told, [("mossy_fox", "[Map] " + no + NOT_A_WORD)], (cmd, bad))
                self.assertEqual(len(self.cmds), 1, (cmd, bad))                # one tellraw; nothing asked of the server
                self.assertEqual(self.cmds[0][:6], ["docker", "exec", "mc", "rcon-cli", "tellraw", "mossy_fox"])
                self.assertEqual(json.dumps(self.book.rows), before, (cmd, bad))
            # !unsave takes no options at all: the name rule answers.
            self.assertEqual(self.say("mossy_fox", "!unsave two " + bad), [("mossy_fox", "[Map] " + self.a.WP_RULES)], bad)
            self.assertEqual((len(self.cmds), json.dumps(self.book.rows)), (1, before), bad)
        self.assertEqual(self.say("mossy_fox", "!unsave two +big"), [("mossy_fox", "[Map] Not removed. !unsave takes only the name: !unsave <name>.")])
        self.assertEqual(self.say("mossy_fox", "!unsave two +<b>"), [("mossy_fox", "[Map] " + self.a.WP_RULES)])     # not an option: the name rule, as before
        self.assertEqual(self.names(), ["two"])

    def test_how_a_line_is_split_into_a_name_and_options(self):
        split = self.a.wp_split
        for arg, want in ((None, ("", [])), ("", ("", [])), ("   ", ("", [])), ("a", ("a", [])), ("a  b", ("a b", [])),
                          ("+home", ("", ["home"])), ("a +home b +BIG", ("a b", ["home", "big"])), ("+a +a", ("", ["a", "a"])),
                          ("a+b", ("a+b", [])), ("a +b+c", None), ("+", None), ("++", None), ("a + b", None), ("+a\tb", None),
                          ("a\t+home", ("a\t+home", [])), ("+" + "a" * 12, ("", ["a" * 12])), ("+" + "a" * 13, None),
                          ("+\u00e9", None), ("+A1", ("", ["a1"])), ("<b> +home", ("<b>", ["home"])),
                          ("+\u0130", None),                                   # a letter whose lower case is not ASCII
                          ("+\u212a", ("", ["k"]))):                          # the Kelvin sign's is: what is kept is the plain k
            self.assertEqual(split(arg), want, repr(arg))
        # What the split calls a name is still checked by the name rule before anything is done with it.
        for arg in ("a+b", "a\t+home", "<b> +home"):
            self.assertIsNone(self.a.wp_clean_name(split(arg)[0]), arg)

    def test_a_plus_inside_a_word_is_refused_by_the_name_rule(self):
        for text in ("a+b", "a+", "a+b +home", "Nether+hub", "a ++", "1+1 +big"):
            told = self.say("mossy_fox", "!save " + text)
            self.assertIn(told[0][1], ("[Map] Not saved. " + self.a.WP_RULES, "[Map] Not saved. " + NOT_A_WORD), text)
            self.assertEqual((self.book.rows, len(self.cmds)), ([], 1), text)
        self.assertEqual(self.one("mossy_fox", "!save a+b"), "Not saved. " + self.a.WP_RULES)
        self.assertEqual(self.one("mossy_fox", "!save a+b +home"), "Not saved. " + self.a.WP_RULES)
        self.assertIsNone(self.a.WP_NAME_RE.fullmatch("a+b"))
        self.assertIsNone(waypoints.NAME_RE.fullmatch("+home"))

    def test_what_the_options_make(self):
        opt, presets = self.a.wp_options, [list(p) for p in self.a.WP_DEFAULT_PRESETS]
        none = {"icon": None, "display": None, "name": None}
        self.assertEqual(opt([], presets), none)
        self.assertEqual(opt(["home"], presets), {"icon": "home", "display": "prominent", "name": "{player}'s home"})
        self.assertEqual(opt(["star"], presets), {"icon": "star", "display": None, "name": "{player}'s star"})
        self.assertEqual(opt(["big"], presets), {"icon": None, "display": "prominent", "name": None})
        self.assertEqual(opt(["normal"], presets), {"icon": None, "display": "normal", "name": None})
        self.assertEqual(opt(["farm", "star"], presets), {"icon": "star", "display": "normal", "name": "{player}'s star"})   # later options win, the name too
        self.assertEqual(opt(["star", "farm"], presets), {"icon": "farm", "display": "normal", "name": "farm"})
        self.assertEqual(opt(["home", "boat", "star"], presets), "boat")       # the first that is no option
        self.assertEqual(opt(["prominent"], presets), "prominent")             # the display's word is +big
        self.assertEqual(opt(["home"], []), {"icon": "home", "display": None, "name": "{player}'s home"})
        self.assertEqual(opt(["cabin"], [["cabin", "home", "normal", "cabin"]]), {"icon": "home", "display": "normal", "name": "cabin"})
        self.assertEqual(opt(["cabin"], []), "cabin")

    # ---- !home ----

    def test_home_is_save_with_the_home_preset(self):
        self.assertEqual(self.one("mossy_fox", "!home"), f'Saved "mossy_fox\'s home" (home, big) {WHERE} 1 of 100.')
        self.assertEqual(self.one("mossy_fox", "!home Beach house"), f'Saved "Beach house" (home, big) {WHERE} 2 of 100.')
        self.assertEqual(self.one("mossy_fox", "!home Hut +normal"), f'Saved "Hut" (home) {WHERE} 3 of 100.')
        self.assertEqual(self.one("mossy_fox", "!home Tower +star"), f'Saved "Tower" (star, big) {WHERE} 4 of 100.')   # typed last: it wins
        self.assertEqual(self.looks(), {"home": ["home", "prominent", 1, 0], "Beach house": ["home", "prominent", 0, 0],
                                        "Hut": ["home", "normal", 0, 0], "Tower": ["star", "prominent", 0, 0]})
        self.assertEqual(self.one("Tindra", "!home "), '''Saved "Tindra's home" (home, big) at 120, 70, -64 in the Nether. 1 of 100.''')

    def test_a_name_made_for_you_that_is_taken_gets_a_number(self):
        self.assertIn('''"mossy_fox's home"''', self.one("mossy_fox", "!home"))
        self.assertEqual(self.one("mossy_fox", "!home"), f'Saved "mossy_fox\'s home 2" (home, big) {WHERE} 2 of 100.')
        self.assertEqual(self.one("mossy_fox", "!save +home"), f'Saved "mossy_fox\'s home 3" (home, big) {WHERE} 3 of 100.')
        self.assertEqual(self.names(), ["home", "home 2", "home 3"])
        self.one("mossy_fox", "!unsave home 2")
        self.assertIn('''"mossy_fox's home 2"''', self.one("mossy_fox", "!home"))   # the first that is free
        self.assertIn('''"Tindra's home"''', self.one("Tindra", "!home"))           # another player starts at their own
        # A name typed by hand counts too, whatever its capitals.
        self.one("kettle99", "!save HOME")
        self.assertEqual(self.one("kettle99", "!home"), '''Saved "kettle99's home 2" (home, big) at 0, 65, 0 in the End. 2 of 100.''')
        self.assertEqual(self.one("kettle99", "!save home"), 'Not saved. You already have "HOME". Remove it first with !unsave.')
        self.assertEqual(self.one("mossy_fox", "!save Home"),
                         '''Not saved. You already have "mossy_fox's home". Remove it first with !unsave.''')
        self.assertEqual(self.one("mossy_fox", "!save +portal"), f'Saved "portal" (portal) {WHERE} 4 of 100.')
        self.assertEqual(self.one("mossy_fox", "!save +portal"), f'Saved "portal 2" (portal) {WHERE} 5 of 100.')

    def test_a_numbered_name_is_always_a_name(self):
        book = self.book
        long = "x" * self.a.WP_PRESET_NAME_MAX
        self.sync(presets=[["spot", "pin", "normal", long]])
        for want in (long, long + " 2", long + " 3"):
            self.assertIn(f'Saved "{want}"', self.one("mossy_fox", "!save +spot"))
        book.rows = [row("g%08x" % i, "home" if i == 0 else f"home {i + 1}") for i in range(1200)]
        book.per_player = book.per_world = 5000
        self.assertEqual(self.one("mossy_fox", "!home"), 'Not saved. You already have "home" many times over. Give this one a name.')
        self.assertEqual(len(book.rows), 1200)
        self.assertIsNone(book.free_name("mossy_fox", "home"))
        self.assertEqual(book.free_name("tindra", "home"), "home")
        self.assertIsNone(book.free_name("tindra", "<b>"))                       # never a name the rule would refuse

    def test_the_limits_count_for_every_way_of_saving(self):
        self.book.per_player = 2
        self.one("mossy_fox", "!home")
        self.one("mossy_fox", "!save +star")
        for text in ("!home", "!save", "!save +big", "!home x", "!save x +gem"):
            self.assertEqual(self.one("mossy_fox", text),
                             "Not saved. You have 2 waypoints, the most a player can have. Remove one with !unsave.")
            self.assertEqual(len(self.cmds), 1)
        self.assertEqual(len(self.book.rows), 2)

    # ---- !wp ----

    def test_wp_alone_lists_the_options(self):
        for text in ("!wp", "!wp ", "!wp    "):
            self.assertEqual(self.one("mossy_fox", text), "Change one of yours with !wp <name> +option, or rename it with !wp <name> = <new name>. " + OPTIONS)
            self.assertEqual(len(self.cmds), 1)                                 # the server is asked nothing

    def test_wp_changes_your_own(self):
        self.one("mossy_fox", "!home Beach house")
        self.one("mossy_fox", "!save Wheat")
        at = [r[7] for r in self.book.rows]
        self.assertEqual(self.one("mossy_fox", "!wp Beach house +normal"), '"Beach house" now has the home icon and is shown normal.')
        self.assertEqual(self.cmds[0][4:], ["data", "get", "entity", "mossy_fox", "Dimension"])
        self.assertEqual(self.one("mossy_fox", "!wp wheat +mine +big"), '"Wheat" now has the mine icon and is shown big.')
        self.assertEqual({k: v[:3] for k, v in self.looks().items()}, {"Beach house": ["home", "normal", 0], "Wheat": ["mine", "prominent", 0]})
        self.assertTrue(all(v[3] >= int(time.time()) - 5 or v[3] > 0 for v in self.looks().values()))   # each change is stamped
        self.assertEqual(self.stored()["list"], self.book.rows)
        self.assertEqual(self.guest["waypoints"]["list"], self.book.rows)
        # Nothing else about the waypoint changes: where it is, when it was made, its id, its name.
        self.assertEqual([r[1:8] for r in self.book.rows], [["Beach house", "mossy_fox", "overworld", -51, 118, -231, at[0]],
                                                            ["Wheat", "mossy_fox", "overworld", -51, 118, -231, at[1]]])
        self.assertEqual(self.one("mossy_fox", "!wp +gem WHEAT"), '"Wheat" now has the gem icon and is shown big.')
        self.assertEqual(self.one("mossy_fox", "!wp wheat +home"), '"Wheat" now has the home icon and is shown big.')   # a preset
        self.assertEqual(self.one("mossy_fox", "!wp wheat +normal +pin"), '"Wheat" now has the pin icon and is shown normal.')
        self.assertEqual(self.names(), ["Beach house", "Wheat"])                 # a preset's name is never given by !wp

    def test_wp_with_a_name_and_no_option_says_what_it_is(self):
        self.one("mossy_fox", "!home")
        self.one("mossy_fox", "!save cow pen")
        before = json.dumps(self.book.rows)
        self.assertEqual(self.one("mossy_fox", "!wp cow pen"),
                         '"cow pen" has the pin icon and is shown normal. Change it with !wp <name> +option, or rename it with !wp <name> = <new name>.')
        self.assertEqual(self.one("mossy_fox", "!wp home"),
                         '''"mossy_fox's home" has the home icon and is shown big. Change it with !wp <name> +option, or rename it with !wp <name> = <new name>.''')
        self.assertEqual(json.dumps(self.book.rows), before)

    def test_wp_with_options_and_no_name_asks_which(self):
        self.one("mossy_fox", "!home")
        for text in ("!wp +big", "!wp +star +normal", "!wp  +home "):
            self.assertEqual(self.one("mossy_fox", text), "Not changed. Say which one: !wp <name> +option.")
            self.assertEqual(len(self.cmds), 1)
        self.assertEqual(self.looks(), {"home": ["home", "prominent", 1, 0]})
        self.assertEqual(self.one("mossy_fox", "!wp home +boat"), "Not changed. There is no +boat. " + OPTIONS)
        self.assertEqual(self.one("mossy_fox", "!wp +boat"), "Not changed. There is no +boat. " + OPTIONS)

    def test_wp_never_touches_somebody_elses(self):
        self.one("mossy_fox", "!save cow pen")
        self.one("mossy_fox", "!home")
        self.one("Tindra", "!save barn")
        before = json.dumps(self.book.rows)
        for text, name in (("!wp cow pen +star", "cow pen"), ("!wp home +normal", "home"), ("!wp mossy_fox's home +normal", "mossy_fox's home"),
                           ("!wp cow pen", "cow pen"), ("!wp nope +big", "nope")):
            self.assertEqual(self.one("Tindra", text), f'You have no waypoint called "{name}".', text)
            self.assertEqual(json.dumps(self.book.rows), before)
        self.assertEqual(self.one("Tindra", "!unsave mossy_fox's home"), '''You have no waypoint called "mossy_fox's home".''')
        self.assertEqual(self.one("mossy_fox", "!wp barn +star"), 'You have no waypoint called "barn".')
        self.assertEqual(json.dumps(self.book.rows), before)

    def test_wp_and_unsave_know_a_waypoint_by_its_shown_name_and_its_stored_name(self):
        self.one("mossy_fox", "!home")
        self.assertEqual(self.one("mossy_fox", "!wp mossy_fox's home +normal"), '''"mossy_fox's home" now has the home icon and is shown normal.''')
        self.assertEqual(self.one("mossy_fox", "!wp home +star"), '''"mossy_fox's home" now has the star icon and is shown normal.''')
        self.assertEqual(self.one("mossy_fox", "!wp MOSSY_FOX'S HOME +big"), '''"mossy_fox's home" now has the star icon and is shown big.''')
        self.assertEqual(self.looks()["home"][:3], ["star", "prominent", 1])      # still made-for-you: the name stays put together
        self.assertEqual(self.one("mossy_fox", "!unsave Mossy_Fox's Home"), '''Removed "mossy_fox's home".''')
        self.assertEqual(self.book.rows, [])
        self.one("mossy_fox", "!home")
        self.assertEqual(self.one("mossy_fox", "!unsave home"), '''Removed "mossy_fox's home".''')
        self.assertEqual(self.book.rows, [])
        # Two that could both be meant: the one stored under exactly that name.
        self.one("mossy_fox", "!home")
        self.one("mossy_fox", "!save mossy_fox's home +gem")
        self.assertEqual(self.one("mossy_fox", "!wp mossy_fox's home +big"), '''"mossy_fox's home" now has the gem icon and is shown big.''')
        self.assertEqual({k: v[:3] for k, v in self.looks().items()}, {"home": ["home", "prominent", 1], "mossy_fox's home": ["gem", "prominent", 0]})
        self.assertEqual(self.looks()["home"][3], 0)                              # the other one was not touched
        self.assertEqual(self.one("mossy_fox", "!unsave mossy_fox's home"), '''Removed "mossy_fox's home".''')
        self.assertEqual(self.looks(), {"home": ["home", "prominent", 1, 0]})
        # Another player's name in front finds nothing of yours.
        self.assertEqual(self.one("mossy_fox", "!unsave Tindra's home"), '''You have no waypoint called "Tindra's home".''')

    def test_wp_needs_the_server_to_say_the_player_is_online(self):
        self.one("mossy_fox", "!save cow pen")
        del self.place["mossy_fox"]                                            # the server doesn't have them online
        for text in ("!wp cow pen +star", "!wp cow pen"):
            self.assertEqual(self.say("mossy_fox", text), [])
            self.assertEqual(self.cmds, [["docker", "exec", "mc", "rcon-cli", "data", "get", "entity", "mossy_fox", "Dimension"]])
        self.place["mossy_fox"] = ("minecraft:overworld", "1.0d, 2.0d, 3.0d")
        self.answer_name = lambda name: "Tindra"                               # an answer about somebody else
        self.assertEqual(self.say("mossy_fox", "!wp cow pen +star"), [])
        self.assertEqual(self.looks(), {"cow pen": ["pin", "normal", 0, 0]})
        self.answer_name = lambda name: name
        self.assertIn("now has the star icon", self.one("mossy_fox", "!wp cow pen +star"))

    def test_a_failed_save_changes_nothing_for_wp(self):
        self.one("mossy_fox", "!save a")
        self.a.write_atomic = lambda *a, **k: (_ for _ in ()).throw(OSError("disk full"))
        self.assertEqual(self.one("mossy_fox", "!wp a +star +big"), "Not changed: something went wrong. Try again.")
        self.assertEqual(self.looks(), {"a": ["pin", "normal", 0, 0]})
        self.assertEqual(self.one("mossy_fox", "!home"), "Not saved: something went wrong. Try again.")
        self.assertEqual(self.names(), ["a"])

    # ---- !waypoints ----

    def test_waypoints_shows_each_with_its_icon(self):
        for text in ("!home", "!save Beach house +home", "!save cow pen", "!save Pond +fish +big", "!save"):
            self.one("mossy_fox", text)
        self.one("Tindra", "!home")
        self.assertEqual(self.one("mossy_fox", "!waypoints"),
                         "Yours: Beach house [home], cow pen [pin], mossy_fox's home [home], mossy_fox's pin [pin], Pond [fish]. "
                         "6 on this world.")
        self.one("mossy_fox", "!wp pond +gem")
        self.assertIn("Pond [gem]", self.one("mossy_fox", "!waypoints"))
        self.assertEqual(self.one("Tindra", "!waypoints"), "Yours: Tindra's home [home]. 6 on this world.")

    # ---- a world's own presets ----

    def test_a_worlds_own_presets_are_used(self):
        own = [["cabin", "home", "normal", "{player}'s cabin"], ["farm", "skull", "prominent", "grinder"]]
        self.sync(presets=own)
        self.assertEqual(self.book.presets, own)
        self.assertEqual(self.one("mossy_fox", "!save +cabin"), f'Saved "mossy_fox\'s cabin" (home) {WHERE} 1 of 100.')
        self.assertEqual(self.one("mossy_fox", "!save +farm"), f'Saved "grinder" (skull, big) {WHERE} 2 of 100.')
        self.assertEqual(self.one("mossy_fox", "!save Lodge +CABIN +big"), f'Saved "Lodge" (home, big) {WHERE} 3 of 100.')
        # +home is no preset here: it falls back to the icon of that name, shown normal.
        self.assertEqual(self.one("mossy_fox", "!save +home"), f'Saved "mossy_fox\'s home" (home) {WHERE} 4 of 100.')
        self.assertEqual(self.one("mossy_fox", "!home"), f'Saved "mossy_fox\'s home 2" (home) {WHERE} 5 of 100.')
        self.assertEqual(self.one("mossy_fox", "!save Keep +base"), f'Saved "Keep" (base) {WHERE} 6 of 100.')
        self.assertEqual(self.looks(), {"cabin": ["home", "normal", 1, 0], "grinder": ["skull", "prominent", 0, 0],
                                        "Lodge": ["home", "prominent", 0, 0], "home": ["home", "normal", 1, 0],
                                        "home 2": ["home", "normal", 1, 0], "Keep": ["base", "normal", 0, 0]})
        want = ("Presets: +cabin +farm. Icons: +pin +home +base +portal +mine +village +loot +star +heart +skull +tree +fish +gem. "
                "Display: +big +normal.")
        self.assertEqual(self.one("mossy_fox", "!wp"), "Change one of yours with !wp <name> +option, or rename it with !wp <name> = <new name>. " + want)
        self.assertEqual(self.one("mossy_fox", "!save x +boat"), "Not saved. There is no +boat. " + want)

    def test_a_preset_the_owner_removed_is_an_icon_or_nothing(self):
        self.sync(presets=[["den", "home", "normal", "den"], ["loot", "gem", "normal", "stash"]])
        self.assertIn('Saved "den" (home)', self.one("mossy_fox", "!save +den"))
        self.assertIn('Saved "stash" (gem)', self.one("mossy_fox", "!save +loot"))
        self.sync(presets=[])                                                    # the owner removed them all
        self.assertEqual(self.book.presets, [])
        only_icons = ("Icons: +pin +home +base +portal +farm +mine +village +loot +star +heart +skull +tree +fish +gem. "
                      "Display: +big +normal.")
        self.assertEqual(self.one("mossy_fox", "!save +den"), "Not saved. There is no +den. " + only_icons)
        self.assertEqual(self.one("mossy_fox", "!save +loot"), f'Saved "mossy_fox\'s loot" (loot) {WHERE} 3 of 100.')   # the icon's name
        # What was saved with a preset keeps its icon and display: a waypoint doesn't remember its preset.
        self.assertEqual((self.looks()["den"], self.looks()["stash"]), (["home", "normal", 0, 0], ["gem", "normal", 0, 0]))
        self.sync()                                                              # none stored: the starting ones
        self.assertEqual(self.book.presets, [list(p) for p in self.a.WP_DEFAULT_PRESETS])
        self.assertIn("(home, big)", self.one("mossy_fox", "!home x"))

    def test_presets_that_are_not_valid_are_not_used(self):
        for bad in ("x", [["big", "home", "normal", "x"]], [["cabin", "boat", "normal", "x"]], [["cabin", "home", "normal", "<b>"]],
                    [["cabin", "home", "normal", "x"]] * 2, [["p%d" % i, "pin", "normal", "n"] for i in range(13)], None, 7):
            self.sync(presets=bad)
            self.assertEqual(self.book.presets, [list(p) for p in self.a.WP_DEFAULT_PRESETS], bad)
        self.assertEqual(self.one("mossy_fox", "!save +cabin"), "Not saved. There is no +cabin. " + OPTIONS)

    def test_an_answer_is_never_cut_short_or_anything_but_ascii(self):
        most = [[chr(ord("a") + i) * 12, "pin", "prominent", "{player}'s " + "x" * 20] for i in range(12)]   # the longest a world can have
        self.assertEqual(self.a.wp_clean_presets(most), most)
        self.sync(presets=most)
        listed = self.a.wp_option_list(most)
        for text in ("!wp", "!save x +" + "z" * 12, "!wp x +" + "z" * 12, "!save x +<", "!home +<", "!wp x +<"):
            told = self.one("mossy_fox", text)
            self.assertTrue(told.endswith(listed), text)                         # whole: the list of options is the end of it
            self.assertLessEqual(len(told), self.a.WP_REPLY)
            self.assertTrue(told.isascii())
        self.assertLessEqual(len("Change one of yours with !wp <name> +option, or rename it with !wp <name> = <new name>. " + listed), self.a.WP_REPLY)
        told = self.one("mossy_fox", "!save +" + "a" * 12)
        self.assertEqual(told, f'Saved "mossy_fox\'s {"x" * 20}" (pin, big) {WHERE} 1 of 100.')
        self.one("mossy_fox", "!save " + "W" * 24 + " +village +big")
        for text in ("!wp " + "W" * 24, "!wp " + "W" * 24 + " +village +big", "!unsave " + "W" * 24, "!unsave " + "w" * 24,
                     "!wp " + "n" * 24 + " +big", "!save " + "W" * 24 + " +" + "a" * 12):
            self.assertLessEqual(len(self.one("mossy_fox", text)), self.a.WP_REPLY, text)

    def test_the_option_list(self):
        lst = self.a.wp_option_list
        self.assertEqual(lst([list(p) for p in self.a.WP_DEFAULT_PRESETS]), OPTIONS)
        self.assertEqual(lst([]), "Icons: " + " ".join("+" + i for i in self.a.WP_ICONS) + ". Display: +big +normal.")
        every = [[i, i, "normal", i] for i in self.a.WP_ICONS[:12]]
        self.assertEqual(lst(every), "Presets: " + " ".join("+" + i for i in self.a.WP_ICONS[:12]) + ". Icons: +fish +gem. Display: +big +normal.")
        self.assertEqual(self.a.wp_looks("pin", "normal"), "")
        self.assertEqual(self.a.wp_looks("pin", "prominent"), " (pin, big)")
        self.assertEqual(self.a.wp_looks("home", "normal"), " (home)")
        self.assertEqual(self.a.wp_looks("home", "prominent"), " (home, big)")


class Migration(GameBase):
    """Lists stored before icons: read as pins shown normal, written back in today's form."""

    def test_a_list_over_the_limit_is_kept_aside_before_it_is_cut(self):
        # A world could hold up to 2000 before; 1500 are read now and the next save writes only those.
        folder = os.path.join(self.tmp.name, "mc-waypoints")
        os.makedirs(folder, exist_ok=True)
        most = self.a.WP_HARD_PER_WORLD
        rows = [["g%08x" % (i + 256), "w%d" % i, "mossy_fox", "overworld", i, 64, 0, 1700000100] for i in range(most + 7)]
        with open(os.path.join(folder, "big.json"), "w") as f:
            json.dump(game_doc(*rows, world="big"), f)
        was = open(os.path.join(folder, "big.json")).read()
        logged = []
        real, self.a.log = self.a.log, logged.append
        self.addCleanup(setattr, self.a, "log", real)
        self.book.open_world("big")
        self.assertEqual(len(self.book.rows), most)
        kept = os.path.join(folder, "big.json.over-limit")
        self.assertEqual(open(kept).read(), was)                                   # the whole list, as it was
        self.assertEqual(os.stat(kept).st_mode & 0o777, 0o600)
        (line,) = [l for l in logged if "more than the most" in l]
        self.assertIn(f"holds {most + 7} waypoints", line)
        self.assertIn(kept, line)
        # It is kept once: a later reading (of the file, cut or not) never writes over it.
        self.book.save()
        self.assertEqual(len(self.stored("big")["list"]), most)
        with open(os.path.join(folder, "big.json"), "w") as f:
            f.write(was.replace("w0", "changed", 1))
        self.book.open_world("other")
        self.book.open_world("big")
        self.assertEqual(open(kept).read(), was)
        # A list within the limit leaves nothing beside it.
        self.assertFalse(os.path.exists(os.path.join(folder, "other.json.over-limit")))

    def test_the_agents_old_file_is_read_and_a_change_writes_it_in_the_new_form(self):
        folder = os.path.join(self.tmp.name, "mc-waypoints")
        os.makedirs(folder, exist_ok=True)
        with open(os.path.join(folder, "old.json"), "w") as f:
            json.dump(game_doc(ROW1, ROW2, world="old"), f)
        self.book.open_world("old")
        self.assertEqual(self.book.rows, [NEW1, NEW2])
        self.book.publish(force=True)
        self.assertEqual(self.guest["waypoints"]["list"], [NEW1, NEW2])           # what the page is sent is already new
        self.assertEqual(self.stored("old")["list"], [ROW1, ROW2])                # the file is not rewritten just for being read
        self.assertIn("now has the star icon", self.one("mossy_fox", "!wp peaking mountain +star"))
        rows = self.stored("old")["list"]
        self.assertEqual([len(r) for r in rows], [12, 12])
        self.assertEqual(rows, [ROW1 + ["star", "normal", 0, rows[0][11]], NEW2])
        self.assertEqual(self.a.clean_waypoints(self.stored("old")), rows)
        self.one("mossy_fox", "!home")
        self.assertEqual([len(r) for r in self.stored("old")["list"]], [12, 12, 12])
        self.assertEqual(self.one("mossy_fox", "!waypoints"), "Yours: mossy_fox's home [home], peaking mountain [star]. 3 on this world.")
        self.assertEqual(self.one("kettle99", "!unsave blaze farm"), 'Removed "blaze farm".')

    def test_an_old_row_can_be_changed_from_the_page_and_removed(self):
        folder = os.path.join(self.tmp.name, "mc-waypoints")
        os.makedirs(folder, exist_ok=True)
        with open(os.path.join(folder, "world.json"), "w") as f:
            json.dump(game_doc(ROW1, ROW2), f)
        self.book.world = None
        self.sync({"mc-waypoints": waypoints.sync_wire({"world": {"gone": [ROW2[0]], "pins": 0, "since": 0,
                                                                  "set": [[ROW1[0], "gem", "prominent", 1700000900]]}})})
        self.assertEqual(self.book.rows, [ROW1 + ["gem", "prominent", 0, 1700000900]])
        self.assertEqual(self.stored()["list"], self.book.rows)


class FromThePage(GameBase):
    """Icon and display changes made on the page, as the agent takes them (WaypointBook.sync)."""

    def setUp(self):
        super().setUp()
        self.one("mossy_fox", "!save a")
        self.one("mossy_fox", "!home")
        self.a_id, self.h_id = [r[0] for r in self.book.rows]

    def key(self, *sets, gone=(), since=0, world="world"):
        return {"mc-waypoints": waypoints.sync_wire({world: {"gone": list(gone), "pins": 0, "since": since, "set": [list(s) for s in sets]}})}

    def test_a_change_is_applied_once_and_stamped(self):
        saves = []
        real = self.book.save
        self.book.save = lambda: saves.append(1) or real()
        self.sync(self.key([self.a_id, "star", "prominent", 5000]))
        self.assertEqual(self.looks(), {"a": ["star", "prominent", 0, 5000], "home": ["home", "prominent", 1, 0]})
        self.assertEqual(self.stored()["list"], self.book.rows)
        self.assertEqual(self.guest["waypoints"]["list"], self.book.rows)
        self.assertEqual(waypoints.clean_game(self.guest["waypoints"])["list"][0]["edited"], 5000)   # the page sees it arrived
        for _ in range(3):
            self.sync(self.key([self.a_id, "star", "prominent", 5000]))
        self.assertEqual(len(saves), 1)                                           # the same change again: nothing to write

    def test_what_the_maker_does_afterwards_is_not_undone_by_the_same_change(self):
        change = self.key([self.a_id, "star", "prominent", 5000])
        self.sync(change)
        self.assertEqual(self.one("mossy_fox", "!wp a +heart +normal"), '"a" now has the heart icon and is shown normal.')
        stamp = self.looks()["a"][3]
        self.assertEqual(self.looks()["a"], ["heart", "normal", 0, stamp])
        self.assertGreater(stamp, 5000)                                          # stamped: the last change wins
        for _ in range(3):
            self.sync(change)                                                    # the page hasn't dropped it yet
        self.assertEqual(self.looks()["a"], ["heart", "normal", 0, stamp])
        self.assertEqual(self.stored()["list"][0][8:], ["heart", "normal", 0, stamp])

    def test_an_older_change_is_ignored_and_a_newer_one_taken(self):
        self.sync(self.key([self.a_id, "star", "prominent", 5000]))
        for when in (4999, 1, 5000):
            self.sync(self.key([self.a_id, "skull", "normal", when]))
            self.assertEqual(self.looks()["a"], ["star", "prominent", 0, 5000], when)
        self.sync(self.key([self.a_id, "skull", "normal", 5001]))
        self.assertEqual(self.looks()["a"], ["skull", "normal", 0, 5001])

    def test_a_change_keeps_the_name_the_maker_and_whether_the_name_was_made_for_them(self):
        before = [r[:8] for r in self.book.rows]
        self.sync(self.key([self.h_id, "gem", "normal", 5000], [self.a_id, "tree", "normal", 6000]))
        self.assertEqual([r[:8] for r in self.book.rows], before)
        self.assertEqual(self.looks(), {"a": ["tree", "normal", 0, 6000], "home": ["gem", "normal", 1, 5000]})
        self.assertEqual(self.one("mossy_fox", "!waypoints"), "Yours: a [tree], mossy_fox's home [gem]. 2 on this world.")

    def test_a_change_for_a_waypoint_that_is_not_there_is_ignored(self):
        before = json.dumps(self.book.rows)
        self.sync(self.key(["g99999999", "star", "prominent", 5000]))
        self.assertEqual(json.dumps(self.book.rows), before)
        # Removed and changed in one go: it is removed.
        self.sync(self.key([self.a_id, "star", "prominent", 5000], gone=[self.a_id]))
        self.assertEqual(self.names(), ["home"])

    def test_a_change_written_for_an_earlier_world_of_the_same_name_is_ignored(self):
        before = json.dumps(self.book.rows)
        self.sync(self.key([self.a_id, "star", "prominent", 5000], since=1234))   # this world's `created` is 0
        self.assertEqual(json.dumps(self.book.rows), before)
        self.sync(self.key([self.a_id, "star", "prominent", 5000], world="second"))   # another world's entry
        self.assertEqual(json.dumps(self.book.rows), before)
        self.sync(self.key([self.a_id, "star", "prominent", 5000], since=0))
        self.assertEqual(self.looks()["a"], ["star", "prominent", 0, 5000])

    def test_a_hostile_change_never_reaches_a_row(self):
        before = json.dumps(self.book.rows)
        for bad in ([self.a_id, "boat", "normal", 5000], [self.a_id, "<b>", "normal", 5000], [self.a_id, "star", "big", 5000],
                    [self.a_id, "star", "normal", "5000"], [self.a_id, "star", "normal", True], [self.a_id, "star", "normal", 0],
                    [self.a_id, "star", "normal", -1], [self.a_id, "star", "normal", 2**41], [self.a_id, "star", "normal"],
                    [self.a_id, "star", "normal", 5000, "<b>"], [self.a_id, "star", "normal", 5000, 7], [self.a_id, "star", "normal", 5000, ""],
                    [self.a_id, "star", "normal", 5000, "b", "c"], [self.a_id, "star", "normal", 5000, "two  spaces"], [self.a_id, None, None, 5000], [self.a_id, ["star"], "normal", 5000],
                    [self.a_id.upper(), "star", "normal", 5000], "x", None, {"id": self.a_id}):
            raw = json.dumps({"v": 1, "worlds": {"world": {"gone": [], "pins": 0, "since": 0, "set": [bad]}}})
            self.sync({"mc-waypoints": raw})
            self.assertEqual(json.dumps(self.book.rows), before, bad)
        for raw in ("not json", "[" * 5000, json.dumps({"v": 1, "worlds": {"world": {"set": "x"}}}), "x" * 300000):
            self.sync({"mc-waypoints": raw})
            self.assertEqual(json.dumps(self.book.rows), before, raw[:20])

    def test_a_change_that_cannot_be_saved_is_tried_again(self):
        real = self.a.write_atomic
        self.a.write_atomic = lambda *a, **k: (_ for _ in ()).throw(OSError("disk full"))
        self.sync(self.key([self.a_id, "star", "prominent", 5000]))
        self.assertEqual(self.looks()["a"], ["pin", "normal", 0, 0])              # not half done: the row is as it was
        self.a.write_atomic = real
        self.sync(self.key([self.a_id, "star", "prominent", 5000]))
        self.assertEqual(self.looks()["a"], ["star", "prominent", 0, 5000])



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



class Rename(GameBase):
    """Custom names: "!save +home <name>" (the preset gives the look, the typed text the name), and
    renaming one of your own with "!wp <name> = <new name>"; a rename from the page, as the agent takes it."""

    def setUp(self):
        super().setUp()
        self.one("mossy_fox", "!home")

    def test_any_preset_takes_a_typed_name_and_bare_keeps_the_default(self):
        self.assertTrue(self.one("mossy_fox", "!save +home Cozy cabin").startswith('Saved "Cozy cabin" (home, big)'))
        self.assertTrue(self.one("mossy_fox", "!save Nether gate +portal").startswith('Saved "Nether gate" (portal)'))
        self.assertTrue(self.one("mossy_fox", "!home Treehouse").startswith('Saved "Treehouse" (home, big)'))
        self.assertTrue(self.one("mossy_fox", "!save +farm").startswith('Saved "farm" (farm)'))
        self.assertEqual(self.looks()["home"], ["home", "prominent", 1, 0])          # bare !home: "mossy_fox's home"
        self.assertEqual(self.looks()["Cozy cabin"], ["home", "prominent", 0, 0])

    def test_rename_your_own(self):
        self.assertEqual(self.one("mossy_fox", "!wp mossy_fox's home = Cozy cabin"), '"mossy_fox\'s home" is now "Cozy cabin".')
        name, (icon, display, auto, stamp) = "Cozy cabin", self.looks()["Cozy cabin"]
        self.assertEqual((icon, display, auto), ("home", "prominent", 0))           # the look stays; the maker's name no longer
        self.assertGreater(stamp, 0)
        self.assertEqual(self.stored()["list"][0][1], name)
        self.assertEqual(self.guest["waypoints"]["list"][0][1], name)
        # By its stored name too, with options, and without spaces around the =.
        self.assertEqual(self.one("mossy_fox", "!wp cozy cabin=Hut +star +normal"), '"Cozy cabin" is now "Hut", with the star icon, shown normal.')
        self.assertEqual(self.looks()["Hut"][:3], ["star", "normal", 0])
        self.assertEqual(self.one("mossy_fox", "!wp Hut = hut"), '"Hut" is now "hut".')     # only its capitals
        self.assertEqual(self.one("mossy_fox", "!wp hut +big = Lodge"), '"hut" is now "Lodge", with the star icon, shown big.')

    def test_a_rename_that_cannot_be(self):
        self.one("mossy_fox", "!save Mine")
        before = json.dumps(self.book.rows)
        rules = "A name is 1 to 24 letters, numbers, spaces, - _ or '."
        for text, want in [("!wp home = Mine", 'Not changed. You already have "Mine".'),
                           ("!wp home = mine", 'Not changed. You already have "Mine".'),
                           ("!wp nope = x", 'You have no waypoint called "nope".'),
                           ("!wp home = <b>", "Not changed. " + rules),
                           ("!wp home = " + "x" * 25, "Not changed. " + rules),
                           ("!wp home = a = b", "Not changed. " + rules),
                           ("!wp home =", "Not changed. Rename one with !wp <name> = <new name>."),
                           ("!wp home = +star", "Not changed. Rename one with !wp <name> = <new name>."),
                           ("!wp home = x +<b>", "Not changed. " + NOT_A_WORD),
                           ("!wp home = x +boat", "Not changed. There is no +boat. " + OPTIONS),
                           ("!wp = x", "Not changed. Say which one: !wp <name> +option.")]:
            self.assertEqual(self.one("mossy_fox", text), want, text)
        self.assertEqual(json.dumps(self.book.rows), before)
        # Only your own: another player's is not found by its name.
        self.assertEqual(self.one("Tindra", "!wp Mine = Mine 2"), 'You have no waypoint called "Mine".')

    def test_a_rename_from_the_page(self):
        (wid,) = [r[0] for r in self.book.rows]
        key = lambda *sets: {"mc-waypoints": waypoints.sync_wire({"world": {"gone": [], "pins": 0, "since": 0, "set": list(sets)}})}
        self.sync(key([wid, "home", "prominent", 5000, "Cozy cabin"]))
        self.assertEqual(self.looks(), {"Cozy cabin": ["home", "prominent", 0, 5000]})
        self.assertEqual(waypoints.clean_game(self.guest["waypoints"])["list"][0]["name"], "Cozy cabin")
        # The player meanwhile saved one by the next name: the name stays, the rest of the change is taken.
        self.one("mossy_fox", "!save Hut")
        self.sync(key([wid, "star", "normal", 6000, "hut"]))
        self.assertEqual(self.looks()["Cozy cabin"], ["star", "normal", 0, 6000])
        self.assertEqual(self.names(), ["Cozy cabin", "Hut"])
        # An icon change with no name keeps the name.
        self.sync(key([wid, "gem", "normal", 7000]))
        self.assertEqual(self.looks()["Cozy cabin"], ["gem", "normal", 0, 7000])

    def test_a_chain_of_renames_from_the_page_lands_whatever_the_row_order(self):
        # Staff renamed "a" to "Mine", then "b" to "a" (the page allows it: "a" was free by then).
        # Taken in the order they were made, not the order of the rows, so neither is lost.
        key = lambda *sets: {"mc-waypoints": waypoints.sync_wire({"world": {"gone": [], "pins": 0, "since": 0, "set": list(sets)}})}
        for first, second in (("b", "a"), ("a", "b")):
            with self.subTest(saved_first=first):
                self.book.rows = []
                self.one("mossy_fox", "!save " + first)
                self.one("mossy_fox", "!save " + second)
                ids = {r[1]: r[0] for r in self.book.rows}
                sets = [[ids["b"], "pin", "normal", 6001, "a"], [ids["a"], "pin", "normal", 6000, "Mine"]]
                for order in (sets, sets[::-1]):
                    self.book.rows = [r[:11] + [0] for r in self.book.rows if r[0] in ids.values()]
                    for r in self.book.rows:
                        r[1] = next(n for n, i in ids.items() if i == r[0])
                    self.sync(key(*order))
                    self.assertEqual({r[0]: r[1] for r in self.book.rows}, {ids["a"]: "Mine", ids["b"]: "a"}, order)
        # In the agent's own helper too, with the rows in either order.
        rows = [row("g0000000b", "b"), row("g0000000a", "a")]
        sets = [["g0000000b", "pin", "normal", 6001, "a"], ["g0000000a", "pin", "normal", 6000, "Mine"]]
        for rs in (rows, rows[::-1]):
            self.assertEqual(sorted(r[1] for r in self.a.wp_apply_changes(rs, sets)), ["Mine", "a"])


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

    def edit(self, who, wid, **more):
        return self.call(who, "POST", "/api/map/waypoints/edit", {"id": wid, **more})

    def looks(self, out):
        return {w["name"]: (w["icon"], w["display"]) for w in out["waypoints"]}

    def set_config(self, change):
        """Change the page's stored settings (mc-config) in place."""
        cfg = json.loads(json.dumps(CONFIG))
        change(cfg)
        for i in self.cloud.compute.inst["metadata"]["items"]:
            if i["key"] == "mc-config":
                i["value"] = json.dumps(cfg)

    def names(self, out):
        return [w["name"] for w in out["waypoints"]]

    def page_file(self, world="world"):
        return self.cloud.objects.get(f"maps/{world}/waypoints-page.json")


class PinNames(PageBase):
    """A pin dropped on the page is shown as its maker's Minecraft name, decided when it is shown:
    OWNER_MINECRAFT_NAME for the owner (every pin of theirs, old ones too), the name linked NOW to
    the moderator who dropped it (the pin keeps a hash of their account, beside the rows), else
    "the owner" / "a moderator" as before. The pin rows stay the 10 fields every earlier reader takes."""

    def link(self, name):
        roles = {"v": 1, "moderators": [], "history": [], "names": {MOD_EMAIL: name} if name else {}}
        items = self.cloud.compute.inst["metadata"]["items"]
        items[:] = [i for i in items if i["key"] != "mc-roles"] + [{"key": "mc-roles", "value": json.dumps(roles)}]
        self.main._roles_cache[1] = None

    def by(self, out):
        return {w["name"]: w["by"] for w in out["waypoints"] if w["via"] == "page"}

    def test_the_owner_is_their_minecraft_name_as_the_allowlist_spells_it(self):
        self.start(OWNER_MINECRAFT_NAME="ownername")
        self.assertEqual(self.list("owner")["pin_as"], "OwnerName")
        code, out = self.add("owner", "the gateway")
        self.assertEqual((code, out["waypoint"]["by"], out["waypoint"]["role"]), (200, "OwnerName", "owner"))
        # Stored as the role only: the name follows the setting, for pins dropped before it was set too.
        self.assertEqual(len(self.page_file()["pins"][0]), 10)
        self.assertNotIn("makers", self.page_file())
        self.assertEqual(self.by(self.list("friend")), {"the gateway": "OwnerName"})

    def test_a_moderator_is_the_name_linked_to_them_now(self):
        self.link("Tindra")
        self.assertEqual(self.list("moderator")["pin_as"], "Tindra")
        code, out = self.add("moderator", "swamp hut")
        self.assertEqual((code, out["waypoint"]["by"]), (200, "Tindra"))
        f = self.page_file()
        self.assertEqual([len(r) for r in f["pins"]], [10])     # every earlier reader takes the row
        self.assertRegex(f["makers"][f["pins"][0][0]], r"^k:[0-9a-f]{16}$")
        self.assertNotIn(MOD_EMAIL, json.dumps(f))               # a hash of the account, never the address
        self.assertNotIn("Tindra", json.dumps(f))                # nor the name: that is looked up when shown
        self.assertEqual(self.by(self.list("friend")), {"swamp hut": "Tindra"})
        # A new name linked: the old pins follow it.
        self.link("Tindra_2")
        self.assertEqual(self.by(self.list("friend")), {"swamp hut": "Tindra_2"})
        # Unlinked: the old words.
        self.link(None)
        self.assertEqual(self.by(self.list("friend")), {"swamp hut": "a moderator"})

    def test_a_former_moderators_pins_say_a_moderator(self):
        self.link("Tindra")
        self.add("moderator", "swamp hut")
        self.main.SEED_KEYS = frozenset()       # taken out of terraform.tfvars: no longer a moderator
        self.main._roles_cache[1] = None
        self.assertEqual(self.by(self.list("owner")), {"swamp hut": "a moderator"})
        self.assertEqual(self.by(self.list("friend")), {"swamp hut": "a moderator"})

    def test_a_name_kept_in_the_row_before_makers_is_checked_against_the_roles_now(self):
        row = ["p0a1b2c3d", "swamp hut", "moderator", "overworld", -420, None, 330, 1798000000, "pin", "normal"]
        self.cloud.objects["maps/world/waypoints-page.json"] = {"v": 1, "world": "world", "gone": {}, "pins": [row + ["tindra"]]}
        self.link("Tindra")
        self.assertEqual(self.by(self.list("friend")), {"swamp hut": "Tindra"})   # still a moderator with that name
        self.link("Somebody")
        self.assertEqual(self.by(self.list("friend")), {"swamp hut": "a moderator"})
        # The next save writes it the new way: a 10-field row, the old name under "makers".
        self.link("Tindra")
        self.assertEqual(self.add("owner", "the gateway")[0], 200)
        f = self.page_file()
        self.assertEqual([len(r) for r in f["pins"]], [10, 10])
        self.assertEqual(f["makers"], {"p0a1b2c3d": "tindra"})
        self.assertEqual(self.by(self.list("friend")), {"swamp hut": "Tindra", "the gateway": "the owner"})

    def test_no_name_linked_keeps_the_old_words(self):
        self.assertEqual(self.list("moderator")["pin_as"], "a moderator")
        self.assertEqual(self.list("owner")["pin_as"], "the owner")   # no OWNER_MINECRAFT_NAME
        self.assertIsNone(self.list("friend")["pin_as"])
        self.add("moderator", "swamp hut")
        self.add("owner", "the gateway")
        self.assertEqual([len(r) for r in self.page_file()["pins"]], [10, 10])
        self.assertEqual(self.by(self.list("friend")), {"swamp hut": "a moderator", "the gateway": "the owner"})
        self.link("Tindra")   # linked later: the pin dropped before it follows
        self.assertEqual(self.by(self.list("friend")), {"swamp hut": "Tindra", "the gateway": "the owner"})

    def test_friends_who_may_not_see_names_get_the_roles(self):
        self.start(OWNER_MINECRAFT_NAME="ownername", SHOW_ONLINE_NAMES_TO_FRIENDS="false")
        self.link("Tindra")
        self.add("owner", "the gateway")
        self.add("moderator", "swamp hut")
        self.assertEqual(self.by(self.list("owner")), {"the gateway": "OwnerName", "swamp hut": "Tindra"})
        self.assertEqual(self.by(self.list("friend")), {"the gateway": "the owner", "swamp hut": "a moderator"})

    def test_a_stored_maker_is_checked(self):
        w = self.main.waypoints
        row = ["p0a1b2c3d", "hut", "moderator", "overworld", 1, None, 2, 1798000000, "pin", "normal"]
        key = "k:0123456789abcdef"
        self.assertEqual(w.clean_page({"v": 1, "pins": [row + ["Tindra"]]})["pins"][0]["maker"], "Tindra")
        self.assertEqual(w.clean_page({"v": 1, "pins": [row], "makers": {row[0]: key}})["pins"][0]["maker"], key)
        self.assertEqual(w.clean_page({"v": 1, "pins": [row + ["Tindra"]], "makers": {row[0]: key}})["pins"][0]["maker"], key)
        for bad in (["../x"], [""], [7], ["Tindra", "x"]):
            self.assertEqual(w.clean_page({"v": 1, "pins": [row + bad]})["pins"], [], bad)
        for bad in ("k:xyz", "../x", 7, ["k"], "k:0123456789abcdef0"):   # a bad maker loses the name, not the pin
            self.assertNotIn("maker", w.clean_page({"v": 1, "pins": [row], "makers": {row[0]: bad}})["pins"][0], bad)
        self.assertEqual(w.clean_page({"v": 1, "pins": [row[:2] + ["owner"] + row[3:] + ["Tindra"]]})["pins"], [])   # only a moderator's
        owner = row[:2] + ["owner"] + row[3:]
        self.assertNotIn("maker", w.clean_page({"v": 1, "pins": [owner], "makers": {row[0]: key}})["pins"][0])
        self.assertEqual(w.pin_by({"role": "owner"}), "the owner")
        self.assertEqual(w.pin_by({"role": "owner"}, "OwnerName"), "OwnerName")
        mods = {key: "Tindra", "tindra": "Tindra"}
        self.assertEqual(w.pin_by({"role": "moderator", "maker": key}, mods=mods), "Tindra")
        self.assertEqual(w.pin_by({"role": "moderator", "maker": "TINDRA"}, mods=mods), "Tindra")
        self.assertEqual(w.pin_by({"role": "moderator", "maker": "k:ffffffffffffffff"}, mods=mods), "a moderator")
        self.assertEqual(w.pin_by({"role": "moderator", "maker": key}, "OwnerName", names=False, mods=mods), "a moderator")
        # One account, however Gmail spells it.
        ek = self.main.email_key
        self.assertEqual(w.maker_key("Tin.dra+x@gmail.com", ek), w.maker_key("tindra@googlemail.com", ek))
        self.assertNotEqual(w.maker_key("tindra@gmail.com", ek), w.maker_key("other@gmail.com", ek))

    def test_a_page_file_with_makers_reads_back_in_a_reader_from_before_them(self):
        # The reader as main had it before pin makers (rows of 8 or 10 fields; nothing else looked at):
        # a rollback keeps every pin, only the names go back to "a moderator".
        self.link("Tindra")
        self.add("moderator", "swamp hut")
        self.add("owner", "the gateway")
        f = self.page_file()
        self.assertTrue(all(isinstance(r, list) and len(r) in (8, 10) for r in f["pins"]))
        self.assertEqual(set(f) - {"makers"}, {"v", "world", "pins", "gone", "edits"})


class Reading(PageBase):
    def test_a_friend_sees_the_list_and_can_change_nothing(self):
        self.cloud.game = game_doc(ROW1, ROW2)
        self.cloud.objects["maps/world/waypoints-page.json"] = {"v": 1, "world": "world", "gone": {}, "pins": [
            ["p0000000a", "swamp hut", "moderator", "overworld", -420, None, 330, 1700000150]]}
        out = self.list("friend")
        self.assertEqual(set(out), {"world", "live", "at", "limits", "can", "waypoints", "pin_as", "signin"})
        self.assertEqual((out["world"], out["live"], out["at"]), ("world", True, self.cloud.game["at"]))
        self.assertEqual(out["limits"], {"per_player": 100, "per_world": 1000, "name_max": 24})
        self.assertEqual(out["can"], {"add": False, "remove": False, "edit": False})
        no = {"removable": False, "editable": False}
        self.assertEqual(out["waypoints"], [
            {"id": "g0000000a", "name": "peaking mountain", "by": "mossy_fox", "via": "game", "role": None,
             "dim": "overworld", "x": -50, "y": 118, "z": -230, "ysrc": None, "at": 1700000100, **PIN_LOOKS, **no},
            {"id": "p0000000a", "name": "swamp hut", "by": "a moderator", "via": "page", "role": "moderator",
             "dim": "overworld", "x": -420, "y": None, "z": 330, "ysrc": None, "at": 1700000150, **PIN_LOOKS, **no},
            {"id": "g0000000b", "name": "blaze farm", "by": "kettle99", "via": "game", "role": None,
             "dim": "the_nether", "x": 120, "y": 70, "z": -64, "ysrc": None, "at": 1700000200, **PIN_LOOKS, **no}])
        self.assertEqual(self.cloud.writes, [])
        self.assertEqual(self.list("stranger")["can"], {"add": False, "remove": False, "edit": False})   # signed in, but nobody here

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
            self.assertEqual((out["can"], out["waypoints"][0]["removable"], out["waypoints"][0]["editable"]),
                             ({"add": True, "remove": True, "edit": True}, True, True))

    def test_no_key_no_answer(self):
        for key in (None, "wrong"):
            for method, path in (("GET", "/api/map/waypoints"), ("POST", "/api/map/waypoints/add"),
                                 ("POST", "/api/map/waypoints/remove"), ("POST", "/api/map/waypoints/edit"),
                                 ("GET", "/api/map/height"), ("POST", "/api/world/presets")):
                code, out = self.call("owner", method, path, {"id": "g0000000a"}, key=key)
                self.assertEqual((code, out), (404, {"error": "Not found."}))
        self.assertEqual(self.cloud.compute.calls, [])
        out, code, _ = self.main.page(FakeRequest("POST", "/api/map/waypoints/add", KEY, {"name": "x"},
                                                  gtoken=id_token(email=OWNER_EMAIL),
                                                  headers={"Origin": "https://evil.example"}))
        self.assertEqual(code, 404)                                           # another site's page
        for method, path in (("POST", "/api/map/waypoints"), ("GET", "/api/map/waypoints/add"),
                             ("GET", "/api/map/waypoints/remove"), ("DELETE", "/api/map/waypoints"),
                             ("GET", "/api/map/waypoints/edit"), ("PUT", "/api/map/waypoints/edit"),
                             ("POST", "/api/map/height"), ("GET", "/api/world/presets")):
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
        self.assertEqual((self.names(out), out["can"], out["waypoints"][0]["removable"], out["waypoints"][0]["editable"]),
                         (["peaking mountain"], {"add": False, "remove": False, "edit": False}, False, False))
        for code, body in (self.add("owner"), self.remove("owner", "g0000000a"), self.edit("owner", "g0000000a", icon="star")):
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
            for code, out in (self.add(who, "mine"), self.remove(who, "p0000000a"), self.remove(who, "g0000000a"),
                              self.edit(who, "p0000000a", icon="star"), self.edit(who, "g0000000a", display="prominent"),
                              self.edit(who, "g0000000a", icon="<b>"), self.edit(who, None)):
                self.assertEqual(code, 403)
                self.assertRegex(out["error"], r"^Only the owner or a moderator can ")
        self.assertEqual((self.cloud.writes, self.page_file(), self.cloud.meta()), ([], before, None))
        self.assertEqual(len(self.list()["waypoints"]), 2)

    def test_the_role_is_checked_on_every_request(self):
        self.assertEqual(self.add("moderator", "one")[0], 200)
        self.main.SEED_KEYS = frozenset()                     # no longer a moderator
        self.assertEqual(self.add("moderator", "two")[0], 403)
        self.assertEqual(self.remove("moderator", self.page_file()["pins"][0][0])[0], 403)
        self.assertEqual(self.edit("moderator", self.page_file()["pins"][0][0], icon="star")[0], 403)
        self.assertEqual(self.page_file()["pins"][0][8:], ["pin", "normal"])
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
        self.assertEqual({k: pin[k] for k in pin if k not in ("id", "at")},
                         {"name": "swamp hut", "by": "a moderator", "via": "page", "role": "moderator", "dim": "overworld",
                          "x": -420, "y": None, "z": 330, "ysrc": None, "removable": True, "editable": True, **PIN_LOOKS})
        self.assertLessEqual(abs(pin["at"] - time.time()), 5)
        self.assertEqual(self.names(out), ["peaking mountain", "swamp hut"])
        self.assertEqual(self.page_file(), {"v": 1, "world": "world", "gone": {}, "edits": {}, "pins": [
            [pin["id"], "swamp hut", "moderator", "overworld", -420, None, 330, pin["at"], "pin", "normal"]],
            "makers": {pin["id"]: waypoints.maker_key(MOD_EMAIL, self.main.email_key)}})   # which moderator: beside the row
        self.assertEqual(self.cloud.meta(), {"v": 1, "worlds": {"world": {"gone": [], "pins": 1, "since": 0}}})   # counts toward the world limit
        code, out = self.add("owner", "the gateway", dim="the_end", x=0, z=0, y=65)
        # The y the browser sent is not taken: only the drawn map says how high the ground is (none here).
        self.assertEqual((out["waypoint"]["by"], out["waypoint"]["role"], out["waypoint"]["y"], out["waypoint"]["ysrc"]),
                         ("the owner", "owner", None, None))
        self.assertIsNone(self.page_file()["pins"][1][5])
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
                    {"x": True}, {"x": None}, {"z": None}, {"x": 30_000_001}, {"z": -30_000_001},
                    {"x": [1]}, {"z": {"a": 1}}, {"x": 1e400}):
            code, out = self.call("owner", "POST", "/api/map/waypoints/add", {**ok, **bad})
            self.assertEqual(code, 400, bad)
        for bad in ({"icon": "boat"}, {"icon": "Home"}, {"icon": None}, {"icon": 7}, {"icon": ["home"]}, {"icon": ""},
                    {"icon": "<img src=x>"}, {"icon": "home "}, {"icon": True}, {"icon": {"a": 1}}, {"icon": "prominent"},
                    {"display": "big"}, {"display": "Prominent"}, {"display": None}, {"display": 1}, {"display": True},
                    {"display": ["normal"]}, {"display": ""}, {"display": "home"}, {"display": {"a": 1}}):
            code, out = self.call("owner", "POST", "/api/map/waypoints/add", {**ok, **bad})
            self.assertEqual((code, out["error"]), (400, "Pick one of the icons, and Normal or Prominent."), bad)
        self.assertEqual(self.cloud.writes, [])
        # A y from the browser is never looked at, whatever it is: it is not stored and not an error.
        for i, y in enumerate((1.5, "64", 5000, -3000, False, [1], {"a": 1}, "<b>", 64)):
            code, out = self.call("owner", "POST", "/api/map/waypoints/add", {**ok, "name": f"y{i}", "y": y})
            self.assertEqual((code, out["waypoint"]["y"], out["waypoint"]["ysrc"]), (200, None, None), repr(y))
        self.assertEqual([p[5] for p in self.page_file()["pins"]], [None] * 9)
        self.cloud.writes.clear()
        self.wp._changes.clear()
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
        self.assertEqual(a.parse_waypoint_sync(items["mc-waypoints"]), {"world": {"gone": ["g0000000a"], "pins": 0, "since": 0, "set": []}})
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
        self.assertEqual(waypoints.Page._tidy(self.wp, {"pins": [], "gone": {"g0000000a": 5}, "edits": {"g0000000b": ["star", "normal", 5]}},
                                              {"at": 2**39, "list": []}),
                         {"pins": [], "gone": {"g0000000a": 5}, "edits": {"g0000000b": ["star", "normal", 5]}})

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
            self.assertEqual(waypoints.clean_page(junk), {"pins": [], "gone": {}, "edits": {}})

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
    def test_the_status_lists_the_permissions_for_staff_only_and_presets_for_the_owner(self):
        for who, want in (("friend", False), ("stranger", False), ("moderator", True), ("owner", True)):
            can = self.call(who, "GET", "/api/status")[1]["can"]
            self.assertEqual(("waypoints.add" in can, "waypoints.remove" in can, "waypoints.edit" in can), (want,) * 3, who)
            self.assertEqual("waypoints.presets.set" in can, who == "owner", who)
        for perm in ("waypoints.add", "waypoints.remove", "waypoints.edit"):
            self.assertEqual(self.main.PERMS[perm], ("moderator", "owner"))
        self.assertEqual(self.main.PERMS["waypoints.presets.set"], ("owner",))
        self.assertEqual(sorted(p for p in self.main.PERMS if p.startswith("waypoints.")),
                         ["waypoints.add", "waypoints.edit", "waypoints.presets.set", "waypoints.remove"])


# --------------------------------------------------------------------------------------------
# Icon and display on the page: drop a pin with them, change any waypoint's
# --------------------------------------------------------------------------------------------

G1 = row("g0000000a", "peaking mountain", at=1700000100)
G2 = row("g0000000b", "blaze farm", by="kettle99", icon="farm", display="prominent", dim="the_nether", at=1700000200)
LOOKS = "Pick one of the icons, and Normal or Prominent."
BAD_ICONS = ["boat", "Home", "HOME", "", " ", "home ", 7, 0, True, False, ["home"], {"a": 1}, "<img src=x>", "prominent", "big",
             "x" * 500, "home\n", "\u202ehome", 1.5]
BAD_DISPLAYS = ["big", "Prominent", "", " ", "normal ", 1, 0, True, False, ["normal"], {"a": 1}, "home", "<b>", "x" * 500, 1.5]


class Looks(PageBase):
    def test_a_pin_is_dropped_with_an_icon_and_a_display(self):
        code, out = self.add("moderator", "town hall", icon="village", display="prominent")
        self.assertEqual((code, out["waypoint"]["icon"], out["waypoint"]["display"]), (200, "village", "prominent"))
        self.assertEqual(self.page_file()["pins"][0][8:], ["village", "prominent"])
        self.assertEqual(self.add("owner", "a", icon="home")[1]["waypoint"]["display"], "normal")       # each has its own default
        self.assertEqual(self.add("owner", "b", display="prominent")[1]["waypoint"]["icon"], "pin")
        self.assertEqual(self.add("owner", "c")[1]["waypoint"]["icon"], "pin")
        self.assertEqual([p[8:] for p in self.page_file()["pins"]],
                         [["village", "prominent"], ["home", "normal"], ["pin", "prominent"], ["pin", "normal"]])
        for i, icon in enumerate(waypoints.ICONS):
            self.wp._changes.clear()
            self.assertEqual(self.add("owner", f"i{i}", icon=icon)[1]["waypoint"]["icon"], icon)
        self.assertEqual(self.looks(self.list("friend"))["town hall"], ("village", "prominent"))
        # No preset is involved on the page: a pin with the home icon is not made prominent or renamed.
        self.assertEqual(self.looks(self.list("friend"))["a"], ("home", "normal"))

    def test_old_pins_and_old_rows_are_read_as_pins_shown_normal_and_written_back_new(self):
        self.cloud.game = game_doc(ROW1, ROW2)                                    # as the agent wrote them before icons
        self.cloud.objects["maps/world/waypoints-page.json"] = old = {"v": 1, "world": "world", "gone": {"g0000000b": now()}, "pins": [
            ["p0000000a", "swamp hut", "moderator", "overworld", -420, None, 330, 1700000150],
            ["p0000000b", "dock", "owner", "the_end", 1, 70, 2, 1700000160]]}
        out = self.list("owner")
        self.assertEqual(self.looks(out), {"peaking mountain": ("pin", "normal"), "swamp hut": ("pin", "normal"), "dock": ("pin", "normal")})
        self.assertEqual({w["name"]: (w["y"], w["ysrc"]) for w in out["waypoints"]},
                         {"peaking mountain": (118, None), "swamp hut": (None, None), "dock": (70, "surface")})
        self.assertEqual((self.cloud.writes, self.page_file()), ([], old))        # reading rewrites nothing
        self.assertEqual(self.edit("owner", "p0000000a", icon="tree")[0], 200)
        self.assertEqual(self.page_file(), {"v": 1, "world": "world", "gone": old["gone"], "edits": {}, "pins": [
            ["p0000000a", "swamp hut", "moderator", "overworld", -420, None, 330, 1700000150, "tree", "normal"],
            ["p0000000b", "dock", "owner", "the_end", 1, 70, 2, 1700000160, "pin", "normal"]]})
        self.assertEqual(waypoints.clean_page(self.page_file())["pins"][1]["icon"], "pin")
        # A pin of any other length is not a pin.
        pin = ["p0000000c", "x", "owner", "overworld", 1, None, 2, 5, "star", "normal"]
        for bad in (pin[:9], pin + ["x"], pin[:7], pin[:8] + ["boat", "normal"], pin[:8] + ["star", "big"], pin[:8] + [None, None],
                    pin[:8] + [["star"], "normal"], pin[:8] + ["star", True], pin[:8] + [7, 7]):
            self.assertEqual(waypoints.clean_page({"v": 1, "pins": [bad]})["pins"], [], bad)
        self.assertEqual(len(waypoints.clean_page({"v": 1, "pins": [pin, pin[:8]]})["pins"]), 1)

    # ---- changing a pin ----

    def test_change_a_pin(self):
        self.add("moderator", "one")
        wid = self.page_file()["pins"][0][0]
        made = self.page_file()["pins"][0][:8]
        code, out = self.edit("owner", wid, icon="star")                          # the owner changes a moderator's
        self.assertEqual((code, out["message"], self.looks(out)), (200, "Changed.", {"one": ("star", "normal")}))
        self.assertEqual(set(out), {"message", "world", "live", "at", "limits", "can", "waypoints", "pin_as", "signin"})
        self.assertEqual(self.page_file()["pins"], [made + ["star", "normal"]])
        code, out = self.edit("moderator", wid, display="prominent")
        self.assertEqual((code, self.looks(out)), (200, {"one": ("star", "prominent")}))
        code, out = self.edit("moderator", wid, icon="gem", display="normal")
        self.assertEqual((code, self.looks(out)), (200, {"one": ("gem", "normal")}))
        self.assertEqual(self.page_file()["pins"], [made + ["gem", "normal"]])     # nothing else about it changes
        self.assertEqual(self.looks(self.list("friend")), {"one": ("gem", "normal")})
        writes = len(self.cloud.writes)
        code, out = self.edit("moderator", wid, icon="gem", display="normal")
        self.assertEqual((code, out["message"], len(self.cloud.writes)), (200, "No change.", writes))
        self.assertEqual(self.edit("moderator", wid, icon="gem")[1]["message"], "No change.")
        # A pin is the page's own: the agent has nothing to write, and is told only the count.
        self.assertEqual(self.cloud.meta(), {"v": 1, "worlds": {"world": {"gone": [], "pins": 1, "since": 0}}})
        self.assertEqual(self.page_file()["edits"], {})

    def test_what_a_change_must_be(self):
        self.cloud.game = game_doc(G1)
        self.add("owner", "one")
        wid = self.page_file()["pins"][0][0]
        writes, meta = len(self.cloud.writes), self.cloud.meta()
        for target in (wid, "g0000000a"):
            for body in [{}, {"icon": None}, {"display": None}, {"icon": None, "display": None}, {"name": None}, {"x": 5, "y": 5, "z": 5}]:
                code, out = self.edit("owner", target, **body)                   # neither: nothing to change
                self.assertEqual((code, out["error"]), (400, LOOKS), body)
            for bad in BAD_ICONS:
                for body in ({"icon": bad}, {"icon": bad, "display": "prominent"}):
                    code, out = self.edit("owner", target, **body)
                    self.assertEqual((code, out["error"]), (400, LOOKS), body)
            for bad in BAD_DISPLAYS:
                for body in ({"display": bad}, {"icon": "star", "display": bad}):
                    code, out = self.edit("owner", target, **body)
                    self.assertEqual((code, out["error"]), (400, LOOKS), body)
        for bad in (None, 7, "", "g1", "x0000000a", "g0000000a ", "../x", ["g0000000a"], "G0000000A", "g0000000a\n", {"id": wid}, True):
            self.assertEqual(self.edit("owner", bad, icon="star"), (400, {"error": "Bad request.", "signin": {"state": "ok"}}), repr(bad))
        for raw in (b"[1]", b"not json", b'"x"', b"x" * 5000):
            out, code, _ = self.main.page(FakeRequest("POST", "/api/map/waypoints/edit", KEY, raw=raw, gtoken=id_token(email=OWNER_EMAIL)))
            self.assertEqual(code, 400)
        self.assertEqual((len(self.cloud.writes), self.cloud.meta()), (writes, meta))
        self.assertEqual(self.looks(self.list()), {"peaking mountain": ("pin", "normal"), "one": ("pin", "normal")})
        self.assertEqual([len(v) for v in self.wp._changes.values()], [1])        # refused before it counts as a try (the 1: the pin)

    def test_what_cannot_be_changed(self):
        self.cloud.game = game_doc(G1)
        for wid in ("g0000000f", "p0000000f"):
            self.assertEqual(self.edit("owner", wid, icon="star"), (404, {"error": "That waypoint is gone.", "signin": {"state": "ok"}}))
        self.remove("owner", "g0000000a")
        writes = list(self.cloud.writes)
        self.assertEqual(self.edit("owner", "g0000000a", icon="star")[0], 404)   # removed on the page a moment ago
        self.add("owner", "one")
        wid = self.page_file()["pins"][0][0]
        self.remove("owner", wid)
        writes = list(self.cloud.writes)
        self.assertEqual(self.edit("owner", wid, icon="star")[0], 404)
        self.assertEqual(self.cloud.writes, writes)
        self.assertEqual(self.page_file()["edits"], {})

    def test_a_waypoint_of_an_earlier_world_with_this_name_cannot_be_changed(self):
        self.cloud.game = game_doc(G1)
        self.cloud.objects["maps/world/waypoints-page.json"] = {"v": 1, "world": "world", "gone": {}, "pins": [
            ["p0000000a", "swamp hut", "owner", "overworld", 1, None, 2, 1700000150]]}
        self.set_config(lambda cfg: cfg["worlds"]["world"].update(created=1700000500))
        for wid in ("g0000000a", "p0000000a"):
            self.assertEqual(self.edit("owner", wid, icon="star")[0], 404, wid)
        self.assertEqual(self.cloud.writes, [])

    def test_changes_share_the_ten_a_minute_with_adding_and_removing(self):
        self.cloud.game = game_doc(G1)
        self.add("moderator", "one")
        wid = self.page_file()["pins"][0][0]
        for i in range(4):
            self.assertEqual(self.edit("moderator", wid, icon=waypoints.ICONS[i + 1])[0], 200)
            self.assertEqual(self.edit("moderator", "g0000000a", icon=waypoints.ICONS[i + 1])[0], 200)
        self.assertEqual(self.edit("moderator", wid, icon="pin")[0], 200)          # the tenth try
        for code, out in (self.edit("moderator", wid, icon="gem"), self.edit("moderator", "g0000000a", icon="gem"),
                          self.edit("moderator", "g0000000f", icon="gem"), self.add("moderator", "two"), self.remove("moderator", wid)):
            self.assertEqual((code, out["error"]), (429, "That's 10 tries in a minute. Wait a moment."))
        self.assertEqual(self.looks(self.list()), {"peaking mountain": ("farm", "normal"), "one": ("pin", "normal")})
        self.assertEqual(self.edit("owner", wid, icon="gem")[0], 200)              # another account
        # A try that changes nothing counts too.
        self.wp._changes.clear()
        for _ in range(10):
            self.assertEqual(self.edit("moderator", wid, icon="gem")[1]["message"], "No change.")
        self.assertEqual(self.edit("moderator", wid, icon="gem")[0], 429)

    def test_another_worlds_waypoints_are_changed_by_the_owner_only(self):
        self.cloud.objects["maps/second/waypoints-game.json"] = game_doc(G1, world="second")
        self.assertEqual(self.edit("moderator", "g0000000a", icon="star", world="second")[0], 403)
        self.assertEqual(self.edit("owner", "g0000000a", icon="star", world="nope")[0], 404)
        self.assertEqual(self.cloud.writes, [])
        code, out = self.edit("owner", "g0000000a", icon="star", world="second")
        self.assertEqual((code, out["world"], self.looks(out)), (200, "second", {"peaking mountain": ("star", "normal")}))
        self.assertEqual(list(self.page_file("second")["edits"]), ["g0000000a"])
        self.assertIsNone(self.page_file("world"))
        self.assertEqual(list(self.cloud.meta()["worlds"]), ["second"])

    # ---- changing a waypoint saved in the game ----

    def test_change_a_waypoint_saved_in_the_game(self):
        self.cloud.game = game_doc(G1, G2)
        code, out = self.edit("moderator", "g0000000a", icon="star")
        self.assertEqual((code, out["message"]), (200, "Changed."))
        self.assertEqual(self.looks(out), {"peaking mountain": ("star", "normal"), "blaze farm": ("farm", "prominent")})
        (stamp,) = [e[2] for e in self.page_file()["edits"].values()]
        self.assertLessEqual(abs(stamp - time.time()), 5)
        self.assertEqual(self.page_file(), {"v": 1, "world": "world", "pins": [], "gone": {},
                                            "edits": {"g0000000a": ["star", "normal", stamp]}})
        # Shown at once to everyone, whatever the VM still says.
        self.assertEqual(self.looks(self.list("friend"))["peaking mountain"], ("star", "normal"))
        # Handed to the agent, which reads it the same way.
        self.assertEqual(self.cloud.meta(), {"v": 1, "worlds": {"world": {"gone": [], "pins": 0, "since": 0,
                                                                          "set": [["g0000000a", "star", "normal", stamp]]}}})
        items = {i["key"]: i["value"] for i in self.cloud.compute.inst["metadata"]["items"]}
        self.assertEqual(load_agent().parse_waypoint_sync(items["mc-waypoints"])["world"]["set"], [["g0000000a", "star", "normal", stamp]])
        # The agent writes it into the row and stamps it: the page forgets its copy and tells the agent nothing more.
        self.cloud.game = game_doc(G1[:8] + ["star", "normal", 0, stamp], G2)
        self.assertEqual(self.looks(self.list("friend"))["peaking mountain"], ("star", "normal"))
        self.assertEqual(self.cloud.meta(), {"v": 1, "worlds": {}})
        self.assertEqual(self.add("owner", "one")[0], 200)                         # the next change saves the tidied file
        self.assertEqual(self.page_file()["edits"], {})

    def test_only_what_was_sent_changes_and_a_second_change_builds_on_the_first(self):
        self.cloud.game = game_doc(G1, G2)
        self.assertEqual(self.looks(self.edit("owner", "g0000000b", icon="skull")[1])["blaze farm"], ("skull", "prominent"))
        self.assertEqual(self.looks(self.edit("owner", "g0000000b", display="normal")[1])["blaze farm"], ("skull", "normal"))
        self.assertEqual(self.page_file()["edits"]["g0000000b"][:2], ["skull", "normal"])
        self.assertEqual(self.looks(self.edit("owner", "g0000000b", icon="farm", display="prominent")[1])["blaze farm"], ("farm", "prominent"))
        self.assertEqual(len(self.cloud.meta()["worlds"]["world"]["set"]), 1)      # one entry a waypoint: the latest
        writes = len(self.cloud.writes)
        code, out = self.edit("owner", "g0000000b", icon="farm")
        self.assertEqual((code, out["message"], len(self.cloud.writes)), (200, "No change.", writes))
        code, out = self.edit("owner", "g0000000a", icon="pin", display="normal")   # as it already is in the game
        self.assertEqual((code, out["message"], len(self.cloud.writes)), (200, "No change.", writes))
        self.assertEqual(list(self.page_file()["edits"]), ["g0000000b"])

    def test_two_changes_get_increasing_stamps(self):
        self.cloud.game = game_doc(G1)
        stamps = []
        for icon in ("star", "gem", "tree", "fish"):                              # all within one second
            self.assertEqual(self.edit("owner", "g0000000a", icon=icon)[0], 200)
            stamps.append(self.page_file()["edits"]["g0000000a"][2])
        self.assertEqual(stamps, sorted(set(stamps)))
        self.assertEqual(len(stamps), 4)
        self.assertEqual(self.cloud.meta()["worlds"]["world"]["set"], [["g0000000a", "fish", "normal", stamps[-1]]])
        # Later than the row's own stamp too, even one from a clock that runs ahead.
        ahead = now() + 90
        self.cloud.game = game_doc(G1[:11] + [ahead])
        self.list()
        self.assertEqual(self.edit("owner", "g0000000a", icon="heart")[0], 200)
        self.assertGreater(self.page_file()["edits"]["g0000000a"][2], ahead)
        self.assertEqual(self.looks(self.list())["peaking mountain"], ("heart", "normal"))

    def test_a_stale_change_never_overrides_a_newer_row(self):
        edit = {"g0000000a": ["star", "prominent", 1700000500]}
        self.cloud.objects["maps/world/waypoints-page.json"] = {"v": 1, "world": "world", "pins": [], "gone": {}, "edits": edit}
        for edited, want in ((0, ("star", "prominent")), (1700000499, ("star", "prominent")),
                             (1700000500, ("heart", "normal")),                   # the agent wrote it; the maker changed it since
                             (1700000501, ("heart", "normal")), (1800000000, ("heart", "normal"))):
            self.cloud.game = game_doc(row("g0000000a", "wheat", icon="heart", edited=edited))
            self.wp._page.clear()
            self.assertEqual(self.looks(self.list("friend"))["wheat"], want, edited)
        self.assertTrue(waypoints.pending(["star", "normal", 5], {"edited": 4}))
        self.assertFalse(waypoints.pending(["star", "normal", 5], {"edited": 5}))
        self.assertFalse(waypoints.pending(None, {"edited": 0}))
        w = {"id": "g0000000a", "icon": "heart", "display": "normal", "edited": 5}
        self.assertEqual(waypoints.looks(w, {"edits": {"g0000000a": ["star", "prominent", 5]}}), ("heart", "normal"))
        self.assertEqual(waypoints.looks(w, {"edits": {"g0000000a": ["star", "prominent", 6]}}), ("star", "prominent"))
        self.assertEqual(waypoints.looks(w, {"edits": {"g0000000b": ["star", "prominent", 6]}}), ("heart", "normal"))

    def test_a_change_is_forgotten_once_the_agent_wrote_it_or_the_waypoint_is_gone(self):
        tidy = lambda page, game: waypoints.Page._tidy(self.wp, {"pins": [], "gone": {}, **page}, game)["edits"]  # noqa: E731
        t = now() - 1000
        edit = {"g0000000a": ["star", "normal", t]}
        game = lambda *rows, at=None: waypoints.clean_game(game_doc(*rows, at=at or now()))  # noqa: E731
        self.assertEqual(tidy({"edits": edit}, game(row("g0000000a", "a", edited=t - 1))), edit)      # not written yet
        self.assertEqual(tidy({"edits": edit}, game(row("g0000000a", "a", edited=0))), edit)
        self.assertEqual(tidy({"edits": edit}, game(row("g0000000a", "a", icon="star", edited=t))), {})   # written
        self.assertEqual(tidy({"edits": edit}, game(row("g0000000a", "a", edited=t + 50))), {})       # and changed again since
        self.assertEqual(tidy({"edits": edit}, game(row("g0000000b", "b"))), {})                      # gone from a newer list
        self.assertEqual(tidy({"edits": edit}, game(row("g0000000b", "b"), at=t - 60)), edit)         # a list from before the change
        self.assertEqual(tidy({"edits": edit}, None), edit)                                           # no list known: kept
        self.assertEqual(tidy({"edits": edit}, {"at": 2**39, "world": "world", "list": []}), edit)    # a list from the future: not believed
        self.assertEqual(tidy({"edits": edit, "gone": {"g0000000a": t}}, game(row("g0000000a", "a"))), {})   # removed: no change to make
        many = {"g%08x" % i: ["star", "normal", t + i] for i in range(self.wp.per_world + 50)}
        kept = tidy({"edits": many}, None)
        self.assertEqual((len(kept), min(e[2] for e in kept.values())), (self.wp.per_world, t + 50))  # bounded: the newest

    def test_a_change_made_while_the_vm_is_off_waits_for_the_next_start(self):
        self.start(status="TERMINATED")
        self.cloud.objects["maps/world/waypoints-game.json"] = game_doc(ROW1, ROW2, at=1700000900)   # a copy saved before icons
        code, out = self.edit("moderator", "g0000000b", icon="portal", display="prominent")
        self.assertEqual((code, out["message"], out["live"]), (200, "Changed.", False))
        self.assertEqual(self.looks(self.list("friend")), {"peaking mountain": ("pin", "normal"), "blaze farm": ("portal", "prominent")})
        self.assertEqual([s[:3] for s in self.cloud.meta()["worlds"]["world"]["set"]], [["g0000000b", "portal", "prominent"]])
        self.assertEqual(self.add("owner", "one")[0], 200)                         # other changes leave it waiting
        self.assertEqual(list(self.page_file()["edits"]), ["g0000000b"])
        self.assertEqual(len(self.cloud.meta()["worlds"]["world"]["set"]), 1)

    def test_if_the_agent_cannot_be_told_a_change_still_stands_and_is_handed_over_later(self):
        self.cloud.game = game_doc(G1)
        self.add("owner", "one")
        wid = self.page_file()["pins"][0][0]
        self.cloud.fail = "/setMetadata"
        code, out = self.edit("owner", "g0000000a", icon="star")
        self.assertEqual((code, out["message"]), (200, "Changed. The game hears about it within a few minutes."))
        self.assertEqual(self.edit("owner", wid, icon="star")[1]["message"], "Changed.")   # a pin is nothing the game hears about
        self.assertNotIn("set", self.cloud.meta()["worlds"]["world"])
        self.cloud.fail = None
        self.assertEqual(self.looks(self.list("friend")), {"peaking mountain": ("star", "normal"), "one": ("star", "normal")})
        self.assertEqual([s[:3] for s in self.cloud.meta()["worlds"]["world"]["set"]], [["g0000000a", "star", "normal"]])

    def test_removing_a_waypoint_drops_its_waiting_change(self):
        self.cloud.game = game_doc(G1, G2)
        self.edit("owner", "g0000000a", icon="star")
        self.edit("owner", "g0000000b", icon="gem")
        self.assertEqual(self.remove("moderator", "g0000000a")[0], 200)
        self.assertEqual((list(self.page_file()["edits"]), list(self.page_file()["gone"])), (["g0000000b"], ["g0000000a"]))
        entry = self.cloud.meta()["worlds"]["world"]
        self.assertEqual((entry["gone"], [s[0] for s in entry["set"]]), (["g0000000a"], ["g0000000b"]))

    def test_the_changes_in_the_page_file_are_cleaned_when_read(self):
        good = ["star", "prominent", 1700000500]
        raw = {"v": 1, "pins": [], "gone": {"g0000000b": 5},
               "edits": {"g0000000a": good, "g0000000b": good,                    # removed: no change to keep
                         "p0000000a": good, "x": good, "G0000000C": good, "g0000000c": ["boat", "normal", 5],
                         "g0000000d": ["star", "big", 5], "g0000000e": ["star", "normal", 0], "g0000000f": ["star", "normal", True],
                         "g00000010": ["star", "normal"], "g00000011": ["star", "normal", 5, 6], "g00000012": "x", "g00000013": None,
                         "g00000014": {"icon": "star"}, "g00000015": [None, None, 5], "g00000016": [["star"], "normal", 5],
                         "g00000017": ["<b>", "normal", 5], "g00000018": ["star", "normal", "5"], "g00000019": ["star", "normal", 2**41]}}
        self.assertEqual(waypoints.clean_page(raw)["edits"], {"g0000000a": good})
        for junk in ("x", ["g0000000a"], None, 7, {"g0000000a": "x"}):
            self.assertEqual(waypoints.clean_page({"v": 1, "edits": junk})["edits"], {}, junk)
        many = {"g%08x" % i: ["star", "normal", 5] for i in range(50)}
        self.assertEqual(len(waypoints.clean_page({"v": 1, "edits": many}, most=10)["edits"]), 10)
        # A hostile change in the file shows nothing and reaches neither the browser nor the agent.
        self.cloud.game = game_doc(G1)
        self.cloud.objects["maps/world/waypoints-page.json"] = {"v": 1, "world": "world", "pins": [], "gone": {},
                                                              "edits": {"g0000000a": ["<img src=x>", "prominent", now()]}}
        out = self.list("owner")
        self.assertEqual(self.looks(out), {"peaking mountain": ("pin", "normal")})
        self.assertNotIn("<img", json.dumps(out))
        self.assertIsNone(self.cloud.meta())
        self.assertEqual(waypoints.page_wire("world", waypoints.clean_page(raw))["edits"], {"g0000000a": good})

    def test_past_two_hundred_changes_the_rest_follow(self):
        rows = [row("g%08x" % i, f"n{i}", at=1700000000 + i) for i in range(230)]
        self.cloud.game = game_doc(*rows)
        self.cloud.objects["maps/world/waypoints-page.json"] = {"v": 1, "world": "world", "pins": [], "gone": {},
                                                              "edits": {r[0]: ["star", "normal", 1700001000 + i] for i, r in enumerate(rows)}}
        self.assertEqual(set(self.looks(self.list()).values()), {("star", "normal")})
        first = self.cloud.meta()["worlds"]["world"]["set"]
        self.assertEqual([s[0] for s in first], [r[0] for r in rows[:200]])       # the oldest 200
        self.assertLess(len(json.dumps(self.cloud.meta())), 16000)                # and the key stays small
        self.cloud.game = game_doc(*([r[:8] + ["star", "normal", 0, 1700001000 + i] for i, r in enumerate(rows[:200])] + rows[200:]))
        self.wp._caught_up.clear()
        self.list()
        self.assertEqual([s[0] for s in self.cloud.meta()["worlds"]["world"]["set"]], [r[0] for r in rows[200:]])



class RenameOnThePage(PageBase):
    """The owner and moderators rename any waypoint from its card; its icon and display stay."""

    def test_rename_a_pin(self):
        self.add("moderator", "one", icon="star")
        self.add("moderator", "two")
        self.add("owner", "mine")
        wid = self.page_file()["pins"][0][0]
        code, out = self.edit("moderator", wid, name="  Town   hall ")
        self.assertEqual((code, out["message"]), (200, "Renamed."))
        self.assertEqual(self.looks(out)["Town hall"], ("star", "normal"))
        self.assertEqual(self.page_file()["pins"][0][1], "Town hall")
        self.assertEqual(self.edit("moderator", wid, name="town hall")[0], 200)     # its own capitals
        self.assertEqual(self.edit("moderator", wid, name="TWO"), (409, {"error": "There is already a pin called that.", "signin": {"state": "ok"}}))
        self.assertEqual(self.edit("moderator", wid, name="mine")[0], 200)          # the owner's pin of that name is another maker's
        for bad in ("", " ", "<b>x</b>", "x" * 25, "a\tb", "a=b", 7, True, ["x"], {"a": 1}):
            self.assertEqual(self.edit("owner", wid, name=bad), (400, {"error": waypoints.NAME_RULES, "signin": {"state": "ok"}}), repr(bad))
        self.assertEqual(self.edit("friend", wid, name="x")[0], 403)

    def test_rename_a_waypoint_saved_in_the_game(self):
        home = row("g0000000c", "home", icon="home", display="prominent", auto=1, at=1700000300)
        self.cloud.game = game_doc(G1, G2, home)
        self.assertIn("mossy_fox's home", self.names(self.list("owner")))
        code, out = self.edit("moderator", "g0000000c", name="Cozy cabin")
        self.assertEqual((code, out["message"]), (200, "Renamed."))
        self.assertEqual(self.looks(out)["Cozy cabin"], ("home", "prominent"))
        (stamp,) = [e[2] for e in self.page_file()["edits"].values()]
        self.assertEqual(self.page_file()["edits"], {"g0000000c": ["home", "prominent", stamp, "Cozy cabin"]})
        self.assertEqual(self.cloud.meta()["worlds"]["world"]["set"], [["g0000000c", "home", "prominent", stamp, "Cozy cabin"]])
        items = {i["key"]: i["value"] for i in self.cloud.compute.inst["metadata"]["items"]}
        self.assertEqual(load_agent().parse_waypoint_sync(items["mc-waypoints"])["world"]["set"], [["g0000000c", "home", "prominent", stamp, "Cozy cabin"]])
        # An icon change made after it keeps the rename on its way.
        self.edit("moderator", "g0000000c", icon="star")
        self.assertEqual(self.page_file()["edits"]["g0000000c"][::3], ["star", "Cozy cabin"])
        self.assertEqual(self.looks(self.list("owner"))["Cozy cabin"], ("star", "prominent"))
        # The maker's other waypoints' names are taken; another player's are not.
        self.assertEqual(self.edit("owner", "g0000000c", name="Peaking Mountain")[0], 409)
        self.assertEqual(self.edit("owner", "g0000000c", name="blaze farm")[0], 200)
        # The agent writes it: the page forgets its copy, and the game's row is what is shown.
        stamp = self.page_file()["edits"]["g0000000c"][2]
        self.cloud.game = game_doc(G1, G2, home[:1] + ["blaze farm"] + home[2:8] + ["star", "prominent", 0, stamp])
        self.assertIn("blaze farm", self.names(self.list("owner")))
        self.assertEqual(self.cloud.meta(), {"v": 1, "worlds": {}})

    def test_a_reader_from_before_renames_drops_only_the_renames(self):
        page = {"v": 1, "world": "world", "pins": [], "gone": {},
                "edits": {"g0000000a": ["star", "normal", 5000], "g0000000b": ["gem", "normal", 5000, "x"]}}
        self.assertEqual(waypoints.clean_page(page)["edits"], page["edits"])
        old = lambda e: len(e) == 4                                                  # main's clean_edit took exactly four
        self.assertEqual([g for g, e in page["edits"].items() if old([g] + e)], ["g0000000a"])


class Height(PageBase):
    """A pin's y: read on the server from the heights drawn with the map, never taken from the browser."""

    def setUp(self):
        super().setUp()
        self.asked = []
        self.ground = 74
        self.main.map_height = self.height

    def height(self, world, dim, x, z):
        self.asked.append((world, dim, x, z))
        if isinstance(self.ground, Exception):
            raise self.ground
        return self.ground

    def get(self, who, **args):
        return self.call(who, "GET", "/api/map/height", args={"dim": "overworld", "x": "-420", "z": "330", **args})

    def test_a_dropped_pin_gets_the_surface_height(self):
        code, out = self.add("moderator", "swamp hut", y=-999)
        pin = out["waypoint"]
        self.assertEqual((code, pin["y"], pin["ysrc"]), (200, 74, "surface"))
        self.assertEqual(self.asked, [("world", "overworld", -420, 330)])
        self.assertEqual(self.page_file()["pins"][0][4:7], [-420, 74, 330])
        got = self.list("friend")["waypoints"][0]
        self.assertEqual((got["y"], got["ysrc"]), (74, "surface"))
        self.ground = -61                                                       # below zero is a height too
        self.assertEqual(self.add("owner", "cave", x=5, z=-6)[1]["waypoint"]["y"], -61)
        self.assertEqual(self.asked[-1], ("world", "overworld", 5, -6))
        self.assertEqual(self.add("owner", "second pin", world="second")[0], 200)
        self.assertEqual(self.asked[-1], ("second", "overworld", -420, 330))      # the heights of the world the pin is in

    def test_where_there_is_no_height_the_pin_has_none(self):
        self.ground = None                                                      # the Nether, or nothing drawn there yet
        code, out = self.add("owner", "hub", dim="the_nether", y=64)
        self.assertEqual((code, out["message"], out["waypoint"]["y"], out["waypoint"]["ysrc"]), (200, "Saved.", None, None))
        self.assertEqual(self.asked, [("world", "the_nether", -420, 330)])
        self.assertIsNone(self.page_file()["pins"][0][5])

    def test_a_height_that_is_not_one_is_not_stored(self):
        for i, bad in enumerate((5000, -3000, True, False, "74", 74.5, [74], {"y": 74}, float("nan"), 2**40)):
            self.ground = bad
            self.wp._changes.clear()
            code, out = self.add("owner", f"pin {i}")
            self.assertEqual((code, out["waypoint"]["y"], out["waypoint"]["ysrc"]), (200, None, None), repr(bad))
            self.assertEqual(self.get("owner"), (200, {"world": "world", "y": None, "signin": {"state": "ok"}}), repr(bad))
        self.assertEqual([p[5] for p in self.page_file()["pins"]], [None] * 10)
        for ok in (waypoints.MIN_Y, waypoints.MAX_Y, 0):
            self.ground = ok
            self.assertEqual(self.get("owner")[1]["y"], ok)

    def test_if_the_heights_cannot_be_read_the_pin_is_still_saved(self):
        self.ground = self.main.ComputeError("HTTP 503")
        code, out = self.add("owner", "one")
        self.assertEqual((code, out["message"], out["waypoint"]["y"]), (200, "Saved.", None))
        self.assertEqual(len(self.page_file()["pins"]), 1)
        self.assertEqual(self.get("moderator"), (200, {"world": "world", "y": None, "signin": {"state": "ok"}}))

    def test_staff_are_told_the_height_before_they_save(self):
        for who in ("moderator", "owner"):
            self.assertEqual(self.get(who), (200, {"world": "world", "y": 74, "signin": {"state": "ok"}}))
        self.assertEqual(self.asked, [("world", "overworld", -420, 330)] * 2)
        self.assertEqual(self.get("owner", dim="the_end", x="0", z="-0")[0], 200)
        self.assertEqual(self.asked[-1], ("world", "the_end", 0, 0))
        self.assertEqual(self.get("owner", x="-30000000", z="30000000")[0], 200)
        self.assertEqual(self.asked[-1], ("world", "overworld", -30000000, 30000000))
        self.assertEqual((self.cloud.writes, self.cloud.meta()), ([], None))      # asking changes nothing

    def test_friends_are_not_told_heights(self):
        for who in ("friend", "stranger"):
            code, out = self.get(who)
            self.assertEqual((code, out["error"]), (403, "Only the owner or a moderator can drop pins on the map."))
            self.assertNotIn("y", out)
        self.assertEqual(self.asked, [])

    def test_a_bad_question_is_refused(self):
        for bad in ({"x": None}, {"z": None}, {"dim": None}, {"x": "1.5"}, {"x": "abc"}, {"x": ""}, {"x": " 1"}, {"x": "1 "}, {"x": "+1"},
                    {"x": "--1"}, {"x": "-"}, {"x": "1e3"}, {"x": "0x10"}, {"x": "1\n"}, {"x": "\uff11"}, {"x": "\u0661"}, {"x": "1_0"},
                    {"x": "999999999"}, {"x": "30000001"}, {"z": "-30000001"}, {"x": "1" * 400}, {"x": ["1"]}, {"x": 1}, {"z": True},
                    {"dim": "over"}, {"dim": "minecraft:overworld"}, {"dim": "Overworld"}, {"dim": ""}, {"dim": "../x"}, {"dim": ["overworld"]}):
            args = {"dim": "overworld", "x": "1", "z": "2", **bad}
            code, out = self.call("owner", "GET", "/api/map/height", args={k: v for k, v in args.items() if v is not None})
            self.assertEqual((code, out), (400, {"error": "Bad request.", "signin": {"state": "ok"}}), bad)
        self.assertEqual(self.asked, [])

    def test_another_worlds_heights_are_for_the_owner(self):
        self.assertEqual(self.get("moderator", world="second")[0], 403)
        self.assertEqual(self.get("owner", world="nope")[0], 404)
        self.assertEqual(self.get("owner", world="../x")[0], 404)
        self.assertEqual(self.asked, [])
        self.assertEqual(self.get("owner", world="second")[1], {"world": "second", "y": 74, "signin": {"state": "ok"}})
        self.assertEqual(self.asked, [("second", "overworld", -420, 330)])
        self.assertEqual(self.get("moderator", world="world")[1]["y"], 74)        # naming the current one is fine

    def test_the_answer_is_never_public_or_kept(self):
        def ask(path, args, email=OWNER_EMAIL, key=KEY):
            return self.main.page(FakeRequest("GET", path, key, gtoken=id_token(email=email) if email else None, args=args))
        _, code, want = ask("/api/map/waypoints", None)
        body, code, headers = ask("/api/map/height", {"dim": "overworld", "x": "1", "z": "2"})
        self.assertEqual((code, json.loads(body)["y"]), (200, 74))
        self.assertEqual(headers, want)                                           # the headers of every other JSON answer
        self.assertEqual(headers["Cache-Control"], "private, no-store")
        self.assertEqual(headers["Content-Type"].split(";")[0], "application/json")
        for args, email in (({"dim": "overworld", "x": "1", "z": "2"}, None), ({"dim": "x"}, OWNER_EMAIL)):   # a refusal the same
            _, code, headers = ask("/api/map/height", args, email)
            self.assertIn(code, (400, 403))
            self.assertEqual(headers["Cache-Control"], "private, no-store")
        unknown = ask("/api/no-such-route", None, key=None)
        self.assertEqual(ask("/api/map/height", {"dim": "overworld", "x": "1", "z": "2"}, key=None), unknown)   # no key: no such page
        self.assertEqual(ask("/api/map/height", {"dim": "overworld", "x": "1", "z": "2"}, key="wrong"), unknown)

    def test_without_a_map_there_is_no_height(self):
        del self.main.map_height                                                  # the real one, with no map set up
        self.start()
        self.assertFalse(self.main.map_ready())
        self.assertEqual(self.call("owner", "GET", "/api/map/height", args={"dim": "overworld", "x": "1", "z": "2"}),
                         (200, {"world": "world", "y": None, "signin": {"state": "ok"}}))
        self.assertIsNone(self.add("owner", "one")[1]["waypoint"]["y"])


# --------------------------------------------------------------------------------------------
# A world's presets: the owner's, in Server settings
# --------------------------------------------------------------------------------------------

OWN = [["cabin", "home", "normal", "{player}'s cabin"], ["farm", "skull", "prominent", "grinder"]]
DEFAULTS = [list(p) for p in waypoints.DEFAULT_PRESETS]


class Presets(PageBase):
    def presets(self, who, presets=OWN, name="world", **more):
        return self.call(who, "POST", "/api/world/presets", {"name": name, "presets": presets, **more})

    def worlds(self, out):
        return {w["name"]: w for w in out["worlds"]}

    def stored(self, world="world"):
        return self.cloud.compute.config()["worlds"][world].get("presets")

    def writes(self):
        return len([c for c in self.cloud.compute.calls if c[1] == "/setMetadata"])

    def test_the_owner_sets_a_worlds_presets(self):
        self.assertEqual(self.cloud.compute.config(), CONFIG)
        code, out = self.presets("owner")
        self.assertEqual((code, out["message"]), (200, "Presets saved. Waypoints that exist keep their icon and display."))
        self.assertEqual(self.stored(), OWN)
        w = self.worlds(out)
        self.assertEqual((w["world"]["presets"], w["world"]["presets_own"]), (OWN, True))
        self.assertEqual((w["second"]["presets"], w["second"]["presets_own"]), (DEFAULTS, False))   # each world has its own
        self.assertIsNone(self.stored("second"))
        # Nothing else in the settings changed.
        after = self.cloud.compute.config()
        self.assertEqual(after["rev"], CONFIG["rev"] + 1)
        del after["worlds"]["world"]["presets"]
        self.assertEqual({k: v for k, v in after.items() if k != "rev"}, {k: v for k, v in CONFIG.items() if k != "rev"})
        w = self.worlds(self.call("owner", "GET", "/api/status")[1])
        self.assertEqual((w["world"]["presets"], w["world"]["presets_own"]), (OWN, True))

    def test_what_is_stored_is_the_cleaned_list(self):
        code, out = self.presets("owner", [["spot", "pin", "normal", "  the   spot "], ("den", "home", "prominent", "{player}'s   den")])
        self.assertEqual((code, self.stored()), (200, [["spot", "pin", "normal", "the spot"], ["den", "home", "prominent", "{player}'s den"]]))
        self.assertEqual(self.presets("owner", [])[0], 200)                       # none at all is a choice too
        self.assertEqual(self.stored(), [])
        w = self.worlds(self.call("owner", "GET", "/api/status")[1])["world"]
        self.assertEqual((w["presets"], w["presets_own"]), ([], True))

    def test_null_goes_back_to_the_starting_ones(self):
        self.presets("owner")
        code, out = self.presets("owner", None)
        self.assertEqual(code, 200)
        self.assertNotIn("presets", self.cloud.compute.config()["worlds"]["world"])
        w = self.worlds(out)["world"]
        self.assertEqual((w["presets"], w["presets_own"]), (DEFAULTS, False))
        n = self.writes()
        code, out = self.presets("owner", None)                                   # already so: nothing is written
        self.assertEqual((code, out["message"], self.writes()), (200, "No change.", n))

    def test_exactly_the_starting_ones_stores_nothing(self):
        n = self.writes()
        for same in (DEFAULTS, [tuple(p) for p in DEFAULTS], waypoints.DEFAULT_PRESETS and [list(p) for p in waypoints.DEFAULT_PRESETS]):
            code, out = self.presets("owner", same)
            self.assertEqual((code, out["message"], self.writes()), (200, "No change.", n))
            self.assertFalse(self.worlds(out)["world"]["presets_own"])
        self.presets("owner")
        code, out = self.presets("owner", DEFAULTS)                               # back to them: the world's own list is dropped
        self.assertNotIn("presets", self.cloud.compute.config()["worlds"]["world"])
        self.assertFalse(self.worlds(out)["world"]["presets_own"])
        self.assertEqual(self.presets("owner", DEFAULTS[::-1])[0], 200)           # another order is another list
        self.assertEqual(self.stored(), DEFAULTS[::-1])

    def test_the_same_list_again_writes_nothing(self):
        self.presets("owner")
        n = self.writes()
        code, out = self.presets("owner")
        self.assertEqual((code, out["message"], self.writes()), (200, "No change.", n))

    def test_only_the_owner(self):
        before = self.cloud.compute.config()
        for who in ("friend", "stranger", "moderator"):
            for presets in (OWN, None, [], "x"):
                code, out = self.presets(who, presets)
                self.assertEqual((code, out["error"]), (403, "Only the owner can change a world's waypoint presets."), who)
                self.assertNotIn("worlds", out)
        self.assertEqual((self.cloud.compute.config(), self.writes()), (before, 0))
        self.main.SEED_KEYS = frozenset()
        expired = id_token(email=OWNER_EMAIL, exp=now() - 100)
        out, code, _ = self.main.page(FakeRequest("POST", "/api/world/presets", KEY, {"name": "world", "presets": OWN}, gtoken=expired))
        self.assertEqual(code, 403)                                               # the owner's sign-in ran out
        self.assertEqual(self.cloud.compute.config(), before)

    def test_a_list_that_is_not_valid_is_refused_whole(self):
        before = self.cloud.compute.config()
        for bad in Rules.BAD_PRESETS:
            if bad is None:
                continue   # null is "the starting ones"
            code, out = self.presets("owner", bad)
            small = len(json.dumps(bad)) < 1000                                   # a body too big to read is refused before this
            self.assertEqual((code, out["error"]), (400, waypoints.PRESET_RULES if small else "Bad request."), repr(bad)[:80])
            code, out = self.presets("owner", DEFAULTS[:2] + bad if isinstance(bad, list) else bad)
            self.assertEqual(code, 400, repr(bad)[:80])
        self.assertEqual((self.cloud.compute.config(), self.writes()), (before, 0))
        self.assertTrue(waypoints.PRESET_RULES.isascii())
        for part in ("1 to 12", "big or normal", "1 to 20", "{player}'s", "At most 12"):
            self.assertIn(part, waypoints.PRESET_RULES)

    def test_which_world(self):
        for bad in (None, 7, "", "World", "../x", "a" * 40, ["world"], "wor ld"):
            code, out = self.presets("owner", name=bad)
            self.assertEqual((code, out["error"]), (400, "That's not a valid world name."), repr(bad))
        code, out = self.presets("owner", name="nope")
        self.assertEqual((code, out["error"]), (404, "There's no world with that name."))
        self.assertEqual(self.writes(), 0)
        self.assertEqual(self.presets("owner", name="second")[0], 200)            # not only the current one
        self.assertEqual((self.stored("second"), self.stored("world")), (OWN, None))

    def test_a_rename_and_other_settings_changes_keep_the_presets(self):
        self.presets("owner")
        self.presets("owner", OWN[:1], name="second")
        self.assertEqual(self.call("moderator", "POST", "/api/world/rename", {"name": "world", "title": "Dragon Land"})[0], 200)
        self.assertEqual(self.call("owner", "POST", "/api/players", {"action": "add", "name": "NewPlayer", "verify": False})[0], 200)
        self.assertEqual(self.call("moderator", "POST", "/api/world/rename", {"name": "second", "title": ""})[0], 200)
        cfg = self.cloud.compute.config()
        self.assertEqual((cfg["worlds"]["world"]["presets"], cfg["worlds"]["world"]["title"], cfg["worlds"]["second"]["presets"]),
                         (OWN, "Dragon Land", OWN[:1]))
        self.presets("owner", None)                                               # and a reset keeps the title
        self.assertEqual(self.cloud.compute.config()["worlds"]["world"].get("title"), "Dragon Land")

    def test_presets_change_no_waypoint_that_exists(self):
        self.cloud.game = game_doc(row("g0000000a", "home", icon="home", display="prominent", auto=1), G2)
        self.add("owner", "town", icon="home")
        before = self.list("owner")["waypoints"]
        files = json.dumps(self.cloud.objects)
        self.presets("owner", [["home", "skull", "normal", "grave"]])
        self.assertEqual(self.list("owner")["waypoints"], before)
        self.assertEqual(json.dumps(self.cloud.objects), files)
        self.assertEqual(self.cloud.meta(), {"v": 1, "worlds": {"world": {"gone": [], "pins": 1, "since": 0}}})

    def test_only_the_owner_is_sent_the_presets(self):
        secret = [["zzcabin", "home", "normal", "{player}'s zzhut"]]
        self.presets("owner", secret)
        for who in ("friend", "stranger", "moderator"):
            for method, path in (("GET", "/api/status"), ("GET", "/api/map/waypoints"), ("GET", "/api/map")):
                code, out = self.call(who, method, path)
                text = json.dumps(out)
                self.assertEqual(code, 200)
                for word in ("zzcabin", "zzhut", "presets", "{player}"):
                    self.assertNotIn(word, text, (who, path))
        st = self.call("moderator", "GET", "/api/status")[1]
        self.assertEqual([sorted(w) for w in st["worlds"]], [["name", "played", "title"]] * 2)
        self.assertNotIn("worlds", self.call("friend", "GET", "/api/status")[1])
        self.assertIn("zzcabin", json.dumps(self.call("owner", "GET", "/api/status")[1]))

    def test_the_settings_keep_valid_presets_and_drop_others_on_both_sides(self):
        a = load_agent()
        base = dict(CONFIG["worlds"]["world"])
        for given, want in Rules.GOOD_PRESETS:
            want = [list(p) for p in given] if want is None else want
            for clean in (self.main.clean_world, a.clean_world):
                self.assertEqual(clean(dict(base, presets=given))["presets"], want, given)
        for bad in Rules.BAD_PRESETS:
            for clean in (self.main.clean_world, a.clean_world):
                got = clean(dict(base, presets=bad))
                self.assertEqual(got, clean(base), repr(bad)[:80])                # only dropped: the world is still a world
                self.assertNotIn("presets", got)
        self.assertNotIn("presets", self.main.clean_world(base))
        self.assertNotIn("presets", a.clean_world(base))
        # Stored settings with a list that isn't valid: the world has the starting ones, for everyone.
        self.set_config(lambda cfg: cfg["worlds"]["world"].update(presets=[["big", "home", "normal", "<b>"]]))
        w = self.worlds(self.call("owner", "GET", "/api/status")[1])["world"]
        self.assertEqual((w["presets"], w["presets_own"]), (DEFAULTS, False))
        self.assertNotIn("<b>", json.dumps(self.call("owner", "GET", "/api/status")[1]))

    def test_the_agent_uses_what_the_owner_set(self):
        self.presets("owner")
        a = load_agent()
        attrs = {i["key"]: i["value"] for i in self.cloud.compute.inst["metadata"]["items"]}
        cfg = a.load_cfg(attrs)
        self.assertEqual(a.world_settings(cfg, "world")["presets"], OWN)
        self.assertNotIn("presets", a.world_settings(cfg, "second"))
        self.assertNotIn("presets", a.world_settings(cfg, "no-such-world"))
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        a.RUN_DIR = tmp.name
        a.put_guest = lambda key, value, timeout=10: True
        book = a.WaypointBook(os.path.join(tmp.name, "wp"))
        book.sync(attrs, cfg, {"world": "world", "rev": 4, "players": PLAYERS})
        self.assertEqual(book.presets, OWN)
        book.sync(attrs, cfg, {"world": "second", "rev": 4, "players": PLAYERS})   # after a switch: that world's
        self.assertEqual(book.presets, DEFAULTS)


# --------------------------------------------------------------------------------------------
# Privacy: where somebody lives is not shown to friends who may not see names
# --------------------------------------------------------------------------------------------

class HomesAndNames(PageBase):
    T = 1700000500
    ROWS = [
        row("g00000001", "home", by="mossy_fox", icon="home", display="prominent", auto=1, at=1700000001),        # !home
        row("g00000002", "Beach house", by="mossy_fox", icon="home", at=1700000002),                              # a named home
        row("g00000003", "pin", by="mossy_fox", auto=1, at=1700000003),                                           # !save
        row("g00000004", "wheat", by="kettle99", icon="farm", at=1700000004),                # the page made it a home (waiting)
        row("g00000005", "star", by="kettle99", icon="star", auto=1, at=1700000005),                              # !save +star
        row("g00000006", "old place", by="kettle99", icon="home", at=1700000006),            # the page made it a star (waiting)
        row("g00000007", "hut", by="Tindra", icon="home", edited=T, at=1700000007),          # a change the maker undid: a home again
        row("g00000008", "home 2", by="Tindra", icon="pin", auto=1, edited=T, at=1700000008),   # !home, later +pin: no home icon
        row("g00000009", "mine", by="Tindra", icon="mine", display="prominent", at=1700000009),
    ]
    PAGE = {"v": 1, "world": "world", "gone": {},
            "pins": [["p0000000a", "town hall", "owner", "overworld", 1, None, 2, 1700000010, "home", "prominent"],
                     ["p0000000b", "swamp hut", "moderator", "overworld", 1, None, 2, 1700000011, "pin", "normal"],
                     ["p0000000c", "old pin", "moderator", "overworld", 1, None, 2, 1700000012]],
            "edits": {"g00000004": ["home", "normal", T], "g00000006": ["star", "normal", T],
                      "g00000007": ["star", "normal", T], "g00000008": ["home", "normal", T - 1]}}
    MAKERS = ("mossy_fox", "kettle99", "tindra")
    ALL = ["mossy_fox's home", "Beach house", "mossy_fox's pin", "wheat", "kettle99's star", "old place", "hut", "Tindra's home 2",
           "mine", "town hall", "swamp hut", "old pin"]
    HOMES = {"mossy_fox's home", "Beach house", "wheat", "hut", "town hall"}
    # What a friend who may not see names is sent: no home, and no maker in any name.
    HIDDEN = [("pin", "pin"), ("star", "star"), ("old place", "star"), ("home 2", "pin"), ("mine", "mine"), ("swamp hut", "pin"),
              ("old pin", "pin")]

    def begin(self, setting, status="RUNNING"):
        self.start(status=status, SHOW_ONLINE_NAMES_TO_FRIENDS=setting)
        self.addCleanup(os.environ.pop, "SHOW_ONLINE_NAMES_TO_FRIENDS", None)
        if status == "RUNNING":
            self.cloud.game = game_doc(*self.ROWS)
        else:
            self.cloud.objects["maps/world/waypoints-game.json"] = game_doc(*self.ROWS, at=1700000900)
        self.cloud.objects["maps/world/waypoints-page.json"] = json.loads(json.dumps(self.PAGE))

    def check_hidden(self, out, who):
        self.assertEqual([(w["name"], w["icon"]) for w in out["waypoints"]], self.HIDDEN, who)
        text = json.dumps(out).lower()
        for maker in self.MAKERS:
            self.assertNotIn(maker, text, who)                                    # nowhere in the answer, in any field
        self.assertNotIn('"home"', text)                                          # no home icon, and no waypoint named just "home"
        self.assertEqual({w["by"] for w in out["waypoints"] if w["via"] == "game"}, {None}, who)
        self.assertEqual({w["by"] for w in out["waypoints"] if w["via"] == "page"}, {"a moderator"}, who)
        for w in out["waypoints"]:
            self.assertNotEqual(w["icon"], "home")
            self.assertFalse(w["removable"] or w["editable"])

    def test_with_names_hidden_a_friend_is_sent_no_home_and_no_makers_name(self):
        self.begin("false")
        self.assertFalse(self.main.SHOW_ONLINE_NAMES)
        for who in ("friend", "stranger"):
            self.check_hidden(self.list(who), who)
        self.assertEqual(self.cloud.writes, [])

    def test_the_owner_and_moderators_still_see_everything(self):
        self.begin("false")
        for who in ("owner", "moderator"):
            out = self.list(who)
            self.assertEqual(self.names(out), self.ALL, who)
            self.assertEqual({w["name"] for w in out["waypoints"] if w["icon"] == "home"}, self.HOMES, who)
            by = {w["name"]: w["by"] for w in out["waypoints"]}
            self.assertEqual((by["mossy_fox's home"], by["wheat"], by["hut"], by["town hall"]), ("mossy_fox", "kettle99", "Tindra", "the owner"))

    def test_with_names_shown_a_friend_sees_homes_and_whose_they_are(self):
        self.begin("true")
        for who in ("friend", "stranger", "moderator", "owner"):
            out = self.list(who)
            self.assertEqual(self.names(out), self.ALL, who)
            self.assertEqual({w["name"] for w in out["waypoints"] if w["icon"] == "home"}, self.HOMES, who)
            self.assertEqual(out["waypoints"][0]["by"], "mossy_fox")

    def test_the_saved_copy_is_treated_the_same_while_the_vm_is_off(self):
        self.begin("false", status="TERMINATED")
        self.check_hidden(self.list("friend"), "friend")
        self.assertEqual(self.names(self.list("owner")), self.ALL)

    def test_what_staff_do_never_reaches_a_friend_through_the_answer_to_someone_else(self):
        self.begin("false")
        # A moderator makes a waypoint a home: it goes from the friend's list at once.
        self.assertEqual(self.edit("moderator", "g00000009", icon="home")[0], 200)
        self.assertNotIn("mine", self.names(self.list("friend")))
        # And back: it is shown again, still without its maker.
        self.assertEqual(self.edit("moderator", "g00000009", icon="gem")[0], 200)
        got = {w["name"]: w for w in self.list("friend")["waypoints"]}["mine"]
        self.assertEqual((got["icon"], got["by"]), ("gem", None))
        # A pin dropped with the home icon is hidden too, and one changed to it.
        self.assertEqual(self.add("owner", "my place", icon="home")[0], 200)
        self.assertEqual(self.edit("owner", "p0000000b", icon="home")[0], 200)
        names = self.names(self.list("friend"))
        self.assertNotIn("my place", names)
        self.assertNotIn("swamp hut", names)
        text = json.dumps(self.list("friend")).lower()
        for maker in self.MAKERS:
            self.assertNotIn(maker, text)

    def test_the_rule_in_one_place(self):
        game = waypoints.clean_game(game_doc(*self.ROWS))["list"]
        page = waypoints.clean_page(self.PAGE)
        hidden = waypoints.merged(game, page, False, names=False)
        self.assertEqual([(w["name"], w["icon"]) for w in hidden], self.HIDDEN)
        self.assertEqual([w["name"] for w in waypoints.merged(game, page, False)], self.ALL)
        self.assertEqual([w["name"] for w in waypoints.merged(game, page, False, names=True)], self.ALL)
        for w in hidden:
            self.assertEqual(set(w), {"id", "name", "icon", "display", "by", "via", "role", "dim", "x", "y", "z", "ysrc", "at",
                                      "removable", "editable"})
        # Every icon but the home is shown to everyone.
        for icon in waypoints.ICONS:
            got = waypoints.merged(waypoints.clean_game(game_doc(row("g0000000a", "x", icon=icon)))["list"], waypoints.empty_page(),
                                   False, names=False)
            self.assertEqual(len(got), 0 if icon == "home" else 1, icon)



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
                                              {"v": 1, "world": "world", "at": self.cloud.game["at"], "list": [NEW1]}})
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

    def test_a_home_saved_in_the_game_changed_on_the_page_and_changed_back_by_its_maker(self):
        a = load_agent()
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        a.RUN_DIR = tmp.name
        told = []

        class R:
            returncode, stderr = 0, ""

            def __init__(self, out):
                self.stdout = out

        def run(args, timeout=120):
            if args[4] == "tellraw":
                told.append(json.loads(args[6])["text"])
                return R("")
            return R(f'{args[7]} has the following entity data: ' + ('"minecraft:overworld"' if args[8] == "Dimension" else "[-50.5d, 118.0d, -230.3d]"))
        a.run = run
        a.put_guest = lambda key, value, timeout=10: setattr(self.cloud, "game", json.loads(json.dumps(value))) or True
        book = a.WaypointBook(os.path.join(tmp.name, "wp"))
        clock = [100.0]

        def agent_tick():
            attrs = {i["key"]: i["value"] for i in self.cloud.compute.inst["metadata"]["items"]}
            book.published = 0
            book.sync(attrs, a.load_cfg(attrs), {"world": "world", "rev": 3, "players": PLAYERS})

        def say(player, text):
            clock[0] += 60
            book.handle_line(HEADS[0] + f"<{player}> {text}", clock[0])
            return told[-1]
        agent_tick()
        self.assertIn("(home, big)", say("mossy_fox", "!home"))
        say("Tindra", "!save old oak +tree")
        out = self.list("moderator")
        self.assertEqual(self.looks(out), {"mossy_fox's home": ("home", "prominent"), "old oak": ("tree", "normal")})
        home = out["waypoints"][0]["id"]
        # A moderator makes it a plain star on the page: shown at once, and the game hears of it.
        self.assertEqual(self.edit("moderator", home, icon="star", display="normal")[0], 200)
        self.assertEqual(self.looks(self.list("friend"))["mossy_fox's home"], ("star", "normal"))
        self.assertEqual(book.rows[0][8:10], ["home", "prominent"])               # not yet
        agent_tick()
        stamp = self.page_file()["edits"][home][2]
        self.assertEqual(book.rows[0][8:], ["star", "normal", 1, stamp])
        self.assertEqual(say("mossy_fox", "!waypoints"), "[Map] Yours: mossy_fox's home [star]. 2 on this world.")
        out = self.list("friend")
        self.assertEqual((self.looks(out)["mossy_fox's home"], out["live"]), (("star", "normal"), True))
        self.assertEqual(self.cloud.meta(), {"v": 1, "worlds": {}})                # written: the page asks for nothing more
        # The maker changes it back in the game; the page's old change does not come back.
        self.assertEqual(say("mossy_fox", "!wp home +home"), '[Map] "mossy_fox\'s home" now has the home icon and is shown big.')
        for _ in range(3):
            agent_tick()
            self.assertEqual(self.looks(self.list("friend"))["mossy_fox's home"], ("home", "prominent"))
        self.assertEqual(self.add("owner", "meeting point", icon="heart")[0], 200)   # the next change tidies the page file
        self.assertEqual(self.page_file()["edits"], {})
        agent_tick()
        self.assertEqual((book.rows[0][8:11], book.pins), (["home", "prominent", 1], 1))
        self.assertGreater(book.rows[0][11], stamp)                                # the maker's change is the later one
        # The owner renames what +home means; nothing that exists changes, and the next !home uses it.
        code, _ = self.call("owner", "POST", "/api/world/presets", {"name": "world", "presets": [["home", "base", "normal", "{player}'s camp"]]})
        self.assertEqual(code, 200)
        agent_tick()
        self.assertEqual(say("Tindra", "!home"), '[Map] Saved "Tindra\'s camp" (base) at -51, 118, -231 in the Overworld. 2 of 100.')
        self.assertEqual(self.looks(self.list("owner")), {"mossy_fox's home": ("home", "prominent"), "old oak": ("tree", "normal"),
                                                          "meeting point": ("heart", "normal"), "Tindra's camp": ("base", "normal")})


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
                      "/api/map/waypoints", "show_online_names_to_friends", "`waypoints.add`",
                      "!home", "!wp", "+home", "+big", "/api/map/waypoints/edit", "/api/map/height", "/api/world/presets",
                      "`waypoints.edit`", "`waypoints.presets.set`"):
            self.assertIn(words, docs)
        ops = self.read(os.path.join("docs", "OPERATIONS.md"))
        self.assertIn("## Waypoints", ops)
        for cmd in ("!save", "!home", "!wp", "!unsave", "!waypoints"):          # the runbook has the whole command list
            self.assertIn(cmd, ops.split("## Waypoints", 1)[1])
        # The README names the commands in a few lines and points at the runbook for the rest.
        readme = self.read("README.md")
        self.assertIn("docs/OPERATIONS.md#waypoints", readme)
        for cmd in ("!save", "!home", "!wp", "!unsave", "!waypoints"):
            self.assertIn(cmd, readme)
        self.assertLessEqual(len([line for line in readme.replace("docs/OPERATIONS.md#waypoints", "").split("\n") if "aypoint" in line]), 4)


if __name__ == "__main__":
    unittest.main()
