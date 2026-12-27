// The web chat in a real (headless) browser, under the page's real Content-Security-Policy,
// against the real page function with the cloud faked (scripts/preview.py).
//
//   python3 scripts/preview.py 8805 &                  # nothing leaves this machine
//   node tests/browser/chat.mjs [port] [folder for screenshots]
//
// The preview swaps the push adapter for one that listens to the preview itself, so what is
// tested here is the page, the component and the page function together: reading for the owner
// and moderators (all of the chat is behind sign-in: a friend gets the bar as ONLINE, who is
// playing, and not one chat request or line; a session that ends leaves nothing of the chat on
// the page), sending and its echo, the queue of messages typed faster than the
// server takes them, a lost message, push going down and coming back, unread counting, the
// online section of the panel, and the owner's switches. Always headless (cdp.mjs refuses to open
// a window); any request to another host is failed before it leaves and counted as a failure.
import { launch, sleep } from "../../design/v2-character/tests/cdp.mjs";
import { mkdirSync } from "node:fs";
import { join } from "node:path";

const PORT = +(process.argv[2] || 8805), SHOTS = process.argv[3] || "", BASE = "http://localhost:" + PORT;
if (SHOTS) mkdirSync(SHOTS, { recursive: true });
let failed = 0, passed = 0;
const TRACE = !!process.env.CHAT_TEST_TRACE;   // every check as it is made, with the time: where a run stood when it stopped
function ok(cond, what, detail) { if (TRACE) console.log(new Date().toISOString().slice(11, 23) + " " + (cond ? "ok   " : "FAIL ") + what); if (cond) { passed++; } else { failed++; console.log("FAIL: " + what + (detail !== undefined ? "  -> " + JSON.stringify(detail) : "")); } }
const flip = async (query) => { await fetch(BASE + "/__preview?" + query, { redirect: "manual" }); };
const KEY = "friend-token";   // the tests' page key (tests/helpers.py): opens nothing real
const el = (id) => "document.getElementById(" + JSON.stringify(id) + ")";
// Not faults: the browser logs every non-200 answer. A made-up player has no skin (404), the
// friend's own tries at the chat routes below are refused on purpose (403), and the pretend push
// channel answers 503 while it is switched to "down" (the page trying it again is what is tested).
const real = (errors) => errors.filter((e) => !/Failed to load resource.*\/(api\/(skin|chat|chat\/send|chat\/token)|__preview\/chat\/stream)$/.test(e));
const LINES = "Array.from(document.querySelectorAll('#chatFeed .ln')).map((p) => p.textContent)";
const PENDING = "Array.from(document.querySelectorAll('#chatFeed .ln.pending')).map((p) => p.textContent)";
const DONE = "Array.from(document.querySelectorAll('#chatFeed .ln.web:not(.pending):not(.failed)')).map((p) => p.textContent)";
// What this page has asked for, as the browser itself recorded it.
const ASKED = (re) => "performance.getEntriesByType('resource').map((e) => e.name).filter((u) => " + re + ".test(u)).length";
const ANY_CHAT = "/\\/api\\/chat|\\/static\\/chat-push\\.js|\\/static\\/chatpush\\/|\\/__preview\\/chat\\//";
const box = (id) => "(() => { const r = " + el(id) + ".getBoundingClientRect(); return { l: r.left, t: r.top, r: r.right, b: r.bottom, w: r.width, h: r.height }; })()";
// Where the focus is: the id of a control of the chat that can be seen and used, or "OUT:..." (it fell to the page).
const FOCUS = "(() => { const a = document.activeElement, c = document.getElementById('chat'); return a && c.contains(a) && a.getClientRects().length > 0 && !a.disabled && !a.closest('.hide, [hidden]') ? a.id || a.className : 'OUT:' + (a ? a.tagName : ''); })()";
const ESC = "void document.activeElement.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true, cancelable: true }))";
const apart = (a, b) => a.r <= b.l || b.r <= a.l || a.b <= b.t || b.b <= a.t || !a.w || !b.w;

async function open(opts) {
  const page = await launch(opts);
  const outside = [];
  page.on((m) => {
    if (m.method !== "Fetch.requestPaused") return;
    const url = m.params.request.url;
    if (url.startsWith(BASE + "/") || url.startsWith("data:") || url === "about:blank") page.send("Fetch.continueRequest", { requestId: m.params.requestId }).catch(() => {});
    else { outside.push(url); page.send("Fetch.failRequest", { requestId: m.params.requestId, errorReason: "BlockedByClient" }).catch(() => {}); }
  });
  await page.send("Fetch.enable", { patterns: [{ urlPattern: "*" }] });
  page.outside = outside;
  page.text = (id) => page.eval(el(id) + ".textContent");
  page.shown = (id) => page.eval("(() => { const e = " + el(id) + "; return !!e && !!(e.offsetWidth || e.offsetHeight); })()");
  page.press = (id) => page.eval(el(id) + ".click()");
  page.load = async () => { await page.goto(BASE + "/#k=" + KEY, "typeof st === 'object' && !!st && typeof CHAT === 'object'"); await sleep(400); };
  page.say = async (text) => {
    await page.eval("(() => { const i = " + el("chatInput") + "; i.value = " + JSON.stringify(text) + "; i.dispatchEvent(new Event('input', { bubbles: true })); })()");
    await page.press("chatSend");
  };
  // Several messages, each typed and sent before the page can do anything else.
  page.burst = (texts) => page.eval("(() => { const i = " + el("chatInput") + "; " + JSON.stringify(texts) + ".forEach((t) => { i.value = t; i.dispatchEvent(new Event('input', { bubbles: true })); " + el("chatSend") + ".click(); }); return i.value; })()");
  page.snap = async (name) => { if (SHOTS) await page.shot(join(SHOTS, name + ".png")); };
  return page;
}

async function start(who, server = "on") {
  await flip("reset=1");
  await flip("who=" + who);
  await flip("server=" + server);
  await flip("online=2");
  await sleep(2600);   // the pretend server "answers" two seconds after it starts; then the session opens
}

