"""The world map screen: its words and decisions (maptools.js, run with node) and the rules the
screen itself keeps (map.js, index.html, app.css). Everything here is invented data."""
import json
import os
import re
import shutil
import subprocess
import unittest

from helpers import ROOT

STATIC = os.path.join(ROOT, "functions", "static")
NODE = shutil.which("node")


def read(name):
    with open(os.path.join(STATIC, name), encoding="utf-8") as f:
        return f.read()


def code(src):
    """A script without its // comments (they may name what the code must not do)."""
    return "\n".join(line for line in (re.sub(r"\s//\s.*$", "", l) for l in src.splitlines()) if not line.lstrip().startswith("//"))


def run(expr):
    """Evaluate a JS expression with maptools.js loaded; returns it as JSON."""
    src = read("maptools.js") + read("mapview.js").replace('"use strict";', "") + "\nprocess.stdout.write(JSON.stringify(" + expr + "));"
    out = subprocess.run([NODE, "-e", src], capture_output=True, text=True, timeout=30)
    if out.returncode:
        raise AssertionError(out.stderr)
    return json.loads(out.stdout)


MAP = {"spawn": {"x": 8, "y": 64, "z": -24}, "levels": 3,
       "dims": {"over": {"at": 1000, "tiles": {"0": {"0_0": 1, "-1_-1": 2}, "1": {}, "2": {}, "3": {}}},
                "end": {"at": 900, "tiles": {"0": {"2_0": 5, "3_0": 5}, "1": {}, "2": {}, "3": {}}}},
       "markers": {"over": {"portals": [[100, 64, 200], [-300, 70, 40]], "beds": [[104, 64, 201]]}}}
PLAYERS = [{"name": "Alex_1", "dim": "over", "x": 0, "y": 70, "z": 0}, {"name": "Sam_2", "dim": "nether", "x": 10, "y": 60, "z": -20}]


