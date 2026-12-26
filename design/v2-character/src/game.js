// ======================================================================
// Game: physics, controls, the dog's brain, camera, the frame loop,
// scene management and pointer/touch handling.
// ======================================================================

// Movement numbers follow the game (16 texels = 1 block, 20 ticks = 1 s): gravity 0.08 blocks/tick^2
// with 0.98 drag, a jump that tops out at 1.25 blocks and lasts 0.6 s (the game's 0.42 blocks/tick, converted
// for smooth sub-tick stepping), walking 4.317 blocks/s.
// sneak: 0.3 of walking speed and a 1.5-block-tall body, as in the game
const PHYS = { sneak: 0.3, standH: 29, sneakH: 24, g: 512, drag: 0.98, jump: 150.6, walk: 69, stroll: 44, kGround: 12, kAir: 3, coyote: 0.09, buffer: 0.13 };
const player = { x: 8 * TS, y: 0, vx: 0, vy: 0, w: 8, h: 29, onGround: false, facing: 1, yaw: Math.PI / 2, headYaw: Math.PI / 2, turning: false, crouch: false, crouchAmt: 0, swing: 0, amount: 0, wet: false, blocked: 0, coyote: 0, jumpBuf: 0, safeX: 8 * TS, safeY: 0, air: 0, movedAt: 0 };
const dog = { x: 6 * TS, y: 0, vx: 0, vy: 0, w: 12, h: 10, onGround: false, facing: 1, yaw: Math.PI / 2, headYaw: Math.PI / 2, headPitch: 0, turning: false, phase: 0, walkAmp: 0, air: 0, happy: 0, wagHz: 2.2, follow: false, pose: { ...DOG_POSE.stand }, mode: "stand", blocked: 0, wet: false };

function hits(e, x, y) {
  const l = Math.floor((x - e.w / 2) / TS), rr = Math.floor((x + e.w / 2 - 0.01) / TS), tp = Math.floor((y - e.h) / TS), bt = Math.floor((y - 0.01) / TS);
  for (let c = l; c <= rr; c++) for (let r = tp; r <= bt; r++) if (solidCell(c, r)) return true;
  return false;
}
const waterAt = (x, y) => cell(Math.floor(x / TS), Math.floor(y / TS)) === WATER;
function moveBody(e, dt) {
  const wasWet = e.wet;
  e.wet = waterAt(e.x, e.y - Math.min(6, e.h / 2));
  if (e.wet && !wasWet && e.vy > 30) puff(e.x, Math.floor(e.y / TS) * TS, 6, "#cfe4ff", { speed: 34, life: 0.45 });
  e.vy = (e.vy + PHYS.g * (e.wet ? 0.25 : 1) * dt) * Math.pow(e.wet ? 0.8 : PHYS.drag, 20 * dt);
  if (e.wet) e.vy = Math.min(e.vy, 40);
  e.blocked = 0;
  let nx = e.x + e.vx * dt;
  if (hits(e, nx, e.y)) {
    const dir = Math.sign(e.vx);
    nx = dir > 0 ? Math.floor((nx + e.w / 2) / TS) * TS - e.w / 2 - 0.01 : (Math.floor((nx - e.w / 2) / TS) + 1) * TS + e.w / 2 + 0.01;
    if (hits(e, nx, e.y)) nx = e.x;
    e.vx = 0; e.blocked = dir;
  }
  e.x = nx;
  let ny = e.y + e.vy * dt; const was = e.onGround; e.onGround = false;
  if (hits(e, e.x, ny)) {
    if (e.vy > 0) { ny = Math.floor((ny - 0.01) / TS) * TS; e.onGround = true; if (!was && e.vy > 90 && !e.wet) puff(e.x, ny, 4, "rgba(230,225,210,.8)", { speed: 16, up: 0.35, life: 0.3 }); }
    else ny = (Math.floor((ny - e.h) / TS) + 1) * TS + e.h + 0.01;
    if (hits(e, e.x, ny)) ny = e.y;
    e.vy = 0;
  }
  e.y = ny;
  if (!e.onGround && e.vy >= 0 && e.vy < 40 && hits(e, e.x, e.y + 0.6)) e.onGround = true;   // resting contact, whatever the step size
}
// A one-block step right ahead, with room to land on it (the game's auto-jump).
function stepAhead(e, dir, look) {
  const col = Math.floor((e.x + dir * (e.w / 2 + look)) / TS), foot = Math.floor((e.y - 1) / TS), rows = Math.ceil(e.h / TS), own = Math.floor(e.x / TS);
  if (!solidCell(col, foot)) return false;
  for (let k = 1; k <= rows; k++) if (solidCell(col, foot - k) || solidCell(own, foot - k - rows + 1)) return false;
  return true;
}
// What lies just past the centre: 0 = keep walking, 1 = a gap or one-block channel worth jumping, -1 = no way on.
function gapAhead(e, dir) {
  if (!e.onGround || e.wet) return 0;
  const col = Math.floor((e.x + dir) / TS), foot = Math.floor((e.y - 1) / TS);
  if (solidCell(col, foot + 1)) return 0;
  if (cell(col, foot + 1) === WATER) return solidCell(col + dir, foot + 1) ? 1 : 0;      // hop a one-block channel, wade a pond
  if (solidCell(col, foot + 2) || cell(col, foot + 2) === WATER) return 0;               // a step down
  for (let r = foot - 1; r <= foot + 3; r++) if (solidCell(col + dir, r + 1) && !solidCell(col + dir, r) && !solidCell(col + dir, r - 1)) return 1;
  return -1;
}
function groundBelow(e) {   // y of the surface under an actor (for its shadow), or null over a drop or water
  const c = Math.floor(e.x / TS);
  for (let r = Math.max(0, Math.floor((e.y - 0.5) / TS)); r < ROWS && r < Math.floor(e.y / TS) + 5; r++) { if (cell(c, r) === WATER) return null; if (solidCell(c, r)) return r * TS; }
  return null;
}
function surfaceNear(x) {   // a safe standing spot at or near x: [x, y]
  const c0 = Math.floor(x / TS);
  for (let d = 0; d < PW; d++) for (const c of [c0 + d, c0 - d]) { const s = surfaceRow(c); if (s > 1 && cell(c, s - 1) !== WATER) return [c * TS + 8, s * TS]; }
  return [x, 6 * TS];
}
function placeDog(quiet) {
  const ox = dog.x, oy = dog.y;
  let done = false;
  for (const off of [-20 * player.facing, 20 * player.facing, -34 * player.facing, 0]) {
    const x = player.x + off, c = Math.floor(x / TS), s = surfaceRow(c);
    if (s > 0 && Math.abs(s * TS - player.y) <= TS && !hits(dog, x, s * TS) && x - cam.x > 8 && x - cam.x < W - 8) { dog.x = x; dog.y = s * TS; done = true; break; }
  }
  if (!done) { dog.x = player.x; dog.y = player.y; }
  dog.vx = dog.vy = 0; dog.follow = false;
  if (!quiet) { puff(ox, oy - 5, 6, "rgba(255,255,255,.85)", { arc: 6.28, speed: 18, g: 0, life: 0.35 }); puff(dog.x, dog.y - 5, 6, "rgba(255,255,255,.85)", { arc: 6.28, speed: 18, g: 0, life: 0.35 }); }
}

