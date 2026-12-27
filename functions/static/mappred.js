"use strict";
// Predictions: what a seed and a game version say about a world, kept and drawn the same way on
// both maps. The seed viewer (seed.js) loads this file with its page; the World map (map.js)
// loads it only for a world whose owner allows spoilers, when the server says so.
//
//   1. the predicted layers and their icons (MAP_PRED_LAYERS, MAP_PRED_ICON);
//   2. which of the engine's versions stands for a game version (mapPredVersion);
//   3. what has been worked out so far, and asking the engine for the rest (mapPredicted).
//
// The screen hands in the seed it has: the seed viewer the one typed into it, the World map the
// one the server gave it. Nothing here asks a server for anything, keeps anything on the device
// or reads the address, and nothing here knows where a seed came from (tests/test_seedmap.py
// reads this file for that). The engine itself is /static/seedmap (client.js talks to it).

const MAP_PRED_DIMS = ["over", "nether", "end"];
// kinds: the engine's structure kinds behind a layer, for the dimension being looked at.
// group: where the seed viewer's menu puts it (the World map has one Predicted group).
// minS: the layer is drawn only from this many screen pixels a block (there are many of them).
const MAP_PRED_LAYERS = [
  { id: "biomes", group: "pred", label: "Biomes", col: "#7da35a", dims: MAP_PRED_DIMS },
  { id: "spawn", group: "pred", label: "World spawn", col: "#ffffff", dims: ["over"] },
  { id: "village", group: "pred", label: "Villages", col: "#f2c14e", dims: ["over"], kinds: { over: ["village"] } },
  { id: "stronghold", group: "pred", label: "Strongholds", col: "#7fe0c3", dims: ["over"] },
  { id: "temple", group: "pred", label: "Temples", col: "#e8d28a", dims: ["over"], kinds: { over: ["desert_pyramid", "jungle_temple", "swamp_hut", "igloo"] } },
  { id: "monument", group: "pred", label: "Monuments", col: "#6fd3e8", dims: ["over"], kinds: { over: ["monument"] } },
  { id: "mansion", group: "pred", label: "Mansions", col: "#c79a6b", dims: ["over"], kinds: { over: ["mansion"] } },
  { id: "rportal", group: "pred", label: "Ruined portals", col: "#d58bd9", dims: ["over", "nether"], kinds: { over: ["ruined_portal"], nether: ["ruined_portal_nether"] } },
  { id: "outpost", group: "pred", label: "Pillager outposts", col: "#c9b79a", dims: ["over"], kinds: { over: ["outpost"] } },
  { id: "trail", group: "pred", label: "Trail ruins", col: "#d9a066", dims: ["over"], kinds: { over: ["trail_ruins"] } },
  { id: "well", group: "pred", label: "Desert wells", col: "#f0e0a0", dims: ["over"], kinds: { over: ["desert_well"] }, minS: 0.25 },
  { id: "slime", group: "pred", label: "Slime chunks", col: "#8be05a", dims: ["over"], minS: 1 },
  { id: "shipwreck", group: "ocean", label: "Shipwrecks", col: "#b98a5a", dims: ["over"], kinds: { over: ["shipwreck"] } },
  { id: "oceanruin", group: "ocean", label: "Ocean ruins", col: "#8fd0c0", dims: ["over"], kinds: { over: ["ocean_ruin"] } },
  { id: "treasure", group: "ocean", label: "Buried treasure", col: "#ffd24a", dims: ["over"], kinds: { over: ["treasure"] }, minS: 0.25 },
  { id: "city", group: "under", label: "Ancient cities", col: "#59c7d9", dims: ["over"], kinds: { over: ["ancient_city"] } },
  { id: "trial", group: "under", label: "Trial chambers", col: "#e0915a", dims: ["over"], kinds: { over: ["trial_chambers"] } },
  { id: "mineshaft", group: "under", label: "Mineshafts", col: "#b7a58a", dims: ["over"], kinds: { over: ["mineshaft"] }, minS: 0.25 },
  { id: "geode", group: "under", label: "Amethyst geodes", col: "#b78cff", dims: ["over"], kinds: { over: ["geode"] }, minS: 1 },
  { id: "fortress", group: "pred", label: "Fortresses", col: "#ff8a5c", dims: ["nether"], kinds: { nether: ["fortress"] } },
  { id: "bastion", group: "pred", label: "Bastions", col: "#d9d2c0", dims: ["nether"], kinds: { nether: ["bastion"] } },
  { id: "endcity", group: "pred", label: "End cities", col: "#e3a6ff", dims: ["end"], kinds: { end: ["end_city"] } },
  { id: "ship", group: "pred", label: "End ships (elytra)", col: "#ffe08a", dims: ["end"], kinds: { end: ["end_ship"] } },
  { id: "gateway", group: "pred", label: "End gateways", col: "#7fe0c3", dims: ["end"], kinds: { end: ["end_gateway"] }, minS: 0.25 },
];
// Our own 7x7 icons, the map design's.
const MAP_PRED_ICON = {
  village: ["...#...", "..###..", ".#####.", "#######", ".#...#.", ".#.#.#.", ".#.#.#."],
  stronghold: [".......", ".#####.", "#..#..#", "#.###.#", "#..#..#", ".#####.", "......."],
  temple: [".......", "...#...", "..###..", "..###..", ".#####.", "#######", "......."],
  monument: ["#..#..#", "#..#..#", "#######", "...#...", "...#...", "...#...", "..###.."],
  mansion: ["#.#.#.#", "#######", "#.#.#.#", "#######", "#..#..#", "#..#..#", "#######"],
  rportal: [".####..", "#....#.", "#......", "#....#.", "#....#.", "......#", ".###.#."],
  city: [".#####.", "#######", "#.###.#", "#.###.#", "###.###", ".#####.", ".#.#.#."],
  fortress: ["#.#.#.#", "#######", ".#####.", ".##.##.", ".##.##.", ".##.##.", "#######"],
  bastion: ["#######", "#.....#", "#.###.#", "#.#.#.#", "#.###.#", "#.....#", "#######"],
  endcity: ["..#....", "..##...", "..#.#..", "..#....", ".###...", ".###.#.", "#######"],
  slime: [".......", ".#####.", ".#.#.#.", ".#####.", ".##.##.", ".#####.", "......."],
  spawn: [".#####.", "#.....#", "#..#..#", "#.###.#", "#..#..#", "#.....#", ".#####."],
  outpost: ["..#####", "..#.###", "..#....", ".#####.", ".#.#.#.", ".#####.", ".#...#."],
  trail: ["#......", "#.#....", "#.#.#..", "#.#.#.#", "#######", ".......", "#.#.#.#"],
  well: [".#####.", "#######", ".#...#.", ".#...#.", "#######", "#.###.#", "#######"],
  shipwreck: ["...#...", "...##..", "...###.", "...#...", "#######", ".#####.", "..###.."],
  oceanruin: ["#......", "#..#...", "##.#..#", "##.##.#", "#####.#", "#######", "......."],
  treasure: [".......", ".#####.", "#######", "#..#..#", "#######", "#.....#", "#######"],
  trial: ["#######", "#.#.#.#", "###.###", "#..#..#", "###.###", "#.#.#.#", "#######"],
  mineshaft: [".####..", "....##.", "...#.#.", "..#..#.", ".#...#.", "#......", "......."],
  geode: ["...#...", "..###..", ".##.##.", "##...##", ".##.##.", "..###..", "...#..."],
  ship: ["#.....#", "##...##", "###.###", ".#####.", "..###..", "...#...", "......."],
  gateway: ["...#...", "...#...", ".#####.", ".#...#.", ".#####.", "...#...", "...#..."],
  biomes: ["###....", "###.###", "###.###", "....###", "###....", "###.###", "###.###"],
};

