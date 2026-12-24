// Contact sheets for frame-by-frame review: steps the scene by hand (?clock=manual), feeds real key
// events, and tiles close-ups of the player and dog.  node tests/sheet.mjs <out.png> <scenario> [query]
import { launch, sleep } from "./cdp.mjs";
import { execFileSync } from "node:child_process";
import { mkdtempSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
const [out, scenario = "walk", query = ""] = process.argv.slice(2);
const p = await launch({ width: 1280, height: 800 });
await p.goto("http://127.0.0.1:8765/?closed=1&clock=manual&" + query);
await p.waitFor("document.fonts.status === 'loaded'");
await p.eval("document.getElementById('titleScreen').style.visibility='hidden'; wake(); 0");
const step = (n = 1) => p.eval(`for (let i = 0; i < ${n}; i++) advance(1/60); 0`);
const dir = mkdtempSync(join(tmpdir(), "sheet-")); let n = 0;
const grab = async (wide) => { const s = await p.eval("probe()"); const cx = s.sx * s.K, cy = (s.py - s.VT) * s.K, w = wide ? 520 : 300; await p.shot(join(dir, String(n++).padStart(3, "0") + ".png"), { x: Math.max(0, cx - w / 2 - (wide ? 60 : 0)), y: Math.max(0, cy - 215), width: w, height: 260 }); };
const grabDog = async () => { const s = await p.eval("probe()"); await p.shot(join(dir, String(n++).padStart(3, "0") + ".png"), { x: Math.max(0, s.dsx * s.K - 75), y: (s.dy - s.VT) * s.K - 110, width: 150, height: 130, scale: 2 }); };
const S = {
  async sit() { await p.keyDown("d"); await step(50); for (let i = 0; i < 4; i++) { await step(4); await grabDog(); } await p.keyUp("d"); for (let i = 0; i < 20; i++) { await step(4); await grabDog(); } },
  async nap() { await step(60 * 9); for (let i = 0; i < 8; i++) { await step(8); await grabDog(); } },
  async walk() { await step(30); await p.keyDown("d"); for (let i = 0; i < 24; i++) { await step(2); await grab(); } await p.keyUp("d"); for (let i = 0; i < 8; i++) { await step(3); await grab(); } },
  async turn() { await p.keyDown("d"); await step(40); await p.keyUp("d"); await p.keyDown("a"); for (let i = 0; i < 16; i++) { await step(1); await grab(); } await step(60); await p.keyUp("a"); },
  async jump() { await p.keyDown("d"); await step(30); await p.keyDown(" "); for (let i = 0; i < 24; i++) { await step(2); await grab(); } await p.keyUp(" "); await p.keyUp("d"); },
  async dog() { await p.keyDown("d"); await step(50); for (let i = 0; i < 8; i++) { await step(3); await grab(true); } await p.keyUp("d"); for (let i = 0; i < 16; i++) { await step(4); await grab(true); } },
  async left() { await p.keyDown("a"); await step(50); for (let i = 0; i < 12; i++) { await step(3); await grab(true); } await p.keyUp("a"); for (let i = 0; i < 12; i++) { await step(5); await grab(true); } },
  async sleep() { await step(60 * 10); for (let i = 0; i < 8; i++) { await step(10); await grab(true); } },
};
await S[scenario]();
const cols = scenario === "walk" || scenario === "jump" ? 8 : scenario === "turn" || scenario === "sit" || scenario === "nap" ? 8 : 4;
execFileSync("ffmpeg", ["-y", "-loglevel", "error", "-framerate", "1", "-i", join(dir, "%03d.png"), "-vf", `tile=${cols}x${Math.ceil(n / cols)}:padding=4:color=white`, "-frames:v", "1", out]);
rmSync(dir, { recursive: true });
console.log(out, n, "frames; errors:", p.errors.filter((e) => !/api\/skin/.test(e)));
await p.close();
