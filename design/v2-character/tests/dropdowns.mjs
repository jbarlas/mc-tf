// The themed dropdown (controls.js themeSelect + controls.css) on every page that has a <select>:
// the start page and the seed viewer. A real mouse, real keys and a real finger: no select is
// left to the browser's own menu, the keys work (Enter/Space, arrows, Home/End, typing, Escape,
// Tab), it is named for screen readers, the open list stays on the screen (upwards when there is
// no room below, never cut off by a scrolling panel), and on a phone nothing is under 44 px.
//   python3 live_server.py 8813 &   then   node tests/dropdowns.mjs     exit code 1 on failure
//   DROPDOWN_SHOTS=<folder>: also save screenshots there
import { launch, sleep } from "./cdp.mjs";
import { mkdirSync } from "node:fs";
let failed = 0; const ok = (name, pass, detail = "") => { if (!pass) failed++; console.log((pass ? "PASS " : "FAIL ") + name + (detail ? "  [" + detail + "]" : "")); };
const BASE = "http://127.0.0.1:" + (process.env.LIVE_PORT || 8813);
const SHOTS = process.env.DROPDOWN_SHOTS || ""; if (SHOTS) mkdirSync(SHOTS, { recursive: true });

async function open(opts, tag) {
  const p = await launch(opts);
  await p.send("Emulation.setFocusEmulationEnabled", { enabled: true });
  // What a dropdown looks like right now, read from the page.
  const look = (id) => p.eval(`(() => {
    const s = document.getElementById(${JSON.stringify(id)}), w = s.nextElementSibling;
    if (!w || !w.classList.contains("tsel")) return null;
    const c = w.querySelector(".tsel-box"), l = w.querySelector(".tsel-list"), r = (e) => { const b = e.getBoundingClientRect(); return { left: b.left, top: b.top, right: b.right, bottom: b.bottom, w: b.width, h: b.height }; };
    const on = l.querySelector(".tsel-opt.on"), name = (c.getAttribute("aria-labelledby") || "").split(" ").map((i) => (document.getElementById(i) || {}).textContent || "").join(" ").trim() || c.getAttribute("aria-label") || "";
    const lb = l.getBoundingClientRect(), top = l.hidden ? null : document.elementFromPoint(lb.left + lb.width / 2, lb.bottom - 12);
    return { value: s.value, shown: c.textContent, open: !l.hidden, expanded: c.getAttribute("aria-expanded"), role: c.getAttribute("role"), name, nativeHidden: getComputedStyle(s).display === "none",
      active: on ? on.textContent : null, activeId: c.getAttribute("aria-activedescendant"), onId: on ? on.id : null, selected: (l.querySelector('[aria-selected="true"]') || {}).textContent || null,
      focused: document.activeElement === c, up: w.classList.contains("up"), box: r(c), list: l.hidden ? null : r(l), opts: Array.from(l.children).map((o) => o.getBoundingClientRect().height),
      onTop: !!top && l.contains(top), font: getComputedStyle(c).fontFamily, listPos: getComputedStyle(l).position, vw: document.documentElement.clientWidth, vh: window.innerHeight };
  })()`);
  const focus = (id) => p.eval(`document.getElementById(${JSON.stringify(id)}).nextElementSibling.querySelector(".tsel-box").focus()`);
  const inside = (d) => !!d.list && d.list.left >= 0 && d.list.top >= 0 && d.list.right <= d.vw && d.list.bottom <= d.vh;
  const clear = (d) => !!d.list && (d.list.top >= d.box.bottom || d.list.bottom <= d.box.top);   // the list doesn't cover its own box
  const key = async (k) => { await p.tapKey(k); await sleep(80); };
  const tap = async (x, y) => { if (opts.touch) { await p.touch("touchStart", [[x, y]]); await p.touch("touchEnd", []); } else await p.click(x, y); await sleep(250); };
  const shot = async (name) => { if (SHOTS) { await sleep(150); await p.shot(SHOTS + "/" + tag + "-" + name + ".png"); } };
  const changes = (id) => p.eval(`(window.__n = window.__n || {}, window.__n[${JSON.stringify(id)}] === undefined && (window.__n[${JSON.stringify(id)}] = 0, document.getElementById(${JSON.stringify(id)}).addEventListener("change", () => window.__n[${JSON.stringify(id)}]++)), window.__n[${JSON.stringify(id)}])`);
  return { p, look, focus, inside, clear, key, tap, shot, changes };
}

