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
  ok(await page.text("stamp") === "Seed viewer · not your world", "labelled as not the server's world");
  ok(await page.text("seedNumberText") === "601361555", "the seed as a number", await page.text("seedNumberText"));
  ok(await page.text("measure") === "Click a marker or the map to measure.", "the sign's first line", await page.text("measure"));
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

  // click a marker: distance on the sign, marked as a prediction
  if (inView.length) {
    const v = inView[0];
    await page.click(box.x + v[2], box.y + v[3]); await sleep(150);
    const sign = await page.text("measure"), dist = Math.round(Math.hypot(v[0], v[1])).toLocaleString("en-US");
    ok(sign.startsWith(dist + " blocks ") && sign.includes("X 0, Z 0 to Village at " + v[0] + ", " + v[1]) && sign.includes("predicted") && sign.includes("through the Nether"), "measuring to a village", sign);
    if (SHOTS) await page.shot(join(SHOTS, "seed-measure.png"));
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
  ok(grp[0][0] === "false" && grp[0][1] === 1 && grp[0][2] === "pred" && grp[1] === 10, "a group folds away and keeps the focus", grp);

  // the other dimensions and versions
  await page.eval("document.querySelector('[data-dim=nether]').click()"); await page.idle();
  ok(await page.eval("document.querySelector('[data-dim=nether]').getAttribute('aria-pressed') === 'true' && document.querySelector('[data-dim=over]').getAttribute('aria-pressed') === 'false'"), "the dimension button is pressed");
  ok(JSON.stringify(await page.eval("Array.from(document.querySelectorAll('[data-layer]')).map((b) => b.dataset.layer)")) === '["biomes","rportal","fortress","bastion","grid"]', "the Nether's own layers");
  ok(/Overworld -?\d+, -?\d+chunk/.test(await page.text("coords")) && /(Nether wastes|Soul sand valley|Crimson forest|Warped forest|Basalt deltas)/.test(await page.text("coords")), "a Nether biome and Overworld coordinates", await page.text("coords"));
  if (SHOTS) await page.shot(join(SHOTS, "seed-nether.png"));
  await page.eval("document.querySelector('[data-dim=end]').click()"); await page.idle();
  ok(JSON.stringify(await page.eval("Array.from(document.querySelectorAll('[data-layer]')).map((b) => b.dataset.layer)")) === '["biomes","endcity","grid"]', "the End's own layers");
  ok((await page.text("coords")).startsWith("X 0 · Z 0The end"), "the End's main island", await page.text("coords"));
  if (SHOTS) await page.shot(join(SHOTS, "seed-end.png"));
  await page.eval("document.querySelector('[data-dim=over]').click()"); await page.idle();
  await page.eval("(() => { const s = document.getElementById('verSel'); s.value = '1.18.2'; s.dispatchEvent(new Event('change', { bubbles: true })); })()"); await page.idle();
  ok(!(await page.eval("!!document.querySelector('[data-layer=city]')")), "no ancient cities before 1.19");
  await page.eval("(() => { const s = document.getElementById('verSel'); s.value = '1.21.4'; s.dispatchEvent(new Event('change', { bubbles: true })); })()"); await page.idle();
  ok(await page.eval("!!document.querySelector('[data-layer=city]')"), "ancient cities from 1.19 on");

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
  ok(await page.eval("document.title === 'Seed viewer' && !document.querySelector('img') && document.getElementById('seedNumberText').children.length === 0"), "typed text never becomes markup");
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
  ok(await page.eval("document.getElementById('backLink').getAttribute('href') === '/'"), "Back goes to the title page");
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
    await page.eval("document.querySelector('[data-layer=mansion]').click(); document.querySelector('[data-layer=city]').click()"); await sleep(50);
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
  ok(await page.text("measure") === "Tap a marker or the map to measure.", "phone: the sign says tap", await page.text("measure"));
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
  const one = await page.text("measure");
  ok(/^[\d,]+ blocks [NESW]{1,2}X 0, Z 0 to .+ at -?\d+, -?\d+ predicted/.test(one), "keys: M measures to the nearest marker", one);
  ok(JSON.stringify(await page.pixel(mid[0], mid[1])) === "[255,255,160]", "keys: the middle of the view is marked", await page.pixel(mid[0], mid[1]));
  await page.tapKey("m"); await sleep(120);
  const two = await page.text("measure");
  ok(two !== one && / predicted/.test(two), "keys: M again steps to the next one", two);
  await page.eval("document.getElementById('map').dispatchEvent(new KeyboardEvent('keydown', { key: 'M', shiftKey: true, bubbles: true }))"); await sleep(120);
  ok(await page.text("measure") === one, "keys: Shift+M steps back", await page.text("measure"));
  await page.tapKey("Escape"); await sleep(120);
  ok(await page.text("measure") === "Click a marker or the map to measure.", "keys: Escape clears", await page.text("measure"));
  await page.tapKey("ArrowRight"); await page.tapKey("ArrowRight"); await page.tapKey("ArrowDown"); await sleep(120);
  ok((await page.text("coords")).startsWith("X 192 · Z 96"), "keys: the readout follows the middle", await page.text("coords"));
  await page.mouse("mouseMoved", box.x + 40, box.y + 300); await sleep(120);
  ok(JSON.stringify(await page.pixel(mid[0], mid[1])) !== "[255,255,160]", "keys: the mark goes when the mouse takes over", await page.pixel(mid[0], mid[1]));
  await page.eval("document.querySelector('[data-layer=village]').click(); document.querySelector('[data-layer=temple]').click(); document.querySelector('[data-layer=rportal]').click(); document.getElementById('map').focus()");
  await page.tapKey("Enter"); await sleep(120);
  ok((await page.text("measure")).startsWith("215 blocks SEX 0, Z 0 to Clicked point at 192, 96"), "keys: Enter measures to the middle", await page.text("measure"));
  ok(await page.eval("Array.from(document.querySelectorAll('.mm-tw')).length === 2 && Array.from(document.querySelectorAll('.mm-tw')).every((n) => n.getAttribute('aria-hidden') === 'true')"), "the fold arrows are not read aloud");

  // the small print: at the foot of the menu, smaller than the layers, detail folded away
  const foot = await page.eval("(() => { const f = document.querySelector('.mm-foot').getBoundingClientRect(), p = document.getElementById('panel').getBoundingClientRect(), g = document.getElementById('groups').getBoundingClientRect(), d = document.querySelector('.mm-about'); return { below: f.top >= g.bottom, pinned: Math.abs(p.bottom - f.bottom) <= 12, gap: f.top - g.bottom, open: d.open, size: parseFloat(getComputedStyle(document.querySelector('.mm-foot')).fontSize), row: parseFloat(getComputedStyle(document.querySelector('[data-layer]')).fontSize), tall: f.height, stamp: document.getElementById('stamp').textContent }; })()");
  ok(foot.below && foot.pinned && foot.gap > 20 && !foot.open && foot.size < foot.row && foot.tall < 130 && foot.stamp === "Seed viewer · not your world", "the small print is small, folded, and at the foot of the menu", foot);
  if (SHOTS) await page.shot(join(SHOTS, "seed-desktop.png"));
  await page.eval("document.querySelector('.mm-about summary').click()"); await sleep(100);
  ok(await page.eval("document.querySelector('.mm-about').open && document.querySelector('.mm-about p').getBoundingClientRect().height > 20 && document.querySelector('.mm-foot').getBoundingClientRect().bottom <= innerHeight"), "the i opens how accurate it is");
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
  ok(await other.eval("document.getElementById('seedIn').value === '12345' && document.getElementById('verSel').value === '1.21.4' && document.title === 'Seed viewer' && !document.querySelector('img')"), "a broken or hostile link changes nothing");

  // a seed in the path, as people will try
  await other.goto(BASE + "/seed/-3758564597907581668", "!!document.getElementById('seedView') && !!document.getElementById('seedView').dataset.engine");
  await other.idle();
  ok(await other.eval("location.pathname === '/seed' && location.hash === '' && document.getElementById('seedIn').value === '-3758564597907581668' && document.getElementById('seedNumber').hidden"), "/seed/<seed> opens the viewer on that seed", await other.eval("location.href + ' ' + document.getElementById('seedIn').value"));
  ok(await other.text("stamp") === "Seed viewer · not your world" && (await other.text("coords")).length > 12, "and draws it", await other.text("coords"));
  await other.goto(BASE + "/seed/" + encodeURIComponent("hello there/x") + "/", "!!document.getElementById('seedView') && !!document.getElementById('seedView').dataset.engine");
  await other.idle();
  ok(await other.eval("location.pathname === '/seed' && document.getElementById('seedIn').value === 'hello there/x'"), "words in the path work too", await other.eval("document.getElementById('seedIn').value"));
  ok(other.errors.length === 0 && other.outside.length === 0, "links: no errors", [other.errors, other.outside]);
  await other.close();
}

