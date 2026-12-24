"use strict";
// ======================================================================
// Mockup state. The real page fills st/players/worlds from /api/status
// (owner-only data comes back only for the owner token).
// ======================================================================
const S = { st: "off", who: "friend", sp: "28", seq: null, me: "",
  loc: "meadow", tod: "cycle", weather: "clear", motion: true, motionChosen: false };
const CAP = 15, DISK_GB = 20, ADDR = "203.0.113.7", OWNER_NAME = "BlockFan_42";
const $ = (id) => document.getElementById(id);

const worlds = [
  { name: "survival", profile: "Forge 1.20.1", legacy: true, mode: "survival", played: "2 days ago", mb: 412, current: true },
  { name: "creative-build", profile: "Vanilla 1.21.4", mode: "creative", played: "3 weeks ago", mb: 96 },
  { name: "hardcore-try", profile: "Vanilla 1.21.4", mode: "survival, hardcore", played: "Nov 30", mb: 58 },
];
const players = [{ name: "BlockFan_42", op: true }, { name: "MossyMiner", op: false }, { name: "pixel_pal", op: false }];
let selected = "survival";
const ONLINE = 2;   // from the status ping

const STATES = {
  off:      { label: "ASLEEP",        line: "Press Start, then copy the address here.", corner: "Wakes in about 3 minutes" },
  starting: { label: "WAKING UP",     line: "Starting the machine...", corner: "Starting" },
  booting:  { label: "LOADING WORLD", line: null, corner: "Loading the world" },
  ready:    { label: "READY!",        line: null, corner: "2 players online · auto-off 15 min after the last one leaves" },
  stopping: { label: "SAVING",        line: "Saving the world and shutting down...", corner: "Stopping" },
  locked:   { label: "RESTING",       line: "This month's budget is used up. Back next month.", corner: "Budget reached" },
};
const running = () => ["starting", "booting", "ready"].includes(S.st);
const current = () => worlds.find((w) => w.current);
const meName = () => (S.who === "owner" ? OWNER_NAME : S.me);
// The real page sends its key with every API call; the mockup has none.
function apiHeaders() { return {}; }
// A skin arrived from /api/skin: swap it in with a little puff, and refresh any list heads.
function onSkinLoaded(key) {
  document.querySelectorAll("canvas.head").forEach((c) => { if (c.dataset.name === key) { const g = c.getContext("2d"); g.clearRect(0, 0, 8, 8); g.drawImage(partsFor(key).front, 0, 0); } });
  if (meName().toLowerCase() === key) { puff(player.x, player.y - 16, 10, "rgba(255,255,255,.9)", { arc: 6.28, speed: 24, g: 0, life: 0.4 }); if (!animating()) paint(0); }
}

// ---------------------------------------------------------------- title screen
let titleFor = "";
function render() {
  const st = S.st, owner = S.who === "owner", info = STATES[st] || STATES.off, cw = current();
  document.body.classList.toggle("owner", owner);
  if (titleFor !== cw.name) { titleFor = cw.name; drawTitle(cw.name); }   // title = current world
  $("plaque").className = "plaque st-" + st;
  $("statusText").textContent = info.label;
  const line = $("addrLine"); line.textContent = "";
  if (st === "ready" || st === "booting") {
    line.append(st === "ready" ? "Join at " : "Address (works in a minute): ");
    const code = document.createElement("code"); code.id = "addr"; code.textContent = ADDR; line.append(code);
  } else line.textContent = owner && st === "locked" ? "Budget reached: closed to friends. You can override below." : info.line;
  const sb = $("startBtn");
  sb.classList.toggle("hide", running() || st === "stopping");
  sb.textContent = owner && st === "locked" ? "START ANYWAY (OWNER)" : "START SERVER";
  sb.disabled = st === "locked" && !owner;
  $("copyBtn").disabled = !(st === "ready" || st === "booting");
  $("stopBtn").disabled = !running();
  $("versionText").textContent = cw.profile + " · " + cw.mode;
  $("cornerStatus").textContent = info.corner;
  renderBudget(); renderWorlds(); renderPlayers();
}

