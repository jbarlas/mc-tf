"use strict";
// Start page client. Talks only to this origin's /api/* with the token from the
// URL fragment (#k=...), which never reaches the server's logs. All text is set
// with textContent; nothing from the server is parsed as HTML.
// Everyone uses the same link. The owner and moderators also sign in with Google
// ("sign-in" below): the browser goes to Google and comes back, and the server
// keeps the sign-in in a cookie this script can't read. Nothing of Google's
// ever runs on this page. What the page shows follows `st.can`,
// the server's list of what this visitor may do; the server checks every
// action itself, so hiding is only for tidiness.

const S = { loc: "meadow", tod: "cycle", weather: "clear", breed: "beagle", motion: true, motionChosen: false };
// The key: from the link; or (after hideKey() below, on the way back from Google) from this
// tab's storage; or, once it has worked here, from this device's storage, so the bare address
// opens the page too. See keyKeeper in tools.js. It is never logged and never put in a query string.
const safeStore = (pick) => ({
  get: (k) => { try { return pick().getItem(k) || ""; } catch (e) { return ""; } },   // private mode: nothing kept
  set: (k, v) => { try { pick().setItem(k, v); } catch (e) { /* not kept */ } },
  del: (k) => { try { pick().removeItem(k); } catch (e) { /* nothing there */ } },
});
// The Seed map's "World map" button comes here as /#map (no key and no seed in it): the map is
// opened once the first status says this visitor may see it. Read before the key takes the fragment.
let wantMap = location.hash === "#map";
if (wantMap) { try { history.replaceState(null, "", location.pathname + location.search); } catch (e) { /* the address just keeps it */ } }
const KEYS = keyKeeper({
  link: new URLSearchParams(location.hash.slice(1)).get("k") || "",
  tab: safeStore(() => sessionStorage), device: safeStore(() => localStorage),
  setFragment: (f) => { try { history.replaceState(null, "", location.pathname + location.search + f); } catch (e) { /* the page works without it */ } },
});
let KEY = KEYS.key;
// A different link pasted into this open tab only changes the fragment, which doesn't load the
// page again by itself: do that, so the new link is the one in use.
addEventListener("hashchange", () => {
  const k = new URLSearchParams(location.hash.slice(1)).get("k") || "";
  if (k && k !== KEY) location.reload();
});
const $ = (id) => document.getElementById(id);
const NAME_RE = /^[a-z0-9][a-z0-9-]{1,31}$/;
const SEED_RE = /^(-?[0-9]{1,19}|[A-Za-z0-9_-]{1,32})$/;
const USER_RE = /^[A-Za-z0-9_]{3,16}$/;
const RUNNING = ["PROVISIONING", "STAGING", "RUNNING", "REPAIRING"];

let st = null;          // last /api/status
let stAt = 0;           // when it arrived (ms)
let stAsked = 0;        // when the last status the poll took was asked for (ms): chat.js weighs the feed's joins and leaves against it
let starting = false;   // START SERVER pressed, the server hasn't answered yet
let stopAsked = 0;      // when STOP SERVER was pressed here, until the status shows the stop (ms; 0: not waiting)
const STOP_ASK_MS = 120000;   // after this, the status is believed again even if it never showed the stop
let stGen = 0;          // bumped when Stop or Start is sent: a status poll sent before that is dropped (refresh)
let stopSlow = false;   // the stop got no clear answer (a 504, or the connection dropped): it may well be under way
const STOP_SLOW = "Stopping is taking longer than usual. The sign follows the server.";
const STOP_NOT = "The server didn't stop. Try STOP SERVER again.";
let wasRestoring = false;   // this page saw a restore running (to say when it ends)
let wasStaff = false;       // the last status said owner or moderator (to notice a removal)
let seq = null;         // the action the loading screen is following
let adopted = false;    // the start under way has had its loading screen (adoptStart): BACK keeps the title
let pollTimer = 0, selected = null, titleFor = null;
let bk = null, bkSel = null, bkTimer = 0, zipId = null;   // backups (owner)

// ---------------------------------------------------------------- API
// `signal` (optional): an AbortSignal, for a caller that gives up waiting (the chat's send).
async function call(method, path, body, signal) {
  const opts = { method, headers: { "X-Key": KEY }, cache: "no-store" };
  if (signal) opts.signal = signal;
  if (body !== undefined) { opts.headers["Content-Type"] = "application/json"; opts.body = JSON.stringify(body); }
  const r = await fetch(path, opts);
  let j = {}; try { j = await r.json(); } catch (e) { /* empty */ }
  if (!r.ok) {
    const err = new Error(j.error || (r.status === 404 ? "This link is not valid." : "Something went wrong (HTTP " + r.status + ")."));
    err.status = r.status; err.data = j; err.generic = !j.error; throw err;
  }
  return j;
}
// Errors as this visitor should read them: the server already words its own by role; a bare
// HTTP failure (or no answer at all) is technical, so only the owner gets it as it is.
const FRIEND_ERROR = "Something went wrong on our side. Try again in a minute. If it keeps happening, tell the owner.";
function errText(e) {
  if (e && e.data && typeof e.data.retry_at === "number" && /Try again after/.test(e.message)) {   // the hourly cap: their own clock
    const t = new Date(e.data.retry_at * 1000).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
    return e.message.replace(/Try again after .*$/, "Try again after " + t + ".");
  }
  return (e && e.generic === false) || can("errors.detail") ? e.message : FRIEND_ERROR;
}
function say(text, isErr) { const m = $("msgLine"); setText(m, text || ""); setCls(m, "err", isErr); }

// ---------------------------------------------------------------- only redraw on change
// The status is polled every few seconds and usually says the same thing as
// before. Nothing below touches the page unless what it would show changed:
// the setters compare first, and each list is rebuilt only when the data it is
// drawn from (changed()) differs from last time.
function setText(el, text) { if (el.textContent !== text) el.textContent = text; }
function setCls(el, name, on) { if (el.classList.contains(name) !== !!on) el.classList.toggle(name, !!on); }
function setDis(el, on) { if (el.disabled !== !!on) el.disabled = !!on; }
function setAttr(el, name, value) { if (el.getAttribute(name) !== value) el.setAttribute(name, value); }
function setWidth(el, w) { if (el.style.width !== w) el.style.width = w; }
const drawn = {};
function changed(what, inputs) {
  const sig = JSON.stringify(inputs);
  if (drawn[what] === sig) return false;
  drawn[what] = sig; return true;
}
const hourNow = () => Math.floor(Date.now() / 3600000);   // for "played today", "seen 5 min ago"

// What the title screen needs from the last status, kept for this tab so a
// reload can draw it at once instead of "LOADING...". No player names, no
// budget, no roles, nothing of the key: only what a friend sees too, plus
// which tools to show. Used only when this very page is reloaded.
const SNAP_KEYS = ["status", "ready", "world", "world_title", "running_world", "running_world_title", "budget_locked", "address", "version", "profile", "mc",
  "autostop_minutes", "online", "role", "can", "friends_can_switch", "phase", "pending", "backups", "fixed_name", "ip_address", "me"];
function reloaded() { try { return performance.getEntriesByType("navigation")[0].type === "reload"; } catch (e) { return false; } }
function saveSnap() {
  try {
    const snap = { at: Date.now() };
    SNAP_KEYS.forEach((k) => { if (st[k] !== undefined) snap[k] = st[k]; });
    if (st.signin) snap.signin = { state: st.signin.state };
    sessionStorage.setItem("mc-st", JSON.stringify(snap));
  } catch (e) { /* private mode */ }
}
function loadSnap() {
  try {
    const snap = JSON.parse(sessionStorage.getItem("mc-st") || "null");
    if (!snap || !reloaded() || typeof snap.status !== "string" || !(Date.now() - snap.at < 15 * 60000)) return null;
    return snap;
  } catch (e) { return null; }
}

async function refresh() {
  clearTimeout(pollTimer);
  const gen = stGen;
  const asked = Date.now();
  try {
    const got = await call("GET", "/api/status");
    // Sent before Stop or Start was pressed, and back after: older than what the sign shows, so dropped
    // (it would put READY and an enabled STOP back for a moment).
    if (gen === stGen) { st = got; stAt = Date.now(); stAsked = asked; KEYS.accepted(); saveSnap(); watchSignin(); render(); resumeTools(); if (seq) followSeq(); adoptStart(); }
  }
  catch (e) {
    if (e.status === 404) { badLink(); return; }   // the status route always exists: only the key can be wrong
    if (!st) unreachable();   // nothing to show yet: say so on the sign, and keep trying every few seconds
    else say(errText(e), true);
  }
  clearTimeout(pollTimer);   // one poll loop, even when an older refresh comes back after a newer one began
  pollTimer = setTimeout(refresh, !st || seq || zipId || transitional() ? 3000 : 10000);
}
// The server doesn't know this link's key (a mistyped, renewed or retired link).
// Say so plainly, forget what this tab kept, and stop asking.
function badLink() {
  const drawn = !!st; st = null;
  try { sessionStorage.removeItem("mc-st"); sessionStorage.removeItem("mc-k"); } catch (e) { /* private mode */ }
  KEYS.rejected();   // and this device forgets it, if this is the key it kept
  if (drawn) { location.reload(); return; }   // an earlier answer is on screen: start clean (st is empty after it, so this happens once)
  setText($("statusText"), "LINK NOT VALID");
  setText($("addrLine"), "This link doesn't work any more. Ask the owner for a new one.");
  showStart(false); say("");
}
// The first status didn't come back (no answer, or not from this page's server).
function unreachable() {
  setText($("statusText"), "CAN'T REACH THE PAGE");
  setText($("addrLine"), "Trying again every few seconds. If this stays, tell the owner.");
  showStart(false); say("");
}
function transitional() {
  if (stopAsked || (st.status === "RUNNING" && st.halting)) return true;   // a stop on its way: follow it closely
  // The game is down and the VM is drawing the map (after any stop, this page's too): a few minutes
  // with nothing to press but START AGAIN, so the usual 10 s is close enough to see it switch off.
  if (st.resting) return false;
  return st.status !== "TERMINATED" && !(st.status === "RUNNING" && st.ready && !st.pending && !busyPhase());
}
const busyPhase = () => st && st.phase && ["warn", "stopping", "starting"].includes(st.phase.name);
const running = () => st && RUNNING.includes(st.status);

