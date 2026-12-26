"use strict";
// World map, zoomed right in: the blocks drawn with textures. From 5 screen pixels a block the
// textures fade in over the colour map, and from 8 they are all there is.
//
// What it draws from:
//   - a "which block" tile for each region on screen (GET /api/map/tile?l=b): for every column
//     the block on top, the one under it where the top is water, glass or something small, and
//     four bits of shading. The VM's renderer writes it (scripts/mc-map/mc-map.py, block_image);
//     the page's server checks it before serving it (functions/maps.py, block_names).
//   - one sheet of textures (/static/textures/detail.png): the Pixel Perfection pack's block
//     pictures, packed by scripts/make-detail-sheet.py; credits in textures/CREDITS.md. Nothing
//     of Mojang's: a block the pack has no picture for is drawn in its map colour with a grain.
//
// Both are PNGs read here as bytes, never through a canvas: the numbers in a tile are not a
// colour (a canvas would change them), and the sheet's list of names is a chunk of the file.
// A block's name from a tile is only ever a key into the table below and the sheet's list; it is
// never shown and never becomes part of an address or of the page.
//
// The top of this file touches neither the page nor the network, so the tests run it with node
// (tests/test_mapdetail.py). mapDetailLayer at the end is the part map.js uses.

const MAP_DETAIL_FROM = 5, MAP_DETAIL_FULL = 8;     // screen pixels a block: textures start, textures only
const MAP_DETAIL_TILE = 512, MAP_DETAIL_NAMES = 4096;
// How much of the textures shows at a zoom: 0 (the colour map as it is) to 1.
function mapDetailFade(s) { return Math.max(0, Math.min(1, (s - MAP_DETAIL_FROM) / (MAP_DETAIL_FULL - MAP_DETAIL_FROM))); }

// ---- reading a PNG as bytes
// {w, h, data: the packed pixels, extra: {chunk name: its bytes}} of an 8-bit RGBA PNG, or null.
function mapPngParts(u8) {
  const sig = [137, 80, 78, 71, 13, 10, 26, 10];
  if (!u8 || u8.length < 57 || sig.some((b, i) => u8[i] !== b)) return null;
  const dv = new DataView(u8.buffer, u8.byteOffset, u8.byteLength), parts = [], extra = {};
  let pos = 8, w = 0, h = 0, size = 0, ended = false;
  while (pos + 12 <= u8.length && !ended) {
    const len = dv.getUint32(pos), name = String.fromCharCode(u8[pos + 4], u8[pos + 5], u8[pos + 6], u8[pos + 7]);
    if (len > u8.length - pos - 12) return null;
    const body = u8.subarray(pos + 8, pos + 8 + len);
    if (name === "IHDR") {
      if (pos !== 8 || len !== 13 || body[8] !== 8 || body[9] !== 6 || body[10] || body[11] || body[12]) return null;
      w = dv.getUint32(pos + 8); h = dv.getUint32(pos + 12);
    } else if (name === "IDAT") { parts.push(body); size += len; } else if (name === "IEND") ended = true; else extra[name] = body;
    pos += 12 + len;
  }
  if (!ended || !w || !h || w > 4096 || h > 4096 || !parts.length) return null;
  const data = new Uint8Array(size); let at = 0;
  parts.forEach((p) => { data.set(p, at); at += p.length; });
  return { w, h, data, extra };
}
// The pixels (w*h*4 bytes) from a PNG's unpacked rows, each with its filter undone; null if the size is wrong.
function mapPngPixels(raw, w, h) {
  const n = w * 4;
  if (!raw || raw.length !== (n + 1) * h) return null;
  const out = new Uint8Array(n * h);
  for (let y = 0; y < h; y++) {
    const f = raw[y * (n + 1)], src = y * (n + 1) + 1, dst = y * n, up = dst - n;
    if (f > 4) return null;
    for (let i = 0; i < n; i++) {
      const a = i >= 4 ? out[dst + i - 4] : 0, b = y ? out[up + i] : 0, c = y && i >= 4 ? out[up + i - 4] : 0;
      let add = 0;
      if (f === 1) add = a; else if (f === 2) add = b; else if (f === 3) add = (a + b) >> 1;
      else if (f === 4) { const p = a + b - c, pa = Math.abs(p - a), pb = Math.abs(p - b), pc = Math.abs(p - c); add = pa <= pb && pa <= pc ? a : pb <= pc ? b : c; }
      out[dst + i] = (raw[src + i] + add) & 255;
    }
  }
  return out;
}
// Unpack a PNG's pixel data (zlib). Resolves to bytes; rejects if the browser cannot or the data is bad.
function mapInflate(u8) {
  return new Response(new Blob([u8]).stream().pipeThrough(new DecompressionStream("deflate"))).arrayBuffer().then((b) => new Uint8Array(b));
}
const mapDetailCan = () => typeof DecompressionStream === "function" && typeof Response === "function" && typeof Blob === "function" && typeof ImageData === "function";