// ---------------------------------------------------------------- loading screen
// One tap runs the whole sequence; the real page polls /api/status and each
// step is reported by the server (metadata saved, VM started or container
// restarted, chat warning sent, world generating, status ping answers).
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
  const loading = id === "loadingScreen";
  if (document.body.classList.contains("loading") !== loading) { document.body.classList.toggle("loading", loading); restartLoop(); }
}
function runSequence(steps, opts) {
  S.seq = { steps, at: 0, opts }; showScreen("loadingScreen");
  const paintStep = () => {
    const k = steps[S.seq.at], [t, sub] = STEP_TEXT[k];
    $("loadTitle").textContent = t;
    $("loadSub").textContent = k === "gen" || k === "load" ? sub + " (" + opts.world + ")" : sub;
    $("pfill").style.width = Math.round((S.seq.at + 0.5) / steps.length * 100) + "%";
    $("pbar").setAttribute("aria-valuenow", Math.round((S.seq.at + 0.5) / steps.length * 100));
    $("loadStep").textContent = "Step " + (S.seq.at + 1) + " of " + steps.length;
    $("loadAddr").classList.toggle("hide", k !== "load");   // address is known once the machine is up
    $("chatLine").classList.toggle("hide", k !== "warn");
  };
  const advance = () => {
    if (!S.seq) return;
    S.seq.at++;
    if (S.seq.at >= steps.length) {
      $("pfill").style.width = "100%";
      opts.then && opts.then();
      S.seq = null; S.st = "ready"; render(); showScreen("titleScreen");
      $("copyBtn").focus({ preventScroll: true });
      return;
    }
    if (steps[S.seq.at] === "load") S.st = "booting";
    paintStep();
    if (steps[S.seq.at] === "warn") countdown(opts.world, advance); else setTimeout(advance, 1500);
  };
  S.st = "starting"; paintStep();
  if (steps[0] === "warn") countdown(opts.world, advance); else setTimeout(advance, 1200);
}
// Owner-approved: with players online, broadcast a 30 s countdown in chat via the
// fixed-command helper ("say"), then save and stop. Mockup runs it 10x faster.
function countdown(world, done) {
  let s = 30;
  const tick = () => {
    if (!S.seq) return;
    $("chatLine").textContent = "[Server] Switching to " + world + " in " + s + " seconds";
    $("loadSub").textContent = "Telling everyone in chat (" + ONLINE + " online)";
    if (s <= 0) { done(); return; }
    s -= s > 10 ? 10 : s > 5 ? 5 : 1;
    setTimeout(tick, s >= 10 ? 1000 : 500);
  };
  tick();
}
function startCurrent() { runSequence(["wake", "load", "ready"], { world: current().name }); }
$("startBtn").onclick = startCurrent;
$("stopBtn").onclick = () => { S.st = "stopping"; render(); setTimeout(() => { if (S.st === "stopping") { S.st = "off"; render(); } }, 2500); };
$("loadBack").onclick = () => showScreen("titleScreen");   // the sequence keeps going; the plaque shows progress

// ---------------------------------------------------------------- copy
function fallbackCopy(text) {
  const ta = document.createElement("textarea");
  ta.value = text; ta.setAttribute("readonly", ""); ta.style.position = "fixed"; ta.style.opacity = "0";
  document.body.appendChild(ta); ta.select();
  let ok = false; try { ok = document.execCommand("copy"); } catch (e) { ok = false; }
  document.body.removeChild(ta); return ok;
}
async function copyText(text) {
  if (navigator.clipboard && window.isSecureContext) { try { await navigator.clipboard.writeText(text); return true; } catch (e) { /* fall back */ } }
  return fallbackCopy(text);
}
function copyButton(btn, label) {
  btn.onclick = async () => {
    const ok = await copyText(ADDR);
    btn.textContent = ok ? "COPIED!" : "COPY FAILED: " + ADDR;
    btn.classList.toggle("done", ok);
    setTimeout(() => { btn.textContent = label; btn.classList.remove("done"); }, 1600);
  };
}
copyButton($("copyBtn"), "COPY ADDRESS"); copyButton($("loadCopy"), "COPY ADDRESS");

