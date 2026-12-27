// Waypoint icons and display in a real (headless) browser, under the page's real
// Content-Security-Policy: the Layers filters, how a waypoint is drawn at each zoom, the card and
// its Icon and Display boxes, Drop pin with its surface Y, what a friend gets, and the owner's
// preset editor. Each part runs at 1280x800 and at 390x844 (a phone, touch).
//
//   python3 scripts/preview.py 8807 &                  # the page with the cloud faked; nothing leaves this machine
//   node tests/browser/waypoints.mjs [port] [folder for screenshots]
//
// The preview is one person at a time (its switches are global), so run nothing else against the
// same port meanwhile. Every part starts with "Reset everything", so parts do not depend on each
// other and the run can be repeated; the run ends with one more, so anything changed by hand in
// that preview is gone afterwards.
//
// Always headless: the browser is started by design/v2-character/tests/cdp.mjs, which refuses to
// open a window (see design/v2-character/tests/README.md). Any request to another host is failed
// before it leaves, and counted as a test failure.
import { launch, sleep } from "../../design/v2-character/tests/cdp.mjs";
import { mkdirSync } from "node:fs";
import { join } from "node:path";

const PORT = +(process.argv[2] || 8807), SHOTS = process.argv[3] || "", BASE = "http://127.0.0.1:" + PORT;
const KEY = "friend-token", START = BASE + "/#k=" + KEY;
if (SHOTS) mkdirSync(SHOTS, { recursive: true });
let failed = 0, passed = 0;
const shots = [];
function ok(cond, what, detail) { if (cond) { passed++; } else { failed++; console.log("FAIL: " + what + (detail !== undefined ? "  -> " + JSON.stringify(detail) : "")); } }
const J = JSON.stringify;
// The preview's switches (/__preview): plain GETs that answer with a redirect.
const set = async (q) => { const r = await fetch(BASE + "/__preview?" + q, { redirect: "manual" }); if (r.status !== 303) throw new Error("the preview did not take " + q + ": " + r.status); };
// The one message the preview is known to log: it has no skins to give (POST /api/skin is a 404 there).
const KNOWN = /^log: Failed to load resource: the server responded with a status of 404 \(Not Found\) http:\/\/127\.0\.0\.1:\d+\/api\/skin$/;
const SIZES = [{ name: "desktop", width: 1280, height: 800 }, { name: "phone", width: 390, height: 844, mobile: true, touch: true }];
const rgb = (hex) => [1, 3, 5].map((i) => parseInt(hex.slice(i, i + 2), 16));
const same = (a, b) => a[0] === b[0] && a[1] === b[1] && a[2] === b[2];
const dark = (p) => Math.max(p[0], p[1], p[2]) < 70, white = (p) => Math.min(p[0], p[1], p[2]) > 200;

// Where the map opens: centred on world spawn, one pixel a block (maptools.js, mapCenter).
const SPAWN = { cx: 8, cz: -24, s: 1 };