// ---------------------------------------------------------------- title screen
// The words for each step of a stop (stopPhase in title.js). One state from the click to the
// machine being off: never ASLEEP, an address or START SERVER on the sign while it is still on.
const STOP_WORDS = {
  asking: "Asking the server to stop...",
  saving: "Saving the world. Then the map is drawn and the server switches off.",
  map: "World saved. Drawing the map, then the server switches off.",
  off: "Switching the machine off...",
};
const stopping = () => stopPhase(st, stopAsked && Date.now() - stopAsked < STOP_ASK_MS);
function plaqueState() {
  if (!st) return ["LOADING...", "Checking the server...", "off"];
  const s = st.status;
  // Start pressed (on the sign, or START AGAIN while the map is drawn): the sign says so at once.
  if (starting && (s === "TERMINATED" || st.resting)) return ["WAKING UP", "Asking the server to start...", "starting"];
  const sp = stopping();
  if (sp) return ["STOPPING...", STOP_WORDS[sp], "stopping"];
  if (s === "TERMINATED" && st.restoring) return ["RESTORING", "A backup is being put back. This takes a few minutes; Start works again after that.", "locked"];
  // (Asleep, START SERVER takes the place of this line; it shows when this visitor can't start.)
  // (Resting: the server stopped by itself and the VM is still on for a few minutes, drawing the
  // map. To a visitor that is asleep: Start wakes the server at once.)
  if (s === "TERMINATED" || st.resting) return st.budget_locked
    ? ["RESTING", can("budget.override") ? "Budget reached: closed to friends. You can override." : "This month's budget is used up. Back next month.", "locked"]
    : ["ASLEEP", st.fixed_name ? "Press Start. When this says READY, join at " + st.fixed_name + "." : "Press Start. The address appears here when it's ready.", "off"];
  if (s === "PROVISIONING" || s === "STAGING") return ["WAKING UP", "Starting the machine...", "starting"];
  if (s === "RUNNING") {
    if (st.phase && st.phase.name === "warn") return ["SWITCHING SOON", "Players are being warned in chat.", "starting"];
    if (st.phase && st.phase.name === "stopping") return ["SAVING", "Saving the world before switching...", "stopping"];
    if (st.running_world && st.running_world !== st.world && !st.agent_error) return ["SWITCHING WORLDS", "Loading " + worldTitle(st, st.world) + "...", "booting"];
    if (st.ready && !busyPhase()) return ["READY!", null, "ready"];
    return ["LOADING WORLD", null, "booting"];
  }
  // A machine state the page has no words for: the owner sees it as it is.
  return can("errors.detail") ? [s, "", "off"] : ["NOT AVAILABLE", "The server is in an unusual state. Tell the owner.", "off"];
}
// What this visitor may do, as the server's last status said (see PERMS in main.py).
function can(perm) { return !!(st && Array.isArray(st.can) && st.can.includes(perm)); }
const staff = () => !!st && (st.role === "owner" || st.role === "moderator");
// Server settings tabs: one row for up to 5, otherwise two even rows (see .tabs in app.css).
function layoutTabs() {
  const tabs = document.querySelector("#ownerScreen .tabs"); if (!tabs) return;
  const n = [...tabs.querySelectorAll(".btn")].filter((b) => !b.classList.contains("hide") && (!b.dataset.can || b.classList.contains("can"))).length;
  const cols = String(n <= 5 ? Math.max(n, 1) : Math.ceil(n / 2));
  if (tabs.style.getPropertyValue("--tab-cols") !== cols) tabs.style.setProperty("--tab-cols", cols);   // no DOM change when unchanged
}
function showStart(on) {   // the sign shows START SERVER or its line of text, never both
  setCls($("startBtn"), "hide", !on); setDis($("startBtn"), !on);
  setCls($("addrLine"), "hide", on);
}
// Phones: where the title's sign, buttons and sign-in note end, so the scene can start below them
// (scene.js, character.js and app.css read --scene-top). Measured while the title screen shows;
// kept as it is while a menu is open. Wider screens: the scene fills the window as before.
const PHONE = matchMedia("(max-width: 700px)");
let sceneTop = 0, sceneEnd = 0;
function layoutScene() {
  const title = $("titleScreen");
  let top = 0, end = 0;
  if (PHONE.matches) {
    if (!title.classList.contains("on")) return;
    let bottom = 0;
    title.querySelectorAll(".plaque, .menu-stack, #signinBox, #footLinks").forEach((el) => {
      if (el.getClientRects().length) bottom = Math.max(bottom, el.getBoundingClientRect().bottom + title.scrollTop);
    });
    // The scene ends where the closed chat bar begins (chat.css keeps every screen clear of the bar,
    // home indicator included: that is the title screen's own bottom), so the ground is not behind it.
    end = Math.max(0, Math.round(parseFloat(getComputedStyle(title).bottom) || 0));
    top = Math.max(0, Math.min(Math.round(bottom + 12), innerHeight - 200 - end));   // the scene keeps at least 200 px
  }
  if (top === sceneTop && end === sceneEnd) return;
  sceneTop = top; sceneEnd = end;
  if (top) document.documentElement.style.setProperty("--scene-top", top + "px");
  else document.documentElement.style.removeProperty("--scene-top");
  if (end) document.documentElement.style.setProperty("--scene-end", end + "px");
  else document.documentElement.style.removeProperty("--scene-end");
  dispatchEvent(new Event("scenebox"));
}
addEventListener("resize", layoutScene);
// The phone footer grows when the walk hint appears (character.js shows it once the scene is up): the scene moves down with it.
if (window.ResizeObserver) new ResizeObserver(() => layoutScene()).observe($("footLinks"));
function render() {
  const owner = st && st.role === "owner", override = can("budget.override");
  // Taken off the moderator list: still signed in, but as an account that is nobody here now
  // ("denied"). An open Server settings closes (back to the title) and the sign says why. A
  // sign-in that ran out, or SIGN OUT, is different: see watchSignin.
  if (st && wasStaff && !staff() && st.signin && st.signin.state === "denied") {
    if ($("ownerScreen").classList.contains("on")) showScreen("titleScreen");
    say("Your account isn't a moderator here any more.");
  }
  if (st) wasStaff = staff();
  // The stop this page asked for: once the status shows it (or the machine is off), the status alone
  // says what happens next, so a later Start isn't drawn as "stopping".
  // A stop with no clear answer (stopSlow) that the status never showed within STOP_ASK_MS didn't happen.
  if (stopAsked && st && (stopPhase(st, false) || st.status === "TERMINATED")) {
    stopAsked = 0;
    if (stopSlow && STOP_SLOW === $("msgLine").textContent) say("");
    stopSlow = false;
  } else if (stopAsked && Date.now() - stopAsked >= STOP_ASK_MS) {
    stopAsked = 0;
    if (stopSlow) say(STOP_NOT, true);
    stopSlow = false;
  }
  setCls(document.body, "owner", owner);
  setCls(document.body, "staff", staff());
  setCls(document.body, "can-switch", can("world.switch"));
  document.querySelectorAll("[data-can]").forEach((el) => setCls(el, "can", can(el.dataset.can)));
  // A tab this visitor can no longer use (signed out, or a moderator): back to Worlds.
  // (Not when the sign-in has just run out: then the tools screen stays as it is, behind a "sign in again" box.)
  setCls(document.body, "expired", signedOut.expired);
  const tab = document.querySelector('.tabs .btn[aria-selected="true"]');
  if (tab && tab.dataset.can && !can(tab.dataset.can) && !signedOut.expired) document.querySelector('.tabs .btn[data-tab="worlds"]').click();
  const shown = shownTitle(st);
  if (st && shown && titleFor !== shown) {
    titleFor = shown; drawTitle(shown);
    // Remembered (the world's display name only) so the next visit can draw the same title before the server answers.
    try { if (okTitle(shown)) localStorage.setItem("mc-title", shown); } catch (e) { /* private mode */ }
  }
  setTab(st);
  const [label, line, cls] = plaqueState();
  if ($("plaque").className !== "plaque st-" + cls) $("plaque").className = "plaque st-" + cls;
  setText($("statusText"), label);
  const al = $("addrLine"), withAddr = line === null && !!st.address;
  if (changed("addr", [line, cls, withAddr && st.address])) {
    al.textContent = "";
    if (withAddr) {
      al.append(cls === "ready" ? "Join at " : "Your address (works when this says READY): ");
      const code = document.createElement("code"); code.textContent = st.address; al.append(code);
      // Click or tap the address itself to copy it (same feedback as COPY ADDRESS).
      // Click or tap the address itself to copy it (there is no copy button).
      Object.assign(code, { className: "copyable", tabIndex: 0 });
      code.setAttribute("data-tip", "Click to copy"); code.setAttribute("data-tip-side", "below");   // under it: "COPIED!" flashes above
      code.setAttribute("role", "button");
      code.setAttribute("aria-label", "Copy address " + st.address);
    } else al.textContent = line || "";
  }
  // Fixed name (DuckDNS): How to join says "save the name once" instead of "copy every time".
  setCls(document.body, "has-name", st && st.fixed_name);
  setCls(document.body, "dns-on", st && st.fixed_name_set);   // a fixed name is configured: the sign reserves its taller height from the start
  paintIpFallback(withAddr);   // the backup IP only under the name it backs up, never on its own
  document.querySelectorAll(".fixedName").forEach((e) => setText(e, (st && st.fixed_name) || ""));
  // Asleep: START SERVER takes the place of the line under the status (when this visitor can start).
  // While the VM draws the map after the game stopped (stopping "map"), the sign says STOPPING and
  // Start is offered small, as START AGAIN: the game comes straight back.
  const sp = stopping(), mayStart = !st.restoring && (!st.budget_locked || override);
  const off = st && (st.status === "TERMINATED" || st.resting) && sp !== "map";
  setText($("startBtn"), starting ? "STARTING..." : override && st.budget_locked ? "START ANYWAY (OWNER)" : "START SERVER");
  showStart(off && mayStart);
  if (starting) setDis($("startBtn"), true);
  const again = sp === "map" && mayStart && !starting;   // pressed: the sign says WAKING UP instead
  setCls($("againBtn"), "hide", !again); setDis($("againBtn"), !again);
  // A restore just ended (this page saw it run): tell the owner on the sign.
  if (st.restoring) wasRestoring = true;
  else if (wasRestoring) { wasRestoring = false; if (off && owner) say("Restore finished. Press Start."); }
  setDis($("stopBtn"), !running() || !!st.resting || !!sp);   // resting: the game server has already stopped itself
  setText($("stopBtn"), sp ? "STOPPING..." : "STOP SERVER");
  // The top-right account spot: owner and moderators open their tools there; a friend who may
  // switch worlds gets WORLDS in the menu instead.
  const tools = "SERVER SETTINGS";   // owner and moderators alike
  setText($("ownerBtnText"), tools);
  if ($("ownerBtn").getAttribute("aria-label") !== tools) $("ownerBtn").setAttribute("aria-label", tools);
  setCls($("ownerBtn"), "hide", !(staff() || signedOut.expired));   // the sign-in ran out: the way back to the tools stays
  // Under HOW TO JOIN: WORLDS (a friend who may switch) and STOP SERVER (only while it runs, for who may stop).
  const worlds = !staff() && can("world.switch"), stop = can("stop") && running() && !st.resting;
  // Phone: the scene starts under these buttons, so for who may stop, STOP SERVER's row keeps its
  // space while the server is off (an invisible, disabled slot; app.css drops it on desktop).
  // Otherwise the row would appear when the server wakes and push the scene down.
  const slot = can("stop") && !stop && !worlds;
  setCls($("worldsBtn"), "hide", !worlds);
  setCls($("stopBtn"), "hide", !stop && !slot);
  setCls($("stopBtn"), "slot", slot);
  setCls($("worldsBtn").parentNode, "hide", !worlds && !stop && !slot);
  setCls($("worldsBtn").parentNode, "slot-only", slot);
  setCls($("mapBtn"), "hide", !(can("map.view") && st.map && st.map.on));
  setText($("ownerTitle"), staff() || signedOut.expired ? "SERVER SETTINGS" : "WORLDS");
  setText($("versionText"), mcLabel(st));   // from the configuration: the same asleep and running, mod loader included
  document.querySelectorAll(".mcNeed").forEach((e) => setText(e, mcStepNote(st)));
  setText($("cornerStatus"), !st ? "" : cls === "ready"
    ? (st.online === 0 ? "Nobody online · turns off after " + st.autostop_minutes + " min with nobody playing"
      : (st.online != null ? st.online + " online · " : "") + "auto-off " + st.autostop_minutes + " min after the last player leaves")
    : "");   // only while it runs: live info (nothing while asleep)
  setText($("friendsNote"), friendsNote(st && st.friends_can_switch));
  setText($("agentErr"), st && st.agent_error ? st.agent_error : "");
  if (st && st.agent_error && !seq && !$("msgLine").textContent) say(st.agent_error, true);
  if (st && st.dns_error && !st.agent_error && !seq && !$("msgLine").textContent) say(st.dns_error, true);
  setText($("profileNote"), newWorldLine(st && st.profile));
  setCls($("backupsTab"), "hide", !(can("backup.list") && st.backups));
  layoutTabs();
  // One tab (a friend who may switch worlds sees only Worlds): no tab bar under the same word as the heading.
  const tabs = Array.from(document.querySelectorAll(".tabs .btn")).filter((t) => (!t.dataset.can || can(t.dataset.can)) && !t.classList.contains("hide"));
  setCls(document.querySelector(".tabs"), "hide", tabs.length < 2);
  syncDrafts(); renderQueue(); renderOnline(); renderWorlds(); renderMapSet(); renderPlayers(); renderBudget(); renderActivity(); renderRoles(); renderSignin(); chatRender(); paintZip(); followZip();
  layoutScene();
  if (wantMap && st) { wantMap = false; const b = $("mapBtn"); if (!b.classList.contains("hide") && !b.disabled && !$("mapScreen").classList.contains("on")) b.click(); }
  document.dispatchEvent(new Event("mcstatus"));   // map.js: players move, the map may have been redrawn
}
// Roles (owner): the moderators, from terraform.tfvars (TFVARS, removed only there) or added
// here (X removes, after asking). Every change is checked again on the server.
function renderRoles() {
  const mods = (st && Array.isArray(st.moderators)) ? st.moderators : [];
  const changes = (st && Array.isArray(st.role_changes)) ? st.role_changes : [];
  if (changed("roleChanges", changes)) {
    const ul = $("roleChanges"); ul.textContent = "";
    changes.forEach((c) => {
      const li = document.createElement("li"); li.className = "player act";
      const n = document.createElement("span"); n.className = "pn"; n.textContent = c.email;
      const badge = document.createElement("span"); badge.className = "badge" + (c.op === "remove" ? " gone" : ""); badge.textContent = c.op === "add" ? "ADDED" : "REMOVED";
      const m = document.createElement("span"); m.className = "pm"; m.textContent = new Date(c.at * 1000).toLocaleString();
      li.append(document.createElement("span"), n, badge, m); ul.appendChild(li);
    });
    if (!changes.length) { const li = document.createElement("li"); li.className = "small empty"; li.textContent = "No changes made on this page yet."; ul.appendChild(li); }
  }
  // Web chat (only when the feature is on): the name the owner sends as, the switch that stops
  // sending for everyone, and under each moderator the Minecraft name linked to the account.
  const chat = st && st.chat && typeof st.chat === "object" ? st.chat : null;
  setCls($("rolesChat"), "hide", !chat); setCls($("canChat"), "hide", !chat);
  if (chat) {
    setText($("chatOwnerName"), chatOwnerLine(chat));
    setCls($("chatOwnerName"), "warn", !(chat.name && chat.why !== "not_listed"));
    setAttr($("chatOnBtn"), "aria-pressed", chat.off ? "false" : "true"); setAttr($("chatOffBtn"), "aria-pressed", chat.off ? "true" : "false");
  }
  if (!changed("roles", [mods, can("roles.manage"), st && st.max_moderators, !!chat])) return;
  const ul = $("modList"); ul.textContent = ""; askBox = null;
  setCls($("tfvarsNote"), "hide", !mods.some((m) => m.tfvars));
  mods.forEach((m) => {
    const li = document.createElement("li"); li.className = "player mod";
    const n = document.createElement("span"); n.className = "pn"; n.textContent = m.email;
    li.append(n);
    if (m.tfvars) { const b = document.createElement("span"); b.className = "badge legacy"; b.textContent = "TFVARS"; b.setAttribute("data-tip", TFVARS_TIP); li.append(b); }
    else if (can("roles.manage")) {
      const x = document.createElement("button"); x.className = "btn stop"; x.type = "button"; x.textContent = "X";
      x.setAttribute("aria-label", "Remove moderator " + m.email);
      x.onclick = () => askPlayer(li, x, m.email + " stops being a moderator at once. Remove?", "REMOVE", "stop", () => roleAction("remove", m.email));
      li.append(x);
    }
    if (chat) {
      const v = chatModLine(m), line = document.createElement("span"), words = document.createElement("span");
      line.className = "mcline" + (v.ok ? "" : v.name ? " bad" : " none"); words.textContent = v.text; line.append(words);
      if (can("roles.manage")) {
        const b = document.createElement("button"); b.className = "minibtn"; b.type = "button"; b.textContent = v.button;
        b.setAttribute("aria-label", (v.name ? "Change the Minecraft name of " : "Set the Minecraft name of ") + m.email);
        b.onclick = () => askName(li, b, m.email, v.name);
        line.append(b);
      }
      li.append(line);
    }
    ul.appendChild(li);
  });
  const full = st && st.max_moderators && mods.length >= st.max_moderators;
  $("modNote").textContent = !mods.length ? "No moderators yet." : full ? "That's the most there can be (" + st.max_moderators + "). Remove one to add another." : "";
}
async function roleAction(action, email) {
  $("modErr").textContent = ""; $("modToast").textContent = "";
  try { st = await call("POST", "/api/roles", { action, email }); render(); $("modToast").textContent = st.message || "Done."; return true; }
  catch (e) { $("modErr").textContent = errText(e); return false; }
}
// A moderator's account gets its Minecraft name from the owner (the name they send chat as): a
// one-line form right under that moderator, like the questions in Players. The server checks the
// name (on the allowlist, not somebody else's) and its refusal shows under the box. Empty unlinks.
function askName(li, from, email, name) {
  closeAsk();
  const box = document.createElement("li"); box.className = "warnbox calm on ask linkname";
  const form = document.createElement("form"); form.noValidate = true;
  const label = document.createElement("label"); label.className = "field";
  const cap = document.createElement("span"); cap.textContent = "MINECRAFT NAME";
  const inp = document.createElement("input"); inp.className = "inp"; inp.maxLength = 16; inp.value = name;
  inp.autocomplete = "off"; inp.spellcheck = false; inp.setAttribute("autocapitalize", "none");
  const err = document.createElement("p"); err.className = "err"; err.setAttribute("role", "alert");
  const hint = document.createElement("p"); hint.className = "small"; hint.textContent = "The name " + email + " plays as. It has to be on the allowlist (Players). Leave it empty to unlink.";
  const row = document.createElement("div"); row.className = "row-actions";
  const ok = document.createElement("button"); ok.type = "submit"; ok.className = "btn go"; ok.textContent = "SAVE";
  const no = document.createElement("button"); no.type = "button"; no.className = "btn"; no.textContent = "CANCEL";
  no.onclick = () => { closeAsk(); from.focus({ preventScroll: true }); };
  form.onsubmit = async (e) => {
    e.preventDefault();
    const v = inp.value.trim();
    if (v && !USER_RE.test(v)) { err.textContent = "Usernames are 3-16 letters, digits or _."; return; }
    ok.disabled = true; err.textContent = ""; $("modErr").textContent = ""; $("modToast").textContent = "";
    try {
      st = await call("POST", "/api/roles", { action: "link", email, name: v });
      closeAsk(); render(); $("modToast").textContent = st.message || "Saved.";
    } catch (x) { ok.disabled = false; err.textContent = errText(x); }
  };
  box.onkeydown = (e) => { if (e.key === "Escape") { e.stopPropagation(); no.click(); } };   // closes the form, not the whole screen
  label.append(cap, inp); row.append(ok, no); form.append(label, err, hint, row); box.append(form);
  li.after(box); askBox = box;
  inp.focus(); inp.select();
}
// The owner's switch: nobody sends from the page while it is off (reading stays).
async function chatSwitch(off) {
  $("chatOffErr").textContent = "";
  try { st = await call("POST", "/api/chat/off", { off }); render(); }
  catch (e) { $("chatOffErr").textContent = errText(e); }
}
$("chatOnBtn").onclick = () => chatSwitch(false);
$("chatOffBtn").onclick = () => chatSwitch(true);
// The same rule as the server's (clean_email in main.py): a plain address, up to 254 characters.
const EMAIL_RE = /^[a-z0-9._%+-]{1,64}@[a-z0-9-]{1,63}(\.[a-z0-9-]{1,63}){0,8}\.[a-z]{2,24}$/;
$("modForm").onsubmit = async (e) => {
  e.preventDefault();
  const email = $("modEmail").value.trim().toLowerCase();
  $("modErr").textContent = ""; $("modToast").textContent = "";
  if (email.length > 254 || !EMAIL_RE.test(email) || email.includes("..")) { $("modErr").textContent = "That doesn't look like an e-mail address."; return; }
  if (await roleAction("add", email)) $("modEmail").value = "";
};

