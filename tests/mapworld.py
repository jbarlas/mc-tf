"""A tiny made-up Minecraft save for the map tests: just enough NBT, region and poi files for
scripts/mc-map/mc-map.py to read. Everything here is invented (no real world, seed or player)."""

import gzip
import io
import json
import os
import struct
import zlib


class B(int):
    """A byte tag."""


class I(int):
    """An int tag."""


class L(int):
    """A long tag."""


class LA(list):
    """A long array."""


class IA(list):
    """An int array."""


def _tag(v):
    if isinstance(v, B):
        return 1
    if isinstance(v, I):
        return 3
    if isinstance(v, L):
        return 4
    if isinstance(v, str):
        return 8
    if isinstance(v, LA):
        return 12
    if isinstance(v, IA):
        return 11
    if isinstance(v, bytes):
        return 7
    if isinstance(v, list):
        return 9
    if isinstance(v, dict):
        return 10
    raise TypeError(type(v))


def _payload(v):
    t = _tag(v)
    if t == 1:
        return struct.pack(">b", v)
    if t == 3:
        return struct.pack(">i", v)
    if t == 4:
        return struct.pack(">q", v)
    if t == 8:
        raw = v.encode()
        return struct.pack(">H", len(raw)) + raw
    if t == 12:
        return struct.pack(">i", len(v)) + b"".join(struct.pack(">Q", x & (2**64 - 1)) for x in v)
    if t == 11:
        return struct.pack(">i", len(v)) + b"".join(struct.pack(">i", x) for x in v)
    if t == 7:
        return struct.pack(">i", len(v)) + v
    if t == 9:
        et = _tag(v[0]) if v else 0
        return struct.pack(">bi", et, len(v)) + b"".join(_payload(x) for x in v)
    out = b""
    for k, x in v.items():
        name = k.encode()
        out += struct.pack(">bH", _tag(x), len(name)) + name + _payload(x)
    return out + b"\0"


def nbt(root):
    """An NBT document (an unnamed root compound) for a dict of tagged values."""
    return b"\x0a\0\0" + _payload(root)


def pack(values, bits):
    """Values packed the 1.16+ way: 64 // bits to a long, none spanning two."""
    per, longs = 64 // bits, []
    for i in range(0, len(values), per):
        n = 0
        for j, v in enumerate(values[i:i + per]):
            n |= v << (j * bits)
        longs.append(n)
    return LA(longs)


NEW = False        # True while make_world(new=True) writes a save the way Minecraft 26.x does
WITH_PROPERTIES = ("minecraft:grass_block", "minecraft:water", "minecraft:lava")


def palette(names):
    """A section's palette. Up to 1.21: [{Name, Properties}]. 26.x: plain names if no block in it
    has properties; otherwise compounds, {id, properties} for those that do and {"": name} for
    the rest (how the game writes a name into a list that also holds compounds)."""
    if not NEW:
        return [{"Name": n, "Properties": {"snowy": "false"}} for n in names]
    if not any(n in WITH_PROPERTIES for n in names):
        return list(names)
    return [{"id": n, "properties": {"level": "0"}} if n in WITH_PROPERTIES else {"": n} for n in names]


def section(y, blocks):
    """One section from {(x, y, z): name} (local coordinates); everything else is air."""
    names = ["minecraft:air"] + sorted(set(blocks.values()))
    data = [0] * 4096
    for (x, ly, z), name in blocks.items():
        data[(ly * 16 + z) * 16 + x] = names.index(name)
    bits = max(4, (len(names) - 1).bit_length())
    return {"Y": B(y), "block_states": {"palette": palette(names), "data": pack(data, bits)}}


def chunk(cx, cz, top, floor=None, status="minecraft:full", inhabited=0, ypos=-4, extra=None):
    """A chunk whose columns end in top(x, z) -> (y, block name) or None for an empty column.
    floor(x, z) -> y of the sea floor (for water). extra: {(x, y, z): name} more blocks."""
    blocks, ws, of = dict(extra or {}), [], []
    for z in range(16):
        for x in range(16):
            t = top(x, z)
            if t is None:
                ws.append(0)
                of.append(0)
                continue
            y, name = t
            blocks[(x, y, z)] = name
            ws.append(y + 1 - ypos * 16)
            of.append((floor(x, z) if floor else y) + 1 - ypos * 16)
    by_section = {}
    for (x, y, z), name in blocks.items():
        by_section.setdefault(y >> 4, {})[(x, y & 15, z)] = name
    return nbt({
        "DataVersion": I(5141 if NEW else 3465), "xPos": I(cx), "zPos": I(cz), "yPos": I(ypos),
        ("status" if NEW else "Status"): status,
        "InhabitedTime": L(inhabited),
        "structures": {"References": {"x": LA([1, 2, 3])}, "starts": {}},
        "block_entities": [{"id": "minecraft:chest", "x": I(1), "Items": [{"Slot": B(0), "id": "minecraft:dirt"}]}],
        "Heightmaps": {"MOTION_BLOCKING": pack(ws, 9), "WORLD_SURFACE": pack(ws, 9), "OCEAN_FLOOR": pack(of, 9)},
        "sections": [section(y, b) for y, b in sorted(by_section.items())] + [{"Y": B(20), "SkyLight": bytes(2048)}],
    })


