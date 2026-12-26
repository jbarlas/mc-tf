"use strict";
// ======================================================================
// Block engine: original procedural textures, a periodic block world,
// the dog companion, weather and sky. (v1: static camera, no player.)
// ======================================================================
const TS = 16, ROWS = 10, H = ROWS * TS, PW = 72;            // block size, rows, low-res height, world period (blocks)
const AIR = 0, GRASS = 1, DIRT = 2, STONE = 3, LOG = 4, LEAF = 5, WATER = 6, FARM = 7, SAND = 8;
const SOLID = [0, 1, 1, 1, 0, 0, 0, 1, 1];   // logs and leaves are background: walk in front of trees
const bgc = document.getElementById("bg"), bx = bgc.getContext("2d");
const fgc = document.getElementById("fg"), fx = fgc.getContext("2d");
let W = 320;

function rng(seed) { return function () { seed |= 0; seed = seed + 0x6D2B79F5 | 0; let t = Math.imul(seed ^ seed >>> 15, 1 | seed); t = t + Math.imul(t ^ t >>> 7, 61 | t) ^ t; return ((t ^ t >>> 14) >>> 0) / 4294967296; }; }
const lerp = (a, b, t) => a + (b - a) * t;
const mod = (a, n) => ((a % n) + n) % n;
const clamp = (v, a, b) => Math.max(a, Math.min(b, v));
const shade = (c, f) => c.map((v) => clamp(Math.round(v * f), 0, 255));
const rgb = (c, a) => a === undefined ? "rgb(" + c.join(",") + ")" : "rgba(" + c.join(",") + "," + a + ")";
const mixc = (a, b, t) => a.map((v, i) => Math.round(lerp(v, b[i], t)));
function pick(r, cols, w) { let s = 0; for (const x of w) s += x; let t = r() * s; for (let i = 0; i < cols.length; i++) { if ((t -= w[i]) < 0) return cols[i]; } return cols[0]; }

// ---------------------------------------------------------------- textures (all original)
function texCanvas(size, paint) {
  const c = document.createElement("canvas"); c.width = c.height = size;
  const g = c.getContext("2d"), img = g.createImageData(size, size);
  paint((x, y, col, a) => { const i = (y * size + x) * 4; img.data[i] = col[0]; img.data[i + 1] = col[1]; img.data[i + 2] = col[2]; img.data[i + 3] = a === undefined ? 255 : a; });
  g.putImageData(img, 0, 0); return c;
}
const PAL = {
  dirt: [[121, 85, 58], [134, 96, 66], [108, 75, 50], [94, 64, 42], [146, 106, 72]],
  grass: [[96, 160, 60], [110, 176, 70], [84, 142, 50], [124, 190, 80]],
  snow: [[240, 244, 250], [226, 232, 244], [250, 252, 255]],
  stone: [[125, 125, 125], [136, 136, 136], [112, 112, 112], [100, 100, 104], [146, 146, 146]],
  log: [[110, 80, 48], [96, 68, 40], [124, 90, 56], [86, 60, 35]],
  leaf: [[60, 132, 44], [74, 150, 54], [48, 112, 36], [38, 94, 28]],
  farm: [[92, 60, 36], [80, 52, 30], [104, 68, 42]],
  sand: [[214, 198, 140], [226, 210, 152], [200, 184, 128]],
};
function tDirt(seed, f = 1) { const r = rng(seed); return texCanvas(TS, (p) => { for (let y = 0; y < TS; y++) for (let x = 0; x < TS; x++) p(x, y, shade(pick(r, PAL.dirt, [5, 3, 3, 1.5, 1]), f)); }); }
function tGrassSide(seed, snow) {
  // green overhang: 3-4 px band, with irregular drips down to 6-7 px, darker underside
  const r = rng(seed); return texCanvas(TS, (p) => {
    for (let y = 0; y < TS; y++) for (let x = 0; x < TS; x++) p(x, y, pick(r, PAL.dirt, [5, 3, 3, 1.5, 1]));
    let prev = 4;
    for (let x = 0; x < TS; x++) {
      let d = clamp(prev + Math.floor(r() * 3) - 1, 3, 5); if (r() < 0.22) d += 2 + Math.floor(r() * 2); prev = Math.min(d, 5);
      for (let y = 0; y < d; y++) {
        const c = snow ? pick(r, PAL.snow, [3, 2, 2]) : pick(r, PAL.grass, [4, 3, 2, 1]);
        p(x, y, y === d - 1 ? shade(c, 0.72) : y === 0 ? shade(c, 1.1) : c);
      }
    }
  });
}
function tStone(seed, ore) {
  const r = rng(seed); return texCanvas(TS, (p) => {
    const px = []; for (let y = 0; y < TS; y++) for (let x = 0; x < TS; x++) px.push(pick(r, PAL.stone, [5, 3, 3, 1, 1]));
    for (let k = 0; k < 5; k++) {   // cracks: short dark runs with a light lip
      let x = Math.floor(r() * TS), y = Math.floor(r() * TS);
      for (let n = 0; n < 3 + Math.floor(r() * 3); n++) { px[mod(y, TS) * TS + mod(x, TS)] = [88, 88, 92]; px[mod(y - 1, TS) * TS + mod(x, TS)] = [150, 150, 150]; x += 1; y += r() < 0.4 ? 1 : 0; }
    }
    if (ore) for (let k = 0; k < 3; k++) {   // our own ore specks: small 2x2 / L clusters
      const cx = 2 + Math.floor(r() * 11), cy = 2 + Math.floor(r() * 11), col = ore;
      [[0, 0], [1, 0], [0, 1], [1, 1], [2, 1]].forEach(([dx, dy], i) => { if (i < 4 || r() < 0.5) px[(cy + dy) * TS + cx + dx] = i === 0 ? shade(col, 1.25) : col; });
    }
    px.forEach((c, i) => p(i % TS, Math.floor(i / TS), c));
  });
}
function tLog(seed) {
  // oak-like bark: vertical grooves that wander, light ridges beside them
  const r = rng(seed); return texCanvas(TS, (p) => {
    const g = []; for (let i = 0; i < TS * TS; i++) g.push(PAL.log[r() < 0.5 ? 0 : 2]);
    for (let k = 0; k < 5; k++) {
      let x = Math.floor(r() * TS);
      for (let y = 0; y < TS; y++) { g[y * TS + mod(x, TS)] = [70, 48, 28]; g[y * TS + mod(x + 1, TS)] = [134, 100, 62]; if (r() < 0.2) x += r() < 0.5 ? -1 : 1; }
    }
    g.forEach((c, i) => p(i % TS, Math.floor(i / TS), c));
  });
}
function tLeaf(seed, snow) {
  // clumpy leaves with transparent holes so the sky shows through
  const r = rng(seed); return texCanvas(TS, (p) => {
    for (let y = 0; y < TS; y++) for (let x = 0; x < TS; x++) {
      if (r() < 0.13) { p(x, y, [0, 0, 0], 0); continue; }
      let c = pick(r, PAL.leaf, [4, 3, 2, 1]);
      if ((x + y * 2) % 5 === 0) c = shade(c, 1.18); else if ((x * 3 + y) % 7 === 0) c = shade(c, 0.7);
      if (snow && y < 5 && r() < 0.6 - y * 0.1) c = pick(r, PAL.snow, [3, 2, 2]);
      p(x, y, c);
    }
  });
}
function tFarm(seed) { const r = rng(seed); return texCanvas(TS, (p) => { for (let y = 0; y < TS; y++) for (let x = 0; x < TS; x++) { let c = pick(r, PAL.farm, [3, 2, 2]); if (y % 5 === 0) c = shade(c, 0.78); if (y < 2) c = shade(c, 0.85); p(x, y, c); } }); }
function tSand(seed) { const r = rng(seed); return texCanvas(TS, (p) => { for (let y = 0; y < TS; y++) for (let x = 0; x < TS; x++) p(x, y, pick(r, PAL.sand, [3, 2, 2])); }); }
function tWater(frame) {
  const r = rng(77); return texCanvas(TS, (p) => {
    for (let y = 0; y < TS; y++) for (let x = 0; x < TS; x++) {
      let c = r() < 0.3 ? [62, 114, 216] : [52, 104, 206];
      if ((y + frame * 2) % 8 === 0 && ((x + y * 3) % 7) < 4) c = [110, 160, 240];
      p(x, y, c, 205);
    }
  });
}
function tPlanks() {
  const r = rng(5); return texCanvas(TS, (p) => {
    const base = [[188, 142, 88], [178, 134, 82], [196, 150, 94], [182, 138, 85]];
    for (let y = 0; y < TS; y++) { const k = y >> 2, b = base[k]; for (let x = 0; x < TS; x++) { let c = shade(b, 0.94 + r() * 0.1); if (y % 4 === 3) c = shade(b, 0.8); if (x === (k * 5 + 3) % 16) c = shade(b, 0.82); p(x, y, c); } }
  });
}
const TEX = {};
function buildTextures() {
  TEX.dirt = [1, 2, 3, 4].map((s) => tDirt(s));
  TEX.grass = [1, 2, 3, 4].map((s) => tGrassSide(10 + s, false));
  TEX.snowGrass = [1, 2, 3, 4].map((s) => tGrassSide(20 + s, true));
  TEX.stone = [tStone(31), tStone(32), tStone(33)]; TEX.ore = [tStone(34, [40, 40, 44]), tStone(36, [196, 150, 112])];
  TEX.log = [tLog(41), tLog(42)];
  TEX.leaf = [tLeaf(51), tLeaf(52)]; TEX.snowLeaf = [tLeaf(53, true), tLeaf(54, true)];
  TEX.farm = [tFarm(61), tFarm(62)]; TEX.sand = [tSand(71)];
  TEX.water = [0, 1, 2, 3].map(tWater);
  // Stone buttons are always our own texture. Planks and dirt for the UI come
  // from the pack, straight from app.css; proceduralUi() below is the fallback.
  document.documentElement.style.setProperty("--tex-stone", "url(" + tStone(35).toDataURL() + ")");
}
function proceduralUi() {
  const css = (c) => "url(" + c.toDataURL() + ")", root = document.documentElement.style;
  root.setProperty("--tex-planks", css(tPlanks()));
  root.setProperty("--tex-dirt", css(tDirt(9, 0.42)));
}

