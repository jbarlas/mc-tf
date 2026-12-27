"use strict";
// Web chat: the bar on the bottom edge of every screen, and the panel that OPEN raises out of it.
// For the signed-in owner and moderators it shows the game's chat, joins, leaves, deaths and
// advancements of the session that is running now (the last 200 lines; nothing from earlier
// sessions) beside who is online, and lets those with a linked Minecraft name say something to
// the players. All of the chat is behind sign-in: a friend on the shared link gets the same bar
// titled ONLINE, with who is online and nothing else. For them no line is ever asked for, kept
// or drawn, and nothing of chat-push.js, the SDK or /api/chat is requested.
//
// Where the lines come from: pushed by Firestore through chat-push.js or, while that is
// unavailable, asked from this page's own server every 2 s.
// Either way every line is checked again here before it is shown, and shown with textContent.
// The server decides who may read and send (status.chat); hiding things here is for tidiness.
//
// The first half of this file is plain functions of their arguments (no page, no network), so
// tests/test_chat_page.py can run them as they are. The second half is the component.

// chat, web: somebody speaking. join, leave, death, adv: the game telling what a player did.
// sys: what the server itself announced (/say, /me, command feedback): nobody's words, so it
// carries no name at all, whatever its text looks like.
const CHAT_KINDS = ["chat", "join", "leave", "death", "adv", "web", "sys"];
const CHAT_NAME_RE = /^[A-Za-z0-9_]{3,16}$/;
const CHAT_ID_RE = /^[0-9a-f]{16}$/;
const CHAT_SID_RE = /^[a-z0-9]{8,32}$/;
const CHAT_WINDOW = 200;      // lines kept, like the server
const CHAT_TEXT_MAX = 256;    // the longest text a line may carry (a death sentence, an advancement)
const CHAT_ECHO_MS = 30000;   // a sent message that hasn't come back as a line by then was not delivered

// ---------------------------------------------------------------- lines
// One line as the page will use it, or null. Whatever handed it over (Firestore, the fallback
// route) is not trusted: only these kinds, a real player name, a short text, whole numbers.
function chatCleanLine(x) {
  if (!x || typeof x !== "object") return null;
  const k = x.k, who = x.who, n = x.n, t = x.t;
  if (typeof k !== "string" || !CHAT_KINDS.includes(k)) return null;
  // A sys line is never anybody's: one that arrives with a name is not shown at all.
  if (typeof who !== "string" || (k === "sys" ? who !== "" : !CHAT_NAME_RE.test(who))) return null;
  if (!Number.isSafeInteger(n) || n < 1 || !Number.isSafeInteger(t) || t < 0) return null;
  if (typeof x.text !== "string" || x.text.length > CHAT_TEXT_MAX) return null;
  const join = k === "join" || k === "leave";
  if (!join && !x.text.trim()) return null;   // a chat line, a death or an advancement with nothing to say
  const line = { n, t, k, who, text: join ? "" : x.text };
  if (k === "web" && typeof x.id === "string" && CHAT_ID_RE.test(x.id)) line.id = x.id;   // only web lines carry an id
  return line;
}
// A list of them: the bad ones dropped, one per number, oldest first, the newest 200.
function chatCleanLines(list) {
  const byN = new Map();
  (Array.isArray(list) ? list : []).forEach((x) => { const l = chatCleanLine(x); if (l) byN.set(l.n, l); });
  return Array.from(byN.values()).sort((a, b) => a.n - b.n).slice(-CHAT_WINDOW);
}
function chatSid(sid) { return typeof sid === "string" && CHAT_SID_RE.test(sid) ? sid : ""; }
// What is on screen after new lines arrive. `whole`: this is the entire window (a push); otherwise
// it is "what came after the last one" (a poll) and is added. A different session starts over,
// and no session ("") shows nothing.
function chatMerge(have, sid, incoming, whole) {
  sid = chatSid(sid);
  if (!sid) return { sid: "", lines: [] };
  const fresh = chatCleanLines(incoming);
  if (whole || sid !== have.sid) return { sid, lines: fresh };
  return { sid, lines: chatCleanLines(have.lines.concat(fresh)) };
}

// ---------------------------------------------------------------- who is online, as the feed says it
// The page's count of players and their names are the status answer's, and that is behind the
// game. The count (the game's status ping) by up to about 20 s: the page asks every 10 s, the
// page function keeps the server's answer 4 s, and the game refreshes its own every 5 s. The
// names (the VM agent's report) by more, 30 to 40 s: the agent reads the log every 20 s and the
// page function reads its report every 10 s. So somebody could be in the game, their join
// already in the feed, under "ONLINE · 0".
// A join or a leave that arrives in the feed is therefore taken at once, on top of the status:
//   - the name is added or taken out for as long as the status doesn't say so itself, CHAT_MOVE_KEEP
//     at the most (by the line's own time), since the names are the slow part;
//   - the count is only corrected by a leave while the status is from less than CHAT_MOVE_SETTLE
//     after the line arrived; a later one has counted it. A later one that says nobody is
//     playing is believed over a join.
const CHAT_MOVE_SETTLE = 10000, CHAT_MOVE_KEEP = 90000, CHAT_MOVE_MOST = 100;
// The joins and leaves among `lines` that are new: numbered above `top`, the newest known before.
// `at`: when it arrived here (this browser's clock, as `asked` is). `t`: the line's own time, for
// how long it is kept; never later than now (after a reconnect the missed lines arrive at once,
// each as old as it is).
function chatMoves(lines, top, now) {
  return lines.filter((l) => l.n > top && (l.k === "join" || l.k === "leave") && CHAT_NAME_RE.test(l.who))
    .map((l) => ({ name: l.who, here: l.k === "join", at: now, t: Number.isSafeInteger(l.t) && l.t > 0 && l.t < now ? l.t : now }));
}
// `s`: online (the status's count, or null), names (the status's, when this visitor may see
// them), asked (when that status was asked for, ms), now, allowed (lower-case names on the
// allowlist when this visitor is sent it, or null: a name that isn't on it is never added,
// as the status never lists one). The count and the names, with `moves` applied.
function chatOnlineNow(s, moves) {
  const names = (Array.isArray(s.names) ? s.names : []).filter((n) => typeof n === "string" && CHAT_NAME_RE.test(n));
  let n = Number.isSafeInteger(s.online) && s.online >= 0 ? s.online : null;
  const last = new Map();   // one answer a player: the newest
  (moves || []).forEach((m) => { if (s.now - m.t < CHAT_MOVE_KEEP) last.set(m.name.toLowerCase(), m); });
  last.forEach((m, key) => {
    const i = names.findIndex((x) => x.toLowerCase() === key), counted = s.asked >= m.at + CHAT_MOVE_SETTLE;
    if (m.here) { if (i < 0 && !(counted && n === 0) && (!s.allowed || s.allowed.includes(key))) names.push(m.name); }
    else if (i >= 0) { names.splice(i, 1); if (n && !counted) n -= 1; }
  });
  return { online: n === null ? null : Math.max(n, names.length), names };
}