@unittest.skipUnless(NODE, "node is not installed")
class Tools(unittest.TestCase):
    def test_defaults_are_what_people_already_know(self):
        self.assertEqual(run("MAP_DEFAULT_ON"), ["terrain", "players", "spawn", "portals"])
        layers = {l["id"]: l for l in run("MAP_LAYERS")}
        self.assertEqual(layers["beds"]["perm"], "map.beds")           # beds: owner and moderators
        self.assertEqual(layers["players"]["perm"], "map.positions")
        # Stage 1 has no spoiler or seed layer of any kind, and no waypoints yet.
        self.assertEqual(sorted(layers), ["beds", "grid", "players", "portals", "spawn", "terrain"])
        self.assertEqual(run("MAP_GROUPS"), [["real", "Explored"], ["tool", "Tools"]])

    def test_layers_by_permission_and_dimension(self):
        ids = lambda dim, perms: [l["id"] for l in run("mapLayersFor(%s, (p) => %s.includes(p))" % (json.dumps(dim), json.dumps(perms)))]
        self.assertEqual(ids("over", []), ["terrain", "spawn", "portals", "grid"])                       # a friend
        self.assertEqual(ids("over", ["map.positions"]), ["terrain", "players", "spawn", "portals", "grid"])
        self.assertEqual(ids("over", ["map.positions", "map.beds"]), ["terrain", "players", "spawn", "portals", "beds", "grid"])
        self.assertEqual(ids("end", ["map.positions", "map.beds"]), ["terrain", "players", "grid"])
        self.assertEqual(ids("nether", ["map.beds"]), ["terrain", "portals", "grid"])

    def test_the_distance_sign(self):
        m = run('mapMeasure({x: 0, z: 0, name: "Alex_1"}, {x: 300, z: -400, name: "Portal at 300, -400"}, "over")')
        self.assertEqual(m, {"title": "500 blocks NE", "route": "Alex_1 to Portal at 300, -400", "other": "63 blocks through the Nether"})
        m = run('mapMeasure({x: 0, z: 0, name: "A"}, {x: 0, z: 1500, name: "B"}, "nether")')
        self.assertEqual((m["title"], m["other"]), ("1,500 blocks S", "12,000 blocks in the Overworld"))
        self.assertEqual(run('mapMeasure({x: 0, z: 0, name: "A"}, {x: -10, z: 0, name: "B"}, "end")')["other"], "")
        compass = run("[[0,-1],[1,-1],[1,0],[1,1],[0,1],[-1,1],[-1,0],[-1,-1]].map(([x, z]) => mapBearing(x, z))")
        self.assertEqual(compass, ["N", "NE", "E", "SE", "S", "SW", "W", "NW"])     # north is -Z, east is +X

    def test_nether_conversion(self):
        self.assertEqual(run('mapConvert({x: -17, z: 800}, "over", "nether")'), {"x": -3, "z": 100})
        self.assertEqual(run('mapConvert({x: -3, z: 100}, "nether", "over")'), {"x": -24, "z": 800})
        self.assertIsNone(run('mapConvert({x: 1, z: 1}, "over", "end")'))
        self.assertIsNone(run('mapConvert({x: 1, z: 1}, "end", "nether")'))

    def test_measure_from(self):
        o = run("mapOrigins(%s, 'over', true)" % json.dumps(PLAYERS))
        self.assertEqual([x["label"] for x in o], ["Alex_1", "Sam_2 (in Nether)", "World spawn", "A point I click"])
        self.assertEqual([x["id"] for x in run("mapOrigins([], 'end', false)")], ["point"])
        pos = lambda origin, dim, point="null": run("mapOriginPos(%s, %s, %s, {x: 8, y: 64, z: -24}, %s)" % (
            json.dumps(origin), json.dumps(dim), json.dumps(PLAYERS), point))
        self.assertEqual(pos("p:Alex_1", "over"), {"x": 0, "z": 0, "name": "Alex_1"})
        self.assertEqual(pos("p:Sam_2", "over"), {"x": 80, "z": -160, "name": "Sam_2 (\u00d78)"})    # seen from the Overworld
        self.assertEqual(pos("p:Alex_1", "nether"), {"x": 0, "z": 0, "name": "Alex_1 (\u00f78)"})
        self.assertIsNone(pos("p:Alex_1", "end"))
        self.assertIsNone(pos("p:Nobody", "over"))
        self.assertEqual(pos("spawn", "nether"), {"x": 1, "z": -3, "name": "Spawn (\u00f78)"})
        self.assertIsNone(pos("spawn", "end"))
        self.assertIsNone(pos("point", "over"))
        self.assertEqual(pos("point", "over", "{x: 5, z: 6}"), {"x": 5, "z": 6, "name": "Clicked point"})

    def test_markers_only_for_layers_that_are_on(self):
        ids = lambda on, dim="over": [m["id"] for m in run("mapMarkers(%s, %s, new Set(%s), %s)" % (
            json.dumps(MAP), json.dumps(dim), json.dumps(on), json.dumps(PLAYERS)))]
        self.assertEqual(ids([]), [])
        self.assertEqual(ids(["spawn", "portals"]), ["spawn", "portal100_64_200", "portal-300_70_40"])
        self.assertEqual(ids(["beds", "players"]), ["bed104_64_201", "p:Alex_1"])      # only players in this dimension
        self.assertEqual(ids(["spawn", "portals", "beds", "players"], "nether"), ["p:Sam_2"])
        # A friend's answer has no "beds" at all: the layer being on draws nothing.
        friend = json.loads(json.dumps(MAP)); del friend["markers"]["over"]["beds"]
        self.assertEqual(run("mapMarkers(%s, 'over', new Set(['beds']), [])" % json.dumps(friend)), [])

    def test_zoom_levels_and_tiles(self):
        self.assertEqual(run("[8, 1, 0.75, 0.5, 0.25, 0.125].map((s) => mapLevel(s, 3))"), [0, 0, 0, 1, 2, 3])
        self.assertEqual(run("mapLevel(0.125, 1)"), 1)                        # never past what exists
        self.assertEqual(run("mapTilesInView(0, 0, 1, 1000, 600, 0)"), {"size": 512, "x0": -1, "x1": 0, "z0": -1, "z1": 0})
        self.assertEqual(run("mapTilesInView(5000, -5000, 0.25, 800, 800, 2)"), {"size": 2048, "x0": 1, "x1": 3, "z0": -4, "z1": -2})

    def test_zoom_is_the_seed_viewers(self):
        # What the wheel asks for is added up and paid out a few percent a frame (mapview.js).
        ask = lambda *a: run("mapWheelAsk(%s)" % ", ".join(json.dumps(x) for x in a))
        self.assertAlmostEqual(ask(-100, 0, False), 0.16)              # a wheel notch in: about 17 % in the end
        self.assertAlmostEqual(ask(100, 0, False), -0.16)
        self.assertAlmostEqual(ask(-6, 0, True), 0.048)                # a trackpad pinch: Ctrl held, small numbers
        self.assertAlmostEqual(ask(-3, 1, False), ask(-99, 0, False))  # lines
        self.assertEqual([ask(-100000, 0, False), ask(100000, 0, False), ask(-1, 2, False)], [0.2, -0.2, 0.2])   # capped; pages
        self.assertEqual(run("[mapWheelAsk(NaN, 0, false), mapWheelAsk(0, 0, false)]"), [0, 0])
        # Never more than a level owed, however hard the wheel is spun.
        self.assertEqual(run("Array.from({length: 12}).reduce((left) => mapGlideOwed(left, mapWheelAsk(-400, 0, false)), 0)"), 0.7)
        self.assertEqual(run("mapGlideOwed(-0.65, -0.2)"), -0.7)
        # A frame pays 7 % at most; the last crumb is dropped.
        self.assertEqual(run("[mapGlideStep(0.7), mapGlideStep(-0.7), mapGlideStep(0.05), mapGlideStep(0.0715)].map((g) => g.map((n) => +n.toFixed(9)))"),
                         [[0.07, 0.63], [-0.07, -0.63], [0.05, 0], [0.07, 0]])
        total = run("(() => { let left = 0.16, s = 1, n = 0; while (left) { const g = mapGlideStep(left); left = g[1]; s *= Math.exp(g[0]); n++; } return [s, n]; })()")
        self.assertAlmostEqual(total[0], 1.1735, places=3)
        self.assertEqual(total[1], 3)
        # +/- : one level, to the next whole one (never a level and a half from in between).
        self.assertEqual(run("[mapZoomStep(1, 1), mapZoomStep(1, -1), mapZoomStep(1.3, 1), mapZoomStep(1.5, -1), mapZoomStep(0.3, 1), mapZoomStep(11, 1), mapZoomStep(1.9, -1), mapZoomStep(2.000001, -1)]"),
                         [2, 0.5, 2, 1, 0.5, 16, 1, 1])
        self.assertEqual(run("[MAPVIEW_ASK, MAPVIEW_ASK_PINCH, MAPVIEW_ASK_MOST, MAPVIEW_OWED_MOST, MAPVIEW_FRAME, MAPVIEW_KEY_PAN, MAPVIEW_DRAG]"),
                         [0.0016, 0.008, 0.2, 0.7, 0.07, 48, 4])
        # Zooming in goes well past one pixel a block; out as far as before.
        self.assertEqual(run("[MAP_MIN_S, MAP_MAX_S]"), [0.125, 16])

    def test_both_maps_use_the_one_module(self):
        seed, html = code(read("seed.js")), read("seed.html")
        self.assertIn("view = mapView(cv, {", seed)
        self.assertIn("if (view) view.stop();", seed)
        self.assertIn("if (view) view.stop();", code(read("map.js")))
        self.assertLess(html.index("/static/mapview.js"), html.index("/static/seed.js"))
        for own in ('"wheel"', '"pointerdown"', '"pointermove"', '"keydown"', "requestAnimationFrame(glideOn)", "Arrow"):
            self.assertFalse(own in seed, own)

    def test_measure_from_offers_only_starts_that_have_a_place_here(self):
        # (review) A start with no place in this dimension made every click do nothing.
        ps = [{"name": "ender", "dim": "end", "x": 1, "z": 2}, {"name": "ovie", "dim": "over", "x": 80, "z": -80},
              {"name": "nell", "dim": "nether", "x": 5, "z": 5}]
        ids = lambda dim, spawn=True: [o["id"] for o in run("mapOrigins(%s, %s, %s)" % (json.dumps(ps), json.dumps(dim), json.dumps(spawn)))]
        self.assertEqual(ids("over"), ["p:ovie", "p:nell", "spawn", "point"])
        self.assertEqual(ids("nether"), ["p:ovie", "p:nell", "spawn", "point"])
        self.assertEqual(ids("end"), ["p:ender", "point"])
        self.assertEqual(ids("end", False), ["p:ender", "point"])
        self.assertEqual(ids("over", False), ["p:ovie", "p:nell", "point"])
        # Every start offered has a place there (a clicked point: once it is clicked).
        for dim in ("over", "nether", "end"):
            for o in ids(dim):
                got = run("mapOriginPos(%s, %s, %s, {x: 8, y: 64, z: 8}, {x: 1, z: 1})" % (json.dumps(o), json.dumps(dim), json.dumps(ps)))
                self.assertIsNotNone(got, (dim, o))
        self.assertEqual(run("mapOrigins([%s], 'over', true)[0].id" % json.dumps(ps[0])), "spawn")   # the default is one that works

    def test_measuring_details(self):
        # (review) The same place is not "0 blocks S".
        self.assertEqual(run("mapMeasure({x: 5, z: 5, name: 'a'}, {x: 5, z: 5, name: 'b'}, 'over').title"), "Right here")
        self.assertEqual(run("mapMeasure({x: 5, z: 5, name: 'a'}, {x: 5, z: 9, name: 'b'}, 'over').title"), "4 blocks S")
        # (review) From an Overworld player, in the Nether: not rounded to a whole Nether block first,
        # which put the Overworld figure out by up to 11 blocks.
        ps = json.dumps([{"name": "ovie", "dim": "over", "x": 807, "z": 807}])
        o = run("mapOriginPos('p:ovie', 'nether', %s, null, null)" % ps)
        self.assertEqual([o["x"], o["z"]], [100.875, 100.875])
        self.assertEqual(run("mapMeasure(%s, {x: 100, z: 100, name: 't'}, 'nether').other" % json.dumps(o)), "10 blocks in the Overworld")
        self.assertEqual(run("mapConvert({x: 807, z: -1}, 'over', 'nether')"), {"x": 100, "z": -1})   # a block shown is whole

    def test_review_fixes_in_the_screen(self):
        app, js = code(read("app.js")), code(read("map.js"))
        # STOP SERVER is not offered while the server rests (it has stopped itself; the map may be drawing).
        self.assertIn('stop = can("stop") && running() && !st.resting;', app)
        self.assertIn('setDis($("stopBtn"), !running() || !!st.resting);', app)
        # The menu is rebuilt only when it changed, and focus is put back.
        self.assertIn("if (sig === menuSig) return;", js)
        self.assertIn("const back = again && box.querySelector(again); if (back) back.focus({ preventScroll: true });", js)
        # A change while an answer is on its way is asked for again; a measured marker is followed.
        self.assertIn("if (loading) { again = true; return; } loading = true;", js)
        self.assertIn("follow(); paintMenu(); draw();", js)
        self.assertIn("if (m) { target.x = m.x; target.z = m.z; } else target = null;", js)
        # The start is the first one there is until the visitor chooses (it was stuck on "A point I
        # click", the only one before the map has loaded).
        self.assertIn("if (!chose || !list.some((o) => o.id === origin))", js)
        self.assertIn('$("mmFrom").onchange = () => { chose = true;', js)
        # Escape on a phone closes the sheet first.
        self.assertIn('if (e.key !== "Escape" || !isOpen() || !PHONE_MAP.matches || !prefs.menu) return;', js)

    def test_unexplored_and_the_locked_group(self):
        self.assertEqual(sorted(run("MAP_FOG")), ["end", "nether", "over"])
        locked = run("MAP_LOCKED")
        self.assertEqual((locked["title"], locked["state"]), ("Spoilers", "off for this world"))
        self.assertIn("Nobody is sent any of it", locked["note"])
        self.assertNotIn("spoil", [l["group"] for l in run("MAP_LAYERS")])   # a placeholder: no layer is in it

    def test_where_the_map_opens(self):
        self.assertEqual(run("mapCenter(%s, 'over')" % json.dumps(MAP)), {"x": 8, "z": -24})          # world spawn
        self.assertEqual(run("mapCenter(%s, 'nether')" % json.dumps(MAP)), {"x": 1, "z": -3})
        self.assertEqual(run("mapCenter(%s, 'end')" % json.dumps(MAP)), {"x": 1536, "z": 256})      # the middle of what is drawn
        self.assertEqual(run("mapCenter(null, 'over')"), {"x": 0, "z": 0})

    def test_remembered_choices_are_read_as_untrusted(self):
        self.assertEqual(run("mapPrefs(null, false)"), {"menu": True, "on": ["terrain", "players", "spawn", "portals"], "groups": {"real": True, "tool": True}})
        self.assertFalse(run("mapPrefs(null, true)")["menu"])                   # a phone starts with the sheet closed
        p = run("mapPrefs(%s, false)" % json.dumps(json.dumps({"menu": False, "on": ["grid", "seed", "<b>", "grid", 7], "groups": {"real": False, "x": 1}})))
        self.assertEqual(p, {"menu": False, "on": ["grid"], "groups": {"real": False, "tool": True}})
        for junk in ('"{"', '"[1,2]"', '"7"', '"\\"x\\""'):
            self.assertEqual(run("mapPrefs(%s, false)" % junk)["on"], ["terrain", "players", "spawn", "portals"], junk)

    def test_words(self):
        self.assertEqual(run("[30, 600, 7200, 400000].map(mapAgo)"), ["just now", "10 min ago", "2 h ago", "5 days ago"])
        self.assertEqual(run("mapStamp(1000, 8200, true)"), "Terrain as of 2 h ago \u00b7 players live")
        self.assertEqual(run("mapStamp(1000, 8200, false)"), "Terrain as of 2 h ago")
        self.assertEqual(run("mapStamp(0, 8200, true)"), "")
        self.assertIn("isn't set up", run("mapEmptyText('off', null, 'over', false)"))
        self.assertIn("being drawn now", run("mapEmptyText('none', 'drawing', 'over', false)"))
        self.assertIn("goes back to sleep", run("mapEmptyText('none', null, 'over', false)"))
        self.assertEqual(run("mapEmptyText('', null, 'end', false)"), "Nobody has been to the End yet.")
        self.assertEqual(run("mapEmptyText('', null, 'nether', false)"), "Nobody has been to the Nether yet.")
        self.assertEqual(run("mapEmptyText('', null, 'over', true)"), "")