// ---- a "which block" tile
// Its list: [{c: [r, g, b], n: the block's name or ""}], place 0 for "nothing"; null if it is not one.
// The same narrow shape the renderer writes and the server checks; checked once more here.
function mapDetailNames(bytes) {
  if (!bytes || bytes.length > MAP_DETAIL_NAMES * 56) return null;
  let text = ""; for (let i = 0; i < bytes.length; i++) text += String.fromCharCode(bytes[i]);
  const lines = text.split("\n");
  if (!lines.length || lines.length > MAP_DETAIL_NAMES) return null;
  const out = [];
  for (const line of lines) {
    const m = /^([0-9a-f]{2})([0-9a-f]{2})([0-9a-f]{2})(?: ([a-z0-9_]{1,48}))?$/.exec(line);
    if (!m || /^(?:(?:[a-z0-9_]*_)?bed|respawn_anchor)$/.test(m[4] || "")) return null;      // never named: see functions/maps.py, BLOCK_PRIVATE_RE
    out.push({ c: [parseInt(m[1], 16), parseInt(m[2], 16), parseInt(m[3], 16)], n: m[4] || "" });
  }
  return out;
}
// A tile from its file: {px: 512*512*4 bytes, names} or null (anything unexpected: no textures there).
function mapDetailTile(buf) {
  const p = mapPngParts(new Uint8Array(buf));
  if (!p || p.w !== MAP_DETAIL_TILE || p.h !== MAP_DETAIL_TILE) return Promise.resolve(null);
  const names = mapDetailNames(p.extra.mcBk);
  if (!names) return Promise.resolve(null);
  return mapInflate(p.data).then((raw) => { const px = mapPngPixels(raw, p.w, p.h); return px ? { px, names } : null; }, () => null);
}
// One column of a tile: {top, under: places in its list (0: none), flags}. Water: flags & 8, and
// flags & 7 is how deep (0 to 7). Else 1: higher than the column to the north, 2: lower, 4: a wall's shadow.
function mapDetailCell(px, x, z) {
  const i = (z * MAP_DETAIL_TILE + x) * 4;
  return { top: (px[i] << 8) | px[i + 1], under: ((px[i + 3] & 15) << 8) | px[i + 2], flags: px[i + 3] >> 4 };
}

// ---- the sheet of textures
// {px, w, tile, at: Map(name -> place), clear: Set(places with see-through pixels), tint: {name: [r, g, b]}} or null.
function mapDetailSheet(buf) {
  const p = mapPngParts(new Uint8Array(buf));
  if (!p || !p.extra.mcTx) return Promise.resolve(null);
  let doc = null;
  try { doc = JSON.parse(String.fromCharCode.apply(null, p.extra.mcTx)); } catch (e) { return Promise.resolve(null); }
  if (!doc || doc.tile !== 16 || !Array.isArray(doc.names) || doc.cols * 16 !== p.w || Math.ceil(doc.names.length / doc.cols) * 16 !== p.h) return Promise.resolve(null);
  return mapInflate(p.data).then((raw) => {
    const px = mapPngPixels(raw, p.w, p.h);
    if (!px) return null;
    return { px, w: p.w, cols: doc.cols, at: new Map(doc.names.map((n, i) => [n, i])), clear: new Set(doc.clear || []), tint: doc.tint || {} };
  }, () => null);
}

