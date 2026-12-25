// The themed tooltip (controls.js themeTooltips, every `data-tip` on the live page), with a real
// mouse, real keys and a real finger: hover and keyboard focus show it, leaving, Escape and a
// press hide it, it stays on the screen at the edges, and nothing uses the browser's own `title`.
//   python3 live_server.py 8813 &   then   node tests/tips.mjs     exit code 1 on failure
//   TIPS_SHOTS=<folder>: also save screenshots there (BACK, the right edge, a phone-width window, a touch screen)
import { launch, sleep } from "./cdp.mjs";
import { mkdirSync } from "node:fs";
let failed = 0; const ok = (name, pass, detail = "") => { if (!pass) failed++; console.log((pass ? "PASS " : "FAIL ") + name + (detail ? "  [" + detail + "]" : "")); };
const URL = "http://127.0.0.1:" + (process.env.LIVE_PORT || 8813) + "/#k=friend-token";
const SHOTS = process.env.TIPS_SHOTS || ""; if (SHOTS) mkdirSync(SHOTS, { recursive: true });
const READY = "typeof st !== 'undefined' && !!st && !document.getElementById('gSignBtn').classList.contains('hide')";
const BACK = "Back to the title screen. The server keeps starting.";

async function open(opts) {
  const p = await launch(opts);
  await p.send("Emulation.setFocusEmulationEnabled", { enabled: true });   // focus events as in a focused window
  await p.goto(URL, READY);
  const tip = () => p.eval(`(() => { const t = document.getElementById("tip"); if (!t || t.hidden) return null; const b = t.getBoundingClientRect();
    return { text: t.textContent, left: b.left, top: b.top, right: b.right, bottom: b.bottom, vw: document.documentElement.clientWidth, vh: document.documentElement.clientHeight,
      font: getComputedStyle(t).fontSize, bg: getComputedStyle(t).backgroundColor }; })()`);
  const box = (sel) => p.eval(`(() => { const b = document.querySelector("${sel}").getBoundingClientRect(); return { x: b.left + b.width / 2, y: b.top + b.height / 2, top: b.top, bottom: b.bottom }; })()`);
  const hover = async (x, y) => { await p.mouse("mouseMoved", x, y); await sleep(350); };
  const over = async (sel) => { const b = await box(sel); await hover(b.x, b.y); return b; };
  const inside = (t) => !!t && t.left >= 2 && t.top >= 2 && t.right <= t.vw - 2 && t.bottom <= t.vh - 2;   // the outline too
  // The starting screen as START SERVER opens it, held still (no polling) so the test doesn't depend on the stand-in cloud.
  const starting = async () => { await p.eval(`(beginSeq("start", st.world, false), clearTimeout(pollTimer), 0)`); await p.waitFor("document.getElementById('loadingScreen').classList.contains('on')"); await sleep(200); };
  const shot = async (name) => { if (SHOTS) await p.shot(SHOTS + "/" + name + ".png"); };
  return { p, tip, box, hover, over, inside, starting, shot };
}

