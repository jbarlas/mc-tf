"""The World map's tools: Go to and Find nearest (maptools.js run with node; map.js, index.html
and app.css read). Find nearest looks only through real things the visitor is already shown:
waypoints, portals built, world spawn, players (where positions are shown to them) and beds (the
owner and moderators). Nothing in it reads a seed. Everything here is invented data."""
import json
import os
import re
import shutil
import subprocess
import sys
import unittest

from helpers import ROOT, load_main

STATIC = os.path.join(ROOT, "functions", "static")
NODE = shutil.which("node")


def read(name):
    with open(os.path.join(STATIC, name), encoding="utf-8") as f:
        return f.read()


def code(src):
    """A script without its // comments (they may name what the code must not do)."""
    return "\n".join(line for line in (re.sub(r"\s//\s.*$", "", l) for l in src.splitlines()) if not line.lstrip().startswith("//"))


def run(expr):
    src = read("maptools.js") + read("mapview.js").replace('"use strict";', "") + "\nprocess.stdout.write(JSON.stringify(" + expr + "));"
    out = subprocess.run([NODE, "-e", src], capture_output=True, text=True, timeout=30)
    if out.returncode:
        raise AssertionError(out.stderr)
    return json.loads(out.stdout)


def kinds(dim, perms):
    return run("mapFindKinds(mapLayersFor(%s, (p) => %s.includes(p))).map((k) => k.label)" % (json.dumps(dim), json.dumps(perms)))


@unittest.skipUnless(NODE, "node is not installed")
class WhatCanBeLookedFor(unittest.TestCase):
    def test_only_what_the_visitor_is_already_shown(self):
        staff = ["map.view", "map.positions", "map.beds"]
        self.assertEqual(kinds("over", staff), ["Player", "World spawn", "Portal built", "Waypoint", "Player's bed", "Other bed"])
        # A friend where positions are not shown to friends: no Player kind, and never a Bed.
        self.assertEqual(kinds("over", ["map.view"]), ["World spawn", "Portal built", "Waypoint"])
        # A friend where they are shown (show_positions_to_friends): players, still no beds.
        self.assertEqual(kinds("over", ["map.view", "map.positions"]), ["Player", "World spawn", "Portal built", "Waypoint"])
        # Only what can be in a dimension.
        self.assertEqual(kinds("nether", staff), ["Player", "Portal built", "Waypoint"])
        self.assertEqual(kinds("end", staff), ["Player", "Waypoint"])

    def test_the_kinds_are_the_servers_permissions(self):
        # The page hides a kind by the same permission the server uses to leave the data out.
        main = load_main()
        self.assertEqual(run("MAP_LAYERS.filter((l) => l.perm).map((l) => [l.id, l.perm])"), [["players", "map.positions"], ["beds", "map.beds"], ["allbeds", "map.beds"]])
        for perm in ("map.positions", "map.beds"):
            self.assertIn(perm, main.PERMS)
            self.assertFalse(main.may("friend", perm), perm)
        self.assertTrue(main.may("friend", "map.positions", {"v": 1, "positions_to_friends": True}))      # Server settings > Map

    def test_real_things_only(self):
        # Every kind is a layer of the Explored group; none is a tool, and nothing is predicted.
        self.assertEqual(run("Object.keys(MAP_FIND_KINDS).map((id) => MAP_LAYERS.find((l) => l.id === id).group)"), ["real"] * 6)
        self.assertEqual(run("Object.keys(MAP_FIND_KINDS)"), ["players", "spawn", "portals", "waypoints", "beds", "allbeds"])
        self.assertNotIn("terrain", run("Object.keys(MAP_FIND_KINDS)"))
        # Predicted kinds are not in this table. Where a world has a Predicted group the screen adds
        # them after these, each marked "(predicted)" (tests/test_mappred.py); that search asks the
        # server for one thing more, the seed. The search for a real thing asks for nothing.
        self.assertEqual([k for k in run("mapFindKinds(MAP_LAYERS).map((k) => k.label)") if "predict" in k.lower()], [])
        real = code(read("map.js")).split("  function findNearest() {")[1].split("\n  }\n")[0]
        self.assertNotRegex(real.split("finding++;")[1], r"(?i)seed|pred|/api/|call\(")
        self.assertEqual(code(read("map.js")).count("/api/"), 8)       # the seven there were, and the seed's


