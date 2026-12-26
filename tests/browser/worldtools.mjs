// The World map's tools (Go to, Find nearest) in a real (headless) browser, under the page's real
// Content-Security-Policy: what each visitor may look for, that the answer is the nearest real
// thing, that its layer comes back on, that Go to stops at the edge of the map, and that a phone's
// sheet gets out of the way of an answer. Each part runs at 1280x800 and at 390x844 (a phone, touch).
//
//   python3 scripts/preview.py 8807 &                  # the page with the cloud faked; nothing leaves this machine
//   node tests/browser/worldtools.mjs [port] [folder for screenshots] [--menu-only]
//
// --menu-only takes one screenshot of the open Layers menu at each size and checks nothing: the
// same picture can then be taken of a version that has no tools, to compare.
//
// The preview is one person at a time (its switches are global), so run nothing else against the
// same port meanwhile. The run ends with "Reset everything".
//
// Always headless: the browser is started by design/v2-character/tests/cdp.mjs, which refuses to
// open a window. Any request to another host is failed before it leaves, and counted as a failure.
import { launch, sleep } from "../../design/v2-character/tests/cdp.mjs";
import { mkdirSync } from "node:fs";
import { join } from "node:path";

const args = process.argv.slice(2).filter((a) => !a.startsWith("--")), MENU_ONLY = process.argv.includes("--menu-only");
const PORT = +(args[0] || 8807), SHOTS = args[1] || "", BASE = "http://127.0.0.1:" + PORT;
const KEY = "friend-token", START = BASE + "/#k=" + KEY;
if (SHOTS) mkdirSync(SHOTS, { recursive: true });
let failed = 0, passed = 0;
function ok(cond, what, detail) { if (cond) { passed++; } else { failed++; console.log("FAIL: " + what + (detail !== undefined ? "  -> " + JSON.stringify(detail) : "")); } }
const J = JSON.stringify;
const set = async (q) => { const r = await fetch(BASE + "/__preview?" + q, { redirect: "manual" }); if (r.status !== 303) throw new Error("the preview did not take " + q + ": " + r.status); };
// The one message the preview is known to log: it has no skins to give (POST /api/skin is a 404 there).
const KNOWN = /^log: Failed to load resource: the server responded with a status of 404 \(Not Found\) http:\/\/127\.0\.0\.1:\d+\/api\/skin$/;
const SIZES = [{ name: "desktop", width: 1280, height: 800 }, { name: "phone", width: 390, height: 844, mobile: true, touch: true }];
// The preview's two players (scripts/preview.py, POSITIONS) and what the map calls a dimension.
const OWNER_AT = { x: 40, z: -60 }, DIM = { overworld: "over", the_nether: "nether", the_end: "end" };
const FOUND = /^(.+): ([\d,]+) blocks (N|NE|E|SE|S|SW|W|NW) of (.+), at X (-?\d+), Z (-?\d+)\.$/;

