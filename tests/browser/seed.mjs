// The seed viewer in a real (headless) browser, under the page's real Content-Security-Policy.
//
//   python3 tests/browser/seed_server.py 8823 &        # the page, with the cloud stubbed; nothing leaves this machine
//   node tests/browser/seed.mjs [port] [folder for screenshots]
//
// Always headless: the browser is started by design/v2-character/tests/cdp.mjs, which refuses to
// open a window (see design/v2-character/tests/README.md). Any request to another host is failed
// before it leaves, and counted as a test failure.
import { launch, sleep } from "../../design/v2-character/tests/cdp.mjs";
import { mkdirSync } from "node:fs";
import { join } from "node:path";

const PORT = +(process.argv[2] || 8823), SHOTS = process.argv[3] || "", BASE = "http://127.0.0.1:" + PORT;
if (SHOTS) mkdirSync(SHOTS, { recursive: true });
let failed = 0, passed = 0;
function ok(cond, what, detail) { if (cond) { passed++; } else { failed++; console.log("FAIL: " + what + (detail !== undefined ? "  -> " + JSON.stringify(detail) : "")); } }
const seen = async () => (await fetch(BASE + "/__seen")).json();
const READY = "document.getElementById('seedView').dataset.engine === 'ready'";
const IDLE = READY + " && document.getElementById('seedView').dataset.busy === '0' && document.getElementById('coords').textContent.length > 0";

async function open(opts) {
  const page = await launch(opts);
  const outside = [];
  // Nothing may leave this machine: every request that is not for the test server is failed here.
  page.on((m) => {
    if (m.method !== "Fetch.requestPaused") return;
    const url = m.params.request.url;
    if (url.startsWith(BASE + "/") || url.startsWith("data:") || url === "about:blank") page.send("Fetch.continueRequest", { requestId: m.params.requestId }).catch(() => {});
    else { outside.push(url); page.send("Fetch.failRequest", { requestId: m.params.requestId, errorReason: "BlockedByClient" }).catch(() => {}); }
  });
  await page.send("Fetch.enable", { patterns: [{ urlPattern: "*" }] });
  page.outside = outside;
  page.idle = async (ms = 60000) => { await sleep(120); await page.waitFor(IDLE, ms); await sleep(120); };
  page.text = (id) => page.eval("document.getElementById(" + JSON.stringify(id) + ").textContent");
  page.pixel = (x, y) => page.eval("(() => { const c = document.getElementById('map'), k = c.width / c.clientWidth; return Array.from(c.getContext('2d').getImageData(Math.round(" + x + " * k), Math.round(" + y + " * k), 1, 1).data).slice(0, 3); })()");
  page.box = () => page.eval("(() => { const r = document.getElementById('map').getBoundingClientRect(); return { x: r.left, y: r.top, w: r.width, h: r.height }; })()");
  // The screen opens on an empty box. Most of these tests are about a map, so going to the bare
  // /seed types the example seed (and, on a phone, puts the menu away again), unless page.bare.
  const go = page.goto;
  page.goto = async (url, ...rest) => {
    const r = await go(url, ...rest);
    if (url !== BASE + "/seed" || page.bare) return r;
    await page.type("friendly-llama");
    await page.eval("(() => { if (document.getElementById('seedView').classList.contains('menu-open') && innerWidth <= 640) document.getElementById('menuBtn').click(); })()");
    await sleep(250);
    return r;
  };
  page.type = async (text) => { await page.eval("(() => { const i = document.getElementById('seedIn'); i.value = " + JSON.stringify(text) + "; i.dispatchEvent(new Event('input', { bubbles: true })); })()"); await sleep(260); };
  return page;
}

