// Server settings > Map in a real (headless) browser, under the page's real Content-Security-Policy:
// the owner's tab with its two groups, the question before spoilers are allowed, each world keeping
// its own value, the positions switch reaching a friend, the presets editor as a panel of the tab,
// and that a moderator, a friend and the map itself see nothing of it. And the seed: nobody is given
// it while spoilers are off, everybody the same one once the server has read it, nobody again after
// it is switched off; the map does not ask for it by itself (tests/browser/predicted.mjs: only on a tick). Each part runs at 1280x800 and at 390x844 (a phone,
// touch).
//
//   python3 scripts/preview.py 8807 &                  # the page with the cloud faked; nothing leaves this machine
//   node tests/browser/mapsettings.mjs [port] [folder for screenshots]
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
const PORT = +(args[0] || 8807), SHOTS = args[1] || "", BASE = "http://127.0.0.1:" + PORT;
const KEY = "friend-token", START = BASE + "/#k=" + KEY;
if (SHOTS) mkdirSync(SHOTS, { recursive: true });
let failed = 0, passed = 0;
function ok(cond, what, detail) { if (cond) { passed++; } else { failed++; console.log("FAIL: " + what + (detail !== undefined ? "  -> " + JSON.stringify(detail) : "")); } }
const J = JSON.stringify;
const set = async (q) => { const r = await fetch(BASE + "/__preview?" + q, { redirect: "manual" }); if (r.status !== 303) throw new Error("the preview did not take " + q + ": " + r.status); };
const KNOWN = /^log: Failed to load resource: the server responded with a status of 404 \(Not Found\) http:\/\/127\.0\.0\.1:\d+\/api\/skin$/;
// The owner's Map tab asks whether the current world's seed has arrived; "not yet" is a 404, which the browser notes.
const NO_SEED_YET = /^log: Failed to load resource: the server responded with a status of 404 \(Not Found\) http:\/\/127\.0\.0\.1:\d+\/api\/map\/seed$/;
const SIZES = [{ name: "desktop", width: 1280, height: 800 }, { name: "phone", width: 390, height: 844, mobile: true, touch: true }];
// What the page is sent as whoever the preview says we are (the same request the page makes).
const status = async () => (await fetch(BASE + "/api/status", { headers: { "X-Key": KEY } })).json();
// GET /api/map/seed as each of the three, one after another: [[status, seed, version, Cache-Control], ...]
async function seeds() {
  const out = [];
  for (const who of ["owner", "moderator", "friend"]) {
    await set("who=" + who);
    const r = await fetch(BASE + "/api/map/seed", { headers: { "X-Key": KEY } }), j = await r.json().catch(() => ({}));
    out.push([r.status, j.seed || null, j.version || null, r.headers.get("cache-control")]);
  }
  await set("who=owner");
  return out;
}

async function open(size, who, ...switches) {
  await set("who=" + who); for (const q of switches) await set(q);
  const page = await launch(size);
  const outside = [], posts = [], gets = [];
  page.on((m) => {
    if (m.method !== "Fetch.requestPaused") return;
    const r = m.params.request;
    if (r.method === "POST") posts.push(r.url.slice(BASE.length) + " " + (r.postData || ""));
    else gets.push(r.url.slice(BASE.length));
    if (r.url.startsWith(BASE + "/") || r.url.startsWith("data:") || r.url === "about:blank") page.send("Fetch.continueRequest", { requestId: m.params.requestId }).catch(() => {});
    else { outside.push(r.url); page.send("Fetch.failRequest", { requestId: m.params.requestId, errorReason: "BlockedByClient" }).catch(() => {}); }
  });
  await page.send("Fetch.enable", { patterns: [{ urlPattern: "*" }] });
  await page.send("Page.addScriptToEvaluateOnNewDocument", { source: "try { localStorage.setItem('mc-chat-open', '0'); } catch (e) { /* no storage */ }" });
  Object.assign(page, { outside, posts, gets, phone: !!size.mobile, size: size.name });
  page.q = (sel, what = "textContent") => page.eval("(() => { const e = document.querySelector(" + J(sel) + "); return e ? e." + what + " : null; })()");
  page.press = async (sel) => { const hit = await page.eval("(() => { const e = document.querySelector(" + J(sel) + "); if (!e || e.disabled) return false; e.click(); return true; })()"); await sleep(350); return hit; };
  page.shown = (sel) => page.eval("(() => { const e = document.querySelector(" + J(sel) + "); return !!e && getComputedStyle(e).display !== 'none' && getComputedStyle(e).visibility !== 'hidden' && e.getClientRects().length > 0; })()");
  page.sw = (id) => page.eval("(() => { const b = document.getElementById(" + J(id) + "); return [b.getAttribute('aria-checked'), b.querySelector('b').textContent]; })()");
  page.pick = async (name) => { await page.eval("(() => { const s = document.getElementById('msWorld'); s.value = " + J(name) + "; s.dispatchEvent(new Event('change', { bubbles: true })); })()"); await sleep(250); };
  page.snap = async (name) => { if (SHOTS) { await sleep(150); await page.shot(join(SHOTS, name + "-" + size.name + ".png")); } };
  page.inside = (sel) => page.eval("(() => { const r = document.querySelector(" + J(sel) + ").getBoundingClientRect(); return r.left >= 0 && r.right <= innerWidth + 0.5 && r.width > 0; })()");
  await page.goto(START, "typeof st !== 'undefined' && !!st");
  await sleep(300);
  return page;
}

