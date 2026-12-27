"""What the world map and the seed viewer share (functions/static/mapview.js): the Layers panel,
the markers' icons and hit test, Go to, Find nearest and the distance sign's numbers.

The shared code is run with node, by itself: the seed viewer loads mapview.js and not maptools.js,
so nothing here may lean on the world map's file. Where a function replaced code that each screen
had of its own, the old code is kept here, word for word, and the two are compared: the refactor
changed where the code lives, not what it draws or says. Everything is invented data."""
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
    """A script without its // comments."""
    return "\n".join(line for line in (re.sub(r"\s//\s.*$", "", l) for l in src.splitlines()) if not line.lstrip().startswith("//"))


# A canvas that writes down what is drawn on it, and just enough of a page to build a menu in.
FAKES = r"""
function fakeCtx() {
  const calls = [], c = { calls, fillRect: (...a) => calls.push([c.fillStyle, ...a]) };
  return c;
}
function fakeEl(tag) {
  const e = { tag, className: "", textContent: "", type: "", dataset: {}, attrs: {}, children: [],
    setAttribute(k, v) { e.attrs[k] = v; },
    append(...kids) { kids.forEach((k) => e.children.push(k)); },
    get firstChild() { return e.children[0] || null; } };
  return e;
}
// textContent = "" empties an element, as in a browser.
function fakeBox() {
  const e = fakeEl("div"); let text = "";
  Object.defineProperty(e, "textContent", { get: () => text, set: (t) => { text = t; if (t === "") e.children.length = 0; } });
  return e;
}
const document = { createElement: fakeEl };
function tree(e) {
  const o = { tag: e.tag }; if (e.className) o.cls = e.className; if (e.type) o.type = e.type;
  if (Object.keys(e.dataset).length) o.data = e.dataset; if (Object.keys(e.attrs).length) o.attrs = e.attrs;
  if (e.children.length) o.kids = e.children.map(tree); else if (e.textContent) o.text = e.textContent;
  return o;
}
"""


def run(body, timeout=30):
    """Run `body` (it calls out(value) once) with mapview.js and the fakes loaded; returns the value."""
    src = read("mapview.js") + FAKES + "\nconst out = (v) => process.stdout.write(JSON.stringify(v));\n" + body
    got = subprocess.run([NODE, "-e", src], capture_output=True, text=True, timeout=timeout)
    if got.returncode:
        raise AssertionError(got.stderr)
    return json.loads(got.stdout)