// ---------------------------------------------------------------- desktop
{
  const page = await open({ width: 1280, height: 800 });
  await page.goto(BASE + "/seed", "!!document.getElementById('seedView').dataset.engine");
  await page.idle();
  ok(page.errors.length === 0, "no errors or policy violations while loading", page.errors);
  const box = await page.box(), mid = [box.w / 2, box.h / 2];

  // what was loaded: the page's own files, each once per use, with nothing personal attached
  const loaded = await seen();
  const paths = loaded.map((r) => r.path);
  ok(paths[0] === "/seed" && loaded.every((r) => r.method === "GET" && r.status === 200), "only successful GETs", loaded.filter((r) => r.status !== 200));
  ok(paths.every((p) => p === "/seed" || p.startsWith("/static/")), "only the page and its static files", paths);
  ok(!paths.some((p) => p.startsWith("/api/")), "no API call");
  ok(loaded.every((r) => !r.key && !r.cookie && !r.body), "no key, cookie or body on any request");
  ok(loaded.every((r) => r.path === "/seed" || /^v=[0-9a-f]{10}$/.test(r.query)), "every file asked for by its version", loaded.filter((r) => r.path !== "/seed").map((r) => r.query));
  ok(paths.filter((p) => p.endsWith("cubiomes.wasm")).length >= 1 && paths.includes("/static/seedmap/worker.js") && paths.includes("/static/seedmap/engine.js"), "the engine's three files were loaded");

  // the map is really drawn: the default seed has a mangrove swamp at the origin
  ok((await page.text("coords")).startsWith("X 0 · Z 0Mangrove swamp"), "biome named at the centre", await page.text("coords"));
  ok(JSON.stringify(await page.pixel(mid[0], mid[1])) === "[63,122,92]", "its colour is drawn at the centre", await page.pixel(mid[0], mid[1]));
  const colours = await page.eval("(() => { const c = document.getElementById('map'), d = c.getContext('2d').getImageData(0, 0, c.width, c.height).data, s = new Set(); for (let i = 0; i < d.length; i += 4 * 97) s.add(d[i] << 16 | d[i + 1] << 8 | d[i + 2]); return s.size; })()");
  ok(colours > 8, "several biomes on screen", colours);
  ok(await page.text("stamp") === "Seed map · friendly-llama · not your world", "labelled with the seed as typed, and as not the server's world", await page.text("stamp"));
  ok(await page.text("seedNumberText") === "601361555", "the seed as a number", await page.text("seedNumberText"));
  ok(await page.text("measure") === "Click a marker to name it. Press Measure to measure.", "the sign's first line", await page.text("measure"));
  if (SHOTS) await page.shot(join(SHOTS, "seed-desktop.png"));

  // predictions on the page are the engine's own (asked again here through the same client)
  const villages = await page.eval("(async () => { const m = SeedMap.connect({ worker: seedmapWorker.href, engine: seedmapEngine.href, wasm: seedmapWasm.href, workers: 1 }); await m.ready; const r = await m.structures({ seed: SeedEngine.parseSeed('friendly-llama'), version: '1.20.1', kinds: ['village'], x0: -900, z0: -700, x1: 900, z1: 700 }); m.close(); return Array.from(r.village); })()");
  ok(villages.length >= 2, "villages predicted near the origin", villages);
  const inView = []; for (let i = 0; i < villages.length; i += 2) { const px = mid[0] + villages[i] * 0.5, py = mid[1] + villages[i + 1] * 0.5; if (px > 30 && py > 110 && px < box.w - 30 && py < box.h - 80) inView.push([villages[i], villages[i + 1], px, py]); }
  ok(String(await page.eval("document.querySelector('[data-count=village]').textContent")) === String(villages.filter((v, i) => i % 2 === 0 && Math.abs(v) * 0.5 <= mid[0] && Math.abs(villages[i + 1]) * 0.5 <= mid[1]).length), "the menu counts the villages in view", await page.eval("document.querySelector('[data-count=village]').textContent"));

  // coordinates follow the pointer
  await page.mouse("mouseMoved", box.x + mid[0] + 100, box.y + mid[1] - 60);
  await sleep(120);
  ok((await page.text("coords")).startsWith("X 200 · Z -120"), "coordinates under the pointer", await page.text("coords"));
  ok(/Nether 25, -15chunk 12, -8$/.test(await page.text("coords")), "Nether and chunk coordinates too", await page.text("coords"));

  // Measuring is a mode. Off (as the screen starts): a click on a marker names it and measures nothing.
  const pressed = () => page.eval("document.getElementById('measBtn').getAttribute('aria-pressed')");
  const measureBtn = async () => { await page.eval("document.getElementById('measBtn').click()"); await sleep(150); };
  if (inView.length) {
    const v = inView[0];
    ok(await pressed() === "false", "Measure starts off", await pressed());
    await page.click(box.x + v[2], box.y + v[3]); await sleep(150);
    ok(await page.text("measure") === "Village at " + v[0] + ", " + v[1] + " predicted", "not measuring: a click on a village only names it", await page.text("measure"));
    await page.click(box.x + 6, box.y + box.h - 60); await sleep(150);
    ok(await page.text("measure") === "Click a marker to name it. Press Measure to measure.", "not measuring: a click on the map measures nothing and lets go of the village", await page.text("measure"));
    // on: the button is pressed in, a hint says what to do, and now a click measures
    await measureBtn();
    ok(await pressed() === "true" && await page.text("measure") === "Click a place to measure from X 0, Z 0 \u00b7 Esc to finish", "Measure pressed: the button says so and a hint says what to do", [await pressed(), await page.text("measure")]);
    if (SHOTS) await page.shot(join(SHOTS, "seed-measure-on.png"));
    await page.click(box.x + v[2], box.y + v[3]); await sleep(150);
    const sign = await page.text("measure"), dist = Math.round(Math.hypot(v[0], v[1])).toLocaleString("en-US");
    ok(sign.startsWith(dist + " blocks ") && sign.includes("X 0, Z 0 to Village at " + v[0] + ", " + v[1]) && sign.includes("predicted") && sign.includes("through the Nether"), "measuring to a village", sign);
    if (SHOTS) await page.shot(join(SHOTS, "seed-measure.png"));
    // Escape ends it from anywhere on the page but a box being typed in
    await page.eval("document.getElementById('goX').focus()"); await page.tapKey("Escape"); await sleep(120);
    ok(await pressed() === "true", "Escape in the Go to box leaves measuring on", await pressed());
    await page.eval("document.getElementById('menuBtn').focus()"); await page.tapKey("Escape"); await sleep(120);
    ok(await pressed() === "false", "Escape with the keyboard on a button ends measuring", await pressed());
    await measureBtn(); await page.click(box.x + v[2], box.y + v[3]); await sleep(150);
    await measureBtn();
    ok(await pressed() === "false" && await page.text("measure") === "Click a marker to name it. Press Measure to measure.", "Measure pressed again: measuring ends and nothing of it is left", [await pressed(), await page.text("measure")]);
  } else ok(false, "a village to click on");

  // drag, keys, wheel, buttons
  await page.mouse("mouseMoved", box.x + mid[0], box.y + mid[1]);
  await page.mouse("mousePressed", box.x + mid[0], box.y + mid[1]);
  await page.mouse("mouseMoved", box.x + mid[0] - 150, box.y + mid[1] + 50, { buttons: 1 });
  await page.mouse("mouseReleased", box.x + mid[0] - 150, box.y + mid[1] + 50);
  await page.mouse("mouseMoved", box.x + mid[0], box.y + mid[1]); await sleep(120);
  ok((await page.text("coords")).startsWith("X 300 · Z -100"), "dragging moves the map", await page.text("coords"));
  await page.eval("document.getElementById('map').focus()");
  await page.tapKey("ArrowRight"); await sleep(120);
  await page.mouse("mouseMoved", box.x + mid[0], box.y + mid[1] + 1); await sleep(120);
  ok((await page.text("coords")).startsWith("X 396 · Z -98"), "arrow keys move it", await page.text("coords"));
  await page.eval("document.getElementById('zoomIn').click()"); await page.idle();
  await page.mouse("mouseMoved", box.x + mid[0] + 100, box.y + mid[1]); await sleep(120);
  ok((await page.text("coords")).startsWith("X 496 · Z -100"), "zooming in halves the distances (1 pixel = 1 block)", await page.text("coords"));
  await page.mouse("mouseWheel", box.x + mid[0] + 100, box.y + mid[1], { deltaX: 0, deltaY: -300 }); await page.idle();
  await page.mouse("mouseMoved", box.x + mid[0] + 100, box.y + mid[1] + 1); await sleep(120);
  ok((await page.text("coords")).startsWith("X 496 · Z -99") || (await page.text("coords")).startsWith("X 496 · Z -100"), "the wheel zooms about the pointer", await page.text("coords"));

  // the wheel is gentle: one notch is a small step, a hard spin is at most one level, a trackpad
  // pinch (a wheel with Ctrl held) likewise, and no single frame moves more than a few percent
  {
    const scale = () => page.eval("(() => { const t = document.getElementById('coords').firstChild.textContent.match(/X (-?\\d+)/); return +t[1]; })()");
    const zoomOf = async () => { await page.mouse("mouseMoved", box.x + mid[0] + 300, box.y + mid[1]); await sleep(60); const a = await scale(); await page.mouse("mouseMoved", box.x + mid[0] - 300, box.y + mid[1]); await sleep(60); return 600 / (a - await scale()); };
    const settle = async () => { await sleep(500); await page.idle(); };
    const z0 = await zoomOf();
    await page.mouse("mouseWheel", box.x + mid[0], box.y + mid[1], { deltaX: 0, deltaY: -100 }); await settle();
    const z1 = await zoomOf();
    ok(z1 / z0 > 1.08 && z1 / z0 < 1.25, "one wheel notch is a small step", [z0, z1]);
    await page.eval("(() => { for (let i = 0; i < 12; i++) document.getElementById('map').dispatchEvent(new WheelEvent('wheel', { deltaY: 400, clientX: " + (box.x + mid[0]) + ", clientY: " + (box.y + mid[1]) + ", bubbles: true, cancelable: true })); })()");
    await settle();
    const z2 = await zoomOf();
    ok(z2 / z1 > 0.45 && z2 / z1 < 0.62, "a burst of hard spins is one level at most", [z1, z2]);
    await page.eval("document.getElementById('map').dispatchEvent(new WheelEvent('wheel', { deltaY: -6, ctrlKey: true, clientX: " + (box.x + mid[0]) + ", clientY: " + (box.y + mid[1]) + ", bubbles: true, cancelable: true }))"); await settle();
    const z3 = await zoomOf();
    ok(z3 / z2 > 1.02 && z3 / z2 < 1.1, "a trackpad pinch is gentle too", [z2, z3]);
    await page.eval("document.getElementById('zoomIn').click()"); await settle();
    const z4 = await zoomOf();
    ok(Math.abs(Math.log2(z4) - Math.round(Math.log2(z4))) < 0.03 && z4 / z3 > 1 && z4 / z3 <= 2.05, "+ goes to the next whole level, one level at most", [z3, z4]);
    await page.eval("document.getElementById('zoomOut').click()"); await settle();
    const z5 = await zoomOf();
    ok(Math.abs(z4 / z5 - 2) < 0.1, "- steps exactly one level", [z4, z5]);
    while (Math.abs((await zoomOf()) - 2) > 0.1) { await page.eval("document.getElementById(" + JSON.stringify((await zoomOf()) < 2 ? "zoomIn" : "zoomOut") + ").click()"); await settle(); }
  }

  // toggles: pressed state, and what they draw
  const before = await page.eval("(() => { const r = document.querySelector('[data-layer=slime]'); return [r.getAttribute('aria-checked'), getComputedStyle(r).boxShadow, getComputedStyle(r.querySelector('.mm-box')).backgroundColor, document.getElementById('menuCount').textContent]; })()");
  await page.eval("document.querySelector('[data-layer=slime]').click(); document.querySelector('[data-layer=grid]').click()"); await page.idle();
  const after = await page.eval("(() => { const r = document.querySelector('[data-layer=slime]'); return [r.getAttribute('aria-checked'), getComputedStyle(r).boxShadow, getComputedStyle(r.querySelector('.mm-box')).backgroundColor, document.getElementById('menuCount').textContent]; })()");
  ok(before[0] === "false" && after[0] === "true" && before[1] !== after[1] && after[2] === "rgb(255, 255, 160)" && +after[3] === +before[3] + 2, "a switched-on layer is pressed in and counted", [before, after]);
  const slime = await page.eval("(() => { const c = document.getElementById('map'), d = c.getContext('2d').getImageData(0, 0, c.width, c.height).data; let n = 0; for (let i = 0; i < d.length; i += 4) if (d[i + 1] > d[i] + 25 && d[i + 1] > d[i + 2] + 25 && d[i + 1] > 150) n++; return n; })()");
  ok(slime > 2000, "slime chunks are drawn when zoomed in", slime);
  if (SHOTS) await page.shot(join(SHOTS, "seed-slime-grid.png"));
  await page.eval("document.querySelector('[data-layer=slime]').click(); document.querySelector('[data-layer=grid]').click(); document.getElementById('zoomOut').click(); document.getElementById('zoomOut').click(); document.getElementById('zoomOut').click(); document.getElementById('zoomOut').click()");
  await page.idle();
  ok(await page.eval("document.getElementById('zoomOut').disabled === false && document.getElementById('zoomIn').disabled === false"), "zoom buttons live in the middle of the range");
  ok(+(await page.eval("document.querySelector('[data-count=stronghold]').textContent")) >= 1, "strongholds appear when zoomed out", await page.eval("document.querySelector('[data-count=stronghold]').textContent"));
  if (SHOTS) await page.shot(join(SHOTS, "seed-zoomed-out.png"));
  const menu = await page.eval("(() => { const b = document.getElementById('menuBtn'), was = [b.getAttribute('aria-expanded'), getComputedStyle(document.getElementById('panel')).display]; b.click(); return [was, [b.getAttribute('aria-expanded'), getComputedStyle(document.getElementById('panel')).display]]; })()");
  ok(JSON.stringify(menu) === '[["true","block"],["false","none"]]', "the Layers button opens and closes the menu", menu);
  await page.eval("document.getElementById('menuBtn').click()");
  const grp = await page.eval("(() => { const g = document.querySelector('[data-group=pred]'); g.click(); const closed = [document.querySelector('[data-group=pred]').getAttribute('aria-expanded'), document.querySelectorAll('[data-layer]').length, document.activeElement.dataset.group]; document.querySelector('[data-group=pred]').click(); return [closed, document.querySelectorAll('[data-layer]').length]; })()");
  ok(grp[0][0] === "false" && grp[0][1] === 1 && grp[0][2] === "pred" && grp[1] === 13, "a group folds away and keeps the focus", grp);

  // the other dimensions and versions
  await page.eval("document.querySelector('[data-dim=nether]').click()"); await page.idle();
  ok(await page.eval("document.querySelector('[data-dim=nether]').getAttribute('aria-pressed') === 'true' && document.querySelector('[data-dim=over]').getAttribute('aria-pressed') === 'false'"), "the dimension button is pressed");
  ok(JSON.stringify(await page.eval("Array.from(document.querySelectorAll('[data-layer]')).map((b) => b.dataset.layer)")) === '["biomes","rportal","fortress","bastion","grid"]', "the Nether's own layers");
  ok(/Overworld -?\d+, -?\d+chunk/.test(await page.text("coords")) && /(Nether wastes|Soul sand valley|Crimson forest|Warped forest|Basalt deltas)/.test(await page.text("coords")), "a Nether biome and Overworld coordinates", await page.text("coords"));
  if (SHOTS) await page.shot(join(SHOTS, "seed-nether.png"));
  await page.eval("document.querySelector('[data-dim=end]').click()"); await page.idle();
  ok(JSON.stringify(await page.eval("Array.from(document.querySelectorAll('[data-layer]')).map((b) => b.dataset.layer)")) === '["biomes","endcity","ship","gateway","grid"]', "the End's own layers");
  ok((await page.text("coords")).startsWith("X 0 · Z 0The end"), "the End's main island", await page.text("coords"));
  if (SHOTS) await page.shot(join(SHOTS, "seed-end.png"));
  await page.eval("document.querySelector('[data-dim=over]').click()"); await page.idle();
  await page.eval("(() => { const s = document.getElementById('verSel'); s.value = '1.19.4'; s.dispatchEvent(new Event('change', { bubbles: true })); })()"); await page.idle();
  ok(!(await page.eval("!!document.querySelector('[data-layer=trail]')")), "no trail ruins before 1.20");
  await page.eval("(() => { const s = document.getElementById('verSel'); s.value = '1.21.4'; s.dispatchEvent(new Event('change', { bubbles: true })); })()"); await page.idle();
  ok(await page.eval("!!document.querySelector('[data-layer=trail]')"), "trail ruins from 1.20 on");

  // other seeds: a number, words, nothing, and something hostile
  await page.type("12345"); await page.idle();
  ok(await page.eval("document.getElementById('seedNumber').hidden"), "a number needs no translation");
  const numberMap = await page.pixel(mid[0], mid[1]);
  await page.type("  -4172144997902289642 "); await page.idle();
  const otherMap = await page.text("coords");
  await page.type(""); await sleep(300);
  ok(await page.text("measure") === "Type a seed to see its map.", "an empty box asks for a seed", await page.text("measure"));
  ok(JSON.stringify(await page.pixel(mid[0], mid[1])) === "[18,20,29]", "and draws nothing", await page.pixel(mid[0], mid[1]));
  const nasty = '<img src=x onerror="document.title=1">';
  await page.type(nasty); await page.idle();
  ok(await page.eval("document.title === 'Seed map' && !document.querySelector('img') && document.getElementById('seedNumberText').children.length === 0"), "typed text never becomes markup");
  ok(/^-?\d+$/.test(await page.text("seedNumberText")), "it is just another seed", await page.text("seedNumberText"));
  await page.type("12345"); await page.idle();
  ok(JSON.stringify(await page.pixel(mid[0], mid[1])) === JSON.stringify(numberMap) && otherMap.length > 0, "the same seed gives the same map again");

  // after all of that: not one more request, nothing stored, nothing in the address
  await sleep(400);
  const end = await seen();
  ok(end.length === loaded.length, "typing seeds, moving and switching layers made no request at all", end.slice(loaded.length));
  ok(!JSON.stringify(end).includes("12345") && !JSON.stringify(end).includes("llama") && !JSON.stringify(end).includes("4172144997902289642"), "no seed in anything the server saw");
  ok(await page.eval("localStorage.length === 0 && sessionStorage.length === 0 && document.cookie === '' && location.pathname === '/seed' && location.search === '' && location.hash === ''"), "nothing stored, nothing in the address");
  ok(page.outside.length === 0, "nothing tried to leave this machine", page.outside);
  ok(page.errors.length === 0, "no errors at any point", page.errors);

  // the way back, and the policy stays tight everywhere else
  ok(await page.eval("document.getElementById('backLink').getAttribute('href') === '/#map' && document.getElementById('backLink').textContent === 'World map'"), "the World map button goes to the main page, with no seed in its address");
  await page.goto(BASE + "/", "!!document.querySelector('.seedlink')");
  ok(await page.eval("document.querySelector('a.seedlink').getAttribute('href') === '/seed' && document.querySelector('a.seedlink').getBoundingClientRect().width > 40"), "the title page links to the seed viewer");
  const elsewhere = await page.eval("WebAssembly.compile(new Uint8Array([0, 97, 115, 109, 1, 0, 0, 0])).then(() => 'compiled', () => 'refused')");
  ok(elsewhere === "refused", "WebAssembly is still refused on the title page", elsewhere);
  await page.close();
}

