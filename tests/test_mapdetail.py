"""The world map's textured zoom (functions/static/mapdetail.js, run with node): reading the
"which block" tile and the texture sheet as bytes, which picture a block gets, and what is
painted. The tiles here are made by the renderer's own writer from invented blocks; the sheet is
the committed one (built from the Pixel Perfection pack by scripts/make-detail-sheet.py)."""
import base64
import importlib.util
import json
import os
import re
import shutil
import struct
import subprocess
import sys
import unittest
import zlib

from helpers import ROOT

sys.path.insert(0, os.path.join(ROOT, "functions"))
import maps  # noqa: E402

STATIC = os.path.join(ROOT, "functions", "static")
NODE = shutil.which("node")
SHEET = os.path.join(STATIC, "textures", "detail.png")


def read(name, mode="r"):
    with open(os.path.join(STATIC, name), mode, **({} if "b" in mode else {"encoding": "utf-8"})) as f:
        return f.read()


def chunk(kind, body):
    return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body))


def tile(cells, names, size=512, filt=2):
    """A which-block tile as the renderer writes it. cells: {(x, z): (top, under, flags)}; names:
    the list's lines after the first ("000000")."""
    rows = [bytearray(size * 4) for _ in range(size)]
    for (x, z), (top, under, flags) in cells.items():
        rows[z][x * 4:x * 4 + 4] = bytes([top >> 8, top & 255, under & 255, (under >> 8) | (flags << 4)])
    raw = bytearray()
    for y, row in enumerate(rows):
        if filt == 2 and y:
            raw += b"\x02" + bytes((a - b) & 255 for a, b in zip(row, rows[y - 1]))
        else:
            raw += b"\x00" + bytes(row)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", size, size, 8, 6, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(bytes(raw), 6)) + chunk(b"mcBk", "\n".join(["000000"] + names).encode()) + chunk(b"IEND", b""))


def run(body, files=None):
    """Run an async JS body with mapdetail.js loaded; `sheet` is the committed sheet, F the given
    files (name -> bytes) as Uint8Arrays. The body returns what comes back as JSON."""
    src = (read("mapdetail.js").replace('"use strict";', "")
           + "\nconst F = {}; const B = " + json.dumps({k: base64.b64encode(v).decode() for k, v in (files or {}).items()}) + ";"
           + "\nfor (const k in B) F[k] = new Uint8Array(Buffer.from(B[k], 'base64'));"
           + "\n(async () => { const sheet = await mapDetailSheet(require('fs').readFileSync(" + json.dumps(SHEET) + "));\n" + body
           + "\n})().then((v) => process.stdout.write(JSON.stringify(v === undefined ? null : v)), (e) => { console.error(e); process.exit(1); });")
    out = subprocess.run([NODE, "-"], input=src, capture_output=True, text=True, timeout=60)     # on stdin: a file here is too long for an argument
    if out.returncode:
        raise AssertionError(out.stderr)
    return json.loads(out.stdout)


# One block painted alone: the 16x16 pixels of column (0, 0) of chunk (0, 0), as [r, g, b, a] rows.
PAINT = """
const t = await mapDetailTile(F.t); t.looks = mapDetailLooks(t.names, sheet);
const d = mapDetailPaint(t, sheet, 0, 0, 16);
const at = (bx, bz, u, v) => { const o = ((bz * 16 + v) * 256 + bx * 16 + u) * 4; return [d[o], d[o + 1], d[o + 2], d[o + 3]]; };
const tex = (name, u, v) => { const i = sheet.at.get(name), o = ((Math.floor(i / sheet.cols) * 16 + v) * sheet.w + (i % sheet.cols) * 16 + u) * 4; return Array.from(sheet.px.slice(o, o + 4)); };
"""


@unittest.skipUnless(NODE, "node is not installed")
class Fade(unittest.TestCase):
    def test_textures_start_at_5_pixels_a_block_and_are_all_there_is_at_8(self):
        self.assertEqual(run("return [1, 4, 5, 6.5, 8, 16, 64].map(mapDetailFade);"), [0, 0, 0, 0.5, 1, 1, 1])

    def test_the_map_zooms_in_two_levels_further_than_before(self):
        tools = read("maptools.js")
        self.assertIn("MAP_MAX_S = 64", tools)
        src = tools + read("mapview.js").replace('"use strict";', "") + "\nprocess.stdout.write(JSON.stringify([mapZoomStep(16, 1), mapZoomStep(32, 1), mapZoomStep(64, -1)]));"
        self.assertEqual(json.loads(subprocess.run([NODE, "-e", src], capture_output=True, text=True, timeout=30).stdout), [32, 64, 32])


