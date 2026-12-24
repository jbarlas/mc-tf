// ======================================================================
// Actors: skins, the side-view player rig, the dog rig and particles.
// All art here is our own (painted in code). A viewer's skin, when the
// server can show it, comes from the same-origin /api/skin endpoint.
// ======================================================================

// ---------------------------------------------------------------- skins (64x64 layout)
// Our original fallback character: explorer hat, red scarf, olive jacket.
function paintExplorer() {
  const c = document.createElement("canvas"); c.width = c.height = 64;
  const g = c.getContext("2d"), r = rng(5);
  const face = (x, y, w, h, col, noise = 0.06) => { for (let j = 0; j < h; j++) for (let i = 0; i < w; i++) { g.fillStyle = rgb(shade(col, 1 - noise + r() * noise * 2)); g.fillRect(x + i, y + j, 1, 1); } };
  const box = (x, y, w, h, d, col, top) => {   // cuboid net: top/bottom row, then right, front, left, back
    face(x + d, y, w, d, top || col); face(x + d + w, y, w, d, shade(col, 0.8));
    face(x, y + d, d, h, shade(col, 0.92)); face(x + d, y + d, w, h, col); face(x + d + w, y + d, d, h, shade(col, 0.92)); face(x + d + w + d, y + d, w, h, shade(col, 0.85));
  };
  const skin = [226, 174, 128], hat = [201, 161, 90], coat = [107, 122, 58], legs = [122, 74, 42];
  box(0, 0, 8, 8, 8, skin, hat);
  box(16, 16, 8, 12, 4, coat); box(40, 16, 4, 12, 4, coat); box(0, 16, 4, 12, 4, legs);
  box(32, 48, 4, 12, 4, coat); box(16, 48, 4, 12, 4, legs);
  g.fillStyle = "#2b1d14"; [[13, 11], [10, 11], [6, 11], [17, 11]].forEach(([x, y]) => g.fillRect(x, y, 1, 1));   // eyes: front and both sides
  g.fillStyle = "#e28a7a"; g.fillRect(14, 12, 1, 1); g.fillRect(9, 12, 1, 1);
  for (let x = 32; x < 64; x++) { g.fillStyle = "#c9a15a"; g.fillRect(x, 8, 1, 2); g.fillStyle = "#7a3b2a"; g.fillRect(x, 10, 1, 1); }   // hat brim (overlay layer)
  face(40, 0, 8, 8, hat);
  face(16, 20, 24, 2, [210, 85, 47]); face(20, 16, 8, 4, [210, 85, 47]);            // scarf
  face(16, 31, 24, 1, [74, 52, 34]); g.fillStyle = "#d8b45a"; g.fillRect(24, 31, 1, 1);   // belt
  [[40, 29], [32, 61]].forEach(([x, y]) => face(x, y, 16, 3, skin));                 // hands
  [[0, 29], [16, 61]].forEach(([x, y]) => face(x, y, 16, 3, [58, 42, 30]));          // boots
  return c;
}

