// Functional checks in headless Chrome: every location and weather, motion off, skins, focus rules,
// game-like numbers (jump height, walking speed), water, falling, the dog's reaction to a tap, the 3D turn, touch, resize.
//   node tests/check.mjs <screenshot-dir>      (needs dev_server.py running)   exit code 1 on failure
import { launch, sleep } from "./cdp.mjs";
import { mkdirSync } from "node:fs";
import { join } from "node:path";
const out = process.argv[2] || "."; mkdirSync(out, { recursive: true });
const URL = "http://127.0.0.1:8765/?closed=1&";
const results = []; let failed = 0;
const ok = (name, pass, detail = "") => { results.push({ name, pass: !!pass, detail }); if (!pass) failed++; console.log((pass ? "PASS " : "FAIL ") + name + (detail ? "  [" + detail + "]" : "")); };
const realErrors = (p) => p.errors.filter((e) => !/api\/skin|404 \(Not Found\)/.test(e));
const step = (p, n) => p.eval(`for (let i = 0; i < ${n}; i++) advance(1/60); 0`);
async function open(query, opts) { const p = await launch(opts); await p.goto(URL + query); return p; }
const put = (p, col) => p.eval(`(() => { const s = surfaceRow(${col}); player.x = ${col} * 16 + 8; player.y = s * 16; player.vx = player.vy = 0; placeDog(true); snapCamera(); wake(); return s; })()`);

// 1. every location x weather renders without errors
for (const loc of ["meadow", "island", "camp", "field"]) for (const weather of ["clear", "rain", "snow"]) {
  const p = await open(`clock=manual&loc=${loc}&weather=${weather}`);
  await step(p, 240); const s = await p.eval("probe()");
  await p.shot(join(out, `scene-${loc}-${weather}.png`));
  ok(`renders ${loc}/${weather}`, !realErrors(p).length && s.kind === loc && s.sx > 0 && s.sx < s.W, realErrors(p).join("|"));
  await p.close();
}

// 2. motion off: one still frame, no loop, keys do nothing, the dog still answers a tap
{ const p = await open("loc=meadow", { reducedMotion: true });
  const a = await p.eval("({motion: S.motion, raf, clock, x: player.x})");
  await p.keyDown("d"); await sleep(600); await p.keyUp("d");
  const b = await p.eval("({clock, x: player.x})");
  const d = await p.eval("({x: (dog.x - cam.x) / W * innerWidth, y: (dog.y - 6 - VT) / (H - VT) * innerHeight})");
  await p.click(d.x, d.y); await sleep(150);
  const c = await p.eval("({toast: !document.getElementById('egg').hidden, kind: WORLD.kind})");
  await p.shot(join(out, "motion-off.png"));
  ok("motion off: no loop, no movement", a.motion === false && a.raf === 0 && b.clock === a.clock && b.x === a.x, JSON.stringify([a, b]));
  ok("motion off: the dog still answers a tap, scene unchanged", c.toast && c.kind === "meadow" && !realErrors(p).length, JSON.stringify(c));
  await p.close(); }

// 3. skins: own skin when the server can show it, the explorer otherwise, and misses all look alike
{ const p = await open("clock=manual&me=pixel_pal");
  await p.waitFor("skinCache.get('pixel_pal') && skinCache.get('pixel_pal').parts");
  const px = (expr) => p.eval(`Array.from(${expr}.front.getContext('2d').getImageData(0, 0, 8, 8).data).join()`);
  ok("skin: allowlisted name gets its own skin", (await px("partsFor('pixel_pal')")) !== (await px("explorerParts")));
  ok("skin: a friend's page asks only about their own name", (await p.eval("[...skinCache.keys()].join()")) === "pixel_pal");
  ok("skin: the name is sent in the request body, not in the address", (await p.eval("performance.getEntriesByType('resource').filter((e) => /api\\/skin/.test(e.name)).map((e) => new URL(e.name).search).join('|')")) === "" && (await p.eval("fetch('/api/skin?name=pixel_pal').then((r) => r.status)")) === 404);
  for (const n of ["MossyMiner", "Stranger_99", "RetroRita", "Lefty_Lou"]) await p.eval(`partsFor('${n}'); 0`);
  await sleep(1500);
  ok("skin: no custom skin -> explorer", (await p.eval("skinCache.get('mossyminer').parts === null && skinCache.get('stranger_99').parts === null")));
  ok("skin: old 64x32 format loads", await p.eval("!!skinCache.get('retrorita').parts"));
  const side = (set) => p.eval(`(() => { const d = partsFor('lefty_lou').skin.getContext('2d').getImageData(41, '${set}' === 'R' ? 25 : 57, 1, 1).data;   // outer face of the right / left arm
    return d[0] > d[2] ? 'red' : 'blue'; })()`);
  ok("skin: right and left sides come from their own parts of the skin", (await side("R")) === "red" && (await side("L")) === "blue", (await side("R")) + "/" + (await side("L")));
  const miss = await p.eval(`(async () => { const out = []; for (const n of ['MossyMiner', 'Stranger_99', 'NotARealAccount_1', 'x', 'bad name!']) { const r = await fetch('/api/skin', { method: 'POST', body: JSON.stringify({ name: n }) }); out.push([r.status, r.headers.get('content-type'), r.headers.get('cache-control'), await r.text()].join('~')); } return out; })()`);
  ok("skin: every kind of miss is the same response", new Set(miss).size === 1 && miss[0].startsWith("404~"), miss[0]);
  await p.eval("S.me = 'Lefty_Lou'; 0"); await p.keyDown("d"); await step(p, 40); await p.shot(join(out, "skin-lefty-right.png")); await p.keyUp("d"); await p.keyDown("a"); await step(p, 60); await p.shot(join(out, "skin-lefty-left.png")); await p.keyUp("a");
  await p.close(); }

