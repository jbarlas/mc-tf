/* The seed-prediction engine: what a seed and a game version say about a world.
 *
 * It answers four questions, all by vanilla rules: which biome is where, where structures are
 * predicted, where the strongholds are, and which chunks are slime chunks. The answers come
 * from cubiomes (MIT, Copyright (c) 2020 Cubitect; LICENSE-cubiomes.txt beside this file), built
 * to cubiomes.wasm by scripts/build-seedmap-wasm.sh. This file is the only thing that talks to
 * that module.
 *
 * It is pure computation. It is handed the module's bytes and a seed; it makes no request,
 * reads no storage and keeps nothing but the last world it was asked about. It runs the same
 * in a worker (worker.js), on the page, and under node (the tests).
 *
 *   const engine = await SeedEngine.create(wasmBytes);
 *   const seed = SeedEngine.parseSeed("friendly-llama");            // BigInt, as the game reads it
 *   engine.biomes({ seed, version: "1.20.1", dim: "over", scale: 4, x: -64, z: -64, w: 128, h: 128 });
 *   engine.structures({ seed, version: "1.20.1", kind: "village", x0: -2000, z0: -2000, x1: 2000, z1: 2000 });
 *   engine.strongholds({ seed, version: "1.20.1", count: 3 });
 *   engine.slime({ seed, version: "1.20.1", cx: -8, cz: -8, w: 16, h: 16 });
 *   engine.biomeTable("1.20.1");
 *
 * Every call names its seed and version, so nothing depends on call order. Bad arguments throw
 * a RangeError before anything is computed.
 */
