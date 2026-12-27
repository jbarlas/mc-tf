// The World map's Predicted group in a real (headless) browser, under the page's real
// Content-Security-Policy. With spoilers off, or on but with no seed read yet: no group, no
// "(predicted)" kind, no prediction code loaded, no request for the seed, for the owner, a
// moderator and a friend alike. With them on: the group is there with nothing ticked; the seed is
// asked for and the engine's worker started only when a layer is ticked or Find nearest is asked
// for a predicted kind; ticks survive a reload and the seed does not (it is asked for again); the
// seed is in no address, nothing kept on the device and no request but GET /api/map/seed; there
// is no seed box; the terrain's stamp is as it was. And the two doors: the menu's Seed map button
// and the Seed map's World map button, neither with a seed in it; the Seed map shows nothing of the
// world. Each part runs at 1280x800 and at 390x844 (a phone, touch).
//
//   python3 scripts/preview.py 8809 &                  # the page with the cloud faked; nothing leaves this machine
//   node tests/browser/predicted.mjs [port] [folder for screenshots]
//
// The preview is one person at a time (its switches are global), so run nothing else against the
// same port meanwhile. The run ends with "Reset everything".
//
// Always headless: the browser is started by design/v2-character/tests/cdp.mjs, which refuses to
// open a window. Any request to another host is failed before it leaves, and counted as a failure.
import { launch, sleep } from "../../design/v2-character/tests/cdp.mjs";
import { mkdirSync } from "node:fs";
import { join } from "node:path";

const args = process.argv.slice(2).filter((a) => !a.startsWith("--"));
const PORT = +(args[0] || 8809), SHOTS = args[1] || "", BASE = "http://127.0.0.1:" + PORT;
const KEY = "friend-token", START = BASE + "/#k=" + KEY;
if (SHOTS) mkdirSync(SHOTS, { recursive: true });
let failed = 0, passed = 0;
function ok(cond, what, detail) { if (cond) { passed++; } else { failed++; console.log("FAIL: " + what + (detail !== undefined ? "  -> " + JSON.stringify(detail) : "")); } }
const J = JSON.stringify;
const set = async (q) => { const r = await fetch(BASE + "/__preview?" + q, { redirect: "manual" }); if (r.status !== 303) throw new Error("the preview did not take " + q + ": " + r.status); };
// The one message the preview is known to log: it has no skins to give (POST /api/skin is a 404 there).
const KNOWN = /^log: Failed to load resource: the server responded with a status of 404 \(Not Found\) http:\/\/127\.0\.0\.1:\d+\/api\/skin$/;
// The seed refused because the owner switched spoilers off while the map was open: a 404, which the browser notes.
const REFUSED = /^log: Failed to load resource: the server responded with a status of 404 \(Not Found\) http:\/\/127\.0\.0\.1:\d+\/api\/map\/seed$/;
// The browser's note about this test's own reading of the canvas (page.sum, page.pixel); the page reads none.
const READBACK = /^log: Canvas2D: Multiple readback operations using getImageData are faster/;
const SIZES = [{ name: "desktop", width: 1280, height: 800 }, { name: "phone", width: 390, height: 844, mobile: true, touch: true }];
const ROLES = ["owner", "moderator", "friend"];
const FOUND = /^(.+) \(predicted\): ([\d,]+) blocks (N|NE|E|SE|S|SW|W|NW) of (.+), at X (-?\d+), Z (-?\d+)\. Predicted, not confirmed\.$/;
// What a request is, for the checks: the prediction code, the engine's worker and module, the seed.
const CODE = /\/static\/(mappred\.js|seedmap\/engine\.js|seedmap\/client\.js)(\?|$)/, WORKER = /\/static\/seedmap\/worker\.js(\?|$)/, WASM = /\/static\/seedmap\/cubiomes\.wasm(\?|$)/;
const SEED_URL = /\/api\/map\/seed(\?|$)/;
// The one place the map names a seed: its button to the Seed map (any seed, not this world).
const undoored = (text) => (text || "").replace(/Seed map\s*Any seed you type\. Not this world\./, "");