// ---------------------------------------------------------------- owner, desktop
{
  await start("owner");
  const page = await open({ width: 1280, height: 800 });
  await page.load();
  await page.waitFor("CHAT.push === 'live'", 8000);
  ok(await page.shown("chatBar"), "the bar is on the title screen");
  ok(await page.eval("st.chat.push === true"), "the owner reads by push");
  ok(await page.eval(el("chatToggle") + ".getAttribute('aria-expanded') === 'true'"), "first visit as staff: open");
  ok((await page.text("chatEmptyT")).includes("QUIET"), "nothing said yet", await page.text("chatEmptyT"));

  // one window: the chat and who is online. The corner text that said the same is hidden.
  const panel = await page.eval(box("chat"));
  ok(Math.round(panel.w) === 760 && Math.round(panel.r) === 1264 && Math.round(panel.b) === 800, "open: 760 px wide, anchored bottom right", panel);
  ok(await page.shown("chatOn"), "the online section is in the panel");
  ok((await page.text("chatOnHd")) === "ONLINE \u00b7 2", "ONLINE and how many", await page.text("chatOnHd"));
  ok(/^2 playing$/.test(await page.text("chatOnCount")) || (await page.eval(el("chatOnNames") + ".children.length")) === 2, "who (or how many) is playing");
  ok(!/Up \d|uto-off|min/.test(await page.text("chatOn")), "the online section is the heading and the names: no uptime, no auto-off sentence", await page.text("chatOn"));
  // under the message box there is ONE row: the bar itself
  const rows = await page.eval("Array.from(" + el("chatPanel") + ".children).filter((e) => e.offsetHeight > 0).map((e) => e.className)");
  ok(rows.length === 3 && rows[0] === "chat-top" && rows[1] === "chat-main" && rows[2] === "chat-send", "the panel is its top row (the ×), the feed with who is online, and the message box; no other row", rows);
  ok(await page.eval("!document.getElementById('chatNote') && !document.getElementById('chatFail') && !document.getElementById('chatFt') && " + el("chatStatus") + ".parentNode.id === 'chatBar' && " + el("chatLeft") + ".parentNode.id === 'chatBar'"), "the note, warning and name rows are gone: their words live in the bar");
  ok(!(await page.shown("chatWho")), "open: the bar's world line is not shown (the online section says it)");
  ok((await page.text("chatStatus")) === "as [web] OwnerName" && (await page.text("chatLeft")) === "100 left", "the one row: CHAT, as [web] name, 100 left", [await page.text("chatStatus"), await page.text("chatLeft")]);
  const rowBoxes = [await page.eval(box("chatTitle")), await page.eval(box("chatStatus")), await page.eval(box("chatLeft"))];
  ok(rowBoxes.every((b, i) => b.w > 0 && (!i || b.l >= rowBoxes[i - 1].r)) && rowBoxes[1].h < 20, "in that order, on one line, nothing overlapping", rowBoxes);
  // the way out is the × in the panel's top right corner, nowhere near SEND; the bar's own button is gone while open
  const x0 = await page.eval(box("chatClose")), send0 = await page.eval(box("chatSend"));
  ok(!(await page.shown("chatToggle")) && await page.eval(el("chatClose") + ".getAttribute('aria-label') === 'Close chat'"), "open: no CLOSE in the bottom row; a × named Close chat instead");
  ok(x0.w >= 44 && x0.t < panel.t + 50 && x0.r > panel.r - 30 && x0.b < send0.t - 250, "the × is at the top right of the panel, far above SEND", [x0, send0, panel]);
  ok(await page.eval("!/CHAT|ONLINE/.test(document.querySelector('.chat-top').textContent)"), "its row repeats no title");
  ok(await page.eval(el("chat") + ".style.getPropertyValue('--kb') === '' && !" + el("chat") + ".classList.contains('kb') && getComputedStyle(" + el("chat") + ").bottom === '0px'"), "on a desktop nothing is moved for a keyboard");
  ok(Math.round(panel.h) === 492, "a row less: the panel is shorter than it was (520)", panel.h);
  ok(await page.eval(el("cornerStatus") + ".textContent.length > 0 && getComputedStyle(" + el("cornerStatus") + ").display === 'none'"), "the corner's online text is hidden while the bar is shown");
  const feedBox = await page.eval(box("chatFeed")), emptyBox = await page.eval(box("chatEmpty")), onBox = await page.eval(box("chatOn"));
  ok(Math.round(onBox.w) === 170 && onBox.l >= Math.max(feedBox.r, emptyBox.r), "desktop: a strip beside the feed", [feedBox, emptyBox, onBox]);
  await page.snap("owner-empty");

  // lines pushed from "the game" arrive without the page asking
  const t0 = Date.now();
  await flip("say=1"); await flip("say=1");
  await page.waitFor(LINES + ".length === 2", 3000);
  ok(Date.now() - t0 < 2000, "pushed lines show within 2 s", Date.now() - t0);
  const two = await page.eval(LINES);
  ok(two[0].includes("BlockFan_42") && two[0].includes("joined the game") && two[1].includes("anyone on tonight?"), "a join and a chat line", two);

  // sending: shown at once, then replaced by the line the game echoed
  await page.say("hello from the page");
  await sleep(120);
  ok((await page.eval(LINES)).some((l) => l.includes("hello from the page")), "my line is there at once");
  ok(await page.eval(el("chatInput") + ".value === ''"), "the box is free again");
  await page.waitFor(DONE + ".length === 1", 4000);
  ok((await page.eval(LINES)).filter((l) => l.includes("hello from the page")).length === 1, "the echo replaced the pending line, not doubled it", await page.eval(LINES));
  ok((await page.eval("document.querySelector('#chatFeed .ln.web').textContent")).includes("OwnerName"), "sent under the owner's Minecraft name");
  ok((await page.text("chatStatus")).includes("[web] OwnerName"), "the footer says the name used in the game", await page.text("chatStatus"));

  // typed faster than the server takes them: nobody waits, the messages queue and go out in order
  await sleep(2200);
  const q0 = Date.now(), four = ["q one", "q two", "q three", "q four"];
  const leftIn = await page.burst(four);
  ok(leftIn === "", "four sends in a row: each one taken, the box cleared", leftIn);
  const waiting = await page.eval(PENDING);
  ok(waiting.length === 4 && four.every((t, i) => waiting[i].includes(t) && waiting[i].includes("sending\u2026")), "four pending lines, in order, marked sending", waiting);
  ok(await page.eval(el("chatSend") + ".textContent.trim() === 'SEND'") && !/Slow down|WAIT/.test(await page.text("chatStatus")), "no countdown, no telling off", await page.text("chatStatus"));
  await page.snap("owner-queue");
  await page.waitFor(DONE + ".length === 5 && " + PENDING + ".length === 0", 12000).catch(() => {});
  const went = (await page.eval(DONE)).filter((l) => / q (one|two|three|four)$/.test(l));
  ok(went.length === 4 && four.every((t, i) => went[i].endsWith(t)), "all four confirmed, in order, none lost or doubled", await page.eval(LINES));
  ok(Date.now() - q0 < 10000, "within about 10 s", Date.now() - q0);
  ok(await page.eval("CHAT.pending.length === 0 && !/NOT SENT/.test(" + el("chatFeed") + ".textContent)"), "nothing failed");

  // text is text: markup, a command and a selector are shown as typed and reach the game as plain text
  await page.say("<img src=x onerror=alert(1)> /op @a");
  await page.waitFor(DONE + ".length === 6", 6000);
  ok(await page.eval("document.querySelectorAll('#chatFeed img, #chatFeed script').length === 0"), "no element was made from a message");
  ok((await page.eval(LINES)).some((l) => l.includes("<img src=x onerror=alert(1)> /op @a")), "shown as typed");

  // a message the server takes and the game never shows: NOT SENT 30 s after it was taken, and only then TRY AGAIN
  await flip("drop=1");
  await page.say("this one is lost");
  await page.waitFor("CHAT.pending.some((x) => x.state === 'sent')", 6000);
  ok(await page.eval("document.querySelectorAll('#chatFeed .minibtn').length === 0"), "no TRY AGAIN while the message may still arrive");
  await page.eval("CHAT.pending.forEach((x) => { x.at -= 31000; })");   // the 30 s wait, without waiting
  await page.waitFor("/NOT SENT/.test(" + el("chatFeed") + ".textContent)", 8000).catch(() => {});
  ok(/NOT SENT/.test(await page.text("chatFeed")) && /TRY AGAIN/.test(await page.text("chatFeed")), "a lost message is marked NOT SENT, with TRY AGAIN", await page.eval(LINES));
  await page.snap("owner-not-sent");
  await page.eval("(() => { const b = Array.from(document.querySelectorAll('#chatFeed .minibtn')).find((b) => b.textContent === 'REMOVE'); b.focus(); b.click(); })()");
  ok((await page.eval(FOCUS)) === "chatInput", "REMOVE went with its line: the focus is in the message box, not lost to the page", await page.eval(FOCUS));

  // the server takes a message and its answer never arrives: the page sends it again as the same
  // message (same id), the server knows it has it, and the game shows it once
  await flip("drop=reply");
  await page.say("answer lost on the way");
  await page.waitFor(DONE + ".some((l) => l.endsWith('answer lost on the way'))", 10000).catch(() => {});
  await sleep(3000);   // long enough for a second copy to have turned up
  const twice = (await page.eval(LINES)).filter((l) => l.includes("answer lost on the way"));
  ok(twice.length === 1 && !twice[0].includes("sending") && !twice[0].includes("NOT SENT"), "a lost answer: one line in the feed, not two", twice);
  ok(await page.eval("CHAT.pending.length === 0 && document.querySelectorAll('#chatFeed .minibtn').length === 0 && !/NOT SENT/.test(" + el("chatFeed") + ".textContent)"), "settled as sent: nothing pending, no TRY AGAIN", await page.eval("CHAT.pending"));

  // push goes down: the page asks every 2 s and still gets new lines; then it tries push again
  // (after a minute, then two, four ... ten; the test shortens the first wait) and goes back to it
  await page.eval("CHAT_TIMES.reconnect = 3000; CHAT.backoff = 3000");
  await flip("push=down");
  await page.waitFor("CHAT.push === 'down'", 6000);
  const before = (await page.eval(LINES)).length;
  await flip("say=1");
  await page.waitFor(LINES + ".length > " + before, 6000);
  ok(true, "with the push channel down, new lines still arrive by asking");
  await page.waitFor("CHAT.push === 'down' && CHAT.backoff === 12000", 8000).catch(() => {});   // tried once more while it was still down: the wait doubles
  ok(await page.eval("CHAT.backoff >= 6000"), "each failed try waits twice as long", await page.eval("CHAT.backoff"));
  await page.eval("CHAT.backoff = 2000");
  await flip("push=on");
  await page.waitFor("CHAT.push === 'live'", 15000).catch(() => {});
  ok(await page.eval("CHAT.push === 'live'"), "push comes back by itself after having been down", await page.eval("CHAT.push"));
  // (A request that was already on its way when push came back is counted by the browser only when it ends.)
  await page.waitFor("!CHAT.pollBusy", 6000);
  const polls = await page.eval(ASKED("/\\/api\\/chat\\?after=/"));
  const back = (await page.eval(LINES)).length, t1 = Date.now();
  await flip("say=1");
  await page.waitFor(LINES + ".length > " + back, 3000);
  ok(Date.now() - t1 < 2000, "and lines are pushed again", Date.now() - t1);
  await sleep(2600);
  ok((await page.eval(ASKED("/\\/api\\/chat\\?after=/"))) === polls, "the asking stopped when push came back", [polls, await page.eval(ASKED("/\\/api\\/chat\\?after=/"))]);
  ok(await page.eval("document.querySelectorAll('script[src*=\"chat-push\"]').length === 1"), "one adapter script, however often it reconnects");

  // closed: unread count and the newest line on the bar; remembered after a reload
  await page.eval(el("chatInput") + ".focus()");
  await page.press("chatClose");
  ok(await page.eval("document.activeElement === " + el("chatToggle")) && await page.shown("chatToggle") && (await page.eval(FOCUS)) === "chatToggle", "closed by the ×: the focus is back on the bar's OPEN, which is shown again", await page.eval(FOCUS));
  await page.press("chatToggle");
  ok((await page.eval(FOCUS)) === "chatInput" && !(await page.shown("chatToggle")), "opened by who can send: the focus is in the message box", await page.eval(FOCUS));
  await page.eval(ESC);
  ok((await page.eval(FOCUS)) === "chatToggle" && !(await page.shown("chatPanel")), "closed by Escape: on OPEN again", await page.eval(FOCUS));
  ok(await page.eval(el("chatToggle") + ".getAttribute('aria-expanded') === 'false'"), "closed");
  ok(await page.shown("chatWho") && !(await page.shown("chatStatus")) && !(await page.shown("chatLeft")), "closed: the bar's line is back, and the open row's parts are gone");
  const bar = await page.eval(box("chat"));
  ok(Math.round(bar.w) === 400 && Math.round(bar.r) === 1264, "closed: the bar is where it was", bar);
  for (const id of ["versionText", "startBtn", "stopBtn", "ownerBtn"]) ok(apart(bar, await page.eval(box(id))), "the closed bar is clear of #" + id);
  await flip("say=1"); await flip("say=1"); await flip("say=1");
  await page.waitFor(el("chatUnread") + ".textContent.trim() === '3'", 8000);
  ok(true, "three unread on the closed bar");
  await page.snap("owner-closed-unread");
  await page.load();
  await page.waitFor("CHAT.lines.length > 0", 8000);
  ok(await page.eval(el("chatToggle") + ".getAttribute('aria-expanded') === 'false'"), "still closed after a reload");
  ok((await page.text("chatUnread")).trim() === "3", "the unread count survives a reload", await page.text("chatUnread"));

  // the bar is on the other screens too
  await page.press("ownerBtn"); await sleep(300);
  ok(await page.shown("chatBar"), "the bar is on Server settings");
  ok(await page.eval("getComputedStyle(" + el("cornerStatus") + ").display === 'none'"), "no corner text there either");
  await page.eval("document.querySelector('.tabs .btn[data-tab=\"roles\"]').click()"); await sleep(300);
  ok(await page.shown("rolesChat"), "the Roles tab has the chat section");
  await page.snap("owner-roles");

  // the owner's switch: sending off for everyone, reading stays
  await page.press("chatOffBtn");
  await page.waitFor("st.chat && st.chat.off === true", 5000);
  ok(await page.eval("st.chat.send === false && st.chat.read === true && st.chat.why === 'off'"), "switched off: read yes, send no");
  await page.press("chatOnBtn");
  await page.waitFor("st.chat && st.chat.off === false", 5000);

  ok(real(page.errors).length === 0, "no errors or policy violations (owner)", page.errors);
  ok(page.outside.length === 0, "nothing asked of any other host (owner)", page.outside);
  await page.close();
}

