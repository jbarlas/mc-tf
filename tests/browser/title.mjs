// The title screen in a real (headless) browser, under the page's real Content-Security-Policy,
// against the real page function with the cloud faked (scripts/preview.py):
//   - STOP SERVER says STOPPING at once, before the server has answered, then follows the real
//     steps (saving, drawing the map, switching off) as one state, never ASLEEP or an address
//     while the machine is still on; START AGAIN is offered small while the map is drawn; a
//     refused stop puts the sign back and says why; a stop with no clear answer (504) stays
//     STOPPING and follows the status, and says it didn't stop only if the status never shows it;
//   - START SERVER says WAKING UP at once; a page opened while the server is already starting (a
//     reload, another tab) shows the loading screen too, once (BACK keeps the title);
//   - How to join is a small (i) in the top-left corner, clear of everything else;
//   - phones: the footer is one block under the buttons, never over the scene; the title has no
//     CSS filter (iPhone Safari blurs a filtered pixel canvas); the world map's New pin card fits
//     the screen with 16 px text boxes (no iPhone zoom), and the measurement sign's X never
//     covers its text.
//
//   python3 scripts/preview.py 8811 &                  # nothing leaves this machine
//   node tests/browser/title.mjs [port] [folder for screenshots]
//
// Always headless (cdp.mjs refuses to open a window); any request to another host is failed
// before it leaves and counted as a failure. The preview is one person at a time: run nothing
// else against the same port meanwhile.
import { launch, sleep } from "../../design/v2-character/tests/cdp.mjs";
import { mkdirSync } from "node:fs";
import { join } from "node:path";

const PORT = +(process.argv[2] || 8811), SHOTS = process.argv[3] || "", BASE = "http://127.0.0.1:" + PORT;
const KEY = "friend-token", START = BASE + "/#k=" + KEY;
if (SHOTS) mkdirSync(SHOTS, { recursive: true });
let failed = 0, passed = 0;
function ok(cond, what, detail) { if (cond) { passed++; } else { failed++; console.log("FAIL: " + what + (detail !== undefined ? "  -> " + JSON.stringify(detail) : "")); } }
const J = JSON.stringify;
const set = async (q) => { const r = await fetch(BASE + "/__preview?" + q, { redirect: "manual" }); if (r.status !== 303) throw new Error("the preview did not take " + q + ": " + r.status); };
const KNOWN = /Failed to load resource: the server responded with a status of (404 \(Not Found\) http:\/\/127\.0\.0\.1:\d+\/api\/skin|50[24] .*\/api\/stop)$/;
const DESKTOP = { name: "desktop", width: 1280, height: 800 };
const PHONE = { name: "phone", width: 390, height: 844, dpr: 3, mobile: true, touch: true };