async function open(size, who, extra) {
  await set("reset=1"); await set("who=" + who); if (extra) await set(extra);
  const page = await launch(size);
  const outside = [];
  // Nothing may leave this machine: every request that is not for the preview is failed here.
  page.on((m) => {
    if (m.method !== "Fetch.requestPaused") return;
    const url = m.params.request.url;
    if (url.startsWith(BASE + "/") || url.startsWith("data:") || url === "about:blank") page.send("Fetch.continueRequest", { requestId: m.params.requestId }).catch(() => {});
    else { outside.push(url); page.send("Fetch.failRequest", { requestId: m.params.requestId, errorReason: "BlockedByClient" }).catch(() => {}); }
  });
  await page.send("Fetch.enable", { patterns: [{ urlPattern: "*" }] });
  // The map's tiles on their way: a tile not yet arrived is dark fog on the canvas, which reads as
  // a name's dark band where there is none. page.still waits for every one; a tile that fails is
  // a failure of its own (the page tries it again only 20 s later).
  const tilesOut = new Set(), tilesBad = [];
  page.on((m) => {
    if (m.method === "Network.requestWillBeSent" && m.params.request.url.startsWith(BASE + "/api/map/tile?")) tilesOut.add(m.params.requestId);
    else if (m.method === "Network.loadingFinished" && tilesOut.has(m.params.requestId)) tilesOut.delete(m.params.requestId);
    else if (m.method === "Network.loadingFailed" && tilesOut.has(m.params.requestId)) { tilesOut.delete(m.params.requestId); tilesBad.push(m.params.errorText); }
    else if (m.method === "Network.responseReceived" && tilesOut.has(m.params.requestId) && m.params.response.status !== 200) tilesBad.push(m.params.response.status + " " + m.params.response.url);
  });
  await page.send("Network.enable");
  // The chat panel starts open for the owner and a moderator and would lie over the map: these tests are about the map.
  await page.send("Page.addScriptToEvaluateOnNewDocument", { source: "try { localStorage.setItem('mc-chat-open', '0'); } catch (e) { /* no storage */ }" });
  Object.assign(page, { outside, phone: !!size.mobile, size: size.name, v: Object.assign({}, SPAWN) });
  // A request this test makes on purpose to be refused is logged by the browser too: named here before it is made.
  page.refusals = [];
  page.refused = (status, path) => page.refusals.push("log: Failed to load resource: the server responded with a status of " + status + " http://127.0.0.1:" + PORT + path);
  page.unexpected = () => page.errors.filter((e) => !KNOWN.test(e) && !page.refusals.includes(e));
  page.q = (sel, what = "textContent") => page.eval("(() => { const e = document.querySelector(" + J(sel) + "); return e ? e." + what + " : null; })()");
  page.press = async (sel) => { const hit = await page.eval("(() => { const e = document.querySelector(" + J(sel) + "); if (!e || e.disabled) return false; e.click(); return true; })()"); await sleep(120); return hit; };
  // A value put in a box the way a person does: the box's own event follows.
  page.put = async (sel, value, event) => { await page.eval("(() => { const e = document.querySelector(" + J(sel) + "); e.value = " + J(value) + "; e.dispatchEvent(new Event(" + J(event) + ", { bubbles: true })); })()"); await sleep(120); };
  page.shown = (sel) => page.eval("(() => { const e = document.querySelector(" + J(sel) + "); return !!e && getComputedStyle(e).display !== 'none' && getComputedStyle(e).visibility !== 'hidden' && e.getClientRects().length > 0; })()");
  // The canvas: wait until it has stopped changing (tiles arrive one by one), then read pixels.
  const SUM = "(() => { const c = document.getElementById('mmCanvas'), d = c.getContext('2d').getImageData(0, 0, c.width, c.height).data; let h = 0; for (let i = 0; i < d.length; i += 4 * 53) h = (h * 31 + d[i] + d[i + 1] * 3 + d[i + 2] * 7) | 0; return h; })()";
  // Every tile asked for has arrived, and two looks 130 ms apart see the same picture.
  page.still = async () => { let last = null; for (let n = 0; n < 100; n++) { await sleep(130); const now = tilesOut.size ? null : await page.eval(SUM); if (now !== null && now === last) return; last = now; } throw new Error("the map never stopped changing (" + tilesOut.size + " tiles still on their way)"); };
  // Pixels at points given in CSS pixels from the canvas's corner: [[r, g, b], ...].
  page.pixels = (points) => page.eval("(() => { const c = document.getElementById('mmCanvas'), k = c.width / c.clientWidth, g = c.getContext('2d'); return " + J(points) + ".map(([x, y]) => Array.from(g.getImageData(Math.round(x * k), Math.round(y * k), 1, 1).data).slice(0, 3)); })()");
  // Where a block is: on the canvas (x, y) and on the screen (sx, sy), as map.js works it out.
  page.spot = async (x, z) => {
    const r = await page.eval("(() => { const r = document.getElementById('mmMap').getBoundingClientRect(); return [r.left, r.top, Math.round(r.width), Math.round(r.height)]; })()");
    const px = Math.round((x - page.v.cx) * page.v.s + r[2] / 2), py = Math.round((z - page.v.cz) * page.v.s + r[3] / 2);
    return { x: px, y: py, sx: r[0] + px, sy: r[1] + py, w: r[2], h: r[3] };
  };
  // A click on the map, or a tap on a phone, at a block.
  page.poke = async (x, z) => {
    const p = await page.spot(x, z);
    if (p.x < 4 || p.y < 4 || p.x > p.w - 4 || p.y > p.h - 4) throw new Error("block " + x + ", " + z + " is not on the screen at this zoom (" + page.size + ")");
    if (page.phone) { await page.touch("touchStart", [[p.sx, p.sy]]); await sleep(40); await page.touch("touchEnd", []); }
    else { await page.mouse("mouseMoved", p.sx, p.sy); await page.click(p.sx, p.sy); }
    await sleep(350);
  };
  // The pointer off to a corner, so nothing is "pointed at" (that would name it).
  page.away = async () => { if (!page.phone) { const p = await page.spot(page.v.cx, page.v.cz); await page.mouse("mouseMoved", p.sx - p.x + 3, p.sy + p.y - 3); await sleep(150); } };
  page.zoom = async (dir) => { ok(await page.press(dir > 0 ? "#mmIn" : "#mmOut"), page.size + ": the zoom button works"); page.v.s = Math.max(0.125, Math.min(64, page.v.s * (dir > 0 ? 2 : 0.5))); await page.still(); };
  page.zoomTo = async (s) => { while (page.v.s > s) await page.zoom(-1); while (page.v.s < s) await page.zoom(1); };
  // The phone's Layers sheet, open or closed (a tap on the map with it open only closes it).
  page.sheet = async (want) => {
    if (!page.phone) return;
    if (await page.eval("document.getElementById('mm').classList.contains('menu-open')") !== want) { await page.press("#mmMenuBtn"); await sleep(350); }
  };
  page.card = () => page.eval("(() => { const b = document.getElementById('mmPop'); if (b.classList.contains('hide') || !b.firstChild) return null; const t = b.querySelector('b'); "
    + "const r = b.getBoundingClientRect(), m = document.getElementById('mmMap').getBoundingClientRect(); "
    + "return { name: t ? t.textContent : null, kids: t ? t.children.length : -1, nodes: t ? Array.from(t.childNodes).map((n) => n.nodeType) : [], "
    + "lines: Array.from(b.querySelectorAll('p')).map((p) => p.textContent).filter(Boolean), selects: Array.from(b.querySelectorAll('select')).map((s) => s.id), "
    + "remove: !!document.getElementById('mmPopRemove'), label: b.getAttribute('aria-label'), text: b.innerText, markup: b.querySelectorAll('b b, b i, b img, p img, script').length, "
    + "inside: r.left >= m.left - 1 && r.top >= m.top - 1 && r.right <= m.right + 1 && r.bottom <= m.bottom + 1 && r.right <= innerWidth && r.bottom <= innerHeight }; })()");
  // The Layers menu as it stands: the Waypoints row's count, Prominent only, By icon, By player.
  page.menu = () => page.eval("(() => { const g = document.getElementById('mmGroups'), n = (e) => e ? e.querySelector('.mm-rn').textContent : null, row = (e) => ({ id: e.dataset.wicon || e.dataset.maker, label: e.querySelector('.mm-rl').textContent, n: +n(e), on: e.getAttribute('aria-checked') === 'true', pic: !!e.querySelector('canvas') }); "
    + "const prom = g.querySelector('[data-prom]'), head = (k) => { const h = g.querySelector('[data-sub=' + k + ']'); return h ? h.textContent : null; }; "
    + "return { all: n(g.querySelector('[data-layer=waypoints]')), prom: prom ? { label: prom.querySelector('.mm-rl').textContent, n: +n(prom), on: prom.getAttribute('aria-checked') === 'true' } : null, "
    + "iconHead: head('icon'), makerHead: head('maker'), icons: Array.from(g.querySelectorAll('[data-wicon]')).map(row), makers: Array.from(g.querySelectorAll('[data-maker]')).map(row) }; })()");
  // What the server sends this visitor, asked the way the page asks.
  page.sent = () => page.eval("fetch('/api/map/waypoints', { headers: { 'X-Key': " + J(KEY) + " } }).then((r) => r.text())");
  // The chat panel opens by itself for the owner and moderators (chat.js, chatOpenAtFirst) and
  // stands over the bottom right of the map, where some of the places looked at here are: it is
  // closed with its X, as a person does, and the browser remembers that for page.again.
  page.load = async () => {
    await page.goto(START, "typeof st !== 'undefined' && !!st");
    if (await page.shown("#chatPanel")) { await page.press("#chatClose"); ok(!(await page.shown("#chatPanel")), page.size + ": the chat panel closes, out of the map's way"); }
  };
  page.enter = async () => {
    await page.press("#mapBtn");
    await page.waitFor("document.getElementById('mapScreen').classList.contains('on') && !!document.querySelector('#mmGroups [data-prom]') && +document.querySelector('#mmGroups [data-layer=waypoints] .mm-rn').textContent > 0");   // the waypoints have arrived
    page.v = Object.assign({}, SPAWN);
    await page.sheet(false); await page.still();
  };
  // The page again from nothing, as after closing the tab's page and coming back (this device's storage stays).
  page.again = async () => { await page.send("Page.navigate", { url: "about:blank" }); await sleep(150); await page.load(); await page.enter(); };
  page.snap = async (name) => { if (!SHOTS) return; const f = join(SHOTS, name + "-" + page.size + ".png"); await page.shot(f); shots.push(f); };
  page.done = async (what) => {
    ok(page.outside.length === 0, page.size + ", " + what + ": nothing was asked of another host", page.outside);
    ok(tilesBad.length === 0, page.size + ", " + what + ": every tile of the map arrived", tilesBad);
    ok(page.unexpected().length === 0, page.size + ", " + what + ": no errors or policy violations", page.unexpected());
    await page.close();
  };
  await page.load();
  return page;
}