// ---------------------------------------------------------------- a slow device, in a hurry
// Every answer from the workers arrives 150 ms late, and the view changes many times while
// answers are still on their way. Whatever was asked for and then dropped must be asked for again:
// once the screen says it is idle, the map has to be complete. The proof: step away and back to
// the same view (which asks again for anything missing) and nothing on the canvas may change.
{
  const page = await open({ width: 1280, height: 800 });
  await page.send("Page.addScriptToEvaluateOnNewDocument", { source: `(() => { const Real = window.Worker; window.Worker = function (url) { const w = new Real(url);
    return { postMessage: (m, t) => w.postMessage(m, t), terminate: () => w.terminate(), set onmessage(f) { w.onmessage = (e) => setTimeout(() => f(e), 150); }, set onerror(f) { w.onerror = f; } }; }; })()` });
  await page.goto(BASE + "/seed", "!!document.getElementById('seedView').dataset.engine");
  const state = () => page.eval("(() => { const c = document.getElementById('map'), d = c.getContext('2d').getImageData(0, 0, c.width, c.height).data; let h = 2166136261; for (let i = 0; i < d.length; i++) { h ^= d[i]; h = Math.imul(h, 16777619); } return (h >>> 0) + ' ' + Array.from(document.querySelectorAll('[data-count]')).map((n) => n.dataset.count + '=' + n.textContent).join(' '); })()");
  const settle = async () => { await page.idle(90000); await sleep(400); await page.idle(90000); };
  const there = async (key) => { await page.tapKey(key, 20); await sleep(40); };
  await page.waitFor(READY, 30000);
  await page.eval("document.getElementById('map').focus()");
  for (let round = 0; round < 3; round++) {
    for (let i = 0; i < 6; i++) await there("ArrowRight");
    await page.eval("document.getElementById('zoomOut').click()"); await sleep(60);
    for (let i = 0; i < 4; i++) await there("ArrowUp");
    await page.eval("document.querySelector('[data-layer=mansion]').click(); document.querySelector('[data-layer=trail]').click()"); await sleep(50);
    await page.eval("document.getElementById('zoomOut').click()"); await sleep(30);
    await page.eval("document.getElementById('zoomIn').click()"); await sleep(70);
    for (let i = 0; i < 5; i++) await there("ArrowLeft");
    await page.eval("document.getElementById('zoomOut').click()"); await sleep(40);
  }
  await page.eval("document.getElementById('map').focus()");
  await settle();
  const first = await state();
  await there("ArrowRight"); await settle(); await there("ArrowLeft"); await settle();
  const again = await state();
  ok(first === again, "slow device: after a flurry of moves the idle map is complete", [first, again]);
  ok(/stronghold=[1-9]/.test(first) && /village=[1-9]/.test(first), "slow device: strongholds and villages arrived", first);
  // the same for a seed typed while the old one is still being worked out
  await page.type("slow-seed-1"); await sleep(80); await page.type("slow-seed-2"); await sleep(120); for (let i = 0; i < 3; i++) await there("ArrowDown");
  await settle();
  const typed = await state();
  await there("ArrowRight"); await settle(); await there("ArrowLeft"); await settle();
  ok(typed === await state(), "slow device: and after a seed typed mid-flight", typed);
  ok(page.errors.length === 0 && page.outside.length === 0, "slow device: no errors", [page.errors, page.outside]);
  await page.close();
}

