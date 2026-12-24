// ======================================================================
// Scene core: constants, helpers, block textures (procedural fallback +
// swappable texture pack), the periodic block world, sky and weather.
// Everything is drawn in "texel" units (16 texels = 1 block) through one
// integer scale K, so blocks stay crisp while motion is device-pixel smooth.
// ======================================================================
const TS = 16, ROWS = 10, H = ROWS * TS, PW = 72;            // block size, rows, world height (texels), world period (blocks)
const PWPX = PW * TS;
const AIR = 0, GRASS = 1, DIRT = 2, STONE = 3, LOG = 4, LEAF = 5, WATER = 6, FARM = 7, SAND = 8;
const SOLID = [0, 1, 1, 1, 0, 0, 0, 1, 1];   // logs and leaves are background: walk in front of trees
const cv = document.getElementById("scene"), sc = cv.getContext("2d");
let W = 320, K = 4, VT = 0;                  // view width (texels), device px per texel, view top (texel y; < 0 = extra sky)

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
  // CSS textures for the UI (planks sign, dirt panels, stone buttons)
  const css = (c) => "url(" + c.toDataURL() + ")";
  const root = document.documentElement.style;
  if (typeof liveTile === "function") return;   // the live page's style sheet and scene.js already look after these
  root.setProperty("--tex-planks", css(tPlanks()));
  root.setProperty("--tex-dirt", css(tDirt(9, 0.42)));
  root.setProperty("--tex-stone", css(tStone(35)));
}