// ---------------------------------------------------------------- texture pack (swappable)
// One map from our block names to files in textures/. Swap the pack by
// replacing that folder (and this map if names differ). Anything missing or
// failing to load keeps the procedural texture above, so the page never breaks.
// Served same-origin from /static/textures/ (credits and licence beside them).
const SHEET_TILES = ["grass_block_side", "grass_block_snow", "dirt", "stone", "coal_ore", "iron_ore", "oak_log", "oak_leaves",
  "sand", "farmland", "grass", "dandelion", "poppy", "oxeye_daisy", "wheat_stage5", "wheat_stage6", "wheat_stage7", "oak_planks"];
const SHEET_COLS = 16, WATER_FRAMES = 16;
const TEXTURE_MAP = {
  grass:     { file: "grass_block_side" },
  snowGrass: { file: "grass_block_snow" },
  dirt:      { file: "dirt" },
  stone:     { file: "stone" },
  ore:       { files: ["coal_ore", "iron_ore"] },
  log:       { file: "oak_log" },
  leaf:      { file: "oak_leaves", tint: "#5fa83a" },         // grey in the pack; tinted at runtime like a biome colour
  snowLeaf:  { file: "oak_leaves", tint: "#7fa878", snow: true },
  sand:      { file: "sand" },
  farm:      { file: "farmland" },
  tuft:      { file: "grass", tint: "#6fb043" },
  flowers:   { files: ["dandelion", "poppy", "oxeye_daisy", "dandelion"] },
  wheat:     { files: ["wheat_stage6", "wheat_stage7", "wheat_stage7"] },
};
// One image holds every tile (scripts/make-texture-sheet.py packs them, pixel
// for pixel): one request, cached for good under its versioned address.
const SHEET_SRC = "/static/textures/sheet.png";
const UI_TILES = ["/static/textures/oak_planks.png", "/static/textures/dirt.png"];   // the two app.css uses
function cut(im, sx, sy, tint, snow) {
  const c = document.createElement("canvas"); c.width = c.height = TS; const g = c.getContext("2d");
  g.imageSmoothingEnabled = false; g.drawImage(im, sx, sy, TS, TS, 0, 0, TS, TS);
  if (tint) {   // multiply tint, then restore the original alpha (holes stay holes)
    g.globalCompositeOperation = "multiply"; g.fillStyle = tint; g.fillRect(0, 0, TS, TS);
    g.globalCompositeOperation = "destination-in"; g.drawImage(im, sx, sy, TS, TS, 0, 0, TS, TS);
    g.globalCompositeOperation = "source-over";
  }
  if (snow) { const r = rng(7); g.globalCompositeOperation = "source-atop"; g.fillStyle = "#eef3fa"; for (let x = 0; x < TS; x++) g.fillRect(x, 0, 1, 1 + Math.floor(r() * 3)); g.globalCompositeOperation = "source-over"; }
  return c;
}
// Resolves true when the pack is in use, false when the built-in procedural
// textures stay (the image is missing or the wrong size). Never rejects.
let packLoaded = false;
function loadUiTiles() {
  return Promise.all(UI_TILES.map((src) => new Promise((done) => {
    const im = new Image(); im.onload = () => done(im.width === TS); im.onerror = () => done(false); im.src = src;
  }))).then((oks) => { if (!oks.every(Boolean)) proceduralUi(); });
}
function loadTexturePack() {
  return new Promise((done) => {
    const im = new Image();
    im.onerror = () => done(false);
    im.onload = () => {
      try {
        const waterRow = Math.ceil(SHEET_TILES.length / SHEET_COLS);
        if (im.width !== SHEET_COLS * TS || im.height !== (waterRow + 1) * TS) throw new Error("not the sheet");
        const tile = (name, m) => { const i = SHEET_TILES.indexOf(name); if (i < 0) throw new Error(name); return cut(im, (i % SHEET_COLS) * TS, Math.floor(i / SHEET_COLS) * TS, m.tint, m.snow); };
        const next = {};
        for (const [key, m] of Object.entries(TEXTURE_MAP)) next[key] = (m.files || [m.file]).map((n) => tile(n, m));
        next.water = Array.from({ length: WATER_FRAMES }, (_, i) => cut(im, i * TS, waterRow * TS));
        Object.assign(TEX, next);
        packLoaded = true;
        paintLayers(); if (!animating()) paint(0);
      } catch (e) { /* keep the procedural textures */ }
      done(packLoaded);
    };
    im.src = SHEET_SRC;
  });
}

// ---------------------------------------------------------------- world
let grid = new Uint8Array(PW * ROWS), layer = null, farLayer = null, deco = [], fires = [];
const cell = (c, r) => (r < 0 ? AIR : r >= ROWS ? (WORLD.kind === "island" ? AIR : STONE) : grid[r * PW + mod(c, PW)]);
const setc = (c, r, v) => { if (r >= 0 && r < ROWS) grid[r * PW + mod(c, PW)] = v; };
const solidCell = (c, r) => SOLID[cell(c, r)] === 1;
const P = (c, k, ph) => Math.sin(2 * Math.PI * c * k / PW + ph);
const WORLD = { kind: "meadow", snow: false };
function surfaceRow(c) { for (let r = 0; r < ROWS; r++) if (solidCell(c, r)) return r; return -1; }