// ---------------------------------------------------------------- sign-in
// The server adds `signin` to its answers when Google sign-in is set up. There
// is one small button for it in the top-right corner; until its state is "ok" the
// visitor is a friend. The account is checked on the server, on every request,
// and it alone decides the role: owner, moderator, or (anyone else) friend.
const SIGNIN_TEXT = {
  invalid: SIGNED_OUT_TEXT,
  denied: "That Google account isn't an owner or moderator of this server. You can keep using the page as a friend, or sign in with another account.",
  error: "Couldn't check the sign-in with Google just now. Try again in a minute.",
};
// Before the browser leaves for Google: take the key out of the address bar,
// so it can't travel anywhere as part of this page's URL, and keep it for this
// tab (sessionStorage), because the way back from Google lands on the bare
// page address. Returns false if the URL still shows it or it couldn't be
// kept; then the browser is not sent anywhere.
function hideKey() {
  try { sessionStorage.setItem("mc-k", KEY); if (sessionStorage.getItem("mc-k") !== KEY) return false; } catch (e) { return false; }
  try { history.replaceState(null, "", location.pathname); } catch (e) { /* checked below */ }
  return location.hash === "" && location.search === "" && !location.href.includes(KEY);
}
// A Google sign-in lasts about an hour, and the page can't renew it without the visitor (that
// takes a trip to Google). So when it runs out mid-session the tools don't just vanish: the
// sign says so, the tools button stays, and an open tools screen stays open behind a
// "sign in again" box. After signing in the page reopens the tools on the tab they were on.
let signedOut = { staff: false, expired: false };
let signingOut = false;   // SIGN OUT was pressed: until the server agrees, nothing here is "running out"
function watchSignin() {
  const before = signedOut.expired;
  if (signingOut) { signedOut = { staff: false, expired: false }; if (!staff()) signingOut = false; }
  else signedOut = signinWatch(signedOut, st);
  if (signedOut.expired && !before && !seq) say(SIGNED_OUT_TEXT, true);
  if (before && !signedOut.expired && $("msgLine").textContent === SIGNED_OUT_TEXT) say("");   // signed in again: the notice goes
}
function keepPlace() {   // on the way to Google: which tools tab was open (nothing else, and only for this tab)
  try {
    const tab = document.querySelector('.tabs .btn[aria-selected="true"]');
    if ($("ownerScreen").classList.contains("on") && tab) sessionStorage.setItem("mc-back", tab.dataset.tab); else sessionStorage.removeItem("mc-back");
  } catch (e) { /* private mode */ }
}
function resumeTools() {   // back from Google and signed in: reopen the tools where they were
  let tab = ""; try { tab = sessionStorage.getItem("mc-back") || ""; sessionStorage.removeItem("mc-back"); } catch (e) { return; }
  if (!tab || !staff()) return;
  const btn = Array.from(document.querySelectorAll(".tabs .btn")).find((b) => b.dataset.tab === tab && (!b.dataset.can || can(b.dataset.can)) && !b.classList.contains("hide"));
  openScreen("ownerScreen"); if (btn) { btn.click(); btn.focus({ preventScroll: true }); }
}
const GOOGLE_SIGNIN = "https://accounts.google.com/o/oauth2/v2/auth?";
let signinErr = "";
async function goSignin() {
  const btn = $("gSignBtn"); btn.disabled = true; signinErr = "";
  try {
    const r = await call("POST", "/api/signin/start", {});
    // Only ever Google's own sign-in address, and never with the key in it.
    if (typeof r.url !== "string" || !r.url.startsWith(GOOGLE_SIGNIN) || r.url.includes(KEY)) throw new Error("Bad sign-in address.");
    if (!hideKey()) throw new Error("This browser won't keep the link while you sign in (private mode?). Open the link in a normal window.");
    keepPlace();
    location.assign(r.url);
    return;   // leaving the page
  } catch (e) { signinErr = e.message; }
  btn.disabled = false; renderSignin();
}
function renderSignin() {
  const si = st && st.signin;
  const open = !!si && si.state !== "ok";
  setCls($("gSignBtn"), "hide", !open);
  setCls($("signOutBtn"), "hide", !(si && si.state === "ok"));
  // The box only appears when there is something to say; a visitor who never signed in sees just the button.
  const text = open ? signinErr || SIGNIN_TEXT[si.state] || "" : "";
  setText($("expiredErr"), open ? signinErr : "");
  setDis($("expiredSignin"), $("gSignBtn").disabled);
  setCls($("signinBox"), "hide", !text);
  if (!text) return;
  // Signed in at Google, but as nobody here (or the hour is up): let them drop that sign-in from this browser.
  setCls($("forgetBtn"), "hide", si.state !== "denied" && si.state !== "invalid");
  setText($("signinNote"), text);
}
$("gSignBtn").onclick = goSignin;
$("expiredSignin").onclick = () => $("gSignBtn").click();   // the same one press, from inside the tools screen
$("forgetBtn").onclick = async () => {
  try { await call("POST", "/api/signout", {}); } catch (e) { signinErr = e.message; }
  refresh();
};
$("signOutBtn").onclick = async () => {
  // On purpose: nothing to explain. (A status answer from before the sign-out can still arrive; signingOut covers it.)
  signedOut = { staff: false, expired: false }; signingOut = true;
  if ($("msgLine").textContent === SIGNED_OUT_TEXT) say("");
  try { await call("POST", "/api/signout", {}); } catch (e) { signingOut = false; say(e.message, true); }
  closeScreen(); refresh();
};

// ---------------------------------------------------------------- loading screen
// Steps come from the server's real state: config saved and picked up by the
// VM agent (pending), the chat countdown and save (phase), the VM booting
// (status) and the Minecraft status ping (ready).
const STEP_TEXT = {
  save: ["Saving settings...", "Writing your choice to the server"],
  warn: ["Warning players...", "Telling everyone in chat"],
  stop: ["Saving the world...", "Save & stop, then restart"],
  wake: ["Waking up...", "Starting the machine"],
  gen:  ["Generating world...", "Building the first chunks"],
  load: ["Loading terrain...", "Minecraft is starting"],
  ready: ["Ready!", "Answering pings"],
};
function showScreen(id) {
  document.querySelectorAll(".screen").forEach((s) => s.classList.toggle("on", s.id === id));
  if (id === "titleScreen") layoutScene();
  const loading = id === "loadingScreen";
  if (document.body.classList.contains("loading") !== loading) { document.body.classList.toggle("loading", loading); restartLoop(); }
}
function beginSeq(kind, world, generate, title) {
  const wasRunning = running(), online = st && st.ready ? (st.online || 0) : 0;
  let steps;
  if (kind === "start") steps = ["wake", "load", "ready"];
  else if (wasRunning) steps = ["save", ...(online > 0 ? ["warn"] : []), "stop", generate ? "gen" : "load", "ready"];
  else steps = ["save", "wake", generate ? "gen" : "load", "ready"];
  seq = { kind, steps, at: 0, world, title: title || worldTitle(st, world), began: Date.now(), error: null };
  $("loadErr").textContent = ""; $("loadErr").classList.add("hide");
  ["pbar", "loadStep", "loadDetail"].forEach((id) => $(id).classList.remove("hide"));
  backButton(HIDE_WHY[kind] || "Back to the title screen. It keeps going in the background.");
  showScreen("loadingScreen"); paintSeq();
  $("loadBack").focus({ preventScroll: true });   // the button that opened it is hidden now
}
// A start this page didn't press (a reload while it starts, another tab or device): the loading
// screen opens for it once, from the title screen, as for a start pressed here; its timer counts
// from the VM's own boot report when there is one. BACK returns to the title and it stays there.
// It opens again only once the server has settled (up and ready, or off): a status that flips for a
// moment mid-boot can't undo BACK, and a Stop pressed here is never followed by a loading screen.
function adoptStart() {
  if (seq || starting || stopAsked) { adopted = true; return; }
  if (!startUnderWay(st)) {
    if (st && (st.status === "TERMINATED" || (st.status === "RUNNING" && st.ready))) adopted = false;
    return;
  }
  if (adopted || !$("titleScreen").classList.contains("on")) return;
  adopted = true;
  beginSeq("start", st.world, false);
  const el = st.boot && Number.isFinite(st.boot.elapsed) ? st.boot.elapsed : 0;
  if (el > 0) seq.began = Date.now() - Math.min(el, 900) * 1000;
  followSeq();
}
function seqDone() {
  const s = st;
  if (!(s.status === "RUNNING" && s.ready && !busyPhase())) return false;
  // A plain start is done when Minecraft answers. A switch or new world is
  // done when the VM agent reports that world running.
  return seq.kind === "start" || (s.agent && !s.pending && s.running_world === seq.world);
}
function stepNow() {
  const s = st;
  if (seqDone()) return "ready";
  if (s.pending) return "save";
  if (s.phase && s.phase.name === "warn") return "warn";
  if (s.phase && s.phase.name === "stopping") return "stop";
  if (["PROVISIONING", "STAGING", "TERMINATED"].includes(s.status)) return "wake";
  if (s.status === "RUNNING") return seq.steps.includes("gen") ? "gen" : "load";
  return null;
}
function followSeq() {
  if (seq.error) return;
  if (seq.kind !== "start" && st.agent && !st.pending && st.phase && st.phase.name === "error" && st.running_world !== seq.world) {
    failSeq(st.agent_error ? st.agent_error : can("errors.detail") ? "The server couldn't switch worlds. Check the VM's mc-agent log." : FRIEND_ERROR);
    paintSeq(); return;
  }
  const k = stepNow(), idx = seq.steps.indexOf(k);
  if (idx > seq.at) seq.at = idx;
  if (k === "ready") {
    seq = null; render(); showScreen("titleScreen");
    say("Ready! Tap the address to copy it, then join."); const a = $("addrLine").querySelector(".copyable"); if (a) a.focus({ preventScroll: true });
    return;
  }
  if (st.status === "TERMINATED" && seq.at > seq.steps.indexOf("wake") && Date.now() - seq.began > 60000) {
    failSeq(can("errors.detail") ? "The server stopped while loading. Check the logs (Server settings, Logs), then try again."
      : "The server stopped while it was loading. Try Start once more; if it happens again, tell the owner.");
  } else if (Date.now() - seq.began > 20 * 60000) {
    failSeq("This is taking much longer than usual. The server may still finish; check back in a few minutes.");
  }
  paintSeq();
}
// ---- the one small line under the bar: which sub-step, how long so far, how long left
// (progress.js works it out from st.boot: fixed milestone codes and seconds from the VM).
const STARTUP_STEPS = ["wake", "load", "gen"];
function usualRemembered() { try { return JSON.parse(localStorage.getItem("mc-boot-usual") || "null"); } catch (e) { return null; } }
function seqFine() {
  if (!seq || seq.error || !st || !STARTUP_STEPS.includes(seq.steps[seq.at])) return null;
  const now = Date.now(), sinceClick = (now - seq.began) / 1000;
  // Only a report about THIS start. The server already drops reports from before the machine's
  // last boot; after a world switch the report must also have begun after the button was pressed
  // (until the VM sends the new one, st.boot still describes the start before it).
  const boot = st.boot && (seq.kind === "start" || st.boot.elapsed <= sinceClick + 5) ? st.boot : null;
  if (boot) {
    seq.sawBoot = true;
    const usual = Object.keys(boot.typ || {}).length ? JSON.stringify(boot.typ) : "";
    if (usual && usual !== seq.usualSaved) {   // once per start, not on every repaint
      seq.usualSaved = usual;
      try { localStorage.setItem("mc-boot-usual", usual); } catch (e) { /* private mode */ }
    }
  }
  // A VM that reports no progress (an older agent): keep the plain steps.
  if (!boot && !seq.sawBoot && st.status === "RUNNING" && sinceClick > 150) return null;
  if (!seq.fineSince) seq.fineSince = now;
  return bootView({ boot, typ: usualRemembered(), running: st.status === "RUNNING", ready: !!st.ready,
    sinceClick: (now - seq.fineSince) / 1000, sincePoll: (now - stAt) / 1000,
    from: seq.steps.includes("wake") ? "wake" : "files", gen: seq.steps.includes("gen") });
}
function paintDetail(fine) {
  // One line, updated in place; it keeps its height even when empty (visibility, not display),
  // so nothing under the bar changes size and the bar never moves.
  setCls($("loadDetail"), "ghost", !fine);
  if (fine) setText($("loadNow"), bootLine(fine, (Date.now() - seq.began) / 1000));
}
setInterval(() => { if (seq && !seq.error && $("loadingScreen").classList.contains("on")) paintSeq(); }, 1000);
function paintSeq() {
  if (!seq || seq.error) return;   // failSeq() has drawn the failure
  const k = seq.steps[seq.at], [t, sub] = STEP_TEXT[k], n = seq.steps.length, fine = seqFine();
  let pct = (seq.at + 0.5) / n * 100;
  if (fine) {   // the start-up steps share the rest of the bar, filled by real milestones
    const base = seq.steps.findIndex((x) => STARTUP_STEPS.includes(x)) / n;
    pct = Math.min(99, (base + fine.frac * (1 - base)) * 100);
  }
  pct = seq.pct = Math.round(Math.max(seq.pct || 0, pct));   // never backwards
  paintDetail(fine);
  $("loadTitle").textContent = t;
  $("loadSub").textContent = k === "load" ? "Minecraft is starting " + seq.title : k === "gen" ? sub + " of " + seq.title : sub;
  $("pfill").style.width = pct + "%";
  $("pbar").setAttribute("aria-valuenow", String(pct));
  $("loadStep").textContent = "Step " + (seq.at + 1) + " of " + seq.steps.length;
  // No address here: it only works once the server is READY, and then this screen closes and the
  // sign on the title shows it (tap to copy).
  const warn = k === "warn" && st && st.phase && st.phase.name === "warn";
  $("chatLine").classList.toggle("hide", !warn);
  if (warn) $("chatLine").textContent = "[Server] Switching to " + seq.title + " in " + (st.phase.seconds || 0) + " seconds";
}
// It didn't work: say so in the heading, drop the bar and the step count (nothing is in
// progress any more), and the one button just goes BACK.
const FAIL_TITLE = { start: "Couldn't start", switch: "Couldn't switch worlds", create: "Couldn't create the world" };
function failSeq(msg) {
  if (!seq) return;
  seq.error = msg; $("loadErr").textContent = msg; $("loadErr").classList.remove("hide");
  $("loadTitle").textContent = FAIL_TITLE[seq.kind] || "That didn't work"; $("loadSub").textContent = "";
  ["pbar", "loadStep", "loadDetail", "chatLine"].forEach((id) => $(id).classList.add("hide"));
  backButton("Back to the title screen");
}
const TFVARS_TIP = "Set in terraform.tfvars: remove it there";
// The button just says BACK; leaving doesn't cancel anything, and its tooltip and label say so.
// (A touch screen has no tooltips: there the part after "Back to the title screen." is a line under the button.)
const HIDE_WHY = { start: "Back to the title screen. The server keeps starting." };
function backButton(why) {
  const b = $("loadBack");
  setText(b, "BACK"); b.setAttribute("data-tip", why); b.setAttribute("aria-label", why);
  setText($("loadBackNote"), why.replace(/^Back to the title screen\.? ?/, ""));
}
$("loadBack").onclick = () => { seq = null; showScreen("titleScreen"); refresh(); };

async function act(kind, world, generate, path, body, title) {
  beginSeq(kind, world, generate, title);
  try { st = await call("POST", path, body); stAt = Date.now(); render(); followSeq(); }
  catch (e) { failSeq(errText(e)); }
  refresh();
}
// START SERVER: the loading screen opens only once the server has said yes. A refusal (just
// switched on, too many starts this hour, budget, a restore) stays on the title, on the sign.
async function startServer() {
  if (!st || starting) return;   // no status yet: nothing to start (the button is hidden then anyway)
  starting = true; stopAsked = 0; stopSlow = false; stGen++; say("");
  render();   // at once: WAKING UP on the sign, STARTING... on the button
  setText($("startBtn"), "STARTING..."); setDis($("startBtn"), true);
  let answer = null;
  try { answer = await call("POST", "/api/start"); }
  catch (e) { say(errText(e), true); }
  starting = false;
  if (answer) { st = answer; stAt = Date.now(); beginSeq("start", st.world, false); render(); followSeq(); }
  else render();
  refresh();
}
$("startBtn").onclick = startServer;
// The game stopped and the VM is still drawing the map: Start brings the game straight back.
$("againBtn").onclick = startServer;
// STOP SERVER: the sign says STOPPING at once (before the server has answered, which can take a few
// seconds), then follows the real steps as the status shows them (see STOP_WORDS). If the request
// fails, the sign goes back to what it was and says why.
async function doStop() {
  stopAsked = Date.now(); stopSlow = false; stGen++; say("");
  render();
  try { st = await call("POST", "/api/stop"); stAt = Date.now(); render(); }
  catch (e) {
    // No clear answer (stopUnsure): the stop may have begun, so the sign stays STOPPING and follows the status.
    if (stopUnsure(e)) { stopSlow = true; say(STOP_SLOW); }
    else { stopAsked = 0; render(); say("The server didn't stop: " + errText(e), true); }
  }
  refresh();
}
// How many people a stop, a switch or a new world would disconnect right now.
const onlineNow = () => (st && st.status === "RUNNING" && st.ready ? (st.online || 0) : 0);
// Stop asks first when someone is playing (its own small screen, so the title screen's layout is untouched).
$("stopBtn").onclick = () => {
  const n = onlineNow();
  if (!n) { doStop(); return; }
  setText($("confirmText"), stopWarning(n));
  openScreen("confirmScreen"); $("confirmNo").focus({ preventScroll: true });   // the safe answer has the focus
};
$("confirmYes").onclick = () => { closeScreen(); doStop(); };
$("confirmNo").onclick = () => closeScreen();

