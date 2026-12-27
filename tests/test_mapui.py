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
       "markers": {"over": {"portals": [[100, 64, 200], [-300, 70, 40]], "beds": [[104, 64, 201, "Alex_1"], [90, 64, 90, None]],
                            "allbeds": [[150, 66, 120], [-20, 63, 260]]}}}
PLAYERS = [{"name": "Alex_1", "dim": "over", "x": 0, "y": 70, "z": 0}, {"name": "Sam_2", "dim": "nether", "x": 10, "y": 60, "z": -20}]


@unittest.skipUnless(NODE, "node is not installed")
class Tools(unittest.TestCase):
    def test_defaults_are_what_people_already_know(self):
        self.assertEqual(run("MAP_DEFAULT_ON"), ["terrain", "players", "spawn", "portals", "waypoints", "beds"])
        layers = {l["id"]: l for l in run("MAP_LAYERS")}
        self.assertEqual(layers["beds"]["perm"], "map.beds")           # beds: owner and moderators
        self.assertEqual(layers["allbeds"]["perm"], "map.beds")        # all of them too
        self.assertEqual((layers["allbeds"]["dims"], layers["allbeds"]["group"], layers["allbeds"]["label"]), (["over"], "real", "All beds"))
        self.assertNotIn("allbeds", run("MAP_DEFAULT_ON"))               # off until ticked: players' beds are what is looked for
        self.assertEqual(layers["players"]["perm"], "map.positions")
        # No spoiler or seed layer of any kind. Waypoints are for everyone (no permission), in every dimension.
        self.assertEqual(sorted(layers), ["allbeds", "beds", "grid", "players", "portals", "spawn", "terrain", "waypoints"])
        self.assertEqual((layers["waypoints"].get("perm"), layers["waypoints"]["dims"], layers["waypoints"]["group"]), (None, ["over", "nether", "end"], "real"))
        self.assertEqual(run("MAP_GROUPS"), [["real", "Explored"], ["tool", "Tools"]])

    def test_layers_by_permission_and_dimension(self):
        ids = lambda dim, perms: [l["id"] for l in run("mapLayersFor(%s, (p) => %s.includes(p))" % (json.dumps(dim), json.dumps(perms)))]
        self.assertEqual(ids("over", []), ["terrain", "spawn", "portals", "waypoints", "grid"])          # a friend
        self.assertEqual(ids("over", ["map.positions"]), ["terrain", "players", "spawn", "portals", "waypoints", "grid"])
        self.assertEqual(ids("over", ["map.positions", "map.beds"]), ["terrain", "players", "spawn", "portals", "waypoints", "beds", "allbeds", "grid"])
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
        self.assertEqual(ids(["beds", "players"]), ["bed104_64_201_Alex_1", "bed90_64_90_", "p:Alex_1"])   # only players in this dimension
        self.assertEqual(ids(["allbeds"]), ["abed150_66_120", "abed-20_63_260"])
        self.assertEqual(ids(["spawn", "portals", "beds", "allbeds", "players"], "nether"), ["p:Sam_2"])
        # A friend's answer has no "beds" or "allbeds" at all: the layers being on draw nothing.
        friend = json.loads(json.dumps(MAP)); del friend["markers"]["over"]["beds"]; del friend["markers"]["over"]["allbeds"]
        self.assertEqual(run("mapMarkers(%s, 'over', new Set(['beds', 'allbeds']), [])" % json.dumps(friend)), [])

    def test_a_players_bed_is_labelled_with_their_name(self):
        names = lambda on: [m["name"] for m in run("mapMarkers(%s, 'over', new Set(%s), [])" % (json.dumps(MAP), json.dumps(on)))]
        self.assertEqual(names(["beds"]), ["Alex_1's bed", "A player's bed"])          # no name known: whose is not guessed
        self.assertEqual(names(["allbeds"]), ["Bed at 150, 120", "Bed at -20, 260"])    # the others are nobody's in particular
        for bad in ("<b>", "x" * 17, "", 5, None, "Al ex"):
            self.assertEqual(run("mapBedName(%s)" % json.dumps(bad)), "A player's bed", bad)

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
        self.assertEqual(run("[MAP_MIN_S, MAP_MAX_S]"), [0.125, 64])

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
        self.assertIn('setDis($("stopBtn"), !running() || !!st.resting || !!sp);', app)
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

    def test_unexplored_and_no_locked_group(self):
        self.assertEqual(sorted(run("MAP_FOG")), ["end", "nether", "over"])
        # The map has no group for something that is switched off: no lock, no hint (tests/test_mapsettings.py).
        self.assertEqual(run("typeof MAP_LOCKED"), "undefined")
        self.assertEqual(sorted(set(l["group"] for l in run("MAP_LAYERS"))), ["real", "tool"])

    def test_where_the_map_opens(self):
        self.assertEqual(run("mapCenter(%s, 'over')" % json.dumps(MAP)), {"x": 8, "z": -24})          # world spawn
        self.assertEqual(run("mapCenter(%s, 'nether')" % json.dumps(MAP)), {"x": 1, "z": -3})
        self.assertEqual(run("mapCenter(%s, 'end')" % json.dumps(MAP)), {"x": 1536, "z": 256})      # the middle of what is drawn
        self.assertEqual(run("mapCenter(null, 'over')"), {"x": 0, "z": 0})

    def test_remembered_choices_are_read_as_untrusted(self):
        first = ["terrain", "players", "spawn", "portals", "waypoints", "beds"]
        groups = {"real": True, "pred": True, "tool": True, "icon": True, "maker": True}        # the two lists under Waypoints start open too
        # No predicted layer is ticked until this device ticks one (tests/test_mappred.py has the rest).
        self.assertEqual(run("mapPrefs(null, false)"), {"menu": True, "on": first, "groups": groups, "prom": False, "icons": [], "pred": [], "predOver": False})
        self.assertFalse(run("mapPrefs(null, true)")["menu"])                   # a phone starts with the sheet closed
        p = run("mapPrefs(%s, false)" % json.dumps(json.dumps({"menu": False, "on": ["grid", "seed", "<b>", "grid", 7], "groups": {"real": False, "x": 1}})))
        # Saved before waypoints existed: the new layer starts on, as its default says.
        self.assertEqual(p, {"menu": False, "on": ["grid", "waypoints"], "groups": dict(groups, real=False), "prom": False, "icons": [], "pred": [], "predOver": False})
        for junk in ('"{"', '"[1,2]"', '"7"', '"\\"x\\""'):
            self.assertEqual(run("mapPrefs(%s, false)" % junk)["on"], first, junk)

    def test_a_layer_switched_off_stays_off(self):
        # What the map saves names the layers the device had been offered ("known"): waypoints
        # switched off by someone who has seen the layer stays off; junk there changes nothing.
        prefs = lambda doc: run("mapPrefs(%s, false)" % json.dumps(json.dumps(doc)))["on"]
        known = ["terrain", "players", "spawn", "portals", "waypoints", "beds", "grid"]
        self.assertEqual(prefs({"on": ["terrain"], "known": known}), ["terrain"])
        self.assertEqual(prefs({"on": ["terrain", "waypoints"], "known": known}), ["terrain", "waypoints"])
        self.assertEqual(prefs({"on": ["terrain"], "known": ["terrain", "players", "spawn", "portals", "<b>", 7]}), ["terrain", "waypoints", "beds"])
        self.assertEqual(prefs({"on": ["terrain"], "known": "waypoints"}), ["terrain", "waypoints"])
        # Beds switched off by someone who had the layer stays off; All beds is never switched on by itself.
        self.assertEqual(prefs({"on": ["terrain"], "known": known + ["allbeds"]}), ["terrain"])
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
             "can": {"add": False, "remove": False, "edit": False},
             "waypoints": [
                 {"id": "g1a2b3c4d", "name": "peaking mountain", "by": "mossy_fox", "via": "game", "role": None, "dim": "overworld",
                  "x": -50, "y": 118, "z": -230, "at": 1798000000, "removable": False, "icon": "tree", "display": "prominent", "ysrc": None, "editable": False},
                 {"id": "g1a2b3c4e", "name": "blaze farm", "by": None, "via": "game", "role": None, "dim": "the_nether",
                  "x": 120, "y": 70, "z": -64, "at": 1798000001, "removable": False, "icon": "farm", "display": "normal", "ysrc": None, "editable": False},
                 {"id": "p00000001", "name": "meeting spot", "by": "the owner", "via": "page", "role": "owner", "dim": "overworld",
                  "x": 60, "y": None, "z": 120, "at": 1798000002, "removable": True, "icon": "pin", "display": "normal", "ysrc": None, "editable": True},
                 {"id": "p00000002", "name": "way home", "by": "a moderator", "via": "page", "role": "moderator", "dim": "the_end",
                  "x": 90, "y": 64, "z": -30, "at": 1798000003, "removable": True, "icon": "star", "display": "normal", "ysrc": "surface", "editable": True}]}


