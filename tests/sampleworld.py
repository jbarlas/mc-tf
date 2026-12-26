"""A made-up world large enough to look at: hills, water, woods, a desert, a village with a
house, a farm, a tower and a few other builds, a Nether and an End. For the preview
(scripts/preview.py --sample) and the browser tests of the textured zoom; written the way
Minecraft 26.x keeps a save, with tests/mapworld.py. Everything is invented: there is no real
world, seed or player in it, and the same call always writes the same files.

    python3 tests/sampleworld.py DIR [radius in chunks, default 20]
"""

import math
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import mapworld  # noqa: E402

SEA = 62
VILLAGE = (40, 30)          # the middle of the flat ground the builds stand on
M = "minecraft:"


def _hash(ix, iz, seed):
    n = (ix * 374761393 + iz * 668265263 + seed * 1442695041) & 0xFFFFFFFF
    n = ((n ^ (n >> 13)) * 1274126177) & 0xFFFFFFFF
    return ((n ^ (n >> 16)) & 0xFFFF) / 65535.0


def _noise(x, z, scale, seed):
    fx, fz = x / scale, z / scale
    ix, iz = math.floor(fx), math.floor(fz)
    tx, tz = fx - ix, fz - iz
    tx, tz = tx * tx * (3 - 2 * tx), tz * tz * (3 - 2 * tz)
    a, b = _hash(ix, iz, seed), _hash(ix + 1, iz, seed)
    c, d = _hash(ix, iz + 1, seed), _hash(ix + 1, iz + 1, seed)
    return (a + (b - a) * tx) * (1 - tz) + (c + (d - c) * tx) * tz


def ground(x, z):
    """The height of the land at a column, before anything is built or dug."""
    h = 66 + 52 * (_noise(x, z, 150, 1) - 0.5) + 14 * (_noise(x, z, 46, 2) - 0.5) + 3 * (_noise(x, z, 11, 3) - 0.5)
    d = math.hypot(x - VILLAGE[0], z - VILLAGE[1])
    k = min(1.0, max(0.0, (d - 70) / 60))             # the village stands on flat ground
    h = 64 + (h - 64) * k
    pond = math.hypot((x - 105) / 17.0, (z - 12) / 11.0)   # a pond east of the village
    if pond < 1.15:
        h = min(h, 63 - 9 * max(0.0, 1 - pond))
    return int(round(h))


class World:
    """Blocks by column: {(x, z): {y: name}}. The highest of a column is what the map sees."""

    def __init__(self):
        self.cols, self.floor = {}, {}

    def put(self, x, y, z, name):
        self.cols.setdefault((x, z), {})[y] = name if ":" in name else M + name

    def top(self, x, z):
        col = self.cols.get((x, z))
        return max(col) if col else None

    def rect(self, x0, z0, x1, z1, f):
        for z in range(z0, z1 + 1):
            for x in range(x0, x1 + 1):
                f(x, z)


def terrain(w, x, z):
    h, r = ground(x, z), _hash(x, z, 9)
    wood = _noise(x, z, 60, 4)
    dry = _noise(x, z, 170, 5) > 0.66 and math.hypot(x - VILLAGE[0], z - VILLAGE[1]) > 110
    pink = math.hypot(x - 190, z + 150) < 70
    swamp = math.hypot(x + 210, z - 170) < 75
    if h < SEA:                                         # under water: the sea floor, and the water above it
        w.put(x, h, z, "sand" if h > SEA - 4 else "gravel" if r < 0.6 else "clay")
        w.put(x, SEA, z, "water")
        w.floor[(x, z)] = h
        if h == SEA - 1 and swamp and r < 0.12:
            w.put(x, SEA + 1, z, "lily_pad")
        return
    if h <= SEA + 1 and not swamp:
        w.put(x, h, z, "sand")
        if h == SEA + 1 and r < 0.03:
            w.put(x, h + 1, z, "sugar_cane")
        return
    if dry:
        w.put(x, h, z, "sand" if r > 0.04 else "sandstone")
        if r < 0.012:
            w.put(x, h + 1, z, "cactus")
        elif r < 0.024:
            w.put(x, h + 1, z, "dead_bush")
        return
    if h > 104:
        w.put(x, h, z, "snow_block" if r > 0.1 else "packed_ice")
        return
    if h > 90:
        w.put(x, h, z, ("stone", "andesite", "gravel", "tuff", "calcite")[min(4, int(r * 7))] if r < 0.6 else "stone")
        if h > 98:
            w.put(x, h + 1, z, "snow")
        return
    if swamp:
        w.put(x, h, z, "mud" if r < 0.45 else "moss_block" if r < 0.7 else "grass_block")
        if r > 0.97:
            w.put(x, h + 1, z, "mangrove_propagule")
        return
    w.put(x, h, z, "podzol" if wood > 0.78 and r < 0.5 else "coarse_dirt" if r < 0.012 else "grass_block")
    q = _hash(x, z, 12)
    if q < 0.10:
        w.put(x, h + 1, z, "short_grass" if q < 0.07 else "fern" if q < 0.08 else ("poppy", "dandelion", "oxeye_daisy", "cornflower")[int(q * 4000) % 4])
    elif pink and q < 0.3:
        w.put(x, h + 1, z, "pink_petals")


