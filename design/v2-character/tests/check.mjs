// Functional checks in headless Chrome: every location and weather, motion off, skins, focus rules,
// game-like numbers (jump height, walking speed), water, falling, the dog's easter egg, touch, resize.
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
  ok("motion off: dog easter egg still works", c.toast && c.kind === "field" && !realErrors(p).length, JSON.stringify(c));
  await p.close(); }

// 3. skins: own skin when the server can show it, the explorer otherwise, and misses all look alike
{ const p = await open("clock=manual&me=pixel_pal");
  await p.waitFor("skinCache.get('pixel_pal') && skinCache.get('pixel_pal').parts");
  const px = (expr) => p.eval(`Array.from(${expr}.front.getContext('2d').getImageData(0, 0, 8, 8).data).join()`);
  ok("skin: allowlisted name gets its own skin", (await px("partsFor('pixel_pal')")) !== (await px("explorerParts")));
  ok("skin: a friend's page asks only about their own name", (await p.eval("[...skinCache.keys()].join()")) === "pixel_pal");
  for (const n of ["MossyMiner", "Stranger_99", "RetroRita", "Lefty_Lou"]) await p.eval(`partsFor('${n}'); 0`);
  await sleep(1500);
  ok("skin: no custom skin -> explorer", (await p.eval("skinCache.get('mossyminer').parts === null && skinCache.get('stranger_99').parts === null")));
  ok("skin: old 64x32 format loads", await p.eval("!!skinCache.get('retrorita').parts"));
  const side = (set) => p.eval(`(() => { const d = partsFor('lefty_lou').${set}.arm.getContext('2d').getImageData(1, 5, 1, 1).data; return d[0] > d[2] ? 'red' : 'blue'; })()`);
  ok("skin: right and left sides come from their own parts of the skin", (await side("R")) === "red" && (await side("L")) === "blue", (await side("R")) + "/" + (await side("L")));
  const miss = await p.eval(`Promise.all(['MossyMiner', 'Stranger_99', 'NotARealAccount_1', 'x', 'bad name!'].map(async (n) => { const r = await fetch('/api/skin?name=' + encodeURIComponent(n)); return [r.status, r.headers.get('content-type'), r.headers.get('cache-control'), await r.text()].join('~'); }))`);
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

// 8. the dog: sits when you stop, easter egg gives hearts and 8 s of golden field, then the scene comes back
{ const p = await open("clock=manual&loc=meadow"); await put(p, 12); await p.keyDown("d"); await step(p, 60); await p.keyUp("d"); await step(p, 120);
  ok("dog sits after you stop", (await p.eval("dog.mode")) === "sit");
  const d = await p.eval("({x: (dog.x - cam.x) / W * innerWidth, y: (dog.y - 6 - VT) / (H - VT) * innerHeight})");
  await p.click(d.x, d.y); await step(p, 20); await p.shot(join(out, "egg.png"));
  const a = await p.eval("({kind: WORLD.kind, hearts: particles.filter((q) => q.heart).length, toast: document.getElementById('egg').textContent})");
  await step(p, 60 * 8 + 10); const b = await p.eval("WORLD.kind");
  ok("easter egg: hearts and golden hour, then back", a.kind === "field" && a.hearts === 5 && b === "meadow", JSON.stringify(a) + " -> " + b);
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

console.log(`\n${results.length - failed}/${results.length} passed`);
process.exit(failed ? 1 : 0);
