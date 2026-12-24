// The LIVE page (functions/static, served by live_server.py with the cloud stubbed) with the character wired in.
//   node tests/live.mjs [screenshot-dir]      (needs live_server.py running; LIVE_PORT if not 8813)   exit code 1 on failure
import { launch, sleep } from "./cdp.mjs";
import { join } from "node:path";
let failed = 0; const ok = (name, pass, detail = "") => { if (!pass) failed++; console.log((pass ? "PASS " : "FAIL ") + name + (detail ? "  [" + detail + "]" : "")); };
const BASE = "http://127.0.0.1:" + (process.env.LIVE_PORT || 8813) + "/", KEYED = BASE + "#k=friend-token", READY = "!!window.Character && typeof st !== 'undefined'";
const out = process.argv[2];
const shown = (p, id) => p.eval(`getComputedStyle(document.getElementById("${id}")).display !== "none"`);
const errs = (p) => p.errors.filter((e) => !/404 \(Not Found\)|api\/skin/.test(e));
const px = (p) => p.eval("Character.test.player.x");
const setting = (p, key, v) => p.eval(`(document.getElementById("sceneBtn").click(), document.querySelector('#sceneScreen .opts[data-key="${key}"] [data-v="${v}"]').click(), document.querySelector("#sceneScreen [data-done]").click(), 0)`);
const typeName = (p, n) => p.eval(`(() => { document.getElementById("sceneBtn").click(); document.getElementById("meName").value = ${JSON.stringify(n)}; document.getElementById("meForm").requestSubmit(); const t = document.getElementById("meNote").textContent; document.querySelector("#sceneScreen [data-done]").click(); return t; })()`);

{ const p = await launch({ width: 1280, height: 800 }); await p.goto(KEYED, READY); await sleep(600);
  ok("on by default: the character scene shows and the first scene rests", (await p.eval("Character.isOn() && document.body.classList.contains('character')")) && (await shown(p, "scene")) && !(await shown(p, "bg")) && !(await shown(p, "fg")) && (await p.eval("raf")) === 0);
  ok("the page itself still works (status arrived)", await p.waitFor("document.getElementById('statusText').textContent !== 'LOADING...'").then(() => true, () => false), await p.eval("document.getElementById('statusText').textContent"));
  ok("settings show WALK AROUND pressed and the name field", await p.eval(`(document.getElementById("sceneBtn").click(), !document.getElementById("charGrp").classList.contains("hide") && document.getElementById("scene").getAttribute("role") === "img" && document.querySelector('[data-key="character"] [data-v="on"]').getAttribute("aria-pressed") === "true" && !document.getElementById("meGrp").classList.contains("hide"))`));
  await p.eval(`document.querySelector("#sceneScreen [data-done]").click(); 0`);
  const x0 = await px(p); await p.keyDown("d"); await sleep(700); await p.keyUp("d"); const x1 = await px(p);
  ok("keys walk the character", x1 > x0 + 25, (x1 - x0).toFixed(1) + " px");
  await p.eval("document.getElementById('sceneBtn').focus()"); await sleep(500); const b0 = await px(p); await p.keyDown("ArrowRight"); await sleep(300); await p.keyUp("ArrowRight"); const b1 = await px(p);
  await p.keyDown("d"); await sleep(500); await p.keyUp("d"); const b2 = await px(p); await p.eval("document.activeElement.blur()");
  ok("with a button focused, arrow keys are left to the page; letters still walk", b1 === b0 && b2 > b1 + 8, (b1 - b0).toFixed(1) + " / " + (b2 - b1).toFixed(1));
  await p.keyDown("Shift"); await sleep(250); const sneaking = await p.eval("Character.test.player.crouch"); await p.keyUp("Shift");
  ok("Shift sneaks", sneaking);
  const fps = await p.eval("(() => { const s = Character.probe().stats; return s.frames / s.sum; })()");
  ok("runs at the display rate", fps > 50, fps.toFixed(1) + " fps");
  const note = await typeName(p, "Lefty_Lou"); await p.waitFor("Character.hasSkin()");
  ok("type your name once: the skin comes through the real route with the page key", (await p.eval("localStorage.getItem('mc-me')")) === "Lefty_Lou", note);
  if (out) await p.shot(join(out, "live-own-skin.png"));
  const d = await p.eval("(() => { const s = Character.probe(); return { x: s.dsx / s.W * innerWidth, y: (s.dy - 6 - s.VT) / (160 - s.VT) * innerHeight, kind: s.kind }; })()");
  await p.click(d.x, d.y); await sleep(200);
  ok("dog tap: hearts, scene unchanged", (await p.eval("Character.test.hearts()")) === 5 && (await p.eval("Character.probe().kind")) === d.kind);
  await setting(p, "loc", "island"); await sleep(200);
  ok("scene settings drive this scene too", (await p.eval("Character.probe().kind")) === "island" && (await p.eval("S.loc")) === "island");
  await p.goto(KEYED, READY); await p.waitFor("Character.hasSkin()");
  ok("a later visit remembers the name, the skin and the scene", (await p.eval("Character.name()")) === "Lefty_Lou" && (await p.eval("Character.probe().kind")) === "island");

  await p.eval("Character.test.input.last = -100"); await sleep(300);
  await p.eval("Character.test.draws()"); await p.eval("(window.__n = 0, requestAnimationFrame(function f() { window.__n++; requestAnimationFrame(f); }), 0)"); await sleep(1000);
  const strolled = await p.eval("Character.probe().auto"), shownFrames = await p.eval("window.__n"), drawn = await p.eval("Character.test.draws()");
  ok("left alone it strolls at about 30 frames a second, not the display rate", strolled && drawn > 20 && drawn < 40 && shownFrames > 50, drawn + " draws in " + shownFrames + " display frames");
  await p.eval("Character.test.wake()");
  await setting(p, "character", "off"); await sleep(300);
  const o0 = await px(p); await p.keyDown("d"); await sleep(400); await p.keyUp("d");
  ok("OFF: the first scene is back and running, the character is gone and still", !(await p.eval("Character.isOn()")) && !(await shown(p, "scene")) && (await shown(p, "bg")) && (await shown(p, "fg")) && (await p.eval("raf")) !== 0 && (await px(p)) === o0 && (await p.eval("document.getElementById('meGrp').classList.contains('hide')")));
  if (out) await p.shot(join(out, "live-character-off.png"));
  await p.goto(KEYED, READY); await sleep(300);
  ok("OFF is remembered in this browser", !(await p.eval("Character.isOn()")) && (await p.eval("localStorage.getItem('mc-character')")) === "off" && (await shown(p, "bg")));
  await setting(p, "character", "on"); await sleep(300);
  ok("and ON brings it back", (await p.eval("Character.isOn()")) && (await shown(p, "scene")) && (await p.eval("raf")) === 0 && (await p.eval("Character.probe().kind")) === "island");
  ok("no console errors or blocked content", !errs(p).length, errs(p).join(" | "));
  await p.close(); }