// Bring any accepted skin (64x64, or legacy 64x32) to one 64x64 layout, the way the game does:
// legacy skins get mirrored left limbs, base layers are forced opaque, and a legacy hat layer
// with no transparent pixel at all is ignored.
function normalizeSkin(src) {
  const c = document.createElement("canvas"); c.width = c.height = 64;
  const g = c.getContext("2d", { willReadFrequently: true }); g.imageSmoothingEnabled = false;
  const legacy = src.height === 32;
  g.drawImage(src, 0, 0);
  const im = g.getImageData(0, 0, 64, 64), d = im.data;
  const copyFlip = (sx, sy, dx, dy, w, h) => { for (let y = 0; y < h; y++) for (let x = 0; x < w; x++) { const s = ((sy + y) * 64 + sx + w - 1 - x) * 4, t = ((dy + y) * 64 + dx + x) * 4; d[t] = d[s]; d[t + 1] = d[s + 1]; d[t + 2] = d[s + 2]; d[t + 3] = d[s + 3]; } };
  const opaque = (x0, y0, x1, y1) => { for (let y = y0; y < y1; y++) for (let x = x0; x < x1; x++) d[(y * 64 + x) * 4 + 3] = 255; };
  if (legacy) {
    // left leg from the right leg, left arm from the right arm: outer, inner and front faces
    copyFlip(0, 20, 24, 52, 4, 12); copyFlip(8, 20, 16, 52, 4, 12); copyFlip(4, 20, 20, 52, 4, 12);
    copyFlip(40, 20, 40, 52, 4, 12); copyFlip(48, 20, 32, 52, 4, 12); copyFlip(44, 20, 36, 52, 4, 12);
    let clear = false; for (let y = 0; y < 16 && !clear; y++) for (let x = 32; x < 64; x++) if (d[(y * 64 + x) * 4 + 3] < 128) { clear = true; break; }
    if (!clear) for (let y = 0; y < 16; y++) for (let x = 32; x < 64; x++) d[(y * 64 + x) * 4 + 3] = 0;
  }
  opaque(0, 0, 32, 16); opaque(0, 16, 56, 32); opaque(16, 48, 48, 64);
  g.putImageData(im, 0, 0);
  return c;
}
function skinParts(src) {
  const skin = normalizeSkin(src);
  // crop a face plus its overlay; flip = mirror it (parts for the left-facing set are stored mirrored,
  // because the rig is drawn with scale(-1, 1) when facing left)
  const crop = (x, y, w, h, ox, oy, flip) => {
    const c = document.createElement("canvas"); c.width = w; c.height = h; const g = c.getContext("2d");
    if (flip) { g.translate(w, 0); g.scale(-1, 1); }
    g.drawImage(skin, x, y, w, h, 0, 0, w, h); g.drawImage(skin, ox, oy, w, h, 0, 0, w, h);
    return c;
  };
  const dark = (src2) => { const c = document.createElement("canvas"); c.width = src2.width; c.height = src2.height; const g = c.getContext("2d"); g.drawImage(src2, 0, 0); g.globalCompositeOperation = "source-atop"; g.fillStyle = "rgba(0,0,0,.32)"; g.fillRect(0, 0, c.width, c.height); return c; };
  const R = {   // facing right: we see the character's right side
    head: crop(0, 8, 8, 8, 32, 8), face: crop(8, 8, 2, 8, 40, 8), body: crop(16, 20, 4, 12, 16, 36),
    arm: crop(40, 20, 4, 12, 40, 36), leg: crop(0, 20, 4, 12, 0, 36),
    farArm: dark(crop(32, 52, 4, 12, 48, 52)), farLeg: dark(crop(16, 52, 4, 12, 0, 52)),
  };
  const L = {   // facing left: the left side, stored mirrored
    head: crop(16, 8, 8, 8, 48, 8, true), face: crop(14, 8, 2, 8, 46, 8, true), body: crop(28, 20, 4, 12, 28, 36, true),
    arm: crop(40, 52, 4, 12, 56, 52, true), leg: crop(24, 52, 4, 12, 8, 52, true),
    farArm: dark(crop(48, 20, 4, 12, 48, 36, true)), farLeg: dark(crop(8, 20, 4, 12, 8, 36, true)),
  };
  return { R, L, front: crop(8, 8, 8, 8, 40, 8) };
}

// name (lower case) -> { parts } once the server has answered; everything else is the explorer.
const SKIN_URL = "/api/skin?name=";
const skinCache = new Map(), headWaiters = [];
let explorerParts = null;
function partsFor(name) {
  if (!explorerParts) explorerParts = skinParts(paintExplorer());
  const key = String(name || "").toLowerCase();
  if (!key) return explorerParts;
  const hit = skinCache.get(key);
  if (!hit) { skinCache.set(key, { parts: null }); loadSkin(key); return explorerParts; }
  return hit.parts || explorerParts;
}
async function loadSkin(key) {
  // One same-origin request. Any failure (not on the list, no such player, default skin, offline,
  // file: preview) looks the same from here and simply keeps the explorer.
  try {
    if (!/^[a-z0-9_]{3,16}$/.test(key) || location.protocol === "file:") return;
    const r = await fetch(SKIN_URL + encodeURIComponent(key), { headers: typeof apiHeaders === "function" ? apiHeaders() : {}, credentials: "same-origin" });
    if (!r.ok) return;
    const blob = await r.blob();
    if (blob.size > 16384 || blob.type !== "image/png") return;
    const bmp = await createImageBitmap(blob);
    if (bmp.width !== 64 || (bmp.height !== 64 && bmp.height !== 32)) return;
    skinCache.get(key).parts = skinParts(bmp);
    if (typeof onSkinLoaded === "function") onSkinLoaded(key);
  } catch (e) { /* keep the explorer */ }
}
function headCanvas(name) {
  const c = document.createElement("canvas"); c.width = c.height = 8; c.className = "head"; c.dataset.name = String(name).toLowerCase();
  c.getContext("2d").drawImage(partsFor(name).front, 0, 0); return c;
}