// 4. focus rules: typing never moves the character; Space on a button presses the button
{ const p = await open("loc=camp");
  await sleep(300); await p.eval("document.getElementById('sceneBtn').click(); document.getElementById('meName').focus(); 0");
  const x0 = await p.eval("player.x");
  for (const k of ["d", "a", "d", "w"]) await p.tapKey(k, 50);
  await sleep(300);
  const t = await p.eval("({v: document.getElementById('meName').value, x: player.x, want: player.want})");
  ok("typing a username does not move the character", t.v === "dadw" && t.want === 0, JSON.stringify(t));
  await p.tapKey("Escape"); await sleep(100);
  ok("Escape closes the menu screen", await p.eval("titleShown()"));
  await p.eval("document.getElementById('helpBtn').focus(); 0"); const y0 = await p.eval("player.y");
  await p.keyDown("d"); await sleep(500); const moved = (await p.eval("player.x")) - x0; await p.keyUp("d");
  ok("walk keys work while a button has focus", moved > 10, "moved " + moved.toFixed(1));
  await sleep(400); const vy0 = await p.eval("player.vy"); await p.tapKey(" "); await sleep(150);
  const sp = await p.eval("({help: document.getElementById('helpScreen').classList.contains('on'), vy: player.vy, held: input.jumpHeld, focus: document.activeElement.id})");
  ok("Space on a focused button presses it, no jump", sp.help && sp.vy >= 0 && !sp.held, JSON.stringify({ vy0, ...sp }));
  ok("no console errors (focus)", !realErrors(p).length, realErrors(p).join("|"));
  await p.close(); }

// 5. game-like numbers: jump tops out near 1.25 blocks and lasts about 0.6 s; walking is about 4.3 blocks/s
{ const p = await open("clock=manual&loc=field"); await put(p, 18); await step(p, 30);
  const y0 = await p.eval("player.y"); await p.keyDown(" "); let top = 0, air = 0;
  for (let i = 0; i < 80; i++) { await step(p, 1); const s = await p.eval("({y: player.y, g: player.onGround})"); top = Math.max(top, y0 - s.y); if (!s.g) air++; }
  await p.keyUp(" ");
  ok("jump height about 1.25 blocks", top / 16 > 1.18 && top / 16 < 1.32, (top / 16).toFixed(3) + " blocks");
  ok("jump lasts about 0.6 s", air / 60 > 0.5 && air / 60 < 0.7, (air / 60).toFixed(2) + " s");
  await put(p, 13); await p.keyDown("d"); await step(p, 30); const a = await p.eval("player.x"); await step(p, 60); const b = await p.eval("player.x"); await p.keyUp("d");
  ok("walking speed about 4.3 blocks/s", (b - a) / 16 > 4.1 && (b - a) / 16 < 4.5, ((b - a) / 16).toFixed(2));
  const sw = await p.eval("({amount: player.amount, leg: Math.abs(1.4 * player.amount)})");
  ok("walk swing follows the game's formula", sw.amount > 0.8 && sw.amount < 0.9, JSON.stringify(sw));
  await p.close(); }

// 6. water: wade through the pond and climb out; the dog swims across
{ const p = await open("clock=manual&loc=meadow"); await put(p, 27); await p.keyDown("d"); let wet = 0, dogWet = 0, maxStill = 0, still = 0, lx = 0;
  for (let i = 0; i < 420; i++) { await step(p, 1); const s = await p.eval("({x: player.x, w: player.wet, dw: dog.wet})"); if (s.w) wet++; if (s.dw) dogWet++; still = Math.abs(s.x - lx) < 0.02 ? still + 1 : 0; maxStill = Math.max(maxStill, still); lx = s.x; if (i === 150) await p.shot(join(out, "water.png")); }
  await p.keyUp("d"); const s = await p.eval("probe()");
  ok("water: wades the pond and climbs out", s.px > 36 * 16 && wet > 30 && maxStill < 40 && !s.wet, `x=${(s.px / 16).toFixed(1)} wet=${wet} still=${maxStill}`);
  ok("water: dog paddles across and stays close", dogWet > 20 && s.ddist < 48, `dogWet=${dogWet} dist=${s.ddist.toFixed(0)}`);
  await p.close(); }

// 7. falling off an island: back on the last safe block, never out of sight
{ const p = await open("clock=manual&loc=island"); await put(p, 2);
  await p.keyDown("d"); let fell = false, gone = 0, respawn = false, px = 0;
  for (let i = 0; i < 600 && !respawn; i++) { await step(p, 1); const s = await p.eval("({x: player.x, y: player.y, top: player.y - 32, g: player.onGround})"); if (s.y > 160) fell = true; if (s.top > 160) gone++; if (fell && s.g) respawn = true; px = s.x; }
  await p.keyUp("d");
  ok("falling: returns to solid ground", fell && respawn, `fell=${fell} respawn=${respawn}`);
  ok("falling: never fully out of view", gone === 0, gone + " frames");
  await p.close(); }

