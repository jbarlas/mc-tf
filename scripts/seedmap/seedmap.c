/* seedmap.c: the small C surface of the page's seed-prediction engine.
 *
 * Everything that knows about world generation is cubiomes (https://github.com/Cubitect/cubiomes,
 * MIT, the commit pinned in scripts/build-seedmap-wasm.sh). This file only narrows it to the few
 * calls the page needs and checks every argument, so the JavaScript side (functions/static/seedmap/
 * engine.js) never touches a cubiomes struct. Built to WebAssembly by scripts/build-seedmap-wasm.sh.
 *
 * One world at a time: sm_setup(version, seed) picks it, every other call answers for that world.
 * Results come back in two fixed buffers inside the module's memory, sm_bytes() and sm_out().
 * A call returns a count (>= 0) or a negative number for a refused argument. Nothing here reads a
 * file, a clock or the network.
 */
#include "generator.h"
#include "finders.h"
#include "util.h"

#include <stdint.h>
#include <stdlib.h>
#include <string.h>

#define EXPORT __attribute__((used, visibility("default")))

#define SM_ABI 2
#define SM_MAX_SIDE 256             /* a biome or slime area is at most 256 x 256 cells */
#define SM_MAX_OUT 4096             /* positions returned by one call */
#define SM_MAX_COORD 30000000       /* the game's own world border, in blocks */
#define SM_STRONGHOLDS 128

enum { SM_BAD_ARG = -1, SM_NO_WORLD = -2, SM_TOO_MANY = -3, SM_FAILED = -4 };

/* Structure kinds, as the page numbers them. Order is part of the ABI: add at the end. */
enum {
    SM_VILLAGE = 1, SM_DESERT_PYRAMID, SM_JUNGLE_TEMPLE, SM_SWAMP_HUT, SM_IGLOO, SM_MONUMENT,
    SM_MANSION, SM_RUINED_PORTAL, SM_ANCIENT_CITY, SM_RUINED_PORTAL_NETHER, SM_FORTRESS,
    SM_BASTION, SM_END_CITY,
    SM_OUTPOST, SM_SHIPWRECK, SM_OCEAN_RUIN, SM_TREASURE, SM_MINESHAFT, SM_TRAIL_RUINS,
    SM_TRIAL_CHAMBERS, SM_DESERT_WELL, SM_GEODE, SM_END_GATEWAY, SM_END_SHIP, SM_KINDS
};
static const int KIND_TYPE[SM_KINDS] = {
    -1, Village, Desert_Pyramid, Jungle_Temple, Swamp_Hut, Igloo, Monument, Mansion, Ruined_Portal,
    Ancient_City, Ruined_Portal_N, Fortress, Bastion, End_City,
    Outpost, Shipwreck, Ocean_Ruin, Treasure, Mineshaft, Trail_Ruins,
    Trial_Chambers, Desert_Well, Geode, End_Gateway, End_City /* the ship is a piece of a city */
};
#define SM_MAX_CHUNKS 65536         /* chunks looked at in one call, for kinds placed chunk by chunk */

static Generator gen[3];            /* nether, overworld, end: index dim + 1 */
static int gen_ready[3];
static int world_mc;                /* 0: no world yet */
static uint64_t world_seed;

static SurfaceNoise end_surface;
static int end_surface_ready;

static int *cache;
static size_t cache_len;
static uint8_t bytes[SM_MAX_SIDE * SM_MAX_SIDE];
static int32_t out[SM_MAX_OUT * 2];

static StrongholdIter sh_iter;
static int32_t sh_pos[SM_STRONGHOLDS * 2];
static int sh_done, sh_total;

static Piece city_pieces[END_CITY_PIECES_MAX];
static EndNoise end_noise;
static int end_noise_ready;

static unsigned char colors[256][3];
static int colors_ready;