// ---------------------------------------------------------------- player rig
// Proportions, pivots and swing follow the game's humanoid model: head 8, body 12, limbs 12;
// arms pivot 2 below the shoulder top, legs at the hip; legs swing cos(p * 0.6662) * 1.4 * amount
// and arms the opposite way at 1.0 * amount, where amount follows the distance walked per tick.
const RIG = { hip: -12, shoulder: -22, legSwing: 1.4, armSwing: 1.0, freq: 0.6662 };
function figurePose(p, t) {
  const s = Math.cos(p.swing * RIG.freq) * p.amount, idle = Math.sin(t * 20 * 0.067) * 0.05;
  return { leg: s * RIG.legSwing, arm: -s * RIG.armSwing + idle, farArm: s * RIG.armSwing - idle };
}
function drawFigure(g, parts, x, y, p, t) {
  const pose = figurePose(p, t), set = p.turn >= 0 ? parts.R : parts.L;
  const sx = (p.turn >= 0 ? 1 : -1) * Math.max(0.18, Math.abs(p.turn));
  g.save(); g.translate(x, y); g.scale(sx, 1);
  const limb = (img, py, fwd, top) => { g.save(); g.translate(0, py); g.rotate(-fwd); g.drawImage(img, -2, top); g.restore(); };
  limb(set.farArm, RIG.shoulder, pose.farArm, -2);
  limb(set.farLeg, RIG.hip, -pose.leg, 0);
  limb(set.leg, RIG.hip, pose.leg, 0);
  g.drawImage(set.body, -2, -24);
  g.drawImage(set.head, -4, -32); g.drawImage(set.face, 4, -32);
  limb(set.arm, RIG.shoulder, pose.arm, -2);
  g.restore();
}

// ---------------------------------------------------------------- dog companion (our own design)
// A small blocky beagle-ish pup: tan head, floppy brown ears, black saddle, white chest, legs and
// tail tip, red collar. One rig, three poses (stand, sit, sleep) that blend into each other.
const DOGC = { t: "#c98a45", T: "#a86c32", e: "#6e4420", k: "#1b1410", w: "#f3ede2", W: "#d9d1c3", s: "#2a2420", r: "#c8302c", n: "#2b1b14", g: "#f2c94c" };
const DOG_POSE = {
  stand: { bx: 3, by: -6.5, br: 0, hx: -4, hy: -4.5, hr: 0, hl: 4.5, fx: 3, fy: -4.5, fr: 0, fl: 4.5, kx: 4, ky: -14.5, tx: -6, ty: -8, tr: -0.5, eye: 1 },
  sit:   { bx: 2.5, by: -7.4, br: -0.55, hx: -4.2, hy: -2, hr: -1.45, hl: 3.6, fx: 2.2, fy: -5.2, fr: 0, fl: 5.2, kx: 1.8, ky: -16.6, tx: -4.4, ty: -1.7, tr: -1.3, eye: 1 },
  sleep: { bx: 3, by: -3, br: 0, hx: -4, hy: -1.6, hr: -1.5, hl: 3.5, fx: 3, fy: -1.6, fr: -1.5, fl: 4, kx: 4.5, ky: -7, tx: -6, ty: -2, tr: -1.5, eye: 0 },
};
function dogPoseStep(dog, mode, dt) {
  const to = DOG_POSE[mode], k = 1 - Math.exp(-dt * 13);
  if (!dog.pose) dog.pose = { ...to };
  for (const f in to) dog.pose[f] += (to[f] - dog.pose[f]) * k;
}
function drawDog(g, x, y, dog, t) {
  const P = dog.pose, wa = dog.walkAmp, ph = dog.phase, air = dog.air;
  const rect = (px, py, rot, rx, ry, w, h, col) => { g.save(); g.translate(px, py); if (rot) g.rotate(rot); g.fillStyle = DOGC[col]; g.fillRect(rx, ry, w, h); g.restore(); };
  const sw = (o) => Math.sin(ph + o) * 0.6 * wa;
  const bob = -Math.abs(Math.sin(ph)) * 0.6 * wa;
  g.save(); g.translate(x, y); g.scale(dog.flip < 0 ? -1 : 1, 1);
  // tail (behind the body), wagging
  const wag = Math.sin(t * dog.wagHz * 6.283) * (0.3 + 0.25 * dog.happy);
  g.save(); g.translate(P.tx, P.ty + bob); g.rotate(P.tr + wag); g.fillStyle = DOGC.t; g.fillRect(-0.75, -5, 1.5, 5); g.fillStyle = DOGC.w; g.fillRect(-0.75, -5, 1.5, 1.6); g.restore();
  // far legs
  rect(P.hx + 1.5, P.hy + bob, P.hr + sw(Math.PI) + air * 0.5, -1, 0, 2, P.hl, "W");
  rect(P.fx + 1.5, P.fy + bob, P.fr + sw(0) - air * 0.5, -1, 0, 2, P.fl, "W");
  // body: tan, black saddle, white belly and chest
  g.save(); g.translate(P.bx, P.by + bob); g.rotate(P.br);
  g.fillStyle = DOGC.t; g.fillRect(-9, -2.5, 11, 5);
  g.fillStyle = DOGC.s; g.fillRect(-8, -2.5, 7, 3);
  g.fillStyle = DOGC.W; g.fillRect(-7, 1.5, 8, 1);
  g.fillStyle = DOGC.w; g.fillRect(0, -0.5, 2, 3);
  g.restore();
  // near legs
  rect(P.hx, P.hy + bob, P.hr + sw(0) + air * 0.5, -1, 0, 2, P.hl, "w");
  rect(P.fx, P.fy + bob, P.fr + sw(Math.PI) - air * 0.5, -1, 0, 2, P.fl, "w");
  // head group: collar, head, snout, ear
  const hb = bob * 0.6 + Math.sin(ph * 2) * 0.3 * wa;
  g.save(); g.translate(P.kx, P.ky + hb);
  g.fillStyle = DOGC.r; g.fillRect(-0.5, 5.2, 4.5, 1.6); g.fillStyle = DOGC.g; g.fillRect(2.4, 6.6, 1.2, 1.2);
  g.fillStyle = DOGC.t; g.fillRect(0, 0, 6, 6); g.fillStyle = DOGC.T; g.fillRect(2, 0, 3, 1);
  g.fillStyle = DOGC.w; g.fillRect(5, 3, 3, 3); g.fillStyle = DOGC.n; g.fillRect(7, 3, 1, 1);
  g.fillStyle = DOGC.k; if (P.eye > 0.5) g.fillRect(4, 1.4, 1, 1.2); else g.fillRect(3.6, 2.2, 1.8, 0.5);
  g.save(); g.translate(1, 1); g.rotate(-air * 0.9 + Math.sin(ph * 2) * 0.12 * wa); g.fillStyle = DOGC.e; g.fillRect(-1, 0, 2, 5.6); g.restore();
  g.restore();
  g.restore();
}
function drawShadow(g, x, groundY, w, height) {
  if (groundY === null) return;
  const k = clamp(1 - height / 48, 0.35, 1), hw = Math.round(w * k) / 2 + 1;
  g.fillStyle = "rgba(0,0,0," + (0.26 * k).toFixed(3) + ")"; g.fillRect(x - hw, groundY, hw * 2, 1);
}