// As the owner would in Server settings > Map (tests/browser/mapsettings.mjs presses the real switch).
async function spoilers(on, world = "world") {
  await set("who=owner");
  const r = await fetch(BASE + "/api/world/spoilers", { method: "POST", headers: { "X-Key": KEY, "Content-Type": "application/json", Origin: BASE }, body: J({ name: world, on }) });
  if (r.status !== 200) throw new Error("spoilers " + on + ": " + r.status);
}
// The seed as the server gives it out right now (as the owner), or null.
async function serverSeed() {
  await set("who=owner");
  const r = await fetch(BASE + "/api/map/seed", { headers: { "X-Key": KEY } });
  return r.status === 200 ? (await r.json()).seed : null;
}

async function open(size, who, keep) {
  await set("who=" + who);
  const page = await launch(size);
  const outside = [], urls = [], logs = [];
  page.on((m) => {
    if (m.method === "Runtime.exceptionThrown") logs.push("exception: " + (m.params.exceptionDetails.exception?.description || m.params.exceptionDetails.text));
    if (m.method === "Log.entryAdded") logs.push("log: " + m.params.entry.text + (m.params.entry.url ? " " + m.params.entry.url : ""));
    if (m.method === "Runtime.consoleAPICalled" && (m.params.type === "error" || m.params.type === "warning")) logs.push("console: " + m.params.args.map((a) => a.value || a.description).join(" "));
    if (m.method !== "Fetch.requestPaused") return;
    const url = m.params.request.url;
    urls.push(m.params.request.method + " " + url + (m.params.request.postData ? " " + m.params.request.postData : ""));
    if (url.startsWith(BASE + "/") || url.startsWith("data:") || url === "about:blank") page.send("Fetch.continueRequest", { requestId: m.params.requestId }).catch(() => {});
    else { outside.push(url); page.send("Fetch.failRequest", { requestId: m.params.requestId, errorReason: "BlockedByClient" }).catch(() => {}); }
  });
  await page.send("Log.enable").catch(() => {});
  await page.send("Fetch.enable", { patterns: [{ urlPattern: "*" }] });
  // Workers too: their requests (the engine's two files) are seen like the page's.
  await page.send("Target.setAutoAttach", { autoAttach: true, waitForDebuggerOnStart: false, flatten: true }).catch(() => {});
  // The chat panel starts open for the owner and would lie over the map: these tests are about the map.
  await page.send("Page.addScriptToEvaluateOnNewDocument", { source: "try { localStorage.setItem('mc-chat-open', '0'); } catch (e) { /* no storage */ }" });
  Object.assign(page, { outside, urls, logs, phone: !!size.mobile, size: size.name });
  page.q = (sel, what = "textContent") => page.eval("(() => { const e = document.querySelector(" + J(sel) + "); return e ? e." + what + " : null; })()");
  page.press = async (sel) => { const hit = await page.eval("(() => { const e = document.querySelector(" + J(sel) + "); if (!e || e.disabled) return false; e.click(); return true; })()"); await sleep(200); return hit; };
  page.put = async (sel, value) => { await page.eval("(() => { const e = document.querySelector(" + J(sel) + "); e.value = " + J(value) + "; e.dispatchEvent(new Event('input', { bubbles: true })); })()"); };
  const SUM = "(() => { const c = document.getElementById('mmCanvas'), d = c.getContext('2d').getImageData(0, 0, c.width, c.height).data; let h = 0; for (let i = 0; i < d.length; i += 4 * 53) h = (h * 31 + d[i] + d[i + 1] * 3 + d[i + 2] * 7) | 0; return h; })()";
  page.sum = () => page.eval(SUM);
  page.still = async () => { let last = null; for (let n = 0; n < 90; n++) { await sleep(150); const now = await page.eval(SUM); if (now === last) return now; last = now; } throw new Error("the map never stopped changing"); };
  page.sheet = async (want) => {
    if (!page.phone) return;
    if (await page.eval("document.getElementById('mm').classList.contains('menu-open')") !== want) { await page.press("#mmMenuBtn"); await sleep(350); }
  };
  page.groups = () => page.eval("Array.from(document.querySelectorAll('#mmGroups .mm-gh')).map((e) => e.children[1].textContent)");
  page.tally = () => page.eval("(() => { const h = document.querySelector('#mmGroups [data-group=\"pred\"]'); return h ? h.lastChild.textContent : null; })()");
  page.rows = () => page.eval("Array.from(document.querySelectorAll('#mmGroups [data-layer^=\"p-\"]')).map((e) => [e.dataset.layer.slice(2), e.getAttribute('aria-checked') === 'true'])");
  page.kinds = () => page.eval("Array.from(document.getElementById('mmFindSel').options).map((o) => o.textContent)");
  page.tick = async (id) => { await page.sheet(true); if (!await page.press('#mmGroups [data-layer="p-' + id + '"]')) throw new Error("no row " + id); };
  // The engine has answered: no "Working out..." line is left, and the map has stopped changing.
  page.ready = async () => { await page.waitFor("!document.getElementById('mmPredState') || !/Working out/.test(document.getElementById('mmPredState').textContent)", 20000); await sleep(300); return page.still(); };
  page.pixel = (fx, fy) => page.eval("(() => { const c = document.getElementById('mmCanvas'); return Array.from(c.getContext('2d').getImageData(Math.round(c.width * " + fx + "), Math.round(c.height * " + fy + "), 1, 1).data).slice(0, 3); })()");
  page.go = async (x, z) => { await page.sheet(true); await page.put("#mmGoX", x); await page.put("#mmGoZ", z); await page.press("#mmGoBtn"); await sleep(250); };
  page.find = async (kind) => {
    await page.sheet(true);
    await page.eval("(() => { const s = document.getElementById('mmFindSel'); s.value = Array.from(s.options).find((o) => o.textContent === " + J(kind) + ").value; s.dispatchEvent(new Event('change', { bubbles: true })); })()");
    await page.press("#mmFindBtn");
  };
  page.stored = () => page.eval("JSON.stringify(Object.assign({}, localStorage)) + JSON.stringify(Object.assign({}, sessionStorage)) + document.cookie");
  page.asked = (re) => urls.filter((u) => re.test(u)).length;
  page.snap = async (name) => { if (SHOTS) await page.shot(join(SHOTS, name + "-" + page.size + ".png")); };
  page.toMap = async () => {
    await page.send("Page.navigate", { url: START }); await page.waitFor("document.getElementById('mapBtn') && !document.getElementById('mapBtn').disabled && typeof st === 'object' && st", 20000);
    await sleep(300); await page.press("#mapBtn"); await page.waitFor("document.getElementById('mapScreen').classList.contains('on')"); await sleep(1200);
    await page.sheet(true);
  };
  if (!keep) await page.toMap();
  return page;
}
function clean(page, what, allow) {
  ok(page.outside.length === 0, what + ": nothing was asked of another host", page.outside);
  const odd = page.logs.filter((l) => !KNOWN.test(l) && !READBACK.test(l) && !(allow && allow.test(l)));
  ok(odd.length === 0, what + ": nothing unexpected in the console", odd.slice(0, 5));
}