@unittest.skipUnless(NODE, "node is not installed")
class Kept(unittest.TestCase):
    def test_a_phone_keeps_less_painted_map_than_a_desktop(self):
        got = run("return [mapDetailBudget(390, 844), mapDetailBudget(844, 390), mapDetailBudget(1280, 800), mapDetailBudget(2560, 1440)];")
        self.assertEqual(got, [16e6, 16e6, 40e6, 40e6])
        js = read("mapdetail.js")
        self.assertIn("e[1].used > frame) break;", js)           # what is on screen is never thrown away
        self.assertIn("kept -= e[1].bytes; chunks.delete(e[0]);", js)
        self.assertIn("clear() { tiles.clear(); chunks.clear(); kept = 0; }", js)

    def test_the_sheet_is_fetched_by_its_contents_address_and_kept_for_good(self):
        from helpers import load_main
        main = load_main()
        body = main.STATIC["/static/mapdetail.js"][0].decode()
        ver = main.STATIC_VERSIONS["/static/textures/detail.png"]
        self.assertIn('const SHEET = "/static/textures/detail.png?v=%s"' % ver, body)
        self.assertRegex(ver, r"^[0-9a-f]{10}$")
        self.assertEqual(main.STATIC_CACHE_FOREVER, "public, max-age=31536000, immutable")


