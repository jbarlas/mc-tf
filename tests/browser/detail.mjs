// The world map's textured zoom in a real (headless) browser, under the page's real
// Content-Security-Policy: nothing is fetched for it until the map is zoomed in, the canvas then
// shows exactly what mapdetail.js paints from the "which block" tile and the texture sheet, the
// map zooms in to 64 pixels a block, a friend sees what the owner sees, the Nether has it too,
// and a browser that cannot read the files keeps the colour map. At 1280x800 and at 390x844.
//
//   python3 scripts/preview.py 8813 --sample &         # the page with the cloud faked and a made-up world; needs numpy
//   node tests/browser/detail.mjs [port] [folder for screenshots]
//
// Always headless: the browser is started by design/v2-character/tests/cdp.mjs, which refuses to
// open a window. Any request to another host is failed before it leaves, and counted as a failure.
import { launch, sleep } from "../../design/v2-character/tests/cdp.mjs";
import { mkdirSync } from "node:fs";
import { join } from "node:path";

const PORT = +(process.argv[2] || 8813), SHOTS = process.argv[3] || "", BASE = "http://127.0.0.1:" + PORT;
const KEY = "friend-token", START = BASE + "/#k=" + KEY;
if (SHOTS) mkdirSync(SHOTS, { recursive: true });
let failed = 0, passed = 0;
const shots = [];
function ok(cond, what, detail) { if (cond) { passed++; } else { failed++; console.log("FAIL: " + what + (detail !== undefined ? "  -> " + JSON.stringify(detail) : "")); } }
const J = JSON.stringify;
const set = async (q) => { const r = await fetch(BASE + "/__preview?" + q, { redirect: "manual" }); if (r.status !== 303) throw new Error("the preview did not take " + q + ": " + r.status); };
const KNOWN = /^log: Failed to load resource: the server responded with a status of 404 \(Not Found\) http:\/\/127\.0\.0\.1:\d+\/api\/skin$/;
const SIZES = [{ name: "desktop", width: 1280, height: 800 }, { name: "phone", width: 390, height: 844, mobile: true, touch: true }];

