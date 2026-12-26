#!/usr/bin/env python3
"""mc-map: draws the world map's tiles and markers from a Minecraft save (1.18+ chunk format).

Run by mc-agent after the server has stopped, inside a small container that has numpy and
nothing else: no network, a read-only view of the world, one folder it may write to. It never
uploads anything; mc-agent does that with the files it finds in the output folder.

  mc-map render --data DIR --world NAME --out DIR [--seconds N] [--seed]
        Draw what changed since the last run, then the zoomed-out levels, markers.json and
        map.json. Stops starting new regions after N seconds and finishes with what it has;
        the rest is picked up by the next run. --seed: the owner allows spoilers for this
        world, so its seed is read too and written to seed.json; without it the seed is not
        read and a seed.json from an earlier run is removed.
  mc-map inhabited --data DIR --world NAME
        Print how long players have been near each chunk (InhabitedTime), as a histogram.
        A tool for deciding the "lived in" threshold of the underground view (stage 2).
  mc-map bench --data DIR --world NAME [--regions N]
        Time the surface pass and a full decode of every section, without writing anything.

Output, under --out:
  <dim>/0/<rx>_<rz>.png     one 512x512 tile per region file, one pixel a block
  <dim>/<L>/<tx>_<tz>.png   L = 1..MAX_LEVEL: each covers 2x2 tiles of the level below
  <dim>/h/<rx>_<rz>.png     the height of the top block of every column (over and end)
  <dim>/b/<rx>_<rz>.png     which block is on top of every column, and the one under it where
                            the top one is water, glass or a small thing (see block_image):
                            what the page paints textures from when the map is zoomed right in
  markers.json              world spawn, portals people built, beds: each player's own (where
                            they respawn, with their name) and the others, unnamed
  map.json                  which tiles exist and a version (CRC) for each, written last
  seed.json                 only with --seed: the world's seed and the game's version
  state.json                what was drawn from which file (not for upload)
dim is one of over, nether, end.

Security notes
  * The save is written by the game and its mods, so every byte of it is untrusted. Region
    offsets, lengths and NBT sizes are bounds-checked; a chunk that doesn't parse is skipped;
    decompression is capped per chunk; nesting depth is capped. Nothing from the save is ever
    executed or used as a path. What is copied into the output is numbers: tile pixels come
    from this file's own colour table (block names are only looked up in it), and markers are
    whole numbers inside the world's limits. There are two exceptions. A player's name on their
    bed: taken from the server's usercache.json only if it is a valid Minecraft name
    (1 to 16 of A-Z, a-z, 0-9, _), for a player file named by a proper UUID. And the list of
    names in a "which block" tile: the name of a block of the game's own (namespace minecraft),
    kept only if it is 1 to 48 of a-z, 0-9 and _ (block_tag), and never a bed's or a respawn
    anchor's (a bed is named as the wool it is coloured like on the colour map). It is a key the page looks up in
    its own table of textures, never shown, and the page's server checks every one again
    (functions/maps.py, is_block_tile). A block of any other namespace has no name there.
  * Only the tags named in the specs below are read. A player file gives its respawn point and
    nothing else (PLAYER_SPEC): no inventory, no position. level.dat gives the spawn point and
    nothing else (LEVEL_SPEC).
  * The seed is read in one place (read_seed), and only when the run is given --seed, which
    mc-agent passes only while the settings say the owner allows spoilers for this world.
    Without it no spec names the seed, so it is stepped over like every other tag, and
    seed.json is removed. What is written is a whole number of 64 bits and a version string of
    a fixed shape; a missing, mistyped or oversized file is "no seed", never an error.
  * No Mojang assets: the colours are this project's own table; no texture is read.
"""

import gzip
import io
import json
import os
import re
import signal
import stat
import struct
import sys
import time
import zlib

import numpy as np

MAX_LEVEL = 3                   # zoomed-out levels above level 0 (level 3: 8 blocks a pixel)
TILE = 512
MAX_REGION_BYTES = 256_000_000  # a region file larger than this is skipped
MAX_CHUNK_BYTES = 16_000_000    # one chunk, decompressed
MAX_TILES = 4000                # per dimension, level 0
MAX_MARKERS = 500               # per kind and dimension
WORLD_LIMIT = 30_000_000
DIMS = ("over", "nether", "end")
# One spelling for each region (no -0, no leading zeros), and none beyond the world's border.
REGION_RE = re.compile(r"^r\.(0|-?[1-9][0-9]{0,4})\.(0|-?[1-9][0-9]{0,4})\.mca\Z")
MAX_REGION = 58594              # 30,000,000 blocks / 512
REGION_SECONDS = 30             # a region file that takes longer than this is given up (a real one: under a second)
NAME_RE = re.compile(r"^[a-z0-9][a-z0-9-]{1,31}\Z")


# ---- NBT (big-endian, as Java writes it) ------------------------------------------
# A spec says what to keep: True = the whole value; a dict = a compound, these keys only;
# a one-item list = a list of compounds, each read with that spec. Everything else is
# stepped over without being built.

_FIXED = {1: 1, 2: 2, 3: 4, 4: 8, 5: 4, 6: 8}
_UNPACK = {1: struct.Struct(">b"), 2: struct.Struct(">h"), 3: struct.Struct(">i"), 4: struct.Struct(">q"),
           5: struct.Struct(">f"), 6: struct.Struct(">d")}
_INT = struct.Struct(">i")
_USHORT = struct.Struct(">H")
MAX_DEPTH = 48
MAX_LIST = 4096                 # items of a list that is kept (sections, a palette, a section's POI records)
MAX_NODES = 400_000             # tags stepped through in one chunk, kept or not (a real chunk: a few thousand)
_nodes = [0]                    # what is left of that for the chunk being read
_until = [None]                 # the clock: when the work in hand must stop (time.monotonic())


class OutOfTime(Exception):
    """The time for this region, or for the whole run, is up. (Not an NBT error: it is not swallowed
    as a bad chunk, it ends the region.)"""


def check_time():
    if _until[0] is not None and time.monotonic() > _until[0]:
        raise OutOfTime()


def _spend(n):
    _nodes[0] -= n
    if _nodes[0] < 0:
        raise NbtError("too many tags")


class NbtError(ValueError):
    pass


NBT_ERRORS = (NbtError, IndexError, struct.error, UnicodeDecodeError, ValueError, RecursionError, zlib.error,
              OverflowError, MemoryError, EOFError, TypeError, KeyError)


def _count(buf, pos):
    n = _INT.unpack_from(buf, pos)[0]
    if n < 0 or n > len(buf):
        raise NbtError("bad length")
    return n


def _skip(buf, pos, tag, depth):
    size = _FIXED.get(tag)
    if size:
        return pos + size
    if tag == 7:
        return pos + 4 + _count(buf, pos)
    if tag == 8:
        return pos + 2 + _USHORT.unpack_from(buf, pos)[0]
    if tag == 11:
        return pos + 4 + 4 * _count(buf, pos)
    if tag == 12:
        return pos + 4 + 8 * _count(buf, pos)
    if depth > MAX_DEPTH:
        raise NbtError("too deep")
    if tag == 9:
        et = buf[pos]
        n = _INT.unpack_from(buf, pos + 1)[0]
        pos += 5
        if n <= 0:
            return pos
        if n > len(buf):
            raise NbtError("bad list")
        size = _FIXED.get(et)
        if size:
            return pos + n * size
        if et == 0:
            raise NbtError("list of nothing")
        _spend(n)
        for _ in range(n):
            pos = _skip(buf, pos, et, depth + 1)
        return pos
    if tag == 10:
        while True:
            t = buf[pos]
            if t == 0:
                return pos + 1
            _spend(1)
            pos += 3 + _USHORT.unpack_from(buf, pos + 1)[0]
            pos = _skip(buf, pos, t, depth + 1)
    raise NbtError("unknown tag")


def _read(buf, pos, tag, spec, depth):
    """(value, new position). Arrays come back as numpy views (long and int arrays) or bytes."""
    if depth > MAX_DEPTH:
        raise NbtError("too deep")
    u = _UNPACK.get(tag)
    if u:
        return u.unpack_from(buf, pos)[0], pos + u.size
    if tag == 8:
        n = _USHORT.unpack_from(buf, pos)[0]
        end = pos + 2 + n
        if end > len(buf):
            raise NbtError("short string")
        return buf[pos + 2:end].decode("utf-8", "replace"), end
    if tag == 7:
        n = _count(buf, pos)
        return bytes(buf[pos + 4:pos + 4 + n]), pos + 4 + n
    if tag == 11:
        n = _count(buf, pos)
        return np.frombuffer(buf, ">i4", n, pos + 4), pos + 4 + 4 * n
    if tag == 12:
        n = _count(buf, pos)
        return np.frombuffer(buf, ">i8", n, pos + 4), pos + 4 + 8 * n
    if tag == 9:
        et = buf[pos]
        n = _INT.unpack_from(buf, pos + 1)[0]
        pos += 5
        if n > MAX_LIST:               # before anything is built
            raise NbtError("list too long")
        _spend(max(n, 0))
        inner = spec[0] if isinstance(spec, list) else True
        out = []
        for _ in range(max(n, 0)):
            if et == 0:
                raise NbtError("list of nothing")
            v, pos = _read(buf, pos, et, inner, depth + 1)
            out.append(v)
        return out, pos
    if tag == 10:
        out = {}
        keys = spec if isinstance(spec, dict) else None
        while True:
            t = buf[pos]
            if t == 0:
                return out, pos + 1
            _spend(1)
            n = _USHORT.unpack_from(buf, pos + 1)[0]
            name = buf[pos + 3:pos + 3 + n]
            pos += 3 + n
            if keys is None:
                out[name.decode("utf-8", "replace")], pos = _read(buf, pos, t, True, depth + 1)
                continue
            key = name.decode("utf-8", "replace") if len(name) <= 64 else None
            want = keys.get(key) if key is not None else None
            if want is None and key is not None:
                want = keys.get("*")         # a spec for "any name" (the sections of a POI chunk are named by number)
            if want is None or (want == "long" and t != 4):
                pos = _skip(buf, pos, t, depth + 1)
            else:
                out[key], pos = _read(buf, pos, t, want, depth + 1)
    raise NbtError("unknown tag")