async function open(size, who, extra) {
  await set("reset=1"); await set("who=" + who); for (const q of extra || []) await set(q);
  const page = await launch(size);
  const outside = [];
  page.hold = null; page.held = [];   // hold = "/api/stop": that request waits until released
  page.on((m) => {
    if (m.method !== "Fetch.requestPaused") return;
    const url = m.params.request.url, id = m.params.requestId;
    if (page.hold && url.startsWith(BASE + page.hold)) { page.held.push(id); return; }
    if (url.startsWith(BASE + "/") || url.startsWith("data:") || url === "about:blank") page.send("Fetch.continueRequest", { requestId: id }).catch(() => {});
    else { outside.push(url); page.send("Fetch.failRequest", { requestId: id, errorReason: "BlockedByClient" }).catch(() => {}); }
  });
  await page.send("Fetch.enable", { patterns: [{ urlPattern: "*" }] });
  Object.assign(page, { outside, size: size.name });
  page.q = (sel, what = "textContent") => page.eval("(() => { const e = document.querySelector(" + J(sel) + "); return e ? e." + what + " : null; })()");
  page.press = async (sel) => page.eval("(() => { const e = document.querySelector(" + J(sel) + "); if (!e || e.disabled) return false; e.click(); return true; })()");
  page.shown = (sel) => page.eval("(() => { const e = document.querySelector(" + J(sel) + "); return !!e && getComputedStyle(e).display !== 'none' && getComputedStyle(e).visibility !== 'hidden' && e.getClientRects().length > 0; })()");
  page.box = (sel) => page.eval("(() => { const e = document.querySelector(" + J(sel) + "); if (!e || !e.getClientRects().length) return null; const r = e.getBoundingClientRect(); return { l: r.left, t: r.top, r: r.right, b: r.bottom, w: r.width, h: r.height }; })()");
  page.sign = () => page.eval("({ status: document.getElementById('statusText').textContent, line: getComputedStyle(document.getElementById('addrLine')).display === 'none' ? null : document.getElementById('addrLine').textContent, "
    + "start: getComputedStyle(document.getElementById('startBtn')).display === 'none' ? null : document.getElementById('startBtn').textContent, "
    + "again: getComputedStyle(document.getElementById('againBtn')).display === 'none' ? null : document.getElementById('againBtn').textContent, "
    + "loader: getComputedStyle(document.querySelector('.plaque .loader')).display !== 'none', ip: (document.querySelector('.plaque .ipfbText') || {}).textContent || '', "
    + "stop: document.getElementById('stopBtn').textContent, stopOff: document.getElementById('stopBtn').disabled, msg: document.getElementById('msgLine').textContent })");
  page.snap = async (name) => { if (SHOTS) await page.shot(join(SHOTS, name + "-" + page.size + ".png")); };
  page.done = async (what) => {
    ok(outside.length === 0, page.size + ", " + what + ": nothing was asked of another host", outside);
    const bad = page.errors.filter((e) => !KNOWN.test(e));
    ok(bad.length === 0, page.size + ", " + what + ": no errors or policy violations", bad);
    await page.close();
  };
  await page.goto(START, "typeof st !== 'undefined' && !!st && st.status === 'RUNNING' || (typeof st !== 'undefined' && !!st && st.status === 'TERMINATED')");
  await sleep(500);
  // The chat sheet (open on a staff member's first visit) closed, so the screenshots show the title.
  if (await page.eval("!!document.getElementById('chatToggle') && document.getElementById('chatToggle').getAttribute('aria-expanded') === 'true'")) { await page.press("#chatToggle"); await sleep(300); }
  return page;
}
const apart = (a, b) => !a || !b || a.r <= b.l || b.r <= a.l || a.b <= b.t || b.b <= a.t;