// ---- 1. Not allowed, or allowed but no seed read yet: nothing of the group exists, for anyone.
async function absent(size, how) {
  for (const who of ROLES) {
    const page = await open(size, who), what = size.name + ", " + how + ", " + who;
    ok(J(await page.groups()) === J(["Explored", "Tools"]), what + ": the menu has Explored and Tools only", await page.groups());
    ok((await page.rows()).length === 0, what + ": no predicted row");
    ok(!(await page.kinds()).some((k) => /predict/i.test(k)), what + ": Find nearest lists no predicted kind", await page.kinds());
    ok(!/predict|seed|spoiler/i.test(undoored(await page.q("#mapScreen", "innerText"))), what + ": no line about predictions, this world's seed or a setting", undoored(await page.q("#mmPanel", "innerText")).slice(-300));
    ok(await page.eval("typeof mapPredicted + typeof SeedEngine + typeof SeedMap") === "undefinedundefinedundefined", what + ": the prediction code is not on the page");
    // Using the map (a move, a search for a real thing, a reload of the details) asks for nothing either.
    await page.go("300", "-200"); await page.find("World spawn"); await sleep(600);
    ok(page.asked(SEED_URL) === 0, what + ": the seed was never asked for", page.urls.filter((u) => SEED_URL.test(u)));
    ok(page.asked(CODE) + page.asked(WORKER) + page.asked(WASM) === 0, what + ": no prediction code, worker or engine was loaded", page.urls.filter((u) => /seedmap|mappred/.test(u)));
    if (who === "friend") await page.snap("off-" + how.replace(/\W+/g, "-"));
    clean(page, what);
    await page.close();
  }
}

