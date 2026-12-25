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

  const ABI = 1;
  // What the page offers. `code` is what seedmap.c takes; `since` is the first of these versions a layer exists in.
  const VERSIONS = [
    { id: "1.21.4", code: 121 },
    { id: "1.20.1", code: 120 },
    { id: "1.19.4", code: 119 },
    { id: "1.18.2", code: 118 }
  ];
  const DIMS = { over: 0, nether: -1, end: 1 };
  // The numbers are seedmap.c's SM_* kinds. dim: where it generates. since: first version code that has it.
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
    end_city: { n: 13, dim: "end", name: "End city" }
  };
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

    /* Every biome a version has: [{ id, key: "snowy_plains", name: "Snowy plains", color: [r, g, b],
       cubiomes: 0xRRGGBB (the colour cubiomes itself uses) }]. */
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
        list.push({ id: id, key: key, name: prettyName(key), color: [(c >> 16) & 255, (c >> 8) & 255, c & 255], cubiomes: theirs });
      }
      return (tables[code] = list);
    }

    return { biomes: biomes, structures: structures, strongholds: strongholds, slime: slime, biomeTable: biomeTable };
  }

  const api = { ABI: ABI, VERSIONS: VERSIONS, DIMS: Object.keys(DIMS), KINDS: KINDS, SCALES: SCALES, MAX_SIDE: MAX_SIDE,
    MAX_COORD: MAX_COORD, MAX_STRONGHOLDS: MAX_STRONGHOLDS, parseSeed: parseSeed, create: create };
  if (typeof module === "object" && module.exports) module.exports = api;
  else root.SeedEngine = api;
})(typeof self !== "undefined" ? self : this);
