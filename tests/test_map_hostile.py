"""scripts/mc-map/mc-map.py against save files made to waste its time and memory (review).

A world's files are not trusted: a mod, or a world copied in, writes whatever it likes. One small
region file must not be able to hold the renderer (and so the VM) for longer than its time.
Needs numpy; without it every test here is skipped."""

import json
import os
import struct
import tempfile
import time
import unittest
import zlib

import sys

import mapworld
from helpers import FUNCTIONS, HAVE_NUMPY, ROOT, load_map

if FUNCTIONS not in sys.path:
    sys.path.insert(0, FUNCTIONS)
import maps  # noqa: E402 - the page's side (pure logic): it reads the heights the renderer writes

NEEDS_NUMPY = unittest.skipUnless(HAVE_NUMPY, "numpy is not installed (mc-map needs it)")


def load(path):
    with open(path) as f:
        return json.load(f)


def name(s):
    return struct.pack(">H", len(s)) + s.encode()


def bomb_chunk(key, n):
    """A chunk whose list `key` says it holds n empty compounds (n zero bytes: it compresses to nothing)."""
    return (b"\x0a\0\0" + b"\x08" + name("Status") + name("minecraft:full")
            + b"\x09" + name(key) + b"\x0a" + struct.pack(">i", n) + bytes(n) + b"\0")