// ---------------------------------------------------------------- Stop, step by step
for (const size of [DESKTOP, PHONE]) {
  const at = size.name;
  const page = await open(size, "owner", ["server=on"]);
  await page.waitFor("st.ready === true", 15000); await sleep(300);
  let s = await page.sign();
  ok(s.status === "READY!" && s.stop === "STOP SERVER" && !s.stopOff && !s.loader, at + ": READY to begin with", s);
  await page.snap("1-ready");
  page.hold = "/api/stop";
  ok(await page.press("#stopBtn"), at + ": STOP SERVER can be pressed");
  await sleep(60);   // well before any answer: the request is held
  s = await page.sign();
  ok(page.held.length === 1, at + ": the stop request has been sent (and is held)", page.held.length);
  ok(s.status === "STOPPING..." && s.line === "Asking the server to stop..." && s.loader && s.stop === "STOPPING..." && s.stopOff && !s.start && !s.again,
    at + ": at once, before the answer: STOPPING, the blocks blink, the button is off", s);
  ok(await page.q("#plaque", "getAttribute('aria-live')") === "polite" && await page.q("#msgLine", "getAttribute('role')") === "status", at + ": the sign is a polite live region (a screen reader hears STOPPING)");
  await page.snap("2-stopping-at-once");
  page.hold = null;
  for (const id of page.held.splice(0)) await page.send("Fetch.continueRequest", { requestId: id });
  // Saving (halting), then the map (resting), then the VM switching off, then asleep.
  await page.waitFor("document.getElementById('statusText').textContent === 'STOPPING...' && /Saving the world/.test(document.getElementById('addrLine').textContent)", 10000);
  s = await page.sign();
  ok(s.status === "STOPPING..." && !s.start && s.loader && s.ip === "" && s.msg === "", at + ": saving: one STOPPING state", s);
  await page.waitFor("st.resting === true", 20000); await sleep(200);
  s = await page.sign();
  ok(s.status === "STOPPING..." && /Drawing the map/.test(s.line) && s.start === null && s.again === "START AGAIN" && s.loader && s.ip === "",
    at + ": drawing the map: still STOPPING (no ASLEEP, no START SERVER, no address), START AGAIN offered small", s);
  ok(/Stopping/.test(await page.eval("document.title")), at + ": the tab says Stopping too", await page.eval("document.title"));
  // The backup IP never shows on its own: with a fixed name, as on the real server.
  await page.eval("st.fixed_name = 'treehug.duckdns.org'; st.address = 'treehug.duckdns.org'; st.ip_address = '35.0.0.1'; render()");
  s = await page.sign();
  ok(s.ip === "" && s.status === "STOPPING...", at + ": no stray backup IP while stopping", s);
  await page.snap("3-drawing-map");
  await page.waitFor("st.status === 'TERMINATED' || st.status === 'STOPPING'", 30000);
  await page.waitFor("st.status === 'TERMINATED'", 30000); await sleep(200);
  s = await page.sign();
  ok(s.status === "ASLEEP" && s.start === "START SERVER" && !s.again && !s.loader, at + ": off: ASLEEP with START SERVER", s);
  // Start: WAKING UP at once.
  page.hold = "/api/start";
  await page.press("#startBtn"); await sleep(60);
  s = await page.sign();
  ok(s.status === "WAKING UP" && s.start === "STARTING..." && s.loader, at + ": START SERVER: WAKING UP at once", s);
  page.hold = null;
  for (const id of page.held.splice(0)) await page.send("Fetch.continueRequest", { requestId: id });
  await page.done("stop and start");
}

// ---------------------------------------------------------------- opened while it is already starting
for (const size of [DESKTOP, PHONE]) {
  const at = size.name + ", opened mid-start";
  await set("reset=1"); await set("who=owner"); await set("server=off");
  const r = await fetch(BASE + "/api/start", { method: "POST", headers: { "X-Key": KEY } });   // pressed somewhere else
  ok(r.ok, at + ": started elsewhere", r.status);
  const page = await launch(size);
  page.on((m) => { if (m.method === "Fetch.requestPaused") { const u = m.params.request.url; if (u.startsWith(BASE + "/") || u.startsWith("data:")) page.send("Fetch.continueRequest", { requestId: m.params.requestId }).catch(() => {}); else page.send("Fetch.failRequest", { requestId: m.params.requestId, errorReason: "BlockedByClient" }).catch(() => {}); } });
  await page.send("Fetch.enable", { patterns: [{ urlPattern: "*" }] });
  await page.goto(START, "typeof st !== 'undefined' && !!st");
  await sleep(400);
  const look = () => page.eval("({ load: document.getElementById('loadingScreen').classList.contains('on'), title: document.getElementById('titleScreen').classList.contains('on'), body: document.body.classList.contains('loading'), status: st.status, step: document.getElementById('loadStep').textContent })");
  let s = await look();
  ok(s.load && !s.title && s.body && /PROVISIONING|STAGING|RUNNING/.test(s.status), at + ": the dirt loading screen, as for a start pressed here", s);
  if (SHOTS) await page.shot(join(SHOTS, "8-opened-mid-start-" + size.name + ".png"));
  await page.eval("document.getElementById('loadBack').click()"); await sleep(3500);   // BACK: the title, and it stays
  s = await look();
  ok(!s.load && s.title, at + ": BACK keeps the title (it doesn't open again on the next status)", s);
  // A status that flips for a moment mid-boot (not starting, not settled either) doesn't re-arm it.
  await page.eval("(() => { const keep = st; st = Object.assign({}, keep, { status: 'RUNNING', ready: false, halting: true }); adoptStart(); st = keep; adoptStart(); })()");
  s = await look();
  ok(!s.load && s.title, at + ": a mid-boot flip doesn't reopen it after BACK", s);
  const errs = page.errors.filter((e) => !KNOWN.test(e));
  ok(errs.length === 0, at + ": no errors", errs);
  await page.close();
}