// ---------------------------------------------------------------- texture pack (swappable)
// One map from our block names to files in textures/. Swap the pack by
// replacing that folder (and this map if names differ). Anything missing or
// failing to load keeps the procedural texture above, so the page never breaks.
// The mockup inlines the files as data: URLs (TEXTURE_FILES, built by build.py);
// the real page loads the same files same-origin from /textures/.
const TEXTURE_MAP = {
  grass:     { file: "grass_block_side" },
  snowGrass: { file: "grass_block_snow" },
  dirt:      { file: "dirt" },
  stone:     { file: "stone" },
  ore:       { files: ["coal_ore", "iron_ore"] },
  log:       { file: "oak_log" },
  leaf:      { file: "oak_leaves", tint: "#5fa83a" },         // grey in the pack; tinted at runtime like a biome colour
  snowLeaf:  { file: "oak_leaves", tint: "#7fa878", snow: true },
  water:     { file: "water_still", frames: 32, tint: "#3f76e4" },   // a strip of frames; grey water gets the plains water colour
  sand:      { file: "sand" },
  farm:      { file: "farmland" },
  tuft:      { file: "grass", tint: "#6fb043" },
  flowers:   { files: ["dandelion", "poppy", "oxeye_daisy", "dandelion"] },
  wheat:     { files: ["wheat_stage6", "wheat_stage7", "wheat_stage7"] },
  planks:    { file: "oak_planks", css: "--tex-planks" },
  dirtCss:   { file: "dirt", css: "--tex-dirt" },
};
const TEXTURE_BASE = typeof LIVE_TEXTURE_BASE === "string" ? LIVE_TEXTURE_BASE : "textures/";
function loadImg(name) {
  if (typeof userTextures !== "undefined" && userTextures && userTextures[name]) return Promise.resolve(userTextures[name]);   // the viewer's own pack
  if (typeof liveTile === "function") return liveTile(name);   // the live page: every tile comes out of one image
  return new Promise((ok, fail) => {
    const src = (typeof TEXTURE_FILES !== "undefined" && TEXTURE_FILES[name]) || TEXTURE_BASE + name + ".png";
    const im = new Image(); im.onload = () => ok(im); im.onerror = fail; im.src = src;
  });
}
function isGrey(im, y) {   // packs ship leaves, grass and sometimes water in grey, to be coloured when drawn
  const c = document.createElement("canvas"); c.width = c.height = TS; const g = c.getContext("2d", { willReadFrequently: true });
  g.drawImage(im, 0, y, TS, TS, 0, 0, TS, TS); const d = g.getImageData(0, 0, TS, TS).data;
  for (let i = 0; i < d.length; i += 4) if (d[i + 3] > 8 && (Math.abs(d[i] - d[i + 1]) > 10 || Math.abs(d[i + 1] - d[i + 2]) > 10)) return false;
  return true;
}
function cut(im, y, tint, snow) {
  // built-in pack: tint as the map says. The viewer's own textures: tint only what is actually grey.
  if (tint && im instanceof ImageBitmap && !isGrey(im, y)) tint = null;
  const c = document.createElement("canvas"); c.width = c.height = TS; const g = c.getContext("2d");
  g.imageSmoothingEnabled = false; g.drawImage(im, 0, y, TS, TS, 0, 0, TS, TS);
  if (tint) {   // multiply tint, then restore the original alpha (holes stay holes)
    g.globalCompositeOperation = "multiply"; g.fillStyle = tint; g.fillRect(0, 0, TS, TS);
    g.globalCompositeOperation = "destination-in"; g.drawImage(im, 0, y, TS, TS, 0, 0, TS, TS);
    g.globalCompositeOperation = "source-over";
  }
  if (snow) { const r = rng(7); g.globalCompositeOperation = "source-atop"; g.fillStyle = "#eef3fa"; for (let x = 0; x < TS; x++) g.fillRect(x, 0, 1, 1 + Math.floor(r() * 3)); g.globalCompositeOperation = "source-over"; }
  return c;
}
function cssUrl(im) { if (im.src) return "url(" + im.src + ")"; const c = document.createElement("canvas"); c.width = im.width; c.height = TS; c.getContext("2d").drawImage(im, 0, 0); return "url(" + c.toDataURL() + ")"; }
let packLoaded = false;
async function loadTexturePack() {
  const results = await Promise.all(Object.entries(TEXTURE_MAP).map(async ([key, m]) => {
    try {
      const names = m.files || [m.file];
      const imgs = await Promise.all(names.map(loadImg));
      if (imgs.some((im) => im.width !== TS || im.height % TS)) throw new Error("not 16px");
      if (m.css && typeof liveTile === "function") return true;   // live page: app.css points at the files itself
      if (m.css) { document.documentElement.style.setProperty(m.css, cssUrl(imgs[0])); return true; }
      TEX[key] = m.frames ? Array.from({ length: Math.min(m.frames, imgs[0].height / TS) }, (_, i) => cut(imgs[0], i * TS, imgs[0] instanceof ImageBitmap ? m.tint : null))
                          : imgs.map((im) => cut(im, 0, m.tint, m.snow));
      return true;
    } catch (e) { return false; }   // keep procedural fallback for this key
  }));
  packLoaded = results.some(Boolean);
  if (packLoaded) { paintLayers(); if (!animating()) paint(0); }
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
// Timing and colours follow the game's own data values (not its art): a 24000-tick day
// that lasts 20 minutes, full daylight from tick 133 to 11867, full night from 13670 to
// 22330, plains sky #78a7ff and fog #c0d8ff, and night light tinted towards #7a7aff.
const DAY_TICKS = 24000, DAY_SECONDS = 1200;
const SKY_DAY = [120, 167, 255], FOG_DAY = [192, 216, 255], SKY_NIGHT = [6, 9, 26], FOG_NIGHT = [20, 26, 56], SUNSET = [255, 150, 84];
function dayFactor(ticks) {   // 1 = full day, 0 = full night
  const t = mod(ticks, DAY_TICKS);
  if (t >= 133 && t <= 11867) return 1;
  if (t >= 13670 && t <= 22330) return 0;
  return t < 13670 && t > 11867 ? 1 - (t - 11867) / (13670 - 11867) : (mod(t - 22330, DAY_TICKS)) / (24133 - 22330);
}
function skyState(kind, ticks) {
  if (kind === "camp") return { top: SKY_NIGHT, bot: FOG_NIGHT, d: 0, s: 0, tod: 0.5 };
  if (kind === "field") return { top: [86, 58, 136], bot: [255, 186, 96], d: 0.75, s: 1, tod: 0.27, golden: true };
  const d = dayFactor(ticks), t = mod(ticks, DAY_TICKS);
  const bump = (c, w) => Math.max(0, 1 - Math.abs(t - c) / w);
  const s = Math.max(bump(12600, 1300), bump(23300, 1100), t < 400 ? 1 - (t + 700) / 1100 : 0);
  return { top: mixc(mixc(SKY_NIGHT, SKY_DAY, d), [70, 70, 150], s * 0.45), bot: mixc(mixc(FOG_NIGHT, FOG_DAY, d), SUNSET, s * 0.85), d, s, tod: mod(t - 6000, DAY_TICKS) / DAY_TICKS };
}
const stars = (() => { const r = rng(42), a = []; for (let i = 0; i < 110; i++) a.push([r(), r() * 0.62, r() * 6.28]); return a; })();
const clouds = (() => { const r = rng(3), a = []; for (let i = 0; i < 9; i++) a.push({ x: r(), y: 0.04 + r() * 0.3, w: 3 + Math.floor(r() * 5), h: 1 + Math.floor(r() * 2), sp: 0.5 + r() }); return a; })();
const bigClouds = (() => { const r = rng(8), a = []; for (let i = 0; i < 5; i++) a.push({ x: r(), y: 0.04 + r() * 0.25, w: 8 + Math.floor(r() * 7), h: 3 + Math.floor(r() * 2), sp: 0.3 + r() * 0.4 }); return a; })();
let drops = [];
function resetWeather() { const r = rng(12), vh = H - VT, n = Math.round(W * vh / 110); drops = []; for (let i = 0; i < n; i++) drops.push([r() * W, r() * vh, 0.6 + r() * 0.6, r() * 6.28]); }

function drawSky(sk, t, weather) {
  let top = sk.top, bot = sk.bot; const vh = H - VT;
  if (weather !== "clear") { top = mixc(top, sk.d > 0.3 ? [84, 90, 104] : [20, 22, 30], 0.6); bot = mixc(bot, sk.d > 0.3 ? [124, 130, 142] : [34, 38, 50], 0.6); }
  for (let i = 0; i < 16; i++) { sc.fillStyle = rgb(mixc(top, bot, Math.pow(i / 15, 1.5))); sc.fillRect(0, VT + Math.floor(i * vh / 16), W, Math.ceil(vh / 16) + 1); }
  const night = 1 - sk.d * 1.6;
  if (night > 0.02 && weather === "clear") stars.forEach(([x, y, ph]) => { sc.globalAlpha = night * (0.55 + 0.45 * Math.sin(t * 1.3 + ph)); sc.fillStyle = "#fff"; sc.fillRect(Math.floor(x * W), VT + Math.floor(y * vh), 1, 1); });
  sc.globalAlpha = 1;
  const a = 2 * Math.PI * sk.tod, sq = (x, y, r, col) => { sc.fillStyle = col; sc.fillRect(Math.round(x) - r, Math.round(y) - r, r * 2, r * 2); };
  const sx = W / 2 + Math.sin(a) * W * 0.42, sy = H * 0.62 - Math.cos(a) * H * 0.5;
  if (sk.golden) { sq(W * 0.68, H * 0.55, 14, "#ffd36b"); sq(W * 0.68, H * 0.55, 9, "#fff0b0"); }
  else if (weather === "clear") {
    if (sy < H * 0.72 && sk.d > 0.02) { sq(sx, sy, 9, "#fff2a8"); sq(sx, sy, 6, "#ffe066"); }
    const mx = WORLD.kind === "camp" ? W * 0.8 : W / 2 - Math.sin(a) * W * 0.42, my = WORLD.kind === "camp" ? H * 0.16 : H * 0.62 + Math.cos(a) * H * 0.5;
    if (my < H * 0.72 && sk.d < 0.9) { sq(mx, my, 7, "#e8ecf5"); sc.fillStyle = "#b9c0d0"; sc.fillRect(Math.round(mx) - 4, Math.round(my) - 3, 3, 3); sc.fillRect(Math.round(mx) + 2, Math.round(my) + 2, 3, 3); }
  }
}
function drawClouds(sk, t, cam, weather) {
  const dark = weather !== "clear", snap = (v) => Math.round(v * K) / K;
  if (sk.golden) {
    bigClouds.forEach((cl) => {
      const span = W + cl.w * 8 + 20, x = snap(mod(cl.x * span - cam * 0.12 - t * cl.sp * 3, span) - cl.w * 8 - 10), y = Math.round(cl.y * H);
      for (let row = 0; row < cl.h; row++) {
        const inset = row === 0 ? 2 : row === cl.h - 1 ? 1 : 0;
        sc.fillStyle = rgb(mixc([255, 214, 120], [128, 82, 160], row / (cl.h - 1)));
        sc.fillRect(x + inset * 8, y + row * 8, (cl.w - inset * 2) * 8, 8);
      }
    });
    return;
  }
  const lit = Math.max(sk.d, 0.16);   // cloud colour multiplies down to a dark blue-grey at night, like the game's data
  const col = dark ? mixc([40, 42, 52], [132, 136, 146], lit) : mixc([25, 25, 38], [255, 255, 255], lit), sh = dark ? mixc([30, 32, 40], [104, 108, 118], lit) : mixc([18, 18, 30], [214, 226, 240], lit);
  clouds.forEach((cl, i) => {
    const span = W + cl.w * 8 + 20, x = snap(mod(cl.x * span - cam * 0.15 - t * cl.sp * 2, span) - cl.w * 8 - 10), y = Math.round(cl.y * H);
    sc.fillStyle = rgb(col); sc.fillRect(x, y, cl.w * 8, cl.h * 8);
    sc.fillRect(x + 8, y - 8, Math.max(8, (cl.w - 2) * 8), 8);
    sc.fillStyle = rgb(sh); sc.fillRect(x, y + cl.h * 8 - 2, cl.w * 8, 2);
    if (dark && i % 2) { sc.fillStyle = rgb(col); sc.fillRect(x - 16, y + 6, cl.w * 8 + 32, 10); }
  });
}
function drawWeather(t, dt, weather, moving) {
  if (weather === "clear") return;
  const snow = weather === "snow", vh = H - VT;
  sc.fillStyle = snow ? "#f4f8ff" : "rgba(150,180,240,.6)";
  drops.forEach((d) => {
    if (moving) { d[1] += (snow ? 20 : 230) * d[2] * dt; d[0] += (snow ? Math.sin(t + d[3]) * 6 : -14) * dt; }
    if (d[1] > vh) d[1] -= vh + 6; d[0] = mod(d[0], W);
    const x = Math.round(d[0] * K) / K, y = VT + Math.round(d[1] * K) / K;
    if (snow) sc.fillRect(x, y, d[2] > 0.9 ? 2 : 1, d[2] > 0.9 ? 2 : 1); else sc.fillRect(x, y, 0.6, 5);
  });
}
function tint(sk, weather) {
  const n = 1 - sk.d;
  if (n > 0.01) { sc.globalCompositeOperation = "multiply"; sc.fillStyle = rgb(mixc([255, 255, 255], [118, 118, 196], n)); sc.fillRect(0, VT, W, H - VT); sc.globalCompositeOperation = "source-over"; }
  if (sk.s > 0.05) { sc.globalAlpha = sk.s * (sk.golden ? 0.16 : 0.12); sc.fillStyle = "#ff8a3d"; sc.fillRect(0, VT, W, H - VT); }
  if (weather === "rain") { sc.globalAlpha = 0.16; sc.fillStyle = "#2a3040"; sc.fillRect(0, VT, W, H - VT); }
  sc.globalAlpha = 1;
  if (typeof setSkyTop === "function") {   // live page (scene.js): the sky strip above the scene on phones
    let c = weather !== "clear" ? mixc(sk.top, sk.d > 0.3 ? [84, 90, 104] : [20, 22, 30], 0.6) : sk.top;
    if (n > 0.01) { const m = mixc([255, 255, 255], [118, 118, 196], n); c = c.map((v, i) => v * m[i] / 255); }
    if (sk.s > 0.05) c = mixc(c, [255, 138, 61], sk.s * (sk.golden ? 0.16 : 0.12));
    if (weather === "rain") c = mixc(c, [42, 48, 64], 0.16);
    setSkyTop(c, "character");
  }
}