// ---------------------------------------------------------------- copy
function fallbackCopy(text) {
  const ta = document.createElement("textarea");
  ta.value = text; ta.setAttribute("readonly", ""); ta.className = "offscreen";
  document.body.appendChild(ta); ta.select();
  let ok = false; try { ok = document.execCommand("copy"); } catch (e) { ok = false; }
  document.body.removeChild(ta); return ok;
}
async function copyText(text) {
  if (navigator.clipboard && window.isSecureContext) { try { await navigator.clipboard.writeText(text); return true; } catch (e) { /* fall back */ } }
  return fallbackCopy(text);
}
// The raw-IP fallback row on the title plaque: see ipFallback() in title.js.
function paintIpFallback(withAddr) {
  const ip = withAddr ? ipFallback(st) : "", row = ipFallbackRow(st);
  document.querySelectorAll(".ipfb").forEach((p) => {
    const want = row;
    if (p.hidden !== !want) p.hidden = !want;
    setCls(p, "empty", !ip);   // keeps its height, shows nothing
    const t = p.querySelector(".ipfbText");
    setText(t, ip);
    if (t.getAttribute("aria-label") !== "Copy backup address " + ip) t.setAttribute("aria-label", "Copy backup address " + ip);
    if (t.tabIndex !== (ip ? 0 : -1)) t.tabIndex = ip ? 0 : -1;   // no DOM change on an unchanged poll
    setDis(p.querySelector(".infobtn"), !ip);
    if (!ip) closeIpTip(p);
  });
}
function copyButton(btn, label, what) {
  btn.onclick = async () => {
    const text = what ? what() : st && st.address;
    if (!text) return;
    const ok = await copyText(text);
    btn.textContent = ok ? "COPIED!" : "COPY FAILED: " + text;
    btn.classList.toggle("done", ok);
    setTimeout(() => { btn.textContent = label; btn.classList.remove("done"); }, 1600);
  };
}

// Address text that copies when clicked, tapped, or activated with Enter/Space (there are no
// copy buttons). A drag to select text inside it doesn't copy.
async function copyFromText(el) {
  const sel = window.getSelection && window.getSelection();
  if (sel && !sel.isCollapsed && el.contains(sel.anchorNode)) return;   // they are selecting, not copying
  const text = el.textContent.trim(); if (!text) return;
  const ok = await copyText(text);
  // "COPIED!" flashes on the text itself (CSS ::after); screen readers hear it from #copyNote.
  el.dataset.flash = ok ? "COPIED!" : "COPY FAILED"; setCls(el, "copy-failed", !ok);
  setText($("copyNote"), ok ? "Copied " + text : "Couldn't copy. Select the address and copy it.");
  clearTimeout(el.flashTimer);
  el.flashTimer = setTimeout(() => { delete el.dataset.flash; el.classList.remove("copy-failed"); setText($("copyNote"), ""); }, 1600);
}
document.addEventListener("click", (e) => { const el = e.target.closest && e.target.closest(".copyable"); if (el) copyFromText(el); });
document.addEventListener("keydown", (e) => {
  const el = e.target.closest && e.target.closest(".copyable");
  if (el && (e.key === "Enter" || e.key === " ")) { e.preventDefault(); copyFromText(el); }
});

// The backup-address tooltip: shown on hover and keyboard focus (CSS), and toggled by
// the (i) button for touch screens. Escape or a tap elsewhere closes it.
function closeIpTip(row) {   // closes a tooltip opened with (i); doesn't suppress hover or focus
  setCls(row, "tip-open", false);
  const b = row.querySelector(".infobtn"); if (b.getAttribute("aria-expanded") !== "false") b.setAttribute("aria-expanded", "false");
}
document.querySelectorAll(".ipfb .infobtn").forEach((b) => {
  b.onclick = (e) => {
    e.stopPropagation();
    const row = b.closest(".ipfb"), open = !row.classList.contains("tip-open");
    setCls(row, "tip-open", open); setCls(row, "tip-off", !open); b.setAttribute("aria-expanded", String(open));
  };
});
document.querySelectorAll(".ipfb-ip").forEach((ipl) => {
  // Hover or focus show it again once the pointer or focus has left and come back.
  const reset = () => setCls(ipl.closest(".ipfb"), "tip-off", false);
  ipl.addEventListener("mouseleave", reset);
  ipl.addEventListener("focusout", (e) => { if (!ipl.contains(e.relatedTarget)) reset(); });
});
document.addEventListener("click", () => document.querySelectorAll(".ipfb.tip-open").forEach(closeIpTip));
// Escape hides a tooltip that is showing (opened by (i), hover or focus) and keeps it hidden
// until the pointer or focus leave. An Escape with no tooltip showing changes nothing.
function dismissIpTips() {
  document.querySelectorAll(".ipfb").forEach((row) => {
    if (getComputedStyle(row.querySelector(".ipfb-tip")).visibility !== "visible") return;
    closeIpTip(row); setCls(row, "tip-off", true);
  });
}
document.addEventListener("keydown", (e) => { if (e.key === "Escape") dismissIpTips(); });

// ---------------------------------------------------------------- menu screens
let returnFocus = null;
function openScreen(id) {
  returnFocus = document.activeElement; showScreen(id);
  // Focus goes to the chosen tab if the screen has tabs, else to its first control that is actually shown.
  const all = Array.from($(id).querySelectorAll(".btn, input, summary")).filter((el) => !el.disabled && el.getClientRects().length);
  const first = all.find((el) => el.getAttribute("aria-selected") === "true") || all[0]; if (first) first.focus({ preventScroll: true });
}
function closeScreen() { showScreen("titleScreen"); if (returnFocus && returnFocus.focus) returnFocus.focus({ preventScroll: true }); }
document.querySelectorAll("[data-done]").forEach((b) => (b.onclick = closeScreen));
document.addEventListener("keydown", (e) => { if (e.key === "Escape" && document.querySelector(".menu-screen.on, .map-screen.on")) closeScreen(); });
$("helpBtn").onclick = () => { $("opsBox").open = false; openScreen("helpScreen"); };   // closed for everyone: 14 COPY buttons otherwise sit between the text and DONE
$("sceneBtn").onclick = () => { syncScene(); openScreen("sceneScreen"); };
$("ownerBtn").onclick = () => openScreen("ownerScreen");
$("worldsBtn").onclick = () => { document.querySelector('.tabs .btn[data-tab="worlds"]').click(); openScreen("ownerScreen"); };

// ---------------------------------------------------------------- scene settings (saved in this browser)
function loadScene() {
  try {
    const v = JSON.parse(localStorage.getItem("mc-scene") || "{}");
    if (["meadow", "island", "camp", "field"].includes(v.loc)) S.loc = v.loc;
    if (["cycle", "day", "sunset", "night"].includes(v.tod)) S.tod = v.tod;
    if (["clear", "rain", "snow"].includes(v.weather)) S.weather = v.weather;
    if (typeof v.breed === "string" && Object.prototype.hasOwnProperty.call(DOG_BREEDS, v.breed)) S.breed = v.breed;
    if (typeof v.motion === "boolean") { S.motion = v.motion; S.motionChosen = true; }
  } catch (e) { /* ignore bad storage */ }
  if (!S.motionChosen) S.motion = !reduceMQ.matches;
}
function saveScene() {
  try { localStorage.setItem("mc-scene", JSON.stringify({ loc: S.loc, tod: S.tod, weather: S.weather, breed: S.breed, ...(S.motionChosen ? { motion: S.motion } : {}) })); } catch (e) { /* private mode */ }
}
function syncScene() {
  document.querySelectorAll("#sceneScreen .opts").forEach((g) => {
    const key = g.dataset.key, cur = key === "motion" ? (S.motion ? "animate" : "reduced") : S[key];
    g.querySelectorAll(".btn").forEach((b) => {
      b.setAttribute("aria-pressed", b.dataset.v === cur ? "true" : "false");
      if (key === "tod") b.disabled = S.loc === "camp" || S.loc === "field";
    });
  });
  if ($("breedSel").value !== S.breed) $("breedSel").value = S.breed;
  $("todNote").textContent = S.loc === "camp" ? "Night camp is always night." : S.loc === "field" ? "Golden field is always golden hour." : "";
  $("motionNote").textContent = S.motionChosen ? "" : "Following your device's reduce-motion setting.";
  // "This device remembers the link": shown while it does, and (with what happens next) right after forgetting.
  setCls($("keyGrp"), "hide", !(KEYS.remembered() || keyForgotten));
  setCls($("forgetKeyBtn"), "hide", !KEYS.remembered());
  setText($("keyNote"), KEYS.remembered() ? "This device remembers the link, so the page opens from its plain address too. On a shared computer, forget it."
    : "Forgotten. Next time, open the page with the full link.");
}
let keyForgotten = false;
$("forgetKeyBtn").onclick = () => { KEYS.forget(); keyForgotten = true; syncScene(); $("sceneScreen").querySelector("[data-done]").focus({ preventScroll: true }); };
document.querySelectorAll("#sceneScreen .opts .btn").forEach((b) => b.addEventListener("click", () => {
  const key = b.parentElement.dataset.key, v = b.dataset.v;
  if (key === "motion") { S.motion = v === "animate"; S.motionChosen = true; } else S[key] = v;
  saveScene(); syncScene();
  if (key === "motion") restartLoop(); else applyScene();
}));

// The dog's breed: both scenes draw the one chosen here (scene.js and character.js each have the list).
$("breedSel").onchange = () => {
  const v = $("breedSel").value;
  if (!Object.prototype.hasOwnProperty.call(DOG_BREEDS, v)) return;
  S.breed = v; saveScene(); applyScene();
};

// ---------------------------------------------------------------- tabs
// Real tabs: aria-selected, one Tab stop for the whole bar (the chosen tab), and Left/Right/Home/End
// move along it, choosing as they go. Each pane is a tabpanel named by its tab.
const TABS = Array.from(document.querySelectorAll(".tabs .btn"));
TABS.forEach((t) => {
  const pane = $("pane-" + t.dataset.tab);
  if (!t.id) t.id = "tab-" + t.dataset.tab;   // (Backups already has one)
  t.setAttribute("aria-controls", pane.id);
  pane.setAttribute("role", "tabpanel"); pane.setAttribute("aria-labelledby", t.id);
  t.addEventListener("click", () => {
    TABS.forEach((x) => { x.setAttribute("aria-selected", x === t ? "true" : "false"); x.tabIndex = x === t ? 0 : -1; });
    document.querySelectorAll(".pane").forEach((p) => p.classList.toggle("on", p === pane));
  });
});
document.querySelector(".tabs").addEventListener("keydown", (e) => {
  const shown = TABS.filter((t) => t.getClientRects().length), at = shown.indexOf(document.activeElement);
  const to = nextTab(e.key, at, shown.length);
  if (to < 0) return;
  e.preventDefault(); shown[to].click(); shown[to].focus();
});
// Tab stays inside an open menu screen (and the world map): it used to walk on into the page behind it.
document.addEventListener("keydown", (e) => {
  const scr = e.key === "Tab" && document.querySelector(".menu-screen.on, .map-screen.on"); if (!scr) return;
  // The chat bar sits above every screen and belongs to the round: after the menu's last control
  // comes the bar (and its panel, when open), then the menu's first again.
  const chat = $("chat");
  const items = [scr, chat].flatMap((root) => Array.from(root.querySelectorAll("button, input, select, summary, a[href], [tabindex]")))
    .filter((el) => !el.disabled && el.tabIndex >= 0 && el.getClientRects().length);
  if (!items.length) return;
  const first = items[0], last = items[items.length - 1], at = document.activeElement;
  const inside = scr.contains(at) || chat.contains(at);
  if (!inside || (!e.shiftKey && at === last)) { e.preventDefault(); first.focus(); }
  else if (e.shiftKey && at === first) { e.preventDefault(); last.focus(); }
});