// ---- 2. Allowed and read: the group, the same for everyone, with nothing ticked and nothing asked for.
async function present(size, seed) {
  const seen = {};
  for (const who of ROLES) {
    const page = await open(size, who), what = size.name + ", allowed, " + who;
    await page.waitFor("document.querySelector('#mmGroups [data-group=\"pred\"]')", 10000).catch(() => {});
    ok(J(await page.groups()) === J(["Explored", "Predicted", "Tools"]), what + ": the menu has a Predicted group between Explored and Tools", await page.groups());
    const rows = await page.rows();
    seen[who] = J(rows.map((r) => r[0]));
    ok(rows.length === 18 && rows.every((r) => r[1] === false), what + ": 18 layers in the Overworld, none ticked on a fresh device", rows);
    ok(await page.tally() === "0 on", what + ": the group says 0 on", await page.tally());
    ok(rows[0][0] === "biomes" && rows.some((r) => r[0] === "stronghold") && rows.some((r) => r[0] === "slime") && !rows.some((r) => r[0] === "spawn"),
      what + ": biomes, strongholds and slime chunks are there; the predicted spawn is not (the real one is on the map)", rows.map((r) => r[0]));
    const kinds = await page.kinds(), pred = kinds.filter((k) => / \(predicted\)$/.test(k));
    ok(pred.length === 19 && pred.includes("Village (predicted)") && pred.includes("Stronghold (predicted)"), what + ": Find nearest lists the predicted kinds, each marked", pred);
    ok(kinds.indexOf("World spawn") < kinds.indexOf(pred[0]) && !kinds.slice(0, kinds.indexOf(pred[0])).some((k) => /predict/.test(k)), what + ": after the real kinds", kinds);
    const text = await page.q("#mmPanel", "innerText");
    ok(text.includes("Nobody has been to these. Dashed frames, not confirmed."), what + ": the group says what these are");
    ok(text.includes("Worked out by the rules of 1.21.4, the nearest this page has to 26.4.1."), what + ": and which game's rules are used");
    ok(!/spoiler|setting|allowed/i.test(text), what + ": no line about a setting", text);
    // Nothing ticked: the code is there, the worker, the engine and the seed are not.
    ok(page.asked(CODE) === 3, what + ": the prediction code was loaded (three scripts)", page.urls.filter((u) => CODE.test(u)));
    ok(page.asked(WORKER) + page.asked(WASM) === 0, what + ": no worker and no engine yet", page.urls.filter((u) => /worker|wasm/.test(u)));
    ok(page.asked(SEED_URL) === 0, what + ": the seed has not been asked for");
    await page.go("300", "-200"); await page.find("World spawn"); await sleep(500);
    ok(page.asked(SEED_URL) === 0 && page.asked(WORKER) === 0, what + ": nor after a move and a search for a real thing");
    // No seed box and no version picker in this mode.
    const boxes = await page.eval("Array.from(document.querySelectorAll('#mapScreen input, #mapScreen select')).map((e) => e.id)");
    ok(J(boxes.sort()) === J(["mmFindSel", "mmFrom", "mmGoX", "mmGoZ"]), what + ": no seed box, no version picker", boxes);
    ok(!(await page.q("#mapScreen", "innerText")).includes(seed), what + ": the seed is not on the screen");
    if (who === "friend") {
      await page.eval("document.querySelector('#mmGroups [data-group=\"pred\"]').scrollIntoView({ block: 'start' })"); await sleep(200);
      await page.snap("on-nothing-ticked");
    }
    clean(page, what);
    await page.close();
  }
  ok(seen.owner === seen.moderator && seen.owner === seen.friend, size.name + ": the three see the same layers", seen);
}