// ---------------------------------------------------------------- controls
const input = { keys: new Set(), jumpHeld: false, jumpTap: false, goal: null, hold: false, goalT: 0, sneak: false, last: -12 };   // starts in ambient mode
const auto = { dir: 1, t: 0, pause: 0, nextPause: 9, stuckT: 0, stuckX: 0, tries: 0 };
let hearts = [];
let clock = 0, flash = 0, restFrames = 0, draws = 0;
const AMBIENT_AFTER = 12, REST_AFTER = 300, IDLE_FPS = 30;   // seconds without input: stroll on its own; later, stand still and redraw slowly
function titleShown() { return document.getElementById("titleScreen").classList.contains("on"); }
function typingTarget(a) { return a && (/^(INPUT|TEXTAREA|SELECT)$/.test(a.tagName) || a.isContentEditable); }
function sceneOn() { return typeof sceneActive !== "function" || sceneActive(); }   // the live page can switch this scene off
function controlsAllowed() { return sceneOn() && S.motion && !document.hidden && titleShown() && !typingTarget(document.activeElement); }
const WALK_KEYS = { a: -1, arrowleft: -1, d: 1, arrowright: 1 }, SNEAK_KEYS = { shift: 1, s: 1, arrowdown: 1 };
document.addEventListener("keydown", (e) => {
  if (e.ctrlKey || e.metaKey || e.altKey || !controlsAllowed()) return;
  const k = e.key.toLowerCase(), a = document.activeElement, onScene = !a || a === document.body || a === cv;
  if (k.startsWith("arrow") && !onScene) return;   // with a button focused the arrow keys keep scrolling the page; letters still walk
  if (k in WALK_KEYS) { input.keys.add(k); input.goal = null; }
  else if (k === "w" || k === "arrowup" || (k === " " && onScene)) { if (!e.repeat) input.jumpTap = true; input.jumpHeld = true; input.keys.add(k); }
  else if (k in SNEAK_KEYS) { input.keys.add(k); input.sneak = false; }   // held = sneak (a key also ends a sneak switched on by a swipe)
  else return;
  e.preventDefault(); input.last = clock;
});
document.addEventListener("keyup", (e) => { const k = e.key.toLowerCase(); input.keys.delete(k); if (!["w", "arrowup", " "].some((j) => input.keys.has(j))) input.jumpHeld = false; });
addEventListener("blur", () => { input.keys.clear(); input.sneak = false; input.jumpHeld = false; input.hold = false; });