async function startPage(t, tag, phone) {
  const { p, look, focus, inside, clear, key, tap, shot, changes } = t;
  await p.goto(BASE + "/#k=friend-token", "typeof st !== 'undefined' && !!st");
  const ids = await p.eval("Array.from(document.querySelectorAll('select')).map((s) => s.id)");
  ok(tag + " start page: its selects", ids.length >= 4 && ids.includes("breedSel") && ids.includes("wMode"), ids.join(","));
  for (const id of ids) {
    const d = await look(id);
    ok(tag + " " + id + " is the themed control, named, in the pixel face", !!d && d.nativeHidden && d.role === "combobox" && d.name.length > 1 && /Press Start 2P/.test(d.font) && d.listPos === "fixed", JSON.stringify(d && { name: d.name, hidden: d.nativeHidden, font: d.font }));
  }
  await p.eval("document.getElementById('sceneBtn').click()"); await sleep(400);
  await p.eval("document.getElementById('breedSel').nextElementSibling.scrollIntoView({ block: 'center' })"); await sleep(100);
  await changes("breedSel");
  let d = await look("breedSel"); const first = d.value;
  await shot("start-dog-closed");
  if (!phone) {
    // ---- keys
    await focus("breedSel"); await key("Enter"); d = await look("breedSel");
    ok(tag + " Enter opens it on the chosen option", d.open && d.expanded === "true" && d.active === d.shown && d.activeId === d.onId && d.focused, JSON.stringify({ open: d.open, active: d.active }));
    ok(tag + " the list is on the screen, clear of its box, and on top", inside(d) && clear(d) && d.onTop, JSON.stringify(d.list));
    await shot("start-dog-open");
    await key("End"); const last = (await look("breedSel")).active;
    await key("Home"); const top = (await look("breedSel")).active;
    await key("ArrowDown"); const second = (await look("breedSel")).active;
    await key("ArrowUp"); const back = (await look("breedSel")).active;
    ok(tag + " arrows, Home and End move the highlight", top === "Beagle" && back === "Beagle" && second === "Border Collie" && last !== top && last !== second, [top, second, back, last].join("|"));
    await key("g"); d = await look("breedSel");
    ok(tag + " typing a letter jumps to a match", /^G/.test(d.active || ""), d.active);
    await key("Escape"); d = await look("breedSel");
    ok(tag + " Escape closes it, changes nothing, keeps the focus and the screen behind it", !d.open && d.expanded === "false" && d.value === first && d.focused && (await p.eval("document.getElementById('sceneScreen').classList.contains('on')")), JSON.stringify({ open: d.open, value: d.value, focused: d.focused }));
    await sleep(700);   // (a space straight after a typed letter is part of the typing)
    await key(" "); await key("ArrowDown"); await key("Enter"); d = await look("breedSel");
    ok(tag + " Space opens, Enter chooses: the real select changes and says so once", !d.open && d.value !== first && d.shown === d.selected && (await changes("breedSel")) === 1 && d.focused, JSON.stringify({ value: d.value, shown: d.shown }));
    await key("Enter"); await key("Home"); await key("Tab"); d = await look("breedSel");
    ok(tag + " Tab chooses the highlighted one and moves on", !d.open && d.shown === "Beagle" && !d.focused && (await changes("breedSel")) === 2, JSON.stringify({ shown: d.shown, focused: d.focused }));
    // ---- mouse
    await tap(d.box.left + d.box.w / 2, d.box.top + d.box.h / 2); d = await look("breedSel");
    ok(tag + " a click opens it", d.open && inside(d));
    await tap(d.list.left + d.list.w / 2, d.list.top + 4 + 2 + d.opts[0] + d.opts[1] / 2); d = await look("breedSel");
    ok(tag + " a click on an option chooses it", !d.open && d.shown === "Border Collie" && d.value === "collie", d.shown);
    await tap(d.box.left + d.box.w / 2, d.box.top + d.box.h / 2); await tap(5, d.box.top); d = await look("breedSel");
    ok(tag + " a click outside closes it without choosing", !d.open && d.value === "collie");
    // ---- in a scrolling panel, near the bottom edge: upwards, and it follows its box
    await p.send("Emulation.setDeviceMetricsOverride", { width: 1280, height: 420, deviceScaleFactor: 1, mobile: false }); await sleep(200);
    await p.eval("document.getElementById('breedSel').nextElementSibling.scrollIntoView({ block: 'end' })"); await sleep(150);
    await focus("breedSel"); await key("Enter"); d = await look("breedSel");
    const room = d.vh - d.box.bottom;
    ok(tag + " with no room below it opens upwards, whole, on top of the panel", d.open && inside(d) && clear(d) && d.onTop && (room >= d.list.h + 8 || (d.up && d.list.bottom <= d.box.top)), JSON.stringify({ room, up: d.up, list: d.list, box: d.box }));
    await shot("start-dog-open-upwards");
    const moved = await p.eval(`(() => { let e = document.getElementById("breedSel").parentElement; while (e && !(e.scrollHeight > e.clientHeight + 4 && /auto|scroll/.test(getComputedStyle(e).overflowY))) e = e.parentElement; if (!e) return 0; const was = e.scrollTop; e.scrollTop = was - 24; return was - e.scrollTop; })()`);
    await sleep(200); const e = await look("breedSel");
    ok(tag + " when the panel scrolls the list goes with its box (or closes)", !e.open || (inside(e) && clear(e) && Math.abs((e.up ? e.box.top - e.list.bottom : e.list.top - e.box.bottom) - 2) < 1.5), JSON.stringify({ moved, up: e.up, list: e.list, box: e.box }));
    await key("Escape");
    await p.send("Emulation.setDeviceMetricsOverride", { width: 1280, height: 800, deviceScaleFactor: 1, mobile: false });
  } else {
    ok(tag + " the closed box is at least 44 px tall", d.box.h >= 44, String(d.box.h));
    await tap(d.box.left + d.box.w / 2, d.box.top + d.box.h / 2); d = await look("breedSel");
    ok(tag + " a tap opens the page's own list, on the screen", d.open && inside(d) && clear(d) && d.onTop, JSON.stringify(d.list));
    ok(tag + " every option is at least 44 px tall", d.opts.length > 3 && d.opts.every((h) => h >= 44), d.opts.join(","));
    await shot("start-dog-open");
    await tap(d.list.left + d.list.w / 2, d.list.top + 4 + 2 + d.opts[0] + d.opts[1] / 2); d = await look("breedSel");
    ok(tag + " a tap on an option chooses it", !d.open && d.value === "collie" && (await changes("breedSel")) === 1, d.shown);
  }
}