(function (root) {
  "use strict";

  const ABI = 2;
  // What the page offers. `code` is what seedmap.c takes; `since` is the first of these versions a layer exists in.
  const VERSIONS = [
    { id: "1.21.4", code: 121 },
    { id: "1.20.1", code: 120 },
    { id: "1.19.4", code: 119 },
    { id: "1.18.2", code: 118 }
  ];
  const DIMS = { over: 0, nether: -1, end: 1 };
  // The numbers are seedmap.c's SM_* kinds. dim: where it generates. since: first version code that has it.
  // each: "chunk" for the kinds the game decides chunk by chunk (many, so ask for small rectangles).
  const KINDS = {
    village: { n: 1, dim: "over", name: "Village" },
    desert_pyramid: { n: 2, dim: "over", name: "Desert pyramid" },
    jungle_temple: { n: 3, dim: "over", name: "Jungle temple" },
    swamp_hut: { n: 4, dim: "over", name: "Swamp hut" },
    igloo: { n: 5, dim: "over", name: "Igloo" },
    monument: { n: 6, dim: "over", name: "Ocean monument" },
    mansion: { n: 7, dim: "over", name: "Woodland mansion" },
    ruined_portal: { n: 8, dim: "over", name: "Ruined portal" },
    ancient_city: { n: 9, dim: "over", name: "Ancient city", since: 119 },
    ruined_portal_nether: { n: 10, dim: "nether", name: "Ruined portal" },
    fortress: { n: 11, dim: "nether", name: "Nether fortress" },
    bastion: { n: 12, dim: "nether", name: "Bastion remnant" },
    end_city: { n: 13, dim: "end", name: "End city" },
    outpost: { n: 14, dim: "over", name: "Pillager outpost" },
    shipwreck: { n: 15, dim: "over", name: "Shipwreck" },
    ocean_ruin: { n: 16, dim: "over", name: "Ocean ruin" },
    treasure: { n: 17, dim: "over", name: "Buried treasure", each: "chunk" },
    mineshaft: { n: 18, dim: "over", name: "Mineshaft", each: "chunk" },
    trail_ruins: { n: 19, dim: "over", name: "Trail ruins", since: 120 },
    trial_chambers: { n: 20, dim: "over", name: "Trial chambers", since: 121 },
    desert_well: { n: 21, dim: "over", name: "Desert well", each: "chunk" },
    geode: { n: 22, dim: "over", name: "Amethyst geode", each: "chunk" },
    end_gateway: { n: 23, dim: "end", name: "End gateway", each: "chunk" },
    end_ship: { n: 24, dim: "end", name: "End ship" }
  };
  const NETHER_BIOMES = { nether_wastes: 1, soul_sand_valley: 1, crimson_forest: 1, warped_forest: 1, basalt_deltas: 1 };
  // Biomes the map can show and find: not the cave ones (the map looks at the surface), and each
  // only from the version that added it.
  const CAVE_BIOMES = { dripstone_caves: 1, lush_caves: 1, deep_dark: 1 };
  const BIOME_SINCE = { mangrove_swamp: 119, deep_dark: 119, cherry_grove: 120, pale_garden: 121 };
  const END_BIOMES = { the_end: 1, end_highlands: 1, end_midlands: 1, end_barrens: 1, small_end_islands: 1 };
  const SCALES = [1, 4, 16, 64, 256];
  // Map colours in the page's own muted style (design/map-layers), by biome name. A biome that is
  // not listed keeps the colour cubiomes gives it.
  const PALETTE = {
    ocean: "26366e", deep_ocean: "1c2856", warm_ocean: "2f6aa6", lukewarm_ocean: "2b5a98", cold_ocean: "2a467c", frozen_ocean: "8ea4cc",
    deep_warm_ocean: "25558a", deep_lukewarm_ocean: "20467a", deep_cold_ocean: "1f3460", deep_frozen_ocean: "6f86b4",
    river: "3a5696", frozen_river: "9db4dc",
    plains: "7da35a", sunflower_plains: "93b45e", meadow: "86b56a", cherry_grove: "dc9ab6", pale_garden: "8a8f8c",
    forest: "3d6b2f", flower_forest: "56904c", birch_forest: "5c8f4f", old_growth_birch_forest: "6e9c5e", dark_forest: "2c4a22",
    taiga: "4e7a66", snowy_taiga: "7fa39a", old_growth_pine_taiga: "5a6e4c", old_growth_spruce_taiga: "4a6654", grove: "a9c4be",
    swamp: "4c5b3a", mangrove_swamp: "3f7a5c",
    jungle: "3f8a1e", sparse_jungle: "629a32", bamboo_jungle: "6fa322",
    desert: "cdbf7e", beach: "e3d7a0", snowy_beach: "ece6cf", stony_shore: "8d8d8d",
    savanna: "a9a04e", savanna_plateau: "98905a", windswept_savanna: "bab064",
    badlands: "c0602c", wooded_badlands: "a8763f", eroded_badlands: "d9783f",
    windswept_hills: "6f7a6f", windswept_gravelly_hills: "8a8a86", windswept_forest: "587058",
    snowy_plains: "e2e8ec", ice_spikes: "b9dcea", snowy_slopes: "cfd6dc", frozen_peaks: "b4bfd6", jagged_peaks: "dfe3e6", stony_peaks: "9a9a94",
    mushroom_fields: "a678a6", dripstone_caves: "6b4a2a", lush_caves: "4a6a1e", deep_dark: "0c2a33",
    nether_wastes: "6e2a2a", soul_sand_valley: "4a3a2e", crimson_forest: "8f2f3a", warped_forest: "2a7a72", basalt_deltas: "5a565c",
    the_end: "d6d39a", end_highlands: "d6d39a", end_midlands: "c2bf8a", end_barrens: "8f8d74", small_end_islands: "2a2640", the_void: "0e0b1a"
  };
  const MAX_SIDE = 256, MAX_COORD = 30000000, MAX_STRONGHOLDS = 128, MAX_POSITIONS = 20000;
  const ERRORS = { "-1": "bad argument", "-2": "no world", "-3": "too many", "-4": "generation failed" };

  /* A seed as the game reads the box: blank means "pick one for me" (null here); a whole number
     that fits in 64 bits is that number; anything else is hashed the way Java hashes a string. */
  function parseSeed(text) {
    // Java's String.trim(): everything up to and including a space, and nothing else (a no-break space stays)
    text = String(text == null ? "" : text).replace(/^[\u0000-\u0020]+|[\u0000-\u0020]+$/g, "");
    if (!text) return null;
    // Java's Long.parseLong(): a sign, then digits of any script (never a surrogate pair), any number of leading zeros
    if (/^[+-]?\p{Nd}+$/u.test(text) && !/[\ud800-\udfff]/.test(text)) {
      const signed = text[0] === "+" || text[0] === "-";
      let digits = "";
      for (let i = signed ? 1 : 0; i < text.length; i++) digits += digitValue(text.charCodeAt(i));
      digits = digits.replace(/^0+(?=.)/, "");
      if (digits.length <= 19) {
        const n = text[0] === "-" ? -BigInt(digits) : BigInt(digits);
        if (n >= -(1n << 63n) && n < (1n << 63n)) return n;
      }
    }
    let h = 0;
    for (let i = 0; i < text.length; i++) h = (Math.imul(h, 31) + text.charCodeAt(i)) | 0;
    return BigInt(h);
  }

  /* The value of a decimal digit in any script: such digits sit in runs of ten, zero first. */
  function digitValue(code) {
    if (code >= 48 && code <= 57) return code - 48;
    let k = 0;
    while (k < 9 && /\p{Nd}/u.test(String.fromCharCode(code - k - 1))) k++;
    return k;
  }

  function versionCode(id) {
    for (let i = 0; i < VERSIONS.length; i++) if (VERSIONS[i].id === id) return VERSIONS[i].code;
    throw new RangeError("unknown version");
  }
  function int(v, lo, hi, what) {
    if (typeof v !== "number" || !Number.isInteger(v) || v < lo || v > hi) throw new RangeError("bad " + what);
    return v;
  }
  function seed64(v) {
    if (typeof v !== "bigint" || v < -(1n << 63n) || v >= (1n << 63n)) throw new RangeError("bad seed");
    return v;
  }
  function prettyName(key) { const s = key.replace(/_/g, " "); return s.charAt(0).toUpperCase() + s.slice(1); }

  /* wasmSource: the module's bytes (ArrayBuffer or typed array) or a compiled WebAssembly.Module. */
  async function create(wasmSource) {
    let memory = null;
    const wasi = {
      // The C library's printf, for cubiomes' "should never happen" messages. Swallowed: say all of it was written.
      fd_write: function (fd, iov, n, written) {
        const v = new DataView(memory.buffer); let total = 0;
        for (let i = 0; i < n; i++) total += v.getUint32(iov + i * 8 + 4, true);
        v.setUint32(written, total, true); return 0;
      },
      fd_close: function () { return 0; },
      fd_seek: function () { return 70; },
      proc_exit: function (code) { throw new Error("engine stopped (" + code + ")"); }
    };
    const imports = { wasi_snapshot_preview1: wasi, env: { emscripten_notify_memory_growth: function () {} } };
    const module = wasmSource instanceof WebAssembly.Module ? wasmSource : await WebAssembly.compile(wasmSource);
    const x = (await WebAssembly.instantiate(module, imports)).exports;
    memory = x.memory;
    if (x._initialize) x._initialize();
    if (x.sm_abi() !== ABI) throw new Error("engine and module do not match");
    const bytesAt = x.sm_bytes(), outAt = x.sm_out();
    const tables = {};

    function check(n) { if (n < 0) throw new RangeError("engine: " + (ERRORS[n] || n)); return n; }
    function world(a) { const code = versionCode(a.version); check(x.sm_setup(code, seed64(a.seed))); return code; }
    function bytes(n) { return new Uint8Array(memory.buffer, bytesAt, n).slice(); }
    function pairs(n) { return new Int32Array(memory.buffer, outAt, n * 2).slice(); }
    function dimOf(d) { if (!Object.prototype.hasOwnProperty.call(DIMS, d)) throw new RangeError("bad dimension"); return DIMS[d]; }

    /* Biome ids, one byte per cell, rows north to south; 255 is "none". x, z: north-west corner in
       units of `scale` blocks. scale: 1, 4, 16, 64, and 256 in the Overworld only. Up to 256 x 256. */
    function biomes(a) {
      world(a);
      const dim = dimOf(a.dim);
      if (SCALES.indexOf(a.scale) < 0 || (a.scale === 256 && dim !== 0)) throw new RangeError("bad scale");
      const lim = Math.floor(MAX_COORD / a.scale);
      const n = check(x.sm_biomes(dim, a.scale, int(a.x, -lim, lim, "x"), int(a.z, -lim, lim, "z"),
        int(a.w, 1, MAX_SIDE, "w"), int(a.h, 1, MAX_SIDE, "h")));
      return bytes(n);
    }

    /* Predicted starts of one kind of structure inside a block rectangle (edges included), as
       [x, z, x, z, ...]. Empty when that version or dimension has no such structure. */
    function structures(a) {
      const code = world(a);
      if (!Object.prototype.hasOwnProperty.call(KINDS, a.kind)) throw new RangeError("bad kind");
      const k = KINDS[a.kind];
      const x0 = int(a.x0, -MAX_COORD, MAX_COORD, "x0"), z0 = int(a.z0, -MAX_COORD, MAX_COORD, "z0");
      const x1 = int(a.x1, x0, MAX_COORD, "x1"), z1 = int(a.z1, z0, MAX_COORD, "z1");
      if (k.since && code < k.since) return new Int32Array(0);
      const found = [];
      (function area(ax0, az0, ax1, az1) {
        const n = x.sm_structures(k.n, ax0, az0, ax1, az1);
        if (n === -3) {                                    // too many regions for one call: quarter it
          const mx = Math.floor((ax0 + ax1) / 2), mz = Math.floor((az0 + az1) / 2);
          if (ax0 === ax1 && az0 === az1) throw new RangeError("engine: too many");
          area(ax0, az0, mx, mz); if (mx < ax1) area(mx + 1, az0, ax1, mz);
          if (mz < az1) { area(ax0, mz + 1, mx, az1); if (mx < ax1) area(mx + 1, mz + 1, ax1, az1); }
          return;
        }
        check(n);
        if (found.length + n * 2 > MAX_POSITIONS * 2) throw new RangeError("engine: too many");
        const p = new Int32Array(memory.buffer, outAt, n * 2);
        for (let i = 0; i < n * 2; i++) found.push(p[i]);
      })(x0, z0, x1, z1);
      return Int32Array.from(found);
    }

    /* The first `count` strongholds (1 to 128) as [x, z, ...], innermost ring first. */
    function strongholds(a) {
      world(a);
      return pairs(check(x.sm_strongholds(int(a.count, 1, MAX_STRONGHOLDS, "count"))));
    }

    /* 1 for a slime chunk, 0 for not; w x h chunks from chunk (cx, cz), rows north to south. */
    function slime(a) {
      world(a);
      const lim = Math.floor(MAX_COORD / 16);
      return bytes(check(x.sm_slime(int(a.cx, -lim, lim, "cx"), int(a.cz, -lim, lim, "cz"),
        int(a.w, 1, MAX_SIDE, "w"), int(a.h, 1, MAX_SIDE, "h"))));
    }

    /* The world spawn point as [x, z]. The game then looks for grass nearby, which is not modelled:
       the real spot can be some blocks off. */
    function spawn(a) {
      world(a);
      return pairs(check(x.sm_spawn()));
    }

    /* The twenty gateways around the End's main island, in the order dragon kills make them, each
       with where it leads: [x, z, exitX, exitZ, ...]. */
    function endGateways(a) {
      world(a);
      return new Int32Array(memory.buffer, outAt, check(x.sm_end_gateways()) * 4).slice();
    }

    /* The nearest structure of one kind to a point: [x, z], or an empty array when there is none
       within reach (about 100,000 blocks; 12,000 for the chunk-by-chunk kinds). kind may also be
       "stronghold". Rings of land around the point are searched until nothing nearer can exist. */
    function nearestStructure(a) {
      world(a);
      const px = int(a.x, -MAX_COORD, MAX_COORD, "x"), pz = int(a.z, -MAX_COORD, MAX_COORD, "z");
      let best = null, bd = Infinity;
      function take(list) {
        for (let i = 0; i < list.length; i += 2) {
          const d = Math.hypot(list[i] - px, list[i + 1] - pz);
          if (d < bd) { bd = d; best = [list[i], list[i + 1]]; }
        }
      }
      if (a.kind === "stronghold") { take(strongholds({ seed: a.seed, version: a.version, count: MAX_STRONGHOLDS })); return Int32Array.from(best || []); }
      if (!Object.prototype.hasOwnProperty.call(KINDS, a.kind)) throw new RangeError("bad kind");
      const dense = KINDS[a.kind].each === "chunk", B = dense ? 512 : 2048, rings = dense ? 24 : 48;
      const bx = Math.floor(px / B), bz = Math.floor(pz / B);
      function strip(cx0, cz0, cx1, cz1) {                 // cells, edges included
        const x0 = Math.max(cx0 * B, -MAX_COORD), z0 = Math.max(cz0 * B, -MAX_COORD);
        const x1 = Math.min(cx1 * B + B - 1, MAX_COORD), z1 = Math.min(cz1 * B + B - 1, MAX_COORD);
        if (x0 <= x1 && z0 <= z1) take(structures({ seed: a.seed, version: a.version, kind: a.kind, x0: x0, z0: z0, x1: x1, z1: z1 }));
      }
      for (let r = 0; r <= rings; r++) {
        if (r === 0) strip(bx, bz, bx, bz);
        else {
          strip(bx - r, bz - r, bx + r, bz - r); strip(bx - r, bz + r, bx + r, bz + r);
          strip(bx - r, bz - r + 1, bx - r, bz + r - 1); strip(bx + r, bz - r + 1, bx + r, bz + r - 1);
        }
        if (bd <= r * B) break;                            // everything not yet looked at is at least r cells away
      }
      return Int32Array.from(best || []);
    }

    /* The nearest place a biome is found to a point: [x, z] of a spot inside it, or empty when there
       is none within about 50,000 blocks. Looked for closely nearby and more coarsely further out,
       so a patch smaller than 64 blocks, far away, can be missed. biome: an id from biomeTable(). */
    function nearestBiome(a) {
      world(a); dimOf(a.dim);
      const id = int(a.biome, 0, 254, "biome");
      const px = int(a.x, -MAX_COORD, MAX_COORD, "x"), pz = int(a.z, -MAX_COORD, MAX_COORD, "z");
      let best = null, bd = Infinity;
      function tile(scale, tx, tz, side) {                 // cells from (tx, tz), in units of scale
        const lim = Math.floor(MAX_COORD / scale) - side;
        if (tx < -lim || tz < -lim || tx > lim || tz > lim) return;
        const ids = biomes({ seed: a.seed, version: a.version, dim: a.dim, scale: scale, x: tx, z: tz, w: side, h: side });
        for (let i = 0; i < ids.length; i++) {
          if (ids[i] !== id) continue;
          // a cell is judged by the 4 x 4 blocks at its middle: answer with a block inside those
          const off = scale > 4 ? scale >> 1 : 2, cx = (tx + i % side) * scale + off, cz = (tz + Math.floor(i / side)) * scale + off;
          const d = Math.hypot(cx - px, cz - pz);
          if (d < bd) { bd = d; best = [cx, cz]; }
        }
      }
      tile(4, Math.floor(px / 4) - 128, Math.floor(pz / 4) - 128, 256);                    // 512 blocks every way, closely
      if (bd <= 512) return Int32Array.from(best);
      tile(16, Math.floor(px / 16) - 128, Math.floor(pz / 16) - 128, 256);                 // 2,048 blocks every way
      if (bd <= 2048) return settle();
      const side = 128, B = side * 64, bx = Math.floor(px / B), bz = Math.floor(pz / B);
      for (let r = 0; r <= 6; r++) {
        for (let dz = -r; dz <= r; dz++) for (let dx = -r; dx <= r; dx++) {
          if (Math.max(Math.abs(dx), Math.abs(dz)) === r) tile(64, (bx + dx) * side, (bz + dz) * side, side);
        }
        if (bd <= r * B) break;
      }
      if (best && bd > 2048) {                              // sharpen a far find: the nearest edge of that patch
        const far = best; best = null; bd = Infinity;
        tile(16, Math.floor(far[0] / 16) - 64, Math.floor(far[1] / 16) - 64, 128);
        if (!best) best = far;
      }
      return settle();
      /* A coarse look and a close look can disagree at the edge of a patch. The map is drawn from
         the close one, so finish on a spot the close look agrees with: the one nearest the find. */
      function settle() {
        if (!best) return new Int32Array(0);
        const coarse = best, ids = biomes({ seed: a.seed, version: a.version, dim: a.dim, scale: 4,
          x: Math.floor(coarse[0] / 4) - 32, z: Math.floor(coarse[1] / 4) - 32, w: 64, h: 64 });
        let d = Infinity;
        for (let i = 0; i < ids.length; i++) {
          if (ids[i] !== id) continue;
          const cx = (Math.floor(coarse[0] / 4) - 32 + i % 64) * 4 + 2, cz = (Math.floor(coarse[1] / 4) - 32 + (i >> 6)) * 4 + 2;
          const far = Math.hypot(cx - coarse[0], cz - coarse[1]);
          if (far < d) { d = far; best = [cx, cz]; }
        }
        return Int32Array.from(best);
      }
    }

    /* Every biome a version has: [{ id, key: "snowy_plains", name: "Snowy plains", color: [r, g, b],
       cubiomes: 0xRRGGBB (the colour cubiomes itself uses), dim: "over" | "nether" | "end" }]. */
    function biomeTable(version) {
      const code = versionCode(version);
      if (tables[code]) return tables[code];
      const list = [], td = typeof TextDecoder === "function" ? new TextDecoder() : null;
      for (let id = 0; id < 255; id++) {
        const len = check(x.sm_biome_name(code, id));
        if (!len) continue;
        const raw = new Uint8Array(memory.buffer, bytesAt, len);
        const key = td ? td.decode(raw.slice()) : String.fromCharCode.apply(null, raw);
        if (!/^[a-z0-9_]{1,63}$/.test(key)) continue;
        const theirs = check(x.sm_biome_color(id));
        const c = Object.prototype.hasOwnProperty.call(PALETTE, key) ? parseInt(PALETTE[key], 16) : theirs;
        list.push({ id: id, key: key, name: prettyName(key), color: [(c >> 16) & 255, (c >> 8) & 255, c & 255], cubiomes: theirs,
          dim: NETHER_BIOMES[key] ? "nether" : END_BIOMES[key] ? "end" : "over",
          // surface: a biome this version really puts on the map (the table also names older and cave biomes)
          surface: Object.prototype.hasOwnProperty.call(PALETTE, key) && !CAVE_BIOMES[key] && key !== "deep_warm_ocean" && key !== "the_void" &&
            (!BIOME_SINCE[key] || code >= BIOME_SINCE[key]) });
      }
      return (tables[code] = list);
    }

    return { biomes: biomes, structures: structures, strongholds: strongholds, slime: slime, biomeTable: biomeTable,
      spawn: spawn, endGateways: endGateways, nearestStructure: nearestStructure, nearestBiome: nearestBiome };
  }

  const api = { ABI: ABI, VERSIONS: VERSIONS, DIMS: Object.keys(DIMS), KINDS: KINDS, SCALES: SCALES, MAX_SIDE: MAX_SIDE,
    MAX_COORD: MAX_COORD, MAX_STRONGHOLDS: MAX_STRONGHOLDS, parseSeed: parseSeed, create: create };
  if (typeof module === "object" && module.exports) module.exports = api;
  else root.SeedEngine = api;
})(typeof self !== "undefined" ? self : this);