@unittest.skipUnless(NODE, "node is not installed")
class Reading(unittest.TestCase):
    def test_a_tile_is_read_as_the_renderer_wrote_it(self):
        t = tile({(0, 0): (1, 0, 0), (5, 7): (2, 1, 9), (511, 511): (300, 3000, 15)}, ["7f7f7f stone", "3366cc water", "aabbcc"])
        self.assertTrue(maps.is_block_tile(t))                  # the server would serve this very file
        got = run("const t = await mapDetailTile(F.t); return [t.names.slice(0, 4), mapDetailCell(t.px, 0, 0), mapDetailCell(t.px, 5, 7), mapDetailCell(t.px, 511, 511), mapDetailCell(t.px, 1, 0)];", {"t": t})
        self.assertEqual(got[0], [{"c": [0, 0, 0], "n": ""}, {"c": [127, 127, 127], "n": "stone"}, {"c": [51, 102, 204], "n": "water"}, {"c": [170, 187, 204], "n": ""}])
        self.assertEqual(got[1:], [{"top": 1, "under": 0, "flags": 0}, {"top": 2, "under": 1, "flags": 9},
                                   {"top": 300, "under": 3000, "flags": 15}, {"top": 0, "under": 0, "flags": 0}])

    def test_every_png_row_filter_is_undone(self):
        # Our writer uses "none" and "up"; the sheet's writer "none". The others are read too, so a
        # file from another writer is read right or not at all.
        got = run("""
          const rows = [[0, 10, 20, 30, 40, 1, 2, 3, 4], [1, 5, 5, 5, 5, 1, 1, 1, 1], [2, 1, 2, 3, 4, 5, 6, 7, 8], [3, 10, 10, 10, 10, 2, 2, 2, 2], [4, 1, 1, 1, 1, 3, 3, 3, 3]];
          return [Array.from(mapPngPixels(new Uint8Array(rows.flat()), 2, 5)), mapPngPixels(new Uint8Array(7), 2, 5), mapPngPixels(new Uint8Array([5, 0, 0, 0, 0]), 1, 1)];""")
        self.assertEqual(got[0], [10, 20, 30, 40, 1, 2, 3, 4,   5, 5, 5, 5, 6, 6, 6, 6,   6, 7, 8, 9, 11, 12, 13, 14,
                                  13, 13, 14, 14, 14, 14, 15, 16,   14, 14, 15, 15, 17, 17, 18, 19])
        self.assertEqual(got[1:], [None, None])

    def test_anything_that_is_not_our_tile_gives_no_textures(self):
        good = tile({(0, 0): (1, 0, 0)}, ["7f7f7f stone", "555555 bedrock", "a02722 red_wool"])
        bad = {
            "empty": b"", "html": b"<html>" + b"x" * 100, "small": tile({(0, 0): (1, 0, 0)}, ["7f7f7f stone"], size=256),
            "nolist": good.replace(b"mcBk", b"mcZz"), "cut": good[:200], "junk": good[:60] + b"\x00" * 40 + good[100:],
            "upper": tile({}, ["7F7F7F stone"]), "space": tile({}, ["7f7f7f stone "]), "colon": tile({}, ["7f7f7f minecraft:stone"]),
            "script": tile({}, ["7f7f7f <img src=x>"]), "long": tile({}, ["7f7f7f " + "a" * 49]), "nohex": tile({}, ["stone"]),
            "bed": tile({}, ["a02722 red_bed"]), "oldbed": tile({}, ["a02722 bed"]), "anchor": tile({}, ["6c958a respawn_anchor"]),
        }
        got = run("const out = {}; for (const k in F) out[k] = await mapDetailTile(F[k]) !== null; return out;", dict(bad, good=good))
        self.assertEqual(got, dict({k: False for k in bad}, good=True))
        # and the server's rule and the page's are one rule (but for pixel data that does not unpack:
        # the server does not unpack it, the page gets nothing from it)
        for k, v in dict(bad, good=good).items():
            if k != "junk":
                self.assertEqual(maps.is_block_tile(v), got[k], k)

    def test_the_list_has_the_servers_limits(self):
        self.assertIn("MAP_DETAIL_NAMES = %d" % maps.BLOCK_NAMES, read("mapdetail.js"))
        self.assertEqual(maps.BLOCK_LINE_RE.pattern, rb"[0-9a-f]{6}(?: [a-z0-9_]{1,48})?\Z")
        self.assertIn(r"/^([0-9a-f]{2})([0-9a-f]{2})([0-9a-f]{2})(?: ([a-z0-9_]{1,48}))?$/", read("mapdetail.js"))
        many = ["%06x" % i for i in range(maps.BLOCK_NAMES)]
        got = run("return [mapDetailNames(F.ok).length, mapDetailNames(F.over)];", {"ok": "\n".join(many).encode(), "over": "\n".join(many + ["000000"]).encode()})
        self.assertEqual(got, [maps.BLOCK_NAMES, None])

    def test_a_tile_is_never_read_through_a_canvas(self):
        # A canvas would change the numbers (alpha is multiplied in, and some browsers add noise).
        js = read("mapdetail.js")
        self.assertNotIn("getImageData", js)
        self.assertNotIn("createImageBitmap", js)
        self.assertIn('DecompressionStream("deflate")', js)

    def test_a_name_is_only_a_key(self):
        # No name from a tile reaches the page's text, an address or the markup.
        js = "\n".join(l for l in read("mapdetail.js").splitlines() if not l.lstrip().startswith("//"))
        for banned in ("innerHTML", "textContent", "setText", "document.write", "eval(", "Function("):
            self.assertNotIn(banned, js)
        self.assertEqual(re.findall(r'"/[a-z/]+[^"]*"', js), ['"/static/textures/detail.png"', '"/api/map/tile?d="'])