// 8. the dog: sits when you stop; a tap gives hearts, a hop and a wag, and leaves scene, time and light alone
{ const p = await open("clock=manual&loc=meadow"); await put(p, 12); await p.keyDown("d"); await step(p, 60); await p.keyUp("d"); await step(p, 120);
  ok("dog sits after you stop", (await p.eval("dog.mode")) === "sit");
  const sky = "JSON.stringify([WORLD.kind, S.loc, S.tod, S.weather, skyState(sceneKind(), 6000)])";
  const before = await p.eval(sky), t0 = await p.eval("ticks() - clock * (DAY_TICKS / DAY_SECONDS)");
  const d = await p.eval("({x: (dog.x - cam.x) / W * innerWidth, y: (dog.y - 6 - VT) / (H - VT) * innerHeight})");
  await p.click(d.x, d.y); await step(p, 20); await p.shot(join(out, "egg.png"));
  const a = await p.eval("({hearts: hearts.length, sprite: HEART_SPRITE.length + 'x' + HEART_SPRITE[0].length, life: HEART_BURST.life, toast: document.getElementById('egg').textContent, happy: dog.happy > 0.5, wag: dog.wagHz > 4, hopped: !dog.onGround || dog.vy !== 0})");
  let same = (await p.eval(sky)) === before;
  for (let i = 0; i < 10; i++) { await step(p, 60); same = same && (await p.eval(sky)) === before; }
  const t1 = await p.eval("ticks() - clock * (DAY_TICKS / DAY_SECONDS)");
  ok("dog tap: hearts, hop and wag", a.hearts === 5 && a.sprite === "6x7" && a.life === 1 && a.toast === "Good dog!" && a.happy && a.wag && a.hopped, JSON.stringify(a));
  ok("dog tap: the hearts are gone after about a second", (await p.eval("hearts.length")) === 0);
  ok("dog tap: scene, time and light unchanged", same && Math.abs(t1 - t0) < 1e-6, before);
  ok("no console errors (dog)", !realErrors(p).length, realErrors(p).join("|"));
  await p.close(); }

// 9. touch at phone size: tap walks to the spot and stops; hold walks until release; tap yourself jumps
{ const p = await open("loc=camp", { width: 390, height: 844, dpr: 2, mobile: true, touch: true }); await sleep(400);
  const x0 = await p.eval("player.x");
  await p.touch("touchStart", [[330, 700]]); await sleep(50); await p.touch("touchEnd", []);
  const goal = await p.eval("input.goal"); await sleep(2500);
  const a = await p.eval("({x: player.x, goal: input.goal, want: player.want})");
  ok("touch: tap walks to that spot and stops", goal !== null && Math.abs(a.x - goal) < 5 && a.goal === null && a.want === 0, JSON.stringify({ x0, goal, ...a }));
  await p.touch("touchStart", [[30, 700]]); let mid = 0; for (let i = 0; i < 6; i++) { await sleep(150); mid = Math.min(mid, await p.eval("player.want")); } await p.touch("touchEnd", []); await sleep(300);
  const b = await p.eval("({x: player.x, want: player.want, facing: player.facing})");
  ok("touch: hold walks, release stops", mid === -1 && b.want === 0 && b.x < a.x - 20, JSON.stringify(b));
  const s = await p.eval("({x: (player.x - cam.x) / W * innerWidth, y: (player.y - 16 - VT) / (H - VT) * innerHeight})");
  await p.touch("touchStart", [[s.x, s.y]]); await sleep(40); await p.touch("touchEnd", []); await sleep(150);
  ok("touch: tap yourself to jump", await p.eval("!player.onGround"));
  await p.shot(join(out, "phone.png"));
  const hint = await p.eval("getComputedStyle(document.querySelector('.t-hint')).display");
  ok("touch: hint text is the touch one", hint !== "none", hint);
  ok("no console errors (touch)", !realErrors(p).length, realErrors(p).join("|"));
  await p.close(); }

// 10. camera: turning around never loses the player; resizing keeps them in view; resting stops the stroll
{ const p = await open("clock=manual&loc=camp"); await put(p, 10); let lo = 1, hi = 0;
  for (const k of ["d", "a", "d", "a", "a", "d"]) { await p.keyDown(k); for (let i = 0; i < 12; i++) { await step(p, 5); const s = await p.eval("probe()"); lo = Math.min(lo, s.sx / s.W); hi = Math.max(hi, s.sx / s.W); } await p.keyUp(k); }
  ok("camera: player stays in the safe band while turning", lo > 0.2 && hi < 0.8, lo.toFixed(2) + ".." + hi.toFixed(2));
  await p.send("Emulation.setDeviceMetricsOverride", { width: 500, height: 900, deviceScaleFactor: 2, mobile: false }); await sleep(300); await step(p, 10);
  const s = await p.eval("probe()");
  ok("resize: player still in view", s.sx > 0.2 * s.W && s.sx < 0.8 * s.W && !realErrors(p).length, (s.sx / s.W).toFixed(2));
  await p.eval("input.last = clock - 400; 0"); await step(p, 120);
  ok("rest: after 5 idle minutes the stroll stops", (await p.eval("player.want")) === 0 && Math.abs(await p.eval("player.vx")) < 1);
  await p.close(); }