// ---------------------------------------------------------------- menu screens
let returnFocus = null;
function openScreen(id) {
  returnFocus = document.activeElement; showScreen(id);
  const first = $(id).querySelector("input, .btn[aria-pressed='true'], .btn, summary"); if (first) first.focus({ preventScroll: true });
}
function closeScreen() { showScreen("titleScreen"); if (returnFocus && returnFocus.focus) returnFocus.focus({ preventScroll: true }); }
document.querySelectorAll("[data-done]").forEach((b) => (b.onclick = closeScreen));
document.addEventListener("keydown", (e) => { if (e.key === "Escape" && document.querySelector(".menu-screen.on")) closeScreen(); });
$("helpBtn").onclick = () => { $("opsBox").open = S.who === "owner"; openScreen("helpScreen"); };
$("sceneBtn").onclick = () => { $("meName").value = S.me; syncScene(); openScreen("sceneScreen"); };
$("ownerBtn").onclick = () => openScreen("ownerScreen");

// ---------------------------------------------------------------- scene settings (everyone)
function loadScene() {
  try {
    const v = JSON.parse(localStorage.getItem("mc-scene") || "{}");
    if (["meadow", "island", "camp", "field"].includes(v.loc)) S.loc = v.loc;
    if (["cycle", "day", "sunset", "night"].includes(v.tod)) S.tod = v.tod;
    if (["clear", "rain", "snow"].includes(v.weather)) S.weather = v.weather;
    if (typeof v.motion === "boolean") { S.motion = v.motion; S.motionChosen = true; }
    const me = localStorage.getItem("mc-me") || ""; if (USER_RE.test(me)) S.me = me;
  } catch (e) { /* ignore bad storage */ }
  if (!S.motionChosen) S.motion = !reduceMQ.matches;
}
function saveScene() {
  try { localStorage.setItem("mc-scene", JSON.stringify({ loc: S.loc, tod: S.tod, weather: S.weather, ...(S.motionChosen ? { motion: S.motion } : {}) })); } catch (e) { /* private mode */ }
}
function syncScene() {
  document.querySelectorAll("#sceneScreen .opts").forEach((g) => {
    const key = g.dataset.key, cur = key === "motion" ? (S.motion ? "animate" : "reduced") : S[key];
    g.querySelectorAll(".btn").forEach((b) => {
      b.setAttribute("aria-pressed", b.dataset.v === cur ? "true" : "false");
      if (key === "tod") b.disabled = S.loc === "camp" || S.loc === "field";
    });
  });
  $("todNote").textContent = S.loc === "camp" ? "Night camp is always night." : S.loc === "field" ? "Golden field is always golden hour." : "";
  $("motionNote").textContent = S.motionChosen ? "" : "Following your device's reduce-motion setting.";
  $("meGrp").classList.toggle("hide", S.who === "owner");
}
document.querySelectorAll("#sceneScreen .opts .btn").forEach((b) => b.addEventListener("click", () => {
  const key = b.parentElement.dataset.key, v = b.dataset.v;
  if (key === "motion") { S.motion = v === "animate"; S.motionChosen = true; }
  else S[key] = v;
  saveScene(); syncScene();
  if (key === "motion") restartLoop(); else applyScene();
}));

// Your character: friends type their own name once. The page never lists the
// allowlist to friends; /api/skin gives the same answer for "not on the list"
// and "no such name", so the note below never says which it was.
$("meForm").onsubmit = (e) => {
  e.preventDefault();
  const n = $("meName").value.trim();
  if (n && !USER_RE.test(n)) { $("meNote").textContent = "Usernames are 3-16 letters, digits or _."; return; }
  S.me = n;
  try { n ? localStorage.setItem("mc-me", n) : localStorage.removeItem("mc-me"); } catch (err) { /* ignore */ }
  $("meNote").textContent = n ? "Saved. If your skin can be shown you'll see it; otherwise you're the explorer." : "Cleared. You're the explorer.";
  partsFor(n); wake();
  if (!animating()) paint(0);
};