def trees(w, radius):
    lim = radius * 16
    for z in range(-lim, lim, 5):
        for x in range(-lim, lim, 5):
            tx, tz = x + int(_hash(x, z, 20) * 5), z + int(_hash(x, z, 21) * 5)
            if math.hypot(tx - VILLAGE[0], tz - VILLAGE[1]) < 78:
                continue
            col = w.cols.get((tx, tz), {})
            base = max(col) if col else None
            if base is None or col[base] not in (M + "grass_block", M + "podzol", M + "moss_block", M + "mud"):
                continue
            wood = _noise(tx, tz, 60, 4)
            if _hash(tx, tz, 22) > (0.75 if wood > 0.55 else 0.12):
                continue
            pink = math.hypot(tx - 190, tz + 150) < 70
            swamp = math.hypot(tx + 210, tz - 170) < 75
            kind = "cherry" if pink else "mangrove" if swamp else ("oak", "birch", "spruce", "dark_oak")[int(_hash(tx, tz, 23) * 3.2) if wood < 0.8 else 3]
            r = 2 if kind in ("birch", "spruce") else 3 if kind == "dark_oak" else 2 + int(_hash(tx, tz, 24) * 1.6)
            height = base + 4 + int(_hash(tx, tz, 25) * 3)
            for dz in range(-r, r + 1):
                for dx in range(-r, r + 1):
                    d = math.hypot(dx, dz)
                    if d <= r + 0.3 and _hash(tx + dx, tz + dz, 26) > 0.07 and (w.top(tx + dx, tz + dz) or 0) < height:
                        w.put(tx + dx, height + (1 if d < 1.3 else 0), tz + dz, kind + "_leaves")
            w.put(tx, height - 1, tz, kind + "_log")