@unittest.skipUnless(NODE, "node is not installed")
class FindNearest(unittest.TestCase):
    MAP = {"spawn": {"x": 8, "y": 64, "z": -24}, "markers": {"over": {"portals": [[100, 64, 0], [-30, 70, 40]], "beds": [[9, 64, -24], [500, 64, 500]]}, "nether": {"portals": [[12, 60, 0]]}}}
    WPS = [{"id": "a", "name": "Far farm", "dim": "over", "x": 900, "z": 0, "icon": "farm", "display": "normal"},
           {"id": "b", "name": "Town hall", "dim": "over", "x": 20, "z": -40, "icon": "village", "display": "prominent"},
           {"id": "c", "name": "Nether hub", "dim": "nether", "x": 1, "z": 1, "icon": "portal", "display": "normal"}]
    PLAYERS = [{"name": "ann", "dim": "over", "x": 40, "z": -60}, {"name": "bo", "dim": "over", "x": 41, "z": -60}, {"name": "cy", "dim": "nether", "x": 0, "z": 0}]

    def find(self, kind, o, dim="over", wps=None, players=None):
        return run("(() => { const o = %s, h = mapNearestOf(mapMarkers(%s, %s, new Set([%s]), %s, %s), o); return h && [h.m.id, h.m.name, h.d, mapFoundText(h.m, o, h.d)]; })()"
                   % (json.dumps(o), json.dumps(self.MAP), json.dumps(dim), json.dumps(kind), json.dumps(self.PLAYERS if players is None else players), json.dumps(self.WPS if wps is None else wps)))

    def test_the_nearest_of_a_kind_in_this_dimension(self):
        spawn = {"x": 8, "z": -24, "name": "World spawn"}
        self.assertEqual(self.find("waypoints", spawn)[:2], ["w:b", "Town hall"])
        self.assertEqual(self.find("waypoints", {"x": 800, "z": 0, "name": "x"})[:2], ["w:a", "Far farm"])
        self.assertEqual(self.find("waypoints", spawn, dim="nether")[:2], ["w:c", "Nether hub"])      # only this dimension's
        self.assertIsNone(self.find("waypoints", spawn, dim="end"))
        self.assertEqual(self.find("portals", spawn)[1], "Portal at -30, 40")
        self.assertEqual(self.find("beds", spawn)[2], 1)
        self.assertEqual(self.find("spawn", {"x": 8, "z": -124, "name": "x"}), ["spawn", "World spawn", 100, "World spawn: 100 blocks S of x, at X 8, Z -24."])
        self.assertIsNone(self.find("spawn", spawn, dim="nether"))

    def test_standing_on_it_is_not_an_answer(self):
        # From world spawn, the nearest world spawn is nothing; from a player, the nearest player is somebody else.
        self.assertIsNone(self.find("spawn", {"x": 8, "z": -24, "name": "World spawn"}))
        self.assertEqual(self.find("players", {"x": 40, "z": -60, "name": "ann"})[:3], ["p:bo", "bo", 1])
        self.assertIsNone(self.find("players", {"x": 40, "z": -60, "name": "ann"}, players=self.PLAYERS[:1]))

    def test_what_is_not_given_cannot_be_found(self):
        # The search is over what the page holds. No positions (a friend): no player. A waypoint
        # the server left out (a home, when names are hidden) is simply not in the list.
        self.assertIsNone(self.find("players", {"x": 0, "z": 0, "name": "x"}, players=[]))
        homes = [{"id": "h", "name": "home", "dim": "over", "x": 1, "z": 1, "icon": "home", "display": "normal"}]
        self.assertEqual(self.find("waypoints", {"x": 0, "z": 0, "name": "x"}, wps=homes + self.WPS)[0], "w:h")
        self.assertEqual(self.find("waypoints", {"x": 0, "z": 0, "name": "x"}, wps=self.WPS)[0], "w:b")
        # The server's side of that: tests/test_waypoints.py (HIDDEN_ICON is never sent to such a friend).
        sys.path.insert(0, os.path.join(ROOT, "functions"))
        import waypoints
        self.assertEqual(waypoints.HIDDEN_ICON, "home")
        # And the viewer's own filters count: map.js searches the waypoints that pass them.
        self.assertIn("mapNearestOf(mapMarkers(map, dim, new Set([kind]), players(), wps.filter(seen)), o)", code(read("map.js")))

    def test_the_words(self):
        self.assertEqual(self.find("waypoints", {"x": 1220, "z": -1240, "name": "the middle of the map"})[3], "Far farm: 1,281 blocks S of the middle of the map, at X 900, Z 0.")
        self.assertEqual(run("[MAP_FIND_NONE, MAP_MIDDLE, MAP_FIND_HINT]"),
                         ["None of those in this dimension.", "the middle of the map", "Measured from \u201cMeasure from\u201d above, or from the middle of the map."])
        # A name is data: it goes into the line as it is, and the line goes on the page as text.
        odd = [{"id": "x", "name": "<b>x</b>", "dim": "over", "x": 3, "z": 4, "icon": "pin", "display": "normal"}]
        self.assertEqual(self.find("waypoints", {"x": 0, "z": 0, "name": "o"}, wps=odd)[3], "<b>x</b>: 5 blocks SE of o, at X 3, Z 4.")


