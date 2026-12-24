// "Use my Minecraft textures": tested with a synthetic resource pack made here (flat colours, no game files).
//   node tests/pack.mjs      (needs dev_server.py running)   exit code 1 on failure
import { launch, sleep } from "./cdp.mjs";
import zlib from "node:zlib";
import { writeFileSync, mkdtempSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
let failed = 0; const ok = (name, pass, detail = "") => { if (!pass) failed++; console.log((pass ? "PASS " : "FAIL ") + name + (detail ? "  [" + detail + "]" : "")); };
function png(w, h, rgba) {
  const row = Buffer.concat([Buffer.from([0]), Buffer.alloc(w * 4).map((_, i) => rgba[i % 4])]), raw = Buffer.concat(Array(h).fill(row));
  const chunk = (t, d) => { const b = Buffer.concat([Buffer.from(t), d]), len = Buffer.alloc(4), crc = Buffer.alloc(4); len.writeUInt32BE(d.length); crc.writeUInt32BE(zlib.crc32(b)); return Buffer.concat([len, b, crc]); };
  const ihdr = Buffer.alloc(13); ihdr.writeUInt32BE(w, 0); ihdr.writeUInt32BE(h, 4); ihdr.set([8, 6, 0, 0, 0], 8);
  return Buffer.concat([Buffer.from([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a]), chunk("IHDR", ihdr), chunk("IDAT", zlib.deflateSync(raw)), chunk("IEND", Buffer.alloc(0))]);
}
function zip(entries) {   // entries: { name, data, store, lieSize }
  const locals = [], central = []; let off = 0;
  for (const e of entries) {
    const name = Buffer.from(e.name), body = e.store ? e.data : zlib.deflateRawSync(e.data), size = e.lieSize ?? e.data.length;
    const h = Buffer.alloc(30); h.writeUInt32LE(0x04034b50, 0); h.writeUInt16LE(20, 4); h.writeUInt16LE(e.store ? 0 : 8, 8); h.writeUInt32LE(zlib.crc32(e.data), 14); h.writeUInt32LE(body.length, 18); h.writeUInt32LE(size, 22); h.writeUInt16LE(name.length, 26);
    const c = Buffer.alloc(46); c.writeUInt32LE(0x02014b50, 0); c.writeUInt16LE(20, 4); c.writeUInt16LE(20, 6); c.writeUInt16LE(e.store ? 0 : 8, 10); c.writeUInt32LE(zlib.crc32(e.data), 16); c.writeUInt32LE(body.length, 20); c.writeUInt32LE(size, 24); c.writeUInt16LE(name.length, 28); c.writeUInt32LE(off, 42);
    locals.push(h, name, body); central.push(c, name); off += 30 + name.length + body.length;
  }
  const cd = Buffer.concat(central), end = Buffer.alloc(22); end.writeUInt32LE(0x06054b50, 0); end.writeUInt16LE(entries.length, 8); end.writeUInt16LE(entries.length, 10); end.writeUInt32LE(cd.length, 12); end.writeUInt32LE(off, 16);
  return Buffer.concat([...locals, cd, end]);
}
const B = "assets/minecraft/textures/block/", MAGENTA = [255, 0, 255, 255], CYAN = [0, 255, 255, 255];
const entries = [
  { name: B + "dirt.png", data: png(16, 16, MAGENTA) },                                  // deflated
  { name: B + "stone.png", data: png(16, 16, CYAN), store: true },                       // stored
  { name: B + "oak_leaves.png", data: png(16, 16, [200, 200, 200, 255]) },               // grey -> tinted when drawn
  { name: B + "water_still.png", data: png(16, 64, [128, 128, 128, 200]) },              // grey strip of 4 frames -> tinted
  { name: B + "short_grass.png", data: png(16, 16, [10, 200, 10, 255]) },                // newer name for the tuft
  { name: B + "sand.png", data: png(32, 32, MAGENTA) },                                  // wrong size: ignored
  { name: B + "oak_log.png", data: Buffer.from("<script>alert(1)</script> not a png") }, // not an image: ignored
  { name: B + "oak_planks.png", data: Buffer.alloc(40 * 1024 * 1024), lieSize: 900 },    // zip bomb behind a small declared size: ignored
  { name: B + "farmland.png", data: Buffer.alloc(8 * 1024 * 1024) },                     // honestly huge: ignored
  { name: "../../" + B + "poppy.png", data: png(16, 16, MAGENTA) },                      // path tricks: ignored
  { name: "assets/minecraft/textures/entity/dirt.png", data: png(16, 16, CYAN) },        // not a block texture: ignored
  ...Array.from({ length: 3000 }, (_, i) => ({ name: "filler/" + i + ".class", data: Buffer.from("x" + i), store: true })),
];
const dir = mkdtempSync(join(tmpdir(), "pack-")), good = join(dir, "synthetic-pack.zip"), junk = join(dir, "not-a-zip.jar"), empty = join(dir, "no-textures.zip");
writeFileSync(good, zip(entries)); writeFileSync(junk, Buffer.from("this is not an archive at all, just text".repeat(50))); writeFileSync(empty, zip([{ name: "readme.txt", data: Buffer.from("hi") }]));
const p = await launch({ width: 1280, height: 800 });
await p.goto("http://127.0.0.1:8765/?closed=1&loc=meadow");
await sleep(800);
const px = (expr) => p.eval(`Array.from(${expr}.getContext('2d').getImageData(4, 9, 1, 1).data).join()`);
const before = { dirt: await px("TEX.dirt[0]"), sand: await px("TEX.sand[0]"), log: await px("TEX.log[0]"), planks: await p.eval("getComputedStyle(document.documentElement).getPropertyValue('--tex-planks').length") };
const pick = async (file) => { const { root } = await p.send("DOM.getDocument"); const { nodeId } = await p.send("DOM.querySelector", { nodeId: root.nodeId, selector: "#packFile" }); await p.send("DOM.setFileInputFiles", { nodeId, files: [file] }); };
const note = () => p.eval("document.getElementById('packNote').textContent");
// count network traffic from here on: choosing a file must cause none
await p.eval("window.__net = performance.getEntriesByType('resource').length; 0");
await pick(junk); await sleep(500);
ok("rejects a file that is not an archive", /not a \.jar or \.zip/.test(await note()) && (await p.eval("userPackInfo")) === null, await note());
await pick(empty); await sleep(500);
ok("says so when the archive has no block textures", /No block textures/.test(await note()), await note());
await pick(good); await p.waitFor("userPackInfo && userPackInfo.count");
await sleep(500);
const info = await p.eval("userPackInfo"), after = { dirt: await px("TEX.dirt[0]"), stone: await px("TEX.stone[0]"), sand: await px("TEX.sand[0]"), log: await px("TEX.log[0]") };
ok("takes exactly the valid block textures", info.count === 5, JSON.stringify(info));
ok("deflated and stored entries both load", after.dirt === "255,0,255,255" && after.stone === "0,255,255,255", JSON.stringify(after));
ok("wrong size, non-image, zip bomb, huge and path-trick entries are ignored", after.sand === before.sand && after.log === before.log && (await p.eval("!userTextures.oak_planks && !userTextures.farmland && !userTextures.poppy")));
const leaf = (await px("TEX.leaf[0]")).split(",").map(Number), water = (await p.eval("Array.from(TEX.water[0].getContext('2d').getImageData(4, 9, 1, 1).data).join()")).split(",").map(Number);
ok("grey leaves and water are tinted when drawn", leaf[1] > leaf[0] + 20 && water[2] > water[0] + 40 && (await p.eval("TEX.water.length")) === 4, leaf + " / " + water);
ok("renamed tuft texture is found", (await px("TEX.tuft[0]")) === "10,200,10,255");
ok("status line and reset button show", /Using your own textures/.test(await note()) && !(await p.eval("document.getElementById('packReset').classList.contains('hide')")), await note());
ok("nothing was sent anywhere", (await p.eval("performance.getEntriesByType('resource').length - window.__net")) === 0);
await p.shot(join(process.argv[2] || dir, "own-textures.png"));
await p.goto("http://127.0.0.1:8765/?closed=1&loc=meadow"); await p.waitFor("userPackInfo && packLoaded"); await sleep(300);
ok("kept on this device across a reload", (await px("TEX.dirt[0]")) === "255,0,255,255" && (await p.eval("userPackInfo.count")) === 5);
await p.eval("document.getElementById('packReset').click(); 0"); await p.waitFor("!userPackInfo"); await sleep(600);
ok("reset returns to the built-in textures", (await px("TEX.dirt[0]")) === before.dirt && /Loads textures from your own copy/.test(await note()));
await p.goto("http://127.0.0.1:8765/?closed=1&loc=meadow"); await sleep(800);
ok("reset also clears what was stored", (await p.eval("userPackInfo")) === null && (await px("TEX.dirt[0]")) === before.dirt);
// where-is-the-file hint: exact paths per system, the viewer's own first, and a working copy button
const hint = await p.eval(`(async () => { const box = document.getElementById("packWhere"), os = [...box.querySelectorAll(".os")], paths = os.map((o) => o.querySelector(".path").value);
  let got = null; Object.defineProperty(navigator, "clipboard", { value: { writeText: async (v) => { got = v; } }, configurable: true });
  const b = os[0].querySelector(".copy"); b.click(); await new Promise((r) => setTimeout(r, 50));
  return { first: os[0].dataset.os, paths, got, label: b.textContent, text: box.textContent }; })()`);
ok("path hints for Mac, Windows and Linux, own system first", hint.first === "mac" && hint.paths.includes("~/Library/Application Support/minecraft/versions") && hint.paths.includes("%APPDATA%\\.minecraft\\versions") && hint.paths.includes("~/.minecraft/versions") && /\u2318\u21e7G/.test(hint.text) && hint.text.includes("<version>.jar"), JSON.stringify(hint.paths));
ok("copy button copies the path", hint.got === hint.paths[0] && hint.label === "COPIED", hint.got);
const errs = p.errors.filter((e) => !/api\/skin|404 \(Not Found\)/.test(e));
ok("no console errors", !errs.length, errs.join(" | "));
await p.close(); rmSync(dir, { recursive: true });
process.exit(failed ? 1 : 0);