// ---- sizes
const MAP_PRED_TILE = 128;                // biome cells along one side of a tile
const MAP_PRED_SCALES = { over: [1, 4, 16, 64, 256], nether: [1, 4, 16, 64], end: [1, 4, 16, 64] };   // blocks per cell
const MAP_PRED_PREVIEW = 64;              // a rough map at this scale is drawn first, the sharp one over it
const MAP_PRED_STRUCT = 4096;             // structures are asked for in squares this many blocks wide
const MAP_PRED_DENSE = 1024;              // and the kinds decided chunk by chunk in smaller ones: there are many
const MAP_PRED_SLIME = 64;                // slime chunks, in squares this many chunks wide
const MAP_PRED_MAX_TILES = 520, MAP_PRED_MAX_AREAS = 400;
// Strongholds come in rings around the origin: how many there are up to each ring's outer edge (blocks).
const MAP_PRED_RINGS = [[2816, 3], [5888, 9], [8960, 19], [12032, 34], [15104, 55], [18176, 83], [21248, 119], [Infinity, 128]];

// ---- 2. the version
// Which of the engine's versions (`versions`: [{id, code}], code 118 for 1.18) stands for a game
// version as the game writes it ("1.20.6", "26.4.1"): the newest one that is not newer than the
// game. A game newer than all of them, such as one numbered by its year, gets the newest. null:
// a game older than all of them, or a version that cannot be read, has no prediction.
function mapPredVersion(name, versions) {
  const m = /^(\d{1,3})\.(\d{1,3})(?!\d)/.exec(String(name == null ? "" : name));
  if (!m) return null;
  const want = +m[1] > 1 ? Infinity : +m[1] === 1 ? 100 + +m[2] : -1;
  const fit = versions.filter((v) => v.code <= want).sort((a, b) => b.code - a.code)[0];
  return fit ? fit.id : null;
}