// ---------------------------------------------------------------- the title page's corner
// The link to this screen must stay clear of everything else down there, whatever the status says.
for (const width of [320, 390, 768, 1280]) {
  const page = await open(width < 700 ? { width, height: 780, dpr: 2, mobile: true, touch: true } : { width, height: 800 });
  await page.goto(BASE + "/", "!!document.querySelector('.seedlink')");
  await sleep(300);
  for (const status of ["", "Nobody online · turns off after 30 min with nobody playing", "3 players online · turns off after 120 min with nobody playing · restarting soon for a backup"]) {
    const hit = await page.eval("(() => { document.getElementById('cornerStatus').textContent = " + JSON.stringify(status) + "; document.getElementById('versionText').textContent = 'Minecraft 1.21.4'; const r = (q) => document.querySelector(q).getBoundingClientRect(), words = document.createRange(); words.selectNodeContents(document.querySelector('a.seedlink')); const a = words.getBoundingClientRect(), box = r('a.seedlink'), out = []; for (const q of ['#cornerStatus', 'a.privacy', '#versionText']) { const b = r(q); if (b.width && a.left < b.right && b.left < a.right && a.top < b.bottom && b.top < a.bottom) out.push([q, Math.round(b.left), Math.round(b.top), Math.round(b.right), Math.round(b.bottom)]); } return { out, a: [Math.round(a.left), Math.round(a.top), Math.round(a.right), Math.round(a.bottom)], inside: a.left >= 0 && a.right <= innerWidth && a.bottom <= innerHeight, tall: box.height, top: document.elementFromPoint((a.left + a.right) / 2, (a.top + a.bottom) / 2) === document.querySelector('a.seedlink') }; })()");
    ok(hit.out.length === 0 && hit.inside && hit.top && hit.tall >= 24, "title page " + width + " px: the Seed viewer link is clear of the status, Privacy and the version (" + (status.length || "no") + " chars of status)", hit);
  }
  if (SHOTS && width <= 390) { await page.eval("document.getElementById('cornerStatus').textContent = 'Nobody online · turns off after 30 min with nobody playing'"); await page.shot(join(SHOTS, "title-phone-" + width + ".png")); }
  if (SHOTS && width === 1280) await page.shot(join(SHOTS, "title-desktop.png"));
  await page.close();
}

console.log(failed ? `${failed} FAILED, ${passed} passed` : `all ${passed} checks passed`);
process.exit(failed ? 1 : 0);