// ---------------------------------------------------------------- the empty box it opens on, at both widths
for (const size of [{ width: 1280, height: 800 }, { width: 390, height: 780, dpr: 2, mobile: true, touch: true }]) {
  const page = await open(size), at = size.mobile ? "phone" : "desktop";
  page.bare = true;
  await page.goto(BASE + "/seed", "!!document.getElementById('seedView').dataset.engine");
  await page.idle(); await sleep(300);
  ok(await page.eval("document.getElementById('seedIn').value === '' && document.title === 'Seed map'"), at + ": the Seed map opens on an empty box");
  ok(await page.text("stamp") === "Seed map · not your world", at + ": the stamp names no seed", await page.text("stamp"));
  ok(await page.text("measure") === "Type a seed to see its map.", at + ": and it says what to do", await page.text("measure"));
  ok(await page.eval("Array.from(document.querySelectorAll('[data-count]')).every((e) => e.textContent === '' || e.textContent === '0')"), at + ": nothing is counted, because nothing is drawn");
  // the seed and its version are the first thing in the menu, and reachable at once
  const place = await page.eval("(() => { const s = document.getElementById('seedIn').getBoundingClientRect(), v = (document.querySelector('.mm-seedform .tsel') || document.getElementById('verSel')).getBoundingClientRect(), h = document.querySelector('.mm-ph').getBoundingClientRect(), p = document.getElementById('panel'), b = document.querySelector('.mm-bar'); return { inMenu: p.contains(document.getElementById('seedIn')) && p.contains(document.getElementById('verSel')) && !b.querySelector('input, select'), order: s.top < v.top && v.bottom <= h.top + 1, seen: getComputedStyle(p).visibility === 'visible' && s.width > 100 && s.top >= 0 && s.bottom <= innerHeight && s.right <= innerWidth, open: document.getElementById('menuBtn').getAttribute('aria-expanded') }; })()");
  ok(place.inMenu && place.order && place.seen, at + ": the seed box and the version are at the top of the menu, on screen", place);
  if (size.mobile) ok(place.open === "true", "phone: with no seed yet the menu (where the seed box is) is open", place);
  await page.type("  12345  "); await page.idle();
  ok(await page.text("stamp") === "Seed map · 12345 · not your world", at + ": typed, the stamp names the seed", await page.text("stamp"));
  await page.type("<b>x</b>"); await page.idle();
  ok(await page.text("stamp") === "Seed map · <b>x</b> · not your world" && await page.eval("document.getElementById('stamp').children.length === 0"), at + ": as text, never as markup");
  await page.type("a".repeat(32)); await page.idle();
  ok(await page.eval("(() => { const r = document.getElementById('stamp').getBoundingClientRect(), m = document.getElementById('map').getBoundingClientRect(); return r.left >= m.left && r.right <= m.right && r.height < 40; })()"), at + ": a long seed keeps the stamp on one line inside the map");
  await page.type(""); await page.idle();
  ok(await page.text("stamp") === "Seed map · not your world", at + ": emptied, it names none again");
  ok(!(await seen()).some((r) => r.path.startsWith("/api/")) && page.outside.length === 0 && page.errors.length === 0, at + ": none of that called an API, left the machine or logged an error", [page.outside, page.errors]);
  if (SHOTS) { await page.type("friendly-llama"); await page.idle(); await page.shot(join(SHOTS, "seedmap-menu-" + at + ".png")); }
  await page.close();
}

// ---------------------------------------------------------------- phone
{
  const page = await open({ width: 390, height: 780, dpr: 2, mobile: true, touch: true });
  await page.goto(BASE + "/seed", "!!document.getElementById('seedView').dataset.engine");
  await page.idle();
  ok(page.errors.length === 0, "phone: no errors", page.errors);
  ok(await page.eval("document.getElementById('menuBtn').getAttribute('aria-expanded') === 'false' && getComputedStyle(document.getElementById('panel')).visibility === 'hidden'"), "phone: the menu starts closed");
  ok(await page.eval("document.documentElement.scrollWidth <= innerWidth && document.getElementById('seedIn').getBoundingClientRect().right <= innerWidth"), "phone: nothing wider than the screen");
  ok(await page.eval("Array.from(document.querySelectorAll('.mm-bar .btn, .mm-float .btn')).every((b) => b.getBoundingClientRect().height >= 40)"), "phone: buttons are big enough to tap");
  ok(await page.eval("['seedIn', 'verSel', 'fromSel'].every((id) => parseFloat(getComputedStyle(document.getElementById(id)).fontSize) >= 16)"), "phone: text boxes are 16 px, so an iPhone does not zoom in on them");
  ok(await page.text("measure") === "Tap a marker to name it. Press Measure to measure.", "phone: the sign says tap", await page.text("measure"));
  await page.eval("document.getElementById('measBtn').click()"); await sleep(150);
  ok(await page.text("measure") === "Tap a place to measure from X 0, Z 0 \u00b7 Measure again to finish", "phone: the hint says tap, and how to finish without a keyboard", await page.text("measure"));
  ok(await page.eval("(() => { const b = document.getElementById('measBtn').getBoundingClientRect(); return b.height >= 40 && b.left >= 0 && b.right <= innerWidth; })()"), "phone: the Measure button is finger-sized and on the screen");
  if (SHOTS) await page.shot(join(SHOTS, "seed-phone-measure.png"));
  await page.eval("document.getElementById('measBtn').click()"); await sleep(150);
  if (SHOTS) await page.shot(join(SHOTS, "seed-phone.png"));
  const box = await page.box();
  // one finger drags
  await page.touch("touchStart", [[box.x + 200, box.y + 300]]); await page.touch("touchMove", [[box.x + 160, box.y + 300]]); await page.touch("touchMove", [[box.x + 100, box.y + 300]]); await page.touch("touchEnd", []);
  await sleep(200);
  ok((await page.text("coords")).startsWith("X 400 · Z 0"), "phone: a finger drags the map", await page.text("coords"));
  // two fingers pinch (apart: zoom in)
  await page.touch("touchStart", [[box.x + 150, box.y + 300, 0], [box.x + 240, box.y + 300, 1]]);
  await page.touch("touchMove", [[box.x + 105, box.y + 300, 0], [box.x + 285, box.y + 300, 1]]);
  await page.touch("touchEnd", []);
  await page.idle();
  ok(await page.eval("document.getElementById('zoomIn').disabled === false") && (await page.text("coords")).length > 0, "phone: pinching zooms");
  await page.eval("document.getElementById('menuBtn').click()"); await sleep(400);
  ok(await page.eval("getComputedStyle(document.getElementById('panel')).visibility === 'visible' && document.getElementById('panel').getBoundingClientRect().bottom <= innerHeight + 1 && document.getElementById('panel').getBoundingClientRect().top > 100"), "phone: the menu opens as a sheet from the bottom");
  if (SHOTS) await page.shot(join(SHOTS, "seed-phone-menu.png"));
  // Find is in that sheet, and the sheet covers the map: a find closes it, so what was found can be seen
  await page.eval("(() => { const e = document.getElementById('findSel'); e.value = 's:mansion'; document.getElementById('findBtn').click(); })()");
  await page.waitFor("document.getElementById('seedView').dataset.finding === '0'", 60000); await sleep(400); await page.idle();
  const seenOnPhone = await page.eval("(() => { const p = document.getElementById('panel'), c = document.getElementById('map').getBoundingClientRect(); return { menu: document.getElementById('menuBtn').getAttribute('aria-expanded'), sheet: getComputedStyle(p).visibility, sign: document.getElementById('measure').textContent, on: document.querySelector('[data-count=mansion]') ? document.querySelector('[data-count=mansion]').textContent : '', top: document.elementFromPoint(c.left + c.width / 2, c.top + c.height / 2) === document.getElementById('map') }; })()");
  ok(seenOnPhone.menu === "false" && seenOnPhone.sheet === "hidden" && seenOnPhone.top && /to Woodland mansion at -?\d+, -?\d+/.test(seenOnPhone.sign) && +seenOnPhone.on >= 1, "phone: a find closes the menu, and the place found is in view", seenOnPhone);
  if (SHOTS) await page.shot(join(SHOTS, "seed-phone-find.png"));
  ok(page.outside.length === 0 && page.errors.length === 0, "phone: nothing left the machine, no errors", [page.outside, page.errors]);
  await page.close();
}