// 12. the turn is a real turn of a box model: about 0.2 s, head first, the front face sweeps past, nothing comes apart
{ const p = await open("clock=manual&loc=field&me=pixel_pal"); await put(p, 30); await p.keyDown("d"); await step(p, 60);
  const side = await p.eval("[player.yaw, player.headYaw]");
  await p.keyUp("d"); await p.keyDown("a"); const seq = [];
  for (let i = 0; i < 30; i++) { await step(p, 1); seq.push(await p.eval("[player.yaw, player.headYaw, player.x - cam.x]")); if (i === 6) await p.shot(join(out, "turn-mid.png")); }
  await p.keyUp("a");
  const frames = seq.findIndex(([y]) => y <= -Math.PI / 2 + 1e-3) + 1, mono = seq.every(([y], i) => !i || y <= seq[i - 1][0] + 1e-9);
  const lead = seq.slice(0, frames - 1).every(([y, h]) => h <= y + 1e-9) && seq.slice(1, 5).every(([y, h]) => h < y - 0.05);
  ok("turn: side-on while walking", Math.abs(side[0] - Math.PI / 2) < 1e-6 && Math.abs(side[1] - Math.PI / 2) < 1e-6, side.join());
  ok("turn: takes 150-250 ms, smoothly, through facing the camera", frames >= 9 && frames <= 15 && mono && seq.some(([y]) => Math.abs(y) < 0.3), frames + " frames");
  ok("turn: the head leads the body", lead);
  ok("turn: stays on screen", seq.every(([, , x]) => x > 8 && x < 1e4));
  await step(p, 120); const rest = await p.eval("[player.yaw, player.headYaw, player.facing]");
  ok("standing: eases to a three-quarter view", Math.abs(rest[0] + 0.87) < 0.01 && rest[2] === -1, rest.join());
  // a made-up skin with one flat colour per face direction (front green, back red, sides blue, top and bottom grey), drawn alone
  const r = await p.eval(`(() => {
    const sk = document.createElement("canvas"); sk.width = sk.height = 64; const g = sk.getContext("2d");
    const net = (x, y, w, h, d) => { g.fillStyle = "#808080"; g.fillRect(x + d, y, 2 * w, d); g.fillStyle = "#0000ff"; g.fillRect(x, y + d, d, h); g.fillRect(x + d + w, y + d, d, h); g.fillStyle = "#00ff00"; g.fillRect(x + d, y + d, w, h); g.fillStyle = "#ff0000"; g.fillRect(x + 2 * d + w, y + d, w, h); };
    net(0, 0, 8, 8, 8); net(16, 16, 8, 12, 4); net(40, 16, 4, 12, 4); net(0, 16, 4, 12, 4); net(32, 48, 4, 12, 4); net(16, 48, 4, 12, 4);
    const parts = skinParts(sk), Z = 6, c = document.createElement("canvas"); c.width = 64 * Z; c.height = 56 * Z; const x = c.getContext("2d", { willReadFrequently: true }); x.imageSmoothingEnabled = false;
    const draw = (yaw, headYaw, swing, amount) => { x.setTransform(1, 0, 0, 1, 0, 0); x.clearRect(0, 0, c.width, c.height); x.setTransform(Z, 0, 0, Z, 32 * Z, 48 * Z); drawFigure(x, parts, 0, 0, { yaw, headYaw, swing, amount }, 0); return x.getImageData(0, 0, c.width, c.height).data; };
    const count = (d) => { let gr = 0, re = 0, bl = 0, soft = 0, n = 0; for (let i = 0; i < d.length; i += 4) { if (d[i + 3] < 8) continue; n++; if (d[i + 3] < 250) soft++; if (d[i + 1] > 150 && d[i] < 90) gr++; else if (d[i] > 150 && d[i + 1] < 90) re++; else if (d[i + 2] > 80 && d[i] < 90 && d[i + 1] < 90) bl++; } return { gr, re, bl, soft, n }; };
    const shapes = (d) => { const w = c.width, h = c.height, seen = new Uint8Array(w * h); let k = 0; for (let s = 0; s < w * h; s++) { if (seen[s] || d[s * 4 + 3] < 128) continue; k++; const st = [s]; seen[s] = 1; while (st.length) { const q = st.pop(), qx = q % w; for (const o of [q - w, q + w, qx ? q - 1 : -1, qx < w - 1 ? q + 1 : -1, q - w - 1, q - w + 1, q + w - 1, q + w + 1]) if (o >= 0 && o < w * h && !seen[o] && d[o * 4 + 3] >= 128) { seen[o] = 1; st.push(o); } } } return k; };
    const out = { front: count(draw(0, 0, 0, 0)), back: count(draw(Math.PI, Math.PI, 0, 0)), right: count(draw(Math.PI / 2, Math.PI / 2, 0, 0)), left: count(draw(-Math.PI / 2, -Math.PI / 2, 0, 0)), mid: count(draw(0.5, 0.1, 2, 0.8)), loose: 0, poses: 0, softMax: 0 };
    for (let yi = -16; yi <= 16; yi++) for (const sw of [0, 1.2, 2.4, 3.6, 4.7]) for (const am of [0, 0.86]) { const yaw = yi * Math.PI / 32, d = draw(yaw, clamp(yaw * 1.4, -Math.PI / 2, Math.PI / 2), sw, am); out.poses++; if (shapes(d) !== 1) out.loose++; const q = count(d); out.softMax = Math.max(out.softMax, q.soft / q.n); }
    return out; })()`);
  ok("box model: facing the camera shows the front faces only", r.front.gr > 1000 && !r.front.re && !r.front.bl, JSON.stringify(r.front));
  ok("box model: from behind shows the back faces only", r.back.re > 1000 && !r.back.gr && !r.back.bl, JSON.stringify(r.back));
  ok("box model: walking view shows the side faces only", r.right.bl > 1000 && !r.right.gr && !r.right.re && r.left.bl > 1000 && !r.left.gr && !r.left.re, JSON.stringify([r.right, r.left]));
  ok("turn: mid-turn the front face is in view next to the side", r.mid.gr > 1000 && r.mid.bl > 200 && !r.mid.re, JSON.stringify(r.mid));
  ok("turn: no limb comes loose at any angle or stride", r.loose === 0, r.loose + " of " + r.poses + " poses");
  ok("turn: texels stay crisp (no smoothing; only outline pixels of slanted limbs are blended)", r.softMax < 0.12 && (await p.eval("sc.imageSmoothingEnabled")) === false, (r.softMax * 100).toFixed(1) + "% soft");
  ok("no console errors (turn)", !realErrors(p).length, realErrors(p).join("|"));
  await p.close(); }

