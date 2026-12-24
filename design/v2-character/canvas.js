// ======================================================================
// Block engine: original procedural textures, a periodic block world,
// a skin-rendered player, the dog companion, weather and sky.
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
  // CSS textures for the UI (planks sign, dirt panels, stone buttons)
  const css = (c) => "url(" + c.toDataURL() + ")";
  const root = document.documentElement.style;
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
  water:     { file: "water_still", frames: 16 },            // 16x256 strip = 16 animation frames
  sand:      { file: "sand" },
  farm:      { file: "farmland" },
  tuft:      { file: "grass", tint: "#6fb043" },
  flowers:   { files: ["dandelion", "poppy", "oxeye_daisy", "dandelion"] },
  wheat:     { files: ["wheat_stage6", "wheat_stage7", "wheat_stage7"] },
  planks:    { file: "oak_planks", css: "--tex-planks" },
  dirtCss:   { file: "dirt", css: "--tex-dirt" },
};
const TEXTURE_BASE = "textures/";
function loadImg(name) {
  return new Promise((ok, fail) => {
    const src = (typeof TEXTURE_FILES !== "undefined" && TEXTURE_FILES[name]) || TEXTURE_BASE + name + ".png";
    const im = new Image(); im.onload = () => ok(im); im.onerror = fail; im.src = src;
  });
}
function cut(im, y, tint, snow) {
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
let packLoaded = false;
async function loadTexturePack() {
  const results = await Promise.all(Object.entries(TEXTURE_MAP).map(async ([key, m]) => {
    try {
      const names = m.files || [m.file];
      const imgs = await Promise.all(names.map(loadImg));
      if (imgs.some((im) => im.width !== TS || im.height % TS)) throw new Error("not 16px");
      if (m.css) { document.documentElement.style.setProperty(m.css, "url(" + imgs[0].src + ")"); return true; }
      TEX[key] = m.frames ? Array.from({ length: Math.min(m.frames, imgs[0].height / TS) }, (_, i) => cut(imgs[0], i * TS))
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
}

// ---------------------------------------------------------------- skins (64x64 layout)
// Made-up demo skins painted here; the real page loads /api/skin?name=... (same origin).
function paintSkin(spec) {
  const c = document.createElement("canvas"); c.width = c.height = 64;
  const g = c.getContext("2d"), r = rng(spec.seed);
  const face = (x, y, w, h, col, noise = 0.06) => { for (let j = 0; j < h; j++) for (let i = 0; i < w; i++) { g.fillStyle = rgb(shade(col, 1 - noise + r() * noise * 2)); g.fillRect(x + i, y + j, 1, 1); } };
  const box = (x, y, w, h, d, col, top, front) => {   // standard cuboid net: top/bottom row then right,front,left,back
    face(x + d, y, w, d, top || col); face(x + d + w, y, w, d, shade(col, 0.8));
    face(x, y + d, d, h, shade(col, 0.92)); face(x + d, y + d, w, h, front || col); face(x + d + w, y + d, d, h, shade(col, 0.92)); face(x + d + w + d, y + d, w, h, shade(col, 0.85));
  };
  box(0, 0, 8, 8, 8, spec.head, spec.headTop);
  box(16, 16, 8, 12, 4, spec.body); box(40, 16, 4, 12, 4, spec.arm); box(0, 16, 4, 12, 4, spec.leg);
  box(32, 48, 4, 12, 4, spec.arm); box(16, 48, 4, 12, 4, spec.leg);
  spec.extra(g, r, face);
  return c;
}
const SKINS = {
  frog: () => paintSkin({ seed: 3, head: [88, 168, 72], headTop: [88, 168, 72], body: [232, 188, 52], arm: [232, 188, 52], leg: [60, 110, 70],
    extra(g, r, face) {
      // big eyes on the front (8..15, 8..15) and on the right side (0..7, 8..15)
      [[9, 9], [13, 9]].forEach(([x, y]) => { face(x, y, 2, 2, [250, 250, 250], 0); g.fillStyle = "#151515"; g.fillRect(x + (x > 10 ? 1 : 0), y + 1, 1, 1); });
      face(5, 9, 2, 2, [250, 250, 250], 0); g.fillStyle = "#151515"; g.fillRect(6, 10, 1, 1);
      g.fillStyle = "#3e7a32"; g.fillRect(10, 13, 4, 1); g.fillRect(1, 13, 5, 1);
      // knitted beanie overlay (hat layer x+32): stripes on top 3 rows of each side + top face
      for (let x = 32; x < 64; x++) for (let y = 8; y < 11; y++) { g.fillStyle = (y + (x >> 1)) % 2 ? "#c8323a" : "#f2f2f2"; g.fillRect(x, y, 1, 1); }
      face(40, 0, 8, 8, [200, 50, 58]); face(43, 3, 2, 2, [250, 250, 250], 0);
      // raincoat buttons + boots + green hands
      g.fillStyle = "#8a6a1a"; g.fillRect(24, 23, 1, 1); g.fillRect(24, 26, 1, 1); g.fillRect(24, 29, 1, 1);
      face(0, 29, 16, 3, [92, 62, 40]); face(16, 61, 16, 3, [92, 62, 40]);
      face(40, 29, 16, 3, [88, 168, 72]); face(32, 61, 16, 3, [88, 168, 72]);
    } }),
  robot: () => paintSkin({ seed: 9, head: [150, 156, 166], headTop: [170, 176, 186], body: [214, 120, 48], arm: [130, 136, 146], leg: [96, 70, 120],
    extra(g, r, face) { face(9, 10, 6, 2, [90, 230, 210], 0); face(1, 10, 6, 2, [90, 230, 210], 0); g.fillStyle = "#555"; g.fillRect(10, 13, 4, 1); face(12, 0, 1, 1, [240, 80, 60], 0); } }),
  explorer: () => paintSkin({ seed: 5, head: [226, 174, 128], headTop: [201, 161, 90], body: [107, 122, 58], arm: [107, 122, 58], leg: [122, 74, 42],
    extra(g, r, face) {   // our original fallback character: explorer hat, red scarf, olive jacket
      g.fillStyle = "#2b1d14"; g.fillRect(13, 11, 1, 1); g.fillRect(10, 11, 1, 1); g.fillRect(6, 11, 1, 1);
      g.fillStyle = "#e28a7a"; g.fillRect(14, 12, 1, 1); g.fillRect(9, 12, 1, 1);
      for (let x = 32; x < 64; x++) { g.fillStyle = "#c9a15a"; g.fillRect(x, 8, 1, 2); g.fillStyle = "#7a3b2a"; g.fillRect(x, 10, 1, 1); }
      face(40, 0, 8, 8, [201, 161, 90]);
      face(16, 20, 24, 2, [210, 85, 47]); face(20, 16, 8, 4, [210, 85, 47]);
      face(16, 28, 24, 1, [74, 52, 34]); g.fillStyle = "#d8b45a"; g.fillRect(24, 28, 1, 1);
      face(40, 29, 16, 3, [226, 174, 128]); face(32, 61, 16, 3, [226, 174, 128]);
      face(0, 29, 16, 3, [58, 42, 30]); face(16, 61, 16, 3, [58, 42, 30]);
    } }),
};
function crop(skin, x, y, w, h, ox, oy) {
  const c = document.createElement("canvas"); c.width = w; c.height = h; const g = c.getContext("2d");
  g.drawImage(skin, x, y, w, h, 0, 0, w, h);
  if (ox !== undefined && skin.height === 64) g.drawImage(skin, ox, oy, w, h, 0, 0, w, h);
  return c;
}
function darken(src, a) { const c = document.createElement("canvas"); c.width = src.width; c.height = src.height; const g = c.getContext("2d"); g.drawImage(src, 0, 0); g.globalCompositeOperation = "source-atop"; g.fillStyle = "rgba(0,0,0," + a + ")"; g.fillRect(0, 0, c.width, c.height); return c; }
function skinParts(skin) {
  const legacy = skin.height === 32;
  const p = {
    headSide: crop(skin, 0, 8, 8, 8, 32, 8), headFront: crop(skin, 8, 8, 8, 8, 40, 8),
    bodySide: crop(skin, 16, 20, 4, 12, 16, 36), bodyFront: crop(skin, 20, 20, 8, 12, 20, 36),
    arm: crop(skin, 40, 20, 4, 12, 40, 36), leg: crop(skin, 0, 20, 4, 12, 0, 36),
  };
  p.farArm = darken(legacy ? p.arm : crop(skin, 40, 52, 4, 12, 56, 52), 0.3);
  p.farLeg = darken(legacy ? p.leg : crop(skin, 24, 52, 4, 12, 8, 52), 0.3);
  p.head = document.createElement("canvas"); p.head.width = p.head.height = 8; p.head.getContext("2d").drawImage(p.headFront, 0, 0);
  return p;
}
const skinCache = {};
function partsFor(name) {
  const key = skinKeyFor(name);
  if (!skinCache[key]) skinCache[key] = skinParts(SKINS[key]());
  return skinCache[key];
}
// Demo stand-in for /api/skin: allowlisted names with a custom skin get it; everyone
// else (unknown name, not on the list, or a default skin) gets our original explorer.
const DEMO_SKIN = { blockfan_42: "frog", pixel_pal: "robot" };   // MossyMiner: default skin -> explorer
function skinKeyFor(name) {
  const n = String(name || "").toLowerCase();
  return players.some((p) => p.name.toLowerCase() === n) && DEMO_SKIN[n] ? DEMO_SKIN[n] : "explorer";
}
function headCanvas(name) {
  const c = document.createElement("canvas"); c.width = c.height = 8; c.className = "head";
  c.getContext("2d").drawImage(partsFor(name).head, 0, 0); return c;
}
function drawFigure(g, parts, x, y, facing, phase, amp, airborne) {
  // Side view, pivots: shoulder (0,-24), hip (0,-12). Arms and legs swing in
  // opposite pairs, max ~25 degrees; arms hang straight down when idle.
  const A = 0.44, s = Math.sin(phase) * A * amp;
  const legA = airborne ? 0.3 : s, armA = airborne ? 0.18 : s * 0.9;
  g.save(); g.translate(Math.round(x), Math.round(y)); if (facing < 0) g.scale(-1, 1);
  const limb = (img, px, py, ang) => { g.save(); g.translate(px, py); g.rotate(ang); g.drawImage(img, -2, 0); g.restore(); };
  limb(parts.farArm, 0, -24, armA);      // far arm swings with the near leg
  limb(parts.farLeg, 0, -12, -legA);
  limb(parts.leg, 0, -12, legA);
  g.drawImage(parts.bodySide, -2, -24);
  g.drawImage(parts.headSide, -4, -32); g.drawImage(parts.headFront, 0, 0, 2, 8, 4, -32, 2, 8);
  limb(parts.arm, 0, -24, -armA);        // near arm opposite the near leg
  g.restore();
}

// ---------------------------------------------------------------- dog companion (our own design)
// A small blocky beagle-ish pup: tan head and floppy brown ears, black saddle,
// white chest/legs/tail tip, red collar. Facing right; origin = feet centre.
const DOGC = { t: "#c98a45", T: "#a86c32", e: "#6e4420", k: "#1b1410", w: "#f3ede2", W: "#d9d1c3", s: "#2a2420", r: "#c8302c", n: "#2b1b14" };
function dogRects(mode, frame, wag) {
  const R = [];   // [x, y, w, h, colourKey]
  const tail = (bx, by) => { const up = wag ? 1 : 0; R.push([bx - 1, by - 2 - up, 1, 2 + up, "t"], [bx - 2, by - 3 - up, 1, 2, "t"], [bx - 2 - (wag ? 0 : 1), by - 4 - up, 1, 1, "w"]); };
  if (mode === "sleep") {
    R.push([-6, -4, 11, 4, "t"], [-5, -4, 7, 2, "s"], [-4, -1, 8, 1, "W"]);          // curled body
    R.push([4, -5, 5, 4, "t"], [8, -3, 2, 2, "w"], [9, -3, 1, 1, "n"], [5, -5, 2, 5, "e"], [7, -4, 1, 1, "k"], [3, -4, 1, 3, "r"]);
    R.push([-8, -2, 2, 1, "t"], [-9, -2, 1, 1, "w"]);
    return R;
  }
  if (mode === "sit") {
    R.push([-5, -6, 6, 6, "t"], [-5, -6, 4, 3, "s"], [-4, -1, 5, 1, "W"]);           // haunch
    R.push([0, -9, 5, 6, "w"], [1, -9, 3, 2, "t"]);                                     // chest
    R.push([2, -3, 2, 3, "w"], [4, -3, 1, 3, "W"]);                                     // front legs
    R.push([1, -15, 6, 6, "t"], [6, -12, 3, 3, "w"], [8, -12, 1, 1, "n"], [5, -14, 1, 1, "k"], [1, -14, 2, 6, "e"], [3, -15, 3, 1, "T"]);   // head + ear
    R.push([0, -10, 5, 1, "r"], [3, -9, 1, 1, "#f2c94c"]);                              // collar + tag
    tail(-5, -1);
    return R;
  }
  const lift = frame ? 1 : 0;                                                            // walk / stand
  R.push([-6, -9, 11, 5, "t"], [-5, -9, 7, 3, "s"], [-4, -5, 8, 1, "W"]);
  R.push([-5, -4, 2, 4 - lift, "w"], [-3, -4, 2, 4 - (1 - lift), "W"], [2, -4, 2, 4 - (1 - lift), "w"], [4, -4, 1, 4 - lift, "W"]);
  R.push([4, -14, 6, 6, "t"], [9, -11, 3, 3, "w"], [11, -11, 1, 1, "n"], [8, -13, 1, 1, "k"], [4, -13, 2, 6, "e"], [6, -14, 3, 1, "T"]);
  R.push([3, -9, 2, 4, "r"], [4, -6, 1, 1, "#f2c94c"]);
  tail(-6, -7);
  return R;
}
function drawDog(g, x, y, facing, mode, frame, wag) {
  g.save(); g.translate(Math.round(x), Math.round(y)); if (facing < 0) g.scale(-1, 1);
  g.fillStyle = "rgba(0,0,0,.25)"; g.fillRect(-6, 0, 13, 1);
  for (const [rx, ry, w, h, k] of dogRects(mode, frame, wag)) { g.fillStyle = DOGC[k] || k; g.fillRect(rx, ry, w, h); }
  g.restore();
}
function drawHeart(g, x, y, a) { g.globalAlpha = a; g.fillStyle = "#ff6b8a"; [[1, 0], [3, 0], [0, 1], [1, 1], [2, 1], [3, 1], [4, 1], [1, 2], [2, 2], [3, 2], [2, 3]].forEach(([i, j]) => g.fillRect(Math.round(x) + i, Math.round(y) + j, 1, 1)); g.globalAlpha = 1; }

// ---------------------------------------------------------------- entities + physics
const G = 760, JUMP = 215, WALK = 64;
const player = { x: 8 * TS, y: 0, vx: 0, vy: 0, w: 8, h: 30, onGround: false, facing: 1, phase: 0, amp: 0 };
const dog = { x: 6 * TS, y: 0, vx: 0, vy: 0, w: 12, h: 10, onGround: false, facing: 1, phase: 0, hopT: -9 };
function hits(e, x, y) {
  const l = Math.floor((x - e.w / 2) / TS), rr = Math.floor((x + e.w / 2 - 0.01) / TS), tp = Math.floor((y - e.h) / TS), bt = Math.floor((y - 0.01) / TS);
  for (let c = l; c <= rr; c++) for (let r = tp; r <= bt; r++) if (solidCell(c, r)) return true;
  return false;
}
function inWater(e) { return cell(Math.floor(e.x / TS), Math.floor((e.y - 4) / TS)) === WATER; }
function stepBody(e, dt) {
  const wet = inWater(e);
  e.vy = Math.min(e.vy + G * (wet ? 0.3 : 1) * dt, wet ? 60 : 420);
  e.blocked = false;
  let nx = e.x + e.vx * dt;
  if (hits(e, nx, e.y)) {
    if (e.vx > 0) nx = Math.floor((nx + e.w / 2) / TS) * TS - e.w / 2 - 0.01; else nx = (Math.floor((nx - e.w / 2) / TS) + 1) * TS + e.w / 2 + 0.01;
    if (hits(e, nx, e.y)) nx = e.x; e.vx = 0; e.blocked = true;
  }
  e.x = nx;
  let ny = e.y + e.vy * dt; e.onGround = false;
  if (hits(e, e.x, ny)) {
    if (e.vy > 0) { ny = Math.floor((ny - 0.01) / TS) * TS; e.onGround = true; } else ny = (Math.floor((ny - e.h) / TS) + 1) * TS + e.h + 0.01;
    if (hits(e, e.x, ny)) ny = e.y; e.vy = 0;
  }
  e.y = ny;
}
function groundAhead(e, dir, look = 4) { const c = Math.floor((e.x + dir * (e.w / 2 + look)) / TS); for (let r = Math.floor(e.y / TS); r < Math.min(ROWS, Math.floor(e.y / TS) + 3); r++) if (solidCell(c, r)) return true; return false; }
function wallAhead(e, dir) { return hits(e, e.x + dir * 3, e.y - 1); }
function respawn(e, near) {
  const c0 = Math.floor(near / TS);
  for (let d = 0; d < PW; d++) for (const c of [c0 + d, c0 - d]) { const s = surfaceRow(c); if (s > 1) { e.x = c * TS + 8; e.y = s * TS; e.vx = e.vy = 0; return; } }
}
function camLead() { return W > 200 ? W * 0.2 : Math.min(Math.max(W * 0.3, 44), W * 0.6); }   // wide screens: keep clear of the centred menu
function placeDog() {
  for (const off of [-18 * player.facing, 18 * player.facing, -30 * player.facing, 0]) {
    const x = player.x + off, c = Math.floor(x / TS), s = surfaceRow(c);
    if (s > 0 && Math.abs(s * TS - player.y) <= TS) { dog.x = x; dog.y = s * TS; dog.vx = dog.vy = 0; return; }
  }
  dog.x = player.x; dog.y = player.y; dog.vx = dog.vy = 0;
}
function snapToGround(e) { const c = Math.floor(e.x / TS), s = surfaceRow(c); if (s > 0) e.y = s * TS; else respawn(e, e.x); e.vy = 0; }

// input
const keys = new Set(); let touchDir = 0, jumpQueued = false, lastInput = -1e9, lastTap = 0;
function controlsAllowed() {
  if (!S.motion || document.hidden) return false;
  if (!document.getElementById("titleScreen").classList.contains("on")) return false;
  const a = document.activeElement; if (!a || a === document.body || a === fgc) return true;
  return false;   // a button, input or menu has focus: keys belong to it
}
document.addEventListener("keydown", (e) => {
  if (e.ctrlKey || e.metaKey || e.altKey || !controlsAllowed()) return;
  const k = e.key.toLowerCase();
  if (["a", "d", "w", "arrowleft", "arrowright", "arrowup", " "].includes(k)) {
    e.preventDefault(); lastInput = clock;
    if (k === " " || k === "w" || k === "arrowup") jumpQueued = true; else keys.add(k);
  }
});
document.addEventListener("keyup", (e) => keys.delete(e.key.toLowerCase()));
addEventListener("blur", () => keys.clear());

// ---------------------------------------------------------------- loop
let clock = 0, camX = 0, panX = 0, autoDir = 1, autoT = 0, stuckT = 0, stuckX = 0, stuckHops = 0, AUTO_WALK = 46, raf = 0, lastFrame = 0, lastStep = 0, eggUntil = 0, hearts = [], idleSince = 0, autoPhase = 0;
const reduceMQ = matchMedia("(prefers-reduced-motion: reduce)");
function tod() { return S.tod === "cycle" ? (clock / 120 + 0.08) % 1 : { day: 0, sunset: 0.25, night: 0.5 }[S.tod]; }
function sceneKind() { return clock < eggUntil ? "field" : S.loc; }

function update(dt) {
  clock += dt;
  // player control: keys / touch, else a gentle autopilot that pans the panorama
  let dir = 0;
  if (keys.has("a") || keys.has("arrowleft")) dir -= 1;
  if (keys.has("d") || keys.has("arrowright")) dir += 1;
  if (touchDir) dir = touchDir;
  const manual = dir !== 0 || clock - lastInput < 6;
  if (!manual) {
    // autopilot: stroll, pause now and then, jump steps and gaps; if blocked >1 s hop, then turn around
    autoT += dt;
    const pausing = autoT % 14 > 11 && player.onGround && groundAhead(player, autoDir, 1) && !wallAhead(player, autoDir);   // never pause mid-jump or at an edge
    dir = pausing ? 0 : autoDir;
    if (dir && player.onGround && (wallAhead(player, dir) || !groundAhead(player, dir, 1))) jumpQueued = true;   // take off at the very edge
    if (dir && Math.abs(player.x - stuckX) < 2) { stuckT += dt; } else { stuckT = 0; stuckX = player.x; }
    if (stuckT > 0.35) { if (stuckHops++ < 1) jumpQueued = true; else { autoDir = -autoDir; stuckHops = 0; } stuckT = 0; stuckX = player.x; }   // hop, then turn: never stuck >1 s
    if (!stuckT && Math.abs(player.x - stuckX) >= 2) stuckHops = 0;
  }
  player.vx = dir * (manual ? WALK : AUTO_WALK);
  if (dir) player.facing = dir;
  if (jumpQueued) { if (player.onGround) player.vy = -JUMP; else if (inWater(player)) player.vy = -110; jumpQueued = false; }
  stepBody(player, dt);
  if (player.y > H + 60) respawn(player, player.x);
  const moving = Math.abs(player.vx) > 1 && player.onGround;
  player.amp = lerp(player.amp, moving ? 1 : 0, Math.min(1, dt * 10));
  if (moving) player.phase += Math.abs(player.vx) * dt * 0.2; else if (player.amp < 0.05) player.phase = 0;
  if (Math.abs(player.vx) > 1 || !player.onGround) idleSince = clock;

  // dog follows the player
  const target = player.x - 18 * player.facing, dx = target - dog.x;
  if (Math.hypot(player.x - dog.x, player.y - dog.y) > 44) placeDog();   // fell behind: pop in next to the player
  dog.vx = Math.abs(dx) > 6 ? Math.sign(dx) * Math.min(80, Math.abs(dx) * 2.2) : 0;
  if (dog.vx) dog.facing = Math.sign(dog.vx); else dog.facing = player.x > dog.x ? 1 : -1;
  if (dog.onGround && dog.vx && (wallAhead(dog, Math.sign(dog.vx)) || !groundAhead(dog, Math.sign(dog.vx)) && player.y < dog.y + 8)) dog.vy = -200;
  if (clock - dog.hopT < 0.05 && dog.onGround) dog.vy = -300;                 // egg super-hop
  stepBody(dog, dt);
  if (dog.y > H + 60) placeDog();

  // camera follows the player (never pans past them); player sits ~1/3 in from the side they walk away from
  const lead = camLead();
  const want = player.facing > 0 ? player.x - lead : player.x - (W - lead);
  panX = lerp(panX, want, Math.min(1, dt * 2.5)); camX = panX;
  if (dog.x - camX < -2 || dog.x - camX > W + 2 || dog.y - player.y > 24) placeDog();   // dropped into a gap or off screen: back beside you
  dog.frame = Math.abs(dog.vx) > 1 ? Math.floor(clock * 8) % 2 : 0;
  hearts = hearts.filter((h) => (h.t += dt) < 1.6);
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

  // sharp foreground: dog, player, hearts
  fx.clearRect(0, 0, W, H);
  const idle = clock - idleSince > 2, still = Math.abs(dog.vx) < 1 && dog.onGround;
  const mode = still && idle && kind === "camp" && clock - idleSince > 6 ? "sleep" : still ? "sit" : "walk";
  const happy = clock - dog.hopT < 3;
  drawDog(fx, dog.x - camX, dog.y, dog.facing, mode, dog.frame, S.motion && Math.floor(clock * (happy ? 12 : 5)) % 2 === 1);
  if (mode === "sleep") { const zt = (clock % 3) / 3; fx.globalAlpha = 1 - zt; fx.fillStyle = "#e6ecff"; const zx = Math.round(dog.x - camX + 6 * dog.facing + zt * 4), zy = Math.round(dog.y - 10 - zt * 10); fx.fillRect(zx, zy, 3, 1); fx.fillRect(zx + 1, zy + 1, 1, 1); fx.fillRect(zx, zy + 2, 3, 1); fx.globalAlpha = 1; }
  drawFigure(fx, partsFor(meName()), player.x - camX, player.y, player.facing, player.phase, player.amp, !player.onGround);
  hearts.forEach((h) => drawHeart(fx, h.x - camX + Math.sin(h.t * 6 + h.p) * 3, h.y - h.t * 26, 1 - h.t / 1.6));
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

function animating() { return S.motion && !document.hidden && !document.body.classList.contains("loading"); }
function frame(now) {
  raf = requestAnimationFrame(frame);
  const active = clock - lastInput < 6 || touchDir;
  const minGap = active ? 30 : 75;                 // ~30 fps while you play, ~13 fps for the panorama
  if (now - lastFrame < minGap) return;
  const dt = Math.min(0.1, (now - (lastStep || now)) / 1000); lastStep = now; lastFrame = now;
  for (let t = dt; t > 0; t -= 1 / 60) update(Math.min(t, 1 / 60));   // fixed physics substeps
  paint(dt);
}
function restartLoop() {
  cancelAnimationFrame(raf); raf = 0; lastStep = 0;
  if (animating()) raf = requestAnimationFrame(frame);
  else { player.vx = 0; paint(0); }   // reduced motion: still pose
}

// ---------------------------------------------------------------- scene management
function applyScene(rebuildOnly) {
  const kind = sceneKind();
  buildWorld(kind, S.weather === "snow");
  snapToGround(player); placeDog(); panX = camX = player.x - camLead();
  if (!rebuildOnly) restartLoop(); else paint(0);
}
function resizeCanvas() {
  W = Math.max(160, Math.round(H * innerWidth / innerHeight));
  bgc.width = fgc.width = W; bgc.height = fgc.height = H;
  bx.imageSmoothingEnabled = false; fx.imageSmoothingEnabled = false;
  resetWeather(); if (layer) paint(0);
}
document.addEventListener("visibilitychange", restartLoop);
addEventListener("resize", resizeCanvas);

// ---------------------------------------------------------------- touch + the dog easter egg
function toLow(ev) { const r = fgc.getBoundingClientRect(); return [(ev.clientX - r.left) * W / r.width, (ev.clientY - r.top) * H / r.height]; }
function onDog(x, y) { const mx = dog.x - camX, my = dog.y; return x > mx - 13 && x < mx + 13 && y > my - 17 && y < my + 3; }
fgc.addEventListener("pointermove", (ev) => { const [x, y] = toLow(ev); fgc.style.cursor = onDog(x, y) ? "pointer" : "default"; });
fgc.addEventListener("pointerdown", (ev) => {
  const [x, y] = toLow(ev);
  fgc.focus({ preventScroll: true });
  if (onDog(x, y)) { egg(); return; }
  if (!S.motion) return;
  lastInput = clock;
  const now = performance.now();
  if (now - lastTap < 300) jumpQueued = true;
  lastTap = now;
  touchDir = ev.clientX < innerWidth / 2 ? -1 : 1;
});
addEventListener("pointerup", () => { touchDir = 0; });
addEventListener("pointercancel", () => { touchDir = 0; });
function egg() {
  dog.hopT = clock;
  for (let i = 0; i < 5; i++) hearts.push({ x: dog.x - 3 + i * 2 - 4, y: dog.y - 14, t: -i * 0.12, p: i });
  const toast = document.getElementById("egg");
  const already = S.loc === "field";
  toast.textContent = already ? "Good dog!" : "Good dog! Golden hour!";
  toast.hidden = false; setTimeout(() => (toast.hidden = true), 2200);
  if (!already) { eggUntil = clock + 8; applyScene(true); setTimeout(() => { eggUntil = 0; applyScene(true); }, 8000); }
  if (!animating()) { paint(0); }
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
};
function drawTitle(name) {
  const text = name.toUpperCase().replace(/[^A-Z0-9 _!-]/g, "").slice(0, 16) || "SERVER";
  const C = 8, DEPTH = 5, PAD = 3, cells = [];   // cell size, extrusion depth (px), outline pad
  let cx = 0;
  for (const ch of text) { const g = GLYPHS[ch] || GLYPHS[" "]; g.forEach((row, y) => { for (let x = 0; x < row.length; x++) if (row[x] === "1") cells.push([cx + x, y]); }); cx += g[0].length + 1; }
  const wCells = cx - 1, cv = document.getElementById("titleArt");
  cv.width = wCells * C + DEPTH + PAD * 2; cv.height = 7 * C + DEPTH + PAD * 2;
  const g = cv.getContext("2d"), set = new Set(cells.map(([x, y]) => x + "," + y)), r = rng(17);
  const at = (x, y) => set.has(x + "," + y);
  const X = (x) => PAD + x * C, Y = (y) => PAD + y * C;
  // 1) black outline around the whole extruded shape
  g.fillStyle = "#000";
  for (let d = 0; d <= DEPTH; d++) cells.forEach(([x, y]) => g.fillRect(X(x) + d - 2, Y(y) + d - 2, C + 4, C + 4));
  // 2) extrusion: dark dirt, one pixel step at a time (down-right)
  for (let d = DEPTH; d >= 1; d--) cells.forEach(([x, y]) => { g.fillStyle = d > DEPTH / 2 ? "#2b2b30" : "#46464c"; g.fillRect(X(x) + d, Y(y) + d, C, C); });
  // 3) faces: our grass-topped dirt texture, grass only on top edges
  cells.forEach(([x, y]) => {
    const ox = X(x), oy = Y(y), top = !at(x, y - 1), left = !at(x - 1, y), bot = !at(x, y + 1), right = !at(x + 1, y);
    for (let j = 0; j < C; j++) for (let i = 0; i < C; i++) {
      let col = shade(pick(r, PAL.stone, [5, 3, 3, 1, 1]), 1.22 - (y * C + j) * 0.006);   // light top, slightly darker toward the base
      if ((top && j === 0) || (left && i === 0)) col = shade(col, 1.25);
      if ((bot && j === C - 1) || (right && i === C - 1)) col = shade(col, 0.72);
      g.fillStyle = rgb(col); g.fillRect(ox + i, oy + j, 1, 1);
    }
  });
  cv.setAttribute("aria-label", text);
}