// ---------------------------------------------------------------- your own textures (everyone)
// Pick your own game .jar or a resource-pack .zip; it is read in this browser and never uploaded.
const PACK_HINT = "Loads textures from your own copy of Minecraft. Stays on this device.";
function syncPack(msg) {
  const on = !!userPackInfo;
  $("packReset").classList.toggle("hide", !on);
  $("packBtn").textContent = on ? "CHOOSE ANOTHER FILE..." : "USE MY MINECRAFT TEXTURES...";
  $("packNote").textContent = msg || (on ? "Using your own textures \u00b7 " + userPackInfo.count + " from " + userPackInfo.source + ". Stays on this device." + (userPackInfo.unsaved ? " (Not saved: this browser blocks storage.)" : "") : PACK_HINT);
}
$("packBtn").onclick = () => $("packFile").click();
$("packFile").onchange = async () => {
  const f = $("packFile").files[0]; $("packFile").value = "";
  if (!f) return;
  syncPack("Reading " + String(f.name).slice(0, 60) + "...");
  try { await useOwnTextures(f); syncPack(); } catch (e) { syncPack((e && e.message ? e.message : "Could not read that file.") + " " + PACK_HINT); }
};
// Where the game keeps its files, per system: the viewer's own system is listed first. COPY puts the folder on the clipboard.
{ const ua = navigator.userAgent, mine = /Windows/.test(ua) ? "win" : /Mac/.test(ua) ? "mac" : /Linux|X11/.test(ua) ? "linux" : "", box = $("packWhere");
  const own = mine && box.querySelector('[data-os="' + mine + '"]'); if (own) box.insertBefore(own, box.querySelector(".os"));
  box.querySelectorAll(".copy").forEach((b) => (b.onclick = async () => {
    const inp = b.parentNode.querySelector(".path"); let done = false;
    try { await navigator.clipboard.writeText(inp.value); done = true; } catch (e) { inp.focus(); inp.select(); try { done = document.execCommand("copy"); } catch (e2) {} }
    b.textContent = done ? "COPIED" : "SELECTED"; setTimeout(() => (b.textContent = "COPY"), 1600);   // if the browser refuses, the text is selected, ready for a manual copy
  })); }
$("packReset").onclick = async () => { await resetOwnTextures(); syncPack(); };

// ---------------------------------------------------------------- tabs
document.querySelectorAll(".tabs .btn").forEach((t) => t.addEventListener("click", () => {
  document.querySelectorAll(".tabs .btn").forEach((x) => x.setAttribute("aria-pressed", x === t ? "true" : "false"));
  document.querySelectorAll(".pane").forEach((p) => p.classList.toggle("on", p.id === "pane-" + t.dataset.tab));
}));