def nbt_load(buf, spec):
    """The root compound of an NBT document, read with `spec`."""
    if len(buf) < 3 or buf[0] != 10:
        raise NbtError("not a compound")
    pos = 3 + _USHORT.unpack_from(buf, 1)[0]
    _nodes[0] = MAX_NODES
    value, _ = _read(buf, pos, 10, spec, 0)
    return value


# Up to 1.21 "Status" and palette entries {Name}; 26.x "status" and entries name, {"": name} or {id}.
CHUNK_SPEC = {"Status": True, "status": True, "xPos": True, "zPos": True, "yPos": True, "InhabitedTime": True,
              "Heightmaps": {"WORLD_SURFACE": True, "OCEAN_FLOOR": True},
              "sections": [{"Y": True, "block_states": {"palette": [{"Name": True, "id": True, "": True}], "data": True}}]}
INHABITED_SPEC = {"Status": True, "status": True, "xPos": True, "zPos": True, "InhabitedTime": True}


def finished(chunk):
    status = chunk.get("status", chunk.get("Status"))
    return isinstance(status, str) and status in ("minecraft:full", "full")


def block_name(entry):
    if isinstance(entry, str):
        return entry
    if isinstance(entry, dict):
        for key in ("Name", "id", ""):
            if isinstance(entry.get(key), str):
                return entry[key]
    return ""
# Only each record's place and kind: the rest of a POI chunk is skipped, not built in memory.
POI_SPEC = {"Sections": {"*": {"Records": [{"pos": True, "type": True}]}}}
# level.dat: the spawn point, and nothing else. The seed is not named here, so it is stepped over.
# (26.x: spawn: {pos: [x, y, z], dimension})
LEVEL_SPEC = {"Data": {"SpawnX": True, "SpawnY": True, "SpawnZ": True, "spawn": {"pos": True, "dimension": True}}}
# The seed, read only by read_seed (a run with --seed). "long": kept only if the tag is a long.
# 26.x keeps it in <world>/data/minecraft/world_gen_settings.dat as data.seed (seen in a world
# made by 26.4.1); 1.16 to 1.21 in level.dat as Data.WorldGenSettings.seed. The game's version
# is level.dat's Data.Version.Name in both.
SEED_SPEC = {"data": {"seed": "long"}}
LEVEL_SEED_SPEC = {"Data": {"WorldGenSettings": {"seed": "long"}}}
LEVEL_VERSION_SPEC = {"Data": {"Version": {"Name": True}}}
SEED_FILE = ("data", "minecraft", "world_gen_settings.dat")
MAX_SEED_FILE_BYTES = 4_000_000     # compressed; a real one is a few hundred bytes
MAX_LEVEL_BYTES = 64_000_000
VERSION_RE = re.compile(r"^[0-9A-Za-z][0-9A-Za-z._ -]{0,31}\Z")


# A player file: where they respawn, and nothing else. Up to 1.21.4: SpawnX/Y/Z and
# SpawnDimension (absent: the Overworld); later and in 26.x: respawn: {pos: [x, y, z], dimension}
# (seen in a world made by 26.4.1). The file is in <world>/players/data (26.x) or <world>/playerdata.
PLAYER_SPEC = {"SpawnX": True, "SpawnY": True, "SpawnZ": True, "SpawnDimension": True,
               "respawn": {"pos": True, "dimension": True}}
PLAYER_DIRS = (("players", "data"), ("playerdata",))
PLAYER_FILE_RE = re.compile(r"^([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})\.dat\Z")
PLAYER_NAME_RE = re.compile(r"^[A-Za-z0-9_]{1,16}\Z")
MAX_PLAYERS = 2000              # player files read (a busy server has a few hundred)
MAX_PLAYER_BYTES = 4_000_000    # one player file, compressed; a real one is a few kilobytes
MAX_USERCACHE_BYTES = 4_000_000


# ---- region files -------------------------------------------------------------------

def _inflate(data, kind):
    if kind == 2 or kind == 1:
        d = zlib.decompressobj(15 if kind == 2 else 31)
        out = d.decompress(data, MAX_CHUNK_BYTES)
        if d.unconsumed_tail:
            raise NbtError("chunk too large")
        if not d.eof:
            raise NbtError("chunk cut short")   # the stream does not end: its checksum was never reached
        return out
    if kind == 3:
        if len(data) > MAX_CHUNK_BYTES:
            raise NbtError("chunk too large")
        return bytes(data)
    raise NbtError("unsupported compression")   # 4 (LZ4, 1.20.5+) and external .mcc chunks


LIVE_FRESH_SECONDS = 2      # a live pass: a region file written this lately is read again next pass (see render)