// ---------------------------------------------------------------- unread
// What this browser remembers having read: the session and the number of the newest line seen
// while the panel was open. Kept in localStorage, so it is checked like any input.
function chatSeen(raw) {
  let v = null; try { v = JSON.parse(raw || "null"); } catch (e) { v = null; }
  if (!v || typeof v !== "object" || !chatSid(v.sid) || !Number.isSafeInteger(v.n) || v.n < 0) return { sid: "", n: 0 };
  return { sid: v.sid, n: v.n };
}
// Lines newer than that. A new session counts from its first line. What this visitor sent from
// here (`mine`: the ids the server gave those messages) is never unread.
function chatUnread(lines, seen, sid, mine) {
  const from = seen && sid && seen.sid === sid ? seen.n : 0;
  return lines.filter((l) => l.n > from && !(l.id && mine && mine.has(l.id))).length;
}
function chatUnreadText(n) { return n > 99 ? "99+" : String(n); }
// A session this browser remembers nothing about. Met when the page opens (`first`), counting
// starts at its newest line: somebody who arrives late has not missed 200 lines. A session that
// begins while the page is open counts from its first line.
function chatSeenStart(seen, sid, lines, first) {
  if (!sid || (seen && seen.sid === sid)) return seen;
  return { sid, n: first && lines.length ? lines[lines.length - 1].n : 0 };
}
// What another tab wrote: taken only when it is further along in the same session, or another session.
function chatSeenNewer(have, other) {
  if (!other.sid) return have;
  return !have || have.sid !== other.sid || other.n > have.n ? other : have;
}
// Open or closed: what was chosen last in this browser; before any choice, open for the owner
// and moderators and closed for friends.
function chatOpenAtFirst(stored, isStaff) { return stored === "1" ? true : stored === "0" ? false : !!isStaff; }

// ---------------------------------------------------------------- sending
// Messages on their way, in the order they were typed: [{ key, text, name, at, id, state }].
// `id` (16 hex characters) is made here once, when the message is queued, and goes with every
// try of it: a try whose answer was lost is made again with the same id, and the server takes
// a message with an id it has seen as the one it already has. So a message goes out once
// however often it is tried, and its line in the feed (which carries the id) is known for it.
//   queued   waiting for its turn (the server takes one message every `gap` seconds)
//   sending  asked of the server, no answer yet (one at a time)
//   sent     the server took it at `at`; it waits for the web line with its id and is then
//            dropped (the real line takes its place)
//   failed   not delivered: `why` says so, `again` whether TRY AGAIN makes sense
// The page never makes anyone wait before typing: Enter always takes the text (up to
// CHAT_QUEUE_MAX waiting), and the queue goes out at the pace the server allows.
const CHAT_QUEUE_MAX = 5;          // waiting messages, not counting the one being sent
const CHAT_GAP_SLACK_MS = 150;     // a little more than the server's gap, so its clock agrees
const CHAT_LOST_TRIES = 3;         // no answer at all this many times: the message failed
const CHAT_QUEUE_FULL = CHAT_QUEUE_MAX + " messages are waiting to send. Give them a moment.";
const CHAT_NO_ECHO = "The server didn't take that message. Players haven't seen it.";
// A sent message whose line has come back is done. One that hasn't, 30 s after the server took
// it, was not delivered (the game takes a message for 25 s at most, so by then it never will
// be: only now is it safe to offer TRY AGAIN). The clock starts when the server accepts, not
// when the message was typed: time spent in the queue doesn't count. A message that failed
// without a clear "no" (no answer, a 5xx) may have reached the server all the same, so its
// TRY AGAIN also waits those 30 s (`deadAt`). Whatever state a message is in, once its line
// is in the feed it was sent: a failed one too (the answer was lost, the message was not).
// `hold`: the feed on screen may be out of date (the tab was in the background and the lines
// since then haven't been fetched yet), so nothing is declared lost on its evidence.
function chatSettle(pending, lines, now, hold) {
  const back = new Set(lines.filter((l) => l.k === "web" && l.id).map((l) => l.id));
  const left = pending.filter((p) => !(p.id && back.has(p.id)));
  return hold ? left : left
    .map((p) => (p.state === "sent" && now - p.at >= CHAT_ECHO_MS ? Object.assign({}, p, { state: "failed", why: CHAT_NO_ECHO, again: true })
      : p.state === "failed" && p.deadAt && now >= p.deadAt ? Object.assign({}, p, { again: true, deadAt: 0 }) : p));
}
function chatQueued(pending) { return pending.filter((p) => p.state === "queued").length; }
function chatQueueFull(pending) { return chatQueued(pending) >= CHAT_QUEUE_MAX; }
// Which message goes next and in how many ms: the oldest one waiting, no sooner than `gap`
// seconds after the server accepted the one before (`lastAt`), nor before `until` (the server's
// "wait", or the pause after no answer). null: nothing to send, or one is being sent.
function chatQueueNext(pending, s) {
  if (pending.some((p) => p.state === "sending")) return null;
  const head = pending.find((p) => p.state === "queued");
  if (!head) return null;
  const own = s.lastAt ? s.lastAt + s.gap * 1000 + CHAT_GAP_SLACK_MS - s.now : 0;
  return { key: head.key, wait: Math.max(0, own, (s.until || 0) - s.now) };
}
// What the server's answer to a send means.
//   ok       taken: id, and the text and name as the server cleaned them
//   wait     429, too fast: the message keeps its place and goes again in `wait` seconds
//   refused  the server said why. `all`: it holds for every message (403 not allowed or switched
//            off, 409 the server isn't running), so the queue stops; 400 is about this one only
//   lost     no answer at all (the network, or 15 s without one): tried again shortly with the
//            same id, a few times
//   failed   an answer that says nothing useful (a 5xx)
function chatSendAnswer(status, data, message) {
  const said = data && typeof data.error === "string" && data.error ? data.error : "";
  if (status === 200) {
    return { kind: "ok", id: data && typeof data.id === "string" && CHAT_ID_RE.test(data.id) ? data.id : "",
      text: data && typeof data.text === "string" && data.text && data.text.length <= CHAT_TEXT_MAX ? data.text : "",
      name: data && typeof data.name === "string" && CHAT_NAME_RE.test(data.name) ? data.name : "" };
  }
  if (status === 429) return { kind: "wait", wait: data && Number.isSafeInteger(data.wait) ? Math.min(Math.max(data.wait, 1), 600) : 2, text: said };
  if (status === 400 || status === 403 || status === 409) return { kind: "refused", all: status !== 400, again: status !== 400, text: said || message || "The server refused that message." };
  if (!status) return { kind: "lost" };
  return { kind: "failed", text: "The server couldn't send that message." };
}
// The queue after the answer `ans` to the message `key`. Order never changes and nothing is
// dropped: a message is sent, waits again in its place, or stays in the feed as failed.
// Returns { pending, until, say }: `until` (ms) is when the next try may be made (0: by the
// gap alone); `say` is what the server said about going too fast, once that is worth telling
// (a wait longer than the gap, or the same message held back twice).
function chatQueueTake(pending, key, ans, now, gap) {
  const out = { pending, until: 0, say: "" }, at = pending.findIndex((p) => p.key === key);
  if (at < 0) return out;
  const p = pending[at], put = (x) => { out.pending = pending.slice(); out.pending[at] = Object.assign({}, p, x); };
  const fail = (why, again) => ({ state: "failed", why, again });
  const maybe = (why) => ({ state: "failed", why, again: false, deadAt: now + CHAT_ECHO_MS });   // perhaps taken after all
  if (ans.kind === "ok") put({ state: "sent", at: now, id: ans.id || p.id, text: ans.text || p.text, name: ans.name || p.name });
  else if (ans.kind === "wait") {
    const waits = (p.waits || 0) + 1;
    put({ state: "queued", waits }); out.until = now + ans.wait * 1000;
    if (ans.text && (ans.wait > gap || waits >= 2)) out.say = ans.text;
  } else if (ans.kind === "lost") {
    const tries = (p.tries || 0) + 1;
    if (tries >= CHAT_LOST_TRIES) put(maybe("No answer from the server."));
    else { put({ state: "queued", tries }); out.until = now + tries * 1500; }
  } else if (ans.kind === "failed") put(maybe(ans.text));
  else {
    put(fail(ans.text, !!ans.again));
    if (ans.all) out.pending = chatQueueFail(out.pending, ans.text);
  }
  return out;
}
// Everything not yet sent fails for one reason (the server stopped, sending was switched off).
function chatQueueFail(pending, why) {
  return pending.map((p) => (p.state === "queued" || p.state === "sending" ? Object.assign({}, p, { state: "failed", why, again: true }) : p));
}
// Under the box while the server holds the queue back: its own sentence (without its "Try again
// in N seconds", which the queue does by itself) and how long is left.
function chatHoldText(said, left) {
  const first = String(said || "").replace(/\s*Try again in .*$/, "");
  return (first ? first + " " : "") + "The rest go out in " + left + " s.";
}
function chatLeft(text, max) { return max - String(text).length; }
// How much of the bottom of the window an on-screen keyboard covers, in CSS px (0: none).
// `inner` is window.innerHeight, `vv` window.visualViewport ({height, offsetTop, scale}).
//   iOS Safari keeps the layout viewport (and with it innerHeight and everything position: fixed)
//   at full height and only shrinks the visual viewport: 844 - 508 - 0 = 336.
//   A browser that honours interactive-widget=resizes-content (Chrome on Android) shrinks the
//   layout viewport too, so innerHeight is the visual height already: 508 - 508 - 0 = 0, and
//   nothing is shifted twice.
//   offsetTop: iOS may also slide the visual viewport down the layout viewport to show the box
//   that has the focus; what it still leaves covered at the bottom is what counts.
// Not a keyboard: a page zoomed with two fingers (the visual viewport is small because it is
// magnified), and a few px of browser toolbar coming or going.
const CHAT_KB_MIN = 80;
function chatKbInset(inner, vv) {
  if (!vv || !(vv.height > 0) || (vv.scale || 1) > 1.01) return 0;
  const kb = Math.round(inner - vv.height - (vv.offsetTop || 0));
  return kb >= CHAT_KB_MIN ? kb : 0;
}
// After push failed: when to try it again. 60 s, then twice as long each time, 10 minutes at
// most; a connection that stayed up for two minutes starts the count afresh (chatPushState).
const CHAT_RECONNECT_MS = 60000, CHAT_RECONNECT_MAX_MS = 600000, CHAT_STEADY_MS = 120000;
function chatBackoff(ms) { return Math.min(Math.max(ms, 1) * 2, CHAT_RECONNECT_MAX_MS); }