// ---------------------------------------------------------------- worlds
// The Worlds pane's own status line, right under its buttons: what a rename or delete did.
// A success goes away by itself; a failure stays until the next action in the pane.
let wSayTimer = 0;
function wSay(msg, isErr) {
  clearTimeout(wSayTimer);
  const t = $("wToast"); setText(t, msg || ""); setCls(t, "err", !!msg && !!isErr);
  if (msg && !isErr) wSayTimer = setTimeout(() => wSay(""), 8000);
}
function renderWorlds() {
  const ul = $("worldList");
  const list = (st && st.worlds) || [];
  if (!selected || !list.some((w) => w.name === selected)) selected = st ? st.world : null;
  const report = (st && st.worlds_report) || null, known = !!report;
  const queuedName = st && st.queued && st.queued.create ? st.queued.create.name : null;   // asked for, not made yet
  const fresh = changed("worlds", [list, selected, st && (st.running_world || st.world), can("worlds.detail"), hourNow(), known, queuedName]);
  if (fresh) ul.textContent = "";
  if (fresh) list.forEach((w) => {
    const li = document.createElement("li");
    li.className = "world pick"; li.tabIndex = 0; li.setAttribute("role", "option");
    li.setAttribute("aria-selected", w.name === selected ? "true" : "false");
    const n = document.createElement("span"); n.className = "wn"; n.textContent = worldTitle(st, w.name);
    const b = document.createElement("span");
    if (w.name === queuedName) { b.className = "badge queued"; b.textContent = "QUEUED"; }
    else if (w.name === (st.running_world || st.world)) { b.className = "badge"; b.textContent = "CURRENT"; }
    else if (w.found_on_disk) { b.className = "badge legacy"; b.textContent = "FOUND ON DISK"; }   // a folder on the disk that isn't in the settings yet
    const m = document.createElement("span"); m.className = "wm";
    m.textContent = worldMeta(w, can("worlds.detail"), known);
    li.append(n, b, m);
    const choose = () => { selected = w.name; wSay(""); ["switchWarn", "delBox", "renBox"].forEach((id) => $(id).classList.remove("on")); renderWorlds(); };
    li.onclick = choose; li.onkeydown = (e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); choose(); } };
    ul.appendChild(li);
  });
  const isCur = st && selected === st.world;
  // One verb whatever the state: PLAY <world>. (It starts the server, or switches worlds, as needed.)
  const play = playButton(st && selected ? worldTitle(st, selected) : "", isCur, running(), selected === queuedName);
  setText($("switchBtn"), st && selected ? play.text : "PLAY THIS WORLD");
  setDis($("switchBtn"), !st || play.off || !!seq);
  setDis($("delBtn"), !st || isCur);
  setCls($("delNote"), "hide", !(st && isCur));
  setDis($("renBtn"), !st || !list.some((w) => w.name === selected && !w.found_on_disk));
  const disk = st && st.disk;
  setText($("diskText"), diskText(disk));
  setText($("worldsNote"), st ? worldsNote(report) : "");
  setWidth($("diskFill"), disk ? Math.max(2, disk.used_mb / disk.total_mb * 100) + "%" : "0%");
}
function doSwitch() {
  $("switchWarn").classList.remove("on");
  if (selected === st.world) { closeScreen(); act("start", st.world, false, "/api/start"); return; }
  closeScreen(); act("switch", selected, false, "/api/world/switch", { name: selected }, worldTitle(st, selected));
}
$("switchBtn").onclick = () => {
  wSay("");
  if (selected !== st.world && onlineNow() > 0) {
    $("switchWarnText").textContent = switchWarning(onlineNow(), worldTitle(st, st.running_world || st.world));
    $("switchWarn").classList.add("on"); return;
  }
  doSwitch();
};
$("switchConfirm").onclick = doSwitch;
$("switchCancel").onclick = () => $("switchWarn").classList.remove("on");
// A world is known by its name (what the title shows): that is what is typed to confirm a delete.
const delTyped = () => typedName($("delInput").value, worldTitle(st, selected));
$("delBtn").onclick = () => { wSay(""); $("renBox").classList.remove("on"); $("delName").textContent = worldTitle(st, selected); $("delInput").value = ""; $("delConfirm").disabled = true; $("delBox").classList.add("on"); $("delInput").focus(); };
$("delInput").oninput = () => { $("delConfirm").disabled = !delTyped(); };
$("delCancel").onclick = () => $("delBox").classList.remove("on");
// Rename: the world's name. What is typed is kept (a draft, per world) until it is saved or cancelled.
function openRename(draft) {
  wSay("");
  $("delBox").classList.remove("on"); $("switchWarn").classList.remove("on");
  const w = ((st && st.worlds) || []).find((x) => x.name === selected); if (!w) return false;
  $("renInput").value = draft || worldTitle(st, selected); $("renErr").textContent = "";
  setCls($("renDraft"), "hide", !draft);
  $("renBox").classList.add("on");
  return true;
}
$("renBtn").onclick = () => {
  const d = draftGet("rename");
  if (openRename(d && d.name === selected ? d.title : "")) { $("renInput").focus(); $("renInput").select(); }
};
$("renInput").addEventListener("input", () => {
  const title = $("renInput").value; $("renErr").textContent = "";
  draftPut("rename", title.trim() && !sameName(title, worldTitle(st, selected)) ? { name: selected, title } : null);
});
$("renCancel").onclick = () => { draftPut("rename", null); $("renDraft").classList.add("hide"); $("renBox").classList.remove("on"); };
$("renBox").onsubmit = async (e) => {
  e.preventDefault();
  const title = $("renInput").value;
  const err = !title.trim() ? "Give the world a name." : titleProblem(title) || (nameTaken(st && st.worlds, title, selected) ? NAME_TAKEN : "");
  $("renErr").textContent = err; if (err) return;
  $("renSave").disabled = true;
  try {
    st = await call("POST", "/api/world/rename", { name: selected, title });
    draftPut("rename", null); $("renDraft").classList.add("hide"); $("renBox").classList.remove("on"); render(); wSay(st.message || "Renamed.");
  } catch (ex) { $("renErr").textContent = ex.message; }   // the box and what was typed stay
  $("renSave").disabled = false;
};
// ---------------------------------------------------------------- Server settings > Map (owner)
// Every setting of the map: a world's "Allow spoilers on the map" and its waypoint presets, and
// "Show player positions to friends" for all worlds. The map itself shows no setting.
let msPick = "", msBusy = false, msTimer = 0;      // msPick: the world chosen in the dropdown (none yet: the current world)
function msWorlds() { return ((st && st.worlds) || []).filter((w) => !w.found_on_disk); }   // worlds in the settings
function msWorld() { const l = msWorlds(); return l.find((w) => w.name === msPick) || l.find((w) => w.name === st.world) || l[0] || null; }
function msSay(msg, isErr) {
  clearTimeout(msTimer);
  const t = $("msToast"); setText(t, msg || ""); setCls(t, "err", !!msg && !!isErr);
  if (msg && !isErr) msTimer = setTimeout(() => msSay(""), 8000);
}
// Whether the server has the seed of a world that allows spoilers, for the line under the switch.
// Only the current world's can be asked for (GET /api/map/seed: 404 until the next map update has
// sent it). The answer's seed is not kept or shown here: only whether there was one. Asked when
// the Map tab shows such a world, again after it was switched or another world was looked at, and once a minute while open.
const msSeed = { key: "", has: "", at: 0, busy: false };
const msOpen = () => $("ownerScreen").classList.contains("on") && $("pane-map").classList.contains("on") && !document.hidden;
function msSeedSay(w) {
  if (!w || !w.map_spoilers || w.name !== st.world) { msSeed.key = ""; return w && w.map_spoilers ? "no" : ""; }
  const key = w.name;
  if (msSeed.key !== key) { msSeed.key = key; msSeed.has = ""; msSeed.at = 0; }
  if (!msSeed.busy && msOpen() && Date.now() - msSeed.at > 60000) {
    msSeed.busy = true; msSeed.at = Date.now();
    call("GET", "/api/map/seed").then(() => "yes", (e) => (e.status === 404 ? "no" : "")).then((has) => {
      msSeed.busy = false;
      if (msSeed.key === key && msSeed.has !== has) { msSeed.has = has; renderMapSet(); }
    });
  }
  return msSeed.has;
}
function msSwitch(btn, on, off) { setAttr(btn, "aria-checked", on ? "true" : "false"); setText(btn.querySelector("b"), on ? "ON" : "OFF"); setDis(btn, !!off); }
function renderMapSet() {
  if (!st || !can("map.spoilers.set")) return;
  const list = msWorlds(), w = msWorld(), sel = $("msWorld");
  const said = list.map((x) => worldTitle(st, x.name) + (x.name === st.world ? " (current)" : ""));
  const have = list.map((x, i) => x.name + "\n" + said[i]).join("\n\n");
  if (sel.dataset.have !== have) {
    sel.textContent = "";
    list.forEach((x, i) => { const o = document.createElement("option"); o.value = x.name; o.textContent = said[i]; sel.append(o); });
    sel.dataset.have = have;
  }
  if (w && sel.value !== w.name) sel.value = w.name;
  const on = !!(w && w.map_spoilers);
  msSwitch($("msSpoil"), on, !w || msBusy); setText($("msSpoilSay"), w ? mapSpoilSay(on, msSeedSay(w)) : "");
  if (on || !w) $("msAsk").classList.remove("on");
  setText($("msAskName"), w ? worldTitle(st, w.name) : "");
  const n = w && Array.isArray(w.presets) ? w.presets.length : -1;
  setText($("preBtn"), "WAYPOINT PRESETS" + (n < 0 ? "" : " (" + n + ")") + "..."); setDis($("preBtn"), n < 0);
  const fp = st.friends_positions || {};
  msSwitch($("msPos"), !!fp.on, msBusy || !st.friends_positions); setText($("msPosSay"), st.friends_positions ? mapPosSay(!!fp.on, !!fp.names) : "");
  setCls($("msMain"), "hide", $("preBox").classList.contains("on"));       // the presets editor is a panel of its own
}
async function msSend(path, body, back) {
  msBusy = true; msSay(""); renderMapSet();
  try { st = await call("POST", path, body); msBusy = false; render(); msSay(st.message || "Saved."); }
  catch (e) { msBusy = false; renderMapSet(); msSay(errText(e), true); }
  back.focus();
}
$("msWorld").onchange = () => { msPick = $("msWorld").value; $("msAsk").classList.remove("on"); msSay(""); renderMapSet(); };
$("msSpoil").onclick = () => {
  const w = msWorld(); if (!w) return;
  if (w.map_spoilers) { msSend("/api/world/spoilers", { name: w.name, on: false }, $("msSpoil")); return; }
  // Turning it on asks first: a seed that has been handed out can't be taken back.
  const open = $("msAsk").classList.toggle("on");
  if (open) $("msAskNo").focus();
};
$("msAskYes").onclick = () => { const w = msWorld(); $("msAsk").classList.remove("on"); if (w) msSend("/api/world/spoilers", { name: w.name, on: true }, $("msSpoil")); };
$("msAskNo").onclick = () => { $("msAsk").classList.remove("on"); $("msSpoil").focus(); };
$("msPos").onclick = () => msSend("/api/map/positions", { on: $("msPos").getAttribute("aria-checked") !== "true" }, $("msPos"));
document.querySelector('.tabs .btn[data-tab="map"]').addEventListener("click", () => setTimeout(renderMapSet, 0));   // (asks about the seed once the tab is open)
$("msHelp").onclick = () => { const shut = $("msTip").classList.toggle("hide"); setAttr($("msHelp"), "aria-expanded", shut ? "false" : "true"); };

// Waypoint presets (owner): the +words of the world chosen on the Map tab. A copy is edited here and sent
// whole; nothing changes until SAVE PRESETS. Words and names go on the page as input values and
// textContent only. The icons are the map's own 14 (maptools.js).
let preEdit = [];
function presetIcon(icon) {
  // As on the map: the picture, three pixels a cell, in a dark box with a one-pixel frame.
  const c = document.createElement("canvas"), g = c.getContext("2d"); c.width = c.height = 27; c.className = "pre-ic";
  g.fillStyle = "#000"; g.fillRect(0, 0, 27, 27); g.fillStyle = "#f2ead8";
  g.fillRect(0, 0, 27, 1); g.fillRect(0, 26, 27, 1); g.fillRect(0, 0, 1, 27); g.fillRect(26, 0, 1, 27);
  (MAP_WP_ICONS[icon] || MAP_WP_ICONS.pin).forEach((row, j) => { for (let i = 0; i < 7; i++) if (row[i] === "#") g.fillRect(3 + i * 3, 3 + j * 3, 3, 3); });
  return c;
}
function paintPresets(focus) {
  const box = $("preList"); box.textContent = "";
  preEdit.forEach((p, i) => {
    const row = document.createElement("div"); row.className = "preset"; row.setAttribute("role", "group"); row.setAttribute("aria-label", "Preset " + (i + 1));
    const inp = (cls, val, max, label, at) => {
      const e = document.createElement("input"); e.className = "inp " + cls; e.value = val; e.maxLength = max; e.autocomplete = "off"; e.spellcheck = false;
      e.setAttribute("aria-label", label); e.dataset.pre = i + ":" + at;
      e.oninput = () => {
        if (at === 0 && e.value !== e.value.toLowerCase()) e.value = e.value.toLowerCase();    // a word is small letters: what is shown is what is kept
        p[at] = at === 0 ? e.value.trim() : e.value; presetsSay();
      };
      return e;
    };
    const sel = (opts, val, label, at) => {
      const e = document.createElement("select"); e.className = "inp"; e.setAttribute("aria-label", label); e.dataset.pre = i + ":" + at;
      opts.forEach(([v, text]) => { const o = document.createElement("option"); o.value = v; o.textContent = text; e.append(o); });
      e.value = val; e.onchange = () => { p[at] = e.value; paintPresets(i + ":" + at); };
      return e;
    };
    const del = document.createElement("button"); del.type = "button"; del.className = "btn pre-del"; del.textContent = "X"; del.setAttribute("aria-label", "Remove the preset " + p[0]);
    del.onclick = () => { preEdit.splice(i, 1); paintPresets(); $("preAdd").focus(); };
    const plus = document.createElement("span"); plus.className = "pre-plus"; plus.textContent = "+";
    row.append(presetIcon(p[1]), plus, inp("pre-word", p[0], 12, "Word", 0), sel(MAP_WP_ICON_IDS.map((k) => [k, mapCap(k)]), p[1], "Icon of " + p[0], 1),
               sel([["normal", "Normal"], ["prominent", "Prominent"]], p[2], "Display of " + p[0], 2), inp("pre-name", p[3], 32, "Name when none is typed, for " + p[0], 3), del);
    box.append(row);
    row.querySelectorAll("select").forEach(themeSelect);     // the page's own dropdown (controls.js)
  });
  setDis($("preAdd"), preEdit.length >= PRESET_MAX);
  presetsSay();
  let back = focus && box.querySelector('[data-pre="' + focus + '"]');
  if (back && back.dataset.themed) back = back.nextElementSibling.querySelector(".tsel-box");     // a themed select is used through its box
  if (back) back.focus();
}
function presetsSay() {
  setText($("preCount"), preEdit.length + " of " + PRESET_MAX + " presets");
  const bad = presetProblem(preEdit, MAP_WP_ICON_IDS);
  setText($("preErr"), bad);
  setText($("preTry"), bad || !preEdit.length ? (preEdit.length ? "" : "No presets: players can still use any icon's name, like !save +star.") : preEdit.map((p) => presetTry(p, "mossy_fox")).join("\n"));
}
let preWorld = "";          // the world whose presets are open
function presetsShut() { $("preBox").classList.remove("on"); renderMapSet(); $("preBtn").focus(); }
$("preBtn").onclick = () => {
  const w = st && msWorld(); if (!w || !Array.isArray(w.presets)) return;
  msSay(""); $("msAsk").classList.remove("on"); preWorld = w.name;
  preEdit = w.presets.filter((p) => Array.isArray(p) && p.length === 4 && p.every((f) => typeof f === "string")).map((p) => p.slice());
  setText($("preName"), worldTitle(st, preWorld));
  paintPresets(); $("preBox").classList.add("on"); renderMapSet();
  const first = $("preList").querySelector("input") || $("preAdd"); first.focus();
};
$("preAdd").onclick = () => {
  const spare = ["shop", "camp", "dock", "tower", "bridge", "cave"].find((n) => !preEdit.some((p) => p[0] === n)) || "word" + (preEdit.length + 1);
  preEdit.push([spare, "star", "normal", spare]); paintPresets((preEdit.length - 1) + ":0");
};
$("preReset").onclick = () => { preEdit = PRESET_START.map((p) => p.slice()); paintPresets(); };
$("preCancel").onclick = presetsShut;
$("preBox").onsubmit = async (e) => {
  e.preventDefault();
  if (presetProblem(preEdit)) { presetsSay(); return; }
  $("preSave").disabled = true;
  try {
    st = await call("POST", "/api/world/presets", { name: preWorld, presets: preEdit.map((p) => [p[0], p[1], p[2], presetName(p[3])]) });
    $("preBox").classList.remove("on"); render(); msSay(st.message || "Presets saved."); $("preBtn").focus();
  } catch (ex) { setText($("preErr"), ex.message); }   // the box and what was typed stay
  $("preSave").disabled = false;
};
$("delConfirm").onclick = async () => {
  $("delConfirm").disabled = true;
  try { st = await call("POST", "/api/world/delete", { name: selected, confirm: $("delInput").value.trim() }); $("delBox").classList.remove("on"); selected = st.world; render(); wSay(st.message || "Deleted."); }
  catch (e) { wSay(e.message, true); $("delConfirm").disabled = !delTyped(); }   // said here, and the box stays open to try again
};

// ---------------------------------------------------------------- create (same rules the server enforces)
// Display names: the server is the judge (clean_title in main.py); this only catches the obvious.
function titleProblem(t) {
  const s = String(t).trim();
  if (!s) return "";   // empty: the forms say so themselves ("Give the world a name.")
  if (/[\u0000-\u001f\u007f-\u009f\u00a7\u2028\u2029]/.test(s)) return "No line breaks, control characters or \u00a7.";
  if (Array.from(s.replace(/\s+/g, " ")).length > 32) return "At most 32 characters.";
  return "";
}
$("wHard").onchange = () => { $("wDiff").disabled = $("wHard").checked; if ($("wHard").checked) $("wDiff").value = "hard"; };
// CREATE & START restarts a running server, so with people online it asks first, like a switch.
const hideCreateWarn = () => $("createWarn").classList.remove("on");
$("createForm").addEventListener("input", () => { hideCreateWarn(); $("createErr").textContent = ""; draftPut("create", createFields()); });
$("createForm").addEventListener("change", () => draftPut("create", createFields()));
// What the form holds, as it is stored for a draft and sent to the server.
function createFields() {
  return { title: $("wTitle").value, seed: $("wSeed").value.trim(), mode: $("wMode").value, difficulty: $("wHard").checked ? "hard" : $("wDiff").value,
    level_type: $("wType").value, hardcore: $("wHard").checked };
}
function resetCreate() {
  $("createForm").reset(); $("wDiff").disabled = false; hideCreateWarn();
  ["wTitleErr", "wSeedErr", "createErr"].forEach((id) => { $(id).textContent = ""; });
  $("createDraft").classList.add("hide");
}
$("createDiscard").onclick = () => { draftPut("create", null); resetCreate(); $("wTitle").focus({ preventScroll: true }); };
$("createCancel").onclick = () => { hideCreateWarn(); $("createBtn").focus({ preventScroll: true }); };
$("createConfirm").onclick = () => submitCreate(true);
$("createForm").onsubmit = (e) => { e.preventDefault(); submitCreate(false); };
// The form asks for the world's name only; the server picks the folder (nobody types or sees it).
// It asks once before disconnecting players, and once before starting a server that is off. With
// the server off, the settings are saved and the server started: it makes the world when it is up
// (see world_create in main.py). The form keeps what was typed until the server has said yes.
let creating = false, waitCreate = null;   // waitCreate: {body, title}, held while the server is stopping
const STOPPING = ["STOPPING", "SUSPENDING", "SUSPENDED"];
function submitCreate(confirmed) {
  if (creating || !st) return;
  const f = createFields(), title = f.title.trim().replace(/\s+/g, " ");
  const titleErr = !title ? "Give the world a name." : titleProblem(f.title) || (nameTaken(st.worlds, title) ? NAME_TAKEN : "");
  const seedErr = f.seed && !SEED_RE.test(f.seed) ? "A number, or up to 32 letters, digits, - and _." : "";
  $("wTitleErr").textContent = titleErr; $("wSeedErr").textContent = seedErr; $("createErr").textContent = "";
  if (titleErr || seedErr) { hideCreateWarn(); $(titleErr ? "wTitle" : "wSeed").focus({ preventScroll: true }); return; }
  const off = st.status === "TERMINATED", stopping = STOPPING.includes(st.status);
  if (!confirmed && (off || stopping || onlineNow() > 0)) {
    setText($("createWarnText"), off ? OFF_ASK.create : stopping ? STOPPING_ASK : switchWarning(onlineNow(), worldTitle(st, st.running_world || st.world)));
    setText($("createConfirm"), off ? "START & CREATE" : stopping ? "CREATE WHEN STOPPED" : "CREATE ANYWAY");
    setCls($("createWarn"), "calm", off || stopping);
    $("createWarn").classList.add("on"); $(off || stopping ? "createConfirm" : "createCancel").focus();
    return;
  }
  hideCreateWarn();
  const body = Object.assign({}, f, { title });
  // Stopping: a server on its way down can't be started. Nothing is sent yet; the page sends it
  // when the server has stopped (this one needs the page open: see renderQueue).
  if (stopping) { waitCreate = { body, title }; renderQueue(); qSay("Waiting for the server to stop."); return; }
  sendCreate(body, title);
}
async function sendCreate(body, title) {
  creating = true; setDis($("createBtn"), true); setText($("createBtn"), "CREATING...");
  let answer = null;
  try { answer = await call("POST", "/api/world/create", body); }
  catch (e) { $("createErr").textContent = errText(e); }   // refused: the form, and the draft, stay as they are
  creating = false; setDis($("createBtn"), false); setText($("createBtn"), "CREATE & START");
  if (!answer) { refresh(); return; }
  draftPut("create", null); resetCreate();
  document.querySelector('.tabs .btn[data-tab="worlds"]').click();
  closeScreen(); beginSeq("create", answer.created, true, title);
  st = answer; stAt = Date.now(); selected = answer.created; render(); followSeq(); refresh();
}