// ---------------------------------------------------------------- worlds
function renderWorlds() {
  const ul = $("worldList"); ul.textContent = "";
  worlds.forEach((w) => {
    const li = document.createElement("li");
    li.className = "world"; li.tabIndex = 0;
    li.setAttribute("aria-selected", w.name === selected ? "true" : "false");
    const n = document.createElement("span"); n.className = "wn"; n.textContent = w.name;
    const b = document.createElement("span");
    if (w.current) { b.className = "badge"; b.textContent = "CURRENT"; }
    else if (w.legacy) { b.className = "badge legacy"; b.textContent = "LEGACY"; }
    const m = document.createElement("span"); m.className = "wm";
    m.textContent = w.profile + " \u00b7 " + w.mode + " \u00b7 played " + w.played + " \u00b7 " + (w.mb >= 1000 ? (w.mb / 1000).toFixed(1) + " GB" : w.mb + " MB");
    li.append(n, b, m);
    const choose = () => { selected = w.name; $("switchWarn").classList.remove("on"); $("delBox").classList.remove("on"); renderWorlds(); };
    li.onclick = choose; li.onkeydown = (e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); choose(); } };
    ul.appendChild(li);
  });
  const sel = worlds.find((w) => w.name === selected) || current(), isCur = sel.current;
  $("switchBtn").textContent = isCur ? (running() ? "ALREADY PLAYING" : "START THIS WORLD") : (running() ? "SWITCH (RESTART)" : "SWITCH & START");
  $("switchBtn").disabled = isCur && running();
  $("delBtn").disabled = isCur;
  $("delBtn").title = isCur ? "Switch to another world before deleting this one" : "";
  const used = worlds.reduce((a, w) => a + w.mb, 0) / 1000 + 0.05;
  $("diskText").textContent = used.toFixed(1) + " GB of " + DISK_GB + " GB";
  $("diskFill").style.width = Math.max(2, used / DISK_GB * 100) + "%";
}
function switchSteps(target, generate) {
  const online = S.st === "ready" && ONLINE > 0;
  return running() ? ["save", ...(online ? ["warn"] : []), "stop", generate ? "gen" : "load", "ready"]
                   : ["save", "wake", generate ? "gen" : "load", "ready"];
}
function doSwitch() {
  const sel = worlds.find((w) => w.name === selected);
  $("switchWarn").classList.remove("on");
  runSequence(switchSteps(sel, false), { world: sel.name, then: () => worlds.forEach((w) => (w.current = w === sel)) });
}
$("switchBtn").onclick = () => {
  const sel = worlds.find((w) => w.name === selected);
  if (sel.current) { startCurrent(); return; }
  if (S.st === "ready" && ONLINE > 0) {
    $("switchWarnText").textContent = ONLINE + " players are online on " + current().name + ". They get a 30-second warning in chat, then the world is saved and they're disconnected.";
    $("switchWarn").classList.add("on"); return;
  }
  doSwitch();
};
$("switchConfirm").onclick = doSwitch;
$("switchCancel").onclick = () => $("switchWarn").classList.remove("on");
$("delBtn").onclick = () => { $("delName").textContent = selected; $("delInput").value = ""; $("delConfirm").disabled = true; $("delBox").classList.add("on"); $("delInput").focus(); };
$("delInput").oninput = () => { $("delConfirm").disabled = $("delInput").value !== selected; };
$("delCancel").onclick = () => $("delBox").classList.remove("on");
$("delConfirm").onclick = () => {
  const i = worlds.findIndex((w) => w.name === selected && !w.current);
  if (i >= 0) worlds.splice(i, 1);
  selected = current().name; $("delBox").classList.remove("on"); render();
};

// ---------------------------------------------------------------- create
// Same rules the server enforces (the server re-validates everything).
const NAME_RE = /^[a-z0-9][a-z0-9-]{1,31}$/;
const SEED_RE = /^(-?[0-9]{1,19}|[A-Za-z0-9_-]{1,32})$/;
$("wHard").onchange = () => { $("wDiff").disabled = $("wHard").checked; if ($("wHard").checked) $("wDiff").value = "hard"; };
$("createForm").onsubmit = (e) => {
  e.preventDefault();
  const name = $("wName").value.trim(), seed = $("wSeed").value.trim();
  let ok = true;
  $("wNameErr").textContent = ""; $("wSeedErr").textContent = "";
  if (!NAME_RE.test(name)) { $("wNameErr").textContent = "2-32 characters: lowercase letters, digits and dashes; start with a letter or digit."; ok = false; }
  else if (worlds.some((w) => w.name === name)) { $("wNameErr").textContent = "A world with that name already exists."; ok = false; }
  if (seed && !SEED_RE.test(seed)) { $("wSeedErr").textContent = "A number, or up to 32 letters, digits, - and _."; ok = false; }
  if (!ok) return;
  const w = { name, profile: "Vanilla 1.21.4", mode: $("wMode").value + ($("wHard").checked ? ", hardcore" : ""), played: "just now", mb: 0 };
  const steps = switchSteps(w, true);
  worlds.push(w); selected = name;
  document.querySelector('.tabs .btn[data-tab="worlds"]').click();
  runSequence(steps, { world: name, then: () => { worlds.forEach((x) => (x.current = x === w)); w.mb = 34; } });
  $("createForm").reset(); $("wDiff").disabled = false;
};