@unittest.skipUnless(NODE, "node is not installed")
class Sheet(unittest.TestCase):
    def test_the_sheet_is_what_the_script_builds_and_says_where_it_is_from(self):
        spec = importlib.util.spec_from_file_location("detail_sheet", os.path.join(ROOT, "scripts", "make-detail-sheet.py"))
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        data = read("textures/detail.png", "rb")
        at = data.index(b"mcTx")
        doc = json.loads(data[at + 4:at + 4 + struct.unpack(">I", data[at - 4:at])[0]])
        self.assertEqual(doc["commit"], mod.COMMIT)
        credits = read("textures/CREDITS.md")
        self.assertIn(mod.COMMIT, credits)                       # the commit the credits name is the one fetched
        self.assertIn("detail.png", credits)
        self.assertIn("make-detail-sheet.py", credits)
        self.assertEqual(len(doc["names"]), len(set(doc["names"])))
        self.assertTrue(all(re.fullmatch(r"[a-z0-9_]+", n) for n in doc["names"]))
        self.assertLess(len(data), 150_000)
        # no side, bottom or overlay picture is packed: only what can be seen from above
        self.assertEqual([n for n in doc["names"] if re.search(r"_(side|bottom|front|overlay)$", n)], [])
        self.assertFalse(mod.wanted("grass_block_side") or mod.wanted("destroy_stage_3") or mod.wanted("stone4"))
        self.assertTrue(mod.wanted("grass_block_top") and mod.wanted("wheat_stage7") and mod.wanted("fire_0"))

    def test_the_script_reads_nothing_of_the_games(self):
        with open(os.path.join(ROOT, "scripts", "make-detail-sheet.py"), encoding="utf-8") as f:
            src = f.read()
        self.assertIn("https://github.com/Athemis/PixelPerfectionCE.git", src)
        self.assertEqual(re.findall(r"https?://[^\s\"']+", src), ["https://github.com/Athemis/PixelPerfectionCE.git"])
        for banned in (".jar", ".minecraft", "mojang", "launcher", "versions/"):
            self.assertNotIn(banned, src.lower().replace("nothing of mojang's is read: not the game's jar", ""))

    def test_the_page_reads_the_sheet(self):
        got = run("return [sheet.w, sheet.cols, sheet.at.size, sheet.at.has('stone'), sheet.at.has('grass_block_top'), sheet.clear.has(sheet.at.get('poppy')), sheet.clear.has(sheet.at.get('stone')), Object.keys(sheet.tint).includes('grass_block_top')];")
        self.assertEqual(got[:2], [512, 32])
        self.assertGreater(got[2], 500)
        self.assertEqual(got[3:], [True, True, True, False, True])

    def test_a_sheet_that_is_not_ours_gives_no_textures(self):
        data = read("textures/detail.png", "rb")
        got = run("return [await mapDetailSheet(F.a), await mapDetailSheet(F.b), await mapDetailSheet(F.c)];",
                  {"a": data.replace(b"mcTx", b"mcZz"), "b": b"nothing", "c": read("textures/sheet.png", "rb")})
        self.assertEqual(got, [None, None, None])