// ---------------------------------------------------------------- words
function chatTime(t) {
  const d = new Date(t);
  return String(d.getHours()).padStart(2, "0") + ":" + String(d.getMinutes()).padStart(2, "0");
}
// How a line reads in the feed. Three sorts:
//   speech (chat, web): `name` is the speaker, in bold; web also wears the WEB chip.
//   an event (join, leave, death, adv): one grey sentence, class "ev"; the player's name is part
//     of the sentence, not a speaker. Joins and leaves are the game's own two sentences.
//   the server's own (sys): grey as well, with `label` "System" where a name would stand. Its
//     text is shown as it is and never taken apart: "<pixel_pal> hi" in it names nobody.
const CHAT_SYS_LABEL = "System";
function chatLineParts(l) {
  if (l.k === "chat") return { cls: "", name: l.who, label: "", text: l.text, chip: false };
  if (l.k === "web") return { cls: "web", name: l.who, label: "", text: l.text, chip: true };
  if (l.k === "sys") return { cls: "sys", name: "", label: CHAT_SYS_LABEL, text: l.text, chip: false };
  if (l.k === "join") return { cls: "ev join", name: "", label: "", text: l.who + " joined the game", chip: false };
  if (l.k === "leave") return { cls: "ev leave", name: "", label: "", text: l.who + " left the game", chip: false };
  return { cls: "ev " + l.k, name: "", label: "", text: l.who + " " + l.text, chip: false };   // death, adv: the sentence after the name
}
// The same line as one string, for the closed bar: "Name: text", "System: text", or the event's sentence.
function chatSummary(l) {
  const p = chatLineParts(l), head = p.name || p.label;
  return head ? head + ": " + p.text : p.text;
}
// The line beside CHAT in the bar. Closed, it is the newest line; open (or with nothing said yet)
// it is the world and how many are playing.
function chatWho(s) {
  if (s.status !== "RUNNING") return s.status === "TERMINATED" ? "Server is asleep" : s.status === "STOPPING" || s.status === "SUSPENDING" ? "Server is saving" : "Server is waking up";
  if (s.stale) return "Last update " + s.stale + " s ago";
  if (!s.open && s.newest) return chatSummary(s.newest);
  if (!s.ready) return "Server is starting";
  const playing = s.online == null ? "" : s.online === 0 ? "nobody playing" : s.online + " playing";
  // Closed, the panel's ONLINE part is out of sight: the bar says when the server turns itself off.
  const off = !s.open && Number.isSafeInteger(s.minutes) && s.minutes > 0 ? "auto-off " + s.minutes + " min" : "";
  return [s.world, playing, off].filter(Boolean).join(" \u00b7 ");
}
// The ONLINE part of the panel: who is playing, and nothing else (when the server turns itself
// off is on the closed bar's line). `s`: ready (the game answers), online (a count or null),
// names (the players, when this visitor may see them).
//   show: false while the game isn't up. head: "ONLINE · 2". names: checked player names.
//   count: the words in place of names ("2 playing", "Nobody playing").
function chatOnline(s) {
  if (!s.ready) return { show: false, head: "", names: [], count: "" };
  const names = (Array.isArray(s.names) ? s.names : []).filter((n) => typeof n === "string" && CHAT_NAME_RE.test(n)).slice(0, 100);
  const n = Number.isSafeInteger(s.online) && s.online >= 0 ? Math.max(s.online, names.length) : names.length || null;
  return { show: true, head: n == null ? "ONLINE" : "ONLINE \u00b7 " + n, names,
    count: names.length ? "" : n ? n + " playing" : n === 0 ? "Nobody playing" : "" };
}
// The one row at the bottom of the open panel: [dot] CHAT, then ONE thing, then "100 left" and
// CLOSE. The one thing is the most pressing of (in this order): what is wrong with what was just
// typed; the queue being full; why a message wasn't sent; that nobody is there to read one; the
// server asking for a pause; the feed being out of date; why this visitor can't send; and, when
// all is well, the name the players will see ("as [web] TamsinBee").
//   -> { text, name, bad }: `name` set means "as [web] name" instead of text. bad: shown as an error.
function chatFootLine(s) {
  const say = (text, bad) => ({ text, name: "", bad: !!bad });
  if (s.err) return say(s.err, true);
  if (s.full) return say(CHAT_QUEUE_FULL, true);
  if (s.failed) return say(s.failed, true);
  if (s.foot) return say(s.foot);
  if (s.hold) return say(s.hold);
  if (s.stale) return say("No news from the server for a moment. Still trying.");
  if (s.note) return say(s.note);
  return { text: "", name: s.name || "", bad: false };
}
// What the panel shows under the feed for this visitor. `c` is status.chat. `s`: running (the
// server is up), role, signin (the page offers Google sign-in and this visitor isn't signed in).
//   form: the message box. note: words in the panel's bottom row instead (read only).
function chatView(c, s) {
  const off = !s.running, owner = s.role === "owner";
  const name = c && typeof c.name === "string" && CHAT_NAME_RE.test(c.name) ? c.name : "";
  const v = { off, form: false, note: "", placeholder: "", foot: "", name,
    emptyT: off ? "NOBODY HOME" : "QUIET SO FAR",
    emptyS: off ? "Chat starts when the server does. Nothing from earlier sessions is kept."
      : "Chat, joins, deaths and advancements from the game show up here as they happen." };
  const why = c ? c.why : "";
  if (c && c.send) {
    v.form = true;
    v.placeholder = off ? "The server is off" : "Say something to the players\u2026";
    v.foot = off ? "There is nobody in the game to read a message." : "";
  } else if (why === "off") {
    v.note = "Sending from the web is turned off." + (owner ? " Turn it back on in Server settings > Roles." : " Reading still works.");
  } else if (why === "no_name") {
    v.note = owner ? "To send, set owner_minecraft_name to your Minecraft name in terraform.tfvars and run ./scripts/tf.sh apply."
      : "To send, the owner has to link your account to your Minecraft name (Server settings > Roles).";
  } else if (why === "not_listed") {
    const who = name ? " (" + name + ")" : "";
    v.note = owner ? "To send, your Minecraft name" + who + " has to be on the allowlist: add it in Server settings > Players."
      : "To send, your linked Minecraft name" + who + " has to be on the allowlist again. Ask the owner.";
  }
  return v;
}
// The panel for somebody who may not read the chat (a friend on the shared link): who is online,
// and nothing of the chat. `s`: running (the server is up), ready (the game answers), signin (the
// page offers Google sign-in and this visitor isn't signed in).
//   note + signin: one calm line in the bottom row with the SIGN IN button, only where signing in is possible.
//   emptyT, emptyS: in place of the online part while there is nobody to list.
function chatGuest(s) {
  return { note: s.signin ? "Chat is for the owner and moderators. Sign in." : "", signin: !!s.signin,
    emptyT: s.ready ? "" : s.running ? "STARTING" : "NOBODY HOME",
    emptyS: s.ready ? "" : s.running ? "Who is playing shows here once the game is up." : "Who is playing shows here when the server is on." };
}
// Roles tab, under a moderator's address: the Minecraft name they send as.
function chatModLine(m) {
  const name = m && typeof m.mc === "string" && CHAT_NAME_RE.test(m.mc) ? m.mc : "";
  if (!name) return { name: "", ok: false, text: "No Minecraft name: can read chat, can't send", button: "SET" };
  if (m.mc_ok === false) return { name, ok: false, text: name + ": not on the allowlist any more, can't send", button: "CHANGE" };
  return { name, ok: true, text: name, button: "CHANGE" };
}
// Roles tab, under OWNER: the name the owner sends as, or why there is none.
function chatOwnerLine(c) {
  const name = c && typeof c.name === "string" && CHAT_NAME_RE.test(c.name) ? c.name : "";
  if (!c) return "";
  if (c.why === "not_listed") return "Chat: your Minecraft name" + (name ? " (" + name + ")" : "") + " isn't on the allowlist, so you can read the chat but not send. Add it under Players.";
  if (!name) return "Chat: owner_minecraft_name isn't set in terraform.tfvars, so you can read the chat but not send.";
  return "In the game, what you send from this page shows as [web] " + name + ".";
}