// ---------------------------------------------------------------- START AGAIN while the map is drawn
{
  const page = await open(PHONE, "friend", ["server=resting"]);
  await page.waitFor("st.resting === true", 10000); await sleep(200);
  let s = await page.sign();
  ok(s.status === "STOPPING..." && s.again === "START AGAIN" && s.start === null, "friend, resting: STOPPING with START AGAIN", s);
  const again = await page.box("#againBtn");
  ok(again && again.h >= 36, "START AGAIN is big enough to tap", again);
  page.hold = "/api/start";
  await page.press("#againBtn"); await sleep(60);
  s = await page.sign();
  ok(s.status === "WAKING UP" && s.again === null, "START AGAIN: WAKING UP at once", s);
  page.hold = null;
  for (const id of page.held.splice(0)) await page.send("Fetch.continueRequest", { requestId: id });
  await page.done("start again");
}

// ---------------------------------------------------------------- a refused stop
{
  const page = await open(DESKTOP, "owner", ["server=on"]);
  await page.waitFor("st.ready === true", 15000); await sleep(300);
  page.hold = "/api/stop";
  await page.press("#stopBtn"); await sleep(60);
  ok((await page.sign()).status === "STOPPING...", "refused: STOPPING at once");
  page.hold = null;
  const body = Buffer.from(J({ error: "Google Cloud refused the request; check the function logs." })).toString("base64");
  for (const id of page.held.splice(0)) await page.send("Fetch.fulfillRequest", { requestId: id, responseCode: 502, responseHeaders: [{ name: "Content-Type", value: "application/json" }], body });
  await sleep(400);
  const s = await page.sign();
  ok(s.status === "READY!" && s.stop === "STOP SERVER" && !s.stopOff && /^The server didn't stop: /.test(s.msg), "refused: back to READY, and it says why", s);
  await page.done("refused stop");
}

// ---------------------------------------------------------------- a stop that took too long to answer (504)
for (const real of [true, false]) {
  const at = real ? "504, then the stop shows" : "504, and the stop never shows";
  const page = await open(DESKTOP, "owner", ["server=on"]);
  await page.waitFor("st.ready === true", 15000); await sleep(300);
  page.hold = "/api/stop";
  await page.press("#stopBtn"); await sleep(60);
  page.hold = null;
  const body = Buffer.from(J({ error: "Google Cloud is still working on it. Refresh in a minute." })).toString("base64");
  for (const id of page.held.splice(0)) await page.send("Fetch.fulfillRequest", { requestId: id, responseCode: 504, responseHeaders: [{ name: "Content-Type", value: "application/json" }], body });
  await sleep(400);
  let s = await page.sign();
  const err = () => page.q("#msgLine", "classList.contains('err')");
  ok(s.status === "STOPPING..." && s.stopOff && s.loader && /taking longer than usual/.test(s.msg) && !/didn't stop/.test(s.msg) && !(await err()),
    at + ": still STOPPING, no 'didn't stop', it says it is taking longer", s);
  if (real) {
    // The stop had begun after all (here: asked again behind the page's back): the sign follows it.
    const r = await fetch(BASE + "/api/stop", { method: "POST", headers: { "X-Key": KEY } });
    ok(r.ok, at + ": the stop goes through", r.status);
    await page.waitFor("/Saving the world/.test(document.getElementById('addrLine').textContent)", 15000);
    s = await page.sign();
    ok(s.status === "STOPPING..." && s.msg === "", at + ": follows the real steps; the 'taking longer' line is gone", s);
  } else {
    await page.eval("stopAsked = Date.now() - STOP_ASK_MS - 1; render()");
    s = await page.sign();
    ok(s.status === "READY!" && s.stop === "STOP SERVER" && !s.stopOff && /^The server didn't stop\./.test(s.msg) && await err(),
      at + ": after two minutes: back to READY, and now it says it didn't stop", s);
  }
  await page.done(at);
}

// ---------------------------------------------------------------- between phone and desktop (521-700 px)
// The footer stays in the corners there (the one-block footer is for 520 px and less): nothing it
// holds may touch the buttons, the corner buttons or the walk hint.
for (const width of [521, 600, 700]) {
  const page = await open({ name: width + "px", width, height: 900 }, "owner", ["server=on"]);
  await page.waitFor("st.ready === true", 15000); await sleep(600);
  const b = {};
  for (const id of ["playHint", "versionText", "privacy", "seedlink", "cornerStatus", "helpBtn"]) b[id] = await page.box("#" + id);
  const stack = await page.box(".menu-stack"), corner = await page.box(".corner-btns"), plaque = await page.box(".plaque");
  const foot = ["versionText", "privacy", "seedlink", "cornerStatus"].map((k) => b[k]).filter(Boolean);
  ok(foot.length >= 1 && foot.every((f) => apart(f, stack) && apart(f, plaque) && apart(f, corner) && apart(f, b.playHint)), width + " px: the footer touches nothing", { foot, stack });
  ok(apart(b.playHint, corner) && apart(b.playHint, b.helpBtn) && b.playHint.r <= width, width + " px: the walk hint clears the corner buttons", { hint: b.playHint, corner });
  await page.done(width + " px");
}

// ---------------------------------------------------------------- the (i), the corners and the footer
for (const size of [DESKTOP, PHONE]) {
  const at = size.name;
  const page = await open(size, "owner", ["server=on", "online=2"]);
  await page.waitFor("st.ready === true", 15000); await sleep(600);
  ok(await page.q(".menu-stack #helpBtn") === null, at + ": HOW TO JOIN is not in the menu any more");
  const info = await page.box("#helpBtn"), corner = await page.box(".corner-btns"), title = await page.box("#titleArt");
  ok(info && info.l <= 12 && info.t <= 12 && info.w >= 44 && info.h >= 44, at + ": the (i) is top left, 44 px", info);
  ok(apart(info, corner) && apart(info, title), at + ": clear of the top-right buttons and the title", [info, corner, title]);
  ok(await page.eval("document.getElementById('helpBtn').getAttribute('aria-label')") === "How to join", at + ": named How to join");
  if (at === "desktop") {
    ok(apart(info, await page.box("#playHint")), at + ": the walk hint sits beside it", await page.box("#playHint"));
  } else {
    // The footer is one block under the buttons, and the scene starts below it.
    const foot = await page.box("#footLinks"), menu = await page.box(".menu-stack");
    const top = await page.eval("parseFloat(getComputedStyle(document.documentElement).getPropertyValue('--scene-top')) || 0");
    ok(foot && menu && foot.t >= menu.b && foot.b <= top + 1, at + ": the footer is under the buttons and above the scene", { foot, menu, top });
    const items = await page.eval("Array.from(document.querySelectorAll('#footLinks > *')).filter((e) => e.getClientRects().length).map((e) => { const r = e.getBoundingClientRect(); return { id: e.id || e.className, l: r.left, t: r.top, r: r.right, b: r.bottom }; })");
    let overlap = null;
    for (let i = 0; i < items.length; i++) for (let k = i + 1; k < items.length; k++) if (!apart(items[i], items[k])) overlap = [items[i], items[k]];
    ok(!overlap, at + ": no two footer lines overlap", overlap);
    ok(items.every((e) => e.l >= 0 && e.r <= 390), at + ": the footer is inside the screen", items);
    ok(await page.eval("getComputedStyle(document.getElementById('titleArt')).filter") === "none", at + ": the title has no CSS filter");
    ok(await page.eval("getComputedStyle(document.querySelector('.btn.iconbtn')).fontSize") === "8px", at + ": the corner labels are the font's own 8 px");
  }
  await page.press("#helpBtn"); await sleep(300);
  ok(await page.shown("#helpScreen") && await page.q("#helpTitle") === "HOW TO JOIN", at + ": the (i) opens How to join");
  await page.snap("4-howto");
  await page.eval("document.querySelector('#helpScreen .done').click()"); await sleep(300);
  await page.snap("5-title");
  await page.done("corners and footer");
}

// ---------------------------------------------------------------- the world map on a phone
{
  const page = await open(PHONE, "owner", ["server=on"]);
  await page.waitFor("st.ready === true && !document.getElementById('mapBtn').classList.contains('hide')", 15000);
  if (await page.eval("document.getElementById('chatToggle') && document.getElementById('chatToggle').getAttribute('aria-expanded') === 'true'")) { await page.press("#chatToggle"); await sleep(300); }   // the chat sheet closed
  await page.press("#mapBtn");
  await page.waitFor("document.getElementById('mapScreen').classList.contains('on') && !!document.querySelector('#mmGroups [data-prom]')", 15000);
  await sleep(800);
  if (await page.eval("document.getElementById('mm').classList.contains('menu-open')")) { await page.press("#mmMenuBtn"); await sleep(400); }   // the Layers sheet closed
  // New pin: tap Drop pin, then the middle of the map.
  await page.press("#mmPinBtn"); await sleep(200);
  const m = await page.box("#mmMap");
  await page.touch("touchStart", [[m.l + m.w * 0.7, m.t + m.h * 0.75]]); await sleep(40); await page.touch("touchEnd", []); await sleep(600);
  await page.waitFor("!!document.getElementById('mmPinName')", 8000);
  await page.waitFor("!!document.getElementById('mmPinName')", 8000);
  const pop = await page.box("#mmPop");
  ok(pop.l >= 0 && pop.r <= 390 && pop.b <= 844, "New pin: the card is inside the screen", pop);
  ok(await page.eval("getComputedStyle(document.getElementById('mmPinName')).fontSize") === "16px", "New pin: the name box is 16 px (no iPhone zoom)");
  ok(await page.eval("getComputedStyle(document.querySelector('#mmPop .tsel-box')).fontFamily === getComputedStyle(document.getElementById('mmPinName')).fontFamily"), "New pin: a dropdown's value and a text box are the same face");
  ok(await page.eval("['mmStamp', 'mmCoords', 'mmPinBtn'].every((id) => { const e = document.getElementById(id); return !e || getComputedStyle(e).visibility === 'hidden' || !e.getClientRects().length; })"), "New pin: the lines along the bottom step aside");
  ok(/^Shown to everyone as OwnerName$/.test(await page.eval("Array.from(document.querySelectorAll('#mmPop p')).map((p) => p.textContent).find((t) => t.startsWith('Shown')) || ''")), "New pin: shown as the owner's Minecraft name",
    await page.eval("Array.from(document.querySelectorAll('#mmPop p')).map((p) => p.textContent)"));
  await page.snap("6-new-pin");
  await page.press("#mmPinCancel") || await page.eval("Array.from(document.querySelectorAll('#mmPop button')).find((b) => /Cancel/.test(b.textContent)).click()");
  await sleep(300);
  // The measurement sign: its X in a corner of its own. (Measure is a mode: its button first, then a press on the map.)
  ok(await page.press("#mmMeasBtn"), "measure: the Measure button can be pressed"); await sleep(200);
  await page.touch("touchStart", [[m.l + m.w * 0.3, m.t + m.h * 0.5]]); await sleep(40); await page.touch("touchEnd", []); await sleep(500);
  await page.waitFor("!document.getElementById('mmMeasure').classList.contains('hide')", 5000);
  const x = await page.box("#mmMClear"), texts = await page.eval("['mmMTitle', 'mmMRoute', 'mmMOther'].map((id) => { const e = document.getElementById(id); if (!e.getClientRects().length) return null; const r = e.getBoundingClientRect(); return { l: r.left, t: r.top, r: r.right, b: r.bottom }; }).filter(Boolean)");
  ok(x && x.w <= 22 && texts.every((t) => apart(t, x)), "measure: the X is small and covers no text", { x, texts });
  ok(await page.eval("(() => { const b = document.getElementById('mmMClear').getBoundingClientRect(); const h = document.elementFromPoint(b.left - 8, b.top + b.height / 2); return h && h.id === 'mmMClear'; })()"), "measure: a finger next to the X still hits it");
  await page.snap("7-measure");
  await page.done("map");
}

await set("reset=1");
console.log((failed ? "FAILED" : "OK") + ": " + passed + " passed, " + failed + " failed");
process.exit(failed ? 1 : 0);