function autopilot(dt) {
  auto.t += dt;
  if (clock - input.last > REST_AFTER) return { dir: 0 };
  if (auto.pause > 0) { auto.pause -= dt; return { dir: 0 }; }
  let dir = auto.dir, jump = false;
  const gap = gapAhead(player, dir);
  if (auto.t > auto.nextPause && player.onGround && !player.wet && gap === 0 && solidCell(Math.floor((player.x + dir * 10) / TS), Math.floor(player.y / TS)) && !stepAhead(player, dir, 10)) {
    auto.pause = 3; auto.nextPause = auto.t + 14; return { dir: 0 };
  }
  if (gap === 1) jump = true; else if (gap === -1) { auto.dir = dir = -dir; }
  if (Math.abs(player.x - auto.stuckX) < 1.5) auto.stuckT += dt; else { auto.stuckT = 0; auto.stuckX = player.x; auto.tries = 0; }
  if (auto.stuckT > 0.6) { auto.stuckT = 0; if (auto.tries++ < 2) jump = true; else { auto.dir = dir = -dir; auto.tries = 0; } }
  return { dir, jump, speed: PHYS.stroll };
}
function intent(dt) {
  let dir = 0;
  for (const k of input.keys) dir += WALK_KEYS[k] || 0;
  dir = Math.sign(dir);
  const out = { dir, jump: input.jumpTap, held: input.jumpHeld, speed: PHYS.walk, crouch: input.sneak || [...input.keys].some((k) => k in SNEAK_KEYS) };
  input.jumpTap = false;
  if (!S.motion || !titleShown()) { out.dir = 0; out.jump = false; out.crouch = false; return out; }
  if (dir) return out;
  if (input.goal !== null) {   // touch or click: walk to that spot, hopping gaps on the way
    const dx = input.goal - player.x; input.goalT += dt;
    if (Math.abs(dx) < 3 || input.goalT > 8 && !input.hold) { if (!input.hold) input.goal = null; return out; }
    out.dir = Math.sign(dx);
    const gap = gapAhead(player, out.dir);
    if (gap === 1) out.jump = true; else if (gap === -1) { out.dir = 0; if (!input.hold) input.goal = null; }
    return out;
  }
  if (clock - input.last > AMBIENT_AFTER && !out.jump && !out.crouch) return autopilot(dt);
  return out;
}