static int mc_of(int version)
{
    switch (version) {
    case 118: return MC_1_18;       /* 1.18.2 */
    case 119: return MC_1_19;       /* 1.19.4 */
    case 120: return MC_1_20;       /* 1.20 to 1.20.6 */
    case 121: return MC_1_21;       /* 1.21.4 */
    default: return 0;
    }
}

static Generator *generator(int dim)
{
    int i = dim + 1;
    if (!world_mc || dim < -1 || dim > 1)
        return NULL;
    if (!gen_ready[i]) {
        setupGenerator(&gen[i], world_mc, 0);
        applySeed(&gen[i], dim, world_seed);
        gen_ready[i] = 1;
    }
    return &gen[i];
}

EXPORT int sm_abi(void) { return SM_ABI; }
EXPORT uint8_t *sm_bytes(void) { return bytes; }
EXPORT int32_t *sm_out(void) { return out; }

/* Pick the world every later call answers for. version: 118, 119, 120 or 121. */
EXPORT int sm_setup(int version, uint64_t seed)
{
    int mc = mc_of(version);
    if (!mc)
        return SM_BAD_ARG;
    if (mc == world_mc && seed == world_seed)
        return 0;
    world_mc = mc;
    world_seed = seed;
    gen_ready[0] = gen_ready[1] = gen_ready[2] = 0;
    end_surface_ready = 0;
    end_noise_ready = 0;
    sh_done = sh_total = 0;
    return 0;
}

/* Biome ids for a w x h area into sm_bytes(), row by row (north to south), one byte each;
 * 255 means "none". x and z are the north-west corner in units of `scale` blocks.
 * scale: 1, 4, 16 or 64 everywhere, and 256 in the Overworld. The Overworld is sampled high
 * above the ground, so cave biomes never show. Returns w * h. */
EXPORT int sm_biomes(int dim, int scale, int x, int z, int w, int h)
{
    Generator *g = generator(dim);
    Range r;
    size_t need;
    int i, n, limit;

    if (!g)
        return world_mc ? SM_BAD_ARG : SM_NO_WORLD;
    if (scale != 1 && scale != 4 && scale != 16 && scale != 64 && !(scale == 256 && dim == 0))
        return SM_BAD_ARG;
    if (w < 1 || h < 1 || w > SM_MAX_SIDE || h > SM_MAX_SIDE)
        return SM_BAD_ARG;
    limit = SM_MAX_COORD / scale + SM_MAX_SIDE;
    if (x < -limit || z < -limit || x > limit || z > limit)
        return SM_BAD_ARG;

    r.scale = scale;
    r.x = x; r.z = z; r.sx = w; r.sz = h;
    r.y = dim == 0 ? (scale == 1 ? 256 : 64) : 0;
    r.sy = 1;
    need = getMinCacheSize(g, scale, w, 1, h);
    if (need > cache_len) {
        int *bigger = (int *) realloc(cache, need * sizeof(int));
        if (!bigger)
            return SM_FAILED;
        cache = bigger;
        cache_len = need;
    }
    if (genBiomes(g, cache, r) != 0)
        return SM_FAILED;
    n = w * h;
    for (i = 0; i < n; i++)
        bytes[i] = (cache[i] >= 0 && cache[i] < 255) ? (uint8_t) cache[i] : 255;
    return n;
}

static int64_t floor_div(int64_t a, int64_t b)
{
    int64_t q = a / b;
    return (a % b != 0 && (a < 0) != (b < 0)) ? q - 1 : q;
}

/* Where structures of one kind are predicted inside the block rectangle [x0, x1] x [z0, z1]
 * (inclusive). Writes x, z pairs to sm_out() and returns how many. The position is the one
 * cubiomes reports for the structure's start. A kind that does not exist in this version or
 * belongs to another dimension gives 0. SM_TOO_MANY: ask for a smaller rectangle.
 * Mineshafts, buried treasure, desert wells, geodes and End gateways are decided chunk by chunk.
 * A mineshaft is reported at the middle of its chunk (cubiomes knows only the chunk); buried
 * treasure at block 9, 9 of its chunk, where the chest is. SM_END_SHIP gives the middle of the
 * ship itself, for each End city that has one. */