function column(c, surf, top = GRASS) { for (let r = surf; r < ROWS; r++) setc(c, r, r === surf ? top : r < surf + 3 ? DIRT : STONE); }
function tree(c, r0, rr) {
  // oak-style canopy in side view: 3 wide on top, 5 wide below, trunk shows through the lower layer
  const h = 3 + Math.floor(rr() * 2);
  for (let k = 1; k <= h; k++) setc(c, r0 - k, LOG);
  const top = r0 - h;   // highest trunk cell
  const rows = [[-2, 1], [-1, 2], [0, 2], [1, 1]];   // [dy from top, half width]
  for (const [dy, hw] of rows) for (let dx = -hw; dx <= hw; dx++) {
    if (Math.abs(dx) === hw && hw === 2 && (dy === 0 || dy === -1) && rr() < 0.25) continue;   // nibble a corner
    if (dy === 1 && dx === 0) continue;
    if (cell(c + dx, top + dy) === AIR) setc(c + dx, top + dy, LEAF);
  }
}
function buildWorld(kind, snow) {
  WORLD.kind = kind; WORLD.snow = snow;
  grid = new Uint8Array(PW * ROWS); deco = []; fires = [];
  const r = rng(kind.length * 97 + 3);
  if (kind === "meadow") {
    for (let c = 0; c < PW; c++) column(c, ROWS - Math.round(3.4 + 0.9 * P(c, 2, 0) + 0.6 * P(c, 5, 1) + 0.4 * P(c, 9, 2)));
    { const s0 = surfaceRow(32); for (let c = 29; c <= 35; c++) { for (let r = 0; r < ROWS; r++) setc(c, r, AIR); column(c, s0); }   // flat ground around the pond
      for (let c = 30; c <= 34; c++) { setc(c, s0, WATER); setc(c, s0 + 1, SAND); } }   // 1 deep: always walk-and-hop out
    [6, 20, 46, 60].forEach((c) => tree(c, surfaceRow(c), r));
    for (let c = 0; c < PW; c++) { const s = surfaceRow(c); if (cell(c, s) === GRASS && cell(c, s - 1) === AIR && r() < 0.35) deco.push({ c, r: s - 1, k: r() < 0.55 ? "tall" : "flower", v: Math.floor(r() * 4) }); }
  } else if (kind === "island") {
    let c = 1, prevTop = 6;
    while (c < PW - 4) {
      let w = 4 + Math.floor(r() * 4); if (PW - c - w < 6) w = PW - c;   // last island ends at the wrap so its gap is one block too
      const top = clamp(prevTop + Math.floor(r() * 3) - 1, 5, 7);
      for (let k = 0; k < 4; k++) for (let x = c + k; x < c + w - k; x++) setc(x, top + k, k === 0 ? GRASS : k === 1 ? DIRT : STONE);
      if (w >= 6) tree(c + 1, top, r);
      for (let x = c; x < c + w; x++) if (cell(x, top - 1) === AIR && r() < 0.3) deco.push({ c: x, r: top - 1, k: r() < 0.5 ? "tall" : "flower", v: Math.floor(r() * 4) });
      prevTop = top; c += w + 1;   // one-block gaps: always jumpable
    }
  } else if (kind === "camp") {
    for (let c = 0; c < PW; c++) column(c, ROWS - Math.round(3 + 0.6 * P(c, 3, 0) + 0.4 * P(c, 7, 1)));
    [3, 13, 21, 29, 37, 52, 61, 68].forEach((c) => tree(c, surfaceRow(c), r));
    fires = [9, 44];
    for (let c = 0; c < PW; c++) { const s = surfaceRow(c); if (cell(c, s - 1) === AIR && r() < 0.25 && !fires.includes(c)) deco.push({ c, r: s - 1, k: "tall", v: 0 }); }
  } else { // golden field
    for (let c = 0; c < PW; c++) {
      const s = ROWS - 3;
      column(c, s, c % 8 === 4 ? WATER : FARM);
      if (c % 8 === 4) setc(c, s + 1, DIRT);
      else if (r() < 0.9) deco.push({ c, r: s - 1, k: "wheat", v: Math.floor(r() * 3) });
    }
    for (let c = 28; c <= 31; c++) { const s = surfaceRow(c); setc(c, s - 1, GRASS); setc(c, s, DIRT); deco = deco.filter((d) => d.c !== c); }
    [14, 50].forEach((c) => { const s = surfaceRow(c); setc(c, s, DIRT); deco = deco.filter((d) => d.c !== c); tree(c, s, r); });
  }
  paintLayers();
}
function texFor(t, c, r) {
  const v = (c * 7 + r * 13) & 3, at = (a, i) => a[i % a.length];
  switch (t) {
    case GRASS: return at(WORLD.snow ? TEX.snowGrass : TEX.grass, v);
    case DIRT: return at(TEX.dirt, v);
    case STONE: return (c * 5 + r * 3) % 11 === 0 ? TEX.ore[0] : (c * 7 + r) % 17 === 0 ? TEX.ore[1] : at(TEX.stone, v);
    case LOG: return at(TEX.log, v); case LEAF: return at(WORLD.snow ? TEX.snowLeaf : TEX.leaf, v);
    case FARM: return at(TEX.farm, v); case SAND: return at(TEX.sand, v);
  }
  return null;
}
function paintDeco(g, d) {
  const x = d.c * TS, y = d.r * TS;
  const ext = d.k === "tall" ? TEX.tuft : d.k === "flower" ? TEX.flowers : d.k === "wheat" ? TEX.wheat : null;
  if (ext && ext.length) { g.drawImage(ext[d.v % ext.length], x, y); return; }
  if (d.k === "tall") {
    g.fillStyle = WORLD.snow ? "#dfe8f2" : "#5fae3a";
    [[3, 10, 6], [6, 6, 10], [9, 9, 7], [12, 11, 5]].forEach(([dx, dy, h]) => g.fillRect(x + dx, y + dy, 1, h));
  } else if (d.k === "flower") {
    const col = ["#e84b4b", "#f3d03b", "#f0f0f0", "#9a6cf0"][d.v];
    g.fillStyle = "#3f8a2a"; g.fillRect(x + 7, y + 9, 1, 7); g.fillRect(x + 8, y + 12, 2, 1);
    g.fillStyle = col; g.fillRect(x + 6, y + 6, 3, 3); g.fillStyle = "#f7e36b"; g.fillRect(x + 7, y + 7, 1, 1);
  } else if (d.k === "wheat") {
    const rr = rng(d.c * 31 + 7);
    for (let i = 1; i < 15; i += 2) {
      const h = 7 + d.v * 2 + Math.floor(rr() * 4);
      g.fillStyle = rr() < 0.5 ? "#c49a2a" : "#b08a24"; g.fillRect(x + i, y + TS - h, 1, h);
      g.fillStyle = rr() < 0.5 ? "#e8cc5a" : "#d6b44a"; g.fillRect(x + i, y + TS - h, 1, 3); g.fillRect(x + i + (rr() < 0.5 ? -1 : 1), y + TS - h + 1, 1, 1);
    }
  }
}
function paintLayers() {
  layer = document.createElement("canvas"); layer.width = PW * TS; layer.height = H;
  const g = layer.getContext("2d");
  for (let r = 0; r < ROWS; r++) for (let c = 0; c < PW; c++) {
    const t = cell(c, r), tx = texFor(t, c, r); if (!tx) continue;
    g.drawImage(tx, c * TS, r * TS);
    const x0 = c * TS, y0 = r * TS;
    if (SOLID[t]) {
      // depth darkening: blocks buried under others get darker (fake ambient light)
      let depth = 0; for (let k = 1; k <= 4 && solidCell(c, r - k) && cell(c, r - k) !== LOG; k++) depth++;
      if (depth) { g.fillStyle = "rgba(0,0,0," + (0.07 * depth) + ")"; g.fillRect(x0, y0, TS, TS); }
      // top face light, exposed side faces dark, crisp block seams
      if (!solidCell(c, r - 1) || cell(c, r - 1) === LOG && t !== LOG) { g.fillStyle = "rgba(255,255,255,.22)"; g.fillRect(x0, y0, TS, 1); g.fillStyle = "rgba(255,255,255,.10)"; g.fillRect(x0, y0 + 1, TS, 1); }
      if (!solidCell(c - 1, r)) { g.fillStyle = "rgba(0,0,0,.28)"; g.fillRect(x0, y0, 2, TS); }
      if (!solidCell(c + 1, r)) { g.fillStyle = "rgba(0,0,0,.36)"; g.fillRect(x0 + TS - 2, y0, 2, TS); }
      if (!solidCell(c, r + 1)) { g.fillStyle = "rgba(0,0,0,.4)"; g.fillRect(x0, y0 + TS - 2, TS, 2); }
      g.fillStyle = "rgba(0,0,0,.14)"; g.fillRect(x0, y0 + TS - 1, TS, 1); g.fillRect(x0 + TS - 1, y0, 1, TS);
      // grass tufts poking above an exposed grass block
      if (t === GRASS && cell(c, r - 1) === AIR) {
        const rr = rng(c * 131 + r); g.fillStyle = WORLD.snow ? "#eef3fa" : "#7cc04e";
        for (let i = 0; i < TS; i++) if (rr() < 0.3) g.fillRect(x0 + i, y0 - 1, 1, 1);
      }
    } else if (t === LOG) {   // background trunk: bark seams, darker edges
      g.fillStyle = "rgba(0,0,0,.18)"; g.fillRect(x0, y0, 1, TS); g.fillRect(x0 + TS - 2, y0, 2, TS);
    } else if (t === LEAF) {
      g.fillStyle = "rgba(0,0,0,.12)"; g.fillRect(x0, y0 + TS - 1, TS, 1); g.fillRect(x0 + TS - 1, y0, 1, TS);
      if (cell(c, r - 1) !== LEAF) { g.fillStyle = "rgba(255,255,255,.14)"; g.fillRect(x0, y0, TS, 2); }
      if (cell(c, r + 1) !== LEAF && cell(c, r + 1) !== LOG) { g.fillStyle = "rgba(0,0,0,.22)"; g.fillRect(x0, y0 + TS - 3, TS, 3); }
    }
  }
  deco.forEach((d) => paintDeco(g, d));
  // far layer: hazy block hills or distant islands at half scale (8 px blocks)
  farLayer = document.createElement("canvas"); farLayer.width = PW * TS; farLayer.height = H;
  const f = farLayer.getContext("2d"), cols = PW * 2;
  const tone = { meadow: ["#7fae8a", "#6d9a7a"], camp: ["#123230", "#0e2826"], field: ["#c49a6a", "#b0875c"], island: ["#a9c2d8", "#93adc4"] }[WORLD.kind];
  if (WORLD.kind === "island") {
    const rr = rng(4); for (let k = 0; k < 7; k++) { const cx = Math.floor(rr() * cols), cy = 6 + Math.floor(rr() * 10), w = 3 + Math.floor(rr() * 4); for (let d = 0; d < 3; d++) { f.fillStyle = d ? tone[1] : "#b9d6b0"; f.fillRect((cx + d) * 8, (cy + d) * 8, Math.max(1, w - d * 2) * 8, 8); } }
  } else {
    for (let c = 0; c < cols; c++) {
      const h = Math.round(7 + 2 * Math.sin(2 * Math.PI * c * 3 / cols + 0.5) + 2 * Math.sin(2 * Math.PI * c * 7 / cols + 2));
      for (let k = 0; k < h; k++) { f.fillStyle = k === h - 1 ? tone[0] : tone[1]; f.fillRect(c * 8, H - (k + 1) * 8 - 16, 8, 8); }
      f.fillStyle = "rgba(0,0,0,.06)"; f.fillRect(c * 8 + 7, H - h * 8 - 16, 1, h * 8);
    }
  }
}