def read_file(path, limit=MAX_REGION_BYTES):
    """A regular file's bytes, or None (missing, a symlink, not a file, too large)."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | getattr(os, "O_NONBLOCK", 0))
    except OSError:
        return None
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_size > limit:
            return None
        with os.fdopen(os.dup(fd), "rb") as f:
            return f.read(limit + 1)[:limit]
    except OSError:
        return None
    finally:
        os.close(fd)


def region_chunks(buf, stats=None, failed=None):
    """Yield (x, z, nbt bytes) for every chunk stored in a region file (x, z are 0..31).

    failed: a list that is given the place (x + 32 * z) of every chunk the header names and this
    does not hand over, whatever the reason. A live pass goes by it: a file read while the game
    rewrites it can show a place whose sectors have just been given to another chunk, and what
    is found there is then a length or a kind that makes no sense as often as a bad stream.

    A sector belongs to one chunk: an entry that points into sectors another entry already has is
    left out (a file made to hold one huge chunk a thousand times over). The clock (check_time)
    is looked at before each chunk."""
    if len(buf) < 8192:
        return
    locs = np.frombuffer(buf, ">u4", 1024, 0)
    taken = bytearray(len(buf) // 4096 + 1)
    for i in np.nonzero(locs)[0].tolist():
        check_time()
        loc = int(locs[i])
        first, sectors = loc >> 8, loc & 255
        off = first * 4096
        if off < 8192 or off + 5 > len(buf) or not sectors:
            if failed is not None:
                failed.append(i)
            continue
        if any(taken[first:first + sectors]):
            if stats is not None:
                stats["bad"] = stats.get("bad", 0) + 1
            if failed is not None:
                failed.append(i)
            continue
        taken[first:first + sectors] = b"\x01" * len(taken[first:first + sectors])
        length = struct.unpack_from(">I", buf, off)[0]
        kind = buf[off + 4]
        if length < 2 or length - 1 > sectors * 4096 or off + 4 + length > len(buf):
            if failed is not None:
                failed.append(i)
            continue
        if kind not in (1, 2, 3):          # 4: LZ4 (a server option since 1.20.5); 128+: kept in a file of its own
            if stats is not None:
                stats["unread"] = stats.get("unread", 0) + 1
            if failed is not None:
                failed.append(i)
            continue
        try:
            raw = _inflate(buf[off + 5:off + 4 + length], kind)
        except NBT_ERRORS:
            if stats is not None:
                stats["bad"] = stats.get("bad", 0) + 1
            if failed is not None:
                failed.append(i)
            continue
        yield i & 31, i >> 5, raw


# ---- colours ------------------------------------------------------------------------
# Our own table: one flat colour for a block seen from above. Not taken from any texture.
# A block that isn't listed gets a colour from the first keyword its name contains; a block
# with no keyword (most modded blocks) gets a muted colour worked out from its name, so it is
# at least the same everywhere.

AIR, LAND, WATER, LAVA = 0, 1, 2, 3
_C = {
    "grass_block": (111, 165, 68), "dirt": (134, 96, 67), "coarse_dirt": (119, 85, 59), "rooted_dirt": (144, 103, 76),
    "podzol": (91, 63, 24), "mycelium": (111, 99, 107), "dirt_path": (148, 122, 65), "farmland": (110, 74, 44),
    "mud": (60, 57, 60), "clay": (160, 166, 179), "gravel": (131, 127, 126), "sand": (219, 207, 163),
    "red_sand": (190, 102, 33), "sandstone": (216, 203, 155), "red_sandstone": (186, 99, 29),
    "stone": (125, 125, 125), "cobblestone": (127, 127, 127), "mossy_cobblestone": (110, 118, 94),
    "granite": (149, 103, 85), "diorite": (188, 188, 188), "andesite": (136, 136, 136), "deepslate": (80, 80, 82),
    "tuff": (108, 109, 102), "calcite": (223, 224, 220), "dripstone_block": (134, 107, 92), "bedrock": (85, 85, 85),
    "obsidian": (20, 18, 29), "crying_obsidian": (32, 10, 60), "basalt": (80, 81, 86), "smooth_basalt": (72, 72, 78),
    "blackstone": (42, 35, 40), "netherrack": (110, 42, 42), "nether_bricks": (44, 21, 26), "soul_sand": (81, 62, 50),
    "soul_soil": (75, 57, 46), "magma_block": (142, 63, 31), "glowstone": (171, 131, 84), "nether_wart_block": (114, 2, 2),
    "warped_wart_block": (22, 119, 121), "crimson_nylium": (130, 31, 31), "warped_nylium": (43, 114, 101),
    "shroomlight": (240, 146, 70), "end_stone": (219, 222, 158), "end_stone_bricks": (218, 224, 162),
    "purpur_block": (169, 125, 169), "snow": (249, 254, 254), "snow_block": (249, 254, 254), "powder_snow": (248, 253, 253),
    "ice": (145, 183, 253), "packed_ice": (141, 180, 250), "blue_ice": (116, 167, 253), "moss_block": (89, 109, 45),
    "moss_carpet": (89, 109, 45), "sculk": (12, 29, 36), "amethyst_block": (133, 97, 191), "pumpkin": (198, 118, 24),
    "melon": (111, 145, 30), "hay_block": (166, 139, 12), "cactus": (85, 127, 43), "sugar_cane": (148, 192, 101),
    "bamboo": (93, 144, 19), "kelp": (86, 130, 42), "seagrass": (50, 126, 8), "lily_pad": (32, 128, 48),
    "torch": (255, 216, 102), "lantern": (106, 91, 83), "campfire": (190, 110, 40), "fire": (212, 140, 53),
    "cobweb": (228, 233, 234), "bookshelf": (117, 94, 59), "crafting_table": (119, 73, 42), "furnace": (110, 110, 110),
    "chest": (162, 114, 38), "barrel": (134, 100, 58), "rail": (125, 111, 88), "iron_block": (220, 220, 220),
    "gold_block": (246, 208, 61), "diamond_block": (98, 237, 228), "emerald_block": (42, 203, 87),
    "redstone_block": (175, 24, 5), "lapis_block": (30, 67, 140), "coal_block": (16, 15, 15), "copper_block": (192, 107, 79),
    "glass": (175, 213, 219), "bricks": (150, 97, 83), "terracotta": (152, 94, 67), "nether_portal": (117, 59, 201),
    "end_portal": (16, 12, 28), "end_portal_frame": (91, 120, 97), "spawner": (36, 46, 62), "tnt": (182, 62, 46),
    "sponge": (195, 192, 74), "slime_block": (111, 192, 91), "honey_block": (251, 185, 52), "bone_block": (209, 206, 179),
    "mushroom_stem": (203, 196, 185), "brown_mushroom_block": (149, 111, 81), "red_mushroom_block": (200, 46, 45),
    "wheat": (166, 151, 73), "carrots": (81, 124, 37), "potatoes": (84, 135, 47), "beetroots": (93, 91, 30),
    "chorus_plant": (93, 57, 93), "chorus_flower": (151, 120, 151), "dragon_egg": (12, 9, 15),
}
_DYES = {"white": (233, 236, 236), "orange": (240, 118, 19), "magenta": (189, 68, 179), "light_blue": (58, 175, 217),
         "yellow": (248, 197, 39), "lime": (112, 185, 25), "pink": (237, 141, 172), "gray": (62, 68, 71),
         "light_gray": (142, 142, 134), "cyan": (21, 137, 145), "purple": (121, 42, 172), "blue": (53, 57, 157),
         "brown": (114, 71, 40), "green": (84, 109, 27), "red": (160, 39, 34), "black": (20, 21, 25)}
_WOODS = {"oak": (162, 130, 78), "spruce": (114, 84, 48), "birch": (192, 175, 121), "jungle": (160, 115, 80),
          "acacia": (168, 90, 50), "dark_oak": (66, 43, 20), "mangrove": (117, 54, 48), "cherry": (226, 178, 172),
          "bamboo": (193, 173, 80), "crimson": (101, 48, 70), "warped": (43, 104, 99)}
_LEAVES = {"oak": (58, 110, 38), "spruce": (51, 84, 51), "birch": (88, 118, 58), "jungle": (48, 122, 26),
           "acacia": (86, 120, 36), "dark_oak": (44, 92, 28), "mangrove": (64, 118, 40), "cherry": (229, 173, 194),
           "azalea": (90, 114, 44), "flowering_azalea": (110, 112, 78)}
# (keyword, colour): the first keyword found in the name decides.
_KEYWORDS = (
    ("leaves", (58, 110, 38)), ("sapling", (72, 120, 44)), ("log", (102, 81, 50)), ("wood", (102, 81, 50)),
    ("planks", (162, 130, 78)), ("deepslate", (80, 80, 82)), ("blackstone", (42, 35, 40)), ("sandstone", (216, 203, 155)),
    ("prismarine", (99, 156, 151)), ("quartz", (235, 229, 222)), ("copper", (160, 120, 96)), ("nether_brick", (44, 21, 26)),
    ("brick", (146, 99, 86)), ("basalt", (80, 81, 86)), ("stone", (125, 125, 125)), ("ore", (125, 125, 125)),
    ("grass", (98, 150, 60)), ("fern", (88, 138, 58)), ("vine", (60, 110, 36)), ("roots", (80, 110, 70)),
    ("coral", (180, 90, 140)), ("mushroom", (150, 110, 90)), ("fungus", (150, 60, 50)), ("flower", (112, 160, 70)),
    ("tulip", (112, 160, 70)), ("bush", (72, 118, 44)), ("moss", (89, 109, 45)), ("snow", (249, 254, 254)),
    ("ice", (145, 183, 253)), ("sand", (219, 207, 163)), ("dirt", (134, 96, 67)), ("mud", (60, 57, 60)),
    ("glass", (175, 213, 219)), ("sculk", (12, 29, 36)), ("amethyst", (133, 97, 191)), ("iron", (200, 200, 200)),
    ("gold", (246, 208, 61)), ("lantern", (150, 130, 90)), ("torch", (255, 216, 102)), ("rail", (125, 111, 88)),
    ("bed", (160, 39, 34)), ("door", (140, 110, 66)), ("fence", (140, 110, 66)), ("sign", (150, 122, 74)),
    ("chest", (162, 114, 38)), ("slab", (150, 150, 150)), ("stairs", (150, 150, 150)), ("wall", (130, 130, 130)),
)
_PLANTS = ("dandelion", "poppy", "blue_orchid", "allium", "azure_bluet", "oxeye_daisy", "cornflower", "lily_of_the_valley",
           "sunflower", "lilac", "rose_bush", "peony", "sweet_berry_bush", "dead_bush", "tall_grass", "large_fern")
_AIR = ("air", "cave_air", "void_air", "barrier", "light", "structure_void")


def block_colour(name):
    """(kind, (r, g, b)) for a block name such as "minecraft:oak_leaves" or "somemod:thing"."""
    ns, _, n = name.rpartition(":")
    if len(n) > 64 or not re.fullmatch(r"[a-z0-9_./-]*", n):
        n = ""
    if ns in ("", "minecraft"):
        if n in _AIR:
            return AIR, (0, 0, 0)
        if n in ("water", "bubble_column"):
            return WATER, (58, 94, 190)
        if n == "lava":
            return LAVA, (217, 112, 42)
    if n in _C:
        return LAND, _C[n]
    if n in _PLANTS:
        return LAND, (102, 152, 62)
    for dye, col in sorted(_DYES.items(), key=lambda kv: -len(kv[0])):
        if n.startswith(dye + "_") and n[len(dye) + 1:] in (
                "wool", "carpet", "concrete", "concrete_powder", "terracotta", "glazed_terracotta", "stained_glass",
                "stained_glass_pane", "bed", "banner", "shulker_box", "candle"):
            return LAND, col
    for wood, col in sorted(_LEAVES.items(), key=lambda kv: -len(kv[0])):
        if n == wood + "_leaves":
            return LAND, col
    for wood, col in sorted(_WOODS.items(), key=lambda kv: -len(kv[0])):
        if n.startswith(wood + "_") or n.startswith("stripped_" + wood + "_"):
            rest = n.split(wood + "_", 1)[1]
            if rest in ("log", "wood", "stem", "hyphae", "block"):
                return LAND, tuple(int(c * 0.66) for c in col)
            if rest != "leaves" and rest != "sapling":
                return LAND, col
    for word, col in _KEYWORDS:
        if word in n:
            return LAND, col
    h = zlib.crc32(name.encode("utf-8", "replace"))
    return LAND, (96 + (h & 63), 96 + ((h >> 8) & 63), 96 + ((h >> 16) & 63))


# ---- which block: names, and what the map looks under -----------------------------------
# For the page's textures (the "which block" tiles). A name leaves this file only as block_tag
# gives it. `looks_under`: glass and the like, and small things that sit on the block below
# them (a flower, a torch, a fence): the page draws the block underneath first.
#
# A which-block tile goes to everyone who may see the map, so it must say no more than the
# colour map does. Where people sleep is for the owner and moderators only (the Beds layers), and
# on the colour map a bed is the colour of wool of its dye, not to be told from it. So here a
# bed IS that wool: the same name, and (block_image) the same place in the list. A respawn
# anchor has no name. Neither is ever the block "under" something (block_private): the colour
# map shows nothing under glass or water, so a bed under a skylight is not in the tile at all,
# and nor is a gap where it is: the block the bed stands on is written there (chunk_under).

_TAG_RE = re.compile(r"[a-z0-9_]{1,48}\Z")
_UNDER = frozenset(_PLANTS + (
    "grass", "short_grass", "fern", "bamboo", "sugar_cane", "cobweb", "ladder", "vine", "lever", "tripwire",
    "redstone_wire", "repeater", "comparator", "nether_wart", "wheat", "carrots", "potatoes", "beetroots", "melon_stem",
    "pumpkin_stem", "attached_melon_stem", "attached_pumpkin_stem", "brown_mushroom", "red_mushroom", "lily_pad", "bell",
    "flower_pot", "sea_pickle", "turtle_egg", "frogspawn", "glow_lichen", "sculk_vein", "pink_petals", "wildflowers",
    "leaf_litter", "torchflower", "pitcher_plant", "spore_blossom", "hanging_roots", "crimson_roots", "warped_roots",
    "nether_sprouts", "twisting_vines", "weeping_vines", "cave_vines", "big_dripleaf", "small_dripleaf",
    "pointed_dripstone", "brewing_stand", "iron_bars", "kelp", "kelp_plant", "seagrass", "tall_seagrass", "bush",
    "firefly_bush", "cactus_flower", "short_dry_grass", "tall_dry_grass", "mangrove_propagule", "wither_rose", "fire",
    "soul_fire", "scaffolding", "glass", "tinted_glass", "tripwire_hook", "conduit", "end_rod", "cocoa",
    "pale_hanging_moss", "resin_clump"))
_UNDER_ENDS = ("torch", "lantern", "_sapling", "_tulip", "_fence", "_fence_gate", "_wall", "_sign", "_banner", "_button",
               "_pressure_plate", "rail", "_door", "candle", "_head", "_skull", "_fungus", "_bud", "_cluster", "_coral",
               "_coral_fan", "chain", "_bars", "_glass", "_pane", "_vines_plant", "_eyeblossom", "_crop", "lightning_rod")


def block_tag(name):
    """The name a "which block" tile may carry for a block: its own, without "minecraft:", if it
    is one of the game's and made of a-z, 0-9 and _ only; "" for anything else. A bed (of any
    namespace) is named as the wool it is coloured like; a respawn anchor has no name."""
    if block_private(name):
        # the wool of the very colour it has on the colour map, if there is one (a bed: always)
        col = block_colour(name)[1]
        return next((dye + "_wool" for dye, c in sorted(_DYES.items()) if tuple(c) == tuple(col)), "")
    ns, _, n = name.rpartition(":")
    return n if ns in ("", "minecraft") and _TAG_RE.match(n) else ""


def block_private(name):
    """Is this a block whose place only the owner and moderators are shown (a bed, a respawn
    anchor, of any namespace)? It gets no name of its own and is never the block under another."""
    n = name.rpartition(":")[2]
    return n == "bed" or n.endswith("_bed") or n == "respawn_anchor"


def looks_under(tag):
    """Does the map look under this block (by block_tag) for the one it sits on or shows?"""
    return bool(tag) and tag not in ("sea_lantern", "jack_o_lantern") and (
        tag in _UNDER or tag.startswith("potted_") or tag.endswith(_UNDER_ENDS))


class Palette:
    """Block name -> a small number, with that number's colour and kind (grows as names turn up).
    tag, under and private: block_tag, looks_under and block_private of each."""

    def __init__(self):
        self.ids, self.rgb, self.kind, self.tag, self.under, self.private = {}, [], [], [], [], []
        self._arrays = (0, None, None, None)
        self.id("minecraft:air")

    def arrays(self):
        """(kind, under) as arrays, one entry a number handed out so far."""
        if self._arrays[0] != len(self.kind):
            self._arrays = (len(self.kind), np.asarray(self.kind, np.uint8), np.asarray(self.under, bool),
                            np.asarray(self.under, bool) | np.asarray(self.private, bool))
        return self._arrays[1], self._arrays[2]

    def through(self):
        """Which blocks chunk_under goes on down through: what the map looks under, and a bed or
        a respawn anchor, which leaves no trace (the block below it is written, as if it were air)."""
        self.arrays()
        return self._arrays[3]

    def id(self, name):
        i = self.ids.get(name)
        if i is None:
            if len(self.ids) >= 60000:
                return 0
            kind, rgb = block_colour(name)
            i = self.ids[name] = len(self.rgb)
            self.rgb.append(rgb)
            self.kind.append(kind)
            self.tag.append(block_tag(name) if kind != AIR else "")
            self.private.append(block_private(name))
            self.under.append(kind == LAND and not self.private[-1] and looks_under(self.tag[-1]))
        return i


# ---- chunks -> pixels ----------------------------------------------------------------

def unpack(longs, bits, n):
    """n values of `bits` bits each from a 1.16+ packed long array (values never span two longs)."""
    per = 64 // bits
    need = -(-n // per)
    if len(longs) < need:
        raise NbtError("short array")
    a = longs[:need].astype(np.uint64)
    shifts = np.arange(per, dtype=np.uint64) * np.uint64(bits)
    return ((a[:, None] >> shifts) & np.uint64((1 << bits) - 1)).reshape(-1)[:n]


def height_bits(longs):
    for bits in range(1, 13):
        if -(-256 // (64 // bits)) == len(longs):
            return bits
    raise NbtError("odd heightmap")


def section_ids(sec, pal):
    """The 4096 block ids of one section, as [y][z][x], or None for a section with no blocks."""
    bs = sec.get("block_states")
    if not isinstance(bs, dict):
        return None
    names = bs.get("palette")
    if not isinstance(names, list) or not names or len(names) > 4096:
        return None
    ids = np.fromiter((pal.id(n) if n else 0 for n in map(block_name, names)), np.uint16, len(names))
    data = bs.get("data")
    if len(names) == 1 or not isinstance(data, np.ndarray):
        return np.full((16, 16, 16), ids[0], np.uint16)
    bits = max(4, (len(names) - 1).bit_length())
    idx = unpack(data, bits, 4096)
    np.minimum(idx, len(names) - 1, out=idx)
    return ids[idx.astype(np.intp)].reshape(16, 16, 16)


def _sections(chunk):
    out = {}
    for sec in chunk.get("sections") if isinstance(chunk.get("sections"), list) else ():
        if isinstance(sec, dict) and isinstance(sec.get("Y"), int) and -64 <= sec["Y"] <= 64:
            out[sec["Y"]] = sec
    return out


def _blocks(chunk, pal, sy):
    """The decoded blocks of section `sy` of a chunk (section_ids), or None. Decoded once: kept
    on the chunk, for the surface and for what is under it."""
    cache = chunk.setdefault("\0", {})
    if sy not in cache:
        if "secs" not in cache:
            cache["secs"] = _sections(chunk)
        sec = cache["secs"].get(sy)
        cache[sy] = section_ids(sec, pal) if sec else None
    return cache[sy]


_ZZ, _XX = np.mgrid[0:16, 0:16]


def _blocks_at(chunk, pal, y, m, ypos):
    """The block ids at height index y (16x16, counted from the chunk's floor) of the columns in mask m."""
    out = np.zeros((16, 16), np.uint16)
    for s in np.unique(y[m] >> 4).tolist():
        blocks = _blocks(chunk, pal, s + ypos)
        if blocks is None:
            continue
        mm = m & ((y >> 4) == s)
        out[mm] = blocks[(y[mm] & 15), _ZZ[mm], _XX[mm]]
    return out


UNDER_STEPS = 12                # how far down the block under a see-through or small one is looked for


def chunk_under(chunk, pal, ids, heights, depth):
    """For each column whose top block the map looks under: the id of the first block below it
    that is neither air nor another such block, 0 if there is none within UNDER_STEPS. A bed or
    a respawn anchor on the way is passed like air (block_private): the floor it stands on is
    written, so there is no hole in the floor where it is. Water:
    the sea floor the chunk's own heightmap names. Glass, and small things (looks_under): the
    block they sit on or show. 16x16, 0 for every other column."""
    out = np.zeros((16, 16), np.uint16)
    kind, under = pal.arrays()
    water = kind[ids] == WATER
    look = water | under[ids]
    if not look.any():
        return out
    ypos = _ypos(chunk)
    y = heights - ypos * 16
    y = np.where(water & (depth > 0), y - depth, y - 1)
    for _ in range(UNDER_STEPS):
        m = look & (y >= 0)
        if not m.any():
            break
        got = _blocks_at(chunk, pal, y, m, ypos)
        kind, _ = pal.arrays()                  # a block met for the first time has just been numbered
        k = kind[got]
        stop = m & (k != AIR) & ~pal.through()[got] & ~(water & (k == WATER))
        out[stop] = got[stop]
        look = m & ~stop
        y = y - 1
    return out


def _ypos(chunk):
    return chunk.get("yPos") if isinstance(chunk.get("yPos"), int) and -64 <= chunk["yPos"] <= 64 else -4


def chunk_surface(chunk, pal):
    """(ids, heights, depth) of the top block of each column, from the chunk's own heightmap.

    ids: 16x16 palette ids ([z][x]), 0 where the column is empty. heights: the y of that block.
    depth: for a water column, how many blocks of water are above the sea floor.
    """
    hm = chunk.get("Heightmaps")
    ws = hm.get("WORLD_SURFACE") if isinstance(hm, dict) else None
    if not isinstance(ws, np.ndarray) or ws.dtype != np.dtype(">i8"):
        raise NbtError("no heightmap")
    bits = height_bits(ws)
    ypos = _ypos(chunk)
    h = unpack(ws, bits, 256).astype(np.int32).reshape(16, 16)
    floor = hm.get("OCEAN_FLOOR")
    depth = np.zeros((16, 16), np.int32)
    if isinstance(floor, np.ndarray) and floor.dtype == np.dtype(">i8") and len(floor) == len(ws):
        depth = h - unpack(floor, bits, 256).astype(np.int32).reshape(16, 16)
    top = h - 1                       # index of the top block above the world's floor; -1: nothing there
    ids = _blocks_at(chunk, pal, top, top >= 0, ypos)
    return ids, top + ypos * 16, depth


def chunk_under_roof(chunk, pal, y0=0, y1=128):
    """(ids, heights, depth) for a dimension with a ceiling (the Nether): from under the roof, the
    first open space going down, then the floor below it."""
    vol = np.zeros((y1 - y0, 16, 16), np.uint16)
    for s in range(y0 >> 4, y1 >> 4):
        blocks = _blocks(chunk, pal, s)
        if blocks is not None:
            vol[(s << 4) - y0:(s << 4) - y0 + 16] = blocks
    kind = np.asarray(pal.kind, np.uint8)
    down = vol[::-1]                                   # index 0 is the top
    open_ = kind[down] == AIR
    seen_open = np.maximum.accumulate(open_, axis=0)
    floor = seen_open & ~open_
    idx = np.argmax(floor, axis=0)
    found = np.take_along_axis(floor, idx[None], 0)[0]
    ids = np.where(found, np.take_along_axis(down, idx[None], 0)[0], 0).astype(np.uint16)
    return ids, (y1 - 1 - idx).astype(np.int32), np.zeros((16, 16), np.int32)


def shade(ids, heights, depth, pal):
    """An RGBA image for arrays of block ids, heights and water depths (same shape)."""
    rgb = np.asarray(pal.rgb, np.float32)[ids]
    kind = np.asarray(pal.kind, np.uint8)[ids]
    north = np.empty_like(heights)
    north[1:] = heights[:-1]
    north[0] = heights[0]
    k = np.ones(heights.shape, np.float32)
    known = (kind != AIR)
    known_n = np.empty_like(known)
    known_n[1:] = known[:-1]
    known_n[0] = False
    diff = np.where(known_n, heights - north, 0)
    k[diff > 0] = 1.14
    k[diff < 0] = 0.84
    water = kind == WATER
    k[water] = np.select([depth[water] <= 2, depth[water] <= 5, depth[water] <= 10], [1.0, 0.9, 0.8], 0.7)
    k[kind == LAVA] = 1.0
    out = np.zeros(ids.shape + (4,), np.uint8)
    out[..., :3] = np.clip(rgb * k[..., None], 0, 255).astype(np.uint8)
    out[..., 3] = np.where(known, 255, 0)
    return out


HEIGHT_BASE = 2048          # a height is stored as y + this, in two bytes (functions/maps.py reads it)
HEIGHT_DIMS = ("over", "end")   # under the Nether's roof there is no one "surface"


def height_image(ids, heights, pal):
    """The heights of a tile as an RGBA image of the same size: red and green hold y + HEIGHT_BASE
    (high byte, low byte), alpha is 0 where nothing is drawn. The page reads a pin's y from it."""
    known = np.asarray(pal.kind, np.uint8)[ids] != AIR
    v = np.clip(heights.astype(np.int64) + HEIGHT_BASE, 0, 65535).astype(np.uint16)
    out = np.zeros(ids.shape + (4,), np.uint8)
    out[..., 0] = np.where(known, v >> 8, 0)
    out[..., 1] = np.where(known, v & 255, 0)
    out[..., 3] = np.where(known, 255, 0)
    return out


# "Which block" tiles: one beside each level-0 tile, an image of the same size and kind (so the
# same upload policy covers it) whose four bytes a column are numbers, not a colour:
#   red, green   the top block: a place in this tile's own list (high byte, low byte); 0: nothing drawn
#   blue, alpha's low four bits   the block under it (low byte, high bits), 0: none (chunk_under)
#   alpha's high four bits   80: water, and then 10-70 is how deep (BLOCK_DEPTHS); otherwise
#                            10: higher than the column north of it, 20: lower (the tile's own
#                            shading), 40: the column north is 2 or more higher (a wall's shadow)
# The list is a chunk of the PNG's own (BLOCK_CHUNK, after the pixels): one line for each place,
# "rrggbb" (the block's colour in this file's table) and, for a block of the game's own, a space
# and its name (block_tag). The page paints a texture where its own table has one for the name
# and the colour with a grain where it has none; it reads the file as bytes, never as a picture.
BLOCK_CHUNK = b"mcBk"
BLOCK_FORMAT = 2                # what a which-block tile may say (1 named beds). The index says which (dims.<dim>.bv):
                                # tiles of another format are not listed, here or by the page, and are drawn again
BLOCK_NAMES = 4096              # places in one tile's list, the first being "nothing"
BLOCK_DEPTHS = (2, 3, 5, 7, 10, 15, 23)     # water this deep or deeper is the next of eight bands


def block_image(ids, heights, depth, under, pal):
    """(the image, the list) of a "which block" tile, from arrays of one shape: block ids, heights,
    water depths and the ids under (chunk_under). The list is bytes, ready to be the PNG's chunk."""
    kind, _ = pal.arrays()
    k = kind[ids]
    known = k != AIR
    under = np.where(np.asarray(pal.private, bool)[under], 0, under)     # never a bed under glass: see block_private
    place = np.zeros(len(kind), np.uint16)                   # a block's number -> its place in this tile's list
    lines, at = ["000000"], {}
    for i in np.unique(np.concatenate([ids[known], under[known]])).tolist():
        if kind[i] == AIR:
            continue
        # Blocks with the same line share a place, so the tile cannot tell them apart (a bed and
        # its wool; two mods' blocks of one colour).
        line = "%02x%02x%02x" % tuple(pal.rgb[i]) + (" " + pal.tag[i] if pal.tag[i] else "")
        if line not in at:
            if len(lines) >= BLOCK_NAMES:
                continue
            at[line] = len(lines)
            lines.append(line)
        place[i] = at[line]
    top, below = place[ids], place[under]
    north = np.empty_like(heights)
    north[1:] = heights[:-1]
    north[0] = heights[0]
    known_n = np.empty_like(known)
    known_n[1:] = known[:-1]
    known_n[0] = False
    diff = np.where(known_n, heights - north, 0)
    flags = np.where(diff > 0, 1, np.where(diff < 0, 2, 0)) | np.where(diff <= -2, 4, 0)
    flags = np.where(k == LAVA, 0, flags)
    flags = np.where(k == WATER, 8 | np.searchsorted(np.asarray(BLOCK_DEPTHS), depth, "right"), flags)
    out = np.zeros(ids.shape + (4,), np.uint8)
    out[..., 0] = top >> 8
    out[..., 1] = top & 255
    out[..., 2] = below & 255
    out[..., 3] = (below >> 8) | (flags << 4)
    out[~known] = 0
    return out, "\n".join(lines).encode("ascii")


def draw_region(buf, dim, pal, stats=None, failed=None):
    """The 512x512 RGBA tile of one region file, or None if it holds no finished chunk.
    failed: see region_chunks; a chunk that cannot be drawn is added to it too."""
    got = region_arrays(buf, dim, pal, stats, failed)
    return shade(*got, pal) if got else None


def region_arrays(buf, dim, pal, stats=None, failed=None, under=None):
    """(ids, heights, depth) of one region file, 512x512 each, or None if it holds no finished chunk.
    under: an array of that shape to fill with the ids under the top blocks (chunk_under)."""
    ids = np.zeros((TILE, TILE), np.uint16)
    heights = np.zeros((TILE, TILE), np.int32)
    depth = np.zeros((TILE, TILE), np.int32)
    done = 0
    for cx, cz, raw in region_chunks(buf, stats, failed):
        try:
            chunk = nbt_load(raw, CHUNK_SPEC)
            if not finished(chunk):
                continue
            # The chunk must be the one this place in the file is for. (A file read while the game
            # rewrites it can hand over another chunk's bytes, whole and valid, in this place.)
            xp, zp = chunk.get("xPos"), chunk.get("zPos")
            if (isinstance(xp, int) and xp & 31 != cx) or (isinstance(zp, int) and zp & 31 != cz):
                raise ValueError("a chunk in another chunk's place")
            a, h, d = chunk_under_roof(chunk, pal) if dim == "nether" else chunk_surface(chunk, pal)
            u = chunk_under(chunk, pal, a, h, d) if under is not None else None
        except NBT_ERRORS:
            if stats is not None:
                stats["bad"] = stats.get("bad", 0) + 1
            if failed is not None:
                failed.append(cx + 32 * cz)
            continue
        z, x = cz * 16, cx * 16
        ids[z:z + 16, x:x + 16], heights[z:z + 16, x:x + 16], depth[z:z + 16, x:x + 16] = a, h, d
        if u is not None:
            under[z:z + 16, x:x + 16] = u
        done += 1
    if stats is not None:
        stats["chunks"] = stats.get("chunks", 0) + done
    if not done:
        return None
    return ids, heights, depth


# ---- PNG (our own writer and reader: RGBA, 8 bit, no interlace) ---------------------------

def _png_chunk(kind, data):
    return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))