@unittest.skipUnless(NODE, "node is not installed")
class GoTo(unittest.TestCase):
    def test_whole_numbers_kept_on_the_map(self):
        got = run('[["12", "-7"], [" +40 ", "0"], ["30000000", "-30000000"], ["30000001", "5"], ["99999999", "-99999999"], ["1.5", "2"], ["", "3"], ["1e3", "2"], ["123456789", "0"], ["x", "1"]]'
                  ".map(([x, z]) => { const g = mapGoTo(x, z); return g && [g.p.x, g.p.z, g.clamped, mapGoText(g)]; })")
        self.assertEqual(got, [[12, -7, False, "At X 12, Z -7."], [40, 0, False, "At X 40, Z 0."], [30000000, -30000000, False, "At X 30000000, Z -30000000."],
                               [30000000, 5, True, "At X 30000000, Z 5. The map ends there."],
                               [30000000, -30000000, True, "At X 30000000, Z -30000000. The map ends there."], None, None, None, None, None])
        self.assertEqual(run("MAP_EDGE"), 30000000)
        self.assertIn("v: V, min: MAP_MIN_S, max: MAP_MAX_S, edge: MAP_EDGE,", read("map.js"))     # the same edge as dragging has


class TheScreen(unittest.TestCase):
    def setUp(self):
        self.js, self.html, self.css = code(read("map.js")), read("index.html"), read("app.css")

    def test_the_boxes_are_in_the_menu_under_the_groups(self):
        panel = self.html[self.html.index('id="mmPanel"'):self.html.index('id="mmMap"')]
        self.assertLess(panel.index('id="mmGroups"'), panel.index('id="mmTools"'))
        self.assertLess(panel.index('id="mmTools"'), panel.index('class="mm-key"'))
        for part in ('<label for="mmGoX">Go to</label>', 'id="mmGoX" maxlength="9" inputmode="text" autocomplete="off" spellcheck="false" placeholder="X" aria-label="X"',
                     'id="mmGoZ" maxlength="9" inputmode="text" autocomplete="off" spellcheck="false" placeholder="Z" aria-label="Z"', '<button class="btn mm-btn" id="mmGoBtn" type="button">Go</button>',
                     '<label for="mmFindSel">Find nearest</label>', '<select class="inp" id="mmFindSel" aria-label="Find nearest"></select>', '<button class="btn mm-btn" id="mmFindBtn" type="button">Find</button>',
                     '<p class="mm-note mm-found" id="mmFound" role="status"></p>'):
            self.assertIn(part, panel)
        self.assertNotIn("<form", panel)
        # Tools is the last group, so the boxes sit under its rows; folded with it, and not there without a map.
        self.assertEqual(json.loads(subprocess.run([NODE, "-e", read("maptools.js") + "process.stdout.write(JSON.stringify(MAP_GROUPS[MAP_GROUPS.length - 1]))"], capture_output=True, text=True, check=True).stdout), ["tool", "Tools"])
        self.assertIn('setCls($("mmTools"), "hide", !map || prefs.groups.tool === false);', self.js)
        self.assertIn(".mm.is-phone .mm-findrow .inp { min-height: 40px; }", self.css)      # finger-sized on a phone, like the rows

    def test_an_answer(self):
        # Finding switches the layer on, picks the marker (a waypoint's card opens) and moves the map as the seed viewer does.
        self.assertIn("if (!on.has(kind)) { on.add(kind); savePrefs(); }", self.js)
        self.assertIn('target = { x: m.x, z: m.z, name: m.name, id: m.id }; pop = kind === "waypoints" ? m.id : null;', self.js)
        self.assertIn("const c = mapFindCentre(o, m, s, W, H); cx = c.x; cz = c.z; remember();", self.js)
        # It measures from "Measure from", or from the middle of the map when that start has no place here.
        self.assertIn("const o = mapOriginPos(origin, dim, players(), map.spawn, point) || { x: Math.round(cx), z: Math.round(cz), name: MAP_MIDDLE };", self.js)
        # A kind this visitor is not offered is not searched, whatever the box holds.
        self.assertIn("if (!map || !mapFindKinds(layers()).some((k) => k.id === kind)) return;", self.js)
        # Go to marks the place: the start when measuring from a clicked point, else where to.
        self.assertIn('if (origin === "point") { point = { x: cx, z: cz }; target = null; }', self.js)
        self.assertIn('else target = { x: cx, z: cz, name: mapPointName(go.p), id: "pt" };', self.js)
        # On a phone the sheet is put away for an answer, which is then said over the map; a refusal leaves it open.
        self.assertIn("if (answer && PHONE_MAP.matches && prefs.menu) { setMenu(false); said(text); }", self.js)
        self.assertIn("if (!go) { told(MAP_GO_RULE); return; }", self.js)
        self.assertIn("if (!hit) { told(MAP_FIND_NONE); return; }", self.js)
        # What was said belongs to a dimension and a world.
        self.assertEqual(self.js.count('toldText = "";'), 3)       # where it starts, a new dimension, a new world
        self.assertIn('setText($("mmFound"), toldText || MAP_FIND_HINT);', self.js)


