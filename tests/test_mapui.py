"""The world map screen: its words and decisions (maptools.js, run with node) and the rules the
screen itself keeps (map.js, index.html, app.css). Everything here is invented data."""
import json
import os
import re
import shutil
import subprocess
import sys
import unittest

from helpers import ROOT

sys.path.insert(0, os.path.join(ROOT, "functions"))
import waypoints  # noqa: E402  (the server's rules, which the page's words must match)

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
        self.assertEqual(run("MAP_DEFAULT_ON"), ["terrain", "players", "spawn", "portals", "waypoints"])
        layers = {l["id"]: l for l in run("MAP_LAYERS")}
        self.assertEqual(layers["beds"]["perm"], "map.beds")           # beds: owner and moderators
        self.assertEqual(layers["players"]["perm"], "map.positions")
        # No spoiler or seed layer of any kind. Waypoints are for everyone (no permission), in every dimension.
        self.assertEqual(sorted(layers), ["beds", "grid", "players", "portals", "spawn", "terrain", "waypoints"])
        self.assertEqual((layers["waypoints"].get("perm"), layers["waypoints"]["dims"], layers["waypoints"]["group"]), (None, ["over", "nether", "end"], "real"))
        self.assertEqual(run("MAP_GROUPS"), [["real", "Explored"], ["tool", "Tools"]])

    def test_layers_by_permission_and_dimension(self):
        ids = lambda dim, perms: [l["id"] for l in run("mapLayersFor(%s, (p) => %s.includes(p))" % (json.dumps(dim), json.dumps(perms)))]
        self.assertEqual(ids("over", []), ["terrain", "spawn", "portals", "waypoints", "grid"])          # a friend
        self.assertEqual(ids("over", ["map.positions"]), ["terrain", "players", "spawn", "portals", "waypoints", "grid"])
        self.assertEqual(ids("over", ["map.positions", "map.beds"]), ["terrain", "players", "spawn", "portals", "waypoints", "beds", "grid"])
        self.assertEqual(ids("end", ["map.positions", "map.beds"]), ["terrain", "players", "waypoints", "grid"])
        self.assertEqual(ids("nether", ["map.beds"]), ["terrain", "portals", "waypoints", "grid"])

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
        first = ["terrain", "players", "spawn", "portals", "waypoints"]
        self.assertEqual(run("mapPrefs(null, false)"), {"menu": True, "on": first, "groups": {"real": True, "tool": True}})
        self.assertFalse(run("mapPrefs(null, true)")["menu"])                   # a phone starts with the sheet closed
        p = run("mapPrefs(%s, false)" % json.dumps(json.dumps({"menu": False, "on": ["grid", "seed", "<b>", "grid", 7], "groups": {"real": False, "x": 1}})))
        # Saved before waypoints existed: the new layer starts on, as its default says.
        self.assertEqual(p, {"menu": False, "on": ["grid", "waypoints"], "groups": {"real": False, "tool": True}})
        for junk in ('"{"', '"[1,2]"', '"7"', '"\\"x\\""'):
            self.assertEqual(run("mapPrefs(%s, false)" % junk)["on"], first, junk)

    def test_a_layer_switched_off_stays_off(self):
        # What the map saves names the layers the device had been offered ("known"): waypoints
        # switched off by someone who has seen the layer stays off; junk there changes nothing.
        prefs = lambda doc: run("mapPrefs(%s, false)" % json.dumps(json.dumps(doc)))["on"]
        known = ["terrain", "players", "spawn", "portals", "waypoints", "beds", "grid"]
        self.assertEqual(prefs({"on": ["terrain"], "known": known}), ["terrain"])
        self.assertEqual(prefs({"on": ["terrain", "waypoints"], "known": known}), ["terrain", "waypoints"])
        self.assertEqual(prefs({"on": ["terrain"], "known": ["terrain", "players", "spawn", "portals", "<b>", 7]}), ["terrain", "waypoints"])
        self.assertEqual(prefs({"on": ["terrain"], "known": "waypoints"}), ["terrain", "waypoints"])
        self.assertIn('known: MAP_LAYERS.map((l) => l.id)', read("map.js"))

    def test_words(self):
        self.assertEqual(run("[30, 600, 7200, 400000].map(mapAgo)"), ["just now", "10 min ago", "2 h ago", "5 days ago"])
        self.assertEqual(run("mapStamp(1000, 8200, true)"), "Terrain as of 2 h ago \u00b7 players live")
        self.assertEqual(run("mapStamp(1000, 8200, false)"), "Terrain as of 2 h ago")
        self.assertEqual(run("mapStamp(0, 8200, true)"), "")
        self.assertIn("isn't set up", run("mapEmptyText('off', null, 'over', false)"))
        self.assertIn("being drawn now", run("mapEmptyText('none', 'drawing', 'over', false)"))
        # No map yet: when the first one appears, in so many words (below: test_no_map_yet_says_when).
        self.assertEqual(run("mapEmptyText('none', null, 'over', false)"),
                         "No map yet. It is drawn each time the server stops, by itself or with Stop server.")
        self.assertEqual(run("mapEmptyText('', null, 'end', false)"), "Nobody has been to the End yet.")
        self.assertEqual(run("mapEmptyText('', null, 'nether', false)"), "Nobody has been to the Nether yet.")
        self.assertEqual(run("mapEmptyText('', null, 'over', true)"), "")

    def test_no_map_yet_says_when_the_first_one_appears(self):
        live = lambda n: ("No map yet. The first one appears about 2 to 4 minutes after someone joins the server, "
                          "then it updates every %s while the server is on." % n)
        stops = "No map yet. It is drawn each time the server stops, by itself or with Stop server."
        self.assertEqual(run("mapEmptyText('none', null, 'over', false, 5)"), live("5 minutes"))
        self.assertEqual(run("[2, 3, 10, 60].map((n) => mapEmptyText('none', null, 'over', false, n))"),
                         [live("2 minutes"), live("3 minutes"), live("10 minutes"), live("60 minutes")])
        self.assertEqual(run("mapEmptyText('none', null, 'over', false, 1)"), live("minute"))
        # Updates switched off (or a status that does not say): the map comes when the server stops.
        self.assertEqual(run("[0, undefined, null, -5, NaN, '', false].map((n) => mapEmptyText('none', null, 'over', false, n))"), [stops] * 7)
        # The finished states of the last job are not "being drawn": the same words as with no job.
        self.assertEqual(run("['done', 'kept', 'failed', 'stopped', '', undefined].map((j) => mapEmptyText('none', j, 'end', true, 5))"),
                         [live("5 minutes")] * 6)
        # While the full pass is at work, that is what is said, whatever the setting.
        self.assertEqual(run("['drawing', 'uploading'].map((j) => mapEmptyText('none', j, 'over', false, 5))"),
                         ["The first map is being drawn now. Give it a few minutes."] * 2)
        # The setting changes nothing else.
        self.assertEqual(run("mapEmptyText('off', null, 'over', false, 5)"), "The map isn't set up on this server.")
        self.assertEqual(run("mapEmptyText('error', null, 'over', false, 5)"), "The map couldn't be loaded. Try again in a minute.")
        self.assertEqual(run("mapEmptyText('', null, 'nether', false, 5)"), "Nobody has been to the Nether yet.")
        self.assertEqual(run("mapEmptyText('', null, 'over', true, 5)"), "")
        self.assertNotIn("goes back to sleep", read("maptools.js"))   # a manual Stop draws the map too now
        # Nothing but a number of minutes from the status reaches the words.
        self.assertEqual(run("mapEmptyText('none', null, 'over', false, 5)").count("5"), 1)   # ("2 to 4 minutes" is fixed text)