// ---- which picture a block gets
// Names that differ between the game and the pack, and blocks whose top is another picture.
const MAP_DETAIL_ALIAS = {
  grass_block: "grass_block_top", dirt_path: "grass_path_top", grass_path: "grass_path_top", water: "water_still", bubble_column: "water_still",
  lava: "lava_still", short_grass: "grass", snow_block: "snow", powder_snow: "snow", wheat: "wheat_stage7", carrots: "carrots_stage3",
  potatoes: "potatoes_stage3", beetroots: "beetroots_stage3", nether_wart: "nether_wart_stage2", sweet_berry_bush: "sweet_berry_bush_stage3",
  cocoa: "cocoa_stage2", magma_block: "magma", farmland: "farmland_moist", fire: "fire_0", soul_fire: "soul_fire_0", bamboo: "bamboo_stalk",
  smooth_sandstone: "sandstone_top", smooth_red_sandstone: "red_sandstone_top", smooth_quartz: "quartz_block_top", frosted_ice: "frosted_ice_0",
  campfire: "campfire_log", soul_campfire: "campfire_log", tripwire: "trip_wire", redstone_wire: "redstone_dust_dot", beehive: "beehive_end",
  sticky_piston: "piston_top_sticky", jack_o_lantern: "pumpkin_top", carved_pumpkin: "pumpkin_top", dried_kelp_block: "dried_kelp_top",
  moving_piston: "piston_top", cut_copper: "", iron_bars: "iron_bars",
};
// A part of a block: what it is made of gives the picture, and `kind` says how it is drawn.
const MAP_DETAIL_PART = /^(.*?)_(slab|stairs|wall|fence_gate|fence|pressure_plate|button|carpet|door|wall_hanging_sign|hanging_sign|wall_sign|sign|pane)$/;
const MAP_DETAIL_PART_KIND = { wall: "wall", fence: "fence", fence_gate: "bar", door: "bar", sign: "bar", wall_sign: "bar", hanging_sign: "bar", wall_hanging_sign: "bar", pane: "pane", button: "dot" };
// Small things with no picture of their top: a dot of the block's own colour.
const MAP_DETAIL_DOT = /(^|_)(torch|lantern|candle|lever|end_rod|chain|flower_pot|sea_pickle|turtle_egg|lightning_rod|skull|head)$|^potted_/;
// How a block of this name is drawn: {t: the picture's place in the sheet (-1: none, its colour
// with a grain), kind, tint: the picture's mean colour if the page recolours it, or null}.
// kind: full | over (a picture with gaps, over what is under) | leaves | water | glass | pane |
// fence | wall | bar | dot | tuft (small, no picture: specks over what is under).
function mapDetailLook(name, sheet) {
  const has = (n) => sheet.at.has(n);
  const pick = (b, part) => {
    if (!part && Object.prototype.hasOwnProperty.call(MAP_DETAIL_ALIAS, b)) return has(MAP_DETAIL_ALIAS[b]) ? MAP_DETAIL_ALIAS[b] : null;
    for (const n of [b + "_top", b, b + "s", b + "_planks", b + "_block_top", b + "_block"]) if (has(n)) return n;
    return null;
  };
  let n = String(name || "").replace(/^(waxed_|infested_)/, ""), kind = "", tex = null;
  if (!n) return { t: -1, kind: "full", tint: null };
  if (MAP_DETAIL_DOT.test(n) && n !== "sea_lantern" && n !== "jack_o_lantern") return { t: -1, kind: "dot", tint: null };
  if (/_(wood|hyphae)$/.test(n)) {                        // bark on every side
    const log = n.replace(/_wood$/, "_log").replace(/_hyphae$/, "_stem");
    tex = has(log) ? log : null;
  } else {
    const m = MAP_DETAIL_PART.exec(n);
    if (m && n !== "iron_bars") {
      kind = MAP_DETAIL_PART_KIND[m[2]] || "full";
      tex = pick(m[2] === "carpet" ? m[1] + "_wool" : m[1], true);
    } else tex = pick(n);
    if (n === "iron_bars") kind = "pane";
  }
  const t = tex === null ? -1 : sheet.at.get(tex);
  if (!kind) {
    kind = n === "water" || n === "bubble_column" ? "water" : /_leaves$/.test(n) ? "leaves" : /glass$/.test(n) ? "glass"
      : t >= 0 && sheet.clear.has(t) ? "over" : "full";
  }
  return { t, kind, tint: tex !== null && sheet.tint[tex] ? sheet.tint[tex] : null };
}
// Every entry of a tile's list, ready to paint: the look, the colour, the picture's corner in the
// sheet and what each channel of a recoloured picture is multiplied by.
function mapDetailLooks(names, sheet) {
  return names.map((e, i) => {
    const L = mapDetailLook(e.n, sheet);
    L.c = e.c; L.seed = (e.c[0] * 31 + e.c[1] * 57 + e.c[2] * 91 + i * 7) | 0;
    if (L.t >= 0) { L.ox = (L.t % sheet.cols) * 16; L.oy = Math.floor(L.t / sheet.cols) * 16; }
    L.f = L.tint ? [e.c[0] / Math.max(1, L.tint[0]), e.c[1] / Math.max(1, L.tint[1]), e.c[2] / Math.max(1, L.tint[2])] : null;
    return L;
  });
}
// 0 to 1, always the same for the same three whole numbers: the grain, and where specks go.
function mapDetailHash(a, b, c) {
  let n = (Math.imul(a, 374761393) + Math.imul(b, 668265263) + Math.imul(c, 1274126177)) | 0;
  n = Math.imul(n ^ (n >>> 13), 1274126177); n ^= n >>> 16;
  return (n >>> 0) / 4294967296;
}