// A card's name is one text node: whatever a name holds, it is never markup.
function plain(c, name, what) {
  ok(!!c && c.name === name && c.kids === 0 && J(c.nodes) === "[3]" && c.markup === 0, what + ": the name is one text node", c && { name: c.name, kids: c.kids, nodes: c.nodes });
}
// A waypoint's icon: its 7x7 picture, `px` screen pixels a cell, in a dark box whose corner is at
// (x - half, y - half), with a frame `thin` pixels thick in its colour and a dark edge one pixel
// outside that. How many of the places looked at are not what they should be.
async function bitmapMisses(page, p, rows, px, half, col, thin = 1) {
  const pts = [], want = [], x0 = p.x - half, y0 = p.y - half, size = 9 * px;
  rows.forEach((row, j) => { for (let i = 0; i < 7; i++) { pts.push([x0 + (i + 1) * px, y0 + (j + 1) * px]); want.push(row[i] === "#" ? col : [0, 0, 0]); } });
  const got = await page.pixels(pts);
  const frame = await page.pixels([[x0, y0], [x0 + size - 1, y0 + size - 1], [x0 + thin - 1, y0 + 4 * px], [x0 + 4 * px, y0 + size - thin]]);
  const inside = await page.pixels([[x0 + thin, y0 + thin]]), edge = await page.pixels([[x0 - 1, y0 + 4 * px], [x0 + 4 * px, y0 + size]]);
  return got.filter((g, i) => !same(g, want[i])).length + frame.filter((c) => !same(c, col)).length + inside.filter((c) => !same(c, [0, 0, 0])).length + edge.filter((c) => !dark(c)).length;
}
// The row of pixels just inside the top of where a name's dark band is, and the rows its letters are in.
// `wide`: how far each side of the middle to look for letters (narrow where a neighbour's name is close).
async function band(page, p, half, wide = 28) {
  const edge = [], words = [];
  if (p.x < 40 || p.x > p.w - 40 || p.y < 40 || p.y + half + 20 > p.h) throw new Error("that place is too near the edge of the map to look under it (" + page.size + ")");
  for (let dx = -6; dx <= 6; dx++) edge.push([p.x + dx, p.y + half + 5]);
  for (let dy = 7; dy <= 15; dy++) for (let dx = -wide; dx <= wide; dx++) words.push([p.x + dx, p.y + half + dy]);
  const a = await page.pixels(edge), b = await page.pixels(words);
  return { dark: a.filter(dark).length / a.length, letters: b.filter(white).length };
}