# The answer of GET /api/map/waypoints (the contract at the top of functions/waypoints.py); invented.
WAYPOINTS = {"world": "world", "live": True, "at": 1798000000, "limits": {"per_player": 100, "per_world": 1000, "name_max": 24},
             "can": {"add": False, "remove": False},
             "waypoints": [
                 {"id": "g1a2b3c4d", "name": "peaking mountain", "by": "mossy_fox", "via": "game", "role": None, "dim": "overworld",
                  "x": -50, "y": 118, "z": -230, "at": 1798000000, "removable": False},
                 {"id": "g1a2b3c4e", "name": "blaze farm", "by": None, "via": "game", "role": None, "dim": "the_nether",
                  "x": 120, "y": 70, "z": -64, "at": 1798000001, "removable": False},
                 {"id": "p00000001", "name": "meeting spot", "by": "the owner", "via": "page", "role": "owner", "dim": "overworld",
                  "x": 60, "y": None, "z": 120, "at": 1798000002, "removable": True},
                 {"id": "p00000002", "name": "way home", "by": "a moderator", "via": "page", "role": "moderator", "dim": "the_end",
                  "x": 90, "y": None, "z": -30, "at": 1798000003, "removable": True}]}


@unittest.skipUnless(NODE, "node is not installed")
class Waypoints(unittest.TestCase):
    def wps(self, answer=WAYPOINTS):
        return run("mapWaypoints(%s)" % json.dumps(answer))

    def test_the_answer_in_the_maps_terms(self):
        w = self.wps()
        self.assertEqual([(x["id"], x["dim"]) for x in w], [("g1a2b3c4d", "over"), ("g1a2b3c4e", "nether"), ("p00000001", "over"), ("p00000002", "end")])
        self.assertEqual(w[0], {"id": "g1a2b3c4d", "name": "peaking mountain", "by": "mossy_fox", "via": "game", "role": None, "dim": "over",
                                "x": -50, "y": 118, "z": -230, "removable": False})
        self.assertEqual((w[2]["by"], w[2]["role"], w[2]["y"], w[2]["removable"]), ("the owner", "owner", None, True))
        self.assertEqual(run("[MAP_WP_SEND.over, MAP_WP_SEND.nether, MAP_WP_SEND.end]"), ["overworld", "the_nether", "the_end"])

    def test_the_answer_is_read_as_untrusted(self):
        good = WAYPOINTS["waypoints"][0]
        for junk in (None, 7, "x", [], {}, {"waypoints": "x"}, {"waypoints": {"0": good}}):
            self.assertEqual(self.wps(junk), [], junk)
        bad = [None, 7, "x", [], dict(good, id=7), dict(good, id="../x"), dict(good, id="g" * 41), dict(good, name=""), dict(good, name=7),
               dict(good, name="x" * 65), dict(good, dim="moon"), dict(good, dim="over"), dict(good, x=1.5), dict(good, x="1"),
               dict(good, z=None), dict(good, x=30000001), dict(good, z=-30000001)]
        self.assertEqual(self.wps({"waypoints": bad}), [])
        self.assertEqual([w["id"] for w in self.wps({"waypoints": bad + [good, dict(good, name="again")]})], ["g1a2b3c4d"])   # one row an id
        odd = self.wps({"waypoints": [dict(good, by=7, via="<b>", role="admin", y="118", removable="yes", extra="<img>")]})[0]
        self.assertEqual(odd, {"id": "g1a2b3c4d", "name": "peaking mountain", "by": None, "via": "page", "role": None, "dim": "over",
                               "x": -50, "y": None, "z": -230, "removable": False})          # only `true` is removable
        self.assertEqual(run("[mapNameMax(%s), mapNameMax(null), mapNameMax({limits: {name_max: 12}}), mapNameMax({limits: {name_max: 1e9}}), mapNameMax({limits: {name_max: '9'}})]"
                             % json.dumps(WAYPOINTS)), [24, 24, 12, 24, 24])

    def test_flags_on_the_map_only_in_their_dimension_and_only_when_on(self):
        marks = lambda on, dim: run("mapMarkers(%s, %s, new Set(%s), [], mapWaypoints(%s))" % (json.dumps(MAP), json.dumps(dim), json.dumps(on), json.dumps(WAYPOINTS)))
        self.assertEqual(marks(["waypoints"], "over"), [
            {"layer": "waypoints", "x": -50, "z": -230, "name": "peaking mountain", "id": "w:g1a2b3c4d"},
            {"layer": "waypoints", "x": 60, "z": 120, "name": "meeting spot", "id": "w:p00000001"}])
        self.assertEqual([m["name"] for m in marks(["waypoints"], "nether")], ["blaze farm"])
        self.assertEqual([m["name"] for m in marks(["waypoints"], "end")], ["way home"])
        self.assertEqual(marks(["spawn", "portals"], "nether"), [])
        self.assertEqual(run("mapMarkers(%s, 'over', new Set(['waypoints']), [])" % json.dumps(MAP)), [])   # no list yet

    def test_the_distance_sign_measures_to_a_waypoint(self):
        m = run('mapMeasure({x: 8, z: -24, name: "World spawn"}, mapMarkers(null, "over", new Set(["waypoints"]), [], mapWaypoints(%s))[1], "over")' % json.dumps(WAYPOINTS))
        self.assertEqual(m, {"title": "153 blocks S", "route": "World spawn to meeting spot", "other": "19 blocks through the Nether"})

    def test_the_card(self):
        w = self.wps()
        line = lambda f, x: run("%s(%s)" % (f, json.dumps(x)))
        self.assertEqual(line("mapWaypointBy", w[0]), "by mossy_fox \u00b7 saved in the game")
        self.assertEqual(line("mapWaypointBy", w[2]), "by the owner \u00b7 pinned on the page")
        self.assertEqual(line("mapWaypointBy", w[3]), "by a moderator \u00b7 pinned on the page")
        self.assertEqual(line("mapWaypointWhere", w[0]), "X -50 \u00b7 Y 118 \u00b7 Z -230")
        self.assertEqual(line("mapWaypointWhere", w[2]), "X 60 \u00b7 Z 120")                       # a pin has no height
        self.assertEqual(line("mapWaypointNote", w[0]), "Read-only here. mossy_fox removes it in the game with !unsave; the owner or a moderator can remove it on this page.")
        self.assertEqual(line("mapWaypointNote", w[2]), "Read-only here. The owner or a moderator can remove it on this page.")

    def test_the_maker_is_left_out_when_the_server_leaves_it_out(self):
        # show_online_names_to_friends off: the server sends by = null to a friend, and the card
        # then has no name in it and no empty "by".
        hidden = self.wps()[1]
        self.assertIsNone(hidden["by"])
        self.assertEqual(run("mapWaypointBy(%s)" % json.dumps(hidden)), "Saved in the game")
        self.assertEqual(run("mapWaypointNote(%s)" % json.dumps(hidden)), "Read-only here. Whoever saved it removes it in the game with !unsave; the owner or a moderator can remove it on this page.")

    def test_a_pin_is_shown_by_role_until_accounts_are_linked(self):
        self.assertEqual(run("[mapPinAs('owner'), mapPinAs('moderator'), mapPinAs('friend'), mapPinAs(null)]"), ["the owner", "a moderator", "", ""])
        self.assertEqual(run("mapPinAs('owner', 'Alex_1')"), "Alex_1")       # the hook: a linked Minecraft name, once the server has one
        self.assertEqual(run("MAP_STAFF_NAME"), waypoints.STAFF_NAMES)        # the page's words are the server's

    def test_the_name_rule_is_the_servers(self):
        names = ["base", "  cow   pen ", "Bob's-place_2", "x" * 24, "x" * 25, "7", "a  -  b", "", "   ", "bad/name", "<b>", "tab\there", "new\nline",
                 "caf\u00e9", "a.b", "semi;colon", "q\"uote"]
        mine = run("%s.map((n) => mapPinName(n, 24))" % json.dumps(names))
        self.assertEqual(mine, [waypoints.clean_name(n) for n in names])
        self.assertEqual(mine[:4], ["base", "cow pen", "Bob's-place_2", "x" * 24])
        self.assertEqual(run("[mapPinName(null), mapPinName(undefined), mapPinName(7), mapPinName('abcd', 3)]"), [None, None, "7", None])
        self.assertEqual(run("mapPinRule(24)"), waypoints.NAME_RULES)

    def test_where_the_card_goes(self):
        place = lambda *a: run("mapPopPlace(%s)" % ", ".join(json.dumps(x) for x in a))
        self.assertEqual(place(500, 400, 200, 100, 1000, 700, False), {"left": 400, "top": 284})        # above the flag, centred
        self.assertEqual(place(500, 120, 200, 100, 1000, 700, False), {"left": 400, "top": 154})        # under it: clear of the distance sign
        self.assertEqual(place(10, 400, 200, 100, 1000, 700, False)["left"], 4)                          # never off the map
        self.assertEqual(place(995, 400, 200, 100, 1000, 700, False)["left"], 796)
        self.assertEqual(place(500, 690, 200, 100, 1000, 700, False)["top"], 574)
        self.assertEqual(place(195, 180, 236, 150, 390, 700, True), {"left": 77, "top": 214})           # a phone: the sign sits lower