// ---------------------------------------------------------------- keyboard only, the small print, links
{
  const page = await open({ width: 1280, height: 800 });
  await page.goto(BASE + "/seed", "!!document.getElementById('seedView').dataset.engine");
  await page.idle();
  const box = await page.box(), mid = [box.w / 2, box.h / 2];
  await page.eval("document.getElementById('map').focus()");
  await page.tapKey("m"); await sleep(120);
  ok(/^.+ at -?\d+, -?\d+ predicted$/.test(await page.text("measure")) && !/ blocks /.test(await page.text("measure")), "keys, not measuring: M names the nearest marker", await page.text("measure"));
  await page.tapKey("Escape"); await sleep(80);
  await page.eval("document.getElementById('measBtn').click(); document.getElementById('map').focus()"); await sleep(120);
  await page.tapKey("m"); await sleep(120);
  const one = await page.text("measure");
  ok(/^[\d,]+ blocks [NESW]{1,2}X 0, Z 0 to .+ at -?\d+, -?\d+ predicted/.test(one), "keys: M measures to the nearest marker", one);
  ok(JSON.stringify(await page.pixel(mid[0], mid[1])) === "[255,255,160]", "keys: the middle of the view is marked", await page.pixel(mid[0], mid[1]));
  await page.tapKey("m"); await sleep(120);
  const two = await page.text("measure");
  ok(two !== one && / predicted/.test(two), "keys: M again steps to the next one", two);
  await page.eval("document.getElementById('map').dispatchEvent(new KeyboardEvent('keydown', { key: 'M', shiftKey: true, bubbles: true }))"); await sleep(120);
  ok(await page.text("measure") === one, "keys: Shift+M steps back", await page.text("measure"));
  await page.tapKey("Escape"); await sleep(120);
  ok(await page.text("measure") === "Click a marker to name it. Press Measure to measure.", "keys: Escape clears", await page.text("measure"));
  ok(await page.eval("document.getElementById('measBtn').getAttribute('aria-pressed')") === "false", "keys: and Escape ends measuring");
  await page.tapKey("ArrowRight"); await page.tapKey("ArrowRight"); await page.tapKey("ArrowDown"); await sleep(120);
  ok((await page.text("coords")).startsWith("X 192 · Z 96"), "keys: the readout follows the middle", await page.text("coords"));
  await page.mouse("mouseMoved", box.x + 40, box.y + 300); await sleep(120);
  ok(JSON.stringify(await page.pixel(mid[0], mid[1])) !== "[255,255,160]", "keys: the mark goes when the mouse takes over", await page.pixel(mid[0], mid[1]));
  await page.eval("document.querySelector('[data-layer=village]').click(); document.querySelector('[data-layer=temple]').click(); document.querySelector('[data-layer=rportal]').click(); document.getElementById('map').focus()");
  await page.tapKey("Enter"); await sleep(120);
  ok(await page.text("measure") === "Click a marker to name it. Press Measure to measure.", "keys, not measuring: Enter measures nothing", await page.text("measure"));
  await page.eval("document.getElementById('measBtn').click(); document.getElementById('map').focus()"); await sleep(120);
  await page.tapKey("Enter"); await sleep(120);
  ok((await page.text("measure")).startsWith("215 blocks SEX 0, Z 0 to Clicked point at 192, 96"), "keys: Enter measures to the middle", await page.text("measure"));
  ok(await page.eval("Array.from(document.querySelectorAll('.mm-tw')).length === 4 && Array.from(document.querySelectorAll('.mm-tw')).every((n) => n.getAttribute('aria-hidden') === 'true')"), "the fold arrows are not read aloud");

  // the small print: at the foot of the menu, smaller than the layers, detail folded away
  const foot = await page.eval("(() => { const f = document.querySelector('.mm-foot').getBoundingClientRect(), p = document.getElementById('panel').getBoundingClientRect(), g = document.getElementById('groups').getBoundingClientRect(), d = document.querySelector('.mm-about'); return { below: f.top >= g.bottom, pinned: document.querySelector('.mm-panel-in').lastElementChild === document.querySelector('.mm-foot') && p.width > 0, gap: f.top - g.bottom, open: d.open, size: parseFloat(getComputedStyle(document.querySelector('.mm-foot')).fontSize), row: parseFloat(getComputedStyle(document.querySelector('[data-layer]')).fontSize), tall: f.height, stamp: document.getElementById('stamp').textContent }; })()");
  ok(foot.below && foot.pinned && foot.gap >= 4 && !foot.open && foot.size < foot.row && foot.tall < 130 && foot.stamp === "Seed map · friendly-llama · not your world", "the small print is small, folded, and at the foot of the menu", foot);
  if (SHOTS) await page.shot(join(SHOTS, "seed-desktop.png"));
  await page.eval("document.querySelector('.mm-about summary').click(); document.querySelector('.mm-foot').scrollIntoView({ block: 'end' })"); await sleep(150);
  ok(await page.eval("document.querySelector('.mm-about').open && document.querySelector('.mm-about p').getBoundingClientRect().height > 20 && document.querySelector('.mm-foot').getBoundingClientRect().bottom <= innerHeight + 1"), "the i opens how accurate it is");
  if (SHOTS) await page.shot(join(SHOTS, "seed-about-open.png"));

  // Copy link: the seed goes after the "#", where no server is sent it
  await page.eval("window.__copied = []; Object.defineProperty(navigator, 'clipboard', { configurable: true, value: { writeText: (t) => { window.__copied.push(t); return Promise.resolve(); } } })");
  await page.type("two words & more"); await page.idle();
  await page.eval("(() => { const s = document.getElementById('verSel'); s.value = '1.19.4'; s.dispatchEvent(new Event('change', { bubbles: true })); })()"); await page.idle();
  const want = await page.text("seedNumberText");
  await page.eval("document.getElementById('copyLink').click()"); await sleep(150);
  const copied = await page.eval("window.__copied");
  ok(copied.length === 1 && copied[0] === BASE + "/seed#seed=two%20words%20%26%20more&v=1.19.4", "Copy link makes a link with the seed after the #", copied);
  ok(await page.text("measure") === "Link to this seed copied.", "and says so", await page.text("measure"));
  ok(await page.eval("location.hash === '' && location.pathname === '/seed'"), "the address itself stays bare");
  const before = (await seen()).length;
  await page.close();

  // opening that link: the same seed and version, the address cleaned, and the server never told
  const other = await open({ width: 1280, height: 800 });
  await other.goto(copied[0], "!!document.getElementById('seedView').dataset.engine");
  await other.idle();
  ok(await other.eval("document.getElementById('seedIn').value === 'two words & more' && document.getElementById('verSel').value === '1.19.4'") && await other.text("seedNumberText") === want, "a copied link opens the same seed and version", await other.text("seedNumberText"));
  ok(await other.eval("location.hash === '' && location.pathname === '/seed' && location.href.indexOf('#') < 0"), "the seed is taken out of the address once read");
  const after = (await seen()).slice(before);
  ok(after.length > 0 && !JSON.stringify(after).includes("words") && after.every((r) => r.path === "/seed" || r.path.startsWith("/static/")), "the server saw no seed from the link", after.map((r) => r.path + "?" + r.query));
  // a link pasted into the tab that is already open
  await other.eval("location.hash = 'seed=12345&v=1.21.4'"); await sleep(300); await other.idle();
  ok(await other.eval("document.getElementById('seedIn').value === '12345' && document.getElementById('verSel').value === '1.21.4' && location.hash === '' && document.getElementById('seedNumber').hidden"), "a link pasted into the open tab is read too");
  await other.eval("location.hash = 'seed=%E0%A4%A&v=9.9.9&x=<img src=x onerror=document.title=1>'"); await sleep(300); await other.idle();
  ok(await other.eval("document.getElementById('seedIn').value === '12345' && document.getElementById('verSel').value === '1.21.4' && document.title === 'Seed map' && !document.querySelector('img')"), "a broken or hostile link changes nothing");

  // a seed in the path, as people will try
  await other.goto(BASE + "/seed/-3758564597907581668", "!!document.getElementById('seedView') && !!document.getElementById('seedView').dataset.engine");
  await other.idle();
  ok(await other.eval("location.pathname === '/seed' && location.hash === '' && document.getElementById('seedIn').value === '-3758564597907581668' && document.getElementById('seedNumber').hidden"), "/seed/<seed> opens the viewer on that seed", await other.eval("location.href + ' ' + document.getElementById('seedIn').value"));
  ok(await other.text("stamp") === "Seed map · -3758564597907581668 · not your world" && (await other.text("coords")).length > 12, "and draws it", [await other.text("stamp"), await other.text("coords")]);
  await other.goto(BASE + "/seed/" + encodeURIComponent("hello there/x") + "/", "!!document.getElementById('seedView') && !!document.getElementById('seedView').dataset.engine");
  await other.idle();
  ok(await other.eval("location.pathname === '/seed' && document.getElementById('seedIn').value === 'hello there/x'"), "words in the path work too", await other.eval("document.getElementById('seedIn').value"));
  ok(other.errors.length === 0 && other.outside.length === 0, "links: no errors", [other.errors, other.outside]);
  await other.close();
}