@unittest.skipUnless(NODE, "node is not installed")
class Icons(unittest.TestCase):
    ROWS = ["...#...", "..###..", ".#####.", "#######", ".#...#.", ".#.#.#.", ".#.#.#."]

    def test_a_solid_icon_is_drawn_as_the_world_map_drew_it(self):
        # The world map's drawIcon as it was before it was shared (the dark edge of a thin frame
        # is still map.js's own, so it is left out on both sides).
        old = """function old(c, rows, col, px, x, y, thin) {
          const size = 7 * px + 2 * px, t = thin || px;
          c.fillStyle = "#000"; c.fillRect(x, y, size, size);
          c.fillStyle = col; c.fillRect(x, y, size, t); c.fillRect(x, y + size - t, size, t); c.fillRect(x, y, t, size); c.fillRect(x + size - t, y, t, size);
          rows.forEach((row, j) => { for (let i = 0; i < 7; i++) if (row[i] === "#") c.fillRect(x + (i + 1) * px, y + (j + 1) * px, px, px); });
        }"""
        same = run(old + """
          const rows = %s, cases = [[1, 1, 1, 0], [2, 40, -7, 0], [2, 2, 2, 1], [3, 100, 60, 1]];
          out(cases.map(([px, x, y, thin]) => {
            const a = fakeCtx(), b = fakeCtx();
            old(a, rows, "#ff9be0", px, x, y, thin); mapIconSolid(b, rows, "#ff9be0", px, x, y, thin || px);
            return [a.calls.length, JSON.stringify(a.calls) === JSON.stringify(b.calls)];
          }));""" % json.dumps(self.ROWS))
        self.assertEqual([s for _, s in same], [True] * 4)
        self.assertEqual({n for n, _ in same}, {5 + sum(r.count("#") for r in self.ROWS)})   # the box, four sides, and one square a filled cell

    def test_a_dashed_icon_is_drawn_as_the_seed_viewer_drew_it(self):
        old = """function old(ctx, bm, x, y, px, col) {
          const s = px * 7, pad = px * 2, x0 = Math.round(x - s / 2), y0 = Math.round(y - s / 2), L = s + pad * 2;
          ctx.fillStyle = "rgba(10,10,14,.62)"; ctx.fillRect(x0 - pad, y0 - pad, L, L);
          ctx.fillStyle = col;
          for (let i = 0; i < L; i += px * 2) {
            ctx.fillRect(x0 - pad + i, y0 - pad, px, px); ctx.fillRect(x0 - pad + i, y0 + s + pad - px, px, px);
            ctx.fillRect(x0 - pad, y0 - pad + i, px, px); ctx.fillRect(x0 + s + pad - px, y0 - pad + i, px, px);
          }
          if (bm) for (let r = 0; r < 7; r++) for (let c = 0; c < 7; c++) if (bm[r][c] === "#") ctx.fillRect(x0 + c * px, y0 + r * px, px, px);
        }"""
        same = run(old + """
          const rows = %s, cases = [[rows, 11, 11, 2], [rows, 300.4, 199.5, 1], [rows, -3.2, 7.9, 2], [undefined, 50, 50, 1]];
          out(cases.map(([bm, x, y, px]) => {
            const a = fakeCtx(), b = fakeCtx();
            old(a, bm, x, y, px, "#f2c14e"); mapIconDashed(b, bm, x, y, px, "#f2c14e");
            return a.calls.length > 20 && JSON.stringify(a.calls) === JSON.stringify(b.calls);
          }));""" % json.dumps(self.ROWS))
        self.assertEqual(same, [True] * 4)       # also a layer with no picture: just the frame, no error

    def test_the_two_frames_differ_so_real_and_predicted_are_told_apart(self):
        frames = run("""const s = fakeCtx(), d = fakeCtx();
          mapIconSolid(s, [], "#fff", 2, 0, 0, 2); mapIconDashed(d, [], 9, 9, 2, "#fff");
          out([s.calls, d.calls.filter((q) => q[0] === "#fff").length]);""")
        self.assertEqual(frames[0], [["#000", 0, 0, 18, 18], ["#fff", 0, 0, 18, 2], ["#fff", 0, 16, 18, 2], ["#fff", 0, 0, 2, 18], ["#fff", 16, 0, 2, 18]])   # four whole sides
        self.assertEqual(frames[1], 4 * 6)       # dashes: 22 pixels a side, one 2-pixel square every 4

    def test_the_cross(self):
        got = run("const a = fakeCtx(), b = fakeCtx(); mapCross(a, 100, 50, 8); mapCross(b, 10.5, 20, 7); out([a.calls, b.calls]);")
        # the middle of the map under the keyboard, as both screens drew it
        self.assertEqual(got[0], [["#000", 92, 48, 16, 4], ["#000", 98, 42, 4, 16], ["#ffffa0", 93, 49, 14, 2], ["#ffffa0", 99, 43, 2, 14]])
        # a picked point on the seed viewer (it is not rounded there)
        self.assertEqual(got[1], [["#000", 3.5, 18, 14, 4], ["#000", 8.5, 13, 4, 14], ["#ffffa0", 4.5, 19, 12, 2], ["#ffffa0", 9.5, 14, 2, 12]])