@unittest.skipUnless(NODE, "node is not installed")
class Looks(unittest.TestCase):
    def look(self, names):
        return run("return " + json.dumps(names) + ".map((n) => { const L = mapDetailLook(n, sheet); return [L.t < 0 ? null : Array.from(sheet.at.keys())[L.t], L.kind, !!L.tint]; });")

    def test_a_block_gets_the_picture_of_its_top(self):
        got = dict(zip(*(lambda n: (n, self.look(n)))(
            ["stone", "grass_block", "oak_log", "sandstone", "crafting_table", "dirt_path", "farmland", "snow_block", "wheat", "magma_block",
             "quartz_block", "melon", "podzol", "lava", "oak_wood", "waxed_copper_block", "infested_stone"])))
        self.assertEqual(got["stone"], ["stone", "full", False])
        self.assertEqual(got["grass_block"], ["grass_block_top", "full", True])
        self.assertEqual(got["oak_log"], ["oak_log_top", "full", False])
        self.assertEqual(got["sandstone"], ["sandstone_top", "full", False])
        self.assertEqual(got["crafting_table"], ["crafting_table_top", "full", False])
        self.assertEqual(got["dirt_path"], ["grass_path_top", "full", False])
        self.assertEqual(got["farmland"], ["farmland_moist", "full", False])
        self.assertEqual(got["snow_block"], ["snow", "full", False])
        self.assertEqual(got["wheat"], ["wheat_stage7", "over", False])
        self.assertEqual(got["magma_block"], ["magma", "full", False])
        self.assertEqual(got["quartz_block"], ["quartz_block_top", "full", False])
        self.assertEqual(got["melon"], ["melon_top", "full", False])
        self.assertEqual(got["podzol"], ["podzol_top", "full", False])
        self.assertEqual(got["lava"], ["lava_still", "full", False])
        self.assertEqual(got["oak_wood"], ["oak_log", "full", False])              # bark, not rings
        self.assertEqual(got["waxed_copper_block"], [None, "full", False])
        self.assertEqual(got["infested_stone"], ["stone", "full", False])

    def test_a_part_of_a_block_is_drawn_as_the_top_of_what_it_is_made_of(self):
        names = ["oak_slab", "oak_stairs", "stone_brick_stairs", "brick_slab", "quartz_slab", "purpur_stairs", "sandstone_slab", "nether_brick_fence",
                 "red_carpet", "smooth_stone_slab", "stone_pressure_plate", "oak_fence", "cobblestone_wall", "glass_pane", "blue_stained_glass_pane",
                 "iron_bars", "oak_door", "oak_fence_gate", "oak_sign", "stone_button", "moss_carpet", "bamboo_fence"]
        got = dict(zip(names, self.look(names)))
        self.assertEqual([got[n][0] for n in names[:11]], ["oak_planks", "oak_planks", "stone_bricks", "bricks", "quartz_block_top", "purpur_block",
                                                           "sandstone_top", "nether_bricks", "red_wool", "smooth_stone", "stone"])
        self.assertEqual({got[n][1] for n in names[:11] if n != "nether_brick_fence"}, {"full"})
        self.assertEqual([got[n][:2] for n in names[11:]], [
            ["oak_planks", "fence"], ["cobblestone", "wall"], ["glass", "pane"], ["blue_stained_glass", "pane"], ["iron_bars", "pane"],
            ["oak_planks", "bar"], ["oak_planks", "bar"], ["oak_planks", "bar"], ["stone", "dot"], [None, "full"], [None, "fence"]])

    def test_see_through_and_small_blocks(self):
        names = ["water", "bubble_column", "glass", "red_stained_glass", "tinted_glass", "oak_leaves", "cherry_leaves", "poppy", "short_grass", "rail",
                 "torch", "wall_torch", "soul_lantern", "lever", "potted_poppy", "candle", "sea_lantern", "jack_o_lantern"]
        got = dict(zip(names, self.look(names)))
        self.assertEqual(got["water"], ["water_still", "water", True])
        self.assertEqual(got["bubble_column"], ["water_still", "water", True])
        self.assertEqual([got[n][:2] for n in ("glass", "red_stained_glass", "tinted_glass")], [["glass", "glass"], ["red_stained_glass", "glass"], [None, "glass"]])
        self.assertEqual(got["oak_leaves"], ["oak_leaves", "leaves", True])
        self.assertEqual(got["cherry_leaves"], [None, "leaves", False])            # newer than the pack: its colour, with a grain
        self.assertEqual([got[n][:2] for n in ("poppy", "short_grass", "rail")], [["poppy", "over"], ["grass", "over"], ["rail", "over"]])
        self.assertTrue(got["short_grass"][2])
        self.assertEqual({got[n][1] for n in ("torch", "wall_torch", "soul_lantern", "lever", "potted_poppy", "candle")}, {"dot"})
        self.assertEqual([got[n][:2] for n in ("sea_lantern", "jack_o_lantern")], [["sea_lantern", "full"], ["pumpkin_top", "full"]])   # whole blocks, not lanterns

    def test_a_block_the_pack_lacks_has_no_picture(self):
        names = ["deepslate_bricks", "cherry_planks", "sculk", "copper_block", "mud", "amethyst_block", "", "x" * 48]
        self.assertEqual(self.look(names), [[None, "full", False]] * len(names))

    def test_no_name_is_a_way_into_the_objects_own_properties(self):
        # "constructor", "toString" and the like are block names nobody has, not pictures.
        self.assertEqual(self.look(["constructor", "to_string", "__proto__", "has_own_property", "valueOf"]), [[None, "full", False]] * 5)


