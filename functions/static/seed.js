/* The seed viewer screen (/seed): type any seed, pick a version, see what vanilla world generation
 * would make of it. Layout and behaviour follow design/map-layers (the "s" variant of the map).
 *
 * Everything drawn here is computed in this browser by the engine in /static/seedmap (client.js
 * talks to it): biomes, structures, the spawn point, go to, find nearest and biome highlight.
 * This screen calls no API, stores nothing and puts nothing in the address: the
 * server's own seed never comes near it, and a seed typed here never leaves the tab.
 * All text is set with textContent; no markup is ever built from a string.
 */
(function () {
  "use strict";

  const $ = function (id) { return document.getElementById(id); };
  const E = window.SeedEngine, root = $("seedView"), cv = $("map"), g = cv.getContext("2d");
  const PHONE = window.matchMedia("(max-width: 640px)");
  const CALM = window.matchMedia("(prefers-reduced-motion: reduce)");
  const CLICK = window.matchMedia("(pointer: coarse)").matches ? "Tap" : "Click";

  // ---------- what can be shown ----------
  const DIMS = ["over", "nether", "end"];
  const VOID = { over: "#12141d", nether: "#170a0a", end: "#07060d" };
  // kinds: the engine's structure kinds behind a layer, for the dimension being looked at.
  const LAYERS = [
    { id: "biomes", group: "pred", label: "Biomes", col: "#7da35a", dims: DIMS },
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
    { id: "grid", group: "tool", label: "Chunk grid", col: "#cfcfcf", dims: DIMS }
  ];
  const LAYER = {}; LAYERS.forEach(function (l) { LAYER[l.id] = l; });
  const GROUPS = [["pred", "Predicted from this seed"], ["ocean", "Ocean"], ["under", "Underground"], ["tool", "Tools"]];
  // Our own 7x7 icons, the map design's.
  const ICON = {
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
    grid: ["..#..#.", "#######", "..#..#.", "..#..#.", "#######", "..#..#.", "..#..#."]
  };
  const COMPASS = ["N", "NE", "E", "SE", "S", "SW", "W", "NW"];

  // ---------- sizes ----------
  const TILE = 128;                  // biome cells along one side of a tile
  const SCALES = { over: [1, 4, 16, 64, 256], nether: [1, 4, 16, 64], end: [1, 4, 16, 64] };   // blocks per cell
  const PREVIEW = 64;                // a rough map at this scale is drawn first, the sharp one over it
  const STRUCT = 4096;               // structures are asked for in squares this many blocks wide
  const DENSE = 1024;                // and the kinds decided chunk by chunk in smaller ones: there are many
  const SLIME = 64;                  // slime chunks, in squares this many chunks wide
  const MIN_S = 1 / 16, MAX_S = 4;   // screen pixels per block
  const EDGE = 29990000;             // how far the view may go: just inside the world border
  const MAX_TILES = 520, MAX_AREAS = 400;
  // Strongholds come in rings around the origin: how many there are up to each ring's outer edge (blocks).
  const RINGS = [[2816, 3], [5888, 9], [8960, 19], [12032, 34], [15104, 55], [18176, 83], [21248, 119], [Infinity, 128]];

  // ---------- state ----------
  const S = {
    text: "friendly-llama", seed: null, version: "1.20.1", dim: "over",
    cx: 0, cz: 0, s: PHONE.matches ? 0.25 : 0.5, W: 0, H: 0,
    on: new Set(["biomes", "spawn", "village", "stronghold", "temple", "monument", "outpost", "rportal", "fortress", "bastion", "endcity", "ship"]),
    open: { pred: true, ocean: false, under: false, tool: true }, menu: !PHONE.matches,
    origin: "zero", point: null, target: null, hover: null,
    hi: null,                      // a biome id to pick out: the rest of the map is dimmed
    engine: "loading"              // loading, ready, failed
  };
  let map = null, world = 0;         // world: goes up whenever the seed or version changes
  let palette = null;                // biome id -> [r, g, b] for this version
  let names = null;                  // biome id -> name
  let table = [];                    // the version's biomes, as the engine lists them
  let once = { spawn: null, gates: null };   // asked once per world: an answer, a ticket, or nothing yet
  // What has been asked for and not answered yet is a ticket, { wait: true }, standing where the
  // answer will go. The engine's client marks a ticket cancelled when it drops the question.
  const tiles = new Map();           // "dim|scale|tx|tz" -> { ids, canvas, used } or a ticket
  const areas = new Map();           // "dim|size|tx|tz" -> { kind: Int32Array or a ticket }
  const slimes = new Map();          // "tx|tz" -> Uint8Array or a ticket
  let holds = { xz: new Int32Array(0), asked: 0, ticket: null };
  let tick = 0, frame = 0, planning = 0, shownMarks = [];

  function fmt(n) { return Math.round(n).toLocaleString("en-US"); }
  function clamp(v, lo, hi) { return Math.max(lo, Math.min(hi, v)); }
  function el(tag, cls, text) { const e = document.createElement(tag); if (cls) e.className = cls; if (text != null) e.textContent = text; return e; }
  function versionCode() { for (let i = 0; i < E.VERSIONS.length; i++) if (E.VERSIONS[i].id === S.version) return E.VERSIONS[i].code; return 0; }
  function kindsOf(l) { return ((l.kinds && l.kinds[S.dim]) || []).filter(function (k) { const since = E.KINDS[k].since; return !since || versionCode() >= since; }); }
  function layersHere() {
    return LAYERS.filter(function (l) { return l.dims.indexOf(S.dim) >= 0 && (!l.kinds || kindsOf(l).length > 0); });
  }
  function shown(id) { return S.on.has(id) && layersHere().some(function (l) { return l.id === id; }); }
  function dense(k) { return E.KINDS[k].each === "chunk"; }
  function near(l) { return !l.minS || S.s >= l.minS; }          // zoomed in far enough for this layer
  function biomesHere() { const code = versionCode(); return table.filter(function (b) { return b.surface && b.dim === S.dim && code > 0; }); }
  function toScreen(x, z) { return [S.W / 2 + (x - S.cx) * S.s, S.H / 2 + (z - S.cz) * S.s]; }
  function toWorld(px, py) { return [S.cx + (px - S.W / 2) / S.s, S.cz + (py - S.H / 2) / S.s]; }
  function scaleFor() { const list = SCALES[S.dim]; let best = list[0]; list.forEach(function (sc) { if (sc * S.s <= 2) best = sc; }); return best; }

  // ---------- our own stone for the buttons (the same idea as the start page's) ----------
  function hash2(x, z, seed) {
    let h = (x * 374761393 + z * 668265263 + seed * 1442695041) | 0;
    h = Math.imul(h ^ (h >>> 13), 1274126177); h ^= h >>> 16;
    return (h >>> 0) / 4294967296;
  }
  function stone() {
    const c = document.createElement("canvas"); c.width = c.height = 16;
    const x2 = c.getContext("2d"), pal = ["#7d7d7d", "#747474", "#868686", "#6b6b6b", "#8f8f8f"];
    for (let y = 0; y < 16; y++) for (let x = 0; x < 16; x++) { x2.fillStyle = pal[Math.floor(hash2(x, y, 35) * 5)]; x2.fillRect(x, y, 1, 1); }
    for (let k = 0; k < 5; k++) {
      let x = Math.floor(hash2(k, 1, 9) * 16), y = Math.floor(hash2(k, 2, 9) * 16);
      for (let n = 0; n < 4; n++) { x2.fillStyle = "#58585c"; x2.fillRect(x % 16, y % 16, 1, 1); x2.fillStyle = "#969696"; x2.fillRect(x % 16, (y + 15) % 16, 1, 1); x++; if (hash2(k, n, 4) < 0.4) y++; }
    }
    document.documentElement.style.setProperty("--tex-stone", "url(" + c.toDataURL() + ")");
  }

  // A predicted place: an open, dashed frame in the layer's colour around its icon.
  function drawIcon(ctx, id, x, y, px, col) {
    const s = px * 7, pad = px * 2, x0 = Math.round(x - s / 2), y0 = Math.round(y - s / 2), L = s + pad * 2;
    ctx.fillStyle = "rgba(10,10,14,.62)"; ctx.fillRect(x0 - pad, y0 - pad, L, L);
    ctx.fillStyle = col;
    for (let i = 0; i < L; i += px * 2) {
      ctx.fillRect(x0 - pad + i, y0 - pad, px, px); ctx.fillRect(x0 - pad + i, y0 + s + pad - px, px, px);
      ctx.fillRect(x0 - pad, y0 - pad + i, px, px); ctx.fillRect(x0 + s + pad - px, y0 - pad + i, px, px);
    }
    const bm = ICON[id];
    if (bm) for (let r = 0; r < 7; r++) for (let c = 0; c < 7; c++) if (bm[r][c] === "#") ctx.fillRect(x0 + c * px, y0 + r * px, px, px);
  }
  function iconEl(id) {
    const c = el("canvas", "ic"); c.width = c.height = 22;
    drawIcon(c.getContext("2d"), id, 11, 11, 2, LAYER[id].col); return c;
  }

  // ---------- the engine: asking, and keeping what came back ----------
  function ask(kind, args, priority, ticket) {
    const w = world;
    args.seed = S.seed; args.version = S.version;
    return map[kind](args, { priority: priority, ticket: ticket }).then(function (r) { if (w !== world) throw { cancelled: true }; return r; });
  }
  /* Drop every question still in the queue, and with it every ticket that will now never be
     answered, so the next plan asks again. (Leaving them would leave holes in the map: the view
     that wanted them is gone, and nothing else would notice they never came.) */
  function dropWaiting() {
    map.cancel();
    tiles.forEach(function (t, key) { if (t.wait && t.cancelled) tiles.delete(key); });
    areas.forEach(function (have) { Object.keys(have).forEach(function (k) { if (have[k] && have[k].wait && have[k].cancelled) delete have[k]; }); });
    slimes.forEach(function (t, key) { if (t.wait && t.cancelled) slimes.delete(key); });
    if (holds.ticket && holds.ticket.cancelled) { holds.ticket = null; holds.asked = holds.xz.length / 2; }
    ["spawn", "gates"].forEach(function (k) { if (once[k] && once[k].wait && once[k].cancelled) once[k] = null; });
  }
  function wantOnce(what, op) {
    if (once[what]) return;
    const ticket = { wait: true }, mine = once;
    once[what] = ticket;
    ask(op, {}, 1, ticket).then(function (xz) { if (once === mine) once[what] = xz; invalidate(); },
      function (err) { if (once === mine && once[what] === ticket) once[what] = null; quiet(err); });
  }
  function quiet(err) { if (!(err && err.cancelled)) { S.engine = "failed"; invalidate(); } }

  function paint(ids) {
    // ids is (TILE + 1) squared: one extra row and column on the north and west, to find the borders.
    const N = TILE + 1, c = document.createElement("canvas"); c.width = c.height = TILE;
    const x2 = c.getContext("2d"), img = x2.createImageData(TILE, TILE), d = img.data;
    for (let j = 0; j < TILE; j++) for (let i = 0; i < TILE; i++) {
      const n = (j + 1) * N + i + 1, id = ids[n], col = palette[id], o = (j * TILE + i) * 4;
      if (!col) { d[o + 3] = 0; continue; }
      let q = (ids[n - 1] !== id || ids[n - N] !== id) ? 0.74 : 1;       // a darker line where two biomes meet
      if (S.hi !== null && id !== S.hi) q *= 0.3;                        // one biome picked out: the rest dimmed
      d[o] = col[0] * q; d[o + 1] = col[1] * q; d[o + 2] = col[2] * q; d[o + 3] = 255;
    }
    x2.putImageData(img, 0, 0);
    return c;
  }
  function trim(store, max, keep) {
    if (store.size <= max) return;
    const old = Array.from(store.entries()).filter(function (e) { return !e[1].wait && e[1].used !== keep; })
      .sort(function (a, b) { return a[1].used - b[1].used; });
    for (let i = 0; i < old.length && store.size > max * 0.8; i++) store.delete(old[i][0]);
  }

  function wantTile(scale, tx, tz, priority) {
    const key = S.dim + "|" + scale + "|" + tx + "|" + tz, have = tiles.get(key);
    if (have) { have.used = tick; return; }
    const lim = Math.floor(E.MAX_COORD / scale) - 1;
    if (tx * TILE - 1 < -lim || tz * TILE - 1 < -lim || (tx + 1) * TILE > lim || (tz + 1) * TILE > lim) return;
    const ticket = { wait: true, used: tick };
    tiles.set(key, ticket);
    ask("biomes", { dim: S.dim, scale: scale, x: tx * TILE - 1, z: tz * TILE - 1, w: TILE + 1, h: TILE + 1 }, priority, ticket).then(function (ids) {
      tiles.set(key, { ids: ids, canvas: paint(ids), used: tick });
      trim(tiles, MAX_TILES, tick);
      invalidate();
    }, function (err) { if (tiles.get(key) === ticket) tiles.delete(key); quiet(err); });
  }
  function wantArea(tx, tz, kinds, STRUCT) {
    const key = S.dim + "|" + STRUCT + "|" + tx + "|" + tz;
    let have = areas.get(key);
    if (!have) { have = { used: tick }; areas.set(key, have); }
    have.used = tick;
    const missing = kinds.filter(function (k) { return !have[k]; });
    if (!missing.length) return;
    const x0 = Math.max(-E.MAX_COORD, tx * STRUCT), z0 = Math.max(-E.MAX_COORD, tz * STRUCT);
    const x1 = Math.min(E.MAX_COORD, tx * STRUCT + STRUCT - 1), z1 = Math.min(E.MAX_COORD, tz * STRUCT + STRUCT - 1);
    if (x0 > x1 || z0 > z1) return;
    const ticket = { wait: true };
    missing.forEach(function (k) { have[k] = ticket; });
    ask("structures", { kinds: missing, x0: x0, z0: z0, x1: x1, z1: z1 }, 2, ticket).then(function (found) {
      missing.forEach(function (k) { have[k] = found[k] || new Int32Array(0); });
      trim(areas, MAX_AREAS, tick);
      invalidate();
    }, function (err) { missing.forEach(function (k) { if (have[k] === ticket) delete have[k]; }); quiet(err); });
  }
  function wantSlime(tx, tz) {
    const key = tx + "|" + tz;
    if (slimes.has(key)) return;
    const ticket = { wait: true };
    slimes.set(key, ticket);
    ask("slime", { cx: tx * SLIME, cz: tz * SLIME, w: SLIME, h: SLIME }, 2, ticket).then(function (bits) {
      if (slimes.size > 300) slimes.forEach(function (t, k) { if (!t.wait) slimes.delete(k); });
      slimes.set(key, bits); invalidate();
    }, function (err) { if (slimes.get(key) === ticket) slimes.delete(key); quiet(err); });
  }
  function wantStrongholds(reach) {
    let need = 128;
    for (let i = 0; i < RINGS.length; i++) if (reach <= RINGS[i][0]) { need = RINGS[i][1]; break; }
    if (holds.asked >= need) return;
    const before = holds, ticket = { wait: true };
    holds.asked = need; holds.ticket = ticket;
    ask("strongholds", { count: need }, 3, ticket).then(function (xz) {
      if (holds === before && xz.length >= holds.xz.length) holds.xz = xz;
      if (holds.ticket === ticket) holds.ticket = null;
      invalidate();
    }, function (err) { if (holds.ticket === ticket) { holds.ticket = null; holds.asked = holds.xz.length / 2; } quiet(err); });
  }

  /* Work out what the view needs and ask for whatever is missing. Everything still waiting from
     an earlier view is dropped first, so a long drag never leaves a queue of tiles nobody will see. */
  function plan() {
    planning = 0;
    if (S.engine !== "ready" || S.seed === null || !palette || !S.W) return;
    dropWaiting();
    tick++;
    const a = toWorld(0, 0), b = toWorld(S.W, S.H);
    if (shown("biomes")) {
      const target = scaleFor(), levels = SCALES[S.dim].indexOf(PREVIEW) >= 0 && target < PREVIEW ? [PREVIEW, target] : [target];
      levels.forEach(function (scale, n) {
        const size = scale * TILE, list = [];
        for (let tz = Math.floor(a[1] / size); tz <= Math.floor(b[1] / size); tz++) for (let tx = Math.floor(a[0] / size); tx <= Math.floor(b[0] / size); tx++) {
          list.push([Math.hypot((tx + 0.5) * size - S.cx, (tz + 0.5) * size - S.cz), tx, tz]);
        }
        list.sort(function (p, q) { return p[0] - q[0]; });        // the middle of the screen first
        list.forEach(function (t, i) { wantTile(scale, t[1], t[2], n + i / 100000); });
      });
    }
    const kinds = [], small = [];
    layersHere().forEach(function (l) { if (S.on.has(l.id) && near(l)) kindsOf(l).forEach(function (k) { (dense(k) ? small : kinds).push(k); }); });
    [[kinds, STRUCT], [small, DENSE]].forEach(function (p) {
      if (!p[0].length) return;
      for (let tz = Math.floor(a[1] / p[1]); tz <= Math.floor(b[1] / p[1]); tz++) for (let tx = Math.floor(a[0] / p[1]); tx <= Math.floor(b[0] / p[1]); tx++) wantArea(tx, tz, p[0], p[1]);
    });
    if (shown("spawn")) wantOnce("spawn", "spawn");
    if (shown("gateway")) wantOnce("gates", "endGateways");
    if (shown("stronghold")) wantStrongholds(Math.max(Math.hypot(a[0], a[1]), Math.hypot(b[0], b[1]), Math.hypot(a[0], b[1]), Math.hypot(b[0], a[1])));
    if (shown("slime") && S.s >= 1) {
      const sz = SLIME * 16;
      for (let tz = Math.floor(a[1] / sz); tz <= Math.floor(b[1] / sz); tz++) for (let tx = Math.floor(a[0] / sz); tx <= Math.floor(b[0] / sz); tx++) wantSlime(tx, tz);
    }
    root.dataset.busy = map.waiting() ? "1" : "0";
  }
  function replan() { if (!planning) planning = requestAnimationFrame(plan); invalidate(); }

  /* A new seed or version: nothing kept from the old one may be drawn again. */
  function newWorld() {
    world++;
    if (map) map.cancel();
    tiles.clear(); areas.clear(); slimes.clear(); holds = { xz: new Int32Array(0), asked: 0, ticket: null };
    once = { spawn: null, gates: null };
    S.target = null; stopFinding();
    S.seed = E.parseSeed(S.text);
    const asNumber = S.seed !== null && String(S.seed) !== S.text.trim();
    $("seedNumber").hidden = !asNumber; $("seedNumberText").textContent = asNumber ? String(S.seed) : "";
    palette = null; names = null; table = [];
    buildGroups(); buildFinders();
    if (S.engine !== "ready") { invalidate(); return; }
    const w = world;
    map.biomeTable({ version: S.version }).then(function (list) {
      if (w !== world) return;
      palette = []; names = []; table = list;
      list.forEach(function (bm) { palette[bm.id] = bm.color; names[bm.id] = bm.name; });
      buildFinders(); replan();
    }, quiet);
    invalidate();
  }

  // ---------- markers ----------
  function markers() {
    const out = [], a = toWorld(-24, -24), b = toWorld(S.W + 24, S.H + 24);
    layersHere().forEach(function (l) {
      if (!S.on.has(l.id) || !near(l)) return;
      kindsOf(l).forEach(function (k) {
        const STRUCT = dense(k) ? DENSE : 4096;
        for (let tz = Math.floor(a[1] / STRUCT); tz <= Math.floor(b[1] / STRUCT); tz++) for (let tx = Math.floor(a[0] / STRUCT); tx <= Math.floor(b[0] / STRUCT); tx++) {
          const have = areas.get(S.dim + "|" + STRUCT + "|" + tx + "|" + tz), xz = have && have[k];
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
    if (shown("gateway") && near(LAYER.gateway) && once.gates && !once.gates.wait) {
      // the twenty the dragon fights make, and where each one sends you
      for (let i = 0; i < once.gates.length; i += 4) {
        out.push({ layer: "gateway", x: once.gates[i], z: once.gates[i + 1], name: "Gateway " + (i / 4 + 1) + " of 20", id: "gw" + i });
        out.push({ layer: "gateway", x: once.gates[i + 2], z: once.gates[i + 3], name: "Exit of gateway " + (i / 4 + 1), id: "gx" + i });
      }
    }
    return out.filter(function (m) { return m.x >= a[0] && m.x <= b[0] && m.z >= a[1] && m.z <= b[1]; });
  }
  function originPos() {
    if (S.origin === "point") return S.point ? { x: S.point.x, z: S.point.z, name: S.point.name || "Clicked point" } : null;
    return { x: 0, z: 0, name: "X 0, Z 0" };
  }
  function biomeAt(x, z) {
    if (!names || !shown("biomes")) return "";
    const list = SCALES[S.dim];
    for (let i = 0; i < list.length; i++) {
      const sc = list[i], bx = Math.floor(x / sc), bz = Math.floor(z / sc), tx = Math.floor(bx / TILE), tz = Math.floor(bz / TILE);
      const t = tiles.get(S.dim + "|" + sc + "|" + tx + "|" + tz);
      if (t && t.ids) return names[t.ids[(bz - tz * TILE + 1) * (TILE + 1) + (bx - tx * TILE + 1)]] || "";
    }
    return "";
  }

  // ---------- drawing ----------
  function invalidate() { if (!frame) frame = requestAnimationFrame(draw); }
  function draw() {
    frame = 0;
    const dpr = Math.min(2, window.devicePixelRatio || 1), W = cv.clientWidth, H = cv.clientHeight;
    if (!W || !H) return;
    if (cv.width !== Math.round(W * dpr) || cv.height !== Math.round(H * dpr)) { cv.width = Math.round(W * dpr); cv.height = Math.round(H * dpr); }
    if (W !== S.W || H !== S.H) { S.W = W; S.H = H; replan(); }
    g.setTransform(dpr, 0, 0, dpr, 0, 0); g.imageSmoothingEnabled = false;
    g.fillStyle = VOID[S.dim]; g.fillRect(0, 0, W, H);
    const s = S.s, w0 = toWorld(0, 0), w1 = toWorld(W, H), live = S.seed !== null && S.engine === "ready";

    if (live && shown("biomes")) {
      // rough tiles first, sharper ones over them: the map is never blank while the sharp one is worked out
      const target = scaleFor(), list = SCALES[S.dim];
      for (let i = list.length - 1; i >= 0; i--) {
        const sc = list[i]; if (sc < target) break;
        const size = sc * TILE;
        for (let tz = Math.floor(w0[1] / size); tz <= Math.floor(w1[1] / size); tz++) for (let tx = Math.floor(w0[0] / size); tx <= Math.floor(w1[0] / size); tx++) {
          const t = tiles.get(S.dim + "|" + sc + "|" + tx + "|" + tz);
          if (!t || !t.canvas) continue;
          t.used = tick;
          const p = toScreen(tx * size, tz * size), q = toScreen((tx + 1) * size, (tz + 1) * size);
          const x0 = Math.round(p[0]), y0 = Math.round(p[1]);
          g.drawImage(t.canvas, x0, y0, Math.round(q[0]) - x0, Math.round(q[1]) - y0);
        }
      }
    }
    if (live && shown("slime") && s >= 1) {
      for (let cz = Math.floor(w0[1] / 16); cz <= Math.floor(w1[1] / 16); cz++) for (let cx = Math.floor(w0[0] / 16); cx <= Math.floor(w1[0] / 16); cx++) {
        const tx = Math.floor(cx / SLIME), tz = Math.floor(cz / SLIME), bits = slimes.get(tx + "|" + tz);
        if (!bits || bits.wait || !bits[(cz - tz * SLIME) * SLIME + (cx - tx * SLIME)]) continue;
        const p = toScreen(cx * 16, cz * 16);
        g.fillStyle = "rgba(139,224,90,.38)"; g.fillRect(p[0], p[1], 16 * s, 16 * s);
        g.strokeStyle = "rgba(139,224,90,.9)"; g.lineWidth = 1; g.strokeRect(p[0] + 0.5, p[1] + 0.5, 16 * s - 1, 16 * s - 1);
      }
    }
    if (shown("grid")) {
      const step = s >= 1 ? 16 : 512; g.fillStyle = s >= 1 ? "rgba(255,255,255,.16)" : "rgba(255,255,255,.28)";
      for (let x = Math.ceil(w0[0] / step) * step; x <= w1[0]; x += step) g.fillRect(Math.round(toScreen(x, 0)[0]), 0, 1, H);
      for (let z = Math.ceil(w0[1] / step) * step; z <= w1[1]; z += step) g.fillRect(0, Math.round(toScreen(0, z)[1]), W, 1);
    }

    // the measuring line, under the markers
    const o = originPos(), marks = live ? markers() : [], t = S.target;
    shownMarks = marks;
    let tp = null;
    if (t && (t.found || marks.some(function (m) { return m.id === t.id; }))) tp = t;
    else if (S.origin !== "point" && S.point) tp = { x: S.point.x, z: S.point.z, name: S.point.name || "Clicked point" };
    if (o && tp) {
      const a = toScreen(o.x, o.z), b = toScreen(tp.x, tp.z), far = Math.hypot(b[0] - a[0], b[1] - a[1]);
      // only the dots that are on the screen: the other end can be a long way off
      const n = Math.max(2, Math.floor(far / 8));
      for (let i = 0; i <= n; i++) {
        const x = a[0] + (b[0] - a[0]) * i / n, y = a[1] + (b[1] - a[1]) * i / n;
        if (x < -4 || y < -4 || x > W + 4 || y > H + 4) continue;
        g.fillStyle = "#000"; g.fillRect(Math.round(x) - 2, Math.round(y) - 2, 5, 5); g.fillStyle = "#ffffa0"; g.fillRect(Math.round(x) - 1, Math.round(y) - 1, 3, 3);
      }
    }
    if (S.point) {
      const p = toScreen(S.point.x, S.point.z);
      g.fillStyle = "#000"; g.fillRect(p[0] - 7, p[1] - 2, 14, 4); g.fillRect(p[0] - 2, p[1] - 7, 4, 14);
      g.fillStyle = "#ffffa0"; g.fillRect(p[0] - 6, p[1] - 1, 12, 2); g.fillRect(p[0] - 1, p[1] - 6, 2, 12);
    }
    const px = PHONE.matches || s < 0.5 ? 1 : 2, counts = {};
    marks.forEach(function (m) {
      const p = toScreen(m.x, m.z);
      if (p[0] >= 0 && p[1] >= 0 && p[0] <= W && p[1] <= H) counts[m.layer] = (counts[m.layer] || 0) + 1;
      drawIcon(g, m.layer, p[0], p[1], px, LAYER[m.layer].col);
      if (tp && tp.id === m.id) { g.strokeStyle = "#ffffa0"; g.lineWidth = 2; const q = px * 7 / 2 + px * 2 + 3; g.strokeRect(p[0] - q, p[1] - q, q * 2, q * 2); }
    });

    if (tp && tp.found && !marks.some(function (m) { return m.id === tp.id; })) {     // what Find found, when no marker stands there
      const p = toScreen(tp.x, tp.z);
      g.strokeStyle = "#000"; g.lineWidth = 4; g.strokeRect(p[0] - 9, p[1] - 9, 18, 18);
      g.strokeStyle = "#ffffa0"; g.lineWidth = 2; g.strokeRect(p[0] - 9, p[1] - 9, 18, 18);
    }
    if (S.keys) {     // moved by keyboard: mark the middle, which is what Enter measures to
      g.fillStyle = "#000"; g.fillRect(W / 2 - 8, H / 2 - 2, 16, 4); g.fillRect(W / 2 - 2, H / 2 - 8, 4, 16);
      g.fillStyle = "#ffffa0"; g.fillRect(W / 2 - 7, H / 2 - 1, 14, 2); g.fillRect(W / 2 - 1, H / 2 - 7, 2, 14);
    }

    // ----- the words around the map -----
    const at = S.hover || (S.keys ? null : S.point) || { x: Math.round(S.cx), z: Math.round(S.cz) };
    const coords = $("coords"); coords.textContent = "";
    coords.appendChild(el("b", "", "X " + Math.round(at.x) + " · Z " + Math.round(at.z)));
    const biome = live ? biomeAt(at.x, at.z) : "";
    if (biome) coords.appendChild(el("span", "", biome));
    if (S.dim === "over") coords.appendChild(el("span", "wide", "Nether " + Math.floor(at.x / 8) + ", " + Math.floor(at.z / 8)));
    else if (S.dim === "nether") coords.appendChild(el("span", "wide", "Overworld " + at.x * 8 + ", " + at.z * 8));
    coords.appendChild(el("span", "wide", "chunk " + Math.floor(at.x / 16) + ", " + Math.floor(at.z / 16)));

    const ms = $("measure"), lines = [];
    const far = layersHere().filter(function (l) { return S.on.has(l.id) && !near(l); })[0];
    if (S.engine === "failed") lines.push(["span", "The map engine could not start in this browser."]);
    else if (S.engine === "loading") lines.push(["span", "Loading the map engine..."]);
    else if (S.flash) lines.push(["span", S.flash]);
    else if (S.seed === null) lines.push(["span", "Type a seed to see its map."]);
    else if (o && tp) {
      const d = Math.hypot(tp.x - o.x, tp.z - o.z);
      lines.push(["b", fmt(d) + " blocks " + COMPASS[(Math.round(Math.atan2(tp.x - o.x, -(tp.z - o.z)) / (Math.PI / 4)) + 8) % 8]]);
      lines.push(["span", o.name + " to " + tp.name + " at " + tp.x + ", " + tp.z, tp.layer ? "predicted" : ""]);
      if (S.dim === "over") lines.push(["span", fmt(d / 8) + " blocks through the Nether"]);
      else if (S.dim === "nether") lines.push(["span", fmt(d * 8) + " blocks in the Overworld"]);
    }
    else if (far) lines.push(["span", "Zoom in to see " + far.label.toLowerCase() + "."]);
    else lines.push(["span", o ? CLICK + " a marker or the map to measure." : CLICK + " the map to pick a starting point."]);
    const sig = JSON.stringify(lines);
    if (ms.dataset.sig !== sig) {           // only when the words change, so a screen reader is not told the same thing twice
      ms.dataset.sig = sig; ms.textContent = "";
      lines.forEach(function (l) {
        const e = el(l[0], "", l[1]);
        if (l[2]) { e.appendChild(document.createTextNode(" ")); e.appendChild(el("em", "chip pred", l[2])); }
        ms.appendChild(e);
      });
    }

    let total = 0;
    layersHere().forEach(function (l) {
      if (S.on.has(l.id)) total++;
      const n = root.querySelector('[data-count="' + l.id + '"]');
      if (n) { const text = counts[l.id] ? String(counts[l.id]) : ""; if (n.textContent !== text) n.textContent = text; }
    });
    if ($("menuCount").textContent !== String(total)) $("menuCount").textContent = String(total);
    root.dataset.engine = S.engine;
    root.dataset.busy = map && map.waiting() ? "1" : "0";
  }

  // ---------- the layer menu ----------
  function buildGroups() {
    const box = $("groups"), ls = layersHere(); box.textContent = "";
    GROUPS.forEach(function (grp) {
      const items = ls.filter(function (l) { return l.group === grp[0]; }); if (!items.length) return;
      const open = S.open[grp[0]], nOn = items.filter(function (l) { return S.on.has(l.id); }).length;
      const gh = el("button", "mm-gh " + (grp[0] === "tool" ? "tool" : "pred")); gh.type = "button"; gh.dataset.group = grp[0]; gh.setAttribute("aria-expanded", open ? "true" : "false");
      gh.appendChild(el("span", "mm-tw", open ? "v" : ">")).setAttribute("aria-hidden", "true"); gh.appendChild(el("span", "", grp[1])); gh.appendChild(el("span", "mm-gn", open ? "" : nOn + " on"));
      box.appendChild(gh);
      if (!open) return;
      items.forEach(function (l) {
        const row = el("button", "mm-row"); row.type = "button"; row.dataset.layer = l.id;
        row.setAttribute("role", "switch"); row.setAttribute("aria-checked", S.on.has(l.id) ? "true" : "false");
        row.appendChild(el("i", "mm-box")); row.appendChild(iconEl(l.id)); row.appendChild(el("span", "mm-rl", l.label));
        const n = el("span", "mm-rn"); n.dataset.count = l.id; row.appendChild(n);
        box.appendChild(row);
      });
    });
  }
  function syncChrome() {
    root.classList.toggle("menu-open", S.menu);
    $("menuBtn").setAttribute("aria-expanded", S.menu ? "true" : "false");
    root.querySelectorAll("[data-dim]").forEach(function (b) { b.setAttribute("aria-pressed", b.dataset.dim === S.dim ? "true" : "false"); });
    $("zoomIn").disabled = S.s >= MAX_S; $("zoomOut").disabled = S.s <= MIN_S;
  }

  // ---------- moving about ----------
  function moveTo(cx, cz) { S.cx = clamp(cx, -EDGE, EDGE); S.cz = clamp(cz, -EDGE, EDGE); }
  function zoomTo(s, px, py) {
    s = clamp(s, MIN_S, MAX_S); if (s === S.s) return;
    const w = toWorld(px, py);                                   // the spot under the pointer stays where it is
    S.s = s; moveTo(w[0] - (px - S.W / 2) / s, w[1] - (py - S.H / 2) / s);
    syncChrome(); replan();
  }
  /* The buttons and keys: one level, to the next whole one (never a level and a half from in between). */
  function zoomStep(dir) { glide.left = 0; const l = Math.log2(S.s); zoomTo(Math.pow(2, dir > 0 ? Math.floor(l + 0.01) + 1 : Math.ceil(l - 0.01) - 1), S.W / 2, S.H / 2); }
  /* The wheel and the trackpad: what they ask for is added up (a little per notch or per swipe)
     and paid out a few percent a frame, about the pointer, so the map glides and never jumps. */
  const glide = { left: 0, px: 0, py: 0, frame: 0 };
  function wheelZoom(e, px, py) {
    const unit = e.deltaMode === 1 ? 33 : e.deltaMode === 2 ? 400 : 1;
    // a trackpad pinch arrives as a wheel with Ctrl held and small numbers; a wheel notch is about 100
    const ask = clamp(-e.deltaY * unit * (e.ctrlKey ? 0.008 : 0.0016), -0.2, 0.2);
    if (CALM.matches) { glide.left = 0; zoomTo(S.s * Math.exp(ask), px, py); return; }  // asked for less motion: no glide, the step at once
    glide.left = clamp(glide.left + ask, -0.7, 0.7); glide.px = px; glide.py = py;      // 0.7 is one level (ln 2)
    if (!glide.frame) glide.frame = requestAnimationFrame(glideOn);
  }
  function glideOn() {
    glide.frame = 0;
    const step = clamp(glide.left, -0.07, 0.07), before = S.s;
    glide.left = Math.abs(glide.left - step) < 0.002 ? 0 : glide.left - step;
    zoomTo(S.s * Math.exp(step), glide.px, glide.py);
    if (S.s === before) glide.left = 0;                                                // at the end of the range
    if (glide.left) glide.frame = requestAnimationFrame(glideOn);
  }
  function setDim(dim) {
    if (dim === S.dim || DIMS.indexOf(dim) < 0) return;
    glide.left = 0; stopFinding();                               // a zoom still gliding belongs to the old map
    // the same place on the other side of a portal; the End starts at its middle
    if (S.dim === "over" && dim === "nether") moveTo(S.cx / 8, S.cz / 8);
    else if (S.dim === "nether" && dim === "over") moveTo(S.cx * 8, S.cz * 8);
    else moveTo(0, 0);
    S.dim = dim; S.s = dim === "nether" ? (PHONE.matches ? 0.5 : 1) : (PHONE.matches ? 0.25 : 0.5);
    S.point = null; S.target = null; S.hover = null;
    if (S.hi !== null) { S.hi = null; repaint(); }
    buildGroups(); buildFinders(); syncChrome(); replan();
  }

  // ---------- go to, find nearest, pick out a biome ----------
  let finding = 0;                   // goes up with every search and never back: only the latest one's answer is used
  /* A search under way is for the map that is being left: its answer must not be shown, and its
     "Looking for..." must not be left standing. */
  function stopFinding() {
    finding++;
    if (root.dataset.finding === "1") { root.dataset.finding = "0"; clearTimeout(flashTimer); S.flash = ""; invalidate(); }
  }
  function repaint() { tiles.forEach(function (t) { if (t.ids) t.canvas = paint(t.ids); }); invalidate(); }
  function option(sel, value, text) { const o = el("option", "", text); o.value = value; sel.appendChild(o); return o; }
  /* The two lists follow the dimension and version: only what can be found there is offered. */
  function buildFinders() {
    const find = $("findSel"), hi = $("hiSel"), was = find.value, bs = biomesHere().slice().sort(function (p, q) { return p.name < q.name ? -1 : 1; });
    find.textContent = ""; hi.textContent = "";
    const sg = el("optgroup"); sg.label = "Structures";
    Object.keys(E.KINDS).forEach(function (k) {
      const since = E.KINDS[k].since;
      if (E.KINDS[k].dim === S.dim && (!since || versionCode() >= since)) option(sg, "s:" + k, E.KINDS[k].name);
    });
    if (S.dim === "over") option(sg, "s:stronghold", "Stronghold");
    find.appendChild(sg);
    const bg = el("optgroup"); bg.label = "Biomes";
    option(hi, "", "None");
    bs.forEach(function (b) { option(bg, "b:" + b.id, b.name); option(hi, String(b.id), b.name); });
    if (bs.length) find.appendChild(bg);
    if (Array.from(find.options).some(function (o) { return o.value === was; })) find.value = was;
    if (S.hi !== null && !bs.some(function (b) { return b.id === S.hi; })) { S.hi = null; repaint(); }
    hi.value = S.hi === null ? "" : String(S.hi);
  }
  /* X and Z as typed, or null: whole numbers inside the world, nothing else. */
  function typedPoint() {
    const x = $("goX").value.trim(), z = $("goZ").value.trim();
    if (!/^[+-]?\d{1,8}$/.test(x) || !/^[+-]?\d{1,8}$/.test(z)) return null;
    return { x: clamp(parseInt(x, 10), -EDGE, EDGE), z: clamp(parseInt(z, 10), -EDGE, EDGE) };
  }
  function goTo() {
    const p = typedPoint();
    if (!p) { flash("Type whole numbers for X and Z."); return; }
    glide.left = 0; moveTo(p.x, p.z);
    S.point = { x: p.x, z: p.z, name: "X " + p.x + ", Z " + p.z }; if (S.origin !== "point") S.target = null;
    replan();
  }
  /* The layer a structure kind is drawn on, in this dimension. */
  function layerOf(kind) {
    if (kind === "stronghold") return LAYER.stronghold;
    return LAYERS.filter(function (l) { return l.kinds && (l.kinds[S.dim] || []).indexOf(kind) >= 0; })[0] || null;
  }
  function findNearest() {
    const pick = $("findSel").value, typed = typedPoint();
    if (S.engine !== "ready" || S.seed === null || !pick) return;
    if (!typed && ($("goX").value.trim() || $("goZ").value.trim())) { flash("Type whole numbers for X and Z."); return; }
    const from = typed || { x: Math.round(S.cx), z: Math.round(S.cz) }, me = ++finding, w = world;
    const kind = pick.slice(0, 2) === "s:" ? pick.slice(2) : null, biome = kind ? null : parseInt(pick.slice(2), 10);
    const what = kind ? (kind === "stronghold" ? "Stronghold" : E.KINDS[kind].name) : (names && names[biome]) || "Biome";
    root.dataset.finding = "1"; flash("Looking for the nearest " + what.toLowerCase() + "...", true);
    (function go() {
      const q = kind ? ask("nearestStructure", { kind: kind, x: from.x, z: from.z }, -1) : ask("nearestBiome", { dim: S.dim, biome: biome, x: from.x, z: from.z }, -1);
      q.then(function (xz) {
        if (me !== finding || w !== world) return;
        root.dataset.finding = "0";
        if (!xz.length) { flash("No " + what.toLowerCase() + " within reach of there."); return; }
        const l = kind ? layerOf(kind) : LAYER.biomes;
        if (l && !S.on.has(l.id)) { S.on.add(l.id); buildGroups(); }
        S.origin = "point"; $("fromSel").value = "point";
        S.point = { x: from.x, z: from.z, name: "X " + from.x + ", Z " + from.z };
        S.target = { found: true, layer: l ? l.id : "biomes", x: xz[0], z: xz[1], name: what, id: kind === "stronghold" ? "sh" + xz[0] + "_" + xz[1] : kind ? kind + xz[0] + "_" + xz[1] : "biome" };
        S.flash = ""; glide.left = 0;
        if (PHONE.matches) S.menu = false;                       // the menu is a sheet over the map there: out of the way of what was found
        if (l && l.minS && S.s < l.minS) S.s = l.minS;
        // both ends on screen when they fit, else the find in the middle
        const dx = Math.abs(xz[0] - from.x), dz = Math.abs(xz[1] - from.z);
        if (dx * S.s < S.W - 120 && dz * S.s < S.H - 160) moveTo((xz[0] + from.x) / 2, (xz[1] + from.z) / 2); else moveTo(xz[0], xz[1]);
        syncChrome(); replan();
      }, function (err) {
        if (me !== finding || w !== world) return;
        if (err && err.cancelled) { setTimeout(go, 30); return; }       // pushed out of the queue by a move of the map: ask again
        root.dataset.finding = "0"; flash("That search did not work."); 
      });
    })();
  }

  // ---------- measuring: a click, a tap, or the keyboard ----------
  function pickAt(px, py) {
    let best = null, bd = 16;
    shownMarks.forEach(function (m) { const q = toScreen(m.x, m.z), dd = Math.hypot(q[0] - px, q[1] - py); if (dd < bd) { bd = dd; best = m; } });
    if (best) S.target = best;
    else { const w = toWorld(px, py); S.point = { x: Math.round(w[0]), z: Math.round(w[1]) }; if (S.origin !== "point") S.target = null; }
    invalidate();
  }
  /* The markers in view, nearest the middle first; each press of M measures to the next one. */
  function stepMarker(dir) {
    const list = shownMarks.map(function (m) { const q = toScreen(m.x, m.z); return { m: m, x: q[0], y: q[1], d: Math.hypot(q[0] - S.W / 2, q[1] - S.H / 2) }; })
      .filter(function (e) { return e.x >= 0 && e.y >= 0 && e.x <= S.W && e.y <= S.H; })
      .sort(function (a, b) { return a.d - b.d || (a.m.id < b.m.id ? -1 : 1); });
    if (!list.length) { flash("No markers in view."); return; }
    let i = -1;
    if (S.target) list.forEach(function (e, n) { if (e.m.id === S.target.id) i = n; });
    S.target = list[(i + dir + list.length + (i < 0 && dir < 0 ? 1 : 0)) % list.length].m;
    invalidate();
  }
  let flashTimer = 0;
  function flash(words, stay) { clearTimeout(flashTimer); S.flash = words; if (!stay) flashTimer = setTimeout(function () { S.flash = ""; invalidate(); }, 2600); invalidate(); }

  /* A seed can arrive in the address, after the "#" (browsers never send that part to a server):
     /seed#seed=<seed>&v=<version>. It is read once, put in the box, and taken out of the address
     again, so the address never shows a seed that is no longer the one on screen. */
  function readLink() {
    const hash = window.location.hash;
    if (!hash || hash.length < 2) return false;
    let seed = null, version = null;
    hash.slice(1).split("&").forEach(function (part) {
      const i = part.indexOf("="), key = i < 0 ? part : part.slice(0, i);
      let value = "";
      try { value = decodeURIComponent(i < 0 ? "" : part.slice(i + 1)); } catch (_) { return; }
      if (key === "seed") seed = value.slice(0, 32); else if (key === "v") version = value;
    });
    try { window.history.replaceState(null, "", window.location.pathname); } catch (_) { /* the address just keeps it */ }
    if (version !== null && E.VERSIONS.some(function (x) { return x.id === version; })) { S.version = version; $("verSel").value = version; }
    if (seed !== null) { S.text = seed; $("seedIn").value = seed; }
    return seed !== null || version !== null;
  }
  function copyLink() {
    if (S.seed === null) { flash("Type a seed first."); return; }
    const link = window.location.origin + "/seed#seed=" + encodeURIComponent(S.text) + "&v=" + encodeURIComponent(S.version);
    const failed = function () { flash("This browser would not copy the link."); };
    try { navigator.clipboard.writeText(link).then(function () { flash("Link to this seed copied."); }, failed); } catch (_) { failed(); }
  }

  function bind() {
    let seedTimer = 0;
    $("copyLink").addEventListener("click", copyLink);
    window.addEventListener("hashchange", function () { if (readLink()) newWorld(); });
    $("seedIn").addEventListener("input", function () {
      clearTimeout(seedTimer);
      const text = $("seedIn").value;
      seedTimer = setTimeout(function () { if (text !== S.text) { S.text = text; newWorld(); } }, 180);   // not on every key of a long word
    });
    $("verSel").addEventListener("change", function () {
      const v = $("verSel").value;
      if (E.VERSIONS.some(function (x) { return x.id === v; }) && v !== S.version) { S.version = v; newWorld(); }
    });
    $("goBtn").addEventListener("click", goTo);
    $("findBtn").addEventListener("click", findNearest);
    [$("goX"), $("goZ")].forEach(function (box) { box.addEventListener("keydown", function (e) { if (e.key === "Enter") { e.preventDefault(); goTo(); } }); });
    $("hiSel").addEventListener("change", function () {
      const v = $("hiSel").value, id = v === "" ? null : parseInt(v, 10);
      S.hi = id !== null && biomesHere().some(function (b) { return b.id === id; }) ? id : null;
      if (S.hi !== null && !S.on.has("biomes")) { S.on.add("biomes"); buildGroups(); replan(); }
      repaint();
    });
    $("fromSel").addEventListener("change", function () { S.origin = $("fromSel").value === "point" ? "point" : "zero"; invalidate(); });
    $("menuBtn").addEventListener("click", function () { S.menu = !S.menu; syncChrome(); invalidate(); });
    $("zoomIn").addEventListener("click", function () { zoomStep(1); });
    $("zoomOut").addEventListener("click", function () { zoomStep(-1); });
    root.addEventListener("click", function (e) {
      const b = e.target.closest("button"); if (!b || b.disabled) return;
      if (b.dataset.dim) setDim(b.dataset.dim);
      else if (b.dataset.layer && LAYER[b.dataset.layer]) {
        const id = b.dataset.layer; if (S.on.has(id)) S.on.delete(id); else S.on.add(id);
        b.setAttribute("aria-checked", S.on.has(id) ? "true" : "false"); replan();
      }
      else if (b.dataset.group && Object.prototype.hasOwnProperty.call(S.open, b.dataset.group)) {
        S.open[b.dataset.group] = !S.open[b.dataset.group]; buildGroups(); invalidate();
        const again = root.querySelector('[data-group="' + b.dataset.group + '"]'); if (again) again.focus();
      }
    });

    // one finger or the mouse drags; two fingers pinch; a press that does not move is a click
    const down = new Map(); let drag = null, pinch = null;
    function pos(e) { const r = cv.getBoundingClientRect(); return [e.clientX - r.left, e.clientY - r.top]; }
    cv.addEventListener("pointerdown", function (e) {
      const p = pos(e); down.set(e.pointerId, p); S.keys = false; glide.left = 0;      // a press stops a zoom still gliding
      try { cv.setPointerCapture(e.pointerId); } catch (_) { /* a pointer that is already gone */ }
      if (down.size === 1) drag = { x: p[0], y: p[1], cx: S.cx, cz: S.cz, moved: false };
      else if (down.size === 2) { const q = Array.from(down.values()); pinch = { d: Math.hypot(q[0][0] - q[1][0], q[0][1] - q[1][1]) || 1, s: S.s }; if (drag) drag.moved = true; }
    });
    cv.addEventListener("pointermove", function (e) {
      const p = pos(e);
      if (down.has(e.pointerId)) down.set(e.pointerId, p);
      if (pinch && down.size >= 2) {
        const q = Array.from(down.values());
        zoomTo(pinch.s * Math.hypot(q[0][0] - q[1][0], q[0][1] - q[1][1]) / pinch.d, (q[0][0] + q[1][0]) / 2, (q[0][1] + q[1][1]) / 2);
      } else if (drag && down.size === 1) {
        const dx = p[0] - drag.x, dy = p[1] - drag.y;
        if (Math.abs(dx) + Math.abs(dy) > 4) drag.moved = true;
        if (drag.moved) { moveTo(drag.cx - dx / S.s, drag.cz - dy / S.s); replan(); }
      } else if (e.pointerType === "mouse") { const w = toWorld(p[0], p[1]); S.hover = { x: Math.round(w[0]), z: Math.round(w[1]) }; S.keys = false; invalidate(); }
    });
    function up(e) {
      const was = drag, pinched = !!pinch;
      down.delete(e.pointerId);
      if (down.size < 2) pinch = null;
      if (down.size === 1) { const q = Array.from(down.values())[0]; drag = { x: q[0], y: q[1], cx: S.cx, cz: S.cz, moved: true }; return; }   // one finger left: carry on dragging
      drag = null;
      if (e.type !== "pointerup" || !was || was.moved || pinched) return;
      const p = pos(e); pickAt(p[0], p[1]);
    }
    cv.addEventListener("pointerup", up); cv.addEventListener("pointercancel", up);
    cv.addEventListener("pointerleave", function () { S.hover = null; invalidate(); });
    cv.addEventListener("wheel", function (e) {
      e.preventDefault();
      const p = pos(e); wheelZoom(e, p[0], p[1]);
    }, { passive: false });
    cv.addEventListener("keydown", function (e) {
      const k = { ArrowLeft: [-1, 0], ArrowRight: [1, 0], ArrowUp: [0, -1], ArrowDown: [0, 1] }[e.key];
      if (e.altKey || e.ctrlKey || e.metaKey) return;
      S.keys = true; S.hover = null;
      if (k) { e.preventDefault(); moveTo(S.cx + k[0] * 48 / S.s, S.cz + k[1] * 48 / S.s); replan(); }
      else if (e.key === "+" || e.key === "=") { e.preventDefault(); zoomStep(1); }
      else if (e.key === "-" || e.key === "_") { e.preventDefault(); zoomStep(-1); }
      else if (e.key === "Enter" || e.key === " ") { e.preventDefault(); pickAt(S.W / 2, S.H / 2); }
      else if (e.key === "m" || e.key === "M") { e.preventDefault(); stepMarker(e.shiftKey ? -1 : 1); }
      else if (e.key === "Escape") { S.point = null; S.target = null; invalidate(); }
      else invalidate();
    });
    cv.addEventListener("blur", function () { S.keys = false; invalidate();
    });
    if (window.ResizeObserver) new ResizeObserver(invalidate).observe(cv); else window.addEventListener("resize", invalidate);
  }

  function start() {
    stone();
    E.VERSIONS.forEach(function (v) { const o = el("option", "", v.id); o.value = v.id; $("verSel").appendChild(o); });
    $("verSel").value = S.version; $("seedIn").value = S.text; $("fromSel").value = S.origin;
    readLink(); bind(); syncChrome(); newWorld();
    try {
      map = window.SeedMap.connect({ worker: $("seedmapWorker").href, engine: $("seedmapEngine").href, wasm: $("seedmapWasm").href });
      map.ready.then(function () { S.engine = "ready"; newWorld(); }, function () { S.engine = "failed"; invalidate(); });
    } catch (_) { S.engine = "failed"; }
    invalidate();
  }
  start();
})();
