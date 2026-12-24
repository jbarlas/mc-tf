#!/usr/bin/env node
// Draw the dogs for the error pages (404, 405, 500): functions/static/dogs/<breed>.png, one for
// every breed in character.js's DOG_BREEDS (the DOG choice in Scene settings).
//
// They are the scene's own dogs, not second drawings: this script takes the dog's drawing code
// out of functions/static/character.js (the box model, its painted texture, the poses, the
// renderer) and runs exactly that, once, in a headless browser, in a state the scene dog is in
// every day: sitting at rest in its three-quarter view, head turned a little towards you and
// tipped up a little. It is drawn at the scene's own size (5 screen pixels to a texel, what a
// desktop window gets) and saved as a still picture, which the error pages show at twice that with
// hard pixel edges. So the error pages need no script.
//
//     node scripts/make-error-dog.mjs            # write the file
//     node scripts/make-error-dog.mjs --check    # fail if the dog's code changed since
//
// Each picture records a hash of the code it was drawn from (a PNG text entry, "Source");
// tests/test_errors.py compares that with character.js, so a change to the scene dog fails the
// tests until this is run again. Needs Node 22+ and a Chromium (design/v2-character/tests/cdp.mjs;
// never a visible window).
import { readFileSync, writeFileSync, readdirSync, existsSync, rmSync, mkdirSync } from "node:fs";
import { createHash } from "node:crypto";
import { deflateSync, crc32 } from "node:zlib";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

const ROOT = dirname(dirname(fileURLToPath(import.meta.url)));
const SRC = join(ROOT, "functions", "static", "character.js"), OUT = join(ROOT, "functions", "static", "dogs");
// What is drawn: the pose and angles are ones the scene uses (character.js: the "sit" pose, the
// resting yaw of 0.87, a head turn inside its "looks about" range, a tip inside LOOK.tip).
const STATE = { pose: "sit", yaw: 0.87, headYaw: 0.47, headPitch: 0.15, scale: 5 };

// The dog's own code, cut out of character.js: tests/test_errors.py cuts the same pieces.
export function dogSource(text) {
  const cut = (re) => { const m = text.match(re); if (!m) throw new Error("character.js: can't find " + re); return m[0]; };
  return [cut(/^const clamp = .*\n/m), cut(/^function boxFaces\([\s\S]*?^\}\n/m), cut(/^function darkCopy\([\s\S]*?^\}\n/m),
    cut(/^function drawBoxes\([\s\S]*?^\}\n/m), cut(/^const DOGC = [\s\S]*?^function drawDog\([\s\S]*?^\}\n/m)].join("");
}
export const sourceHash = (text) => createHash("sha256").update(dogSource(text) + JSON.stringify(STATE)).digest("hex");

function png(w, h, rgba, text) {
  const chunk = (type, data) => { const body = Buffer.concat([Buffer.from(type, "latin1"), data]), out = Buffer.alloc(body.length + 8);
    out.writeUInt32BE(data.length, 0); body.copy(out, 4); out.writeUInt32BE(crc32(body) >>> 0, body.length + 4); return out; };
  const head = Buffer.alloc(13); head.writeUInt32BE(w, 0); head.writeUInt32BE(h, 4); head.set([8, 6, 0, 0, 0], 8);
  const raw = Buffer.alloc(h * (w * 4 + 1));
  for (let y = 0; y < h; y++) rgba.copy(raw, y * (w * 4 + 1) + 1, y * w * 4, (y + 1) * w * 4);
  return Buffer.concat([Buffer.from([137, 80, 78, 71, 13, 10, 26, 10]), chunk("IHDR", head), chunk("tEXt", Buffer.from("Source\0" + text, "latin1")),
    chunk("IDAT", deflateSync(raw, { level: 9 })), chunk("IEND", Buffer.alloc(0))]);
}
export function recorded(file) {
  const m = readFileSync(file).toString("latin1").match(/tEXtSource\0([0-9a-f]{64})/);
  return m ? m[1] : null;
}

async function main() {
  const text = readFileSync(SRC, "utf8"), hash = sourceHash(text);
  if (process.argv.includes("--check")) {
    const files = existsSync(OUT) ? readdirSync(OUT).filter((f) => f.endsWith(".png")) : [];
    if (!files.length || files.some((f) => recorded(join(OUT, f)) !== hash)) { console.error("functions/static/dogs/ is out of date: run node scripts/make-error-dog.mjs"); process.exit(1); }
    return;
  }
  const { launch } = await import(join(ROOT, "design", "v2-character", "tests", "cdp.mjs"));
  const page = await launch({ width: 400, height: 300 });
  try {
    // One picture per breed in DOG_BREEDS, whatever is in that list today. All are cut to the same
    // box (the smallest that holds every breed, feet on its bottom edge), so the page can swap one
    // for another without anything moving.
    const got = await page.eval(`(() => { const S = { breed: "beagle" };   // what breedNow() reads: the Scene setting
      ${dogSource(text)}
      const ST = ${JSON.stringify(STATE)}, k = ST.scale, W = 96 * k, H = 80 * k, shots = {}; let x0 = W, y0 = H, x1 = -1, y1 = -1;
      for (const id of Object.keys(DOG_BREEDS)) {
        S.breed = id;
        const c = document.createElement("canvas"); c.width = W; c.height = H;
        const g = c.getContext("2d"); g.setTransform(k, 0, 0, k, 0, 0); g.imageSmoothingEnabled = false;   // as the scene sets it up
        const dog = { pose: { ...dogKit().poses[ST.pose] }, yaw: ST.yaw, headYaw: ST.headYaw, headPitch: ST.headPitch, walkAmp: 0, phase: 0, air: 0, happy: 0, wagHz: 0 };
        drawDog(g, 48, 64, dog, 0);
        const d = g.getImageData(0, 0, W, H).data;
        for (let y = 0; y < H; y++) for (let x = 0; x < W; x++) if (d[(y * W + x) * 4 + 3]) { x0 = Math.min(x0, x); x1 = Math.max(x1, x); y0 = Math.min(y0, y); y1 = Math.max(y1, y); }
        shots[id] = g;
      }
      y1 = Math.max(y1, 64 * k - 1);   // the ground line, for every breed
      const w = x1 - x0 + 1, h = y1 - y0 + 1, out = {};
      for (const id in shots) { const px = shots[id].getImageData(x0, y0, w, h).data; let s = "";
        for (let i = 0; i < px.length; i += 4096) s += String.fromCharCode.apply(null, px.subarray(i, i + 4096));
        out[id] = btoa(s); }
      return { w, h, out }; })()`);
    const ids = Object.keys(got.out);
    if (!ids.includes("beagle") || ids.some((id) => !/^[a-z]{1,24}$/.test(id))) throw new Error("unexpected breed names: " + ids.join());
    rmSync(OUT, { recursive: true, force: true }); mkdirSync(OUT);
    for (const id of ids) writeFileSync(join(OUT, id + ".png"), png(got.w, got.h, Buffer.from(got.out[id], "base64"), hash));
    console.log(`dogs/: ${ids.join(" ")}; each ${got.w}x${got.h} (shown at ${got.w * 2}x${got.h * 2})`);
  } finally { await page.close(); }
}
if (process.argv[1] === fileURLToPath(import.meta.url)) await main();