// ---------------------------------------------------------------- the session ends: nothing of the chat stays
{
  await start("owner");
  await flip("say=1"); await flip("say=1");
  const page = await open({ width: 1280, height: 800 });
  await page.load();
  await page.waitFor("CHAT.push === 'live' && CHAT.lines.length === 2", 8000);
  await page.say("still here");
  await page.waitFor(DONE + ".length === 1", 6000);
  await page.eval(el("chatInput") + ".value = 'half typed'");
  ok(await page.eval("document.querySelectorAll('#chatFeed .ln').length === 3 && !!localStorage.getItem('mc-chat-seen')"), "signed in: lines on screen, and the read mark kept");
  await flip("who=friend");          // signed out, or no longer a moderator
  await page.eval("refresh()");
  await page.waitFor("st.chat && st.chat.read === false", 8000);
  await sleep(200);
  ok(await page.eval("document.querySelectorAll('#chat .ln').length === 0"), "at the next status the feed is empty", await page.eval(LINES));
  ok(await page.eval("CHAT.lines.length === 0 && CHAT.pending.length === 0 && CHAT.mine.size === 0 && CHAT.sid === '' && CHAT.conn === null && CHAT.on === false && CHAT.push === 'idle'"), "nothing in memory, the connection closed");
  ok(await page.eval("localStorage.getItem('mc-chat-seen') === null"), "the read mark is gone from the browser");
  ok((await page.text("chatTitle")) === "ONLINE" && !(await page.shown("chatInput")) && !(await page.shown("chatFeed")) && !(await page.shown("chatUnread")) && await page.eval(el("chatInput") + ".value === ''"), "the bar reads ONLINE: no feed, no box, no badge");
  ok(!/still here|joined the game|anyone on tonight/.test(await page.text("chat")), "none of the chat's words are left on the bar or in the panel", await page.text("chat"));
  ok(await page.eval(el("chatToggle") + ".getAttribute('aria-expanded') === 'false'"), "and, with no choice made before, closed as for any friend");
  await page.press("chatToggle"); await sleep(200);
  ok(await page.shown("chatOn") && /^ONLINE/.test(await page.text("chatOnHd")), "who is online stays");
  const asked = await page.eval(ASKED("/\\/api\\/chat|\\/__preview\\/chat\\//"));
  ok((await page.eval(FOCUS)) === "chatClose", "a friend opens the window (no message box): the focus is on the ×", await page.eval(FOCUS));
  await page.eval(ESC);
  ok((await page.eval(FOCUS)) === "chatToggle", "Escape: back on OPEN", await page.eval(FOCUS));
  await page.press("chatToggle"); await sleep(200);
  await flip("say=1");
  await sleep(4600);
  ok((await page.eval(ASKED("/\\/api\\/chat|\\/__preview\\/chat\\//"))) === asked, "and nothing more is asked", [asked, await page.eval(ASKED("/\\/api\\/chat|\\/__preview\\/chat\\//"))]);
  ok(await page.eval("document.querySelectorAll('#chat .ln').length === 0"), "nor shown");
  await page.snap("signed-out");
  // signed in again: the chat is back
  await flip("who=owner");
  await page.eval("refresh()");
  await page.waitFor("CHAT.push === 'live' && CHAT.lines.length >= 4", 10000).catch(() => {});
  ok((await page.text("chatTitle")) === "CHAT" && await page.eval("document.querySelectorAll('#chatFeed .ln').length >= 4") && await page.shown("chatInput"), "signed in again: CHAT, with its lines", await page.eval(LINES));
  ok(real(page.errors).length === 0 && page.outside.length === 0, "clean (session ended)", [page.errors, page.outside]);
  await page.close();
}