def png_bytes(img, names=None):
    """A PNG of an (h, w, 4) uint8 array. Filter 2 ("up") on every row: flat terrain packs well.
    names: the list of a "which block" tile (block_image), kept as a chunk of its own after the pixels."""
    h, w, _ = img.shape
    rows = np.zeros((h, 1 + w * 4), np.uint8)
    flat = img.reshape(h, w * 4)
    rows[0, 1:] = flat[0]
    rows[1:, 0] = 2
    rows[1:, 1:] = flat[1:] - flat[:-1]
    return (b"\x89PNG\r\n\x1a\n" + _png_chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 6, 0, 0, 0))
            + _png_chunk(b"IDAT", zlib.compress(rows.tobytes(), 6))
            + (_png_chunk(BLOCK_CHUNK, names) if names is not None else b"") + _png_chunk(b"IEND", b""))


def png_read(data, size=TILE):
    """One of our own tiles back as an array, or None if it isn't one."""
    try:
        if data[:8] != b"\x89PNG\r\n\x1a\n" or data[12:16] != b"IHDR":
            return None
        w, h, depth, ctype, _, _, lace = struct.unpack_from(">IIBBBBB", data, 16)
        if (w, h, depth, ctype, lace) != (size, size, 8, 6, 0):
            return None
        pos, idat = 33, b""
        while pos + 8 <= len(data):
            n, kind = struct.unpack_from(">I4s", data, pos)
            if kind == b"IDAT":
                idat += data[pos + 8:pos + 8 + n]
            pos += 12 + n
        d = zlib.decompressobj()
        raw = d.decompress(idat, h * (1 + w * 4))
        rows = np.frombuffer(raw, np.uint8).reshape(h, 1 + w * 4)
        if rows[0, 0] != 0 or (rows[1:, 0] != 2).any():
            return None
        return np.cumsum(rows[:, 1:], axis=0, dtype=np.uint8).reshape(h, w, 4)
    except (ValueError, struct.error, zlib.error):
        return None


