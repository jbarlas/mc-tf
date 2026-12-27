"""The Predicted group of the World map.

For a world whose owner allows spoilers, and only then, GET /api/map says "predicted" (with the
game's version, never the seed) and the page offers a Predicted group: biomes, structures,
strongholds and slime chunks worked out in the browser from the world's seed. The seed has one
way to the page, GET /api/map/seed (tests/test_mapseed.py), and the page asks for it only when a
Predicted layer is ticked or Find nearest is asked for a predicted kind; it is held in memory and
nowhere else. For any other world there is no group, no line about one, no request and no code.
tests/browser/predicted.mjs runs the same in a real browser. Tests never call real GCP."""

import json
import os
import re
import shutil
import subprocess
import unittest

from helpers import ROOT, FakeRequest
from test_mapseed import OTHER, ROLES, SEED, SeedBase, allowed, seed_doc

STATIC = os.path.join(ROOT, "functions", "static")
NODE = shutil.which("node")


def read(*parts):
    with open(os.path.join(STATIC, *parts), encoding="utf-8") as f:
        return f.read()


def code(src):
    """A script without its // comments (they may name what the code must not do)."""
    return "\n".join(line for line in (re.sub(r"\s//\s.*$", "", l) for l in src.splitlines()) if not line.lstrip().startswith("//"))


def run(expr, before=""):
    """Evaluate a JS expression with the map's pure files loaded (and the engine's tables); returns it as JSON."""
    src = ("const SeedEngine = require(%s);\n" % json.dumps(os.path.join(STATIC, "seedmap", "engine.js"))
           + read("maptools.js") + "".join(read(n).replace('"use strict";', "") for n in ("mapview.js", "mappred.js"))
           + "\n" + before + "\nPromise.resolve(" + expr + ").then((v) => process.stdout.write(JSON.stringify(v === undefined ? null : v)));")
    out = subprocess.run([NODE, "-e", src], capture_output=True, text=True, timeout=30)
    if out.returncode:
        raise AssertionError(out.stderr[-2000:])
    return json.loads(out.stdout)