// ---------------------------------------------------------------- who is online follows the feed
{
  // The status says nobody is playing (as it does for some seconds after a join: the page's poll,
  // the page function's and the game's own caches), and the join arrives in the feed.
  await start("owner");
  await flip("online=0");
  await flip("say=1"); await flip("say=1");   // a join and a line from before the page was opened
  const page = await open({ width: 1280, height: 800 });
  await page.load();
  await page.waitFor("CHAT.push === 'live' && CHAT.lines.length >= 2 && st.online === 0", 12000);
  if (!(await page.eval(el("chatToggle") + ".getAttribute('aria-expanded') === 'true'"))) { await page.press("chatToggle"); await sleep(300); }
  const HEAD = el("chatOnHd") + ".textContent", NAMES = "Array.from(" + el("chatOnNames") + ".querySelectorAll('li')).map((li) => li.textContent)";
  ok(await page.eval(HEAD) === "ONLINE \u00b7 0" && (await page.eval("CHAT.moves.length")) === 0, "status says nobody, and the lines already there are history: ONLINE · 0", await page.eval(HEAD));
  // the made-up players talk until one of them joins
  let joined = "";
  for (let i = 0; i < 30 && !joined; i++) {
    await flip("say=1");
    await page.waitFor("CHAT.lines.length && CHAT.lines[CHAT.lines.length - 1].n >= " + ((await page.eval("CHAT.lines[CHAT.lines.length - 1].n")) + 1), 4000).catch(() => {});
    joined = await page.eval("(() => { const m = CHAT.moves.filter((x) => x.here).pop(); return m ? m.name : ''; })()");
  }
  await sleep(200);
  ok(joined && await page.eval(HEAD) === "ONLINE \u00b7 1", "a join in the feed: ONLINE · 1 at once, before any new status", [joined, await page.eval(HEAD)]);
  ok(JSON.stringify(await page.eval(NAMES)) === JSON.stringify([joined]) && await page.eval("st.online === 0"), "with the name, while the status still says 0", await page.eval(NAMES));
  await page.snap("online-follows-feed");
  // The names are slower than the count: a status from 20 s later that counts them and doesn't name them yet. The name stays.
  const slow = await page.eval("(() => { const keep = [st, stAsked]; st = Object.assign({}, st, { online: 1, online_players: [] }); stAsked = Date.now() + 20000; chatPaint(); const got = { head: " + HEAD + ", names: " + NAMES + " }; st = keep[0]; stAsked = keep[1]; chatPaint(); return got; })()");
  ok(slow.head === "ONLINE \u00b7 1" && JSON.stringify(slow.names) === JSON.stringify([joined]), "a later status that counts them without the name yet: the name stays", slow);
  // they leave again (a line of the same shape, given to the page as the feed gives them)
  await page.eval("chatTake(CHAT.sid, [{ n: CHAT.lines[CHAT.lines.length - 1].n + 1, t: Date.now(), k: 'leave', who: " + JSON.stringify(joined) + ", text: '' }], false)");
  ok(await page.eval(HEAD) === "ONLINE \u00b7 0" && (await page.eval(NAMES)).length === 0, "a leave in the feed: ONLINE · 0 at once", await page.eval(HEAD));
  // ...and with the status saying two, a leave takes one off and a join is not counted twice
  await flip("online=2"); await page.eval("refresh()"); await page.waitFor("st.online === 2", 5000);
  const two = await page.eval("st.online_players.slice()");
  await page.eval("chatTake(CHAT.sid, [{ n: CHAT.lines[CHAT.lines.length - 1].n + 1, t: Date.now(), k: 'leave', who: " + JSON.stringify(two[1]) + ", text: '' }], false)");
  ok(await page.eval(HEAD) === "ONLINE \u00b7 1" && JSON.stringify(await page.eval(NAMES)) === JSON.stringify([two[0]]), "status says 2, one leaves: ONLINE · 1", [await page.eval(HEAD), await page.eval(NAMES)]);
  await page.eval("chatTake(CHAT.sid, [{ n: CHAT.lines[CHAT.lines.length - 1].n + 1, t: Date.now(), k: 'join', who: " + JSON.stringify(two[1]) + ", text: '' }], false)");
  ok(await page.eval(HEAD) === "ONLINE \u00b7 2", "back in: ONLINE · 2, not 3", await page.eval(HEAD));
  // the status is asked again once it can have seen the lines, and from then on it rules
  const asked0 = await page.eval("stAsked");
  await flip("online=0");
  await page.waitFor("stAsked > " + asked0 + " && stAsked >= Math.max(...CHAT.moves.map((m) => m.at)) + 10000", 16000).catch(() => {});
  await sleep(200);
  ok(await page.eval(HEAD) === "ONLINE \u00b7 0", "a status asked for 10 s after the last line that says nobody is playing is believed", [await page.eval(HEAD), await page.eval("st.online")]);
  ok(real(page.errors).length === 0 && page.outside.length === 0, "clean (online follows the feed)", [page.errors, page.outside]);
  await page.close();
}