async function open(size, who, before) {
  await set("reset=1"); await set("who=" + who);
  const page = await launch(size);
  const outside = [], asked = [];
  page.on((m) => {
    if (m.method !== "Fetch.requestPaused") return;
    const url = m.params.request.url;
    if (url.startsWith(BASE + "/") || url.startsWith("data:") || url === "about:blank") { asked.push(url.slice(BASE.length)); page.send("Fetch.continueRequest", { requestId: m.params.requestId }).catch(() => {}); }
    else { outside.push(url); page.send("Fetch.failRequest", { requestId: m.params.requestId, errorReason: "BlockedByClient" }).catch(() => {}); }
  });
  await page.send("Fetch.enable", { patterns: [{ urlPattern: "*" }] });
  if (before) await page.send("Page.addScriptToEvaluateOnNewDocument", { source: before });
  Object.assign(page, { outside, asked, phone: !!size.mobile, size: size.name, who });
  page.press = async (sel) => { const hit = await page.eval("(() => { const e = document.querySelector(" + J(sel) + "); if (!e || e.disabled) return false; e.click(); return true; })()"); await sleep(120); return hit; };
  const SUM = "(() => { const c = document.getElementById('mmCanvas'), d = c.getContext('2d').getImageData(0, 0, c.width, c.height).data; let h = 0; for (let i = 0; i < d.length; i += 4 * 53) h = (h * 31 + d[i] + d[i + 1] * 3 + d[i + 2] * 7) | 0; return h; })()";
  page.still = async () => { let last = null, same = 0; for (let n = 0; n < 90; n++) { await sleep(130); const now = await page.eval(SUM); if (now === last) { if (++same >= 2) return; } else same = 0; last = now; } throw new Error("the map never stopped changing"); };
  page.zoom = async (dir) => { ok(await page.press(dir > 0 ? "#mmIn" : "#mmOut"), page.size + ": the zoom button works"); page.v.s *= dir > 0 ? 2 : 0.5; await page.still(); };
  page.zoomTo = async (s) => { while (page.v.s > s) await page.zoom(-1); while (page.v.s < s) await page.zoom(1); };
  page.tiles = (dim) => page.asked.filter((u) => u.startsWith("/api/map/tile?d=" + dim + "&l=b&"));
  page.sheets = () => page.asked.filter((u) => u.startsWith("/static/textures/detail.png"));
  page.enter = async () => {
    await page.press("#mapBtn");
    await page.waitFor("document.getElementById('mapScreen').classList.contains('on') && !!document.querySelector('#mmGroups [data-layer=terrain]')");
    const map = JSON.parse(await page.eval("fetch('/api/map', { headers: { 'X-Key': " + J(KEY) + " } }).then((r) => r.text())")).map;
    page.map = map; page.v = { cx: map.spawn.x, cz: map.spawn.z, s: 1, dim: "over" };
    if (page.phone && await page.eval("document.getElementById('mm').classList.contains('menu-open')")) { await page.press("#mmMenuBtn"); await sleep(350); }
    await page.still();
  };
  // How much of the canvas is what mapdetail.js paints for the blocks there: of a grid of points,
  // {n: how many have a block, hit: how many of those are exactly the painted texel}. Markers and
  // labels are drawn over the map, so a few points miss. `fade` < 1 is not handled: 8 or closer only.
  // (What this check fetches for itself is not counted as asked by the page.)
  page.match = async (step = 23) => { const n = page.asked.length, r = await page.paintedAs(step); await sleep(60); page.asked.length = n; return r; };
  page.paintedAs = (step) => page.eval(`(async () => {
    const v = ${J(page.v)}, key = ${J(KEY)}, blocks = ${J(page.map.dims)}[v.dim].blocks;
    const get = (u, h) => fetch(u, h).then((r) => r.arrayBuffer());
    const sheet = await mapDetailSheet(await get("/static/textures/detail.png"));
    const box = document.getElementById("mmMap").getBoundingClientRect(), W = Math.round(box.width), H = Math.round(box.height);
    const c = document.getElementById("mmCanvas"), k = c.width / W, g = c.getContext("2d"), res = v.s > 8 ? 16 : 8, per = v.s / res;
    const sx = (x) => Math.round((x - v.cx) * v.s + W / 2), sz = (z) => Math.round((z - v.cz) * v.s + H / 2);
    const tiles = {}, chunks = {};
    let n = 0, hit = 0, names = new Set();
    for (let py = 9; py < H - 9; py += ${step}) for (let px = 9; px < W - 9; px += ${step}) {
      const wx = Math.floor(v.cx + (px - W / 2) / v.s), wz = Math.floor(v.cz + (py - H / 2) / v.s), gx = wx >> 4, gz = wz >> 4, tk = (gx >> 5) + "_" + (gz >> 5);
      if (blocks[tk] === undefined) continue;
      if (!tiles[tk]) { tiles[tk] = await mapDetailTile(await get("/api/map/tile?d=" + v.dim + "&l=b&x=" + (gx >> 5) + "&z=" + (gz >> 5) + "&v=" + blocks[tk], { headers: { "X-Key": key } })); tiles[tk].looks = mapDetailLooks(tiles[tk].names, sheet); }
      const ck = gx + "_" + gz; if (!(ck in chunks)) chunks[ck] = mapDetailPaint(tiles[tk], sheet, gx & 31, gz & 31, res);
      const d = chunks[ck]; if (!d) continue;
      const u = Math.floor((px - sx(gx * 16)) / per), w = Math.floor((py - sz(gz * 16)) / per);
      if (u < 0 || w < 0 || u >= 16 * res || w >= 16 * res) continue;
      const o = (w * 16 * res + u) * 4; if (!d[o + 3]) continue;
      const got = g.getImageData(Math.round(px * k), Math.round(py * k), 1, 1).data;
      n++; if (got[0] === d[o] && got[1] === d[o + 1] && got[2] === d[o + 2]) hit++;
      const cell = mapDetailCell(tiles[tk].px, wx & 511, wz & 511); names.add(tiles[tk].names[cell.top].n);
    }
    return { n, hit, names: names.size };
  })()`);
  page.snap = async (name) => { if (!SHOTS) return; const f = join(SHOTS, name + "-" + page.size + ".png"); await page.shot(f); shots.push(f); };
  page.done = async (what) => {
    const bad = page.errors.filter((e) => !KNOWN.test(e));
    ok(page.outside.length === 0, page.size + ", " + what + ": nothing was asked of another host", page.outside);
    ok(bad.length === 0, page.size + ", " + what + ": no errors or policy violations", bad);
    await page.close();
  };
  await page.goto(START, "typeof st !== 'undefined' && !!st");
  return page;
}