@unittest.skipUnless(NODE, "node is not installed")
class Painting(unittest.TestCase):
    def paint(self, cells, names, body):
        return run(PAINT + body, {"t": tile(cells, names)})

    def test_a_full_block_is_its_picture_texel_for_texel(self):
        got = self.paint({(0, 0): (1, 0, 0)}, ["7f7f7f stone"], "return [at(0, 0, 0, 0), tex('stone', 0, 0), at(0, 0, 9, 4), tex('stone', 9, 4), at(1, 0, 0, 0), d.length];")
        self.assertEqual(got[0], got[1])
        self.assertEqual(got[2], got[3])
        self.assertEqual(got[4], [0, 0, 0, 0])                   # nothing known there: the colour map shows
        self.assertEqual(got[5], 256 * 256 * 4)

    def test_a_chunk_with_nothing_in_it_is_not_painted(self):
        self.assertIsNone(run("const t = await mapDetailTile(F.t); t.looks = mapDetailLooks(t.names, sheet); return mapDetailPaint(t, sheet, 3, 3, 16);", {"t": tile({(0, 0): (1, 0, 0)}, ["7f7f7f stone"])}))

    def test_half_size_takes_every_other_texel(self):
        got = run("const t = await mapDetailTile(F.t); t.looks = mapDetailLooks(t.names, sheet); const a = mapDetailPaint(t, sheet, 0, 0, 16), b = mapDetailPaint(t, sheet, 0, 0, 8);"
                  "return [b.length, Array.from(b.slice(0, 4)), Array.from(a.slice(0, 4)), Array.from(b.slice((3 * 128 + 5) * 4, (3 * 128 + 5) * 4 + 4)), Array.from(a.slice((6 * 256 + 10) * 4, (6 * 256 + 10) * 4 + 4))];",
                  {"t": tile({(0, 0): (1, 0, 0)}, ["7f7f7f stone"])})
        self.assertEqual(got[0], 128 * 128 * 4)
        self.assertEqual(got[1], got[2])
        self.assertEqual(got[3], got[4])

    def test_grass_leaves_and_water_take_the_blocks_map_colour(self):
        # The pack draws grass in one brownish grey; the page recolours it so its mean is the map's green.
        got = self.paint({(0, 0): (1, 0, 0), (1, 0): (2, 0, 0)}, ["6fa544 grass_block", "ff0000 grass_block"], """
          const mean = (bx) => { const s = [0, 0, 0]; for (let v = 0; v < 16; v++) for (let u = 0; u < 16; u++) at(bx, 0, u, v).slice(0, 3).forEach((c, i) => { s[i] += c / 256; }); return s.map(Math.round); };
          return [mean(0), mean(1), at(0, 0, 3, 3), at(0, 0, 4, 9)];""")
        for c, want in zip(got[0], (0x6f, 0xa5, 0x44)):
            self.assertLess(abs(c - want), 4)
        self.assertGreater(got[1][0], 200)                       # the colour comes from the tile's list, not from a table here
        self.assertLess(got[1][1], 12)
        self.assertNotEqual(got[2], got[3])                      # still a texture, not a flat colour

    def test_a_block_with_no_picture_is_its_colour_with_a_grain(self):
        got = self.paint({(0, 0): (1, 0, 0), (1, 0): (1, 0, 0), (2, 0): (2, 0, 0)}, ["4a7f9c deepslate_bricks", "4a7f9c"], """
          const all = []; for (let v = 0; v < 16; v++) for (let u = 0; u < 16; u++) all.push(at(0, 0, u, v));
          const same = (a, b) => { for (let v = 0; v < 16; v++) for (let u = 0; u < 16; u++) if (String(at(a, 0, u, v)) !== String(at(b, 0, u, v))) return false; return true; };
          return [all, same(0, 1), same(0, 2)];""")
        px = got[0]
        self.assertGreater(len({tuple(p) for p in px}), 20)      # a grain
        for i, want in enumerate((0x4a, 0x7f, 0x9c)):
            vals = [p[i] for p in px]
            self.assertTrue(all(want * 0.92 <= v <= want * 1.08 for v in vals), (i, min(vals), max(vals)))     # subtle
            self.assertLess(abs(sum(vals) / 256 - want), 3)
        self.assertTrue(all(p[3] == 255 for p in px))
        self.assertTrue(got[1])                                  # always the same: nothing random
        self.assertFalse(got[2])                                 # another entry of the list, another grain

    def test_height_shading_goes_over_the_texture(self):
        got = self.paint({(0, 0): (1, 0, 0), (1, 0): (1, 0, 1), (2, 0): (1, 0, 2), (3, 0): (1, 0, 6)}, ["7f7f7f stone"],
                         "return [[0, 1, 2, 3].map((bx) => at(bx, 0, 8, 8)), [0, 1, 2, 3].map((bx) => at(bx, 0, 8, 1))];")
        flat, up, down, wall = got[0]
        self.assertTrue(all(u > f for u, f in zip(up[:3], flat[:3])))                  # higher than the north: lighter
        self.assertTrue(all(d < f for d, f in zip(down[:3], flat[:3])))                # lower: darker
        self.assertEqual(wall, down)                                                   # a wall's shadow is a strip along the north edge
        self.assertTrue(all(w < d for w, d in zip(got[1][3][:3], got[1][2][:3])))

    def test_water_shows_what_is_under_it_less_the_deeper_it_is(self):
        got = self.paint({(0, 0): (1, 2, 8), (1, 0): (1, 2, 15), (2, 0): (1, 0, 8), (3, 0): (2, 0, 0)}, ["3366cc water", "dbd3a0 sand"],
                         "return [0, 1, 2, 3].map((bx) => at(bx, 0, 6, 6));")
        shallow, deep, bottomless, sand = got
        self.assertTrue(shallow[0] > deep[0] and shallow[0] > bottomless[0])           # the sand shows through shallow water
        self.assertLess(shallow[0], sand[0])
        self.assertGreater(shallow[2], shallow[0])                                     # and it is still water
        self.assertEqual(shallow[3], 255)

    def test_glass_shows_the_floor_under_it(self):
        got = self.paint({(0, 0): (1, 2, 0), (1, 0): (2, 0, 0), (2, 0): (3, 2, 0)}, ["c0e8f0 glass", "a0522d oak_planks", "ff0000 red_stained_glass"], """
          const clear = []; for (let v = 0; v < 16 && !clear.length; v++) for (let u = 0; u < 16; u++) if (!tex('glass', u, v)[3]) { clear.push(u, v); break; }
          return [at(0, 0, clear[0], clear[1]), at(1, 0, clear[0], clear[1]), at(2, 0, clear[0], clear[1])];""")
        pane, floor, red = got
        self.assertTrue(all(abs(p - (f * 0.78 + c * 0.22)) <= 1.5 for p, f, c in zip(pane[:3], floor[:3], (0xc0, 0xe8, 0xf0))))
        self.assertGreater(red[0], pane[0])                                            # stained glass colours what is under it

    def test_a_small_thing_is_drawn_over_the_block_it_stands_on(self):
        got = self.paint({(0, 0): (1, 2, 0), (1, 0): (2, 0, 0), (2, 0): (3, 2, 0), (3, 0): (4, 2, 0)},
                         ["ff2020 poppy", "6fa544 grass_block", "ffd040 torch", "ff80c0 pink_petals"], """
          let gap = null, ink = null; for (let v = 0; v < 16; v++) for (let u = 0; u < 16; u++) { const a = tex('poppy', u, v)[3]; if (!a && !gap) gap = [u, v]; if (a === 255 && !ink) ink = [u, v]; }
          const count = (bx) => { let n = 0; for (let v = 0; v < 16; v++) for (let u = 0; u < 16; u++) if (String(at(bx, 0, u, v)) !== String(at(1, 0, u, v))) n++; return n; };
          return [at(0, 0, gap[0], gap[1]), at(1, 0, gap[0], gap[1]), at(0, 0, ink[0], ink[1]), tex('poppy', ink[0], ink[1]), at(2, 0, 0, 0), at(1, 0, 0, 0), at(2, 0, 8, 8), count(2), count(3)];""")
        self.assertEqual(got[0], got[1])                         # grass in the flower's gaps
        self.assertEqual(got[2], got[3])                         # the flower's own pixels
        self.assertEqual(got[4], got[5])                         # a torch: a dot, grass round it
        self.assertTrue(all(abs(c - want) <= want * 0.08 for c, want in zip(got[6][:3], (255, 208, 64))), got[6])
        self.assertTrue(20 <= got[7] <= 36, got[7])
        self.assertTrue(10 <= got[8] <= 110, got[8])             # a small block with no picture: specks, not a square

    def test_fences_walls_and_panes_join_their_neighbours(self):
        cells = {(x, 4): (1, 2, 0) for x in range(2, 5)}
        cells.update({(8, 4): (1, 2, 0), (10, 2): (2, 0, 0)})
        got = self.paint(cells, ["8b6b3d oak_fence", "6fa544 grass_block"], """
          const g = (bx, u, v) => String(at(bx, 4, u, v)) === String(at(10, 2, u, v));     // is it grass there?
          return [g(3, 0, 7), g(3, 15, 8), g(3, 7, 0), g(3, 7, 7), g(2, 0, 7), g(2, 15, 7), g(8, 0, 7), g(8, 15, 7), g(8, 7, 7), g(8, 2, 2)];""")
        self.assertEqual(got, [False, False, True, False,        # the middle one: rails west and east, none north, a post
                               True, False,                      # the west end: nothing further west
                               True, True, False, True])         # one alone: a post


if __name__ == "__main__":
    unittest.main()