def shared_sector_region(raw):
    """The reviewer's file: all 1024 header entries point at the same sectors, which hold one chunk."""
    data = zlib.compress(raw, 9)
    blob = struct.pack(">IB", len(data) + 1, 2) + data
    n = -(-len(blob) // 4096)
    header = bytearray(8192)
    for i in range(1024):
        struct.pack_into(">I", header, 4 * i, (2 << 8) | n)
    return bytes(header) + blob.ljust(n * 4096, b"\0")


@NEEDS_NUMPY
class Hostile(unittest.TestCase):
    def setUp(self):
        self.m = load_map()
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.data, self.out = os.path.join(self.tmp.name, "data"), os.path.join(self.tmp.name, "out")
        self.addCleanup(lambda: self.m._until.__setitem__(0, None))

    def world(self):
        return mapworld.make_world(self.data)

    def test_the_file_is_small(self):
        self.assertLess(len(shared_sector_region(bomb_chunk("sections", 16_000_000))), 40_000)

    def test_a_list_too_long_to_keep_is_refused_before_it_is_built(self):
        raw = bomb_chunk("sections", 16_000_000)
        t = time.monotonic()
        with self.assertRaises(self.m.NbtError):
            self.m.nbt_load(raw, self.m.CHUNK_SPEC)
        self.assertLess(time.monotonic() - t, 0.5)
        # At the limit it is still read.
        ok = self.m.nbt_load(bomb_chunk("sections", self.m.MAX_LIST), self.m.CHUNK_SPEC)
        self.assertEqual(len(ok["sections"]), self.m.MAX_LIST)

    def test_a_list_that_is_only_stepped_over_is_limited_too(self):
        raw = bomb_chunk("nobody_reads_this", 16_000_000)
        t = time.monotonic()
        with self.assertRaises(self.m.NbtError):
            self.m.nbt_load(raw, self.m.CHUNK_SPEC)
        self.assertLess(time.monotonic() - t, 2)
        # A long list that a real chunk may hold is stepped over as before.
        self.assertEqual(self.m.nbt_load(bomb_chunk("block_ticks", 50_000), self.m.CHUNK_SPEC), {"Status": "minecraft:full"})
        # The allowance is for each chunk, not for the run.
        for _ in range(20):
            self.m.nbt_load(bomb_chunk("block_ticks", 50_000), self.m.CHUNK_SPEC)

    def test_a_poi_chunk_with_a_huge_list_is_refused(self):
        raw = (b"\x0a\0\0" + b"\x0a" + name("Sections") + b"\x0a" + name("4")
               + b"\x09" + name("Records") + b"\x0a" + struct.pack(">i", 16_000_000) + bytes(16_000_000) + b"\0\0\0")
        t = time.monotonic()
        self.assertEqual(list(self.m.poi_records(shared_sector_region(raw))), [])
        self.assertLess(time.monotonic() - t, 3)

    def test_sectors_belong_to_one_chunk(self):
        stats = {}
        got = list(self.m.region_chunks(shared_sector_region(bomb_chunk("sections", 100_000)), stats))
        self.assertEqual(len(got), 1)
        self.assertEqual(stats["bad"], 1023)
        # Overlapping only in part counts too; chunks side by side do not.
        good = mapworld.region({(0, 0): mapworld.chunk(0, 0, mapworld.grass), (1, 0): mapworld.chunk(1, 0, mapworld.grass)})
        self.assertEqual(len(list(self.m.region_chunks(good))), 2)
        both = bytearray(good)
        first = struct.unpack_from(">I", both, 0)[0]
        struct.pack_into(">I", both, 4, ((first >> 8) << 8) | 2)       # the second entry starts where the first does
        self.assertEqual(len(list(self.m.region_chunks(bytes(both)))), 1)

    def test_the_reviewers_file_no_longer_holds_the_run(self):
        w = self.world()
        mapworld.write(os.path.join(w, "region", "r.1.0.mca"), shared_sector_region(bomb_chunk("sections", 16_000_000)))
        mapworld.write(os.path.join(w, "poi", "r.1.0.mca"), shared_sector_region(bomb_chunk("Sections", 16_000_000)))
        lines = []
        t = time.monotonic()
        summary = self.m.render(self.data, "world", self.out, seconds=5, log=lines.append)
        self.assertLess(time.monotonic() - t, 5)
        self.assertEqual(summary["left"], 0)
        self.assertGreaterEqual(summary["bad"], 1024)
        index = load(os.path.join(self.out, "map.json"))
        self.assertIn("0_0", index["dims"]["over"]["tiles"]["0"])          # the real land is drawn
        self.assertNotIn("1_0", index["dims"]["over"]["tiles"]["0"])
        markers = load(os.path.join(self.out, "markers.json"))
        self.assertEqual(len(markers["over"]["portals"]), 2)
        # ...and it is not read again while it stays the same.
        reads = []
        real = self.m.read_file
        self.m.read_file = lambda p, *a: reads.append(p) or real(p, *a)
        self.m.render(self.data, "world", self.out, seconds=5, log=lines.append)
        self.assertFalse([p for p in reads if p.endswith(os.path.join("region", "r.1.0.mca"))])

    def test_a_region_that_takes_too_long_is_given_up_and_remembered(self):
        w = self.world()
        slow = os.path.join(w, "region", "r.3.3.mca")
        mapworld.write(slow, mapworld.region({(x, 0): mapworld.chunk(96 + x, 96, mapworld.grass) for x in range(12)}))
        self.m.REGION_SECONDS = 0.05
        real = self.m.chunk_surface

        def crawl(chunk, pal):
            if chunk.get("xPos", 0) >= 96:
                until = time.monotonic() + 0.03       # (not sleep: other tests replace it)
                while time.monotonic() < until:
                    pass
            return real(chunk, pal)
        self.m.chunk_surface = crawl
        lines = []
        summary = self.m.render(self.data, "world", self.out, seconds=5, log=lines.append)
        self.assertEqual(summary["slow"], 1)
        self.assertEqual(summary["left"], 0)
        self.assertIn("over region 3,3: took too long, left out", lines)
        index = load(os.path.join(self.out, "map.json"))
        self.assertIn("0_0", index["dims"]["over"]["tiles"]["0"])
        self.assertIn("-1_-1", index["dims"]["over"]["tiles"]["0"])          # regions after it are still drawn
        self.assertNotIn("3_3", index["dims"]["over"]["tiles"]["0"])
        state = load(os.path.join(self.out, "state.json"))
        self.assertEqual(state["over"]["3_3"][2:], [0])
        self.assertIsNone(self.m._until[0])                                  # the clock is put away
        # Not tried again until the file changes; then it is (and this time it is quick enough).
        self.m.REGION_SECONDS = 30
        self.assertEqual(self.m.render(self.data, "world", self.out, seconds=5, log=lines.append)["drawn"], 0)
        os.utime(slow, ns=(1, 1))
        self.assertEqual(self.m.render(self.data, "world", self.out, seconds=5, log=lines.append)["drawn"], 1)

    def test_the_clock_is_looked_at_before_every_chunk(self):
        buf = mapworld.region({(x, 0): mapworld.chunk(x, 0, mapworld.grass) for x in range(4)})
        self.m._until[0] = time.monotonic() - 1
        with self.assertRaises(self.m.OutOfTime):
            list(self.m.region_chunks(buf))
        with self.assertRaises(self.m.OutOfTime):
            self.m.draw_region(buf, "over", self.m.Palette())
        self.assertFalse(issubclass(self.m.OutOfTime, self.m.NBT_ERRORS))    # never taken for a bad chunk
        self.m._until[0] = None
        self.assertEqual(len(list(self.m.region_chunks(buf))), 4)

    def test_a_poi_file_that_takes_too_long_is_left_out(self):
        w = self.world()
        self.m.REGION_SECONDS = -1                # every file is out of time at its first chunk
        lines = []
        got = self.m.read_markers(os.path.join(w, "poi"), time.monotonic() + 60, lines.append)
        self.assertEqual(got, {"portals": [], "homes": []})
        self.assertTrue(lines and all("took too long" in line for line in lines))
        self.assertIsNone(self.m._until[0])

    def test_what_is_done_is_saved_after_each_dimension(self):
        self.world()
        self.m.render(self.data, "world", self.out, seconds=5, log=lambda s: None)
        first = load(os.path.join(self.out, "map.json"))
        real = self.m.read_markers
        calls = []

        def dies_in_the_nether(folder, *a):
            calls.append(folder)
            if len(calls) == 2:
                raise KeyboardInterrupt        # the process is ended here
            return real(folder, *a)
        self.m.read_markers = dies_in_the_nether
        mapworld.write(os.path.join(self.data, "world", "region", "r.2.2.mca"),
                       mapworld.region({(0, 0): mapworld.chunk(64, 64, mapworld.grass)}))
        with self.assertRaises(KeyboardInterrupt):
            self.m.render(self.data, "world", self.out, seconds=5, log=lambda s: None)
        cut = load(os.path.join(self.out, "map.json"))
        self.assertIn("2_2", cut["dims"]["over"]["tiles"]["0"])                   # the Overworld's new tile is listed
        self.assertTrue(os.path.isfile(os.path.join(self.out, "over", "0", "2_2.png")))
        self.assertEqual(cut["dims"]["nether"], first["dims"]["nether"])          # what was not reached is as it was
        self.assertEqual(cut["dims"]["end"], first["dims"]["end"])
        self.m.read_markers = real
        self.assertEqual(self.m.render(self.data, "world", self.out, seconds=5, log=lambda s: None)["drawn"], 0)

    # -- heights (<dim>/h): the page reads a pin's y from them, so they are held to the same rules --

    def heights_match_the_index(self):
        """Every level-0 tile of the Overworld and the End has its heights file, and there is no other."""
        index = load(os.path.join(self.out, "map.json"))["dims"]
        for dim in ("over", "end"):
            folder = os.path.join(self.out, dim, "h")
            have = sorted(os.listdir(folder)) if os.path.isdir(folder) else []
            self.assertEqual(have, sorted(k + ".png" for k in index.get(dim, {}).get("tiles", {}).get("0", {})), dim)
            for n in have:
                with open(os.path.join(folder, n), "rb") as f:
                    self.assertTrue(maps.is_tile(f.read()), n)
        self.assertFalse(os.path.exists(os.path.join(self.out, "nether", "h")))

    def test_a_region_left_out_or_given_up_has_no_heights_either(self):
        w = self.world()
        mapworld.write(os.path.join(w, "region", "r.1.0.mca"), shared_sector_region(bomb_chunk("sections", 16_000_000)))
        mapworld.write(os.path.join(w, "region", "r.2.0.mca"), mapworld.region({(0, 0): b"\x04\x22\x4d\x18" + bytes(40)}, kind=4))
        slow = os.path.join(w, "region", "r.3.3.mca")
        mapworld.write(slow, mapworld.region({(x, 0): mapworld.chunk(96 + x, 96, mapworld.grass) for x in range(12)}))
        self.m.REGION_SECONDS = 0.05
        real = self.m.chunk_surface

        def crawl(chunk, pal):
            if chunk.get("xPos", 0) >= 96:
                until = time.monotonic() + 0.03
                while time.monotonic() < until:
                    pass
            return real(chunk, pal)
        self.m.chunk_surface = crawl
        summary = self.m.render(self.data, "world", self.out, seconds=5, log=lambda s: None)
        self.assertEqual(summary["slow"], 1)
        self.heights_match_the_index()
        self.assertEqual(sorted(os.listdir(os.path.join(self.out, "over", "h"))), ["-1_-1.png", "0_0.png"])
        # Quick enough the next time: it gets its tile and its heights together.
        self.m.REGION_SECONDS = 30
        os.utime(slow, ns=(1, 1))
        self.assertEqual(self.m.render(self.data, "world", self.out, seconds=5, log=lambda s: None)["drawn"], 1)
        self.heights_match_the_index()
        self.assertIn("3_3.png", os.listdir(os.path.join(self.out, "over", "h")))

    def test_a_run_out_of_time_never_leaves_heights_without_their_tile(self):
        self.world()
        clock = [0.0]
        real = time.monotonic
        self.addCleanup(setattr, time, "monotonic", real)
        for seconds in (0, 1, 2, 3, 600):                           # each run gets a little further (the clock jumps a second a look)
            def tick():
                clock[0] += 0.3
                return clock[0]
            time.monotonic = tick
            self.m.render(self.data, "world", self.out, seconds=seconds, log=lambda s: None)
            time.monotonic = real
            self.heights_match_the_index()
        self.assertEqual(load(os.path.join(self.out, "map.json"))["left"], 0)
        self.assertEqual(sorted(os.listdir(os.path.join(self.out, "end", "h"))), ["0_0.png"])

    def test_a_chunk_that_lies_about_how_high_it_is_cannot_write_a_height_the_page_would_misread(self):
        """yPos and the heightmap are the file's word. Whatever they say, the heights file is still
        one of ours, and each height the page reads is a whole number its own bounds can judge."""
        w = self.world()
        lies = {}
        for i, ypos in enumerate((-64, 64, -4, 0, 20)):
            lies[(i, 0)] = mapworld.chunk(96 + i, 96, lambda x, z: (ypos * 16 + 3 * x, "minecraft:stone"), ypos=ypos)
        doc = bytearray(mapworld.chunk(110, 96, mapworld.grass))
        at = doc.index(b"yPos") + 4
        struct.pack_into(">i", doc, at, 2**31 - 1)                  # a yPos far outside any world
        lies[(14, 0)] = bytes(doc)
        mapworld.write(os.path.join(w, "region", "r.3.3.mca"), mapworld.region(lies))
        self.m.render(self.data, "world", self.out, seconds=30, log=lambda s: None)
        self.heights_match_the_index()
        with open(os.path.join(self.out, "over", "h", "3_3.png"), "rb") as f:
            data = f.read()
        seen = set()
        for x in range(0, 16 * 16):
            y = maps.height_at(data, x, 0)
            self.assertTrue(y is None or (isinstance(y, int) and -maps.HEIGHT_BASE <= y <= 65535 - maps.HEIGHT_BASE), (x, y))
            seen.add(y)
        self.assertIn(-1024, seen)                                  # yPos -64: the lowest a chunk may claim
        self.assertIn(1024, seen)                                   # yPos 64: the highest
        self.assertEqual(maps.height_at(data, 14 * 16, 0), 63)      # the absurd yPos is read as the usual -4

    def test_region_names(self):
        folder = os.path.join(self.tmp.name, "region")
        ok = ["r.0.0.mca", "r.-1.7.mca", "r.58594.-58594.mca"]
        bad = ["r.999999.-999999.mca", "r.58595.0.mca", "r.0.-58595.mca", "r.-0.0.mca", "r.00.0.mca", "r.01.2.mca",
               "r.0.0.mca.bak", "r.1.mca", "r.+1.0.mca", "r.1.0.MCA"]
        for n in ok + bad:
            mapworld.write(os.path.join(folder, n), bytes(8192))
        self.assertEqual(sorted(os.path.basename(p) for p, _, _ in self.m.list_regions(folder)), sorted(ok))

    def test_a_linked_region_or_poi_folder_is_not_followed(self):
        w = self.world()
        elsewhere = os.path.join(self.tmp.name, "elsewhere")
        mapworld.write(os.path.join(elsewhere, "r.0.0.mca"), bytes(8192))
        link = os.path.join(self.tmp.name, "linked")
        os.symlink(elsewhere, link)
        self.assertEqual(len(self.m.list_regions(elsewhere)), 1)
        self.assertEqual(self.m.list_regions(link), [])
        os.rename(os.path.join(w, "DIM-1", "region"), os.path.join(self.tmp.name, "nether-region"))
        os.symlink(os.path.join(self.tmp.name, "nether-region"), os.path.join(w, "DIM-1", "region"))
        self.assertNotIn("nether", self.m.dim_dirs(self.data, "world"))

    def test_chunks_stored_another_way_are_counted_and_said(self):
        w = self.world()
        mapworld.write(os.path.join(w, "region", "r.2.0.mca"), mapworld.region({(0, 0): b"\x04\x22\x4d\x18" + bytes(40)}, kind=4))
        lines = []
        summary = self.m.render(self.data, "world", self.out, seconds=5, log=lines.append)
        self.assertEqual(summary["unread"], 1)
        self.assertTrue([line for line in lines if "does not read" in line], lines)

    def test_the_process_ends_itself_a_little_after_its_time(self):
        with open(os.path.join(ROOT, "scripts", "mc-map", "mc-map.py")) as f:
            src = f.read()
        self.assertIn("signal.alarm(max(5, seconds) + 90)", src)
        self.assertNotIn("signal.signal(", src)         # SIGALRM is not caught: it ends the process


@NEEDS_NUMPY
class HostileSeed(unittest.TestCase):
    """The files the seed is read from are the save's own, so untrusted: whatever is in them, the
    answer is "no seed" (no seed.json), never an error, and the map is still drawn."""

    def setUp(self):
        self.m = load_map()
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.data, self.out = os.path.join(self.tmp.name, "data"), os.path.join(self.tmp.name, "out")
        self.world = mapworld.make_world(self.data, new=True)
        self.gen = os.path.join(self.world, *mapworld.GEN_SETTINGS)
        self.level = os.path.join(self.world, "level.dat")

    def no_seed(self, why):
        self.assertIsNone(self.m.read_seed(self.world), why)
        s = self.m.render(self.data, "world", self.out, log=lambda *a: None, seed=True)
        self.assertFalse(os.path.exists(os.path.join(self.out, "seed.json")), why)
        self.assertTrue(os.path.exists(os.path.join(self.out, "map.json")), why)     # the map is drawn all the same
        self.assertEqual(s["bad"], 0, why)

    def docs(self):
        """Documents that hold no seed a reader should take, by what is wrong with them."""
        B, I, L, LA, IA, nbt = mapworld.B, mapworld.I, mapworld.L, mapworld.LA, mapworld.IA, mapworld.nbt
        deep = {"seed": L(5)}
        for _ in range(80):
            deep = {"data": deep}
        return {
            "no tag": nbt({"data": {"bonus_chest": B(0)}}),
            "no compound": nbt({"DataVersion": I(1)}),
            "an int": nbt({"data": {"seed": I(5)}}),
            "a byte": nbt({"data": {"seed": B(5)}}),
            "text": nbt({"data": {"seed": "1234567890123"}}),
            "a compound": nbt({"data": {"seed": {"seed": L(5)}}}),
            "a list": nbt({"data": {"seed": [L(5)]}}),
            "a long array": nbt({"data": {"seed": LA([5])}}),
            "an int array": nbt({"data": {"seed": IA([5, 6])}}),
            "data is a list": nbt({"data": [{"seed": L(5)}]}),
            "data is text": nbt({"data": "seed"}),
            "elsewhere": nbt({"seed": L(5), "Data": {"seed": L(5)}, "data2": {"seed": L(5)}}),
            "too deep": nbt(deep),
            "not a compound": b"\x08\0\0\0\x04seed",
            "empty": b"",
            "cut short": nbt({"data": {"seed": L(5)}})[:-6],
            "a tag that is not one": b"\x0a\0\0\x0a\0\x04data\x63\0\x04seed" + bytes(16),
            "a huge list": b"\x0a\0\0\x09" + name("data") + b"\x0a" + struct.pack(">i", 2**31 - 1),
        }

    def test_the_real_shape_is_read(self):
        self.assertEqual(self.m.read_seed(self.world), {"seed": 1234567890123, "version": "26.4.1"})

    def test_a_missing_tag_or_one_of_another_type_is_no_seed(self):
        os.remove(self.level)        # so nothing else could supply one
        for why, doc in self.docs().items():
            mapworld.write(self.gen, mapworld.gz(doc))
            self.no_seed(why)

    def test_the_same_in_an_old_level_dat(self):
        B, I, L, LA, nbt = mapworld.B, mapworld.I, mapworld.L, mapworld.LA, mapworld.nbt
        os.remove(self.gen)
        for why, gen in (("no tag", {"dimensions": {}}), ("an int", {"seed": I(5)}), ("text", {"seed": "5"}),
                         ("a compound", {"seed": {"seed": L(5)}}), ("a long array", {"seed": LA([5])}),
                         ("a byte", {"seed": B(1)})):
            mapworld.write(self.level, mapworld.gz(nbt({"Data": {"WorldGenSettings": gen, "seed": I(9)}})))
            self.no_seed(why)
        for why, doc in (("settings are a list", {"Data": {"WorldGenSettings": [{"seed": L(5)}]}}),
                         ("Data is a list", {"Data": [{"WorldGenSettings": {"seed": L(5)}}]}),
                         ("at the top", {"WorldGenSettings": {"seed": L(5)}, "seed": L(5)})):
            mapworld.write(self.level, mapworld.gz(nbt(doc)))
            self.no_seed(why)
        mapworld.write(self.level, mapworld.gz(nbt({"Data": {"WorldGenSettings": {"seed": L(-42)}}})))
        self.assertEqual(self.m.read_seed(self.world), {"seed": -42, "version": ""})

    def test_not_gzip_or_cut_short(self):
        os.remove(self.level)
        good = mapworld.gen_settings()
        for why, raw in (("plain NBT", mapworld.nbt({"data": {"seed": mapworld.L(5)}})), ("noise", os.urandom(300)),
                         ("half a file", good[:len(good) // 2]), ("no trailer", good[:-8]),
                         ("zlib, not gzip", zlib.compress(b"x" * 100)), ("nothing", b"")):
            mapworld.write(self.gen, raw)
            self.no_seed(why)

    def test_an_oversized_file_is_not_read(self):
        os.remove(self.level)
        with open(self.gen, "wb") as f:            # larger than the limit on disk: not opened at all
            f.write(mapworld.gen_settings())
            f.truncate(self.m.MAX_SEED_FILE_BYTES + 1)
        self.no_seed("too large on disk")
        # Small on disk, enormous once inflated: read up to the limit and refused, quickly.
        pad = {"pad" + str(i): mapworld.LA([0] * 200_000) for i in range(12)}
        bomb = mapworld.gz(mapworld.nbt(dict(pad, data={"seed": mapworld.L(5)})))
        self.assertLess(len(bomb), self.m.MAX_SEED_FILE_BYTES)
        self.assertGreater(12 * 200_000 * 8, self.m.MAX_CHUNK_BYTES)
        mapworld.write(self.gen, bomb)
        began = time.monotonic()
        self.no_seed("a bomb")
        self.assertLess(time.monotonic() - began, 20)

    def test_an_oversized_level_dat_gives_no_seed_either(self):
        os.remove(self.gen)
        pad = {"pad" + str(i): mapworld.LA([0] * 200_000) for i in range(12)}
        doc = mapworld.nbt({"Data": dict(pad, WorldGenSettings={"seed": mapworld.L(5)})})
        mapworld.write(self.level, mapworld.gz(doc))
        self.no_seed("level.dat inflates past the limit")

    def test_links_are_not_followed(self):
        os.remove(self.level)
        real = os.path.join(self.tmp.name, "elsewhere.dat")
        mapworld.write(real, mapworld.gen_settings(99))
        os.remove(self.gen)
        os.symlink(real, self.gen)
        self.no_seed("the file is a link")
        os.remove(self.gen)
        folder = os.path.dirname(self.gen)
        os.rmdir(folder)
        away = os.path.join(self.tmp.name, "away")
        mapworld.write(os.path.join(away, "world_gen_settings.dat"), mapworld.gen_settings(99))
        os.symlink(away, folder)
        self.no_seed("the folder is a link")
        os.remove(folder)
        os.makedirs(self.gen)                       # a folder where the file should be
        self.no_seed("a folder, not a file")

    def test_the_version_is_a_short_plain_string_or_nothing(self):
        I, nbt = mapworld.I, mapworld.nbt
        for bad in ("<script>alert(1)</script>", "26.4.1\n", " 26.4.1", "", "x" * 33, "26.4.1\u202e", "../../etc", "a\0b",
                    I(26), {"Name": "26.4.1"}, ["26.4.1"]):
            mapworld.write(self.level, mapworld.gz(nbt({"Data": {"Version": {"Name": bad}}})))
            self.assertEqual(self.m.read_seed(self.world), {"seed": 1234567890123, "version": ""}, repr(bad))
        for bad in ({"Data": {"Version": "26.4.1"}}, {"Data": {"Version": [{"Name": "26.4.1"}]}}, {"Version": {"Name": "26.4.1"}}):
            mapworld.write(self.level, mapworld.gz(nbt(bad)))
            self.assertEqual(self.m.read_seed(self.world)["version"], "")
        for good in ("26.4.1", "1.20.1", "26.1-snapshot-3", "1.21.11 Pre-Release 2", "25w14craftmine"):
            mapworld.write(self.level, mapworld.gz(nbt({"Data": {"Version": {"Name": good}}})))
            self.assertEqual(self.m.read_seed(self.world)["version"], good)
        mapworld.write(self.level, b"not a level.dat")        # a level.dat that cannot be read: the seed still, no version
        self.assertEqual(self.m.read_seed(self.world), {"seed": 1234567890123, "version": ""})

    def test_what_is_written_is_built_here_not_copied(self):
        mapworld.write(self.level, mapworld.gz(mapworld.nbt({"Data": {"Version": {"Name": "26.4.1", "Series": "<b>main</b>"},
                                                                      "LevelName": "<i>w</i>"}})))
        self.m.render(self.data, "world", self.out, log=lambda *a: None, seed=True)
        with open(os.path.join(self.out, "seed.json"), "rb") as f:
            raw = f.read()
        self.assertEqual(raw, b'{"v":1,"world":"world","seed":"1234567890123","version":"26.4.1"}')


if __name__ == "__main__":
    unittest.main()