// ---------------------------------------------------------------- sky, clouds, weather
const SKY = { day: [[94, 176, 255], [190, 228, 255]], sunset: [[64, 70, 150], [255, 160, 92]], night: [[7, 11, 34], [30, 42, 86]] };
function skyState(kind, tod) {
  if (kind === "camp") return { top: SKY.night[0], bot: SKY.night[1], d: 0, s: 0, tod: 0.5 };
  if (kind === "field") return { top: [86, 58, 136], bot: [255, 186, 96], d: 0.75, s: 1, tod: 0.27, golden: true };
  const d = (Math.cos(2 * Math.PI * tod) + 1) / 2, s = Math.pow(Math.sin(2 * Math.PI * tod) ** 2, 3);
  return { top: mixc(mixc(SKY.night[0], SKY.day[0], d), SKY.sunset[0], s * 0.7), bot: mixc(mixc(SKY.night[1], SKY.day[1], d), SKY.sunset[1], s * 0.8), d, s, tod };
}
const stars = (() => { const r = rng(42), a = []; for (let i = 0; i < 90; i++) a.push([r(), r() * 0.6, r() * 6.28]); return a; })();
const clouds = (() => { const r = rng(3), a = []; for (let i = 0; i < 9; i++) a.push({ x: r(), y: 0.04 + r() * 0.3, w: 3 + Math.floor(r() * 5), h: 1 + Math.floor(r() * 2), sp: 0.5 + r() }); return a; })();
const bigClouds = (() => { const r = rng(8), a = []; for (let i = 0; i < 5; i++) a.push({ x: r(), y: 0.04 + r() * 0.25, w: 8 + Math.floor(r() * 7), h: 3 + Math.floor(r() * 2), sp: 0.3 + r() * 0.4 }); return a; })();
let drops = [];
function resetWeather() { const r = rng(12), n = Math.round(W * H / 220); drops = []; for (let i = 0; i < n; i++) drops.push([r() * W, r() * H, 0.6 + r() * 0.6, r() * 6.28]); }

function drawSky(sk, t, weather) {
  let top = sk.top, bot = sk.bot;
  if (weather === "rain") { top = mixc(top, [70, 76, 90], 0.55); bot = mixc(bot, [110, 116, 128], 0.55); }
  for (let i = 0; i < 14; i++) { bx.fillStyle = rgb(mixc(top, bot, i / 13)); bx.fillRect(0, Math.floor(i * H / 14), W, Math.ceil(H / 14) + 1); }
  const night = 1 - sk.d * 1.6;
  if (night > 0.02 && weather !== "rain") stars.forEach(([x, y, ph]) => { bx.globalAlpha = night * (0.6 + 0.4 * Math.sin(t * 2 + ph)); bx.fillStyle = "#fff"; bx.fillRect(Math.floor(x * W), Math.floor(y * H), 1, 1); });
  bx.globalAlpha = 1;
  const a = 2 * Math.PI * sk.tod;
  const sx = W / 2 + Math.sin(a) * W * 0.42, sy = H * 0.62 - Math.cos(a) * H * 0.5;
  if (sk.golden) { bx.fillStyle = "#ffd36b"; bx.fillRect(Math.round(W * 0.68) - 14, Math.round(H * 0.55) - 14, 28, 28); bx.fillStyle = "#fff0b0"; bx.fillRect(Math.round(W * 0.68) - 9, Math.round(H * 0.55) - 9, 18, 18); }
  else if (weather !== "rain") {
    if (sy < H * 0.7 && sk.d > 0.05) { bx.fillStyle = "#fff2a8"; bx.fillRect(Math.round(sx) - 9, Math.round(sy) - 9, 18, 18); bx.fillStyle = "#ffe066"; bx.fillRect(Math.round(sx) - 6, Math.round(sy) - 6, 12, 12); }
    const mx = WORLD.kind === "camp" ? W * 0.8 : W / 2 - Math.sin(a) * W * 0.42, my = WORLD.kind === "camp" ? H * 0.16 : H * 0.62 + Math.cos(a) * H * 0.5;
    if (my < H * 0.7 && sk.d < 0.8) { bx.fillStyle = "#e8ecf5"; bx.fillRect(Math.round(mx) - 7, Math.round(my) - 7, 14, 14); bx.fillStyle = "#b9c0d0"; bx.fillRect(Math.round(mx) - 4, Math.round(my) - 3, 3, 3); bx.fillRect(Math.round(mx) + 2, Math.round(my) + 2, 3, 3); }
  }
}
function drawClouds(sk, t, cam, weather) {
  const dark = weather === "rain";
  if (sk.golden) {
    bigClouds.forEach((cl) => {
      const span = W + cl.w * 8 + 20, x = mod(cl.x * span - cam * 0.12 - t * cl.sp * 3, span) - cl.w * 8 - 10, y = Math.round(cl.y * H);
      for (let row = 0; row < cl.h; row++) {
        const inset = row === 0 ? 2 : row === cl.h - 1 ? 1 : 0;
        bx.fillStyle = rgb(mixc([255, 214, 120], [128, 82, 160], row / (cl.h - 1)));
        bx.fillRect(Math.round(x + inset * 8), y + row * 8, (cl.w - inset * 2) * 8, 8);
      }
    });
    return;
  }
  const lit = Math.max(sk.d, 0.25);
  const col = dark ? [120, 124, 134] : mixc([70, 80, 120], [255, 255, 255], lit), sh = dark ? [96, 100, 110] : mixc([50, 58, 96], [214, 226, 240], lit);
  clouds.forEach((cl, i) => {
    const span = W + cl.w * 8 + 20, x = mod(cl.x * span - cam * 0.15 - t * cl.sp * 2, span) - cl.w * 8 - 10, y = Math.round(cl.y * H);
    bx.fillStyle = rgb(col); bx.fillRect(Math.round(x), y, cl.w * 8, cl.h * 8);
    bx.fillRect(Math.round(x) + 8, y - 8, Math.max(8, (cl.w - 2) * 8), 8);
    bx.fillStyle = rgb(sh); bx.fillRect(Math.round(x), y + cl.h * 8 - 2, cl.w * 8, 2);
    if (dark && i % 2) { bx.fillStyle = rgb(col); bx.fillRect(Math.round(x) - 16, y + 6, cl.w * 8 + 32, 10); }
  });
}
function drawWeather(t, dt, weather) {
  if (weather === "clear") return;
  const snow = weather === "snow";
  bx.fillStyle = snow ? "#f4f8ff" : "rgba(170,200,255,.65)";
  drops.forEach((d) => {
    if (S.motion) { d[1] += (snow ? 18 : 170) * d[2] * dt; d[0] += (snow ? Math.sin(t + d[3]) * 6 : -30) * dt; }
    if (d[1] > H) { d[1] -= H + 4; } d[0] = mod(d[0], W);
    if (snow) bx.fillRect(Math.round(d[0]), Math.round(d[1]), d[2] > 0.9 ? 2 : 1, d[2] > 0.9 ? 2 : 1);
    else bx.fillRect(Math.round(d[0]), Math.round(d[1]), 1, 4);
  });
}
function tint(sk, weather) {
  const a = (1 - sk.d) * 0.5;
  if (a > 0.01) { bx.globalAlpha = a; bx.fillStyle = "#0a1033"; bx.fillRect(0, 0, W, H); }
  if (sk.s > 0.05) { bx.globalAlpha = sk.s * (sk.golden ? 0.16 : 0.12); bx.fillStyle = "#ff8a3d"; bx.fillRect(0, 0, W, H); }
  if (weather === "rain") { bx.globalAlpha = 0.18; bx.fillStyle = "#2a3040"; bx.fillRect(0, 0, W, H); }
  bx.globalAlpha = 1;
  // The sky's top edge after the same tint: the colour for the strip above the scene (phones).
  let c = weather === "rain" ? mixc(sk.top, [70, 76, 90], 0.55) : sk.top;
  if (a > 0.01) c = mixc(c, [10, 16, 51], a);
  if (sk.s > 0.05) c = mixc(c, [255, 138, 61], sk.s * (sk.golden ? 0.16 : 0.12));
  if (weather === "rain") c = mixc(c, [42, 48, 64], 0.18);
  setSkyTop(c, "scene");
}