// 12b. every face is drawn from its own part of the skin. The layout below is the game's standard skin layout, written
// out here independently of the page's own tables: per part, where its net starts for the base and the second layer.
{ const p = await open("clock=manual&loc=field");
  const r = await p.eval(`(() => {
    const PARTS = { head: [0, 0, 32, 0, 8, 8, 8], body: [16, 16, 16, 32, 8, 12, 4], armR: [40, 16, 40, 32, 4, 12, 4], armL: [32, 48, 48, 48, 4, 12, 4], legR: [0, 16, 0, 32, 4, 12, 4], legL: [16, 48, 0, 48, 4, 12, 4] };
    const FACES = ["right", "front", "left", "back", "top", "bottom"], LV = [64, 128, 191, 255], ids = [], codes = [];
    for (const a of LV) for (const b of LV) for (const c of LV) if (Math.max(a, b, c) === 255) codes.push([a, b, c]);   // 37 colours that survive being darkened
    const rects = (x, y, w, h, d) => ({ right: [x, y + d, d, h], front: [x + d, y + d, w, h], left: [x + d + w, y + d, d, h], back: [x + 2 * d + w, y + d, w, h], top: [x + d, y, w, d], bottom: [x + d + w, y, w, d] });
    const make = (layer) => { const sk = document.createElement("canvas"); sk.width = sk.height = 64; const g = sk.getContext("2d"); let i = 0;
      for (const k in PARTS) { const [bx, by, ox, oy, w, h, d] = PARTS[k], base = rects(bx, by, w, h, d), over = rects(ox, oy, w, h, d);
        for (const f of FACES) { ids[i] = k + "." + f; const col = "rgb(" + codes[i++].join() + ")";
          if (layer === 0) { g.fillStyle = col; g.fillRect(...base[f]); } else { g.fillStyle = "rgb(20,20,20)"; g.fillRect(...base[f]); g.fillStyle = col; g.fillRect(...over[f]); } } }
      return skinParts(sk); };
    const Z = 8, c = document.createElement("canvas"); c.width = 64 * Z; c.height = 56 * Z; const x = c.getContext("2d", { willReadFrequently: true }); x.imageSmoothingEnabled = false;
    const draw = (parts, deg) => { const yaw = deg * Math.PI / 180; x.setTransform(1, 0, 0, 1, 0, 0); x.clearRect(0, 0, c.width, c.height); x.setTransform(Z, 0, 0, Z, 32 * Z, 48 * Z); drawFigure(x, parts, 0, 0, { yaw, headYaw: yaw, swing: 0, amount: 0 }, 0); return x.getImageData(0, 0, c.width, c.height).data; };
    const near = (v) => LV.reduce((a, b) => (Math.abs(b - v) < Math.abs(a - v) ? b : a));
    const seen = (d) => { const n = {}, ext = {}; for (let i = 0; i < d.length; i += 4) { if (d[i + 3] !== 255) continue; const m = Math.max(d[i], d[i + 1], d[i + 2]); if (m < 60) continue;
        const key = [near(d[i] * 255 / m), near(d[i + 1] * 255 / m), near(d[i + 2] * 255 / m)].join(), id = ids[codes.findIndex((q) => q.join() === key)] || "?" + key, px = (i / 4) % c.width;
        n[id] = (n[id] || 0) + 1; ext[id] = ext[id] ? [Math.min(ext[id][0], px), Math.max(ext[id][1], px)] : [px, px]; }
      const out = {}; for (const id in n) if (n[id] >= 2 * Z * Z) out[id] = +((ext[id][1] - ext[id][0] + 1) / Z).toFixed(2); return out; };
    const res = {}; for (const layer of [0, 1]) { const parts = make(layer); for (const deg of [0, 45, 90, -45, -90, 180]) res[layer + "@" + deg] = seen(draw(parts, deg)); }
    const ex = (deg) => { const d = draw(explorerParts || partsFor(""), deg); let eyes = 0; for (let i = 0; i < d.length; i += 4) if (d[i + 3] === 255 && d[i] < 60 && d[i + 1] < 45 && d[i + 2] < 35 && ((i / 4 / c.width) | 0) < 24 * Z) eyes++; return +(eyes / Z / Z).toFixed(2); };
    partsFor("");
    return { res, eyes: { 0: ex(0), 45: ex(45), 90: ex(90), "-45": ex(-45), "-90": ex(-90) } }; })()`);
  const want = {   // which faces may show, and which must, at each angle (+ = facing screen-right, so its right side is towards us)
    0: [["front"], ["head.front", "body.front", "armR.front", "armL.front", "legR.front", "legL.front"]],
    45: [["front", "right"], ["head.front", "head.right", "body.front", "armR.front", "armR.right", "legR.front", "legR.right", "legL.front"]],
    90: [["right"], ["head.right", "armR.right", "legR.right"]],
    "-45": [["front", "left"], ["head.front", "head.left", "body.front", "armL.front", "armL.left", "legL.front", "legL.left", "legR.front"]],
    "-90": [["left"], ["head.left", "armL.left", "legL.left"]],
    180: [["back"], ["head.back", "body.back", "armR.back", "armL.back", "legR.back", "legL.back"]] };
  for (const layer of [0, 1]) { const bad = [];
    for (const deg in want) { const got = r.res[layer + "@" + deg], [may, must] = want[deg];
      for (const id in got) if (!may.includes(id.split(".")[1])) bad.push(deg + ": shows " + id);
      for (const id of must) if (!(id in got)) bad.push(deg + ": missing " + id); }
    ok(`faces: every visible face shows only its own part of the skin at 0, 45, 90, 180 degrees (${layer ? "second layer" : "base layer"})`, !bad.length, bad.join("; ")); }
  const w = (k, id) => r.res[k][id], q = 8 * Math.SQRT1_2;
  ok("faces: the face is exactly 8 wide head-on, and the side is not in view", w("0@0", "head.front") === 8 && !("head.right" in r.res["0@0"]) && !("head.left" in r.res["0@0"]), JSON.stringify(r.res["0@0"]));
  ok("faces: at 45 degrees the front and the side each take their own half", Math.abs(w("0@45", "head.front") - q) < 0.2 && Math.abs(w("0@45", "head.right") - q) < 0.2 && Math.abs(w("0@-45", "head.left") - q) < 0.2, w("0@45", "head.front") + " / " + w("0@45", "head.right"));
  ok("faces: side-on shows the side only, 8 wide", w("0@90", "head.right") === 8 && w("0@-90", "head.left") === 8 && !("head.front" in r.res["0@90"]));
  ok("explorer: two eyes from the front and in three-quarter view, none on the side of the head", r.eyes[0] === 2 && Math.abs(r.eyes[45] - 2 * Math.SQRT1_2) < 0.3 && Math.abs(r.eyes["-45"] - 2 * Math.SQRT1_2) < 0.3 && r.eyes[90] === 0 && r.eyes["-90"] === 0, JSON.stringify(r.eyes));
  ok("no console errors (faces)", !realErrors(p).length, realErrors(p).join("|"));
  await p.close(); }