// ---------------------------------------------------------------- more layers, spawn, go to, find, highlight
{
  const page = await open({ width: 1280, height: 800 });
  await page.goto(BASE + "/seed", "!!document.getElementById('seedView').dataset.engine");
  await page.idle();
  const box = await page.box(), mid = [box.w / 2, box.h / 2];
  const count = (id) => page.eval("(() => { const n = document.querySelector('[data-count=" + id + "]'); return n ? +n.textContent : -1; })()");
  const set = (id, value) => page.eval("(() => { const e = document.getElementById(" + JSON.stringify(id) + "); e.value = " + JSON.stringify(value) + "; e.dispatchEvent(new Event(e.tagName === 'SELECT' ? 'change' : 'input', { bubbles: true })); })()");
  const pick = (id, text) => page.eval("(() => { const e = document.getElementById(" + JSON.stringify(id) + "), o = Array.from(e.options).find((q) => q.textContent === " + JSON.stringify(text) + "); if (!o) return false; e.value = o.value; e.dispatchEvent(new Event('change', { bubbles: true })); return true; })()");
  const found = async () => { await page.waitFor("document.getElementById('seedView').dataset.finding === '0'", 60000); await page.idle(); };
  const picture = () => page.eval("(() => { const c = document.getElementById('map'), d = c.getContext('2d').getImageData(0, 0, c.width, c.height).data; let h = 2166136261, sum = 0; for (let i = 0; i < d.length; i += 4) { h ^= d[i] + d[i + 1] * 256 + d[i + 2] * 65536; h = Math.imul(h, 16777619); sum += d[i] + d[i + 1] + d[i + 2]; } return [h >>> 0, Math.round(sum / (d.length / 4))]; })()");
  const engine = (call) => page.eval("(async () => { const m = SeedMap.connect({ worker: seedmapWorker.href, engine: seedmapEngine.href, wasm: seedmapWasm.href, workers: 1 }); await m.ready; const seed = SeedEngine.parseSeed('friendly-llama'); const r = await (" + call + "); m.close(); return Array.from(r); })()");

  // the spawn point is marked from the start; the many small things are folded away and off
  const spawn = await engine("m.spawn({ seed, version: '1.20.1' })");
  ok(await count("spawn") === 1 && await count("outpost") >= 0, "the world spawn is marked", [spawn, await count("spawn")]);
  const groups = await page.eval("Array.from(document.querySelectorAll('[data-group]')).map((g) => [g.dataset.group, g.getAttribute('aria-expanded'), g.textContent])");
  ok(JSON.stringify(groups.map((g) => g.slice(0, 2))) === '[["pred","true"],["ocean","false"],["under","false"],["tool","true"]]' && groups[1][2].endsWith("0 on") && groups[2][2].endsWith("0 on"), "Ocean and Underground start folded, with nothing on", groups);
  await page.eval("(() => { const b = document.getElementById('measBtn'); if (b.getAttribute('aria-pressed') !== 'true') b.click(); document.getElementById('map').focus(); })()"); await sleep(120);   // measuring (this is a fresh page)
  await page.mouse("mouseMoved", box.x + mid[0] + spawn[0] * 0.5, box.y + mid[1] + spawn[1] * 0.5);
  await page.click(box.x + mid[0] + spawn[0] * 0.5, box.y + mid[1] + spawn[1] * 0.5); await sleep(150);
  ok((await page.text("measure")).includes("X 0, Z 0 to World spawn at " + spawn[0] + ", " + spawn[1]), "measuring to the spawn point", await page.text("measure"));
  await page.tapKey("Escape");

  // Underground: one layer that shows at this zoom, one that asks you to come closer
  await page.eval("document.querySelector('[data-group=under]').click()"); await sleep(80);
  ok(JSON.stringify(await page.eval("Array.from(document.querySelectorAll('[data-group=under] ~ [data-layer]')).map((b) => b.dataset.layer).filter((l) => l !== 'grid')")) === '["city","mineshaft","geode"]', "Underground in 1.20.1: no trial chambers yet", await page.eval("Array.from(document.querySelectorAll('[data-layer]')).map((b) => b.dataset.layer)"));
  await page.eval("document.querySelector('[data-layer=mineshaft]').click()"); await page.idle();
  ok(await count("mineshaft") > 3, "mineshafts are drawn", await count("mineshaft"));
  await page.eval("document.querySelector('[data-layer=geode]').click()"); await page.idle();
  ok(await page.text("measure") === "Zoom in to see amethyst geodes." && await count("geode") === 0, "geodes wait until you zoom in", await page.text("measure"));
  await page.eval("document.getElementById('zoomIn').click()"); await page.idle();
  ok(await count("geode") > 20, "and are drawn then", await count("geode"));
  if (SHOTS) await page.shot(join(SHOTS, "seed-underground.png"));
  await page.eval("document.querySelector('[data-layer=geode]').click(); document.querySelector('[data-layer=mineshaft]').click(); document.getElementById('zoomOut').click()"); await page.idle();
  await set("verSel", "1.21.4"); await page.idle();
  ok(await page.eval("!!document.querySelector('[data-layer=trial]')"), "trial chambers from 1.21 on");
  await page.eval("document.querySelector('[data-group=ocean]').click(); document.querySelector('[data-layer=shipwreck]').click(); document.querySelector('[data-layer=oceanruin]').click(); document.querySelector('[data-layer=treasure]').click(); document.querySelector('[data-layer=trial]').click()"); await page.idle();
  ok(await count("shipwreck") + await count("oceanruin") > 3 && await count("trial") > 0, "shipwrecks, ocean ruins and trial chambers are drawn", [await count("shipwreck"), await count("oceanruin"), await count("treasure"), await count("trial")]);
  if (SHOTS) await page.shot(join(SHOTS, "seed-ocean.png"));
  await page.eval("document.querySelector('[data-layer=shipwreck]').click(); document.querySelector('[data-layer=oceanruin]').click(); document.querySelector('[data-layer=treasure]').click(); document.querySelector('[data-layer=trial]').click(); document.querySelector('[data-group=ocean]').click(); document.querySelector('[data-group=under]').click()");
  await set("verSel", "1.20.1"); await page.idle();

  // go to coordinates
  await set("goX", "abc"); await set("goZ", "5"); await page.eval("document.getElementById('goBtn').click()"); await sleep(100);
  ok(await page.text("measure") === "Type whole numbers for X and Z.", "go to refuses what is not a number", await page.text("measure"));
  await set("goX", " 1000 "); await set("goZ", "-2000"); await page.eval("document.getElementById('goBtn').click()"); await page.idle(); await sleep(2700);
  ok((await page.text("coords")).startsWith("X 1000 · Z -2000") && (await page.text("measure")).startsWith("2,236 blocks NNE".slice(0, 12)) && (await page.text("measure")).includes("X 0, Z 0 to X 1000, Z -2000 at 1000, -2000"), "go to jumps there and measures to it", [await page.text("coords"), await page.text("measure")]);
  await set("goZ", "99999999"); await page.eval("document.getElementById('goZ').dispatchEvent(new KeyboardEvent('keyup', { key: 'Enter', bubbles: true, cancelable: true }))"); await page.idle();
  ok((await page.text("coords")).startsWith("X 1000 · Z 29990000"), "Enter works, and the world's edge is the limit", await page.text("coords"));

  // find the nearest structure, from a typed point
  await set("goX", "100"); await set("goZ", "-200");
  ok(await pick("findSel", "Woodland mansion"), "mansions are in the list");
  await page.eval("document.getElementById('findBtn').click()"); await found();
  const mansion = await engine("m.nearestStructure({ seed, version: '1.20.1', kind: 'mansion', x: 100, z: -200 })");
  const far = Math.round(Math.hypot(mansion[0] - 100, mansion[1] + 200)).toLocaleString("en-US");
  ok((await page.text("measure")).startsWith(far + " blocks ") && (await page.text("measure")).includes("X 100, Z -200 to Woodland mansion at " + mansion[0] + ", " + mansion[1] + " predicted"), "find nearest: distance and bearing on the sign", [mansion, await page.text("measure")]);
  ok(await page.eval("document.querySelector('[data-layer=mansion]').getAttribute('aria-checked') === 'true' && document.getElementById('fromSel').value === 'point'") && await count("mansion") >= 1, "its layer is switched on and it is in view");
  if (SHOTS) await page.shot(join(SHOTS, "seed-find.png"));
  // from the middle of the view when the boxes are empty; a stronghold
  await set("goX", ""); await set("goZ", ""); await pick("findSel", "Stronghold");
  const here = await page.eval("document.getElementById('coords').firstChild.textContent");
  await page.mouse("mouseMoved", box.x + mid[0], box.y + mid[1]); await sleep(80);
  const centre = (await page.text("coords")).match(/^X (-?\d+) · Z (-?\d+)/).slice(1).map(Number);
  await page.eval("document.getElementById('findBtn').click()"); await found();
  ok(new RegExp("^[\\d,]+ blocks [NESW]{1,2}X " + centre[0] + ", Z " + centre[1] + " to Stronghold at -?\\d+, -?\\d+ predicted").test(await page.text("measure")), "find nearest from the middle of the view", [here, centre, await page.text("measure")]);

  // find the nearest biome, and pick one out
  await set("goX", "0"); await set("goZ", "0");
  ok(await pick("findSel", "Mushroom fields") && !(await pick("findSel", "Deep dark")) && !(await pick("findSel", "Pale garden")) && !(await pick("findSel", "Warped forest")), "the biome list is this version's and this dimension's surface biomes");
  await pick("findSel", "Mushroom fields");
  await page.eval("document.getElementById('findBtn').click()"); await found();
  const sign = await page.text("measure"), spot = sign.match(/to Mushroom fields at (-?\d+), (-?\d+) predicted/);
  ok(!!spot && sign.includes("X 0, Z 0 to Mushroom fields"), "find nearest biome", sign);
  if (spot) {
    const z = await page.eval("document.getElementById('zoomIn').disabled"), c = await page.eval("document.getElementById('coords').textContent");
    await set("goX", spot[1]); await set("goZ", spot[2]); await page.eval("document.getElementById('goBtn').click()"); await page.idle();
    await page.mouse("mouseMoved", box.x + mid[0], box.y + mid[1]); await sleep(120);
    ok((await page.text("coords")).includes("Mushroom fields"), "and the map agrees it is that biome there", [await page.text("coords"), z, c]);
  }
  await set("goX", "0"); await set("goZ", "0"); await page.eval("document.getElementById('goBtn').click()"); await page.tapKey("Escape"); await page.idle();
  await page.eval("document.getElementById('map').focus()"); await page.tapKey("Escape"); await page.mouse("mouseMoved", box.x + 30, box.y + 400); await sleep(2800);
  const plain = await picture();
  ok(await pick("hiSel", "Desert"), "the highlight list has the biomes"); await sleep(250);
  const lit = await picture();
  ok(lit[1] < plain[1] * 0.75 && lit[0] !== plain[0], "picking a biome dims the rest of the map", [plain, lit]);
  const desert = await page.eval("(() => { const c = document.getElementById('map'), d = c.getContext('2d').getImageData(0, 0, c.width, c.height).data; let n = 0; for (let i = 0; i < d.length; i += 4) if (d[i] === 205 && d[i + 1] === 191 && d[i + 2] === 126) n++; return n; })()");
  ok(desert > 5000, "and the biome itself keeps its colour", desert);
  if (SHOTS) await page.shot(join(SHOTS, "seed-highlight.png"));
  await pick("hiSel", "None"); await sleep(250);
  ok(JSON.stringify(await picture()) === JSON.stringify(plain), "None puts the map back exactly", [plain, await picture()]);

  // the other dimensions: their own lists, ships and gateways
  await pick("hiSel", "Desert");
  await page.eval("document.querySelector('[data-dim=nether]').click()"); await page.idle();
  ok(await pick("findSel", "Nether fortress") && !(await pick("findSel", "Village")) && await pick("hiSel", "Warped forest") && !(await pick("hiSel", "Desert")), "the Nether's own things to find");
  await pick("hiSel", "None");
  await page.eval("document.querySelector('[data-dim=end]').click()"); await page.idle();
  ok(await page.eval("document.getElementById('hiSel').value === ''"), "a highlight does not follow you to another dimension");
  await page.eval("document.getElementById('zoomOut').click(); document.getElementById('zoomOut').click()"); await page.idle();
  ok(await count("ship") > 0 && await count("ship") <= await count("endcity"), "End ships: some cities have one", [await count("ship"), await count("endcity")]);
  await page.eval("document.getElementById('zoomIn').click(); document.querySelector('[data-layer=gateway]').click()"); await page.idle();
  ok(await count("gateway") >= 40, "End gateways: the twenty round the island and their exits", await count("gateway"));
  await page.eval("document.getElementById('zoomOut').click()"); await page.idle();
  ok(await count("gateway") === 0 && await page.text("measure") === "Zoom in to see end gateways.", "zoomed out, no gateway is drawn, as the sign says", [await count("gateway"), await page.text("measure")]);
  await page.eval("document.getElementById('zoomIn').click()"); await page.idle();
  await pick("findSel", "End ship"); await set("goX", ""); await set("goZ", "");
  await page.eval("document.getElementById('findBtn').click()"); await found();
  ok(/to End ship at -?\d+, -?\d+ predicted/.test(await page.text("measure")), "find nearest End ship", await page.text("measure"));
  if (SHOTS) await page.shot(join(SHOTS, "seed-end.png"));
  ok(page.errors.length === 0 && page.outside.length === 0, "more layers: no errors, nothing left the machine", [page.errors, page.outside]);
  const paths = (await seen()).map((r) => r.path);
  ok(paths.every((p) => p === "/" || p.startsWith("/seed") || p.startsWith("/static/")) && !JSON.stringify(await seen()).includes("llama"), "and finding things asked the server nothing");

  // zoom nits: a glide stops for a new dimension and for a press of the mouse
  const zoomOf = async () => { await page.mouse("mouseMoved", box.x + mid[0] + 300, box.y + mid[1]); await sleep(60); const a = +(await page.text("coords")).match(/^X (-?\d+)/)[1]; await page.mouse("mouseMoved", box.x + mid[0] - 300, box.y + mid[1]); await sleep(60); return 600 / (a - +(await page.text("coords")).match(/^X (-?\d+)/)[1]); };
  const burst = (dy) => page.eval("(() => { for (let i = 0; i < 12; i++) document.getElementById('map').dispatchEvent(new WheelEvent('wheel', { deltaY: " + dy + ", clientX: " + (box.x + mid[0]) + ", clientY: " + (box.y + mid[1]) + ", bubbles: true, cancelable: true })); })()");
  await page.eval("(() => { for (let i = 0; i < 12; i++) document.getElementById('map').dispatchEvent(new WheelEvent('wheel', { deltaY: 400, clientX: " + (box.x + mid[0]) + ", clientY: " + (box.y + mid[1]) + ", bubbles: true, cancelable: true })); document.querySelector('[data-dim=over]').click(); })()");
  await sleep(600); await page.idle();
  ok(Math.abs(await zoomOf() - 0.5) < 0.02, "a zoom still gliding does not carry into another dimension", await zoomOf());
  await page.eval("(() => { for (let i = 0; i < 12; i++) document.getElementById('map').dispatchEvent(new WheelEvent('wheel', { deltaY: 400, clientX: 700, clientY: 400, bubbles: true, cancelable: true })); document.getElementById('map').dispatchEvent(new PointerEvent('pointerdown', { pointerId: 7, pointerType: 'mouse', clientX: 700, clientY: 400, bubbles: true })); document.getElementById('map').dispatchEvent(new PointerEvent('pointerup', { pointerId: 7, pointerType: 'mouse', clientX: 700, clientY: 400, bubbles: true })); })()");
  await sleep(600); await page.idle();
  ok(Math.abs(await zoomOf() - 0.5) < 0.02, "a press on the map stops the glide", await zoomOf());
  void burst;
  await page.close();

  // less motion asked for: the wheel steps at once, no glide
  const calm = await open({ width: 1280, height: 800 });
  await calm.send("Emulation.setEmulatedMedia", { features: [{ name: "prefers-reduced-motion", value: "reduce" }] });
  await calm.goto(BASE + "/seed", "!!document.getElementById('seedView').dataset.engine");
  await calm.idle();
  const step = await calm.eval("(() => { const c = document.getElementById('map'), read = () => { c.dispatchEvent(new PointerEvent('pointermove', { pointerType: 'mouse', clientX: 1000, clientY: 400, bubbles: true })); return 0; }; c.dispatchEvent(new WheelEvent('wheel', { deltaY: -100, clientX: 700, clientY: 400, bubbles: true, cancelable: true })); read(); return new Promise((done) => requestAnimationFrame(() => requestAnimationFrame(() => { const a = +document.getElementById('coords').textContent.match(/^X (-?\\d+)/)[1]; setTimeout(() => { c.dispatchEvent(new PointerEvent('pointermove', { pointerType: 'mouse', clientX: 1000, clientY: 400, bubbles: true })); requestAnimationFrame(() => requestAnimationFrame(() => done([a, +document.getElementById('coords').textContent.match(/^X (-?\\d+)/)[1]]))); }, 500); }))); })()");
  ok(step[0] === step[1] && step[0] !== 0, "reduced motion: the wheel steps at once and then stays put", step);
  await calm.close();
}