EXPORT int sm_structures(int kind, int x0, int z0, int x1, int z1)
{
    StructureConfig sc;
    Generator *g;
    int type, n = 0;
    int64_t region, rx, rz, rx0, rx1, rz0, rz1;

    if (!world_mc)
        return SM_NO_WORLD;
    if (kind < 1 || kind >= SM_KINDS)
        return SM_BAD_ARG;
    if (x0 > x1 || z0 > z1 || x0 < -SM_MAX_COORD || z0 < -SM_MAX_COORD || x1 > SM_MAX_COORD || z1 > SM_MAX_COORD)
        return SM_BAD_ARG;
    type = KIND_TYPE[kind];
    if (!getStructureConfig(type, world_mc, &sc) || sc.regionSize < 1)
        return 0;
    g = generator(sc.dim);
    if (!g)
        return 0;

    region = (int64_t) sc.regionSize * 16;
    rx0 = floor_div(x0, region); rx1 = floor_div(x1, region);
    rz0 = floor_div(z0, region); rz1 = floor_div(z1, region);
    if ((rx1 - rx0 + 1) * (rz1 - rz0 + 1) > (sc.regionSize == 1 ? SM_MAX_CHUNKS : SM_MAX_OUT))
        return SM_TOO_MANY;

    if (type == Mineshaft) {
        n = getMineshafts(world_mc, world_seed, (int) rx0, (int) rz0, (int) rx1, (int) rz1, (Pos *) out, SM_MAX_OUT);
        if (n > SM_MAX_OUT)
            return SM_TOO_MANY;
        for (rx = 0; rx < n * 2; rx++)
            out[rx] += 8;
        return n;
    }
    if (type == End_City && !end_surface_ready) {
        initSurfaceNoise(&end_surface, DIM_END, world_seed);
        end_surface_ready = 1;
    }
    for (rz = rz0; rz <= rz1; rz++) {
        for (rx = rx0; rx <= rx1; rx++) {
            Pos p;
            if (!getStructurePos(type, world_mc, world_seed, (int) rx, (int) rz, &p))
                continue;
            if (p.x < x0 || p.x > x1 || p.z < z0 || p.z > z1)
                continue;
            if (!isViableStructurePos(type, g, p.x, p.z, 0))
                continue;
            if (sc.dim == DIM_OVERWORLD && !isViableStructureTerrain(type, g, p.x, p.z))
                continue;
            if (type == End_City && !isViableEndCityTerrain(g, &end_surface, p.x, p.z))
                continue;
            if (kind == SM_END_SHIP) {
                int i, pieces = getEndCityPieces(city_pieces, world_seed, p.x >> 4, p.z >> 4);
                for (i = 0; i < pieces && city_pieces[i].type != END_SHIP; i++)
                    ;
                if (i >= pieces)
                    continue;
                /* the middle of the ship's bounding box: its own position is one corner of it */
                p.x = (int) floor_div((int64_t) city_pieces[i].bb0.x + city_pieces[i].bb1.x, 2);
                p.z = (int) floor_div((int64_t) city_pieces[i].bb0.z + city_pieces[i].bb1.z, 2);
            }
            if (n >= SM_MAX_OUT)
                return SM_TOO_MANY;
            out[n * 2] = p.x;
            out[n * 2 + 1] = p.z;
            n++;
        }
    }
    return n;
}

/* The first `count` strongholds (1 to 128), nearest ring first, as x, z pairs in sm_out().
 * Work already done for this world is kept, so asking for 3 and then for 9 costs 9 in all.
 * Returns how many were written: fewer than asked if the world has fewer. */
