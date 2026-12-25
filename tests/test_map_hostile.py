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

import mapworld
from helpers import HAVE_NUMPY, ROOT, load_map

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
        self.assertEqual(got, {"portals": [], "beds": []})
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


if __name__ == "__main__":
    unittest.main()