// ---------------------------------------------------------------- drafts: what was being typed is kept
// Per form and per person, in this browser (localStorage): the new-world form, the rename box and
// the add-player name. Restored after a reload, a sign-in round trip or a wait for the server;
// gone once saved, or discarded (DISCARD, CANCEL, or emptying the field). The moderator e-mail
// field is left out on purpose: an e-mail address is somebody's personal data.
let draftWho = null;   // whose drafts are in the forms: the server's opaque id for the signed-in account, or null
function draftGet(form) {
  if (!draftWho) return null;
  try { return cleanDraft(form, JSON.parse(localStorage.getItem(draftKey(draftWho, form)) || "null"), Date.now()); } catch (e) { return null; }
}
function draftPut(form, d) {
  if (!draftWho) return;
  try {
    if (d && draftWorthKeeping(form, d)) localStorage.setItem(draftKey(draftWho, form), JSON.stringify(Object.assign({}, d, { at: Date.now() })));
    else localStorage.removeItem(draftKey(draftWho, form));
  } catch (e) { /* private mode: nothing is kept */ }
}
// Called with every status. Does something only when the person changes (first status, sign-in,
// sign-out): the forms are emptied of the last person's text and filled with this person's drafts.
function syncDrafts() {
  // The id comes with the status only; the answer to an action carries none, and the person is the same.
  const id = st && typeof st.me === "string" && /^[0-9a-f]{8,32}$/.test(st.me) ? st.me : null;
  const who = !st || !st.role ? draftWho : staff() ? id || draftWho : null;
  if (who === draftWho) return;
  if (draftWho) { resetCreate(); $("pName").value = ""; $("renBox").classList.remove("on"); }
  draftWho = who;
  if (!who) return;
  const c = draftGet("create");
  if (c) {
    $("wTitle").value = c.title || ""; $("wSeed").value = c.seed || "";
    [["wMode", c.mode], ["wDiff", c.difficulty], ["wType", c.level_type]].forEach(([id, v]) => {
      if (v && Array.from($(id).options).some((o) => o.value === v)) $(id).value = v;
    });
    $("wHard").checked = !!c.hardcore; $("wDiff").disabled = !!c.hardcore;
    $("createDraft").classList.remove("hide");
  }
  const p = draftGet("player"); if (p) $("pName").value = p.name;
  const r = draftGet("rename");
  if (r && (st.worlds || []).some((w) => w.name === r.name && !w.found_on_disk)) { selected = r.name; openRename(r.title); }
}

// ---------------------------------------------------------------- queued: asked for while the server was off
// The server reports what is waiting (st.queued: a new world, a download); each line says what
// it is and has its CANCEL. The one thing the page itself holds is a new world asked for while
// the server was stopping: it is sent when the server has stopped.
function qSay(msg, isErr) { const t = $("queueSay"); setText(t, msg || ""); setCls(t, "err", !!msg && !!isErr); }
function renderQueue() {
  if (waitCreate && st && !STOPPING.includes(st.status) && !creating) {
    const w = waitCreate; waitCreate = null; qSay("");
    if (st.status === "TERMINATED" && can("world.create")) sendCreate(w.body, w.title);
    else qSay("The server didn't stop, so the world wasn't created. What you typed is still under NEW WORLD.", true);
  }
  const q = (st && st.queued) || {}, rows = [];
  if (waitCreate) rows.push(["create", { title: waitCreate.title, state: "stopping" }]);
  if (q.create && !(seq && seq.kind === "create" && !seq.error && q.create.state === "running")) rows.push(["create", q.create]);
  if (q.export) rows.push(["export", q.export]);
  (Array.isArray(q.dropped) ? q.dropped : []).forEach((d) => rows.push([d.kind === "create" ? "create" : "export", { title: d.title, why: d.why, state: "dropped" }]));
  const ul = $("queueList");
  setCls(ul, "hide", !rows.length);
  if (!changed("queue", rows)) return;
  ul.textContent = "";
  rows.forEach(([kind, item]) => {
    const [text, cancelable, word] = queuedLine(kind, item);
    const li = document.createElement("li"), t = document.createElement("span");
    t.textContent = text; li.appendChild(t); setCls(li, "failed", item.state === "failed" || item.state === "dropped");
    if (cancelable) {
      const b = document.createElement("button"); b.type = "button"; b.className = "btn"; b.textContent = word;
      b.setAttribute("aria-label", word.charAt(0) + word.slice(1).toLowerCase() + ": " + text);
      b.onclick = () => cancelQueued(kind, item, b);
      li.appendChild(b);
    }
    ul.appendChild(li);
  });
}
async function cancelQueued(kind, item, btn) {
  if (item.state === "stopping") { waitCreate = null; qSay("Cancelled. What you typed is still under NEW WORLD."); renderQueue(); return; }
  btn.disabled = true;
  try {
    if (kind === "create") {
      st = await call("POST", "/api/world/create/cancel", { name: item.name }); stAt = Date.now();
      if (seq && seq.kind === "create" && seq.world === item.name) { seq = null; if ($("loadingScreen").classList.contains("on")) showScreen("titleScreen"); }
      selected = st.world; qSay(st.message || "Cancelled."); render();
    } else {
      const r = await call("POST", "/api/backups/export/cancel", { id: item.id });
      if (zipId === item.id) zipKeep(null);
      qSay(r.message || "Cancelled.");
    }
  } catch (e) { qSay(e.message, true); btn.disabled = false; }
  refresh();
}

// ---------------------------------------------------------------- players (owner)
// Heads show the player's own skin (face plus hat layer) from the same-origin
// skin proxy, POST /api/skin. Until it answers, or if it has no skin to give,
// the head is a pattern made from the name.
//
// Pacing. The proxy lets one address start 6 NEW lookups a minute, and when
// that is used up it answers exactly like "no skin" (on purpose, so the limit
// reveals nothing). The page can't see the limit, so it stays inside it: at
// most SKIN_PER_MIN lookups in any 60 seconds (one fewer than the limit, left
// for the page's character). The times of recent lookups are kept in
// localStorage (times only, no names), so a reload or a second tab carries on
// at the same pace instead of starting a fresh burst.
// A miss is therefore almost always a real "no skin", but it still might be
// the limit (another device behind the same address, say). So a miss is never
// final at once: the name is asked again later, SKIN_RETRIES more times with
// longer waits, behind everything else in the queue. The pattern head shows
// meanwhile.
const SKIN_PER_MIN = 5, SKIN_RETRIES = [180000, 600000];
const SKINS = new Map();            // lowercase name -> ImageBitmap, or null for "no skin (so far)"
const skinQueue = [], skinAsked = new Map();   // waiting for a lookup / lowercase name -> times asked
let skinBusy = false, skinPauseUntil = 0, skinTimer = 0;
function skinTimes() {
  try {
    const v = JSON.parse(localStorage.getItem("mc-skin-times") || "[]"), now = Date.now();
    return Array.isArray(v) ? v.filter((t) => typeof t === "number" && t <= now && now - t < 60000).slice(-SKIN_PER_MIN * 2) : [];
  } catch (e) { return []; }
}
// 0 if a lookup may start now (and notes it); otherwise how many ms to wait.
function skinWait(times, now) {
  const recent = times.filter((t) => now - t < 60000);
  return recent.length < SKIN_PER_MIN ? 0 : recent[recent.length - SKIN_PER_MIN] + 60000 - now + 50;
}
function paintFace(c, img) {
  const g = c.getContext("2d"); g.imageSmoothingEnabled = false; g.clearRect(0, 0, 8, 8);
  g.drawImage(img, 8, 8, 8, 8, 0, 0, 8, 8); g.drawImage(img, 40, 8, 8, 8, 0, 0, 8, 8);
}
// Skins already fetched are kept for this tab (sessionStorage, at most SKIN_KEEP
// of them), so a reload shows them at once and spends no lookups on them.
// What is stored: the skin image under a key that contains the player's name
// (lowercase), plus the list of those names. Names and skins are public, and
// the page shows both anyway; they stay in this tab and go when it closes.
// (localStorage, which outlives the tab, gets lookup times only: see above.)
const SKIN_KEEP = 40;
async function skinImage(blob) {
  const img = await createImageBitmap(blob);
  return img.width === 64 && (img.height === 64 || img.height === 32) ? img : null;
}
function keepSkin(key, bytes) {
  try {
    if (bytes.length > 16384) return;
    let b = ""; for (const x of bytes) b += String.fromCharCode(x);
    const names = JSON.parse(sessionStorage.getItem("mc-skins") || "[]").filter((n) => n !== key);
    names.push(key);
    while (names.length > SKIN_KEEP) sessionStorage.removeItem("mc-skin:" + names.shift());
    sessionStorage.setItem("mc-skin:" + key, btoa(b)); sessionStorage.setItem("mc-skins", JSON.stringify(names));
  } catch (e) { /* storage full or unavailable: just not kept */ }
}
async function keptSkin(key) {
  try {
    const b = sessionStorage.getItem("mc-skin:" + key);
    if (!b || b.length > 24000) return null;
    return await skinImage(new Blob([Uint8Array.from(atob(b), (c) => c.charCodeAt(0))], { type: "image/png" }));
  } catch (e) { return null; }
}
async function fetchSkin(name) {
  const kept = await keptSkin(name.toLowerCase());
  if (kept) return { img: kept, lookedUp: false };
  const r = await fetch("/api/skin", { method: "POST", headers: { "X-Key": KEY, "Content-Type": "application/json" }, body: JSON.stringify({ name }) });
  if (r.status === 429) return { img: undefined, lookedUp: true };       // slow down, ask again later
  if (!r.ok || r.headers.get("Content-Type") !== "image/png") return { img: null, lookedUp: true };
  const bytes = new Uint8Array(await r.arrayBuffer()), img = await skinImage(new Blob([bytes], { type: "image/png" }));
  if (img) keepSkin(name.toLowerCase(), bytes);
  return { img, lookedUp: true };
}
async function pumpSkins() {
  if (skinBusy || !skinQueue.length || document.hidden) return;
  const name = skinQueue[0], key = name.toLowerCase(), asked = skinAsked.get(key) || 1;
  let kept = false; try { kept = !!sessionStorage.getItem("mc-skin:" + key); } catch (e) { kept = false; }
  if (!kept) {   // a real lookup: only at the allowed pace
    const now = Date.now(), times = skinTimes();
    const wait = Math.max(skinWait(times, now), skinPauseUntil - now);
    if (wait > 0) { clearTimeout(skinTimer); skinTimer = setTimeout(pumpSkins, wait); return; }
    try { localStorage.setItem("mc-skin-times", JSON.stringify(times.concat(now))); } catch (e) { /* private mode: this tab still paces itself below */ }
  }
  skinBusy = true; skinQueue.shift();
  let img = null, lookedUp = !kept;
  try { ({ img, lookedUp } = await fetchSkin(name)); } catch (e) { img = null; }
  if (img === undefined) { skinQueue.unshift(name); skinPauseUntil = Date.now() + 30000; }
  else {
    SKINS.set(key, img);
    if (img) document.querySelectorAll("canvas.head").forEach((c) => { if (c.dataset.who === key) paintFace(c, img); });
    else if (asked <= SKIN_RETRIES.length) {
      // Not final yet: it may have been the lookup limit. Ask again later.
      skinAsked.set(key, asked + 1);
      setTimeout(() => { SKINS.delete(key); skinQueue.push(name); pumpSkins(); }, SKIN_RETRIES[asked - 1]);
    }
  }
  skinBusy = false;
  // Without localStorage the times above aren't kept, so space real lookups out here as well.
  clearTimeout(skinTimer); skinTimer = setTimeout(pumpSkins, !lookedUp || skinTimes().length ? 0 : 60000 / SKIN_PER_MIN);
}
document.addEventListener("visibilitychange", () => { if (!document.hidden) pumpSkins(); });
function headFor(name) {
  const c = document.createElement("canvas"); c.width = 8; c.height = 8; c.className = "head";
  const g = c.getContext("2d"), key = name.toLowerCase();
  let h = 0; for (const ch of name) h = (h * 31 + ch.charCodeAt(0)) >>> 0;
  const hue = h % 360;
  g.fillStyle = "hsl(" + hue + ",45%,55%)"; g.fillRect(0, 0, 8, 8);
  g.fillStyle = "hsl(" + hue + ",45%,35%)"; g.fillRect(0, 0, 8, 2 + (h >> 9) % 2);
  g.fillStyle = "#fff"; g.fillRect(1, 3, 2, 2); g.fillRect(5, 3, 2, 2);
  g.fillStyle = "#222"; g.fillRect(2 - ((h >> 4) & 1), 4, 1, 1); g.fillRect(6 - ((h >> 4) & 1), 4, 1, 1);
  g.fillStyle = "hsl(" + hue + ",45%,30%)"; g.fillRect(3, 6, 2, 1);
  c.dataset.who = key;
  if (!USER_RE.test(name)) return c;
  const skin = SKINS.get(key);
  if (skin) paintFace(c, skin);
  else if (!SKINS.has(key) && !skinAsked.has(key) && skinAsked.size < 300) { skinAsked.set(key, 1); skinQueue.push(name); pumpSkins(); }
  return c;
}
function toast(msg, isErr) {
  const t = $("pToast"); t.textContent = msg; t.classList.toggle("err", !!isErr);
  setTimeout(() => { if (t.textContent === msg) t.textContent = ""; }, 4000);
}
async function playerAction(action, name, extra) {
  // What happened is said once: a success on the green line, a refusal on the error line.
  try { st = await call("POST", "/api/players", { action, name, ...(extra || {}) }); $("pErr").textContent = ""; render(); toast(st.message || "Saved."); return true; }
  catch (e) { $("pToast").textContent = ""; $("pErr").textContent = e.message; return false; }
}
// A question about one player, asked in a row right under that player: REMOVE and MAKE
// OPERATOR don't happen on one press. One question at a time; CANCEL has the focus.
let askBox = null;
function closeAsk() { if (askBox) { askBox.remove(); askBox = null; } }
function askPlayer(li, from, text, yes, cls, run) {
  closeAsk();
  const box = document.createElement("li"); box.className = "warnbox on ask"; box.setAttribute("role", "group");
  const p = document.createElement("p"); p.textContent = text; box.setAttribute("aria-label", text);
  const row = document.createElement("div"); row.className = "row-actions";
  const ok = document.createElement("button"); ok.type = "button"; ok.className = "btn " + cls; ok.textContent = yes;
  const no = document.createElement("button"); no.type = "button"; no.className = "btn"; no.textContent = "CANCEL";
  ok.onclick = () => { closeAsk(); run(); };
  no.onclick = () => { closeAsk(); from.focus({ preventScroll: true }); };
  box.onkeydown = (e) => { if (e.key === "Escape") { e.stopPropagation(); no.click(); } };   // closes the question, not the whole screen
  row.append(ok, no); box.append(p, row); li.after(box); askBox = box;
  no.focus();
}
function renderPlayers() {
  const players = (st && st.players) || [];
  if (!changed("players", [players, can("players.ops")])) return;
  const ul = $("playerList"); ul.textContent = ""; askBox = null;
  setCls($("pOwnerNote"), "hide", can("players.ops") && !players.some((p) => p.protected));
  if (st && Array.isArray(st.players) && !players.length) { const li = document.createElement("li"); li.className = "small empty"; li.textContent = NO_PLAYERS; ul.appendChild(li); }
  players.forEach((p) => {
    const li = document.createElement("li"); li.className = "player";
    const n = document.createElement("span"); n.className = "pn"; n.textContent = p.name;
    const op = document.createElement("button"); op.className = "btn"; op.type = "button";
    op.textContent = "OP"; op.setAttribute("aria-pressed", p.op ? "true" : "false"); op.setAttribute("data-tip", "Operator");
    op.setAttribute("aria-label", "Operator: " + p.name);
    // Taking the rights away is harmless and immediate; handing them out asks first.
    op.onclick = () => (p.op ? playerAction("deop", p.name) : askPlayer(li, op, opWarning(p.name), "MAKE OPERATOR", "warn", () => playerAction("op", p.name)));
    // Operators are the owner's to hand out; without that the button only shows who is one.
    // (A button that is off can't take the focus: the reason is also in its label and in the line under the list.)
    if (!can("players.ops")) {
      const why = p.op ? "Operator (only the owner can change this)" : "Only the owner can make operators";
      op.disabled = true; op.setAttribute("data-tip", why); op.setAttribute("aria-label", "Operator: " + p.name + ". " + why);
    }
    const x = document.createElement("button"); x.className = "btn stop"; x.type = "button"; x.textContent = "X";
    x.setAttribute("aria-label", "Remove " + p.name);
    x.onclick = () => askPlayer(li, x, removeWarning(p.name), "REMOVE", "stop", () => playerAction("remove", p.name));
    if (p.protected) {
      x.disabled = true; x.setAttribute("data-tip", "Only the owner can remove this player");
      x.setAttribute("aria-label", "Remove " + p.name + ". Only the owner can remove this player");
    }
    li.append(headFor(p.name), n, op, x); ul.appendChild(li);
  });
}
$("pName").addEventListener("input", () => draftPut("player", { name: $("pName").value.trim() }));
$("addForm").onsubmit = async (e) => {
  e.preventDefault();
  const name = $("pName").value.trim();
  $("pErr").textContent = "";
  if (!USER_RE.test(name)) { $("pErr").textContent = "Usernames are 3-16 letters, digits or _."; return; }
  if (await playerAction("add", name, { verify: $("pVerify").checked })) { $("pName").value = ""; draftPut("player", null); }
};