// ---------------------------------------------------------------- a phone: the scene ends above the closed bar
{
  await start("owner");
  const page = await open({ width: 390, height: 844, dpr: 3, mobile: true, touch: true });
  await page.load();
  await page.waitFor("CHAT.push === 'live'", 8000);
  if (await page.eval(el("chatToggle") + ".getAttribute('aria-expanded') === 'true'")) { await page.press("chatClose"); await sleep(300); }
  await sleep(400);
  const CANVASES = "Array.from(document.querySelectorAll('canvas#bg, canvas#fg, canvas#scene')).filter((c) => c.getClientRects().length).map((c) => { const r = c.getBoundingClientRect(); return { id: c.id, t: r.top, b: r.bottom, h: r.height, w: r.width, pw: c.width, ph: c.height }; })";
  const bar = await page.eval(box("chat")), cvs = await page.eval(CANVASES);
  ok(Math.round(bar.b) === 844 && bar.h >= 64, "phone: the closed bar is on the bottom edge", bar);
  ok(cvs.length > 0 && cvs.every((c) => Math.abs(c.b - bar.t) <= 1), "the scene ends where the bar begins: no ground behind it, no gap above it", [cvs, bar]);
  ok(cvs.every((c) => c.h >= 200), "and keeps at least 200 px", cvs);
  ok(cvs.every((c) => Math.abs(c.pw / c.ph - c.w / c.h) < 0.02), "drawn for the box it has (not stretched)", cvs);
  ok(await page.eval("document.documentElement.style.getPropertyValue('--scene-end')") === Math.round(bar.h) + "px", "--scene-end is the bar's height", bar.h);
  const under = await page.eval("Array.from(document.querySelectorAll('#titleScreen .plaque, #titleScreen .menu-stack, #footLinks, .corner')).filter((e) => e.getClientRects().length).map((e) => { const r = e.getBoundingClientRect(); return { id: e.id || e.className, l: r.left, t: r.top, r: r.right, b: r.bottom, w: r.width, h: r.height }; })");
  ok(under.every((e) => apart(e, bar)), "nothing else is behind the bar", under.filter((e) => !apart(e, bar)));
  await page.snap("phone-scene-above-bar");
  // no chat on the page: the scene has the whole height again
  // (the preview always has a chat, so the status is given without one, and read back before the next poll can answer)
  const free = await page.eval("(() => { st.chat = null; chatRender(); return { bar: document.body.classList.contains('has-chat'), end: document.documentElement.style.getPropertyValue('--scene-end'), cvs: " + CANVASES + " }; })()");
  ok(free.bar === false && free.end === "" && free.cvs.length > 0 && free.cvs.every((c) => Math.round(c.b) === 844 && Math.abs(c.pw / c.ph - c.w / c.h) < 0.02), "no bar: the scene reaches the bottom edge", free);
  ok(real(page.errors).length === 0 && page.outside.length === 0, "clean (scene above the bar)", [page.errors, page.outside]);
  await page.close();
}
{
  await start("owner");
  const page = await open({ width: 1280, height: 800 });
  await page.load();
  ok(await page.eval("document.documentElement.style.getPropertyValue('--scene-end') === '' && Array.from(document.querySelectorAll('canvas#bg, canvas#fg, canvas#scene')).filter((c) => c.getClientRects().length).every((c) => Math.round(c.getBoundingClientRect().bottom) === 800)"), "desktop: the scene fills the window as before");
  await page.close();
}

// ---------------------------------------------------------------- a phone: the × and SEND, and the on-screen keyboard
{
  await start("owner");
  for (let i = 0; i < 12; i++) await flip("say=1");
  const page = await open({ width: 390, height: 844, dpr: 2, mobile: true, touch: true });
  await page.load();
  await page.waitFor("CHAT.push === 'live' && CHAT.lines.length >= 12", 8000);
  if (!(await page.eval(el("chatToggle") + ".getAttribute('aria-expanded') === 'true'"))) { await page.press("chatToggle"); await sleep(300); }
  const x = await page.eval(box("chatClose")), send = await page.eval(box("chatSend")), sheet0 = await page.eval(box("chat"));
  ok(x.w >= 44 && x.h >= 44, "phone: the × is at least 44 by 44", x);
  ok(x.b <= send.t && Math.hypot((x.l + x.r) / 2 - (send.l + send.r) / 2, (x.t + x.b) / 2 - (send.t + send.b) / 2) >= 150, "and not in SEND's row: at least 150 px away", [x, send]);
  ok(x.t >= sheet0.t && x.t < sheet0.t + 20 && x.r > 390 - 20, "it is in the sheet's top row, on the right", [x, sheet0]);
  ok(!(await page.shown("chatToggle")), "nothing to close with beside SEND or under it");
  ok(parseFloat(await page.eval("getComputedStyle(" + el("chatInput") + ").fontSize")) >= 16, "the box's text is 16 px: iOS doesn't zoom the page on focus");
  ok(Math.round(sheet0.b) === 844 && await page.eval(el("chat") + ".style.getPropertyValue('--kb') === ''"), "no keyboard: the sheet is on the bottom edge");
  // The keyboard comes up as on iOS: the window keeps its height, only the visual viewport shrinks.
  const KB = (h, top) => "(() => { Object.defineProperty(visualViewport, 'height', { get: () => " + h + ", configurable: true }); Object.defineProperty(visualViewport, 'offsetTop', { get: () => " + top + ", configurable: true }); visualViewport.dispatchEvent(new Event('resize')); })()";
  const NEWEST = "(() => { const r = document.querySelector('#chatFeed .ln:last-child').getBoundingClientRect(); return { l: r.left, t: r.top, r: r.right, b: r.bottom, w: r.width, h: r.height }; })()";
  await page.eval(el("chatInput") + ".focus()");
  await page.eval(KB(508, 0)); await sleep(300);
  let sheet = await page.eval(box("chat")), inp = await page.eval(box("chatInput")), snd = await page.eval(box("chatSend")), last = await page.eval(NEWEST), feed = await page.eval(box("chatFeed"));
  ok(await page.eval(el("chat") + ".style.getPropertyValue('--kb') === '336px'"), "keyboard up: 844 - 508 = 336 px are covered", await page.eval(el("chat") + ".style.getPropertyValue('--kb')"));
  ok(Math.round(sheet.b) === 508 && sheet.t >= 0, "the sheet stands on the keyboard and its top is on the screen", sheet);
  ok(inp.b <= 508 && inp.h >= 44, "the message box is above the keyboard", inp);
  ok(snd.b <= 508 && snd.t >= 0 && !(await page.eval(el("chatSend") + ".hidden")), "SEND is within reach", snd);
  ok(last.t >= feed.t && last.b <= feed.b + 1 && last.b <= inp.t && last.t >= 0, "the newest line is in view, above the box", [last, feed, inp]);
  ok((await page.eval(box("chatClose"))).t >= 0, "and so is the ×");
  await page.snap("phone-keyboard");
  await page.say("typed above the keyboard");
  await page.waitFor(DONE + ".length === 1", 6000);
  last = await page.eval(NEWEST); feed = await page.eval(box("chatFeed"));
  ok(/typed above the keyboard/.test(await page.eval("document.querySelector('#chatFeed .ln:last-child').textContent")) && last.b <= feed.b + 1 && last.b <= 508, "what was sent shows above the keyboard", last);
  // iOS also slides the visual viewport down the page to show the box: what is covered is less by that much.
  await page.eval(KB(508, 100)); await sleep(300);
  sheet = await page.eval(box("chat"));
  ok(await page.eval(el("chat") + ".style.getPropertyValue('--kb') === '236px'") && Math.round(sheet.b) === 608 && sheet.t >= 100, "slid down by 100: the sheet is inside what can be seen (100 to 608)", sheet);
  // A browser that shrinks the window itself (interactive-widget=resizes-content): nothing is added on top.
  ok(await page.eval("chatKbInset(508, { height: 508, offsetTop: 0, scale: 1 }) === 0 && chatKbInset(844, { height: 508, offsetTop: 0, scale: 1 }) === 336"), "a window that shrank by itself is not shifted again");
  // the focus leaves the chat: the bar is not put over whatever else is being typed into
  await page.eval(KB(508, 0)); await sleep(200);
  await page.eval(el("chatInput") + ".blur()"); await sleep(300);
  ok(await page.eval(el("chat") + ".style.getPropertyValue('--kb') === ''") && Math.round((await page.eval(box("chat"))).b) === 844, "focus elsewhere: the sheet is back on the bottom edge");
  await page.eval(el("chatInput") + ".focus()"); await sleep(300);
  ok(Math.round((await page.eval(box("chat"))).b) === 508, "back in the box: above the keyboard again");
  // the keyboard goes away
  await page.eval(KB(844, 0)); await sleep(300);
  sheet = await page.eval(box("chat"));
  ok(await page.eval(el("chat") + ".style.getPropertyValue('--kb') === '' && !" + el("chat") + ".classList.contains('kb')") && Math.round(sheet.b) === 844 && Math.round(sheet.h) === Math.round(sheet0.h), "keyboard gone: the sheet is where and as tall as it was", [sheet, sheet0]);
  last = await page.eval(NEWEST); feed = await page.eval(box("chatFeed"));
  ok(last.b <= feed.b + 1, "still at the newest line", [last, feed]);
  // closing by the ×
  await page.press("chatClose"); await sleep(200);
  ok(await page.eval(el("chatToggle") + ".getAttribute('aria-expanded') === 'false' && document.activeElement === " + el("chatToggle")) && !(await page.shown("chatPanel")), "the × closes the sheet and the focus goes back to OPEN");
  ok((await page.eval(FOCUS)) === "chatToggle", "which can be seen", await page.eval(FOCUS));
  await page.press("chatToggle"); await sleep(200);
  ok((await page.eval(FOCUS)) === "chatInput", "phone, opened by who can send: in the message box", await page.eval(FOCUS));
  await page.press("chatShade"); await sleep(200);
  ok((await page.eval(FOCUS)) === "chatToggle" && !(await page.shown("chatPanel")), "closed by a tap beside the sheet: on OPEN", await page.eval(FOCUS));
  // a browser without visualViewport: nothing moves, nothing breaks
  await page.press("chatToggle"); await sleep(200);
  await page.eval("void Object.defineProperty(window, 'visualViewport', { value: undefined, configurable: true })");
  await page.eval(el("chatInput") + ".blur()"); await page.eval(el("chatInput") + ".focus()"); await page.eval("dispatchEvent(new Event('resize'))"); await sleep(300);
  ok(await page.eval("window.visualViewport === undefined && " + el("chat") + ".style.getPropertyValue('--kb') === ''") && Math.round((await page.eval(box("chat"))).b) === 844, "no visualViewport: the sheet stays on the bottom edge");
  ok(real(page.errors).length === 0 && page.outside.length === 0, "clean (phone keyboard)", [page.errors, page.outside]);
  await page.close();
}