// ================================================================ the component
// Everything below runs on the page: it uses app.js's st (the last status), call(), can(),
// staff(), refresh(), safeStore and the setters that only touch the page when something changed.
// The bar is its own element on <body>, above every .screen; it knows nothing of which screens exist.
const CHAT = {
  ready: false, on: false, run: 0, gen: 0, conn: null,
  guest: null,           // true: this visitor may not read the chat (the bar is ONLINE only); null: not drawn yet
  push: "idle",          // idle (not used) | connecting | live | down
  wasDown: false,        // push has failed in this run: keep asking the server until it is live
  backoff: CHAT_RECONNECT_MS, retryDue: false,   // the wait before the next try; a try that came due in a hidden tab
  since: 0, lastOk: 0, back: 0,   // when this run began / lines last arrived / the tab last came to the front (ms)
  sid: "", lines: [], pending: [], mine: new Set(), seen: null, first: true, key: 0,
  stale: false,          // back from the background without push: the feed isn't caught up yet (see chatSettle)
  lastAt: 0, until: 0, hold: "",  // pacing: when the server last took a message, its "wait" (ms), and its words about it
  err: "", jump: false, shown: "", store: null,
  fed: "", moves: [], moveTimer: 0,   // the session the feed has answered for; joins and leaves seen arriving since (chatOnlineNow)
  retryTimer: 0, steadyTimer: 0, watchTimer: 0, pollTimer: 0, sendTimer: 0, pollBusy: false, loading: null,
};
const CHAT_POLL_MS = 2000, CHAT_PUSH_GRACE_MS = 4000, CHAT_STALE_MS = 10000, CHAT_CONNECT_MS = 60000;
const CHAT_SEND_MS = 15000;   // a send with no answer by then is given up (and tried again): one stuck request doesn't hold the queue
// The first wait before push is tried again. Here (not a bare constant) so tests/browser/chat.mjs
// can shorten it instead of sitting through a minute.
const CHAT_TIMES = { reconnect: CHAT_RECONNECT_MS };
const chatEl = (id) => document.getElementById(id);
function chatStore() { return CHAT.store || (CHAT.store = safeStore(() => localStorage)); }
function chatIsOpen() { return chatOpenAtFirst(chatStore().get("mc-chat-open"), staff()); }

// Called by app.js's render() with every status. No status.chat (the feature is off): no bar, and
// the page is as it was without it. status.chat without `read` (not signed in as the owner or a
// moderator): the bar says who is online and nothing is asked, kept or shown of the chat.
// Resting: the game server has stopped and the VM is only finishing up (drawing the map, after it
// emptied or after Stop server). To the chat that is a stopped server, as it is to the title
// screen: nothing can be said, and what was waiting is marked NOT SENT without a TRY AGAIN.
const chatVm = () => (st.resting ? "TERMINATED" : st.status);
function chatRender() {
  const box = chatEl("chat"); if (!box) return;
  const c = st && st.chat && typeof st.chat === "object" ? st.chat : null;
  const had = document.body.classList.contains("has-chat");
  setCls(box, "hide", !c); setCls(document.body, "has-chat", !!c);
  if (had !== !!c && typeof layoutScene === "function") layoutScene();   // phones: the scene ends above the bar
  if (!c) { chatForget(); return; }
  if (!CHAT.ready) chatSetup();
  if (!c.read) { chatForget(); chatPaint(); return; }
  const on = chatVm() === "RUNNING";
  if (on && !CHAT.on) chatStart();
  else if (!on && CHAT.on) chatStop(false);
  // May no longer send (switched off, name unlinked): what was waiting says so instead of waiting for ever.
  if (on && !c.send && CHAT.pending.some((p) => p.state === "queued")) {
    CHAT.pending = chatQueueFail(CHAT.pending, c.why === "off" ? "Sending from the web was turned off. Players haven't seen it." : "You can't send from the web any more. Players haven't seen it.");
  }
  chatPaint(); chatPump();
}