def halve(img):
    """Half-size image: each pixel is the mean of the drawn pixels among the four it covers."""
    h, w, _ = img.shape
    q = img.reshape(h // 2, 2, w // 2, 2, 4).astype(np.uint32)
    a = (q[..., 3] > 0)
    n = a.sum(axis=(1, 3))
    rgb = (q[..., :3] * a[..., None]).sum(axis=(1, 3)) // np.maximum(n, 1)[..., None]
    out = np.zeros((h // 2, w // 2, 4), np.uint8)
    out[..., :3] = rgb
    out[..., 3] = np.where(n > 0, 255, 0)
    return out


# ---- markers ---------------------------------------------------------------------------

def _coord(v, lim=WORLD_LIMIT):
    return isinstance(v, int) and not isinstance(v, bool) and -lim <= v <= lim


def read_spawn(world_dir):
    raw = read_file(os.path.join(world_dir, "level.dat"), MAX_LEVEL_BYTES)
    if not raw:
        return None
    try:
        data = gzip.GzipFile(fileobj=io.BytesIO(raw)).read(MAX_CHUNK_BYTES)
        d = nbt_load(data, LEVEL_SPEC).get("Data")
        d = d if isinstance(d, dict) else {}      # "Data" that isn't a compound: no spawn, not a crash
        x, y, z = d.get("SpawnX"), d.get("SpawnY"), d.get("SpawnZ")
        sp = d.get("spawn")
        pos = sp.get("pos") if isinstance(sp, dict) else None
        if (isinstance(pos, np.ndarray) and pos.dtype == np.dtype(">i4") and len(pos) == 3
                and sp.get("dimension", "minecraft:overworld") == "minecraft:overworld"):
            x, y, z = (int(v) for v in pos)
        if _coord(x) and _coord(y, 4096) and _coord(z):
            return {"x": x, "y": y, "z": z}
    except NBT_ERRORS + (OSError,):
        pass
    return None


def _gunzip(raw):
    """A gzip file's contents, MAX_CHUNK_BYTES at most; more than that is not read as a document."""
    data = gzip.GzipFile(fileobj=io.BytesIO(raw)).read(MAX_CHUNK_BYTES + 1)
    if len(data) > MAX_CHUNK_BYTES:
        raise NbtError("too large")
    return data


def _long(v):
    return v if isinstance(v, int) and not isinstance(v, bool) and -2**63 <= v < 2**63 else None


def read_seed(world_dir):
    """{"seed": whole number, "version": the game's version or ""} of a save, or None: no seed
    to be had (no file, a link, too large, not NBT, no such tag, a tag of another type). Called
    only for a world whose settings allow spoilers (render, `seed`); it never raises."""
    seed = None
    try:
        path, ok = world_dir, True
        for part in SEED_FILE[:-1]:                     # real folders only, no link followed
            path = os.path.join(path, part)
            ok = ok and os.path.isdir(path) and not os.path.islink(path)
        raw = read_file(os.path.join(path, SEED_FILE[-1]), MAX_SEED_FILE_BYTES) if ok else None
        if raw:
            d = nbt_load(_gunzip(raw), SEED_SPEC).get("data")
            seed = _long(d.get("seed")) if isinstance(d, dict) else None
    except NBT_ERRORS + (OSError,):
        seed = None
    version = ""
    try:
        raw = read_file(os.path.join(world_dir, "level.dat"), MAX_LEVEL_BYTES)
        if raw:
            data = _gunzip(raw)
            if seed is None:
                d = nbt_load(data, LEVEL_SEED_SPEC).get("Data")
                w = d.get("WorldGenSettings") if isinstance(d, dict) else None
                seed = _long(w.get("seed")) if isinstance(w, dict) else None
            d = nbt_load(data, LEVEL_VERSION_SPEC).get("Data")
            v = d.get("Version") if isinstance(d, dict) else None
            name = v.get("Name") if isinstance(v, dict) else None
            if isinstance(name, str) and VERSION_RE.fullmatch(name):
                version = name
    except NBT_ERRORS + (OSError,):
        pass
    return None if seed is None else {"seed": seed, "version": version}


def poi_records(buf, stats=None):
    """Yield (type, x, y, z) for each point of interest in one poi region file."""
    for _, _, raw in region_chunks(buf, stats):
        try:
            secs = nbt_load(raw, POI_SPEC).get("Sections")
            for sec in (secs.values() if isinstance(secs, dict) else ()):
                recs = sec.get("Records") if isinstance(sec, dict) else None
                for r in (recs if isinstance(recs, list) else ())[:4096]:
                    pos = r.get("pos") if isinstance(r, dict) else None
                    kind = r.get("type") if isinstance(r, dict) else None
                    if isinstance(pos, np.ndarray) and len(pos) == 3 and isinstance(kind, str):
                        x, y, z = (int(v) for v in pos)
                        if _coord(x) and _coord(y, 4096) and _coord(z):
                            yield kind, x, y, z
        except NBT_ERRORS:
            if stats is not None:
                stats["bad"] = stats.get("bad", 0) + 1
            continue


def merge_portals(blocks):
    """One marker for each portal: portal blocks that touch are one portal. [[x, y, z]], y its lowest block."""
    left, out = set(blocks), []
    while left and len(out) < MAX_MARKERS:
        start = left.pop()
        group, todo = [start], [start]
        while todo:
            x, y, z = todo.pop()
            for n in ((x + 1, y, z), (x - 1, y, z), (x, y + 1, z), (x, y - 1, z), (x, y, z + 1), (x, y, z - 1)):
                if n in left:
                    left.discard(n)
                    group.append(n)
                    todo.append(n)
        xs, ys, zs = zip(*group)
        out.append([int(round(sum(xs) / len(xs))), min(ys), int(round(sum(zs) / len(zs)))])
    return sorted(out)


def read_respawns(world_dir, deadline=None):
    """[(x, y, z, uuid)]: where each player respawns in the Overworld, from their player file.
    Files are untrusted like the rest of the save: a proper UUID name, a regular file (no link),
    a size limit, only PLAYER_SPEC read; one that doesn't parse is left out."""
    out, seen = [], set()
    for sub in PLAYER_DIRS:
        folder, ok = world_dir, True
        for part in sub:
            folder = os.path.join(folder, part)
            ok = ok and os.path.isdir(folder) and not os.path.islink(folder)
        if not ok:
            continue
        try:
            names = sorted(os.listdir(folder))
        except OSError:
            continue
        for n in names:
            m = PLAYER_FILE_RE.fullmatch(n)
            if not m or m.group(1) in seen or len(seen) >= MAX_PLAYERS:
                continue
            if deadline and time.monotonic() > deadline:
                return out
            seen.add(m.group(1))
            raw = read_file(os.path.join(folder, n), MAX_PLAYER_BYTES)
            if not raw:
                continue
            try:
                d = nbt_load(gzip.GzipFile(fileobj=io.BytesIO(raw)).read(MAX_CHUNK_BYTES), PLAYER_SPEC)
            except NBT_ERRORS + (OSError,):
                continue
            r = d.get("respawn")
            if isinstance(r, dict):
                pos, dim = r.get("pos"), r.get("dimension", "minecraft:overworld")
                if not (isinstance(pos, np.ndarray) and pos.dtype == np.dtype(">i4") and len(pos) == 3):
                    continue
                x, y, z = (int(v) for v in pos)
            else:
                x, y, z, dim = d.get("SpawnX"), d.get("SpawnY"), d.get("SpawnZ"), d.get("SpawnDimension", "minecraft:overworld")
            if dim == "minecraft:overworld" and _coord(x) and _coord(y, 4096) and _coord(z):
                out.append((x, y, z, m.group(1)))
    return out


def read_names(data):
    """{uuid: name} from the server's usercache.json (beside the world, mounted read-only). Only
    entries with a proper UUID and a valid Minecraft name; anything else is left out."""
    raw = read_file(os.path.join(data, "usercache.json"), MAX_USERCACHE_BYTES)
    try:
        rows = json.loads(raw) if raw else []
    except (ValueError, UnicodeDecodeError, RecursionError):
        return {}
    out = {}
    for row in (rows if isinstance(rows, list) else [])[:10_000]:
        if not isinstance(row, dict):
            continue
        u, name = row.get("uuid"), row.get("name")
        if (isinstance(u, str) and PLAYER_FILE_RE.fullmatch(u.lower() + ".dat") and isinstance(name, str)
                and PLAYER_NAME_RE.fullmatch(name)):
            out[u.lower()] = name
    return out


def split_beds(homes, respawns, names):
    """(beds, allbeds) from the beds in the poi files and where players respawn. beds: [[x, y, z,
    name or None]], a bed some player respawns at (the game records the head of the bed; the foot,
    next to it, is accepted too). allbeds: [[x, y, z]], every other bed (villages, other
    structures, spares). A respawn point with no bed there (the bed is gone, or /spawnpoint) is
    not a bed and is not shown."""
    homes, mine = set(homes), {}
    for x, y, z, u in respawns:
        for at in ((x, y, z), (x + 1, y, z), (x - 1, y, z), (x, y, z + 1), (x, y, z - 1)):
            if at in homes:
                mine.setdefault(at, []).append(names.get(u))
                break
    beds = sorted(([*at, n] for at, who in mine.items() for n in who), key=lambda b: (b[:3], b[3] is None, b[3] or ""))
    return beds[:MAX_MARKERS], sorted([list(at) for at in homes if at not in mine])[:MAX_MARKERS]


def read_markers(poi_dir, deadline=None, log=None, stats=None):
    """{"portals": [[x, y, z]], "homes": [(x, y, z)]} from a dimension's poi folder (homes: every
    bed; split_beds sorts them). A file that takes too long is left out; at the deadline the rest are."""
    portals, beds = set(), set()
    was = _until[0]
    try:
        for path, rx, rz in list_regions(poi_dir):
            now = time.monotonic()
            if deadline and now > deadline:
                break
            _until[0] = min(deadline or now + REGION_SECONDS, now + REGION_SECONDS)
            buf = read_file(path)
            try:
                for kind, x, y, z in poi_records(buf or b"", stats):
                    if kind == "minecraft:nether_portal" and len(portals) < 200_000:
                        portals.add((x, y, z))
                    elif kind == "minecraft:home" and len(beds) < 20_000:
                        beds.add((x, y, z))
            except OutOfTime:
                if log:
                    log(f"poi {rx},{rz}: took too long, left out")
    finally:
        _until[0] = was
    return {"portals": merge_portals(portals), "homes": sorted(beds)}


# ---- the folders of a world --------------------------------------------------------------

def dim_dirs(data, world):
    """{dim: folder holding region/ and poi/} for the dimensions this save has (no link followed).
    First found wins: 26.x dimensions/minecraft/<name> (the Overworld too); before, the world
    folder, DIM-1 and DIM1, inside it (Vanilla, Forge) or beside it (Paper: <world>_nether/DIM-1)."""
    found = {}
    for dim, name, old, beside in (("over", "overworld", "", ""), ("nether", "the_nether", "DIM-1", "_nether"),
                                   ("end", "the_end", "DIM1", "_the_end")):
        new = "dimensions/minecraft/" + name
        for suffix, sub in (("", new), (beside, new), ("", old), (beside, old)):
            p = os.path.join(data, world + suffix)
            ok = True
            for part in (*sub.split("/"), "region"):
                p = os.path.join(p, part) if part else p
                ok = ok and os.path.isdir(p) and not os.path.islink(p)
            if ok:
                found[dim] = os.path.dirname(p)
                break
    found.setdefault("over", os.path.join(data, world))
    return found


def list_regions(folder):
    """[(path, rx, rz)] for the region files in a folder (real files with a proper name only)."""
    out = []
    if os.path.islink(folder):         # region/ or poi/ that is a link somewhere else is not followed
        return out
    try:
        names = os.listdir(folder)
    except OSError:
        return out
    for n in names:
        m = REGION_RE.fullmatch(n)
        p = os.path.join(folder, n)
        if (m and abs(int(m.group(1))) <= MAX_REGION and abs(int(m.group(2))) <= MAX_REGION
                and not os.path.islink(p) and os.path.isfile(p)):
            out.append((p, int(m.group(1)), int(m.group(2))))
    return sorted(out, key=lambda t: (t[1] * t[1] + t[2] * t[2], t[1], t[2]))


def write_atomic(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "wb") as f:
        f.write(data)
    os.replace(tmp, path)


def _load_json(path):
    try:
        with open(path, "rb") as f:
            v = json.loads(f.read(8_000_000))
        return v if isinstance(v, dict) else {}
    except (OSError, ValueError):
        return {}


def _tile_path(out, dim, level, x, z):
    return os.path.join(out, dim, str(level), f"{x}_{z}.png")


def _height_path(out, dim, x, z):
    return os.path.join(out, dim, "h", f"{x}_{z}.png")


def _block_path(out, dim, x, z):
    return os.path.join(out, dim, "b", f"{x}_{z}.png")


def _remove(path):
    try:
        os.remove(path)
    except OSError:
        pass


def write_seed(data, world, out, allowed):
    """seed.json, if the settings allow spoilers for this world and the save has a seed to read;
    removed otherwise, before anything else is done. The seed is written as text: a browser's
    numbers do not hold 64 bits. Rewritten only if it differs, like the other documents."""
    path = os.path.join(out, "seed.json")
    got = read_seed(os.path.join(data, world)) if allowed else None
    if not got:
        _remove(path)
        return False
    doc = {"v": 1, "world": world, "seed": str(got["seed"]), "version": got["version"]}
    if _load_json(path) != doc:
        write_atomic(path, json.dumps(doc, separators=(",", ":")).encode())
    return True


def render(data, world, out, seconds=600, log=print, live=None, seed=False):
    """Draw what changed. Returns a small summary (numbers only).

    seed: True only while the settings allow spoilers for this world (--seed): then the seed is
    read and seed.json written. Otherwise the seed is not read and seed.json is removed.

    live: None for the full pass after the server has stopped, or, for a pass while the game is
    running and writing these files, {"settle": seconds, "regions": n, "bytes": n}:
      - a region file is read whenever it has changed, however lately: the game writes the files
        of the places people are in every few seconds, so waiting for a quiet moment would leave
        exactly those out for good. What makes that safe is below, not waiting. (`settle`, seconds
        a file must have been left alone, is still honoured if given; the agent gives 0.) A file
        that changed while it was being read is read once more;
      - at most `regions` region files are read, none larger than `bytes`;
      - a region where a chunk could not be read (caught half written) keeps the tile it has and
        is tried again next pass, and a dimension where that happened in a marker file keeps the
        markers it had. The full pass has no such doubt and draws what is there.
    Nothing is asked of the game: no save command, no lock. See docs/ARCHITECTURE.md."""
    began = time.monotonic()
    deadline = began + max(5, seconds)
    write_seed(data, world, out, seed is True)
    state = _load_json(os.path.join(out, "state.json"))
    if state.get("v") != 1:
        state = {"v": 1}
    index = _load_json(os.path.join(out, "map.json"))
    old_dims = index.get("dims") if isinstance(index.get("dims"), dict) else {}
    pal = Palette()
    dims = dim_dirs(data, world)
    summary = {"drawn": 0, "left": 0, "chunks": 0, "bad": 0, "slow": 0, "unread": 0, "seconds": 0}
    if live:
        summary.update(torn=0, read=0)
    old_markers = _load_json(os.path.join(out, "markers.json")) if live else {}

    def save(last):
        """What has been done so far, so a run that is cut short is not all done again. Dimensions
        not reached yet keep what the last run listed. map.json goes last: it is what gets read."""
        idx = dict(new_index, dims=dict({d: v for d, v in old_dims.items() if d in DIMS and isinstance(v, dict)}, **new_index["dims"]))
        if last:
            idx["dims"] = new_index["dims"]
        else:
            idx["left"] = index.get("left", 0) if isinstance(index.get("left"), int) else 0   # as it was, until this run knows
        write_atomic(os.path.join(out, "state.json"), json.dumps(state, separators=(",", ":")).encode())

        def put(name, doc):
            # A live pass that changed nothing leaves the file as it is (its time included), so
            # nothing is uploaded and no open map is told to look again.
            if live:
                had = _load_json(os.path.join(out, name))
                if had and dict(had, at=0) == dict(json.loads(json.dumps(doc)), at=0):
                    return
            write_atomic(os.path.join(out, name), json.dumps(doc, separators=(",", ":")).encode())
        if last:
            put("markers.json", markers)
        put("map.json", idx)

    read_bytes = 0                      # what a live pass has read from the disk so far
    new_index = {"v": 1, "at": int(time.time()), "dims": {}}
    markers = {"v": 1, "at": int(time.time()), "spawn": read_spawn(os.path.join(data, world))}
    respawns = read_respawns(os.path.join(data, world), deadline + 30)
    names = read_names(data) if respawns else {}
    for dim in DIMS:
        if dim not in dims:
            continue
        seen = state.setdefault(dim, {})
        old = old_dims.get(dim) if isinstance(old_dims.get(dim), dict) else {}
        tiles = {str(L): dict(old.get("tiles", {}).get(str(L), {})) if isinstance(old.get("tiles"), dict) else {}
                 for L in range(MAX_LEVEL + 1)}
        # "which block" tiles: key -> version. Those of an earlier format count as not there: each is drawn again.
        blocks = dict(old["blocks"]) if isinstance(old.get("blocks"), dict) and old.get("bv") == BLOCK_FORMAT else {}
        regions = list_regions(os.path.join(dims[dim], "region"))[:MAX_TILES]
        # Where people are comes first: the spawn point and, in a live pass, the players. A pass
        # that runs out of time or regions has then drawn what is looked at.
        centres = list((live or {}).get("near", {}).get(dim, []))
        if dim == "over" and markers["spawn"]:
            centres.append((markers["spawn"]["x"], markers["spawn"]["z"]))
        if centres:
            regions.sort(key=lambda t: (min((t[1] * 512 + 256 - x) ** 2 + (t[2] * 512 + 256 - z) ** 2 for x, z in centres), t[1], t[2]))
        present, dirty, newest = set(), set(), 0
        for path, rx, rz in regions:
            key = f"{rx}_{rz}"
            present.add(key)
            try:
                st = os.stat(path)
            except OSError:
                continue
            newest = max(newest, int(st.st_mtime))
            mark = [st.st_mtime_ns, st.st_size]
            torn = state.setdefault("torn", {}).setdefault(dim, {})
            was = seen.get(key) if isinstance(seen.get(key), list) else []
            # Unchanged since it was drawn, or since it was found to hold nothing to draw (a region
            # at the world's edge with no finished chunk: marked, so it isn't read again every run).
            # (A tile drawn before heights or "which block" were kept is drawn once more, to get them.)
            if was[:2] == mark and (was[2:] == [0] or (key in tiles["0"] and (
                    dim not in HEIGHT_DIMS or os.path.isfile(_height_path(out, dim, rx, rz)))
                    and key in blocks and os.path.isfile(_block_path(out, dim, rx, rz)))):
                continue
            if time.monotonic() > deadline:
                summary["left"] += 1
                continue
            if live:
                fresh = time.time() - st.st_mtime < live.get("fresh", 0)
                if (time.time() - st.st_mtime < live["settle"] or summary["read"] >= live["regions"]
                        or st.st_size > live["bytes"] or read_bytes + st.st_size > live.get("total", 1 << 62)):
                    summary["left"] += 1               # still being written, or enough for one pass, or one for the full pass
                    continue
                summary["read"] += 1
                read_bytes += st.st_size
            failed = [] if live else None
            buf = read_file(path, live["bytes"]) if live else read_file(path)
            if live:
                # Written while it was read? Then once more, for a copy from one moment if there
                # is one to be had, inside the same limits as the first read (the file's size
                # now, and what this pass may read in all; the copy before is let go first).
                # Either way the mark is from before the read that is used, so a write since
                # then makes the next pass read the file again.
                for _ in range(2):
                    try:
                        st2 = os.stat(path)
                    except OSError:
                        break
                    if [st2.st_mtime_ns, st2.st_size] == mark:
                        break
                    if st2.st_size > live["bytes"] or read_bytes + st2.st_size > live.get("total", 1 << 62):
                        break
                    mark = [st2.st_mtime_ns, st2.st_size]
                    fresh = fresh or live.get("fresh", 0) > 0
                    summary["again"] = summary.get("again", 0) + 1
                    read_bytes += st2.st_size
                    buf = None
                    buf = read_file(path, live["bytes"])
            # The clock: this region's own limit, and never past the run's.
            _until[0] = min(deadline, time.monotonic() + REGION_SECONDS)
            try:
                under = np.zeros((TILE, TILE), np.uint16)
                got = region_arrays(buf, dim, pal, summary, failed, under) if buf else None
                img = shade(*got, pal) if got else None
            except OutOfTime:
                if time.monotonic() > deadline:        # the run is out of time: this one is for next time
                    summary["left"] += 1
                    continue
                # Too slow on its own: given up until the file changes (its old tile, if any, stays).
                log(f"{dim} region {rx},{rz}: took too long, left out")
                summary["slow"] += 1
                seen[key] = mark + [0]
                continue
            finally:
                _until[0] = None
            # Not a clean read, in a live pass: the game may have been writing. A chunk the header
            # names and that was not there to draw (cut short, of a size or kind that cannot be,
            # another chunk's bytes, a stream that fails) is doubted the first time. If the very
            # same chunks are missing again at the next read, whether or not the file has changed
            # since, they are damaged or too much for this reader, not half written, and the
            # region is drawn without them like in the full pass. (A chunk caught mid-write is a
            # different one each time; one that is too large is the same one every time, and
            # must not keep the place people play in from ever being drawn.)
            fails = ([-1] if buf is None else sorted(set(failed))[:1024]) if live else []
            before = torn.get(key)
            before = before.get("f", []) if isinstance(before, dict) and isinstance(before.get("f"), list) else []
            doubt = bool(set(fails) - set(before))
            if fails:
                torn[key] = {"f": fails}
            else:
                torn.pop(key, None)
            if doubt:
                summary["torn"] += 1
            if doubt and key in tiles["0"]:
                continue                               # the tile it has stays, and it is tried again
            if img is None:
                tiles["0"].pop(key, None)
                blocks.pop(key, None)
                _remove(_tile_path(out, dim, 0, rx, rz))
                _remove(_height_path(out, dim, rx, rz))
                _remove(_block_path(out, dim, rx, rz))
            else:
                png = png_bytes(img)
                if dim in HEIGHT_DIMS:       # first: a tile in the index always has its heights
                    write_atomic(_height_path(out, dim, rx, rz), png_bytes(height_image(got[0], got[1], pal)))
                which = png_bytes(*block_image(*got, under, pal))
                write_atomic(_block_path(out, dim, rx, rz), which)
                blocks[key] = zlib.crc32(which)
                write_atomic(_tile_path(out, dim, 0, rx, rz), png)
                tiles["0"][key] = zlib.crc32(png)
                summary["drawn"] += 1
            # (A file that could not be read is not "nothing to draw": it is tried again next run.)
            if doubt or (live and fresh):
                # A first tile from a doubtful read: drawn, and read again next pass. And a file
                # written in the last moments before it was read: the game writes a chunk and
                # then the header, and where file times move in steps of milliseconds both can
                # carry the time already seen, so this read may be between the two and nothing
                # would ever say so. It is read once more next pass, by which time it is settled.
                seen.pop(key, None)
            else:
                seen[key] = mark + [0] if buf is not None and img is None else mark
            dirty.add((rx, rz))
        for key in [k for k in tiles["0"] if k not in present]:      # a region file that is gone
            x, z = (int(v) for v in key.split("_"))
            del tiles["0"][key]
            blocks.pop(key, None)
            seen.pop(key, None)
            dirty.add((x, z))
            _remove(_tile_path(out, dim, 0, x, z))
            _remove(_height_path(out, dim, x, z))
            _remove(_block_path(out, dim, x, z))
        for L in range(1, MAX_LEVEL + 1):                              # the zoomed-out levels above what changed
            below, here = tiles[str(L - 1)], tiles[str(L)]
            want = {(int(k.split("_")[0]) >> 1, int(k.split("_")[1]) >> 1) for k in below}
            dirty = {(x >> 1, z >> 1) for x, z in dirty} | {t for t in want if f"{t[0]}_{t[1]}" not in here}
            for x, z in sorted(dirty):
                img, any_ = np.zeros((TILE, TILE, 4), np.uint8), False
                for dz in (0, 1):
                    for dx in (0, 1):
                        if f"{2 * x + dx}_{2 * z + dz}" not in below:
                            continue
                        child = read_file(_tile_path(out, dim, L - 1, 2 * x + dx, 2 * z + dz), 8_000_000)
                        arr = png_read(child) if child else None
                        if arr is not None:
                            half = TILE // 2
                            img[dz * half:(dz + 1) * half, dx * half:(dx + 1) * half] = halve(arr)
                            any_ = True
                key = f"{x}_{z}"
                if any_:
                    png = png_bytes(img)
                    write_atomic(_tile_path(out, dim, L, x, z), png)
                    here[key] = zlib.crc32(png)
                else:
                    here.pop(key, None)
                    try:
                        os.remove(_tile_path(out, dim, L, x, z))
                    except OSError:
                        pass
        new_index["dims"][dim] = {"at": newest, "tiles": tiles, "bv": BLOCK_FORMAT,
                                  "blocks": {k: v for k, v in blocks.items() if k in tiles["0"]}}
        poi_stats = {}
        found = read_markers(os.path.join(dims[dim], "poi"), deadline + 30, log, poi_stats)
        beds, allbeds = split_beds(found["homes"], respawns, names) if dim == "over" else ([], [])
        markers[dim] = {"portals": found["portals"], "beds": beds, "allbeds": allbeds}
        kept = old_markers.get(dim)
        if live and poi_stats.get("bad") and isinstance(kept, dict):
            markers[dim] = kept                        # a marker file caught half written: what was there stays
        if dim == "end":
            markers[dim]["portals"] = []      # only the Overworld and the Nether have portals people build
        log(f"{dim}: {len(tiles['0'])} tiles")
        save(False)
    if summary["unread"]:
        log(f"{summary['unread']} chunks are stored in a way this renderer does not read (LZ4 or a file of their own): not drawn")
    new_index["left"] = summary["left"]
    save(True)
    summary["seconds"] = round(time.monotonic() - began, 1)
    return summary


# ---- stage 0 tools --------------------------------------------------------------------------

INHABITED_BANDS = ((0, "never"), (200, "under 10 s"), (1200, "10 s to 1 min"), (12000, "1 to 10 min"),
                   (72000, "10 min to 1 h"), (720000, "1 to 10 h"))


def inhabited(data, world, log=print):
    """Print how many chunks fall in each band of InhabitedTime (ticks; 20 a second)."""
    for dim, folder in dim_dirs(data, world).items():
        counts, total, top = [0] * (len(INHABITED_BANDS) + 1), 0, 0
        for path, _, _ in list_regions(os.path.join(folder, "region")):
            for _, _, raw in region_chunks(read_file(path) or b""):
                try:
                    c = nbt_load(raw, INHABITED_SPEC)
                except NBT_ERRORS:
                    continue
                t = c.get("InhabitedTime")
                if not finished(c) or not isinstance(t, int):
                    continue
                total += 1
                top = max(top, t)
                counts[next((i for i, (lim, _) in enumerate(INHABITED_BANDS) if t <= lim), len(INHABITED_BANDS))] += 1
        log(f"{dim}: {total} chunks, longest {top} ticks ({top / 72000:.1f} h)")
        for (_, label), n in zip(INHABITED_BANDS + ((0, "over 10 h"),), counts):
            log(f"  {label:>14}: {n:>8}  {100 * n / max(total, 1):5.1f} %")


def bench(data, world, limit=8, log=print):
    """Time the surface pass and a decode of every section on the first `limit` regions of each dimension."""
    for dim, folder in dim_dirs(data, world).items():
        regions = list_regions(os.path.join(folder, "region"))[:limit]
        pal, t_surface, t_png, t_full, chunks, size, t_block, size_b = Palette(), 0.0, 0.0, 0.0, 0, 0, 0.0, 0
        for path, _, _ in regions:
            buf = read_file(path) or b""
            stats = {}
            t = time.perf_counter()
            img = draw_region(buf, dim, pal, stats)
            t_surface += time.perf_counter() - t
            t = time.perf_counter()
            under = np.zeros((TILE, TILE), np.uint16)
            got = region_arrays(buf, dim, pal, None, None, under)
            if got:
                size_b += len(png_bytes(*block_image(*got, under, pal)))
            t_block += time.perf_counter() - t
            chunks += stats.get("chunks", 0)
            if img is not None:
                t = time.perf_counter()
                size += len(png_bytes(img))
                t_png += time.perf_counter() - t
            t = time.perf_counter()
            for _, _, raw in region_chunks(buf):
                try:
                    for sec in _sections(nbt_load(raw, CHUNK_SPEC)).values():
                        section_ids(sec, pal)
                except NBT_ERRORS:
                    continue
            t_full += time.perf_counter() - t
        n = max(len(regions), 1)
        log(f"{dim}: {len(regions)} regions, {chunks} chunks; a region: surface {t_surface / n:.2f} s, "
            f"PNG {t_png / n:.2f} s ({size // n // 1000} kB), which block (surface again, under, PNG) "
            f"{t_block / n:.2f} s ({size_b // n // 1000} kB), every section {t_full / n:.2f} s")


def idle_io():
    """The idle class for this process's disk reads (what `ionice -c 3` does). It counts only
    where the disk's scheduler looks at it (BFQ); elsewhere it is accepted and changes nothing,
    which is why a live pass is also limited in how much it reads. Never an error."""
    try:
        import ctypes
        import platform
        nr = {"x86_64": 251, "aarch64": 30}.get(platform.machine())
        if nr:
            ctypes.CDLL(None, use_errno=True).syscall(nr, 1, 0, 3 << 13)    # ioprio_set(WHO_PROCESS, self, IDLE)
    except Exception:  # noqa: BLE001 - only ever a courtesy
        pass


def parse_near(text):
    """{dim: [(x, z)]} from "dim:x:z;dim:x:z" (where the players are); anything odd is left out."""
    out = {}
    for part in str(text).split(";")[:32]:
        m = re.fullmatch(r"(over|nether|end):(-?[0-9]{1,8}):(-?[0-9]{1,8})", part)
        if m:
            out.setdefault(m.group(1), []).append((int(m.group(2)), int(m.group(3))))
    return out


def main(argv):
    def opt(name, default=None):
        return argv[argv.index(name) + 1] if name in argv and argv.index(name) + 1 < len(argv) else default
    mode, data, world = (argv[1] if len(argv) > 1 else ""), opt("--data"), opt("--world")
    if mode not in ("render", "inhabited", "bench") or not data or not world or not NAME_RE.fullmatch(world):
        sys.exit("usage: mc-map render|inhabited|bench --data DIR --world NAME [--out DIR] [--seconds N] [--seed] [--regions N] [--live] [--settle N] [--max-bytes N] [--near dim:x:z;...]")
    if mode == "inhabited":
        inhabited(data, world)
    elif mode == "bench":
        bench(data, world, int(opt("--regions", "8")))
    else:
        if not opt("--out"):
            sys.exit("mc-map render needs --out")
        seconds = int(opt("--seconds", "600"))
        live = None
        if "--live" in argv:
            # The game is running beside this: take the lowest place for the processor there is.
            # (Neither needs a privilege; both only ever give way.)
            live = {"settle": int(opt("--settle", "0")), "regions": int(opt("--regions", "24")),
                    "bytes": int(opt("--max-bytes", "64000000")), "near": parse_near(opt("--near", "")),
                    "total": int(opt("--pass-bytes", "256000000")), "fresh": LIVE_FRESH_SECONDS}
            try:
                os.nice(19)
            except OSError:
                pass
            try:
                os.sched_setscheduler(0, os.SCHED_IDLE, os.sched_param(0))
            except (OSError, AttributeError):
                pass
            idle_io()
        # The last resort, whatever the code above does: the kernel ends this process a little after
        # its time (SIGALRM is not caught). What was saved after each dimension is kept.
        if hasattr(signal, "alarm"):
            signal.alarm(max(5, seconds) + 90)
        print(json.dumps(render(data, world, opt("--out"), seconds, live=live, seed="--seed" in argv)))


if __name__ == "__main__":
    main(sys.argv)