// ---------------------------------------------------------------- dog companion (our own design)
// A small blocky pup, by default beagle-ish: tan head and floppy brown ears, black saddle,
// white chest/legs/tail tip, red collar. Facing right; origin = feet centre.
const DOGC = { t: "#c98a45", T: "#a86c32", e: "#6e4420", k: "#1b1410", w: "#f3ede2", W: "#d9d1c3", s: "#2a2420", r: "#c8302c", n: "#2b1b14", g: "#f2c94c" };
// ---- breeds (Scene settings; the walk-around scene has the same list in design/v2-character/src/actors.js).
//   L leg length   bl, bh body length and height   hs head size   sn snout length   ear: [kind, length, width] (flop, prick, or bat: short and broad, pink inside: colour i)
//   tail: up (short, tip raised), plume (long and thick), curl (over the back), bushy (thick, over the back), stub, thin, pom
//   c colours over DOGC (also m muzzle, l and L legs, a tail, p tail tip, c chest)   marks: saddle, chest, blaze, mask, ruff, tuft, fur (about a pixel of fluff all round, and a neck ruff)
const DOG_BASE = { L: 4, bl: 11, bh: 5, hs: 6, sn: 3, ear: ["flop", 6, 2], tail: "up", c: {}, marks: "" };
const DOG_BREEDS = {
  beagle:    { name: "Beagle", c: { m: "#f3ede2", l: "#f3ede2", L: "#d9d1c3", a: "#c98a45", p: "#f3ede2", c: "#f3ede2" }, marks: "saddle chest" },
  collie:    { name: "Border Collie", bl: 12, ear: ["prick", 2, 2], tail: "plume",
               c: { t: "#22201f", T: "#33302e", e: "#151413", m: "#f3ede2", l: "#f3ede2", L: "#d9d1c3", a: "#22201f", p: "#f3ede2", c: "#f3ede2", k: "#c08a3e", n: "#0e0c0b", r: "#2f6fb3" }, marks: "chest blaze ruff" },
  golden:    { name: "Golden Retriever", L: 5, bl: 13, bh: 6, hs: 7, ear: ["flop", 7, 2], tail: "plume",
               c: { t: "#d9a441", T: "#c48f33", e: "#b47c27", m: "#e6bd62", l: "#d9a441", L: "#c48f33", a: "#d9a441", p: "#f0d58c", c: "#f0d58c", W: "#f0d58c", n: "#3a2a1c", r: "#2e8a57" }, marks: "chest" },
  chihuahua: { name: "Chihuahua", L: 3, bl: 7, bh: 3, hs: 5, sn: 2, ear: ["bat", 3, 4], tail: "thin",
               c: { t: "#dcb37c", T: "#cfa069", e: "#c48f5c", m: "#f1e2c6", l: "#dcb37c", L: "#cfa069", a: "#dcb37c", p: "#dcb37c", c: "#f1e2c6", W: "#f1e2c6", r: "#d6589a", i: "#e9b9a0" }, marks: "chest" },
  corgi:     { name: "Corgi", L: 2, bl: 12, ear: ["prick", 3, 2], tail: "stub",
               c: { t: "#d98a3d", T: "#c57a30", e: "#c57a30", m: "#f3ede2", l: "#f3ede2", L: "#d9d1c3", a: "#d98a3d", p: "#f3ede2", c: "#f3ede2", r: "#2f6fb3" }, marks: "chest blaze" },
  husky:     { name: "Husky", L: 5, bl: 12, ear: ["prick", 3, 2], tail: "curl",
               c: { t: "#7d8691", T: "#59616b", e: "#59616b", s: "#4d545d", m: "#f3ede2", l: "#f3ede2", L: "#d9d1c3", a: "#7d8691", p: "#f3ede2", c: "#f3ede2", k: "#3f9be0", n: "#1b1410" }, marks: "saddle chest mask" },
  dachshund: { name: "Dachshund", L: 2, bl: 14, bh: 4, sn: 4, ear: ["flop", 7, 2], tail: "thin",
               c: { t: "#7c4526", T: "#6a3a1f", e: "#5a2f18", m: "#b9763f", l: "#b9763f", L: "#a5652f", a: "#7c4526", p: "#7c4526", c: "#b9763f", W: "#6a3a1f", n: "#1b1410", r: "#e0a528" }, marks: "chest" },
  lab:       { name: "Black Lab", L: 5, bl: 13, bh: 6, hs: 7, ear: ["flop", 6, 2], tail: "plume",
               c: { t: "#2a2624", T: "#383331", e: "#1c1917", m: "#2a2624", l: "#2a2624", L: "#1c1917", a: "#2a2624", p: "#2a2624", c: "#2a2624", W: "#1c1917", k: "#c08a3e", n: "#0b0a09", r: "#3aa0c8" }, marks: "" },
  poodle:    { name: "Poodle", L: 5, bl: 10, bh: 4, ear: ["flop", 6, 3], tail: "pom",
               c: { t: "#f4efe8", T: "#ffffff", e: "#e2d9cc", m: "#f4efe8", l: "#f4efe8", L: "#dcd3c6", a: "#f4efe8", p: "#ffffff", c: "#f4efe8", W: "#dcd3c6", r: "#d6589a" }, marks: "tuft" },
  samoyed:   { name: "Samoyed", ear: ["prick", 3, 2], tail: "bushy",
               c: { t: "#f4efe4", T: "#fffdf8", e: "#e9e1d2", m: "#fffdf8", l: "#f4efe4", L: "#d2ccc0", a: "#f4efe4", p: "#fffdf8", c: "#fffdf8", W: "#d2ccc0", k: "#1b1410", n: "#16110e" }, marks: "chest fur" },
};
function dogBreed(id) { const b = Object.prototype.hasOwnProperty.call(DOG_BREEDS, id) ? DOG_BREEDS[id] : DOG_BREEDS.beagle; return { ...DOG_BASE, ...b }; }
function dogRects(mode, frame, wag, tilt, breed) {   // tilt: the sitting dog's head one pixel up (-1) or down (1)
  const B = breed || dogBreed("beagle"), { L, bl, bh, hs, sn } = B, [ek, el, ew] = B.ear, has = (m) => B.marks.split(" ").includes(m);
  const R = [];   // [x, y, w, h, colourKey]
  const x0 = -Math.ceil(bl / 2), xf = x0 + bl, top = -(L + bh);
  const tail = (bx, by) => {
    const up = wag ? 1 : 0;
    if (B.tail === "bushy") R.push([bx - 2, by - 4 - up, 3, 5, "a"], [bx - 1, by - 6 - up, 4, 3, "a"], [bx + 2, by - 6 - up, 2, 3, "p"], [bx - 1, by - 1, 2, 1, "W"]);
    else if (B.tail === "stub") R.push([bx - 1, by - 1 - up, 1, 2, "p"]);
    else if (B.tail === "plume" && by > -3) R.push([bx - 3, by - 1, 3, 2, "a"], [bx - 5, by - up, 2, 1, "p"]);   // sitting: it lies on the ground and sweeps
    else if (B.tail === "plume") R.push([bx - 2, by - 1 - up, 2, 2, "a"], [bx - 4, by - up * 2, 2, 2, "a"], [bx - 5, by + 1 - up * 2, 2, 2, "p"]);
    else if (B.tail === "curl") R.push([bx - 1, by - 3 - up, 2, 3, "a"], [bx, by - 5 - up, 2, 2, "a"], [bx + 2, by - 5 - up, 1, 2, "p"]);
    else if (B.tail === "thin") R.push([bx - 1, by - 2 - up, 1, 2, "a"], [bx - 2, by - 4 - up, 1, 2, "a"]);
    else if (B.tail === "pom") R.push([bx - 1, by - 3 - up, 1, 3, "a"], [bx - 2, by - 5 - up, 2, 2, "p"]);
    else R.push([bx - 1, by - 2 - up, 1, 2 + up, "a"], [bx - 2, by - 3 - up, 1, 2, "a"], [bx - 2 - (wag ? 0 : 1), by - 4 - up, 1, 1, "p"]);
  };
  // the head: its box's top-left corner at (hx, hy); nose: lifted a pixel when looking up
  const fur = has("fur"), dither = (x, y, w) => { for (let i = 0; i < w; i += 2) R.push([x + i, y, 1, 1, "W"]); };
  const head = (hx, hy, nose) => {
    if (fur) R.push([hx - 2, hy + hs - 4, 4, 5, "c"], [hx - 1, hy + hs, hs - 1, 2, "c"], [hx - 1, hy + hs + 1, hs - 2, 1, "W"]);   // the ruff, behind and under the head
    R.push([hx, hy, hs, hs, "t"]);
    if (has("mask")) R.push([hx + 2, hy + 3, hs - 2, hs - 3, "m"]);
    R.push([hx + hs - 1, hy + hs - 3 + nose, sn, 3, "m"], [hx + hs - 2 + sn, hy + hs - 3 + nose, 1, 1, "n"], [hx + hs - 2, hy + 1, 1, 1, "k"]);
    if (has("blaze")) R.push([hx + hs - 1, hy, 1, hs - 3, "m"]);
    if (ek === "bat") R.push([hx, hy - 2, 4, 2, "e"], [hx, hy - 3, 3, 1, "e"], [hx + 1, hy - 1, 2, 1, "i"]);
    else if (ek === "prick") R.push([hx + 1, hy - el, ew, el, "e"], [hx + 1, hy - el, 1, 1, "t"]);
    else R.push([hx, hy + 1, ew, el, "e"]);
    R.push([hx + 2, hy, 3, 1, "T"]);
    if (has("tuft")) R.push([hx + 1, hy - 2, hs - 2, 3, "T"]);
  };
  if (mode === "sleep") {
    const bz = Math.max(3, bh - 1);
    R.push([x0, -bz, bl, bz, "t"]);                                                       // curled body
    if (has("saddle")) R.push([x0 + 1, -bz, bl - 4, 2, "s"]);
    R.push([x0 + 2, -1, bl - 3, 1, "W"]);
    R.push([xf - 1, -hs + 1, hs - 1, hs - 2, "t"], [xf + hs - 3, -3, 2, 2, "m"], [xf + hs - 2, -3, 1, 1, "n"], [xf + 2, -hs + 2, 1, 1, "k"], [xf - 2, -bz, 1, bz - 1, "r"]);
    if (ek === "bat") R.push([xf, -hs - 1, 3, 2, "e"]);
    else if (ek === "prick") R.push([xf, -hs + 1 - Math.min(2, el), ew, Math.min(2, el), "e"]); else R.push([xf, -hs + 1, ew, hs - 1, "e"]);
    if (has("tuft")) R.push([xf + 1, -hs, hs - 3, 2, "T"]);
    R.push([x0 - 2, -2, 2, 1, "a"], [x0 - 3, -2, 1, 1, "p"]);
    return R;
  }
  if (mode === "sit") {
    const hh = bh + 1, ct = B.hs - dogHeight(B);   // haunch size; top of the chest
    R.push([-5, -hh, hh, hh, "t"]);                                                       // haunch
    if (has("saddle")) R.push([-5, -hh, hh - 2, 3, "s"]);
    R.push([-4, -1, hh - 1, 1, "W"]);
    if (fur) { R.push([-6, -hh + 1, 1, hh - 2, "t"], [-4, -hh - 1, hh - 2, 1, "t"], [-1, ct + 2, 1, -ct - 4, "c"], [1, -3, 4, 3, "l"]); dither(-4, -2, hh); }
    R.push([0, ct, 5, -ct - 3, has("chest") || has("ruff") ? "c" : "t"], [1, ct, 3, 2, has("ruff") ? "c" : "t"]);   // chest
    R.push([2, -3, 2, 3, "l"], [4, -3, 1, 3, "L"]);                                       // front legs
    const h = tilt || 0;
    head(1, ct - hs + h, h < 0 ? -1 : 0);                                                 // looking up also lifts the nose
    R.push([0, ct - 1, 5, 1, "r"], [3, ct, 1, 1, "g"]);                                   // collar + tag
    tail(-5, -1);
    return R;
  }
  const lift = frame ? 1 : 0;                                                            // walk / stand
  R.push([x0, top, bl, bh, "t"]);
  if (has("saddle")) R.push([x0 + 1, top, bl - 4, 3, "s"]);
  if (has("ruff")) R.push([xf - 4, top, 3, bh, "c"]);
  R.push([x0 + 2, -L - 1, bl - 3, 1, "W"]);
  R.push([x0 + 1, -L, 2, L - lift, "l"], [x0 + 3, -L, 2, L - (1 - lift), "L"], [xf - 3, -L, 2, L - (1 - lift), "l"], [xf - 1, -L, 1, L - lift, "L"]);
  if (fur) { R.push([x0 - 1, top + 1, 1, bh - 2, "t"], [x0 + 1, top - 1, bl - 4, 1, "t"], [x0, -L, 5, 1, "l"], [xf - 4, -L, 5, 1, "l"]); dither(x0 + 2, -L - 2, bl - 4); }
  head(xf - 1, top - hs + 1, 0);
  R.push([xf - 2, top, 2, 4, "r"], [xf - 1, top + 3, 1, 1, "g"]);
  tail(x0, top + 2);
  return R;
}
function dogHeight(B) { return -Math.min(-(B.L + B.bh), -B.bh - 3) + B.hs; }   // to the top of the sitting dog's head
function drawDog(g, x, y, facing, mode, frame, wag, tilt, breed) {
  const B = breed || dogBreed(S.breed), C = { ...DOGC, ...B.c }, x0 = -Math.ceil(B.bl / 2);
  g.save(); g.translate(Math.round(x), Math.round(y)); if (facing < 0) g.scale(-1, 1);
  g.fillStyle = "rgba(0,0,0,.25)"; g.fillRect(x0, 0, B.bl + 2, 1);
  for (const [rx, ry, w, h, k] of dogRects(mode, frame, wag, tilt, B)) { g.fillStyle = C[k]; g.fillRect(rx, ry, w, h); }
  g.restore();
}
// Hearts: sprite, timing and drawing live in hearts.js (shared with the v2 prototype).