class TheAnswer(SeedBase):
    """GET /api/map: "predicted" only when GET /api/map/seed would answer."""

    def load(self, **more):
        super().load(**more)
        self.main._seed_there.clear()

    def said(self, role="friend"):
        code, out = self.call("GET", "/api/map", role=role)
        self.assertEqual(code, 200, role)
        return out.get("predicted", "absent")

    def test_off_says_nothing_to_anyone_and_reads_nothing(self):
        for role in ROLES:
            self.assertEqual(self.said(role), "absent", role)
        self.assertNotIn("maptiles/castle/seed.json", self.reads)      # the setting is looked at first
        self.assertEqual(self.main._seed_there, {})

    def test_on_says_the_same_to_everyone_and_never_the_seed(self):
        self.save(allowed("castle"))
        for role in ROLES:
            self.assertEqual(self.said(role), {"version": "26.4.1"}, role)
            body, code, _ = self.raw(path="/api/map", role=role)
            self.assertNotIn(SEED, body)
            self.assertNotIn("seed", body.lower())
        self.assertEqual(self.reads.count("maptiles/castle/seed.json"), 1)      # looked at once, for all of them
        self.assertEqual(list(self.main._seed_there), ["castle"])
        self.assertEqual(self.main._seed_there["castle"][1], "26.4.1")
        self.assertNotIn(SEED, repr(self.main._seed_there))                     # what is kept is the version, never the seed

    def test_it_is_looked_at_again_after_half_a_minute(self):
        self.save(allowed("castle"))
        self.said()
        self.said()
        self.assertEqual(self.reads.count("maptiles/castle/seed.json"), 1)
        at, version = self.main._seed_there["castle"]
        self.main._seed_there["castle"] = (at - self.main.MAP_CACHE_SECONDS - 1, version)
        self.exports["maptiles/castle/seed.json"] = seed_doc(version="1.21.4")
        self.assertEqual(self.said(), {"version": "1.21.4"})
        self.assertEqual(self.reads.count("maptiles/castle/seed.json"), 2)

    def test_on_but_no_seed_yet_says_nothing(self):
        self.save(allowed("castle"))
        del self.exports["maptiles/castle/seed.json"]
        for role in ROLES:
            self.assertEqual(self.said(role), "absent", role)
        self.assertEqual(self.call("GET", "/api/map/seed", role="friend")[0], 404)     # the two agree

    def test_it_agrees_with_the_seed_endpoint(self):
        cases = {"good": seed_doc(), "another world's": seed_doc("world", OTHER), "not a number": seed_doc(seed="glacier"),
                 "too large": seed_doc(seed=str(2**63)), "not json": b"{", "a list": b"[]", "no version": seed_doc(version=""),
                 "odd version": seed_doc(version="<b>"), "wrong v": json.dumps({"v": 2, "world": "castle", "seed": SEED, "version": "26.4.1"}).encode()}
        self.save(allowed("castle"))
        for name, doc in cases.items():
            self.main._seed_there.clear()
            self.exports["maptiles/castle/seed.json"] = doc
            code, out = self.call("GET", "/api/map/seed", role="friend")
            said = self.said()
            if name in ("no version", "odd version"):
                # A seed with no readable version is still given out, but nothing is predicted from it:
                # the page would not know which game's rules to use.
                self.assertEqual((code, out.get("version"), said), (200, "", "absent"), name)
            else:
                self.assertEqual(said != "absent", code == 200, name)
        self.assertEqual(self.events, [])                                   # none of them is an error

    def test_another_worlds_setting_or_seed_counts_for_nothing(self):
        self.save(allowed("world"))                                         # the other world allows it, this one does not
        self.assertEqual(self.said(), "absent")
        self.assertEqual([n for n in self.reads if n.endswith("seed.json")], [])
        self.assertNotIn("maptiles/castle/seed.json", self.exports)         # (off: a seed file left there is deleted when the map is looked at)
        self.save(allowed("world", "castle"))
        self.assertEqual(self.said(), "absent")                             # not the other world's instead
        self.assertNotIn("maptiles/world/seed.json", self.reads)

    def test_switched_off_it_is_gone_at_once(self):
        self.save(allowed("castle"))
        self.assertEqual(self.said("owner"), {"version": "26.4.1"})
        code, _ = self.call("POST", "/api/world/spoilers", {"name": "castle", "on": False})
        self.assertEqual(code, 200)
        self.assertNotIn("castle", self.main._seed_there)                   # nothing is remembered of the file that was deleted
        for role in ROLES:
            self.assertEqual(self.said(role), "absent", role)
        # Switched back on: nothing until the VM has uploaded the seed again.
        self.call("POST", "/api/world/spoilers", {"name": "castle", "on": True})
        self.assertEqual(self.said(), "absent")
        self.main._seed_there.clear()
        self.exports["maptiles/castle/seed.json"] = seed_doc()
        self.assertEqual(self.said(), {"version": "26.4.1"})

    def test_a_bucket_that_cannot_be_read_costs_only_the_group(self):
        self.save(allowed("castle"))
        good = self.main._gcs_bytes

        def broken(name, limit):
            if name.endswith("seed.json"):
                raise self.main.ComputeError("GET map object: HTTP 503")
            return good(name, limit)
        self.main._gcs_bytes = broken
        self.assertEqual(self.said(), "absent")
        self.assertEqual(self.events, [("error", "map: the seed file of the world castle could not be read: ComputeError")])
        self.assertNotIn("castle", self.main._seed_there)                   # asked again next time

    def test_the_content_policy_is_as_it_was(self):
        # The engine is WebAssembly, compiled in a worker that goes by the policy its own script
        # arrived with (tests/browser/predicted.mjs starts it from this page in a real browser).
        # The page's own policy is not loosened for it.
        _, code, headers = self.main.page(FakeRequest("GET", "/"))
        self.assertEqual(code, 200)
        self.assertNotIn("wasm", headers["Content-Security-Policy"])
        self.assertNotIn("unsafe", headers["Content-Security-Policy"])
        self.assertIn("script-src 'self';", headers["Content-Security-Policy"])
        self.assertEqual(self.main.page(FakeRequest("GET", "/static/seedmap/worker.js"))[2]["Content-Security-Policy"], self.main.CSP_WASM)
        self.assertEqual(self.main.page(FakeRequest("GET", "/static/mappred.js"))[2]["Content-Security-Policy"], self.main.CSP)