{ // ---- a desktop window, a mouse and a keyboard
  const { p, tip, hover, over, inside, starting, shot } = await open({ width: 1280, height: 800 });
  try {
    ok("nothing on the page has a title attribute", (await p.eval("document.querySelectorAll('[title]').length")) === 0);
    ok("hidden at first", (await tip()) === null);

    // the sun, in the top right corner: under the button, pushed back inside the right edge
    const sun = await over("#sceneBtn"); let t = await tip();
    ok("hover shows the tooltip in the page's style", !!t && t.text === "Scene settings" && t.font === "12px" && t.bg === "rgb(27, 18, 10)", JSON.stringify(t));
    ok("at the right edge it stays on the screen, under the button", inside(t) && t.top >= sun.bottom, JSON.stringify(t));
    await shot("d-right-edge-sun");
    await hover(640, 600);
    ok("gone when the pointer leaves", (await tip()) === null);

    await over("#gSignBtn"); t = await tip();
    ok("the sign-in button's help", !!t && t.text === "Owner or moderator? Sign in with Google" && inside(t), JSON.stringify(t));
    ok("linked with aria-describedby while it shows", (await p.eval("document.getElementById('gSignBtn').getAttribute('aria-describedby')")) === "tip" && (await p.eval("document.getElementById('tip').getAttribute('role')")) === "tooltip");
    await shot("d-sign-in");
    // WCAG 1.4.13: the pointer can go onto the tooltip, across the gap between them, and it stays
    { const g = await p.eval(`(() => { const b = document.getElementById("gSignBtn").getBoundingClientRect(), t = document.getElementById("tip").getBoundingClientRect();
        return { gap: [b.left + b.width / 2, (b.bottom + t.top) / 2], on: [t.left + t.width / 2, t.top + t.height / 2] }; })()`);
      await p.mouse("mouseMoved", g.gap[0], g.gap[1]); await sleep(40); await hover(g.on[0], g.on[1]);
      ok("the pointer can cross the gap onto the tooltip: it stays open", (await p.eval("document.elementFromPoint(" + g.on[0] + "," + g.on[1] + ").id")) === "tip" && (await tip()) !== null);
      await sleep(1500);
      ok("...for as long as the pointer is on it, still linked", (await tip()) !== null && (await p.eval("document.getElementById('gSignBtn').getAttribute('aria-describedby')")) === "tip");
      await hover(640, 600);
      ok("...and goes when the pointer leaves both", (await tip()) === null);
      await over("#gSignBtn"); }
    // its words change while it shows: the tooltip follows
    await p.eval("document.getElementById('gSignBtn').setAttribute('data-tip', 'Changed while showing'), 0"); await sleep(150); t = await tip();
    ok("the text follows a change while it shows", !!t && t.text === "Changed while showing" && inside(t), JSON.stringify(t));
    await p.eval("document.getElementById('gSignBtn').setAttribute('data-tip', 'Owner or moderator? Sign in with Google'), 0"); await sleep(150);
    // a description the button already has is kept, with the tooltip added while it shows
    await hover(640, 600); await p.eval("document.getElementById('gSignBtn').setAttribute('aria-describedby', 'signinNote'), 0"); await over("#gSignBtn");
    ok("added to an existing aria-describedby", (await p.eval("document.getElementById('gSignBtn').getAttribute('aria-describedby')")) === "signinNote tip");
    await hover(640, 600);
    ok("...which is put back as it was", (await p.eval("document.getElementById('gSignBtn').getAttribute('aria-describedby')")) === "signinNote");
    await p.eval("document.getElementById('gSignBtn').removeAttribute('aria-describedby'), 0"); await over("#gSignBtn");
    await p.tapKey("Escape");
    ok("Escape hides it", (await tip()) === null);
    await hover((await over("#gSignBtn")).x + 3, 30);
    ok("...and it stays hidden while the pointer is still on the button", (await tip()) === null);
    await hover(640, 600); await over("#gSignBtn");
    ok("after leaving, hover shows it again", (await tip()) !== null);
    await hover(640, 600);
    ok("the link is removed when it hides", (await p.eval("document.getElementById('gSignBtn').hasAttribute('aria-describedby')")) === false);

    // the keyboard: Tab to something with help text
    let on = "";
    for (let i = 0; i < 12 && !on; i++) { await p.tapKey("Tab"); await sleep(120); on = await p.eval("document.activeElement.getAttribute('data-tip') || ''"); }
    t = await tip();
    ok("keyboard focus shows it", !!on && !!t && t.text === on && inside(t), on + " / " + JSON.stringify(t));
    await shot("d-keyboard-focus");
    await p.tapKey("Escape");
    ok("Escape hides it while the button still has the focus", (await tip()) === null && (await p.eval("document.activeElement.getAttribute('data-tip')")) === on);
    await p.eval("document.activeElement.blur(), 0"); await sleep(150);
    ok("hidden after the focus leaves", (await tip()) === null);

    // BACK on the starting screen (the owner's screenshot): above the button, whole
    await starting();
    await hover(640, 100);
    ok("the starting screen opens with no tooltip (BACK has the focus, but nobody tabbed to it)", (await p.eval("document.activeElement.id")) === "loadBack" && (await tip()) === null);
    const back = await over("#loadBack"); t = await tip();
    ok("BACK: the tooltip is ours, whole, and under the button (the status line above stays readable)", !!t && t.text === BACK && inside(t) && t.top >= back.bottom, JSON.stringify(t));
    ok("BACK: its label already says the same, so no second description", (await p.eval("document.getElementById('loadBack').getAttribute('aria-label')")) === BACK && !(await p.eval("document.getElementById('loadBack').hasAttribute('aria-describedby')")));
    ok("BACK: no line under the button where there is a mouse", (await p.eval("getComputedStyle(document.getElementById('loadBackNote')).display")) === "none");
    await shot("d-back");
    // the screen changes under a pointer that doesn't move: the tooltip goes with its button
    await p.eval("(seq = null, showScreen('titleScreen'), 0)"); await sleep(600);
    ok("gone when its button goes (the screen changed)", (await tip()) === null);
    await starting(); await hover(640, 100); const b2 = await over("#loadBack");
    ok("shown again on the starting screen", (await tip()) !== null);
    await p.mouse("mousePressed", b2.x, b2.y); await sleep(100);
    ok("a press hides it", (await tip()) === null);
    await p.mouse("mouseReleased", b2.x, b2.y); await sleep(300);
    ok("no script errors", p.errors.length === 0, p.errors.join(" | "));
  } finally { await p.close(); }
}