function updatePlayer(dt) {
  const p = player, it = intent(dt), x0 = p.x;
  p.want = it.dir;
  // Sneaking, as in the game: a lower body, 0.3 of walking speed, no auto-jump, and you cannot step off an edge.
  // Standing up again needs head room.
  if (it.crouch && !p.wet) { p.crouch = true; p.h = PHYS.sneakH; }
  else if (p.crouch) { p.h = PHYS.standH; if (hits(p, p.x, p.y)) p.h = PHYS.sneakH; else p.crouch = false; }
  p.crouchAmt += ((p.crouch ? 1 : 0) - p.crouchAmt) * (1 - Math.exp(-18 * dt));
  const target = it.dir * (it.speed || PHYS.walk) * (p.wet ? 0.55 : 1) * (p.crouch ? PHYS.sneak : 1);
  p.vx += (target - p.vx) * (1 - Math.exp(-(p.onGround || p.wet ? PHYS.kGround : PHYS.kAir) * dt));
  if (!it.dir && Math.abs(p.vx) < 0.5) p.vx = 0;
  if (it.dir) p.facing = it.dir;
  p.coyote = p.onGround ? PHYS.coyote : p.coyote - dt;
  p.jumpBuf = it.jump ? PHYS.buffer : p.jumpBuf - dt;
  if (p.onGround && it.dir && !p.wet && !p.crouch && stepAhead(p, it.dir, Math.abs(p.vx) * 0.1 + 0.5)) p.jumpBuf = PHYS.buffer;   // auto-jump
  if (p.jumpBuf > 0 && p.coyote > 0 && !p.wet) {
    p.vy = -PHYS.jump; p.jumpBuf = 0; p.coyote = 0; p.onGround = false;
    puff(p.x, p.y, 3, "rgba(230,225,210,.7)", { speed: 12, up: 0.3, life: 0.25 });
  }
  if (p.wet) {
    if (it.held || p.jumpBuf > 0) p.vy += (-46 - p.vy) * Math.min(1, dt * 10);                                    // swim up
    if (p.blocked && p.blocked === it.dir && !hits(p, p.x + it.dir * 3, Math.floor(p.y / TS - 0.4) * TS - 0.5)) p.vy = -96;   // climb out at the bank
  }
  if (p.crouch && p.onGround && p.vy >= 0 && p.vx && !hits(p, p.x + p.vx * dt + Math.sign(p.vx) * 0.5, p.y + 10)) p.vx = 0;   // the edge of a drop: stay on it
  moveBody(p, dt);
  if (p.onGround && !p.wet && solidCell(Math.floor(p.x / TS), Math.floor(p.y / TS))) { p.safeX = Math.floor(p.x / TS) * TS + 8; p.safeY = p.y; }
  if (p.y > H + 26) {   // fell out of the world: back to the last safe block
    p.x = p.safeX; p.y = p.safeY; p.vx = p.vy = 0; input.goal = null; flash = 0.5;
    puff(p.x, p.y - 14, 10, "rgba(255,255,255,.9)", { arc: 6.28, speed: 26, g: 0, life: 0.45 });
    placeDog(true);
  }
  // limb swing, as the game does it: amount follows blocks moved per tick, the swing advances by amount
  const perTick = Math.abs(p.x - x0) / Math.max(dt, 1e-6) / TS / 20;
  p.amount += (Math.min(perTick * 4, 1) - p.amount) * (1 - Math.exp(-10.2 * dt));
  p.swing += p.amount * 20 * dt;
  // Turning is a real turn about the upright axis, about 0.2 s, the head leading the body. Walking is
  // side-on; after standing a moment the character eases round to a three-quarter view.
  const resting = p.onGround && !it.dir && Math.abs(p.vx) < 2 && clock - p.movedAt > 0.8;
  const want = p.facing * (resting ? 0.87 : Math.PI / 2), big = Math.abs(want - p.yaw) > 1 || p.turning;
  p.turning = big && Math.abs(want - p.yaw) > 0.001;
  const toward = (a, sp) => a + clamp(want - a, -sp * dt, sp * dt);
  p.headYaw = toward(p.headYaw, big ? 24 : 5); p.yaw = toward(p.yaw, big ? 15.7 : 3.2);
  p.air += ((p.onGround ? 0 : 1) - p.air) * Math.min(1, dt * 12);
}
function updateDog(dt) {
  const d = dog, dx = player.x - d.x, adx = Math.abs(dx), x0 = d.x;
  if (d.follow) { if (adx < 19) d.follow = false; } else if (adx > 29) d.follow = true;
  let dir = d.follow ? Math.sign(dx) : 0;
  const gap = dir ? gapAhead(d, dir) : 0;
  if (gap === -1) dir = 0;
  const target = dir * clamp((adx - 12) * 5, 40, 124) * (d.wet ? 0.6 : 1);
  d.vx += (target - d.vx) * (1 - Math.exp(-(d.onGround || d.wet ? 14 : 4) * dt));
  if (!dir && Math.abs(d.vx) < 0.5) d.vx = 0;
  if (d.onGround && dir && !d.wet && (gap === 1 || stepAhead(d, dir, Math.abs(d.vx) * 0.1 + 0.5))) d.vy = -PHYS.jump;
  if (d.hop && d.onGround) { d.vy = -150; d.hop = false; }
  if (d.wet) {   // paddle at the surface, climb out at the bank
    const top = Math.floor((d.y - 5) / TS) * TS;
    d.vy += ((d.y - top > 8 ? -40 : 6) - d.vy) * Math.min(1, dt * 8);
    if (d.blocked && d.blocked === dir) d.vy = -96;
  }
  moveBody(d, dt);
  const far = Math.hypot(player.x - d.x, player.y - d.y) > 44, off = d.x - cam.x < 4 || d.x - cam.x > W - 4;
  if (far || off || d.y > H + 40 || d.y - player.y > 40) placeDog(false);
  const moved = Math.abs(d.x - x0);
  d.walkAmp += ((moved > 0.02 || d.wet ? 1 : 0) - d.walkAmp) * Math.min(1, dt * 12);
  d.phase += moved * 0.42 + (d.wet ? dt * 9 : 0);
  if (d.walkAmp < 0.02) d.phase = 0;
  d.air += ((d.onGround || d.wet ? 0 : 1) - d.air) * Math.min(1, dt * 14);
  if (Math.abs(d.vx) > 4) d.facing = Math.sign(d.vx); else if (adx > 6) d.facing = Math.sign(dx);
  d.happy = Math.max(0, d.happy - dt / 3); d.wagHz = 2.2 + 3.2 * Math.min(1, d.happy);
  const still = d.onGround && !d.wet && Math.abs(d.vx) < 1, idle = clock - player.movedAt;
  d.mode = !still || idle < 0.5 ? "stand" : WORLD.kind === "camp" && idle > 8 ? "sleep" : "sit";
  // The dog turns the way the player does: about 0.2 s about its upright axis, head first. Walking is
  // side-on; sitting or asleep it rests in a three-quarter view, and a sitting dog looks about a little.
  // A sitting dog that has something to look at (the pointer, or the last tap: see "the dog looks at the
  // pointer" below) turns its head that way, leaning its body a little after it, and tips its head up or down.
  { const rest = d.mode !== "stand", home = d.facing * (rest ? 0.87 : Math.PI / 2), seeing = d.mode === "sit" && !d.turning && lookingNow();
    let aim = 0, tip = 0;
    if (seeing) { const lx = (look.screen ? look.x + cam.x : look.x) - d.x, ly = look.y - (d.y - 15);
      aim = clamp(lx / 36, -1, 1) * 1.45; tip = clamp(-ly / 70, -1, 1) * LOOK.tip; }
    const want = seeing ? home + clamp(aim - home, -LOOK.lean, LOOK.lean) : home, big = Math.abs(want - d.yaw) > 1 || d.turning;
    d.turning = big && Math.abs(want - d.yaw) > 0.001;
    const to = seeing ? clamp(aim, want - LOOK.neck, want + LOOK.neck) : want + (d.mode === "sit" && !d.turning ? d.facing * 0.4 * Math.sin(clock * 0.8) : 0);
    const hs = big ? 24 : seeing ? LOOK.speed : 4;
    d.yaw += clamp(want - d.yaw, -(big ? 15.7 : 3.2) * dt, (big ? 15.7 : 3.2) * dt);
    d.headYaw += clamp(to - d.headYaw, -hs * dt, hs * dt);
    d.headPitch += (tip - d.headPitch) * (1 - Math.exp(-dt * 16));
    if (Math.abs(d.headPitch) < 0.002 && !tip) d.headPitch = 0; }
  dogPoseStep(d, d.mode, dt);
}