@unittest.skipUnless(NODE, "node is not installed")
class Waypoints(unittest.TestCase):
    def wps(self, answer=WAYPOINTS):
        return run("mapWaypoints(%s)" % json.dumps(answer))

    def test_the_answer_in_the_maps_terms(self):
        w = self.wps()
        self.assertEqual([(x["id"], x["dim"]) for x in w], [("g1a2b3c4d", "over"), ("g1a2b3c4e", "nether"), ("p00000001", "over"), ("p00000002", "end")])
        self.assertEqual(w[0], {"id": "g1a2b3c4d", "name": "peaking mountain", "by": "mossy_fox", "via": "game", "role": None, "dim": "over",
                                "x": -50, "y": 118, "z": -230, "removable": False, "icon": "tree", "display": "prominent", "surface": False, "editable": False})
        self.assertEqual((w[2]["by"], w[2]["role"], w[2]["y"], w[2]["removable"], w[2]["editable"]), ("the owner", "owner", None, True, True))
        self.assertEqual([(x["icon"], x["display"], x["surface"]) for x in w],
                         [("tree", "prominent", False), ("farm", "normal", False), ("pin", "normal", False), ("star", "normal", True)])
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
                               "x": -50, "y": None, "z": -230, "removable": False,           # only `true` is removable
                               "icon": "tree", "display": "prominent", "surface": False, "editable": False})
        self.assertEqual(run("[mapNameMax(%s), mapNameMax(null), mapNameMax({limits: {name_max: 12}}), mapNameMax({limits: {name_max: 1e9}}), mapNameMax({limits: {name_max: '9'}})]"
                             % json.dumps(WAYPOINTS)), [24, 24, 12, 24, 24])

    def test_flags_on_the_map_only_in_their_dimension_and_only_when_on(self):
        marks = lambda on, dim: run("mapMarkers(%s, %s, new Set(%s), [], mapWaypoints(%s))" % (json.dumps(MAP), json.dumps(dim), json.dumps(on), json.dumps(WAYPOINTS)))
        self.assertEqual(marks(["waypoints"], "over"), [
            {"layer": "waypoints", "x": -50, "z": -230, "name": "peaking mountain", "id": "w:g1a2b3c4d", "icon": "tree", "display": "prominent"},
            {"layer": "waypoints", "x": 60, "z": 120, "name": "meeting spot", "id": "w:p00000001", "icon": "pin", "display": "normal"}])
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
        self.assertEqual(line("mapWaypointWhere", w[2]), "X 60 \u00b7 Y not recorded \u00b7 Z 120")   # an old pin has no height: said, not left out
        self.assertEqual(line("mapWaypointWhere", w[3]), "X 90 \u00b7 Y 64 (surface) \u00b7 Z -30")    # a pin's height is the surface the map drew
        self.assertEqual(line("mapWaypointLooks", w[0]), "Tree icon \u00b7 prominent")
        self.assertEqual(line("mapWaypointLooks", w[2]), "Pin icon \u00b7 normal")
        self.assertEqual(line("mapWaypointNote", w[0]), "Read-only here. mossy_fox changes it in the game (!wp, !unsave); the owner or a moderator can change or remove it on this page.")
        self.assertEqual(line("mapWaypointNote", w[2]), "Read-only here. The owner or a moderator can change or remove it on this page.")

    def test_the_maker_is_left_out_when_the_server_leaves_it_out(self):
        # show_online_names_to_friends off: the server sends by = null to a friend, and the card
        # then has no name in it and no empty "by".
        hidden = self.wps()[1]
        self.assertIsNone(hidden["by"])
        self.assertEqual(run("mapWaypointBy(%s)" % json.dumps(hidden)), "Saved in the game")
        self.assertEqual(run("mapWaypointNote(%s)" % json.dumps(hidden)), "Read-only here. Whoever saved it changes it in the game (!wp, !unsave); the owner or a moderator can change or remove it on this page.")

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
        self.assertEqual(m, {"layer": "waypoints", "x": -50, "z": -230, "name": "peaking mountain", "id": "w:g1a2b3c4d", "icon": "tree", "display": "prominent",
                             "col": by["peaking mountain"]["col"], "by": "mossy_fox"})

    def test_the_label_names_the_maker_only_when_asked(self):
        m = {"name": "peaking mountain", "by": "mossy_fox"}
        self.assertEqual(run("mapFlagLabel(%s, false)" % json.dumps(m)), {"name": "peaking mountain", "by": ""})
        self.assertEqual(run("mapFlagLabel(%s, true)" % json.dumps(m)), {"name": "peaking mountain", "by": " \u00b7 mossy_fox"})
        self.assertEqual(run("mapFlagLabel({name: 'x', by: null}, true)"), {"name": "x", "by": ""})
        js = code(read("map.js"))
        self.assertIn("near = picked || over === m.id,", js)                           # under the pointer, or picked (a tap on a phone)
        self.assertIn("const t = mapFlagLabel(m, k.near);", js)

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
        # No "By player" head and no rows when names are hidden (mapMakers is then empty).
        self.assertIn('const list = mapMakers(wps, dim);\n    if (list.length && head("maker", "By player", list.filter((mk) => makersOff.has(mk.key)).length)) list.forEach((mk, i) => '
                      'sw("maker", String(i), !makersOff.has(mk.key), dotCanvas(mk.col), mk.label, mk.n,', js)     # all on to begin with; the name beside the colour, never colour alone
        self.assertIn('row.setAttribute("aria-checked", isOn ? "true" : "false");', js)
        self.assertIn('row.append(el("span", "mm-box"), pic, el("span", "mm-rl", text), el("span", "mm-rn", String(n)));', js)     # the name is text
        self.assertNotRegex(js, r"dataset\[key\] = (?!val;)")                                                # a row's data attribute is a number or an icon's id, never a name
        self.assertNotIn("dataset.maker = mk", js)
        # One rule decides what shows (mapWpSeen): the markers drawn and the card that may open.
        self.assertIn("const filt = () => ({ prom: prefs.prom, icons: iconsOff, makers: makersOff });", js)
        self.assertIn("const seen = (w) => mapWpSeen(w, filt());", js)
        self.assertIn("players(), wps.filter(seen));", js)
        self.assertIn('wps.find((w) => "w:" + w.id === pop && w.dim === dim && seen(w))', js)
        # "Prominent only" and the icons switched off are kept on the device (an icon's id says nothing about anyone);
        self.assertNotIn("makersOff", js[js.index("function savePrefs()"):js.index("const isOpen")])        # names are not left in the browser's storage