class Screen(unittest.TestCase):
    def setUp(self):
        self.js, self.tools = code(read("map.js")), code(read("maptools.js"))
        self.html, self.css, self.app = (read(n) for n in ("index.html", "app.css", "app.js"))
        self.screen = re.search(r'<section class="screen map-screen" id="mapScreen".*?</section>', self.html, re.S).group(0)

    def test_untrusted_data_never_becomes_markup(self):
        # Names, numbers and words reach the screen as text (textContent, canvas text), never as HTML.
        for src in (self.js, self.tools):
            for banned in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write", "eval(", "new Function", "cssText", ".style"):
                self.assertFalse(banned in src, banned)

    def test_tiles_fit_the_content_security_policy(self):
        # img-src is 'self' data: only, so no blob: or object URLs and no <img>: a tile is fetched
        # with the key in a header (never in the address) and drawn on the canvas.
        for banned in ("createObjectURL", "blob:", "new Image", ".src", "http:", "https:"):
            self.assertFalse(banned in self.js, banned)
        self.assertIn('fetch(t.url, { headers: { "X-Key": KEY } })', self.js)
        self.assertIn("createImageBitmap", self.js)
        url = re.search(r'url: "(/api/map/tile\?[^"]*)"', self.js).group(1)
        self.assertNotIn("k=", url)
        self.assertNotIn("KEY", self.js.replace('{ "X-Key": KEY }', ""))   # the key goes nowhere else

    def test_no_seed_anywhere(self):
        for src in (self.js, self.tools, self.screen):
            self.assertIsNone(re.search(r"(?i)seed", src))

    def test_layers_button_looks_pressed_while_the_menu_is_open(self):
        self.assertIn('id="mmMenuBtn" type="button" aria-expanded="false" aria-controls="mmPanel"', self.screen)
        self.assertIn('$("mmMenuBtn").setAttribute("aria-expanded", open ? "true" : "false");', self.js)
        self.assertIn('mm.classList.toggle("menu-open", open);', self.js)
        rule = re.search(r'\.btn\.mm-menubtn\[aria-expanded="true"\] \{([^}]*)\}', self.css).group(1)
        chosen = re.search(r'\.btn\[aria-pressed="true"\], \.btn\[aria-selected="true"\][^{]*\{([^}]*)\}', self.css).group(1)
        self.assertIn("inset 0 0 0 2px var(--pick)", rule)                     # the same yellow frame as the chosen dimension
        self.assertIn("inset 4px 4px 0 rgba(0,0,0,.4)", rule)                  # pressed in
        self.assertIn("inset 0 0 0 2px", chosen)
        self.assertNotIn("<", re.sub(r"<[^>]+>", "", self.screen.split('id="mmMenuBtn"')[1].split("</button>")[0]))   # no "<" collapse arrow

    def test_layout(self):
        bar = self.screen[self.screen.index('<div class="mm-bar">'):self.screen.index('<div class="mm-body">')]
        order = [bar.index(i) for i in ('id="mmMenuBtn"', 'id="mmDims"', 'id="mmOut"', 'id="mmIn"', 'id="mmDone"')]
        self.assertEqual(order, sorted(order))
        self.assertIn('id="mmDims" role="tablist" aria-label="Dimension"', bar)
        self.assertIn('<aside class="mm-panel dirt" id="mmPanel"', self.screen)
        for part in ('id="mmFrom"', 'id="mmGroups"', 'id="mmCanvas" tabindex="0"', 'id="mmMeasure"', 'id="mmStamp"', 'id="mmCoords"'):
            self.assertIn(part, self.screen, part)
        # Rows are switches, groups fold, and both are real buttons.
        self.assertIn('row.setAttribute("role", "switch")', self.js)
        self.assertIn('row.setAttribute("aria-checked", on.has(l.id) ? "true" : "false");', self.js)
        self.assertIn('head.setAttribute("aria-expanded", open ? "true" : "false");', self.js)
        # Phone: the menu is a sheet from the bottom, opened and closed by the same button.
        self.assertIn(".mm.is-phone .mm-panel { display: block; position: absolute; left: 0; right: 0; bottom: 0;", self.css)
        self.assertIn(".mm.is-phone.menu-open .mm-panel { transform: none; visibility: visible;", self.css)
        self.assertIn("@media (prefers-reduced-motion: reduce) { .mm.is-phone .mm-panel", self.css)

    def test_distance_sign_is_a_plank_sign_in_the_pixel_face(self):
        sign = re.search(r"\.mm-measure \{(.*?)\}", self.css, re.S).group(1)
        self.assertIn("var(--tex-planks)", sign)
        self.assertIn(".mm-measure b { font: 10px/1.5 var(--pix);", self.css)
        self.assertIn(".mm-measure span { font: 7px/1.8 var(--pix);", self.css)      # the sub-lines too
        self.assertIn('<b id="mmMTitle"></b><span id="mmMRoute"></span><span id="mmMOther"></span>', self.screen)
        self.assertIn('setText($("mmMTitle"), m.title); setText($("mmMRoute"), m.route); setText($("mmMOther"), m.other);', self.js)

    def test_title_screen(self):
        nav = self.html[self.html.index('<nav class="menu-stack"'):self.html.index("</nav>")]
        self.assertIn('<button class="btn wide hide" id="mapBtn" type="button">WORLD MAP</button>', nav)
        self.assertIn('setCls($("mapBtn"), "hide", !(can("map.view") && st.map && st.map.on));', self.app)
        self.assertLess(self.html.index("/static/app.js"), self.html.index("/static/maptools.js"))
        self.assertLess(self.html.index("/static/maptools.js"), self.html.index("/static/mapview.js"))
        self.assertLess(self.html.index("/static/mapview.js"), self.html.index("/static/map.js"))
        # The server stopped by itself and the VM is still on (drawing the map): to a visitor
        # that is ASLEEP with START SERVER, never a spinner that waits for the map.
        self.assertIn('const off = st && (st.status === "TERMINATED" || st.resting);', self.app)
        self.assertIn('if (s === "TERMINATED" || st.resting) return st.budget_locked', self.app)
        self.assertIn("if (st.resting) return false;", self.app)
        self.assertIn('if (st.status === "TERMINATED" || st.resting)', read("title.js"))

    def test_moving_about_is_the_shared_module(self):
        view = code(read("mapview.js"))
        self.assertIn("view = mapView(canvas, {", self.js)
        self.assertIn('$("mmIn").onclick = () => view.zoomStep(1); $("mmOut").onclick = () => view.zoomStep(-1);', self.js)
        self.assertIn('setDis($("mmIn"), s >= MAP_MAX_S); setDis($("mmOut"), s <= MAP_MIN_S);', self.js)
        # map.js listens to no pointer, wheel or key itself: one handling for every map.
        for own in ('"wheel"', '"pointerdown"', '"pointermove"', "Arrow"):
            self.assertFalse(own in self.js, own)
            self.assertIn(own, view)
        # The seed viewer's handling, as it is there.
        for line in ("const p = pos(e); wheelZoom(e, p[0], p[1]);",
                     "const ask = mapWheelAsk(e.deltaY, e.deltaMode, e.ctrlKey);",
                     "glide.left = mapGlideOwed(glide.left, ask); glide.px = px; glide.py = py;",
                     "zoomTo(v.s * Math.exp(g[0]), glide.px, glide.py);",
                     "pinch = { d: Math.hypot(q[0][0] - q[1][0], q[0][1] - q[1][1]) || 1, s: v.s }",
                     "zoomTo(pinch.s * Math.hypot(q[0][0] - q[1][0], q[0][1] - q[1][1]) / pinch.d, (q[0][0] + q[1][0]) / 2, (q[0][1] + q[1][1]) / 2);",
                     "if (Math.abs(dx) + Math.abs(dy) > MAPVIEW_DRAG) drag.moved = true;",
                     "moveTo(v.cx + k[0] * MAPVIEW_KEY_PAN / v.s, v.cz + k[1] * MAPVIEW_KEY_PAN / v.s)",
                     "function zoomStep(dir) { stop(); zoomTo(mapZoomStep(v.s, dir), v.W / 2, v.H / 2); }",
                     # a press ends a glide; so does another dimension; less motion asked for: no glide
                     "const p = pos(e); down.set(e.pointerId, p); o.keys(false); stop();",
                     "if (still.matches) { stop(); zoomTo(v.s * Math.exp(ask), px, py); return; }",
                     '{ passive: false }', "e.preventDefault();"):
            self.assertIn(line, view, line)
        for banned in ("innerHTML", "eval(", "fetch(", "localStorage"):
            self.assertFalse(banned in view, banned)
        # Tiles are drawn crisp at every zoom: nearest neighbour, never smoothed.
        self.assertIn("g.imageSmoothingEnabled = false;", self.js)
        self.assertIn("lg.imageSmoothingEnabled = false;", self.js)
        self.assertIn(".mm-map canvas { position: absolute; inset: 0; width: 100%; height: 100%; image-rendering: pixelated;", self.css)

    def test_unexplored_land_is_fog_with_a_legend(self):
        self.assertIn('g.createPattern(fogTile(dim), "repeat")', self.js)
        self.assertIn('g.shadowColor = "rgba(0,0,0,.85)"; g.shadowBlur = 14 * dpr;', self.js)   # the soft edge of the explored land
        self.assertIn('el("span", "", "Unexplored: nobody has been there")', self.js)
        self.assertIn(".mm-legend canvas {", self.css)
        self.assertFalse("MAP_VOID" in self.js + self.tools)
        # The locked group is a fold with a note and nothing else: no switch, no request.
        self.assertIn('el("p", "mm-note spoil", MAP_LOCKED.note)', self.js)
        self.assertEqual(self.js.count("/api/"), 2)                           # the details and the tiles, as before
        self.assertIn(".mm-gh.spoil { color: #cdb4ff; }", self.css)

    def test_escape_and_done_leave_the_map(self):
        self.assertIn('document.querySelector(".menu-screen.on, .map-screen.on")) closeScreen();', self.app)
        self.assertIn('$("mmDone").onclick = closeScreen;', self.js)

    def test_no_mojang_assets(self):
        # The icons are our own 7x7 bitmaps; the map adds no image file at all.
        icons = re.search(r"const MAP_ICON = \{(.*?)\n\};", self.tools, re.S).group(1)
        for rows in re.findall(r"\[([^\]]*)\]", icons):
            cells = re.findall(r'"([^"]*)"', rows)
            self.assertEqual([len(c) for c in cells], [7] * 7)
            self.assertTrue(all(set(c) <= set("#.") for c in cells))
        self.assertNotRegex(self.js + self.tools, r"\.(png|jpg|gif|svg)\b")
        self.assertIn("Pixel Perfection by XSSheep", self.html)               # the credit stays


if __name__ == "__main__":
    unittest.main()
