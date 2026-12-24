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
  g.fillStyle = "#2b1d14"; [[13, 11], [10, 11]].forEach(([x, y]) => g.fillRect(x, y, 1, 1));   // eyes: on the front face only, as on any skin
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
    // left leg from the right leg, left arm from the right arm: every face, mirrored
    for (const [sx, dx] of [[0, 16], [40, 32]]) {
      copyFlip(sx, 20, dx + 8, 52, 4, 12); copyFlip(sx + 8, 20, dx, 52, 4, 12);        // outer <-> inner sides
      copyFlip(sx + 4, 20, dx + 4, 52, 4, 12); copyFlip(sx + 12, 20, dx + 12, 52, 4, 12);   // front, back
      copyFlip(sx + 4, 16, dx + 4, 48, 4, 4); copyFlip(sx + 8, 16, dx + 8, 48, 4, 4);       // top, bottom
    }
    let clear = false; for (let y = 0; y < 16 && !clear; y++) for (let x = 32; x < 64; x++) if (d[(y * 64 + x) * 4 + 3] < 128) { clear = true; break; }
    if (!clear) for (let y = 0; y < 16; y++) for (let x = 32; x < 64; x++) d[(y * 64 + x) * 4 + 3] = 0;
  }
  opaque(0, 0, 32, 16); opaque(0, 16, 56, 32); opaque(16, 48, 48, 64);
  g.putImageData(im, 0, 0);
  return c;
}
function skinParts(src) {
  const skin = normalizeSkin(src), dark = darkCopy(skin);
  const front = document.createElement("canvas"); front.width = front.height = 8;   // the face, for player lists
  const fg = front.getContext("2d"); fg.drawImage(skin, 8, 8, 8, 8, 0, 0, 8, 8); fg.drawImage(skin, 40, 8, 8, 8, 0, 0, 8, 8);
  return { skin, dark, front };
}