// ---------------------------------------------------------------- camera
// The player keeps a fixed place on screen (ahead of them is the bigger part of the view), so the
// world scrolls exactly with them and they can never leave the view. Turning around moves that
// place to the other side, smoothly, once they have really set off the other way.
const cam = { x: 0, lead: 80, v: 0, side: 1, walked: 0 };
function camAnchor(side) { const a = W > 200 ? 0.24 : 0.36; return side > 0 ? W * a : W * (1 - a); }
function updateCamera(dt, moved) {
  if (player.facing !== cam.side) { cam.walked += Math.abs(moved); if (cam.walked > 22) { cam.side = player.facing; cam.walked = 0; } } else cam.walked = 0;
  const target = camAnchor(cam.side), om = 2 / 0.5, x = om * dt, e = 1 / (1 + x + 0.48 * x * x + 0.235 * x * x * x);   // critically damped
  const ch = cam.lead - target, tmp = (cam.v + om * ch) * dt;
  cam.v = (cam.v - om * tmp) * e; cam.lead = target + (ch + tmp) * e;
  cam.x = player.x - cam.lead;
}
function snapCamera() { cam.side = player.facing; cam.lead = camAnchor(cam.side); cam.v = 0; cam.walked = 0; cam.x = player.x - cam.lead; }

// ---------------------------------------------------------------- loop
const reduceMQ = matchMedia("(prefers-reduced-motion: reduce)");
const MANUAL_CLOCK = /[?&]clock=manual\b/.test(location.search);   // tests step the scene themselves
const stats = { frames: 0, slow: 0, worst: 0, sum: 0, hist: [] };
let raf = 0, lastNow = 0;
function ticks() { return S.tod === "cycle" ? 2000 + clock * (DAY_TICKS / DAY_SECONDS) : { day: 6000, sunset: 12600, night: 18000 }[S.tod]; }
function sceneKind() { return S.loc; }