// ---------------------------------------------------------------- backups (owner)
const REASON_TEXT = { hourly: "HOURLY", shutdown: "SHUTDOWN", manual: "MANUAL", chat: "CHAT",
  "pre-switch": "PRE-SWITCH", "pre-delete": "PRE-DELETE", "pre-restore": "PRE-RESTORE" };
const ZIP_TEXT = {
  failed: "Zipping the world failed. Details: journalctl -u mc-agent on the VM.",
  no_space: "Not enough free space on the world disk to zip the world.",
  too_big: "The world is larger than the download limit (export_max_gb).",
};
function bToast(msg, isErr) {
  const t = $("bToast"); t.textContent = msg; t.classList.toggle("err", !!isErr);
  setTimeout(() => { if (t.textContent === msg) t.textContent = ""; }, 8000);
}
const backupsOpen = () => $("ownerScreen").classList.contains("on") && $("pane-backups").classList.contains("on");
async function loadBackups() {
  clearTimeout(bkTimer);
  if (!(can("backup.list") && st.backups)) return;
  try { bk = await call("GET", "/api/backups"); renderBackups(); }
  catch (e) { bToast(e.message, true); }
  if (backupsOpen()) bkTimer = setTimeout(loadBackups, bk && bk.restore && bk.restore.state === "pending" ? 5000 : 30000);
}
function renderBackups() {
  const ul = $("backupList");
  const list = (bk && bk.backups) || [];
  if (!list.some((b) => b.name === bkSel)) { bkSel = null; $("bRestoreBox").classList.remove("on"); }
  const fresh = changed("backups", [list, bkSel, ((st && st.worlds) || []).map((w) => w.title)]);
  if (fresh) ul.textContent = "";
  if (fresh && !list.length) { const li = document.createElement("li"); li.className = "small"; li.textContent = "No backups yet. The first one is taken after someone plays."; ul.appendChild(li); }
  if (fresh) list.forEach((b) => {
    const li = document.createElement("li");
    li.className = "world"; li.tabIndex = 0;
    li.setAttribute("aria-selected", b.name === bkSel ? "true" : "false");
    const n = document.createElement("span"); n.className = "wn"; n.textContent = new Date(b.at * 1000).toLocaleString();
    const r = document.createElement("span"); r.className = "badge reason"; r.textContent = REASON_TEXT[b.reason] || "BACKUP";
    const m = document.createElement("span"); m.className = "wm";
    m.textContent = backupMeta(b, b.world ? worldTitle(st, b.world) : "");
    li.append(n, r, m);
    const choose = () => { bkSel = b.name; $("bRestoreBox").classList.remove("on"); renderBackups(); };
    li.onclick = choose; li.onkeydown = (e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); choose(); } };
    ul.appendChild(li);
  });
  const rs = bk && bk.restore, line = $("bRestoreLine");
  const pending = !!(rs && rs.state === "pending");
  setCls(line, "hide", !(rs && rs.state !== "done"));
  if (rs) setText(line, pending
    ? "Restoring a backup: the server is stopped while the world disk is replaced. This takes a few minutes."
    : "The last restore didn't start and was dropped. The world disk is unchanged.");
  const sel = list.find((b) => b.name === bkSel);
  setDis($("bRestoreBtn"), !sel || !sel.ready || pending);
  setDis($("bNow"), pending || bNowBusy);
}
$("backupsTab").addEventListener("click", loadBackups);
let bNowBusy = false;
$("bNow").onclick = async () => {
  bNowBusy = true; $("bNow").disabled = true;
  try { const r = await call("POST", "/api/backups/now", {}); bToast(r.message || "Backup started."); }
  catch (e) { bToast(e.message, true); }
  bNowBusy = false; $("bNow").disabled = false; setTimeout(loadBackups, 1500);
};
$("bRestoreBtn").onclick = () => {
  const sel = bk && bk.backups.find((b) => b.name === bkSel); if (!sel) return;
  $("bRestoreName").textContent = new Date(sel.at * 1000).toLocaleString();
  $("bWorldName").textContent = worldTitle(st, st.world); $("bRestoreInput").value = ""; $("bRestoreConfirm").disabled = true;
  $("bRestoreBox").classList.add("on"); $("bRestoreInput").focus();
};
$("bRestoreInput").oninput = () => { $("bRestoreConfirm").disabled = !typedName($("bRestoreInput").value, worldTitle(st, st.world)); };
$("bRestoreCancel").onclick = () => $("bRestoreBox").classList.remove("on");
$("bRestoreConfirm").onclick = async () => {
  $("bRestoreConfirm").disabled = true;
  try {
    const r = await call("POST", "/api/backups/restore", { name: bkSel, confirm: $("bRestoreInput").value.trim() });
    $("bRestoreBox").classList.remove("on"); bToast(r.message || "Restoring.");
  } catch (e) { bToast(e.message, true); }
  loadBackups(); refresh();
};
// Download the current world: its own block, because it has nothing to do with the backup
// picked in the list. The world is zipped on the server. With the server off, the page asks
// once, then the request is queued and the server started: it is zipped when the server is up.
// Which request this browser is waiting for is remembered (its id only), so the download still
// arrives after a reload or with the tab closed in between.
let zipBusy = false, zipAt = 0;
const ZIP_WAIT = 45 * 60000;   // a queued request is dropped by the server after 30 minutes
function zipKeep(id) {
  zipId = id; zipAt = Date.now();
  try { if (id) localStorage.setItem("mc-zip", JSON.stringify({ id, at: zipAt })); else localStorage.removeItem("mc-zip"); } catch (e) { /* private mode */ }
}
try {
  const z = JSON.parse(localStorage.getItem("mc-zip") || "null");
  if (z && typeof z.id === "string" && /^[0-9a-f]{16}$/.test(z.id) && typeof z.at === "number" && Date.now() - z.at < ZIP_WAIT) { zipId = z.id; zipAt = z.at; }
} catch (e) { /* private mode */ }
function paintZip() {
  const why = zipWhy(st);
  setText($("bZipLine"), zipLine(shownTitle(st)));
  setText($("bZipWhy"), why || (zipId ? "A download is on its way: it starts by itself when the .zip is ready." : ""));
  setDis($("bZip"), zipBusy || !!zipId || !!why || !can("backup.export"));
}
const hideZipWarn = () => $("zipWarn").classList.remove("on");
async function askZip() {
  hideZipWarn(); zipBusy = true; paintZip();
  try { const r = await call("POST", "/api/backups/export", {}); zipKeep(r.export.id); bToast(r.message || "Zipping the world..."); refresh(); }
  catch (e) { bToast(e.message, true); }
  zipBusy = false; paintZip();
}
$("bZip").onclick = () => {
  if (!zipOff(st)) { askZip(); return; }
  setText($("zipWarnText"), OFF_ASK.zip); $("zipWarn").classList.add("on"); $("zipConfirm").focus();
};
$("zipConfirm").onclick = askZip;
$("zipCancel").onclick = () => { hideZipWarn(); $("bZip").focus({ preventScroll: true }); };
// The VM reports the .zip's progress in the status; when it's uploaded, fetch a short-lived link.
async function followZip() {
  const ex = st && st.export, q = st && st.queued && st.queued.export;
  if (!zipId || !st || !can("backup.export")) return;
  if (!(ex && ex.id === zipId)) {
    // Not picked up yet (queued), or gone: cancelled elsewhere, or the server didn't come up in time.
    if (!(q && q.id === zipId) && Date.now() - zipAt > 20000 && stAt > zipAt + 20000) {
      zipKeep(null); paintZip(); bToast("The queued download didn't run (it was cancelled, or the server wasn't up within 30 minutes). Ask again.", true);
    }
    return;
  }
  if (ex.state === "zipping" || ex.state === "uploading") return;
  const id = zipId; zipKeep(null); paintZip();
  if (ex.state !== "done") { bToast(ZIP_TEXT[ex.state] || ZIP_TEXT.failed, true); return; }
  try {
    const r = await call("POST", "/api/backups/download", { id });
    const u = new URL(r.url);   // only ever Cloud Storage, over TLS
    if (u.protocol !== "https:" || u.hostname !== "storage.googleapis.com") throw new Error("Bad download link.");
    const a = document.createElement("a"); a.href = r.url; a.rel = "noreferrer noopener"; a.download = r.name || "world.zip";
    document.body.appendChild(a); a.click(); a.remove();
    bToast("Download started (" + (r.name || "world.zip") + "). The link works for " + (r.minutes || 10) + " minutes.");
  } catch (e) { bToast(e.message, true); }
}

// ---------------------------------------------------------------- budget (owner)
function budgetView(b) {
  // One reading of the budget numbers, shared by the Budget and Activity tabs.
  const pct = b.spent_cents == null || !(b.amount > 0) ? null : Math.round(b.spent_cents / (b.amount * 100) * 100);
  return { pct, spent: budgetSpent(b), chip: budgetChip(b.locked) };
}
function renderBudget() {
  const b = st && st.budget; if (!b || !changed("budget", b)) return;
  const v = budgetView(b), pct = v.pct;
  $("lockChip").textContent = v.chip; $("lockChip").classList.toggle("locked", b.locked);
  $("bar").className = "bar" + (pct === null ? "" : pct >= 100 ? " red" : pct >= 90 ? " orange" : pct >= 50 ? " amber" : "");
  $("bSpent").textContent = v.spent;
  if (pct === null) {
    $("bPct").textContent = "--"; $("barFill").style.width = "0%";
    $("bNote").textContent = "No figure from Google yet this month (the first comes within a day). You get an e-mail at 50% and 90%. " + BUDGET_FULL;
    return;
  }
  $("bPct").textContent = pct + "%";
  $("barFill").style.width = Math.min(pct, 100) + "%";
  const crossed = pct >= 90 ? " The 50% and 90% alerts were sent." : pct >= 50 ? " The 50% alert was sent." : "";
  $("bNote").textContent = "As of " + new Date(b.at * 1000).toLocaleString() + " (Google updates spend a few times a day)." + crossed +
    " " + (b.locked ? BUDGET_REOPEN : BUDGET_FULL);
}

// ---------------------------------------------------------------- who is online (everyone) and activity (owner)
// "Playing now: BlockFan_42, pixel_pal": each name in words, its head before it as decoration,
// "+3 more" past four. Without names (friends, unless the owner shows them): just how many.
const NAMES_SHOWN = 4;
function renderOnline() {
  const on = st && st.status === "RUNNING" && st.ready, names = (on && st.online_players) || [], count = (on && st.online) || 0;
  if (!changed("online", [names, count])) return;
  const ul = $("onlineHeads"); ul.textContent = ""; setCls(ul, "hide", !names.length && !count);
  if (!names.length && !count) return;
  const lead = document.createElement("li"); lead.className = "lead"; lead.textContent = "Playing now:"; ul.appendChild(lead);
  if (!names.length) { const li = document.createElement("li"); li.textContent = count + (count === 1 ? " player" : " players"); ul.appendChild(li); return; }
  const shown = names.slice(0, NAMES_SHOWN);
  shown.forEach((n, i) => {
    const li = document.createElement("li"), head = headFor(n), t = document.createElement("span");
    head.setAttribute("aria-hidden", "true");
    t.textContent = n + (i < shown.length - 1 || names.length > NAMES_SHOWN ? "," : "");
    li.append(head, t); ul.appendChild(li);
  });
  if (names.length > NAMES_SHOWN) { const li = document.createElement("li"); li.className = "more"; li.textContent = "+" + (names.length - NAMES_SHOWN) + " more"; ul.appendChild(li); }
}
function fmtDur(sec) {
  const m = Math.floor((sec || 0) / 60), h = Math.floor(m / 60);
  return h >= 100 ? h + "h" : h ? h + "h " + (m % 60) + "m" : m + "m";
}
function fmtSeen(ts) {
  if (!ts) return "never seen";
  const d = Date.now() / 1000 - ts;
  if (d < 90) return "seen just now";
  if (d < 3600) return "seen " + Math.floor(d / 60) + " min ago";
  if (d < 86400) return "seen " + Math.floor(d / 3600) + "h ago";
  return d < 30 * 86400 ? "seen " + Math.floor(d / 86400) + (d < 2 * 86400 ? " day ago" : " days ago") : "seen " + new Date(ts * 1000).toLocaleDateString();
}
function renderActivity() {
  if (!can("activity")) return;
  const a = st.activity, b = st.budget, ul = $("actList"), sp = $("aSpark");
  // `at` moves with every report from the server; it is only shown when the server is off.
  if (!changed("activity", [a && { ...a, at: a.live ? 0 : a.at }, b, hourNow(), shownTitle(st), !a && running()])) return;
  if (b) { const v = budgetView(b); $("aCost").textContent = v.spent; $("aLock").textContent = v.chip; $("aLock").classList.toggle("locked", b.locked); }
  ul.textContent = ""; sp.textContent = "";
  if (!a) {
    $("aHours").textContent = "--"; $("aSparkText").textContent = ""; sp.setAttribute("aria-label", "No data yet");
    $("aNote").textContent = activityEmpty(running());
    return;
  }
  $("aHours").textContent = (a.month_seconds / 3600).toFixed(1) + " h";
  const max = Math.max(1, ...a.spark), end = a.day ? Date.parse(a.day + "T00:00:00Z") : NaN;
  const label = (i) => isNaN(end) ? (a.spark.length - 1 - i) + " days back" : new Date(end - (a.spark.length - 1 - i) * 86400000).toLocaleDateString(undefined, { month: "short", day: "numeric", timeZone: "UTC" });
  a.spark.forEach((n, i) => {
    const col = document.createElement("i"), bar = document.createElement("b");
    col.className = (n ? "" : "zero") + (i === a.spark.length - 1 ? " today" : "");
    col.setAttribute("data-tip", label(i) + ": " + n + (n === 1 ? " session" : " sessions"));   // the chart's label lists every day for screen readers
    bar.style.height = n ? Math.max(4, Math.round(n / max * 40)) + "px" : "2px";
    col.appendChild(bar); sp.appendChild(col);
  });
  const total = a.spark.reduce((x, y) => x + y, 0);
  sp.setAttribute("aria-label", "Sessions per day, oldest first: " + a.spark.join(", "));
  $("aSparkText").textContent = total + (total === 1 ? " session" : " sessions") + " in 14 days · busiest day " + Math.max(...a.spark) + " · today " + a.spark[a.spark.length - 1];
  a.players.forEach((p) => {
    const li = document.createElement("li"); li.className = "player act";
    const n = document.createElement("span"); n.className = "pn"; n.textContent = p.name;
    const badge = document.createElement("span"); if (p.online) { badge.className = "badge"; badge.textContent = "ONLINE"; }
    const m = document.createElement("span"); m.className = "pm";
    m.textContent = [p.online ? "online now" : fmtSeen(p.last), "this week " + fmtDur(p.week), "all time " + fmtDur(p.total),
      p.sessions + (p.sessions === 1 ? " session" : " sessions")].join(" · ");
    li.append(headFor(p.name), n, badge, m); ul.appendChild(li);
  });
  if (!a.players.length) { const li = document.createElement("li"); li.className = "player act"; const m = document.createElement("span"); m.className = "pm"; m.textContent = "Nobody has joined yet."; li.append(m); ul.appendChild(li); }
  $("aNote").textContent = "World: " + shownTitle(st) + ". " + (a.live ? "Live from the server log" : "Last report " + new Date(a.at * 1000).toLocaleString() + " (the server is off)") +
    ". This week is the last 7 days; days and months are counted in UTC. " + HOURS_NOTE;
}