@unittest.skipUnless(NODE, "node is not installed")
class Makers(unittest.TestCase):
    """Whose waypoints they are: a colour a player, the label, the "By player" list."""
    NAMED = dict(WAYPOINTS, waypoints=[dict(w, by=w["by"] or "kettle99") for w in WAYPOINTS["waypoints"]]
                 + [dict(WAYPOINTS["waypoints"][0], id="g1a2b3c4f", name="second peak", x=5, z=6)])

    def made(self, answer=None):
        return run("mapWithMakers(mapWaypoints(%s))" % json.dumps(answer or self.NAMED))

    def test_a_players_colour_comes_from_the_name_and_nothing_else(self):
        cols = run("['mossy_fox', 'MOSSY_FOX', 'Mossy_Fox', 'kettle99', 'Alex_1', 'Sam_2', '', 'x'].map(mapMakerColour)")
        palette = run("MAP_WP_COLOURS")
        self.assertEqual(len(set(cols[:3])), 1)                      # the same whatever the case, on every device
        self.assertTrue(all(c in palette for c in cols))
        self.assertGreater(len(set(run("Array.from({length: 200}, (_, i) => mapMakerColour('player' + i))"))), 6)   # the palette is used
        self.assertEqual(cols, run("['mossy_fox', 'MOSSY_FOX', 'Mossy_Fox', 'kettle99', 'Alex_1', 'Sam_2', '', 'x'].map(mapMakerColour)"))

    def test_every_colour_can_be_read(self):
        from test_static import contrast
        rgb = lambda c: tuple(int(c[i:i + 2], 16) for i in (1, 3, 5))
        palette, neutral = run("MAP_WP_COLOURS"), run("MAP_WP_NEUTRAL")
        self.assertEqual(len(set(palette)), len(palette))
        self.assertNotIn(neutral, palette)                            # a pin's colour is nobody's
        for c in palette + [neutral, "#ffffff", "#c9c2b0"]:           # flags, and the two colours of a label, on black
            self.assertGreaterEqual(contrast(rgb(c), (0, 0, 0)), 7, c)
        js = code(read("map.js"))
        self.assertIn('g.fillStyle = "#fff"; g.fillText(t.name,', js)
        self.assertIn('g.fillStyle = "#c9c2b0"; g.fillText(t.by,', js)                 # whose: dimmer
        self.assertIn('g.font = "7px " + PIX; g.fillStyle = "#c9c2b0"', js)            # and smaller than the 8px name

    def test_flags_carry_their_makers_colour(self):
        w = self.made()
        by = {x["name"]: x for x in w}
        self.assertEqual(by["peaking mountain"]["col"], run("mapMakerColour('mossy_fox')"))
        self.assertEqual(by["second peak"]["col"], by["peaking mountain"]["col"])       # one colour a player
        self.assertEqual((by["peaking mountain"]["maker"], by["blaze farm"]["maker"]), ("n:mossy_fox", "n:kettle99"))
        self.assertEqual((by["meeting spot"]["col"], by["meeting spot"]["maker"]), (run("MAP_WP_NEUTRAL"), "s:owner"))    # pins: the layer's own colour
        self.assertEqual(by["way home"]["maker"], "s:moderator")
        m = run("mapMarkers(null, 'over', new Set(['waypoints']), [], mapWithMakers(mapWaypoints(%s)))" % json.dumps(self.NAMED))[0]
        self.assertEqual(m, {"layer": "waypoints", "x": -50, "z": -230, "name": "peaking mountain", "id": "w:g1a2b3c4d", "col": by["peaking mountain"]["col"], "by": "mossy_fox"})

    def test_the_label_names_the_maker_only_when_asked(self):
        m = {"name": "peaking mountain", "by": "mossy_fox"}
        self.assertEqual(run("mapFlagLabel(%s, false)" % json.dumps(m)), {"name": "peaking mountain", "by": ""})
        self.assertEqual(run("mapFlagLabel(%s, true)" % json.dumps(m)), {"name": "peaking mountain", "by": " \u00b7 mossy_fox"})
        self.assertEqual(run("mapFlagLabel({name: 'x', by: null}, true)"), {"name": "x", "by": ""})
        js = code(read("map.js"))
        self.assertIn("const t = mapFlagLabel(m, picked || over === m.id);", js)       # under the pointer, or picked (a tap on a phone)

    def test_the_by_player_list(self):
        makers = lambda dim: run("mapMakers(mapWithMakers(mapWaypoints(%s)), %s)" % (json.dumps(self.NAMED), json.dumps(dim)))
        over = makers("over")
        self.assertEqual([(m["key"], m["label"], m["n"]) for m in over],
                         [("n:kettle99", "kettle99", 0), ("n:mossy_fox", "mossy_fox", 2), ("s:moderator", "a moderator", 0), ("s:owner", "the owner", 1)])
        self.assertEqual([m["n"] for m in makers("nether")], [1, 0, 0, 0])              # the same people; the count is this dimension's
        self.assertEqual(over[1]["col"], run("mapMakerColour('mossy_fox')"))

    def test_names_hidden_means_no_colours_and_no_list(self):
        # show_online_names_to_friends off: the server sends by = null for the game's waypoints.
        # Then nobody is told apart: one neutral colour, no list, no name on a label.
        hidden = dict(self.NAMED, waypoints=[dict(w, by=None) if w["via"] == "game" else w for w in self.NAMED["waypoints"]])
        w = self.made(hidden)
        self.assertEqual({x["col"] for x in w}, {run("MAP_WP_NEUTRAL")})
        self.assertEqual({x["maker"] for x in w}, {""})
        self.assertEqual(run("mapMakers(mapWithMakers(mapWaypoints(%s)), 'over')" % json.dumps(hidden)), [])
        self.assertFalse(run("mapMakersNamed(mapWaypoints(%s))" % json.dumps(hidden)))
        # Even one waypoint without its maker hides everyone: a colour would tell two players apart.
        one = dict(self.NAMED, waypoints=self.NAMED["waypoints"][:-1] + [dict(self.NAMED["waypoints"][-1], by=None)])
        self.assertEqual({x["col"] for x in self.made(one)}, {run("MAP_WP_NEUTRAL")})
        game = [x for x in run("mapMarkers(null, 'over', new Set(['waypoints']), [], mapWithMakers(mapWaypoints(%s)))" % json.dumps(hidden)) if x["by"] is None]
        self.assertEqual(run("mapFlagLabel(%s, true)" % json.dumps(game[0]))["by"], "")

    def test_a_linked_minecraft_name_on_a_pin_counts_as_that_player(self):
        # The hook: when the server sends a player's name in `by` for a pin, it joins their flags.
        linked = dict(self.NAMED, waypoints=self.NAMED["waypoints"] + [dict(self.NAMED["waypoints"][2], id="p00000009", name="linked pin", by="Mossy_Fox")])
        pin = [x for x in self.made(linked) if x["name"] == "linked pin"][0]
        self.assertEqual((pin["maker"], pin["col"]), ("n:mossy_fox", run("mapMakerColour('mossy_fox')")))

    def test_the_list_on_the_screen(self):
        js = code(read("map.js"))
        self.assertIn('if (l.id === "waypoints" && on.has("waypoints")) paintMakers(rows);', js)
        self.assertIn('const list = mapMakers(wps, dim); if (!list.length) return;', js)                   # nothing at all when names are hidden
        self.assertIn('row.setAttribute("aria-checked", makersOff.has(mk.key) ? "false" : "true");', js)   # all on to begin with
        self.assertIn('el("span", "mm-rl", mk.label)', js)                                                  # the name beside the colour: never colour alone
        self.assertIn("wps.filter((w) => !makersOff.has(w.maker))", js)
        self.assertNotIn("makersOff", js[js.index("function savePrefs()"):js.index("const isOpen")])        # names are not left in the browser's storage