// ---------------------------------------------------------------- data
function chatStart() {
  CHAT.on = true; CHAT.run++; CHAT.since = Date.now(); CHAT.lastOk = 0; CHAT.wasDown = false;
  CHAT.backoff = CHAT_TIMES.reconnect; CHAT.retryDue = false;
  chatConnect(); chatPoll();
}
// The server stopped: let go of everything; what was typed and not yet sent stays in the feed
// as not sent. `all`: this visitor may no longer read, so nothing stays.
function chatStop(all) {
  if (!CHAT.on && !CHAT.conn) { if (all) CHAT.pending = []; return; }
  CHAT.on = false; CHAT.run++; CHAT.gen++;
  chatClose();
  [CHAT.retryTimer, CHAT.steadyTimer, CHAT.watchTimer, CHAT.pollTimer, CHAT.sendTimer, CHAT.moveTimer].forEach(clearTimeout);
  const kept = all ? [] : chatQueueFail(CHAT.pending.filter((p) => p.state !== "sent"), "The server stopped before this went out. Players haven't seen it.");
  Object.assign(CHAT, { push: "idle", wasDown: false, retryDue: false, backoff: CHAT_TIMES.reconnect,
    sid: "", lines: [], pending: kept, err: "", hold: "", jump: false, lastAt: 0, until: 0, stale: false, fed: "", moves: [] });
}
// Not (or no longer) signed in as somebody who may read: the connection is closed, the asking
// stops, and nothing of the chat stays, in memory, on the page or in what this browser
// remembers (the "read up to here" mark). Runs with every status for such a visitor; it has
// something to do only the first time, and after a session ended.
function chatForget() {
  chatStop(true);
  CHAT.mine.clear(); CHAT.seen = null; CHAT.first = true; CHAT.shown = "";
  const feed = chatEl("chatFeed"); if (feed && feed.firstChild) feed.textContent = "";
  const input = chatEl("chatInput"); if (input && input.value) input.value = "";
  if (chatStore().get("mc-chat-seen")) chatStore().del("mc-chat-seen");
}
function chatClose() {
  const conn = CHAT.conn; CHAT.conn = null;
  if (conn) { try { conn.close(); } catch (e) { /* already gone */ } }
}
// The addresses of the two scripts that are only loaded when the chat may be read. They sit
// in the page (index.html, #chatLazy) so the server can stamp them with their version like
// every other file; nothing fetches them from there.
function chatLazySrc(which) {
  const t = chatEl("chatLazy"), a = t && t.content && t.content.querySelector('[data-lazy="' + which + '"]');
  return a ? a.getAttribute("href") || "" : "";
}
function chatLoadPush() {
  if (window.ChatPush) return Promise.resolve();
  if (CHAT.loading) return CHAT.loading;
  CHAT.loading = new Promise((ok, fail) => {
    const src = chatLazySrc("push"); if (!src) { fail(new Error("no script")); return; }
    const s = document.createElement("script"); s.src = src;
    s.onload = () => (window.ChatPush ? ok() : fail(new Error("no adapter")));
    s.onerror = () => { s.remove(); fail(new Error("not loaded")); };
    document.head.appendChild(s);
  });
  CHAT.loading.catch(() => { CHAT.loading = null; });   // tried again at the next reconnect
  return CHAT.loading;
}
// Start the push adapter: one connection for this tab, the one before it closed first. It says
// "live" or "down" by itself; saying neither for a minute counts as down.
function chatConnect() {
  const my = ++CHAT.gen;
  chatClose(); CHAT.push = "connecting"; CHAT.retryDue = false;
  [CHAT.retryTimer, CHAT.steadyTimer, CHAT.watchTimer].forEach(clearTimeout);
  CHAT.watchTimer = setTimeout(() => { if (my === CHAT.gen && CHAT.on && CHAT.push === "connecting") chatPushState("down"); }, CHAT_CONNECT_MS);
  chatLoadPush().then(() => {
    if (my !== CHAT.gen || !CHAT.on) return;
    chatClose();
    CHAT.conn = window.ChatPush.connect({
      getToken: () => call("GET", "/api/chat/token"),
      onLines: (sid, lines) => { if (my === CHAT.gen && CHAT.on) { CHAT.lastOk = Date.now(); chatTake(sid, lines, true); } },
      onState: (s) => { if (my === CHAT.gen && CHAT.on) chatPushState(s === "live" ? "live" : "down"); },
    });
  }).catch(() => { if (my === CHAT.gen && CHAT.on) chatPushState("down"); });
}
// Live: the feed is the pushed one again and the asking stops. Down, every time: the connection
// is let go, the asking starts, and another try is set for later (chatBackoff: 60 s, 2 min,
// 4 min ... 10 min; back to 60 s once a connection has stayed up for two minutes).
function chatPushState(s) {
  [CHAT.retryTimer, CHAT.steadyTimer, CHAT.watchTimer].forEach(clearTimeout);
  if (s === "live") {
    CHAT.push = "live"; CHAT.lastOk = Date.now(); CHAT.retryDue = false; CHAT.stale = false;
    CHAT.steadyTimer = setTimeout(() => { CHAT.backoff = CHAT_TIMES.reconnect; }, CHAT_STEADY_MS);
  } else {
    CHAT.push = "down"; CHAT.wasDown = true;
    CHAT.gen++; chatClose();
    const wait = CHAT.backoff; CHAT.backoff = chatBackoff(wait);
    CHAT.retryTimer = setTimeout(chatReconnect, wait);
    chatPoll();
  }
  chatPaint();
}
// Nobody is looking: the try waits until somebody is (a hidden tab asks for no tokens).
function chatReconnect() {
  if (!CHAT.on || CHAT.push !== "down") return;
  if (document.hidden) { CHAT.retryDue = true; return; }
  chatConnect();
}
// The fallback: asking this page's server for the lines after the last one, every 2 s, while
// push is not live and somebody is looking. (A first push connection gets a few seconds before
// the asking starts.)
function chatShouldPoll() {
  return CHAT.on && !document.hidden && CHAT.push !== "live" && (CHAT.wasDown || Date.now() - CHAT.since > CHAT_PUSH_GRACE_MS);
}
async function chatPoll() {
  clearTimeout(CHAT.pollTimer);
  if (!CHAT.on) return;
  let again = false;
  if (chatShouldPoll() && !CHAT.pollBusy) {
    CHAT.pollBusy = true;
    const run = CHAT.run, after = CHAT.lines.length ? CHAT.lines[CHAT.lines.length - 1].n : 0;
    try {
      const r = await call("GET", "/api/chat?after=" + after);
      if (run === CHAT.run && CHAT.push !== "live") {
        CHAT.lastOk = Date.now();
        const sid = chatSid(r && r.sid);
        // Another session than the one on screen: what came back is only "after" the old number.
        // Start over and ask for all of it.
        if (sid !== CHAT.sid && after > 0) { chatTake(sid, [], true); again = !!sid; }
        else chatTake(sid, r && r.lines, false);
      }
    } catch (e) { /* the bar says "Last update N s ago" when this keeps failing */ }
    CHAT.pollBusy = false;
    if (run !== CHAT.run) return;   // stopped (or started again) meanwhile: that run has its own timer
  }
  clearTimeout(CHAT.pollTimer);
  CHAT.pollTimer = setTimeout(chatPoll, again ? 0 : CHAT_POLL_MS);
}
function chatSeenLoad() { if (!CHAT.seen) CHAT.seen = chatSeen(chatStore().get("mc-chat-seen")); return CHAT.seen; }
function chatSeenSave(seen) { CHAT.seen = seen; chatStore().set("mc-chat-seen", JSON.stringify(seen)); }
function chatTake(sid, raw, whole) {
  const next = chatMerge({ sid: CHAT.sid, lines: CHAT.lines }, sid, raw, whole);
  // Who came and went, from the lines that are new since the feed's last answer (the first
  // answer of a session is its history: as old as the status may be, or older).
  const now = Date.now(), top = CHAT.lines.reduce((m, l) => Math.max(m, l.n), 0);
  const moved = next.sid && next.sid === CHAT.fed && next.sid === CHAT.sid ? chatMoves(next.lines, top, now) : [];
  if (next.sid !== CHAT.fed) CHAT.moves = [];
  CHAT.fed = next.sid;
  if (moved.length) {
    CHAT.moves = CHAT.moves.filter((m) => now - m.t < CHAT_MOVE_KEEP).concat(moved).slice(-CHAT_MOVE_MOST);
    // ...and the status is asked again once its count can have seen them.
    clearTimeout(CHAT.moveTimer);
    CHAT.moveTimer = setTimeout(() => { if (typeof refresh === "function") refresh(); }, CHAT_MOVE_SETTLE + 250);
  }
  CHAT.sid = next.sid; CHAT.lines = next.lines;
  if (CHAT.sid) {
    const start = chatSeenStart(chatSeenLoad(), CHAT.sid, CHAT.lines, CHAT.first);
    if (start !== CHAT.seen) chatSeenSave(start);
    CHAT.first = false;
  }
  CHAT.stale = false;   // an answer from the feed: what is on screen is what there is
  chatPaint();
}

