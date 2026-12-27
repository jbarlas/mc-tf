"""The seed viewer (/seed) and its prediction engine (functions/static/seedmap).

Three things are checked here, none of them with a browser or the network:
- the engine: the WebAssembly build of cubiomes gives the same answers as a native build of the
  same pinned source (tests/seedmap_golden.json, written by scripts/seedmap/make-golden.sh), and
  the parts with a simple definition (slime chunks, a seed typed as words) match that definition
  worked out again here in Python;
- the build: the committed .wasm is the file its checksum names, and it can only reach the five
  harmless hooks engine.js gives it;
- the page: /seed is public, static, the same for everyone, asks the server for nothing, and only
  it and its worker may compile WebAssembly.
The browser run is tests/browser/seed.mjs.
"""

import hashlib
import json
import math
import os
import re
import shutil
import subprocess
import unittest

from helpers import PAGE_KEY as KEY, ROOT, FakeRequest, load_main

STATIC = os.path.join(ROOT, "functions", "static")
SEEDMAP = os.path.join(STATIC, "seedmap")
BUILD = os.path.join(ROOT, "scripts", "build-seedmap-wasm.sh")
OURS = ("seed.js", "mapview.js", "mappred.js", "seedmap/engine.js", "seedmap/client.js", "seedmap/worker.js")   # every script the screen runs


def read(*parts, binary=False):
    with open(os.path.join(STATIC, *parts), "rb" if binary else "r", **({} if binary else {"encoding": "utf-8"})) as f:
        return f.read()


def java_hash(text):
    """String.hashCode(), over UTF-16 units as Java does."""
    h = 0
    units = text.encode("utf-16-be")
    for i in range(0, len(units), 2):
        h = (h * 31 + int.from_bytes(units[i:i + 2], "big")) & 0xFFFFFFFF
    return h - (1 << 32) if h >> 31 else h


def java_slime(seed, cx, cz):
    """The game's own rule for a slime chunk: a java.util.Random seeded from the world seed and the chunk."""
    def i32(v):
        v &= 0xFFFFFFFF
        return v - (1 << 32) if v >> 31 else v
    mix = (seed + i32(cx * cx * 0x4c1906) + i32(cx * 0x5ac0db) + i32(cz * cz) * 0x4307a7 + i32(cz * 0x5f24f)) ^ 0x3ad8025f
    state = (mix ^ 0x5DEECE66D) & ((1 << 48) - 1)
    while True:   # Random.nextInt(10)
        state = (state * 0x5DEECE66D + 0xB) & ((1 << 48) - 1)
        bits = state >> 17
        val = bits % 10
        if bits - val + 9 < (1 << 31):
            return val == 0


NODE = shutil.which("node")
PRELUDE = r"""
const fs = require("fs"), path = require("path");
const dir = process.argv[1];
const E = require(path.join(dir, "engine.js"));
const wasm = fs.readFileSync(path.join(dir, "cubiomes.wasm"));
function fnv(b) { let h = 2166136261; for (const v of b) { h ^= v; h = Math.imul(h, 16777619) >>> 0; } return h >>> 0; }
function refused(fn) { try { fn(); return false; } catch (e) { return e instanceof RangeError; } }
(async () => { const e = await E.create(wasm); const out = await (async () => { %s })(); console.log(JSON.stringify(out)); })()
  .catch((err) => { console.error(err); process.exit(1); });
"""


def node(body, *args, timeout=120):
    out = subprocess.run([NODE, "-e", PRELUDE % body, SEEDMAP, *args], capture_output=True, text=True, timeout=timeout)
    if out.returncode:
        raise AssertionError(out.stderr[-2000:])
    return json.loads(out.stdout)