// ---- painting
// One chunk (16 by 16 blocks) of a tile as pixels: a Uint8ClampedArray of (16*res)^2 RGBA, `res`
// pixels a block (16: every texel; 8: every other one), or null if nothing is drawn in it.
// tile: {px, names, looks (mapDetailLooks)}; cx, cz: the chunk inside the tile, 0 to 31.
function mapDetailPaint(tile, sheet, cx, cz, res) {
  const T = MAP_DETAIL_TILE, px = tile.px, looks = tile.looks, sp = sheet.px, sw = sheet.w;
  const n = 16 * res, step = 16 / res, out = new Uint8ClampedArray(n * n * 4);
  let r = 0, g = 0, b = 0, a = 0, any = false;
  // The colour of a block's picture at a texel (r, g, b, a). No picture: its map colour with a grain.
  const texel = (L, u, v) => {
    if (L.t < 0) { const k = 0.93 + 0.14 * mapDetailHash(u, v, L.seed); r = L.c[0] * k; g = L.c[1] * k; b = L.c[2] * k; a = 255; return; }
    const o = ((L.oy + v) * sw + L.ox + u) * 4;
    r = sp[o]; g = sp[o + 1]; b = sp[o + 2]; a = sp[o + 3];
    if (L.f) { r = Math.min(255, r * L.f[0]); g = Math.min(255, g * L.f[1]); b = Math.min(255, b * L.f[2]); }
  };
  // The same with no gaps: where the picture is see-through, the block's own colour.
  const solid = (L, u, v) => { texel(L, u, v); if (a < 255) { const k = a / 255; r = r * k + L.c[0] * (1 - k); g = g * k + L.c[1] * (1 - k); b = b * k + L.c[2] * (1 - k); a = 255; } };
  const kindAt = (x, z) => { if (x < 0 || z < 0 || x >= T || z >= T) return ""; const i = (z * T + x) * 4, t = (px[i] << 8) | px[i + 1]; return t && looks[t] ? looks[t].kind : ""; };
  for (let bz = 0; bz < 16; bz++) for (let bx = 0; bx < 16; bx++) {
    const x = cx * 16 + bx, z = cz * 16 + bz, i = (z * T + x) * 4;
    const top = (px[i] << 8) | px[i + 1], L = looks[top];
    if (!top || !L) continue;
    any = true;
    const U = looks[((px[i + 3] & 15) << 8) | px[i + 2]] && (((px[i + 3] & 15) << 8) | px[i + 2]) ? looks[((px[i + 3] & 15) << 8) | px[i + 2]] : null;
    // a small block with no picture (the renderer looked under it): specks over what it stands on
    const flags = px[i + 3] >> 4, kind = L.kind === "full" && L.t < 0 && U ? "tuft" : L.kind, water = kind === "water", depth = flags & 7;
    const shape = kind === "fence" || kind === "wall" || kind === "pane";
    const N = shape && kindAt(x, z - 1) === kind, S = shape && kindAt(x, z + 1) === kind, W = shape && kindAt(x - 1, z) === kind, E = shape && kindAt(x + 1, z) === kind;
    const alone = !(N || S || W || E);
    for (let pv = 0; pv < res; pv++) for (let pu = 0; pu < res; pu++) {
      const u = pu * step, v = pv * step;
      let R, G, B;
      // what is under: the block below, or (none known) the block's own colour, darker
      if (U && kind !== "full" && kind !== "leaves") { solid(U, u, v); R = r; G = g; B = b; } else { R = L.c[0] * 0.6; G = L.c[1] * 0.6; B = L.c[2] * 0.6; }
      if (kind === "full") { solid(L, u, v); R = r; G = g; B = b; }
      else if (water) {
        texel(L, u, v);
        const k = U ? 0.55 + depth * 0.05 : 1, dim = 1 - depth * 0.045;
        R = (R * (1 - k) + r * k) * dim; G = (G * (1 - k) + g * k) * dim; B = (B * (1 - k) + b * k) * dim;
      } else if (kind === "leaves") {
        R = L.c[0] * 0.55; G = L.c[1] * 0.55; B = L.c[2] * 0.55;
        texel(L, u, v); if (a) { R = r; G = g; B = b; }
      } else if (kind === "over") {
        if (!U) { R = L.c[0] * 0.8; G = L.c[1] * 0.8; B = L.c[2] * 0.8; }
        texel(L, u, v); if (a) { const k = a / 255; R = R * (1 - k) + r * k; G = G * (1 - k) + g * k; B = B * (1 - k) + b * k; }
      } else if (kind === "glass") {
        if (!U) { R = L.c[0] * 0.85; G = L.c[1] * 0.85; B = L.c[2] * 0.85; }
        R = R * 0.78 + L.c[0] * 0.22; G = G * 0.78 + L.c[1] * 0.22; B = B * 0.78 + L.c[2] * 0.22;      // a wash of the glass's colour
        if (L.t >= 0) { texel(L, u, v); if (a) { R = R * 0.3 + r * 0.7; G = G * 0.3 + g * 0.7; B = B * 0.3 + b * 0.7; } }
        else if (u === 0 || v === 0 || u >= 15 || v >= 15) { R = R * 0.6 + 255 * 0.4; G = G * 0.6 + 255 * 0.4; B = B * 0.6 + 255 * 0.4; }
      } else {
        // a small shape of the block's picture (or colour) over what is under
        let inside = false, edge = false;
        if (kind === "fence") inside = (u >= 6 && u <= 9 && v >= 6 && v <= 9) || (u >= 7 && u <= 8 && ((N && v < 6) || (S && v > 9))) || (v >= 7 && v <= 8 && ((W && u < 6) || (E && u > 9)));
        else if (kind === "wall") inside = (u >= 4 && u <= 11 && v >= 4 && v <= 11) || (u >= 5 && u <= 10 && ((N && v < 4) || (S && v > 11))) || (v >= 5 && v <= 10 && ((W && u < 4) || (E && u > 11)));
        else if (kind === "pane") inside = (u >= 7 && u <= 8 && (alone || (N && v <= 8) || (S && v >= 7))) || (v >= 7 && v <= 8 && (alone || (W && u <= 8) || (E && u >= 7)));
        else if (kind === "bar") inside = v >= 6 && v <= 9;
        else if (kind === "dot") { inside = u >= 5 && u <= 10 && v >= 5 && v <= 10; edge = inside && (u === 5 || u === 10 || v === 5 || v === 10); }
        else inside = u >= 2 && u <= 13 && v >= 2 && v <= 13 && mapDetailHash(u >> 1, v >> 1, L.seed + 5) < 0.42;      // tuft
        if (inside) {
          solid(L, u, v);
          if (edge) { r *= 0.55; g *= 0.55; b *= 0.55; }
          R = r; G = g; B = b;
        }
      }
      if (!water) {
        if (flags & 1) { R += (255 - R) * 0.13; G += (255 - G) * 0.13; B += (255 - B) * 0.13; }
        else if (flags & 2) { R *= 0.82; G *= 0.82; B *= 0.82; }
        if ((flags & 4) && v < 3) { R *= 0.7; G *= 0.7; B *= 0.7; }
      }
      const o = ((bz * res + pv) * n + bx * res + pu) * 4;
      out[o] = R; out[o + 1] = G; out[o + 2] = B; out[o + 3] = 255;
    }
  }
  return any ? out : null;
}
// The chunks a view touches: {x0, x1, z0, z1}, in chunks of the world.
function mapDetailChunks(cx, cz, s, w, h) {
  return { x0: Math.floor((cx - w / 2 / s) / 16), x1: Math.floor((cx + w / 2 / s) / 16), z0: Math.floor((cz - h / 2 / s) / 16), z1: Math.floor((cz + h / 2 / s) / 16) };
}