// ---------------------------------------------------------------- three sorts of line: speech, game events, the server's own
for (const [size, opts] of [["desktop", { width: 1280, height: 800 }], ["phone", { width: 390, height: 844, dpr: 2, mobile: true, touch: true }]]) {
  await start("owner");
  for (let i = 0; i < 15; i++) await flip("say=1");
  const page = await open(opts);
  await page.load();
  await page.waitFor("CHAT.push === 'live' && CHAT.lines.length === 15", 8000);
  if (await page.eval(el("chatToggle") + ".getAttribute('aria-expanded') === 'true'")) { await page.press("chatToggle"); await sleep(200); }
  // closed: a line of the server's own counts as unread and is shown as "System: ..."
  await flip("say=1");
  await page.waitFor(el("chatUnread") + ".textContent.trim() === '1'", 6000).catch(() => {});
  ok((await page.text("chatUnread")).trim() === "1" && (await page.text("chatWho")) === "System: [OwnerName: Set the time to 1000]", size + ": closed, a System line is unread and previewed as System: text", [await page.text("chatUnread"), await page.text("chatWho")]);
  await flip("say=1");
  await page.waitFor(el("chatUnread") + ".textContent.trim() === '2'", 6000).catch(() => {});
  ok((await page.text("chatWho")) === "System: <pixel_pal> not really pixel_pal", size + ": text that looks like somebody's chat is still System's", await page.text("chatWho"));
  await page.snap("kinds-closed-" + size);
  await page.press("chatToggle"); await sleep(200);
  await flip("say=1");
  await page.waitFor("CHAT.lines.length === 18", 6000);
  await sleep(200);
  const K = await page.eval(`JSON.stringify((() => {
    const feed = document.getElementById("chatFeed"), q = (sel) => Array.from(feed.querySelectorAll(sel));
    const look = (p) => { const c = getComputedStyle(p), b = p.querySelector("span:not(.tag):not(.offscreen)"); return [c.color, c.fontStyle, c.borderLeftColor, getComputedStyle(b).fontWeight].join("|"); };
    const sys = q(".ln.sys"), forged = sys.find((p) => p.textContent.includes("not really pixel_pal"));
    const speech = q(".ln:not(.ev):not(.sys):not(.web)");
    return {
      ev: ["join", "leave", "death", "adv"].map((k) => q(".ln.ev." + k).length), evLooks: Array.from(new Set(q(".ln.ev").map(look))), sysLooks: Array.from(new Set(sys.map(look))),
      evBold: q(".ln.ev b, .ln.sys b").length, oldClasses: q(".ln.join:not(.ev), .ln.death:not(.ev), .ln.adv:not(.ev), .ln.leave:not(.ev)").length,
      sys: sys.map((p) => p.querySelector("span").textContent), tags: sys.map((p) => { const t = p.querySelectorAll(".tag"); return t.length === 1 ? t[0].textContent + "|" + getComputedStyle(t[0]).fontStyle : "?"; }),
      forged: forged ? { text: forged.querySelector("span").textContent, cls: forged.className, kids: Array.from(forged.querySelectorAll("*")).map((e) => e.tagName + "." + e.className + "=" + e.textContent) } : null,
      namedPal: q(".ln.sys *").filter((e) => e.textContent.trim() === "pixel_pal").length,
      speech: speech.length, names: Array.from(new Set(speech.map((p) => { const b = p.querySelector("b"), c = getComputedStyle(b); return c.color + "|" + c.fontWeight + "|" + c.fontStyle + "|" + getComputedStyle(p).color; }))),
      speakers: Array.from(new Set(speech.map((p) => p.querySelector("b").textContent))).sort(),
      wide: feed.scrollWidth <= feed.clientWidth,
    };
  })())`).then(JSON.parse);
  ok(K.ev.every((n) => n >= 1) && K.oldClasses === 0, size + ": a join, a leave, a death and an advancement, all of the event class", K.ev);
  ok(K.evLooks.length === 1 && K.evLooks[0] === "rgb(174, 170, 159)|italic|rgb(90, 90, 90)|400", size + ": the four look the same: one grey, slanted, a grey rule, not bold", K.evLooks);
  ok(K.sysLooks.length === 1 && K.sysLooks[0] === K.evLooks[0] && K.evBold === 0, size + ": the server's own lines are that grey too, and nothing in either is bold", [K.sysLooks, K.evBold]);
  ok(K.sys.length === 4 && K.tags.every((t) => t === "System|normal") && K.sys.every((t) => t.startsWith("System: ")), size + ": four System lines, each with the one label", [K.sys, K.tags]);
  ok(K.sys.includes("System: [Server] Restarting in 5 minutes") && K.sys.includes("System: * BlockFan_42 waves") && K.sys.includes("System: [OwnerName: Set the time to 1000]"), size + ": /say, /me and command feedback, as written", K.sys);
  ok(!!K.forged && K.forged.text === "System: <pixel_pal> not really pixel_pal" && /(^| )sys( |$)/.test(K.forged.cls) && !/(^| )ev( |$)/.test(K.forged.cls), size + ": the chat-shaped one is a System line, its text whole", K.forged);
  ok(!!K.forged && K.forged.kids.length === 4 && !K.forged.kids.some((k) => k.startsWith("B.")) && K.namedPal === 0, size + ": no name element in it, and nothing that reads just pixel_pal", K.forged && K.forged.kids);
  ok(K.speech >= 6 && K.names.length === 1 && K.names[0] === "rgb(255, 255, 255)|700|normal|rgb(233, 227, 211)" && K.speakers.join() === "BlockFan_42,pixel_pal", size + ": chat keeps its bold white name, upright", [K.names, K.speakers]);
  ok(K.wide, size + ": nothing makes the feed scroll sideways");
  ok(!(await page.shown("chatUnread")), size + ": open, nothing is unread");
  await page.snap("kinds-open-" + size);
  ok(real(page.errors).length === 0 && page.outside.length === 0, "clean (line kinds, " + size + ")", [page.errors, page.outside]);
  await page.close();
}