// ---- 3. A tick starts it; what is drawn; what is kept; a reload.
async function ticking(size, seed) {
  const page = await open(size, "friend"), what = size.name + ", ticking";
  await page.waitFor("document.querySelector('#mmGroups [data-group=\"pred\"]')", 10000);
  const stamp = await page.q("#mmStamp"), wps = await page.q('#mmGroups [data-layer="waypoints"] .mm-rn');
  await page.sheet(false); const before = await page.still(); await page.sheet(true);
  // Villages: the seed is asked for once, then the worker starts.
  await page.tick("village"); await page.ready();
  ok(page.asked(SEED_URL) === 1, what + ": the first tick asks for the seed, once", page.urls.filter((u) => SEED_URL.test(u)));
  ok(page.asked(WORKER) >= 1 && page.asked(WASM) >= 1, what + ": and starts the engine in its worker", page.urls.filter((u) => /worker|wasm/.test(u)));
  ok(page.urls.findIndex((u) => SEED_URL.test(u)) < page.urls.findIndex((u) => WORKER.test(u)), what + ": the seed first, the engine after");
  ok(await page.tally() === "1 on", what + ": the group says 1 on", await page.tally());
  ok(!(await page.q("#mmPredState")), what + ": no line is left saying it is working or failed", await page.q("#mmPredState"));
  await page.tick("stronghold"); await page.tick("slime"); await page.ready();
  await page.sheet(false); const marked = await page.still(); await page.sheet(true);
  ok(marked !== before, what + ": predicted places are drawn on the map");
  await page.snap("structures");
  ok(await page.q("#mmStamp") === stamp && /^Terrain as of /.test(stamp), what + ": the terrain's stamp is as it was", [stamp, await page.q("#mmStamp")]);
  ok(await page.q('#mmGroups [data-layer="waypoints"] .mm-rn') === wps, what + ": the waypoints are as many as they were");
  ok(await page.q('#mmGroups [data-layer="terrain"]', "getAttribute('aria-checked')") === "true", what + ": the real layers keep their ticks");
  // Biomes: only where nobody has been. The middle of explored land keeps its real colour; far out it is the prediction.
  for (const id of ["village", "stronghold", "slime"]) await page.tick(id);
  await page.go("8", "-24"); await page.sheet(false); await page.still();
  const land = J(await page.pixel(0.31, 0.31));
  await page.go("60000", "60000"); await page.sheet(false); await page.still();
  const fog = J(await page.pixel(0.31, 0.31));
  await page.tick("biomes"); await page.ready(); await page.sheet(false); await page.still();
  const tinted = J(await page.pixel(0.31, 0.31));
  ok(tinted !== fog, what + ": unexplored land shows the predicted biome", [fog, tinted]);
  await page.snap("biomes-far");
  await page.go("8", "-24"); await page.sheet(false); await page.ready();
  ok(J(await page.pixel(0.31, 0.31)) === land, what + ": explored land keeps its real colour under Biomes", [land, await page.pixel(0.31, 0.31)]);
  await page.snap("biomes-explored");
  await page.sheet(true);
  ok(await page.q('#mmGroups [data-pred="over"]', "getAttribute('aria-checked')") === "false", what + ": \"Also over explored land\" is under Biomes, unticked");
  ok(await page.eval("!!document.getElementById('mmPredHi') && document.getElementById('mmPredHi').options.length > 20 && document.getElementById('mmPredHi').options[0].textContent === 'None'"),
    what + ": and the biome highlight, with the version's biomes");
  await page.press('#mmGroups [data-pred="over"]'); await page.sheet(false); await page.still();
  const over = J(await page.pixel(0.31, 0.31)), plain = await page.sum();
  ok(over !== land, what + ": ticked, the prediction is laid over explored land too", [land, over]);
  await page.snap("biomes-over");
  await page.sheet(true);
  await page.eval("(() => { const s = document.getElementById('mmPredHi'); s.value = Array.from(s.options).find((o) => o.textContent === 'Plains').value; s.dispatchEvent(new Event('change', { bubbles: true })); })()");
  await page.sheet(false);
  ok(await page.still() !== plain, what + ": a biome can be picked out: the rest of the prediction is dimmed");
  ok(await page.eval("document.getElementById('mmPredHi').selectedOptions[0].textContent") === "Plains", what + ": the highlight stays chosen while the menu is rebuilt");
  await page.snap("biomes-highlight");
  await page.sheet(true); await page.press('#mmGroups [data-pred="over"]'); await page.tick("village");
  ok(page.asked(SEED_URL) === 1, what + ": all of that asked for the seed once", page.asked(SEED_URL));
  // The seed is nowhere but in that one answer.
  ok(!(await page.stored()).includes(seed), what + ": the seed is not kept on the device", await page.stored());
  ok(!(await page.eval("location.href")).includes(seed), what + ": nor in the address");
  const carried = page.urls.filter((u) => u.includes(seed) || u.includes(encodeURIComponent(seed)));
  ok(carried.length === 0, what + ": nor in any request", carried);
  const kept = JSON.parse(JSON.parse((await page.stored()).split("}{")[0] + "}")["mc-map"]);
  ok(J(kept.pred.sort()) === J(["biomes", "village"]) && kept.predOver === false, what + ": what is kept is the names of the ticked layers", kept);
  // A reload: the ticks are back, the seed is asked for again.
  const asked = page.asked(SEED_URL);
  await page.toMap(); await page.waitFor("document.querySelector('#mmGroups [data-group=\"pred\"]')", 10000); await page.ready();
  const rows = (await page.rows()).filter((r) => r[1]).map((r) => r[0]);
  ok(J(rows) === J(["biomes", "village"]), what + ": the ticks survive a reload", rows);
  ok(await page.tally() === "2 on", what + ": the group says 2 on", await page.tally());
  ok(page.asked(SEED_URL) === asked + 1, what + ": the seed was not kept: it is asked for again", page.asked(SEED_URL) - asked);
  // The Nether and the End have their own layers; a tick made in one dimension is still there in the others.
  await page.press('#mmDims [data-dim="nether"]'); await sleep(500);
  ok(J((await page.rows()).map((r) => r[0])) === J(["biomes", "rportal", "fortress", "bastion"]), what + ": the Nether's predicted layers", await page.rows());
  ok(J((await page.kinds()).filter((k) => /predicted/.test(k))) === J(["Ruined portal (predicted)", "Nether fortress (predicted)", "Bastion remnant (predicted)"]), what + ": and its predicted kinds", await page.kinds());
  await page.press('#mmDims [data-dim="end"]'); await sleep(500);
  ok(J((await page.rows()).map((r) => r[0])) === J(["biomes", "endcity", "ship", "gateway"]), what + ": the End's predicted layers", await page.rows());
  clean(page, what);
  await page.close();
}