// How many bytes of painted chunks are kept for a screen of this size (CSS pixels): less on a
// phone. What is on screen is always kept, whatever this says.
function mapDetailBudget(w, h) { return w * h < 600000 ? 16e6 : 40e6; }

// ---- the layer map.js draws
// mapDetailLayer({get(url) -> Promise of an ArrayBuffer (the map's own request, with the key),
//                 sheet(url) -> the same for a static file, redraw()})
// Returns {paint(g, v), clear()} or null where the browser cannot read the files (then the map
// stays the colour map at every zoom). v: {world, dim, blocks: {"x_z": version}, cx, cz, s, W, H,
// fade, sx(x), sz(z)}. Chunks are painted once and kept (the most recently used), a few each
// frame, so a first look at a place fills in over a few frames with the colour map under it.
function mapDetailLayer(o) {
  if (!mapDetailCan()) return null;
  // The server writes the sheet's content hash into this address when it serves this file
  // (functions/main.py, _version_assets), so the browser keeps the sheet for good.
  const SHEET = "/static/textures/detail.png", BUDGET = 7;                // ms of painting a frame
  let sheet = null, sheetState = "", sheetRetry = 0, tick = 0, kept = 0;   // kept: bytes of painted chunks
  const tiles = new Map(), chunks = new Map();                             // base -> {ver, data, want, state, retry}; key -> {c, used}
  function needSheet() {
    if (sheet || sheetState === "load" || (sheetState === "bad" && Date.now() < sheetRetry)) return;
    sheetState = "load";
    o.sheet(SHEET).then(mapDetailSheet).then((sh) => { if (!sh) throw new Error("sheet"); sheet = sh; sheetState = "ok"; o.redraw(); })
      .catch(() => { sheetState = "bad"; sheetRetry = Date.now() + 30000; });
  }
  // The tile of a region, at the version the index names; while a newer one loads, the one that was there.
  function tile(v, rx, rz) {
    const ver = v.blocks[rx + "_" + rz];
    if (ver === undefined) return null;
    const base = v.world + "/" + v.dim + "/" + rx + "_" + rz;
    let t = tiles.get(base);
    if (!t) { t = { ver: null, data: null, state: "", retry: 0 }; tiles.set(base, t); }
    t.used = ++tick;
    if (t.ver !== ver && t.state !== "load" && !(t.state === "bad" && Date.now() < t.retry)) {
      t.state = "load";
      o.get("/api/map/tile?d=" + v.dim + "&l=b&x=" + rx + "&z=" + rz + "&v=" + ver).then(mapDetailTile).then((d) => {
        if (!d) throw new Error("tile");
        d.looks = mapDetailLooks(d.names, sheet); t.data = d; t.ver = ver; t.state = "ok"; o.redraw();
      }).catch(() => { t.state = "bad"; t.retry = Date.now() + 20000; });
    }
    if (tiles.size > 12) {
      const old = Array.from(tiles.entries()).filter((e) => e[1].state !== "load").sort((a, b) => a[1].used - b[1].used)[0];
      if (old && old[1] !== t) tiles.delete(old[0]);
    }
    return t.data ? t : null;
  }
  function paint(g, v) {
    needSheet();
    if (!sheet || !(v.fade > 0)) return;
    const res = v.s > 8 ? 16 : 8, r = mapDetailChunks(v.cx, v.cz, v.s, v.W, v.H), t0 = performance.now();
    const count = (r.x1 - r.x0 + 1) * (r.z1 - r.z0 + 1);
    if (count > 1600) return;
    let more = false;
    const frame = tick;                                                    // a chunk used after this is on screen now
    g.save(); g.globalAlpha = v.fade; g.imageSmoothingEnabled = false;
    for (let gz = r.z0; gz <= r.z1; gz++) for (let gx = r.x0; gx <= r.x1; gx++) {
      const t = tile(v, gx >> 5, gz >> 5);
      if (!t) continue;
      const key = v.world + "/" + v.dim + "/" + gx + "_" + gz + "/" + t.ver + "/" + res;
      let c = chunks.get(key);
      if (!c) {
        if (performance.now() - t0 > BUDGET) { more = true; continue; }
        const data = mapDetailPaint(t.data, sheet, gx & 31, gz & 31, res);
        c = { c: null, used: 0, bytes: data ? data.length : 0 };
        kept += c.bytes;
        if (data) {
          c.c = document.createElement("canvas"); c.c.width = c.c.height = 16 * res;
          c.c.getContext("2d").putImageData(new ImageData(data, 16 * res, 16 * res), 0, 0);
        }
        chunks.set(key, c);
      }
      c.used = ++tick;
      if (!c.c) continue;
      const x0 = v.sx(gx * 16), z0 = v.sz(gz * 16);
      g.drawImage(c.c, x0, z0, v.sx(gx * 16 + 16) - x0, v.sz(gz * 16 + 16) - z0);
    }
    g.restore();
    // Over the budget: the chunks used longest ago go, never one that is on screen.
    const budget = mapDetailBudget(v.W, v.H);
    if (kept > budget * 1.25 || chunks.size > 4000) {
      for (const e of Array.from(chunks.entries()).sort((a, b) => a[1].used - b[1].used)) {
        if ((kept <= budget && chunks.size <= 3000) || e[1].used > frame) break;
        kept -= e[1].bytes; chunks.delete(e[0]);
      }
    }
    if (more) o.redraw();
  }
  return { paint, clear() { tiles.clear(); chunks.clear(); kept = 0; } };
}
