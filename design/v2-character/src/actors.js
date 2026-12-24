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
// A small blocky pup, by default beagle-ish: tan head, floppy brown ears, black saddle, white chest, legs and
// tail tip, red collar. One rig, three poses (stand, sit, sleep) that blend into each other. The pose
// numbers are side-view positions: x forwards, y down, angles clockwise as seen from its right side.
const DOGC = { t: "#c98a45", T: "#a86c32", e: "#6e4420", k: "#1b1410", w: "#f3ede2", W: "#d9d1c3", s: "#2a2420", r: "#c8302c", n: "#2b1b14", g: "#f2c94c" };
const DOG_POSE = {
  stand: { bx: 3, by: -6.5, br: 0, hx: -4, hy: -4.5, hr: 0, hl: 4.5, fx: 3, fy: -4.5, fr: 0, fl: 4.5, kx: 4, ky: -14.5, tx: -6, ty: -8, tr: -0.5, eye: 1 },
  sit:   { bx: 2.5, by: -7.4, br: -0.55, hx: -4.2, hy: -2, hr: -1.45, hl: 3.6, fx: 2.2, fy: -5.2, fr: 0, fl: 5.2, kx: 1.8, ky: -16.6, tx: -4.4, ty: -1.7, tr: -1.3, eye: 1 },
  sleep: { bx: 3, by: -3, br: 0, hx: -4, hy: -1.6, hr: -1.5, hl: 3.5, fx: 3, fy: -1.6, fr: -1.5, fl: 4, kx: 4.5, ky: -7, tx: -6, ty: -2, tr: -1.5, eye: 0 },
};
// ---- breeds (Scene settings). Every breed is the same rig with its own proportions, colours and markings:
//   sc size on screen   L leg length   bl, bh, bw body: length behind the shoulders, half height, half width
//   hs head size   sn, sw, sh snout: length, half width, height   ear: [kind, length, width, half depth] (flop hangs, prick stands)
//   tail: [length, half thickness, extra lift]   lt half leg thickness   tuft, pom: the poodle's topknot and tail end
//   tailPose: its own tail angles for stand, sit, sleep   parts: extra boxes that ride on the head, neck, body or tail
//   ({ on, f, y, r, col }; pair: one on each side; soft: shaded like fluff; inner: the colour inside an ear). With
//   ear: ["parts"] the ears are among them.
//   c colours over DOGC (also m muzzle, l legs, a tail, p tail tip, c chest)   marks: saddle, chest, blaze, mask, ruff, feather, fluff (i inside of an ear)
const DOG_BASE = { sc: 1, L: 4.5, bl: 9, bh: 2.5, bw: 2.75, hs: 6, sn: 3, sw: 1.5, sh: 3, ear: ["flop", 5.5, 1.5], tail: [5, 0.75, 0], lt: 1, c: {}, marks: "" };
const DOG_BREEDS = {
  beagle:    { c: { m: "#f3ede2", l: "#f3ede2", a: "#c98a45", p: "#f3ede2", c: "#f3ede2" }, marks: "saddle chest" },
  collie:    { sc: 1.06, bl: 9.5, sn: 3.5, ear: ["prick", 2.5, 2], tail: [6, 1, -0.35],
               c: { t: "#22201f", T: "#33302e", e: "#151413", m: "#f3ede2", l: "#f3ede2", a: "#22201f", p: "#f3ede2", c: "#f3ede2", W: "#d9d1c3", k: "#c08a3e", n: "#0e0c0b", r: "#2f6fb3" }, marks: "chest blaze ruff" },
  golden:    { sc: 1.16, bl: 9.5, bh: 3, bw: 3, sn: 3.5, ear: ["flop", 6, 1.5], tail: [6.5, 1.25, -0.5],
               c: { t: "#d9a441", T: "#c48f33", e: "#b47c27", m: "#e6bd62", l: "#d9a441", a: "#d9a441", p: "#f0d58c", c: "#f0d58c", W: "#f0d58c", n: "#3a2a1c", r: "#2e8a57" }, marks: "chest feather" },
  chihuahua: { sc: 0.8, L: 3.5, bl: 6.5, bh: 2, bw: 2.25, sn: 2, sw: 1.25, sh: 2.5, ear: ["parts"], tail: [4, 0.5, 0.25], lt: 0.75,
               // big ears, upright from the front and pink inside, with a thin folded lip at the tip
               parts: [{ on: "head", pair: true, f: [0.5, 2], y: [-3.5, 0.5], r: [0.5, 3.5], col: "e", inner: "i" },
                       { on: "head", pair: true, f: [2, 2.5], y: [-3.5, -2], r: [1, 3.5], col: "e", inner: "i" }],
               c: { t: "#dcb37c", T: "#cfa069", e: "#c48f5c", m: "#f1e2c6", l: "#dcb37c", a: "#dcb37c", p: "#dcb37c", c: "#f1e2c6", W: "#f1e2c6", n: "#2b1b14", r: "#d6589a", i: "#e9b9a0" }, marks: "chest" },
  corgi:     { L: 2, bl: 9.5, bw: 3, ear: ["prick", 3.5, 2], tail: [1.5, 1, 0],
               c: { t: "#d98a3d", T: "#c57a30", e: "#c57a30", m: "#f3ede2", l: "#f3ede2", a: "#d98a3d", p: "#f3ede2", c: "#f3ede2", n: "#2b1b14", r: "#2f6fb3" }, marks: "chest blaze" },
  husky:     { sc: 1.1, bh: 2.75, sn: 3.5, ear: ["prick", 3, 2], tail: [5.5, 1.25, 0.75],
               c: { t: "#7d8691", T: "#59616b", e: "#59616b", s: "#4d545d", m: "#f3ede2", l: "#f3ede2", a: "#7d8691", p: "#f3ede2", c: "#f3ede2", k: "#3f9be0", n: "#1b1410", r: "#c8302c" }, marks: "saddle chest mask" },
  dachshund: { sc: 0.95, L: 2, bl: 11.5, bh: 2.25, bw: 2.5, sn: 4, sw: 1.25, sh: 2.5, ear: ["flop", 6.5, 1.5], tail: [5.5, 0.5, -0.45],
               c: { t: "#7c4526", T: "#6a3a1f", e: "#5a2f18", m: "#b9763f", l: "#b9763f", a: "#7c4526", p: "#7c4526", c: "#b9763f", W: "#6a3a1f", n: "#1b1410", r: "#e0a528" }, marks: "chest" },
  lab:       { sc: 1.13, bl: 9.5, bh: 2.75, bw: 3, sn: 3.5, ear: ["flop", 5, 1.5], tail: [6, 1, -0.5],
               c: { t: "#2a2624", T: "#383331", e: "#1c1917", m: "#2a2624", l: "#2a2624", a: "#2a2624", p: "#2a2624", c: "#2a2624", W: "#1c1917", k: "#c08a3e", n: "#0b0a09", r: "#3aa0c8" }, marks: "" },
  poodle:    { L: 5.5, bl: 8, bw: 2.5, sn: 3.5, sw: 1.25, sh: 2.5, ear: ["flop", 5.5, 2], tail: [3.5, 0.5, 0.35], lt: 0.75, tuft: 2, pom: 1.5,
               c: { t: "#f4efe8", T: "#ffffff", e: "#e2d9cc", m: "#f4efe8", l: "#f4efe8", a: "#f4efe8", p: "#ffffff", c: "#f4efe8", W: "#dcd3c6", n: "#2b1b14", r: "#d6589a" }, marks: "" },
  // the beagle's and the husky's build, white and fluffy: a ruff round the neck, a chest puff, a bushy tail over the back
  samoyed:   { bl: 9.5, bh: 3, bw: 3.25, lt: 1.25, ear: ["prick", 3, 2], tail: [5, 1.5, 0], tailPose: [0.55, 0.3, -1.5],
               c: { t: "#f4efe4", T: "#fffdf8", e: "#e9e1d2", m: "#fffdf8", l: "#f4efe4", a: "#f4efe4", p: "#fffdf8", c: "#fffdf8", W: "#d2ccc0", k: "#1b1410", n: "#16110e", r: "#c8302c" }, marks: "fluff",
               parts: [{ on: "neck", f: [-1.5, 3.5], y: [4, 8], r: [-4, 4], col: "c", soft: true },
                       { on: "body", f: [0.5, 2.5], y: [-2, 4], r: [-3.75, 3.75], col: "c", soft: true },
                       { on: "tail", f: [0.5, 4], y: [-6, -2.5], r: [-2, 2], col: "p", soft: true }] },
};
const DOG_BREED_NAMES = { beagle: "Beagle", collie: "Border Collie", golden: "Golden Retriever", chihuahua: "Chihuahua", corgi: "Corgi", husky: "Husky", dachshund: "Dachshund", lab: "Black Lab", poodle: "Poodle", samoyed: "Samoyed" };
// The breed chosen in Scene settings (app.js keeps it in S.breed); the prototype has no such setting and shows the beagle.
function breedNow() { const b = typeof S === "object" && S ? S.breed : ""; return Object.prototype.hasOwnProperty.call(DOG_BREEDS, b) ? b : "beagle"; }
// A breed's three poses, worked out from the beagle's: longer or shorter legs lift or lower everything, a longer
// body reaches further back, and a sitting dog props its chest on its front legs (so short legs give a flatter back).
function breedPoses(B) {
  const dL = B.L - 4.5, dbl = B.bl - 9, dbh = B.bh - 2.5, dhs = B.hs - 6, k = B.L / 4.5, S0 = DOG_POSE.stand, T0 = DOG_POSE.sit, Z0 = DOG_POSE.sleep;
  const stand = { ...S0, by: S0.by - dL - dbh, hx: S0.hx - dbl, hy: -B.L, hl: B.L, fy: -B.L, fl: B.L, ky: S0.ky - dL - 2 * dbh - dhs, tx: S0.tx - dbl, ty: S0.ty - dL - 2 * dbh };
  const fl = Math.max(1.6, T0.fl + 1.15 * dL), by = -(fl + 2.2);
  let lo = 0.05, hi = 0.95;   // the lean of the back that puts the chest at that height
  for (let i = 0; i < 24; i++) { const a = (lo + hi) / 2; if (B.bl * Math.sin(a) + B.bh * Math.cos(a) + 0.565 < -by) lo = a; else hi = a; }
  const a = lo, flat = 0.55 - a;
  const sit = { ...T0, by, br: -a, hx: T0.bx - B.bl * Math.cos(a) + 0.97, hl: T0.hl * k, fx: T0.fx + flat * 2, fy: -fl, fl, kx: T0.kx + flat * 3,
    ky: by - 2 * Math.sin(a) - B.bh * Math.cos(a) - B.hs, tx: T0.bx - B.bl * Math.cos(a) + 0.77 };
  const sleep = { ...Z0, by: Z0.by - dbh, hx: Z0.hx - dbl, hl: Z0.hl * k, fl: Z0.fl * k, ky: Z0.ky - dhs, tx: Z0.tx - dbl };
  if (B.tailPose) { stand.tr = B.tailPose[0]; sit.tr = B.tailPose[1]; sleep.tr = B.tailPose[2]; }   // a tail carried its own way
  return { stand, sit, sleep };
}
function dogPoseStep(dog, mode, dt) {
  const to = dogKit().poses[mode], k = 1 - Math.exp(-dt * 13);
  if (!dog.pose) dog.pose = { ...to };
  for (const f in to) dog.pose[f] += (to[f] - dog.pose[f]) * k;
}
// The dog is a box model too, textured face by face from the art painted below (2 texture pixels per unit),
// so it turns the way the player does. Numbers are in the pose's units: f forwards, y down, r to its right.
const DOG_TS = 2;
function breedBoxes(B) {
  const hw = B.hs / 2, [ek, el, ew, ed = 1] = B.ear, [tl, tt] = B.tail, lt = B.lt, prick = ek === "prick";
  const raw = {
    body:   { f: [-B.bl, 2], y: [-B.bh, B.bh], r: [-B.bw, B.bw] },
    head:   { f: [0, B.hs], y: [0, B.hs], r: [-hw, hw] },
    snout:  { f: [B.hs - 1, B.hs - 1 + B.sn], y: [B.hs - B.sh, B.hs], r: [-B.sw, B.sw] },
    collar: { f: [-0.5, B.hs - 2], y: [B.hs - 0.5, B.hs + 1], r: [-hw + 0.5, hw - 0.5] },
    earR:   prick ? { f: [-ed, ed], y: [-el, 0], r: [hw - ew, hw] } : { f: [-1, 1], y: [0, el], r: [hw - 0.5, hw - 0.5 + ew] },
    earL:   prick ? { f: [-ed, ed], y: [-el, 0], r: [-hw, -hw + ew] } : { f: [-1, 1], y: [0, el], r: [-hw + 0.5 - ew, -hw + 0.5] },
    tail:   { f: [-tt, tt], y: [-tl, 0], r: [-tt, tt] },
    legR:   { f: [-lt, lt], y: [0, 4.5], r: [B.bw - 2 * lt, B.bw] },
    legL:   { f: [-lt, lt], y: [0, 4.5], r: [-B.bw, -B.bw + 2 * lt] },
  };
  if (ek === "parts") { delete raw.earR; delete raw.earL; }
  (B.parts || []).forEach((e, i) => {
    raw["x" + i] = { f: e.f, y: e.y, r: e.r, part: e };
    if (e.pair) raw["x" + i + "m"] = { f: e.f, y: e.y, r: [-e.r[1], -e.r[0]], part: e, twin: "x" + i };
  });
  if (B.tuft) raw.tuft = { f: [0.5, B.hs - 0.5], y: [-B.tuft, 0], r: [-hw + 0.5, hw - 0.5] };
  if (B.pom) raw.pom = { f: [-B.pom, B.pom], y: [-tl - B.pom, -tl + B.pom], r: [-B.pom, B.pom] };
  let x = 0, y = 0, row = 0;   // lay the boxes' nets out on the texture, left to right in rows
  for (const k in raw) {
    const b = raw[k], d = b.f[1] - b.f[0], w = b.r[1] - b.r[0], h = b.y[1] - b.y[0];
    const pw = Math.ceil(2 * (d + w) * DOG_TS) + 2, ph = Math.ceil((d + h) * DOG_TS) + 2;
    if (b.twin) { b.uv = raw[b.twin].uv; boxFaces(b, DOG_TS); continue; }   // (and so do the two of a pair)
    if (k === "earL" || k === "legL") { b.uv = raw[k.slice(0, -1) + "R"].uv; boxFaces(b, DOG_TS); continue; }   // both sides share one net
    if (x + pw > 256) { x = 0; y += row; row = 0; }
    b.uv = [x, y]; x += pw; row = Math.max(row, ph); boxFaces(b, DOG_TS);
  }
  return raw;
}
function paintDog(B, boxes, asleep) {
  const c = document.createElement("canvas"); c.width = 256; c.height = 128;
  const g = c.getContext("2d"), S = DOG_TS, C = { ...DOGC, ...B.c }, has = (m) => B.marks.split(" ").includes(m);
  const R = (x, y, w, h, col) => { g.fillStyle = C[col]; g.fillRect(Math.round(x * S), Math.round(y * S), Math.round(w * S), Math.round(h * S)); };
  const net = (b) => {   // paint on one box: distances are from its back, its top, and (front, top) its right edge
    const d = b.f[1] - b.f[0], w = b.r[1] - b.r[0], h = b.y[1] - b.y[0], ox = b.uv[0] / S, oy = b.uv[1] / S;
    return { d, w, h,
      fill: (col) => { R(ox + d, oy, 2 * w, d, col); R(ox, oy + d, 2 * d + 2 * w, h, col); },
      side: (fb, y, fw, fh, col) => { R(ox + fb, oy + d + y, fw, fh, col); R(ox + d + w + d - fb - fw, oy + d + y, fw, fh, col); },
      front: (u, y, uw, fh, col) => R(ox + d + u, oy + d + y, uw, fh, col),
      back: (u, y, uw, fh, col) => R(ox + 2 * d + w + u, oy + d + y, uw, fh, col),
      top: (u, fb, uw, fd, col) => R(ox + d + u, oy + fb, uw, fd, col),
      bottom: (col) => R(ox + d + w, oy, w, d, col),
    };
  };
  let n = net(boxes.body); n.fill("t");                         // coat, saddle, pale belly, chest
  if (has("saddle")) { n.side(1, 0, n.d - 4, 3, "s"); n.top(0, 1, n.w, n.d - 4, "s"); }
  n.side(2, n.h - 1, n.d - 3, 1, "W"); n.bottom("W");
  if (has("chest")) { n.side(n.d - 2, 2, 2, n.h - 2, "c"); n.front(0, 2, n.w, n.h - 2, "c"); }
  if (has("ruff")) { n.side(n.d - 3, 0, 3, n.h, "c"); n.front(0, 0, n.w, n.h, "c"); n.top(0, n.d - 3, n.w, 3, "c"); }   // a white collar of fur
  if (has("feather")) { n.side(1, n.h - 1.5, n.d - 2, 1.5, "W"); n.side(0, 2, 1.5, n.h - 2, "W"); }                        // long pale fur under and behind
  n = net(boxes.head); n.fill("t"); n.top(1.5, 2, n.w - 3, n.d - 3, "T");
  if (has("mask")) { n.front(0, 2.5, n.w, n.h - 2.5, "m"); n.side(n.d - 2.5, 2.5, 2.5, n.h - 2.5, "m"); n.front(n.w / 2 - 0.75, 0, 1.5, 2.5, "m"); n.top(n.w / 2 - 0.75, n.d - 2, 1.5, 2, "m"); }
  if (has("blaze")) { n.front(n.w / 2 - 0.75, 0, 1.5, n.h, "m"); n.top(n.w / 2 - 0.75, 1.5, 1.5, n.d - 1.5, "m"); }
  // each eye wraps the front corner, so any view shows two at most
  if (asleep) { n.side(n.d - 1.5, 2, 1.5, 0.5, "k"); n.front(0, 2, 1.5, 0.5, "k"); n.front(n.w - 1.5, 2, 1.5, 0.5, "k"); }
  else { n.side(n.d - 1, 1.5, 1, 1, "k"); n.front(0, 1.5, 1, 1, "k"); n.front(n.w - 1, 1.5, 1, 1, "k"); }
  n = net(boxes.snout); n.fill("m"); n.front(n.w / 2 - 0.5, 0, 1, 1, "n"); n.side(n.d - 1, 0, 1, 1, "n"); n.top(n.w / 2 - 0.5, n.d - 1, 1, 1, "n");
  n = net(boxes.collar); n.fill("r"); n.front(n.w / 2 - 0.5, 0.5, 1, 1, "g"); n.side(n.d - 1, 0.5, 1, 1, "g");
  if (boxes.earR) { n = net(boxes.earR); n.fill("e"); }
  if (boxes.earR && B.ear[0] === "prick" && n.w >= 2) n.front(0.5, 1, n.w - 1, n.h - 1, "T");   // the inside of a standing ear
  n = net(boxes.tail); n.fill("a"); n.side(0, 0, n.d, 1.5, "p"); n.front(0, 0, n.w, 1.5, "p"); n.back(0, 0, n.w, 1.5, "p"); n.top(0, 0, n.w, n.d, "p"); R(boxes.tail.uv[0] / S + n.d + n.w, boxes.tail.uv[1] / S, n.w, n.d, "p");
  n = net(boxes.legR); n.fill("l");
  if (boxes.tuft) net(boxes.tuft).fill("T");
  if (boxes.pom) net(boxes.pom).fill("p");
  const soft = (m) => {   // fluff: a shaded underside with a broken edge, and a lighter top
    m.side(0, m.h - 1, m.d, 1, "W"); m.front(0, m.h - 1, m.w, 1, "W"); m.back(0, m.h - 1, m.w, 1, "W"); m.bottom("W");
    for (let x = 0; x + 0.5 <= m.d; x += 1) m.side(x, m.h - 1.5, 0.5, 0.5, "W");
    for (let x = 0.5; x + 0.5 <= m.w; x += 1) { m.front(x, m.h - 1.5, 0.5, 0.5, "W"); m.back(x, m.h - 1.5, 0.5, 0.5, "W"); }
    m.top(0, 0, m.w, m.d, "T"); m.side(0, 0, m.d, 0.5, "T"); m.front(0, 0, m.w, 0.5, "T"); m.back(0, 0, m.w, 0.5, "T");
  };
  if (has("fluff")) { soft(net(boxes.body)); net(boxes.legR).side(0, 3.5, 2 * B.lt, 1, "W"); }
  for (const k in boxes) {
    const e = boxes[k].part; if (!e || boxes[k].twin) continue;
    const m = net(boxes[k]); m.fill(e.col); if (e.soft) soft(m); if (e.inner) m.front(0.5, 0.5, m.w - 1, m.h - 0.5, e.inner);
  }
  return { tex: c, dark: darkCopy(c) };
}
// Everything drawn for a breed is worked out once, the first time that breed is shown.
const dogKits = {};
function dogKit() {
  const id = breedNow();
  if (!dogKits[id]) {
    const B = { ...DOG_BASE, ...DOG_BREEDS[id] }, boxes = breedBoxes(B);
    dogKits[id] = { B, boxes, poses: id === "beagle" ? DOG_POSE : breedPoses(B), awake: paintDog(B, boxes, false), asleep: paintDog(B, boxes, true) };
  }
  return dogKits[id];
}
// How wide the breed's shadow is, and how high the top of its sitting head (where the hearts come out).
function dogSize() { const k = dogKit(); return { shadow: Math.round((k.B.bl + 3) * k.B.sc), head: (k.poses.sit.ky + 1.6) * k.B.sc }; }
function drawDog(g, x, y, dog, t) {
  const kit = dogKit(), Bd = kit.B, hs = Bd.hs, prick = Bd.ear[0] === "prick";
  const P = dog.pose, wa = dog.walkAmp, ph = dog.phase, air = dog.air, art = P.eye > 0.5 ? kit.awake : kit.asleep;
  const yaw = dog.yaw === undefined ? Math.PI / 2 : dog.yaw, hy = dog.headYaw === undefined ? yaw : dog.headYaw;
  const sw = (o) => Math.sin(ph + o) * 0.6 * wa;
  const bob = -Math.abs(Math.sin(ph)) * 0.6 * wa, hb = bob * 0.6 + Math.sin(ph * 2) * 0.3 * wa;
  const wag = Math.sin(t * dog.wagHz * 6.283) * (0.3 + 0.25 * dog.happy);
  const neck = { yaw: hy, yawB: yaw, ax: P.kx + 1 }, B = kit.boxes;
  // the head tips up or down about the neck (the bottom back edge of the head box); the ears ride along
  const pt = dog.headPitch || 0, cp = Math.cos(pt), sp = Math.sin(pt), tip = { th: pt, oy: hs, pf: P.kx, py: P.ky + hb + hs };
  // where the ears join the head: floppy ones hang from just under the top, standing ones sit on it
  const ef = prick ? 1.6 : 1, ey = prick ? 0.3 : 1, flap = prick ? 0.25 : 1;
  const ear = { th: pt + (air * 0.9 - Math.sin(ph * 2) * 0.12 * wa) * flap, pf: P.kx + ef * cp + (ey - hs) * sp, py: P.ky + hb + hs + (ey - hs) * cp - ef * sp };
  const tail = { yaw, th: -(P.tr + Bd.tail[2] + wag), pf: P.tx, py: P.ty + bob };
  const items = [
    { b: B.tail, ...tail },
    { b: B.body, yaw, th: -P.br, pf: P.bx, py: P.by + bob },
    { b: B.legR, yaw, th: -(P.hr + sw(0) + air * 0.5), pf: P.hx, py: P.hy + bob, sy: P.hl / 4.5, bias: 1.5 },
    { b: B.legL, yaw, th: -(P.hr + sw(Math.PI) + air * 0.5), pf: P.hx, py: P.hy + bob, sy: P.hl / 4.5, bias: 1.5 },
    { b: B.legR, yaw, th: -(P.fr + sw(Math.PI) - air * 0.5), pf: P.fx, py: P.fy + bob, sy: P.fl / 4.5, bias: 1.5 },
    { b: B.legL, yaw, th: -(P.fr + sw(0) - air * 0.5), pf: P.fx, py: P.fy + bob, sy: P.fl / 4.5, bias: 1.5 },
    { b: B.collar, ...neck, pf: P.kx, py: P.ky + hb },
    { b: B.head, ...neck, ...tip },
    { b: B.snout, ...neck, ...tip },
    ...(B.earR ? [B.earR, B.earL].map((b) => ({ b, ...neck, ...ear })) : []),
  ];
  for (const k in B) {   // the breed's extra parts, each moving with what it sits on
    const e = B[k].part; if (!e) continue;
    items.push(e.on === "body" ? { b: B[k], yaw, th: -P.br, pf: P.bx, py: P.by + bob } : e.on === "tail" ? { b: B[k], ...tail }
      : e.on === "neck" ? { b: B[k], ...neck, pf: P.kx, py: P.ky + hb } : { b: B[k], ...neck, ...tip });
  }
  if (B.tuft) items.push({ b: B.tuft, ...neck, ...tip });
  if (B.pom) items.push({ b: B.pom, ...tail });
  if (Bd.sc === 1) { drawBoxes(g, art.tex, art.dark, items, x, y); return; }
  g.save(); g.translate(x, y); g.scale(Bd.sc, Bd.sc); drawBoxes(g, art.tex, art.dark, items, 0, 0); g.restore();   // bigger and smaller breeds: the same rig, scaled about its feet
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