// ---- 4. Find nearest for a predicted kind, on a device with nothing ticked.
async function finding(size, seed) {
  const page = await open(size, "moderator"), what = size.name + ", find nearest";
  await page.waitFor("document.querySelector('#mmGroups [data-group=\"pred\"]')", 10000);
  ok(page.asked(SEED_URL) === 0 && page.asked(WORKER) === 0, what + ": nothing asked for before the search");
  await page.find("Village (predicted)");
  await page.waitFor("/Predicted, not confirmed\\.$|did not work|No village/.test(document.getElementById('mmFound').textContent)", 30000).catch(() => {});
  const told = await page.q("#mmFound"), m = FOUND.exec(told || "");
  ok(!!m && m[1] === "Village", what + ": the answer names it, says how far and where, and that it is a prediction", told);
  ok(page.asked(SEED_URL) === 1 && page.asked(WORKER) >= 1, what + ": the search asked for the seed and started the engine");
  await page.sheet(true);
  ok(J((await page.rows()).filter((r) => r[1]).map((r) => r[0])) === J(["village"]), what + ": its layer came on", await page.rows());
  await page.sheet(false); await page.ready();
  if (m) {
    const mid = /^X (-?\d+)\s+Z (-?\d+)/.exec(await page.q("#mmCoords"));
    ok(!!mid && Math.abs(+mid[1] - +m[5]) <= 1300 && Math.abs(+mid[2] - +m[6]) <= 900, what + ": the map looks at what was found", [mid && mid.slice(1), m.slice(5)]);
  }
  await page.snap("found");
  if (page.phone) ok(await page.q("#mmSaid") === told, what + ": on a phone the answer is said over the map", await page.q("#mmSaid"));
  // The same search from the same place gives the same answer (it is worked out, not guessed).
  await page.find("Village (predicted)"); await sleep(1500);
  ok(await page.q("#mmFound") === told, what + ": asked again, the same answer");
  await page.find("Stronghold (predicted)");
  await page.waitFor("/^Stronghold \\(predicted\\): /.test(document.getElementById('mmFound').textContent)", 30000).catch(() => {});
  ok(/^Stronghold \(predicted\): .* Predicted, not confirmed\.$/.test(await page.q("#mmFound")), what + ": a stronghold too", await page.q("#mmFound"));
  // A real thing is still found as before, with no word about predictions.
  await page.find("Portal built"); await sleep(500);
  ok(/^Portal at /.test(await page.q("#mmFound")) && !/redict/.test(await page.q("#mmFound")), what + ": a real thing is answered as before", await page.q("#mmFound"));
  ok(page.asked(SEED_URL) === 1, what + ": one request for the seed in all", page.asked(SEED_URL));
  clean(page, what);
  await page.close();
}