async function seedPage(t, tag, phone) {
  const { p, look, focus, inside, clear, key, tap, shot, changes } = t;
  await p.goto(BASE + "/seed", "!!document.getElementById('verSel') && document.getElementById('verSel').options.length > 0");
  await sleep(600);
  let v = await look("verSel"), f = await look("fromSel");
  ok(tag + " seed viewer: Version is the themed control", !!v && v.nativeHidden && v.name === "Version" && v.shown === v.value && (phone || /Press Start 2P/.test(v.font)),   // (on a phone it is 16 px in the text box's face, checked below)
     JSON.stringify(v && { name: v.name, shown: v.shown }));
  ok(tag + " seed viewer: Measure from is the themed control", !!f && f.nativeHidden && f.name === "Measure from" && f.shown === "X 0, Z 0", JSON.stringify(f && { name: f.name, shown: f.shown }));
  ok(tag + " seed viewer: no select is left to the browser", (await p.eval("Array.from(document.querySelectorAll('select')).every((s) => getComputedStyle(s).display === 'none')")));
  if (phone) ok(tag + " Version's text is 16 px on a phone", (await p.eval("getComputedStyle(document.getElementById('verSel').nextElementSibling.querySelector('.tsel-box')).fontSize")) === "16px");
  if (phone) ok(tag + " both boxes are at least 44 px tall", v.box.h >= 44 && (f.box.h === 0 || f.box.h >= 44), v.box.h + "," + f.box.h);
  await changes("verSel"); await changes("fromSel");
  await shot("seed-closed");
  // Version, in the top bar: the list drops over the map.
  await tap(v.box.left + v.box.w / 2, v.box.top + v.box.h / 2); v = await look("verSel");
  ok(tag + " Version opens over the map, on the screen, at least as wide as its box", v.open && inside(v) && clear(v) && v.onTop && v.list.w >= v.box.w - 0.5, JSON.stringify({ list: v.list, box: v.box }));
  if (phone) ok(tag + " its options are at least 44 px tall", v.opts.every((h) => h >= 44), v.opts.join(","));
  await shot("seed-version-open");
  const before = v.value, at = v.opts.length > 1 ? (v.selected === (await p.eval("document.getElementById('verSel').options[0].textContent")) ? 1 : 0) : 0;
  await tap(v.list.left + v.list.w / 2, v.list.top + 4 + 2 + v.opts.slice(0, at).reduce((a, h) => a + h + 4, 0) + v.opts[at] / 2); v = await look("verSel");
  ok(tag + " choosing a version changes the real select, once", !v.open && v.value !== before && v.shown === v.value && (await changes("verSel")) === 1, before + " -> " + v.value);
  if (!phone) {
    await focus("verSel"); await key("ArrowDown"); await key("Escape"); v = await look("verSel");
    ok(tag + " an arrow key opens it and Escape gives the focus back", !v.open && v.focused);
  }
  // Measure from, in the layers panel (a scrolling panel).
  await p.eval("document.getElementById('seedView').classList.contains('menu-open') || document.getElementById('menuBtn').click()"); await sleep(400);
  f = await look("fromSel");
  await tap(f.box.left + f.box.w / 2, f.box.top + f.box.h / 2); f = await look("fromSel");
  ok(tag + " Measure from opens whole over the layers panel", f.open && inside(f) && clear(f) && f.onTop && f.opts.length === 2, JSON.stringify(f.list));
  await shot("seed-measure-open");
  await tap(f.list.left + f.list.w / 2, f.list.top + 4 + 2 + f.opts[0] + 4 + f.opts[1] / 2); f = await look("fromSel");
  ok(tag + " choosing there changes the real select", !f.open && f.value === "point" && f.shown === "A point I pick" && (await changes("fromSel")) === 1, f.value);
  await shot("seed-after");
}

for (const [tag, opts] of [["d", { width: 1280, height: 800 }], ["m", { width: 390, height: 844, dpr: 2, mobile: true, touch: true }]]) {
  const t = await open(opts, tag);
  try {
    await startPage(t, tag, tag === "m");
    await seedPage(t, tag, tag === "m");
    ok(tag + " no errors on either page", t.p.errors.length === 0, t.p.errors.join(" | ").slice(0, 300));
  } catch (e) { ok(tag + " ran to the end", false, String(e && e.stack || e).slice(0, 600)); }
  finally { await t.p.close(); }
}
console.log(failed ? `\n${failed} FAILED` : "\nall passed");
process.exit(failed ? 1 : 0);