// ---------------------------------------------------------------- particles (dust, splash, hearts, poof)
let particles = [];
function puff(x, y, n, col, opt = {}) {
  for (let i = 0; i < n; i++) {
    const a = (opt.arc || Math.PI) * (i / Math.max(1, n - 1) - 0.5) - Math.PI / 2, sp = (opt.speed || 22) * (0.6 + 0.4 * ((i * 7) % 5) / 4);
    particles.push({ x, y, vx: Math.cos(a) * sp + (opt.vx || 0), vy: Math.sin(a) * sp * (opt.up || 0.7), g: opt.g === undefined ? 90 : opt.g, t: 0, life: opt.life || 0.4, col, s: opt.size || 1 });
  }
}
function stepParticles(dt) {
  for (const p of particles) { p.t += dt; p.vy += p.g * dt; p.x += p.vx * dt; p.y += p.vy * dt; }
  if (particles.length) particles = particles.filter((p) => p.t < p.life);
}
const HEART = [[1, 0], [3, 0], [0, 1], [1, 1], [2, 1], [3, 1], [4, 1], [1, 2], [2, 2], [3, 2], [2, 3]];
function drawParticles(g, cam) {
  for (const p of particles) {
    if (p.t < 0) continue;
    g.globalAlpha = clamp(1 - p.t / p.life, 0, 1);
    g.fillStyle = p.col;
    const x = Math.round((p.x - cam) * K) / K, y = Math.round(p.y * K) / K;
    if (p.heart) HEART.forEach(([i, j]) => g.fillRect(x + i + Math.sin(p.t * 6 + p.heart) * 3, y + j, 1, 1)); else g.fillRect(x, y, p.s, p.s);
  }
  g.globalAlpha = 1;
}