{ // ---- a phone-width window with a mouse (a narrow desktop window): still whole
  const { p, tip, over, inside, starting, shot } = await open({ width: 390, height: 844 });
  try {
    await starting();
    const back = await over("#loadBack"); let t = await tip();
    ok("390 px wide: BACK's tooltip fits the window", !!t && t.text === BACK && inside(t) && t.top >= back.bottom && t.right - t.left <= 280, JSON.stringify(t));
    await shot("m-back");
    await p.eval("(seq = null, showScreen('titleScreen'), 0)"); await sleep(500);
    await over("#sceneBtn"); t = await tip();
    ok("390 px wide: the sun's tooltip fits the window", inside(t), JSON.stringify(t));
    await shot("m-right-edge-sun");
    // very long text, with a word too long for any line: wrapped, inside the window, nothing sticking out sideways
    await p.mouse("mouseMoved", 195, 600); await sleep(350);
    await p.eval(`document.getElementById("sceneBtn").setAttribute("data-tip", "Scene settings " + "x".repeat(90) + " " + "and a great many more words ".repeat(12)), 0`);
    await over("#sceneBtn"); t = await tip();
    const fits = await p.eval(`(() => { const e = document.getElementById("tip"); return e.scrollWidth <= e.clientWidth + 1; })()`);
    ok("390 px wide: a very long tooltip wraps and stays inside the window", inside(t) && fits && t.right - t.left <= 280 && t.text.length > 400, JSON.stringify({ ...t, text: t && t.text.length }));
    await shot("m-very-long");
    await p.send("Emulation.setDeviceMetricsOverride", { width: 390, height: 180, deviceScaleFactor: 1, mobile: false }); await sleep(400);
    await p.mouse("mouseMoved", 195, 170); await sleep(350); await over("#sceneBtn"); t = await tip();
    const scrolls = await p.eval(`(() => { const e = document.getElementById("tip"); return e.scrollHeight > e.clientHeight; })()`);
    ok("...and in a window too short for it, it is clamped to the window and scrolls", inside(t) && scrolls, JSON.stringify({ ...t, text: t && t.text.length }));
    await p.send("Emulation.setDeviceMetricsOverride", { width: 390, height: 844, deviceScaleFactor: 1, mobile: false }); await sleep(300);
    ok("no script errors", p.errors.length === 0, p.errors.join(" | "));
  } finally { await p.close(); }
}

{ // ---- a phone: a finger. Buttons show no tooltip; what BACK's says is a line under it.
  const { p, tip, box, starting, shot } = await open({ width: 390, height: 844, dpr: 2, mobile: true, touch: true });
  try {
    await starting();
    const note = await p.eval("(() => { const n = document.getElementById('loadBackNote'); return { text: n.textContent, shown: getComputedStyle(n).display !== 'none' && n.getBoundingClientRect().height > 0 }; })()");
    ok("touch: 'The server keeps starting.' is on the page under BACK", note.shown && note.text === "The server keeps starting.", JSON.stringify(note));
    ok("touch: and no tooltip on the starting screen", (await tip()) === null);
    await shot("touch-back");
    await p.eval("(seq = null, showScreen('titleScreen'), 0)"); await sleep(300);
    const sun = await box("#sceneBtn");
    await p.touch("touchStart", [[sun.x, sun.y]]); await sleep(250);
    ok("touch: a finger on a button shows no tooltip", (await tip()) === null);
    await p.touch("touchEnd", []); await sleep(500);
    ok("touch: the press still does its job (Scene settings opens)", await p.eval("document.getElementById('sceneScreen').classList.contains('on')"));
    ok("touch: and no tooltip is left behind", (await tip()) === null);
    ok("no script errors", p.errors.length === 0, p.errors.join(" | "));
  } finally { await p.close(); }
}

console.log(failed ? failed + " FAILED" : "all passed");
process.exit(failed ? 1 : 0);