// ---- 5. "Show this world's seed" prints it on request, and only then.
async function showing(size, seed) {
  const page = await open(size, "friend"), what = size.name + ", show the seed";
  await page.waitFor("document.querySelector('#mmGroups [data-pred=\"seed\"]')", 10000);
  ok(await page.q('#mmGroups [data-pred="seed"]') === "Show this world's seed", what + ": the group has the line");
  ok(page.asked(SEED_URL) === 0, what + ": not asked for until it is pressed");
  await page.press('#mmGroups [data-pred="seed"]'); await page.waitFor("document.getElementById('mmPredSeed')", 5000).catch(() => {});
  ok(await page.q("#mmPredSeed") === "This world's seed: " + seed, what + ": pressed, it prints the seed", await page.q("#mmPredSeed"));
  ok(page.asked(SEED_URL) === 1 && page.asked(WORKER) === 0, what + ": that asked for the seed and started no engine");
  await page.eval("document.getElementById('mmPredSeed').scrollIntoView({ block: 'end' })"); await sleep(200);
  await page.snap("seed-shown");
  ok(!(await page.stored()).includes(seed) && !(await page.eval("location.href")).includes(seed), what + ": shown, it is still not kept or put in the address");
  await page.press('#mmGroups [data-pred="hide"]');
  ok(!(await page.q("#mmPredSeed")) && !(await page.q("#mapScreen", "innerText")).includes(seed), what + ": Hide takes it off the screen");
  clean(page, what);
  await page.close();
}

// ---- 6. Switched off while a map with predictions is open: they go, and nothing is given again.
async function switchedOff(size) {
  const page = await open(size, "friend"), what = size.name + ", switched off";
  await page.waitFor("document.querySelector('#mmGroups [data-group=\"pred\"]')", 10000);
  await page.tick("village"); await page.ready();
  await spoilers(false); await set("who=friend");
  ok(await serverSeed() === null, what + ": the server gives the seed to nobody"); await set("who=friend");
  // The map is opened again: the details are asked for again, and say nothing of predictions.
  await page.press("#mmDone"); await sleep(300); await page.press("#mapBtn"); await sleep(2500); await page.sheet(true);
  ok(J(await page.groups()) === J(["Explored", "Tools"]), what + ": the Predicted group is gone", await page.groups());
  ok(!(await page.kinds()).some((k) => /predict/.test(k)), what + ": and the predicted kinds");
  ok(!/predict|seed/i.test(undoored(await page.q("#mapScreen", "innerText"))), what + ": no line is left about them", undoored(await page.q("#mapScreen", "innerText")).slice(-300));
  const kept = JSON.parse(JSON.parse((await page.stored()).split("}{")[0] + "}")["mc-map"]);
  ok(J(kept.pred) === J(["village"]), what + ": the device still remembers its tick, for when they are allowed again", kept.pred);
  clean(page, what, REFUSED);
  await page.close();
}