// ---------------------------------------------------------------- players (owner)
const USER_RE = /^[A-Za-z0-9_]{3,16}$/;
function toast(msg) { $("pToast").textContent = msg; setTimeout(() => { if ($("pToast").textContent === msg) $("pToast").textContent = ""; }, 2500); }
function liveNote() { return running() ? " Applied live." : " Applies at next start."; }
function renderPlayers() {
  const ul = $("playerList"); ul.textContent = "";
  if (S.who !== "owner") return;   // friends never see, or ask about, the list
  players.forEach((p) => {
    const li = document.createElement("li"); li.className = "player";
    const n = document.createElement("span"); n.className = "pn"; n.textContent = p.name;
    const op = document.createElement("button"); op.className = "btn"; op.type = "button";
    op.textContent = "OP"; op.setAttribute("aria-pressed", p.op ? "true" : "false"); op.title = "Operator";
    op.onclick = () => { p.op = !p.op; renderPlayers(); toast((p.op ? "Made " : "Removed op from ") + p.name + "." + liveNote()); };
    const x = document.createElement("button"); x.className = "btn stop"; x.type = "button"; x.textContent = "X";
    x.setAttribute("aria-label", "Remove " + p.name);
    x.onclick = () => { players.splice(players.indexOf(p), 1); renderPlayers(); toast("Removed " + p.name + "." + liveNote()); };
    li.append(headCanvas(p.name), n, op, x);   // head from the player's own skin (or our explorer)
    ul.appendChild(li);
  });
}
$("addForm").onsubmit = (e) => {
  e.preventDefault();
  const name = $("pName").value.trim();
  $("pErr").textContent = "";
  if (!USER_RE.test(name)) { $("pErr").textContent = "Usernames are 3-16 letters, digits or _."; return; }
  if (players.some((p) => p.name.toLowerCase() === name.toLowerCase())) { $("pErr").textContent = "Already on the list."; return; }
  if ($("pVerify").checked && /^no_/i.test(name)) { $("pErr").textContent = "Mojang has no account with that name."; return; }   // demo: "no_..." fails
  players.push({ name, op: false }); $("pName").value = ""; renderPlayers();
  toast("Added " + name + ($("pVerify").checked ? " (account found)." : ".") + liveNote());
};

// ---------------------------------------------------------------- budget (owner)
function renderBudget() {
  const locked = S.st === "locked", pct = locked ? 102 : (S.sp === "none" ? null : Number(S.sp));
  const chip = $("lockChip");
  chip.textContent = locked ? "LOCKED" : "UNLOCKED"; chip.classList.toggle("locked", locked);
  $("bar").className = "bar" + (pct === null ? "" : pct >= 100 ? " red" : pct >= 90 ? " orange" : pct >= 50 ? " amber" : "");
  if (pct === null) {
    $("bSpent").textContent = "$? of $" + CAP; $("bPct").textContent = "--"; $("barFill").style.width = "0%";
    $("bNote").textContent = "No budget update yet this month (Google sends the first within a day). Alerts at 50% and 90%; at 100% the server stops and the page closes.";
    return;
  }
  $("bSpent").textContent = "$" + (CAP * pct / 100).toFixed(2) + " of $" + CAP;
  $("bPct").textContent = pct + "%";
  $("barFill").style.width = Math.min(pct, 100) + "%";
  const crossed = pct >= 90 ? " The 50% and 90% alerts were sent." : pct >= 50 ? " The 50% alert was sent." : "";
  $("bNote").textContent = "As of today 2:05 PM (Google updates spend a few times a day)." + crossed +
    (locked ? " Raise budget_amount and apply to reopen for everyone." : " At 100% the server stops and the page closes.");
}