async function open(size, who, ...switches) {
  await set("reset=1"); await set("who=" + who); for (const q of switches) await set(q);
  const page = await launch(size);
  const outside = [];
  page.on((m) => {
    if (m.method !== "Fetch.requestPaused") return;
    const url = m.params.request.url;
    if (url.startsWith(BASE + "/") || url.startsWith("data:") || url === "about:blank") page.send("Fetch.continueRequest", { requestId: m.params.requestId }).catch(() => {});
    else { outside.push(url); page.send("Fetch.failRequest", { requestId: m.params.requestId, errorReason: "BlockedByClient" }).catch(() => {}); }
  });
  await page.send("Fetch.enable", { patterns: [{ urlPattern: "*" }] });
  // The chat panel starts open for the owner and would lie over the map: these tests are about the map.
  await page.send("Page.addScriptToEvaluateOnNewDocument", { source: "try { localStorage.setItem('mc-chat-open', '0'); } catch (e) { /* no storage */ }" });
  Object.assign(page, { outside, phone: !!size.mobile, size: size.name });
  page.q = (sel, what = "textContent") => page.eval("(() => { const e = document.querySelector(" + J(sel) + "); return e ? e." + what + " : null; })()");
  page.press = async (sel) => { const hit = await page.eval("(() => { const e = document.querySelector(" + J(sel) + "); if (!e || e.disabled) return false; e.click(); return true; })()"); await sleep(200); return hit; };
  page.put = async (sel, value) => { await page.eval("(() => { const e = document.querySelector(" + J(sel) + "); e.value = " + J(value) + "; e.dispatchEvent(new Event('input', { bubbles: true })); })()"); };
  page.shown = (sel) => page.eval("(() => { const e = document.querySelector(" + J(sel) + "); return !!e && getComputedStyle(e).display !== 'none' && getComputedStyle(e).visibility !== 'hidden' && e.getClientRects().length > 0; })()");
  const SUM = "(() => { const c = document.getElementById('mmCanvas'), d = c.getContext('2d').getImageData(0, 0, c.width, c.height).data; let h = 0; for (let i = 0; i < d.length; i += 4 * 53) h = (h * 31 + d[i] + d[i + 1] * 3 + d[i + 2] * 7) | 0; return h; })()";
  page.still = async () => { let last = null; for (let n = 0; n < 60; n++) { await sleep(130); const now = await page.eval(SUM); if (now === last) return; last = now; } throw new Error("the map never stopped changing"); };
  page.sheet = async (want) => {
    if (!page.phone) return;
    if (await page.eval("document.getElementById('mm').classList.contains('menu-open')") !== want) { await page.press("#mmMenuBtn"); await sleep(350); }
  };
  page.sheetOpen = () => page.eval("document.getElementById('mm').classList.contains('menu-open')");
  // What the server sends this visitor, asked the way the page asks.
  page.sent = async () => JSON.parse(await page.eval("fetch('/api/map/waypoints', { headers: { 'X-Key': " + J(KEY) + " } }).then((r) => r.text())")).waypoints;
  page.kinds = () => page.eval("Array.from(document.getElementById('mmFindSel').options).map((o) => o.textContent)");
  page.told = () => page.q("#mmFound");
  page.measuring = () => page.q("#mmMeasBtn", "getAttribute('aria-pressed')");
  // The pixel at the middle of the map.
  page.centre = () => page.eval("(() => { const c = document.getElementById('mmCanvas'); return Array.from(c.getContext('2d').getImageData(Math.round(c.width / 2), Math.round(c.height / 2), 1, 1).data).slice(0, 3); })()");
  // The middle of the map, as the page says it (no pointer is over the map in these tests).
  page.middle = async () => { const m = /^X (-?\d+)\s+Z (-?\d+)/.exec(await page.q("#mmCoords")); return m ? { x: +m[1], z: +m[2] } : null; };
  page.go = async (x, z) => { await page.sheet(true); await page.put("#mmGoX", x); await page.put("#mmGoZ", z); await page.press("#mmGoBtn"); await sleep(250); };
  page.find = async (kind) => {
    await page.sheet(true);
    await page.eval("(() => { const s = document.getElementById('mmFindSel'); s.value = Array.from(s.options).find((o) => o.textContent === " + J(kind) + ").value; s.dispatchEvent(new Event('change', { bubbles: true })); })()");
    await page.press("#mmFindBtn"); await sleep(300);
    return FOUND.exec(await page.told() || "");
  };
  page.layerOn = (id) => page.q('#mmGroups [data-layer="' + id + '"]', "getAttribute('aria-checked')");
  // The foot of the menu, where the Tools group is (it is the last one).
  page.foot = async () => { await page.eval("document.querySelector('#mmPanel .mm-key').scrollIntoView({ block: 'end' })"); await sleep(200); };
  page.snap = async (name) => { if (SHOTS) await page.shot(join(SHOTS, name + "-" + page.size + ".png")); };
  page.done = async (what) => {
    const errors = page.errors.filter((e) => !KNOWN.test(e));
    ok(page.outside.length === 0, page.size + ", " + what + ": nothing was asked of another host", page.outside);
    ok(errors.length === 0, page.size + ", " + what + ": no errors or policy violations", errors);
    await page.close();
  };
  await page.goto(START, "typeof st !== 'undefined' && !!st");
  await page.press("#mapBtn");
  await page.waitFor("document.getElementById('mapScreen').classList.contains('on') && !!document.querySelector('#mmGroups [data-layer=waypoints]') && +document.querySelector('#mmGroups [data-layer=waypoints] .mm-rn').textContent > 0");
  await page.still();
  return page;
}
// The nearest of `list` to `o` that is not `o` itself, worked out here and not by the page.
function nearest(list, o) {
  let best = null;
  for (const m of list) { const d = Math.hypot(m.x - o.x, m.z - o.z); if (d > 0.5 && (!best || d < best.d)) best = { x: m.x, z: m.z, d }; }
  return best;
}