// name (lower case) -> { parts } once the server has answered; everything else is the explorer.
const SKIN_URL = "/api/skin";   // POST {"name": ...}: the name goes in the body, never in the address, so it stays out of logs
const skinCache = new Map(), headWaiters = [];
let explorerParts = null;
function partsFor(name) {
  if (!explorerParts) explorerParts = skinParts(paintExplorer());
  const key = String(name || "").toLowerCase();
  if (!key) return explorerParts;
  const hit = skinCache.get(key);
  if (!hit) { const e = { parts: null }; skinCache.set(key, e); e.done = loadSkin(key); return explorerParts; }   // done: settles when the lookup has answered either way
  return hit.parts || explorerParts;
}
async function loadSkin(key) {
  // One same-origin request. Any failure (no such player, default skin, offline,
  // file: preview) looks the same from here and simply keeps the explorer.
  try {
    if (!/^[a-z0-9_]{3,16}$/.test(key) || location.protocol === "file:") return;
    const r = await fetch(SKIN_URL, { method: "POST", credentials: "same-origin", body: JSON.stringify({ name: key }),
      headers: { ...(typeof apiHeaders === "function" ? apiHeaders() : {}), "Content-Type": "application/json" } });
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
// A real box model, like the game's: head 8x8x8, body 8x12x4, arms and legs 4x12x4, each face textured
// from its own part of the skin (both layers). Arms pivot 2 below the shoulder top, legs at the hip; legs
// swing cos(p * 0.6662) * 1.4 * amount and arms the other way at 1.0 * amount. It is drawn flat-on (no
// perspective) and turned about its upright axis, so walking is a clean side view and a turn sweeps the
// front of the character past the camera. Texels are never blurred: every face is an exact affine map.
const RIG = { hip: -12, shoulder: -22, legSwing: 1.4, armSwing: 1.0, freq: 0.6662 };
// r = towards the character's right, y = down (feet at 0), f = forwards; uv/ov = base and overlay nets
const BOXES = [
  { k: "head", r: [-4, 4], y: [-32, -24], f: [-4, 4], uv: [0, 0], ov: [32, 0] },
  { k: "body", r: [-4, 4], y: [-24, -12], f: [-2, 2], uv: [16, 16], ov: [16, 32] },
  { k: "armR", r: [4, 8], y: [-24, -12], f: [-2, 2], uv: [40, 16], ov: [40, 32], py: RIG.shoulder },
  { k: "armL", r: [-8, -4], y: [-24, -12], f: [-2, 2], uv: [32, 48], ov: [48, 48], py: RIG.shoulder },
  { k: "legR", r: [0, 4], y: [-12, 0], f: [-2, 2], uv: [0, 16], ov: [0, 32], py: RIG.hip },
  { k: "legL", r: [-4, 0], y: [-12, 0], f: [-2, 2], uv: [16, 48], ov: [0, 48], py: RIG.hip },
];
// The six faces of a box: texture offset and size in its net, origin corner, texture x and y directions, normal.
// ts = texture pixels per model unit.
function boxFaces(b, ts = 1) {
  const [r0, r1] = b.r, [y0, y1] = b.y, [f0, f1] = b.f, w = r1 - r0, h = y1 - y0, d = f1 - f0;
  b.faces = [
    { t: [d, d, w, h], o: [f1, r1, y0], u: [0, -1, 0], v: [0, 0, 1], n: [1, 0, 0] },            // front
    { t: [2 * d + w, d, w, h], o: [f0, r0, y0], u: [0, 1, 0], v: [0, 0, 1], n: [-1, 0, 0] },    // back
    { t: [0, d, d, h], o: [f0, r1, y0], u: [1, 0, 0], v: [0, 0, 1], n: [0, 1, 0] },             // its right side
    { t: [d + w, d, d, h], o: [f1, r0, y0], u: [-1, 0, 0], v: [0, 0, 1], n: [0, -1, 0] },       // left side
    { t: [d, 0, w, d], o: [f0, r1, y0], u: [0, -1, 0], v: [1, 0, 0], n: [0, 0, -1] },           // top
    { t: [d + w, 0, w, d], o: [f1, r1, y1], u: [0, -1, 0], v: [-1, 0, 0], n: [0, 0, 1] },       // bottom
  ];
  b.c = [(f0 + f1) / 2, (r0 + r1) / 2, (y0 + y1) / 2]; b.ts = ts;
  return b;
}
BOXES.forEach((b) => boxFaces(b));
function darkCopy(c) {
  const d = document.createElement("canvas"); d.width = c.width; d.height = c.height;
  const g = d.getContext("2d"); g.drawImage(c, 0, 0); g.globalCompositeOperation = "source-atop"; g.fillStyle = "rgba(0,0,0,.34)"; g.fillRect(0, 0, d.width, d.height);
  return d;
}
// Draws box parts flat-on (no perspective), far parts first. Each item places one box:
//   yaw      turn about the upright axis: +90 degrees faces screen-right, 0 faces the camera, -90 faces left
//   th       swing about the side-to-side axis, around the pivot (pf, py); oy = where that pivot is in the box's own numbers
//   sy       stretch along the box's length (the dog's legs shorten when it sits)
//   ax, yawB a part that turns on its own (a head on a neck): the neck is at ax along a body turned by yawB
function drawBoxes(g, tex, dark, items, x, y) {
  const list = [];
  for (const it of items) {
    const b = it.b, sY = Math.sin(it.yaw), cY = Math.cos(it.yaw), st = Math.sin(it.th || 0), ct = Math.cos(it.th || 0), pf = it.pf || 0, py = it.py || 0, oy = it.oy || 0, k = it.sy || 1, ax = it.ax || 0;
    const ox = ax ? ax * Math.sin(it.yawB) : 0, oz = ax ? ax * Math.cos(it.yawB) : 0;
    const dir = (v) => { const yy = v[2] * k, f = v[0] * ct + yy * st; return [f * sY - v[1] * cY, -v[0] * st + yy * ct, f * cY + v[1] * sY]; };
    const pos = (v) => { const q = dir([v[0], v[1], v[2] - oy]), f = pf - ax; q[0] += ox + f * sY; q[1] += py; q[2] += oz + f * cY; return q; };
    const z = pos(b.c)[2];
    list.push({ it, dir, pos, z, key: z + (it.bias || 0) * b.c[1] * sY });
  }
  list.sort((a, c) => a.key - c.key);
  g.save(); g.translate(x, y);
  for (const { it, dir, pos, z } of list) {
    const b = it.b, ts = b.ts, far = clamp(-z / 6, 0, 1);   // parts on the far side are drawn darker, smoothly
    for (const fc of b.faces) {
      const n = dir(fc.n);
      if (n[2] <= 0.002) continue;   // facing away
      // light from the upper left, in front: a face square to the camera is at full brightness, and of the two
      // faces seen in a three-quarter view one is a little darker, so the corner between them reads as a corner
      const shade = 1 - (1 - far) * (1 - 0.9 * (1 - clamp((n[2] * 0.89 - n[0] * 0.45 + 0.41) / 1.3, 0, 1)));
      const o = pos(fc.o), u = dir(fc.u), v = dir(fc.v), [tx, ty, tw, tht] = fc.t;
      g.save(); g.transform(u[0], u[1], v[0], v[1], o[0], o[1]);
      for (const uv of [b.uv, b.ov]) {
        if (!uv) continue;
        g.drawImage(tex, uv[0] + tx * ts, uv[1] + ty * ts, tw * ts, tht * ts, 0, 0, tw, tht);
        if (shade > 0.01) { g.globalAlpha = shade; g.drawImage(dark, uv[0] + tx * ts, uv[1] + ty * ts, tw * ts, tht * ts, 0, 0, tw, tht); g.globalAlpha = 1; }
      }
      g.restore();
    }
  }
  g.restore();
}
function figurePose(p, t) {
  const s = Math.cos(p.swing * RIG.freq) * p.amount, idle = Math.sin(t * 20 * 0.067) * 0.05;
  return { legR: s * RIG.legSwing, legL: -s * RIG.legSwing, armR: -s * RIG.armSwing + idle, armL: s * RIG.armSwing - idle };
}
// Sneaking uses the game's pose: the body leans 0.5 rad and drops 3.2, the head drops 4.2, the arms drop with the
// body and hang 0.4 rad off it, and the legs sit 4 behind. c = 0 standing .. 1 sneaking.
function drawFigure(g, parts, x, y, p, t) {
  const pose = figurePose(p, t), c = p.crouchAmt || 0;
  drawBoxes(g, parts.skin, parts.dark, BOXES.map((b) => {
    const k = b.k, leg = k[0] === "l", arm = k[0] === "a", py = b.py || -24;
    return { b, yaw: k === "head" ? p.headYaw : p.yaw, oy: py, pf: leg ? -2 * c : 2 * c,
      py: py + (k === "head" ? 4.2 : leg ? 0 : 3.2) * c, th: (pose[k] || 0) - (k === "body" ? 0.5 : arm ? 0.4 : 0) * c };
  }), x, y);
}

// ---------------------------------------------------------------- dog companion (our own design)
// A small blocky beagle-ish pup: tan head, floppy brown ears, black saddle, white chest, legs and
// tail tip, red collar. One rig, three poses (stand, sit, sleep) that blend into each other. The pose
// numbers are side-view positions: x forwards, y down, angles clockwise as seen from its right side.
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
// The dog is a box model too, textured face by face from the art painted below (2 texture pixels per unit),
// so it turns the way the player does. Numbers are in the pose's units: f forwards, y down, r to its right.
const DOG_TS = 2;
const DOGB = {
  body:   boxFaces({ f: [-9, 2], y: [-2.5, 2.5], r: [-2.75, 2.75], uv: [0, 0] }, DOG_TS),
  head:   boxFaces({ f: [0, 6], y: [0, 6], r: [-3, 3], uv: [66, 0] }, DOG_TS),
  snout:  boxFaces({ f: [5, 8], y: [3, 6], r: [-1.5, 1.5], uv: [66, 24] }, DOG_TS),
  collar: boxFaces({ f: [-0.5, 4], y: [5.5, 7], r: [-2.5, 2.5], uv: [90, 24] }, DOG_TS),
  earR:   boxFaces({ f: [-1, 1], y: [0, 5.5], r: [2.5, 4], uv: [0, 32] }, DOG_TS),
  earL:   boxFaces({ f: [-1, 1], y: [0, 5.5], r: [-4, -2.5], uv: [0, 32] }, DOG_TS),
  tail:   boxFaces({ f: [-0.75, 0.75], y: [-5, 0], r: [-0.75, 0.75], uv: [14, 32] }, DOG_TS),
  legR:   boxFaces({ f: [-1, 1], y: [0, 4.5], r: [0.75, 2.75], uv: [26, 32] }, DOG_TS),
  legL:   boxFaces({ f: [-1, 1], y: [0, 4.5], r: [-2.75, -0.75], uv: [26, 32] }, DOG_TS),
};
function paintDog(asleep) {
  const c = document.createElement("canvas"); c.width = 128; c.height = 64;
  const g = c.getContext("2d"), S = DOG_TS;
  const R = (x, y, w, h, col) => { g.fillStyle = DOGC[col]; g.fillRect(Math.round(x * S), Math.round(y * S), Math.round(w * S), Math.round(h * S)); };
  const net = (b) => {   // paint on one box: distances are from its back, its top, and (front, top) its right edge
    const d = b.f[1] - b.f[0], w = b.r[1] - b.r[0], h = b.y[1] - b.y[0], ox = b.uv[0] / S, oy = b.uv[1] / S;
    return {
      fill: (col) => { R(ox + d, oy, 2 * w, d, col); R(ox, oy + d, 2 * d + 2 * w, h, col); },
      side: (fb, y, fw, fh, col) => { R(ox + fb, oy + d + y, fw, fh, col); R(ox + d + w + d - fb - fw, oy + d + y, fw, fh, col); },
      front: (u, y, uw, fh, col) => R(ox + d + u, oy + d + y, uw, fh, col),
      top: (u, fb, uw, fd, col) => R(ox + d + u, oy + fb, uw, fd, col),
      bottom: (col) => R(ox + d + w, oy, w, d, col),
    };
  };
  let n = net(DOGB.body); n.fill("t");                         // tan, black saddle, pale belly, white chest
  n.side(1, 0, 7, 3, "s"); n.top(0, 1, 5.5, 7, "s"); n.side(2, 4, 8, 1, "W"); n.bottom("W"); n.side(9, 2, 2, 3, "w"); n.front(0, 2, 5.5, 3, "w");
  n = net(DOGB.head); n.fill("t"); n.top(1.5, 2, 3, 3, "T");   // each eye wraps the front corner, so any view shows two at most
  if (asleep) { n.side(4.5, 2, 1.5, 0.5, "k"); n.front(0, 2, 1.5, 0.5, "k"); n.front(4.5, 2, 1.5, 0.5, "k"); }
  else { n.side(5, 1.5, 1, 1, "k"); n.front(0, 1.5, 1, 1, "k"); n.front(5, 1.5, 1, 1, "k"); }
  n = net(DOGB.snout); n.fill("w"); n.front(1, 0, 1, 1, "n"); n.side(2, 0, 1, 1, "n"); n.top(1, 2, 1, 1, "n");
  n = net(DOGB.collar); n.fill("r"); n.front(2, 0.5, 1, 1, "g"); n.side(3.5, 0.5, 1, 1, "g");
  net(DOGB.earR).fill("e");
  n = net(DOGB.tail); n.fill("t"); n.side(0, 0, 1.5, 1.5, "w"); n.front(0, 0, 1.5, 1.5, "w"); R(DOGB.tail.uv[0] / S, DOGB.tail.uv[1] / S, 6, 1.5, "w"); R(DOGB.tail.uv[0] / S, DOGB.tail.uv[1] / S + 1.5, 6, 1.5, "w");
  net(DOGB.legR).fill("w");
  return { tex: c, dark: darkCopy(c) };
}
let dogArt = null;
function drawDog(g, x, y, dog, t) {
  if (!dogArt) dogArt = { awake: paintDog(false), asleep: paintDog(true) };
  const P = dog.pose, wa = dog.walkAmp, ph = dog.phase, air = dog.air, art = P.eye > 0.5 ? dogArt.awake : dogArt.asleep;
  const yaw = dog.yaw === undefined ? Math.PI / 2 : dog.yaw, hy = dog.headYaw === undefined ? yaw : dog.headYaw;
  const sw = (o) => Math.sin(ph + o) * 0.6 * wa;
  const bob = -Math.abs(Math.sin(ph)) * 0.6 * wa, hb = bob * 0.6 + Math.sin(ph * 2) * 0.3 * wa;
  const wag = Math.sin(t * dog.wagHz * 6.283) * (0.3 + 0.25 * dog.happy);
  const neck = { yaw: hy, yawB: yaw, ax: P.kx + 1 }, B = DOGB;
  // the head tips up or down about the neck (the bottom back edge of the head box); the ears ride along
  const pt = dog.headPitch || 0, cp = Math.cos(pt), sp = Math.sin(pt), tip = { th: pt, oy: 6, pf: P.kx, py: P.ky + hb + 6 };
  drawBoxes(g, art.tex, art.dark, [
    { b: B.tail, yaw, th: -(P.tr + wag), pf: P.tx, py: P.ty + bob },
    { b: B.body, yaw, th: -P.br, pf: P.bx, py: P.by + bob },
    { b: B.legR, yaw, th: -(P.hr + sw(0) + air * 0.5), pf: P.hx, py: P.hy + bob, sy: P.hl / 4.5, bias: 1.5 },
    { b: B.legL, yaw, th: -(P.hr + sw(Math.PI) + air * 0.5), pf: P.hx, py: P.hy + bob, sy: P.hl / 4.5, bias: 1.5 },
    { b: B.legR, yaw, th: -(P.fr + sw(Math.PI) - air * 0.5), pf: P.fx, py: P.fy + bob, sy: P.fl / 4.5, bias: 1.5 },
    { b: B.legL, yaw, th: -(P.fr + sw(0) - air * 0.5), pf: P.fx, py: P.fy + bob, sy: P.fl / 4.5, bias: 1.5 },
    { b: B.collar, ...neck, pf: P.kx, py: P.ky + hb },
    { b: B.head, ...neck, ...tip },
    { b: B.snout, ...neck, ...tip },
    ...[B.earR, B.earL].map((b) => ({ b, ...neck, th: pt + air * 0.9 - Math.sin(ph * 2) * 0.12 * wa, pf: P.kx + cp - 5 * sp, py: P.ky + hb + 6 - sp - 5 * cp })),
  ], x, y);
}
function drawShadow(g, x, groundY, w, height) {
  if (groundY === null) return;
  const k = clamp(1 - height / 48, 0.35, 1), hw = Math.round(w * k) / 2 + 1;
  g.fillStyle = "rgba(0,0,0," + (0.26 * k).toFixed(3) + ")"; g.fillRect(x - hw, groundY, hw * 2, 1);
}

// ---------------------------------------------------------------- particles (dust, splash, poof; the hearts are in hearts.js)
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
function drawParticles(g, cam) {
  for (const p of particles) {
    if (p.t < 0) continue;
    g.globalAlpha = clamp(1 - p.t / p.life, 0, 1);
    g.fillStyle = p.col;
    const x = Math.round((p.x - cam) * K) / K, y = Math.round(p.y * K) / K;
    g.fillRect(x, y, p.s, p.s);
  }
  g.globalAlpha = 1;
}