// ---------------------------------------------------------------- help
const CMDS = [
  ["/gamemode <survival|creative|adventure|spectator> [player]", "Change how you (or someone else) plays: survive, build freely, adventure-map rules, or fly around as a ghost.", "/gamemode creative MossyMiner"],
  ["/whitelist add|remove <player>", "Let someone join, or take them off the list. Prefer Owner tools > Players: it is what the server reloads at every start.", "/whitelist add pixel_pal"],
  ["/whitelist list", "Show everyone who is allowed to join.", "/whitelist list"],
  ["/op <player>  ·  /deop <player>", "Give or take away operator rights (these commands). Like the allowlist, the Players list on the page is the lasting setting.", "/op MossyMiner"],
  ["/tp <player> <other player | x y z>", "Teleport a player to someone else or to exact coordinates.", "/tp MossyMiner BlockFan_42"],
  ["/time set day", "Skip straight to morning.", "/time set day"],
  ["/weather clear", "Stop the rain or thunderstorm.", "/weather clear"],
  ["/difficulty <peaceful|easy|normal|hard>", "Make mobs friendlier or tougher. Hardcore worlds stay on hard.", "/difficulty normal"],
  ["/gamerule keepInventory true", "Keep your items and XP when you die (set false to turn it off again).", "/gamerule keepInventory true"],
  ["/give <player> <item> [amount]", "Hand items to a player. Item names autocomplete with Tab.", "/give MossyMiner minecraft:torch 16"],
  ["/seed", "Show this world's seed, e.g. to make a copy of it elsewhere.", "/seed"],
  ["/kick <player> [reason]", "Send someone off the server for now; they can come back.", "/kick pixel_pal taking a break"],
  ["/ban <player> [reason]", "Stop someone from joining until you undo it with /pardon <player>.", "/ban griefer123 broke the rules"],
];
function renderHelp() {
  const ul = $("cmdList"); ul.textContent = "";
  CMDS.forEach(([syntax, desc, example]) => {
    const li = document.createElement("li"); li.className = "cmd";
    const c = document.createElement("code"); c.textContent = syntax;
    const d = document.createElement("span"); d.className = "d"; d.textContent = desc;
    const ex = document.createElement("span"); ex.className = "ex"; ex.textContent = "e.g. " + example;
    const b = document.createElement("button"); b.className = "btn copy"; b.type = "button"; b.textContent = "COPY";
    b.setAttribute("aria-label", "Copy example: " + example);
    b.onclick = async () => { const ok = await copyText(example); b.textContent = ok ? "COPIED!" : "FAILED"; b.classList.toggle("done", ok); setTimeout(() => { b.textContent = "COPY"; b.classList.remove("done"); }, 1400); };
    li.append(c, b, d, ex); ul.appendChild(li);
  });
}
renderHelp();

// ---------------------------------------------------------------- mockup controls
document.querySelectorAll(".mock button").forEach((b) => b.addEventListener("click", () => {
  const key = Object.keys(b.dataset)[0], v = b.dataset[key];
  b.parentElement.querySelectorAll("button").forEach((x) => x.setAttribute("aria-pressed", x === b ? "true" : "false"));
  if (key === "st") { S.st = v; S.seq = null; showScreen("titleScreen"); } else S[key] = v;
  render(); syncScene(); if (!animating()) paint(0);
}));
// Mockup only: presets, e.g. ?who=owner&st=ready&screen=owner&tab=players&loc=field&me=pixel_pal
function applyQuery() {
  const q = new URLSearchParams(location.search);
  const press = (attr, v) => { const b = document.querySelector('.mock button[data-' + attr + '="' + v + '"]'); if (b) b.click(); };
  ["st", "who", "sp"].forEach((k) => { if (q.has(k)) press(k, q.get(k)); });
  let rebuild = false;
  ["loc", "tod", "weather"].forEach((k) => { if (q.has(k)) { S[k] = q.get(k); rebuild = true; } });
  if (q.has("mo")) { S.motion = q.get("mo") === "on"; S.motionChosen = true; }
  if (q.has("me") && USER_RE.test(q.get("me"))) S.me = q.get("me");
  if (rebuild) applyScene(); else restartLoop();
  if (q.has("screen")) ({ help: $("helpBtn"), owner: $("ownerBtn"), scene: $("sceneBtn") })[q.get("screen")]?.click();
  if (q.has("tab")) document.querySelector('.tabs .btn[data-tab="' + q.get("tab") + '"]')?.click();
  if (q.has("closed")) $("mock").open = false;
  if (q.has("seq")) ({ start: () => $("startBtn").click(), switch: () => { S.st = "ready"; render(); selected = "creative-build"; doSwitch(); } })[q.get("seq")]?.();
}

function init() {
  reduceMQ.addEventListener("change", () => { if (!S.motionChosen) { S.motion = !reduceMQ.matches; restartLoop(); syncScene(); } });
  loadScene(); buildTextures(); buildWorld(S.loc, S.weather === "snow"); resizeCanvas();
  render(); syncScene(); applyScene(); applyQuery();
  if (document.fonts && document.fonts.ready) document.fonts.ready.then(() => { if (!animating()) paint(0); });
  // textures: the viewer's own pack if they chose one before, else textures/; procedural stays as the fallback
  loadSavedPack().then(() => { syncPack(); loadTexturePack(); });
}