def agent_icons():
    """WP_ICONS as scripts/mc-agent.py has it (read, not imported: the agent is a script)."""
    with open(os.path.join(ROOT, "scripts", "mc-agent.py"), encoding="utf-8") as f:
        body = re.search(r"^WP_ICONS = \((.*?)\)", f.read(), re.S | re.M).group(1)
    return re.findall(r'"([a-z]+)"', body)


@unittest.skipUnless(NODE, "node is not installed")
class IconsAndDisplay(unittest.TestCase):
    """Each waypoint's icon and display: the 14 bitmaps, how one is drawn at a zoom, the viewer's
    filters, and the words. Invented data."""
    W = [{"id": "a", "dim": "over", "icon": "home", "display": "prominent", "maker": "n:mossy_fox"},
         {"id": "b", "dim": "over", "icon": "farm", "display": "normal", "maker": "n:mossy_fox"},
         {"id": "c", "dim": "over", "icon": "farm", "display": "normal", "maker": "n:kettle99"},
         {"id": "d", "dim": "over", "icon": "pin", "display": "normal", "maker": "s:owner"},
         {"id": "e", "dim": "nether", "icon": "skull", "display": "prominent", "maker": "n:kettle99"},
         {"id": "f", "dim": "nether", "icon": "farm", "display": "normal", "maker": ""}]

    def test_nothing_on_the_map_lies_over_anything_else(self):
        # mapDeclutter, in the order of who goes first. [x, y, w, h] of the icon, the dot it may
        # become, and the places its name may go.
        def got(*marks):
            return [[m["small"], m["name"]] for m in run("mapDeclutter(%s)" % json.dumps(list(marks)))]
        big = {"icon": [0, 0, 28, 28], "dot": None, "names": [[-20, 32, 70, 14], [-20, -18, 70, 14]]}
        clear = {"icon": [200, 0, 20, 20], "dot": [206, 6, 8, 8], "names": [[180, 24, 60, 14], [180, -18, 60, 14]]}
        self.assertEqual(got(big, clear), [[False, 0], [False, 0]])
        # An icon over one that went before it becomes its dot, and a dot has no name.
        on_icon = {"icon": [20, 10, 20, 20], "dot": [26, 16, 8, 8], "names": [[0, 60, 60, 14]]}
        self.assertEqual(got(big, on_icon), [[False, 0], [True, -1]])
        self.assertEqual(got(on_icon, big)[0], [False, 0])                         # whoever goes first keeps its icon
        self.assertEqual(got(big, dict(on_icon, dot=None))[1][0], False)           # nothing to become: it stays (a player, a portal)
        # A name over another name moves to its next place, and is left out when none is free.
        under = {"icon": [60, 60, 20, 20], "dot": [66, 66, 8, 8], "names": [[20, 40, 60, 14], [20, 100, 60, 14]]}
        self.assertEqual(got(big, under), [[False, 0], [False, 1]])
        self.assertEqual(got(big, dict(under, names=under["names"][:1])), [[False, 0], [False, -1]])
        # A name never lies over another marker's icon, whichever came first; its own icon doesn't count.
        portal = {"icon": [100, 100, 18, 18], "dot": None, "names": []}
        named = {"icon": [60, 70, 20, 20], "dot": None, "names": [[80, 104, 60, 14], [80, 60, 60, 14]]}
        self.assertEqual(got(named, portal), [[False, 1], [False, -1]])
        self.assertEqual(got(portal, named), [[False, -1], [False, 1]])
        own = {"icon": [0, 0, 20, 20], "dot": None, "names": [[-10, 10, 40, 14]]}
        self.assertEqual(got(own), [[False, 0]])
        # A player's name is placed after every waypoint's, though the player's icon goes before them.
        player = {"icon": [300, 300, 22, 22], "dot": None, "last": True, "names": [[280, 325, 70, 14], [280, 283, 70, 14]]}
        town = {"icon": [300, 340, 20, 20], "dot": [306, 346, 8, 8], "names": [[290, 326, 50, 14]]}
        self.assertEqual(got(player, town), [[False, 1], [False, 0]])
        # The one pointed at or picked keeps its icon and its name's first place, whatever is there.
        self.assertEqual(got(big, dict(on_icon, keep=True, names=[[-20, 32, 70, 14]])), [[False, 0], [False, 0]])
        self.assertEqual(got(), [])
        js = code(read("map.js"))
        self.assertIn('const first = (m) => (m === top || (target && target.id === m.id) ? 0 : big(m) ? 1 : m.layer !== "waypoints" ? 2 : 3);', js)
        self.assertIn('last: q.m.layer === "players"', js)
        self.assertIn("dot: k.lv === 2 && !k.near ? dot : null", js)               # a prominent one is never made a dot
        self.assertIn("if (lv === 0 || at.small) {", js)

    def test_the_fourteen_icons_are_the_servers_and_the_agents(self):
        ids = run("MAP_WP_ICON_IDS")
        self.assertEqual(ids, ["pin", "home", "base", "portal", "farm", "mine", "village", "loot", "star", "heart", "skull", "tree", "fish", "gem"])
        self.assertEqual(ids, list(waypoints.ICONS))                 # the same names in the same order, in all three places
        self.assertEqual(ids, agent_icons())
        self.assertEqual(run("Object.keys(MAP_WP_ICONS)"), ids)
        self.assertEqual([d[0] for d in run("MAP_WP_DISPLAYS")], list(waypoints.DISPLAYS))
        self.assertEqual(run("MAP_WP_DISPLAYS.map((d) => d[1])"), ["Normal", "Prominent (big)"])
        self.assertEqual(run("MAP_WP_ICON_IDS.map(mapCap)")[:3], ["Pin", "Home", "Base"])

    def test_every_icon_is_our_own_seven_by_seven_bitmap(self):
        icons, layer = run("MAP_WP_ICONS"), run("MAP_ICON")
        for name, rows in icons.items():
            self.assertEqual([len(r) for r in rows], [7] * 7, name)
            self.assertTrue(all(isinstance(r, str) and set(r) <= set("#.") for r in rows), name)
            self.assertGreaterEqual("".join(rows).count("#"), 12, name)      # none empty, none a speck
            self.assertLess("".join(rows).count("#"), 49, name)             # none a solid square
        # All 14 can be told apart, and from every other marker on the map. "pin" is the layer's flag.
        self.assertEqual(len({"".join(rows) for rows in icons.values()}), 14)
        self.assertEqual(icons["pin"], layer["waypoints"])
        for name, rows in icons.items():
            same = [k for k, v in layer.items() if v == rows]
            self.assertEqual(same, ["waypoints"] if name == "pin" else [], name)
        # No picture file, no upload: an icon is an id from the fixed set and nothing else.
        tools = code(read("maptools.js"))
        self.assertNotRegex(tools, r"\.(png|jpg|gif|svg)\b")
        self.assertIn("pin: MAP_ICON.waypoints,", tools)

    def test_how_a_waypoint_is_drawn_at_each_zoom(self):
        level = lambda display, picked=False: run("[0.125, 0.25, 0.49, 0.5, 0.75, 0.99, 1, 2, 16].map((s) => mapWpLevel(%s, s, %s))" % (json.dumps(display), json.dumps(picked)))
        self.assertEqual(level("prominent"), [3] * 9)                         # a large icon and its name, always
        self.assertEqual(level("prominent", True), [3] * 9)
        self.assertEqual(level("normal"), [0, 0, 0, 0, 0, 0, 1, 2, 2])        # a dot, then an icon, then its name too
        self.assertEqual(level("normal", True), [2] * 9)                      # pointed at or picked: named at any zoom
        for odd in ("", "PROMINENT", "big", None, 7, True, ["prominent"]):   # anything else is a normal one
            self.assertEqual(level(odd), [0, 0, 0, 0, 0, 0, 1, 2, 2], odd)
        self.assertEqual(run("[mapWpLevel('normal', MAP_MIN_S), mapWpLevel('normal', MAP_MAX_S), mapWpLevel('prominent', MAP_MIN_S)]"), [0, 2, 3])
        # The steps +/- stop at: 0.125 0.25 0.5 dots, 1 icons, 2 and closer names.
        self.assertEqual(run("[0.125, 0.25, 0.5, 1, 2, 4, 8, 16].map((s) => mapWpLevel('normal', s, false))"), [0, 0, 0, 1, 2, 2, 2, 2])

    def test_icon_display_height_and_who_may_change_are_read_as_untrusted(self):
        good = WAYPOINTS["waypoints"][3]            # a star, normal, y from the surface, editable
        one = lambda **k: run("mapWaypoints(%s)" % json.dumps({"waypoints": [dict(good, **k)]}))[0]
        got = one()
        self.assertEqual((got["icon"], got["display"], got["y"], got["surface"], got["editable"]), ("star", "normal", 64, True, True))
        for icon in ("", "Star", "star ", "flag", "<img>", "__proto__", "constructor", "toString", "hasOwnProperty", "wp:star", 7, None, True, ["star"], {"0": "star"}):
            self.assertEqual(one(icon=icon)["icon"], "pin", icon)             # unknown: the flag, never a lookup that finds nothing
        for icon in waypoints.ICONS:
            self.assertEqual(one(icon=icon)["icon"], icon)
        for display in ("", "Prominent", "PROMINENT", "big", "prominent ", 1, True, None, ["prominent"]):
            self.assertEqual(one(display=display)["display"], "normal", display)
        self.assertEqual(one(display="prominent")["display"], "prominent")
        for editable in ("true", "yes", 1, None, [], {}):                     # only `true`
            self.assertFalse(one(editable=editable)["editable"], editable)
        for ysrc in ("Surface", "surface ", True, 1, None, ["surface"]):      # only exactly "surface"
            self.assertFalse(one(ysrc=ysrc)["surface"], ysrc)
        without = dict(good); [without.pop(k) for k in ("icon", "display", "ysrc", "editable")]      # an answer from before icons
        old = run("mapWaypoints(%s)" % json.dumps({"waypoints": [without]}))[0]
        self.assertEqual((old["icon"], old["display"], old["surface"], old["editable"]), ("pin", "normal", False, False))
        # Whatever came in, a row has exactly these fields, and a marker these.
        self.assertEqual(sorted(one(icon="__proto__", extra="<b>", col="red", maker="n:x")),
                         ["by", "dim", "display", "editable", "icon", "id", "name", "removable", "role", "surface", "via", "x", "y", "z"])
        marks = run("mapMarkers(null, 'end', new Set(['waypoints']), [], mapWaypoints(%s))" % json.dumps({"waypoints": [dict(good, icon="nope", display=7)]}))
        self.assertEqual(marks, [{"layer": "waypoints", "x": 90, "z": -30, "name": "way home", "id": "w:p00000002", "icon": "pin", "display": "normal"}])
        # Every icon a marker can carry has a bitmap to draw.
        self.assertTrue(run("MAP_WP_ICON_IDS.every((i) => Array.isArray(MAP_WP_ICONS[i]) && MAP_WP_ICONS[i].length === 7)"))

    def seen(self, prom=False, icons=(), makers=()):
        return "".join(run("%s.filter((w) => mapWpSeen(w, {prom: %s, icons: new Set(%s), makers: new Set(%s)})).map((w) => w.id)"
                           % (json.dumps(self.W), json.dumps(prom), json.dumps(list(icons)), json.dumps(list(makers)))))

    def test_the_three_filters(self):
        self.assertEqual(self.seen(), "abcdef")                               # nothing chosen: everything shows
        self.assertEqual(self.seen(prom=True), "ae")                          # Prominent only
        self.assertEqual(self.seen(icons=["farm"]), "ade")                    # By icon
        self.assertEqual(self.seen(icons=["farm", "pin", "skull"]), "a")
        self.assertEqual(self.seen(makers=["n:mossy_fox"]), "cdef")           # By player
        self.assertEqual(self.seen(makers=["s:owner", "n:kettle99"]), "abf")
        # A waypoint shows only when it passes all three.
        self.assertEqual(self.seen(prom=True, icons=["skull"]), "a")
        self.assertEqual(self.seen(prom=True, makers=["n:mossy_fox"]), "e")
        self.assertEqual(self.seen(icons=["farm"], makers=["n:mossy_fox"]), "de")
        self.assertEqual(self.seen(prom=True, icons=["home"], makers=["n:kettle99"]), "")
        self.assertEqual(self.seen(icons=["gem"], makers=["n:nobody"]), "abcdef")    # a filter on what isn't there hides nothing
        self.assertEqual(self.seen(makers=[""]), "abcde")                     # (names hidden: every maker is "", and the list is not offered)
        # A display that is not exactly "prominent" does not pass "Prominent only".
        self.assertFalse(run("mapWpSeen({icon: 'pin', display: 'Prominent', maker: ''}, {prom: true, icons: new Set(), makers: new Set()})"))

    def test_the_by_icon_list(self):
        use = lambda dim, off=(): [(r["icon"], r["label"], r["n"]) for r in run("mapIconsInUse(%s, %s, new Set(%s))" % (json.dumps(self.W), json.dumps(dim), json.dumps(list(off))))]
        self.assertEqual(use("over"), [("pin", "Pin", 1), ("home", "Home", 1), ("farm", "Farm", 2)])      # the set's order, not the list's
        self.assertEqual(use("nether"), [("farm", "Farm", 1), ("skull", "Skull", 1)])                     # the counts are this dimension's
        self.assertEqual(use("end"), [])
        # One switched off stays listed (with 0 where there is none), so it can be switched back on.
        self.assertEqual(use("over", ["farm"]), [("pin", "Pin", 1), ("home", "Home", 1), ("farm", "Farm", 2)])
        self.assertEqual(use("over", ["gem", "skull"]), [("pin", "Pin", 1), ("home", "Home", 1), ("farm", "Farm", 2), ("skull", "Skull", 0), ("gem", "Gem", 0)])
        self.assertEqual(use("end", ["tree"]), [("tree", "Tree", 0)])
        self.assertEqual(use("over", ["<b>", "nope"]), use("over"))           # only the 14 are ever listed
        self.assertEqual(run("mapIconsInUse([], 'over', new Set())"), [])
        js = code(read("map.js"))
        self.assertIn('sw("wicon", r.icon, !iconsOff.has(r.icon), iconCanvas({ id: "wp:" + r.icon, col: "#f2ead8" }), r.label, r.n,', js)
        self.assertIn('"Prominent only", here.filter((w) => w.display === "prominent").length,', js)

    def test_the_words_of_a_card_and_of_a_new_pin(self):
        looks = lambda icon, display: run("mapWaypointLooks(%s)" % json.dumps({"icon": icon, "display": display}))
        self.assertEqual(looks("home", "prominent"), "Home icon \u00b7 prominent")
        self.assertEqual(looks("farm", "normal"), "Farm icon \u00b7 normal")
        where = lambda **w: run("mapWaypointWhere(%s)" % json.dumps(dict({"x": -5, "z": 9}, **w)))
        self.assertEqual(where(y=74, surface=True), "X -5 \u00b7 Y 74 (surface) \u00b7 Z 9")
        self.assertEqual(where(y=74, surface=False), "X -5 \u00b7 Y 74 \u00b7 Z 9")          # saved in the game: where the player stood
        self.assertEqual(where(y=-52), "X -5 \u00b7 Y -52 \u00b7 Z 9")
        self.assertEqual(where(y=0, surface=True), "X -5 \u00b7 Y 0 (surface) \u00b7 Z 9")   # 0 is a height
        self.assertEqual(where(y=None, surface=True), "X -5 \u00b7 Y not recorded \u00b7 Z 9")
        self.assertEqual(where(), "X -5 \u00b7 Y not recorded \u00b7 Z 9")
        # The new pin's line: asked for, none, or the surface.
        self.assertEqual(run("[mapPinWhere(120, -40, undefined, 'Overworld'), mapPinWhere(120, -40, null, 'Nether'), mapPinWhere(120, -40, 74, 'The End'), mapPinWhere(0, 0, 0, 'Overworld'), mapPinWhere(1, 2, -12, 'Overworld')]"),
                         ["X 120 \u00b7 Y \u2026 \u00b7 Z -40 \u00b7 Overworld", "X 120 \u00b7 no Y here \u00b7 Z -40 \u00b7 Nether", "X 120 \u00b7 Y 74 (surface) \u00b7 Z -40 \u00b7 The End",
                          "X 0 \u00b7 Y 0 (surface) \u00b7 Z 0 \u00b7 Overworld", "X 1 \u00b7 Y -12 (surface) \u00b7 Z 2 \u00b7 Overworld"])
        # Someone who can't change one is told who can, and with which command.
        for w in ({"via": "game", "by": "mossy_fox"}, {"via": "game", "by": None}):
            note = run("mapWaypointNote(%s)" % json.dumps(w))
            self.assertIn("(!wp, !unsave)", note)
            self.assertIn("the owner or a moderator can change or remove it on this page", note)
        self.assertNotIn("!wp", run("mapWaypointNote({via: 'page', by: 'the owner'})"))     # a pin is not changed in the game
        self.assertIn("!save", read("index.html"))                                         # and the menu's key names !save

    def test_remembered_filters_are_read_as_untrusted(self):
        prefs = lambda doc, phone=False: run("mapPrefs(%s, %s)" % (json.dumps(doc if isinstance(doc, str) else json.dumps(doc)), json.dumps(phone)))
        p = prefs({"prom": True, "icons": ["farm", "home"], "groups": {"icon": False, "maker": False}})
        self.assertEqual((p["prom"], p["icons"], p["groups"]), (True, ["home", "farm"], {"real": True, "pred": True, "tool": True, "icon": False, "maker": False}))
        for prom in ("true", 1, "yes", [True], {"a": 1}, None):               # only `true`
            self.assertFalse(prefs({"prom": prom})["prom"], prom)
        hostile = prefs({"icons": ["skull", "<b>", 7, None, "skull", "__proto__", "constructor", "Home", ["gem"], {"tree": 1}, "gem"]})
        self.assertEqual(hostile["icons"], ["skull", "gem"])                  # known ids, once each, in the set's order
        for icons in ("home", 7, None, True, {"0": "home"}, {"length": 1, "0": "home", "includes": "x"}):
            self.assertEqual(prefs({"icons": icons})["icons"], [], icons)
        for g in ({"icon": 0, "maker": ""}, {"icon": "false", "maker": None}, "x", 7, None, ["icon"]):   # folded only for `false`
            got = prefs({"groups": g})["groups"]
            self.assertEqual((got["icon"], got["maker"]), (True, True), g)
        for junk in ('{', '[1,2]', '7', '"x"', 'null', '{"__proto__": {"prom": true, "icons": ["home"]}}'):
            got = prefs(junk)
            self.assertEqual((got["prom"], got["icons"], got["groups"]["icon"], got["groups"]["maker"]), (False, [], True, True), junk)
        self.assertEqual(sorted(prefs({"x": 1, "makers": ["n:mossy_fox"], "icons": ["tree"]})), ["groups", "icons", "menu", "on", "pred", "predOver", "prom"])   # nothing else is carried
        # What the screen saves is what this reads; no name of anyone is in it.
        js = code(read("map.js"))
        self.assertIn('known: MAP_LAYERS.map((l) => l.id), prom: prefs.prom, icons: Array.from(iconsOff), pred: Array.from(pon), predOver: prefs.predOver }));', js)
        self.assertIn("const iconsOff = new Set(prefs.icons);", js)