// ---- 7. The two doors. World map -> Seed map -> World map, in one tab (so one device's storage):
// neither carries a seed, and the Seed map shows nothing of a world whose predictions are open.
async function doors(size, seed) {
  const page = await open(size, "friend"), what = size.name + ", doors";
  await page.waitFor("document.querySelector('#mmGroups [data-group=\"pred\"]')", 10000);
  await page.tick("village"); await page.ready();                      // this tab now holds the world's seed, in memory
  ok(page.asked(SEED_URL) === 1, what + ": the map has the world's seed");
  const door = await page.eval("(() => { const a = document.getElementById('mmSeedMap'), r = a.getBoundingClientRect(); return [a.tagName, a.getAttribute('href'), a.textContent, a.parentNode.textContent, r.width > 40 && r.height >= 20]; })()");
  ok(J(door) === J(["A", "/seed", "Seed map", "Seed mapAny seed you type. Not this world.", true]), what + ": the menu has a Seed map button, a plain link to /seed", door);
  await page.eval("document.getElementById('mmSeedMap').scrollIntoView({ block: 'center' })"); await sleep(200);
  await page.snap("door-to-seed-map");
  const from = page.urls.length;
  await page.eval("document.getElementById('mmSeedMap').click()");
  await page.waitFor("location.pathname === '/seed' && document.getElementById('seedView') && !!document.getElementById('seedView').dataset.engine", 20000);
  await sleep(1200);
  ok(await page.eval("location.pathname + location.search + location.hash") === "/seed", what + ": it goes to /seed and nothing more", await page.eval("location.href"));
  ok(await page.q("#seedIn", "value") === "" && await page.q("#stamp") === "Seed map \u00b7 not your world", what + ": the Seed map opens on an empty box", [await page.q("#seedIn", "value"), await page.q("#stamp")]);
  ok(await page.q("#measure") === "Type a seed to see its map.", what + ": with nothing drawn", await page.q("#measure"));
  ok(!(await page.eval("document.documentElement.outerHTML")).includes(seed), what + ": nothing of the world's seed is on it");
  const since = page.urls.slice(from);
  ok(since.length > 3 && !since.some((u) => /\/api\//.test(u)), what + ": the Seed map called no API", since.filter((u) => /\/api\//.test(u)));
  ok(!since.some((u) => u.includes(seed)) && !(await page.stored()).includes(seed), what + ": the seed went along in no request and is kept nowhere");
  // A seed typed there stays there: it is sent nowhere, and the way back carries none.
  const typed = "424242424242";
  await page.put("#seedIn", typed); await sleep(1500);
  ok(await page.q("#stamp") === "Seed map \u00b7 " + typed + " \u00b7 not your world", what + ": a typed seed is named in the stamp", await page.q("#stamp"));
  const back = await page.eval("(() => { const a = document.getElementById('backLink'); return [a.getAttribute('href'), a.textContent]; })()");
  ok(J(back) === J(["/#map", "World map"]), what + ": the Seed map has a World map button", back);
  await page.snap("seed-map");
  const mark = page.urls.length;
  await page.eval("document.getElementById('backLink').click()");
  await page.waitFor("location.pathname === '/' && document.getElementById('mapScreen') && document.getElementById('mapScreen').classList.contains('on')", 20000).catch(() => {});
  ok(await page.eval("document.getElementById('mapScreen').classList.contains('on')"), what + ": it lands on the World map, open");
  await sleep(1500); await page.ready();
  ok(!(await page.eval("location.href")).includes(typed) && !/#map/.test(await page.eval("location.href")), what + ": with no seed in the address", await page.eval("location.href"));
  const after = page.urls.slice(mark);
  ok(!after.some((u) => u.includes(typed)) && !page.urls.some((u) => u.includes(typed)), what + ": the typed seed was sent nowhere", page.urls.filter((u) => u.includes(typed)));
  ok(!(await page.stored()).includes(typed) && !(await page.eval("document.documentElement.outerHTML")).includes(typed), what + ": and the World map knows nothing of it");
  await page.sheet(true);
  ok(J((await page.rows()).filter((r) => r[1]).map((r) => r[0])) === J(["village"]), what + ": the World map is as it was left (its tick, the world's own predictions)", await page.rows());
  const boxes = await page.eval("Array.from(document.querySelectorAll('#mapScreen input, #mapScreen select')).map((e) => e.id)");
  ok(J(boxes.sort()) === J(["mmFindSel", "mmFrom", "mmGoX", "mmGoZ"]), what + ": and still has no seed box: a typed seed has nowhere to be drawn over explored land", boxes);
  clean(page, what);
  await page.close();
}

for (const size of SIZES) {
  await set("reset=1");
  await absent(size, "spoilers off");
  await spoilers(true);                                  // allowed, but the VM has not read the seed yet
  ok(await serverSeed() === null, size.name + ": allowed but not read: the server has no seed to give");
  await absent(size, "allowed, no seed yet");
  await set("mapupdate=1");
  const seed = await serverSeed();
  ok(typeof seed === "string" && /^-?\d{6,19}$/.test(seed), size.name + ": after a map update the server has the seed", seed);
  await present(size, seed);
  await ticking(size, seed);
  await set("reset=1"); await spoilers(true); await set("mapupdate=1");
  await finding(size, seed);
  await showing(size, seed);
  await doors(size, seed);
  await switchedOff(size);
}
await set("reset=1");
console.log(failed ? failed + " failed, " + passed + " passed" : "all " + passed + " checks passed");
process.exit(failed ? 1 : 0);