def region(chunks, kind=2):
    """A region file from {(x, z): nbt bytes} (x, z are 0..31 inside the region)."""
    header, body, sector = bytearray(8192), b"", 2
    for (x, z), raw in sorted(chunks.items()):
        data = zlib.compress(raw) if kind == 2 else gzip.compress(raw) if kind == 1 else raw
        blob = struct.pack(">IB", len(data) + 1, kind) + data
        n = -(-len(blob) // 4096)
        struct.pack_into(">I", header, 4 * (x + z * 32), (sector << 8) | n)
        body += blob.ljust(n * 4096, b"\0")
        sector += n
    return bytes(header) + body


def poi(records):
    """A poi chunk from [(type, x, y, z)]."""
    secs = {}
    for kind, x, y, z in records:
        secs.setdefault(str(y >> 4), {"Valid": B(1), "Records": []})["Records"].append(
            {"pos": IA([x, y, z]), "free_tickets": I(0), "type": kind})
    return nbt({"DataVersion": I(3465), "Sections": secs})


def gz(doc):
    out = io.BytesIO()
    with gzip.GzipFile(fileobj=out, mode="wb", mtime=0) as f:
        f.write(doc)
    return out.getvalue()


def level_dat(x, y, z, seed=1234567890123, version=None, new=None):
    """level.dat. Up to 1.21 the seed is in it (Data.WorldGenSettings.seed); 26.x keeps the
    seed in a file of its own (gen_settings) and level.dat has no WorldGenSettings at all.
    version: Data.Version.Name, if given."""
    new = NEW if new is None else new
    spawn = ({"spawn": {"dimension": "minecraft:overworld", "pos": IA([x, y, z]), "yaw": I(0)}} if new
             else {"SpawnX": I(x), "SpawnY": I(y), "SpawnZ": I(z)})
    more = {} if new else {"WorldGenSettings": {"seed": L(seed), "dimensions": {}}}
    if version is not None:
        more["Version"] = {"Name": version, "Id": I(5141), "Snapshot": B(0)}
    return gz(nbt({"Data": dict(spawn, LevelName="w", Player={"Pos": [{"v": I(1)}]}, **more)}))


GEN_SETTINGS = ("data", "minecraft", "world_gen_settings.dat")


def gen_settings(seed=1234567890123):
    """<world>/data/minecraft/world_gen_settings.dat as 26.4.1 writes it: where 26.x keeps the seed."""
    return gz(nbt({"DataVersion": I(5141), "data": {"bonus_chest": B(0), "seed": L(seed), "generate_structures": B(1),
                                                    "dimensions": {"minecraft:overworld": {"type": "minecraft:overworld"}}}}))


def grass(x, z):
    return 63, "minecraft:grass_block"


def write(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as f:
        f.write(data)


def make_world(data, name="world", paper=False, new=False):
    """A small save: two Overworld regions, a Nether, an End, two portals, a bed and three players.

    Overworld region 0,0: chunk 0,0 is grass with a step up at z >= 8 and a pond; chunk 1,0 is
    not finished (never drawn). Region -1,-1: one chunk of sand. Returns the world folder.
    new: the same world as Minecraft 26.x keeps it: every dimension in dimensions/minecraft/<name>
    (no <world>/region), "status", the new palette entries and the new spawn in level.dat.
    """
    global NEW
    NEW = new
    try:
        return _make_world(data, name, paper, new)
    finally:
        NEW = False


def dim_folder(world, dim, new=True):
    """Where a dimension ("overworld", "the_nether", "the_end") of a world folder is kept."""
    old = {"overworld": "", "the_nether": "DIM-1", "the_end": "DIM1"}[dim]
    return os.path.join(world, "dimensions", "minecraft", dim) if new else os.path.join(world, old) if old else world


def _make_world(data, name, paper, new):
    w = os.path.join(data, name)
    over = dim_folder(w, "overworld", new)

    def hills(x, z):
        if 2 <= x < 6 and 2 <= z < 6:
            return 62, "minecraft:water"
        return (64 if z >= 8 else 63), "minecraft:grass_block"
    write(os.path.join(w, "level.dat"), level_dat(8, 64, -24, version="26.4.1" if new else "1.20.1"))
    if new:
        write(os.path.join(w, *GEN_SETTINGS), gen_settings())
    write(os.path.join(over, "region", "r.0.0.mca"), region({
        (0, 0): chunk(0, 0, hills, floor=lambda x, z: 58 if 2 <= x < 6 and 2 <= z < 6 else 63, inhabited=40000),
        (1, 0): chunk(1, 0, grass, status="minecraft:features"),
        (2, 0): chunk(2, 0, lambda x, z: (70, "somemod:odd_block")),
    }))
    write(os.path.join(over, "region", "r.-1.-1.mca"), region({(31, 31): chunk(-1, -1, lambda x, z: (63, "minecraft:sand"))}))
    write(os.path.join(over, "region", "r.5.5.mca"), bytes(8192))            # a region with no chunks yet
    frame = [("minecraft:nether_portal", 100 + dx, 64 + dy, 200) for dx in (0, 1) for dy in (0, 1, 2)]
    far = [("minecraft:nether_portal", -300, 70 + dy, 40 + dz) for dz in (0, 1) for dy in (0, 1, 2)]
    write(os.path.join(over, "poi", "r.0.0.mca"), region({
        (6, 12): poi(frame + [("minecraft:home", 104, 64, 201), ("minecraft:armorer", 105, 64, 201)])}))
    write(os.path.join(over, "poi", "r.-1.0.mca"), region({(13, 2): poi(far)}))
    nether = os.path.join(data, name + "_nether", "DIM-1") if paper else dim_folder(w, "the_nether", new)
    roof = {(x, 127, z): "minecraft:bedrock" for x in range(16) for z in range(16)}
    roof.update({(x, 40, z): "minecraft:netherrack" for x in range(16) for z in range(16)})
    roof.update({(x, 31, z): "minecraft:lava" for x in range(4) for z in range(16)})
    for x in range(4):
        for z in range(16):
            del roof[(x, 40, z)]
    write(os.path.join(nether, "region", "r.0.0.mca"), region({
        (0, 0): chunk(0, 0, lambda x, z: (127, "minecraft:bedrock"), extra=roof, ypos=0)}))
    write(os.path.join(nether, "poi", "r.0.0.mca"), region({
        (0, 0): poi([("minecraft:nether_portal", 12, 41 + dy, 25) for dy in (0, 1, 2)])}))
    end = os.path.join(data, name + "_the_end", "DIM1") if paper else dim_folder(w, "the_end", new)
    write(os.path.join(end, "region", "r.0.0.mca"), region({
        (0, 0): chunk(0, 0, lambda x, z: (60, "minecraft:end_stone") if x < 8 else None, ypos=0)}))
    # The players: Alex sleeps in the bed at 104,64,201; Sam's respawn point is a respawn anchor in
    # the Nether; Kim has never slept anywhere. usercache.json (beside the world) knows Alex and Sam.
    player(w, ALEX, (104, 64, 201))
    player(w, SAM, (12, 41, 25), "minecraft:the_nether")
    player(w, KIM, None)
    write(os.path.join(data, "usercache.json"), json.dumps([
        {"uuid": ALEX, "name": "Alex", "expiresOn": "2027-01-26 02:52:06 +0000"},
        {"uuid": SAM, "name": "Sam", "expiresOn": "2027-01-26 02:52:06 +0000"}]).encode())
    return w


ALEX, SAM, KIM = ("0b6c4e3a-1111-3aaa-8bbb-000000000001", "0b6c4e3a-2222-3aaa-8bbb-000000000002",
                  "0b6c4e3a-3333-3aaa-8bbb-000000000003")


def player_file(respawn, dim="minecraft:overworld", new=None):
    """A player file (gzip NBT) with a respawn point, or none. Up to 1.21.4: SpawnX/Y/Z and
    SpawnDimension; 26.x: respawn: {pos, dimension, forced, yaw, pitch} (as 26.4.1 writes it).
    The rest is what a real one has around it: a position, an inventory (with a bed in it)."""
    new = NEW if new is None else new
    doc = {"DataVersion": I(5141 if new else 3465), "Dimension": "minecraft:overworld", "Pos": [L(1), L(2), L(3)],
           "Inventory": [{"id": "minecraft:red_bed", "count": B(1), "Slot": B(0)}], "playerGameType": I(0)}
    if respawn and new:
        doc["respawn"] = {"pos": IA(list(respawn)), "dimension": dim, "forced": B(0), "yaw": I(0), "pitch": I(0)}
    elif respawn:
        doc.update(SpawnX=I(respawn[0]), SpawnY=I(respawn[1]), SpawnZ=I(respawn[2]), SpawnForced=B(0))
        if dim != "minecraft:overworld" or respawn[0] % 2:       # (the game leaves it out for the Overworld at times)
            doc["SpawnDimension"] = dim
    out = io.BytesIO()
    with gzip.GzipFile(fileobj=out, mode="wb", mtime=0) as f:
        f.write(nbt(doc))
    return out.getvalue()


def player_dir(world, new=None):
    """Where a world keeps its player files: <world>/players/data (26.x) or <world>/playerdata."""
    new = NEW if new is None else new
    return os.path.join(world, "players", "data") if new else os.path.join(world, "playerdata")


def player(world, uuid, respawn, dim="minecraft:overworld", new=None):
    write(os.path.join(player_dir(world, new), uuid + ".dat"), player_file(respawn, dim, new))