class ReviewNotes(unittest.TestCase):
    def setUp(self):
        self.js = code(read("map.js"))

    def test_an_answer_for_another_world_is_never_shown(self):
        self.assertIn("if (a.world !== world) { busy = false; load(); return; }", self.js)
        for part in ("async function savePin()", "async function removeWaypoint("):
            body = self.js[self.js.index(part):]
            self.assertLess(body.index("if (a.world !== world) {"), body.index("takeWaypoints(a)"))

    def test_drop_pin_stays_when_the_layer_is_off_and_brings_it_back(self):
        self.assertIn('if (pin && !on.has("waypoints")) { on.add("waypoints"); savePrefs(); paintMenu(); }', self.js)

    def test_focus_stays_in_the_map_after_a_save(self):
        self.assertIn('paintPop(); ($("mmPopClose") || canvas).focus({ preventScroll: true });', self.js)

    def test_a_pin_can_be_dropped_without_a_pointer(self):
        # Enter or Space on the map is a press in its middle (mapview.js): while a pin is being
        # dropped, that is where it goes. Drop pin hands the keys to the map.
        self.assertIn('else if (e.key === "Enter" || e.key === " ") { e.preventDefault(); o.pick(v.W / 2, v.H / 2); }', read("mapview.js"))
        self.assertIn('if (pin.stage === "place") { const b = blockAt(q); pin = { stage: "name", x: b.x, z: b.z }; draw(); }', self.js)
        self.assertIn("if (!pin) canvas.focus({ preventScroll: true });", self.js)
        self.assertIn("or press Enter for the middle of the map", self.js)

    def test_a_waypoint_someone_else_removed_says_so(self):
        self.assertIn("if (e.status === 404) { said(errText(e)); loadWaypoints();", self.js)