// ---------------------------------------------------------------- sending
// Enter or SEND: the text joins the queue and the box is free again. false: not taken (nothing
// to say, too long, or five are waiting already), and the text stays in the box.
function chatSubmit(again) {
  const c = st && st.chat; if (!c || !c.send || !CHAT.on) return false;
  const input = chatEl("chatInput"), fromBox = again === undefined;
  const text = String(fromBox ? input.value : again).trim(); if (!text) return false;
  const max = c.max || 100;
  if (text.length > max) { CHAT.err = "Too long: " + max + " characters at most."; chatPaint(); return false; }
  if (chatQueueFull(CHAT.pending)) { chatPaint(); return false; }   // the line under the box says so
  const id = chatNewId(); CHAT.mine.add(id);
  CHAT.pending.push({ key: "p" + (++CHAT.key), text, name: c.name || "", at: Date.now(), id, state: "queued" });
  CHAT.err = "";
  if (fromBox) input.value = "";
  chatPaint(true); chatPump();
  return true;
}
// A message's id: 16 hex characters from the browser's random source.
function chatNewId() {
  return Array.from(crypto.getRandomValues(new Uint8Array(8)), (b) => b.toString(16).padStart(2, "0")).join("");
}
// Send the next message when its time has come; otherwise come back then.
function chatPump() {
  clearTimeout(CHAT.sendTimer);
  const c = st && st.chat; if (!c || !c.send || !CHAT.on) return;
  const gap = c.gap || 2, next = chatQueueNext(CHAT.pending, { now: Date.now(), lastAt: CHAT.lastAt, gap, until: CHAT.until });
  if (!next) return;
  if (next.wait > 0) CHAT.sendTimer = setTimeout(chatPump, next.wait);
  else chatSendOne(next.key, gap);
}
async function chatSendOne(key, gap) {
  const at = CHAT.pending.findIndex((p) => p.key === key); if (at < 0) return;
  const run = CHAT.run, text = CHAT.pending[at].text, id = CHAT.pending[at].id;
  CHAT.pending[at] = Object.assign({}, CHAT.pending[at], { state: "sending" });
  let status = 0, data = null, message = "";
  // No answer in 15 s: given up, which counts as an answer that was lost (the same id goes again).
  const stop = new AbortController(), timer = setTimeout(() => stop.abort(), CHAT_SEND_MS);
  try { data = await call("POST", "/api/chat/send", { text, id }, stop.signal); status = 200; }
  catch (e) { status = (e && e.status) || 0; data = e && e.data; message = e && e.generic === false ? e.message : ""; }
  clearTimeout(timer);
  if (run !== CHAT.run) return;   // the server stopped meanwhile: the message is already marked not sent
  const ans = chatSendAnswer(status, data, message), now = Date.now();
  const out = chatQueueTake(CHAT.pending, key, ans, now, gap);
  CHAT.pending = out.pending;
  if (ans.kind === "ok") { CHAT.lastAt = now; if (ans.id) CHAT.mine.add(ans.id); }
  if (out.until) CHAT.until = out.until;
  CHAT.hold = out.say ? chatHoldText(out.say, ans.wait) : ans.kind === "wait" ? CHAT.hold : "";
  if (ans.kind === "refused" && ans.all) refresh();   // what this visitor may do has probably changed
  chatPaint(); chatPump();
}
// TRY AGAIN, offered only on a message that is certainly not on its way any more, and only
// while it can do something (the server is up and this visitor may send): the words go to the
// back of the queue as a new message, with a new id.
function chatRetry(key) {
  const p = CHAT.pending.find((x) => x.key === key && x.state === "failed" && x.again); if (!p) return;
  const c = st && st.chat; if (!c || !c.send || !CHAT.on) return;
  if (chatQueueFull(CHAT.pending)) { chatPaint(); return; }
  CHAT.pending = CHAT.pending.filter((x) => x.key !== key);
  chatSubmit(p.text);
  chatHome();   // TRY AGAIN went with the line it was on
}
function chatDrop(key) { CHAT.pending = CHAT.pending.filter((x) => x.key !== key); chatPaint(); chatHome(); }
// Where the focus goes whenever the chat has to put it somewhere (opened or closed by hand, or
// the button that was pressed is gone with its line): the home control that can be seen. Closed,
// that is the bar's OPEN. Open, OPEN is hidden: the message box for who can type, else the ×
// (a friend's ONLINE window, no linked name, sending off, a stopped server). Never an element
// that is hidden or off, from which the focus would fall back to the page.
function chatHome() {
  const input = chatEl("chatInput"), usable = !input.disabled && input.getClientRects().length > 0;
  (!chatIsOpen() ? chatEl("chatToggle") : usable ? input : chatEl("chatClose")).focus({ preventScroll: true });
}