function update(dt) {
  clock += dt;
  const x0 = player.x;
  updatePlayer(dt);
  if (Math.abs(player.x - x0) > 0.001 || !player.onGround) player.movedAt = clock;
  updateCamera(dt, player.x - x0);
  updateDog(dt);
  stepParticles(dt); hearts = stepHearts(hearts, dt);
  flash = Math.max(0, flash - dt * 2.2);
  // positions are never wrapped: a double stays exact to far below a pixel for months of walking
}
function paint(dt) {
  const kind = sceneKind(), sk = skyState(kind, ticks()), snap = (v) => Math.round(v * K) / K;
  sc.setTransform(K, 0, 0, K, 0, -VT * K); sc.imageSmoothingEnabled = false;
  drawSky(sk, clock, S.weather);
  const cx = snap(cam.x), off = snap(mod(cam.x * 0.4, PWPX));
  sc.drawImage(farLayer, -off, 0); sc.drawImage(farLayer, PWPX - off, 0);
  drawClouds(sk, clock, cam.x, S.weather);
  const o = mod(cx, PWPX); sc.drawImage(layer, -o, 0); sc.drawImage(layer, PWPX - o, 0);
  const c0 = Math.floor(cx / TS) - 1, c1 = c0 + Math.ceil(W / TS) + 2;
  if (WORLD.kind === "camp") for (let c = c0; c <= c1; c++) if (fires.includes(mod(c, PW))) drawFire(c * TS - cx, surfaceRow(c) * TS);
  // actors
  const dxs = snap(dog.x - cx), dys = snap(dog.y), pxs = snap(player.x - cx), pys = snap(player.y);
  const gd = groundBelow(dog), gp = groundBelow(player);
  drawShadow(sc, dxs, gd, dogSize().shadow, gd === null ? 0 : gd - dog.y); drawShadow(sc, pxs, gp, 8, gp === null ? 0 : gp - player.y);
  drawDog(sc, dxs, dys, dog, clock);
  if (dog.mode === "sleep" && dog.pose.eye < 0.5) { const zt = (clock % 3) / 3; sc.globalAlpha = 1 - zt; sc.fillStyle = "#e6ecff"; const zx = dxs + 8 * dog.facing + zt * 4, zy = dys - 10 - zt * 10; sc.fillRect(zx, zy, 3, 1); sc.fillRect(zx + 1, zy + 1, 1, 1); sc.fillRect(zx, zy + 2, 3, 1); sc.globalAlpha = 1; }
  drawFigure(sc, partsFor(meName()), pxs, pys, player, clock);
  // water over the actors, so wading legs sit under the surface
  const wf = TEX.water[Math.floor(clock * 4) % TEX.water.length];
  for (let c = c0; c <= c1; c++) for (let r = 0; r < ROWS; r++) if (cell(c, r) === WATER) sc.drawImage(wf, c * TS - cx, r * TS);
  drawParticles(sc, cx); drawHearts(sc, hearts, cx);
  drawWeather(clock, dt, S.weather, S.motion);
  tint(sk, S.weather);
  if (WORLD.kind === "camp" || sk.d < 0.3) fireflies(sk);
  drawNameTag(pxs, pys);
  if (flash > 0) { sc.globalAlpha = Math.min(1, flash); sc.fillStyle = "#fff"; sc.fillRect(0, VT, W, H - VT); sc.globalAlpha = 1; }
}
function drawNameTag(px, py) {
  const name = meName(); if (!name) return;
  const size = 8 * Math.ceil(K / 4), x = Math.round(px * K), y = Math.round((py - 36 + 4.2 * player.crouchAmt - VT) * K);
  sc.setTransform(1, 0, 0, 1, 0, 0); sc.font = size + 'px "Press Start 2P", monospace'; sc.textAlign = "center"; sc.textBaseline = "bottom";
  const w = Math.ceil(sc.measureText(name).width) + size / 2;
  sc.fillStyle = "rgba(0,0,0,.3)"; sc.fillRect(Math.round(x - w / 2), y - size - size / 4, w, size + size / 4);
  sc.fillStyle = "#fff"; sc.fillText(name, x + size / 16, y);
  sc.setTransform(K, 0, 0, K, 0, -VT * K);
}
function drawFire(x, y) {
  sc.fillStyle = "#5a3a1e"; sc.fillRect(x + 2, y - 3, 12, 3); sc.fillStyle = "#6b4626"; sc.fillRect(x + 4, y - 5, 8, 2);
  const fr = rng(Math.floor(clock * 10) + Math.round(x + cam.x));
  for (let i = -3; i <= 3; i++) { const h = Math.max(1, Math.round((4 - Math.abs(i)) * 2.2 + fr() * 3)); for (let k = 0; k < h; k++) { sc.fillStyle = k < h * 0.35 ? "#ffde59" : k < h * 0.7 ? "#ff9a2e" : "#e0442c"; sc.fillRect(x + 8 + i, y - 5 - k, 1, 1); } }
  sc.globalCompositeOperation = "lighter"; sc.globalAlpha = 0.07; sc.fillStyle = "#ff9a3c";
  for (let r = 22; r > 0; r -= 5) sc.fillRect(x + 8 - r * 1.4, y - 8 - r * 0.8, r * 2.8, r * 1.6);
  sc.globalAlpha = 1; sc.globalCompositeOperation = "source-over";
}
const flies = (() => { const r = rng(99), a = []; for (let i = 0; i < 14; i++) a.push([r(), r(), r() * 6.28, 0.5 + r()]); return a; })();
function fireflies(sk) {
  if (S.weather !== "clear") return;
  const a = WORLD.kind === "camp" ? 1 : (0.3 - sk.d) / 0.3;
  flies.forEach(([fx0, fy, ph, sp]) => { const x = mod(fx0 * W + Math.sin(clock * 0.4 * sp + ph) * 14, W), y = lerp(H * 0.45, H * 0.75, fy) + Math.sin(clock * 0.7 * sp + ph * 2) * 5;
    sc.globalAlpha = a * (0.4 + 0.6 * Math.max(0, Math.sin(clock * 2.2 * sp + ph))); sc.fillStyle = "#e9ff8a"; sc.fillRect(Math.round(x), Math.round(y), 1, 1); });
  sc.globalAlpha = 1;
}

