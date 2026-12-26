"""World map rules for the page (functions/main.py). Pure logic only: no Google modules and
no network, so the unit tests cover it directly. main.py makes the API calls.

The VM draws the map (scripts/mc-map/mc-map.py) and uploads it to ``maptiles/<world>/`` in the private
exports bucket:

    maptiles/<world>/<dim>/<level>/<x>_<z>.png   512x512 tiles; dim is over, nether or end;
                                             level 0 is one pixel a block, each level above halves it
    maptiles/<world>/<dim>/h/<x>_<z>.png         the height of the top block of every column of a
                                             level-0 tile (over and end only; see height_at)
    maptiles/<world>/<dim>/b/<x>_<z>.png         which block is on top of every column of a level-0
                                             tile, for the textures of the closest zooms (see
                                             block_names)
    maptiles/<world>/markers.json                world spawn, portals people built, beds (each
                                             player's own, named, and every other bed)
    maptiles/<world>/map.json                    which tiles exist, and a version for each
    maptiles/<world>/seed.json                   the world's seed and the game's version: there only
                                             while the owner allows spoilers for that world (the
                                             VM reads and uploads it only then; the page deletes
                                             it when the setting is switched off, see clean_seed)

The VM has no service account. It uploads with one signed POST policy the page makes when
someone presses Start (upload_policy below): PNG and JSON objects in the started world's own
folder under maptiles/, a size limit on each, two days. Nothing the VM uploads is trusted: the index and the markers are rebuilt here from whole
numbers inside fixed limits (clean_index, clean_markers), and a tile is served only if it is
named in the cleaned index and is a PNG of the one expected size (is_tile). A "which block"
tile also carries a list of block names: it is served only if every line of that list is a
colour and at most one name of a-z, 0-9 and _ (is_block_tile).

The prefix is the VM's alone. The page's own files (the waypoints, functions/waypoints.py) live
under maps/, which this policy cannot write to.

Stage 2 hooks (not built): the underground slices would be more levels of tiles under
<dim>/y<depth>/. Everything computed from a seed is computed in the browser and never stored
here; the seed itself is in seed.json and nowhere else (not in map.json, the markers or a tile).
"""

import base64
import json
import re
import struct
import zlib
from datetime import datetime, timezone

GCS_HOST = "storage.googleapis.com"
PREFIX = "maptiles/"
DIMS = ("over", "nether", "end")
MAX_LEVEL = 3
TILE = 512
MAX_TILE_BYTES = 1_000_000          # one tile (the policy's limit; a busy tile is about a tenth of that)
MAX_JSON_BYTES = 1_000_000
# What the VM may upload: the kind's Content-Type and the most bytes of one object.
UPLOAD_KINDS = {"png": ("image/png", MAX_TILE_BYTES), "json": ("application/json", MAX_JSON_BYTES)}
MAX_TILES = 6000                    # per dimension and level, in the index
MAX_MARKERS = 500                   # per kind and dimension
WORLD_LIMIT = 30_000_000
POLICY_SECONDS = 2 * 86400          # how long an upload policy works (Cloud Storage allows 7 days at most)
NAME_RE = re.compile(r"^[a-z0-9][a-z0-9-]{1,31}\Z")
TILE_KEY_RE = re.compile(r"^(-?[0-9]{1,6})_(-?[0-9]{1,6})\Z")
INT_RE = re.compile(r"^-?[0-9]{1,6}\Z")


def _int(v, lo, hi):
    return v if isinstance(v, int) and not isinstance(v, bool) and lo <= v <= hi else None


