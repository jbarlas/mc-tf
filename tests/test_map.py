"""scripts/mc-map/mc-map.py: the save reader and the map renderer, on a made-up world (tests/mapworld.py).

mc-map needs numpy; without it every test here is skipped."""

import contextlib
import gzip
import io
import json
import os
import random
import re
import struct
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import zlib
from unittest import mock

import mapworld
from helpers import FUNCTIONS, HAVE_NUMPY, ROOT, load_map
from mapworld import I, IA, LA, B, L

if FUNCTIONS not in sys.path:
    sys.path.insert(0, FUNCTIONS)
import maps  # noqa: E402 - the page's side (pure logic): it reads the heights the renderer writes

NEEDS_NUMPY = unittest.skipUnless(HAVE_NUMPY, "numpy is not installed (mc-map needs it)")
SEED = b"1234567890123"            # mapworld.level_dat's seed, as text
SEED_BIN = struct.pack(">q", 1234567890123)
SCRIPT = os.path.join(ROOT, "scripts", "mc-map", "mc-map.py")
GRASS, SAND, WATER = (111, 165, 68), (219, 207, 163), (58, 94, 190)
LAVA, NETHERRACK, END_STONE = (217, 112, 42), (110, 42, 42), (219, 222, 158)


def quiet(_msg):
    pass


def all_files(folder):
    """{relative name: bytes} of every file under a folder."""
    out = {}
    for root, _, names in os.walk(folder):
        for n in names:
            p = os.path.join(root, n)
            with open(p, "rb") as f:
                out[os.path.relpath(p, folder).replace(os.sep, "/")] = f.read()
    return out


def png_check(data):
    """(width, height, bit depth, colour type, raw length) of a PNG, read without mc-map's own
    reader: every chunk's CRC must be right and the pixel data must inflate."""
    assert data[:8] == b"\x89PNG\r\n\x1a\n", "not a PNG"
    pos, idat, kinds, head = 8, b"", [], None
    while pos < len(data):
        n, kind = struct.unpack_from(">I4s", data, pos)
        body = data[pos + 8:pos + 8 + n]
        assert struct.unpack_from(">I", data, pos + 8 + n)[0] == zlib.crc32(kind + body), "bad chunk CRC"
        kinds.append(kind)
        if kind == b"IHDR":
            head = struct.unpack(">IIBBBBB", body)
        if kind == b"IDAT":
            idat += body
        pos += 12 + n
    assert kinds[0] == b"IHDR" and kinds[-1] == b"IEND" and pos == len(data)
    return head[0], head[1], head[2], head[3], len(zlib.decompress(idat))


def set_header(buf, x, z, sector, count):
    struct.pack_into(">I", buf, 4 * (x + z * 32), (sector << 8) | count)


def chunk_offset(buf, x, z):
    return (struct.unpack_from(">I", buf, 4 * (x + z * 32))[0] >> 8) * 4096


@NEEDS_NUMPY
class Nbt(unittest.TestCase):
    """The selective NBT reader: it builds what the spec names and steps over the rest."""

    @classmethod
    def setUpClass(cls):
        cls.m = load_map()

    def raises(self, doc, spec=True):
        with self.assertRaises(self.m.NBT_ERRORS):
            self.m.nbt_load(doc, spec)

    def test_reads_only_what_the_spec_names(self):
        doc = mapworld.nbt({
            "keep": I(5), "drop": "secret", "long": L(-7), "byte": B(3),
            "deep": {"a": I(1), "b": "no", "c": {"d": I(2)}},
            "list": [{"Name": "one", "Properties": {"x": "y"}}, {"Name": "two"}],
            "bytes": b"\x01\x02", "ints": IA([1, -2]), "longs": LA([3, 4]), "skipped": LA([9] * 50),
        })
        spec = {"keep": True, "long": True, "deep": {"a": True}, "list": [{"Name": True}], "ints": True, "longs": True,
                "bytes": True, "missing": True}
        got = self.m.nbt_load(doc, spec)
        self.assertEqual(sorted(got), ["bytes", "deep", "ints", "keep", "list", "long", "longs"])
        self.assertEqual((got["keep"], got["long"], got["deep"], got["bytes"]), (5, -7, {"a": 1}, b"\x01\x02"))
        self.assertEqual(got["list"], [{"Name": "one"}, {"Name": "two"}])
        self.assertEqual((got["ints"].tolist(), got["longs"].tolist()), ([1, -2], [3, 4]))

    def test_true_reads_the_whole_value(self):
        doc = mapworld.nbt({"a": {"b": {"c": I(1)}, "s": "text", "l": [I(1), I(2)]}, "z": I(9)})
        self.assertEqual(self.m.nbt_load(doc, {"a": True}), {"a": {"b": {"c": 1}, "s": "text", "l": [1, 2]}})
        self.assertEqual(self.m.nbt_load(doc, {}), {})

    def test_a_chunk_read_with_the_chunk_spec(self):
        c = self.m.nbt_load(mapworld.chunk(3, -2, mapworld.grass, inhabited=77), self.m.CHUNK_SPEC)
        self.assertEqual(sorted(c), ["Heightmaps", "InhabitedTime", "Status", "sections", "xPos", "yPos", "zPos"])
        self.assertEqual((c["xPos"], c["zPos"], c["yPos"], c["Status"], c["InhabitedTime"]),
                         (3, -2, -4, "minecraft:full", 77))
        self.assertEqual(sorted(c["Heightmaps"]), ["OCEAN_FLOOR", "WORLD_SURFACE"])     # not MOTION_BLOCKING
        self.assertEqual(c["sections"][-1], {"Y": 20})                                   # its SkyLight is stepped over
        self.assertEqual(c["sections"][0]["block_states"]["palette"],
                         [{"Name": "minecraft:air"}, {"Name": "minecraft:grass_block"}])   # no Properties

    def test_every_truncation_is_an_error(self):
        docs = [mapworld.nbt({"a": I(1), "s": "hello", "c": {"l": [{"x": I(1)}, {"x": I(2)}], "arr": LA([1, 2])},
                              "ia": IA([1, 2, 3]), "b": b"abc"}),
                mapworld.poi([("minecraft:home", 1, 2, 3)])]
        for doc in docs:
            for spec in (True, {}, {"c": {"l": [{"x": True}]}}, self.m.POI_SPEC):
                self.m.nbt_load(doc, spec)                       # whole: fine
                for n in range(len(doc)):
                    with self.subTest(n=n), self.assertRaises(self.m.NBT_ERRORS):
                        self.m.nbt_load(doc[:n], spec)
        big = mapworld.chunk(0, 0, mapworld.grass)
        for n in range(0, len(big), 41):
            self.raises(big[:n], self.m.CHUNK_SPEC)

    def test_garbage_is_an_error_or_a_dict_and_returns_quickly(self):
        rnd, began = random.Random(1), time.monotonic()
        valid = mapworld.chunk(0, 0, mapworld.grass)
        for i in range(3000):
            if i % 2:
                doc = b"\x0a\0\0" + bytes(rnd.randrange(256) for _ in range(rnd.randrange(1, 200)))
            else:                                               # a real chunk with a few bytes changed
                doc = bytearray(valid)
                for _ in range(rnd.randrange(1, 6)):
                    doc[rnd.randrange(len(doc))] = rnd.randrange(256)
                doc = bytes(doc)
            for spec in (self.m.CHUNK_SPEC, True):
                try:
                    self.assertIsInstance(self.m.nbt_load(doc, spec), dict)
                except self.m.NBT_ERRORS:
                    pass
        self.assertLess(time.monotonic() - began, 60)
        for doc in (b"", b"\x0a", b"\x0a\0", b"\x09\0\0\0", b"\x00" * 50, b"\xff" * 50, b"{}"):
            self.raises(doc)

    def test_too_deep_is_refused_not_a_recursion_crash(self):
        for depth in (60, 5000, 200000):
            compounds = b"\x0a\0\0" + b"\x0a\x00\x01a" * depth + b"\0" * (depth + 1)
            lists = b"\x0a\0\0" + b"\x09\x00\x01a" + b"\x09\0\0\0\x01" * depth + b"\x01\0\0\0\x01\x07" + b"\0"
            for doc in (compounds, lists):
                for spec in (True, {}, {"a": True}, {"b": True}):       # read whole, and stepped over
                    with self.subTest(depth=depth, spec=spec), self.assertRaises(self.m.NbtError):
                        self.m.nbt_load(doc, spec)
        ok = b"\x0a\0\0" + b"\x0a\x00\x01a" * 20 + b"\0" * 21        # 20 deep is fine
        self.assertIn("a", self.m.nbt_load(ok, True))

    def test_a_huge_length_is_refused(self):
        huge, minus = struct.pack(">i", 2**31 - 1), struct.pack(">i", -5)
        for tag in (7, 11, 12):                                   # byte, int and long arrays
            for n in (huge, minus):
                doc = b"\x0a\0\0" + bytes([tag]) + b"\x00\x01a" + n + b"\0" * 64
                for spec in (True, {}):
                    with self.subTest(tag=tag, n=n, spec=spec), self.assertRaises(self.m.NbtError):
                        self.m.nbt_load(doc, spec)
        for et in (1, 4, 8, 9, 10, 12):                           # a list that says it has 2 billion items
            doc = b"\x0a\0\0" + b"\x09\x00\x01a" + bytes([et]) + huge + b"\0" * 64
            for spec in (True, {}):
                with self.subTest(et=et, spec=spec), self.assertRaises(self.m.NbtError):
                    self.m.nbt_load(doc, spec)
        self.raises(b"\x0a\0\0" + b"\x08\x00\x01a" + b"\xff\xff" + b"short")      # a string longer than the file
        self.raises(b"\x0a\0\0" + b"\x08\x00\x01a" + b"\xff\xff" + b"short", {})
        self.raises(b"\x0a\0\0" + b"\x01\xff\xff" + b"a" * 10)                    # a name longer than the file
        self.raises(b"\x0a\0\0" + b"\x63\x00\x01a" + b"\0" * 20)                  # no such tag
        self.raises(b"\x0a\0\0" + b"\x63\x00\x01a" + b"\0" * 20, {})
        # A list with a negative count is an empty list (as the game reads it).
        self.assertEqual(self.m.nbt_load(b"\x0a\0\0" + b"\x09\x00\x01a\x01" + minus + b"\0", True), {"a": []})

    def test_a_star_in_the_spec_is_any_name(self):
        doc = mapworld.nbt({"secs": {"0": {"keep": I(1), "drop": "a"}, "-3": {"keep": I(2), "drop": "b", "more": {"x": I(1)}},
                                     "named": {"keep": I(3)}, "n" * 64: {"keep": I(4)}, "n" * 65: {"keep": I(5)},
                                     "": {"keep": I(6)}, "plain": I(7), "list": [{"keep": I(8), "drop": I(9)}]},
                            "other": {"0": {"keep": I(1)}}})
        got = self.m.nbt_load(doc, {"secs": {"*": {"keep": True}}})
        self.assertEqual(got, {"secs": {"0": {"keep": 1}, "-3": {"keep": 2}, "named": {"keep": 3}, "n" * 64: {"keep": 4},
                                        "": {"keep": 6}, "plain": 7, "list": [{"keep": 8, "drop": 9}]}})
        # (A name longer than 64 bytes is stepped over, star or not; a value that is not a compound
        # comes as it is, like under any other spec.)
        self.assertEqual(self.m.nbt_load(doc, {"*": {"*": {"keep": True}}}),
                         {"secs": {k: v for k, v in got["secs"].items() if k not in ("plain", "list")}
                          | {"plain": 7, "list": [{"keep": 8, "drop": 9}]}, "other": {"0": {"keep": 1}}})
        self.assertEqual(self.m.nbt_load(doc, {"secs": {"*": {}}})["secs"]["-3"], {})
        self.assertEqual(self.m.nbt_load(doc, {"nothing": {"*": True}}), {})

    def test_a_named_key_wins_over_the_star(self):
        doc = mapworld.nbt({"a": {"x": I(1), "y": I(2)}, "b": {"x": I(3), "y": I(4)}, "c": {"x": I(5), "y": I(6)}})
        for spec in ({"a": {"x": True}, "*": {"y": True}}, {"*": {"y": True}, "a": {"x": True}}):   # in either order
            self.assertEqual(self.m.nbt_load(doc, spec), {"a": {"x": 1}, "b": {"y": 4}, "c": {"y": 6}})
        self.assertEqual(self.m.nbt_load(doc, {"a": True, "*": {}}), {"a": {"x": 1, "y": 2}, "b": {}, "c": {}})
        # Without a star nothing has changed: only the names in the spec.
        self.assertEqual(self.m.nbt_load(doc, {"b": {"y": True}}), {"b": {"y": 4}})
        # A tag that is really called "*" is nothing special.
        star = mapworld.nbt({"*": I(1), "z": I(2)})
        self.assertEqual(self.m.nbt_load(star, {"*": True}), {"*": 1, "z": 2})
        self.assertEqual(self.m.nbt_load(star, {"z": True}), {"z": 2})

    def test_a_poi_chunk_is_read_down_to_place_and_kind_only(self):
        self.assertEqual(self.m.POI_SPEC, {"Sections": {"*": {"Records": [{"pos": True, "type": True}]}}})
        junk = {"blob": bytes(20_000), "longs": LA(list(range(2000))), "deep": {"a": {"b": [{"c": "x" * 500}] * 40}},
                "text": "secret " * 300}
        raw = mapworld.nbt({"DataVersion": I(3465), "Junk": junk, "Sections": {
            "4": {"Valid": B(1), "Junk": junk, "Records": [
                {"pos": IA([1, 64, 3]), "free_tickets": I(0), "type": "minecraft:home", "Junk": junk, "owner": "Someone"},
                {"type": "minecraft:nether_portal", "gossip": [{"who": "x"}] * 30, "pos": IA([-5, 70, 9]), "free_tickets": I(3)}]},
            "-1": {"Records": [{"pos": IA([7, -10, 7]), "type": "minecraft:armorer", "Junk": junk}], "Valid": B(0)},
            "9": {"Valid": B(1), "Junk": junk},                       # a section with no records
            "10": {"Records": []}}, "Trailer": junk})
        self.assertGreater(len(raw), 150_000)
        got = self.m.nbt_load(raw, self.m.POI_SPEC)
        self.assertEqual(sorted(got), ["Sections"])
        self.assertEqual(sorted(got["Sections"]), ["-1", "10", "4", "9"])
        for name, sec in got["Sections"].items():
            self.assertLessEqual(set(sec), {"Records"}, name)        # no Valid, no junk
            for rec in sec.get("Records", []):
                self.assertEqual(sorted(rec), ["pos", "type"])       # and nothing else of a record
        self.assertEqual([(r["type"], r["pos"].tolist()) for r in got["Sections"]["4"]["Records"]],
                         [("minecraft:home", [1, 64, 3]), ("minecraft:nether_portal", [-5, 70, 9])])
        self.assertEqual((got["Sections"]["9"], got["Sections"]["10"]), ({}, {"Records": []}))

        def size(v):                                                  # what was built is small, whatever the file held
            if isinstance(v, dict):
                return sum(len(k) + size(x) for k, x in v.items())
            if isinstance(v, list):
                return sum(size(x) for x in v)
            return len(v) if isinstance(v, (str, bytes)) else getattr(v, "nbytes", 8)
        self.assertLess(size(got), 400)
        self.assertNotIn("Someone", repr(got))
        self.assertNotIn("secret", repr(got))
        # The records that come out of it are the same as before.
        self.assertEqual(sorted(self.m.poi_records(mapworld.region({(0, 0): raw}))),
                         [("minecraft:armorer", 7, -10, 7), ("minecraft:home", 1, 64, 3), ("minecraft:nether_portal", -5, 70, 9)])
        plain = mapworld.poi([("minecraft:home", 1, 64, 3), ("minecraft:nether_portal", -5, 70, 9)])
        self.assertEqual(self.m.nbt_load(plain, self.m.POI_SPEC)["Sections"]["4"]["Records"][0]["type"], "minecraft:home")

    def test_level_dat_gives_the_spawn_and_nothing_else(self):
        raw = gzip.decompress(mapworld.level_dat(8, 64, -24))
        self.assertIn(SEED_BIN, raw)                               # the seed is in the file ...
        got = self.m.nbt_load(raw, self.m.LEVEL_SPEC)
        self.assertEqual(got, {"Data": {"SpawnX": 8, "SpawnY": 64, "SpawnZ": -24}})   # ... and is not read
        self.assertEqual(self.m.LEVEL_SPEC, {"Data": {"SpawnX": True, "SpawnY": True, "SpawnZ": True,
                                                      "spawn": {"pos": True, "dimension": True}}})

    def test_no_spec_names_the_seed(self):
        def names(spec):
            if isinstance(spec, dict):
                for k, v in spec.items():
                    yield k
                    yield from names(v)
            elif isinstance(spec, list):
                for v in spec:
                    yield from names(v)
        specs = {k: v for k, v in vars(self.m).items() if k.endswith("_SPEC")}
        # The two that do name it are read_seed's own, used nowhere else (class Seed below).
        self.assertEqual(sorted(specs), ["CHUNK_SPEC", "INHABITED_SPEC", "LEVEL_SEED_SPEC", "LEVEL_SPEC",
                                         "LEVEL_VERSION_SPEC", "PLAYER_SPEC", "POI_SPEC", "SEED_SPEC"])
        self.assertEqual(self.m.SEED_SPEC, {"data": {"seed": "long"}})
        self.assertEqual(self.m.LEVEL_SEED_SPEC, {"Data": {"WorldGenSettings": {"seed": "long"}}})
        self.assertEqual(self.m.LEVEL_VERSION_SPEC, {"Data": {"Version": {"Name": True}}})
        for gone in ("SEED_SPEC", "LEVEL_SEED_SPEC"):
            del specs[gone]
        # A player file gives where they respawn, and nothing else (no inventory, no position).
        self.assertEqual(sorted(names(self.m.PLAYER_SPEC)),
                         ["SpawnDimension", "SpawnX", "SpawnY", "SpawnZ", "dimension", "pos", "respawn"])
        for name, spec in specs.items():
            for key in names(spec):
                self.assertNotIn("seed", key.lower(), name)
                self.assertNotIn("worldgen", key.lower(), name)