@unittest.skipUnless(NODE, "node is not installed")
class Engine(unittest.TestCase):
    def test_same_answers_as_a_native_build_of_cubiomes(self):
        bad = node(r"""
            const G = JSON.parse(fs.readFileSync(process.argv[2])), bad = []; let n = 0;
            const same = (a, b) => JSON.stringify(Array.from(a)) === JSON.stringify(b);
            for (const c of G.cases) {
              const seed = BigInt(c.seed), version = c.version, at = version + " " + c.seed + " ";
              for (const b of c.biomes) {
                const got = e.biomes({ seed, version, dim: b.dim, scale: b.scale, x: b.x, z: b.z, w: b.w, h: b.h }); n++;
                if (got.length !== b.w * b.h || fnv(got) !== b.fnv || !same([got[0], got[1], got[got.length >> 1], got[got.length - 1]], b.first)) bad.push(at + "biomes " + b.dim + " 1:" + b.scale);
              }
              if (c.structures) {
                for (const kind in c.structures) {
                  // the same rectangles as scripts/seedmap/golden.c: smaller for the kinds decided chunk by chunk
                  const r = kind === "end_gateway" ? [-2000, -1900, 1900, 2000] : E.KINDS[kind].each === "chunk" ? [-1500, -900, 800, 1400] : [-6000, -5000, 5000, 6000];
                  n++; if (!same(e.structures({ seed, version, kind, x0: r[0], z0: r[1], x1: r[2], z1: r[3] }), c.structures[kind])) bad.push(at + kind);
                }
                n++; if (!same(e.strongholds({ seed, version, count: c.strongholds.length / 2 }), c.strongholds)) bad.push(at + "strongholds");
                n++; if (!same(e.spawn({ seed, version }), c.spawn)) bad.push(at + "spawn");
                n++; if (!same(e.endGateways({ seed, version }), c.gateways)) bad.push(at + "gateways");
              }
              const s = c.slime; n++; if (fnv(e.slime({ seed, version, cx: s.cx, cz: s.cz, w: s.w, h: s.h })) !== s.fnv) bad.push(at + "slime");
            }
            for (const v in G.tables) { n++; if (!same(e.biomeTable(v).map((b) => [b.id, b.key, b.cubiomes]), G.tables[v])) bad.push("table " + v); }
            return { n, bad };
        """, os.path.join(ROOT, "tests", "seedmap_golden.json"))
        self.assertEqual(bad["bad"], [])
        self.assertGreater(bad["n"], 600)

    def test_the_reference_covers_every_version_dimension_and_kind(self):
        with open(os.path.join(ROOT, "tests", "seedmap_golden.json"), encoding="utf-8") as f:
            golden = json.load(f)
        cases = golden["cases"]
        self.assertEqual({c["version"] for c in cases}, {"1.18.2", "1.19.4", "1.20.1", "1.21.4"})
        self.assertEqual({b["dim"] for c in cases for b in c["biomes"]}, {"over", "nether", "end"})
        self.assertEqual({b["scale"] for c in cases for b in c["biomes"]}, {1, 4, 16, 64, 256})
        full = [c for c in cases if "structures" in c]
        self.assertGreaterEqual(len(full), 12)
        for kind in ("village", "desert_pyramid", "jungle_temple", "swamp_hut", "igloo", "monument", "mansion", "ruined_portal",
                     "ancient_city", "ruined_portal_nether", "fortress", "bastion", "end_city"):
            self.assertTrue(any(c["structures"][kind] for c in full), kind)     # each kind is found somewhere
        self.assertTrue(all(c["structures"]["ancient_city"] == [] for c in full if c["version"] == "1.18.2"))   # 1.19 added them
        self.assertTrue(any(len(c["strongholds"]) == 256 for c in full))        # one world with all 128
        self.assertIn([186, "pale_garden", 0x696d95], golden["tables"]["1.21.4"])

    def test_slime_chunks_follow_the_games_rule(self):
        seeds = [0, 1, -1, 601361555, -4172144997902289642, 2**63 - 1, -2**63]
        got = node(r"""
            return JSON.parse(process.argv[2]).map((s) => Array.from(e.slime({ seed: BigInt(s), version: "1.20.1", cx: -37, cz: 1234, w: 50, h: 40 })));
        """, json.dumps([str(s) for s in seeds]))
        for seed, bits in zip(seeds, got):
            want = [1 if java_slime(seed, -37 + i, 1234 + j) else 0 for j in range(40) for i in range(50)]
            self.assertEqual(bits, want, seed)
            self.assertTrue(100 < sum(bits) < 320, seed)       # one chunk in ten, give or take

    def test_slime_chunks_do_not_depend_on_the_version(self):
        got = node(r"""
            return E.VERSIONS.map((v) => fnv(e.slime({ seed: 987654321n, version: v.id, cx: 0, cz: 0, w: 64, h: 64 })));
        """)
        self.assertEqual(len(set(got)), 1)

    def test_a_typed_seed_is_read_the_way_the_game_reads_it(self):
        words = ["friendly-llama", "Glacier", "a", "hello world", "  padded  ", "ünïcödé", "日本語", "\U0001F600 smile", "0x10", "1e5", "--5",
                 "12 34", "9223372036854775808", "-9223372036854775809", "123456789012345678901234567890", "+", "-"]
        numbers = {"0": 0, "-0": 0, "42": 42, "+7": 7, "-17": -17, " 99 ": 99, "007": 7, "9223372036854775807": 2**63 - 1,
                   "-9223372036854775808": -2**63}
        got = node(r"""
            return JSON.parse(process.argv[2]).map((t) => { const s = E.parseSeed(t); return s === null ? null : String(s); });
        """, json.dumps(words + list(numbers) + ["", "   ", "\t"]))
        for text, seed in zip(words, got):
            self.assertEqual(seed, str(java_hash(text.strip())), text)
        for (text, want), seed in zip(numbers.items(), got[len(words):]):
            self.assertEqual(seed, str(want), text)
        self.assertEqual(got[-3:], [None, None, None])          # an empty box is no seed at all
        # the edges of Java's own rules: trim() takes only what is at or below a space, and parseLong()
        # takes digits of any script and any number of leading zeros
        exact = {"0000000000000000000012": 12, "-000000000000000000000000000007": -7, "\u0663": 3, "\uff19\uff10": 90,
                 "-\u0967\u0968": -12, "\x015\x01": 5, "\x00\x1f 8 \x1f": 8, "\u00a05": java_hash("\u00a05"), "5\u3000": java_hash("5\u3000"),
                 "\ufeff5": java_hash("\ufeff5"), "\U0001D7D9": java_hash("\U0001D7D9"), "1\x012": java_hash("1\x012"),
                 "\uff19" * 19: java_hash("\uff19" * 19), "9" * 30000: java_hash("9" * 30000), "\x01": None, "0": 0}
        got = node(r"""
            return JSON.parse(process.argv[2]).map((t) => { const s = E.parseSeed(t); return s === null ? null : String(s); });
        """, json.dumps(list(exact)))
        for (text, want), seed in zip(exact.items(), got):
            self.assertEqual(seed, None if want is None else str(want), repr(text[:24]))
        self.assertEqual(java_hash("friendly-llama"), 601361555)

    def test_strongholds_start_with_three_in_the_first_ring(self):
        for version in ("1.18.2", "1.20.1", "1.21.4"):
            xz = node(r"""return Array.from(e.strongholds({ seed: -4172144997902289642n, version: process.argv[2], count: 3 }));""", version)
            points = list(zip(xz[0::2], xz[1::2]))
            self.assertEqual(len(points), 3)
            for x, z in points:
                self.assertTrue(1280 - 200 <= math.hypot(x, z) <= 2816 + 200, (version, x, z))
                self.assertEqual((x % 16, z % 16), (4, 4))       # the stairs: block 4, 4 of the chunk
            angles = sorted(math.atan2(z, x) for x, z in points)
            gaps = [angles[1] - angles[0], angles[2] - angles[1], angles[0] + 2 * math.pi - angles[2]]
            for gap in gaps:
                self.assertAlmostEqual(gap, 2 * math.pi / 3, delta=0.45)   # spread evenly round the origin

    def test_every_call_stands_alone(self):
        # The module keeps one world at a time; the wrapper must hide that completely.
        got = node(r"""
            const A = { seed: 11n, version: "1.20.1" }, B = { seed: -12n, version: "1.18.2" };
            const q = (w) => [fnv(e.biomes({ ...w, dim: "over", scale: 4, x: -30, z: 10, w: 40, h: 40 })), fnv(e.biomes({ ...w, dim: "nether", scale: 4, x: 0, z: 0, w: 40, h: 40 })),
              Array.from(e.structures({ ...w, kind: "village", x0: -3000, z0: -3000, x1: 3000, z1: 3000 })), Array.from(e.strongholds({ ...w, count: 3 })),
              Array.from(e.strongholds({ ...w, count: 9 })).slice(0, 6), fnv(e.slime({ ...w, cx: 0, cz: 0, w: 20, h: 20 }))];
            const a1 = q(A), b1 = q(B), a2 = q(A), b2 = q(B);
            const mixed = [e.strongholds({ ...A, count: 2 }), e.strongholds({ ...B, count: 2 }), e.strongholds({ ...A, count: 3 })].map((x) => Array.from(x));
            return { same: JSON.stringify(a1) === JSON.stringify(a2) && JSON.stringify(b1) === JSON.stringify(b2), differ: JSON.stringify(a1) !== JSON.stringify(b1),
              first: JSON.stringify(a1[3]) === JSON.stringify(a1[4]), mixed: JSON.stringify(mixed[2]) === JSON.stringify(a1[3]) && JSON.stringify(mixed[0]) === JSON.stringify(a1[3].slice(0, 4)) };
        """)
        self.assertEqual(got, {"same": True, "differ": True, "first": True, "mixed": True})

    def test_a_big_rectangle_is_the_sum_of_its_parts(self):
        got = node(r"""
            const w = { seed: 5n, version: "1.20.1", kind: "ruined_portal" }, key = (a) => { const s = []; for (let i = 0; i < a.length; i += 2) s.push(a[i] + "," + a[i + 1]); return s.sort(); };
            const whole = key(e.structures({ ...w, x0: -30000, z0: -30000, x1: 29999, z1: 29999 }));       // more regions than one call takes
            let parts = [];
            for (let x = -30000; x < 30000; x += 10000) for (let z = -30000; z < 30000; z += 10000) parts = parts.concat(key(e.structures({ ...w, x0: x, z0: z, x1: x + 9999, z1: z + 9999 })));
            return { n: whole.length, same: JSON.stringify(whole) === JSON.stringify(parts.sort()), unique: new Set(whole).size === whole.length };
        """)
        self.assertEqual((got["same"], got["unique"]), (True, True))
        self.assertGreater(got["n"], 5000)

    def test_a_structure_only_shows_where_and_when_it_exists(self):
        got = node(r"""
            const box = { x0: -8000, z0: -8000, x1: 8000, z1: 8000 }, n = (version, kind) => e.structures({ seed: 3n, version, kind, ...box }).length / 2;
            return { city118: n("1.18.2", "ancient_city"), city119: n("1.19.4", "ancient_city"), kinds: Object.keys(E.KINDS).length,
              every: Object.keys(E.KINDS).filter((k) => E.KINDS[k].each !== "chunk").every((k) => n("1.21.4", k) > 0),
              small: Object.keys(E.KINDS).filter((k) => E.KINDS[k].each === "chunk").map((k) => [k, e.structures({ seed: 3n, version: "1.21.4", kind: k, x0: -1500, z0: -1500, x1: 1500, z1: 1500 }).length / 2]),
              trail119: n("1.19.4", "trail_ruins"), trail120: n("1.20.1", "trail_ruins"), trial120: n("1.20.1", "trial_chambers"), trial121: n("1.21.4", "trial_chambers"),
              inside: Array.from(e.structures({ seed: 3n, version: "1.20.1", kind: "village", x0: -500, z0: 100, x1: 900, z1: 1500 })) };
        """)
        self.assertEqual(got["city118"], 0)
        self.assertGreater(got["city119"], 0)
        self.assertEqual((got["kinds"], got["every"]), (24, True))
        self.assertEqual([k for k, _ in got["small"]], ["treasure", "mineshaft", "desert_well", "geode", "end_gateway"])
        counts = dict(got["small"])
        self.assertGreater(counts["mineshaft"], 20)
        self.assertGreater(counts["geode"], 500)
        self.assertEqual((got["trail119"], got["trial120"]), (0, 0))               # each only from the version that added it
        self.assertGreater(got["trail120"], 0)
        self.assertGreater(got["trial121"], 0)
        self.assertTrue(got["inside"])
        for x, z in zip(got["inside"][0::2], got["inside"][1::2]):
            self.assertTrue(-500 <= x <= 900 and 100 <= z <= 1500, (x, z))

    def test_nearest_structure_is_really_the_nearest(self):
        got = node(r"""
            const out = [], seed = 601361555n;
            for (const [version, kind, x, z, reach] of [["1.20.1", "village", 100, -200, 6000], ["1.21.4", "trial_chambers", -3000, 4100, 4000],
                ["1.20.1", "mansion", 0, 0, 12000], ["1.20.1", "geode", 777, -333, 700], ["1.20.1", "mineshaft", -50, 60, 1400],
                ["1.20.1", "end_ship", 2000, 2000, 6000], ["1.20.1", "fortress", 10, 10, 3000], ["1.18.2", "outpost", 5000, -5000, 9000]]) {
              const got = Array.from(e.nearestStructure({ seed, version, kind, x, z }));
              const all = e.structures({ seed, version, kind, x0: x - reach, z0: z - reach, x1: x + reach, z1: z + reach });
              let best = Infinity; for (let i = 0; i < all.length; i += 2) best = Math.min(best, Math.hypot(all[i] - x, all[i + 1] - z));
              out.push([kind, got.length === 2 ? Math.hypot(got[0] - x, got[1] - z) : -1, best, reach]);
            }
            const sh = Array.from(e.nearestStructure({ seed, version: "1.20.1", kind: "stronghold", x: 0, z: 0 })), first = Array.from(e.strongholds({ seed, version: "1.20.1", count: 3 }));
            return { out, sh, first, none: Array.from(e.nearestStructure({ seed, version: "1.18.2", kind: "ancient_city", x: 0, z: 0 })),
                     spawn: Array.from(e.spawn({ seed, version: "1.20.1" })), gates: Array.from(e.endGateways({ seed, version: "1.20.1" })) };
        """)
        for kind, found, best, reach in got["out"]:
            self.assertLess(best, reach, kind)                    # the check itself saw one
            self.assertAlmostEqual(found, best, places=6, msg=kind)
        self.assertIn(tuple(got["sh"]), list(zip(got["first"][0::2], got["first"][1::2])))
        self.assertEqual(got["none"], [])                         # a version without it: nothing, and no error
        self.assertEqual(len(got["spawn"]), 2)
        self.assertLess(math.hypot(*got["spawn"]), 3000)
        gates = got["gates"]
        self.assertEqual(len(gates), 80)
        self.assertEqual(len({(gates[i], gates[i + 1]) for i in range(0, 80, 4)}), 20)
        for i in range(0, 80, 4):
            self.assertTrue(90 <= math.hypot(gates[i], gates[i + 1]) <= 100, gates[i:i + 2])        # the ring round the main island
            self.assertTrue(700 <= math.hypot(gates[i + 2], gates[i + 3]) <= 1400, gates[i + 2:i + 4])  # out among the outer islands

    def test_treasure_and_end_ships_are_where_you_would_dig_and_land(self):
        """Known places for a known seed ("friendly-llama", 1.20.1), checked by a reviewer against cubiomes itself."""
        got = node(r"""
            const seed = 601361555n, version = "1.20.1", box = { x0: -3000, z0: -3000, x1: 3000, z1: 3000 };
            return { treasure: Array.from(e.structures({ seed, version, kind: "treasure", x0: -1500, z0: -1500, x1: 1500, z1: 1500 })),
                     near: Array.from(e.nearestStructure({ seed, version, kind: "treasure", x: 100, z: -200 })),
                     shafts: Array.from(e.structures({ seed, version, kind: "mineshaft", x0: -600, z0: -600, x1: 600, z1: 600 })),
                     ships: Array.from(e.structures({ seed, version, kind: "end_ship", ...box })), cities: Array.from(e.structures({ seed, version, kind: "end_city", x0: -3200, z0: -3200, x1: 3200, z1: 3200 })) };
        """)
        self.assertGreater(len(got["treasure"]), 4)
        self.assertTrue(all(v % 16 == 9 for v in got["treasure"]), got["treasure"])       # the chest: block 9, 9 of its chunk
        self.assertEqual(got["near"], [1097, -1175])
        self.assertTrue(all(v % 16 == 8 for v in got["shafts"]))                           # a mineshaft: only its chunk is known
        ships, cities = list(zip(got["ships"][0::2], got["ships"][1::2])), list(zip(got["cities"][0::2], got["cities"][1::2]))
        self.assertIn((1514, -2544), ships)                                                # the middle of that ship, not its corner (1528, -2550)
        self.assertNotIn((1528, -2550), ships)
        self.assertEqual(len(ships), 24)
        for x, z in ships:                                                                 # every ship hangs off a city
            self.assertLess(min(math.hypot(x - cx, z - cz) for cx, cz in cities), 160, (x, z))

    def test_nearest_biome_is_that_biome_and_near(self):
        got = node(r"""
            const seed = 601361555n, version = "1.21.4", t = e.biomeTable(version), out = [];
            const at = (dim, x, z) => e.biomes({ seed, version, dim, scale: 4, x: Math.floor(x / 4), z: Math.floor(z / 4), w: 1, h: 1 })[0];
            for (const [dim, key, x, z] of [["over", "desert", 100, -200], ["over", "mushroom_fields", 0, 0], ["over", "cherry_grove", -4000, 900],
                ["over", "pale_garden", 0, 0], ["nether", "warped_forest", 30, 30], ["end", "end_highlands", 0, 0], ["over", "mangrove_swamp", 99, -201]]) {
              const b = t.find((q) => q.key === key), got = Array.from(e.nearestBiome({ seed, version, dim, biome: b.id, x, z }));
              // nothing of that biome nearer than what was found, looking closely (every 4 blocks) out to 512 blocks
              let nearer = Infinity; const d = got.length ? Math.hypot(got[0] - x, got[1] - z) : Infinity;
              const ids = e.biomes({ seed, version, dim, scale: 4, x: Math.floor(x / 4) - 128, z: Math.floor(z / 4) - 128, w: 256, h: 256 });
              for (let i = 0; i < ids.length; i++) if (ids[i] === b.id) nearer = Math.min(nearer, Math.hypot((Math.floor(x / 4) - 128 + i % 256) * 4 + 2 - x, (Math.floor(z / 4) - 128 + Math.floor(i / 256)) * 4 + 2 - z));
              out.push([key, got, got.length ? at(dim, got[0], got[1]) === b.id : null, d, nearer]);
            }
            const old = e.biomeTable("1.20.1"), flags = (v, key) => { const b = e.biomeTable(v).find((q) => q.key === key); return b && [b.dim, b.surface]; };
            return { out, pale120: flags("1.20.1", "pale_garden"), pale121: flags("1.21.4", "pale_garden"), dark: flags("1.21.4", "deep_dark"),
                     warped: flags("1.20.1", "warped_forest"), islands: flags("1.20.1", "small_end_islands"), cherry119: flags("1.19.4", "cherry_grove"),
                     surface: old.filter((b) => b.surface).length, all: old.length,
                     none: Array.from(e.nearestBiome({ seed, version, dim: "nether", biome: t.find((q) => q.key === "desert").id, x: 0, z: 0 })) };
        """)
        for key, where, right, d, nearer in got["out"]:
            self.assertEqual(len(where), 2, key)
            self.assertTrue(right, key)                            # the spot found really is in that biome
            self.assertLessEqual(d, (nearer if nearer is not None else float("inf")) + 6, key)
        self.assertEqual((got["pale120"], got["pale121"]), (["over", False], ["over", True]))
        self.assertEqual((got["dark"], got["warped"], got["islands"], got["cherry119"]), (["over", False], ["nether", True], ["end", True], ["over", False]))
        self.assertTrue(50 < got["surface"] < got["all"])
        self.assertEqual(got["none"], [])                         # not in that dimension: nothing, after a bounded search

    def test_bad_arguments_are_refused_before_anything_runs(self):
        got = node(r"""
            const ok = { seed: 1n, version: "1.20.1" }, B = { ...ok, dim: "over", scale: 4, x: 0, z: 0, w: 8, h: 8 };
            const bad = {
              seedNumber: () => e.biomes({ ...B, seed: 1 }), seedText: () => e.biomes({ ...B, seed: "1" }), seedBig: () => e.biomes({ ...B, seed: 1n << 63n }),
              version: () => e.biomes({ ...B, version: "1.17.1" }), versionProto: () => e.biomes({ ...B, version: "__proto__" }),
              dim: () => e.biomes({ ...B, dim: "sky" }), dimProto: () => e.biomes({ ...B, dim: "constructor" }),
              scale: () => e.biomes({ ...B, scale: 2 }), scale256nether: () => e.biomes({ ...B, dim: "nether", scale: 256 }),
              wide: () => e.biomes({ ...B, w: 257 }), zero: () => e.biomes({ ...B, h: 0 }), float: () => e.biomes({ ...B, x: 1.5 }), nan: () => e.biomes({ ...B, z: NaN }),
              far: () => e.biomes({ ...B, x: 30000001 }), text: () => e.biomes({ ...B, w: "8" }),
              kind: () => e.structures({ ...ok, kind: "nope", x0: 0, z0: 0, x1: 1, z1: 1 }), kindProto: () => e.structures({ ...ok, kind: "toString", x0: 0, z0: 0, x1: 1, z1: 1 }),
              backwards: () => e.structures({ ...ok, kind: "village", x0: 10, z0: 0, x1: 0, z1: 1 }), outside: () => e.structures({ ...ok, kind: "village", x0: 0, z0: 0, x1: 30000001, z1: 1 }),
              none: () => e.strongholds({ ...ok, count: 0 }), many: () => e.strongholds({ ...ok, count: 129 }),
              slimeWide: () => e.slime({ ...ok, cx: 0, cz: 0, w: 300, h: 1 }), slimeFar: () => e.slime({ ...ok, cx: 1875001, cz: 0, w: 1, h: 1 }),
              table: () => e.biomeTable("9.9")
            };
            const out = {}; for (const k in bad) out[k] = refused(bad[k]);
            out.stillWorks = e.biomes(B).length === 64 && e.biomes({ ...B, x: 7500000 - 8, z: -7500000 }).length === 64;      // right up to the world border
            return out;
        """)
        self.assertEqual({k for k, v in got.items() if not v}, set())

    def test_biome_table(self):
        got = node(r"""return { t: e.biomeTable("1.20.1"), again: e.biomeTable("1.20.1") === e.biomeTable("1.20.1") };""")
        table = {b["key"]: b for b in got["t"]}
        self.assertTrue(got["again"])
        for key, name in (("plains", "Plains"), ("old_growth_birch_forest", "Old growth birch forest"), ("nether_wastes", "Nether wastes"),
                          ("the_end", "The end"), ("mangrove_swamp", "Mangrove swamp"), ("cherry_grove", "Cherry grove")):
            self.assertEqual(table[key]["name"], name)
        for b in got["t"]:
            self.assertRegex(b["key"], r"^[a-z0-9_]{1,63}$")
            self.assertTrue(len(b["color"]) == 3 and all(isinstance(c, int) and 0 <= c <= 255 for c in b["color"]), b)
            self.assertTrue(0 <= b["id"] < 255)
        # the page's own colours for everything that can turn up on the map, cubiomes' for the rest
        palette = re.search(r"const PALETTE = \{(.*?)\n  \};", read("seedmap", "engine.js"), re.S).group(1)
        ours = dict(re.findall(r'([a-z_]+): "([0-9a-f]{6})"', palette))
        self.assertGreater(len(ours), 60)
        self.assertLessEqual(set(ours), set(table))                                  # every colour is for a real biome name
        self.assertEqual(table["desert"]["color"], [0xcd, 0xbf, 0x7e])
        self.assertEqual(table["desert"]["cubiomes"], 0xfa9418)

    def test_what_the_page_offers(self):
        got = node(r"""return { versions: E.VERSIONS, dims: E.DIMS, kinds: E.KINDS, abi: E.ABI };""")
        self.assertEqual([v["id"] for v in got["versions"]], ["1.21.4", "1.20.1", "1.19.4", "1.18.2"])
        self.assertEqual(got["dims"], ["over", "nether", "end"])
        self.assertEqual(sorted(k["n"] for k in got["kinds"].values()), list(range(1, 25)))
        with open(os.path.join(ROOT, "scripts", "seedmap", "seedmap.c"), encoding="utf-8") as f:
            c = f.read()
        self.assertIn(f"#define SM_ABI {got['abi']}\n", c)
        order = re.search(r"enum \{\s*SM_VILLAGE = 1,(.*?)SM_KINDS", c, re.S).group(1)
        names = ["village"] + [n.strip()[3:].lower() for n in order.split(",") if n.strip()]
        self.assertEqual(names, [k for k, v in sorted(got["kinds"].items(), key=lambda kv: kv[1]["n"])])   # the same numbers on both sides


