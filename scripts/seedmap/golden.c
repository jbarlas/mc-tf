/* golden.c: print reference answers from a NATIVE build of seedmap.c and cubiomes, as JSON.
 *
 * tests/test_seedmap.py runs the same questions through the WebAssembly build and expects the
 * same answers, so a compiler or flag that changed a single biome would fail the tests.
 * Run by scripts/seedmap/make-golden.sh, which writes tests/seedmap_golden.json.
 */
#include <inttypes.h>
#include <stdint.h>
#include <stdio.h>

int sm_setup(int version, uint64_t seed);
int sm_biomes(int dim, int scale, int x, int z, int w, int h);
int sm_structures(int kind, int x0, int z0, int x1, int z1);
int sm_strongholds(int count);
int sm_spawn(void);
int sm_end_gateways(void);
int sm_slime(int cx, int cz, int w, int h);
int sm_biome_name(int version, int id);
int sm_biome_color(int id);
uint8_t *sm_bytes(void);
int32_t *sm_out(void);

static const int64_t SEEDS[] = { 0, 1, -1, 123456789, -4172144997902289642LL, 9223372036854775807LL,
                                 (int64_t) 0x8000000000000000ULL, 601361555LL /* "friendly-llama".hashCode() */ };
static const int VERSIONS[] = { 118, 119, 120, 121 };
static const char *VERSION_ID[] = { "1.18.2", "1.19.4", "1.20.1", "1.21.4" };
static const char *DIM_ID[] = { "nether", "over", "end" };
static const char *KIND_ID[] = { "", "village", "desert_pyramid", "jungle_temple", "swamp_hut", "igloo", "monument", "mansion",
                                 "ruined_portal", "ancient_city", "ruined_portal_nether", "fortress", "bastion", "end_city",
                                 "outpost", "shipwreck", "ocean_ruin", "treasure", "mineshaft", "trail_ruins", "trial_chambers",
                                 "desert_well", "geode", "end_gateway", "end_ship" };
#define KINDS 24

static uint32_t fnv(const uint8_t *p, int n)
{
    uint32_t h = 2166136261u;
    int i;
    for (i = 0; i < n; i++) { h ^= p[i]; h *= 16777619u; }
    return h;
}

static void pairs(int n)
{
    int i;
    printf("[");
    for (i = 0; i < n * 2; i++) printf("%s%d", i ? "," : "", sm_out()[i]);
    printf("]");
}

int main(void)
{
    int first = 1;
    size_t s, v;
    printf("{\"cases\":[\n");
    for (v = 0; v < sizeof VERSIONS / sizeof *VERSIONS; v++) {
        for (s = 0; s < sizeof SEEDS / sizeof *SEEDS; s++) {
            int dim, kind, n, i;
            /* a few seeds per version are enough for the slow parts */
            int full = (s == 1 || s == 4 || (v == 2 && s != 6));
            if (sm_setup(VERSIONS[v], (uint64_t) SEEDS[s]) != 0) return 1;
            printf("%s{\"version\":\"%s\",\"seed\":\"%" PRId64 "\"", first ? "" : ",\n", VERSION_ID[v], SEEDS[s]);
            first = 0;
            printf(",\"biomes\":[");
            for (dim = -1, i = 0; dim <= 1; dim++) {
                static const int AREAS[][5] = { /* scale, x, z, w, h */
                    { 4, -64, -64, 128, 128 }, { 16, -100, 37, 96, 64 }, { 64, -128, -128, 256, 256 },
                    { 1, 1000, -3000, 64, 48 }, { 4, 250000, -250000, 32, 32 }, { 256, -40, -40, 80, 80 } };
                size_t a;
                for (a = 0; a < sizeof AREAS / sizeof *AREAS; a++) {
                    const int *A = AREAS[a];
                    if (A[0] == 256 && dim != 0) continue;
                    if (!full && a != 0 && a != 5) continue;
                    n = sm_biomes(dim, A[0], A[1], A[2], A[3], A[4]);
                    if (n != A[3] * A[4]) return 2;
                    printf("%s{\"dim\":\"%s\",\"scale\":%d,\"x\":%d,\"z\":%d,\"w\":%d,\"h\":%d,\"fnv\":%u,\"first\":[%d,%d,%d,%d]}",
                           i++ ? "," : "", DIM_ID[dim + 1], A[0], A[1], A[2], A[3], A[4], fnv(sm_bytes(), n),
                           sm_bytes()[0], sm_bytes()[1], sm_bytes()[n / 2], sm_bytes()[n - 1]);
                }
            }
            printf("]");
            if (full) {
                printf(",\"structures\":{");
                for (kind = 1; kind <= KINDS; kind++) {
                    /* the kinds decided chunk by chunk are many: a smaller rectangle for those */
                    int dense = kind == 17 || kind == 18 || kind == 21 || kind == 22;
                    n = dense ? sm_structures(kind, -1500, -900, 800, 1400)
                      : kind == 23 ? sm_structures(kind, -2000, -1900, 1900, 2000)
                      : sm_structures(kind, -6000, -5000, 5000, 6000);
                    if (n < 0) return 3;
                    printf("%s\"%s\":", kind > 1 ? "," : "", KIND_ID[kind]);
                    pairs(n);
                }
                printf("}");
                n = sm_strongholds(s == 4 && v == 2 ? 128 : 9);
                if (n < 0) return 4;
                printf(",\"strongholds\":");
                pairs(n);
                if (sm_spawn() != 1) return 5;
                printf(",\"spawn\":");
                pairs(1);
                if (sm_end_gateways() != 20) return 6;
                printf(",\"gateways\":");
                pairs(40);
            }
            n = sm_slime(-40, 25, 64, 48);
            printf(",\"slime\":{\"cx\":-40,\"cz\":25,\"w\":64,\"h\":48,\"fnv\":%u}", fnv(sm_bytes(), n));
            printf("}");
        }
    }
    printf("\n],\"tables\":{");
    for (v = 0; v < sizeof VERSIONS / sizeof *VERSIONS; v++) {
        int id, k = 0;
        printf("%s\"%s\":[", v ? "," : "", VERSION_ID[v]);
        for (id = 0; id < 255; id++) {
            if (sm_biome_name(VERSIONS[v], id) > 0)
                printf("%s[%d,\"%s\",%d]", k++ ? "," : "", id, (const char *) sm_bytes(), sm_biome_color(id));
        }
        printf("]");
    }
    printf("}}\n");
    return 0;
}