function animating() { return sceneOn() && S.motion && !document.hidden && !document.body.classList.contains("loading"); }
function advance(dt) {
  const n = Math.max(1, Math.ceil(dt * 120 - 1e-6));   // equal substeps of at most 1/120 s
  for (let i = 0; i < n; i++) update(dt / n);
  paint(dt);
}
function frame(now) {
  raf = requestAnimationFrame(frame);
  const resting = clock - input.last > REST_AFTER;
  if (resting && ++restFrames % 6) return;                      // nothing scrolls while resting: about 10 redraws a second
  const idle = clock - input.last > AMBIENT_AFTER;              // strolling on its own: 30 frames a second is plenty, and kinder to batteries
  if (idle && !resting && lastNow && now - lastNow < 1000 / IDLE_FPS - 3) return;
  const raw = lastNow ? (now - lastNow) / 1000 : 1 / 60; lastNow = now;
  if (!idle && raw < 0.25) { stats.frames++; stats.sum += raw; if (raw > 0.034) stats.slow++; if (raw > stats.worst) stats.worst = raw; }
  draws++; advance(raw > 0.25 ? 1 / 60 : Math.min(raw, 0.05));
}
function restartLoop() {
  cancelAnimationFrame(raf); raf = 0; lastNow = 0;
  if (!sceneOn()) return;
  if (animating() && !MANUAL_CLOCK) raf = requestAnimationFrame(frame);
  else { player.vx = 0; paint(0); }   // reduced motion or loading: one still frame
}
function wake() { input.last = clock; }

// ---------------------------------------------------------------- scene management
function applyScene(keepPlace) {
  buildWorld(sceneKind(), S.weather === "snow");
  const [x, y] = surfaceNear(player.x); player.x = x; player.y = y; player.vx = player.vy = 0; player.safeX = x; player.safeY = y; player.onGround = true;
  input.goal = null; placeDog(true); dog.pose = null; dogPoseStep(dog, "stand", 0);
  if (keepPlace) { cam.x = player.x - cam.lead; flash = 0.6; } else snapCamera();
  if (keepPlace && animating()) return;
  restartLoop();
}
function resizeCanvas() {
  // Live page, phones: the canvas starts at --scene-top, below the title's sign and buttons (scene.js
  // has sceneTopPx and the sky-colour strip above it; the prototype has neither).
  const top = typeof sceneCutPx === "function" ? sceneCutPx() : 0;   // what the title's controls and the chat bar take
  const cssW = Math.max(1, innerWidth), cssH = Math.max(1, innerHeight - top);
  const dpr = Math.min(devicePixelRatio || 1, Math.sqrt(4.2e6 / (cssW * cssH)));   // cap the backing store at about 4 megapixels
  const pw = Math.round(cssW * dpr), ph = Math.round(cssH * dpr);
  K = Math.max(1, Math.floor(ph / H + 0.3));
  cv.width = pw; cv.height = ph;
  W = pw / K; VT = H - ph / K;
  resetWeather(); snapCamera();
  if (layer) paint(0);
}
document.addEventListener("visibilitychange", () => { input.keys.clear(); input.jumpHeld = false; restartLoop(); });
addEventListener("resize", resizeCanvas);
addEventListener("scenebox", resizeCanvas);   // live page: --scene-top changed (app.js)

// ---------------------------------------------------------------- pointer: touch, pen and mouse
// Press and hold, or drag: walk towards the finger. A quick tap: walk to that spot. Tap yourself,
// flick up, or tap with a second finger: jump. Tap the dog: a surprise.
function toWorld(ev) { const r = cv.getBoundingClientRect(); return [(ev.clientX - r.left) * W / r.width + cam.x, VT + (ev.clientY - r.top) * (H - VT) / r.height]; }
function onDog(x, y) { return Math.abs(x - dog.x) < 13 && y > dog.y - 19 && y < dog.y + 4; }
function onPlayer(x, y) { return Math.abs(x - player.x) < 9 && y > player.y - 36 && y < player.y + 4; }
const press = { id: null, t: 0, x: 0, y: 0, moved: false, flicked: false };
cv.addEventListener("pointermove", (ev) => {
  if (press.id === ev.pointerId && input.hold) {
    const [x] = toWorld(ev); input.goal = x; input.goalT = 0; input.last = clock;
    if (Math.hypot(ev.clientX - press.x, ev.clientY - press.y) > 12) press.moved = true;
    if (!press.flicked && press.y - ev.clientY > 34 && performance.now() - press.t < 400) { press.flicked = true; input.jumpTap = true; }
    if (!press.flicked && ev.clientY - press.y > 34 && performance.now() - press.t < 400) { press.flicked = true; input.sneak = !input.sneak; input.goal = null; input.hold = false; }   // swipe down: sneak on or off
  } else if (ev.pointerType === "mouse") { const [x, y] = toWorld(ev); cv.style.cursor = onDog(x, y) || onPlayer(x, y) ? "pointer" : "default"; }
});
cv.addEventListener("pointerdown", (ev) => {
  const [x, y] = toWorld(ev);
  cv.focus({ preventScroll: true });
  const self = S.motion && onPlayer(x, y);
  if (onDog(x, y) && !(self && Math.abs(x - player.x) < Math.abs(x - dog.x))) { egg(); return; }   // where they overlap, the nearer one wins
  if (!S.motion) return;
  input.last = clock;
  if (press.id !== null && press.id !== ev.pointerId) { input.jumpTap = true; return; }   // second finger
  if (onPlayer(x, y)) { input.jumpTap = true; return; }
  press.id = ev.pointerId; press.t = performance.now(); press.x = ev.clientX; press.y = ev.clientY; press.moved = press.flicked = false;
  input.goal = x; input.goalT = 0; input.hold = true;
  try { cv.setPointerCapture(ev.pointerId); } catch (e) { /* older browsers */ }
});
function release(ev) {
  if (press.id !== ev.pointerId) return;
  const tap = !press.moved && performance.now() - press.t < 260;
  press.id = null; input.hold = false; input.goalT = 0;
  if (!tap) input.goal = null;   // a hold or drag stops when you let go; a tap keeps walking to the spot
}
addEventListener("pointerup", release); addEventListener("pointercancel", release);