for (const size of SIZES) {
  const at = size.name;

  // ------------------------------------------------------------ 1. the owner's Layers menu and filters
  {
    const page = await open(size, "owner");
    await page.enter();
    const sent = JSON.parse(await page.sent()), over = sent.waypoints.filter((w) => w.dim === "overworld");
    const ICONS = await page.eval("MAP_WP_ICON_IDS"), count = (icon) => over.filter((w) => w.icon === icon).length;
    await page.sheet(true);
    let m = await page.menu();
    ok(m.all === String(over.length) && over.length === 27, at + ": the Waypoints row counts this dimension's", [m.all, over.length]);
    ok(m.prom && m.prom.label === "Prominent only" && m.prom.on === false && m.prom.n === over.filter((w) => w.display === "prominent").length && m.prom.n === 7, at + ": Prominent only, off, with how many there are", m.prom);
    ok(/By icon/.test(m.iconHead) && !/off/.test(m.iconHead), at + ": a By icon list", m.iconHead);
    ok(J(m.icons.map((r) => r.id)) === J(ICONS) && ICONS.length === 14, at + ": By icon lists the 14 icons in the set's order", m.icons.map((r) => r.id));
    ok(m.icons.every((r) => r.n === count(r.id) && r.n > 0 && r.on && r.pic && r.label === r.id[0].toUpperCase() + r.id.slice(1)), at + ": each with its picture, its name and its count", m.icons);
    ok(/By player/.test(m.makerHead) && J(m.makers.map((r) => r.label)) === J(["BlockFan_42", "OwnerName", "pixel_pal", "a moderator"]), at + ": a By player list", [m.makerHead, m.makers.map((r) => r.label)]);
    ok(m.makers.every((r) => r.on && /^\d+$/.test(r.id)) && m.makers.reduce((n, r) => n + r.n, 0) === over.length, at + ": everyone on, counted, and no name in a row's attribute", m.makers);
    ok(await page.eval("Array.from(document.querySelectorAll('#mmGroups [data-prom], #mmGroups [data-sub], #mmGroups [data-wicon], #mmGroups [data-maker]')).every((e) => { const r = e.getBoundingClientRect(); return r.width > 40 && r.left >= 0 && r.right <= innerWidth && e.scrollWidth <= e.clientWidth + 1; })"), at + ": every row of the filters fits the width of the screen");
    await page.snap("1-owner-layers");

    // Prominent only: a normal waypoint is gone from the map, a prominent one stays.
    const POND = [40, 260], LOOKOUT = [-60, 60], pal = rgb(await page.eval("mapMakerColour('pixel_pal')"));
    await page.sheet(false); await page.away(); await page.still();
    const near = async (xz) => { const p = await page.spot(xz[0], xz[1]), pts = []; for (let dy = -9; dy <= 8; dy++) for (let dx = -9; dx <= 8; dx++) pts.push([p.x + dx, p.y + dy]); return (await page.pixels(pts)).filter((c) => same(c, pal)).length; };
    ok(await near(POND) > 20, at + ": the Pond's icon is drawn in its maker's colour", await near(POND));
    await page.poke(...POND);
    plain(await page.card(), "Pond", at + ": a normal waypoint's card");
    await page.press("#mmPopClose");
    ok(await page.card() === null, at + ": Close puts the card away");
    await page.sheet(true); await page.press("#mmGroups [data-prom]"); m = await page.menu();
    ok(m.prom.on === true && m.prom.n === 7 && m.all === "27", at + ": Prominent only is on (the counts still say what exists)", [m.prom, m.all]);
    await page.snap("1-owner-prominent-only");
    await page.sheet(false); await page.away(); await page.still();
    ok(await near(POND) === 0, at + ": the Pond is not drawn any more", await near(POND));
    await page.poke(...POND);
    ok(await page.card() === null, at + ": and its card no longer opens where it was", await page.card());
    await page.poke(...LOOKOUT);
    plain(await page.card(), "Lookout", at + ": a prominent one still opens");
    await page.press("#mmPopClose");
    await page.snap("1-owner-prominent-only-map");
    await page.sheet(true); await page.press("#mmGroups [data-prom]"); m = await page.menu();
    ok(m.prom.on === false, at + ": Prominent only off again", m.prom);

    // An icon off and on.
    await page.press("#mmGroups [data-wicon=fish]"); m = await page.menu();
    ok(m.icons.find((r) => r.id === "fish").on === false && /By icon.*1 off/.test(m.iconHead) && m.icons.length === 14, at + ": the fish icon is off, still listed, and the list says 1 off", [m.iconHead, m.icons.find((r) => r.id === "fish")]);
    await page.sheet(false); await page.away(); await page.still();
    ok(await near(POND) === 0, at + ": fish off: the Pond is not drawn");
    await page.poke(...POND);
    ok(await page.card() === null, at + ": fish off: no card where the Pond was", await page.card());
    await page.sheet(true); await page.press("#mmGroups [data-wicon=fish]"); m = await page.menu();
    ok(m.icons.find((r) => r.id === "fish").on === true && !/off/.test(m.iconHead), at + ": the fish icon is on again", m.iconHead);
    await page.sheet(false); await page.away(); await page.still();
    ok(await near(POND) > 20, at + ": and the Pond is back");
    await page.poke(...POND);
    plain(await page.card(), "Pond", at + ": and so is its card");
    await page.press("#mmPopClose");

    // What is remembered: Prominent only and the icons switched off (on this device); never the players.
    await page.sheet(true);
    await page.press("#mmGroups [data-prom]"); await page.press("#mmGroups [data-wicon=skull]"); await page.press("#mmGroups [data-wicon=gem]");
    const who = (await page.menu()).makers.findIndex((r) => r.label === "BlockFan_42");
    await page.press("#mmGroups [data-maker='" + who + "']"); m = await page.menu();
    ok(m.makers[who].on === false && /By player.*1 off/.test(m.makerHead), at + ": a player switched off", [m.makerHead, m.makers[who]]);
    const kept = await page.eval("localStorage.getItem('mc-map')");
    ok(JSON.parse(kept).prom === true && J(JSON.parse(kept).icons) === J(["skull", "gem"]), at + ": this device keeps Prominent only and the icons", kept);
    ok(!/BlockFan_42|OwnerName|pixel_pal|n:|maker/i.test(kept.replace('"maker":true', "")), at + ": and no name of anyone", kept);
    await page.again();
    m = await page.menu();
    ok(m.prom.on === true, at + ": after coming back, Prominent only is still on", m.prom);
    ok(J(m.icons.filter((r) => !r.on).map((r) => r.id)) === J(["skull", "gem"]) && /By icon.*2 off/.test(m.iconHead), at + ": and the same icons are off", [m.iconHead, m.icons.filter((r) => !r.on)]);
    ok(m.makers.length === 4 && m.makers.every((r) => r.on) && !/off/.test(m.makerHead), at + ": and every player is on again", m.makers);
    await page.done("owner filters");
  }

  // ------------------------------------------------------------ 2. how a waypoint is drawn at each zoom
  {
    const page = await open(size, "owner");
    await page.enter(); await page.away();
    const BITS = await page.eval("MAP_WP_ICONS"), POND = [40, 260], LOOKOUT = [-60, 60];
    const pal = rgb(await page.eval("mapMakerColour('pixel_pal')")), fan = rgb(await page.eval("mapMakerColour('BlockFan_42')"));
    const big = page.phone ? 2 : 3, bigHalf = Math.ceil(big * 4.5), bigFrame = 1;      // a prominent icon is a size smaller on a phone
    const SPOT = [60, 120];                                                    // "meeting spot": a normal pin near the middle
    const star = (p) => bitmapMisses(page, p, BITS.star, big, bigHalf, fan, bigFrame);

    // 1 pixel a block: a normal one is an icon with a thin frame and no name; a prominent one is large and named
    let p = await page.spot(...POND), b = await band(page, p, 9);
    ok(await bitmapMisses(page, p, BITS.fish, 2, 9, pal) === 0, at + ", zoom 1: the Pond is its fish icon in a one-pixel frame with a dark edge", await bitmapMisses(page, p, BITS.fish, 2, 9, pal));
    ok(b.dark < 0.3 && b.letters === 0, at + ", zoom 1: and has no name under it", b);
    p = await page.spot(...LOOKOUT); b = await band(page, p, bigHalf);
    ok(await star(p) === 0, at + ", zoom 1: the Lookout (prominent) is a large star in a thin frame", await star(p));
    ok(b.dark === 1 && b.letters > 20, at + ", zoom 1: with its name on a dark band under it", b);
    await page.snap("2-zoom-1");

    // 2 pixels a block: a normal one is named
    await page.zoom(1); await page.away(); await page.still();
    b = await band(page, await page.spot(...SPOT), 9);
    ok(b.dark === 1 && b.letters > 20, at + ", zoom 2: a normal one has its name on a dark band under it", b);
    b = await band(page, await page.spot(...LOOKOUT), bigHalf);
    ok(b.dark >= 0.8 && b.letters > 20, at + ", zoom 2: the Lookout has its name", b);
    await page.snap("2-zoom-2");

    // 2 blocks a pixel: a normal one is still a dot (icons come when there is room for them)
    await page.zoomTo(0.5); await page.away(); await page.still();
    p = await page.spot(...POND);
    const core = [], rim = []; for (let dy = -3; dy <= 2; dy++) for (let dx = -3; dx <= 2; dx++) core.push([p.x + dx, p.y + dy]);
    for (let d = -4; d <= 3; d++) rim.push([p.x + d, p.y - 4], [p.x + d, p.y + 3], [p.x - 4, p.y + d], [p.x + 3, p.y + d]);       // a one-pixel dark edge
    const inCore = (await page.pixels(core)).filter((c) => same(c, pal)).length, onRim = (await page.pixels(rim)).filter(dark).length;
    ok(inCore === 36 && onRim === rim.length, at + ", zoom 0.5: the Pond is a small dot of its maker's colour with a thin dark edge", [inCore, onRim, rim.length]);
    ok(await bitmapMisses(page, p, BITS.fish, 2, 9, pal) > 5, at + ", zoom 0.5: not an icon");
    b = await band(page, p, 4, 5);
    ok(b.dark < 0.3 && b.letters === 0, at + ", zoom 0.5: and has no name", b);
    p = await page.spot(...LOOKOUT); b = await band(page, p, bigHalf);
    ok(await star(p) === 0 && b.dark >= 0.8 && b.letters > 20, at + ", zoom 0.5: the Lookout is as large, and has its name", [await star(p), b]);
    await page.snap("2-zoom-0.5");

    // Further out the prominent ones crowd each other: every one keeps its large icon, and a name
    // with no room is moved or left out (mapDeclutter), so nothing lies over anything else.
    const names = "(() => { const c = document.getElementById('mmCanvas'), k = c.width / c.clientWidth, d = c.getContext('2d').getImageData(0, 0, c.width, c.height).data; let n = 0; for (let i = 0; i < d.length; i += 4) if (d[i] > 250 && d[i + 1] > 250 && d[i + 2] > 250) n++; return n / (k * k); })()";
    for (const far of [0.25, 0.125]) {
      await page.zoomTo(far); await page.away(); await page.still();
      ok(await star(await page.spot(...LOOKOUT)) <= 6, at + ", zoom " + far + ": the Lookout is still a large star", await star(await page.spot(...LOOKOUT)));
      ok(await page.eval(names) > 60, at + ", zoom " + far + ": some prominent names are drawn", await page.eval(names));
      await page.snap("2-zoom-" + far);
    }
    ok(await page.eval("document.getElementById('mmIn').disabled === false && document.getElementById('mmOut').disabled === true"), at + ": that is as far out as it goes");

    // Measuring is a mode: nothing is measured until Measure is pressed. Then, from "A point I
    // click": a start alone shows a sign with an X; the start again takes the measurement away,
    // and the X or Escape end measuring. Taps on a phone.
    await page.zoomTo(1); await page.away(); await page.still();
    if (page.phone) await page.sheet(true);
    await page.put("#mmFrom", "point", "change");
    if (page.phone) await page.sheet(false);
    const A = [-150, -60], Z = [-150, 20];                                  // two places with nothing on them
    const sign = () => page.eval("(() => { const e = document.getElementById('mmMeasure'); return e.classList.contains('hide') ? null : [document.getElementById('mmMTitle').textContent, document.getElementById('mmMRoute').textContent]; })()");
    const startDrawn = async () => same((await page.pixels([[(await page.spot(...A)).x, (await page.spot(...A)).y]]))[0], [255, 255, 160]);
    const measuring = () => page.q("#mmMeasBtn", "getAttribute('aria-pressed')");
    const hint = () => page.eval("(() => { const e = document.getElementById('mmMeasHint'); return e.classList.contains('hide') ? null : e.textContent; })()");
    const measure = async () => { await page.press("#mmMeasBtn"); await sleep(200); };
    ok(await sign() === null && await measuring() === "false" && await hint() === null, at + ", measure: nothing is up before the first click");
    await page.poke(...A);
    ok(await sign() === null && !(await startDrawn()) && await measuring() === "false", at + ", measure: a click on the map measures nothing until Measure is pressed", await sign());
    await measure();
    ok(await measuring() === "true" && await hint() === (page.phone ? "Tap two points \u00b7 Measure again to finish" : "Click two points \u00b7 Esc to finish"), at + ", measure: the button is pressed in and a hint says what to do", [await measuring(), await hint()]);
    await page.snap("8-measure-on");
    await page.poke(...A);
    ok(await hint() === null, at + ", measure: the hint makes way for the sign", await hint());
    ok(J(await sign()) === J(["Start set", (page.phone ? "Tap" : "Click") + " where to measure to"]) && await startDrawn(), at + ", measure: the first click sets the start and says so", await sign());
    ok(await page.eval("(() => { const b = document.getElementById('mmMClear').getBoundingClientRect(), hit = document.elementFromPoint(b.left + b.width / 2, b.top + b.height / 2); return hit && hit.id === 'mmMClear' && b.width >= 20 && b.left >= 0 && b.right <= innerWidth; })()"), at + ", measure: the sign has an X that can be pressed");
    await page.poke(...A);
    ok(await sign() === null && !(await startDrawn()), at + ", measure: the start point again takes it away", await sign());
    await page.poke(...A); await page.poke(...Z);
    ok((await sign() || [""])[0].startsWith("80 blocks"), at + ", measure: a second click measures", await sign());
    await page.press("#mmMClear");
    ok(await sign() === null && !(await startDrawn()) && await measuring() === "false" && await hint() === null, at + ", measure: the X clears the measurement and its start, and ends measuring", [await sign(), await measuring()]);
    await page.poke(...A);
    ok(await sign() === null && !(await startDrawn()), at + ", measure: and the next click measures nothing", await sign());
    await measure(); await page.poke(...A);
    ok((await sign() || [""])[0] === "Start set", at + ", measure: pressed again, the next click starts again", await sign());
    await page.eval("document.getElementById('mmCanvas').dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true, cancelable: true }))"); await sleep(200);
    ok(await sign() === null && !(await startDrawn()) && await page.eval("document.getElementById('mm').classList.contains('on') || getComputedStyle(document.getElementById('mm')).display !== 'none'"), at + ", measure: Escape cancels it and the map stays open", await sign());
    ok(await measuring() === "false", at + ", measure: and Escape ends measuring", await measuring());
    await measure(); await page.poke(...A); await page.poke(...Z);
    await page.eval("document.getElementById('mmIn').focus(); document.getElementById('mmIn').dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true, cancelable: true }))"); await sleep(200);
    ok(await sign() === null && await measuring() === "false", at + ", measure: Escape works wherever in the map the focus is", await sign());
    await measure(); await page.poke(...A); await page.poke(...Z); await page.poke(...A);
    ok(await sign() === null && await measuring() === "true", at + ", measure: the start again clears a finished measurement too, and measuring goes on", await sign());
    await measure();
    ok(await measuring() === "false" && await hint() === null, at + ", measure: the button again ends it", await measuring());
    await measure(); await page.press('#mmDims [data-dim="nether"]'); await sleep(300);
    ok(await measuring() === "false", at + ", measure: another dimension ends it", await measuring());
    await page.press('#mmDims [data-dim="over"]'); await sleep(300); await page.still();
    await measure(); await page.poke(...A); await page.poke(...Z); await page.poke(...A);
    await page.snap("8-measure-cleared");
    await page.poke(...A); await page.snap("8-measure-start");
    await page.press("#mmMClear");
    if (page.phone) await page.sheet(true);
    await page.put("#mmFrom", "spawn", "change");
    if (page.phone) await page.sheet(false);

    // far out, a dot that is picked is named (a tap on a phone, a click on a desktop)
    await page.zoomTo(0.25); await page.away(); await page.still();
    await page.poke(...POND);
    plain(await page.card(), "Pond", at + ", zoom 0.25: a dot opens its card");
    await page.done("zoom");
  }

  // ------------------------------------------------------------ 3. a moderator: the card's boxes, and Drop pin
  {
    const page = await open(size, "moderator");
    await page.enter();
    const WHEAT = [410, -112], far = page.phone ? 0.25 : 1;       // the Wheat field is off a phone's screen until it zooms out
    await page.zoomTo(far);
    let m = await page.menu();
    const before = { farm: m.icons.find((r) => r.id === "farm").n, mine: m.icons.find((r) => r.id === "mine").n, prom: m.prom.n };
    await page.poke(...WHEAT);
    let c = await page.card();
    plain(c, "Wheat", at + ": a game waypoint's card");
    ok(c && J(c.lines.slice(0, 3)) === J(["Farm icon \u00b7 normal", "by BlockFan_42 \u00b7 saved in the game", "X 410 \u00b7 Y 65 \u00b7 Z -112"]), at + ": its icon and display, who saved it, and X Y Z", c && c.lines);
    ok(c && J(c.selects) === J(["mmWpIcon", "mmWpDisplay"]) && c.remove && c.inside, at + ": a moderator has the Icon and Display boxes and Remove, all on the screen", c && [c.selects, c.remove, c.inside]);
    ok(await page.q("#mmWpIcon", "value") === "farm" && await page.q("#mmWpDisplay", "value") === "normal" && await page.q("#mmWpIcon", "options.length") === 14 && await page.q("#mmWpDisplay", "options.length") === 2, at + ": the boxes show what it is, and offer the 14 icons and the two displays");
    ok(c && !/Read-only/.test(c.text), at + ": and no read-only note", c && c.text);
    await page.snap("3-moderator-card");
    // The boxes are the page's own dropdown (controls.js). Stepping through one with the arrow keys
    // saves nothing; the choice is sent once, when it is made.
    const combo = "document.querySelector('#mmWpIcon + .tsel .tsel-box')";
    const key = (k) => page.eval(combo + ".dispatchEvent(new KeyboardEvent('keydown', { key: " + J(k) + ", bubbles: true, cancelable: true }))");
    ok(await page.eval("['mmWpIcon', 'mmWpDisplay'].every((id) => { const e = document.getElementById(id), w = e.nextElementSibling; return e.dataset.themed === '1' && getComputedStyle(e).display === 'none' && w.classList.contains('tsel') && w.querySelector('[role=combobox]').getAttribute('aria-labelledby'); })"), at + ": both boxes are the themed dropdown, named by their labels");
    await page.eval("window.__edits = 0; window.__fetch = window.__fetch || fetch; window.fetch = function (u) { if (String(u).includes('/waypoints/edit')) window.__edits++; return window.__fetch.apply(this, arguments); }");
    await key("ArrowDown"); await key("ArrowDown"); await sleep(200);
    ok(await page.eval(combo + ".getAttribute('aria-expanded') === 'true' && document.querySelector('#mmWpIcon + .tsel .tsel-opt.on').textContent === 'Mine'") && await page.q("#mmWpIcon", "value") === "farm" && await page.eval("window.__edits") === 0, at + ": arrowing down the list changes and sends nothing", [await page.q("#mmWpIcon", "value"), await page.eval("window.__edits")]);
    ok(await page.eval("(() => { const r = document.querySelector('#mmWpIcon + .tsel .tsel-list').getBoundingClientRect(); return r.height > 30 && r.left >= 0 && r.right <= innerWidth + 1 && r.top >= 0 && r.bottom <= innerHeight + 1; })()"), at + ": the open list is on the screen");
    await page.snap("3-moderator-card-list");
    await key("Enter");
    await page.waitFor("document.querySelector('#mmPop strong').textContent.startsWith('Mine icon')");
    ok(await page.eval("window.__edits") === 1, at + ": Enter sends the one change", await page.eval("window.__edits"));
    await page.put("#mmWpDisplay", "prominent", "change");
    await page.waitFor("document.querySelector('#mmPop strong').textContent === 'Mine icon \u00b7 prominent'");
    c = await page.card(); m = await page.menu();
    ok(c && c.name === "Wheat" && c.lines[0] === "Mine icon \u00b7 prominent" && await page.q("#mmWpIcon", "value") === "mine" && await page.q("#mmWpDisplay", "value") === "prominent", at + ": the card follows both changes", c && c.lines);
    ok(m.icons.find((r) => r.id === "farm").n === before.farm - 1 && m.icons.find((r) => r.id === "mine").n === before.mine + 1 && m.prom.n === before.prom + 1, at + ": and so do the By icon counts and Prominent only's", [before, m.icons.filter((r) => r.id === "farm" || r.id === "mine"), m.prom]);
    ok(!!(await page.q("#mmSaid")) && !(await page.eval("document.getElementById('mmSaid').classList.contains('hide')")), at + ": the map says it was changed", await page.q("#mmSaid"));
    await page.snap("3-moderator-changed");
    await page.again(); await page.zoomTo(far);
    await page.poke(...WHEAT);
    c = await page.card(); m = await page.menu();
    ok(c && c.name === "Wheat" && c.lines[0] === "Mine icon \u00b7 prominent", at + ": after coming back it is still a mine, prominent (the server kept it)", c && c.lines);
    ok(m.icons.find((r) => r.id === "farm").n === before.farm - 1 && m.icons.find((r) => r.id === "mine").n === before.mine + 1 && m.prom.n === before.prom + 1, at + ": and the counts too");
    // Rename from the card: the name changes for everyone, the icon and display stay.
    ok(await page.q("#mmWpName", "value") === "Wheat" && await page.shown("#mmWpRename"), at + ": the card has the name in a box, and Rename");
    await page.put("#mmWpName", "  Wheat   fields ", "input");
    await page.press("#mmWpRename");
    await page.waitFor("document.querySelector('#mmPop > b').textContent === 'Wheat fields'");
    c = await page.card();
    ok(c && c.lines[0] === "Mine icon \u00b7 prominent" && await page.q("#mmWpName", "value") === "Wheat fields", at + ": renamed, still a mine, prominent", c && [c.name, c.lines]);
    ok(await page.q("#mmSaid") === "Renamed." || /^Renamed\./.test(await page.q("#mmSaid")), at + ": the map says it was renamed", await page.q("#mmSaid"));
    // The word after a change never covers the stamp, the coordinates or Drop pin.
    const clear = await page.eval("(() => { const s = document.getElementById('mmSaid').getBoundingClientRect(), hit = (e) => { if (!e || !e.offsetHeight) return false; const r = e.getBoundingClientRect(); return !(r.right <= s.left || r.left >= s.right || r.bottom <= s.top || r.top >= s.bottom); }; return ['mmStamp', 'mmCoords', 'mmPinBtn'].filter((id) => hit(document.getElementById(id))); })()");
    ok(J(clear) === "[]", at + ": the word above the map's bottom lines overlaps none of them", clear);
    const over = await page.eval("(() => { const c = document.getElementById('mmPop').getBoundingClientRect(), b = document.body.classList.contains('has-chat') && document.getElementById('chatBar'); if (!b || !b.offsetHeight) return 'no bar'; const r = b.getBoundingClientRect(); return (r.right <= c.left || r.left >= c.right || r.top >= c.bottom || r.bottom <= c.top) ? 'clear' : [c.bottom, r.top]; })()");
    ok(over === "clear" || over === "no bar", at + ": the card, Close included, is never under the chat bar", over);
    await page.snap("3-moderator-renamed");
    await page.put("#mmWpName", "Wheat", "input"); await page.press("#mmWpRename");
    await page.waitFor("document.querySelector('#mmPop > b').textContent === 'Wheat'");
    // Remove, then its confirm press: in the stop colour, readable, the buttons one even column.
    await page.press("#mmPopRemove");
    await page.waitFor("document.getElementById('mmPopRemove').textContent === 'Remove for everyone?'");
    const btns = await page.eval("[...document.querySelectorAll('#mmPop .mm-poprow .btn')].map((b) => { const r = b.getBoundingClientRect(), cs = getComputedStyle(b); return { w: Math.round(r.width), l: Math.round(r.left), clip: b.scrollWidth > b.clientWidth + 1, color: cs.color, stop: b.classList.contains('stop'), filter: cs.filter }; })");
    ok(btns.length === 3 && new Set(btns.map((x) => x.w)).size === 1 && new Set(btns.map((x) => x.l)).size === 1, at + ": Remove, Measure from here and Close are one column, all one width", btns);
    ok(btns[0].stop && btns[0].color === "rgb(255, 156, 143)" && !btns.some((x) => x.clip), at + ": the confirm press is in the stop colour and no button's text is cut off", btns);
    await page.snap("3-moderator-confirm-remove");
    await page.press("#mmPopClose");

    // Drop pin, on land: the y is the surface the map drew
    const LAND = [120, 100], total = +(m.all);
    ok(await page.shown("#mmPinBtn"), at + ": a moderator has Drop pin");
    await page.press("#mmPinBtn");
    ok(await page.shown("#mmPinHint"), at + ": it asks where the pin goes", await page.q("#mmPinWords"));
    await page.poke(...LAND);
    await page.waitFor("!!document.getElementById('mmPinWhere') && /Y -?\\d+ \\(surface\\)/.test(document.getElementById('mmPinWhere').textContent)");
    const where = await page.q("#mmPinWhere");
    ok(/^X 12\d \u00b7 Y \d+ \(surface\) \u00b7 Z (9\d|10\d) \u00b7 Overworld$/.test(where), at + ": the form says where, with the surface's Y", where);
    ok(await page.q("#mmWpIcon", "value") === "pin" && await page.q("#mmWpDisplay", "value") === "normal", at + ": a new pin starts as a pin, normal");
    await page.put("#mmWpIcon", "tree", "change"); await page.put("#mmWpDisplay", "prominent", "change"); await page.put("#mmPinName", "old oak", "input");
    c = await page.card();
    ok(c && c.label === "New pin" && c.inside && /Shown to everyone as a moderator/.test(c.text), at + ": the form is on the screen and says whose the pin will be", c && [c.label, c.inside, c.text]);
    ok(await page.q("#mmPinName", "value") === "old oak" && await page.q("#mmWpIcon", "value") === "tree" && await page.q("#mmWpDisplay", "value") === "prominent", at + ": what was chosen stays while the map redraws");
    await page.snap("3-moderator-pin-form");
    await page.press("#mmPinSave");
    await page.waitFor("!document.getElementById('mmPinName') && !!document.querySelector('#mmPop strong')");
    c = await page.card(); m = await page.menu();
    plain(c, "old oak", at + ": the new pin's card");
    const y = +(where.match(/Y (\d+)/)[1]);
    ok(c && c.lines[0] === "Tree icon \u00b7 prominent" && c.lines[1] === "by a moderator \u00b7 pinned on the page" && new RegExp("^X 12\\d \u00b7 Y " + y + " \\(surface\\) \u00b7 Z (9\\d|10\\d)$").test(c.lines[2]), at + ": with its icon, and the Y the form showed, marked (surface)", c && c.lines);
    ok(+m.all === total + 1 && m.makers.some((r) => r.label === "a moderator" && r.n === 1), at + ": and it is counted", [m.all, m.makers]);
    await page.snap("3-moderator-pinned");

    // Drop pin in the Nether: no heights are drawn there
    await page.press("#mmDims [data-dim=nether]"); await page.still();
    page.v = { cx: 1, cz: -3, s: 1 };
    await page.press("#mmPinBtn"); await page.poke(1, -3);
    await page.waitFor("!!document.getElementById('mmPinWhere') && !/Y \u2026/.test(document.getElementById('mmPinWhere').textContent)");
    ok(/^X -?\d+ \u00b7 no Y here \u00b7 Z -?\d+ \u00b7 Nether$/.test(await page.q("#mmPinWhere")), at + ": in the Nether the form says there is no Y", await page.q("#mmPinWhere"));
    await page.snap("3-moderator-pin-nether");
    await page.put("#mmPinName", "lava lake", "input"); await page.press("#mmPinSave");
    await page.waitFor("!document.getElementById('mmPinName') && !!document.querySelector('#mmPop strong')");
    c = await page.card();
    plain(c, "lava lake", at + ": a Nether pin's card");
    ok(c && c.lines[0] === "Pin icon \u00b7 normal" && /^X -?\d+ \u00b7 Y not recorded \u00b7 Z -?\d+$/.test(c.lines[2]), at + ": a pin, normal, with no Y", c && c.lines);
    await page.done("moderator");
  }

  // ------------------------------------------------------------ 4. a friend
  {
    const page = await open(size, "friend", "names=shown");
    await page.enter();
    const far = page.phone ? 0.25 : 1;
    await page.zoomTo(far);
    await page.poke(410, -112);
    let c = await page.card();
    plain(c, "Wheat", at + ", friend: the card");
    ok(c && c.selects.length === 0 && !c.remove && await page.q("#mmWpIcon") === null && await page.q("#mmWpDisplay") === null && await page.q("#mmPopRemove") === null, at + ", friend: no Icon or Display box and no Remove, anywhere in the page", c && [c.selects, c.remove]);
    ok(await page.q("#mmPinBtn") === null && await page.eval("document.getElementById('mmPin').childNodes.length") === 0, at + ", friend: no Drop pin");
    ok(c && c.lines.some((l) => /^Read-only here\. BlockFan_42 changes it in the game \(!wp, !unsave\)/.test(l)) && c.inside, at + ", friend: told who can change it, and with !wp", c && c.lines);
    ok(c && J(c.lines.slice(0, 3)) === J(["Farm icon \u00b7 normal", "by BlockFan_42 \u00b7 saved in the game", "X 410 \u00b7 Y 65 \u00b7 Z -112"]), at + ", friend: icon, maker and place are shown", c && c.lines);
    await page.snap("4-friend-card");
    await page.press("#mmPopClose");
    await page.poke(356, -270);
    plain(await page.card(), "pixel_pal's pin", at + ", friend, names shown: a waypoint saved without a name carries its maker's");
    let m = await page.menu();
    // The owner's pins go by the owner's Minecraft name (OwnerName), as they do for the owner.
    ok(/By player/.test(m.makerHead) && J(m.makers.map((r) => r.label)) === J(["BlockFan_42", "OwnerName", "pixel_pal", "a moderator"]) && m.icons.some((r) => r.id === "home" && r.n === 5), at + ", friend, names shown: By player and the homes are there", [m.makerHead, m.makers.map((r) => r.label), m.icons.find((r) => r.id === "home")]);
    const can = JSON.parse(await page.sent()).can;
    ok(J(can) === J({ add: false, remove: false, edit: false }), at + ", friend: the server says a friend may change nothing", can);
    await page.done("friend, names shown");
  }
  {
    const page = await open(size, "friend", "names=hidden");
    await page.enter();
    await page.sheet(true);
    const m = await page.menu();
    ok(m.makerHead === null && m.makers.length === 0 && !/By player/.test(await page.q("#mmGroups", "innerText")), at + ", names hidden: no By player list", m.makerHead);
    ok(/By icon/.test(m.iconHead) && m.icons.length === 13 && !m.icons.some((r) => r.id === "home" || /home/i.test(r.label)), at + ", names hidden: By icon has no Home row", m.icons.map((r) => r.id));
    ok(m.all === "22" && m.prom.n === 3, at + ", names hidden: the homes are not counted either", [m.all, m.prom]);
    await page.snap("4-friend-names-hidden");
    const raw = await page.sent(), sent = JSON.parse(raw);
    ok(sent.waypoints.length === 27 && !sent.waypoints.some((w) => w.icon === "home"), at + ", names hidden: no waypoint with the home icon is sent", sent.waypoints.filter((w) => w.icon === "home"));
    ok(sent.waypoints.every((w) => w.via === "page" ? (w.by === "the owner" || w.by === "a moderator") : w.by === null), at + ", names hidden: nobody is named as a maker", sent.waypoints.map((w) => w.by));
    ok(!/OwnerName|BlockFan_42|pixel_pal/i.test(raw), at + ", names hidden: no player's name anywhere in what was sent");
    // The word "home" is left only where a moderator typed it as a pin's name ("way home", a star).
    const homes = sent.waypoints.filter((w) => /home/i.test(J(w)));
    ok(J(homes.map((w) => [w.name, w.icon, w.via])) === J([["way home", "star", "page"]]) && !/home/i.test(raw.replace('"way home"', '""')), at + ", names hidden: \"home\" is nowhere else in what was sent", homes);
    ok(!/home/i.test(await page.q("#mmGroups", "innerText")), at + ", names hidden: and nowhere in the Layers menu");
    await page.sheet(false);
    await page.zoomTo(page.phone ? 0.25 : 1);
    await page.poke(356, -270);
    const c = await page.card();
    plain(c, "pin", at + ", names hidden: \"pixel_pal's pin\" is shown as just \"pin\"");
    ok(c && c.lines[1] === "Saved in the game" && !/pixel_pal|BlockFan|OwnerName/.test(c.text) && /Whoever saved it changes it in the game \(!wp, !unsave\)/.test(c.text) && c.selects.length === 0 && !c.remove, at + ", names hidden: the card names nobody and changes nothing", c && c.text);
    await page.snap("4-friend-names-hidden-card");
    await page.press("#mmPopClose");
    // where a home is for everyone else, this visitor has nothing to open
    await page.poke(306, -252);
    const there = await page.card();
    ok(there === null || !/home/i.test(there.text), at + ", names hidden: nothing of a home where one is", there && there.text);
    ok(!/home/i.test(await page.eval("document.getElementById('mapScreen').innerText.replace(/Each has its own icon[^.]*\\./, '')")) , at + ", names hidden: the map screen says \"home\" nowhere");
    await page.done("friend, names hidden");
  }

  // ------------------------------------------------------------ 5. the owner's preset editor
  {
    const page = await open(size, "owner");
    await page.enter();
    await page.press("#mmDone");
    ok(!(await page.eval("document.getElementById('mapScreen').classList.contains('on')")), at + ": Done leaves the map");
    await page.press("#ownerBtn"); await sleep(300); await page.press('.tabs .btn[data-tab="map"]');      // Server settings > Map
    ok(await page.shown("#preBtn") && !(await page.q("#preBtn", "disabled")), at + ": the owner has WAYPOINT PRESETS");
    await page.press("#preBtn"); await sleep(250);
    const rows = () => page.eval("Array.from(document.querySelectorAll('#preList .preset')).map((r, i) => [0, 1, 2, 3].map((f) => r.querySelector('[data-pre=\"' + i + ':' + f + '\"]').value))");
    const boxOpen = () => page.eval("document.getElementById('preBox').classList.contains('on') && getComputedStyle(document.getElementById('preBox')).display !== 'none'");
    const SEVEN = await page.eval("PRESET_START");
    ok(await boxOpen() && J(await rows()) === J(SEVEN) && SEVEN.length === 7, at + ": the editor lists the seven starting presets", await rows());
    ok(await page.q("#preCount") === "7 of 12 presets" && await page.q("#preErr") === "" && (await page.q("#preTry")).startsWith('!save +home makes "mossy_fox\'s home": home icon, prominent.'), at + ": and says what a player gets from each", [await page.q("#preCount"), await page.q("#preTry")]);
    ok(await page.eval("Array.from(document.querySelectorAll('#preList .preset > *:not(.tsel-native), #preBox .row-actions > *')).every((e) => { const r = e.getBoundingClientRect(); return r.width > 0 && r.left >= 0 && r.right <= innerWidth + 1; })"), at + ": every box of the editor is inside the width of the screen");
    await page.eval("document.getElementById('preBox').scrollIntoView({ block: 'center' })"); await sleep(200);
    await page.snap("5-presets");

    await page.press("#preAdd");
    ok((await rows()).length === 8 && J((await rows())[7]) === J(["shop", "star", "normal", "shop"]) && await page.q("#preCount") === "8 of 12 presets", at + ": ADD A PRESET adds a row", (await rows())[7]);
    // a word the rules refuse: said at once, and SAVE does not close the box or send anything
    await page.put('[data-pre="7:0"]', "Camp Site", "input");
    ok(/word is 1 to 12 small letters or numbers/.test(await page.q("#preErr")), at + ": a word that is not allowed is said so", await page.q("#preErr"));
    await page.snap("5-presets-refused");
    await page.press("#preSave"); await sleep(400);
    ok(await boxOpen() && /word is 1 to 12/.test(await page.q("#preErr")) && (await page.q("#msToast")) === "", at + ": SAVE PRESETS with a bad word leaves the box open and saves nothing", [await page.q("#preErr"), await page.q("#msToast")]);
    for (const [name, wrong, says] of [["big", "0", /\+big already sets the display/], ["home", "0", /two presets with the word home/], ["<b>x</b>", "3", /a name is 1 to 20 letters/]]) {
      await page.put('[data-pre="7:' + wrong + '"]', name, "input");
      await page.press("#preSave"); await sleep(250);
      ok(await boxOpen() && says.test(await page.q("#preErr")) && (await page.q("#msToast")) === "", at + ": \"" + name + "\" is refused too", await page.q("#preErr"));
      if (wrong === "0") await page.put('[data-pre="7:0"]', "camp", "input");
    }
    ok(await page.eval("document.querySelectorAll('#preBox b').length === 1 && document.querySelectorAll('#preList b, #preErr *, #preTry *').length === 0"), at + ": markup typed as a name stays text");
    // fixed: the word, then the icon, the display and the name through their boxes
    await page.put('[data-pre="7:0"]', "camp", "input"); await page.put('[data-pre="7:1"]', "tree", "change"); await page.put('[data-pre="7:2"]', "prominent", "change");
    await page.put('[data-pre="7:3"]', "{player}'s camp", "input");
    ok(await page.q("#preErr") === "" && (await page.q("#preTry")).endsWith('!save +camp makes "mossy_fox\'s camp": tree icon, prominent.') && J((await rows())[7]) === J(["camp", "tree", "prominent", "{player}'s camp"]), at + ": put right, the line says what +camp makes", [await page.q("#preErr"), await page.q("#preTry")]);
    await page.press("#preSave");
    await page.waitFor("!document.getElementById('preBox').classList.contains('on')");
    ok(/presets/i.test(await page.q("#msToast")), at + ": saved: the box closes and the page says so", await page.q("#msToast"));
    await page.press("#preBtn"); await sleep(250);
    ok(await boxOpen() && (await rows()).length === 8 && J((await rows())[7]) === J(["camp", "tree", "prominent", "{player}'s camp"]) && J((await rows()).slice(0, 7)) === J(SEVEN), at + ": opened again, the new preset is there", await rows());
    await page.press("#preCancel");
    // from the server again, not from what this page kept
    await page.send("Page.navigate", { url: "about:blank" }); await sleep(150); await page.load();
    await page.press("#ownerBtn"); await sleep(300); await page.press('.tabs .btn[data-tab="map"]'); await page.press("#preBtn"); await sleep(250);
    ok((await rows()).length === 8 && J((await rows())[7]) === J(["camp", "tree", "prominent", "{player}'s camp"]), at + ": and after loading the page again (the server kept it)", await rows());
    await page.eval("document.getElementById('preBox').scrollIntoView({ block: 'center' })"); await sleep(200);
    await page.snap("5-presets-eight");
    await page.press("#preReset");
    ok(J(await rows()) === J(SEVEN) && await boxOpen(), at + ": THE STARTING SEVEN puts the seven in the form", await rows());
    await page.press("#preSave");
    await page.waitFor("!document.getElementById('preBox').classList.contains('on')");
    ok(/presets/i.test(await page.q("#msToast")), at + ": and saving says so", await page.q("#msToast"));
    await page.press("#preBtn"); await sleep(250);
    ok(J(await rows()) === J(SEVEN), at + ": the seven are back", await rows());

    // 6. a name that looks like markup is refused by the server's name rule, and nothing is added
    await page.press("#preCancel");
    const n0 = JSON.parse(await page.sent()).waypoints.length;
    page.refused("400 (Bad Request)", "/api/map/waypoints/add"); page.refused("400 (Bad Request)", "/api/map/waypoints/add");
    const refused = await page.eval("call('POST', '/api/map/waypoints/add', { name: '<b>x</b>', dim: 'overworld', x: 1, z: 1 }).then((a) => ({ ok: true }), (e) => ({ ok: false, status: e.status, message: e.message }))");
    ok(refused.ok === false && refused.status === 400 && refused.message === await page.eval("mapPinRule(24)"), at + ": a pin named <b>x</b> is refused with the name rule", refused);
    const plus = await page.eval("call('POST', '/api/map/waypoints/add', { name: 'a+b', dim: 'overworld', x: 1, z: 1 }).then(() => true, (e) => e.status)");
    ok(plus === 400 && JSON.parse(await page.sent()).waypoints.length === n0, at + ": so is a name with a +, and nothing was added", plus);
    await page.done("presets");
  }
  for (const who of ["moderator", "friend"]) {
    const page = await open(size, who);
    if (await page.shown("#ownerBtn")) { await page.press("#ownerBtn"); await sleep(300); }
    ok(await page.q("#preBtn", "tagName") === "BUTTON" && !(await page.shown("#preBtn")) && await page.eval("getComputedStyle(document.getElementById('preBtn')).display") === "none", at + ", " + who + ": WAYPOINT PRESETS is not shown");
    ok(!(await page.shown("#preBox")) && await page.eval("getComputedStyle(document.getElementById('preBox')).display") === "none", at + ", " + who + ": nor is its form");
    page.refused("403 (Forbidden)", "/api/world/presets");
    const tried = await page.eval("call('POST', '/api/world/presets', { name: st.world, presets: [] }).then(() => 200, (e) => e.status)");
    ok(tried === 403, at + ", " + who + ": and the server refuses the change", tried);
    await page.done(who + ", presets");
  }
}

await set("reset=1");          // the preview is left as it starts: the owner, names shown, the invented waypoints
if (SHOTS) console.log(shots.length + " screenshots in " + SHOTS);
console.log(failed ? `${failed} FAILED, ${passed} passed` : `all ${passed} checks passed`);
process.exit(failed ? 1 : 0);