class MeasureMode(unittest.TestCase):
    """Measuring is something you switch on. Until then a press on either map only picks a marker."""

    def setUp(self):
        self.js, self.seed, self.html, self.seed_html = code(read("map.js")), read("seed.js"), read("index.html"), read("seed.html")

    @unittest.skipUnless(NODE, "node is not installed")
    def test_the_hint(self):
        got = run('[mapMeasureHint(false, ""), mapMeasureHint(true, ""), mapMeasureHint(false, "World spawn"), mapMeasureHint(true, "X 0, Z 0")]')
        self.assertEqual(got, ["Click two points \u00b7 Esc to finish", "Tap two points \u00b7 Measure again to finish",
                               "Click a place to measure from World spawn \u00b7 Esc to finish", "Tap a place to measure from X 0, Z 0 \u00b7 Measure again to finish"])
        self.assertEqual(read("mapview.js").count("function mapMeasureHint("), 1)          # one wording for both maps
        self.assertIn("mapMeasureHint(PHONE_MAP.matches, o ? o.name : \"\")", self.js)
        self.assertIn("mapMeasureHint(CLICK === \"Tap\", o ? o.name : \"\")", self.seed)

    def test_a_button_that_says_whether_it_is_pressed(self):
        self.assertIn('<button class="btn mm-btn" id="mmMeasBtn" type="button" aria-pressed="false">Measure</button>', self.html)
        self.assertIn('<button class="btn sm" id="measBtn" type="button" aria-pressed="false">Measure</button>', self.seed_html)
        self.assertIn('$("mmMeasBtn").setAttribute("aria-pressed", measuring ? "true" : "false");', self.js)
        self.assertIn('$("measBtn").setAttribute("aria-pressed", S.measure ? "true" : "false");', self.seed)
        self.assertIn('$("mmMeasBtn").onclick = () => setMeasure(!measuring);', self.js)
        self.assertIn('$("measBtn").addEventListener("click", function () { setMeasure(!S.measure); });', self.seed)
        # pressed in like any pressed button on the page, and the hint is read out
        self.assertIn('.btn[aria-pressed="true"], .btn[aria-selected="true"] { color: #ffffa0;', read("app.css"))
        self.assertIn('.btn[aria-pressed="true"], .mm-menubtn[aria-expanded="true"] { color: var(--sel);', read("seed.css"))
        self.assertIn('<div class="mm-pinhint hide" id="mmMeasHint" role="status"><b id="mmMeasWords"></b></div>', self.html)
        self.assertIn('id="measure" role="status"', self.seed_html)

    def test_off_until_asked_for(self):
        self.assertIn("let measuring = false, went = null;", self.js)
        self.assertIn("measure: false,", self.seed)
        self.assertNotIn("mc-map-measure", self.js)                    # and never remembered: each visit starts with it off

    def test_a_press_measures_only_while_it_is_on(self):
        click = self.js[self.js.index("  function click(q) {"):self.js.index("  function clearMeasure()")]
        off = click[click.index("if (!measuring) {"):click.index("draw(); return;\n    }") + 20]
        # Off: the marker under the press is picked (a waypoint's card opens); no start point, no clicked point.
        self.assertIn("target = near ? { x: near.m.x, z: near.m.z, name: near.m.name, id: near.m.id, pred: !!near.m.pred } : null;", off)
        self.assertIn('pop = near && near.m.layer === "waypoints" ? near.m.id : null;', off)
        self.assertNotRegex(off, r"\bpoint\b")
        self.assertLess(click.index("if (!measuring) {"), click.index('if (origin === "point" && hits(point))'))
        self.assertLess(click.index("if (pin) {"), click.index("if (!measuring) {"))               # dropping a pin still comes first
        # Nothing of a measurement is drawn or said unless it is on.
        self.assertIn("if (measuring && o && target) {", self.js)
        self.assertIn('[measuring && origin === "point" && point, measuring && target && target.id === "pt" && target].forEach((p) => {', self.js)
        # The seed viewer: off, a press picks a marker (it is named, not measured to) and sets no point.
        pick = self.seed[self.seed.index("  function pickAt(px, py) {"):self.seed.index("  function looked(m)")]
        self.assertIn("if (!S.measure) {", pick)
        self.assertIn("if (hit) S.target = looked(hit.m); else if (S.target && S.target.look) S.target = null;\n      invalidate(); return;", pick)
        self.assertLess(pick.index("if (!S.measure) {"), pick.index("S.point = "))
        self.assertIn("const measured = !!tp && !tp.look;", self.seed)
        self.assertIn("if (o && measured) {", self.seed)
        self.assertIn('else if (tp && tp.look) lines.push(["span", tp.name + " at " + tp.x + ", " + tp.z, "predicted"]);', self.seed)

    def test_the_ways_out(self):
        # The button again (above), Escape, the X on the sign, another dimension. It ends with nothing left of it.
        self.assertIn("measuring = want && !!map; target = null; point = null;", self.js)
        self.assertIn("key(e) { if (e.key !== \"Escape\" || !measuring) return false; e.stopPropagation(); setMeasure(false); return true; },", self.js)
        self.assertIn('$("mmMClear").onclick = () => { setMeasure(false); canvas.focus({ preventScroll: true }); };', self.js)
        self.assertIn('toldText = ""; went = null; measuring = false;', self.js[self.js.index("function setDim(d)"):])
        self.assertIn("function setMeasure(want) { S.measure = want; S.point = null; S.target = null; syncChrome(); invalidate(); }", self.seed)
        self.assertIn('if (e.key === "Escape") { S.point = null; S.target = null; S.measure = false; syncChrome(); }', self.seed)
        self.assertIn("S.point = null; S.target = null; S.hover = null; S.measure = false;", self.seed)
        # Closing the map and coming back: it is off again.
        self.assertRegex(self.js, r'measuring = false; target = null; point = null;\s*\n    openScreen\("mapScreen"\);')
        # On the seed viewer Escape ends it wherever the keyboard is, but not from a box being typed in or a dropdown.
        self.assertIn('if (e.key !== "Escape" || !S.measure || (e.target.closest && e.target.closest("input, select, textarea, .tsel"))) return;\n      setMeasure(false);', self.seed)
        # One thing at a time on the World map: dropping a pin ends measuring, and measuring puts a pin away.
        self.assertIn("if (pin && measuring) { measuring = false; target = null; point = null; }", self.js)
        self.assertIn("if (measuring) { pin = null; pop = null; sure = null; }", self.js)

    def test_measure_from_a_waypoints_card(self):
        card = self.js[self.js.index("function buildCard("):self.js.index("function buildPinForm(")]
        self.assertIn('const from = el("button", "btn mm-btn", "Measure from here"); from.type = "button"; from.id = "mmPopMeasure";', card)
        self.assertIn("from.onclick = () => measureFrom(w);", card)
        self.assertIn('setMeasure(true); chose = true; origin = "point"; paintFrom(); point = { x: w.x, z: w.z };', self.js)


if __name__ == "__main__":
    unittest.main()