for (const size of SIZES) {
  const at = size.name;
  await set("reset=1");

  // ---- the owner
  let page = await open(size, "owner");
  await page.press("#ownerBtn");
  ok(await page.shown('.tabs .btn[data-tab="map"]'), at + ", owner: Server settings has a MAP tab");
  await page.press('.tabs .btn[data-tab="map"]');
  ok(await page.shown("#pane-map") && !(await page.shown("#pane-worlds")), at + ": the tab opens its pane");
  const heads = await page.eval("Array.from(document.querySelectorAll('#msMain .set-h')).map((h) => h.firstChild.textContent.trim())");
  ok(J(heads) === J(["THIS WORLD", "ALL WORLDS"]), at + ": two titled groups", heads);
  const worlds = await page.eval("Array.from(document.getElementById('msWorld').options).map((o) => [o.value, o.textContent])");
  const st0 = await status();
  ok(worlds.length === st0.worlds.filter((w) => !w.found_on_disk).length && worlds.filter((w) => / \(current\)$/.test(w[1])).length === 1
     && await page.q("#msWorld", "value") === st0.world, at + ": the dropdown lists the worlds, the current one chosen and marked", worlds);
  ok(await page.eval("document.getElementById('msWorld').dataset.themed === '1'"), at + ": it is the page's own dropdown");
  ok(J(await page.sw("msSpoil")) === J(["false", "OFF"]) && await page.q("#msSpoilSay") === "The map shows only what players have explored.", at + ": spoilers start off, with one line under the switch", await page.q("#msSpoilSay"));
  ok(J(await page.sw("msPos")) === J(["false", "OFF"]) && await page.q("#msPosSay") === "Friends see no players on the map.", at + ": positions to friends start off (the preview's Terraform value)", await page.q("#msPosSay"));
  ok(/^WAYPOINT PRESETS \(7\)\.\.\.$/.test(await page.q("#preBtn")), at + ": the presets button counts them", await page.q("#preBtn"));
  for (const sel of ["#msSpoil", "#msPos", "#preBtn", "#msWorld + .tsel, #msWorld"]) ok(await page.inside(sel.split(",")[0]) || await page.inside("#msWorld"), at + ": " + sel + " fits the screen");
  await page.snap("1-map-tab");

  // the question before spoilers are allowed
  await page.press("#msSpoil");
  ok(await page.shown("#msAsk") && J(await page.sw("msSpoil")) === J(["false", "OFF"]) && !page.posts.some((p) => p.startsWith("/api/world/spoilers")), at + ": turning it on asks first and sends nothing");
  ok(await page.q("#msAskTitle") === "Give everyone this world's seed?" && (await page.q("#msAsk")).includes("get the seed of " + worlds.find((w) => w[0] === st0.world)[1].replace(" (current)", "") + " and keeps it for good"), at + ": the question names the world", await page.q("#msAsk"));
  ok(await page.eval("document.activeElement.id") === "msAskNo", at + ": the keyboard lands on CANCEL");
  await page.snap("2-ask");
  await page.press("#msAskNo");
  ok(!(await page.shown("#msAsk")) && J(await page.sw("msSpoil")) === J(["false", "OFF"]) && await page.eval("document.activeElement.id") === "msSpoil", at + ": CANCEL changes nothing and goes back to the switch");
  await page.press("#msSpoil"); await page.press("#msAskYes"); await sleep(400);
  ok(J(await page.sw("msSpoil")) === J(["true", "ON"]) && !(await page.shown("#msAsk")), at + ": ALLOW SPOILERS turns it on", await page.sw("msSpoil"));
  ok(page.posts.filter((p) => p.startsWith("/api/world/spoilers")).length === 1 && J(JSON.parse(page.posts.find((p) => p.startsWith("/api/world/spoilers")).split(" ").slice(1).join(" "))) === J({ name: st0.world, on: true }), at + ": one request, for that world", page.posts);
  await sleep(500);
  ok(/^Spoilers allowed for /.test(await page.q("#msToast")) && await page.q("#msSpoilSay") === "Allowed. Predictions appear after the next map update.", at + ": it says so, and that the seed comes with the next map update", [await page.q("#msToast"), await page.q("#msSpoilSay")]);
  await page.snap("3-spoilers-on");
  // the seed: nobody has it until the server has read it; then everyone the same one
  let got = await seeds();
  ok(got.every((g) => g[0] === 404 && g[1] === null), at + ": allowed, but no map update yet: no seed for anyone", got);
  await set("mapupdate=1");
  got = await seeds();
  ok(got.every((g) => g[0] === 200 && /^-?[0-9]{1,19}$/.test(g[1]) && g[1] === got[0][1] && g[2] === "26.4.1" && /no-store/.test(g[3])), at + ": after a map update the owner, a moderator and a friend get the same seed and version, never stored", got);
  const theSeed = got[0][1];
  await page.pick(worlds.find((w) => w[0] !== st0.world)[0]); await page.pick(st0.world); await sleep(700);     // (looked at again: the tab asks again)
  ok(await page.q("#msSpoilSay") === "Allowed. Everyone with the link has a Predicted group on the map, and can get this world's seed.", at + ": the line says what everyone now has", await page.q("#msSpoilSay"));
  ok(await page.eval("!document.documentElement.innerHTML.includes(" + J(theSeed) + ") && !JSON.stringify(Object.assign({}, localStorage, sessionStorage)).includes(" + J(theSeed) + ") && !location.href.includes(" + J(theSeed) + ")"), at + ": the settings tab asked whether there is one, and kept or showed nothing of it");
  await page.snap("3b-seed-there");
  // each world has its own
  const other = worlds.find((w) => w[0] !== st0.world)[0];
  await page.pick(other);
  ok(J(await page.sw("msSpoil")) === J(["false", "OFF"]), at + ": another world in the dropdown has its own value (off)", await page.sw("msSpoil"));
  await page.pick(st0.world);
  ok(J(await page.sw("msSpoil")) === J(["true", "ON"]), at + ": and back, this world's is still on");
  let st = await status();
  ok(st.worlds.find((w) => w.name === st0.world).map_spoilers === true && st.worlds.filter((w) => w.map_spoilers).length === 1, at + ": the settings hold it for that one world");
  // it survives a reload, and off needs no question
  await page.close(); page = await open(size, "owner");
  await page.press("#ownerBtn"); await page.press('.tabs .btn[data-tab="map"]');
  ok(J(await page.sw("msSpoil")) === J(["true", "ON"]), at + ": after a reload it is still on");
  await page.press("#msSpoil"); await sleep(400);
  ok(J(await page.sw("msSpoil")) === J(["false", "OFF"]) && !(await page.shown("#msAsk")) && /^Spoilers off for /.test(await page.q("#msToast")), at + ": turning it off asks nothing", await page.q("#msToast"));
  got = await seeds();
  ok(got.every((g) => g[0] === 404 && g[1] === null), at + ": switched off, nobody is given the seed any more", got);
  await set("mapupdate=1"); got = await seeds();
  ok(got.every((g) => g[0] === 404 && g[1] === null), at + ": and a map update while it is off reads no seed", got);

  // the "?" on All worlds
  ok(!(await page.shown("#msTip")) && await page.q("#msHelp", "getAttribute('aria-expanded')") === "false", at + ": the tip starts closed");
  await page.press("#msHelp");
  ok(await page.shown("#msTip") && await page.q("#msHelp", "getAttribute('aria-expanded')") === "true" && (await page.q("#msTip")).startsWith("This is about friends only."), at + ": ? opens it", await page.q("#msTip"));
  await page.press("#msHelp");
  ok(!(await page.shown("#msTip")), at + ": and closes it");

  // positions to friends: the switch is what a friend gets
  await set("server=on"); await set("online=2"); await sleep(2600);
  await set("who=friend"); st = await status();
  ok(!("positions" in st) && !st.can.includes("map.positions"), at + ", friend: no positions while it is off");
  await set("who=owner");
  await page.press("#msPos"); await sleep(400);
  ok(J(await page.sw("msPos")) === J(["true", "ON"]) && await page.q("#msPosSay") === "Friends see where online players are.", at + ": the owner turns positions on", await page.q("#msPosSay"));
  await page.snap("4-positions-on");
  await set("who=friend"); st = await status();
  ok(Array.isArray(st.positions) && st.can.includes("map.positions") && !("friends_positions" in st) && !J(st).includes("map_spoilers"), at + ", friend: positions arrive, and nothing about the settings", Object.keys(st));
  await set("names=hidden"); st = await status();
  ok(!("positions" in st), at + ", friend: but never when names are hidden from friends");
  await set("who=owner"); await sleep(5200);         // (the page's own poll brings the new status)
  ok((await page.q("#msPosSay")).startsWith("Friends are not shown who is online") && J(await page.sw("msPos")) === J(["true", "ON"]), at + ": the owner is told the switch does nothing then", await page.q("#msPosSay"));
  await set("names=shown"); await sleep(5200);
  await page.press("#msPos"); await sleep(400);
  ok(J(await page.sw("msPos")) === J(["false", "OFF"]), at + ": and off again");

  // the presets editor is a panel of this tab
  await page.press("#preBtn");
  ok(await page.shown("#preBox") && !(await page.shown("#msMain")) && await page.eval("document.querySelectorAll('#preList .preset').length") === 7, at + ": WAYPOINT PRESETS opens the editor in place of the settings");
  await page.snap("5-presets");
  await page.press("#preCancel");
  ok(!(await page.shown("#preBox")) && await page.shown("#msMain") && await page.eval("document.activeElement.id") === "preBtn", at + ": CANCEL goes back to the settings");
  ok(!(await page.shown("#pane-worlds #preBtn")) && await page.eval("!document.querySelector('#pane-worlds #preBtn')"), at + ": the Worlds tab no longer has the button");

  // the map shows no setting, lock or hint (with spoilers on for this world, too)
  await page.press("#msSpoil"); await page.press("#msAskYes"); await sleep(400);
  await page.eval("closeScreen()"); await sleep(300);
  await page.eval("document.getElementById('mapBtn').click()"); await sleep(1500);
  const menu = await page.eval("document.getElementById('mm').textContent");
  ok(!/spoiler|setting|locked|allowed/i.test(menu) && await page.eval("!document.querySelector('#mm [data-group=spoil], #mm .spoil')"), at + ", owner: the map says nothing of a setting", menu.match(/.{0,30}(spoiler|setting|locked|allowed).{0,30}/i));
  ok(J(await page.eval("Array.from(document.querySelectorAll('#mmGroups [data-group]')).map((g) => g.dataset.group)")) === J(["real", "tool"]), at + ": its groups are Explored and Tools");
  await set("mapupdate=1"); await sleep(600);
  ok(page.gets.includes("/api/map") && !page.gets.slice(page.gets.lastIndexOf("/api/map")).some((u) => u.startsWith("/api/map/seed")), at + ", owner: the map itself does not ask for the seed", page.gets.filter((u) => u.includes("seed")));
  await page.snap("6-map");
  ok(page.outside.length === 0, at + ", owner: nothing was asked of another host", page.outside);
  ok(page.errors.filter((e) => !KNOWN.test(e) && !NO_SEED_YET.test(e)).length === 0, at + ", owner: nothing in the console", page.errors.filter((e) => !KNOWN.test(e)));
  await page.close();

  // ---- a moderator and a friend: no tab, and the writes are refused
  for (const who of ["moderator", "friend"]) {
    page = await open(size, who);
    ok(await page.eval("!document.querySelector('.tabs .btn[data-tab=\"map\"]').getClientRects().length"), at + ", " + who + ": no MAP tab");
    const tries = await page.eval("Promise.all([['/api/world/spoilers', { name: " + J(st0.world) + ", on: false }], ['/api/map/positions', { on: true }]].map(([p, b]) => fetch(p, { method: 'POST', headers: { 'X-Key': '" + KEY + "', 'Content-Type': 'application/json' }, body: JSON.stringify(b) }).then((r) => r.status)))");
    ok(J(tries) === J([403, 403]), at + ", " + who + ": both writes are refused", tries);
    await page.eval("document.getElementById('mapBtn').click()"); await sleep(1200);
    ok(!/spoiler|setting|locked/i.test(await page.eval("document.getElementById('mm').textContent")), at + ", " + who + ": the map says nothing of a setting");
    ok(page.gets.includes("/api/map") && !page.gets.some((u) => u.startsWith("/api/map/seed")), at + ", " + who + ": the page never asked for the seed", page.gets.filter((u) => u.includes("seed")));
    await page.close();
  }
  await set("who=owner"); st = await status();
  ok(st.worlds.find((w) => w.name === st0.world).map_spoilers === true && st.friends_positions.on === false, at + ": and nothing they tried changed anything");
}
await set("reset=1");
console.log(failed ? failed + " FAILED, " + passed + " passed" : "all " + passed + " checks passed");
process.exit(failed ? 1 : 0);