// ---------------------------------------------------------------- the dog looks at the pointer
// While it sits, the dog turns its head towards the mouse pointer and tips it a little up or down.
// It lets go LOOK.hold seconds after the pointer last moved, and at once when the pointer leaves the
// page. Touch has no pointer to follow, so there it glances at the last tap for a moment. With
// reduced motion (the device's setting, or Motion off here) nothing is tracked. All this only sets
// numbers for the next canvas frame: nothing in the document changes.
const LOOK = { hold: 3, tap: 3, speed: 11, neck: 1.25, lean: 0.5, tip: 0.32 };
const look = { x: 0, y: 0, screen: true, until: -1 };   // x: screen (mouse: it stays put when the view moves) or world (a tap is a place)
function lookingNow() { return clock < look.until && S.motion && !reduceMQ.matches; }
function lookAt(ev, mouse) {
  if (!sceneOn() || !S.motion || reduceMQ.matches) { look.until = -1; return; }
  const [x, y] = toWorld(ev);
  look.x = mouse ? x - cam.x : x; look.y = y; look.screen = mouse; look.until = clock + (mouse ? LOOK.hold : LOOK.tap);
}
addEventListener("pointermove", (ev) => { if (ev.pointerType === "mouse") lookAt(ev, true); });
addEventListener("pointerdown", (ev) => { if (ev.pointerType !== "mouse") lookAt(ev, false); });
function lookAway() { look.until = -1; }
// (a finger lifting also "leaves": that must not cancel the glance at a tap)
document.documentElement.addEventListener("pointerleave", (ev) => { if (ev.pointerType === "mouse") lookAway(); }); addEventListener("blur", lookAway);
function egg() {   // a tap on the dog: hearts, a hop and a wag. The scene, time and light stay as they are.
  dog.hop = true; dog.happy = 1; wake();
  hearts = hearts.concat(heartBurst(dog.x, dog.y + dogSize().head, Math.random));   // hearts.js is shared with the live page: same sprite, same timing
  if (!animating()) {   // motion off: no loop runs, so show the burst as one still picture and clear it afterwards
    const mine = hearts; mine.forEach((h) => (h.t = 0.2));
    setTimeout(() => { if (hearts === mine && !animating()) { hearts = []; paint(0); } }, 1200);
  }
  const toast = document.getElementById("egg");
  toast.textContent = "Good dog!";
  toast.hidden = false; clearTimeout(egg.timer); egg.timer = setTimeout(() => (toast.hidden = true), 2200);
  if (!animating()) paint(0);
}

// ---------------------------------------------------------------- test probe (read-only snapshot)
function probe() {
  return { clock, W, VT, K, kind: WORLD.kind,
    px: player.x, py: player.y, pvx: player.vx, pvy: player.vy, ground: player.onGround, wet: player.wet, facing: player.facing, crouch: player.crouch, crouchAmt: player.crouchAmt, yaw: player.yaw, headYaw: player.headYaw, sx: player.x - cam.x,
    dx: dog.x, dy: dog.y, dsx: dog.x - cam.x, dmode: dog.mode, ddist: Math.hypot(player.x - dog.x, player.y - dog.y), dyaw: dog.yaw, dheadYaw: dog.headYaw, dheadPitch: dog.headPitch,
    lead: cam.lead, goal: input.goal, auto: clock - input.last > AMBIENT_AFTER, stats: { ...stats }, particles: particles.length, hearts: hearts.length };
}