// ---------------------------------------------------------------- resting: the game server has stopped, the VM draws the map
{
  await start("owner");
  const page = await open({ width: 1280, height: 800 });
  await page.load();
  await page.waitFor("CHAT.push === 'live'", 8000);
  await page.say("before it stops");
  await page.say("as it stops");        // waits its two seconds in the queue: still there when the server stops
  await page.waitFor("CHAT.pending.some((p) => p.state === 'queued') && !CHAT.pending.some((p) => p.state === 'sending')", 6000);
  await flip("server=resting");
  await page.eval("refresh()");
  await page.waitFor("st.resting === true && CHAT.on === false", 8000);
  await sleep(300);
  ok(await page.eval("st.status === 'RUNNING'"), "the VM is still on");
  ok(await page.eval(el("chatInput") + ".disabled === true && " + el("chatSend") + ".disabled === true"), "resting: the box is off, as with a stopped server");
  ok(await page.eval("CHAT.push === 'idle' && CHAT.conn === null && CHAT.lines.length === 0"), "the connection is closed and the session's lines are gone");
  const mini = await page.eval("Array.from(document.querySelectorAll('#chatFeed .ln.failed button')).map((b) => b.textContent)");
  ok(await page.eval("document.querySelectorAll('#chatFeed .ln.failed').length === 1") && /as it stops/.test(await page.text("chatFeed")) && mini.includes("REMOVE") && !mini.includes("TRY AGAIN"), "what was waiting is NOT SENT, with no TRY AGAIN", mini);
  const asked = await page.eval(ASKED("/\\/api\\/chat|\\/__preview\\/chat\\//"));
  await sleep(4600);
  ok((await page.eval(ASKED("/\\/api\\/chat|\\/__preview\\/chat\\//"))) === asked, "and the chat asks nothing while the server rests");
  await page.eval("(() => { const b = Array.from(document.querySelectorAll('#chatFeed .minibtn')).find((b) => b.textContent === 'REMOVE'); b.focus(); b.click(); })()");
  ok((await page.eval(FOCUS)) === "chatClose" && await page.eval("document.querySelectorAll('#chatFeed .ln.failed').length === 0"), "REMOVE with the box off: the focus is on the ×", await page.eval(FOCUS));
  await page.press("chatClose"); await sleep(200);
  ok((await page.eval(FOCUS)) === "chatToggle", "closed: on OPEN", await page.eval(FOCUS));
  await page.press("chatToggle"); await sleep(200);
  ok((await page.eval(FOCUS)) === "chatClose", "the owner opens it with the server stopped (the box is off): the focus is on the ×", await page.eval(FOCUS));
  await page.press("chatClose"); await sleep(200);
  ok((await page.text("chatWho")) === "Server is asleep", "the closed bar says the server is asleep, like the title screen", await page.text("chatWho"));
  await flip("server=on");
  await page.eval("refresh()");
  await page.waitFor("CHAT.push === 'live' && " + el("chatInput") + ".disabled === false", 10000).catch(() => {});
  ok(await page.eval("CHAT.on === true && CHAT.push === 'live'"), "started again: the chat is back");
  ok(real(page.errors).length === 0 && page.outside.length === 0, "clean (resting)", [page.errors, page.outside]);
  await page.close();
}

// ---------------------------------------------------------------- moderator without a linked name
{
  await start("moderator");
  await flip("say=1");
  const page = await open({ width: 1280, height: 800 });
  await page.load();
  await page.waitFor("CHAT.lines.length === 1", 8000);
  ok(await page.eval("st.chat.read && !st.chat.send && st.chat.why === 'no_name'"), "a moderator with no linked name reads only");
  ok(!(await page.shown("chatInput")), "no message box without a linked name");
  ok(/link your account to your Minecraft name/.test(await page.text("chatStatus")) && await page.shown("chatStatus"), "told why, in the bar's one row", await page.text("chatStatus"));
  ok(!(await page.shown("chatLeft")) && !(await page.shown("chatWho")), "with no box there is nothing to count, and no world line");
  await page.snap("moderator-no-name");
  ok(real(page.errors).length === 0 && page.outside.length === 0, "clean (moderator)", [page.errors, page.outside]);
  await page.close();
}

// ---------------------------------------------------------------- a moderator with a name: the queue has room for five
{
  await start("moderator2");
  const page = await open({ width: 1280, height: 800 });
  await page.load();
  await page.waitFor("CHAT.push === 'live' && st.chat.send === true", 8000);
  const six = ["m1", "m2", "m3", "m4", "m5", "m6"];
  const leftIn = await page.burst(six.concat(["one too many"]));
  ok(leftIn === "one too many", "with five waiting, the next one is not taken: the text stays in the box", leftIn);
  ok(await page.eval("CHAT.pending.length === 6 && CHAT.pending.filter((x) => x.state === 'queued').length === 5"), "one on its way and five waiting", await page.eval("CHAT.pending.map((x) => x.state)"));
  ok((await page.text("chatStatus")) === "5 messages are waiting to send. Give them a moment.", "and the page says so", await page.text("chatStatus"));
  ok(await page.eval(el("chatSend") + ".disabled === true"), "SEND is off while the queue is full");
  await page.snap("moderator-queue-full");
  await page.waitFor(el("chatSend") + ".disabled === false", 6000);
  ok(!/waiting to send/.test(await page.text("chatStatus")), "room again: the notice goes", await page.text("chatStatus"));
  await page.waitFor(DONE + ".length === 6 && " + PENDING + ".length === 0", 20000).catch(() => {});
  const went = await page.eval(DONE);
  ok(went.length === 6 && six.every((t, i) => went[i].endsWith(" " + t)), "all six delivered in order under the moderator's name", went);
  ok(went.every((l) => l.includes("pixel_pal")), "as pixel_pal");

  // the world map is a screen like the others: the bar is on it, and the map's own Drop pin stands clear of it
  await page.press("mapBtn");
  await page.waitFor("!!document.getElementById('mmPinBtn') && " + el("mapScreen") + ".classList.contains('on')", 8000);
  ok(await page.shown("chatBar"), "the bar is on the world map");
  for (const open of [true, false]) {
    if ((await page.eval(el("chatToggle") + ".getAttribute('aria-expanded') === 'true'")) !== open) { await page.press("chatToggle"); await sleep(200); }
    const chat = await page.eval(box("chat")), pin = await page.eval(box("mmPinBtn"));
    if (!open) ok(pin.w > 0 && apart(chat, pin), "closed, the bar doesn't cover Drop pin", [chat, pin]);
    await page.snap("map-" + (open ? "open" : "closed"));
  }
  ok(apart(await page.eval(box("chat")), await page.eval("(() => { const r = document.querySelector('.mm-coords').getBoundingClientRect(); return { l: r.left, t: r.top, r: r.right, b: r.bottom, w: r.width, h: r.height }; })()")), "nor the coordinates");
  await page.press("mmDone");

  // Server settings with the panel open: a lower panel, clear of the tabs and the pane's buttons
  await page.press("chatToggle"); await page.press("ownerBtn"); await sleep(300);
  const sheet = await page.eval(box("chat"));
  ok(Math.round(sheet.h) === 360 && Math.round(sheet.w) === 760, "on a menu screen the open panel is 45% of the height", sheet);
  const lowest = await page.eval("Math.max(...Array.from(document.querySelectorAll('#ownerScreen .tabs .btn, #ownerScreen .pane.on .btn')).filter((b) => b.getClientRects().length).map((b) => b.getBoundingClientRect().bottom))");
  ok(lowest > 0 && lowest <= sheet.t, "the tabs and the pane's buttons are above it", [lowest, sheet.t]);
  await page.eval("document.querySelector('.menu-screen.on').scrollTop = 99999");
  const done = await page.eval("(() => { const r = document.querySelector('.menu-screen.on > .done').getBoundingClientRect(); return { l: r.left, t: r.top, r: r.right, b: r.bottom, w: r.width, h: r.height }; })()");
  ok(apart(sheet, done), "scrolled to the end, DONE is above the panel", [sheet, done]);
  await page.snap("settings-open");

  // more than the server takes in a minute: it says so, the queue waits, and the one row carries the server's words
  await page.burst(["m7", "m8", "m9", "m10", "m11"]);
  await page.waitFor("/in a minute\\. The rest go out in \\d+ s\\.$/.test(" + el("chatStatus") + ".textContent)", 20000).catch(() => {});
  ok(/in a minute\. The rest go out in \d+ s\.$/.test(await page.text("chatStatus")), "a rate limit is told in the same row", await page.text("chatStatus"));
  ok(await page.eval("CHAT.pending.some((x) => x.state === 'queued') && !/NOT SENT/.test(" + el("chatFeed") + ".textContent)"), "and the message waits its turn; nothing is lost");
  await page.snap("rate-limit");
  ok(real(page.errors).length === 0 && page.outside.length === 0, "clean (moderator with a name)", [page.errors, page.outside]);
  await page.close();
}

