// The waypoints layer of the world map, in a real (headless) browser against scripts/preview.py:
// a friend reads, the owner and a moderator drop and remove pins, a phone-size screen.
//
//     node tests/waypoints.mjs            (from design/v2-character; starts its own preview.py)
//     WP_SHOTS=<folder> node tests/waypoints.mjs     also saves screenshots there
//
// Everything is invented (scripts/preview.py); nothing leaves the machine: requests to Google
// hosts are refused before they are sent.
import { launch, sleep } from "./cdp.mjs";
import { spawn } from "node:child_process";
import { mkdirSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

const ROOT = join(dirname(fileURLToPath(import.meta.url)), "..", "..", "..");
const PORT = Number(process.env.WP_PORT || 8816), BASE = "http://localhost:" + PORT;
const SHOTS = process.env.WP_SHOTS || "";
if (SHOTS) mkdirSync(SHOTS, { recursive: true });
let failed = 0;
// The preview has no skin service (a 404 the page expects); a refused pin is a 409 on purpose.
const real = (errors) => errors.filter((e) => !/\/api\/skin|\/api\/map\/waypoints\/(add|remove)/.test(e));
const ok = (name, pass, detail = "") => { if (!pass) failed++; console.log((pass ? "PASS " : "FAIL ") + name + (detail === "" ? "" : "  [" + detail + "]")); };

const server = spawn("python3", [join(ROOT, "scripts", "preview.py"), String(PORT)], { stdio: ["ignore", "pipe", "inherit"] });
const KEYED = await new Promise((go, fail) => { server.stdout.on("data", (d) => { const m = String(d).match(/#k=(\S+?)\)/); if (m) go(m[1]); }); server.on("exit", () => fail(new Error("preview.py did not start"))); });

const READY = "typeof st !== 'undefined' && st && st.map && st.map.on";
const text = (id) => `(document.getElementById(${JSON.stringify(id)}) || {textContent: null}).textContent`;
const shown = (id) => `(() => { const e = document.getElementById(${JSON.stringify(id)}); return !!e && !e.classList.contains("hide") && e.getClientRects().length > 0; })()`;
const COUNT = `(document.querySelector('[data-layer="waypoints"] .mm-rn') || {}).textContent`;

async function open(opts, role, names = "shown") {
  const p = await launch(opts);
  p.on(({ method, params }) => { if (method === "Fetch.requestPaused") p.send("Fetch.failRequest", { requestId: params.requestId, errorReason: "BlockedByClient" }).catch(() => {}); });
  await p.send("Fetch.enable", { patterns: ["*://*.google.com/*", "*://google.com/*", "*://*.googleapis.com/*", "*://*.gstatic.com/*", "*://*.googleusercontent.com/*"].map((urlPattern) => ({ urlPattern })) });
  await fetch(`${BASE}/__preview?who=${role}&server=on&online=2&names=${names}`, { redirect: "manual" });   // the preview's switches (asked by the test, not by the page)
  await p.goto(`${BASE}/#k=${KEYED}`, READY);
  await p.waitFor(`st.role === ${JSON.stringify(role)}`);
  await p.eval("document.getElementById('mapBtn').click(), 0");
  await p.waitFor(`document.getElementById('mapScreen').classList.contains('on') && Number(${COUNT}) > 0`);
  await sleep(300);
  // Where a block of the world is on the screen (the map opens on world spawn, one pixel a block).
  p.at = async (x, z) => { const r = await p.eval("(() => { const r = document.getElementById('mmCanvas').getBoundingClientRect(); return [r.left, r.top, r.width, r.height]; })()"); return [Math.round(r[0] + r[2] / 2 + (x - 8)), Math.round(r[1] + r[3] / 2 + (z + 24))]; };
  p.press = async (x, z) => { const [px, py] = await p.at(x, z); await p.mouse("mouseMoved", px, py); await p.click(px, py); await sleep(250); };
  p.type = async (words) => { await p.eval("(() => { const i = document.getElementById('mmPinName'); i.value = ''; i.focus(); })()"); await p.send("Input.insertText", { text: words }); };
  p.shoot = async (name) => { if (SHOTS) { await sleep(200); await p.shot(join(SHOTS, name + ".png")); } };
  return p;
}
const inside = `(() => { const b = document.getElementById('mmPop').getBoundingClientRect(), m = document.getElementById('mmMap').getBoundingClientRect(); return b.left >= m.left && b.right <= m.right && b.top >= m.top && b.bottom <= m.bottom; })()`;
const staffUi = `!!document.getElementById('mmPinBtn') || !!document.getElementById('mmPopRemove') || /Drop pin|Remove/.test(document.getElementById('mapScreen').textContent.replace(/removes? it/g, ''))`;

try {
  // ---- a friend: the layer is on, flags open a card, nothing to change them with
  let p = await open({}, "friend");
  ok("friend: the Waypoints layer is offered and on by default", await p.eval(`document.querySelector('[data-layer="waypoints"]').getAttribute('aria-checked')`) === "true");
  ok("friend: the count is this dimension's waypoints", await p.eval(COUNT) === "4", await p.eval(COUNT));
  ok("friend: no card until a flag is clicked", !(await p.eval(shown("mmPop"))));
  await p.press(-180, 140);
  ok("friend: a click on a flag opens its card", await p.eval(shown("mmPop")));
  const card = await p.eval(text("mmPop"));
  ok("friend: the card has the name, who saved it and where", card.includes("cow pen") && card.includes("by BlockFan_42 \u00b7 saved in the game") && card.includes("X -180 \u00b7 Y 71 \u00b7 Z 140"), card);
  ok("friend: the card says it is read-only", card.includes("Read-only here."));
  ok("friend: the distance sign measures to the waypoint", (await p.eval(shown("mmMeasure"))) && (await p.eval(text("mmMRoute"))) === "World spawn to cow pen", await p.eval(text("mmMRoute")));
  ok("friend: the card is inside the map", await p.eval(inside));
  ok("friend: no Drop pin and no Remove anywhere", !(await p.eval(staffUi)) && (await p.eval("document.getElementById('mmPin').childNodes.length")) === 0);
  await p.shoot("friend-card-desktop");
  await p.press(60, 120);
  ok("friend: a pin from the page says who by role", (await p.eval(text("mmPop"))).includes("by the owner \u00b7 pinned on the page"), await p.eval(text("mmPop")));
  // whose they are: the label under the pointer, the colours, the By player list
  const canvasNow = "document.getElementById('mmCanvas').toDataURL()";
  const makerRows = `Array.from(document.querySelectorAll('[data-maker]')).map((r) => r.querySelector('.mm-rl').textContent + '=' + r.getAttribute('aria-checked') + '/' + r.querySelector('.mm-rn').textContent)`;
  ok("friend: By player lists who made them, all on", JSON.stringify(await p.eval(makerRows)) === JSON.stringify(["BlockFan_42=true/2", "OwnerName=true/1", "a moderator=true/0", "the owner=true/1"]), JSON.stringify(await p.eval(makerRows)));
  ok("friend: the list has a heading and a colour swatch a row", (await p.eval("document.querySelector('.mm-makers .mm-mh').textContent")) === "By player" && (await p.eval("document.querySelectorAll('[data-maker] canvas').length")) === 4);
  { const [fx, fy] = await p.at(260, -200); await p.mouse("mouseMoved", fx + 200, fy + 150); await sleep(200); const before = await p.eval(canvasNow);
    await p.mouse("mouseMoved", fx, fy); await sleep(200); const on = await p.eval(canvasNow);
    ok("friend: pointing at a flag changes its label (whose it is)", before !== on);
    await p.shoot("friend-hover-label-desktop");
    await p.mouse("mouseMoved", fx + 200, fy + 150); await sleep(200);
    ok("friend: and it goes back when the pointer leaves", (await p.eval(canvasNow)) === before); }
  // two players' flags are two colours; a player's own two are one (read off the canvas, in the flag's frame)
  const flagColour = async (x, z) => { const [fx, fy] = await p.at(x, z); return p.eval(`(() => { const c = document.getElementById('mmCanvas'), r = c.getBoundingClientRect(), k = c.width / r.width; return Array.from(c.getContext('2d').getImageData(Math.round((${fx} - r.left - 9) * k) + 1, Math.round((${fy} - r.top) * k), 1, 1).data).join(','); })()`); };
  await p.tapKey("Escape"); await sleep(200);
  const [cA, cB, cC, cPin] = [await flagColour(-180, 140), await flagColour(-40, -150), await flagColour(260, -200), await flagColour(60, 120)];
  ok("friend: one colour a player, another for another, pins in the layer's own", cA === cB && cA !== cC && cPin === "255,155,224,255" && cA !== cPin && cC !== cPin, [cA, cB, cC, cPin].join(" | "));
  await p.eval("document.querySelector('[data-maker=\"0\"]').focus(), document.querySelector('[data-maker=\"0\"]').click(), 0"); await sleep(250);
  ok("friend: a player switched off stays in the list, off, and keeps the focus", (await p.eval(makerRows))[0] === "BlockFan_42=false/2" && (await p.eval("document.activeElement.dataset.maker")) === "0");
  await p.press(-180, 140);
  ok("friend: their flags are gone from the map", !(await p.eval(shown("mmPop"))));
  await p.press(260, -200);
  ok("friend: the others are still there", (await p.eval(text("mmPop"))).includes("the big oak"));
  await p.shoot("friend-by-player-desktop");
  await p.eval("document.querySelector('[data-maker=\"0\"]').click(), 0"); await sleep(250);
  await p.press(60, 120);
  await p.tapKey("Escape");
  ok("friend: Escape closes the card and stays on the map", !(await p.eval(shown("mmPop"))) && await p.eval("document.getElementById('mapScreen').classList.contains('on')"));
  await p.tapKey("Escape");
  ok("friend: Escape again leaves the map", !(await p.eval("document.getElementById('mapScreen').classList.contains('on')")));
  await p.eval("document.getElementById('mapBtn').click(), 0"); await sleep(300);
  await p.eval(`document.querySelector('[data-layer="waypoints"]').click(), 0`); await sleep(200);
  await p.press(-180, 140);
  ok("friend: with the layer off a click there opens no card", !(await p.eval(shown("mmPop"))));
  await p.eval(`document.querySelector('[data-layer="waypoints"]').click(), 0`);
  await p.eval(`document.querySelector('[data-dim="nether"]').click(), 0`); await sleep(400);
  ok("friend: the Nether has its own waypoints", await p.eval(COUNT) === "1", await p.eval(COUNT));
  ok("friend: nothing was refused or broken", real(p.errors).length === 0, p.errors.join(" | "));
  await p.close();

  // ---- a friend when names are not shown to friends
  p = await open({}, "friend", "hidden");
  await p.press(-180, 140);
  const anon = await p.eval(text("mmPop"));
  ok("names hidden: the card leaves out who saved it", anon.includes("cow pen") && anon.includes("Saved in the game") && !anon.includes("BlockFan_42") && anon.includes("Whoever saved it"), anon);
  ok("names hidden: no By player list", (await p.eval("document.querySelectorAll('[data-maker], .mm-makers').length")) === 0 && !(await p.eval("document.getElementById('mapScreen').textContent.includes('By player')")));
  { const px = async (x, z) => { const [fx, fy] = await p.at(x, z); return p.eval(`(() => { const c = document.getElementById('mmCanvas'), r = c.getBoundingClientRect(); return Array.from(c.getContext('2d').getImageData(Math.round(${fx} - r.left - 9) + 1, Math.round(${fy} - r.top), 1, 1).data).join(','); })()`); };
    await p.tapKey("Escape"); await sleep(200);
    const seen = [await px(-180, 140), await px(260, -200), await px(60, 120)];
    ok("names hidden: every flag is the one neutral colour", seen.every((c) => c === "255,155,224,255"), seen.join(" | ")); await p.press(-180, 140); }
  ok("names hidden: the name is nowhere on the page", !(await p.eval("document.documentElement.textContent.includes('BlockFan_42')")));
  await p.shoot("friend-names-hidden-desktop");
  await p.close();

  // ---- the owner: Drop pin, the rules as the server words them, Remove
  p = await open({}, "owner");
  ok("owner: Drop pin is there", await p.eval(shown("mmPinBtn")));
  await p.shoot("owner-map-desktop");
  await p.eval("document.getElementById('mmPinBtn').click(), 0"); await sleep(200);
  ok("owner: pressed, it asks where the pin goes", (await p.eval("document.getElementById('mmPinBtn').getAttribute('aria-pressed')")) === "true" && await p.eval(shown("mmPinHint")));
  await p.shoot("owner-drop-pin-place-desktop");
  await p.press(150, 60);
  ok("owner: a click on the map asks for the name", (await p.eval(shown("mmPop"))) && (await p.eval("document.activeElement.id")) === "mmPinName");
  const form = await p.eval(text("mmPop"));
  ok("owner: the form says where and who it is shown as", form.includes("X 150 \u00b7 Z 60") && form.includes("Shown to everyone as the owner"), form);
  await p.type("bad/name"); await p.eval("document.getElementById('mmPinSave').click(), 0"); await sleep(200);
  ok("owner: a name outside the rule is refused in words", (await p.eval(text("mmPopErr"))) === "A name is 1 to 24 letters, numbers, spaces, - _ or '.", await p.eval(text("mmPopErr")));
  await p.shoot("owner-drop-pin-error-desktop");
  await p.type("meeting spot"); await p.eval("document.getElementById('mmPinSave').click(), 0");
  await p.waitFor(`${text("mmPopErr")} === "There is already a pin called that."`);
  ok("owner: the server's refusal is shown in the form, which stays", await p.eval(shown("mmPinName")));
  await p.type("  the   lookout "); await p.tapKey("Enter");
  await p.waitFor(`${COUNT} === "5"`);
  await sleep(250);
  ok("owner: after a save the focus is on the new card", (await p.eval("document.activeElement.id")) === "mmPopClose", await p.eval("document.activeElement.id"));
  await p.tapKey("Escape"); await sleep(150);
  ok("owner: so Escape closes the card, not the map", !(await p.eval(shown("mmPop"))) && await p.eval("document.getElementById('mapScreen').classList.contains('on')"));
  await p.press(150, 60);
  const made = await p.eval(text("mmPop"));
  ok("owner: saved, the new pin's card is open", made.includes("the lookout") && made.includes("by the owner \u00b7 pinned on the page") && made.includes("X 150 \u00b7 Z 60"), made);
  ok("owner: the map says Saved.", (await p.eval(text("mmSaid"))) === "Saved.", await p.eval(text("mmSaid")));
  ok("owner: the sign measures to the new pin", (await p.eval(text("mmMRoute"))).endsWith(" to the lookout"), await p.eval(text("mmMRoute")));
  await p.shoot("owner-pin-saved-desktop");
  await p.eval("document.getElementById('mmPopRemove').click(), 0"); await sleep(150);
  ok("owner: Remove asks once more", (await p.eval(text("mmPopRemove"))) === "Remove for everyone?" && await p.eval(COUNT) === "5");
  await p.eval("document.getElementById('mmPopRemove').click(), 0");
  await p.waitFor(`${COUNT} === "4"`);
  ok("owner: removed, the card is gone", !(await p.eval(shown("mmPop"))) && (await p.eval(text("mmSaid"))) === "Removed.");
  await p.press(-180, 140);
  ok("owner: a waypoint from the game can be removed too", (await p.eval(text("mmPopRemove"))) === "Remove" && !(await p.eval(text("mmPop"))).includes("Read-only"));
  await p.shoot("owner-card-desktop");
  await p.eval("document.getElementById('mmPinBtn').click(), 0"); await sleep(150);
  await p.tapKey("Escape"); await sleep(150);
  ok("owner: Escape cancels a pin being dropped", (await p.eval("document.getElementById('mmPinBtn').getAttribute('aria-pressed')")) === "false" && await p.eval("document.getElementById('mapScreen').classList.contains('on')"));
  // without a pointer: Drop pin, arrows move the map, Enter drops it in the middle
  await p.eval("document.getElementById('mmPinBtn').focus(), document.getElementById('mmPinBtn').click(), 0"); await sleep(150);
  ok("owner: Drop pin hands the keys to the map", (await p.eval("document.activeElement.id")) === "mmCanvas");
  await p.tapKey("ArrowRight"); await sleep(100); await p.tapKey("Enter"); await sleep(250);
  ok("owner: Enter drops the pin in the middle of the map", (await p.eval(shown("mmPinName"))) && (await p.eval(text("mmPop"))).includes("X 56 \u00b7 Z -24"), await p.eval(text("mmPop")));
  await p.tapKey("Escape"); await sleep(150);
  ok("owner: Escape there leaves the focus on the map", (await p.eval("document.activeElement.id")) === "mmCanvas");
  await p.tapKey("ArrowLeft"); await sleep(150);      // back to where the map opened
  // the layer off: Drop pin is still there, and using it brings the layer back
  await p.eval(`document.querySelector('[data-layer="waypoints"]').click(), 0`); await sleep(200);
  ok("owner: with the layer off Drop pin is still there", (await p.eval(shown("mmPinBtn"))) && (await p.eval(`document.querySelector('[data-layer="waypoints"]').getAttribute('aria-checked')`)) === "false");
  await p.eval("document.getElementById('mmPinBtn').click(), 0"); await sleep(200);
  ok("owner: pressing it switches the layer back on", (await p.eval(`document.querySelector('[data-layer="waypoints"]').getAttribute('aria-checked')`)) === "true");
  await p.tapKey("Escape"); await sleep(150);
  // someone else removed it first: the page says so
  await p.press(260, -200);
  await p.eval(`fetch("/api/map/waypoints/remove", { method: "POST", headers: { "X-Key": KEY, "Content-Type": "application/json" }, body: JSON.stringify({ id: "g0000000b" }) }).then((r) => r.status)`);
  await p.eval("document.getElementById('mmPopRemove').click(), 0"); await sleep(150);
  await p.eval("document.getElementById('mmPopRemove').click(), 0");
  await p.waitFor(`${COUNT} === "3"`);
  ok("owner: a waypoint already removed says so", (await p.eval(text("mmSaid"))) === "That waypoint is already gone." && !(await p.eval(shown("mmPop"))), await p.eval(text("mmSaid")));
  ok("owner: nothing was refused or broken", real(p.errors).length === 0, p.errors.join(" | "));
  await p.close();

  // ---- a moderator: the same tools, under their own role
  p = await open({}, "moderator");
  await p.eval("document.getElementById('mmPinBtn').click(), 0"); await sleep(150);
  await p.press(-100, -60);
  ok("moderator: a pin is shown as a moderator's", (await p.eval(text("mmPop"))).includes("Shown to everyone as a moderator"));
  await p.type("meeting spot"); await p.tapKey("Enter");
  await p.waitFor(`${COUNT} === "4"`);
  ok("moderator: may reuse a name the owner used", (await p.eval(text("mmPop"))).includes("by a moderator"));
  await p.eval("document.getElementById('mmPopRemove').click(), 0"); await sleep(150);
  await p.eval("document.getElementById('mmPopRemove').click(), 0");
  await p.waitFor(`${COUNT} === "3"`);
  ok("moderator: and remove it", true);
  await p.close();

  // ---- a phone
  p = await open({ width: 390, height: 780, dpr: 2, mobile: true, touch: true }, "friend");
  await p.shoot("friend-map-phone");
  const tap = async (x, z) => { const [px, py] = await p.at(x, z); await p.touch("touchStart", [[px, py]]); await p.touch("touchEnd", []); await sleep(300); };
  await tap(60, 120);
  ok("phone, friend: a tap on a flag opens its card inside the map", (await p.eval(shown("mmPop"))) && (await p.eval(inside)), await p.eval(text("mmPop")));
  ok("phone, friend: no Drop pin and no Remove", !(await p.eval(staffUi)));
  await p.shoot("friend-card-phone");
  ok("phone, friend: nothing was refused or broken", real(p.errors).length === 0, p.errors.join(" | "));
  await p.close();

  p = await open({ width: 390, height: 780, dpr: 2, mobile: true, touch: true }, "owner");
  const apart = await p.eval("(() => { const a = document.getElementById('mmPinBtn').getBoundingClientRect(), hit = (id) => { const b = document.getElementById(id).getBoundingClientRect(); return b.width > 0 && !(b.right <= a.left || b.left >= a.right || b.bottom <= a.top || b.top >= a.bottom); }; return a.width >= 40 && a.height >= 40 && !hit('mmCoords') && !hit('mmStamp'); })()");
  ok("phone, owner: Drop pin is a full-size button clear of the coordinates", apart);
  await p.eval("document.getElementById('mmPinBtn').click(), 0"); await sleep(200);
  await p.shoot("owner-drop-pin-place-phone");
  const [px, py] = await p.at(-60, 40); await p.touch("touchStart", [[px, py]]); await p.touch("touchEnd", []); await sleep(300);
  ok("phone, owner: the form fits the map", (await p.eval(shown("mmPinName"))) && (await p.eval(inside)));
  await p.type("phone pin");
  await p.shoot("owner-drop-pin-name-phone");
  await p.eval("document.getElementById('mmPinSave').click(), 0");
  await p.waitFor(`${COUNT} === "4"`); await sleep(250);
  ok("phone, owner: saved", (await p.eval(text("mmPop"))).includes("phone pin"));
  await p.shoot("owner-pin-saved-phone");
  await p.close();
} catch (e) { failed++; console.log("FAIL " + (e && e.stack || e)); }
server.kill();
process.exit(failed ? 1 : 0);