@NEEDS_NUMPY
class Regions(unittest.TestCase):
    """Region files: anything that doesn't add up is skipped, and the rest of the file is still read."""

    @classmethod
    def setUpClass(cls):
        cls.m = load_map()
        cls.good = mapworld.chunk(0, 0, mapworld.grass)

    def coords(self, buf):
        return [(x, z) for x, z, _ in self.m.region_chunks(bytes(buf))]

    def test_all_three_stored_forms_are_read(self):
        for kind in (1, 2, 3):                                     # gzip, zlib, not compressed
            got = list(self.m.region_chunks(mapworld.region({(3, 4): self.good, (31, 31): self.good}, kind=kind)))
            self.assertEqual([(x, z) for x, z, _ in got], [(3, 4), (31, 31)])
            self.assertEqual(got[0][2], self.good)

    def test_short_or_empty_files(self):
        for buf in (b"", b"\x01" * 100, b"\xff" * 8191, bytes(8192), b"\xff" * 8192, b"\xff" * 20000):
            self.assertEqual(self.coords(buf), [])
            self.assertIsNone(self.m.draw_region(buf, "over", self.m.Palette(), {}))

    def test_bad_header_offsets_are_skipped(self):
        buf = bytearray(mapworld.region({(x, 0): mapworld.chunk(x, 0, mapworld.grass) for x in range(5)}))
        set_header(buf, 0, 0, 0, 1)                                 # points into the header itself
        set_header(buf, 1, 0, 1, 1)
        set_header(buf, 2, 0, 500000, 1)                            # far past the end of the file
        set_header(buf, 3, 0, len(buf) // 4096, 1)                  # exactly at the end
        self.assertEqual(self.coords(buf), [(4, 0)])
        stats = {}
        self.assertIsNotNone(self.m.draw_region(bytes(buf), "over", self.m.Palette(), stats))
        self.assertEqual(stats["chunks"], 1)

    def test_a_chunk_longer_than_the_file_or_its_sectors_is_skipped(self):
        buf = bytearray(mapworld.region({(x, 0): self.good for x in range(6)}))
        struct.pack_into(">I", buf, chunk_offset(buf, 0, 0), 2**31)             # longer than the file
        struct.pack_into(">I", buf, chunk_offset(buf, 1, 0), len(buf))
        struct.pack_into(">I", buf, chunk_offset(buf, 2, 0), 4096 * 2)          # fits the file, not its own sectors
        struct.pack_into(">I", buf, chunk_offset(buf, 3, 0), 0)                 # no length at all
        struct.pack_into(">I", buf, chunk_offset(buf, 4, 0), 1)
        self.assertEqual(self.coords(buf), [(5, 0)])

    def test_unknown_compression_is_skipped(self):
        for kind in (0, 4, 5, 99, 127, 130, 255):                  # 4 is LZ4; 128+ means "in a separate file"
            buf = bytearray(mapworld.region({(0, 0): self.good, (1, 0): self.good}))
            buf[chunk_offset(buf, 0, 0) + 4] = kind
            self.assertEqual(self.coords(buf), [(1, 0)], kind)

    def test_broken_compressed_data_is_skipped(self):
        buf = bytearray(mapworld.region({(0, 0): self.good, (1, 0): self.good}))
        off = chunk_offset(buf, 0, 0)
        buf[off + 5:off + 40] = b"\xff" * 35
        self.assertEqual(self.coords(buf), [(1, 0)])

    def test_a_zip_bomb_is_skipped(self):
        bomb = bytes(self.m.MAX_CHUNK_BYTES + 1)                    # packs to a few kB
        for kind in (1, 2):
            buf = mapworld.region({(0, 0): bomb, (1, 0): self.good}, kind=kind)
            self.assertLess(len(buf), 200_000)
            self.assertEqual(self.coords(buf), [(1, 0)])
        with self.assertRaises(self.m.NbtError):
            self.m._inflate(zlib.compress(bomb), 2)
        with self.assertRaises(self.m.NbtError):
            self.m._inflate(bomb, 3)
        self.assertEqual(len(self.m._inflate(zlib.compress(bomb[:-1]), 2)), self.m.MAX_CHUNK_BYTES)   # at the cap: fine

    def test_chunks_that_do_not_parse_are_counted_as_bad(self):
        no_heightmap = mapworld.nbt({"Status": "minecraft:full", "sections": [mapworld.section(0, {})]})
        odd_heightmap = mapworld.nbt({"Status": "minecraft:full", "Heightmaps": {"WORLD_SURFACE": LA([1, 2, 3])}})
        buf = mapworld.region({(0, 0): self.good, (1, 0): b"\x0a\0\0\x63 not nbt at all", (2, 0): no_heightmap,
                               (3, 0): self.good[:len(self.good) // 2], (4, 0): odd_heightmap,
                               (5, 0): mapworld.chunk(5, 0, mapworld.grass, status="minecraft:features")})
        stats = {}
        img = self.m.draw_region(buf, "over", self.m.Palette(), stats)
        self.assertEqual(stats, {"bad": 4, "chunks": 1})            # the unfinished chunk is neither
        self.assertEqual(tuple(img[0, 0]), GRASS + (255,))
        self.assertEqual(img[:, 16:, 3].max(), 0)                   # nothing drawn for the others

    def test_a_region_of_only_bad_chunks_draws_nothing(self):
        buf = mapworld.region({(x, 0): b"\x0a\0\0" + bytes([x + 1]) * 30 for x in range(12)})
        for dim in self.m.DIMS:
            stats = {}
            self.assertIsNone(self.m.draw_region(buf, dim, self.m.Palette(), stats))
            self.assertEqual(stats["chunks"], 0)
            self.assertGreater(stats["bad"], 0)

    def test_tags_of_the_wrong_type_do_not_crash_any_mode(self):
        full = "minecraft:full"
        docs = {
            (0, 0): mapworld.nbt({"Status": LA([1, 2, 3]), "InhabitedTime": LA([1, 2]), "xPos": LA([1, 2])}),
            (1, 0): mapworld.nbt({"Status": IA([1, 2, 3]), "Heightmaps": LA([1, 2]), "sections": LA([1, 2])}),
            (2, 0): mapworld.nbt({"Status": full, "InhabitedTime": "long", "Heightmaps": {
                "WORLD_SURFACE": mapworld.pack([64] * 256, 9), "OCEAN_FLOOR": IA([1] * 37)}, "yPos": LA([1]),
                "sections": [{"Y": LA([1, 2])}, {"Y": I(0), "block_states": {"palette": LA([1, 2]), "data": IA([1])}},
                             {"Y": I(-1), "block_states": {"palette": [{"Name": LA([1, 2])}, {"Name": "minecraft:stone"}],
                                                           "data": IA([1] * 300)}}]}),
            (3, 0): mapworld.nbt({"Status": full, "Heightmaps": {"WORLD_SURFACE": "tall"}, "sections": [I(1), I(2)]}),
            (4, 0): mapworld.nbt({"Status": [full], "sections": {"Y": I(0)}}),
            (5, 0): self.good,
        }
        with tempfile.TemporaryDirectory() as d:
            for sub in ("region", "DIM-1/region", "DIM1/region", "poi", "DIM-1/poi"):
                mapworld.write(os.path.join(d, "world", sub, "r.0.0.mca"), mapworld.region(docs))
            mapworld.write(os.path.join(d, "world", "level.dat"), gzip.compress(mapworld.nbt({"Data": LA([1, 2])})))
            s = self.m.render(d, "world", os.path.join(d, "out"), log=quiet)
            self.assertEqual(s["left"], 0)
            self.assertGreaterEqual(s["chunks"], 3)                  # the good chunk, in each dimension
            self.assertGreater(s["bad"], 0)
            with open(os.path.join(d, "out", "markers.json"), "rb") as f:
                self.assertEqual(json.loads(f.read())["over"], {"portals": [], "beds": [], "allbeds": []})
            lines = []
            self.m.inhabited(d, "world", log=lines.append)
            self.assertEqual(lines[0], "over: 1 chunks, longest 0 ticks (0.0 h)")
            self.m.bench(d, "world", log=lines.append)

    def test_odd_sections_do_not_crash_a_chunk(self):
        # A palette index past the palette, and a data array that is too short.
        sec = mapworld.section(-1, {(0, 15, 0): "minecraft:stone"})
        wild = dict(sec, block_states={"palette": sec["block_states"]["palette"], "data": LA([2**64 - 1] * 256)})
        short = dict(sec, block_states={"palette": sec["block_states"]["palette"], "data": LA([0] * 10)})
        ws = mapworld.pack([64] * 256, 9)
        for s, bad in ((wild, 0), (short, 1)):
            doc = mapworld.nbt({"Status": "minecraft:full", "yPos": I(-4), "Heightmaps": {"WORLD_SURFACE": ws},
                                "sections": [s]})
            stats = {}
            self.m.draw_region(mapworld.region({(0, 0): doc}), "over", self.m.Palette(), stats)
            self.assertEqual(stats.get("bad", 0), bad)


@NEEDS_NUMPY
class ReadFile(unittest.TestCase):
    def setUp(self):
        self.m = load_map()
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.d = self.tmp.name
        self.real = os.path.join(self.d, "real")
        with open(self.real, "wb") as f:
            f.write(b"0123456789")

    def test_a_regular_file(self):
        self.assertEqual(self.m.read_file(self.real), b"0123456789")
        self.assertEqual(self.m.read_file(self.real, 10), b"0123456789")
        self.assertIsNone(self.m.read_file(os.path.join(self.d, "missing")))

    def test_oversized_is_refused(self):
        self.assertIsNone(self.m.read_file(self.real, 9))
        self.assertIsNone(self.m.read_file(self.real, 0))

    def test_symlinks_are_refused(self):
        link = os.path.join(self.d, "link")
        os.symlink(self.real, link)
        self.assertIsNone(self.m.read_file(link))
        os.symlink(os.path.join(self.d, "nowhere"), os.path.join(self.d, "dangling"))
        self.assertIsNone(self.m.read_file(os.path.join(self.d, "dangling")))

    def test_things_that_are_not_files_are_refused(self):
        self.assertIsNone(self.m.read_file(self.d))                 # a folder
        fifo = os.path.join(self.d, "fifo")
        os.mkfifo(fifo)                                             # would block a plain open() for ever
        self.assertIsNone(self.m.read_file(fifo))

    def test_only_real_region_files_are_listed(self):
        folder = os.path.join(self.d, "region")
        os.mkdir(folder)
        for n in ("r.0.0.mca", "r.-1.2.mca", "r.0.0.mca.bak", "r.a.b.mca", "r.1234567.0.mca", "x.0.0.mca", "r.0.0.mcc",
                  "r.3.3.mca\n"):
            with open(os.path.join(folder, n), "wb") as f:
                f.write(b"x")
        os.symlink(self.real, os.path.join(folder, "r.9.9.mca"))
        os.mkdir(os.path.join(folder, "r.8.8.mca"))
        self.assertEqual([(rx, rz) for _, rx, rz in self.m.list_regions(folder)], [(0, 0), (-1, 2)])
        self.assertEqual(self.m.list_regions(os.path.join(self.d, "nope")), [])


@NEEDS_NUMPY
class Colours(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.m = load_map()

    def test_known_blocks(self):
        m = self.m
        self.assertEqual(m.block_colour("minecraft:grass_block"), (m.LAND, GRASS))
        self.assertEqual(m.block_colour("minecraft:sand"), (m.LAND, SAND))
        self.assertEqual(m.block_colour("minecraft:netherrack"), (m.LAND, NETHERRACK))
        self.assertEqual(m.block_colour("minecraft:end_stone"), (m.LAND, END_STONE))
        self.assertEqual(m.block_colour("minecraft:water"), (m.WATER, WATER))
        self.assertEqual(m.block_colour("minecraft:bubble_column"), (m.WATER, WATER))
        self.assertEqual(m.block_colour("minecraft:lava"), (m.LAVA, LAVA))
        self.assertEqual(m.block_colour("grass_block"), (m.LAND, GRASS))       # no namespace

    def test_families(self):
        m = self.m
        self.assertEqual(m.block_colour("minecraft:light_blue_wool")[1], m._DYES["light_blue"])   # not "blue"
        self.assertEqual(m.block_colour("minecraft:blue_concrete")[1], m._DYES["blue"])
        self.assertEqual(m.block_colour("minecraft:dark_oak_leaves")[1], m._LEAVES["dark_oak"])
        self.assertEqual(m.block_colour("minecraft:dark_oak_planks")[1], m._WOODS["dark_oak"])
        self.assertEqual(m.block_colour("minecraft:birch_stairs")[1], m._WOODS["birch"])
        log = m.block_colour("minecraft:stripped_oak_log")[1]
        self.assertLess(sum(log), sum(m._WOODS["oak"]))                         # bark is darker than planks
        self.assertEqual(m.block_colour("minecraft:deepslate_iron_ore")[1], (80, 80, 82))   # first keyword wins
        self.assertEqual(m.block_colour("minecraft:poppy")[0], m.LAND)

    def test_air_kinds(self):
        m = self.m
        for name in ("minecraft:air", "minecraft:cave_air", "minecraft:void_air", "minecraft:barrier", "minecraft:light",
                     "minecraft:structure_void", "air"):
            self.assertEqual(m.block_colour(name)[0], m.AIR, name)
        for name in ("somemod:air", "somemod:water", "somemod:lava"):         # a mod's block of that name is its own
            self.assertEqual(m.block_colour(name)[0], m.LAND, name)

    def test_an_unknown_block_gets_a_stable_muted_colour(self):
        m = self.m
        kind, rgb = m.block_colour("somemod:odd_block")
        self.assertEqual((kind, rgb), (m.LAND, (113, 148, 98)))                 # from the name's CRC: never changes
        self.assertEqual(load_map().block_colour("somemod:odd_block"), (kind, rgb))
        seen = set()
        for i in range(200):
            _, c = m.block_colour(f"othermod:thing_{i}")
            self.assertTrue(all(96 <= v <= 159 for v in c), c)
            seen.add(c)
        self.assertGreater(len(seen), 150)                                        # different names, different colours
        self.assertEqual(m.block_colour("somemod:shiny_ore")[1], (125, 125, 125))  # a keyword still helps a mod

    def test_hostile_names(self):
        m = self.m
        for name in ("", ":", "a:b:c", "minecraft:" + "x" * 5000, "mod:UPPER", "mod:sp ace", "mod:\x00\x1b[31m",
                     "mod:../../etc/passwd", "minecraft:\udcff", "mod:é", "x" * 100000):
            kind, rgb = m.block_colour(name)
            self.assertEqual(kind, m.LAND, repr(name[:20]))
            self.assertEqual(len(rgb), 3)
            self.assertTrue(all(isinstance(v, int) and 0 <= v <= 255 for v in rgb))
        # A long or odd name is not matched against the keywords at all.
        self.assertNotEqual(m.block_colour("mod:" + "stone" * 20)[1], (125, 125, 125))
        self.assertNotEqual(m.block_colour("mod:Stone Wall")[1], (125, 125, 125))

    def test_the_palette_numbers_names_as_they_turn_up(self):
        pal = self.m.Palette()
        self.assertEqual(pal.id("minecraft:air"), 0)
        a, b = pal.id("minecraft:stone"), pal.id("somemod:odd_block")
        self.assertEqual((a, b, pal.id("minecraft:stone")), (1, 2, 1))
        self.assertEqual(pal.rgb[2], (113, 148, 98))
        self.assertEqual(pal.kind[0], self.m.AIR)
        pal.ids.update({f"filler:{i}": 0 for i in range(60000)})    # full: a new name is drawn as nothing
        self.assertEqual(pal.id("somemod:one_too_many"), 0)


class World(unittest.TestCase):
    """A made-up world in a temp folder, and somewhere to draw it."""

    paper = False
    new = False

    def setUp(self):
        self.m = load_map()
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.data, self.out = os.path.join(self.tmp.name, "data"), os.path.join(self.tmp.name, "out")
        self.world = mapworld.make_world(self.data, paper=self.paper, new=self.new)

    def render(self, **kw):
        return self.m.render(self.data, "world", self.out, log=quiet, **kw)

    def tile(self, rel):
        with open(os.path.join(self.out, rel), "rb") as f:
            return self.m.png_read(f.read())

    def json(self, name):
        with open(os.path.join(self.out, name), "rb") as f:
            return json.loads(f.read())


@NEEDS_NUMPY
class Rendered(unittest.TestCase):
    """The made-up world, drawn once."""

    @classmethod
    def setUpClass(cls):
        cls.m = load_map()
        cls.tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.tmp.cleanup)
        cls.data, cls.out = os.path.join(cls.tmp.name, "data"), os.path.join(cls.tmp.name, "out")
        mapworld.make_world(cls.data)
        cls.lines = []
        cls.before = int(time.time())
        cls.summary = cls.m.render(cls.data, "world", cls.out, log=cls.lines.append)
        cls.files = all_files(cls.out)

    def tile(self, rel):
        return self.m.png_read(self.files[rel])

    def px(self, rel, z, x):
        return tuple(int(v) for v in self.tile(rel)[z, x])

    def test_summary(self):
        s = self.summary
        self.assertEqual({k: s[k] for k in ("drawn", "left", "chunks", "bad")},
                         {"drawn": 4, "left": 0, "chunks": 5, "bad": 0})    # 5: the unfinished chunk isn't one
        self.assertEqual(sorted(s), ["bad", "chunks", "drawn", "left", "seconds", "slow", "unread"])
        self.assertEqual((s["slow"], s["unread"]), (0, 0))
        self.assertTrue(all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in s.values()))
        self.assertEqual(self.lines, ["over: 2 tiles", "nether: 1 tiles", "end: 1 tiles"])

    def test_the_files(self):
        want = {"map.json", "markers.json", "state.json"}
        for level in range(4):
            want |= {f"over/{level}/0_0.png", f"over/{level}/-1_-1.png", f"nether/{level}/0_0.png", f"end/{level}/0_0.png"}
        want |= {"over/h/0_0.png", "over/h/-1_-1.png", "end/h/0_0.png"}    # heights: beside each level-0 tile, not the Nether's
        want |= {"over/b/0_0.png", "over/b/-1_-1.png", "nether/b/0_0.png", "end/b/0_0.png"}    # which block: beside every one
        self.assertEqual(set(self.files), want)                     # and no tile for the empty region 5,5; no .tmp

    # -- heights: the y of the top block, kept beside each level-0 tile for the page's pins --

    def y(self, rel, x, z):
        """What the page reads for one block of a heights file (functions/maps.py)."""
        return maps.height_at(self.files[rel], x, z)

    def test_heights_are_kept_beside_each_level_0_tile_and_never_for_the_nether(self):
        index = json.loads(self.files["map.json"])["dims"]
        for dim in ("over", "end"):
            self.assertEqual(sorted(k for k in self.files if k.startswith(dim + "/h/")),
                             sorted(f"{dim}/h/{key}.png" for key in index[dim]["tiles"]["0"]), dim)
        self.assertEqual([k for k in self.files if k.startswith("nether/h")], [])
        self.assertEqual([k for k in self.files if "/h/" in k and "5_5" in k], [])    # no tile, no heights
        self.assertEqual((self.m.HEIGHT_DIMS, self.m.HEIGHT_BASE), (("over", "end"), 2048))
        self.assertEqual((tuple(maps.HEIGHT_DIMS.values()), maps.HEIGHT_BASE), (self.m.HEIGHT_DIMS, self.m.HEIGHT_BASE))
        self.assertEqual(maps.TILE, self.m.TILE)

    def test_a_heights_file_is_a_tile_like_any_other_so_the_same_upload_policy_covers_it(self):
        for name in ("over/h/0_0.png", "over/h/-1_-1.png", "end/h/0_0.png"):
            data = self.files[name]
            self.assertTrue(maps.is_tile(data), name)
            self.assertLess(len(data), maps.MAX_TILE_BYTES // 10, name)
            self.assertEqual(png_check(data), (512, 512, 8, 6, 512 * (1 + 512 * 4)), name)
        for dim, d in json.loads(self.files["map.json"])["dims"].items():           # the index doesn't list them
            self.assertEqual(sorted(d["tiles"]), ["0", "1", "2", "3"], dim)

    def test_the_page_reads_the_height_of_the_top_block(self):
        t = "over/h/0_0.png"
        self.assertEqual([self.y(t, 0, z) for z in (0, 7, 8, 9, 15)], [63, 63, 64, 64, 64])     # the step up at z = 8
        self.assertEqual({self.y(t, x, z) for x in range(2, 6) for z in range(2, 6)}, {62})     # the pond: the water's top
        self.assertEqual((self.y(t, 1, 3), self.y(t, 6, 3)), (63, 63))                          # its banks
        self.assertEqual({self.y(t, x, z) for x in (32, 40, 47) for z in (0, 15)}, {70})        # the modded block
        self.assertEqual({self.y("over/h/-1_-1.png", x, z) for x in (496, 511) for z in (496, 511)}, {63})
        self.assertEqual({self.y("end/h/0_0.png", x, z) for x in (0, 7) for z in (0, 15)}, {60})

    def test_no_height_where_nothing_is_drawn(self):
        t = "over/h/0_0.png"
        for x, z in ((16, 0), (31, 15), (0, 16), (48, 0), (511, 511), (300, 200)):     # the unfinished chunk, no chunk at all
            self.assertIsNone(self.y(t, x, z), (x, z))
        self.assertEqual([self.y("over/h/-1_-1.png", x, z) for x, z in ((495, 496), (496, 495), (0, 0))], [None] * 3)
        self.assertEqual([self.y("end/h/0_0.png", x, z) for x, z in ((8, 0), (15, 15), (0, 16))], [None] * 3)   # the void
        for name in ("over/h/0_0.png", "over/h/-1_-1.png", "end/h/0_0.png"):           # drawn in the tile = has a height
            heights, tile = self.tile(name), self.tile(name.replace("/h/", "/0/"))
            self.assertTrue(((heights[..., 3] == 255) == (tile[..., 3] == 255)).all(), name)
            self.assertEqual(sorted(set(heights[..., 3].reshape(-1).tolist())), [0, 255], name)
            self.assertEqual(int(heights[..., 2].max()), 0, name)                      # blue is not used
            self.assertEqual(int(heights[..., :3][heights[..., 3] == 0].max()), 0, name)

    def test_only_a_block_inside_the_tile_has_a_height(self):
        for x, z in ((-1, 0), (0, -1), (512, 0), (0, 512), (10**6, 0)):
            self.assertIsNone(self.y("over/h/0_0.png", x, z), (x, z))

    def test_tiles_are_real_pngs(self):
        for name, data in self.files.items():
            if name.endswith(".png"):
                with self.subTest(name=name):
                    self.assertEqual(png_check(data), (512, 512, 8, 6, 512 * (1 + 512 * 4)))    # RGBA, 8 bit
                    arr = self.m.png_read(data)
                    self.assertEqual((arr.shape, str(arr.dtype)), ((512, 512, 4), "uint8"))
                    if "/b/" in name:                                  # numbers, not a colour (WhichBlock below)
                        self.assertGreater(int(arr[..., :2].max()), 0)
                        continue
                    self.assertEqual(sorted(set(arr[..., 3].reshape(-1).tolist()) - {0, 255}), [])   # drawn or not
                    self.assertGreater(int(arr[..., 3].max()), 0)
                    self.assertLess(len(data), 100_000)

    def test_png_read_refuses_what_is_not_one_of_ours(self):
        good = self.files["over/0/0_0.png"]
        self.assertIsNotNone(self.m.png_read(good))
        self.assertIsNone(self.m.png_read(good, 256))               # not the size asked for
        for bad in (b"", b"GIF89a" + bytes(100), good[:50], good[:len(good) // 2], b"\x89PNG\r\n\x1a\n" + bytes(200),
                    good[:16] + struct.pack(">II", 2**31, 2**31) + good[24:]):
            self.assertIsNone(self.m.png_read(bad))

    def test_png_writer_and_reader_agree(self):
        import numpy as np
        img = np.random.default_rng(3).integers(0, 256, (512, 512, 4), dtype=np.uint8)
        self.assertTrue((self.m.png_read(self.m.png_bytes(img)) == img).all())

    def test_a_damaged_heights_file_gives_no_height_and_no_error(self):
        good = self.files["over/h/0_0.png"]
        self.assertEqual(maps.height_at(good, 0, 0), 63)
        self.assertEqual(maps.height_at(bytearray(good), 0, 0), 63)
        n = struct.unpack_from(">I", good, 33)[0]
        self.assertEqual(good[37:41], b"IDAT")
        raw = zlib.decompress(good[41:41 + n])
        row = 1 + 512 * 4

        def rebuilt(pixels, *chunks):
            """The same file around other pixel data (given whole, or as the bodies of several IDAT chunks)."""
            parts = chunks or (zlib.compress(pixels, 6),)
            return good[:33] + b"".join(struct.pack(">I", len(c)) + b"IDAT" + c + struct.pack(">I", zlib.crc32(b"IDAT" + c))
                                        for c in parts) + good[-12:]
        self.assertEqual(maps.height_at(rebuilt(raw), 0, 0), 63)     # so the damage below is what makes the difference
        packed = zlib.compress(raw, 6)
        up_first, none_later, sub = bytearray(raw), bytearray(raw), bytearray(raw)
        up_first[0], none_later[300 * row], sub[row] = 2, 0, 1
        bad = {
            "empty": b"", "not a PNG": b"GIF89a" + bytes(200), "html": b"<!DOCTYPE html><script>alert(1)</script>" + bytes(100),
            "half": good[:len(good) // 2], "no end": good[:-12], "header only": good[:33] + good[-12:],
            "cut short inside the pixel data": good[:41 + n // 2] + good[-12:],
            "a length past the end": good[:33] + struct.pack(">I", 2**31 - 1) + good[37:],
            "a length of everything": good[:33] + struct.pack(">I", len(good)) + good[37:],
            "garbage for pixel data": rebuilt(None, bytes(range(256)) * 8),
            "pixel data in two chunks": rebuilt(None, packed[:len(packed) // 2], packed[len(packed) // 2:]),
            "something else before the pixel data": good[:33] + struct.pack(">I", 3) + b"tEXt" + b"a\0b" + bytes(4) + good[33:],
            "too few rows": rebuilt(raw[:-row]), "one byte short": rebuilt(raw[:-1]), "no rows": rebuilt(b""),
            "first row filtered up": rebuilt(bytes(up_first)), "a later row not filtered": rebuilt(bytes(none_later)),
            "a row filtered sub": rebuilt(bytes(sub)), "every row unfiltered": rebuilt((b"\0" + bytes(512 * 4)) * 512),
            "256 wide": good[:16] + struct.pack(">II", 256, 512) + good[24:],
            "a bomb": rebuilt(None, zlib.compress(bytes(40_000_000), 9)),
        }
        self.assertLess(len(bad["a bomb"]), maps.MAX_TILE_BYTES)     # small enough to be fetched: it must be refused here
        for name, data in bad.items():
            for x, z in ((0, 0), (511, 511), (3, 3)):
                self.assertIsNone(maps.height_at(data, x, z), name)
        for other in (None, "", 5, [good], good.decode("latin-1"), {"data": good}):
            self.assertIsNone(maps.height_at(other, 0, 0))
        began = time.monotonic()
        for _ in range(20):
            maps.height_at(bad["a bomb"], 511, 511)                  # never inflated past one tile's worth
        self.assertLess(time.monotonic() - began, 5)

    def test_grass_and_the_step_up(self):
        t = "over/0/0_0.png"
        self.assertEqual(self.px(t, 0, 0), GRASS + (255,))
        self.assertEqual(self.px(t, 7, 0), GRASS + (255,))
        step, flat = self.px(t, 8, 0), self.px(t, 9, 0)             # z = 8 is one block higher than z = 7
        self.assertEqual(flat, GRASS + (255,))                      # level again: plain
        self.assertTrue(all(s > f for s, f in zip(step[:3], flat[:3])), (step, flat))   # the edge facing north is lit
        self.assertEqual(step[3], 255)
        self.assertEqual({self.px(t, 8, x) for x in range(16)}, {step})

    def test_water(self):
        t = "over/0/0_0.png"
        pond = self.px(t, 3, 3)
        self.assertEqual(pond[3], 255)
        self.assertGreater(pond[2], pond[0] + 50)                   # blue
        self.assertGreater(pond[2], pond[1] + 50)
        self.assertTrue(all(p <= w for p, w in zip(pond[:3], WATER)))     # 4 deep: no lighter than the surface colour
        self.assertLess(sum(pond[:3]), sum(WATER))
        self.assertEqual({self.px(t, z, x) for z in range(2, 6) for x in range(2, 6)}, {pond})   # no edges in water
        self.assertEqual(self.px(t, 1, 3), GRASS + (255,))          # the bank
        bank = self.px(t, 6, 3)                                     # up out of the pond: lit like the step
        self.assertEqual(bank, self.px(t, 8, 0))

    def test_unfinished_chunk_is_transparent(self):
        arr = self.tile("over/0/0_0.png")
        self.assertEqual(int(arr[0:16, 16:32].max()), 0)            # chunk 1,0: not "full", so not drawn
        self.assertEqual(int(arr[16:, :].max()), 0)                 # no chunks there at all
        self.assertEqual(int(arr[0:16, 0:16, 3].min()), 255)

    def test_modded_block(self):
        _, colour = self.m.block_colour("somemod:odd_block")
        self.assertEqual(self.px("over/0/0_0.png", 0, 32), colour + (255,))
        self.assertEqual(self.px("over/0/0_0.png", 15, 47), colour + (255,))

    def test_region_with_negative_coordinates(self):
        arr = self.tile("over/0/-1_-1.png")
        self.assertEqual(self.px("over/0/-1_-1.png", 496, 496), SAND + (255,))     # chunk 31,31 of region -1,-1
        self.assertEqual(self.px("over/0/-1_-1.png", 511, 511), SAND + (255,))
        self.assertEqual(int(arr[:496].max()), 0)
        self.assertEqual(int(arr[:, :496].max()), 0)

    def test_nether_is_seen_from_under_the_roof(self):
        t = "nether/0/0_0.png"
        lava, rack = self.px(t, 5, 3), self.px(t, 5, 4)
        self.assertEqual(lava, LAVA + (255,))                       # not the bedrock roof at y 127
        self.assertEqual(rack, NETHERRACK + (255,))
        self.assertNotEqual(lava, rack)
        self.assertGreater(sum(lava[:3]), sum(rack[:3]))            # lava glows
        self.assertEqual({self.px(t, z, x) for z in range(16) for x in range(4)}, {lava})
        self.assertEqual({self.px(t, z, x) for z in range(16) for x in range(4, 16)}, {rack})
        self.assertEqual(self.px(t, 0, 16), (0, 0, 0, 0))

    def test_end_stone_and_the_void(self):
        t = "end/0/0_0.png"
        self.assertEqual(self.px(t, 0, 0), END_STONE + (255,))
        self.assertEqual(self.px(t, 15, 7), END_STONE + (255,))
        self.assertEqual(self.px(t, 0, 8), (0, 0, 0, 0))            # nothing in the column: see-through
        self.assertEqual(int(self.tile(t)[0:16, 8:16].max()), 0)

    def test_zoomed_out_levels(self):
        self.assertEqual(self.px("over/1/0_0.png", 0, 0), GRASS + (255,))          # 2 blocks a pixel
        self.assertEqual(self.px("over/1/0_0.png", 0, 8), (0, 0, 0, 0))            # the unfinished chunk
        self.assertEqual(self.px("over/1/0_0.png", 0, 16)[3], 255)                 # the modded chunk
        self.assertEqual(int(self.tile("over/1/0_0.png")[256:].max()), 0)          # regions 0,1 and 1,1: none
        self.assertEqual(self.px("over/1/-1_-1.png", 511, 511), SAND + (255,))     # region -1,-1: bottom right quarter
        self.assertEqual(self.px("over/1/-1_-1.png", 504, 504), SAND + (255,))
        self.assertEqual(self.px("over/1/-1_-1.png", 503, 503), (0, 0, 0, 0))
        self.assertEqual(self.px("over/3/-1_-1.png", 511, 511), SAND + (255,))     # 8 blocks a pixel: 2x2 pixels
        self.assertEqual(self.px("over/3/-1_-1.png", 510, 510), SAND + (255,))
        self.assertEqual(self.px("over/3/-1_-1.png", 509, 509), (0, 0, 0, 0))
        top = self.px("over/3/0_0.png", 0, 0)                                      # grass, pond and step, averaged
        self.assertEqual(top[3], 255)
        self.assertGreater(top[1], top[0])
        self.assertGreater(top[1], top[2])
        self.assertEqual(self.px("nether/3/0_0.png", 0, 1), NETHERRACK + (255,))
        self.assertEqual(self.px("end/3/0_0.png", 0, 0), END_STONE + (255,))
        self.assertEqual(self.px("end/3/0_0.png", 0, 1), (0, 0, 0, 0))

    def test_halve_ignores_what_is_not_drawn(self):
        import numpy as np
        img = np.zeros((4, 4, 4), np.uint8)
        img[0, 0] = (200, 100, 50, 255)                              # one drawn pixel of four: its colour, not a quarter of it
        img[2:4, 2:4] = (10, 20, 30, 255)
        img[2, 2] = (30, 40, 50, 255)
        self.assertEqual(self.m.halve(img).tolist(), [[[200, 100, 50, 255], [0, 0, 0, 0]],
                                                      [[0, 0, 0, 0], [15, 25, 35, 255]]])

    def test_map_json(self):
        doc = json.loads(self.files["map.json"])
        self.assertEqual(sorted(doc), ["at", "dims", "left", "v"])
        self.assertEqual((doc["v"], doc["left"]), (1, 0))
        self.assertTrue(self.before <= doc["at"] <= time.time() + 1)
        self.assertEqual(sorted(doc["dims"]), ["end", "nether", "over"])
        for dim, d in doc["dims"].items():
            self.assertEqual(sorted(d), ["at", "blocks", "bv", "tiles"])
            self.assertEqual(d["bv"], maps.BLOCK_FORMAT)
            self.assertIsInstance(d["at"], int)
            self.assertEqual(sorted(d["blocks"]), sorted(d["tiles"]["0"]))     # a which-block tile beside each level-0 tile
            for key, version in d["blocks"].items():
                self.assertEqual(version, zlib.crc32(self.files[f"{dim}/b/{key}.png"]))
            self.assertEqual(sorted(d["tiles"]), ["0", "1", "2", "3"])
            for level, tiles in d["tiles"].items():
                self.assertEqual(sorted(tiles), ["-1_-1", "0_0"] if dim == "over" else ["0_0"])
                for key, version in tiles.items():                  # the version is the file's CRC
                    self.assertEqual(version, zlib.crc32(self.files[f"{dim}/{level}/{key}.png"]))

    def test_markers_json(self):
        doc = json.loads(self.files["markers.json"])
        self.assertEqual(sorted(doc), ["at", "end", "nether", "over", "spawn", "v"])
        self.assertEqual(doc["v"], 1)
        self.assertEqual(doc["spawn"], {"x": 8, "y": 64, "z": -24})
        # Six portal blocks each: one marker a portal, at its middle and lowest block.
        self.assertEqual(doc["over"]["portals"], [[-300, 70, 40], [100, 64, 200]])
        self.assertEqual(doc["over"]["beds"], [[104, 64, 201, "Alex"]])   # Alex sleeps there; the armorer's workstation is not a marker
        self.assertEqual(doc["over"]["allbeds"], [])
        self.assertEqual(doc["nether"], {"portals": [[12, 41, 25]], "beds": [], "allbeds": []})
        self.assertEqual(doc["end"], {"portals": [], "beds": [], "allbeds": []})
        self.assertNotIn(b"armorer", self.files["markers.json"])
        self.assertNotIn(b"minecraft", self.files["markers.json"])  # numbers only, and a player's name on their bed
        for gone in (b"Sam", b"Kim", mapworld.ALEX.encode(), b"red_bed"):
            self.assertNotIn(gone, self.files["markers.json"])

    def test_state_json(self):
        doc = json.loads(self.files["state.json"])
        self.assertEqual(doc["v"], 1)
        self.assertEqual(sorted(doc["over"]), ["-1_-1", "0_0", "5_5"])
        self.assertEqual(doc["over"]["5_5"][1], 8192)               # [mtime, size] of the region file
        self.assertEqual((len(doc["over"]["5_5"]), doc["over"]["5_5"][2]), (3, 0))   # and a 0: it holds nothing to draw
        for key in ("-1_-1", "0_0"):                                 # the ones with a tile: the two numbers only
            self.assertEqual(len(doc["over"][key]), 2, key)
            self.assertTrue(all(type(v) is int for v in doc["over"][key]))
        self.assertEqual((len(doc["nether"]["0_0"]), len(doc["end"]["0_0"])), (2, 2))

    def test_nothing_drawn_carries_text_from_the_save(self):
        for name, data in self.files.items():
            for word in (SEED, SEED_BIN, b"somemod", b"odd_block", b"LevelName", b"WorldGenSettings"):
                self.assertNotIn(word, data, name)


@NEEDS_NUMPY
class HeightImage(unittest.TestCase):
    """height_image: what is written to <dim>/h/<x>_<z>.png, and that functions/maps.py reads it back."""

    def setUp(self):
        self.m = load_map()

    def arrays(self, top, **kw):
        pal = self.m.Palette()
        got = self.m.region_arrays(mapworld.region({(0, 0): mapworld.chunk(0, 0, top, **kw)}), "over", pal, {})
        return got, pal

    def test_every_height_a_world_can_have_comes_back_exactly(self):
        import numpy as np
        m = self.m
        pal = m.Palette()
        stone = pal.id("minecraft:stone")
        rng = np.random.default_rng(7)
        ids = np.full((512, 512), stone, np.uint16)
        heights = rng.integers(-2048, 4097, (512, 512)).astype(np.int32)        # the page's own bounds for a y
        edge = [-2048, -65, -64, -1, 0, 1, 62, 255, 256, 319, 320, 2047, 4096]
        heights[0, :len(edge)] = edge
        ids[5, :] = 0                                                           # a row of nothing
        ids[:, 9] = 0
        data = m.png_bytes(m.height_image(ids, heights, pal))
        self.assertTrue(maps.is_tile(data))
        self.assertEqual([maps.height_at(data, x, 0) for x in range(len(edge)) if x != 9], [y for x, y in enumerate(edge) if x != 9])
        for x, z in [(0, 0), (511, 0), (0, 511), (511, 511), (200, 300), (8, 4), (10, 6)] + [
                tuple(int(v) for v in rng.integers(0, 512, 2)) for _ in range(200)]:
            want = None if x == 9 or z == 5 else int(heights[z, x])
            self.assertEqual(maps.height_at(data, x, z), want, (x, z))

    def test_the_picture(self):
        import numpy as np
        m = self.m
        pal = m.Palette()
        ids = np.zeros((512, 512), np.uint16)
        heights = np.zeros((512, 512), np.int32)
        ids[0, 0], heights[0, 0] = pal.id("minecraft:stone"), 74
        ids[0, 1], heights[0, 1] = pal.id("minecraft:water"), -64
        ids[0, 2], heights[0, 2] = pal.id("minecraft:lava"), 0
        heights[0, 3] = 99                                                      # air: a height is not a block
        ids[1, 0], heights[1, 0] = pal.id("somemod:odd_block"), 10**6           # far out of range: held, not wrapped round
        ids[1, 1], heights[1, 1] = pal.id("minecraft:stone"), -10**6
        img = m.height_image(ids, heights, pal)
        self.assertEqual((img.shape, str(img.dtype)), ((512, 512, 4), "uint8"))
        base = m.HEIGHT_BASE
        self.assertEqual([tuple(int(v) for v in img[0, x]) for x in range(4)],
                         [((74 + base) >> 8, (74 + base) & 255, 0, 255), ((base - 64) >> 8, (base - 64) & 255, 0, 255),
                          (base >> 8, base & 255, 0, 255), (0, 0, 0, 0)])
        self.assertEqual([tuple(int(v) for v in img[1, x]) for x in range(2)], [(255, 255, 0, 255), (0, 0, 0, 255)])
        self.assertEqual(int(img[2:].max()), 0)
        data = m.png_bytes(img)
        self.assertEqual([maps.height_at(data, x, 0) for x in range(4)], [74, -64, 0, None])
        self.assertEqual((maps.height_at(data, 0, 1), maps.height_at(data, 1, 1)), (65535 - base, -base))

    def test_heights_of_a_real_chunk_below_zero_and_at_the_top(self):
        for top, want in ((lambda x, z: (-40 - x, "minecraft:deepslate"), lambda x, z: -40 - x),
                          (lambda x, z: (-64 if x < 8 else 319, "minecraft:stone"), lambda x, z: -64 if x < 8 else 319),
                          (lambda x, z: (x * z - 60, "minecraft:stone") if (x + z) % 3 else None,
                           lambda x, z: x * z - 60 if (x + z) % 3 else None)):
            (ids, heights, depth), pal = self.arrays(top)
            data = self.m.png_bytes(self.m.height_image(ids, heights, pal))
            for x in range(16):
                for z in range(16):
                    self.assertEqual(maps.height_at(data, x, z), want(x, z), (x, z))
            self.assertIsNone(maps.height_at(data, 16, 0))

    def test_region_arrays_and_draw_region_are_the_same_reading(self):
        m = self.m
        buf = mapworld.region({(0, 0): mapworld.chunk(0, 0, lambda x, z: (63 + (x + z) % 5, "minecraft:grass_block")),
                               (3, 2): mapworld.chunk(3, 2, lambda x, z: (62, "minecraft:water"), floor=lambda x, z: 50),
                               (1, 0): mapworld.chunk(1, 0, mapworld.grass, status="minecraft:features")})
        a, b, c, d = {}, {}, m.Palette(), m.Palette()
        got = m.region_arrays(buf, "over", c, a)
        img = m.draw_region(buf, "over", d, b)
        self.assertEqual((a, c.ids), (b, d.ids))
        self.assertEqual(a["chunks"], 2)
        self.assertEqual([(x.shape, str(x.dtype)) for x in got], [((512, 512), "uint16"), ((512, 512), "int32"), ((512, 512), "int32")])
        self.assertTrue((m.shade(*got, c) == img).all())
        self.assertTrue(((m.height_image(got[0], got[1], c)[..., 3] == 255) == (img[..., 3] == 255)).all())
        for dim in ("over", "nether", "end"):                                # nothing finished: neither has anything
            for empty in (bytes(8192), b"", mapworld.region({(0, 0): mapworld.chunk(0, 0, mapworld.grass, status="minecraft:features")})):
                self.assertIsNone(m.region_arrays(empty, dim, m.Palette(), {}))
                self.assertIsNone(m.draw_region(empty, dim, m.Palette(), {}))


def cells(m, data):
    """A "which block" tile as the page reads it: (top, under, flags) as arrays of numbers and
    the tile's own list, a line a block (what functions/maps.py lets through)."""
    arr = m.png_read(data).astype(int)
    lines = [line.decode() for line in maps.block_names(data)]
    return (arr[..., 0] << 8) | arr[..., 1], arr[..., 2] | ((arr[..., 3] & 15) << 8), arr[..., 3] >> 4, lines


def name_of(lines, place):
    return lines[place].partition(" ")[2]


@NEEDS_NUMPY
class WhichBlock(unittest.TestCase):
    """block_image and chunk_under: what is written to <dim>/b/<x>_<z>.png for the page's textures."""

    def setUp(self):
        self.m = load_map()

    def draw(self, top, dim="over", **kw):
        import numpy as np
        m, pal = self.m, self.m.Palette()
        under = np.zeros((512, 512), np.uint16)
        got = m.region_arrays(mapworld.region({(0, 0): mapworld.chunk(0, 0, top, **kw)}), dim, pal, {}, None, under)
        data = m.png_bytes(*m.block_image(*got, under, pal))
        self.assertTrue(maps.is_tile(data))                       # a tile like any other: the same upload policy
        self.assertTrue(maps.is_block_tile(data))
        self.assertTrue(zlib.crc32(data[-12 + 4:-4]) == struct.unpack(">I", data[-4:])[0])
        return cells(m, data) + (data,)

    def test_the_top_block_of_every_column_by_name_and_colour(self):
        top, under, flags, lines, _ = self.draw(lambda x, z: (63, "minecraft:grass_block" if x < 8 else "minecraft:oak_planks"))
        self.assertEqual(lines[0], "000000")                         # place 0: nothing drawn
        self.assertEqual(sorted(lines[1:]), ["6fa544 grass_block", "a2824e oak_planks"])
        self.assertEqual({name_of(lines, int(top[z, x])) for z in range(16) for x in range(8)}, {"grass_block"})
        self.assertEqual({name_of(lines, int(top[z, x])) for z in range(16) for x in range(8, 16)}, {"oak_planks"})
        self.assertEqual((int(under[:16, :16].max()), int(flags[:16, :16].max())), (0, 0))     # flat, nothing to look under
        for arr in (top, under, flags):                              # outside the one chunk: nothing, in every byte
            self.assertEqual(int(arr[16:].max()), 0)
            self.assertEqual(int(arr[:, 16:].max()), 0)

    def test_a_bed_cannot_be_told_from_wool_and_is_never_under_anything(self):
        # Everyone who may see the map gets these tiles; where people sleep is for staff only.
        # On the colour map a bed is the colour of its dye's wool, and here it is that wool.
        m = self.m
        under_glass = ("minecraft:red_bed", "minecraft:respawn_anchor", "minecraft:oak_planks", "somemod:camp_bed")
        extra = {(x, 63, 8): under_glass[x % 4] for x in range(16)}      # a skylight over row 8
        extra.update({(x, 62, 8): "minecraft:stone" for x in range(16)})  # and the floor those stand on

        def top(x, z):
            if z == 8:
                return 64, "minecraft:glass"
            return 63, ("minecraft:red_bed", "minecraft:red_wool", "minecraft:blue_bed", "minecraft:respawn_anchor", "somemod:camp_bed",
                        "minecraft:bed", "minecraft:bedrock", "minecraft:white_bed")[x % 8]
        topi, under, flags, lines, data = self.draw(top, extra=extra)
        for word in (b"_bed", b" bed\n", b"respawn", b"anchor", b"camp"):
            self.assertNotIn(word, data[data.index(b"mcBk"):] + b"\n")
        self.assertEqual([line for line in lines if re.search(r"(^| |_)bed$|respawn", line)], [])
        named = sorted(line.partition(" ")[2] for line in lines if " " in line)
        self.assertEqual(named, ["bedrock", "blue_wool", "glass", "oak_planks", "red_wool", "stone", "white_wool"])
        self.assertEqual(len(lines), len(set(lines)))                # one place a line: nothing to count
        row = [int(topi[0, x]) for x in range(8)]
        self.assertEqual(row[0], row[1])                             # the red bed and the red wool: one and the same place
        self.assertEqual(row[0], row[5])                             # so is a bed with the old name
        self.assertEqual(lines[row[0]], "%02x%02x%02x red_wool" % m.block_colour("minecraft:red_wool")[1])
        self.assertEqual(lines[row[3]], "%02x%02x%02x" % m.block_colour("minecraft:respawn_anchor")[1])      # a colour, as on the colour map
        self.assertEqual(row[4], row[0])                             # another mod's bed is red on the colour map: red wool here
        # under the glass there is one unbroken floor: where a bed or the anchor stands, the block
        # it stands on (the same stone as under the planks' neighbours), never a gap and never wool
        self.assertEqual([name_of(lines, int(under[8, x])) for x in range(16)], ["stone", "stone", "oak_planks", "stone"] * 4)
        self.assertNotIn(0, [int(under[8, x]) for x in range(16)])
        self.assertEqual({name_of(lines, int(topi[8, x])) for x in range(16)}, {"glass"})
        for name, want in (("minecraft:red_bed", True), ("minecraft:bed", True), ("mod:big_bed", True), ("minecraft:respawn_anchor", True),
                           ("minecraft:bedrock", False), ("minecraft:red_wool", False), ("minecraft:seabed", False)):
            self.assertEqual(m.block_private(name), want, name)
        self.assertEqual([m.block_tag(n) for n in ("minecraft:lime_bed", "minecraft:light_blue_bed", "minecraft:odd_bed", "minecraft:respawn_anchor", "minecraft:bedrock")],
                         ["lime_wool", "light_blue_wool", "red_wool", "", "bedrock"])

    def test_a_bed_under_water_leaves_the_sea_floor_whole(self):
        extra = {(x, 60, z): "minecraft:sand" for x in range(16) for z in range(16)}
        extra.update({(4, 61, 4): "minecraft:red_bed", (5, 61, 4): "minecraft:red_bed", (9, 61, 9): "minecraft:respawn_anchor"})
        topi, under, flags, lines, data = self.draw(lambda x, z: (63, "minecraft:water"), extra=extra,
                                                    floor=lambda x, z: 61 if (x, z) in ((4, 4), (5, 4), (9, 9)) else 60)
        self.assertEqual({name_of(lines, int(under[z, x])) for z in range(16) for x in range(16)}, {"sand"})
        self.assertEqual(sorted(line.partition(" ")[2] for line in lines[1:]), ["sand", "water"])

    def test_two_blocks_with_one_line_share_a_place(self):
        topi, _, _, lines, _ = self.draw(lambda x, z: (63, "moda:thing" if x < 8 else "minecraft:stone"))
        import numpy as np
        m, pal = self.m, self.m.Palette()
        a, b = pal.id("moda:one"), pal.id("modb:two")
        pal.rgb[b] = pal.rgb[a]
        ids = np.full((512, 512), a, np.uint16)
        ids[:, 256:] = b
        zero = np.zeros((512, 512), np.int32)
        img, names = m.block_image(ids, zero, zero, np.zeros((512, 512), np.uint16), pal)
        self.assertEqual(len(names.split(b"\n")), 2)
        self.assertEqual(set(((img[..., 0].astype(int) << 8) | img[..., 1]).ravel().tolist()), {1})

    def test_small_things_newer_than_the_first_list_are_looked_under(self):
        for name in ("open_eyeblossom", "closed_eyeblossom", "torchflower_crop", "pitcher_crop", "cocoa", "lightning_rod",
                     "exposed_lightning_rod", "waxed_oxidized_lightning_rod", "wheat", "carrots", "copper_bars", "pale_hanging_moss"):
            self.assertTrue(self.m.looks_under(name), name)
        for name in ("sea_lantern", "jack_o_lantern", "stone", "red_bed", "copper_block", ""):
            self.assertFalse(self.m.looks_under(name), name)

    def test_the_block_under_glass_and_under_small_things(self):
        extra = {}
        for z in range(16):
            extra[(0, 63, z)] = "minecraft:grass_block"              # a poppy on grass
            extra[(1, 66, z)] = "minecraft:oak_planks"               # a glass roof three blocks of air over a floor
            extra[(2, 65, z)] = "minecraft:oak_fence"                # a torch on a fence on cobblestone
            extra[(2, 64, z)] = "minecraft:cobblestone"
            extra[(3, 70, z)] = "minecraft:stone"                    # glass too far above anything
            extra[(4, 62, z)] = "minecraft:water"                    # a lily pad: it sits on the water
            extra[(5, 64, z)] = "minecraft:white_stained_glass"      # glass on glass on a bed
            extra[(5, 63, z)] = "minecraft:red_bed"
            extra[(6, 63, z)] = "somemod:machine"                    # a carpet is a whole block: nothing is looked for
            extra[(7, 63, z)] = "somemod:machine"                    # a door on a block of another mod's
        tops = {0: (64, "poppy"), 1: (70, "glass"), 2: (66, "torch"), 3: (90, "glass"), 4: (63, "lily_pad"),
                5: (65, "glass_pane"), 6: (64, "red_carpet"), 7: (64, "oak_door")}
        top, under, flags, lines, _ = self.draw(lambda x, z: (tops[x][0], "minecraft:" + tops[x][1]) if x in tops else (64, "minecraft:stone"),
                                                extra=extra)
        got = {x: (name_of(lines, int(top[5, x])), name_of(lines, int(under[5, x])) if under[5, x] else None) for x in range(9)}
        self.assertEqual(got, {0: ("poppy", "grass_block"), 1: ("glass", "oak_planks"), 2: ("torch", "cobblestone"),
                               3: ("glass", None), 4: ("lily_pad", "water"), 5: ("glass_pane", None),      # a bed is never shown under anything
                               6: ("red_carpet", None), 7: ("oak_door", ""), 8: ("stone", None)})
        self.assertEqual(lines[int(under[5, 7])], "%02x%02x%02x" % self.m.block_colour("somemod:machine")[1])   # a colour, no name
        self.assertTrue((under[:16, 0] == under[0, 0]).all())        # every column of the row the same

    def test_under_water_is_the_sea_floor_and_how_deep_it_is(self):
        depths = [1, 2, 3, 4, 5, 6, 7, 9, 10, 14, 15, 22, 23, 40, 0, 0]
        extra = {(x, 62 - d, z): "minecraft:sand" if x % 2 else "minecraft:gravel" for x, d in enumerate(depths) if d for z in range(16)}
        top, under, flags, lines, _ = self.draw(lambda x, z: (62, "minecraft:water") if depths[x] else (63, "minecraft:sand"),
                                                floor=lambda x, z: 62 - depths[x] if depths[x] else 63, extra=extra)
        self.assertEqual([int(flags[3, x]) for x in range(16)],
                         [8 | b for b in (0, 1, 2, 2, 3, 3, 4, 4, 5, 5, 6, 6, 7, 7)] + [0, 0])     # 8: water; then one of eight bands
        self.assertEqual([name_of(lines, int(under[3, x])) for x in range(14)], ["gravel", "sand"] * 7)
        self.assertEqual({name_of(lines, int(top[3, x])) for x in range(14)}, {"water"})
        self.assertEqual((int(under[3, 14]), int(under[3, 15])), (0, 0))

    def test_water_whose_floor_the_heightmap_does_not_give_is_looked_under_step_by_step(self):
        extra = {(x, y, z): "minecraft:water" for x in range(16) for z in range(16) for y in (60, 61)}
        extra.update({(x, 59, z): "minecraft:clay" for x in range(16) for z in range(16)})
        top, under, flags, lines, _ = self.draw(lambda x, z: (62, "minecraft:water"), extra=extra)      # no floor given: depth 0
        self.assertEqual({name_of(lines, int(v)) for v in under[:16, :16].reshape(-1)}, {"clay"})
        self.assertEqual({int(v) for v in flags[:16, :16].reshape(-1)}, {8})

    def test_the_shading_of_the_colour_tile_and_a_walls_shadow(self):
        def top(x, z):
            return (64 if z < 4 else 65 if z < 8 else 62 if z < 12 else 61), "minecraft:stone"
        _, _, flags, _, _ = self.draw(top)
        self.assertEqual([int(flags[z, 3]) for z in range(16)],
                         [0, 0, 0, 0, 1, 0, 0, 0, 2 | 4, 0, 0, 0, 2, 0, 0, 0])   # 1 higher than north, 2 lower, 4: two or more lower
        # The same reading as the colour tile's own shading.
        pal = self.m.Palette()
        img = self.m.draw_region(mapworld.region({(0, 0): mapworld.chunk(0, 0, top)}), "over", pal)
        self.assertEqual([int(img[z, 3, 0]) for z in (3, 4, 8, 12)], [125, int(125 * 1.14), int(125 * 0.84), int(125 * 0.84)])

    def test_lava_has_no_shading(self):
        _, _, flags, lines, _ = self.draw(lambda x, z: (64 - z, "minecraft:lava"))
        self.assertEqual(int(flags.max()), 0)
        self.assertEqual(lines[1], "d9702a lava")

    def test_only_the_games_own_plain_names_are_carried(self):
        m = self.m
        for name, want in (("minecraft:oak_planks", "oak_planks"), ("oak_planks", "oak_planks"), ("minecraft:a", "a"),
                           ("minecraft:" + "a" * 48, "a" * 48), ("minecraft:" + "a" * 49, ""), ("minecraft:", ""),
                           ("somemod:oak_planks", ""), ("minecraft:Oak_Planks", ""), ("minecraft:oak planks", ""),
                           ("minecraft:oak\nplanks", ""), ("minecraft:oak-planks", ""), ("minecraft:oak.planks", ""),
                           ("minecraft:oak/planks", ""), ("minecraft:<b>", ""), ("minecraft:x\x00", ""), ("minecraft:é", ""),
                           ("a:b:minecraft:stone", ""), ("minecraft:minecraft:stone", ""), (":stone", "stone"), ("", "")):
            self.assertEqual(m.block_tag(name), want, repr(name))
        hostile = ["somemod:odd_block", "minecraft:Bad Name", "minecraft:x\ny", "evil:<script>alert(1)</script>", "minecraft:" + "q" * 60]
        _, _, _, lines, data = self.draw(lambda x, z: (64, hostile[x % len(hostile)]))
        self.assertEqual(len(lines), 1 + len(hostile))
        for line in lines:
            self.assertRegex(line, r"^[0-9a-f]{6}\Z")                 # each a colour, none a name
        for word in (b"somemod", b"odd_block", b"Bad", b"script", b"qqqq"):
            self.assertNotIn(word, data)

    def test_what_the_map_looks_under(self):
        m = self.m
        yes = ("glass", "glass_pane", "red_stained_glass", "red_stained_glass_pane", "tinted_glass", "iron_bars", "poppy", "dandelion",
               "short_grass", "grass", "tall_grass", "fern", "torch", "wall_torch", "redstone_torch", "soul_lantern", "lantern",
               "oak_sapling", "oak_fence", "oak_fence_gate", "cobblestone_wall", "oak_sign", "oak_wall_sign", "white_banner",
               "stone_button", "oak_pressure_plate", "rail", "powered_rail", "oak_door", "candle", "red_candle", "wheat", "carrots",
               "sugar_cane", "lily_pad", "ladder", "vine", "redstone_wire", "lever", "potted_poppy", "flower_pot", "chain",
               "iron_chain", "pointed_dripstone", "amethyst_cluster", "small_amethyst_bud", "tube_coral", "tube_coral_fan",
               "crimson_fungus", "skeleton_skull", "player_head", "scaffolding", "fire", "end_rod")
        no = ("", "stone", "grass_block", "oak_planks", "oak_stairs", "oak_slab", "red_carpet", "oak_trapdoor", "oak_leaves", "water",
              "lava", "ice", "snow", "sea_lantern", "jack_o_lantern", "tube_coral_block", "mushroom_stem", "red_mushroom_block",
              "crimson_stem", "bamboo_block", "bamboo_planks", "rooted_dirt", "mangrove_roots", "nether_wart_block", "red_bed",
              "chest", "farmland", "dirt_path", "campfire", "hay_block", "amethyst_block", "budding_amethyst", "azalea")
        for tag in yes:
            self.assertTrue(m.looks_under(tag), tag)
        for tag in no:
            self.assertFalse(m.looks_under(tag), tag)
        pal = m.Palette()
        self.assertFalse(pal.under[pal.id("somemod:glass")])         # another mod's: never
        self.assertFalse(pal.under[pal.id("minecraft:water")])       # water is looked under in its own way (the sea floor)
        self.assertTrue(pal.under[pal.id("minecraft:glass")])
        self.assertEqual((pal.tag[pal.id("minecraft:air")], pal.tag[pal.id("minecraft:cave_air")]), ("", ""))

    def test_a_list_never_grows_past_its_limit(self):
        import numpy as np
        m, pal = self.m, self.m.Palette()
        n = m.BLOCK_NAMES + 300
        first = pal.id("mod:b0")
        for i in range(1, n):
            pal.id(f"mod:b{i}")
        ids = (first + np.arange(512 * 512) % n).reshape(512, 512).astype(np.uint16)
        zero = np.zeros((512, 512), np.int32)
        img, names = m.block_image(ids, zero, zero, np.zeros((512, 512), np.uint16), pal)
        self.assertEqual(len(names.split(b"\n")), m.BLOCK_NAMES)
        self.assertEqual(m.BLOCK_NAMES, maps.BLOCK_NAMES)
        data = m.png_bytes(img, names)
        top, _, _, lines = cells(m, data)
        self.assertEqual(int(top.max()), m.BLOCK_NAMES - 1)
        self.assertEqual(int((top == 0).sum()), int((ids >= first + m.BLOCK_NAMES - 1).sum()))    # past the limit: nothing, not another block
        self.assertLess(len(data), maps.MAX_TILE_BYTES)

    def test_the_nether_under_its_roof(self):
        extra = {(x, 40, z): "minecraft:netherrack" for x in range(16) for z in range(16)}
        extra.update({(x, 127, z): "minecraft:bedrock" for x in range(16) for z in range(16)})
        extra.update({(x, 41, z): "minecraft:crimson_fungus" for x in range(4) for z in range(16)})
        top, under, flags, lines, _ = self.draw(lambda x, z: (127, "minecraft:bedrock"), dim="nether", extra=extra, ypos=0)
        self.assertEqual((name_of(lines, int(top[0, 0])), name_of(lines, int(under[0, 0]))), ("crimson_fungus", "netherrack"))
        self.assertEqual((name_of(lines, int(top[0, 9])), int(under[0, 9])), ("netherrack", 0))

    def test_the_rendered_world(self):
        with tempfile.TemporaryDirectory() as tmp:
            data, out = os.path.join(tmp, "data"), os.path.join(tmp, "out")
            mapworld.make_world(data, new=True)
            self.m.render(data, "world", out, log=quiet)
            files = all_files(out)
        top, under, flags, lines = cells(self.m, files["over/b/0_0.png"])
        self.assertEqual(sorted(lines), ["000000", "3a5ebe water", "6fa544 grass_block", "%02x%02x%02x" % self.m.block_colour("somemod:odd_block")[1]])
        self.assertEqual((name_of(lines, int(top[0, 0])), name_of(lines, int(top[3, 3])), int(flags[3, 3]) & 8), ("grass_block", "water", 8))
        self.assertEqual(int(flags[8, 0]), 1)                         # the step up at z = 8
        self.assertEqual(int(top[0, 16]), 0)                          # the unfinished chunk: nothing
        self.assertEqual(cells(self.m, files["nether/b/0_0.png"])[3][1:], ["d9702a lava", "6e2a2a netherrack"])
        self.assertEqual(cells(self.m, files["end/b/0_0.png"])[3][1:], ["dbde9e end_stone"])
        for name, data in files.items():                              # only a which-block file is one
            if name.endswith(".png"):
                self.assertEqual(maps.is_block_tile(data), "/b/" in name, name)


@NEEDS_NUMPY
class Markers(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.m = load_map()

    def test_portal_blocks_that_touch_are_one_portal(self):
        frame = [(10 + dx, 64 + dy, 5) for dx in (0, 1) for dy in (0, 1, 2)]
        other = [(10 + dx, 64 + dy, 7) for dx in (0, 1) for dy in (0, 1, 2)]       # two blocks away: another portal
        self.assertEqual(self.m.merge_portals(frame + other), [[10, 64, 5], [10, 64, 7]])
        self.assertEqual(self.m.merge_portals([]), [])
        self.assertEqual(self.m.merge_portals([(0, 0, 0), (1, 1, 1)]), [[0, 0, 0], [1, 1, 1]])   # corners don't touch
        big = [(x, y, 0) for x in range(21) for y in range(21)]                    # the largest portal there is
        self.assertEqual(self.m.merge_portals(big), [[10, 0, 0]])

    def test_markers_are_capped(self):
        many = [(x * 3, 64, 0) for x in range(self.m.MAX_MARKERS + 50)]
        self.assertEqual(len(self.m.merge_portals(many)), self.m.MAX_MARKERS)

    def test_poi_records_are_checked(self):
        import numpy as np
        ok = mapworld.poi([("minecraft:home", 1, 2, 3), ("minecraft:nether_portal", -5, 70, 9)])
        self.assertEqual(sorted(self.m.poi_records(mapworld.region({(0, 0): ok}))),
                         [("minecraft:home", 1, 2, 3), ("minecraft:nether_portal", -5, 70, 9)])
        odd = mapworld.nbt({"Sections": {
            "0": {"Records": [{"pos": IA([1, 2]), "type": "minecraft:home"},                # two numbers
                              {"pos": IA([40_000_000, 64, 0]), "type": "minecraft:home"},   # outside the world
                              {"pos": IA([0, 9999, 0]), "type": "minecraft:home"},
                              {"pos": "1,2,3", "type": "minecraft:home"},
                              {"pos": IA([7, 8, 9]), "type": I(4)},
                              {"type": "minecraft:home"},
                              {"pos": IA([4, 5, 6]), "type": "minecraft:home"}]},
            "1": "not a section", "2": {"Records": "not a list"}, "3": {"Records": [I(1)]}}})
        got = list(self.m.poi_records(mapworld.region({(0, 0): odd, (1, 0): b"\x0a\0\0garbage",
                                                       (2, 0): mapworld.nbt({"Sections": [I(1)]})})))
        self.assertEqual(got, [("minecraft:home", 4, 5, 6)])
        self.assertTrue(all(type(v) is int for v in got[0][1:]), np.__name__)        # plain ints, for the JSON

    def test_spawn_is_checked(self):
        with tempfile.TemporaryDirectory() as d:
            def spawn(data):
                with open(os.path.join(d, "level.dat"), "wb") as f:
                    f.write(data)
                return self.m.read_spawn(d)
            self.assertEqual(spawn(mapworld.level_dat(-5, 70, 12)), {"x": -5, "y": 70, "z": 12})
            self.assertIsNone(spawn(mapworld.level_dat(40_000_000, 70, 12)))
            self.assertIsNone(spawn(mapworld.level_dat(0, 5000, 0)))
            self.assertIsNone(spawn(b"not gzip"))
            self.assertIsNone(spawn(gzip.compress(b"\x0a\0\0garbage")))
            self.assertIsNone(spawn(gzip.compress(mapworld.nbt({"Data": {"SpawnX": "8", "SpawnY": I(1), "SpawnZ": I(1)}}))))
            self.assertIsNone(spawn(gzip.compress(mapworld.nbt({"Data": I(1)}))))
            self.assertIsNone(spawn(mapworld.level_dat(1, 2, 3)[:40]))
            self.assertIsNone(spawn(b""))
            os.remove(os.path.join(d, "level.dat"))
            self.assertIsNone(self.m.read_spawn(d))


NEWCOMER = "0b6c4e3a-4444-3aaa-8bbb-000000000004"


@NEEDS_NUMPY
class PlayerBeds(World):
    """Beds: a player's own (where they respawn, named from usercache.json) apart from every
    other bed. Player files and usercache.json are untrusted like the rest of the save."""

    def over(self):
        self.render()
        return self.json("markers.json")["over"]

    def homes(self, *beds):
        path = os.path.join(mapworld.dim_folder(self.world, "overworld", self.new), "poi", "r.0.0.mca")
        mapworld.write(path, mapworld.region({(6, 12): mapworld.poi([("minecraft:home", *b) for b in beds])}))

    def test_the_fixture_has_player_files_where_the_game_keeps_them(self):
        self.assertTrue(os.path.isfile(os.path.join(mapworld.player_dir(self.world, self.new), mapworld.ALEX + ".dat")))
        self.assertTrue(os.path.isfile(os.path.join(self.data, "usercache.json")))

    def test_a_players_bed_has_their_name_and_the_rest_are_all_beds(self):
        self.homes((104, 64, 201), (130, 64, 230), (-40, -18, 12))      # Alex's, a village's, one in a structure underground
        self.assertEqual(self.over()["beds"], [[104, 64, 201, "Alex"]])
        self.assertEqual(self.over()["allbeds"], [[-40, -18, 12], [130, 64, 230]])

    def test_respawn_points_that_are_not_a_bed_in_the_overworld_are_left_out(self):
        # Sam's is a respawn anchor in the Nether; Kim never slept; a /spawnpoint on open ground has no bed.
        mapworld.player(self.world, mapworld.KIM, (500, 70, 500), new=self.new)
        self.homes((104, 64, 201), (12, 41, 25))
        over = self.over()
        self.assertEqual((over["beds"], over["allbeds"]), ([[104, 64, 201, "Alex"]], [[12, 41, 25]]))

    def test_the_foot_of_the_bed_counts(self):
        mapworld.player(self.world, mapworld.KIM, (130, 64, 231), new=self.new)        # one block from the head
        mapworld.player(self.world, mapworld.SAM, (132, 64, 232), new=self.new)        # two blocks: not this bed
        self.homes((104, 64, 201), (130, 64, 230))
        self.assertEqual(self.over()["beds"], [[104, 64, 201, "Alex"], [130, 64, 230, None]])   # Kim: not in usercache
        self.assertEqual(self.over()["allbeds"], [])

    def test_two_players_sharing_a_bed(self):
        mapworld.player(self.world, mapworld.SAM, (104, 64, 201), new=self.new)
        self.assertEqual(self.over()["beds"], [[104, 64, 201, "Alex"], [104, 64, 201, "Sam"]])

    def test_without_usercache_a_bed_is_still_a_players_bed(self):
        os.remove(os.path.join(self.data, "usercache.json"))
        self.assertEqual(self.over()["beds"], [[104, 64, 201, None]])

    def test_hostile_usercache(self):
        cache = os.path.join(self.data, "usercache.json")
        for junk in (b"", b"{", b"{}", b"5", b'"x"', b"[5, null, []]", b"[" * 5000 + b"]" * 5000, b"\xff\xfe",
                     json.dumps([{"uuid": mapworld.ALEX, "name": n} for n in ("<b>", "x" * 17, "", 5, None, "Al ex", "Alex\n")]).encode(),
                     json.dumps([{"uuid": mapworld.ALEX.replace("-", ""), "name": "Alex"}, {"uuid": "../Alex", "name": "Alex"},
                                 {"uuid": 5, "name": "Alex"}, {"name": "Alex"}]).encode()):
            mapworld.write(cache, junk)
            self.assertEqual(self.over()["beds"], [[104, 64, 201, None]], junk[:40])
        mapworld.write(cache, json.dumps([{"uuid": mapworld.ALEX.upper(), "name": "Alex_2"}]).encode())
        self.assertEqual(self.over()["beds"], [[104, 64, 201, "Alex_2"]])
        os.remove(cache)
        os.symlink(os.path.join(self.tmp.name, "elsewhere.json"), cache)
        mapworld.write(os.path.join(self.tmp.name, "elsewhere.json"), json.dumps([{"uuid": mapworld.ALEX, "name": "Alex"}]).encode())
        self.assertEqual(self.over()["beds"], [[104, 64, 201, None]])                 # a link is not followed

    def test_hostile_player_files(self):
        folder = mapworld.player_dir(self.world, self.new)
        os.remove(os.path.join(folder, mapworld.ALEX + ".dat"))
        good = mapworld.player_file((104, 64, 201), new=self.new)
        for name, data in (("not-a-uuid.dat", good), (mapworld.ALEX.upper() + ".dat", good), (mapworld.ALEX + ".dat_old", good),
                           (mapworld.ALEX + ".dat.tmp", good), ("." + mapworld.ALEX + ".dat", good)):
            mapworld.write(os.path.join(folder, name), data)
        self.assertEqual(self.over()["beds"], [])                                       # not a player file
        for f in os.listdir(folder):
            os.remove(os.path.join(folder, f))
        path = os.path.join(folder, mapworld.ALEX + ".dat")
        for junk in (b"", b"x", good[:20], gzip.compress(b""), gzip.compress(b"\x0a\0\0" + b"\x0a\0\x01a" * 60), bytes(100),
                     gzip.compress(mapworld.nbt({"respawn": {"pos": mapworld.IA([1, 2]), "dimension": "minecraft:overworld"}})),
                     gzip.compress(mapworld.nbt({"respawn": {"pos": mapworld.LA([104, 64, 201])}})),
                     gzip.compress(mapworld.nbt({"respawn": "x"})),
                     gzip.compress(mapworld.nbt({"respawn": {"pos": mapworld.IA([104, 64, 201]), "dimension": mapworld.I(0)}})),
                     gzip.compress(mapworld.nbt({"SpawnX": "104", "SpawnY": mapworld.I(64), "SpawnZ": mapworld.I(201)})),
                     gzip.compress(mapworld.nbt({"SpawnX": mapworld.I(104), "SpawnY": mapworld.I(64), "SpawnZ": mapworld.I(201),
                                                 "SpawnDimension": mapworld.I(5)})),
                     gzip.compress(mapworld.nbt({"SpawnX": mapworld.I(40_000_000), "SpawnY": mapworld.I(64), "SpawnZ": mapworld.I(201)}))):
            mapworld.write(path, junk)
            self.assertEqual(self.over()["beds"], [], junk[:40])
        mapworld.write(path, b"\x1f\x8b" + bytes(self.m.MAX_PLAYER_BYTES))                 # too large to read
        self.assertEqual(self.over()["beds"], [])
        os.remove(path)
        elsewhere = os.path.join(self.tmp.name, "alex.dat")
        mapworld.write(elsewhere, good)
        os.symlink(elsewhere, path)                                                     # a link is not followed
        self.assertEqual(self.over()["beds"], [])
        os.remove(path)
        os.mkdir(path)                                                                  # nor is a folder read
        self.assertEqual(self.over()["beds"], [])

    def test_a_player_folder_that_is_a_link_is_not_followed(self):
        folder = mapworld.player_dir(self.world, self.new)
        os.rename(folder, folder + "-real")
        os.symlink(folder + "-real", folder)
        self.assertEqual(self.over()["beds"], [])

    def test_the_number_of_player_files_is_capped(self):
        self.m.MAX_PLAYERS = 2
        for i in range(5):
            mapworld.player(self.world, "00000000-0000-3000-8000-00000000000%d" % i, (104, 64, 201), new=self.new)
        self.assertEqual(len(self.over()["beds"]), 2)        # the first two by name; Alex's comes after them

    def test_a_world_that_kept_both_folders(self):
        # An old world opened by 26.x: players/data is read first, playerdata only for anyone not in it.
        other = not self.new
        mapworld.player(self.world, mapworld.ALEX, (500, 64, 500), new=other)          # Alex in the other folder too
        mapworld.player(self.world, NEWCOMER, (104, 64, 201), new=other)               # someone only there
        got = self.over()["beds"]
        if self.new:      # Alex's own file wins over the copy in playerdata; the newcomer's is read from there
            self.assertEqual(got, [[104, 64, 201, "Alex"], [104, 64, 201, None]])
        else:             # here players/data is the other folder, and wins: Alex's says 500 (no bed)
            self.assertEqual(got, [[104, 64, 201, None]])


@NEEDS_NUMPY
class PlayerBedsNew(PlayerBeds):
    """The same, with player files as 26.x keeps them (players/data, respawn: {pos, dimension})."""

    new = True

    def test_the_fixture_is_the_26_format(self):
        with open(os.path.join(self.world, "players", "data", mapworld.ALEX + ".dat"), "rb") as f:
            d = self.m.nbt_load(gzip.decompress(f.read()), True)
        self.assertNotIn("SpawnX", d)
        self.assertEqual((list(d["respawn"]["pos"]), d["respawn"]["dimension"]), ([104, 64, 201], "minecraft:overworld"))
        self.assertFalse(os.path.exists(os.path.join(self.world, "playerdata")))


@NEEDS_NUMPY
class Incremental(World):
    def test_second_run_draws_nothing(self):
        self.assertEqual(self.render()["drawn"], 4)
        first = all_files(self.out)
        again = self.render()
        self.assertEqual((again["drawn"], again["left"], again["chunks"]), (0, 0, 0))
        second = all_files(self.out)
        self.assertEqual({k: v for k, v in first.items() if k.endswith(".png")},
                         {k: v for k, v in second.items() if k.endswith(".png")})
        self.assertEqual(json.loads(first["map.json"])["dims"], json.loads(second["map.json"])["dims"])
        self.assertEqual(json.loads(first["state.json"]), json.loads(second["state.json"]))

    def test_a_changed_region_redraws_only_its_tiles(self):
        self.render()
        before, files = self.json("map.json")["dims"], all_files(self.out)
        path = os.path.join(self.world, "region", "r.-1.-1.mca")
        mapworld.write(path, mapworld.region({(31, 31): mapworld.chunk(-1, -1, lambda x, z: (63, "minecraft:stone"))}))
        os.utime(path, ns=(time.time_ns() + 5_000_000_000,) * 2)   # certainly a new time
        s = self.render()
        self.assertEqual((s["drawn"], s["chunks"], s["left"]), (1, 1, 0))
        after, now = self.json("map.json")["dims"], all_files(self.out)
        for level in "0123":
            self.assertNotEqual(after["over"]["tiles"][level]["-1_-1"], before["over"]["tiles"][level]["-1_-1"], level)
            self.assertEqual(after["over"]["tiles"][level]["0_0"], before["over"]["tiles"][level]["0_0"], level)
            self.assertNotEqual(now[f"over/{level}/-1_-1.png"], files[f"over/{level}/-1_-1.png"])
            self.assertEqual(after["over"]["tiles"][level]["-1_-1"], zlib.crc32(now[f"over/{level}/-1_-1.png"]))
        self.assertEqual((after["nether"]["tiles"], after["end"]["tiles"]), (before["nether"]["tiles"], before["end"]["tiles"]))
        self.assertEqual({k for k in now if now[k] != files.get(k) and k.endswith(".png")},
                         {f"over/{level}/-1_-1.png" for level in "0123b"})
        self.assertNotEqual(after["over"]["blocks"]["-1_-1"], before["over"]["blocks"]["-1_-1"])
        self.assertEqual(after["over"]["blocks"]["0_0"], before["over"]["blocks"]["0_0"])
        self.assertEqual(tuple(self.tile("over/0/-1_-1.png")[500, 500]), (125, 125, 125, 255))
        self.assertEqual(self.render()["drawn"], 0)

    def test_a_touched_but_unchanged_region_keeps_its_version(self):
        self.render()
        before = self.json("map.json")["dims"]
        path = os.path.join(self.world, "region", "r.0.0.mca")
        os.utime(path, ns=(time.time_ns() + 5_000_000_000,) * 2)
        self.assertEqual(self.render()["drawn"], 1)                 # read again ...
        self.assertEqual(self.json("map.json")["dims"]["over"]["tiles"], before["over"]["tiles"])   # ... same picture

    def test_a_region_that_is_gone_takes_its_tiles_with_it(self):
        self.render()
        os.remove(os.path.join(self.world, "region", "r.-1.-1.mca"))
        self.assertEqual(self.render()["drawn"], 0)
        tiles = self.json("map.json")["dims"]["over"]["tiles"]
        self.assertEqual({level: sorted(t) for level, t in tiles.items()}, {level: ["0_0"] for level in "0123"})
        self.assertEqual(sorted(k for k in all_files(self.out) if k.startswith("over/")),
                         [f"over/{level}/0_0.png" for level in "0123bh"])    # its heights and its blocks went with it
        self.assertEqual(sorted(self.json("map.json")["dims"]["over"]["blocks"]), ["0_0"])

    def test_a_region_that_became_unreadable_loses_its_tile(self):
        self.render()
        path = os.path.join(self.world, "region", "r.-1.-1.mca")
        mapworld.write(path, b"\xff" * 12288)
        s = self.render()
        self.assertEqual(s["drawn"], 0)
        self.assertNotIn("-1_-1", self.json("map.json")["dims"]["over"]["tiles"]["0"])
        self.assertFalse(os.path.exists(os.path.join(self.out, "over", "0", "-1_-1.png")))
        self.assertFalse(os.path.exists(os.path.join(self.out, "over", "h", "-1_-1.png")))     # nor its heights

    # -- which block (b/): beside every level-0 tile, in all three dimensions --

    def test_a_tile_drawn_before_which_block_was_kept_is_drawn_once_more(self):
        """What a map drawn by the version before looks like: every tile, no b folder, no "blocks" in the index."""
        # (test_tiles_of_an_earlier_format_are_drawn_again: the same for which-block tiles that named beds)
        self.render()
        first = all_files(self.out)
        for name in [k for k in first if "/b/" in k]:
            os.remove(os.path.join(self.out, name))
        index = self.json("map.json")
        for d in index["dims"].values():
            del d["blocks"]
        mapworld.write(os.path.join(self.out, "map.json"), json.dumps(index).encode())
        seen = self.watch()
        s = self.render()
        self.assertEqual((s["drawn"], s["left"], s["bad"]), (4, 0, 0))            # every region of every dimension, once
        again = all_files(self.out)
        self.assertEqual({k: v for k, v in again.items() if k.endswith(".png")},
                         {k: v for k, v in first.items() if k.endswith(".png")})
        self.assertEqual(json.loads(again["map.json"])["dims"], json.loads(first["map.json"])["dims"])
        for n in range(2):                                                        # and then never again
            seen["read"].clear()
            self.assertEqual((self.render()["drawn"], seen["read"]), (0, []), n)

    def test_tiles_of_an_earlier_format_are_drawn_again(self):
        """Format 1 named beds. Its tiles are still on disk and in the index after an update: every one
        is replaced by the first pass, and until then the page lists none (tests/test_mappage.py)."""
        self.render()
        first = all_files(self.out)
        old = b"an earlier format's tile"
        for name in [k for k in first if "/b/" in k]:
            mapworld.write(os.path.join(self.out, name), old)
        for bv in (1, None):
            index = self.json("map.json")
            for d in index["dims"].values():
                d["bv"] = bv
                if bv is None:
                    del d["bv"]
            mapworld.write(os.path.join(self.out, "map.json"), json.dumps(index).encode())
            s = self.render()
            self.assertEqual((s["drawn"], s["left"], s["bad"]), (4, 0, 0), bv)
            again = all_files(self.out)
            self.assertEqual({k: v for k, v in again.items() if k.endswith(".png")}, {k: v for k, v in first.items() if k.endswith(".png")})
            self.assertEqual({d["bv"] for d in json.loads(again["map.json"])["dims"].values()}, {self.m.BLOCK_FORMAT})
            self.assertEqual(self.render()["drawn"], 0)
        self.assertEqual(self.m.BLOCK_FORMAT, maps.BLOCK_FORMAT)

    def test_one_missing_which_block_file_redraws_only_its_own_tile(self):
        self.render()
        first = all_files(self.out)
        os.remove(os.path.join(self.out, "nether", "b", "0_0.png"))
        seen = self.watch()
        self.assertEqual(self.render()["drawn"], 1)
        self.assertEqual(seen["read"], [os.path.join("world", "DIM-1", "region", "r.0.0.mca")])
        self.assertEqual(all_files(self.out)["nether/b/0_0.png"], first["nether/b/0_0.png"])
        seen["read"].clear()
        self.assertEqual((self.render()["drawn"], seen["read"]), (0, []))

    def test_which_block_follows_a_changed_region_and_goes_when_its_tile_goes(self):
        self.render()
        path = os.path.join(self.world, "region", "r.-1.-1.mca")
        mapworld.write(path, mapworld.region({(31, 31): mapworld.chunk(-1, -1, lambda x, z: (63, "minecraft:stone"))}))
        os.utime(path, ns=(time.time_ns() + 5_000_000_000,) * 2)
        self.render()
        with open(os.path.join(self.out, "over", "b", "-1_-1.png"), "rb") as f:
            self.assertEqual(maps.block_names(f.read()), [b"000000", b"7d7d7d stone"])
        mapworld.write(path, mapworld.region({(31, 31): mapworld.chunk(-1, -1, mapworld.grass, status="minecraft:features")}))
        os.utime(path, ns=(time.time_ns() + 9_000_000_000,) * 2)
        self.render()
        self.assertFalse(os.path.exists(os.path.join(self.out, "over", "b", "-1_-1.png")))
        self.assertEqual(sorted(self.json("map.json")["dims"]["over"]["blocks"]), ["0_0"])

    # -- heights (over/h, end/h): they follow their tile --

    def heights(self):
        return sorted(k for k in all_files(self.out) if "/h/" in k)

    def y(self, rel, x, z):
        with open(os.path.join(self.out, rel), "rb") as f:
            return maps.height_at(f.read(), x, z)

    def test_heights_follow_a_changed_region(self):
        self.render()
        self.assertEqual(self.heights(), ["end/h/0_0.png", "over/h/-1_-1.png", "over/h/0_0.png"])
        self.assertEqual(self.y("over/h/-1_-1.png", 500, 500), 63)
        files = all_files(self.out)
        path = os.path.join(self.world, "region", "r.-1.-1.mca")
        mapworld.write(path, mapworld.region({(31, 31): mapworld.chunk(-1, -1, lambda x, z: (-12 + x, "minecraft:stone"))}))
        os.utime(path, ns=(time.time_ns() + 5_000_000_000,) * 2)
        self.assertEqual(self.render()["drawn"], 1)
        self.assertEqual([self.y("over/h/-1_-1.png", 496 + x, 500) for x in (0, 11, 12, 15)], [-12, -1, 0, 3])   # below zero too
        now = all_files(self.out)
        self.assertEqual({k for k in now if "/h/" in k and now[k] != files[k]}, {"over/h/-1_-1.png"})
        self.assertEqual([k for k in now if k.endswith(".tmp")], [])

    def test_heights_go_when_the_region_goes(self):
        self.render()
        os.remove(os.path.join(self.world, "region", "r.-1.-1.mca"))
        os.remove(os.path.join(self.world, "DIM1", "region", "r.0.0.mca"))
        self.render()
        self.assertEqual(self.heights(), ["over/h/0_0.png"])
        self.assertEqual(self.json("map.json")["dims"]["end"]["tiles"]["0"], {})

    def test_a_region_whose_chunks_are_no_longer_finished_loses_its_heights_with_its_tile(self):
        self.render()
        path = os.path.join(self.world, "region", "r.-1.-1.mca")
        mapworld.write(path, mapworld.region({(31, 31): mapworld.chunk(-1, -1, mapworld.grass, status="minecraft:features"),
                                              (30, 31): mapworld.chunk(-2, -1, mapworld.grass, status="minecraft:features")}))
        os.utime(path, ns=(time.time_ns() + 5_000_000_000,) * 2)
        self.assertEqual(self.render()["drawn"], 0)
        self.assertEqual(self.heights(), ["end/h/0_0.png", "over/h/0_0.png"])
        self.assertFalse(os.path.exists(os.path.join(self.out, "over", "0", "-1_-1.png")))

    def test_a_tile_drawn_before_heights_were_kept_is_drawn_once_more(self):
        """What a map drawn by the version before looks like: every tile, no h folder."""
        self.render()
        first = all_files(self.out)
        for name in self.heights():
            os.remove(os.path.join(self.out, name))
        os.rmdir(os.path.join(self.out, "over", "h"))
        os.rmdir(os.path.join(self.out, "end", "h"))
        seen = self.watch()
        s = self.render()
        self.assertEqual((s["drawn"], s["left"], s["bad"]), (3, 0, 0))            # the Overworld's two and the End's; not the Nether's
        self.assertEqual(sorted(seen["read"]), [os.path.join("world", "DIM1", "region", "r.0.0.mca")] + [
            os.path.join("world", "region", n) for n in ("r.-1.-1.mca", "r.0.0.mca")])
        self.assertEqual(all_files(self.out).keys(), first.keys())
        again = all_files(self.out)
        self.assertEqual({k: v for k, v in again.items() if k.endswith(".png")},
                         {k: v for k, v in first.items() if k.endswith(".png")})   # the same pictures, the same heights
        self.assertEqual(json.loads(again["map.json"])["dims"]["over"]["tiles"], json.loads(first["map.json"])["dims"]["over"]["tiles"])
        for n in range(2):                                                        # and then never again
            seen["read"].clear()
            seen["draw"] = 0
            self.assertEqual(self.render()["drawn"], 0, n)
            self.assertEqual((seen["read"], seen["draw"]), ([], 0), n)

    def test_one_missing_heights_file_redraws_only_its_own_tile(self):
        self.render()
        first = all_files(self.out)
        os.remove(os.path.join(self.out, "over", "h", "-1_-1.png"))
        seen = self.watch()
        self.assertEqual(self.render()["drawn"], 1)
        self.assertEqual(seen["read"], [os.path.join("world", "region", "r.-1.-1.mca")])
        self.assertEqual(all_files(self.out)["over/h/-1_-1.png"], first["over/h/-1_-1.png"])
        seen["read"].clear()
        self.assertEqual((self.render()["drawn"], seen["read"]), (0, []))

    def test_a_missing_heights_file_never_makes_a_region_with_nothing_to_draw_be_read_again(self):
        self.edge()
        self.render()
        seen = self.watch()
        self.assertEqual((self.render()["drawn"], seen["read"]), (0, []))         # 3,3 and 5,5 have no tile and so no heights
        self.assertEqual([k for k in self.heights() if "3_3" in k or "5_5" in k], [])

    def test_the_nether_never_gets_heights_and_is_not_redrawn_for_lack_of_them(self):
        self.render()
        seen = self.watch()
        self.render()
        self.assertEqual(seen["read"], [])
        self.assertFalse(os.path.exists(os.path.join(self.out, "nether", "h")))
        # A file put there by hand is not the renderer's, and nothing of it is listed in the index.
        mapworld.write(os.path.join(self.out, "nether", "h", "0_0.png"), b"x")
        self.render()
        self.assertNotIn("h", self.json("map.json")["dims"]["nether"]["tiles"])

    def test_broken_state_files_mean_a_fresh_start(self):
        self.render()
        want = {k: v for k, v in all_files(self.out).items() if k.endswith(".png")}
        for name, junk in (("state.json", b"{not json"), ("map.json", b"[1, 2]"), ("state.json", b'{"v": 2}'),
                           ("map.json", b'{"dims": {"over": 5, "nether": {"tiles": 7}}}')):
            mapworld.write(os.path.join(self.out, name), junk)
            self.render()
            self.assertEqual({k: v for k, v in all_files(self.out).items() if k.endswith(".png")}, want, name)
            self.assertEqual(sorted(self.json("map.json")["dims"]["over"]["tiles"]["0"]), ["-1_-1", "0_0"], name)

    # -- a region with nothing to draw (the world's edge: chunks the game has not finished) --

    def edge(self, name="r.3.3.mca", status="minecraft:features"):
        """Add an Overworld region whose only chunk is unfinished. Returns its path."""
        path = os.path.join(self.world, "region", name)
        mapworld.write(path, mapworld.region({(4, 4): mapworld.chunk(100, 100, mapworld.grass, status=status)}))
        self.assertGreater(os.path.getsize(path), 8192)              # not just an empty header
        return path

    def watch(self):
        """Count what the renderer reads and tries to draw: {"read": [file names], "drawn": n}."""
        seen = {"read": [], "draw": 0}
        read_file, draw_region = self.m.read_file, self.m.region_arrays     # what render() calls for each region

        def reading(path, *a, **k):
            if path.endswith(".mca") and os.sep + "region" + os.sep in path:
                seen["read"].append(os.path.relpath(path, self.data))
            return read_file(path, *a, **k)

        def drawing(*a, **k):
            seen["draw"] += 1
            return draw_region(*a, **k)
        self.m.read_file, self.m.region_arrays = reading, drawing
        self.addCleanup(lambda: (setattr(self.m, "read_file", read_file), setattr(self.m, "region_arrays", draw_region)))
        return seen

    def test_a_region_with_nothing_to_draw_is_marked_and_not_read_again(self):
        path = self.edge()
        rel = os.path.join("world", "region", "r.3.3.mca")
        seen = self.watch()
        s = self.render()
        self.assertEqual((s["drawn"], s["chunks"], s["left"], s["bad"]), (4, 5, 0, 0))
        self.assertEqual(seen["read"].count(rel), 1)                 # looked at once ...
        self.assertEqual(seen["draw"], 6)                            # the four with a tile, this one and the empty 5,5
        st = os.stat(path)
        self.assertEqual(self.json("state.json")["over"]["3_3"], [st.st_mtime_ns, st.st_size, 0])
        self.assertNotIn("3_3", self.json("map.json")["dims"]["over"]["tiles"]["0"])
        self.assertFalse(os.path.exists(os.path.join(self.out, "over", "0", "3_3.png")))
        files = all_files(self.out)
        for n in range(3):                                           # ... and never again while it is the same file
            seen["read"].clear()
            seen["draw"] = 0
            s = self.render()
            self.assertEqual((s["drawn"], s["chunks"], s["left"]), (0, 0, 0), n)
            self.assertEqual((seen["read"], seen["draw"]), ([], 0), n)
            self.assertEqual(self.json("state.json")["over"]["3_3"], [st.st_mtime_ns, st.st_size, 0])
        after = all_files(self.out)
        self.assertEqual({k: v for k, v in files.items() if k.endswith(".png")},
                         {k: v for k, v in after.items() if k.endswith(".png")})
        self.assertEqual(json.loads(files["map.json"])["dims"], json.loads(after["map.json"])["dims"])

    def test_an_empty_region_file_is_marked_the_same_way(self):
        seen = self.watch()
        self.render()
        self.assertEqual(self.json("state.json")["over"]["5_5"][1:], [8192, 0])
        seen["read"].clear()
        self.render()
        self.assertEqual(seen["read"], [])

    def test_it_is_read_again_once_the_file_changes(self):
        path = self.edge()
        rel = os.path.join("world", "region", "r.3.3.mca")
        seen = self.watch()
        self.render()
        seen["read"].clear()
        os.utime(path, ns=(time.time_ns() + 5_000_000_000,) * 2)     # touched: another time, the same bytes
        s = self.render()
        self.assertEqual((seen["read"], s["drawn"]), ([rel], 0))
        st = os.stat(path)
        self.assertEqual(self.json("state.json")["over"]["3_3"], [st.st_mtime_ns, st.st_size, 0])
        seen["read"].clear()
        self.assertEqual((self.render()["drawn"], seen["read"]), (0, []))     # marked again
        # The game finishes the chunk: now there is something to draw, and the mark goes.
        mapworld.write(path, mapworld.region({(4, 4): mapworld.chunk(100, 100, mapworld.grass),
                                              (5, 4): mapworld.chunk(101, 100, mapworld.grass)}))   # another size too
        os.utime(path, ns=(time.time_ns() + 9_000_000_000,) * 2)
        s = self.render()
        self.assertEqual((seen["read"], s["drawn"], s["chunks"]), ([rel], 1, 2))
        st = os.stat(path)
        self.assertEqual(self.json("state.json")["over"]["3_3"], [st.st_mtime_ns, st.st_size])
        self.assertIn("3_3", self.json("map.json")["dims"]["over"]["tiles"]["0"])
        self.assertEqual(tuple(self.tile("over/0/3_3.png")[4 * 16 + 3, 4 * 16 + 3]), tuple(self.tile("over/0/0_0.png")[0, 0]))
        seen["read"].clear()
        self.assertEqual((self.render()["drawn"], seen["read"]), (0, []))
        # And back to nothing to draw (a size change alone is enough to look again).
        mapworld.write(path, bytes(8192))
        os.utime(path, ns=(st.st_mtime_ns,) * 2)                     # the same time as before, another size
        s = self.render()
        self.assertEqual((seen["read"], s["drawn"]), ([rel], 0))
        self.assertEqual(self.json("state.json")["over"]["3_3"], [st.st_mtime_ns, 8192, 0])
        self.assertNotIn("3_3", self.json("map.json")["dims"]["over"]["tiles"]["0"])
        self.assertFalse(os.path.exists(os.path.join(self.out, "over", "0", "3_3.png")))
        self.assertEqual([k for k in all_files(self.out) if "3_3" in k], [])     # nor a zoomed-out tile of its own

    def test_a_state_file_from_the_version_before_still_works(self):
        """Two numbers for every region, drawn or not (what the last version wrote)."""
        self.edge()
        self.render()
        new = self.json("state.json")
        files = all_files(self.out)
        old = {"v": 1, **{dim: {k: v[:2] for k, v in new[dim].items()} for dim in ("over", "nether", "end")}}
        self.assertEqual(sorted(k for k, v in new["over"].items() if len(v) == 3), ["3_3", "5_5"])
        mapworld.write(os.path.join(self.out, "state.json"), json.dumps(old).encode())
        seen = self.watch()
        s = self.render()
        self.assertEqual((s["drawn"], s["left"], s["bad"]), (0, 0, 0))            # nothing that has a tile is drawn again
        self.assertEqual(sorted(seen["read"]), [os.path.join("world", "region", n) for n in ("r.3.3.mca", "r.5.5.mca")])
        self.assertEqual(self.json("state.json"), new)                            # the two without a tile: looked at once, marked
        after = all_files(self.out)
        self.assertEqual({k: v for k, v in files.items() if k.endswith(".png")},
                         {k: v for k, v in after.items() if k.endswith(".png")})
        self.assertEqual(json.loads(files["map.json"])["dims"], json.loads(after["map.json"])["dims"])
        seen["read"].clear()
        self.assertEqual((self.render()["drawn"], seen["read"]), (0, []))

    def test_odd_marks_in_the_state_file_mean_look_again(self):
        path = self.edge()
        self.render()
        good = self.json("state.json")
        st = os.stat(path)
        rel = os.path.join("world", "region", "r.3.3.mca")
        seen = self.watch()
        for mark in ("x", 5, None, {}, [], [st.st_mtime_ns], [st.st_mtime_ns, st.st_size, 1], [st.st_mtime_ns, st.st_size, 0, 0],
                     [st.st_mtime_ns, st.st_size, "0"], [st.st_mtime_ns, st.st_size, None], [st.st_mtime_ns, st.st_size + 1, 0],
                     [st.st_mtime_ns - 1, st.st_size, 0], [0, 0, 0], [[st.st_mtime_ns, st.st_size, 0]]):
            doc = json.loads(json.dumps(good))
            doc["over"]["3_3"] = mark
            mapworld.write(os.path.join(self.out, "state.json"), json.dumps(doc).encode())
            seen["read"].clear()
            self.assertEqual(self.render()["drawn"], 0, mark)                     # and no crash
            self.assertEqual(seen["read"], [rel], mark)
            self.assertEqual(self.json("state.json"), good, mark)
        # A mark that says "nothing to draw" on a region that has a tile changes nothing: it is not drawn again.
        doc = json.loads(json.dumps(good))
        doc["over"]["0_0"] = doc["over"]["0_0"] + [0]
        mapworld.write(os.path.join(self.out, "state.json"), json.dumps(doc).encode())
        seen["read"].clear()
        self.assertEqual((self.render()["drawn"], seen["read"]), (0, []))
        self.assertIn("0_0", self.json("map.json")["dims"]["over"]["tiles"]["0"])

    def test_a_marked_region_that_is_gone_is_simply_gone(self):
        path = self.edge()
        self.render()
        os.remove(path)
        s = self.render()
        self.assertEqual((s["drawn"], s["left"]), (0, 0))
        self.assertEqual(sorted(self.json("map.json")["dims"]["over"]["tiles"]["0"]), ["-1_-1", "0_0"])

    def test_a_symlinked_region_file_is_not_read(self):
        secret = os.path.join(self.tmp.name, "elsewhere.mca")
        mapworld.write(secret, mapworld.region({(0, 0): mapworld.chunk(0, 0, mapworld.grass)}))
        os.symlink(secret, os.path.join(self.world, "region", "r.7.7.mca"))
        self.render()
        self.assertNotIn("7_7", self.json("map.json")["dims"]["over"]["tiles"]["0"])
        self.assertNotIn("7_7", self.json("state.json")["over"])

    def test_a_symlinked_dimension_is_not_entered(self):
        os.rename(os.path.join(self.world, "DIM-1"), os.path.join(self.tmp.name, "moved"))
        os.symlink(os.path.join(self.tmp.name, "moved"), os.path.join(self.world, "DIM-1"))
        self.assertEqual(sorted(self.m.dim_dirs(self.data, "world")), ["end", "over"])
        self.render()
        self.assertEqual(sorted(self.json("map.json")["dims"]), ["end", "over"])


class Clock:
    """Stands in for the time module inside mc-map: the stopwatch reads what `ticks` says, call by call."""

    def __init__(self, ticks):
        self.ticks, self.calls = ticks, 0

    def monotonic(self):
        self.calls += 1
        return self.ticks(self.calls)

    time = staticmethod(time.time)


@NEEDS_NUMPY
class TimeLimit(World):
    def test_out_of_time_before_the_first_region(self):
        self.m.time = Clock(lambda n: 0 if n == 1 else 1000)        # the limit has passed at the first look
        s = self.render(seconds=10)
        self.assertEqual((s["drawn"], s["left"]), (0, 5))           # three Overworld regions, a Nether, an End
        doc = self.json("map.json")                                 # still written, and still whole
        self.assertEqual((doc["v"], doc["left"]), (1, 5))
        self.assertEqual(doc["dims"]["over"]["tiles"], {"0": {}, "1": {}, "2": {}, "3": {}})
        self.assertEqual(self.json("markers.json")["spawn"], {"x": 8, "y": 64, "z": -24})
        self.assertEqual([k for k in all_files(self.out) if k.endswith(".png")], [])

    def test_the_rest_is_picked_up_by_the_next_run(self):
        # Time for one region, then no more. The first is the one nearest the world spawn (8, -24):
        # region -1,-1 begins 8 blocks from it, region 0,0 24 blocks.
        first = os.path.join(self.out, "over", "0", "-1_-1.png")
        self.m.time = Clock(lambda n: 1000 if os.path.exists(first) else 0)   # the clock jumps once its tile is written
        s = self.render(seconds=10)
        self.assertEqual((s["drawn"], s["left"]), (1, 4))
        doc = self.json("map.json")
        self.assertEqual(doc["left"], 4)
        self.assertEqual(sorted(doc["dims"]["over"]["tiles"]["0"]), ["-1_-1"])   # nearest the spawn first
        self.assertEqual(sorted(doc["dims"]["over"]["tiles"]["3"]), ["-1_-1"])   # and its zoomed-out tiles
        self.assertEqual(doc["dims"]["nether"]["tiles"]["0"], {})
        self.m.time = time
        s = self.render()
        self.assertEqual((s["drawn"], s["left"]), (3, 0))
        doc = self.json("map.json")
        self.assertEqual(doc["left"], 0)
        self.assertEqual(sorted(doc["dims"]["over"]["tiles"]["0"]), ["-1_-1", "0_0"])
        self.assertEqual(sorted(doc["dims"]["nether"]["tiles"]["0"]), ["0_0"])
        self.assertEqual(self.json("markers.json")["over"]["portals"], [[-300, 70, 40], [100, 64, 200]])
        # The same as a run that was never interrupted.
        fresh = os.path.join(self.tmp.name, "fresh")
        self.m.render(self.data, "world", fresh, log=quiet)
        self.assertEqual({k: v for k, v in all_files(self.out).items() if k.endswith(".png")},
                         {k: v for k, v in all_files(fresh).items() if k.endswith(".png")})

    def test_zero_seconds_still_writes_a_whole_index(self):
        # The limit has a floor of five seconds, so this small world is drawn whole even with 0.
        for seconds in (0, -5):
            s = self.render(seconds=seconds)
            self.assertEqual(s["left"], 0)
            self.assertEqual(sorted(self.json("map.json")["dims"]), ["end", "nether", "over"])


LIVE = {"settle": 0, "regions": 24, "bytes": 64_000_000}


def sand(x, z):
    return 70, "minecraft:sand"


@NEEDS_NUMPY
class Live(World):
    """A pass beside the running game (render(..., live={...})): the game is writing these files."""

    def setUp(self):
        super().setUp()
        for root, _, names in os.walk(self.data):                   # the save was last written a while ago
            for n in names:
                self.age(os.path.join(root, n), 100)

    watch = Incremental.watch                                       # what is read and drawn, counted

    def age(self, path, seconds):
        """Set a file's time to `seconds` ago (a negative number: ahead of the clock)."""
        t = time.time() - seconds
        os.utime(path, (t, t))

    def live(self, out=None, **kw):
        return self.m.render(self.data, "world", out or self.out, log=quiet, live=dict(LIVE, **kw))

    def region(self, name="r.-1.-1.mca", dim=""):
        return os.path.join(self.world, dim, "region", name)

    def tear(self, path, x, z):
        """Spoil one chunk's stored bytes, as a file caught half written has them."""
        with open(path, "rb") as f:
            buf = bytearray(f.read())
        off = chunk_offset(buf, x, z)
        self.assertGreaterEqual(off, 8192)
        buf[off + 5:off + 25] = b"\xff" * 20
        mapworld.write(path, bytes(buf))

    def state(self, out=None):
        with open(os.path.join(out or self.out, "state.json"), "rb") as f:
            return json.loads(f.read())

    def over(self):
        return self.json("map.json")["dims"]["over"]["tiles"]["0"]

    # -- the same map as the full pass, when nothing is in the way --

    def test_a_quiet_world_is_drawn_as_the_full_pass_draws_it(self):
        s = self.live()
        self.assertEqual((s["drawn"], s["chunks"], s["left"], s["bad"], s["torn"], s["read"]), (4, 5, 0, 0, 0, 5))
        self.assertEqual(sorted(s), ["bad", "chunks", "drawn", "left", "read", "seconds", "slow", "torn", "unread"])
        self.assertTrue(all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in s.values()))   # numbers only
        full = os.path.join(self.tmp.name, "full")
        f = self.m.render(self.data, "world", full, log=quiet)
        self.assertEqual(sorted(f), ["bad", "chunks", "drawn", "left", "seconds", "slow", "unread"])   # no "torn", no "read"
        a, b = all_files(self.out), all_files(full)
        self.assertEqual(sorted(a), sorted(b))
        self.assertEqual({k: v for k, v in a.items() if k.endswith(".png")}, {k: v for k, v in b.items() if k.endswith(".png")})
        self.assertEqual(json.loads(a["map.json"])["dims"], json.loads(b["map.json"])["dims"])
        self.assertEqual(dict(json.loads(a["markers.json"]), at=0), dict(json.loads(b["markers.json"]), at=0))
        self.assertEqual(json.loads(a["state.json"]), json.loads(b["state.json"]))

    def test_nothing_changed_nothing_read(self):
        self.live()
        files = all_files(self.out)
        seen = self.watch()
        s = self.live()
        self.assertEqual((s["drawn"], s["read"], s["left"], s["torn"], s["chunks"]), (0, 0, 0, 0, 0))
        self.assertEqual((seen["read"], seen["draw"]), ([], 0))      # not even the region with nothing to draw
        self.assertEqual({k: v for k, v in all_files(self.out).items() if k.endswith(".png")},
                         {k: v for k, v in files.items() if k.endswith(".png")})

    def test_a_live_pass_and_a_full_pass_carry_on_from_each_other(self):
        self.render()                                                # the full pass at the end of a session ...
        s = self.live()                                              # ... and the next session's first live pass
        self.assertEqual((s["drawn"], s["read"]), (0, 0))
        path = self.region()
        mapworld.write(path, mapworld.region({(31, 31): mapworld.chunk(-1, -1, lambda x, z: (63, "minecraft:stone"))}))
        self.age(path, 50)
        s = self.live()
        self.assertEqual((s["drawn"], s["read"], s["chunks"], s["torn"]), (1, 1, 1, 0))
        self.assertEqual(tuple(self.tile("over/0/-1_-1.png")[500, 500]), (125, 125, 125, 255))
        s = self.render()
        self.assertEqual((s["drawn"], s["left"]), (0, 0))            # the full pass has nothing left to do

    # -- a file the game may still be writing --

    def test_a_region_someone_is_playing_in_is_drawn_at_every_pass(self):
        # (review of #60) The game writes the file of the place a player is in every few seconds. With
        # a wait for a quiet moment it was left out at every pass, for as long as they played there.
        path = self.region("r.0.0.mca")
        self.assertEqual(self.live()["drawn"], 4)
        for i in range(4):                                           # four passes; the file written just before each
            block = sand if i % 2 == 0 else mapworld.grass
            mapworld.write(path, mapworld.region({(0, 0): mapworld.chunk(0, 0, block), (1, 0): mapworld.chunk(1, 0, block)}))
            os.utime(path)                                           # this very second
            s = self.live()
            self.assertEqual((s["read"], s["drawn"], s["left"], s["torn"]), (1, 1, 0, 0), i)
            self.assertEqual(tuple(self.tile("over/0/0_0.png")[8, 8])[:3], SAND if i % 2 == 0 else GRASS, i)
        self.assertEqual(self.live()["read"], 0)                     # and when it stops changing, it is left alone

    def test_a_file_rewritten_all_the_time_while_passes_run(self):
        # The same with a writer that never stops (a whole new file every few milliseconds, far
        # busier than the game): every pass ends, reads the file, and what is drawn is always one
        # of the two pictures whole, never a mix or a broken tile.
        path = self.region("r.0.0.mca")
        files = [mapworld.region({(x, z): mapworld.chunk(x, z, block) for x in range(4) for z in range(4)})
                 for block in (sand, mapworld.grass)]
        stop, n = threading.Event(), [0]
        mapworld.write(path, files[0])
        self.assertEqual(self.live()["torn"], 0)                     # (a tile is there before the writing starts)

        def writer():
            while not stop.is_set():
                with open(path, "r+b") as f:                         # in place, as the game writes: no rename
                    f.write(files[n[0] % 2])
                n[0] += 1
                stop.wait(0.003)
        th = threading.Thread(target=writer, daemon=True)
        th.start()
        try:
            reads = torn = 0
            for i in range(12):
                s = self.live()
                reads += s["read"]
                torn += s["torn"]
                self.assertEqual(s["left"], 0, i)
                self.assertGreaterEqual(s["read"], 1, i)             # never put off
                tile = self.tile("over/0/0_0.png")
                seen = {tuple(tile[z * 16 + 8, x * 16 + 8])[:3] for x in range(4) for z in range(4)}
                self.assertIn(seen, ({SAND}, {GRASS}, {SAND, GRASS}), i)    # whole chunks of one or the other: nothing else
        finally:
            stop.set()
            th.join(5)
        self.assertGreater(n[0], 12)
        self.assertGreaterEqual(reads, 12)
        self.live()                                                  # the writer has stopped: one last look,
        s = self.live()
        self.assertEqual((s["read"], s["torn"]), (0, 0))             # and the file is settled and marked

    def test_a_file_that_changes_while_it_is_read_is_read_once_more(self):
        path, real, n = self.region("r.0.0.mca"), self.m.read_file, [0]

        def read(p, *a):
            buf = real(p, *a)
            if p == path and n[0] < 1:                               # the game writes it right behind the first read
                n[0] += 1
                mapworld.write(path, mapworld.region({(0, 0): mapworld.chunk(0, 0, sand)}))
            return buf
        self.m.read_file = read
        s = self.live()
        self.assertEqual(s["again"], 1)
        self.assertEqual(tuple(self.tile("over/0/0_0.png")[8, 8])[:3], SAND)      # what is there now, not the copy from before
        self.m.read_file = real
        self.assertEqual(self.live()["read"], 0)                     # marked as it was at the read that was used

    def test_a_file_changed_just_now_is_left_for_the_next_pass(self):
        # (The rule is still in mc-map for whoever asks for it; the agent asks for no wait.)
        path = self.region("r.0.0.mca")
        os.utime(path)                                               # written this very second
        seen = self.watch()
        s = self.live(settle=15)
        self.assertEqual((s["drawn"], s["left"], s["read"], s["torn"]), (3, 1, 4, 0))
        self.assertNotIn(os.path.relpath(path, self.data), seen["read"])          # not opened at all
        self.assertEqual(sorted(self.over()), ["-1_-1"])
        self.assertNotIn("0_0", self.state()["over"])                # not marked: it is looked at again
        self.assertEqual(self.json("map.json")["left"], 1)
        self.age(path, 9)                                            # still inside the fifteen seconds
        s = self.live(settle=15)
        self.assertEqual((s["drawn"], s["left"], s["read"]), (0, 1, 0))
        self.age(path, 21)                                           # left alone long enough
        s = self.live(settle=15)
        self.assertEqual((s["drawn"], s["left"], s["read"]), (1, 0, 1))
        self.assertEqual(sorted(self.over()), ["-1_-1", "0_0"])
        self.assertIn("0_0", self.state()["over"])
        self.assertEqual(self.live(settle=15)["read"], 0)

    def test_every_file_still_warm_means_an_empty_but_whole_index(self):
        for root, _, names in os.walk(self.data):
            for n in names:
                os.utime(os.path.join(root, n))
        s = self.live(settle=15)
        self.assertEqual((s["drawn"], s["left"], s["read"]), (0, 5, 0))
        doc = self.json("map.json")
        self.assertEqual((doc["v"], doc["left"]), (1, 5))
        self.assertEqual(doc["dims"]["over"]["tiles"], {"0": {}, "1": {}, "2": {}, "3": {}})
        self.assertEqual([k for k in all_files(self.out) if k.endswith(".png")], [])

    def test_a_file_dated_ahead_of_the_clock_is_left_too(self):
        path = self.region("r.0.0.mca")
        self.age(path, -3600)
        s = self.live(settle=15)
        self.assertEqual((s["drawn"], s["left"]), (3, 1))
        self.assertNotIn("0_0", self.over())
        self.assertEqual(self.render()["drawn"], 1)                  # the full pass draws it whatever its date

    def test_the_full_pass_waits_for_nothing(self):
        for root, _, names in os.walk(self.data):
            for n in names:
                os.utime(os.path.join(root, n))
        s = self.render()
        self.assertEqual((s["drawn"], s["left"]), (4, 0))

    # -- so many region files in one pass, and none too large --

    def test_a_chunk_in_another_chunks_place_is_a_bad_chunk(self):
        # (review) A file read while the game rewrites it can hand over another chunk's bytes, whole
        # and valid, in this place: it is not drawn there, and the read counts as a doubtful one.
        m, stats = self.m, {}
        here = mapworld.chunk(2, 3, mapworld.grass)
        self.assertIsNotNone(m.draw_region(mapworld.region({(2, 3): here}), "over", m.Palette(), stats))
        self.assertEqual((stats["chunks"], stats.get("bad", 0)), (1, 0))
        self.assertIsNotNone(m.draw_region(mapworld.region({(2, 3): mapworld.chunk(34, -29, mapworld.grass)}), "over", m.Palette(), {}))
        for cx, cz in ((3, 3), (2, 4), (34 + 1, 3), (0, 0)):
            stats = {}
            self.assertIsNone(m.draw_region(mapworld.region({(2, 3): mapworld.chunk(cx, cz, mapworld.grass)}), "over", m.Palette(), stats))
            self.assertEqual((stats["chunks"], stats["bad"]), (0, 1), (cx, cz))
        stats = {}
        img = m.draw_region(mapworld.region({(2, 3): here, (5, 5): mapworld.chunk(6, 5, mapworld.grass)}), "over", m.Palette(), stats)
        self.assertEqual((stats["chunks"], stats["bad"]), (1, 1))
        self.assertEqual(tuple(img[5 * 16 + 8, 5 * 16 + 8]), (0, 0, 0, 0))      # nothing drawn in the wrong place

    def test_a_pass_reads_only_so_many_bytes_from_the_disk(self):
        # (review) Besides the count of files: the size of all of them together.
        sizes = sorted(os.path.getsize(os.path.join(dp, f)) for dp, _, fs in os.walk(self.world)
                       if os.path.basename(dp) == "region" for f in fs if f.endswith(".mca"))
        s = self.live(total=sizes[0] - 1)
        self.assertEqual((s["read"], s["drawn"]), (0, 0))
        self.assertEqual(s["left"], len(sizes))
        s = self.live(total=sum(sizes))
        self.assertEqual((s["read"], s["left"]), (len(sizes), 0))
        self.m.idle_io()                                             # (never an error, whatever the machine)

    def test_at_most_so_many_region_files_are_read_in_one_pass(self):
        seen = self.watch()
        want = [("world/region/r.-1.-1.mca", 1, 4, ["-1_-1"]),      # nearest the spawn
                ("world/region/r.0.0.mca", 1, 3, ["-1_-1", "0_0"]),
                ("world/region/r.5.5.mca", 0, 2, ["-1_-1", "0_0"]),  # nothing to draw in it: read once, and marked
                ("world/DIM-1/region/r.0.0.mca", 1, 1, ["-1_-1", "0_0"]),
                ("world/DIM1/region/r.0.0.mca", 1, 0, ["-1_-1", "0_0"])]
        for i, (name, drawn, left, tiles) in enumerate(want):
            seen["read"].clear()
            s = self.live(regions=1)
            self.assertEqual(seen["read"], [name.replace("/", os.sep)], i)
            self.assertEqual((s["read"], s["drawn"], s["left"], s["torn"]), (1, drawn, left, 0), i)
            self.assertEqual(sorted(self.over()), tiles, i)
            self.assertEqual(self.json("map.json")["left"], left, i)
        seen["read"].clear()
        s = self.live(regions=1)
        self.assertEqual((s["read"], s["drawn"], s["left"], seen["read"]), (0, 0, 0, []))
        fresh = os.path.join(self.tmp.name, "fresh")                 # five small passes: the same map as one whole one
        self.m.render(self.data, "world", fresh, log=quiet)
        self.assertEqual({k: v for k, v in all_files(self.out).items() if k.endswith(".png")},
                         {k: v for k, v in all_files(fresh).items() if k.endswith(".png")})

    def test_a_cap_of_none_reads_nothing(self):
        seen = self.watch()
        s = self.live(regions=0)
        self.assertEqual((s["read"], s["drawn"], s["left"], seen["read"]), (0, 0, 5, []))

    def test_a_region_file_larger_than_the_limit_waits_for_the_full_pass(self):
        path = self.region("r.0.0.mca")
        size = os.path.getsize(path)
        self.assertGreater(size, os.path.getsize(self.region()))    # the largest of them
        seen = self.watch()
        s = self.live(bytes=size - 1)
        self.assertEqual((s["drawn"], s["left"], s["read"]), (3, 1, 4))
        self.assertNotIn(os.path.relpath(path, self.data), seen["read"])
        self.assertNotIn("0_0", self.over())
        self.assertNotIn("0_0", self.state()["over"])
        s = self.live(bytes=size - 1)                                # and again every pass: never read, never marked
        self.assertEqual((s["drawn"], s["left"], s["read"]), (0, 1, 0))
        s = self.live(bytes=size)                                    # exactly the limit is not over it
        self.assertEqual((s["drawn"], s["left"], s["read"]), (1, 0, 1))
        self.assertIn("0_0", self.over())

    def test_the_full_pass_has_no_such_caps(self):
        s = self.render()
        self.assertEqual((s["drawn"], s["left"]), (4, 0))
        self.assertNotIn("read", s)

    # -- where people are comes first --

    def far(self):
        path = self.region("r.9.9.mca")
        mapworld.write(path, mapworld.region({(0, 0): mapworld.chunk(288, 288, mapworld.grass)}))
        self.age(path, 100)
        return path

    def test_the_region_a_player_stands_in_is_drawn_first(self):
        self.far()
        s = self.live(regions=1, near={"over": [(9 * 512 + 100, 9 * 512 + 7)]})
        self.assertEqual((s["read"], s["drawn"]), (1, 1))
        self.assertEqual(sorted(self.over()), ["9_9"])
        self.assertEqual(sorted(self.state()["over"]), ["9_9"])
        s = self.live(regions=1, near={"over": [(9 * 512 + 100, 9 * 512 + 7)]})   # then outwards from them and from the spawn
        self.assertEqual(sorted(self.over()), ["-1_-1", "9_9"])

    def test_without_players_the_spawn_region_is_first(self):
        self.far()
        for i, near in enumerate(({}, {"nether": [(9 * 512 + 100, 9 * 512 + 7)]}, {"over": []})):   # (the Nether is another place)
            out = os.path.join(self.tmp.name, f"out{i}")
            s = self.m.render(self.data, "world", out, log=quiet, live=dict(LIVE, regions=1, near=near))
            self.assertEqual(s["read"], 1)
            self.assertEqual(sorted(self.state(out)["over"]), ["-1_-1"], near)
        out = os.path.join(self.tmp.name, "nonear")                  # and with no "near" at all
        self.m.render(self.data, "world", out, log=quiet, live=dict(LIVE, regions=1))
        self.assertEqual(sorted(self.state(out)["over"]), ["-1_-1"])

    def test_the_nearest_of_several_players_counts(self):
        self.far()
        near = {"over": [(-5000, -5000), (9 * 512 + 300, 9 * 512 + 300), (40000, 0)]}
        self.live(regions=1, near=near)
        self.assertEqual(sorted(self.state()["over"]), ["9_9"])

    def test_the_spawn_is_first_when_no_level_file_says_otherwise(self):
        # No spawn to go by (level.dat unreadable): the old order, nearest the middle of the world.
        mapworld.write(os.path.join(self.world, "level.dat"), b"not a level file")
        self.live(regions=1)
        self.assertEqual(sorted(self.state()["over"]), ["0_0"])

    def test_players_in_the_nether_put_their_region_first_there(self):
        path = self.region("r.3.3.mca", "DIM-1")
        mapworld.write(path, mapworld.region({(0, 0): mapworld.chunk(96, 96, lambda x, z: (40, "minecraft:netherrack"), ypos=0)}))
        self.age(path, 100)
        self.live(regions=4, near={"nether": [(3 * 512 + 20, 3 * 512 + 20)]})   # three in the Overworld, one more
        self.assertEqual(sorted(self.state()["nether"]), ["3_3"])
        out = os.path.join(self.tmp.name, "nonear")
        self.m.render(self.data, "world", out, log=quiet, live=dict(LIVE, regions=4))
        self.assertEqual(sorted(self.state(out)["nether"]), ["0_0"])   # the spawn is the Overworld's: here the middle first

    # -- a chunk caught half written --

    def torn_region(self):
        """Region -1,-1 written again with a second chunk that cannot be read. Returns its path."""
        path = self.region()
        mapworld.write(path, mapworld.region({(31, 31): mapworld.chunk(-1, -1, lambda x, z: (63, "minecraft:stone")),
                                              (30, 31): mapworld.chunk(-2, -1, lambda x, z: (63, "minecraft:sand"))}))
        self.tear(path, 30, 31)
        self.age(path, 50)
        return path

    def test_a_region_with_a_torn_chunk_keeps_the_tile_it_has(self):
        self.render()
        files, index, marks = all_files(self.out), self.json("map.json")["dims"], self.state()
        self.assertEqual(tuple(self.tile("over/0/-1_-1.png")[500, 500])[:3], SAND)
        self.torn_region()
        for _ in range(1):                                           # this pass: the game may have been writing
            s = self.live()
            self.assertEqual((s["torn"], s["drawn"], s["read"], s["bad"], s["left"]), (1, 0, 1, 1, 0))
            now = all_files(self.out)
            self.assertEqual({k: v for k, v in now.items() if k.endswith(".png")},
                             {k: v for k, v in files.items() if k.endswith(".png")})
            self.assertEqual(self.json("map.json")["dims"]["over"]["tiles"], index["over"]["tiles"])   # the same versions
            self.assertEqual(self.state()["over"]["-1_-1"], marks["over"]["-1_-1"])                   # not marked as seen
            self.assertEqual(tuple(self.tile("over/0/-1_-1.png")[500, 500])[:3], SAND)

    def test_once_the_file_is_whole_it_is_drawn(self):
        self.render()
        before = self.over()["-1_-1"]
        path = self.torn_region()
        self.assertEqual(self.live()["torn"], 1)
        mapworld.write(path, mapworld.region({(31, 31): mapworld.chunk(-1, -1, lambda x, z: (63, "minecraft:stone")),
                                              (30, 31): mapworld.chunk(-2, -1, lambda x, z: (63, "minecraft:sand"))}))
        self.age(path, 40)
        s = self.live()
        self.assertEqual((s["torn"], s["drawn"], s["read"], s["bad"], s["chunks"]), (0, 1, 1, 0, 2))
        self.assertNotEqual(self.over()["-1_-1"], before)
        self.assertEqual(tuple(self.tile("over/0/-1_-1.png")[500, 500]), (125, 125, 125, 255))
        self.assertEqual(tuple(self.tile("over/0/-1_-1.png")[500, 484])[:3], SAND)
        self.assertEqual(self.live()["read"], 0)                     # marked now

    def test_the_full_pass_draws_a_torn_region_and_marks_it(self):
        self.render()
        before = self.over()["-1_-1"]
        self.torn_region()
        self.assertEqual(self.live()["torn"], 1)
        s = self.render()                                            # the server has stopped: what is there is what there is
        self.assertEqual((s["drawn"], s["bad"], s["left"]), (1, 1, 0))
        self.assertNotIn("torn", s)
        self.assertNotEqual(self.over()["-1_-1"], before)
        self.assertEqual(tuple(self.tile("over/0/-1_-1.png")[500, 500]), (125, 125, 125, 255))
        s = self.live()
        self.assertEqual((s["read"], s["torn"]), (0, 0))             # and it is not read again

    def test_a_chunk_that_stays_unreadable_is_damage_not_a_write_in_progress(self):
        # (review) The same file reading the same way a pass later: drawn without that chunk and marked,
        # like the full pass does, so it stops taking a place in every live pass.
        self.render()
        self.torn_region()
        self.assertEqual(self.live()["torn"], 1)                     # once: it may have been half written
        self.assertEqual(self.state()["torn"]["over"]["-1_-1"], {"f": [30 + 32 * 31]})   # which chunk it was
        s = self.live()                                              # the same chunk again: it is what it is
        self.assertEqual((s["torn"], s["read"], s["bad"]), (0, 1, 1))
        self.assertEqual(self.live()["read"], 0)                     # marked: left alone from now on

    def test_a_chunk_that_never_reads_does_not_keep_a_busy_region_from_being_drawn(self):
        # (review of #60, 4) A chunk beyond this reader's limits fails at every read, and the file of a
        # place people play in changes before every pass: the old tile was kept for as long as they played.
        self.render()
        path = self.region()

        def rewrite(block):
            mapworld.write(path, mapworld.region({(31, 31): mapworld.chunk(-1, -1, lambda x, z: (63, block)),
                                                  (30, 31): mapworld.chunk(-2, -1, lambda x, z: (63, "minecraft:sand"))}))
            self.tear(path, 30, 31)
            self.age(path, 50 - rewrite.n)                           # (another time of writing each pass)
            rewrite.n += 1
        rewrite.n = 0
        rewrite("minecraft:stone")
        s = self.live()
        self.assertEqual((s["torn"], s["drawn"]), (1, 0))            # the first time: doubted, the tile kept
        self.assertEqual(tuple(self.tile("over/0/-1_-1.png")[500, 500])[:3], SAND)
        for block, colour in (("minecraft:grass_block", GRASS), ("minecraft:sand", SAND), ("minecraft:grass_block", GRASS)):
            rewrite(block)
            s = self.live()
            self.assertEqual((s["torn"], s["drawn"], s["bad"]), (0, 1, 1), block)     # the same chunk missing: drawn without it
            self.assertEqual(tuple(self.tile("over/0/-1_-1.png")[500, 500])[:3], colour, block)
        # Another chunk failing as well is a new doubt.
        mapworld.write(path, mapworld.region({(31, 31): mapworld.chunk(-1, -1, sand), (30, 31): mapworld.chunk(-2, -1, sand)}))
        self.tear(path, 30, 31)
        self.tear(path, 31, 31)
        self.age(path, 40)
        s = self.live()
        self.assertEqual((s["torn"], s["drawn"]), (1, 0))
        self.assertEqual(tuple(self.tile("over/0/-1_-1.png")[500, 500])[:3], GRASS)

    def test_a_place_whose_sectors_went_to_another_chunk_is_doubted_not_drawn_as_a_hole(self):
        # (review of #60, 1) The game moved a chunk to new sectors and gave the old ones away between our
        # reading the header and the data. What is found there is a length that cannot be, or bytes from
        # the middle of another chunk. It was left out without a word: the tile drawn with a hole, and kept.
        self.render()
        path = self.region()
        whole = mapworld.region({(31, 31): mapworld.chunk(-1, -1, sand), (30, 31): mapworld.chunk(-2, -1, sand)})
        want = self.tile("over/0/-1_-1.png").copy()
        marks = self.state()["over"]["-1_-1"]
        rng = random.Random(60)

        def spoil(how):
            buf = bytearray(whole)
            off = chunk_offset(buf, 30, 31)
            if how == "a bigger chunk's header":
                struct.pack_into(">IB", buf, off, 3 * 4096, 2)       # longer than this place's sectors
            elif how == "bytes from the middle of another chunk":
                buf[off:off + 4096] = bytes(rng.randrange(256) for _ in range(4096))
            elif how == "no length":
                struct.pack_into(">IB", buf, off, 0, 2)
            elif how == "a header that points past the end":
                set_header(buf, 30, 31, len(buf) // 4096 + 7, 1)
            elif how == "a kind there is none of":
                buf[off + 4] = 77
            return bytes(buf)
        for i, how in enumerate(("a bigger chunk's header", "bytes from the middle of another chunk", "no length",
                                 "a header that points past the end", "a kind there is none of")):
            mapworld.write(path, spoil(how))
            self.age(path, 50 - i)
            stats, failed = {}, []
            self.m.draw_region(spoil(how), "over", self.m.Palette(), stats, failed)
            self.assertEqual(failed, [30 + 32 * 31], how)            # named, whatever it looked like
            st = self.state()
            st.get("torn", {}).get("over", {}).pop("-1_-1", None)    # (each kind as if seen for the first time)
            with open(os.path.join(self.out, "state.json"), "w") as f:
                json.dump(st, f)
            s = self.live()
            self.assertEqual((s["torn"], s["drawn"], s["read"]), (1, 0, 1), how)
            self.assertTrue((self.tile("over/0/-1_-1.png") == want).all(), how)       # no hole: the tile it had
            self.assertEqual(self.state()["over"]["-1_-1"], marks, how)                # not marked: read again
        # With no tile yet the same read draws what is there, and is read again all the same.
        for seed in range(40):                                       # (random bytes, many times: never silent)
            buf = bytearray(whole)
            off = chunk_offset(buf, 30, 31)
            buf[off:off + 4096] = bytes(random.Random(seed).randrange(256) for _ in range(4096))
            failed = []
            self.m.draw_region(bytes(buf), "over", self.m.Palette(), {}, failed)
            self.assertEqual(failed, [30 + 32 * 31], seed)

    def test_a_stream_that_is_cut_short_is_not_a_chunk(self):
        # (review of #60, 3) A zlib or gzip stream that does not end never has its checksum looked at.
        m = self.m
        raw = mapworld.chunk(0, 0, mapworld.grass)
        for kind, packed in ((2, zlib.compress(raw)), (1, gzip.compress(raw))):
            self.assertEqual(m._inflate(packed, kind), raw)
            for cut in (len(packed) - 1, len(packed) - 4, len(packed) - 9, len(packed) // 2, 10):
                with self.assertRaises(m.NbtError, msg=(kind, cut)):
                    m._inflate(packed[:cut], kind)
            self.assertEqual(m._inflate(packed + b"\0" * 500, kind), raw)     # (what follows the stream in its sector is not its business)

    def test_reading_a_file_again_stays_inside_the_limits(self):
        # (review of #60, 2; and the regular review) The second read had no limit of its own and was not counted.
        path, real, calls = self.region("r.0.0.mca"), self.m.read_file, []
        small = os.path.getsize(path)
        grown = mapworld.region({(x, z): mapworld.chunk(x, z, lambda a, b: (63 + (a * 7 + b * 13) % 40, "minecraft:stone"))
                                 for x in range(32) for z in range(8)})
        self.assertGreater(len(grown), small + 4096)

        def read(p, *a):
            buf = real(p, *a)
            if p == path:
                calls.append(a)
                if len(calls) == 1:                                  # the file grows right behind the first read
                    mapworld.write(path, grown)
            return buf
        self.m.read_file = read
        s = self.live(bytes=small + 100, regions=1, near={"over": [(8, 8)]})
        self.assertEqual(calls, [(small + 100,)])                    # read once, with the limit; too large now to read again
        self.assertNotIn("again", s)
        self.assertEqual(self.live(bytes=small + 100)["left"] >= 1, True)             # and left for the full pass from now on
        # What a pass may read in all counts the second read too.
        calls.clear()
        mapworld.write(path, mapworld.region({(0, 0): mapworld.chunk(0, 0, sand)}))
        size = os.path.getsize(path)
        self.age(path, 30)

        def read2(p, *a):
            buf = real(p, *a)
            if p == path:
                calls.append(a)
                if len(calls) == 1:
                    mapworld.write(path, mapworld.region({(0, 0): mapworld.chunk(0, 0, mapworld.grass)}))   # the same size
            return buf
        self.m.read_file = read2
        s = self.live(total=size + 10, regions=1, near={"over": [(8, 8)]})
        self.assertEqual((len(calls), s.get("again", 0)), (1, 0))    # a second read would pass the total: not made
        self.m.read_file = real
        self.age(path, 30)
        calls.clear()
        self.m.read_file = read2
        s = self.live(total=2 * size + 10, regions=2, near={"over": [(8, 8)]})
        self.assertEqual((len(calls), s["again"]), (2, 1))           # room for it: made, and counted
        self.assertEqual(calls[1], (64_000_000,))
        self.m.read_file = real

    def test_a_file_written_a_moment_ago_is_read_once_more_next_pass(self):
        # (regular review of #60) The game writes a chunk and then the header. Where file times move in
        # steps, both writes can carry a time already seen, and a read between them would never be redone.
        path = self.region("r.0.0.mca")
        self.assertEqual(self.live(fresh=2)["drawn"], 4)
        mapworld.write(path, mapworld.region({(0, 0): mapworld.chunk(0, 0, sand)}))   # written this very second
        s = self.live(fresh=2)
        self.assertEqual((s["read"], s["drawn"]), (1, 1))
        self.assertNotEqual(self.state()["over"].get("0_0", [])[:1], [os.stat(path).st_mtime_ns])   # not marked yet
        version = self.over()["0_0"]
        self.age(path, 5)                                            # (the next pass comes minutes later)
        s = self.live(fresh=2)
        self.assertEqual((s["read"], s["drawn"]), (1, 1))            # read once more, the file unchanged or not
        self.assertEqual(self.over()["0_0"], version)                # the same picture: nothing to upload
        self.assertEqual(self.live(fresh=2)["read"], 0)              # settled and marked
        self.assertEqual(self.m.LIVE_FRESH_SECONDS, 2)

    def test_a_live_pass_with_nothing_new_writes_nothing_to_upload(self):
        # (review) The two JSON files carried the time of the pass, so every pass uploaded both and
        # told every open map to look again.
        self.render()
        before = all_files(self.out)
        time.sleep(1.1)
        self.assertEqual(self.live()["drawn"], 0)
        after = all_files(self.out)
        self.assertEqual({k: v for k, v in after.items() if k.endswith((".png", "map.json", "markers.json"))},
                         {k: v for k, v in before.items() if k.endswith((".png", "map.json", "markers.json"))})

    def test_a_torn_region_with_no_tile_yet_is_drawn_and_read_again(self):
        path = self.region("r.2.2.mca")
        mapworld.write(path, mapworld.region({(0, 0): mapworld.chunk(64, 64, mapworld.grass),
                                              (1, 0): mapworld.chunk(65, 64, mapworld.grass)}))
        self.tear(path, 1, 0)
        self.age(path, 50)
        s = self.live()
        self.assertEqual((s["drawn"], s["torn"], s["bad"], s["read"]), (5, 1, 1, 6))
        self.assertIn("2_2", self.over())                            # something to look at already
        self.assertEqual(tuple(self.tile("over/0/2_2.png")[8, 8])[:3], GRASS)
        self.assertEqual(tuple(self.tile("over/0/2_2.png")[8, 24]), (0, 0, 0, 0))   # the torn chunk: nothing there yet
        self.assertNotIn("2_2", self.state()["over"])                # not marked ...
        mapworld.write(path, mapworld.region({(0, 0): mapworld.chunk(64, 64, mapworld.grass),
                                              (1, 0): mapworld.chunk(65, 64, mapworld.grass)}))
        self.age(path, 40)
        s = self.live()
        self.assertEqual((s["read"], s["torn"], s["drawn"]), (1, 0, 1))
        self.assertEqual(tuple(self.tile("over/0/2_2.png")[8, 24])[:3], GRASS)
        self.assertIn("2_2", self.state()["over"])
        self.assertEqual(self.live()["read"], 0)

    def test_a_file_that_cannot_be_read_keeps_the_tile_it_has(self):
        self.render()
        files = all_files(self.out)
        path = self.region()
        self.age(path, 50)
        read_file = self.m.read_file
        self.m.read_file = lambda p, *a, **k: None if p == path else read_file(p, *a, **k)
        s = self.live()
        self.assertEqual((s["torn"], s["drawn"], s["read"]), (1, 0, 1))
        self.assertIn("-1_-1", self.over())
        self.assertEqual(all_files(self.out)["over/0/-1_-1.png"], files["over/0/-1_-1.png"])
        self.m.read_file = read_file
        s = self.live()                                              # readable again: read, and marked
        self.assertEqual((s["torn"], s["read"]), (0, 1))
        self.assertEqual(self.live()["read"], 0)

    def test_a_torn_region_counts_towards_the_regions_of_a_pass(self):
        self.render()
        self.torn_region()
        path = self.region("r.0.0.mca")
        self.age(path, 50)
        s = self.live(regions=1)                                     # the torn one is nearest the spawn: it takes the pass
        self.assertEqual((s["read"], s["torn"], s["drawn"], s["left"]), (1, 1, 0, 1))

    # -- markers --

    def test_a_torn_marker_file_keeps_that_dimensions_markers(self):
        self.render()
        before = self.json("markers.json")
        self.assertEqual(before["over"], {"portals": [[-300, 70, 40], [100, 64, 200]], "beds": [[104, 64, 201, "Alex"]], "allbeds": []})
        path = os.path.join(self.world, "poi", "r.0.0.mca")
        mapworld.write(path, mapworld.region({(6, 12): poi_bed(), (7, 12): mapworld.poi([("minecraft:home", 120, 64, 200)])}))
        self.tear(path, 7, 12)
        s = self.live()
        self.assertEqual(s["drawn"], 0)
        # The portal at 100,200 and the bed are still there (only the file's own time is new).
        self.assertEqual(dict(self.json("markers.json"), at=0), dict(before, at=0))
        self.assertEqual(s["bad"], 0)                                # (a marker file's chunks are not the map's)
        # The Nether's own file was whole: a change there is taken up in the same pass.
        nether = os.path.join(self.world, "DIM-1", "poi", "r.0.0.mca")
        mapworld.write(nether, mapworld.region({(0, 0): mapworld.poi([("minecraft:nether_portal", 40, 50 + dy, 60) for dy in (0, 1, 2)])}))
        self.live()
        after = self.json("markers.json")
        self.assertEqual(after["over"], before["over"])
        self.assertEqual(after["nether"], {"portals": [[40, 50, 60]], "beds": [], "allbeds": []})
        self.assertEqual(after["spawn"], before["spawn"])

    def test_a_whole_marker_file_that_changed_is_taken_up(self):
        self.render()
        path = os.path.join(self.world, "poi", "r.0.0.mca")
        mapworld.write(path, mapworld.region({(6, 12): poi_bed()}))
        self.live()
        self.assertEqual(self.json("markers.json")["over"], {"portals": [[-300, 70, 40]], "beds": [], "allbeds": [[110, 64, 210]]})

    def test_the_full_pass_takes_a_torn_marker_file_as_it_is(self):
        self.render()
        path = os.path.join(self.world, "poi", "r.0.0.mca")
        mapworld.write(path, mapworld.region({(6, 12): poi_bed(), (7, 12): mapworld.poi([("minecraft:home", 120, 64, 200)])}))
        self.tear(path, 7, 12)
        self.render()
        self.assertEqual(self.json("markers.json")["over"], {"portals": [[-300, 70, 40]], "beds": [], "allbeds": [[110, 64, 210]]})

    def test_a_torn_marker_file_with_no_markers_before_gives_what_could_be_read(self):
        path = os.path.join(self.world, "poi", "r.0.0.mca")
        mapworld.write(path, mapworld.region({(6, 12): poi_bed(), (7, 12): mapworld.poi([("minecraft:home", 120, 64, 200)])}))
        self.tear(path, 7, 12)
        for junk in (None, b"{not json", b"[1]", b'{"over": 5, "nether": "x", "end": null}'):
            if junk is not None:
                mapworld.write(os.path.join(self.out, "markers.json"), junk)
            self.live()
            doc = self.json("markers.json")
            self.assertEqual(doc["over"], {"portals": [[-300, 70, 40]], "beds": [], "allbeds": [[110, 64, 210]]}, junk)
            self.assertEqual(doc["end"], {"portals": [], "beds": [], "allbeds": []}, junk)
            self.assertEqual(doc["spawn"], {"x": 8, "y": 64, "z": -24})

    # -- the command line --

    def test_parse_near(self):
        self.assertEqual(self.m.parse_near("over:10:-20;nether:1:2;bad;end:x:1"), {"over": [(10, -20)], "nether": [(1, 2)]})
        self.assertEqual(self.m.parse_near("over:1:2;over:-3:4;end:0:0"), {"over": [(1, 2), (-3, 4)], "end": [(0, 0)]})
        self.assertEqual(self.m.parse_near("over:29999999:-29999999"), {"over": [(29999999, -29999999)]})
        for odd in ("", ";", ";;;", "over", "over:1", "over:1:2:3", "Over:1:2", "overworld:1:2", "the_end:1:2", " over:1:2",
                    "over:1:2 ", "over:1.5:2", "over:+1:2", "over:--1:2", "over:1e3:2", "over:123456789:2", "over:1:",
                    "over::2", "over:1:2\n", "over:0x10:2", "over,1,2", "../x:1:2", "over:１:２", None, 5, [], {}):
            self.assertEqual(self.m.parse_near(odd), {}, odd)
        many = ";".join(f"over:{i}:{i}" for i in range(50))
        self.assertEqual(self.m.parse_near(many), {"over": [(i, i) for i in range(32)]})       # at most 32 parts
        self.assertEqual(self.m.parse_near("bad;" * 31 + "over:1:2;over:3:4"), {"over": [(1, 2)]})   # (parts, not good ones)

    def run_main(self, *args, nice=None, sched=None):
        """main() with the renderer, the alarm and the two priority calls replaced. Returns what was asked."""
        got = {"render": [], "nice": [], "sched": []}

        def render(data, world, out, seconds=600, log=print, live=None, seed=False):
            got["render"].append({"seconds": seconds, "live": live})
            got.setdefault("seed", []).append(seed)
            return {"drawn": 0}

        def fake_nice(n):
            got["nice"].append(n)
            if nice:
                raise nice
            return n

        def fake_sched(pid, policy, param):
            got["sched"].append((pid, policy, param))
            if sched:
                raise sched
        self.m.render = render
        with mock.patch.object(os, "nice", fake_nice), \
                mock.patch.object(os, "sched_setscheduler", fake_sched, create=True), \
                mock.patch.object(os, "SCHED_IDLE", 5, create=True), \
                mock.patch.object(os, "sched_param", lambda p: ("param", p), create=True), \
                mock.patch.object(self.m.signal, "alarm", lambda s: got.setdefault("alarm", s), create=True), \
                contextlib.redirect_stdout(io.StringIO()) as out:
            self.m.main(["mc-map", "render", "--data", self.data, "--world", "world", "--out", self.out, *args])
        got["out"] = out.getvalue()
        return got

    def test_live_takes_the_lowest_priority_and_passes_its_limits_on(self):
        got = self.run_main("--live")
        self.assertEqual(got["nice"], [19])
        self.assertEqual(got["sched"], [(0, 5, ("param", 0))])       # this process, SCHED_IDLE
        self.assertEqual(got["render"], [{"seconds": 600, "live": {"settle": 0, "regions": 24, "bytes": 64_000_000, "near": {}, "total": 256_000_000, "fresh": 2}}])
        self.assertEqual(json.loads(got["out"]), {"drawn": 0})
        got = self.run_main("--seconds", "45", "--live", "--settle", "7", "--regions", "3", "--max-bytes", "1000",
                            "--near", "over:10:-20;nether:1:2;bad")
        self.assertEqual(got["render"], [{"seconds": 45, "live": {"settle": 7, "regions": 3, "bytes": 1000,
                                                                   "near": {"over": [(10, -20)], "nether": [(1, 2)]},
                                                                   "total": 256_000_000, "fresh": 2}}])
        self.assertEqual(got["alarm"], 45 + 90)                      # the last resort is still set
        got = self.run_main("--live", "--pass-bytes", "5000")
        self.assertEqual(got["render"][0]["live"]["total"], 5000)

    def test_a_refused_priority_call_does_not_stop_the_pass(self):
        for nice, sched in ((OSError("no"), None), (None, OSError("no")), (PermissionError("no"), PermissionError("no")),
                            (None, AttributeError("no such call here"))):
            got = self.run_main("--live", nice=nice, sched=sched)
            self.assertEqual((got["nice"], len(got["sched"])), ([19], 1))    # both tried, whatever the other said
            self.assertEqual(len(got["render"]), 1)
            self.assertIsNotNone(got["render"][0]["live"])

    def test_where_the_scheduler_call_does_not_exist(self):
        with open(SCRIPT) as f:
            src = f.read()
        self.assertIn("os.nice(19)", src)
        self.assertIn("os.sched_setscheduler(0, os.SCHED_IDLE, os.sched_param(0))", src)
        self.assertIn("except (OSError, AttributeError):", src)      # macOS has no such call: the pass goes on

    def test_without_live_nothing_is_lowered_and_the_pass_is_the_full_one(self):
        got = self.run_main("--settle", "7", "--regions", "3", "--max-bytes", "1000", "--near", "over:1:2")
        self.assertEqual((got["nice"], got["sched"]), ([], []))
        self.assertEqual(got["render"], [{"seconds": 600, "live": None}])

    def test_the_script_itself_with_live(self):
        base = [sys.executable, "-I", SCRIPT, "render", "--data", self.data, "--world", "world", "--out", self.out,
                "--seconds", "60", "--live", "--settle", "0"]
        r = subprocess.run(base + ["--regions", "2", "--near", "over:10:10"], capture_output=True, timeout=120, check=False)
        self.assertEqual((r.returncode, r.stderr), (0, b""))
        s = json.loads(r.stdout.splitlines()[-1])
        self.assertEqual((s["read"], s["drawn"], s["left"], s["torn"]), (2, 2, 3, 0))
        self.assertEqual(sorted(self.over()), ["-1_-1", "0_0"])
        r = subprocess.run(base, capture_output=True, timeout=120, check=False)
        self.assertEqual((r.returncode, r.stderr), (0, b""))
        s = json.loads(r.stdout.splitlines()[-1])
        self.assertEqual((s["read"], s["drawn"], s["left"]), (3, 2, 0))
        for name, data in list(all_files(self.out).items()) + [("stdout", r.stdout)]:
            self.assertNotIn(SEED, data, name)
            self.assertNotIn(SEED_BIN, data, name)

    def test_usage_names_the_live_options(self):
        err = io.StringIO()
        with contextlib.redirect_stderr(err), self.assertRaises(SystemExit) as e:
            self.m.main(["mc-map"])
        for word in ("--live", "--settle", "--max-bytes", "--near"):
            self.assertIn(word, str(e.exception.code))


def poi_bed():
    """A poi chunk for region 0,0 of the made-up world with one bed and no portal."""
    return mapworld.poi([("minecraft:home", 110, 64, 210)])


@NEEDS_NUMPY
class PaperLayout(World):
    paper = True

    def test_dimensions_beside_the_world_are_found(self):
        dirs = self.m.dim_dirs(self.data, "world")
        self.assertEqual(dirs, {"over": os.path.join(self.data, "world"),
                                "nether": os.path.join(self.data, "world_nether", "DIM-1"),
                                "end": os.path.join(self.data, "world_the_end", "DIM1")})
        self.assertFalse(os.path.exists(os.path.join(self.world, "DIM-1")))

    def test_it_draws_the_same_map(self):
        s = self.render()
        self.assertEqual((s["drawn"], s["chunks"], s["left"], s["bad"]), (4, 5, 0, 0))
        vanilla = os.path.join(self.tmp.name, "vanilla")
        mapworld.make_world(vanilla)
        other = os.path.join(self.tmp.name, "out2")
        self.m.render(vanilla, "world", other, log=quiet)
        a, b = all_files(self.out), all_files(other)
        self.assertEqual({k: v for k, v in a.items() if k.endswith(".png")},
                         {k: v for k, v in b.items() if k.endswith(".png")})
        self.assertEqual(sorted(k for k in a if k.startswith(("nether/", "end/"))),
                         sorted([f"{dim}/{level}/0_0.png" for dim in ("nether", "end") for level in "0123b"] + ["end/h/0_0.png"]))
        self.assertEqual(self.json("markers.json")["nether"], {"portals": [[12, 41, 25]], "beds": [], "allbeds": []})

    def test_another_worlds_dimensions_are_not_borrowed(self):
        self.assertEqual(sorted(self.m.dim_dirs(self.data, "other")), ["over"])


@NEEDS_NUMPY
class NewLayout(World):
    """A save as Minecraft 26.x writes it (seen in a world made by 26.4.1): every dimension in
    dimensions/minecraft/<name>, no <world>/region; "status"; palette entries that are a name,
    {"": name} or {id, properties}; the spawn in level.dat as spawn.pos."""

    new = True

    def dim(self, name):
        return mapworld.dim_folder(self.world, name)

    def test_the_fixture_is_a_new_save(self):
        self.assertFalse(os.path.exists(os.path.join(self.world, "region")))
        self.assertFalse(os.path.exists(os.path.join(self.world, "DIM-1")))
        with open(os.path.join(self.dim("overworld"), "region", "r.0.0.mca"), "rb") as f:
            raw = [r for _, _, r in self.m.region_chunks(f.read())]
        full = dict(self.m.nbt_load(raw[0], True))
        self.assertEqual(full["status"], "minecraft:full")
        self.assertNotIn("Status", full)
        pals = [s["block_states"]["palette"] for r in raw for s in self.m.nbt_load(r, True)["sections"] if "block_states" in s]
        self.assertIn(["minecraft:air", "somemod:odd_block"], pals)                              # plain names
        self.assertIn([{"": "minecraft:air"}, {"id": "minecraft:grass_block", "properties": {"level": "0"}}], pals)
        with open(os.path.join(self.world, "level.dat"), "rb") as f:
            data = self.m.nbt_load(gzip.decompress(f.read()), True)["Data"]
        self.assertNotIn("SpawnX", data)
        self.assertEqual(list(data["spawn"]["pos"]), [8, 64, -24])

    def test_every_dimension_is_found(self):
        self.assertEqual(self.m.dim_dirs(self.data, "world"),
                         {"over": self.dim("overworld"), "nether": self.dim("the_nether"), "end": self.dim("the_end")})

    def test_it_draws_the_same_map_as_the_old_layout(self):
        s = self.render()
        self.assertEqual((s["drawn"], s["chunks"], s["left"], s["bad"], s["unread"]), (4, 5, 0, 0, 0))
        old = os.path.join(self.tmp.name, "old")
        mapworld.make_world(old)
        other = os.path.join(self.tmp.name, "out2")
        self.m.render(old, "world", other, log=quiet)
        a, b = all_files(self.out), all_files(other)
        self.assertEqual(sorted(a), sorted(b))
        self.assertEqual(len([k for k in a if k.endswith(".png")]), 23)   # tiles of 3 dimensions, heights of 2, blocks of 3
        self.assertEqual({k: v for k, v in a.items() if k.endswith(".png")},
                         {k: v for k, v in b.items() if k.endswith(".png")})
        m = self.json("markers.json")
        self.assertEqual(m["spawn"], {"x": 8, "y": 64, "z": -24})
        self.assertEqual((m["over"]["beds"], m["over"]["allbeds"]), ([[104, 64, 201, "Alex"]], []))
        self.assertEqual(len(m["over"]["portals"]), 2)
        self.assertEqual(m["nether"], {"portals": [[12, 41, 25]], "beds": [], "allbeds": []})

    def test_a_live_pass_draws_it_and_then_only_what_changed(self):
        live = dict(LIVE)
        for root, _, names in os.walk(self.data):
            for n in names:
                os.utime(os.path.join(root, n), (time.time() - 100,) * 2)
        s = self.m.render(self.data, "world", self.out, log=quiet, live=live)
        self.assertEqual((s["drawn"], s["chunks"], s["left"]), (4, 5, 0))
        self.assertEqual(self.m.render(self.data, "world", self.out, log=quiet, live=live)["drawn"], 0)
        path = os.path.join(self.dim("the_nether"), "region", "r.0.0.mca")
        mapworld.NEW = True
        self.addCleanup(setattr, mapworld, "NEW", False)
        mapworld.write(path, mapworld.region({(1, 1): mapworld.chunk(1, 1, lambda x, z: (40, "minecraft:netherrack"), ypos=0)}))
        os.utime(path, (time.time() - 50,) * 2)
        s = self.m.render(self.data, "world", self.out, log=quiet, live=live)
        self.assertEqual((s["drawn"], s["chunks"]), (1, 1))

    def test_inhabited_and_bench_read_it(self):
        lines = []
        self.m.inhabited(self.data, "world", log=lines.append)
        self.assertIn("over: 3 chunks, longest 40000 ticks (0.6 h)", lines)
        self.m.bench(self.data, "world", log=lines.append)
        self.assertTrue(any(line.startswith("nether: 1 regions, 1 chunks") for line in lines), lines)

    def test_the_new_place_wins_where_a_dimension_is_in_both(self):
        # Left-overs in the old places (a world from before 26.x that the game moved) are not drawn.
        for sub in ("region", "DIM-1/region"):
            mapworld.write(os.path.join(self.world, sub, "r.9.9.mca"), mapworld.region({(0, 0): mapworld.chunk(288, 288, sand)}))
        mapworld.write(os.path.join(self.world, "DIM1", "region", "r.9.9.mca"), bytes(8192))
        self.assertEqual(self.m.dim_dirs(self.data, "world")["over"], self.dim("overworld"))
        self.render()
        for dim in ("over", "nether", "end"):
            self.assertNotIn("9_9", self.json("map.json")["dims"][dim]["tiles"]["0"])

    def test_each_dimension_is_looked_for_by_itself(self):
        # Only the Nether in the new place: the others are read from the old ones.
        old = os.path.join(self.tmp.name, "mixed")
        w = mapworld.make_world(old)
        os.makedirs(os.path.join(w, "dimensions", "minecraft"))
        os.rename(os.path.join(w, "DIM-1"), os.path.join(w, "dimensions", "minecraft", "the_nether"))
        os.makedirs(os.path.join(w, "dimensions", "minecraft", "overworld", "data"))     # no region/ in it: not a place
        self.assertEqual(self.m.dim_dirs(old, "world"), {
            "over": w, "nether": os.path.join(w, "dimensions", "minecraft", "the_nether"), "end": os.path.join(w, "DIM1")})

    def test_a_link_on_the_way_to_a_dimension_is_not_followed(self):
        for link in ("dimensions", "dimensions/minecraft", "dimensions/minecraft/the_end", "dimensions/minecraft/the_end/region"):
            with self.subTest(link=link):
                data = os.path.join(self.tmp.name, "d" + str(len(link)))
                w = mapworld.make_world(data, new=True)
                moved = os.path.join(self.tmp.name, "moved" + str(len(link)))
                os.rename(os.path.join(w, link), moved)
                os.symlink(moved, os.path.join(w, link))
                dirs = self.m.dim_dirs(data, "world")
                self.assertNotIn("end", dirs)
                if link.endswith("the_end") or link.endswith("region"):
                    self.assertEqual(sorted(dirs), ["nether", "over"])
                else:
                    self.assertEqual(dirs, {"over": w})            # nothing in it to draw: no <world>/region
                self.assertEqual(self.m.render(data, "world", os.path.join(data, "out"), log=quiet)["left"], 0)

    def test_a_palette_entry_any_way_it_is_written(self):
        name = self.m.block_name
        self.assertEqual([name("minecraft:stone"), name({"Name": "minecraft:dirt"}), name({"": "minecraft:sand"}),
                          name({"id": "minecraft:water", "properties": {"level": "0"}})],
                         ["minecraft:stone", "minecraft:dirt", "minecraft:sand", "minecraft:water"])
        for odd in (None, 5, {}, {"id": 5}, {"Name": ["x"]}, ["minecraft:stone"], {"other": "minecraft:stone"}):
            self.assertEqual(name(odd), "")

    def test_finished_goes_by_either_spelling_and_only_by_a_string(self):
        done = self.m.finished
        self.assertTrue(done({"status": "minecraft:full"}) and done({"Status": "full"}) and done({"Status": "minecraft:full"}))
        for c in ({}, {"status": "minecraft:features"}, {"Status": ["minecraft:full"]}, {"status": 5},
                  {"status": "minecraft:noise", "Status": "minecraft:full"}):
            self.assertFalse(done(c), c)

    def test_a_spawn_in_another_dimension_or_out_of_range_is_not_a_marker(self):
        def spawn(doc):
            d = os.path.join(self.tmp.name, "lvl")
            mapworld.write(os.path.join(d, "level.dat"), gzip.compress(mapworld.nbt({"Data": doc})))
            return self.m.read_spawn(d)
        self.assertEqual(spawn({"spawn": {"pos": IA([1, 2, 3])}}), {"x": 1, "y": 2, "z": 3})
        self.assertIsNone(spawn({"spawn": {"pos": IA([1, 2, 3]), "dimension": "minecraft:the_nether"}}))
        self.assertIsNone(spawn({"spawn": {"pos": IA([40_000_000, 2, 3])}}))
        for odd in ({"pos": IA([1, 2])}, {"pos": LA([1, 2, 3])}, {"pos": "1,2,3"}, {"pos": [I(1), I(2), I(3)]}, {}):
            self.assertIsNone(spawn({"spawn": odd}), odd)
        self.assertIsNone(spawn({"spawn": I(1)}))
        self.assertIsNone(spawn({"spawn": {"pos": IA([1, 2, 3]), "dimension": LA([1])}}))


@NEEDS_NUMPY
class Seed(World):
    """The seed: read only when the run is told the world allows spoilers (seed=True, --seed),
    written to seed.json and nowhere else, and taken away again when it is not allowed."""

    version = "1.20.1"

    def seed_file(self):
        return os.path.join(self.out, "seed.json")

    def test_without_the_flag_the_seed_is_not_read_and_nothing_is_written(self):
        read = []
        self.m.read_seed = lambda *a: read.append(a)
        self.render()
        self.assertEqual(read, [])
        self.assertFalse(os.path.exists(self.seed_file()))
        for name, data in all_files(self.out).items():
            self.assertNotIn(SEED, data, name)
            self.assertNotIn(SEED_BIN, data, name)

    def test_with_the_flag_it_is_in_seed_json_and_nowhere_else(self):
        self.render(seed=True)
        self.assertEqual(self.json("seed.json"), {"v": 1, "world": "world", "seed": "1234567890123", "version": self.version})
        for name, data in all_files(self.out).items():
            if name != "seed.json":
                self.assertNotIn(SEED, data, name)
                self.assertNotIn(SEED_BIN, data, name)
        self.assertNotIn("seed", json.dumps(self.json("map.json")))
        self.assertNotIn("seed", json.dumps(self.json("markers.json")))

    def test_only_true_is_yes(self):
        for other in (1, "true", "on", [True], {"on": True}, None, 0):
            self.render(seed=other)
            self.assertFalse(os.path.exists(self.seed_file()), other)

    def test_switched_off_again_the_file_goes_before_anything_else_is_done(self):
        self.render(seed=True)
        self.assertTrue(os.path.exists(self.seed_file()))
        seen = []
        real = self.m.dim_dirs
        self.m.dim_dirs = lambda *a: seen.append(os.path.exists(self.seed_file())) or real(*a)
        self.render()
        self.assertEqual(seen, [False])                 # gone before a region was looked at
        self.assertFalse(os.path.exists(self.seed_file()))
        self.render(live={"settle": 0, "regions": 4, "bytes": 1 << 30})
        self.assertFalse(os.path.exists(self.seed_file()))

    def test_a_live_pass_writes_and_removes_it_too(self):
        live = {"settle": 0, "regions": 4, "bytes": 1 << 30}
        self.render(live=live, seed=True)
        self.assertEqual(self.json("seed.json")["seed"], "1234567890123")
        self.render(live=live)
        self.assertFalse(os.path.exists(self.seed_file()))

    def test_unchanged_it_is_not_written_again(self):
        self.render(seed=True)
        before = os.stat(self.seed_file()).st_mtime_ns
        os.utime(self.seed_file(), ns=(1, 1))
        self.render(seed=True)
        self.assertEqual(os.stat(self.seed_file()).st_mtime_ns, 1)
        self.assertNotEqual(before, 1)

    def test_a_save_without_a_seed_leaves_no_file_and_takes_an_old_one_away(self):
        self.render(seed=True)
        os.remove(os.path.join(self.world, "level.dat"))
        gen = os.path.join(self.world, *mapworld.GEN_SETTINGS)
        if os.path.exists(gen):
            os.remove(gen)
        self.render(seed=True)
        self.assertFalse(os.path.exists(self.seed_file()))

    def test_another_worlds_seed_is_never_the_one_written(self):
        other = mapworld.make_world(self.data, name="other", new=self.new)
        mapworld.write(os.path.join(other, "level.dat"), mapworld.level_dat(0, 64, 0, seed=777, new=self.new))
        if self.new:
            mapworld.write(os.path.join(other, *mapworld.GEN_SETTINGS), mapworld.gen_settings(777))
        self.render(seed=True)
        self.assertEqual(self.json("seed.json")["seed"], "1234567890123")
        self.assertEqual(self.json("seed.json")["world"], "world")
        self.assertEqual(self.m.read_seed(other)["seed"], 777)

    def test_every_64_bit_seed_is_kept_whole(self):
        for seed in (0, -1, 1, 2**63 - 1, -2**63, 2**53 + 1, -7689156865098473341):
            mapworld.write(os.path.join(self.world, "level.dat"), mapworld.level_dat(8, 64, -24, seed=seed, new=self.new))
            if self.new:
                mapworld.write(os.path.join(self.world, *mapworld.GEN_SETTINGS), mapworld.gen_settings(seed))
            self.assertEqual(self.m.read_seed(self.world), {"seed": seed, "version": ""})
            self.render(seed=True)
            self.assertEqual(self.json("seed.json")["seed"], str(seed))      # text: a browser's numbers stop at 2^53

    def test_the_seed_is_read_in_one_place(self):
        with open(SCRIPT) as f:
            src = f.read()
        self.assertEqual(src.count("read_seed("), 2)            # its definition, and write_seed's call
        self.assertEqual(src.count("write_seed("), 2)           # its definition, and render's call
        self.assertIn("write_seed(data, world, out, seed is True)", src)
        self.assertEqual(src.count("SEED_SPEC)"), 2)            # SEED_SPEC and LEVEL_SEED_SPEC, each used once
        self.assertIn('seed="--seed" in argv', src)

    def test_the_command_line(self):
        base = [sys.executable, "-I", SCRIPT, "render", "--data", self.data, "--world", "world", "--out", self.out, "--seconds", "60"]
        r = subprocess.run(base + ["--seed"], capture_output=True, timeout=120, check=False)
        self.assertEqual((r.returncode, r.stderr), (0, b""))
        self.assertEqual(self.json("seed.json")["seed"], "1234567890123")
        self.assertNotIn(SEED, r.stdout)                         # not in what the agent logs
        r = subprocess.run(base, capture_output=True, timeout=120, check=False)
        self.assertEqual((r.returncode, r.stderr), (0, b""))
        self.assertFalse(os.path.exists(self.seed_file()))
        self.assertNotIn(SEED, r.stdout)


@NEEDS_NUMPY
class SeedNewLayout(Seed):
    """The same for a save as Minecraft 26.x keeps it: the seed is in
    data/minecraft/world_gen_settings.dat (data.seed), and level.dat has no WorldGenSettings."""

    new = True
    version = "26.4.1"

    def test_the_fixture_keeps_the_seed_where_26_does(self):
        with open(os.path.join(self.world, "level.dat"), "rb") as f:
            level = gzip.decompress(f.read())
        self.assertNotIn(SEED_BIN, level)
        self.assertNotIn(b"WorldGenSettings", level)
        with open(os.path.join(self.world, *mapworld.GEN_SETTINGS), "rb") as f:
            self.assertIn(SEED_BIN, gzip.decompress(f.read()))

    def test_the_new_file_wins_over_a_left_over_in_level_dat(self):
        # A world from before 26.x that the game moved: the old tag may still be in level.dat.
        mapworld.write(os.path.join(self.world, "level.dat"), mapworld.level_dat(8, 64, -24, seed=5, new=False))
        self.assertEqual(self.m.read_seed(self.world)["seed"], 1234567890123)
        os.remove(os.path.join(self.world, *mapworld.GEN_SETTINGS))
        self.assertEqual(self.m.read_seed(self.world)["seed"], 5)


@NEEDS_NUMPY
class CommandLine(World):
    """The script as mc-agent runs it, and the promise about the seed."""

    def run_cli(self, *args):
        return subprocess.run([sys.executable, "-I", SCRIPT, *args], capture_output=True, timeout=120, check=False)

    def test_render_and_the_seed(self):
        with open(os.path.join(self.world, "level.dat"), "rb") as f:
            self.assertIn(SEED_BIN, gzip.decompress(f.read()))      # it is there to be found
        r = self.run_cli("render", "--data", self.data, "--world", "world", "--out", self.out, "--seconds", "60")
        self.assertEqual((r.returncode, r.stderr), (0, b""))
        summary = json.loads(r.stdout.splitlines()[-1])
        self.assertEqual((summary["drawn"], summary["left"], summary["bad"]), (4, 0, 0))
        files = all_files(self.out)
        self.assertEqual(len(files), 26)                            # 16 tiles, 3 heights files, 4 which-block files, 3 JSON files
        for name, data in list(files.items()) + [("stdout", r.stdout)]:
            self.assertNotIn(SEED, data, name)
            self.assertNotIn(SEED_BIN, data, name)
            self.assertNotIn(b"seed", data.lower() if not name.endswith(".png") else b"", name)

    def test_inhabited(self):
        r = self.run_cli("inhabited", "--data", self.data, "--world", "world")
        self.assertEqual((r.returncode, r.stderr), (0, b""))
        self.assertNotIn(SEED, r.stdout)
        lines = r.stdout.decode().splitlines()
        self.assertEqual(len(lines), 3 * 8)                         # a heading and seven bands for each dimension
        self.assertEqual(lines[0], "over: 3 chunks, longest 40000 ticks (0.6 h)")
        self.assertEqual((lines[8], lines[16]), ("nether: 1 chunks, longest 0 ticks (0.0 h)",
                                                 "end: 1 chunks, longest 0 ticks (0.0 h)"))
        bands = [line.split(":")[0].strip() for line in lines[1:8]]
        self.assertEqual(bands, ["never", "under 10 s", "10 s to 1 min", "1 to 10 min", "10 min to 1 h", "1 to 10 h",
                                 "over 10 h"])
        counts = [int(line.split(":")[1].split()[0]) for line in lines[1:8]]
        self.assertEqual(counts, [2, 0, 0, 0, 1, 0, 0])             # 40000 ticks is 33 minutes
        self.assertTrue(lines[5].endswith("33.3 %"), lines[5])
        self.assertFalse(os.path.exists(self.out))                  # it writes nothing

    def test_inhabited_bands(self):
        mapworld.write(os.path.join(self.world, "region", "r.0.0.mca"), mapworld.region({
            (i, 0): mapworld.chunk(i, 0, mapworld.grass, inhabited=t)
            for i, t in enumerate((0, 1, 200, 201, 1200, 12000, 72000, 720000, 720001, 2**40))}))
        lines = []
        self.m.inhabited(self.data, "world", log=lines.append)
        counts = [int(line.split(":")[1].split()[0]) for line in lines[1:8]]
        self.assertEqual(counts, [2, 2, 2, 1, 1, 1, 2])             # the sand chunk is the second "never"
        self.assertTrue(lines[0].startswith("over: 11 chunks, longest 1099511627776 ticks"))

    def test_bench_writes_nothing_and_prints_numbers(self):
        r = self.run_cli("bench", "--data", self.data, "--world", "world", "--regions", "2")
        self.assertEqual((r.returncode, r.stderr), (0, b""))
        self.assertNotIn(SEED, r.stdout)
        self.assertEqual([line.split(":")[0] for line in r.stdout.decode().splitlines()], ["over", "nether", "end"])
        self.assertFalse(os.path.exists(self.out))

    def test_usage(self):
        for args in ([], ["render"], ["draw", "--data", self.data, "--world", "world"],
                     ["render", "--data", self.data, "--world", "world"],                      # no --out
                     ["render", "--data", self.data, "--world", "../world", "--out", self.out],
                     ["render", "--data", self.data, "--world", "World", "--out", self.out],
                     ["inhabited", "--data", self.data, "--world", "a/b"]):
            out, err = io.StringIO(), io.StringIO()
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err), self.assertRaises(SystemExit) as e:
                self.m.main(["mc-map"] + args)
            self.assertTrue(e.exception.code, args)                 # a message, so a non-zero exit
            self.assertEqual(out.getvalue(), "")
        self.assertFalse(os.path.exists(self.out))

    def test_main_prints_one_line_of_numbers(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.m.main(["mc-map", "render", "--data", self.data, "--world", "world", "--out", self.out])
        lines = out.getvalue().splitlines()
        self.assertEqual(lines[:3], ["over: 2 tiles", "nether: 1 tiles", "end: 1 tiles"])
        self.assertEqual(sorted(json.loads(lines[3])), ["bad", "chunks", "drawn", "left", "seconds", "slow", "unread"])
        self.assertNotIn(SEED.decode(), out.getvalue())


class WithoutNumpy(unittest.TestCase):
    def test_helper_says_whether_numpy_is_there(self):
        self.assertIsInstance(HAVE_NUMPY, bool)
        self.assertTrue(os.path.isfile(SCRIPT))


if __name__ == "__main__":
    unittest.main()