EXPORT int sm_strongholds(int count)
{
    Generator *g = generator(0);
    if (!g)
        return SM_NO_WORLD;
    if (count < 1 || count > SM_STRONGHOLDS)
        return SM_BAD_ARG;
    if (!sh_total) {
        initFirstStronghold(&sh_iter, world_mc, world_seed);
        sh_total = SM_STRONGHOLDS;
        sh_done = 0;
    }
    while (sh_done < count && sh_done < sh_total) {
        int left = nextStronghold(&sh_iter, g);
        sh_pos[sh_done * 2] = sh_iter.pos.x;
        sh_pos[sh_done * 2 + 1] = sh_iter.pos.z;
        sh_done++;
        if (left <= 0)
            sh_total = sh_done;
    }
    if (count > sh_done)
        count = sh_done;
    memcpy(out, sh_pos, (size_t) count * 2 * sizeof(int32_t));
    return count;
}

/* The world spawn point, as x, z in sm_out(). Returns 1. The game looks for grass near here, which
 * is not modelled, so the real spot can be some blocks away. */
EXPORT int sm_spawn(void)
{
    Generator *g = generator(0);
    Pos p;
    if (!g)
        return SM_NO_WORLD;
    p = getSpawn(g);
    out[0] = p.x;
    out[1] = p.z;
    return 1;
}

/* The twenty End gateways that appear around the main island, one per dragon killed, in the order
 * the game makes them, each followed by where it sends you: x, z, exit x, exit z. Returns 20. */
EXPORT int sm_end_gateways(void)
{
    Pos src[20];
    int i;
    if (!generator(1))
        return SM_NO_WORLD;
    if (!end_surface_ready) {
        initSurfaceNoise(&end_surface, DIM_END, world_seed);
        end_surface_ready = 1;
    }
    if (!end_noise_ready) {
        setEndSeed(&end_noise, world_mc, world_seed);
        end_noise_ready = 1;
    }
    getFixedEndGateways(world_mc, world_seed, src);
    for (i = 0; i < 20; i++) {
        Pos dst = getLinkedGatewayPos(&end_noise, &end_surface, world_seed, src[i]);
        out[i * 4] = src[i].x;
        out[i * 4 + 1] = src[i].z;
        out[i * 4 + 2] = dst.x;
        out[i * 4 + 3] = dst.z;
    }
    return 20;
}

/* Slime chunks for a w x h area of chunks into sm_bytes(): 1 or 0 each, row by row.
 * cx and cz are the north-west chunk. Overworld only, by definition. Returns w * h. */
EXPORT int sm_slime(int cx, int cz, int w, int h)
{
    int i, j, limit = SM_MAX_COORD / 16 + SM_MAX_SIDE;
    if (!world_mc)
        return SM_NO_WORLD;
    if (w < 1 || h < 1 || w > SM_MAX_SIDE || h > SM_MAX_SIDE)
        return SM_BAD_ARG;
    if (cx < -limit || cz < -limit || cx > limit || cz > limit)
        return SM_BAD_ARG;
    for (j = 0; j < h; j++)
        for (i = 0; i < w; i++)
            bytes[j * w + i] = (uint8_t) (isSlimeChunk(world_seed, cx + i, cz + j) ? 1 : 0);
    return w * h;
}

/* The name of a biome id in a version ("snowy_plains"), copied to sm_bytes() with its
 * terminating zero. Returns its length, or 0 if that version has no such biome. */
EXPORT int sm_biome_name(int version, int id)
{
    int mc = mc_of(version);
    const char *name;
    size_t len;
    if (!mc || id < 0 || id > 254)
        return SM_BAD_ARG;
    name = biome2str(mc, id);
    if (!name)
        return 0;
    len = strlen(name);
    if (len == 0 || len > 63)
        return 0;
    memcpy(bytes, name, len + 1);
    return (int) len;
}

/* The map colour cubiomes uses for a biome id, as 0xRRGGBB. */
EXPORT int sm_biome_color(int id)
{
    if (id < 0 || id > 254)
        return SM_BAD_ARG;
    if (!colors_ready) {
        initBiomeColors(colors);
        colors_ready = 1;
    }
    return (colors[id][0] << 16) | (colors[id][1] << 8) | colors[id][2];
}