@unittest.skipUnless(NODE, "node is not installed")
class HitTest(unittest.TestCase):
    MARKS = [{"id": "a", "x": 0, "z": 0}, {"id": "b", "x": 10, "z": 0}, {"id": "c", "x": 10, "z": 0}, {"id": "far", "x": 500, "z": 500}, {"id": "edge", "x": 116, "z": 100}]

    def hit(self, px, py, strict=False, marks=None):
        return run("const h = mapMarkHit(%s, (m) => [m.x, m.z], %s, %s, 16, %s); out(h && [h.m.id, h.d]);" % (json.dumps(self.MARKS if marks is None else marks), px, py, json.dumps(strict)))

    def test_the_nearest_marker_within_reach(self):
        self.assertEqual(self.hit(1, 0), ["a", 1])
        self.assertEqual(self.hit(6, 0), ["b", 4])          # of two in one place, the first in the list
        self.assertEqual(self.hit(5, 0), ["a", 5])          # and of two as near, the first
        self.assertIsNone(self.hit(40, 40))
        self.assertIsNone(self.hit(3, 3, marks=[]))
        self.assertIsNone(self.hit("NaN", 0))

    def test_the_edge_of_the_reach_is_each_screens_own(self):
        # Exactly 16 pixels away: a hit on the world map, a miss on the seed viewer, as before.
        self.assertEqual(self.hit(100, 100), ["edge", 16])
        self.assertIsNone(self.hit(100, 100, strict=True))
        self.assertEqual(self.hit(101, 100, strict=True), ["edge", 15])

    def test_it_agrees_with_what_each_screen_did(self):
        old = """
          const world = (ms, px, pz) => ms.map((m) => ({ m, d: Math.hypot(m.x - px, m.z - pz) })).filter((c) => c.d <= 16).sort((a, b) => a.d - b.d)[0];
          const seed = (ms, px, py) => { let best = null, bd = 16; ms.forEach((m) => { const dd = Math.hypot(m.x - px, m.z - py); if (dd < bd) { bd = dd; best = m; } }); return best; };
          let r = 7; const rnd = () => (r = (r * 1103515245 + 12345) % 2147483648) / 2147483648;
          const ms = []; for (let i = 0; i < 60; i++) ms.push({ id: i, x: Math.round(rnd() * 200), z: Math.round(rnd() * 200) });
          let bad = 0, hits = 0;
          for (let i = 0; i < 4000; i++) {
            const px = Math.round(rnd() * 200), pz = Math.round(rnd() * 200), at = (m) => [m.x, m.z];
            const w = world(ms, px, pz), a = mapMarkHit(ms, at, px, pz, 16), s = seed(ms, px, pz), b = mapMarkHit(ms, at, px, pz, 16, true);
            if ((w ? w.m.id : null) !== (a ? a.m.id : null) || (w && w.d !== a.d) || (s ? s.id : null) !== (b ? b.m.id : null)) bad++;
            if (a) hits++;
          }
          out([bad, hits > 500, hits < 4000]);"""
        self.assertEqual(run(old), [0, True, True])


