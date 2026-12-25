// Focus rings are for the keyboard (controls.js marks <html> with .ptr on a press; controls.css):
// a click or a tap never draws one, on the scene, the seed viewer's map, a button or a text box,
// and Tab brings the themed ring back.
//   python3 live_server.py 8813 &   then   node tests/focusring.mjs     exit code 1 on failure
//   FOCUS_SHOTS=<folder>: also save screenshots there
import { launch, sleep } from "./cdp.mjs";
import { mkdirSync } from "node:fs";
let failed = 0; const ok = (name, pass, detail = "") => { if (!pass) failed++; console.log((pass ? "PASS " : "FAIL ") + name + (detail ? "  [" + detail + "]" : "")); };
const BASE = "http://127.0.0.1:" + (process.env.LIVE_PORT || 8813);
const SHOTS = process.env.FOCUS_SHOTS || ""; if (SHOTS) mkdirSync(SHOTS, { recursive: true });
const RING = "rgb(255, 243, 176)";

for (const [tag, opts] of [["d", { width: 1280, height: 800 }], ["m", { width: 390, height: 844, dpr: 2, mobile: true, touch: true }]]) {
  const p = await launch(opts);
  try {
    await p.send("Emulation.setFocusEmulationEnabled", { enabled: true });
    // The focused thing and the ring it draws, if any (an outline, or the cream inset shadow the scene's top layer and the log box use).
    const at = () => p.eval(`(() => { const e = document.activeElement, c = getComputedStyle(e);
      return { id: e.id || e.tagName, outline: c.outlineStyle !== "none" && parseFloat(c.outlineWidth) > 0, shadow: c.boxShadow, ptr: document.documentElement.classList.contains("ptr"), visible: e.matches(":focus-visible") }; })()`);
    const ring = (a) => a.outline || a.shadow.includes("255, 243, 176");
    const press = async (x, y) => { if (opts.touch) { await p.touch("touchStart", [[x, y]]); await p.touch("touchEnd", []); } else await p.click(x, y); await sleep(250); };
    const mid = (sel) => p.eval(`(() => { const b = document.querySelector(${JSON.stringify(sel)}).getBoundingClientRect(); return [b.left + b.width / 2, b.top + b.height / 2]; })()`);
    const shot = async (name) => { if (SHOTS) { await sleep(150); await p.shot(SHOTS + "/" + tag + "-" + name + ".png"); } };

    // ---- the start page
    await p.goto(BASE + "/#k=friend-token", "typeof st !== 'undefined' && !!st"); await sleep(500);
    const w = opts.width, h = opts.height;
    await press(w * 0.75, h * 0.62); let a = await at();   // on the grass, clear of the sign and the buttons
    ok(tag + " a press on the scene gives it the keys but draws no ring", a.id === "scene" && !ring(a), JSON.stringify(a));
    await shot("start-scene-after-press");
    if (!opts.touch) {
      await p.tapKey("a", 200); a = await at();
      ok(tag + " walking with the keys after a click still draws none", a.id === "scene" && !ring(a), JSON.stringify(a));
      await p.tapKey("Tab"); await sleep(150); a = await at();
      if (a.id === "BODY") { await p.tapKey("Tab"); await sleep(150); a = await at(); }   // (the scene is last in the page: Tab wraps round)
      ok(tag + " Tab brings the ring back, in the page's cream", a.id !== "scene" && a.outline && !a.ptr && (await p.eval("getComputedStyle(document.activeElement).outlineColor")) === RING, JSON.stringify(a));
      await shot("start-tab-ring");
      await p.eval("document.getElementById('scene').focus()"); await sleep(100); a = await at();
      ok(tag + " reached by the keyboard, the scene shows its ring", a.id === "scene" && ring(a), JSON.stringify(a));
      await shot("start-scene-keyboard-ring");
    }
    const [bx, by] = await mid("#sceneBtn"); await press(bx, by); a = await at();
    ok(tag + " a pressed button opens its screen with no ring anywhere", !ring(a) && (await p.eval("document.getElementById('sceneScreen').classList.contains('on')")), JSON.stringify(a));
    await shot("start-screen-after-press");
    if (!opts.touch) {
      // a click, then the keyboard without Tab: Escape closes the screen and the ring is on the button it returns to
      await p.tapKey("Escape"); await sleep(200); a = await at();
      ok(tag + " click, then Escape: the ring is back, on the button the focus returns to", a.id === "sceneBtn" && a.outline && !a.ptr, JSON.stringify(a));
      await shot("start-click-then-escape-ring");
      await press(bx, by); a = await at();
      ok(tag + " (a press hides it again)", a.ptr && !ring(a), JSON.stringify(a));
      await p.tapKey("ArrowRight"); await sleep(150); a = await at();
      ok(tag + " click, then an arrow key: the ring is back", !a.ptr && a.visible === a.outline, JSON.stringify(a));
      await p.tapKey("Escape"); await sleep(200);
      await press(bx, by); await p.tapKey("Enter"); await sleep(200); a = await at();
      ok(tag + " click, then Enter: the ring is back", !a.ptr && a.visible === a.outline, JSON.stringify(a));
      await p.eval("document.querySelector('.screen.on [data-done]') && document.querySelector('.screen.on [data-done]').click()"); await sleep(200);      // the reported case: a text box inside a screen, clicked, then Escape closes the screen
      await press(bx, by); await p.eval("document.getElementById('meName').scrollIntoView({ block: 'center' })"); await sleep(150);
      const visible = await p.eval("(() => { const b = document.getElementById('meName').getBoundingClientRect(); return b.width > 0 && b.height > 0; })()");
      if (visible) {
        const [tx, ty] = await mid("#meName"); await press(tx, ty); a = await at();
        await p.tapKey("Escape"); await sleep(250); const back = await at();
        ok(tag + " a clicked text box in a screen, then Escape: the screen closes and the button it returns to has the ring",
          a.id === "meName" && !a.outline && back.id === "sceneBtn" && back.outline && !back.ptr && !(await p.eval("document.getElementById('sceneScreen').classList.contains('on')")), JSON.stringify([a, back]));
        await shot("start-textbox-then-escape-ring");
      } else { ok(tag + " (the name box is on this screen)", false); }
    }
    ok(tag + " the log box's and the scene layer's shadow rings are for the keyboard too", await p.eval(`(() => { const l = document.getElementById("logBox"); l.focus(); const s = getComputedStyle(l).boxShadow; return !s.includes("255, 243, 176"); })()`));

    // ---- the seed viewer
    await p.goto(BASE + "/seed", "!!document.getElementById('verSel') && document.getElementById('verSel').options.length > 0"); await sleep(600);
    const [mx, my] = await mid("#map"); await press(mx + 40, my + 60); a = await at();
    ok(tag + " a press on the seed map draws no ring", !ring(a), JSON.stringify(a));
    await shot("seed-map-after-press");
    const [ix, iy] = await mid("#seedIn"); await press(ix, iy); a = await at();
    ok(tag + " a pressed text box shows its frame, not the keyboard ring", a.id === "seedIn" && !a.outline && a.shadow.includes("255, 255, 255"), JSON.stringify(a));
    await shot("seed-text-after-press");
    if (!opts.touch) {
      await p.tapKey("ArrowLeft"); await p.tapKey("Home"); await p.tapKey("x"); a = await at();
      ok(tag + " typing and moving the caret in it are not finding your way: still no ring", a.id === "seedIn" && !a.outline && a.ptr, JSON.stringify(a));
      await p.tapKey("Enter"); await sleep(150); a = await at();
      ok(tag + " Enter in a one-line box sends it: that is the keyboard, the ring is back", a.id === "seedIn" && !a.ptr && a.outline, JSON.stringify(a));
      await press(ix, iy); a = await at();
      await p.tapKey("Escape"); await sleep(150); const e = await at();
      ok(tag + " click, then Escape in a text box: the ring is back", a.ptr && !a.outline && !e.ptr && e.visible === e.outline, JSON.stringify(e));
      const [vx, vy] = await mid("#verSel + .tsel .tsel-box"); await press(vx, vy); a = await at();
      ok(tag + " a clicked dropdown opens with no ring", a.ptr && !a.outline, JSON.stringify(a));
      await p.tapKey("ArrowDown"); await sleep(120); a = await at();
      ok(tag + " click, then an arrow key in the dropdown: the ring is back on it", !a.ptr && a.outline, JSON.stringify(a));
      await shot("seed-click-then-arrow-ring");
      await p.tapKey("Escape"); await sleep(120);
      await press(ix, iy);
      await p.tapKey("Tab"); await sleep(150); a = await at();
      ok(tag + " Tab from there shows the ring on the next control", a.id !== "seedIn" && a.outline, JSON.stringify(a));
      await p.eval("document.getElementById('map').focus()"); await sleep(100); a = await at();
      ok(tag + " reached by the keyboard, the map shows its ring", a.id === "map" && a.outline, JSON.stringify(a));
      await shot("seed-map-keyboard-ring");
    }
    ok(tag + " no errors on either page", p.errors.length === 0, p.errors.join(" | ").slice(0, 300));
  } catch (e) { ok(tag + " ran to the end", false, String(e && e.stack || e).slice(0, 600)); }
  finally { await p.close(); }
}
console.log(failed ? `\n${failed} FAILED` : "\nall passed");
process.exit(failed ? 1 : 0);