// ---- 3. what has been worked out
// mapPredicted(o) keeps one world's predictions and asks the engine for what a view still lacks.
//   o.engine: SeedEngine (engine.js): its versions, kinds and limits.
//   o.v: the view, read here: { dim, cx, cz, s, W, H } (the block at the middle, screen pixels a
//     block, the canvas size in CSS pixels).
//   o.on(layerId): is that layer ticked.  o.without: layer ids this screen does not offer.
//   o.changed(): something arrived (redraw).  o.failed(): the engine gave up.
//   o.table(): the version's biomes have arrived (names, colours).
// It returns what a screen needs; see the end of the function.
function mapPredicted(o) {
  const E = o.engine, v = o.v, TILE = MAP_PRED_TILE, SLIME = MAP_PRED_SLIME, skip = o.without || [];
  let map = null, world = 0;         // world: goes up whenever the seed or version changes
  let seed = null, version = "", code = 0;
  let palette = null;                // biome id -> [r, g, b] for this version
  let names = null;                  // biome id -> name
  let table = [];                    // the version's biomes, as the engine lists them
  let hi = null;                     // a biome id to pick out: the rest of the map is dimmed
  let once = { spawn: null, gates: null };   // asked once per world: an answer, a ticket, or nothing yet
  // What has been asked for and not answered yet is a ticket, { wait: true }, standing where the
  // answer will go. The engine's client marks a ticket cancelled when it drops the question.
  const tiles = new Map();           // "dim|scale|tx|tz" -> { ids, canvas, used } or a ticket
  const areas = new Map();           // "dim|size|tx|tz" -> { kind: Int32Array or a ticket }
  const slimes = new Map();          // "tx|tz" -> Uint8Array or a ticket
  let holds = { xz: new Int32Array(0), asked: 0, ticket: null };
  let tick = 0;

  function kindsOf(l) { return ((l.kinds && l.kinds[v.dim]) || []).filter((k) => { const since = E.KINDS[k].since; return !since || code >= since; }); }
  function layers() { return MAP_PRED_LAYERS.filter((l) => l.dims.indexOf(v.dim) >= 0 && skip.indexOf(l.id) < 0 && (!l.kinds || kindsOf(l).length > 0)); }
  function shown(id) { return o.on(id) && layers().some((l) => l.id === id); }
  function dense(k) { return E.KINDS[k].each === "chunk"; }
  function near(l) { return !l.minS || v.s >= l.minS; }          // zoomed in far enough for this layer
  function biomesHere() { return table.filter((b) => b.surface && b.dim === v.dim && code > 0); }
  function toScreen(x, z) { return [v.W / 2 + (x - v.cx) * v.s, v.H / 2 + (z - v.cz) * v.s]; }
  function toWorld(px, py) { return [v.cx + (px - v.W / 2) / v.s, v.cz + (py - v.H / 2) / v.s]; }
  function scaleFor() { const list = MAP_PRED_SCALES[v.dim]; let best = list[0]; list.forEach((sc) => { if (sc * v.s <= 2) best = sc; }); return best; }
  // The layer a structure kind is drawn on, in this dimension.
  function layerOf(kind) {
    if (kind === "stronghold") return MAP_PRED_LAYERS.filter((l) => l.id === "stronghold")[0];
    return MAP_PRED_LAYERS.filter((l) => l.kinds && (l.kinds[v.dim] || []).indexOf(kind) >= 0)[0] || null;
  }

  // ---- the engine: asking, and keeping what came back
  function ask(kind, args, priority, ticket) {
    const w = world;
    if (!map || seed === null) return Promise.reject({ cancelled: true });
    args.seed = seed; args.version = version;
    return map[kind](args, { priority: priority, ticket: ticket }).then((r) => { if (w !== world) throw { cancelled: true }; return r; });
  }
  /* Drop every question still in the queue, and with it every ticket that will now never be
     answered, so the next plan asks again. (Leaving them would leave holes in the map: the view
     that wanted them is gone, and nothing else would notice they never came.) */
  function dropWaiting() {
    map.cancel();
    tiles.forEach((t, key) => { if (t.wait && t.cancelled) tiles.delete(key); });
    areas.forEach((have) => { Object.keys(have).forEach((k) => { if (have[k] && have[k].wait && have[k].cancelled) delete have[k]; }); });
    slimes.forEach((t, key) => { if (t.wait && t.cancelled) slimes.delete(key); });
    if (holds.ticket && holds.ticket.cancelled) { holds.ticket = null; holds.asked = holds.xz.length / 2; }
    ["spawn", "gates"].forEach((k) => { if (once[k] && once[k].wait && once[k].cancelled) once[k] = null; });
  }
  function wantOnce(what, op) {
    if (once[what]) return;
    const ticket = { wait: true }, mine = once;
    once[what] = ticket;
    ask(op, {}, 1, ticket).then((xz) => { if (once === mine) once[what] = xz; o.changed(); },
      (err) => { if (once === mine && once[what] === ticket) once[what] = null; quiet(err); });
  }
  function quiet(err) { if (!(err && err.cancelled)) o.failed(); }

  function paint(ids) {
    // ids is (TILE + 1) squared: one extra row and column on the north and west, to find the borders.
    const N = TILE + 1, c = document.createElement("canvas"); c.width = c.height = TILE;
    const x2 = c.getContext("2d"), img = x2.createImageData(TILE, TILE), d = img.data;
    for (let j = 0; j < TILE; j++) for (let i = 0; i < TILE; i++) {
      const n = (j + 1) * N + i + 1, id = ids[n], col = palette[id], at = (j * TILE + i) * 4;
      if (!col) { d[at + 3] = 0; continue; }
      let q = (ids[n - 1] !== id || ids[n - N] !== id) ? 0.74 : 1;       // a darker line where two biomes meet
      if (hi !== null && id !== hi) q *= 0.3;                            // one biome picked out: the rest dimmed
      d[at] = col[0] * q; d[at + 1] = col[1] * q; d[at + 2] = col[2] * q; d[at + 3] = 255;
    }
    x2.putImageData(img, 0, 0);
    return c;
  }
  function trim(store, max, keep) {
    if (store.size <= max) return;
    const old = Array.from(store.entries()).filter((e) => !e[1].wait && e[1].used !== keep)
      .sort((a, b) => a[1].used - b[1].used);
    for (let i = 0; i < old.length && store.size > max * 0.8; i++) store.delete(old[i][0]);
  }

  function wantTile(scale, tx, tz, priority) {
    const key = v.dim + "|" + scale + "|" + tx + "|" + tz, have = tiles.get(key);
    if (have) { have.used = tick; return; }
    const lim = Math.floor(E.MAX_COORD / scale) - 1;
    if (tx * TILE - 1 < -lim || tz * TILE - 1 < -lim || (tx + 1) * TILE > lim || (tz + 1) * TILE > lim) return;
    const ticket = { wait: true, used: tick };
    tiles.set(key, ticket);
    ask("biomes", { dim: v.dim, scale: scale, x: tx * TILE - 1, z: tz * TILE - 1, w: TILE + 1, h: TILE + 1 }, priority, ticket).then((ids) => {
      tiles.set(key, { ids: ids, canvas: paint(ids), used: tick });
      trim(tiles, MAP_PRED_MAX_TILES, tick);
      o.changed();
    }, (err) => { if (tiles.get(key) === ticket) tiles.delete(key); quiet(err); });
  }
  function wantArea(tx, tz, kinds, size) {
    const key = v.dim + "|" + size + "|" + tx + "|" + tz;
    let have = areas.get(key);
    if (!have) { have = { used: tick }; areas.set(key, have); }
    have.used = tick;
    const missing = kinds.filter((k) => !have[k]);
    if (!missing.length) return;
    const x0 = Math.max(-E.MAX_COORD, tx * size), z0 = Math.max(-E.MAX_COORD, tz * size);
    const x1 = Math.min(E.MAX_COORD, tx * size + size - 1), z1 = Math.min(E.MAX_COORD, tz * size + size - 1);
    if (x0 > x1 || z0 > z1) return;
    const ticket = { wait: true };
    missing.forEach((k) => { have[k] = ticket; });
    ask("structures", { kinds: missing, x0: x0, z0: z0, x1: x1, z1: z1 }, 2, ticket).then((found) => {
      missing.forEach((k) => { have[k] = found[k] || new Int32Array(0); });
      trim(areas, MAP_PRED_MAX_AREAS, tick);
      o.changed();
    }, (err) => { missing.forEach((k) => { if (have[k] === ticket) delete have[k]; }); quiet(err); });
  }
  function wantSlime(tx, tz) {
    const key = tx + "|" + tz;
    if (slimes.has(key)) return;
    const ticket = { wait: true };
    slimes.set(key, ticket);
    ask("slime", { cx: tx * SLIME, cz: tz * SLIME, w: SLIME, h: SLIME }, 2, ticket).then((bits) => {
      if (slimes.size > 300) slimes.forEach((t, k) => { if (!t.wait) slimes.delete(k); });
      slimes.set(key, bits); o.changed();
    }, (err) => { if (slimes.get(key) === ticket) slimes.delete(key); quiet(err); });
  }
  function wantStrongholds(reach) {
    let need = 128;
    for (let i = 0; i < MAP_PRED_RINGS.length; i++) if (reach <= MAP_PRED_RINGS[i][0]) { need = MAP_PRED_RINGS[i][1]; break; }
    if (holds.asked >= need) return;
    const before = holds, ticket = { wait: true };
    holds.asked = need; holds.ticket = ticket;
    ask("strongholds", { count: need }, 3, ticket).then((xz) => {
      if (holds === before && xz.length >= holds.xz.length) holds.xz = xz;
      if (holds.ticket === ticket) holds.ticket = null;
      o.changed();
    }, (err) => { if (holds.ticket === ticket) { holds.ticket = null; holds.asked = holds.xz.length / 2; } quiet(err); });
  }

  /* Work out what the view needs and ask for whatever is missing. Everything still waiting from
     an earlier view is dropped first, so a long drag never leaves a queue of tiles nobody will see.
     False if there is nothing to plan with yet (no engine, no seed, no biome table, no size). */
  function plan() {
    if (!map || seed === null || !palette || !v.W) return false;
    dropWaiting();
    tick++;
    const a = toWorld(0, 0), b = toWorld(v.W, v.H);
    if (shown("biomes")) {
      const target = scaleFor(), levels = MAP_PRED_SCALES[v.dim].indexOf(MAP_PRED_PREVIEW) >= 0 && target < MAP_PRED_PREVIEW ? [MAP_PRED_PREVIEW, target] : [target];
      levels.forEach((scale, n) => {
        const size = scale * TILE, list = [];
        for (let tz = Math.floor(a[1] / size); tz <= Math.floor(b[1] / size); tz++) for (let tx = Math.floor(a[0] / size); tx <= Math.floor(b[0] / size); tx++) {
          list.push([Math.hypot((tx + 0.5) * size - v.cx, (tz + 0.5) * size - v.cz), tx, tz]);
        }
        list.sort((p, q) => p[0] - q[0]);        // the middle of the screen first
        list.forEach((t, i) => { wantTile(scale, t[1], t[2], n + i / 100000); });
      });
    }
    const kinds = [], small = [];
    layers().forEach((l) => { if (o.on(l.id) && near(l)) kindsOf(l).forEach((k) => { (dense(k) ? small : kinds).push(k); }); });
    [[kinds, MAP_PRED_STRUCT], [small, MAP_PRED_DENSE]].forEach((p) => {
      if (!p[0].length) return;
      for (let tz = Math.floor(a[1] / p[1]); tz <= Math.floor(b[1] / p[1]); tz++) for (let tx = Math.floor(a[0] / p[1]); tx <= Math.floor(b[0] / p[1]); tx++) wantArea(tx, tz, p[0], p[1]);
    });
    if (shown("spawn")) wantOnce("spawn", "spawn");
    if (shown("gateway")) wantOnce("gates", "endGateways");
    if (shown("stronghold")) wantStrongholds(Math.max(Math.hypot(a[0], a[1]), Math.hypot(b[0], b[1]), Math.hypot(a[0], b[1]), Math.hypot(b[0], a[1])));
    if (shown("slime") && v.s >= 1) {
      const sz = SLIME * 16;
      for (let tz = Math.floor(a[1] / sz); tz <= Math.floor(b[1] / sz); tz++) for (let tx = Math.floor(a[0] / sz); tx <= Math.floor(b[0] / sz); tx++) wantSlime(tx, tz);
    }
    return true;
  }

  /* A new seed or version: nothing kept from the old one may be drawn again. `value`: the seed
     as a BigInt (SeedEngine.parseSeed), or null for none. `id`: one of the engine's versions. */
  function setWorld(value, id) {
    world++;
    if (map) map.cancel();
    tiles.clear(); areas.clear(); slimes.clear(); holds = { xz: new Int32Array(0), asked: 0, ticket: null };
    once = { spawn: null, gates: null };
    seed = value; version = id; code = 0;
    E.VERSIONS.forEach((x) => { if (x.id === id) code = x.code; });
    palette = null; names = null; table = []; hi = null;
  }
  /* The version's biomes, once the engine is there (connect): until they arrive nothing is planned. */
  function loadTable() {
    const w = world;
    if (!map) return;
    map.biomeTable({ version: version }).then((list) => {
      if (w !== world) return;
      palette = []; names = []; table = list;
      list.forEach((bm) => { palette[bm.id] = bm.color; names[bm.id] = bm.name; });
      if (o.table) o.table();
    }, quiet);
  }

  // ---- markers: what is in view and ticked, [{layer, x, z, name, id}]
  function markers() {
    const out = [], a = toWorld(-24, -24), b = toWorld(v.W + 24, v.H + 24);
    layers().forEach((l) => {
      if (!o.on(l.id) || !near(l)) return;
      kindsOf(l).forEach((k) => {
        const size = dense(k) ? MAP_PRED_DENSE : MAP_PRED_STRUCT;
        for (let tz = Math.floor(a[1] / size); tz <= Math.floor(b[1] / size); tz++) for (let tx = Math.floor(a[0] / size); tx <= Math.floor(b[0] / size); tx++) {
          const have = areas.get(v.dim + "|" + size + "|" + tx + "|" + tz), xz = have && have[k];
          if (!xz || xz.wait) continue;
          for (let i = 0; i < xz.length; i += 2) {
            if (xz[i] < a[0] || xz[i] > b[0] || xz[i + 1] < a[1] || xz[i + 1] > b[1]) continue;
            out.push({ layer: l.id, x: xz[i], z: xz[i + 1], name: E.KINDS[k].name, id: k + xz[i] + "_" + xz[i + 1] });
          }
        }
      });
    });
    if (shown("stronghold")) {
      for (let i = 0; i < holds.xz.length; i += 2) {
        const x = holds.xz[i], z = holds.xz[i + 1];
        if (x >= a[0] && x <= b[0] && z >= a[1] && z <= b[1]) out.push({ layer: "stronghold", x: x, z: z, name: "Stronghold", id: "sh" + x + "_" + z });
      }
    }
    if (shown("spawn") && once.spawn && !once.spawn.wait) out.push({ layer: "spawn", x: once.spawn[0], z: once.spawn[1], name: "World spawn", id: "spawn" });
    if (shown("gateway") && near(MAP_PRED_LAYERS.filter((l) => l.id === "gateway")[0]) && once.gates && !once.gates.wait) {
      // the twenty the dragon fights make, and where each one sends you
      for (let i = 0; i < once.gates.length; i += 4) {
        out.push({ layer: "gateway", x: once.gates[i], z: once.gates[i + 1], name: "Gateway " + (i / 4 + 1) + " of 20", id: "gw" + i });
        out.push({ layer: "gateway", x: once.gates[i + 2], z: once.gates[i + 3], name: "Exit of gateway " + (i / 4 + 1), id: "gx" + i });
      }
    }
    return out.filter((m) => m.x >= a[0] && m.x <= b[0] && m.z >= a[1] && m.z <= b[1]);
  }
  // The name of the biome at a block, from the tiles already worked out ("" if none is there yet).
  function biomeAt(x, z) {
    if (!names) return "";
    const list = MAP_PRED_SCALES[v.dim];
    for (let i = 0; i < list.length; i++) {
      const sc = list[i], bx = Math.floor(x / sc), bz = Math.floor(z / sc), tx = Math.floor(bx / TILE), tz = Math.floor(bz / TILE);
      const t = tiles.get(v.dim + "|" + sc + "|" + tx + "|" + tz);
      if (t && t.ids) return names[t.ids[(bz - tz * TILE + 1) * (TILE + 1) + (bx - tx * TILE + 1)]] || "";
    }
    return "";
  }

  // ---- drawing (onto a canvas already set up for CSS pixels)
  function drawBiomes(g) {
    // rough tiles first, sharper ones over them: the map is never blank while the sharp one is worked out
    const target = scaleFor(), list = MAP_PRED_SCALES[v.dim], w0 = toWorld(0, 0), w1 = toWorld(v.W, v.H);
    for (let i = list.length - 1; i >= 0; i--) {
      const sc = list[i]; if (sc < target) break;
      const size = sc * TILE;
      for (let tz = Math.floor(w0[1] / size); tz <= Math.floor(w1[1] / size); tz++) for (let tx = Math.floor(w0[0] / size); tx <= Math.floor(w1[0] / size); tx++) {
        const t = tiles.get(v.dim + "|" + sc + "|" + tx + "|" + tz);
        if (!t || !t.canvas) continue;
        t.used = tick;
        const p = toScreen(tx * size, tz * size), q = toScreen((tx + 1) * size, (tz + 1) * size);
        const x0 = Math.round(p[0]), y0 = Math.round(p[1]);
        g.drawImage(t.canvas, x0, y0, Math.round(q[0]) - x0, Math.round(q[1]) - y0);
      }
    }
  }
  function drawSlime(g) {
    const s = v.s, w0 = toWorld(0, 0), w1 = toWorld(v.W, v.H);
    for (let cz = Math.floor(w0[1] / 16); cz <= Math.floor(w1[1] / 16); cz++) for (let cx = Math.floor(w0[0] / 16); cx <= Math.floor(w1[0] / 16); cx++) {
      const tx = Math.floor(cx / SLIME), tz = Math.floor(cz / SLIME), bits = slimes.get(tx + "|" + tz);
      if (!bits || bits.wait || !bits[(cz - tz * SLIME) * SLIME + (cx - tx * SLIME)]) continue;
      const p = toScreen(cx * 16, cz * 16);
      g.fillStyle = "rgba(139,224,90,.38)"; g.fillRect(p[0], p[1], 16 * s, 16 * s);
      g.strokeStyle = "rgba(139,224,90,.9)"; g.lineWidth = 1; g.strokeRect(p[0] + 0.5, p[1] + 0.5, 16 * s - 1, 16 * s - 1);
    }
  }
  // One biome picked out (an id of the table, or null for none): the tiles are painted again.
  function setHi(id) {
    if (id === hi) return;
    hi = id; tiles.forEach((t) => { if (t.ids) t.canvas = paint(t.ids); }); o.changed();
  }

  return {
    connect(client) { map = client; },                     // the engine's client (SeedMap.connect), once it is ready
    setWorld, loadTable, plan, ask, markers, biomeAt, drawBiomes, drawSlime, setHi,
    layers, kindsOf, shown, near, biomesHere, layerOf,
    hi: () => hi, names: () => names, token: () => world,
    waiting: () => (map ? map.waiting() : 0),
  };
}
