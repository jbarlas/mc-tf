// Long real-time runs with real input events (keyboard, or touch at phone size) and per-frame checks.
//   node tests/soak.mjs <name> <mode: keys|touch|ambient> <query> [seconds] [video.mp4]
// Checks every frame: player on screen, never stuck > 1 s while trying to move, dog within 3 blocks
// and on screen; every 0.4 s: the drawn player and dog are each ONE connected shape (no loose limbs);
// at the end: frame pacing and console errors. Prints one JSON line; exit code 1 on any failure.
import { launch, sleep } from "./cdp.mjs";
import { execFileSync } from "node:child_process";
import { mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
const [name, mode = "keys", query = "", secs = "185", video] = process.argv.slice(2);
const phone = mode === "touch", vw = phone ? 390 : 1280, vh = phone ? 844 : 800;
const p = await launch({ width: vw, height: vh, dpr: phone ? 2 : 1, mobile: phone, touch: phone });
await p.goto("http://127.0.0.1:8765/?closed=1&" + query);
await p.eval(`(() => {
  const T = window.__t = { frames: 0, off: 0, stuckMax: 0, dogFar: 0, dogOff: 0, maxDog: 0, loose: 0, looseDog: 0, checks: 0, respawns: 0, jumps: 0, wetFrames: 0, minX: 1e9, maxX: -1e9, modes: {}, worstLoose: null };
  let lastX = player.x, stuck = 0, lastT = performance.now(), lastCheck = 0, wasGround = true, lastSafe = player.safeX;
  const oc = new OffscreenCanvas(260, 260), og = oc.getContext("2d", { willReadFrequently: true });
  function parts(draw) {
    og.setTransform(1, 0, 0, 1, 0, 0); og.clearRect(0, 0, 260, 260); og.setTransform(5, 0, 0, 5, 130, 215); og.imageSmoothingEnabled = false; draw(og);
    const d = og.getImageData(0, 0, 260, 260).data, seen = new Uint8Array(260 * 260); let n = 0;
    for (let i = 0; i < seen.length; i++) { if (seen[i] || d[i * 4 + 3] < 60) continue; n++; const st = [i]; seen[i] = 1; let size = 0;
      while (st.length) { const k = st.pop(), x = k % 260, y = (k / 260) | 0; size++; for (let dy = -1; dy <= 1; dy++) for (let dx = -1; dx <= 1; dx++) { const xx = x + dx, yy = y + dy; if (xx < 0 || yy < 0 || xx >= 260 || yy >= 260) continue; const j = yy * 260 + xx; if (!seen[j] && d[j * 4 + 3] >= 60) { seen[j] = 1; st.push(j); } } }
      if (size < 6) n--; }
    return n;
  }
  function tick(now) {
    requestAnimationFrame(tick);
    const dt = Math.min(0.1, (now - lastT) / 1000); lastT = now; T.frames++;
    const sx = player.x - cam.x;
    if (sx - 4 < 0 || sx + 4 > W || player.y - 4 < VT || player.y - 32 > H) T.off++;
    if (player.want && Math.abs(player.x - lastX) < 0.02 && titleShown()) stuck += dt; else stuck = 0;
    if (Math.abs(player.x - lastX) > 40) T.respawns++;
    lastX = player.x; T.stuckMax = Math.max(T.stuckMax, stuck);
    const dd = Math.hypot(player.x - dog.x, player.y - dog.y); T.maxDog = Math.max(T.maxDog, dd); if (dd > 48) T.dogFar++;
    const dsx = dog.x - cam.x; if (dsx < 0 || dsx > W) T.dogOff++;
    if (wasGround && !player.onGround && player.vy < -60) T.jumps++; wasGround = player.onGround;
    if (player.wet) T.wetFrames++;
    T.minX = Math.min(T.minX, player.x); T.maxX = Math.max(T.maxX, player.x); T.modes[dog.mode] = (T.modes[dog.mode] || 0) + 1;
    if (now - lastCheck > 400) { lastCheck = now; T.checks++;
      const a = parts((g) => drawFigure(g, partsFor(meName()), 0, 0, player, clock)), b = parts((g) => drawDog(g, 0, 0, dog, clock));
      if (a !== 1) { T.loose++; T.worstLoose = { a, swing: player.swing, amount: player.amount, yaw: player.yaw, headYaw: player.headYaw }; } if (b !== 1) T.looseDog++; }
  }
  requestAnimationFrame(tick);
})()`);
// deterministic pseudo-random input script
let seed = [...name].reduce((a, c) => a * 31 + c.charCodeAt(0) | 0, 7);
const rnd = () => { seed = seed + 0x6D2B79F5 | 0; let t = Math.imul(seed ^ seed >>> 15, 1 | seed); t = t + Math.imul(t ^ t >>> 7, 61 | t) ^ t; return ((t ^ t >>> 14) >>> 0) / 4294967296; };
const frames = []; let castDir = null;
if (video) { castDir = mkdtempSync(join(tmpdir(), "cast-")); await p.startCast((f) => { const file = join(castDir, String(frames.length).padStart(5, "0") + ".jpg"); writeFileSync(file, Buffer.from(f.data, "base64")); frames.push([file, f.metadata.timestamp]); }); }
const end = Date.now() + Number(secs) * 1000, left = () => end - Date.now();
const actions = [];
async function keys() {
  while (left() > 0) {
    const r = rnd(), k = rnd() < 0.68 ? (rnd() < 0.5 ? "d" : "ArrowRight") : (rnd() < 0.5 ? "a" : "ArrowLeft");
    if (r < 0.7) { const ms = Math.min(left(), 1200 + rnd() * 3200), t0 = Date.now(); await p.keyDown(k);
      while (Date.now() - t0 < ms) { await sleep(250 + rnd() * 700); if (rnd() < 0.45) await p.tapKey(rnd() < 0.5 ? " " : "w", 40 + rnd() * 200); }
      await p.keyUp(k); actions.push("walk"); }
    else if (r < 0.8) { for (let i = 0; i < 6 && left() > 0; i++) { await p.tapKey(rnd() < 0.5 ? "a" : "d", 40 + rnd() * 90); await sleep(30 + rnd() * 80); } actions.push("jitter"); }
    else if (r < 0.9) { await p.keyDown("a"); await p.keyDown("d"); await sleep(400); await p.keyUp("a"); await sleep(500); await p.keyUp("d"); actions.push("both"); }
    else { await sleep(Math.min(Math.max(left(), 0), 600 + rnd() * 1400)); actions.push("idle"); }
  }
}
async function touch() {
  const Y = vh * 0.82;
  while (left() > 0) {
    const r = rnd(), right = rnd() < 0.68, x = right ? vw * (0.78 + rnd() * 0.2) : vw * (0.02 + rnd() * 0.2);
    if (r < 0.45) { await p.touch("touchStart", [[x, Y]]); await sleep(Math.min(left(), 1200 + rnd() * 3000)); await p.touch("touchEnd", []); actions.push("hold"); }
    else if (r < 0.65) { await p.touch("touchStart", [[x, Y]]); await sleep(60); await p.touch("touchEnd", []); await sleep(1200 + rnd() * 1500); actions.push("tap"); }
    else if (r < 0.8) { await p.touch("touchStart", [[vw * 0.5, Y]]); for (let i = 1; i <= 12; i++) { await p.touch("touchMove", [[vw * 0.5 + (right ? 1 : -1) * i * vw * 0.035, Y]]); await sleep(60); } await sleep(1500); await p.touch("touchEnd", []); actions.push("drag"); }
    else if (r < 0.9) { await p.touch("touchStart", [[x, Y]]); await sleep(500); for (let i = 1; i <= 5; i++) { await p.touch("touchMove", [[x, Y - i * 12]]); await sleep(16); } await sleep(700); await p.touch("touchEnd", []); actions.push("flick"); }
    else { const s = await p.eval("({x: (player.x - cam.x) / W, y: (player.y - 16 - VT) / (H - VT)})"); await p.touch("touchStart", [[s.x * vw, s.y * vh]]); await sleep(50); await p.touch("touchEnd", []); await sleep(700); actions.push("tap-self"); }
    await sleep(100 + rnd() * 500);
  }
}
if (mode === "keys") await keys(); else if (mode === "touch") await touch(); else await sleep(Number(secs) * 1000);
if (video) { await p.stopCast(); const list = frames.map(([f, t], i) => `file '${f}'\nduration ${Math.max(0.005, ((frames[i + 1]?.[1] ?? t + 0.033) - t)).toFixed(4)}`).join("\n"); const lf = join(castDir, "list.txt"); writeFileSync(lf, list + "\n");
  execFileSync("ffmpeg", ["-y", "-loglevel", "error", "-f", "concat", "-safe", "0", "-i", lf, "-vf", "fps=30,scale=trunc(iw/2)*2:trunc(ih/2)*2", "-pix_fmt", "yuv420p", "-crf", "20", video]); rmSync(castDir, { recursive: true }); }
const t = await p.eval("window.__t"), s = await p.eval("probe()");
const errors = p.errors.filter((e) => !/api\/skin.*|404 \(Not Found\)/.test(e));
const fps = s.stats.frames / Math.max(1e-6, s.stats.sum), slowPct = 100 * s.stats.slow / Math.max(1, s.stats.frames);
const fail = [];
if (t.off) fail.push("player off screen " + t.off + " frames");
if (t.stuckMax > 1) fail.push("stuck " + t.stuckMax.toFixed(2) + " s");
if (t.dogFar) fail.push("dog beyond 3 blocks " + t.dogFar + " frames");
if (t.dogOff) fail.push("dog off screen " + t.dogOff + " frames");
if (t.loose || t.looseDog) fail.push("loose parts: player " + t.loose + ", dog " + t.looseDog);
if (fps < 55 || slowPct > 2 || s.stats.worst > 0.15) fail.push(`frame pacing: ${fps.toFixed(1)} fps, ${slowPct.toFixed(2)}% slow, worst ${(s.stats.worst * 1000).toFixed(0)} ms`);
if (errors.length) fail.push("console: " + errors.join(" | "));
if (mode !== "ambient" && (t.maxX - t.minX) < 200) fail.push("barely moved");
console.log(JSON.stringify({ name, mode, query, seconds: +secs, ok: !fail.length, fail, frames: t.frames, fps: +fps.toFixed(1), slowPct: +slowPct.toFixed(2), worstMs: Math.round(s.stats.worst * 1000), offScreen: t.off, stuckMaxS: +t.stuckMax.toFixed(2), dogMaxPx: Math.round(t.maxDog), dogFar: t.dogFar, dogOff: t.dogOff, limbChecks: t.checks, loose: t.loose, looseDog: t.looseDog, worstLoose: t.worstLoose, travelledBlocks: Math.round((t.maxX - t.minX) / 16), jumps: t.jumps, respawns: t.respawns, wetFrames: t.wetFrames, dogModes: t.modes, videoFrames: frames.length, actions: actions.length }));
await p.close();
process.exit(fail.length ? 1 : 0);