// 13. the dog is a box model too: same turn, front face mid-turn, nothing comes apart, three-quarter view at rest
{ const p = await open("clock=manual&loc=field"); await put(p, 30); await p.keyDown("d"); await step(p, 90);
  const side = await p.eval("[dog.yaw, dog.headYaw, dog.facing]");
  await p.keyUp("d"); await p.keyDown("a"); const seq = []; let t0 = -1;
  for (let i = 0; i < 90 && seq.length < 30; i++) { await step(p, 1); const v = await p.eval("[dog.yaw, dog.headYaw, dog.facing]"); if (v[2] < 0 || seq.length) seq.push(v); if (seq.length === 7) await p.shot(join(out, "dog-turn-mid.png")); }
  await p.keyUp("a");
  const frames = seq.findIndex(([y]) => y <= -Math.PI / 2 + 1e-3) + 1, mono = seq.every(([y], i) => !i || y <= seq[i - 1][0] + 1e-9);
  ok("dog: side-on while walking", Math.abs(side[0] - Math.PI / 2) < 1e-6 && side[2] === 1, side.join());
  ok("dog turn: takes 150-250 ms, smoothly, through facing the camera", frames >= 9 && frames <= 15 && mono && seq.some(([y]) => Math.abs(y) < 0.3), frames + " frames");
  ok("dog turn: the head leads the body", seq.slice(0, frames - 1).every(([y, h]) => h <= y + 1e-9) && seq.slice(1, 5).every(([y, h]) => h < y - 0.05));
  await step(p, 200); const rest = await p.eval("[dog.mode, Math.abs(dog.yaw), Math.abs(dog.headYaw - dog.yaw)]"); await p.shot(join(out, "dog-sit-34.png"));
  ok("dog at rest: sits in a three-quarter view and looks about", rest[0] === "sit" && Math.abs(rest[1] - 0.87) < 0.01 && rest[2] <= 0.41, rest.join());
  const r = await p.eval(`(() => {
    const Z = 6, c = document.createElement("canvas"); c.width = 48 * Z; c.height = 40 * Z; const x = c.getContext("2d", { willReadFrequently: true }); x.imageSmoothingEnabled = false;
    const draw = (d) => { x.setTransform(1, 0, 0, 1, 0, 0); x.clearRect(0, 0, c.width, c.height); x.setTransform(Z, 0, 0, Z, 24 * Z, 30 * Z); drawDog(x, 0, 0, d, 0.13); return x.getImageData(0, 0, c.width, c.height).data; };
    const mk = (yaw, headYaw, pose = "stand", o = {}) => ({ pose: { ...DOG_POSE[pose] }, yaw, headYaw, walkAmp: 0, phase: 0, air: 0, happy: 0, wagHz: 2.2, ...o });
    const look = (d) => { let eyeL = 0, eyeR = 0, nose = 0, minX = 1e9, maxX = -1e9; const w = c.width; for (let i = 0; i < d.length; i += 4) { if (d[i + 3] < 128) continue; const px = (i / 4) % w; minX = Math.min(minX, px); maxX = Math.max(maxX, px); if (d[i] >= 16 && d[i] <= 27 && d[i + 1] <= 20 && d[i + 2] <= 16) px < 24 * Z ? eyeL++ : eyeR++; else if (d[i] >= 28 && d[i] <= 43 && d[i + 1] >= 17 && d[i + 1] <= 27 && d[i + 2] <= 20) nose++; } return { eyeL: eyeL / Z / Z, eyeR: eyeR / Z / Z, nose: nose / Z / Z, wide: (maxX - minX + 1) / Z }; };
    const shapes = (d) => { const w = c.width, h = c.height, seen = new Uint8Array(w * h); let k = 0; for (let s = 0; s < w * h; s++) { if (seen[s] || d[s * 4 + 3] < 128) continue; k++; const st = [s]; seen[s] = 1; while (st.length) { const q = st.pop(), qx = q % w; for (const o of [q - w, q + w, qx ? q - 1 : -1, qx < w - 1 ? q + 1 : -1, q - w - 1, q - w + 1, q + w - 1, q + w + 1]) if (o >= 0 && o < w * h && !seen[o] && d[o * 4 + 3] >= 128) { seen[o] = 1; st.push(o); } } } return k; };
    const out = { front: look(draw(mk(0, 0))), side: look(draw(mk(Math.PI / 2, Math.PI / 2))), mid: look(draw(mk(0.9, 0.2))), back: look(draw(mk(Math.PI, Math.PI))), loose: 0, poses: 0, worst: null };
    for (const pose of ["stand", "sit", "sleep"]) for (let yi = -16; yi <= 16; yi++) for (const lead of [0, 0.6, 1.1]) for (const [walkAmp, phase, air] of [[0, 0, 0], [1, 1.1, 0], [1, 2.6, 0], [1, 4.4, 0], [0.5, 0.8, 1]]) {
      if (pose !== "stand" && (walkAmp || lead > 0.6)) continue;
      const yaw = yi * Math.PI / 32, hy = clamp(yaw - Math.sign(yaw || 1) * lead, -Math.PI / 2 - 0.4, Math.PI / 2 + 0.4); out.poses++;
      if (shapes(draw(mk(yaw, hy, pose, { walkAmp, phase, air }))) !== 1) { out.loose++; out.worst = { pose, yaw, hy, walkAmp, phase, air }; } }
    return out; })()`);
  ok("dog box model: facing the camera shows both eyes and the nose, and is narrow", r.front.eyeL > 0.7 && r.front.eyeR > 0.7 && r.front.nose > 0.7 && r.front.wide < 10, JSON.stringify(r.front));
  ok("dog box model: side-on shows one eye and the full length", r.side.eyeL + r.side.eyeR > 0.7 && r.side.eyeL + r.side.eyeR < 1.3 && r.side.wide > 16, JSON.stringify(r.side));
  ok("dog box model: from behind shows no face", r.back.eyeL + r.back.eyeR + r.back.nose === 0, JSON.stringify(r.back));
  ok("dog turn: mid-turn the front of the face is in view (both eyes)", r.mid.eyeL + r.mid.eyeR > 1.5 && r.mid.wide > 10 && r.mid.wide < 19, JSON.stringify(r.mid));
  ok("dog turn: no part comes loose at any angle, pose or stride", r.loose === 0, r.loose + " of " + r.poses + " poses " + JSON.stringify(r.worst));
  ok("no console errors (dog turn)", !realErrors(p).length, realErrors(p).join("|"));
  await p.close(); }

