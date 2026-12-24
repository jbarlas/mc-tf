// Short scripted recordings (real time, real input events) for a human to watch.
//   node tests/demo.mjs <output-dir> [name-part]      (needs dev_server.py running)
import { launch, sleep } from "./cdp.mjs";
import { execFileSync } from "node:child_process";
import { mkdtempSync, rmSync, writeFileSync, mkdirSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
const out = process.argv[2] || "."; mkdirSync(out, { recursive: true });
async function record(name, query, opts, script) {
  if (process.argv[3] && !name.includes(process.argv[3])) return;   // optional: only clips whose name contains this
  const p = await launch(opts); await p.goto("http://127.0.0.1:8765/?closed=1&" + query); await sleep(500);
  const dir = mkdtempSync(join(tmpdir(), "demo-")), frames = [];
  await p.startCast((f) => { const file = join(dir, String(frames.length).padStart(5, "0") + ".jpg"); writeFileSync(file, Buffer.from(f.data, "base64")); frames.push([file, f.metadata.timestamp]); });
  await script(p); await sleep(300); await p.stopCast();
  const lf = join(dir, "list.txt"); writeFileSync(lf, frames.map(([f, t], i) => `file '${f}'\nduration ${Math.max(0.005, (frames[i + 1]?.[1] ?? t + 0.033) - t).toFixed(4)}`).join("\n") + "\n");
  execFileSync("ffmpeg", ["-y", "-loglevel", "error", "-f", "concat", "-safe", "0", "-i", lf, "-vf", "fps=60,scale=trunc(iw/2)*2:trunc(ih/2)*2", "-pix_fmt", "yuv420p", "-crf", "18", join(out, name + ".mp4")]);
  const errs = p.errors.filter((e) => !/api\/skin|404 \(Not Found\)/.test(e));
  console.log(name + ".mp4", frames.length, "frames", errs.length ? "ERRORS " + errs.join("|") : "no errors");
  rmSync(dir, { recursive: true }); await p.close();
}
const put = (p, col) => p.eval(`(() => { player.x = ${col} * 16 + 8; player.y = surfaceRow(${col}) * 16; player.vx = player.vy = 0; placeDog(true); snapCamera(); wake(); })()`);
const hold = async (p, k, ms, jumps = []) => { await p.keyDown(k); const t0 = Date.now(); for (const j of jumps) { await sleep(Math.max(0, j - (Date.now() - t0))); await p.tapKey(" ", 120); } await sleep(Math.max(0, ms - (Date.now() - t0))); await p.keyUp(k); };
const dogPoint = (p) => p.eval("({x: (dog.x - cam.x) / W * innerWidth, y: (dog.y - 6 - VT) / (H - VT) * innerHeight})");
const desk = { width: 1280, height: 800 }, phone = { width: 390, height: 844, dpr: 2, mobile: true, touch: true };
for (const job of [
  () => record("1-walk-jump-trees-water", "loc=meadow&me=pixel_pal", desk, async (p) => { await put(p, 14); await sleep(600); await hold(p, "d", 4200, [900, 2000]); await sleep(500); await hold(p, "d", 6500); await sleep(800); await hold(p, "a", 2500, [800]); await sleep(1500); }),
  () => record("2-island-gaps-and-fall", "loc=island&me=BlockFan_42", desk, async (p) => { await put(p, 3); await sleep(500); await hold(p, "d", 9000, [1500, 3100, 4700, 6200, 7800]); await sleep(600); await hold(p, "a", 2500); await sleep(600); await hold(p, "d", 5000); await sleep(1200); }),
  () => record("3-dog-sit-and-tap", "loc=meadow", desk, async (p) => { await put(p, 40); await sleep(400); await hold(p, "d", 2200); await sleep(2200); const d = await dogPoint(p); await p.click(d.x, d.y); await sleep(4000); await hold(p, "d", 2000, [700]); await sleep(3500); }),
  () => record("4-night-camp-rain-left-side-skin", "loc=camp&weather=rain&me=Lefty_Lou", desk, async (p) => { await put(p, 16); await sleep(500); await hold(p, "d", 3500, [1200]); await sleep(500); await hold(p, "a", 3500, [1500]); await sleep(9500); }),
  () => record("5-phone-touch-island", "loc=island", phone, async (p) => { await put(p, 3); await sleep(500); const Y = 720;
    await p.touch("touchStart", [[360, Y]]); await sleep(4500); await p.touch("touchEnd", []); await sleep(700);
    await p.touch("touchStart", [[330, Y]]); await sleep(60); await p.touch("touchEnd", []); await sleep(2200);
    const s = await p.eval("({x: (player.x - cam.x) / W * innerWidth, y: (player.y - 16 - VT) / (H - VT) * innerHeight})"); await p.touch("touchStart", [[s.x, s.y]]); await sleep(50); await p.touch("touchEnd", []); await sleep(1200);
    await p.touch("touchStart", [[200, Y]]); for (let i = 1; i <= 14; i++) { await p.touch("touchMove", [[200 - i * 13, Y]]); await sleep(50); } await sleep(2500); await p.touch("touchEnd", []); await sleep(1500);
    const d = await dogPoint(p); await p.touch("touchStart", [[d.x, d.y]]); await sleep(50); await p.touch("touchEnd", []); await sleep(3500); }),
  () => record("6-phone-field-snow", "loc=field&weather=snow&me=RetroRita", phone, async (p) => { await put(p, 10); await sleep(500); await p.touch("touchStart", [[360, 720]]); await sleep(6000); await p.touch("touchEnd", []); await sleep(1500); }),
  () => record("7-hands-off-stroll-sunset", "loc=meadow&tod=sunset", desk, async (p) => { await sleep(16000); }),
  () => record("8-turning", "loc=field&me=Lefty_Lou", desk, async (p) => { await put(p, 30); await sleep(1800); for (let i = 0; i < 3; i++) { await hold(p, "d", 1100); await hold(p, "a", 1100); } await sleep(1500); await p.tapKey("d", 80); await sleep(1200); await p.tapKey("a", 80); await sleep(1800); }),
  () => record("9-dog-turning", "loc=meadow", desk, async (p) => { await put(p, 40); await sleep(2500); for (let i = 0; i < 3; i++) { await hold(p, "d", 1300); await hold(p, "a", 1300); } await sleep(3500); const d = await dogPoint(p); await p.click(d.x, d.y); await sleep(2500); }),
  () => record("10-sneaking", "loc=island&me=Lefty_Lou", desk, async (p) => { await put(p, 3); await sleep(1200); await hold(p, "d", 1500); await p.keyDown("Shift"); await sleep(500); await hold(p, "d", 5500); await sleep(800); await hold(p, "a", 1800); await sleep(600); await p.keyUp("Shift"); await sleep(800); await hold(p, "a", 1500); await sleep(1200); }),
]) await job();   // one at a time: parallel recorders drop frames