// ---------------------------------------------------------------- drawing
function chatChip(cls, text) { const s = document.createElement("span"); s.className = "chip " + cls; s.textContent = text; return s; }
function chatMini(text, label, run) {
  const b = document.createElement("button"); b.type = "button"; b.className = "minibtn"; b.textContent = text;
  b.setAttribute("aria-label", label); b.onclick = run; return b;
}
function chatLineEl(it) {
  const p = document.createElement("p"), time = document.createElement("time"), body = document.createElement("span");
  const failed = it.state === "failed", parts = it.parts;
  p.className = "ln" + (parts.cls ? " " + parts.cls : "") + (failed ? " failed" : it.state ? " pending" : "");
  p.dataset.k = it.key; p.dataset.s = it.sig;
  time.textContent = it.state && !failed ? "now" : chatTime(it.t);
  if (failed) body.append(chatChip("red", "NOT SENT"), " "); else if (parts.chip) body.append(chatChip("web", "WEB"), " ");
  if (parts.name) { const b = document.createElement("b"); b.textContent = parts.name; body.append(b, " "); }
  // "System", then (for a screen reader, which would run the words together) a colon nobody sees.
  if (parts.label) {
    const tag = document.createElement("span"), colon = document.createElement("span");
    tag.className = "tag"; tag.textContent = parts.label; colon.className = "offscreen"; colon.textContent = ":";
    body.append(tag, colon, " ");
  }
  body.append(parts.text);
  if (it.state === "pending") { const w = document.createElement("i"); w.className = "sending"; w.textContent = "sending\u2026"; body.append(" ", w); }
  if (failed && it.again) body.append(" ", chatMini("TRY AGAIN", "Try again: " + parts.text, () => chatRetry(it.key)));
  if (failed) body.append(" ", chatMini("REMOVE", "Remove the unsent message: " + parts.text, () => chatDrop(it.key)));
  p.append(time, body); return p;
}
// The feed holds one element per line, kept between draws: only lines that are new are made,
// only lines that are gone are removed. A message of one's own is one element from Enter until
// its line comes back (made again only if it turns into NOT SENT). It follows the newest line
// while the reader is at the bottom; a reader who scrolled up stays put and gets a small NEW
// button instead. Returns whether somebody else's line was added.
function chatAtEnd(feed) { return feed.scrollHeight - feed.scrollTop - feed.clientHeight < 24; }
function chatDrawFeed(items) {
  const feed = chatEl("chatFeed"), sig = items.map((it) => it.key + ":" + it.sig).join(" ");
  if (sig === CHAT.shown) return false;
  const have = new Map(), keep = new Map(items.map((it) => [it.key, it.sig]));
  Array.from(feed.children).forEach((el) => { if (keep.get(el.dataset.k) === el.dataset.s) have.set(el.dataset.k, el); else el.remove(); });
  let at = feed.firstChild, added = false;
  items.forEach((it) => {
    let el = have.get(it.key);
    if (!el) { el = chatLineEl(it); if (!it.own) added = true; }
    if (el === at) at = at.nextSibling; else feed.insertBefore(el, at);
  });
  CHAT.shown = sig;
  return added;
}
// The one thing the open panel's bottom row says (chatFootLine). Rebuilt only when it changes,
// so a screen reader hears each thing once.
function chatFoot(line) {
  const el = chatEl("chatStatus"), sig = JSON.stringify([line.text, line.name, line.bad]);
  if (el.dataset.sig === sig) return;
  el.dataset.sig = sig; el.textContent = ""; setCls(el, "bad", line.bad);
  if (line.text) el.textContent = line.text;
  else if (line.name) { const b = document.createElement("b"); b.textContent = "[web] " + line.name; el.append("as ", b); }
}
// ONLINE, beside the feed (above it on a phone): who is playing. With the bar on the page, the
// corner text that said this is hidden.
// The status's count and names, with the joins and leaves the feed has shown since.
function chatNow() {
  const allowed = Array.isArray(st.players) ? st.players.map((p) => String(p && p.name).toLowerCase()) : null;
  return chatOnlineNow({ online: st.online, names: st.online_players, asked: typeof stAsked === "number" ? stAsked : 0, now: Date.now(), allowed }, CHAT.moves);
}
function chatPaintOnline() {
  const now = chatNow();
  const o = chatOnline({ ready: chatVm() === "RUNNING" && !!st.ready, online: now.online, names: now.names });
  setCls(chatEl("chatOn"), "hide", !o.show);
  if (!o.show) return;
  setText(chatEl("chatOnHd"), o.head);
  const ul = chatEl("chatOnNames"), sig = o.names.join(" ");
  if (ul.dataset.sig !== sig) {
    ul.dataset.sig = sig; ul.textContent = "";
    o.names.forEach((n) => { const li = document.createElement("li"); li.textContent = n; ul.appendChild(li); });
  }
  setCls(ul, "hide", !o.names.length);
  setCls(chatEl("chatOnCount"), "hide", !o.count); setText(chatEl("chatOnCount"), o.count);
}
// The bar, the same for everybody: `guest` names it ONLINE. Closed, it carries the line about
// the world (`who`) and the unread count. Open, it is the panel's one bottom row: that line is
// not shown (the panel says who is playing), and in its place stands `line` (chatFootLine),
// with `left` ("100 left", or "") and, for a visitor who could sign in, the SIGN IN button.
function chatPaintBar(guest, open, dotCls, who, said, unread, line, left, signin) {
  const box = chatEl("chat"), panel = chatEl("chatPanel"), dot = chatEl("chatDot");
  if (CHAT.guest !== guest) {
    CHAT.guest = guest;
    setText(chatEl("chatTitle"), guest ? "ONLINE" : "CHAT");
    setAttr(box, "aria-label", guest ? "Who is online" : "Server chat and who is online");
    setCls(box, "only-on", guest);
  }
  if (dot.className !== dotCls) dot.className = dotCls;
  setText(chatEl("chatWho"), who); setCls(chatEl("chatWho"), "said", said); setCls(chatEl("chatWho"), "hide", open);
  const chip = chatEl("chatUnread");
  setCls(chip, "hide", !unread); setText(chip, unread ? chatUnreadText(unread) : "");
  setAttr(chip, "aria-label", unread + " unread");
  setCls(chatEl("chatStatus"), "hide", !open);
  if (open) chatFoot(line);
  const lf = chatEl("chatLeft");
  setCls(lf, "hide", !open || left === null);
  if (open && left !== null) { setText(lf, left + " left"); setCls(lf, "bad", left <= 0); }
  setCls(chatEl("chatSignin"), "hide", !(open && signin));
  if (open && signin) setDis(chatEl("chatSignin"), chatEl("gSignBtn").disabled);
  // Open, the way out is the × in the panel's top row (far from SEND); the bar's button is only OPEN.
  const toggle = chatEl("chatToggle");
  setCls(toggle, "hide", open); setAttr(toggle, "aria-expanded", open ? "true" : "false");
  if (panel.hidden === open) panel.hidden = !open;
  setCls(box, "open", open); setCls(document.body, "chat-open", open);
}
// START SERVER in the panel is the sign's own button, pressed for you: shown and worded as that one is.
function chatPaintStart(off) {
  const start = chatEl("startBtn"), mine = chatEl("chatStart"), canStart = off && !!start && !start.classList.contains("hide");
  setCls(mine, "hide", !canStart);
  if (canStart) { setText(mine, start.textContent); setDis(mine, start.disabled); }
}
// For a visitor who may not read the chat: who is online, and where signing in is possible, one line about it.
function chatPaintGuest() {
  const open = chatIsOpen(), running = chatVm() === "RUNNING", ready = running && !!st.ready;
  const g = chatGuest({ running, ready, signin: !!(st.signin && st.signin.state !== "ok") });
  chatPaintBar(true, open, "dot" + (ready ? " on" : ""),
    chatWho({ status: chatVm(), ready: !!st.ready, open, newest: null, stale: 0, online: chatNow().online, world: shownTitle(st), minutes: st.autostop_minutes }), false, 0,
    chatFootLine({ note: g.note }), null, g.signin);
  if (open) chatPaintOnline();
  setCls(chatEl("chatFeed"), "hide", true); setCls(chatEl("chatNew"), "hide", true);
  setCls(chatEl("chatEmpty"), "hide", ready);
  setText(chatEl("chatEmptyT"), g.emptyT); setText(chatEl("chatEmptyS"), g.emptyS);
  chatPaintStart(!running);
  setCls(chatEl("chatForm"), "hide", true);
}
function chatPaint(toEnd) {
  const c = st && st.chat; if (!c || typeof c !== "object" || !CHAT.ready) return;
  if (!c.read) { chatPaintGuest(); return; }
  const now = Date.now(), open = chatIsOpen(), on = CHAT.on, feed = chatEl("chatFeed");
  // Where the reader is, before anything on the page changes size (a new line, a longer bottom row).
  const pinned = !!toEnd || chatEl("chatPanel").hidden || chatAtEnd(feed);
  const view = chatView(c, { running: on, role: st.role });
  CHAT.pending = chatSettle(CHAT.pending, CHAT.lines, now, CHAT.stale);
  const newest = CHAT.lines.length ? CHAT.lines[CHAT.lines.length - 1] : null;
  // Read: whatever is on screen while the panel is open and the tab is looked at.
  const seen = chatSeenLoad();
  if (open && !document.hidden && newest && (seen.sid !== CHAT.sid || seen.n < newest.n)) chatSeenSave({ sid: CHAT.sid, n: newest.n });
  const unread = open ? 0 : chatUnread(CHAT.lines, CHAT.seen, CHAT.sid, CHAT.mine);
  // The message box first: it knows whether the queue is full and how many characters are left.
  setCls(chatEl("chatForm"), "hide", !view.form);
  const box = view.form ? chatPaintForm(c, view, now) : { full: false, left: null };
  // The bar. Asking every 2 s is as good as push for the dot: it is amber only when nothing has
  // been heard for a while (time with the tab in the background doesn't count).
  const quiet = on && CHAT.push !== "live" ? now - Math.max(CHAT.lastOk, CHAT.since, CHAT.back) : 0;
  const stale = quiet > CHAT_STALE_MS ? Math.floor(quiet / 1000) : 0;
  const failed = CHAT.pending.filter((p) => p.state === "failed");
  chatPaintBar(false, open, "dot" + (!on ? "" : stale || !(CHAT.push === "live" || CHAT.lastOk) ? " wait" : " on"),
    chatWho({ status: chatVm(), ready: !!st.ready, open, newest, stale, online: chatNow().online, world: shownTitle(st), minutes: st.autostop_minutes }),
    !open && !!newest && on && !stale, unread,
    chatFootLine({ err: CHAT.err, full: box.full, failed: failed.length ? failed[failed.length - 1].why || CHAT_NO_ECHO : "", foot: view.foot,
      hold: CHAT.hold, stale, note: view.note, name: view.form ? view.name : "" }),
    box.left, false);
  if (open) chatPaintOnline();
  // The feed: the session's lines, then what this visitor has sent and is waiting to see come back.
  const items = CHAT.lines.map((l) => ({ key: "n" + l.n, t: l.t, parts: chatLineParts(l), state: "", own: !!l.id && CHAT.mine.has(l.id) }))
    .concat(CHAT.pending.map((p) => ({ key: p.key, t: p.at, parts: { cls: "web", name: p.name, text: p.text, chip: true }, own: true,
      state: p.state === "failed" ? "failed" : "pending", again: !!p.again && on && !!c.send })));
  items.forEach((it) => { it.sig = it.state + (it.again ? "+" : ""); });   // what the element was built from
  const empty = !items.length;
  setCls(feed, "hide", empty); setCls(chatEl("chatEmpty"), "hide", !empty);
  setText(chatEl("chatEmptyT"), view.emptyT); setText(chatEl("chatEmptyS"), view.emptyS);
  chatPaintStart(view.off);
  if (chatDrawFeed(items) && !pinned) CHAT.jump = true;
  if (pinned) CHAT.jump = false;
  setCls(chatEl("chatNew"), "hide", !(CHAT.jump && open && !empty));
  if (pinned && feed.scrollTop !== feed.scrollHeight - feed.clientHeight) feed.scrollTop = feed.scrollHeight;
}
// The message box. Returns what the bottom row needs: whether the queue is full, and the
// characters left (null while the server is off: there is nothing to count).
function chatPaintForm(c, view, now) {
  const input = chatEl("chatInput"), send = chatEl("chatSend"), max = c.max || 100;
  setDis(input, view.off); setAttr(input, "placeholder", view.placeholder); setAttr(input, "maxlength", String(max));
  // Typing is never held up: SEND is off only with nothing to send, or with five already waiting.
  const full = !view.off && chatQueueFull(CHAT.pending), left = chatLeft(input.value, max);
  setDis(send, view.off || full || !input.value.trim() || left < 0);
  if (CHAT.hold && !(CHAT.until > now && chatQueued(CHAT.pending))) CHAT.hold = "";   // the pause is over: so is its notice
  return { full, left: view.off ? null : left };
}
function chatSetOpen(open, byHand) {
  chatStore().set("mc-chat-open", open ? "1" : "0");
  chatPaint(open);
  if (!byHand) return;
  // Opened by hand: straight into the message box for who can send, else onto the ×. Closed: back
  // on the bar's OPEN, which the paint above has just shown again.
  chatHome();
}
// A phone's keyboard covers the bottom of the window, which is where the bar and the message box
// are: while the focus is in the chat, the bar stands on top of the keyboard (--kb) and the open
// panel is no taller than what is left to see (--kb-h), so the box and the newest lines are in
// view while typing. With the keyboard gone (or the focus elsewhere: another screen's box must
// not get the bar put over it) everything is where it was. At most once a frame; a reader who
// was at the newest line still is afterwards.
function chatKeyboard() {
  CHAT.kbRaf = 0;
  const box = chatEl("chat"), feed = chatEl("chatFeed"), vv = window.visualViewport;
  const kb = box.contains(document.activeElement) ? chatKbInset(window.innerHeight, vv) : 0;
  const h = kb ? Math.round(vv.height) : 0, sig = kb + "|" + h;
  if (sig === CHAT.kb) return;
  const pinned = chatAtEnd(feed);
  CHAT.kb = sig;
  if (kb) { box.style.setProperty("--kb", kb + "px"); box.style.setProperty("--kb-h", h + "px"); }
  else { box.style.removeProperty("--kb"); box.style.removeProperty("--kb-h"); }
  setCls(box, "kb", !!kb); setCls(box, "kb-short", !!kb && h < 420);
  if (pinned) feed.scrollTop = feed.scrollHeight;
}
function chatKbSoon() { if (!CHAT.kbRaf) CHAT.kbRaf = requestAnimationFrame(chatKeyboard); }
// Once, when the bar first shows: the listeners.
function chatSetup() {
  CHAT.ready = true;
  const box = chatEl("chat"), feed = chatEl("chatFeed");
  addEventListener("resize", () => { chatPaint(); chatKbSoon(); });
  chatEl("chatToggle").onclick = () => chatSetOpen(!chatIsOpen(), true);
  chatEl("chatClose").onclick = () => chatSetOpen(false, true);
  chatEl("chatShade").onclick = () => chatSetOpen(false, true);
  // The on-screen keyboard: see chatKeyboard. (No visualViewport: nothing is listened for, nothing moves.)
  const vv = window.visualViewport;
  if (vv && vv.addEventListener) { vv.addEventListener("resize", chatKbSoon); vv.addEventListener("scroll", chatKbSoon); }
  box.addEventListener("focusin", chatKbSoon); box.addEventListener("focusout", chatKbSoon);
  chatEl("chatForm").onsubmit = (e) => { e.preventDefault(); chatSubmit(); };
  chatEl("chatInput").oninput = () => { CHAT.err = ""; chatPaint(); };
  chatEl("chatStart").onclick = () => chatEl("startBtn").click();
  chatEl("chatSignin").onclick = () => chatEl("gSignBtn").click();
  // The same G as on that button (the page has the mark once; this is a copy of it, not another file).
  const mark = chatEl("gSignBtn").querySelector(".gmark");
  if (mark) chatEl("chatSignin").prepend(mark.cloneNode(true));
  chatEl("chatNew").onclick = () => { CHAT.jump = false; feed.scrollTop = feed.scrollHeight; chatPaint(); feed.focus({ preventScroll: true }); };
  feed.onscroll = () => { if (CHAT.jump && chatAtEnd(feed)) { CHAT.jump = false; chatPaint(); } };
  // Escape closes the panel, and only the panel: a menu screen behind it stays open.
  box.addEventListener("keydown", (e) => {
    if (e.key !== "Escape" || !chatIsOpen()) return;
    e.stopPropagation(); chatSetOpen(false, true);
  });
  // Back in front: ask at once, try push again if a try came due meanwhile, carry on sending.
  document.addEventListener("visibilitychange", () => {
    // Without push nothing was fetched in the background: until the feed has answered once,
    // a message whose line may be among what was missed is not called lost.
    if (CHAT.on && CHAT.push !== "live") CHAT.stale = true;
    if (document.hidden) return;
    CHAT.back = Date.now();
    if (CHAT.retryDue) chatReconnect();
    chatPoll(); chatPaint(); chatPump();   // (for a visitor who may not read, none of these asks anything: nothing was started)
  });
  // Read in another tab of this browser: the badge goes here too.
  addEventListener("storage", (e) => {
    if (e.key !== "mc-chat-seen" || !(st && st.chat && st.chat.read)) return;
    const seen = chatSeenNewer(chatSeenLoad(), chatSeen(e.newValue));
    if (seen !== CHAT.seen) { CHAT.seen = seen; chatPaint(); }
  });
  // The clock: a sent message that never came back; "Last update 40 s ago" on the closed bar.
  setInterval(() => { if (!document.hidden && st && st.chat) chatPaint(); }, 500);
}