for (const size of SIZES) {
  const at = size.name;

  // 1. a friend: nothing is fetched until the map is zoomed in; then the canvas is the painted blocks
  {
    const page = await open(size, "friend");
    await page.enter();
    ok(Object.keys(page.map.dims.over.blocks || {}).length > 0, at + ": the map lists which-block tiles", page.map.dims.over);
    await page.zoomTo(4);
    ok(page.tiles("over").length === 0 && page.sheets().length === 0, at + ": at 4 pixels a block nothing of the textured zoom is fetched", [page.tiles("over"), page.sheets()]);
    await page.snap("zoom-04-colour");
    await page.zoomTo(8);
    ok(page.sheets().length === 1 && /^\/static\/textures\/detail\.png\?v=[0-9a-f]{10}$/.test(page.sheets()[0]), at + ": at 8 the sheet is fetched once, by its content's address", page.sheets());
    const want = new Set(page.tiles("over")).size;
    ok(want >= 1 && want <= 4 && page.tiles("over").length === want, at + ": and one which-block tile for each region on screen, once", page.tiles("over"));
    let m = await page.match();
    ok(m.n > 300 && m.hit / m.n > 0.93 && m.names > 8, at + ": at 8 the canvas is the textures (every other texel)", m);
    await page.snap("zoom-08-textures");
    await page.zoomTo(16);
    m = await page.match();
    ok(m.n > 300 && m.hit / m.n > 0.93 && m.names > 4, at + ": at 16 every texel is a screen pixel", m);
    await page.snap("zoom-16-textures");
    ok(await page.eval("document.getElementById('mmIn').disabled") === false, at + ": 16 is no longer the closest");
    await page.zoomTo(64);
    m = await page.match(17);
    ok(m.n > 300 && m.hit / m.n > 0.9, at + ": at 64 a texel is 4 screen pixels", m);
    ok(await page.eval("document.getElementById('mmIn').disabled") === true, at + ": 64 pixels a block is the closest");
    await page.snap("zoom-64-textures");
    const n0 = page.tiles("over").length;
    await page.zoomTo(16); await page.zoomTo(64);
    ok(page.tiles("over").length === n0 && page.sheets().length === 1, at + ": zooming out and in again fetches nothing twice", [n0, page.tiles("over").length]);
    // the Nether too
    await page.zoomTo(16);
    ok(await page.press("#mmDims [role=tab]:nth-child(2)"), at + ": the Nether tab");
    await sleep(300); await page.still();
    const nv = await page.eval("(() => { const t = document.querySelector('#mmDims [aria-selected=true]'); return t ? t.textContent : null; })()");
    ok(/nether/i.test(nv || ""), at + ": the Nether is shown", nv);
    const s = await page.eval("document.getElementById('mmIn').disabled");
    if (!page.tiles("nether").length) { for (let i = 0; i < 6 && !(await page.eval("document.getElementById('mmIn').disabled")); i++) { await page.press("#mmIn"); await page.still(); if (page.tiles("nether").length) break; } }
    ok(page.tiles("nether").length >= 1, at + ": the Nether has its which-block tiles too", [s, page.tiles("nether")]);
    await page.snap("zoom-nether-textures");
    await page.done("friend");
  }

  // 2. the owner is sent and shown the same
  {
    const page = await open(size, "owner");
    await page.enter(); await page.zoomTo(16);
    const m = await page.match();
    ok(m.n > 300 && m.hit / m.n > 0.9, at + ", owner: the same textures", m);
    await page.done("owner");
  }

  // 3. a browser that cannot unpack the files: the colour map at every zoom, and no error
  {
    const page = await open(size, "friend", "delete window.DecompressionStream;");
    await page.enter();
    ok(await page.eval("typeof DecompressionStream") === "undefined", at + ": (this browser has no DecompressionStream)");
    await page.zoomTo(16);
    ok(page.tiles("over").length === 0 && page.sheets().length === 0, at + ": without it nothing is fetched", [page.tiles("over"), page.sheets()]);
    const flat = await page.eval("(() => { const c = document.getElementById('mmCanvas'), g = c.getContext('2d'), k = c.width / c.clientWidth, seen = new Set(); for (let y = 200; y < 216; y++) for (let x = 100; x < 116; x++) seen.add(String(g.getImageData(Math.round(x * k), Math.round(y * k), 1, 1).data)); return seen.size; })()");
    ok(flat <= 4, at + ": the map is the colour map (a block is one colour)", flat);
    await page.snap("zoom-16-colour-before");
    await page.zoomTo(64);
    ok(await page.eval("document.getElementById('mmIn').disabled") === true, at + ": it still zooms to 64");
    await page.done("no DecompressionStream");
  }
}

await set("reset=1");
if (SHOTS) console.log(shots.length + " screenshots in " + SHOTS);
console.log(failed ? `${failed} FAILED, ${passed} passed` : `all ${passed} checks passed`);
process.exit(failed ? 1 : 0);