class ThePage(unittest.TestCase):
    def setUp(self):
        self.html = read("index.html")
        self.map, self.tools, self.pred = code(read("map.js")), code(read("maptools.js")), code(read("mappred.js"))

    def test_the_prediction_code_is_not_loaded_with_the_page(self):
        scripts = re.findall(r'<script src="([^"]+)"', self.html)
        for name in ("mappred.js", "seedmap/engine.js", "seedmap/client.js", "seedmap/worker.js"):
            self.assertNotIn("/static/" + name, scripts, name)
        # Their addresses are on the page (so each carries its version); a link with a rel of our own is not fetched.
        links = dict(re.findall(r'<link rel="mc-predicted" id="(\w+)" href="([^"]+)">', self.html))
        self.assertEqual(links, {"mmPredScript": "/static/mappred.js", "mmPredEngine": "/static/seedmap/engine.js", "mmPredClient": "/static/seedmap/client.js",
                                 "mmPredWorker": "/static/seedmap/worker.js", "mmPredWasm": "/static/seedmap/cubiomes.wasm"})
        self.assertNotRegex(self.html, r'rel="(?:preload|prefetch|modulepreload)"[^>]*(?:mappred|seedmap)')
        # Loaded by the map only when the server says this world has predictions to offer.
        take = self.map[self.map.index("  function predTake(info) {"):self.map.index("  async function predAskSeed()")]
        self.assertLess(take.index("if (!predInfo) { predDrop(); predVer = null; return; }"), take.index("predLoad();"))
        self.assertEqual(self.map.count("predLoad()"), 2)                       # its definition, and that one call
        self.assertEqual(self.map.count("predTake("), 3)                        # its definition, the map's answer, the scripts arriving
        self.assertIn("      predTake(a.predicted);", self.map)

    def test_no_group_without_the_servers_word(self):
        # The group is made of predLayers(), which is empty unless the server said so for this world.
        self.assertIn("const predOn = () => !!(P && map && predInfo && Date.now() - predNo > 60000);", self.map)
        self.assertIn("function predLayers() { return predOn() ? P.layers() : []; }", self.map)
        self.assertIn("function predKinds() { return predOn() ? mapPredFindKinds(SeedEngine.KINDS, dim, predCode) : []; }", self.map)
        self.assertIn("groups: pl.length ? MAP_GROUPS_PRED : MAP_GROUPS,", self.map)
        self.assertIn("return predLive() ? real.concat(predMarks()) : real;", self.map)
        # Another world: everything predicted goes before anything of the new one is shown.
        self.assertIn('world = a.world; toldText = ""; went = null; predInfo = null; predDrop(); }', self.map)
        drop = self.map[self.map.index("  function predDrop() {"):self.map.index("  function predTake(info) {")]
        for gone in ("if (conn) conn.close();", "conn = null; P = null; predSeed = null;", 'predShown = "";', "if (target && target.pred) target = null;"):
            self.assertIn(gone, drop)
        # Nothing on the map stands for the group when it is not there: no lock, no greyed row, no line.
        for banned in ("disabled = true; row", "mm-locked", "aria-disabled"):
            self.assertNotIn(banned, self.map)

    def test_the_seed_is_asked_for_only_on_a_tick_a_search_or_its_own_button(self):
        self.assertEqual(self.map.count("/api/map/seed"), 1)
        self.assertEqual(self.map.count("predAskSeed()"), 3)                    # its definition, the engine's start, "Show this world's seed"
        start = self.map[self.map.index("  function predStart() {"):self.map.index("  function predWant() {")]
        self.assertIn("const text = await predAskSeed();", start)
        self.assertLess(start.index("await predAskSeed()"), start.index("SeedMap.connect("))     # no engine before the server has agreed
        self.assertEqual(self.map.count("SeedMap.connect("), 1)
        # predStart: a ticked layer of this dimension (predWant), a predicted search, and the map
        # opened again by someone who already has the engine running.
        self.assertEqual(self.map.count("predStart()"), 4)
        self.assertIn('if (predState === "" && P.layers().some((l) => pon.has(l.id))) predStart();', self.map)
        self.assertIn('const ready = predState === "ready" || await predStart();', self.map)
        self.assertIn('if (predState === "ready") predStart();', self.map)
        # Refused (spoilers were switched off meanwhile): everything predicted goes.
        ask = self.map[self.map.index("  async function predAskSeed() {"):self.map.index("  function predStart() {")]
        self.assertIn("if (e.status !== 404 && e.status !== 403) throw e;", ask)
        self.assertIn("predNo = Date.now(); predDrop(); paintMenu(); draw();", ask)
        self.assertIn("return forWorld === world && text ? text : null;", ask)   # an answer for a world since left is dropped

    def test_the_seed_stays_in_memory(self):
        for name, src in (("map.js", self.map), ("maptools.js", self.tools), ("mappred.js", self.pred)):
            for banned in ("sessionStorage", "indexedDB", "document.cookie", "location.", "history.", "pushState", "sendBeacon", "XMLHttpRequest", "WebSocket",
                           "innerHTML", "outerHTML", "insertAdjacentHTML", "document.write", "eval(", "new Function", "console."):
                self.assertNotIn(banned, src, (name, banned))
        for name, src in (("maptools.js", self.tools), ("mappred.js", self.pred)):
            for banned in ("localStorage", "fetch(", "/api/", "X-Key", "call("):
                self.assertNotIn(banned, src, (name, banned))
        # map.js: the only things written to the device are the map's choices, which name layers.
        self.assertEqual(self.map.count("localStorage."), 2)
        self.assertEqual(self.map.count("localStorage.setItem("), 1)
        self.assertIn("pred: Array.from(pon), predOver: prefs.predOver }));", self.map)
        # The seed goes three places: the variable, the engine (a message to a worker of this page), and the line asked for.
        self.assertEqual(sorted(set(re.findall(r"\bpredSeed\b[^;]*", self.map))),
                         sorted({"predSeed = null, predState = \"\", predNo = 0", "predSeed = null", "predSeed || predState !== \"ready\") { predSeed = text",
                                 "predSeed || await predAskSeed()"}))
        self.assertIn('line.append(el("strong", "", predShown));', self.map)     # as text
        self.assertNotIn("predSeed", self.map[self.map.index("  function predMenuSig(pl) {"):self.map.index("  function predRow(")])
        # No seed box in this mode, and no version picker: the version is the server's.
        screen = re.search(r'<section class="screen map-screen" id="mapScreen".*?</section>', self.html, re.S).group(0)
        # (the one door to the Seed map is a plain link that carries nothing: tests/test_seedmap.py)
        door = '<p class="mm-door"><a class="btn mm-btn" id="mmSeedMap" href="/seed">Seed map</a><span>Any seed you type. Not this world.</span></p>'
        self.assertEqual(screen.count(door), 1)
        self.assertNotRegex(screen.replace(door, ""), r"(?i)seed|version|predict|<input[^>]*id=\"(?!mmGoX|mmGoZ)")
        self.assertNotRegex(self.map, r'el\("input"[^)]*\)[^;]*;[^;]*[sS]eed')
        self.assertIn("const ver = mapPredVersion(predInfo.version, SeedEngine.VERSIONS);", self.map)

    def test_real_and_predicted_are_told_apart(self):
        # A predicted marker is drawn with the dashed, open frame and never the solid one.
        mark = self.map[self.map.index("    if (m.pred) {                          "):self.map.index("    const l = MAP_LAYERS.find((q) => q.id === m.layer);\n    if (l.dot) {")]
        self.assertIn("mapIconDashed(g, MAP_PRED_ICON[m.pl], x, z, predPx(), m.col);", mark)
        self.assertNotIn("mapIconSolid", mark)
        self.assertIn("return;", mark)
        self.assertIn("mapIconDashed(c.getContext(\"2d\"), MAP_PRED_ICON[l.id], 11, 11, 2, l.col)", self.map)     # in the menu too
        self.assertIn('name: m.name + MAP_PRED_TAG, id: "P:" + m.id, pred: true', self.map)
        # Biomes: hatched and dimmed; cut to the shape of the explored land unless this device asked otherwise.
        paint = self.map[self.map.index("  function paintPred(mask, strength) {"):self.map.index("  function predIcon(l)")]
        self.assertLess(paint.index("P.drawBiomes(pg);"), paint.index('pg.globalCompositeOperation = "source-atop"; pg.fillStyle = hatch;'))
        self.assertIn('if (mask) { pg.globalCompositeOperation = "destination-out"; pg.setTransform(1, 0, 0, 1, 0, 0); pg.drawImage(mask, 0, 0); }', paint)
        self.assertIn("if (pb && !prefs.predOver) paintPred(land, 0.85);", self.map)
        self.assertIn("if (pb && prefs.predOver) paintPred(null, 0.5);", self.map)
        body = self.map[self.map.index("  function paint() {"):self.map.index("  function paintGrid()")]
        self.assertLess(body.index("paintPred(land, 0.85)"), body.index("g.drawImage(land, 0, 0)"))          # under the land
        self.assertLess(body.index("g.drawImage(land, 0, 0)"), body.index("paintPred(null, 0.5)"))           # or over it, at half strength
        # The stamp and the waypoints are drawn as they were.
        self.assertIn('const stamp = d ? mapStamp(d.at, Date.now() / 1000, on.has("players") && players().length > 0) : "";', body)

    @unittest.skipUnless(NODE, "node is not installed")
    def test_the_words(self):
        self.assertEqual(run("[MAP_PRED_TAG, MAP_PRED_NOTE, MAP_PRED_FOUND]"),
                         [" (predicted)", "Nobody has been to these. Dashed frames, not confirmed.", " Predicted, not confirmed."])
        self.assertEqual(run("MAP_GROUPS_PRED"), [["real", "Explored"], ["pred", "Predicted"], ["tool", "Tools"]])
        self.assertEqual(run("MAP_GROUPS"), [["real", "Explored"], ["tool", "Tools"]])
        found = run("mapFoundText({ name: 'Village' + MAP_PRED_TAG, x: 120, z: -40 }, { x: 0, z: 0, name: 'World spawn' }, 126.5) + MAP_PRED_FOUND")
        self.assertEqual(found, "Village (predicted): 127 blocks E of World spawn, at X 120, Z -40. Predicted, not confirmed.")
        self.assertEqual(run("[mapPredRules('1.21.4', '1.21.4'), mapPredRules('26.4.1', '1.21.4')]"),
                         ["", "Worked out by the rules of 1.21.4, the nearest this page has to 26.4.1."])
        self.assertIn('show = el("button", "btn mm-btn", "Show this world\'s seed")', self.map)
        self.assertIn('el("span", "mm-rl", "Also over explored land")', self.map)

    @unittest.skipUnless(NODE, "node is not installed")
    def test_find_nearest_lists_predicted_kinds_marked(self):
        over = run("mapPredFindKinds(SeedEngine.KINDS, 'over', 121)")
        self.assertTrue(all(k["label"].endswith(" (predicted)") and k["id"] == "pk:" + k["kind"] for k in over))
        self.assertEqual(over[0], {"id": "pk:village", "kind": "village", "label": "Village (predicted)"})
        self.assertEqual(over[-1], {"id": "pk:stronghold", "kind": "stronghold", "label": "Stronghold (predicted)"})
        self.assertEqual([k["kind"] for k in run("mapPredFindKinds(SeedEngine.KINDS, 'nether', 121)")], ["ruined_portal_nether", "fortress", "bastion"])
        self.assertEqual([k["kind"] for k in run("mapPredFindKinds(SeedEngine.KINDS, 'end', 121)")], ["end_city", "end_gateway", "end_ship"])
        old = [k["kind"] for k in run("mapPredFindKinds(SeedEngine.KINDS, 'over', 118)")]
        for later in ("ancient_city", "trail_ruins", "trial_chambers"):
            self.assertIn(later, [k["kind"] for k in over])
            self.assertNotIn(later, old)
        # A real kind and a predicted one can never be mistaken for each other.
        real = run("mapFindKinds(MAP_LAYERS)")
        self.assertFalse({k["id"] for k in real} & {k["id"] for k in over})
        self.assertFalse(any("predicted" in k["label"] for k in real))
        self.assertIn('if (map && kind.startsWith("pk:")) { predFind(kind.slice(3)); return; }', self.map)

    @unittest.skipUnless(NODE, "node is not installed")
    def test_the_version_is_the_servers(self):
        v = lambda name: run("mapPredVersion(%s, SeedEngine.VERSIONS)" % json.dumps(name))
        self.assertEqual([v(n) for n in ("1.21.4", "1.21.11", "1.21", "1.20.6", "1.20.1", "1.19", "1.18.2")],
                         ["1.21.4", "1.21.4", "1.21.4", "1.20.1", "1.20.1", "1.19.4", "1.18.2"])
        # Newer than anything the engine has (the live server is 26.4.1): the newest rules it has, and the menu says so.
        self.assertEqual([v(n) for n in ("26.4.1", "26.1", "1.22", "2.0", "26.4.1-rc1")], ["1.21.4"] * 5)
        # Older than anything it has, or not a version: no prediction, so no group.
        for name in ("1.17.1", "1.12.2", "1.7.10", "0.9", "", None, "latest", "x1.21", "1", "1.x", "<b>", 7, "1.2100"):
            self.assertIsNone(v(name), name)

    @unittest.skipUnless(NODE, "node is not installed")
    def test_a_seed_from_the_server_is_read_as_untrusted(self):
        ok = lambda text: run("mapPredSeed(%s)" % json.dumps(text))
        for good in ("0", "-1", "-4172144997902289642", "9223372036854775807", "-9223372036854775808"):
            self.assertEqual(ok(good), good)
        for bad in ("9223372036854775808", "-9223372036854775809", "", " 1", "1 ", "+1", "1.0", "1e3", "0x10", "glacier", "1" * 20, 5, None, ["1"], {"seed": "1"}, True):
            self.assertIsNone(ok(bad), bad)

    @unittest.skipUnless(NODE, "node is not installed")
    def test_ticks_are_remembered_as_layer_names_and_nothing_else(self):
        prefs = lambda doc: run("mapPrefs(%s, false)" % json.dumps(json.dumps(doc)))
        fresh = run("mapPrefs(null, false)")
        self.assertEqual((fresh["pred"], fresh["predOver"], fresh["groups"]["pred"]), ([], False, True))       # nothing ticked at first
        p = prefs({"pred": ["biomes", "village", "biomes", "<b>", 7, None, "__proto__", "x" * 17, "Slime", ["city"], "slime"], "predOver": True, "groups": {"pred": False}})
        self.assertEqual((p["pred"], p["predOver"], p["groups"]["pred"]), (["biomes", "village", "slime"], True, False))
        for over in ("true", 1, [True], {"a": 1}, None):
            self.assertFalse(prefs({"predOver": over})["predOver"], over)
        self.assertEqual(len(prefs({"pred": ["a" * (1 + i % 16) + "bcdefghijklmnop"[: i // 16] for i in range(200)]})["pred"]), 40)
        for junk in ("x", 5, {"a": 1}, None):
            self.assertEqual(prefs({"pred": junk})["pred"], [], junk)
        # The real layers' ticks are untouched by any of it.
        self.assertEqual(prefs({"pred": ["biomes"]})["on"], fresh["on"])

    @unittest.skipUnless(NODE, "node is not installed")
    def test_what_is_worked_out_is_kept_per_world_and_dropped_with_it(self):
        fake = r"""
        const asked = [], view = { dim: "over", cx: 0, cz: 0, s: 1, W: 800, H: 600 }, ticked = new Set(["village", "stronghold", "spawn"]);
        let cancels = 0, changed = 0;
        const client = { cancel() { cancels++; }, waiting: () => 0,
          biomeTable: () => Promise.resolve([{ id: 1, name: "Plains", color: [1, 2, 3], surface: true, dim: "over" }]),
          structures(a) { asked.push(["structures", String(a.seed), a.version, a.kinds.join()]); return Promise.resolve({ village: Int32Array.from(a.x0 <= 10 && 10 <= a.x1 && a.z0 <= 20 && 20 <= a.z1 ? [10, 20] : []) }); },
          strongholds(a) { asked.push(["strongholds", String(a.seed), a.version, a.count]); return Promise.resolve(Int32Array.from([100, -100])); },
          spawn(a) { asked.push(["spawn"]); return Promise.resolve(Int32Array.from([1, 2])); } };
        const P = mapPredicted({ engine: SeedEngine, v: view, on: (id) => ticked.has(id), without: ["spawn"], changed() { changed++; }, failed() { throw new Error("failed"); } });
        const tick = () => new Promise((r) => setTimeout(r, 5));
        """
        out = run("""(async () => {
          const out = {};
          P.setWorld(null, "1.21.4");
          out.layers = P.layers().map((l) => l.id);
          out.noEngine = await P.ask("spawn", {}, 0).then(() => "answered", (e) => e.cancelled === true);
          out.planNoEngine = P.plan();
          P.connect(client);
          out.noSeed = await P.ask("spawn", {}, 0).then(() => "answered", (e) => e.cancelled === true);
          out.planNoSeed = P.plan();
          P.setWorld(123n, "1.21.4"); P.loadTable(); await tick();
          out.plan = P.plan(); await tick();
          out.asked = asked.slice();
          out.marks = P.markers();
          const before = P.token();
          P.setWorld(456n, "1.21.4");
          out.after = [P.token() > before, P.markers().length];
          view.dim = "nether"; out.nether = P.layers().map((l) => l.id);
          view.dim = "end"; out.end = P.layers().map((l) => l.id);
          return out;
        })()""", fake)
        # The World map leaves the predicted spawn out (the real one is on the map already); everything else /seed has is there.
        self.assertEqual(out["layers"], ["biomes", "village", "stronghold", "temple", "monument", "mansion", "rportal", "outpost", "trail", "well", "slime",
                                         "shipwreck", "oceanruin", "treasure", "city", "trial", "mineshaft", "geode"])
        self.assertEqual(out["nether"], ["biomes", "rportal", "fortress", "bastion"])
        self.assertEqual(out["end"], ["biomes", "endcity", "ship", "gateway"])
        # Without an engine, or without a seed, nothing is asked and nothing is planned.
        self.assertEqual((out["noEngine"], out["planNoEngine"], out["noSeed"], out["planNoSeed"]), (True, False, True, False))
        self.assertTrue(out["plan"])
        self.assertIn(["strongholds", "123", "1.21.4", 3], out["asked"])
        self.assertTrue(all(a[1:3] == ["123", "1.21.4"] for a in out["asked"]))
        self.assertNotIn(["spawn"], out["asked"])                              # not offered here, so never asked for
        self.assertEqual(out["marks"], [{"layer": "village", "x": 10, "z": 20, "name": "Village", "id": "village10_20"},
                                        {"layer": "stronghold", "x": 100, "z": -100, "name": "Stronghold", "id": "sh100_-100"}])
        self.assertEqual(out["after"], [True, 0])                              # another seed: nothing of the old one is left

    def test_the_seed_viewer_and_the_world_map_share_one_copy(self):
        seed = code(read("seed.js"))
        for name in ("MAP_PRED_LAYERS", "MAP_PRED_ICON", "mapPredicted("):
            self.assertIn(name, seed, name)
            self.assertIn(name, self.map, name)
        for mine in ("const MAP_PRED_LAYERS = [", "const MAP_PRED_ICON = {", "function mapPredicted(o) {", "function mapPredVersion(name, versions) {"):
            self.assertEqual((self.pred.count(mine), (self.map + seed + self.tools).count(mine)), (1, 0), mine)
        # Neither screen kept its own cache of what the engine said, or its own table of layers.
        for gone in ("wantTile", "wantArea", "wantSlime", "wantStrongholds", "createImageData", "E.MAX_COORD", 'label: "Villages"'):
            self.assertNotIn(gone, seed, gone)
            self.assertNotIn(gone, self.map, gone)
        # The seed viewer hands in the seed typed into it; nothing of the World map's reaches it.
        self.assertIn("P.setWorld(S.seed, S.version);", seed)
        for banned in ("/api/", "predAskSeed", "X-Key", "localStorage"):
            self.assertNotIn(banned, seed + self.pred, banned)
        self.assertIn("without: [\"spawn\"]", self.map)
        self.assertNotIn("without", seed)                                       # the seed viewer offers every layer, as before


if __name__ == "__main__":
    unittest.main()