@unittest.skipUnless(NODE, "node is not installed")
class Tools(unittest.TestCase):
    def test_go_to_takes_whole_numbers_and_keeps_them_on_the_map(self):
        cases = [["12", "-7"], [" +40 ", "0"], ["29999999", "-99999999"], ["1.5", "2"], ["", "3"], ["1e3", "2"], ["123456789", "0"], ["0x10", "1"], ["١٢", "3"], ["4", "5 6"], ["-", "1"]]
        got = run("out(%s.map(([x, z]) => mapTypedPoint(x, z, 29990000)));" % json.dumps(cases))
        self.assertEqual(got, [{"x": 12, "z": -7}, {"x": 40, "z": 0}, {"x": 29990000, "z": -29990000}] + [None] * 8)
        self.assertEqual(run('out([mapPointName({ x: -3, z: 40 }), MAP_GO_RULE]);'), ["X -3, Z 40", "Type whole numbers for X and Z."])

    def test_the_distance_numbers(self):
        got = run("""const o = { x: 0, z: 0, name: "X 0, Z 0" };
          out([mapDistance(o, { x: 0, z: -800 }, "over"), mapDistance(o, { x: 300, z: 400 }, "nether"), mapDistance(o, { x: -1234.4, z: 0 }, "end"), mapDistance(o, o, "over")]);""")
        self.assertEqual(got, [{"d": 800, "title": "800 blocks N", "other": "100 blocks through the Nether"},
                               {"d": 500, "title": "500 blocks SE", "other": "4,000 blocks in the Overworld"},
                               {"d": 1234.4, "title": "1,234 blocks W", "other": ""},
                               {"d": 0, "title": "0 blocks S", "other": "0 blocks through the Nether"}])       # no distance: the seed viewer's old answer, kept
        self.assertEqual(run('out(["N", "NE", "E", "SE", "S", "SW", "W", "NW"].map((_, i) => mapBearing(Math.sin(i * Math.PI / 4), -Math.cos(i * Math.PI / 4))));'),
                         ["N", "NE", "E", "SE", "S", "SW", "W", "NW"])

    def test_the_seed_viewers_sign_says_what_it_said(self):
        # The lines seed.js built for itself before the numbers were shared.
        old = """const COMPASS = ["N", "NE", "E", "SE", "S", "SW", "W", "NW"], fmt = (n) => Math.round(n).toLocaleString("en-US");
          function was(o, tp, dim) {
            const d = Math.hypot(tp.x - o.x, tp.z - o.z), lines = [];
            lines.push(fmt(d) + " blocks " + COMPASS[(Math.round(Math.atan2(tp.x - o.x, -(tp.z - o.z)) / (Math.PI / 4)) + 8) % 8]);
            if (dim === "over") lines.push(fmt(d / 8) + " blocks through the Nether");
            else if (dim === "nether") lines.push(fmt(d * 8) + " blocks in the Overworld");
            return lines;
          }
          function now(o, tp, dim) { const m = mapDistance(o, tp, dim), lines = [m.title]; if (m.other) lines.push(m.other); return lines; }
          let r = 3, bad = 0; const rnd = () => (r = (r * 1103515245 + 12345) % 2147483648) / 2147483648 * 60000 - 30000;
          for (let i = 0; i < 3000; i++) {
            const o = { x: Math.round(rnd()), z: Math.round(rnd()) }, t = i % 50 ? { x: Math.round(rnd()), z: Math.round(rnd()) } : o, dim = ["over", "nether", "end"][i % 3];
            if (JSON.stringify(was(o, t, dim)) !== JSON.stringify(now(o, t, dim))) bad++;
          }
          out(bad);"""
        self.assertEqual(run(old), 0)

    def test_the_world_maps_sign_says_what_it_said(self):
        # maptools.js builds its sign on the shared numbers; "Right here" stays the world map's own.
        src = read("maptools.js") + read("mapview.js").replace('"use strict";', "") + """
          const o = { x: 0, z: 0, name: "World spawn" };
          process.stdout.write(JSON.stringify([mapMeasure(o, { x: 0, z: -800, name: "Bed" }, "over"), mapMeasure(o, { x: 0.2, z: 0.1, name: "ab" }, "nether"), mapMeasure(o, { x: 3, z: 4, name: "End city" }, "end")]));"""
        got = json.loads(subprocess.run([NODE, "-e", src], capture_output=True, text=True, timeout=30, check=True).stdout)
        self.assertEqual(got, [{"title": "800 blocks N", "route": "World spawn to Bed", "other": "100 blocks through the Nether"},
                               {"title": "Right here", "route": "World spawn to ab", "other": "2 blocks in the Overworld"},
                               {"title": "5 blocks SE", "route": "World spawn to End city", "other": ""}])

    def test_find_nearest_words_and_where_the_map_looks(self):
        self.assertEqual(run('out([MAP_FIND.looking("Ancient City"), MAP_FIND.none("Mushroom fields"), MAP_FIND.failed]);'),
                         ["Looking for the nearest ancient city...", "No mushroom fields within reach of there.", "That search did not work."])
        got = run("""const from = { x: 100, z: -50 };
          out([mapFindCentre(from, { x: 300, z: 150 }, 0.5, 1280, 800),      // both fit: half way
               mapFindCentre(from, { x: 5000, z: 0 }, 0.5, 1280, 800),       // too far apart: what was found
               mapFindCentre(from, { x: 300, z: 150 }, 0.5, 390, 250),       // too tall for a small screen
               mapFindCentre(from, { x: 2420, z: -50 }, 0.5, 1280, 800),     // exactly at the limit does not fit
               mapFindCentre(from, { x: 2419, z: -50 }, 0.5, 1280, 800)]);""")
        self.assertEqual(got, [{"x": 200, "z": 50}, {"x": 5000, "z": 0}, {"x": 300, "z": 150}, {"x": 2420, "z": -50}, {"x": 1259.5, "z": -50}])

    def test_a_search_is_asked_again_when_it_was_pushed_out_and_dropped_when_not_wanted(self):
        got = run("""
          (async () => {
            const log = [], wait = (ms) => new Promise((r) => setTimeout(r, ms));
            // 1. pushed out of the queue twice, then answered
            let n = 0;
            mapSearch(() => (++n < 3 ? Promise.reject({ cancelled: true }) : Promise.resolve([4, 2])), () => true, (r) => log.push(["found", n, r]), () => log.push(["failed"]));
            // 2. a real failure: said once, not asked again
            let m = 0;
            mapSearch(() => { m++; return Promise.reject(new Error("engine")); }, () => true, () => log.push(["found?"]), () => log.push(["failed", m]));
            // 3. no longer wanted: neither answer nor failure is heard, and it is not asked again
            let k = 0, live = true;
            mapSearch(() => { k++; return Promise.reject({ cancelled: true }); }, () => live, () => log.push(["found?"]), () => log.push(["failed?"]));
            mapSearch(() => Promise.resolve([1, 1]), () => false, () => log.push(["found?"]), () => log.push(["failed?"]));
            mapSearch(() => Promise.reject(new Error("x")), () => false, () => log.push(["found?"]), () => log.push(["failed?"]));
            await wait(45); live = false; const asked = k; await wait(150);
            out({ log, asked, after: k });
          })();""")
        self.assertEqual(sorted(got["log"]), [["failed", 1], ["found", 3, [4, 2]]])
        self.assertGreaterEqual(got["asked"], 2)
        self.assertLessEqual(got["after"], got["asked"] + 1)          # one already on its way may land; none after that