// ---------------------------------------------------------------- a search overtaken by a switch
// Every answer arrives 700 ms late. A search still under way when the dimension, the seed or the
// version changes must leave nothing behind: no "Looking for...", and never its own late answer.
{
  const page = await open({ width: 1280, height: 800 });
  await page.send("Page.addScriptToEvaluateOnNewDocument", { source: `(() => { const Real = window.Worker; window.Worker = function (url) { const w = new Real(url);
    return { postMessage: (m, t) => w.postMessage(m, t), terminate: () => w.terminate(), set onmessage(f) { w.onmessage = (e) => setTimeout(() => f(e), 700); }, set onerror(f) { w.onerror = f; } }; };
    window.__signs = []; addEventListener("DOMContentLoaded", () => new MutationObserver(() => window.__signs.push(document.getElementById("measure").textContent)).observe(document.getElementById("measure"), { childList: true, subtree: true, characterData: true })); })()` });
  await page.goto(BASE + "/seed", "!!document.getElementById('seedView').dataset.engine");
  await page.idle(90000);
  const state = () => page.eval("[document.getElementById('seedView').dataset.finding || '0', document.getElementById('measure').textContent]");
  const find = (value) => page.eval("(() => { const e = document.getElementById('findSel'); e.value = " + JSON.stringify(value) + "; document.getElementById('findBtn').click(); return e.value; })()");
  // 1. a search, then at once another dimension
  await find("s:village"); await sleep(60);
  ok((await state())[1] === "Looking for the nearest village...", "slow search: it says it is looking", await state());
  await page.eval("document.querySelector('[data-dim=nether]').click()"); await sleep(120);
  ok(JSON.stringify(await state()) === JSON.stringify(["0", "Click a marker to name it. Press Measure to measure."]), "a search dropped by a dimension switch leaves no message", await state());
  // 2. and a new search there: the old one's answer must never be shown as its result
  await page.eval("window.__signs.length = 0");
  ok(await find("s:fortress") === "s:fortress", "the Nether offers fortresses");
  await page.waitFor("document.getElementById('seedView').dataset.finding === '0'", 60000); await sleep(1800);
  const signs = await page.eval("window.__signs");
  ok(!signs.some((t) => t.includes("Village")) && /to Nether fortress at -?\d+, -?\d+ predicted/.test((await state())[1]), "an overtaken search's answer is never shown", signs);
  // 3. the same for a new seed and a new version mid-search
  await find("s:bastion"); await sleep(60);
  await page.type("another-seed"); await sleep(250);
  ok((await state())[0] === "0" && !(await state())[1].startsWith("Looking"), "a new seed mid-search leaves no message", await state());
  await page.idle(90000);
  await find("s:bastion"); await sleep(60);
  await page.eval("(() => { const s = document.getElementById('verSel'); s.value = '1.21.4'; s.dispatchEvent(new Event('change', { bubbles: true })); })()"); await sleep(150);
  ok((await state())[0] === "0" && !(await state())[1].startsWith("Looking"), "a new version mid-search leaves no message", await state());
  await sleep(2500); await page.idle(90000);
  ok(!(await state())[1].includes("Bastion") && page.errors.length === 0, "and its late answer is dropped", [await state(), page.errors]);
  await page.close();
}