class ReviewNotes(unittest.TestCase):
    def setUp(self):
        self.js = code(read("map.js"))

    def test_an_answer_for_another_world_is_never_shown(self):
        self.assertIn("if (a.world !== world) { busy = false; load(); return; }", self.js)
        self.assertEqual(self.js.count("if (a.world !== world) { busy = false; load(); return; }"), 3)      # a change, a rename and a removal
        for part in ("async function editWaypoint(", "async function savePin()", "async function removeWaypoint("):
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
        self.assertIn('if (pin.stage === "place") { const b = blockAt(q); pin = { stage: "name", x: b.x, z: b.z, icon: "pin", display: "normal", y: undefined }; askPinY(pin); draw(); }', self.js)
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
        # The Icon and Display boxes too: built only for someone the server says may change this
        # waypoint (editable) who also holds the permission; nobody else's page has them.
        self.assertNotIn("mmWpIcon", self.screen)
        self.assertNotIn("mmWpDisplay", self.screen)
        self.assertIn('const mayEdit = !!w && w.editable && can("waypoints.edit");', self.js)
        self.assertIn("if (mayEdit) { nameBox(box, w); looksBoxes(box, w.icon, w.display, (sel) => editWaypoint(w, sel)); }", card)
        self.assertEqual(self.js.count("looksBoxes("), 3)             # defined once; used on a card (staff) and in the new pin's form
        self.assertEqual(self.js.count("editWaypoint("), 2)           # defined once; called from that one place
        form = self.js[self.js.index("function buildPinForm("):self.js.index("async function askPinY(")]
        self.assertIn("looksBoxes(box, pin.icon, pin.display,", form)
        self.assertIn("if (naming) buildPinForm(box); else if (w) buildCard(box, w, mayRemove, mayEdit);", self.js)
        self.assertIn("if (!may) pin = null;", pin)                   # no form without the right to drop a pin
        self.assertIn('editable: w.editable === true', read("maptools.js"))
        # Someone who can do neither is told who can.
        self.assertIn("if (!mayRemove && !mayEdit) box.append(el(\"p\", \"mm-popmeta\", mapWaypointNote(w)));", card)

    def test_names_reach_the_screen_as_text(self):
        # el() sets textContent; the canvas draws text. The only style set from script is the
        # card's place: two whole numbers of pixels worked out here, nothing from the server.
        self.assertIn("if (text != null) e.textContent = text;", self.js)
        styled = re.findall(r"[^\n;]*\.style\b[^;]*;", self.js)
        self.assertEqual([x.strip() for x in styled], ['if (area && under) box.style.bottom = Math.round(area.clientHeight - under.offsetTop + 6) + "px";',
                                                       'box.style.left = p.left + "px";', 'box.style.top = p.top + "px";'])
        self.assertIn("return { left: Math.round(", read("maptools.js"))
        for banned in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write", "eval(", "new Function", "cssText", "setAttribute(\"style\""):
            self.assertNotIn(banned, self.js)

    def test_the_requests_are_the_documented_ones(self):
        self.assertIn('call("GET", "/api/map/waypoints")', self.js)
        # A new pin: its icon and display go with it; no y is sent (the server reads it from the map).
        self.assertIn('call("POST", "/api/map/waypoints/add", { name, dim: MAP_WP_SEND[dim], x: pin.x, z: pin.z, icon: pin.icon, display: pin.display, world })', self.js)
        self.assertIn('call("POST", "/api/map/waypoints/remove", { id: w.id, world })', self.js)
        # A change sends the one thing that changed.
        self.assertIn('return call("POST", "/api/map/waypoints/edit", Object.assign({ id: w.id, world }, change));', self.js)
        self.assertIn('sendEdit(w, sel.id === "mmWpIcon" ? { icon: sel.value } : { display: sel.value })', self.js)
        self.assertIn("sendEdit(w, { name })", self.js)
        self.assertEqual(len(re.findall(r'call\("(?:GET|POST)", "/api/map/waypoints', self.js)), 4)
        # The y a pin would get is asked of the server, with whole numbers the page worked out and the world's name encoded.
        self.assertIn('call("GET", "/api/map/height?dim=" + MAP_WP_SEND[dim] + "&x=" + mine.x + "&z=" + mine.z + "&world=" + encodeURIComponent(world))', self.js)
        self.assertIn("if (Number.isInteger(a.y)) y = a.y;", self.js)           # and its answer is read as untrusted
        self.assertIn("if (pin === mine) { pin.y = y; draw(); }", self.js)      # an answer for a pin since cancelled is dropped
        self.assertEqual(len(re.findall(r'call\("(?:GET|POST)"', self.js)), 7)   # those five, GET /api/map and (tests/test_mappred.py) the seed
        # A list for another world, or one asked for before a change, is never shown.
        self.assertIn("if (mine !== wpAsk || a.world !== world || forWorld !== world) return;", self.js)
        # What the server refuses is shown in its own words, in the form.
        self.assertIn("popError(errText(e));", self.js)

    def test_per_world_and_per_dimension(self):
        self.assertIn("pop = null; pin = null; wps = []; makersOff.clear(); over = null; wpAdd = false; world = a.world;", self.js)     # a world switch starts empty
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

    def test_how_a_waypoint_is_drawn_is_decided_by_its_display_and_the_zoom(self):
        # One rule for every screen (mapWpLevel): a dot, a small icon, an icon and its name, or
        # (prominent) a large icon and its name. A phone draws the large one a size smaller.
        self.assertIn("near = picked || over === m.id, lv = mapWpLevel(m.display, s, near);", self.js)
        self.assertIn("const px = lv === 3 && !PHONE_MAP.matches ? 3 : 2, half = lv === 0 ? 4 : Math.ceil(px * 4.5);", self.js)
        mark = self.js[self.js.index("function paintMarker("):self.js.index("const popWaypoint")]
        dot, icon, name = mark.index("if (lv === 0 || at.small) {"), mark.index('drawIcon(g, "wp:" + m.icon, col, px,'), mark.index("wpName(m, k)")
        self.assertLess(dot, icon)                                           # a dot is only a dot
        self.assertIn("g.fillRect(x - 3, z - 3, 6, 6); return; }", mark[dot:icon])
        self.assertLess(icon, mark.index("if (!at.name) return;", icon)); self.assertLess(mark.index("if (!at.name) return;", icon), name)    # no name where there is no room for one
        # A waypoint's frame is thin (1 pixel) with a dark edge; the map's own markers keep theirs.
        self.assertIn('drawIcon(g, "wp:" + m.icon, col, px, x - half, z - half, 1);', mark)
        self.assertIn("drawIcon(g, l.id, l.col, 2, x - 9, z - 9);", mark)
        # In the lists and on the card a waypoint's icon is drawn the same way (two pixels a cell, a one-pixel frame).
        self.assertIn('if (wp) drawIcon(c.getContext("2d"), l.id, l.col, 2, 2, 2, 1); else drawIcon(c.getContext("2d"), l.id, l.col, 1, 1, 1);', self.js)
        self.assertIn("c.width = c.height = wp ? 22 : 11;", self.js)
        self.assertIn('if (thin) { c.fillStyle = "rgba(0,0,0,.85)"; c.fillRect(x - 1, y - 1, size + 2, size + 2); }', self.js)
        self.assertNotIn("PHONE_MAP", mark[icon:])                           # a phone names what a desktop names
        # Prominent ones are drawn over the others, and the one under the pointer over them all.
        self.assertIn('const big = (m) => (m.layer === "waypoints" && m.display === "prominent" ? 1 : 0);', self.js)
        self.assertIn("all.sort((a, b) => big(a) - big(b));", self.js)
        # An icon is looked up among the map's own bitmaps by an id mapWaypoints has already checked.
        self.assertIn('const rows = id.startsWith("wp:") ? MAP_WP_ICONS[id.slice(3)] : MAP_ICON[id]', self.js)
        self.assertIn(".mm.is-phone .mm-pinhint {", self.css)
        self.assertIn(".mm.can-pin .mm-coords, .mm.can-pin .mm-stamp { max-width: calc(100% - 128px); }", self.css)

    def test_the_card_is_in_the_pages_style(self):
        pop = re.search(r"\.mm-pop \{(.*?)\}", self.css, re.S).group(1)
        self.assertIn("inset 0 0 0 4px #ff9be0", pop)                        # the layer's own colour frames it
        self.assertIn(".mm-pop > b { font: 8px/1.6 var(--pix);", self.css)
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
        self.assertEqual({row[2] for row in game["list"]}, {"OwnerName", "BlockFan_42", "pixel_pal"})
        self.assertIn('PLAYERS = [{"name": "OwnerName", "op": True}, {"name": "BlockFan_42", "op": False}, {"name": "pixel_pal", "op": False}]', src)
        # A world full of them: every icon, both displays, names put together from the maker, and
        # rows stored before icons existed (8 long), which the server reads as a pin, normal.
        clean, pins = waypoints.clean_game(game)["list"], waypoints.clean_page(page)["pins"]
        seen = clean + pins
        self.assertEqual({w["icon"] for w in seen}, set(waypoints.ICONS))
        self.assertEqual({w["display"] for w in clean}, set(waypoints.DISPLAYS))
        self.assertEqual({w["display"] for w in pins}, set(waypoints.DISPLAYS))
        self.assertEqual({len(row) for row in game["list"]}, {8, 12})
        self.assertEqual({len(row) for row in page["pins"]}, {8, 10})
        for old in [r for r in game["list"] + page["pins"] if len(r) == 8]:
            got = [w for w in seen if w["id"] == old[0]][0]
            self.assertEqual((got["icon"], got["display"]), ("pin", "normal"), old)
        auto = [w for w in clean if w["auto"] == 1]
        self.assertIn(("home", "home"), {(w["name"], w["icon"]) for w in auto})    # !save +home with no name
        self.assertIn(("pin", "pin"), {(w["name"], w["icon"]) for w in auto})      # a bare !save
        homes = [w["by"] for w in clean if w["icon"] == "home"]
        self.assertGreater(max(homes.count(p) for p in homes), 1)                  # one player, two homes
        # What a visitor is sent: the maker's name in an auto name; with names hidden, no name of
        # anyone, no home, and the auto names are their plain part.
        named = waypoints.merged(clean, waypoints.clean_page(page), False, True)
        self.assertEqual(len(named), len(seen))
        self.assertLessEqual({"BlockFan_42's home", "pixel_pal's home", "OwnerName's home", "pixel_pal's pin"}, {w["name"] for w in named})
        hidden = waypoints.merged(clean, waypoints.clean_page(page), False, False)
        self.assertEqual(len(hidden), len(seen) - len(homes))
        self.assertFalse([w for w in hidden if w["icon"] == "home" or (w["via"] == "game" and w["by"] is not None)])
        self.assertNotRegex(json.dumps(hidden), r"(?i)OwnerName|BlockFan_42|pixel_pal")
        # The word is left only where someone typed it as a name (a moderator's pin, a star).
        self.assertEqual([(w["name"], w["icon"]) for w in hidden if "home" in json.dumps(w).lower()], [("way home", "star")])
        self.assertIn("pin", {w["name"] for w in hidden})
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
        # map.js sets two things through .style: where the waypoint card is (WaypointScreen below), and
        # how high the word after a change stands (above the terrain stamp): whole pixels, nothing from the server.
        self.assertEqual(self.js.count(".style"), 3)
        self.assertIn('box.style.bottom = Math.round(area.clientHeight - under.offsetTop + 6) + "px";', self.js)

    def test_tiles_fit_the_content_security_policy(self):
        # img-src is 'self' data: only, so no blob: or object URLs and no <img>: a tile is fetched
        # with the key in a header (never in the address) and drawn on the canvas.
        for banned in ("createObjectURL", "blob:", "new Image", "http:", "https:"):
            self.assertFalse(banned in self.js, banned)
        # The one address set on an element: a script of the page's own, read from the page (the prediction code).
        self.assertEqual(re.findall(r"[^;{]*\.src\b[^;]*;", self.js), [" sc.src = $(id).href;"])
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

    def test_the_seed_is_asked_for_in_one_place_and_kept_nowhere(self):
        # The screen as it is sent has no seed box and no line about one. The code names a seed
        # only where the Predicted group is made (a world whose owner allows spoilers): one
        # request, GET /api/map/seed, whose answer stays in a variable. tests/test_mappred.py.
        # The one thing that names a seed is the door to the Seed map: a plain link to /seed, with nothing after it.
        door = '<p class="mm-door"><a class="btn mm-btn" id="mmSeedMap" href="/seed">Seed map</a><span>Any seed you type. Not this world.</span></p>'
        self.assertEqual(self.screen.count(door), 1)
        self.assertIsNone(re.search(r"(?i)seed|predict|spoiler", self.screen.replace(door, "")))
        self.assertEqual((self.js.count("/api/map/seed"), self.js.count('await call("GET", "/api/map/seed")')), (1, 1))
        before = self.js[:self.js.index("  let predInfo = null")]
        self.assertEqual(sorted(set(re.findall(r"\w*[sS]eed\w*", before))), [])
        # What this device keeps names layers and nothing else: no seed, no world, no version.
        save = re.search(r"  function savePrefs\(\) \{.*", self.js).group(0)
        self.assertEqual(self.js.count("localStorage."), 2)
        self.assertEqual(re.findall(r"(\w+):", save.split("JSON.stringify(")[1]), ["menu", "on", "groups", "known", "prom", "icons", "pred", "predOver"])
        self.assertIn("pred: Array.from(pon), predOver: prefs.predOver", save)
        for banned in ("sessionStorage", "indexedDB", "document.cookie", "location.", "history.", "pushState", "sendBeacon", "postMessage"):
            self.assertNotIn(banned, self.js, banned)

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
        self.three_ways_to_clear()

    def three_ways_to_clear(self):
        # A measurement (a start point alone counts) is taken away by its start point again; the X on the sign and Escape end measuring (tests/test_mapfind.py, MeasureMode).
        self.assertIn('<button type="button" class="mm-mx" id="mmMClear" aria-label="Clear the measurement">X</button></div>', self.screen)
        self.assertIn("function clearMeasure() { target = null; point = null; draw(); }", self.js)
        self.assertIn('$("mmMClear").onclick = () => { setMeasure(false); canvas.focus({ preventScroll: true }); };', self.js)
        self.assertIn('if (origin === "point" && hits(point)) { clearMeasure(); return; }', self.js)
        self.assertIn('if (target && target.id === "pt" && hits(target)) { target = null; draw(); return; }', self.js)
        self.assertIn('if (e.key !== "Escape" || pin || pop || !measuring || (PHONE_MAP.matches && prefs.menu) || (e.target.closest && e.target.closest(".tsel.open"))) return;\n    e.stopPropagation(); setMeasure(false);', self.js)
        # With only the start set the sign is up (it carries the X) and says what the next click does.
        self.assertIn('const start = measuring && origin === "point" && !!point && !target, show = (measuring && !!(o && target)) || start;', self.js)
        self.assertEqual(run("mapMeasureStart(false)"), {"title": "Start set", "route": "Click where to measure to", "other": "Click the start again to take it away"})
        self.assertEqual(run("mapMeasureStart(true)"), {"title": "Start set", "route": "Tap where to measure to", "other": "Tap the start again to take it away"})
        # A click on the point takes it away, unless a marker is nearer the click.
        self.assertEqual(run("[mapHitsPoint(0, null), mapHitsPoint(12, null), mapHitsPoint(12.5, null), mapHitsPoint(5, 9), mapHitsPoint(5, 5), mapHitsPoint(5, 2), mapHitsPoint(5, undefined)]"),
                         [True, True, False, True, False, False, True])
        # The X can be pressed (the sign itself lets clicks through to the map), and is finger-sized on a phone.
        self.assertIn(".mm-mx { position: absolute; top: 6px; right: 6px; width: 20px; height: 20px;", self.css)
        self.assertIn("pointer-events: auto;", self.css[self.css.index(".mm-mx {"):self.css.index(".mm-mx:hover")])
        self.assertIn(".mm-mx::before { content: \"\"; position: absolute; inset: -12px; }", self.css)   # 44 px to a finger
        self.assertIn(".mm-measure, .mm.is-phone .mm-measure { padding-right: 34px; }", self.css)   # the text never runs under the X
        self.assertGreater(self.css.index(".mm-measure, .mm.is-phone .mm-measure { padding-right: 34px; }"),
                           self.css.index(".mm.is-phone .mm-measure { left: 8px; transform: none;"))   # after the phone padding, so it wins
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
        self.assertIn('const off = st && (st.status === "TERMINATED" || st.resting) && sp !== "map";', self.app)
        self.assertIn('if (s === "TERMINATED" || st.resting) return st.budget_locked', self.app)
        self.assertIn("if (st.resting) return false;", self.app)
        self.assertIn('if (st.status === "TERMINATED" || (st.resting && st.budget_locked))', read("title.js"))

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
        # Under it there is no locked group: nothing on the map stands for a setting.
        self.assertNotIn("MAP_LOCKED", self.js)
        # The details and the tiles, as before; the waypoints and their three changes; a pin's height.
        self.assertEqual(self.js.count("/api/"), 8)
        self.assertEqual(sorted(set(re.findall(r'"(/api/[a-z/]+)', self.js))), ["/api/map", "/api/map/height", "/api/map/seed", "/api/map/tile", "/api/map/waypoints",
                         "/api/map/waypoints/add", "/api/map/waypoints/edit", "/api/map/waypoints/remove"])
        self.assertNotIn(".spoil", self.css)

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