// 14. sneaking, as in the game: Shift (or S / Down) held; slower, lower, leaning, no stepping off edges, no auto-jump
{ const p = await open("clock=manual&loc=camp&me=pixel_pal"); await put(p, 12); await step(p, 30);
  const tall = await p.eval("player.h");
  await p.keyDown("Shift"); await step(p, 30); const down = await p.eval("probe()"), h = await p.eval("player.h");
  await p.keyDown("d"); await step(p, 30); const x0 = await p.eval("player.x"); await step(p, 60); const x1 = await p.eval("player.x"); await p.shot(join(out, "sneak.png"));
  const speed = (x1 - x0) / 16, side = await p.eval("Math.abs(player.yaw - Math.PI / 2) < 1e-6");
  await p.keyUp("d"); await p.keyUp("Shift"); await step(p, 30); const up = await p.eval("probe()");
  ok("sneak: Shift held lowers the body to 1.5 blocks", tall === 29 && h === 24 && down.crouch && down.crouchAmt > 0.99, JSON.stringify([tall, h, down.crouchAmt]));
  ok("sneak: walking speed is 0.3 of normal (1.30 blocks/s), still side-on", Math.abs(speed - 0.3 * 69 / 16) < 0.03 && side, speed.toFixed(3));
  ok("sneak: letting go stands up again", !up.crouch && up.crouchAmt < 0.01 && (await p.eval("player.h")) === 29);
  for (const k of ["s", "ArrowDown"]) { await p.keyDown(k); await step(p, 4); const on = await p.eval("player.crouch"); await p.keyUp(k); await step(p, 4); ok("sneak: " + k + " works too", on && !(await p.eval("player.crouch"))); }
  const r = await p.eval(`(() => {
    const parts = partsFor("pixel_pal"), Z = 6, c = document.createElement("canvas"); c.width = 64 * Z; c.height = 56 * Z; const x = c.getContext("2d", { willReadFrequently: true }); x.imageSmoothingEnabled = false;
    const draw = (o) => { x.setTransform(1, 0, 0, 1, 0, 0); x.clearRect(0, 0, c.width, c.height); x.setTransform(Z, 0, 0, Z, 32 * Z, 48 * Z); drawFigure(x, parts, 0, 0, o, 0); return x.getImageData(0, 0, c.width, c.height).data; };
    const box = (d) => { let top = 1e9, minX = 1e9, maxX = -1e9, headX = 0, hn = 0; const w = c.width; for (let i = 0; i < d.length; i += 4) { if (d[i + 3] < 128) continue; const px = (i / 4) % w, py = (i / 4 / w) | 0; top = Math.min(top, py); minX = Math.min(minX, px); maxX = Math.max(maxX, px); if (py < (48 - 22) * Z) { headX += px; hn++; } } return { top: top / Z - 48, wide: (maxX - minX + 1) / Z, headX: headX / hn / Z - 32 }; };
    const shapes = (d) => { const w = c.width, h = c.height, seen = new Uint8Array(w * h); let k = 0; for (let s = 0; s < w * h; s++) { if (seen[s] || d[s * 4 + 3] < 128) continue; k++; const st = [s]; seen[s] = 1; while (st.length) { const q = st.pop(), qx = q % w; for (const o of [q - w, q + w, qx ? q - 1 : -1, qx < w - 1 ? q + 1 : -1, q - w - 1, q - w + 1, q + w - 1, q + w + 1]) if (o >= 0 && o < w * h && !seen[o] && d[o * 4 + 3] >= 128) { seen[o] = 1; st.push(o); } } } return k; };
    const R = Math.PI / 2, out = { stand: box(draw({ yaw: R, headYaw: R, swing: 0, amount: 0, crouchAmt: 0 })), sneak: box(draw({ yaw: R, headYaw: R, swing: 0, amount: 0, crouchAmt: 1 })), loose: 0, poses: 0 };
    for (const ca of [0.25, 0.5, 0.75, 1]) for (let yi = -16; yi <= 16; yi += 2) for (const sw of [0, 1.2, 2.4, 3.6, 4.7]) for (const am of [0, 0.3, 0.86]) { const yaw = yi * Math.PI / 32; out.poses++; if (shapes(draw({ yaw, headYaw: clamp(yaw * 1.4, -R, R), swing: sw, amount: am, crouchAmt: ca })) !== 1) out.loose++; }
    return out; })()`);
  ok("sneak pose: the head drops 4.2 and the body leans forward over the legs", Math.abs(r.sneak.top - r.stand.top - 4.2) < 0.25 && r.sneak.wide > r.stand.wide + 3 && r.sneak.headX > r.stand.headX + 1, JSON.stringify([r.stand, r.sneak]));
  ok("sneak pose: nothing comes apart at any angle, stride or stage of crouching", r.loose === 0, r.loose + " of " + r.poses);
  ok("no console errors (sneak)", !realErrors(p).length, realErrors(p).join("|"));
  await p.close(); }
{ const p = await open("clock=manual&loc=island"); await put(p, 3);   // sneak to the edge of a sky island: you stop there
  await p.keyDown("Shift"); await p.keyDown("d"); let fell = false, y0 = await p.eval("player.y");
  for (let i = 0; i < 40; i++) { await step(p, 30); const s = await p.eval("probe()"); if (s.py > y0 + 20 || !s.ground) fell = true; }
  const edge = await p.eval("({x: player.x, vx: player.vx, gap: !solidCell(Math.floor((player.x + 6) / 16), Math.floor(player.y / 16)), ground: player.onGround})");
  ok("sneak: you cannot walk off an edge", !fell && edge.ground && edge.gap && Math.abs(edge.vx) < 0.01, JSON.stringify(edge));
  await p.tapKey(" ", 60); await step(p, 12); const air = await p.eval("!player.onGround && player.crouch");
  ok("sneak: you can still jump", air);
  await p.keyUp("Shift"); await p.keyUp("d"); await p.close(); }
{ const p = await open("clock=manual&loc=camp", { width: 390, height: 844, dpr: 2, mobile: true, touch: true }); await put(p, 12); await step(p, 10);   // touch: swipe down toggles
  const swipe = async () => { await p.touch("touchStart", [[200, 600]]); for (let i = 1; i <= 6; i++) await p.touch("touchMove", [[200, 600 + i * 12]]); await p.touch("touchEnd", []); await step(p, 20); };
  const x0 = await p.eval("player.x"); await swipe(); const on = await p.eval("({c: player.crouch, x: player.x, goal: input.goal})");
  await swipe(); const off = await p.eval("player.crouch");
  ok("touch: swipe down switches sneaking on, and again off, without walking", on.c && !off && Math.abs(on.x - x0) < 3 && on.goal === null, JSON.stringify(on));
  ok("no console errors (touch sneak)", !realErrors(p).length, realErrors(p).join("|"));
  await p.close(); }

console.log(`\n${results.length - failed}/${results.length} passed`);
process.exit(failed ? 1 : 0);