def _post_policy(sign, signer_email, bucket, prefix, content_type, max_bytes, now, seconds):
    """One V4 signed POST policy: its form fields. Objects whose name starts with `prefix`, of
    exactly this Content-Type, each from 1 to max_bytes bytes, until it expires."""
    t = datetime.fromtimestamp(int(now), timezone.utc)
    stamp, day = t.strftime("%Y%m%dT%H%M%SZ"), t.strftime("%Y%m%d")
    credential = f"{signer_email}/{day}/auto/storage/goog4_request"
    expires = datetime.fromtimestamp(int(now) + int(seconds), timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    doc = {"expiration": expires, "conditions": [
        {"bucket": bucket},
        ["starts-with", "$key", prefix],
        {"Content-Type": content_type},
        ["content-length-range", 1, int(max_bytes)],
        {"x-goog-algorithm": "GOOG4-RSA-SHA256"},
        {"x-goog-credential": credential},
        {"x-goog-date": stamp},
    ]}
    policy = base64.b64encode(json.dumps(doc, separators=(",", ":")).encode()).decode()
    return {"policy": policy, "x-goog-algorithm": "GOOG4-RSA-SHA256", "x-goog-credential": credential,
            "x-goog-date": stamp, "x-goog-signature": sign(policy.encode()).hex()}


def upload_policy(sign, signer_email, bucket, world, now, seconds=POLICY_SECONDS):
    """What the page puts in the VM's metadata (mc-map): two V4 signed POST policies for ONE
    world's folder, one for its tiles (image/png) and one for its index and markers
    (application/json).

    `sign(bytes) -> signature bytes` (RSA-SHA256 by signer_email's key). Together they allow
    creating or replacing objects named maptiles/<world>/..., of those two types and sizes, until
    they expire. Nothing else: no read, no list, no delete, no other world, no other prefix.
    A policy cannot limit HOW MANY objects are written (see docs/ARCHITECTURE.md, World map).
    """
    assert NAME_RE.fullmatch(world) and 0 < seconds <= 7 * 86400
    prefix = f"{PREFIX}{world}/"
    kinds = {kind: {"type": ctype, "max_bytes": size,
                    "fields": _post_policy(sign, signer_email, bucket, prefix, ctype, size, now, seconds)}
             for kind, (ctype, size) in UPLOAD_KINDS.items()}
    return {"v": 2, "bucket": bucket, "world": world, "prefix": prefix, "exp": int(now) + int(seconds), **kinds}


# Two sets of files for a world. maptiles/<world>/ is what the pass after a session uploads;
# maptiles/<world>/live/ is what the passes beside the running game upload (only what differs).
# The page gives everyone the newer of the two (main.map_docs). The live passes never write over
# the session's set, so a pass cut short while people play cannot spoil the map that is there.
LIVE_FOLDER = "live/"


def object_name(world, name, live=False):
    assert NAME_RE.fullmatch(world) and name in ("map.json", "markers.json")
    return f"{PREFIX}{world}/{LIVE_FOLDER if live else ''}{name}"


# The seed (see the top of this file). One object for a world, whichever kind of pass sent it.
MAX_SEED_BYTES = 4096
SEED_TEXT_RE = re.compile(r"^(?:0|-?[1-9][0-9]{0,18})\Z")          # a whole number, as text
GAME_VERSION_RE = re.compile(r"^[0-9A-Za-z][0-9A-Za-z._ -]{0,31}\Z")


def seed_object(world):
    assert NAME_RE.fullmatch(world)
    return f"{PREFIX}{world}/seed.json"


def clean_seed(v, world):
    """{"seed", "version"} from a seed.json the VM uploaded, or None: it must be for this world
    and hold a 64-bit whole number as text (text, because a browser's numbers stop at 2^53).
    The version is the game's ("26.4.1"), or "" if it is not a short plain string."""
    if not isinstance(v, dict) or v.get("v") != 1 or v.get("world") != world:
        return None
    seed, version = v.get("seed"), v.get("version")
    if not isinstance(seed, str) or not SEED_TEXT_RE.fullmatch(seed) or not -2**63 <= int(seed) < 2**63:
        return None
    return {"seed": seed, "version": version if isinstance(version, str) and GAME_VERSION_RE.fullmatch(version) else ""}


def tile_object(world, dim, level, x, z, live=False):
    assert NAME_RE.fullmatch(world) and dim in DIMS and 0 <= level <= MAX_LEVEL
    assert isinstance(x, int) and isinstance(z, int) and abs(x) < 10**6 and abs(z) < 10**6
    return f"{PREFIX}{world}/{LIVE_FOLDER if live else ''}{dim}/{level}/{x}_{z}.png"


def tile_version(index, dim, level, x, z):
    """The version an index gives a tile, or None. level: 0 to MAX_LEVEL, or BLOCKS for the
    "which block" tile beside a level-0 one."""
    d = (index or {}).get("dims", {}).get(dim, {})
    return (d.get("blocks", {}) if level == BLOCKS else d.get("tiles", {}).get(str(level), {})).get(f"{x}_{z}")


# "Which block": beside each level-0 tile the renderer keeps one more image of the same size and
# kind (so the same upload policy covers it) that says which block is on top of each column, and
# which is under it where the top one is water, glass or something small. The page paints
# textures from it at the closest zooms. Its bytes are numbers, not a colour, and it ends in a
# chunk of its own with the list those numbers point into (scripts/mc-map/mc-map.py, block_image):
# one line a block, "rrggbb" and, for a block of the game's own, a space and its name.
# The browser reads the file as bytes and uses a name only as a key into the page's own table
# of textures; a name is never shown.
# Everyone who may see the map is served these, so a tile that names a bed or a respawn anchor
# is not one of ours and is not served: where people sleep is for the owner and moderators (the
# renderer names a bed as the wool it is coloured like; mc-map.py, block_tag).
BLOCKS = "b"                        # the "level" of a which-block tile, in a request and in tile_version
BLOCK_CHUNK = b"mcBk"
BLOCK_NAMES = 4096
BLOCK_FORMAT = 2                    # the renderer's BLOCK_FORMAT: an index whose tiles are of another format lists none
BLOCK_LINE_RE = re.compile(rb"[0-9a-f]{6}(?: [a-z0-9_]{1,48})?\Z")
BLOCK_PRIVATE_RE = re.compile(rb" (?:(?:[a-z0-9_]*_)?bed|respawn_anchor)\Z")


def block_object(world, dim, x, z, live=False):
    assert NAME_RE.fullmatch(world) and dim in DIMS
    assert isinstance(x, int) and isinstance(z, int) and abs(x) < 10**6 and abs(z) < 10**6
    return f"{PREFIX}{world}/{LIVE_FOLDER if live else ''}{dim}/b/{x}_{z}.png"


def block_names(data):
    """The list a "which block" tile carries, a line (bytes) for each block, or None if the file
    is not exactly what our renderer writes: a tile (is_tile) made of the header, one chunk of
    pixels, the list and the end, and nothing else; at most BLOCK_NAMES lines, each a colour
    and at most one name of a-z, 0-9 and _, none of them a bed or a respawn anchor
    (BLOCK_PRIVATE_RE). The file came from the VM: nothing else is served."""
    if not is_tile(data):
        return None
    try:
        n, kind = struct.unpack_from(">I4s", data, 33)
        at = 33 + 12 + n
        m, kind2 = struct.unpack_from(">I4s", data, at)
    except struct.error:
        return None
    if kind != b"IDAT" or kind2 != BLOCK_CHUNK or at + 12 + m + 12 != len(data):
        return None
    lines = bytes(data[at + 8:at + 8 + m]).split(b"\n")
    if len(lines) > BLOCK_NAMES or not all(BLOCK_LINE_RE.match(line) and not BLOCK_PRIVATE_RE.search(line) for line in lines):
        return None
    return lines


def is_block_tile(data):
    return block_names(data) is not None


# Heights: beside each level-0 tile of the Overworld and the End the renderer keeps the y of the
# top block of every column, as a PNG of the same size and kind as a tile (so the same upload
# policy covers it): red and green hold y + HEIGHT_BASE (high byte, low byte), alpha 0 where
# nothing is drawn. A pin dropped on the page takes its y from it. The Nether has none: under a
# roof there is no one "surface".
HEIGHT_DIMS = {"overworld": "over", "the_end": "end"}     # the game's name -> the map's
HEIGHT_BASE = 2048


def height_object(world, dim, x, z, live=False):
    assert NAME_RE.fullmatch(world) and dim in HEIGHT_DIMS.values()
    assert isinstance(x, int) and isinstance(z, int) and abs(x) < 10**6 and abs(z) < 10**6
    return f"{PREFIX}{world}/{LIVE_FOLDER if live else ''}{dim}/h/{x}_{z}.png"


def height_at(data, px, pz):
    """The y stored for pixel (px, pz) of a heights tile, or None: not one of ours, or nothing
    drawn there. The file came from the VM: it is read only if it is exactly what our writer
    makes (one IDAT, filter 0 on the first row and 2 on the rest), and never past its size."""
    if not is_tile(data) or not (0 <= px < TILE and 0 <= pz < TILE):
        return None
    try:
        n, kind = struct.unpack_from(">I4s", data, 33)
        if kind != b"IDAT" or 41 + n + 12 > len(data):
            return None
        row = 1 + TILE * 4
        d = zlib.decompressobj()
        raw = d.decompress(bytes(data[41:41 + n]), row * TILE)
    except (struct.error, zlib.error):
        return None
    if not d.eof or d.unused_data or len(raw) != row * TILE or raw[0] != 0 or any(raw[r * row] != 2 for r in range(1, TILE)):
        return None
    at = 1 + px * 4
    r, g, a = (sum(raw[j * row + at + k] for j in range(pz + 1)) & 255 for k in (0, 1, 3))   # filter "up": a running sum
    return (r << 8 | g) - HEIGHT_BASE if a == 255 else None


def clean_index(v):
    """map.json as the page uses it, or None:
    {"at", "left", "dims": {dim: {"at", "tiles": {level: {"x_z": version}}, "blocks": {"x_z": version}}}}.
    ("blocks", the "which block" tiles, only where there are some and only if the index says
    they are of this format: "bv" == BLOCK_FORMAT.)"""
    if not isinstance(v, dict) or v.get("v") != 1 or not isinstance(v.get("dims"), dict):
        return None
    dims = {}
    for dim in DIMS:
        d = v["dims"].get(dim)
        if not isinstance(d, dict) or not isinstance(d.get("tiles"), dict):
            continue
        tiles = {}
        for level in range(MAX_LEVEL + 1):
            src, out = d["tiles"].get(str(level)), {}
            for key, ver in list(src.items())[:MAX_TILES] if isinstance(src, dict) else ():
                if isinstance(key, str) and TILE_KEY_RE.fullmatch(key) and _int(ver, 0, 2**32) is not None:
                    out[key] = ver
            tiles[str(level)] = out
        if tiles["0"]:
            # "which block" tiles: only beside a level-0 tile that is there
            src = d.get("blocks") if d.get("bv") == BLOCK_FORMAT and d.get("bv") is not True else None
            blocks = {key: ver for key, ver in (src.items() if isinstance(src, dict) else ())
                      if key in tiles["0"] and _int(ver, 0, 2**32) is not None}
            dims[dim] = {"at": _int(d.get("at"), 0, 2**40) or 0, "tiles": tiles}
            if blocks:
                dims[dim]["blocks"] = blocks
    if not dims:
        return None
    return {"at": _int(v.get("at"), 0, 2**40) or 0, "left": _int(v.get("left"), 0, 10**6) or 0, "dims": dims}


def _points(v):
    out, seen = [], set()
    for p in (v if isinstance(v, list) else [])[:MAX_MARKERS]:
        if (isinstance(p, list) and len(p) == 3 and _int(p[0], -WORLD_LIMIT, WORLD_LIMIT) is not None
                and _int(p[1], -4096, 4096) is not None and _int(p[2], -WORLD_LIMIT, WORLD_LIMIT) is not None
                and tuple(p) not in seen):
            seen.add(tuple(p))
            out.append([p[0], p[1], p[2]])
    return out


PLAYER_NAME_RE = re.compile(r"^[A-Za-z0-9_]{1,16}\Z")      # a Minecraft name


def _named(v):
    """Players' beds: [[x, y, z, name or None]]. A name that isn't a Minecraft name becomes None."""
    out, seen = [], set()
    for p in (v if isinstance(v, list) else [])[:MAX_MARKERS]:
        if not (isinstance(p, list) and len(p) == 4 and _points([p[:3]])):
            continue
        name = p[3] if isinstance(p[3], str) and PLAYER_NAME_RE.fullmatch(p[3]) else None
        if (*p[:3], name) not in seen:
            seen.add((*p[:3], name))
            out.append([p[0], p[1], p[2], name])
    return out


def clean_markers(v):
    """markers.json as the page uses it: whole numbers inside the world's limits and, on a
    player's bed, a Minecraft name. beds: where players respawn, [[x, y, z, name or None]];
    allbeds: every other bed, [[x, y, z]]. A markers.json from before beds had names lists every
    bed in "beds" as [x, y, z]: those are not known to be anyone's, so they count as allbeds."""
    if not isinstance(v, dict) or v.get("v") != 1:
        return None
    s = v.get("spawn") if isinstance(v.get("spawn"), dict) else {}
    spawn = None
    if (_int(s.get("x"), -WORLD_LIMIT, WORLD_LIMIT) is not None and _int(s.get("y"), -4096, 4096) is not None
            and _int(s.get("z"), -WORLD_LIMIT, WORLD_LIMIT) is not None):
        spawn = {"x": s["x"], "y": s["y"], "z": s["z"]}
    out = {"at": _int(v.get("at"), 0, 2**40) or 0, "spawn": spawn}
    for dim in DIMS:
        d = v.get(dim) if isinstance(v.get(dim), dict) else {}
        beds, allbeds = [], []
        if dim == "over":
            raw = d.get("beds") if isinstance(d.get("beds"), list) else []
            beds = _named(raw)
            mine = {tuple(b[:3]) for b in beds}
            old = [p for p in raw if isinstance(p, list) and len(p) == 3]
            allbeds = [p for p in _points((d.get("allbeds") if isinstance(d.get("allbeds"), list) else []) + old)
                       if tuple(p) not in mine]
        out[dim] = {"portals": _points(d.get("portals")) if dim != "end" else [], "beds": beds, "allbeds": allbeds}
    return out


def is_tile(data):
    """Is this a PNG of the size and kind our renderer writes (512x512, 8-bit RGBA, not interlaced)?"""
    if not isinstance(data, (bytes, bytearray)) or not 60 < len(data) <= MAX_TILE_BYTES:
        return False
    if data[:8] != b"\x89PNG\r\n\x1a\n" or data[12:16] != b"IHDR" or data[-8:-4] != b"IEND":
        return False
    return struct.unpack_from(">IIBBBBB", data, 16) == (TILE, TILE, 8, 6, 0, 0, 0)


def tile_request(args):
    """(dim, level, x, z, version) from a tile request's query string, or None. level is a
    number, or BLOCKS for l=b (the "which block" tile beside a level-0 one)."""
    d, lv, x, z, ver = (args.get(k) for k in ("d", "l", "x", "z", "v"))
    if d not in DIMS or lv not in ("0", "1", "2", "3", BLOCKS):
        return None
    if not (isinstance(x, str) and INT_RE.fullmatch(x) and isinstance(z, str) and INT_RE.fullmatch(z)):
        return None
    return d, (BLOCKS if lv == BLOCKS else int(lv)), int(x), int(z), int(ver) if isinstance(ver, str) and re.fullmatch(r"[0-9]{1,10}", ver) else None


def view(index, markers, beds):
    """What GET /api/map answers with, from a cleaned index and cleaned markers. `beds`: may this
    caller see beds, players' and the rest (staff only)? Friends are never sent either."""
    out = {"at": index["at"], "left": index["left"], "tile": TILE, "levels": MAX_LEVEL,
           "dims": {dim: {k: d[k] for k in ("at", "tiles", "blocks") if k in d} for dim, d in index["dims"].items()},
           "spawn": None, "markers": {}}
    if markers:
        out["spawn"] = markers["spawn"]
        for dim in index["dims"]:
            m = {"portals": markers[dim]["portals"]}
            if beds:
                m["beds"] = markers[dim]["beds"]
                m["allbeds"] = markers[dim]["allbeds"]
            out["markers"][dim] = m
    return out