@unittest.skipUnless(NODE, "node is not installed")
class Menu(unittest.TestCase):
    """The panel's bones are one function; each screen's own details are what it passes in."""
    LAYERS = [{"id": "terrain", "group": "real", "label": "Terrain"}, {"id": "spawn", "group": "real", "label": "World spawn"},
              {"id": "grid", "group": "tool", "label": "Chunk grid"}]

    def build(self, opts, layers=None):
        return run("""const box = fakeBox(), said = [];
          box.children.push(fakeEl("p"));        // what was there before goes
          const on = new Set(["terrain", "grid"]), open = { real: true, tool: false, none: true };
          mapMenuBuild(box, Object.assign({
            groups: [["real", "Explored"], ["none", "Nothing here"], ["tool", "Tools"]], layers: %s,
            open: (g) => open[g], on: (id) => on.has(id), tally: (n) => n + " on",
            icon: (l) => { const c = fakeEl("canvas"); c.dataset.of = l.id; return c; },
            head: (h, g, o) => said.push(["head", g, o, h.children.length]),
            row: (r, l, label, count, rows) => { said.push(["row", l.id, rows.children.includes(r)]); count.textContent = l.id.length; },
          }, %s));
          out([tree(box), said]);""" % (json.dumps(self.LAYERS if layers is None else layers), opts))

    def test_groups_rows_and_what_a_screen_is_asked(self):
        box, said = self.build("{ wrap: true }")
        head = lambda gid, tw, title, tally: {"tag": "button", "cls": "mm-gh", "type": "button", "data": {"group": gid},
                                              "kids": [{"tag": "span", "cls": "mm-tw", "text": tw}, {"tag": "span", "text": title}, {"tag": "span", "cls": "mm-gn", "text": tally}]}
        row = lambda lid, label: {"tag": "button", "cls": "mm-row", "type": "button", "data": {"layer": lid},
                                  "kids": [{"tag": "span", "cls": "mm-box"}, {"tag": "canvas", "data": {"of": lid}}, {"tag": "span", "cls": "mm-rl", "text": label}, {"tag": "span", "cls": "mm-rn", "text": len(lid)}]}
        self.assertEqual(box, {"tag": "div", "kids": [
            head("real", "v", "Explored", "1 on"), {"tag": "div", "cls": "mm-rows", "kids": [row("terrain", "Terrain"), row("spawn", "World spawn")]},
            head("tool", ">", "Tools", "1 on")]})                       # a closed group: its heading and no rows; a group with no layer: nothing
        # a heading is whole when the screen finishes it; a row is already in its box (so a screen can add under it)
        self.assertEqual(said, [["head", "real", True, 3], ["row", "terrain", True], ["row", "spawn", True], ["head", "tool", False, 3]])

    def test_the_seed_viewers_shape(self):
        # No box around the rows, an <i> for the tick, a class on the heading, a tally only when folded.
        box, _ = self.build("""{ tick: "i", headCls: (g) => (g === "tool" ? "tool" : "pred"), tally: (n, open) => (open ? "" : n + " on") }""")
        kids = box["kids"]
        self.assertEqual([(k["tag"], k["cls"]) for k in kids], [("button", "mm-gh pred"), ("button", "mm-row"), ("button", "mm-row"), ("button", "mm-gh tool")])
        self.assertEqual(kids[1]["kids"][0], {"tag": "i", "cls": "mm-box"})
        self.assertNotIn("text", kids[0]["kids"][2])                    # open: no tally
        self.assertEqual(kids[3]["kids"][2]["text"], "1 on")

    def test_after_runs_only_for_an_open_group_that_has_layers(self):
        self.assertEqual(run("""const seen = [], box = fakeBox();
          mapMenuBuild(box, { groups: [["a", "A"], ["b", "B"], ["c", "C"]], layers: [{ id: "x", group: "a", label: "X" }, { id: "y", group: "b", label: "Y" }],
            open: (g) => g !== "b", on: () => false, tally: () => "", icon: () => fakeEl("canvas"), head() {}, row() {}, after: (g) => seen.push([g, box.children.length]) });
          out(seen);"""), [["a", 2]])

    def test_a_label_is_text(self):
        # A layer's label and a group's title go in as text: the fake page has no way to take markup at all,
        # and the real one is given textContent.
        box, _ = self.build("{}", layers=[{"id": "x", "group": "real", "label": "<b>bold</b>"}])
        self.assertEqual(box["kids"][1]["kids"][2]["text"], "<b>bold</b>")
        self.assertIn("if (text != null) e.textContent = text;", read("mapview.js"))