def house(w, x0, z0, wx, wz, wall="cobblestone", roof="spruce", floor="oak_planks", light=True, things=()):
    """Walls, a pitched roof of stairs with a ridge of slabs, a floor, and a glass skylight."""
    x1, z1, y = x0 + wx - 1, z0 + wz - 1, 64
    for z in range(z0, z1 + 1):
        for x in range(x0, x1 + 1):
            edge = x in (x0, x1) or z in (z0, z1)
            rise = min(z - z0, z1 - z)
            w.put(x, y, z, floor)
            if edge:
                w.put(x, y + 4, z, wall)
            else:
                cap = (wz - 1) // 2
                w.put(x, y + 4 + min(rise, cap), z, roof + ("_slab" if rise >= cap else "_stairs"))
    if light:
        for z in range(z0 + 2, z0 + 4):
            for x in range(x0 + 3, min(x1 - 1, x0 + 7)):
                w.put(x, max(w.cols[(x, z)]), z, "glass")
    for i, name in enumerate(things):                   # what is seen through the skylight
        w.put(x0 + 3 + i % 4, y + 1, z0 + 2 + i // 4, name)
    for x, z in ((x0, z0), (x1, z0), (x0, z1), (x1, z1)):
        w.put(x, y + 5, z, "torch")
    w.put(x1 - 2, y + 9, z0 + 2, "bricks")
    w.put(x1 - 3, y + 9, z0 + 2, "bricks")
    w.put(x0 + wx // 2, y, z1 + 1, "dirt_path")


def village(w):
    y = 64
    put, rect = w.put, w.rect
    for (x0, z0, x1, z1) in ((20, 34, 21, 44), (20, 43, 78, 44), (58, 14, 59, 44), (-10, 43, 20, 44), (77, 20, 78, 60)):
        rect(x0, z0, x1, z1, lambda x, z: (w.cols.pop((x, z), None), put(x, y, z, "dirt_path" if (x + z) % 7 else "gravel")))
    clear = lambda x0, z0, x1, z1: rect(x0, z0, x1, z1, lambda x, z: (w.cols.pop((x, z), None), put(x, y, z, "grass_block")))  # noqa: E731
    clear(10, 12, 96, 62)
    for (x0, z0, x1, z1) in ((20, 34, 21, 44), (20, 43, 78, 44), (58, 14, 59, 44), (10, 43, 20, 44), (77, 20, 78, 60)):
        rect(x0, z0, x1, z1, lambda x, z: put(x, y, z, "dirt_path" if (x + z) % 7 else "gravel"))
    house(w, 14, 20, 14, 12, things=("crafting_table", "oak_planks", "oak_planks", "white_wool", "oak_planks", "chest", "red_bed", "red_bed"))
    house(w, 34, 48, 12, 10, wall="stone_bricks", roof="dark_oak", floor="birch_planks", things=("bookshelf", "birch_planks", "furnace", "barrel"))
    house(w, 62, 48, 11, 10, wall="bricks", roof="birch", floor="spruce_planks", things=("blue_wool", "spruce_planks", "loom", "lectern"))
    house(w, 82, 26, 12, 12, wall="oak_planks", roof="oak", floor="oak_planks", things=("smithing_table", "anvil", "oak_planks", "blast_furnace"))
    # the farm: wet farmland and crops inside a fence, a water channel, a few things by the gate
    rect(32, 17, 54, 30, lambda x, z: put(x, y + 1, z, "oak_fence") if x in (32, 54) or z in (17, 30) else None)
    for z in range(18, 30):
        for x in range(33, 54):
            if x in (38, 48):
                put(x, y - 1, z, "dirt")
                put(x, y, z, "water")
                w.floor[(x, z)] = y - 1
                continue
            put(x, y, z, "farmland")
            crop = "wheat" if x < 38 else "carrots" if x < 43 else "potatoes" if x < 48 else "beetroots"
            if _hash(x, z, 30) < 0.9:
                put(x, y + 1, z, crop)
    put(32, y + 1, 23, "oak_fence_gate")
    for x, z, name in ((33, 18, "composter"), (34, 18, "barrel"), (53, 18, "hay_block"), (53, 19, "hay_block"), (52, 18, "hay_block")):
        put(x, y + 1, z, name)
    put(52, y + 2, 18, "hay_block")
    rect(44, 33, 53, 38, lambda x, z: (put(x, y, z, "coarse_dirt"), put(x, y + 1, z, ("pumpkin", "melon")[(x + z) % 2]) if _hash(x, z, 31) < 0.4 else None))
    # the lookout tower: stone bricks with battlements, a flag of wool
    for z in range(34, 41):
        for x in range(63, 70):
            edge = x in (63, 69) or z in (34, 40)
            put(x, 78 + (x + z) % 2 if edge else 77, z, "stone_bricks" if edge else "smooth_stone")
    put(66, 82, 37, "red_wool")
    put(67, 82, 37, "white_wool")
    put(63, 80, 34, "torch")
    put(69, 80, 40, "torch")
    # the well and the square: a ring of cobblestone round water, lanterns on walls, a market of carpets
    rect(24, 46, 30, 52, lambda x, z: put(x, y, z, "stone_bricks" if (x + z) % 3 else "mossy_stone_bricks"))
    rect(26, 48, 28, 50, lambda x, z: put(x, y + 1, z, "cobblestone"))
    put(27, y - 2, 49, "gravel")
    put(27, y + 1, 49, "water")
    w.cols[(27, 49)].pop(y, None)
    w.floor[(27, 49)] = y - 2
    for x, z in ((24, 46), (30, 46), (24, 52), (30, 52)):
        put(x, y + 1, z, "cobblestone_wall")
        put(x, y + 2, z, "lantern")
    dyes = ("white", "orange", "magenta", "light_blue", "yellow", "lime", "pink", "gray", "light_gray", "cyan", "purple", "blue", "brown", "green", "red", "black")
    for i, dye in enumerate(dyes):
        put(12 + i % 8, y + 1, 48 + 2 * (i // 8), dye + "_wool")
        put(12 + i % 8, y + 1, 53 + 2 * (i // 8), dye + "_concrete")
        put(12 + i % 8, y + 1, 58 + (i // 8), dye + "_terracotta")
        put(12 + i % 8, y + 1, 60 + (i // 8), dye + "_carpet")
    # a greenhouse: a roof of glass over beds of flowers
    rect(84, 44, 93, 52, lambda x, z: (put(x, y, z, "podzol" if (x + z) % 2 else "grass_block"),
                                       put(x, y + 1, z, ("poppy", "blue_orchid", "allium", "azure_bluet", "red_tulip", "oak_sapling")[(x * 3 + z) % 6]) if (x + z) % 2 else None,
                                       put(x, y + 4, z, "glass" if x not in (84, 93) and z not in (44, 52) else "white_concrete")))
    # a railway east, and a portal beside it
    for x in range(60, 97):
        put(x, y, 16, "gravel")
        put(x, y + 1, 16, "powered_rail" if x % 9 == 0 else "rail")
    rect(70, 10, 73, 10, lambda x, z: put(x, y + 5, z, "obsidian"))
    rect(62, 56, 70, 60, lambda x, z: put(x, y + 1, z, ("quartz_block", "iron_block", "gold_block", "diamond_block", "emerald_block", "lapis_block", "redstone_block", "coal_block", "bone_block")[x - 62]))
    # builds from blocks newer than the texture pack: flat colour with a grain on the map
    for z in range(48, 56):
        for x in range(48, 58):
            edge = x in (48, 57) or z in (48, 55)
            put(x, 67 if edge else 68, z, "deepslate_bricks" if edge else ("cut_copper", "exposed_cut_copper", "weathered_cut_copper", "oxidized_cut_copper")[(x - 49) // 2])
    rect(86, 56, 94, 61, lambda x, z: put(x, y + 1, z, ("bamboo_planks", "cherry_planks", "mangrove_planks", "mud_bricks", "tuff_bricks", "polished_deepslate", "amethyst_block", "sculk", "moss_block")[x - 86]))
    put(40, y - 1, 12, "stone")
    rect(39, 11, 41, 13, lambda x, z: (put(x, y - 1, z, "lava"), w.cols[(x, z)].pop(y, None)))


def nether(radius=6):
    chunks = {}
    for cz in range(-radius, radius):
        for cx in range(-radius, radius):
            if math.hypot(cx + 0.5, cz + 0.5) > radius:
                continue
            extra = {}
            for z in range(16):
                for x in range(16):
                    gx, gz = cx * 16 + x, cz * 16 + z
                    h = int(34 + 16 * _noise(gx, gz, 40, 7))
                    r = _hash(gx, gz, 8)
                    red = _noise(gx, gz, 70, 9) > 0.55
                    extra[(x, 127, z)] = M + "bedrock"
                    if h < 40:
                        extra[(x, 39, z)] = M + "lava"
                        continue
                    extra[(x, h, z)] = M + ("crimson_nylium" if red else "soul_sand" if _noise(gx, gz, 55, 10) > 0.7 else "netherrack" if r > 0.03 else "glowstone")
                    if red and r < 0.06:
                        extra[(x, h + 1, z)] = M + ("crimson_fungus" if r < 0.03 else "crimson_roots")
            chunks[(cx, cz)] = mapworld.chunk(cx, cz, lambda x, z: (127, M + "bedrock"), extra=extra, ypos=0)
    return chunks


def end(radius=5):
    chunks = {}
    for cz in range(-radius, radius):
        for cx in range(-radius, radius):
            def top(x, z, cx=cx, cz=cz):
                gx, gz = cx * 16 + x, cz * 16 + z
                d = math.hypot(gx, gz)
                if d > 62 + 8 * _noise(gx, gz, 20, 11):
                    return None
                for i in range(6):
                    px, pz = int(40 * math.cos(i * math.pi / 3)), int(40 * math.sin(i * math.pi / 3))
                    if math.hypot(gx - px, gz - pz) < 3.2:
                        return 80 + i * 3, M + "obsidian"
                return (62, M + "bedrock") if d < 2.5 else (60, M + "end_stone")
            chunks[(cx, cz)] = mapworld.chunk(cx, cz, top, ypos=0)
    return chunks


def _regions(folder, chunks):
    by = {}
    for (cx, cz), raw in chunks.items():
        by.setdefault((cx >> 5, cz >> 5), {})[(cx & 31, cz & 31)] = raw
    for (rx, rz), part in by.items():
        mapworld.write(os.path.join(folder, "region", f"r.{rx}.{rz}.mca"), mapworld.region(part))


def make(data, name="world", radius=20):
    """Write the world under data/name and return that folder. radius: how far from the village
    the land has been explored, in chunks (20 is about 1,250 chunks)."""
    mapworld.NEW = True
    try:
        w, lim = World(), radius * 16
        ccx, ccz = VILLAGE[0] >> 4, VILLAGE[1] >> 4
        want = [(cx, cz) for cz in range(ccz - radius, ccz + radius) for cx in range(ccx - radius, ccx + radius)
                if math.hypot(cx - ccx + 0.5, cz - ccz + 0.5) <= radius + 2 * _noise(cx, cz, 3, 13)]
        for cx, cz in want:
            for z in range(cz * 16, cz * 16 + 16):
                for x in range(cx * 16, cx * 16 + 16):
                    terrain(w, x, z)
        trees(w, radius + 4)
        if radius >= 4:
            village(w)
        chunks = {}
        for cx, cz in want:
            tops, extra = {}, {}
            for z in range(16):
                for x in range(16):
                    col = w.cols.get((cx * 16 + x, cz * 16 + z))
                    if not col:
                        continue
                    hi = max(col)
                    tops[(x, z)] = (hi, col[hi])
                    for y, block in col.items():
                        if y != hi:
                            extra[(x, y, z)] = block
            chunks[(cx, cz)] = mapworld.chunk(
                cx, cz, lambda x, z: tops.get((x, z)), extra=extra,
                floor=lambda x, z, cx=cx, cz=cz, tops=tops: w.floor.get((cx * 16 + x, cz * 16 + z), tops[(x, z)][0]))
        folder = os.path.join(data, name)
        mapworld.write(os.path.join(folder, "level.dat"), mapworld.level_dat(VILLAGE[0], 65, VILLAGE[1] + 14))
        over = mapworld.dim_folder(folder, "overworld")
        _regions(over, chunks)
        mapworld.write(os.path.join(over, "poi", "r.0.0.mca"), mapworld.region({(4, 0): mapworld.poi(
            [("minecraft:nether_portal", 71 + dx, 65 + dy, 10) for dx in (0, 1) for dy in (0, 1, 2)]
            + [("minecraft:home", 19, 65, 23), ("minecraft:home", 20, 65, 23)])}))
        _regions(mapworld.dim_folder(folder, "the_nether"), nether())
        mapworld.write(os.path.join(mapworld.dim_folder(folder, "the_nether"), "poi", "r.0.0.mca"), mapworld.region({
            (0, 0): mapworld.poi([("minecraft:nether_portal", 9, 50 + dy, 1) for dy in (0, 1, 2)])}))
        _regions(mapworld.dim_folder(folder, "the_end"), end())
        return folder
    finally:
        mapworld.NEW = False


if __name__ == "__main__":
    if len(sys.argv) < 2:
        sys.exit(__doc__)
    print(make(sys.argv[1], radius=int(sys.argv[2]) if len(sys.argv) > 2 else 20))