// ---------------------------------------------------------------- loop
let clock = 0, camX = 0, raf = 0, lastFrame = 0, lastStep = 0, hearts = [];
const reduceMQ = matchMedia("(prefers-reduced-motion: reduce)");
function tod() { return S.tod === "cycle" ? (clock / 120 + 0.08) % 1 : { day: 0, sunset: 0.25, night: 0.5 }[S.tod]; }
function sceneKind() { return S.loc; }  // only the Scene menu changes the scene

// The dog: a fixed spot near the bottom-left, sits, wags, looks around now and then.
const dog = { x: 0, y: 0, facing: 1, tilt: 0, asleep: false, hopT: -9, hopY: 0 };
function placeDog() {
  // a dry, solid column with air above, about a fifth of the way in (clear of the centred menu)
  const want = Math.floor((camX + Math.max(W * 0.18, 30)) / TS);
  for (let d = 0; d < 12; d++) for (const c of [want + d, want - d]) {
    const s = surfaceRow(c);
    if (s > 1 && cell(c, s) !== WATER && cell(c, s - 1) === AIR) { dog.x = c * TS + 8; dog.y = s * TS; return; }
  }
  dog.x = camX + 40; dog.y = H - 3 * TS;
}
function update(dt) {
  clock += dt;
  if (lookingNow() && !dog.asleep) {   // something to look at (see "the dog looks at the pointer"): face it, head up or down a pixel; a sleeping dog takes no notice
    const lx = look.x - (dog.x - camX), ly = look.y - (dog.y - 12);
    if (Math.abs(lx) > 4) dog.facing = lx < 0 ? -1 : 1;
    dog.tilt = ly < -10 ? -1 : ly > 10 ? 1 : 0;
  } else {
    // look around: face the other way for a moment every ~9 s
    dog.facing = (clock % 9) > 7.6 ? -1 : 1; dog.tilt = 0;
  }
  const t = clock - dog.hopT;   // tap: one happy hop
  dog.hopY = t >= 0 && t < 0.5 ? -Math.round(Math.sin(t / 0.5 * Math.PI) * 10) : 0;
  hearts = stepHearts(hearts, dt);
}

function paint(dt) {
  const kind = sceneKind(), sk = skyState(kind, tod());
  drawSky(sk, clock, S.weather);
  const off = mod(camX * 0.4, PW * TS); bx.drawImage(farLayer, -off, 0); bx.drawImage(farLayer, PW * TS - off, 0);
  drawClouds(sk, clock, camX, S.weather);
  const o = mod(camX, PW * TS); bx.drawImage(layer, -o, 0); bx.drawImage(layer, PW * TS - o, 0);
  // animated water + campfires in view
  const wf = TEX.water[Math.floor(clock * 4) % TEX.water.length], c0 = Math.floor(camX / TS) - 1, c1 = c0 + Math.ceil(W / TS) + 2;
  for (let c = c0; c <= c1; c++) for (let r = 0; r < ROWS; r++) if (cell(c, r) === WATER) bx.drawImage(wf, Math.round(c * TS - camX), r * TS);
  if (WORLD.kind === "camp") for (let c = c0; c <= c1; c++) if (fires.includes(mod(c, PW))) drawFire(Math.round(c * TS - camX), surfaceRow(c) * TS);
  drawWeather(clock, dt, S.weather);
  tint(sk, S.weather);
  if (WORLD.kind === "camp" || sk.d < 0.3) fireflies(sk);

  // sharp foreground: dog and hearts
  fx.clearRect(0, 0, W, H);
  const night = kind === "camp" && sk.d < 0.2;
  const happy = clock - dog.hopT < 3;  // after a tap: awake, fast wag
  const mode = night && S.motion && !happy && (clock % 40) > 12 ? "sleep" : "sit";
  dog.asleep = mode === "sleep";
  drawDog(fx, dog.x - camX, dog.y + dog.hopY, dog.facing, mode, 0, S.motion && Math.floor(clock * (happy ? 12 : 4)) % 2 === 1, dog.tilt);
  if (mode === "sleep") { const zt = (clock % 3) / 3; fx.globalAlpha = 1 - zt; fx.fillStyle = "#e6ecff"; const zx = Math.round(dog.x - camX + 6 + zt * 4), zy = Math.round(dog.y - 10 - zt * 10); fx.fillRect(zx, zy, 3, 1); fx.fillRect(zx + 1, zy + 1, 1, 1); fx.fillRect(zx, zy + 2, 3, 1); fx.globalAlpha = 1; }
  drawHearts(fx, hearts, camX);
}
function drawFire(x, y) {
  bx.fillStyle = "#5a3a1e"; bx.fillRect(x + 2, y - 3, 12, 3); bx.fillStyle = "#6b4626"; bx.fillRect(x + 4, y - 5, 8, 2);
  const fr = rng(Math.floor(clock * 10) + x);
  for (let i = -3; i <= 3; i++) { const h = Math.max(1, Math.round((4 - Math.abs(i)) * 2.2 + fr() * 3)); for (let k = 0; k < h; k++) { bx.fillStyle = k < h * 0.35 ? "#ffde59" : k < h * 0.7 ? "#ff9a2e" : "#e0442c"; bx.fillRect(x + 8 + i, y - 5 - k, 1, 1); } }
  bx.globalCompositeOperation = "lighter"; bx.globalAlpha = 0.07; bx.fillStyle = "#ff9a3c";
  for (let r = 22; r > 0; r -= 5) bx.fillRect(x + 8 - r * 1.4, y - 8 - r * 0.8, r * 2.8, r * 1.6);
  bx.globalAlpha = 1; bx.globalCompositeOperation = "source-over";
}
const flies = (() => { const r = rng(99), a = []; for (let i = 0; i < 14; i++) a.push([r(), r(), r() * 6.28, 0.5 + r()]); return a; })();
function fireflies(sk) {
  if (S.weather !== "clear") return;
  const a = WORLD.kind === "camp" ? 1 : (0.3 - sk.d) / 0.3;
  flies.forEach(([fx0, fy, ph, sp]) => { const x = mod(fx0 * W + Math.sin(clock * 0.4 * sp + ph) * 14, W), y = lerp(H * 0.45, H * 0.75, fy) + Math.sin(clock * 0.7 * sp + ph * 2) * 5;
    bx.globalAlpha = a * (0.4 + 0.6 * Math.max(0, Math.sin(clock * 2.2 * sp + ph))); bx.fillStyle = "#e9ff8a"; bx.fillRect(Math.round(x), Math.round(y), 1, 1); });
  bx.globalAlpha = 1;
}