class WaypointScreen(unittest.TestCase):
    def setUp(self):
        self.js, self.css, self.html = code(read("map.js")), read("app.css"), read("index.html")
        self.screen = re.search(r'<section class="screen map-screen" id="mapScreen".*?</section>', self.html, re.S).group(0)

    def test_friends_get_no_drop_pin_and_no_remove_at_all(self):
        # Neither button is in the page: map.js builds each one, and only when the server says
        # this visitor may use it (and the server checks again on every change).
        self.assertNotIn("Drop pin", self.screen)
        self.assertNotIn("Remove", self.screen)
        self.assertIn('<div class="mm-pin" id="mmPin"></div>', self.screen)
        self.assertIn('const canPin = () => !!map && wpAdd && can("waypoints.add");', self.js)
        pin = self.js[self.js.index("function paintPin()"):self.js.index("function paintPop()")]
        self.assertLess(pin.index("if (may) {"), pin.index('"Drop pin"'))
        self.assertIn('if (may !== !!box.firstChild) {\n      box.textContent = "";', pin)             # taken away again when it stops being true
        self.assertIn('const mayRemove = !!w && w.removable && can("waypoints.remove");', self.js)
        card = self.js[self.js.index("function buildCard("):self.js.index("function buildPinForm(")]
        self.assertLess(card.index("if (mayRemove) {"), card.index('"Remove"'))
        self.assertIn("if (!mayRemove) box.append(el(\"p\", \"mm-popmeta\", mapWaypointNote(w)));", card)

    def test_names_reach_the_screen_as_text(self):
        # el() sets textContent; the canvas draws text. The only style set from script is the
        # card's place: two whole numbers of pixels worked out here, nothing from the server.
        self.assertIn("if (text != null) e.textContent = text;", self.js)
        styled = re.findall(r"[^\n;]*\.style\b[^;]*;", self.js)
        self.assertEqual([x.strip() for x in styled], ['box.style.left = p.left + "px";', 'box.style.top = p.top + "px";'])
        self.assertIn("return { left: Math.round(", read("maptools.js"))
        for banned in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write", "eval(", "new Function", "cssText", "setAttribute(\"style\""):
            self.assertNotIn(banned, self.js)

    def test_the_requests_are_the_documented_ones(self):
        self.assertIn('call("GET", "/api/map/waypoints")', self.js)
        self.assertIn('call("POST", "/api/map/waypoints/add", { name, dim: MAP_WP_SEND[dim], x: pin.x, z: pin.z, world })', self.js)
        self.assertIn('call("POST", "/api/map/waypoints/remove", { id: w.id, world })', self.js)
        self.assertEqual(len(re.findall(r'call\("(?:GET|POST)", "/api/map/waypoints', self.js)), 3)
        # A list for another world, or one asked for before a change, is never shown.
        self.assertIn("if (mine !== wpAsk || a.world !== world || forWorld !== world) return;", self.js)
        # What the server refuses is shown in its own words, in the form.
        self.assertIn("popError(errText(e));", self.js)

    def test_per_world_and_per_dimension(self):
        self.assertIn("pop = null; pin = null; wps = []; makersOff = new Set(); over = null; wpAdd = false; world = a.world;", self.js)     # a world switch starts empty
        self.assertIn("dim = d; target = null; point = null; hover = null; pop = null; pin = null;", self.js)

    def test_remove_takes_two_presses(self):
        self.assertIn('sure === w.id ? "Remove for everyone?" : "Remove"', self.js)
        self.assertIn("if (sure === w.id) removeWaypoint(w, del); else { sure = w.id;", self.js)

    def test_a_flag_opens_its_card_and_escape_closes_it_first(self):
        self.assertIn('const flag = !!near && near.m.layer === "waypoints";', self.js)
        self.assertIn("pop = flag && target && target.id === near.m.id ? near.m.id : null;", self.js)
        self.assertIn('if (e.key !== "Escape" || !(pin || pop)) return;\n    if (pop && target && target.id === pop) target = null;\n    e.stopPropagation();', self.js)
        self.assertIn('<div class="mm-pop hide" id="mmPop" role="group" aria-label="Waypoint"></div>', self.screen)
        self.assertIn('err.setAttribute("role", "alert")', self.js)

    def test_a_phone_names_only_the_flag_picked(self):
        self.assertIn('if (m.layer !== "waypoints" || (PHONE_MAP.matches && !picked)) return;', self.js)
        self.assertIn(".mm.is-phone .mm-pinhint {", self.css)
        self.assertIn(".mm.can-pin .mm-coords, .mm.can-pin .mm-stamp { max-width: calc(100% - 128px); }", self.css)

    def test_the_card_is_in_the_pages_style(self):
        pop = re.search(r"\.mm-pop \{(.*?)\}", self.css, re.S).group(1)
        self.assertIn("inset 0 0 0 4px #ff9be0", pop)                        # the layer's own colour frames it
        self.assertIn(".mm-pop > b { font: 9px/1.5 var(--pix);", self.css)
        self.assertIn('"#ff9be0"', read("maptools.js"))
        hint = re.search(r"\.mm-pinhint, \.mm-said \{(.*?)\}", self.css, re.S).group(1)
        self.assertIn("var(--tex-planks)", hint)


class Preview(unittest.TestCase):
    def test_the_previews_invented_waypoints_are_ones_the_server_would_show(self):
        # scripts/preview.py is read, not imported (it loads the page handler with its own stubs).
        import time
        with open(os.path.join(ROOT, "scripts", "preview.py"), encoding="utf-8") as f:
            src = f.read()
        scope = {"time": time}
        exec(re.search(r"^def invented_waypoints\(\):.*?^    }\n", src, re.S | re.M).group(0), scope)
        docs = scope["invented_waypoints"]()
        game, page = docs["maps/world/waypoints-game.json"], docs["maps/world/waypoints-page.json"]
        self.assertEqual(len(waypoints.clean_game(game)["list"]), len(game["list"]))       # no row is dropped
        self.assertEqual(len(waypoints.clean_page(page)["pins"]), len(page["pins"]))
        dims = {row[3] for row in game["list"] + page["pins"]}
        self.assertEqual(dims, {"overworld", "the_nether", "the_end"})
        self.assertEqual({row[2] for row in page["pins"]}, {"owner", "moderator"})
        # Invented names only: the ones the preview already uses for its players.
        self.assertLessEqual({row[2] for row in game["list"]}, {"OwnerName", "BlockFan_42"})
        self.assertIn('PLAYERS = [{"name": "OwnerName", "op": True}, {"name": "BlockFan_42", "op": False}', src)
        # The names switch is the server's own setting, and the online list follows it too.
        self.assertIn('main.SHOW_ONLINE_NAMES = q["names"][0] == "shown"', src)


class Screen(unittest.TestCase):
    def setUp(self):
        self.js, self.tools = code(read("map.js")), code(read("maptools.js"))
        self.html, self.css, self.app = (read(n) for n in ("index.html", "app.css", "app.js"))
        self.screen = re.search(r'<section class="screen map-screen" id="mapScreen".*?</section>', self.html, re.S).group(0)

    def test_untrusted_data_never_becomes_markup(self):
        # Names, numbers and words reach the screen as text (textContent, canvas text), never as HTML.
        for src in (self.js, self.tools):
            for banned in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write", "eval(", "new Function", "cssText"):
                self.assertFalse(banned in src, banned)
        self.assertNotIn(".style", self.tools)
        # map.js sets one thing through .style: where the waypoint card is (WaypointScreen below).
        self.assertEqual(self.js.count(".style"), 2)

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

    def test_the_screen_follows_the_map_while_the_server_runs(self):
        # The status carries the map's version; when it moves, the details are asked for again
        # (GET /api/map), with no reload of the page.
        self.assertIn('sig = st.world + "|" + job + "|" + ((st.map && st.map.v) || 0);', self.js)
        self.assertIn("if (sig !== shownFor || Date.now() - loadedAt > 60000) { shownFor = sig; load(); }", self.js)
        self.assertNotIn("location.reload", self.js)
        # The empty-state words are told how often the map is updated.
        self.assertIn('mapEmptyText(map ? "" : why, st && st.map && st.map.job, dim, has, st && st.map && st.map.live)', self.js)

    def test_a_tiles_old_picture_stays_until_the_new_one_has_loaded(self):
        # A tile is kept under its place and version; `shown` remembers the picture last loaded for each place.
        self.assertIn("const shown = new Map();", self.js)
        self.assertIn('const base = world + "/" + dim + "/" + level + "/" + x + "_" + z, key = base + "/" + ver;', self.js)
        self.assertIn('t = { bmp: null, state: "wait", base, url: "/api/map/tile?d=" + dim + "&l=" + level + "&x=" + x + "&z=" + z + "&v=" + ver };', self.js)
        self.assertIn('.then((bmp) => { t.bmp = bmp; t.state = "ok"; shown.set(t.base, t); draw(); })', self.js)
        # Painting: the new version if it has arrived, else the one that was there.
        self.assertIn("const had = t && !t.bmp ? shown.get(t.base) : null, b = t && t.bmp ? t.bmp : had && had.bmp;", self.js)
        self.assertIn("if (had) had.used = Date.now();", self.js)     # still on screen: not thrown out as unused
        self.assertIn("if (!b) continue;", self.js)
        self.assertIn("lg.drawImage(b, x0, z0,", self.js)
        self.assertNotIn("lg.drawImage(t.bmp", self.js)
        # A picture that is thrown out, or belongs to another world, is not kept in `shown`.
        self.assertIn("tiles.delete(k); if (shown.get(t.base) === t) shown.delete(t.base);", self.js)
        self.assertIn("tiles.clear(); shown.clear();", self.js)
        # The version in the address is what makes a changed tile a new request (and an unchanged one none).
        self.assertEqual(self.js.count('"&v=" + ver'), 1)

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
        self.assertEqual(self.js.count("/api/"), 5)                           # the details and the tiles, as before, and the three waypoint routes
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