for (const size of SIZES) {
  const at = size.name;

  if (MENU_ONLY) {
    const page = await open(size, "owner", "server=on", "online=2");
    await page.sheet(true); await page.still();
    await page.foot(); await page.snap("menu"); await page.close();
    continue;
  }

  // ---- 1. the owner, the server on, two players online (one here, one in the Nether)
  {
    const page = await open(size, "owner", "server=on", "online=2");
    await page.waitFor("Array.from(document.getElementById('mmFindSel').options).some((o) => o.textContent === 'Player')");
    ok(J(await page.kinds()) === J(["Player", "World spawn", "Portal built", "Waypoint", "Player's bed", "Other bed"]), at + ", owner: every real kind is offered, and nothing else", await page.kinds());
    ok(await page.shown("#mmGoX") || page.phone, at + ": the tools are in the menu");
    await page.sheet(true);
    ok(await page.shown("#mmGoX") && await page.shown("#mmFindBtn"), at + ": Go to and Find nearest are shown with the menu open");
    ok(/Measure from/.test(await page.told()), at + ": the line under them says where it measures from", await page.told());
    await page.foot(); await page.snap("1-tools");

    // Go to: whole numbers only, and never past the edge of the map
    const before = await page.middle();
    await page.go("1.5", "20");
    ok(await page.told() === "Type whole numbers for X and Z." && J(await page.middle()) === J(before), at + ": Go to refuses 1.5 and the map stays", await page.told());
    ok(!page.phone || await page.sheetOpen(), at + ": and the sheet stays open for another try");
    await page.go("120", "-340");
    ok(await page.told() === "At X 120, Z -340." && J(await page.middle()) === J({ x: 120, z: -340 }), at + ": Go to 120, -340 goes there", [await page.told(), await page.middle()]);
    ok(!(await page.shown("#mmMeasure")) && await page.measuring() === "false", at + ": nothing is measured: Measure is off", await page.q("#mmMRoute"));
    ok(J(await page.centre()) === J([255, 255, 160]), at + ": the place is marked with a cross", await page.centre());
    if (page.phone) ok(!(await page.sheetOpen()) && await page.q("#mmSaid") === "At X 120, Z -340.", at + ": the sheet gets out of the way and the answer is said over the map", await page.q("#mmSaid"));
    await page.still(); await page.snap("1-went");
    await page.go("99999999", "-99999999");
    ok(await page.told() === "At X 30000000, Z -30000000. The map ends there." && J(await page.middle()) === J({ x: 30000000, z: -30000000 }), at + ": Go to stops at the edge of the map", [await page.told(), await page.middle()]);
    // while measuring, Go to is measured to as well
    await page.press("#mmMeasBtn");
    ok(await page.measuring() === "true", at + ": Measure is pressed in", await page.measuring());
    await page.go("120", "-340");
    ok(/ to X 120, Z -340$/.test(await page.q("#mmMRoute")), at + ", measuring: the distance sign measures to where Go to went", await page.q("#mmMRoute"));
    await page.press("#mmMClear");
    ok(await page.measuring() === "false" && !(await page.shown("#mmMeasure")), at + ": the X on the sign ends measuring", await page.measuring());
    await page.go("8", "-24");
    // closing the map and coming back: Measure is off again
    await page.sheet(false); await page.press("#mmMeasBtn");
    ok(await page.measuring() === "true", at + ": Measure on before leaving the map");
    await page.press("#mmDone"); await sleep(300); await page.press("#mapBtn"); await sleep(500);
    ok(await page.measuring() === "false" && await page.q("#mmMeasHint", "classList.contains('hide')"), at + ": back on the map, Measure is off", await page.measuring());

    // Find nearest, measured from the first start there is: the player who is here
    const sent = (await page.sent()).filter((w) => DIM[w.dim] === "over");
    const want = nearest(sent, OWNER_AT);
    let f = await page.find("Waypoint");
    ok(!!f && +f[5] === want.x && +f[6] === want.z && f[4] === "OwnerName", at + ": the nearest waypoint to the player is found", [f && f[0], want]);
    ok(!!f && +f[2].replace(/,/g, "") === Math.round(want.d), at + ": and the distance is right", [f && f[2], want.d]);
    ok(!(await page.q("#mmPop", "classList.contains('hide')")), at + ": its card is open");
    ok(!(await page.shown("#mmMeasure")), at + ": and it is picked, not measured to (the line in the menu says how far)");
    if (page.phone) ok(!(await page.sheetOpen()), at + ": the sheet is put away for the answer");
    await page.still(); await page.snap("1-found-waypoint");
    // "Measure from here" on the card: measuring comes on with the start set at that waypoint
    ok(await page.q("#mmPopMeasure") === "Measure from here", at + ": the card offers to measure from there", await page.q("#mmPopMeasure"));
    await page.press("#mmPopMeasure");
    ok(await page.measuring() === "true" && await page.q("#mmMTitle") === "Start set" && await page.q("#mmFrom", "value") === "point" && await page.q("#mmPop", "classList.contains('hide')"),
       at + ": Measure from here starts measuring from the waypoint", [await page.measuring(), await page.q("#mmMTitle"), await page.q("#mmFrom", "value")]);
    f = await page.find("World spawn");
    ok(!!f && f[4] === "Clicked point" && / to World spawn$/.test(await page.q("#mmMRoute")), at + ", measuring: what is found is measured to on the sign", [f && f[0], await page.q("#mmMRoute")]);
    await page.still(); await page.snap("1-measure-from-here");
    await page.press("#mmMeasBtn");
    ok(await page.measuring() === "false" && !(await page.shown("#mmMeasure")), at + ": Measure again ends it");
    await page.sheet(true); await page.eval("(() => { const s = document.getElementById('mmFrom'); s.value = s.options[0].value; s.dispatchEvent(new Event('change', { bubbles: true })); })()"); await sleep(200);

    // its layer comes back on
    await page.sheet(true);
    await page.press('#mmGroups [data-layer="portals"]');
    ok(await page.layerOn("portals") === "false", at + ": the Portals layer is switched off");
    f = await page.find("Portal built");
    await page.sheet(true);
    ok(!!f && await page.layerOn("portals") === "true", at + ": finding a portal switches its layer back on", f && f[0]);
    f = await page.find("World spawn");
    ok(!!f && f[1] === "World spawn" && +f[5] === 8 && +f[6] === -24, at + ": world spawn is found where it is", f && f[0]);
    f = await page.find("Player's bed");
    ok(!!f && /^(Alex|Sam)'s bed$/.test(f[1]), at + ", owner: a player's bed is found, with whose it is", f && f[0]);
    await page.sheet(true);
    ok(await page.layerOn("allbeds") === "false", at + ": All beds starts off");
    f = await page.find("Other bed");
    await page.sheet(true);
    ok(!!f && /^Bed at -?\d+, -?\d+$/.test(f[1]) && await page.layerOn("allbeds") === "true", at + ", owner: another bed is found and All beds comes on", f && f[0]);
    await page.press('#mmGroups [data-layer="allbeds"]');
    // from a player, the nearest player is somebody else: the other one is in the Nether, so nobody
    await page.sheet(true);
    f = await page.find("Player");
    ok(!f && await page.told() === "None of those in this dimension.", at + ": the nearest player to a player is never themselves", await page.told());
    await page.foot(); await page.snap("1-none");

    // the Nether: no world spawn and no beds there
    await page.sheet(false);
    await page.press('#mmDims [data-dim="nether"]'); await sleep(300);
    ok(J(await page.kinds()) === J(["Player", "Portal built", "Waypoint"]), at + ", the Nether: only what can be there", await page.kinds());
    await page.done("owner");
  }

  // ---- 2. a friend, where positions are not shown to friends (the default)
  {
    const page = await open(size, "friend", "server=on", "online=2");
    ok(J(await page.kinds()) === J(["World spawn", "Portal built", "Waypoint"]), at + ", friend: no Player and no Bed to look for", await page.kinds());
    ok(await page.eval("!st.positions"), at + ", friend: and the server sent no positions");
    const f = await page.find("Waypoint");
    const mid = { x: 8, z: -24 }, want = nearest((await page.sent()).filter((w) => DIM[w.dim] === "over"), mid);
    ok(!!f && +f[5] === want.x && +f[6] === want.z, at + ", friend: the nearest waypoint is found", [f && f[0], want]);
    ok(!!f && f[4] === "World spawn", at + ", friend: measured from world spawn, the first start a friend has", f && f[4]);
    await page.done("friend");
  }

  // ---- 3. a friend who may not see player names: homes are not sent, so none can be found
  {
    const page = await open(size, "friend", "names=hidden", "server=on", "online=2");
    const sent = await page.sent();
    ok(sent.length > 0 && !sent.some((w) => w.icon === "home"), at + ", names hidden: no waypoint with the home icon is sent", sent.filter((w) => w.icon === "home").length);
    ok(!(await page.kinds()).includes("Player"), at + ", names hidden: no Player kind");
    // every waypoint Find nearest can reach, hopping from each to the next: none is a home
    const places = new Set(sent.map((w) => DIM[w.dim] + "|" + w.x + "|" + w.z));
    const f = await page.find("Waypoint");
    ok(!!f && places.has("over|" + f[5] + "|" + f[6]), at + ", names hidden: what is found is one of the waypoints that were sent", f && f[0]);
    ok(!!f && !/\bhome\b/i.test(f[1]), at + ", names hidden: and it is not a home", f && f[1]);
    await page.still(); await page.snap("3-names-hidden");
    await page.done("names hidden");
  }
}

await set("reset=1");
console.log(failed ? `${failed} FAILED, ${passed} passed` : `all ${passed} checks passed`);
process.exit(failed ? 1 : 0);