// body.character: the walkable-character scene (character.js) is showing instead, so this one rests.
function animating() { return S.motion && !document.hidden && !document.body.classList.contains("loading") && !document.body.classList.contains("character"); }
function frame(now) {
  raf = requestAnimationFrame(frame);
  const minGap = 75;   // ~13 fps is plenty for clouds, water and weather
  if (now - lastFrame < minGap) return;
  const dt = Math.min(0.1, (now - (lastStep || now)) / 1000); lastStep = now; lastFrame = now;
  for (let t = dt; t > 0; t -= 1 / 60) update(Math.min(t, 1 / 60));   // fixed physics substeps
  paint(dt);
}
function restartLoop() {
  cancelAnimationFrame(raf); raf = 0; lastStep = 0;
  if (animating()) raf = requestAnimationFrame(frame);
  else paint(0);   // reduced motion: still frame
}

// ---------------------------------------------------------------- scene management
function applyScene(rebuildOnly) {
  buildWorld(sceneKind(), S.weather === "snow");
  camX = 2 * TS;   // static camera
  placeDog();
  if (!rebuildOnly) restartLoop(); else paint(0);
}
// On phones the scene sits below the title's sign and buttons: app.js sets --scene-top (CSS px)
// to where they end, the canvases start there (app.css), and the strip above them is filled with
// the colour of the sky's top edge (--sky-top), worked out from the same numbers the sky is drawn
// with (no reading back from the canvas). The visible scene says it: this one, or the character's.
function sceneTopPx() { return parseFloat(document.documentElement.style.getPropertyValue("--scene-top")) || 0; }
// ...and ends above the closed chat bar (--scene-end): what is left for the scene is the window less both.
function sceneCutPx() { return sceneTopPx() + (parseFloat(document.documentElement.style.getPropertyValue("--scene-end")) || 0); }
function setSkyTop(c, who) {
  if (!sceneTopPx() || (document.body.classList.contains("character") ? "character" : "scene") !== who) return;
  const v = "rgb(" + c.map((x) => Math.max(0, Math.min(255, Math.round(x)))).join(", ") + ")", root = document.documentElement.style;
  if (root.getPropertyValue("--sky-top") !== v) root.setProperty("--sky-top", v);
}
function resizeCanvas() {
  W = Math.max(160, Math.round(H * innerWidth / Math.max(1, innerHeight - sceneCutPx())));
  bgc.width = fgc.width = W; bgc.height = fgc.height = H;
  bx.imageSmoothingEnabled = false; fx.imageSmoothingEnabled = false;
  resetWeather(); if (layer) { placeDog(); paint(0); }
}
document.addEventListener("visibilitychange", restartLoop);
addEventListener("resize", resizeCanvas);
addEventListener("scenebox", resizeCanvas);   // --scene-top or --scene-end changed (app.js)

// ---------------------------------------------------------------- touch + the dog
// Tapping the dog only makes the dog react (hop, hearts, a fast wag, a toast).
// It never changes the scene, time of day or light.
function toLow(ev) { const r = fgc.getBoundingClientRect(); return [(ev.clientX - r.left) * W / r.width, (ev.clientY - r.top) * H / r.height]; }
function onDog(x, y) { const mx = dog.x - camX, my = dog.y + dog.hopY; return x > mx - 13 && x < mx + 13 && y > my - 17 && y < my + 3; }
fgc.addEventListener("pointermove", (ev) => { const [x, y] = toLow(ev); fgc.style.cursor = onDog(x, y) ? "pointer" : "default"; });
fgc.addEventListener("pointerdown", (ev) => { const [x, y] = toLow(ev); if (onDog(x, y)) egg(); });
// ---------------------------------------------------------------- the dog looks at the pointer
// While it sits, the dog faces the mouse pointer and lifts or lowers its head a pixel. It lets go
// 3 s after the pointer last moved, and at once when the pointer leaves the page. On touch it
// glances at the last tap. With reduced motion (the device's setting, or Motion off) nothing is
// tracked. This only sets numbers for the next canvas frame: nothing in the document changes.
const look = { x: 0, y: 0, until: -1 };
function lookingNow() { return clock < look.until && S.motion && !reduceMQ.matches; }
function lookAt(ev) {
  if (!S.motion || reduceMQ.matches || document.body.classList.contains("character")) { look.until = -1; return; }   // the character scene has its own dog
  const [x, y] = toLow(ev); look.x = x; look.y = y; look.until = clock + 3;
}
addEventListener("pointermove", (ev) => { if (ev.pointerType === "mouse") lookAt(ev); });
addEventListener("pointerdown", (ev) => { if (ev.pointerType !== "mouse") lookAt(ev); });
function lookAway() { look.until = -1; }
// (a finger lifting also "leaves": that must not cancel the glance at a tap)
document.documentElement.addEventListener("pointerleave", (ev) => { if (ev.pointerType === "mouse") lookAway(); }); addEventListener("blur", lookAway);
function egg() {
  dog.hopT = clock;
  hearts = hearts.concat(heartBurst(dog.x, dog.y - dogHeight(dogBreed(S.breed)), Math.random));
  const toast = document.getElementById("egg");
  toast.textContent = "Good dog!";
  toast.hidden = false; setTimeout(() => (toast.hidden = true), 2200);
  if (!animating()) {
    // Reduced motion / paused: one still frame with the hearts shown, then clear them.
    hearts.forEach((h) => (h.t = 0.1));
    update(0); paint(0);
    setTimeout(() => { hearts = []; if (!animating()) paint(0); }, HEART_BURST.life * 1000);
  }
}