// ---------------------------------------------------------------- the title page's corner
// The link to this screen must stay clear of everything else down there, whatever the status says.
for (const width of [320, 390, 768, 1280]) {
  const page = await open(width < 700 ? { width, height: 780, dpr: 2, mobile: true, touch: true } : { width, height: 800 });
  await page.goto(BASE + "/", "!!document.querySelector('.seedlink')");
  await sleep(300);
  for (const status of ["", "Nobody online · turns off after 30 min with nobody playing", "3 players online · turns off after 120 min with nobody playing · restarting soon for a backup"]) {
    const hit = await page.eval("(() => { document.getElementById('cornerStatus').textContent = " + JSON.stringify(status) + "; document.getElementById('versionText').textContent = 'Minecraft 1.21.4'; const r = (q) => document.querySelector(q).getBoundingClientRect(), words = document.createRange(); words.selectNodeContents(document.querySelector('a.seedlink')); const a = words.getBoundingClientRect(), box = r('a.seedlink'), out = []; for (const q of ['#cornerStatus', 'a.privacy', '#versionText']) { const b = r(q); if (b.width && a.left < b.right && b.left < a.right && a.top < b.bottom && b.top < a.bottom) out.push([q, Math.round(b.left), Math.round(b.top), Math.round(b.right), Math.round(b.bottom)]); } return { out, a: [Math.round(a.left), Math.round(a.top), Math.round(a.right), Math.round(a.bottom)], inside: a.left >= 0 && a.right <= innerWidth && a.bottom <= innerHeight, tall: box.height, top: document.elementFromPoint((a.left + a.right) / 2, (a.top + a.bottom) / 2) === document.querySelector('a.seedlink') }; })()");
    ok(hit.out.length === 0 && hit.inside && hit.top && hit.tall >= 24, "title page " + width + " px: the Seed map link is clear of the status, Privacy and the version (" + (status.length || "no") + " chars of status)", hit);
  }
  if (width === 320) {   // the narrowest phones: a long version label (one line or two in the footer block under the buttons) never runs into the links or the hint
    const hit = await page.eval("(() => { document.getElementById('versionText').textContent = 'Minecraft 1.21.4 · Fabric 0.16.9'; document.getElementById('playHint').classList.remove('hide'); const r = (q) => document.querySelector(q).getBoundingClientRect(), v = r('#versionText'), h = r('#playHint'), out = []; for (const q of ['a.seedlink', 'a.privacy']) { const w = document.createRange(); w.selectNodeContents(document.querySelector(q)); const a = w.getBoundingClientRect(); for (const b of [v, h]) if (a.left < b.right && b.left < a.right && a.top < b.bottom && b.top < a.bottom) out.push(q); } const res = { out, lines: Math.round(v.height / 9.8), hintClear: h.bottom <= r('a.privacy').top + 12 }; document.getElementById('versionText').textContent = 'Minecraft 1.21.4'; document.getElementById('playHint').classList.add('hide'); return res; })()");
    ok(hit.out.length === 0 && hit.lines >= 1, "title page 320 px: a long version label stays clear of the links and the hint", hit);
  }
  if (SHOTS && width <= 390) { await page.eval("document.getElementById('cornerStatus').textContent = 'Nobody online · turns off after 30 min with nobody playing'"); await page.shot(join(SHOTS, "title-phone-" + width + ".png")); }
  if (SHOTS && width === 1280) await page.shot(join(SHOTS, "title-desktop.png"));
  await page.close();
}

console.log(failed ? `${failed} FAILED, ${passed} passed` : `all ${passed} checks passed`);
process.exit(failed ? 1 : 0);