class Build(unittest.TestCase):
    """The .wasm in the repo is a build product: pinned sources in, a checksummed file out."""

    def test_the_committed_files_are_the_ones_the_checksums_name(self):
        sums = dict(reversed(line.split()) for line in read("seedmap", "SHA256SUMS").splitlines())
        self.assertEqual(set(sums), {"cubiomes.wasm", "LICENSE-cubiomes.txt"})
        for name, want in sums.items():
            self.assertEqual(hashlib.sha256(read("seedmap", name, binary=True)).hexdigest(), want, name)

    def test_everything_that_goes_in_is_pinned(self):
        with open(BUILD, encoding="utf-8") as f:
            sh = f.read()
        self.assertRegex(sh, r'\nCUBIOMES_REPO="https://github\.com/Cubitect/cubiomes\.git"\n')
        self.assertRegex(sh, r'\nCUBIOMES_COMMIT="[0-9a-f]{40}"')
        for arch in ("AMD64", "ARM64"):
            self.assertRegex(sh, rf'\nEMSDK_{arch}="emscripten/emsdk@sha256:[0-9a-f]{{64}}"')
        self.assertIn('rev-parse FETCH_HEAD)" = "$CUBIOMES_COMMIT"', sh)      # the fetched source is the pinned one
        self.assertIn("docker run --rm --network none", sh)                   # compiling can't download anything
        self.assertIn('"$IMAGE"', sh)
        self.assertNotRegex(sh, r"curl|wget|npm |pip ")
        self.assertNotRegex(sh, r"emsdk:[a-z0-9.-]+[\"\s]")                   # never by tag
        for flag in ("-fwrapv", "-ffp-contract=off", "-fno-fast-math", "-sSTANDALONE_WASM=1", "--no-entry"):
            self.assertIn(flag, sh, flag)

    def test_licence_and_credit(self):
        text = read("seedmap", "LICENSE-cubiomes.txt")
        self.assertIn("MIT License", text)
        self.assertIn("Copyright (c) 2020 Cubitect", text)
        self.assertIn("Permission is hereby granted, free of charge", text)
        page = read("seed.html")
        self.assertIn('<b>cubiomes</b> (Cubitect, <a href="/static/seedmap/LICENSE-cubiomes.txt"', page)   # credited where it is used
        self.assertIn("MIT, Copyright (c) 2020 Cubitect", read("seedmap", "engine.js"))
        with open(os.path.join(ROOT, "docs", "SEED-VIEWER.md"), encoding="utf-8") as f:
            doc = f.read()
        self.assertIn("github.com/Cubitect/cubiomes", doc)
        self.assertIn("MIT licence", doc)
        with open(BUILD, encoding="utf-8") as f:
            commit = re.search(r'CUBIOMES_COMMIT="([0-9a-f]{40})"', f.read()).group(1)
        self.assertIn(commit, doc)                                            # the write-up names the commit that is built
        with open(os.path.join(ROOT, "README.md"), encoding="utf-8") as f:
            self.assertIn("docs/SEED-VIEWER.md", f.read())

    @unittest.skipUnless(NODE, "node is not installed")
    def test_the_module_can_reach_nothing_but_five_hooks(self):
        script = ('const m = new WebAssembly.Module(require("fs").readFileSync(process.argv[1]));'
                  "console.log(JSON.stringify({ i: WebAssembly.Module.imports(m), e: WebAssembly.Module.exports(m) }));")
        got = json.loads(subprocess.run([NODE, "-e", script, os.path.join(SEEDMAP, "cubiomes.wasm")], capture_output=True, text=True,
                                        check=True, timeout=60).stdout)
        imports = sorted((i["module"], i["name"], i["kind"]) for i in got["i"])
        self.assertEqual(imports, [("env", "emscripten_notify_memory_growth", "function"),
                                   ("wasi_snapshot_preview1", "fd_close", "function"), ("wasi_snapshot_preview1", "fd_seek", "function"),
                                   ("wasi_snapshot_preview1", "fd_write", "function"), ("wasi_snapshot_preview1", "proc_exit", "function")])
        # and engine.js gives it exactly those, none of which opens, reads or sends anything
        engine = read("seedmap", "engine.js")
        hooks = engine[engine.index("const wasi = {"):engine.index("const module = ")]
        for name in ("fd_write", "fd_close", "fd_seek", "proc_exit", "emscripten_notify_memory_growth"):
            self.assertIn(name + ": function", hooks)
        for banned in ("fetch", "XMLHttpRequest", "WebSocket", "console.", "postMessage", "localStorage", "document", "require("):
            self.assertNotIn(banned, hooks, banned)
        with open(BUILD, encoding="utf-8") as f:
            listed = re.search(r'\nEXPORTS="([^"]+)"', f.read()).group(1).split(",")
        ours = sorted(e["name"] for e in got["e"] if e["name"].startswith("sm_"))
        self.assertEqual(ours, sorted(n[1:] for n in listed))
        self.assertEqual(ours, sorted(set(re.findall(r"\bx\.(sm_[a-z_]+)\(", engine))))          # engine.js uses every one, and no other