// ---------------------------------------------------------------- title art: our own block lettering
const GLYPHS = {
  A: ["01110", "10001", "10001", "11111", "10001", "10001", "10001"], B: ["11110", "10001", "10001", "11110", "10001", "10001", "11110"],
  C: ["01111", "10000", "10000", "10000", "10000", "10000", "01111"], D: ["11110", "10001", "10001", "10001", "10001", "10001", "11110"],
  E: ["11111", "10000", "10000", "11110", "10000", "10000", "11111"], F: ["11111", "10000", "10000", "11110", "10000", "10000", "10000"],
  G: ["01111", "10000", "10000", "10011", "10001", "10001", "01111"], H: ["10001", "10001", "10001", "11111", "10001", "10001", "10001"],
  I: ["11111", "00100", "00100", "00100", "00100", "00100", "11111"], J: ["00111", "00001", "00001", "00001", "10001", "10001", "01110"],
  K: ["10001", "10010", "10100", "11000", "10100", "10010", "10001"], L: ["10000", "10000", "10000", "10000", "10000", "10000", "11111"],
  M: ["10001", "11011", "10101", "10101", "10001", "10001", "10001"], N: ["10001", "11001", "10101", "10011", "10001", "10001", "10001"],
  O: ["01110", "10001", "10001", "10001", "10001", "10001", "01110"], P: ["11110", "10001", "10001", "11110", "10000", "10000", "10000"],
  Q: ["01110", "10001", "10001", "10001", "10101", "10010", "01101"], R: ["11110", "10001", "10001", "11110", "10100", "10010", "10001"],
  S: ["01111", "10000", "10000", "01110", "00001", "00001", "11110"], T: ["11111", "00100", "00100", "00100", "00100", "00100", "00100"],
  U: ["10001", "10001", "10001", "10001", "10001", "10001", "01110"], V: ["10001", "10001", "10001", "10001", "10001", "01010", "00100"],
  W: ["10001", "10001", "10001", "10101", "10101", "10101", "01010"], X: ["10001", "10001", "01010", "00100", "01010", "10001", "10001"],
  Y: ["10001", "10001", "01010", "00100", "00100", "00100", "00100"], Z: ["11111", "00001", "00010", "00100", "01000", "10000", "11111"],
  "0": ["01110", "10011", "10101", "10101", "11001", "10001", "01110"], "1": ["00100", "01100", "00100", "00100", "00100", "00100", "01110"],
  "2": ["01110", "10001", "00001", "00110", "01000", "10000", "11111"], "3": ["11110", "00001", "00001", "01110", "00001", "00001", "11110"],
  "4": ["10010", "10010", "10010", "11111", "00010", "00010", "00010"], "5": ["11111", "10000", "11110", "00001", "00001", "10001", "01110"],
  "6": ["01110", "10000", "10000", "11110", "10001", "10001", "01110"], "7": ["11111", "00001", "00010", "00100", "01000", "01000", "01000"],
  "8": ["01110", "10001", "10001", "01110", "10001", "10001", "01110"], "9": ["01110", "10001", "10001", "01111", "00001", "00001", "01110"],
  "-": ["00000", "00000", "00000", "11111", "00000", "00000", "00000"], "!": ["00100", "00100", "00100", "00100", "00100", "00000", "00100"],
  "_": ["00000", "00000", "00000", "00000", "00000", "00000", "11111"], " ": ["000", "000", "000", "000", "000", "000", "000"],
  ".": ["0", "0", "0", "0", "0", "0", "1"], ",": ["00", "00", "00", "00", "00", "01", "10"],
  "'": ["1", "1", "0", "0", "0", "0", "0"], ":": ["0", "0", "1", "0", "0", "1", "0"], ";": ["00", "00", "01", "00", "00", "01", "10"],
  "?": ["01110", "10001", "00001", "00110", "00100", "00000", "00100"], "&": ["01100", "10010", "10100", "01000", "10101", "10010", "01101"],
  "(": ["001", "010", "100", "100", "100", "010", "001"], ")": ["100", "010", "001", "001", "001", "010", "100"],
  "+": ["00000", "00100", "00100", "11111", "00100", "00100", "00000"], "/": ["00001", "00010", "00010", "00100", "01000", "01000", "10000"],
  "#": ["01010", "01010", "11111", "01010", "11111", "01010", "01010"], "*": ["00000", "10101", "01110", "11111", "01110", "10101", "00000"],
  "=": ["00000", "00000", "11111", "00000", "11111", "00000", "00000"], '"': ["101", "101", "000", "000", "000", "000", "000"],
  "\u2019": ["1", "1", "0", "0", "0", "0", "0"],
};
// Letters with accents use the plain letter (É -> E); anything else without a glyph above
// (other scripts, an all-emoji name) is drawn from the browser's own font at 7 px and turned
// into blocks, so every name gets some lettering. A character the browser can't draw at all
// leaves no blocks and is skipped.
const TITLE_ONE_LINE = 66;   // cells: longer than this and the name has a space -> two lines
function graphemes(s) {
  try { return Array.from(new Intl.Segmenter(undefined, { granularity: "grapheme" }).segment(s), (x) => x.segment); }
  catch (e) { return Array.from(s); }
}
let rasterCv = null;
function rasterGlyph(ch) {
  if (!rasterCv) rasterCv = document.createElement("canvas");
  const S = 24; rasterCv.width = rasterCv.height = S;
  const g = rasterCv.getContext("2d", { willReadFrequently: true });
  g.clearRect(0, 0, S, S);
  g.font = '8px "Press Start 2P", system-ui, sans-serif'; g.textBaseline = "middle"; g.textAlign = "left"; g.fillStyle = "#000";
  g.fillText(ch, 2, S / 2);
  const px = g.getImageData(0, 0, S, S).data, on = (x, y) => px[(y * S + x) * 4 + 3] > 100;
  let x0 = S, x1 = -1, y0 = S, y1 = -1;
  for (let y = 0; y < S; y++) for (let x = 0; x < S; x++) if (on(x, y)) { x0 = Math.min(x0, x); x1 = Math.max(x1, x); y0 = Math.min(y0, y); y1 = Math.max(y1, y); }
  if (x1 < 0) return null;
  // Fit into 7 rows (keep the shape's proportions), sampling the middle of each cell.
  const h = y1 - y0 + 1, w = x1 - x0 + 1, k = Math.max(1, h / 7), cols = Math.max(1, Math.min(7, Math.round(w / k)));
  const rows = [], top = h < 7 ? Math.round((7 - h) / 2) : 0;
  for (let r = 0; r < 7; r++) {
    let row = "";
    for (let c = 0; c < cols; c++) {
      const sy = y0 + Math.floor((r - top + 0.5) * k), sx = x0 + Math.floor((c + 0.5) * w / cols);
      row += sy >= y0 && sy <= y1 && on(sx, sy) ? "1" : "0";
    }
    rows.push(row);
  }
  return rows.some((r) => r.includes("1")) ? rows : null;
}
const glyphCache = new Map();
function glyphFor(ch) {
  if (GLYPHS[ch]) return GLYPHS[ch];
  if (/^\s+$/.test(ch)) return GLYPHS[" "];
  if (!glyphCache.has(ch)) {
    const plain = ch.normalize("NFD").replace(/[\u0300-\u036f]/g, "").toUpperCase();
    glyphCache.set(ch, GLYPHS[plain] || rasterGlyph(ch));
  }
  return glyphCache.get(ch);
}
const glyphsWidth = (gs) => gs.reduce((w, g) => w + g[0].length + 1, 0) - (gs.length ? 1 : 0);
// One or two lines of glyphs. Two when the name is too wide for one and has a space: broken at
// the space that balances the lines best. Words are never broken; a line that is still too
// wide makes the whole title smaller (the canvas is scaled to the width).
function titleLines(text) {
  const gs = [];
  // Emoji next to words would be lumps of stone: they are left to the tab title and the
  // lists, unless the name is nothing but emoji (then the lumps are better than nothing).
  let chars = graphemes(text.toUpperCase()), pict = (ch) => /\p{Extended_Pictographic}/u.test(ch);
  if (chars.some((ch) => !pict(ch) && !/^\s+$/.test(ch) && glyphFor(ch))) chars = chars.filter((ch) => !pict(ch));
  for (const ch of chars) { const g = glyphFor(ch); if (g && !(g === GLYPHS[" "] && (!gs.length || gs[gs.length - 1] === GLYPHS[" "]))) gs.push(g); }
  while (gs.length && gs[gs.length - 1] === GLYPHS[" "]) gs.pop();
  const total = glyphsWidth(gs);
  if (total <= TITLE_ONE_LINE || !gs.includes(GLYPHS[" "])) return gs.length ? [gs] : [];
  let best = null;
  gs.forEach((g, i) => { if (g === GLYPHS[" "]) { const a = gs.slice(0, i), b = gs.slice(i + 1), m = Math.max(glyphsWidth(a), glyphsWidth(b)); if (!best || m < best.m) best = { m, lines: [a, b] }; } });
  if (!best) return [gs];   // one word: never broken, the lettering shrinks to fit instead
  return best.lines.map((l) => { while (l.length && l[0] === GLYPHS[" "]) l.shift(); return l; });
}
function drawTitle(name) {
  const label = String(name || "").trim();
  let lines = titleLines(label);
  if (!lines.length) lines = titleLines("SERVER");
  const C = 8, DEPTH = 5, PAD = 3, GAP = 3, cells = [];   // cell size, extrusion depth (px), outline pad, rows between lines
  const widths = lines.map(glyphsWidth), wCells = Math.max(...widths);
  lines.forEach((gs, li) => {
    let cx = Math.floor((wCells - widths[li]) / 2); const oy = li * (7 + GAP);
    for (const g of gs) { g.forEach((row, y) => { for (let x = 0; x < row.length; x++) if (row[x] === "1") cells.push([cx + x, oy + y]); }); cx += g[0].length + 1; }
  });
  const hCells = lines.length * 7 + (lines.length - 1) * GAP, cv = document.getElementById("titleArt");
  // SH: the drop shadow under the lettering, drawn here rather than with a CSS filter, which makes
  // some browsers (iPhone Safari) smooth the scaled-up pixels and blur the title.
  const SH = 3;
  cv.width = wCells * C + DEPTH + PAD * 2; cv.height = hCells * C + DEPTH + PAD * 2 + SH;
  // Fill the width, but a short name doesn't get giant blocks (at most 1.6x, about the old "MINECRAFT").
  cv.style.maxWidth = Math.round(cv.width * 1.6) + "px";
  const g = cv.getContext("2d"), set = new Set(cells.map(([x, y]) => x + "," + y)), r = rng(17);
  const at = (x, y) => set.has(x + "," + y);
  const X = (x) => PAD + x * C, Y = (y) => PAD + y * C;
  // 0) the shadow: the outline's shape, SH pixels lower, see-through (one pass, so overlaps don't darken)
  const sh = document.createElement("canvas"); sh.width = cv.width; sh.height = cv.height;
  const sg = sh.getContext("2d"); sg.fillStyle = "#000";
  for (let d = 0; d <= DEPTH; d++) cells.forEach(([x, y]) => sg.fillRect(X(x) + d - 2, Y(y) + d - 2 + SH, C + 4, C + 4));
  g.globalAlpha = 0.35; g.drawImage(sh, 0, 0); g.globalAlpha = 1;
  // 1) black outline around the whole extruded shape
  g.fillStyle = "#000";
  for (let d = 0; d <= DEPTH; d++) cells.forEach(([x, y]) => g.fillRect(X(x) + d - 2, Y(y) + d - 2, C + 4, C + 4));
  // 2) extrusion: dark dirt, one pixel step at a time (down-right)
  for (let d = DEPTH; d >= 1; d--) cells.forEach(([x, y]) => { g.fillStyle = d > DEPTH / 2 ? "#2b2b30" : "#46464c"; g.fillRect(X(x) + d, Y(y) + d, C, C); });
  // 3) faces: our grass-topped dirt texture, grass only on top edges
  cells.forEach(([x, y]) => {
    const ox = X(x), oy = Y(y), top = !at(x, y - 1), left = !at(x - 1, y), bot = !at(x, y + 1), right = !at(x + 1, y);
    const ly = y % (7 + GAP);   // the same light-to-dark on each line
    for (let j = 0; j < C; j++) for (let i = 0; i < C; i++) {
      let col = shade(pick(r, PAL.stone, [5, 3, 3, 1, 1]), 1.22 - (ly * C + j) * 0.006);   // light top, slightly darker toward the base
      if ((top && j === 0) || (left && i === 0)) col = shade(col, 1.25);
      if ((bot && j === C - 1) || (right && i === C - 1)) col = shade(col, 0.72);
      g.fillStyle = rgb(col); g.fillRect(ox + i, oy + j, 1, 1);
    }
  });
  cv.setAttribute("aria-label", label || "Minecraft server");
}