// ---------------------------------------------------------------- owner, a phone on its side
{
  await start("owner");
  await flip("say=1");
  const page = await open({ width: 844, height: 390, dpr: 2, mobile: true, touch: true });
  await page.load();
  await page.waitFor("CHAT.lines.length === 1", 8000);
  if (await page.eval(el("chatToggle") + ".getAttribute('aria-expanded') === 'true'")) await page.press("chatToggle");
  await sleep(300);
  const bar = await page.eval(box("chat"));
  for (const id of ["startBtn", "stopBtn", "ownerBtn"]) ok(apart(bar, await page.eval(box(id))), "on its side, closed: clear of #" + id, bar);
  await page.snap("landscape-closed");
  await page.press("chatToggle"); await sleep(300);
  const sheet = await page.eval(box("chat"));
  ok(apart(sheet, await page.eval(box("ownerBtn"))) && sheet.t >= 0 && sheet.h >= 250, "on its side, open: fits, below SERVER SETTINGS", sheet);
  ok(await page.shown("chatInput") && await page.shown("chatOn"), "with the message box and who is online");
  await page.snap("landscape-open");
  ok(real(page.errors).length === 0 && page.outside.length === 0, "clean (on its side)", [page.errors, page.outside]);
  await page.close();
}

// ---------------------------------------------------------------- friend, phone: who is online, and nothing of the chat
{
  await start("friend");
  await flip("say=1"); await flip("say=1");
  const page = await open({ width: 390, height: 844, dpr: 2, mobile: true, touch: true });
  await page.load();
  await page.waitFor("CHAT.ready === true", 8000);
  ok(await page.eval("st.chat && st.chat.read === false && st.chat.push === false && st.chat.send === false"), "a friend may not read the chat", await page.eval("st.chat"));
  ok(await page.shown("chatBar") && (await page.text("chatTitle")) === "ONLINE", "the bar is there, as ONLINE", await page.text("chatTitle"));
  ok(await page.eval(el("chatToggle") + ".getAttribute('aria-expanded') === 'false'"), "first visit as a friend: closed");
  ok(/ \u00b7 2 playing \u00b7 auto-off \d+ min$/.test(await page.text("chatWho")), "the bar says how many are playing and when it turns off", await page.text("chatWho"));
  ok(await page.eval("getComputedStyle(" + el("cornerStatus") + ").display === 'none'"), "the corner's online text is hidden for a friend with the bar too");
  // lines are said in the game: none reaches this page, in any form
  await flip("say=1"); await flip("say=1");
  await sleep(3200);
  ok(await page.eval("document.querySelectorAll('#chatFeed .ln, #chat .ln').length === 0 && CHAT.lines.length === 0 && CHAT.sid === ''"), "no chat line, on the page or in memory");
  ok(!(await page.shown("chatUnread")) && (await page.text("chatUnread")) === "", "no unread badge", await page.text("chatUnread"));
  ok(!/BlockFan_42:|pixel_pal:|joined the game/.test(await page.text("chat")), "no newest-line preview on the bar", await page.text("chatWho"));
  await page.snap("friend-phone-closed");
  await page.press("chatToggle"); await sleep(300);
  ok((await page.eval(FOCUS)) === "chatClose", "phone, a friend opens the window: the focus is on the ×", await page.eval(FOCUS));
  ok(!(await page.shown("chatInput")) && !(await page.shown("chatFeed")) && !(await page.shown("chatEmpty")), "open: no feed, no message box");
  ok(await page.shown("chatOn") && (await page.text("chatOnHd")) === "ONLINE \u00b7 2", "open: who is online", await page.text("chatOnHd"));
  ok(!/Up \d|uto-off|min/.test(await page.text("chatOn")), "and only that: no uptime, no auto-off sentence", await page.text("chatOn"));
  ok((await page.text("chatStatus")) === "Chat is for the owner and moderators. Sign in." && await page.shown("chatSignin"), "one line about signing in, with the button", await page.text("chatStatus"));
  ok(!(await page.shown("chatWho")) && !(await page.shown("chatLeft")), "open: no world line on the bar");
  const say = await page.eval(box("chatStatus")), sign = await page.eval(box("chatSignin")), close = await page.eval(box("chatClose"));
  ok(say.h < 40 && apart(say, sign) && apart(sign, close) && close.r <= 390 && close.w >= 44 && close.h >= 44 && close.b <= sign.t, "the sentence is readable (two lines at most); SIGN IN where it was, the × above it at the top right", [say, sign, close]);
  ok(!(await page.shown("chatToggle")), "and no CLOSE beside SIGN IN");
  const onBox = await page.eval(box("chatOn")), sheet = await page.eval(box("chat"));
  ok(onBox.w > 300 && sheet.h < 300 && Math.round(sheet.b) === 844, "a small sheet: only as tall as what it says", [onBox, sheet]);
  ok(await page.eval("document.documentElement.scrollWidth <= innerWidth && " + el("chatOn") + ".scrollWidth <= " + el("chatOn") + ".clientWidth"), "no sideways scrolling");
  await page.snap("friend-phone-open");
  await sleep(2500);
  // asked from inside the page: not one request for the chat, the adapter, the SDK or the stream
  ok((await page.eval(ASKED(ANY_CHAT))) === 0, "a friend's page made no chat request of any kind", await page.eval("performance.getEntriesByType('resource').map((e) => e.name).filter((u) => /chat/.test(u))"));
  ok(await page.eval("typeof window.ChatPush === 'undefined' && typeof window.FirebaseChat === 'undefined' && CHAT.push === 'idle' && CHAT.conn === null && CHAT.on === false && document.querySelectorAll('script[src*=\"chat-push\"], script[src*=\"chatpush\"]').length === 0"), "and nothing of push is on the page");
  // and asking by hand gets nothing either
  const ask = (method, path, body) => page.eval("fetch(" + JSON.stringify(path) + ", { method: " + JSON.stringify(method) + ", headers: { 'X-Key': " + JSON.stringify(KEY) + ", 'Content-Type': 'application/json' }" + (body ? ", body: " + JSON.stringify(JSON.stringify(body)) : "") + " }).then((x) => x.status)");
  ok((await ask("GET", "/api/chat")) === 403, "the server refuses a friend the lines");
  ok((await ask("GET", "/api/chat/token")) === 403, "and a token");
  ok((await ask("POST", "/api/chat/send", { text: "hi" })) === 403, "and a send");

  // the server stops: nobody to list
  await flip("server=off");
  await page.eval("refresh()");
  await page.waitFor(el("chatEmptyT") + ".textContent === 'NOBODY HOME'", 12000).catch(() => {});
  ok(/NOBODY HOME/.test(await page.text("chatEmptyT")) && await page.shown("chatEmpty") && !(await page.shown("chatOn")), "server off: nobody home", await page.text("chatEmptyT"));
  await page.snap("friend-phone-server-off");
  ok(real(page.errors).length === 0 && page.outside.length === 0, "clean (friend)", [page.errors, page.outside]);
  await page.close();
}

await flip("reset=1");
console.log(`${passed} passed, ${failed} failed`);
process.exit(failed ? 1 : 0);