class Page(unittest.TestCase):
    def setUp(self):
        self.main = load_main()

    def get(self, path="/seed", **kw):
        return self.main.page(FakeRequest("GET", path, **kw))

    def test_a_seed_in_the_path_is_sent_on_to_the_page_after_the_hash(self):
        """/seed/<seed> is what people try. The answer is the one page, with the seed moved to where no server sees it."""
        for typed, where in (("-3758564597907581668", "/seed#seed=-3758564597907581668"), ("friendly-llama/", "/seed#seed=friendly-llama"),
                             ("a b&v=x#y", "/seed#seed=a%20b%26v%3Dx%23y"), ("x\r\nSet-Cookie: a=b", "/seed#seed=x%0D%0ASet-Cookie%3A%20a%3Db"),
                             ("//evil.example/", "/seed#seed=%2F%2Fevil.example"), ("\u65e5\u672c", "/seed#seed=%E6%97%A5%E6%9C%AC"),
                             ("9" * 64, "/seed#seed=" + "9" * 64), ("9" * 65, "/seed")):
            body, code, headers = self.get("/seed/" + typed)
            self.assertEqual((code, body, headers["Location"]), (302, "", where), typed)
            self.assertEqual((headers["Cache-Control"], headers["X-Robots-Tag"]), ("private, no-store", "noindex"))
            self.assertNotIn("Set-Cookie", headers)
        same = self.get("/seed/123", key="friend-token", gtoken="anything", cookies={"x": "y"})
        self.assertEqual(same, self.get("/seed/123"))                              # the same for everyone
        self.assertEqual(self.main.page(FakeRequest("POST", "/seed/123"))[1], 404)  # nothing to post to
        self.assertEqual(self.get("/seeds")[1], 404)
        self.assertEqual(self.get("/seed/")[1], 200)

    def test_public_static_and_the_same_for_everyone(self):
        body, code, headers = self.get()
        self.assertEqual((code, headers["Content-Type"]), (200, "text/html; charset=utf-8"))
        self.assertEqual(headers["Cache-Control"], "private, no-store")
        self.assertEqual(headers["X-Robots-Tag"], "noindex")
        self.assertEqual(self.get("/seed/")[0], body)
        for kw in ({"key": KEY}, {"key": "wrong"}, {"host": "milkbucket.web.app"}, {"cookies": {"__session": "s.x"}},
                   {"args": {"seed": "12345", "k": KEY}}, {"headers": {"X-Forwarded-Host": "evil.example"}}):
            self.assertEqual(self.get(**kw)[0], body, kw)
        for k, v in self.main.INDEX_HEADERS.items():
            if k != "Content-Security-Policy":
                self.assertEqual(headers[k], v, k)

    def test_only_get(self):
        for method in ("POST", "PUT", "DELETE"):
            body, code, headers = self.main.page(FakeRequest(method, "/seed", KEY, body={"seed": "1"}))
            self.assertEqual((code, headers["Allow"], body), (405, "GET, HEAD", self.main.WRONG_METHOD_PAGE), method)

    def test_webassembly_is_allowed_on_this_screen_and_its_worker_only(self):
        wasm = "script-src 'self' 'wasm-unsafe-eval'"
        self.assertNotIn("wasm", self.main.CSP)
        self.assertEqual(self.main.CSP_WASM, self.main.CSP.replace("script-src 'self'", wasm))
        self.assertEqual(self.get()[2]["Content-Security-Policy"], self.main.CSP_WASM)
        self.assertEqual(self.get("/static/seedmap/worker.js")[2]["Content-Security-Policy"], self.main.CSP_WASM)
        for path in ["/", "/privacy", "/nope", "/api/status"] + [p for p in self.main.STATIC if p != "/static/seedmap/worker.js"]:
            self.assertEqual(self.get(path)[2]["Content-Security-Policy"], self.main.CSP, path)
        # nothing else was loosened: no inline code, no eval, no outside host, no frames
        for part in ("default-src 'none'", "style-src 'self'", "connect-src 'self'", "base-uri 'none'", "form-action 'none'", "frame-ancestors 'none'"):
            self.assertIn(part, self.main.CSP_WASM)
        self.assertNotRegex(self.main.CSP_WASM, r"'unsafe-inline'|'unsafe-eval'[^-]|https?:|\*")

    def test_the_engine_files_are_served_versioned_and_typed(self):
        html = self.get()[0].decode()
        want = {"/static/seedmap/worker.js": "text/javascript; charset=utf-8", "/static/seedmap/engine.js": "text/javascript; charset=utf-8",
                "/static/seedmap/client.js": "text/javascript; charset=utf-8", "/static/seedmap/cubiomes.wasm": "application/wasm",
                "/static/seed.js": "text/javascript; charset=utf-8", "/static/mapview.js": "text/javascript; charset=utf-8", "/static/seed.css": "text/css; charset=utf-8",
                "/static/seedmap/LICENSE-cubiomes.txt": "text/plain; charset=utf-8"}
        refs = dict(re.findall(r'(?:href|src)="(/static/[^"?]+)\?v=([0-9a-f]{10})"', html))
        self.assertEqual(len(re.findall(r'(?:href|src)="/static/', html)), len(re.findall(r'(?:href|src)="/static/[^"?]+\?v=[0-9a-f]{10}"', html)))
        for path, ctype in want.items():
            self.assertEqual(refs.get(path), self.main.STATIC_VERSIONS[path], path)
            body, code, headers = self.get(path, args={"v": refs[path]})
            self.assertEqual((code, headers["Content-Type"], headers["Cache-Control"]), (200, ctype, "public, max-age=31536000, immutable"), path)
            self.assertEqual(headers["X-Content-Type-Options"], "nosniff")
        self.assertEqual(self.get("/static/seedmap/cubiomes.wasm")[0], read("seedmap", "cubiomes.wasm", binary=True))   # byte for byte
        self.assertEqual(self.get("/static/seedmap/cubiomes.wasm")[0][:4], b"\0asm")
        # the three addresses seed.js hands to the workers come from the page, so each carries its version
        for ident, path in (("seedmapWorker", "worker.js"), ("seedmapEngine", "engine.js"), ("seedmapWasm", "cubiomes.wasm")):
            self.assertRegex(html, rf'<link rel="seedmap-[a-z]+" id="{ident}" href="/static/seedmap/{re.escape(path)}\?v=[0-9a-f]{{10}}">')
        self.assertNotIn("/static/seedmap/SHA256SUMS", self.main.STATIC)        # a build record, not something to serve
        self.assertFalse([p for p in self.main.STATIC if p.startswith("/__/")])

    def test_the_page_is_inert_markup(self):
        html = read("seed.html")
        for banned in (" style=", "<iframe", "<form", "http://", "https://", "javascript:", "<script>", "data-key", "/api/"):
            self.assertNotIn(banned, html, banned)
        self.assertNotRegex(html, r"\son[a-z]+\s*=")                               # no event handler written into the markup
        self.assertEqual(re.findall(r"<script[^>]*>", html), ['<script src="/static/seedmap/engine.js" defer>', '<script src="/static/seedmap/client.js" defer>',
                                                              '<script src="/static/mapview.js" defer>', '<script src="/static/mappred.js" defer>',
                                                              '<script src="/static/controls.js" defer>',   # the page's own dropdown
                                                              '<script src="/static/seed.js" defer>'])
        self.assertIn('<meta name="robots" content="noindex,nofollow">', html)
        self.assertIn('<meta name="referrer" content="no-referrer">', html)
        # The two doors: each is a plain link with a fixed address, so neither can carry a seed.
        js = read("seed.js")
        self.assertIn('<a class="btn sm" id="backLink" href="/#map">World map</a>', html)
        self.assertEqual(re.findall(r'<a [^>]*href="([^"]*)"', html), ["/#map", "/static/seedmap/LICENSE-cubiomes.txt"])
        self.assertNotIn("backLink", js)                                             # and no code touches it
        # /#map: the main page opens its map once, after the first status, only if this visitor has the
        # button; the word is taken out of the address before the key is read, and nothing else is read from it.
        app = read("app.js")
        self.assertIn('let wantMap = location.hash === "#map";', app)
        self.assertLess(app.index('let wantMap = location.hash === "#map";'), app.index("const KEYS = keyKeeper({"))
        self.assertIn('if (wantMap && st) { wantMap = false; const b = $("mapBtn"); if (!b.classList.contains("hide") && !b.disabled && !$("mapScreen").classList.contains("on")) b.click(); }', app)
        self.assertEqual(app.count("wantMap"), 4)                                  # set, the address cleaned, used once
        self.assertEqual(read("index.html").count('href="/seed"'), 2)                # the title screen's corner link, the map's menu
        for made in ("/seed#", "/seed/", "seed="):                                    # nothing on the main page builds an address with a seed in it
            self.assertNotIn(made, read("map.js") + read("maptools.js") + read("app.js") + read("mappred.js"), made)
        self.assertEqual((html.count("<title>Seed map</title>"), html.count("Seed viewer"), html.count("seed viewer")), (1, 0, 0))
        # The seed box and the version are the first thing in the menu, not in the bar.
        bar, panel = html[html.index('<div class="mm-bar">'):html.index('<div class="mm-body">')], html[html.index('<aside class="mm-panel'):html.index("</aside>")]
        self.assertNotRegex(bar, r"<input|<select|<label")
        self.assertLess(panel.index('<div class="mm-seedform">'), panel.index('<div class="mm-ph">'))
        self.assertLess(panel.index('id="seedIn"'), panel.index('id="verSel"'))
        # The stamp names the seed as typed (as text), and says whose world this is not.
        self.assertIn('<p class="mm-stamp" id="stamp">Seed map · not your world</p>', html)
        self.assertIn('$("stamp").textContent = S.seed === null ? "Seed map \\u00b7 not your world" : "Seed map \\u00b7 " + S.text.trim() + " \\u00b7 not your world";', js)
        self.assertIn('<input class="inp" id="seedIn" maxlength="32" autocomplete="off"', html)
        self.assertIn("Not your server's world.", html)
        # the small print sits at the foot of the menu, after the layers, with the detail folded away
        self.assertLess(html.index('id="groups"'), html.index('<div class="mm-foot">'))
        self.assertRegex(html, r'(?s)<details class="mm-about">\s*<summary>Predicted from this seed by vanilla rules\. Not your server\'s world\..*?</summary>\s*<p>Slime chunks are exact and strongholds are close\. The other structures are predicted from the seed: a few may be missing')
        self.assertNotIn("would try to build", html)                                  # the owner found that wording confusing
        self.assertNotIn("Nothing you type", html)                                    # said once, in the privacy note
        with open(os.path.join(ROOT, "PRIVACY.md"), encoding="utf-8") as f:
            self.assertIn("A seed you type there is not sent to the server", f.read())
        self.assertNotIn("<details open", html)
        self.assertIn("Mods that change world generation are not modelled.", html)
        self.assertIn('<p class="mm-stamp" id="stamp">Seed map · not your world</p>', html)

    def test_the_screen_asks_the_server_for_nothing(self):
        """No API call, no key, no storage, nothing written into the address: a seed typed here stays in the tab,
        and there is no code path by which the server's own seed could arrive."""
        for name in OURS + ("controls.js",):   # (controls.js: the themed dropdown, shared with the start page)
            js = read(*name.split("/"))
            for banned in ("/api/", "X-Key", "XMLHttpRequest", "WebSocket", "EventSource", "sendBeacon", "localStorage", "sessionStorage",
                           "indexedDB", "document.cookie", "location.search", "location.assign", "location.replace", "pushState", "http://", "https://",
                           "innerHTML", "outerHTML", "insertAdjacentHTML", "document.write", "eval(", "new Function", "import("):
                self.assertNotIn(banned, js, (name, banned))
        # The address: only the screen reads it, only the part after "#" (which no server is ever sent),
        # and the one thing it writes back is the bare path, to take a seed that came in a link out again.
        for name in OURS:
            js = read(*name.split("/"))
            here = name == "seed.js"
            self.assertEqual((name, js.count("location.hash"), js.count("history.")), (name, 1 if here else 0, 1 if here else 0))
        self.assertIn('window.history.replaceState(null, "", window.location.pathname)', read("seed.js"))
        # one fetch in the whole screen: the worker loading the engine's own file, from this origin only
        self.assertEqual({n: read(*n.split("/")).count("fetch(") for n in OURS},
                         {"seed.js": 0, "mapview.js": 0, "mappred.js": 0, "seedmap/engine.js": 0, "seedmap/client.js": 0, "seedmap/worker.js": 1})
        worker = read("seedmap", "worker.js")
        self.assertIn('const res = await fetch(own(a.wasm), { credentials: "omit", redirect: "error" });', worker)
        self.assertIn('if (u.origin !== self.location.origin || u.pathname.indexOf("/static/seedmap/") !== 0) throw', worker)
        self.assertIn("importScripts(own(a.engine));", worker)
        self.assertEqual(worker.count("importScripts("), 1)
        # the server side has nothing to give either: the page is a fixed file, read once
        with open(os.path.join(ROOT, "functions", "main.py"), encoding="utf-8") as f:
            main_py = f.read()
        self.assertIn('    if get and path == "/seed":      # public: the same for everyone, no key, and it asks the server nothing\n'
                      "        return SEED_HTML, 200, dict(SEED_HEADERS)\n", main_py)
        # The one seed endpoint is the World map's (a world whose owner allows spoilers, tests/test_mapseed.py):
        # nothing of this screen names it, and it takes nothing in, so a seed typed here has nowhere to go.
        self.assertEqual([p for _, p in self.main.ROUTES if "seed" in p], ["/api/map/seed"])
        self.assertNotIn(("POST", "/api/map/seed"), self.main.ROUTES)
        for name in list(OURS) + ["seed.html"]:
            self.assertNotIn("/api/", read(*name.split("/")), name)

    def test_what_is_not_built_is_written_down(self):
        with open(os.path.join(ROOT, "docs", "ROADMAP.md"), encoding="utf-8") as f:
            roadmap = f.read()
        for missing in ("Fossils", "height shading", "Bedrock Edition", "before 1.18", "Cave biomes", "Structure details"):
            self.assertIn(missing, roadmap)
        with open(os.path.join(ROOT, "README.md"), encoding="utf-8") as f:
            self.assertIn("docs/ROADMAP.md", f.read())
        with open(os.path.join(ROOT, "PRIVACY.md"), encoding="utf-8") as f:
            note = f.read()
        self.assertIn("## The Seed map and predictions on the World map", note)
        self.assertNotIn("seed viewer", note.lower())
        for said in ("carry no seed either way", "the Seed map is told nothing about this server's world", 'only for a world whose owner has switched on "Allow spoilers on the map"',
                     "holds it only while the page is open", "keeps just the names of the layers you ticked"):
            self.assertIn(said, note)
        self.assertIn("works out its maps in your browser", note)
        with open(os.path.join(ROOT, "functions", "privacy.html"), encoding="utf-8") as f:
            self.assertIn(">The Seed map and predictions on the World map</h", f.read())

    def test_layers_and_toggles_match_the_design(self):
        js, css, pred = read("seed.js"), read("seed.css"), read("mappred.js")
        # The predicted layers and their icons are mappred.js (the World map offers the same ones to a
        # world that allows spoilers); the chunk grid, this screen's own tool, is added last.
        self.assertIn('const LAYERS = MAP_PRED_LAYERS.concat([{ id: "grid", group: "tool", label: "Chunk grid", col: "#cfcfcf", dims: DIMS }]);', js)
        self.assertIn('const ICON = Object.assign({ grid: ["..#..#.", "#######", "..#..#.", "..#..#.", "#######", "..#..#.", "..#..#."] }, MAP_PRED_ICON);', js)
        ids = re.findall(r'\{ id: "([a-z]+)", group: "(pred|ocean|under|tool)", label: "([^"]+)"', pred + js)
        self.assertEqual([i[0] for i in ids], ["biomes", "spawn", "village", "stronghold", "temple", "monument", "mansion", "rportal", "outpost", "trail",
                                               "well", "slime", "shipwreck", "oceanruin", "treasure", "city", "trial", "mineshaft", "geode",
                                               "fortress", "bastion", "endcity", "ship", "gateway", "grid"])
        self.assertEqual(ids[-1], ("grid", "tool", "Chunk grid"))
        self.assertEqual(len(ids), (pred + js).count("{ id: \""))
        # the map is not flooded: the many small things start switched off, in their own folded groups
        on = set(re.search(r"on: new Set\(\[([^\]]*)\]\)", js).group(1).replace('"', "").split(", "))
        self.assertEqual(on, {"biomes", "spawn", "village", "stronghold", "temple", "monument", "outpost", "rportal", "fortress", "bastion", "endcity", "ship"})
        self.assertIn("open: { pred: true, ocean: false, under: false, tool: true }", js)
        for layer, group, _ in ids:                                                   # every layer has its own icon
            self.assertRegex(pred + js, r'(\n  |\{ )%s: \["[.#]{7}"(, "[.#]{7}"){6}\]' % layer)
        # every structure kind the engine has is on some layer, and no layer names a kind it lacks
        kinds = set(re.findall(r'^    ([a-z_]+): \{ n: \d+', read("seedmap", "engine.js"), re.M))
        used = set(re.findall(r'"([a-z_]+)"', " ".join(re.findall(r"kinds: \{([^}]*)\}", pred))))
        self.assertEqual(used, kinds)
        self.assertIn('text: "", seed: null, version: "1.20.1", dim: "over"', js)      # it opens on an empty box: no example to take for a world
        self.assertIn('const GROUPS = [["pred", "Predicted from this seed"], ["ocean", "Ocean"], ["under", "Underground"], ["tool", "Tools"]];', js)
        # a switched-on toggle reads as pressed: the bevel flips, the label lights
        self.assertIn('.btn[aria-pressed="true"], .mm-menubtn[aria-expanded="true"] { color: var(--sel); box-shadow: inset 0 0 0 2px var(--sel), '
                      "inset -4px -4px 0 rgba(255,255,255,.2), inset 4px 4px 0 rgba(0,0,0,.4); }", css)
        self.assertIn('.mm-row[aria-checked="true"] .mm-box { background: var(--sel);', css)
        self.assertIn('row.setAttribute("role", "switch"); row.setAttribute("aria-checked", S.on.has(l.id) ? "true" : "false");', js)
        for texture in ("--tex-planks: url(/static/textures/oak_planks.png)", "--tex-dirt: url(/static/textures/dirt.png)", '"Press Start 2P"'):
            self.assertIn(texture, css)
        self.assertNotRegex(css, r"url\((?!/static/)")                                # only the page's own files
        self.assertIn('document.documentElement.style.setProperty("--tex-stone"', js)   # our own stone, drawn here

    def test_the_title_screen_links_to_it(self):
        html, css = read("index.html"), read("app.css")
        self.assertIn('<a class="corner seedlink" href="/seed">Seed map</a>', html)
        self.assertNotIn("Seed viewer", html)
        self.assertIn("pointer-events: auto", re.search(r"\.corner\.seedlink \{([^}]*)\}", css).group(1))
        nav = html[html.index('<nav class="menu-stack"'):html.index("</nav>")]
        self.assertNotIn("seed", nav.lower())                                        # HOW TO JOIN stays the one wide button


if __name__ == "__main__":
    unittest.main()