{ const p = await launch({ width: 1280, height: 800, reducedMotion: true }); await p.goto(KEYED, READY); await sleep(400);
  ok("reduce-motion devices: off by default, the first scene as a still", !(await p.eval("Character.isOn()")) && (await shown(p, "bg")) && (await p.eval("S.motion")) === false);
  await setting(p, "character", "on"); await sleep(300);
  ok("...and can be switched on by choice", (await p.eval("Character.isOn()")) && (await shown(p, "scene")));
  ok("no console errors (reduced motion)", !errs(p).length, errs(p).join(" | "));
  await p.close(); }

{ const p = await launch({ width: 1280, height: 800 }); await p.goto(BASE, READY); await sleep(400);   // no key in the link
  await typeName(p, "Lefty_Lou"); await sleep(900);
  ok("without the page key no skin is served; the explorer walks", (await p.eval("Character.isOn()")) && !(await p.eval("Character.hasSkin()")) && (await p.eval("fetch('/api/skin', { method: 'POST', body: JSON.stringify({ name: 'Lefty_Lou' }) }).then((r) => r.status)")) === 404);
  await p.close(); }

{ const p = await launch({ width: 390, height: 844, dpr: 2, mobile: true, touch: true }); await p.goto(KEYED, READY); await sleep(500);
  const x0 = await px(p); await p.touch("touchStart", [[360, 720]]); await sleep(900); await p.touch("touchEnd", []); const x1 = await px(p);
  ok("phone: hold to walk", x1 > x0 + 25, (x1 - x0).toFixed(1));
  ok("phone: the touch hint shows", await p.eval("getComputedStyle(document.querySelector('#playHint .t-hint')).display !== 'none' && !document.getElementById('playHint').classList.contains('hide')"));
  if (out) await p.shot(join(out, "live-phone.png"));
  ok("no console errors (phone)", !errs(p).length, errs(p).join(" | "));
  await p.close(); }
process.exit(failed ? 1 : 0);