// ---------------------------------------------------------------- logs (owner, read only)
// Lines arrive already cleaned by the server (no control characters, IPs
// redacted, capped) and are only ever put on the page with textContent.
const LOG_REFRESH = 10000, LOG_MAX_ROWS = 800, LOG_FIRST_REPORT = 120;
// wait: the viewer asked for something it has nothing to show for yet (first open, or a log or
//   session switched to with no lines); only then does the status row say "loading logs".
// prev: while the server runs, look at the session before this one instead of the live log.
// shown: what is in the panel right now, one key per child, so a refresh only touches what differs.
const LG = { data: null, src: "mc", levels: { info: true, warn: true, error: true }, busy: false, err: "", wait: false, prev: false, shown: [] };
const logsOpen = () => !!(can("logs") && $("ownerScreen").classList.contains("on") && $("pane-logs").classList.contains("on") && !document.hidden);
const logTime = (t) => new Date(t * 1000).toLocaleString();
function logNode(cls, text) { const e = document.createElement("div"); e.className = cls; e.textContent = text; return e; }
// The status row: always the panel's last line, written like a log line ("# loading logs...").
function logStatus(box) {
  if (!LG.status) { LG.status = logNode("st", ""); LG.status.setAttribute("role", "status"); box.appendChild(LG.status); }
  return LG.status;
}
// Put `items` ([class, text] each) above the status row, changing as little as possible:
// - the same as now: nothing is touched;
// - the log moved on (old lines fell off the top, new ones at the end): just those are removed
//   and added, and a reader who has scrolled up stays on the same lines;
// - anything else (another log, a filter): one swap of the lines.
// The panel sticks to the bottom only if it was there already (or toEnd).
function drawLogs(box, items, toEnd) {
  const status = logStatus(box), keys = items.map((it) => it[0] + "\n" + it[1]), old = LG.shown;
  const atEnd = toEnd || box.scrollHeight - box.scrollTop - box.clientHeight < 24;
  let same = keys.length === old.length;
  for (let i = 0; same && i < keys.length; i++) same = keys[i] === old[i];
  if (!same) {
    // The fewest old lines to drop from the top so that the rest is the start of the new list.
    let drop = -1;
    for (let o = 0; keys.length && o < old.length && drop < 0; o++) {
      const n = old.length - o;
      if (n > keys.length) continue;
      let ok = true;
      for (let i = 0; ok && i < n; i++) ok = old[o + i] === keys[i];
      if (ok) drop = o;
    }
    if (drop < 0) box.replaceChildren(...items.map((it) => logNode(it[0], it[1])), status);
    else {
      const kept = old.length - drop, top = box.scrollTop;
      // How far the rest moves up (exactly: line heights are fractions of a pixel).
      const gone = drop ? box.children[drop].getBoundingClientRect().top - box.firstChild.getBoundingClientRect().top : 0;
      for (let i = 0; i < drop; i++) box.firstChild.remove();
      if (kept < keys.length) status.before(...items.slice(kept).map((it) => logNode(it[0], it[1])));
      if (!atEnd && gone > 0) { LG.lost = (LG.lost || 0) + gone; const whole = Math.round(LG.lost); LG.lost -= whole; box.scrollTop = Math.max(0, top - whole); }
    }
    LG.shown = keys;
  }
  if (atEnd && box.scrollTop !== box.scrollHeight - box.clientHeight) box.scrollTop = box.scrollHeight;
}
function renderLogs(toEnd) {
  const box = $("logBox");
  const q = $("logSearch").value.trim().toLowerCase();
  const d = LG.data, page = LG.src === "page";
  // A saved session: the last one while the server is off (and, after a start, until the
  // server's first report: see keepShown), or the previous one on request.
  const saved = !!d && !page && (LG.prev || !d.running || !!d.carried), last = saved && d.last ? d.last : null;
  const from = !d ? [] : last ? last.lines : saved && LG.prev ? [] : d.lines;
  const all = (Array.isArray(from) ? from : []).filter((r) => Array.isArray(r) && r[0] === LG.src).slice(-LOG_MAX_ROWS);
  const rows = all.filter((r) => LG.levels[r[1]] && (!q || String(r[2]).toLowerCase().includes(q)));
  const booting = !!d && !saved && !page && d.running && !d.at && d.started > 0 && Date.now() / 1000 - d.started < LOG_FIRST_REPORT;
  const loading = !all.length && !LG.err && (!d || LG.wait);
  const count = rows.length + " of " + all.length + " lines" + (all.length && !rows.length ? " \u00b7 no lines match the filters" : "");
  const text = LG.err ? LG.err : loading ? "loading logs" :
    page ? (all.length ? count + " \u00b7 kept in memory by the page" : "the page has had no problems since it last woke up") :
    last ? (LG.prev && d.running ? "previous session" : "last session") + " (ended " + logTime(last.at) + ") \u00b7 " +
      (all.length ? count : "nothing in this log for that session") + (d.carried ? " \u00b7 the server is starting" : "") :
    saved ? (LG.prev && d.running ? "no earlier session is saved (logs are saved while the server runs and kept for 14 days)" :
      d.at && all.length ? "last received " + logTime(d.at) + " (the server is off) \u00b7 " + count : "no saved session yet (logs are saved while the server runs)") :
    all.length ? count + " \u00b7 " + (d.live ? "live, updates about every 20 seconds" : "last received " + logTime(d.at)) :
    booting ? "the server is starting; its first lines appear within a minute or two" : "nothing from the server yet; lines appear within about 30 seconds";
  const prev = $("logPrev");
  setDis(prev, !(d && d.running)); setAttr(prev, "aria-pressed", LG.prev && d && d.running ? "true" : "false");
  drawLogs(box, rows.map((r) => ["lv-" + (r[1] === "warn" || r[1] === "error" ? r[1] : "info"), String(r[2])]), toEnd);
  const status = logStatus(box), cls = "st" + (loading ? " loading" : LG.err ? " err" : "");
  if (status.className !== cls) status.className = cls;
  setText(status, "# " + text);
}
// What a refresh may not take away: the session on screen stays until there is something newer.
function keepShown(d, old) {
  if (!old || LG.prev || d.last) return d;
  const none = !(Array.isArray(d.lines) && d.lines.some((r) => Array.isArray(r) && r[0] !== "page"));
  // The server was started: its first report takes a minute or two. Until then, the last session.
  if (d.running && !d.at && none && old.last && (!old.running || old.carried)) return Object.assign({}, d, { last: old.last, carried: true });
  // Still off, and the saved session couldn't be read this time.
  if (!d.running && !old.running && old.last) return Object.assign({}, d, { last: old.last });
  return d;
}
async function loadLogs(toEnd) {
  if (!logsOpen()) return;
  if (LG.busy) { LG.again = true; return; }   // asked while one is in flight: fetch once more after it
  LG.busy = true;
  const prev = LG.prev;
  try {
    const d = await call("GET", "/api/logs" + (prev ? "?prev=1" : ""));
    if (prev === LG.prev) { LG.data = keepShown(d, LG.data); LG.err = ""; if (!d.running) LG.prev = false; }
  } catch (e) { LG.err = e.message; }
  LG.busy = false;
  if (LG.again) { LG.again = false; loadLogs(toEnd); return; }
  LG.wait = false; renderLogs(toEnd);
}
// The viewer asked for something: show what there is ("loading logs" only if that is nothing) and fetch now.
function askLogs(retry) {
  LG.wait = true; renderLogs(true);
  if (logsOpen()) loadLogs(true);
  else if (retry !== false) setTimeout(() => askLogs(false), 400);   // the screen is still opening
  else { LG.wait = false; renderLogs(true); }
}
document.querySelectorAll("#pane-logs [data-src]").forEach((b) => (b.onclick = () => {
  LG.src = b.dataset.src;
  document.querySelectorAll("#pane-logs [data-src]").forEach((x) => x.setAttribute("aria-pressed", x === b ? "true" : "false"));
  askLogs();
}));
document.querySelectorAll("#pane-logs [data-level]").forEach((b) => (b.onclick = () => {
  LG.levels[b.dataset.level] = !LG.levels[b.dataset.level];
  b.setAttribute("aria-pressed", LG.levels[b.dataset.level] ? "true" : "false"); renderLogs(true);
}));
$("logPrev").onclick = () => { LG.prev = !LG.prev; if (LG.data) LG.data = Object.assign({}, LG.data, { last: null, carried: false }); askLogs(); };
$("logSearch").oninput = () => renderLogs(true);
$("logLatest").onclick = () => { const box = $("logBox"); box.scrollTop = box.scrollHeight; loadLogs(true); };
// Opening the tab: "loading logs" the first time only; afterwards what was there stays while it refreshes.
document.querySelector('.tabs .btn[data-tab="logs"]').addEventListener("click", () => setTimeout(() => { if (LG.data) { renderLogs(true); loadLogs(true); } else askLogs(); }, 0));
setInterval(loadLogs, LOG_REFRESH);

// ---------------------------------------------------------------- help
const CMDS = [
  ["/gamemode <survival|creative|adventure|spectator> [player]", "Change how you (or someone else) plays: survive, build freely, adventure-map rules, or fly around as a ghost.", "/gamemode creative <player>"],
  ["/whitelist add|remove <player>", "Let someone join, or take them off the list, until the server next starts or switches worlds. To make it last, the owner or a moderator changes the list in Server settings > Players.", "/whitelist add <player>"],
  ["/whitelist list", "Show everyone who is allowed to join.", "/whitelist list"],
  ["/op <player>  \u00b7  /deop <player>", "Give or take away operator rights (these commands) until the server next starts or switches worlds. Only the owner can make it last, in Server settings > Players. An operator can do anything in the game.", "/op <player>"],
  ["/tp <player> <other player | x y z>", "Teleport a player to someone else or to exact coordinates.", "/tp <player> 0 80 0"],
  ["/time set day", "Skip straight to morning.", "/time set day"],
  ["/weather clear", "Stop the rain or thunderstorm.", "/weather clear"],
  ["/difficulty <peaceful|easy|normal|hard>", "Make mobs friendlier or tougher until the server next starts or switches worlds; then the world's own setting comes back. Hardcore worlds stay on hard.", "/difficulty normal"],
  ["/gamerule keepInventory true", "Keep your items and XP when you die (set false to turn it off again).", "/gamerule keepInventory true"],
  ["/give <player> <item> [amount]", "Hand items to a player. Item names autocomplete with Tab.", "/give <player> minecraft:torch 16"],
  ["/seed", "Show this world's seed, e.g. to make a copy of it elsewhere.", "/seed"],
  ["/kick <player> [reason]", "Send someone off the server for now; they can come back.", "/kick <player> taking a break"],
  ["/ban <player> [reason]", "Stop someone from joining until you undo it with /pardon <player>.", "/ban <player> broke the rules"],
  ["!backup", "Typed in chat, without a slash: back up the world now, if the owner has backups turned on. Works at most once every 10 minutes; the server answers in chat.", "!backup"],
];
// One card per command: the command and a small COPY button (copies the example), the
// description under it, then the example on its own line.
function renderHelp() {
  const ul = $("cmdList"); ul.textContent = "";
  const el = (tag, cls, text) => { const e = document.createElement(tag); e.className = cls; if (text != null) e.textContent = text; return e; };
  CMDS.forEach(([syntax, desc, example]) => {
    const li = el("li", "cmd"), top = el("div", "cmd-top"), ex = el("p", "cmd-ex");
    const b = el("button", "minibtn", "COPY"); b.type = "button";
    b.setAttribute("aria-label", "Copy example: " + example);
    b.onclick = async () => { const ok = await copyText(example); b.textContent = ok ? "COPIED" : "FAILED"; b.classList.toggle("done", ok); setTimeout(() => { b.textContent = "COPY"; b.classList.remove("done"); }, 1400); };
    top.append(el("code", "cmd-syn", syntax), b);
    ex.append(el("span", "cmd-eg", "e.g."), " ", el("code", "", example));
    li.append(top, el("p", "cmd-desc", desc), ex); ul.appendChild(li);
  });
}

// ---------------------------------------------------------------- boot
function init() {
  themeControls(document); themeTooltips();
  reduceMQ.addEventListener("change", () => { if (!S.motionChosen) { S.motion = !reduceMQ.matches; restartLoop(); syncScene(); } });
  loadScene(); buildTextures(); buildWorld(S.loc, S.weather === "snow"); resizeCanvas();
  applyScene(); renderHelp(); syncScene();
  // The page stays behind a plain colour (body.boot, app.css) until the block
  // textures, the font and the first status are in, and then appears once,
  // already right. If any of them is slow it appears after BOOT_MAX anyway:
  // with the built-in textures until the pack arrives, and with this tab's
  // last status (or "LOADING...") until the server answers.
  const waits = [loadTexturePack(), loadUiTiles()];
  try { waits.push(document.fonts.load('8px "Press Start 2P"').catch(() => {})); } catch (e) { /* no font API */ }
  if (!KEY) { $("statusText").textContent = "NO KEY"; $("addrLine").textContent = "Open this page with the full link you were given."; $("startBtn").disabled = true; }
  else {
    const snap = loadSnap();
    if (snap) { st = snap; render(); }
    waits.push(refresh());
  }
  // character.js runs after this file; what it needs before the first paint is in window.bootWaits by then.
  waits.push(new Promise((done) => { if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", done); else done(); })
    .then(() => Promise.all(window.bootWaits || [])));
  setTimeout(reveal, BOOT_MAX);
  Promise.all(waits).then(reveal, reveal);
}
const BOOT_MAX = 800;
function reveal() {
  if (!document.body.classList.contains("boot")) return;
  if (titleFor === null) {   // no answer yet: the title from last time, so it doesn't change size when the answer comes
    let last = ""; try { last = localStorage.getItem("mc-title") || ""; } catch (e) { /* private mode */ }
    drawTitle(okTitle(last) ? last : "minecraft");
  }
  document.body.classList.remove("boot");
}
init();
