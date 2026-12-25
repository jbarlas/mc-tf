// The title screen layout: START SERVER inside the sign, the address copied from the sign (no
// COPY ADDRESS button), HOW TO JOIN under the sign, and the top-right sun and account buttons, at
// desktop and phone widths, with real clicks.
//   python3 live_server.py 8813 &   then   node tests/title.mjs     exit code 1 on failure
import { launch, sleep } from "./cdp.mjs";
let failed = 0; const ok = (name, pass, detail = "") => { if (!pass) failed++; console.log((pass ? "PASS " : "FAIL ") + name + (detail ? "  [" + detail + "]" : "")); };
const URL = "http://127.0.0.1:" + (process.env.LIVE_PORT || 8813) + "/#k=friend-token";
const READY = { status: "RUNNING", ready: true, address: "203.0.113.7", online: 1 };   // a documentation address
const OWNER = { role: "owner", can: ["start", "stop", "world.switch", "budget.override"], signin: { state: "ok" } };

for (const [width, height] of [[1280, 800], [390, 844]]) {
  const phone = width < 600, p = await launch({ width, height, mobile: phone });
  try {
    await p.goto(URL, "typeof st !== 'undefined' && !!st");
    await p.eval("window.A = { ...st }; navigator.clipboard.writeText = async (t) => { window.copied = t; }; 0");
    const set = (patch) => p.eval(`(st = { ...A, ...${JSON.stringify(patch)} }, render(), 0)`);
    const shown = (sel) => p.eval(`(() => { const e = document.querySelector("${sel}"); return !!e && e.getClientRects().length > 0; })()`);
    const box = (sel) => p.eval(`(() => { const b = document.querySelector("${sel}").getBoundingClientRect(); return [b.left, b.top, b.right, b.bottom]; })()`);
    const centre = async (sel) => { const [l, t, r, b] = await box(sel); return [(l + r) / 2, (t + b) / 2]; };
    const w = width + "px: ";

    // Asleep: the button is on the sign, in place of the line of text.
    await set({ status: "TERMINATED", ready: false, address: null, ip_address: null, signin: { state: "none" } });
    const [pl, pt, pr, pb] = await box("#plaque"), [sl, st_, sr, sb] = await box("#startBtn");
    ok(w + "asleep: START SERVER is inside the sign", sl >= pl && sr <= pr && st_ >= pt && sb <= pb);
    ok(w + "asleep: no line of text beside it", !(await shown("#addrLine")));
    // Centred vertically: the gap above the status and below the button match (within a few px).
    const [, statT] = await box("#plaque .status"), gapTop = statT - pt, gapBottom = pb - sb;
    ok(w + "asleep: the sign's content is centred", Math.abs(gapTop - gapBottom) <= 8, gapTop + " / " + gapBottom);
    await set({ status: "TERMINATED", ready: false, address: null, budget_locked: true, signin: { state: "none" } });
    ok(w + "budget used up, as a friend: the reason instead of the button", !(await shown("#startBtn")) && await shown("#addrLine"));

    // Ready: the address copies from the sign; there is no COPY ADDRESS button anywhere.
    await set({ ...READY, signin: { state: "none" } });
    ok(w + "ready: no COPY ADDRESS button", !(await p.eval("[...document.querySelectorAll('button')].some((b) => /COPY ADDRESS/.test(b.textContent))")));
    await p.click(...(await centre("#addrLine code"))); await sleep(150);
    ok(w + "ready: tapping the address copies it, with COPIED! on the text", (await p.eval("window.copied")) === (await p.eval("st.address")) && (await p.eval("document.querySelector('#addrLine code').dataset.flash")) === "COPIED!");
    ok(w + "ready: no small COPY buttons on the sign", !(await p.eval("!!document.querySelector('#plaque .minibtn')")));
    await p.mouse("mouseMoved", 5, height - 5); await p.eval("document.activeElement && document.activeElement.blur(), 0"); await sleep(100);
    ok(w + "ready: the address looks pressable (dotted underline, pointer)", (await p.eval("(() => { const c = getComputedStyle(document.querySelector('#addrLine code')); return c.textDecorationStyle + ' ' + c.cursor; })()")) === "dotted pointer");
    await p.eval("document.querySelector('#addrLine code').focus(), window.copied = null, 0"); await p.tapKey("Enter"); await sleep(150);
    ok(w + "ready: Enter on the focused address copies it", (await p.eval("window.copied")) === (await p.eval("st.address")));
    // Phones: the scene (ground, character, dog) starts below the sign and buttons; desktop: the whole window.
    const canvasTop = await p.eval("(() => { const c = [...document.querySelectorAll('canvas#scene, canvas#fg')].find((e) => e.getClientRects().length); return c.getBoundingClientRect().top; })()");
    const [, , , menuBottom] = await box(".menu-stack");
    ok(w + (phone ? "phone: the scene starts below the sign and buttons" : "desktop: the scene fills the window"), phone ? canvasTop >= menuBottom : canvasTop === 0, canvasTop + " / " + menuBottom);
    if (phone) { await sleep(2200); await p.eval("(window.dispatchEvent(new Event('scenebox')), 0)"); await sleep(300); ok(w + "phone: the strip above the scene is sky-coloured", /^rgb/.test(await p.eval("document.documentElement.style.getPropertyValue('--sky-top')"))); }
    const [, , , signBottom] = await box("#plaque"), [hl, ht, hr] = await box("#helpBtn");
    ok(w + "HOW TO JOIN sits under the sign, as wide as it", ht > signBottom && Math.abs((hr - hl) - (pr - pl)) <= 2);

    // Corner: the sun opens the scene settings; sign-in is a small button (just the G on a phone).
    ok(w + "the corner buttons are top right", (await box(".corner-btns"))[1] <= 12 && (await box(".corner-btns"))[2] >= width - 12);
    const label = await p.eval("getComputedStyle(document.querySelector('#gSignBtn .ilabel')).display");
    ok(w + (phone ? "phone: sign-in is just the G" : "desktop: sign-in says Sign in"), phone ? label === "none" : label !== "none", label);
    const [, titleTop, , ] = await box("#titleArt"), [, , , cornerBottom] = await box(".corner-btns"), [cl] = await box(".corner-btns"), [, , tr] = await box("#titleArt");
    ok(w + "the corner buttons stay clear of the title lettering", titleTop >= cornerBottom || tr <= cl);
    await p.click(...(await centre("#sceneBtn"))); await sleep(150);
    ok(w + "the sun opens the scene settings", (await p.eval("document.querySelector('.screen.on').id")) === "sceneScreen");
    ok(w + "the corner buttons go with the title screen", !(await shown(".corner-btns")));
    await p.eval("closeScreen(), 0"); await sleep(100);

    // Signed in as the owner: the same spot opens the owner's tools.
    await set({ ...READY, ...OWNER });
    // Owner, server off then waking: on a phone the scene stays where it is (STOP SERVER's row is kept).
    const sceneTop = () => p.eval("getComputedStyle(document.documentElement).getPropertyValue('--scene-top') || '0px'");
    await set({ ...OWNER, status: "TERMINATED", ready: false, address: null, ip_address: null }); await sleep(150);
    const offTop = await sceneTop(), stopSlot = await p.eval("getComputedStyle(stopBtn).visibility");
    await set({ ...OWNER, status: "RUNNING", ready: false, address: null }); await sleep(150);
    const wakeTop = await sceneTop();
    if (phone) ok(w + "phone: the scene doesn't move when the server wakes (owner)", offTop === wakeTop && stopSlot === "hidden", offTop + " -> " + wakeTop);
    else { await set({ ...OWNER, status: "TERMINATED", ready: false, address: null, ip_address: null }); await sleep(100);
      ok(w + "desktop: the hidden STOP slot takes no room", (await p.eval("document.querySelector('.half.owner-only').offsetHeight")) === 0); }
    await set({ ...READY, ...OWNER });
    ok(w + "owner: sign-in gives way to the tools button", !(await shown("#gSignBtn")) && await shown("#ownerBtn"));
    await p.click(...(await centre("#ownerBtn"))); await sleep(150);
    ok(w + "owner: the corner button opens the server settings", (await p.eval("document.querySelector('.screen.on').id")) === "ownerScreen");
    await p.eval("closeScreen(), 0");

    // Starting screen: no address while it starts, the bar holds still, one title-width button.
    const [bl, , br] = await box("#helpBtn");
    await p.eval("(clearTimeout(pollTimer), st = { ...st, status: 'STAGING', ready: false, address: null }, beginSeq('start', st.world, false), clearTimeout(pollTimer), 0)"); await sleep(200);
    const barAt = [(await box("#pbar"))[1]];
    await p.eval("(st = { ...st, status: 'RUNNING', ready: false, address: '203.0.113.7:25565', ip_address: '203.0.113.7' }, seq.at = 1, paintSeq(), clearTimeout(pollTimer), 0)"); await sleep(200);
    barAt.push((await box("#pbar"))[1]);
    ok(w + "starting: no address on the screen", !(await p.eval("document.getElementById('loadingScreen').textContent.includes('203.0.113.7')")));
    ok(w + "starting: the bar doesn't move between steps", barAt[0] === barAt[1], barAt.join(" -> "));
    ok(w + "starting: the button just says BACK; its tooltip says the start keeps going", (await p.eval("[loadBack.textContent, loadBack.getAttribute('data-tip'), loadBack.getAttribute('aria-label'), loadBack.title].join('|')")) === "BACK|Back to the title screen. The server keeps starting.|Back to the title screen. The server keeps starting.|");   // the themed tooltip (tests/tips.mjs), never the browser's own
    ok(w + "starting: no 'rough guess' under the bar", !(await p.eval("loadNow.textContent")).includes("rough guess"));
    const [ll, , lr] = await box("#loadBack");
    ok(w + "starting: the button is a stone button as wide as HOW TO JOIN", Math.abs((lr - ll) - (br - bl)) <= 2 && Math.abs((ll + lr) / 2 - width / 2) <= 2, [ll, lr, bl, br].join(","));
    await p.eval("(st = { ...st, ready: true }, followSeq(), clearTimeout(pollTimer), 0)"); await sleep(900);
    ok(w + "READY: back on the title, the sign shows the address", (await p.eval("document.querySelector('.screen.on').id")) === "titleScreen" && (await p.eval("addrLine.textContent")).includes("203.0.113.7"));
    ok(w + "no page errors", !p.errors.filter((e) => !/404 \(Not Found\)|api\/skin/.test(e)).length, p.errors.join(" | "));
  } finally { await p.close(); }
}
process.exit(failed ? 1 : 0);