class BothScreensUseIt(unittest.TestCase):
    def setUp(self):
        self.map, self.seed, self.view, self.tools = (code(read(n)) for n in ("map.js", "seed.js", "mapview.js", "maptools.js"))

    def test_each_shared_thing_is_written_once(self):
        for name in ("mapEl", "mapMenuBuild", "mapIconBits", "mapIconSolid", "mapIconDashed", "mapCross", "mapMarkHit", "mapBearing", "mapFmt", "mapDistance",
                     "mapTypedPoint", "mapPointName", "mapFindCentre", "mapSearch"):
            self.assertEqual(len(re.findall(r"function %s\(" % name, self.view)), 1, name)
            for other in (self.map, self.seed, self.tools):
                self.assertNotIn("function %s(" % name, other, name)
        for const in ("MAP_COMPASS", "MAP_GO_RULE", "MAP_FIND"):
            self.assertEqual(len(re.findall(r"const %s = " % const, self.view + self.tools + self.map + self.seed)), 1, const)

    def test_the_two_screens_call_it(self):
        both = ("mapMenuBuild(", "mapMarkHit(", "mapCross(")
        for call in both + ("mapIconSolid(",):
            self.assertIn(call, self.map, call)
        for call in both + ("mapIconDashed(", "mapDistance(", "mapTypedPoint(", "mapSearch(", "mapFindCentre(", "MAP_FIND.looking(", "MAP_GO_RULE"):
            self.assertIn(call, self.seed, call)
        self.assertIn("const m = mapDistance(o, t, dim);", self.tools)       # the world map's sign, through maptools.js
        # and neither kept a copy of what moved
        self.assertNotIn("Math.atan2", self.map + self.seed + self.tools)
        self.assertNotIn("toLocaleString", self.map + self.seed + self.tools)
        self.assertNotIn("blocks through the Nether", self.map + self.seed + self.tools)
        self.assertNotIn(".sort((a, b) => a.d - b.d)[0]", self.map)
        self.assertNotIn("Type whole numbers", self.seed)
        self.assertEqual(self.seed.count('el("button", "mm-'), 0)
        self.assertEqual(self.map.count('el("button", "mm-gh")') + self.map.count('el("button", "mm-row")'), 0)

    def test_the_shared_file_stands_alone_and_keeps_nothing(self):
        # The seed viewer runs it: nothing of the world map's (maptools.js, the page's key, its API)
        # may be needed, and nothing is kept on the device. (tests/test_seedmap.py bans the calls.)
        for banned in (r"MAP_LAYERS", r"MAP_ICON", r"MAP_WP", r"MAP_DIM", r"mapPrefs", r"\bKEY\b", r"\bcall\(", r"\bcan\(", r"\$\("):
            self.assertIsNone(re.search(banned, self.view), banned)
        self.assertNotRegex(read("mapview.js"), r"Storage|/api/|cookie")
        # The pages load it where they did. Two map scripts were added since. mapdetail.js (the
        # textured zoom) is the world map's own: the seed viewer does not load it. mappred.js (what a
        # seed predicts) is the seed viewer's and, for a world that allows spoilers, the world map's:
        # it is held to the same rules as this file (tests/test_mappred.py, tests/test_seedmap.py).
        self.assertEqual(sorted(n for n in os.listdir(STATIC) if n.startswith("map") and n.endswith(".js")), ["map.js", "mapdetail.js", "mappred.js", "maptools.js", "mapview.js"])
        self.assertNotIn("mapdetail", read("seed.html") + read("seed.js"))
        self.assertEqual(read("seed.html").count("<script"), 6)


if __name__ == "__main__":
    unittest.main()
