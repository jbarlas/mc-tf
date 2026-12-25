"use strict";
// Words and small decisions for the tools screens (Server settings, Worlds).
// Plain functions of their arguments: no page, no network, so tests can run them as they are
// (tests/test_tools.py). app.js puts what they return on the page with textContent.

function fmtSize(mb) { return mb == null ? "" : mb >= 1000 ? (mb / 1000).toFixed(1) + " GB" : mb + " MB"; }

// "today 23:15", "yesterday 23:15", or the date and time: when a kept report was made.
function fmtAsOf(ts, now) {
  const d = new Date(ts * 1000), day = (x) => new Date(x.getFullYear(), x.getMonth(), x.getDate()).getTime();
  const days = Math.round((day(new Date(now || Date.now())) - day(d)) / 86400000);
  return (days === 0 ? "today " : days === 1 ? "yesterday " : d.toLocaleDateString() + " ") + d.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
}

// Last played and sizes come from the running server. `known`: there is a report (live, or
// kept from before it stopped). Without one the row says nothing about it, rather than something false.
function fmtAgo(ts, known, now) {
  if (!ts) return known ? "not played yet" : "";
  const d = ((now || Date.now()) / 1000 - ts) / 86400;
  return d < 1 ? "played today" : d < 2 ? "played yesterday" : d < 30 ? "played " + Math.floor(d) + " days ago" : "played " + new Date(ts * 1000).toLocaleDateString();
}

// The small line under a world's name. `detail`: this visitor sees seeds and sizes (the owner).
function worldMeta(w, detail, known, now) {
  const parts = detail
    ? [w.mode + (w.hardcore ? ", hardcore" : ""), w.difficulty, fmtAgo(w.played, known, now), fmtSize(w.mb), w.seed ? "seed " + w.seed : "", "folder " + w.name]
    : [fmtAgo(w.played, known, now), "folder " + w.name];
  return parts.filter(Boolean).join(" \u00b7 ");
}

// Under the list: a kept report says when it was made; no report at all says why the figures are missing.
function worldsNote(report, now) {
  if (report && report.live) return "";
  return report ? "Last played and sizes as of " + fmtAsOf(report.at, now) + " (the server is off)."
    : "Last played and sizes show while the server is running.";
}

function diskText(disk) {
  return disk ? (disk.used_mb / 1000).toFixed(1) + " GB of " + (disk.total_mb / 1000).toFixed(0) + " GB" : "shows while the server is running";
}

// The Worlds pane's main button: one verb whatever the state. The world that is running
// can't be played "again", so the button says so instead of offering it.
function playButton(title, isCurrent, isRunning) {
  const name = String(title).toUpperCase();   // the button is all capitals, the world's name included
  return isCurrent && isRunning ? { text: name + " IS RUNNING", off: true } : { text: "PLAY " + name, off: false };
}

// ---- questions asked before something that disconnects people or can't be taken back lightly
const peopleOnline = (n) => n + (n === 1 ? " player is" : " players are") + " online";
function stopWarning(n) { return peopleOnline(n) + ". Stopping saves the world and disconnects them."; }
// Switching worlds, and creating one while the server runs (both restart Minecraft).
function switchWarning(n, title) {
  return peopleOnline(n) + " on " + title + ". They get a 30-second warning in chat, then the world is saved and they're disconnected.";
}
function removeWarning(name) { return "Remove " + name + "? They won't be able to join until someone adds them again."; }
function opWarning(name) { return "Make " + name + " an operator? Operators can do anything in the game, including stopping the server."; }

// ---- Backups > Download the current world
function zipLine(title) { return "A .zip of " + (title || "the world") + " as it is right now (not a backup). The server must be running."; }
// Why the download can't be asked for right now ("" when it can): the world is zipped on the server itself.
function zipWhy(st) {
  if (!st || st.status !== "RUNNING") return "Start the server first: the world is zipped on the server.";
  return st.agent && st.running_world ? "" : "The server is still starting. Try again when it says READY.";
}

// ---- New world
// `profile` is the server's own type and version, e.g. "Forge 1.20.1" (every world uses it).
function newWorldLine(profile) { return "New worlds use this server's Minecraft" + (profile ? ": " + profile + "." : "."); }
// Why a folder name is refused, said for what was typed ("My World" is what most people try first).
function nameProblem(name) {
  if (!name) return "Type a folder name.";
  if (/[A-Z]/.test(name)) return "Lowercase letters only (the display name below can have capitals).";
  if (/\s/.test(name)) return "No spaces: use dashes, e.g. " + name.trim().toLowerCase().replace(/\s+/g, "-").replace(/[^a-z0-9-]/g, "").slice(0, 32) + ".";
  if (name.length < 2) return "At least 2 characters.";
  return "Lowercase letters, digits and dashes only, starting with a letter or digit (2-32 characters).";
}

// ---- Players
const NO_PLAYERS = "Nobody is on the list yet, so nobody can join. Add a Minecraft username below.";

// ---- Budget and Activity
// "$4.50 of $15.00"; before Google's first figure of the month, the limit alone (never "? of").
function budgetSpent(b) {
  const money = (cents) => (b.currency === "USD" ? "$" : b.currency + " ") + (cents / 100).toFixed(2);
  return b.spent_cents == null || !(b.amount > 0) ? "No figure yet \u00b7 limit " + money(b.amount * 100)
    : money(b.spent_cents) + " of " + money(b.amount * 100);
}
// Nothing to show: the history lives on the server, and this page only has what it has seen
// since it last woke up. So an empty Activity tab is not lost data.
function activityEmpty(isRunning) {
  return isRunning ? "No report from the server yet. Activity shows up about a minute after the server starts."
    : "Play history shows here while the server is running.";
}
const HOURS_NOTE = "Hours are a little lower than Google's bill (start-up time isn't counted).";

// ---- Plain words for the tools (no "allowlist", "snapshot", "agent" or bare variable names)
// A backup row: "world: World \u00b7 2.2 GB \u00b7 made while the server was running".
function backupMeta(b, title) {
  return [title ? "world: " + title : "", fmtSize(b.mb), b.live ? "made while the server was running" : "made while the server was off",
    b.ready ? "" : "still saving..."].filter(Boolean).join(" \u00b7 ");
}
function budgetChip(locked) { return locked ? "CLOSED (BUDGET)" : "OPEN"; }
const BUDGET_FULL = "At 100% the server stops and friends see RESTING until next month.";
const BUDGET_REOPEN = "To reopen for everyone: raise budget_amount in terraform.tfvars and run ./scripts/tf.sh apply.";
function friendsNote(canSwitch) {
  return canSwitch ? "Friends can also switch worlds (friends_can_switch_worlds = true in terraform.tfvars)."
    : "Friends can start the current world only. To let them switch worlds: set friends_can_switch_worlds = true in terraform.tfvars and run ./scripts/tf.sh apply.";
}

// ---- Which Minecraft a friend needs (title-screen corner, How to join)
// From the server's configuration (st.mc), so it doesn't change between asleep and running.
// Only these types need something installed on the player's side; Paper and the like take a plain game.
const MOD_LOADERS = { FORGE: "Forge", NEOFORGE: "NeoForge", FABRIC: "Fabric", QUILT: "Quilt" };
function mcNeeds(st) {
  const mc = (st && st.mc) || {}, ok = /^[0-9]{1,2}(\.[0-9]{1,3}){1,2}$/;
  let version = ok.test(mc.version || "") ? mc.version : "";
  if (!version && st && typeof st.version === "string") { const m = st.version.match(/[0-9]{1,2}(\.[0-9]{1,3}){1,2}/); if (m) version = m[0]; }   // not pinned: what the running server says
  return { version, loader: MOD_LOADERS[String(mc.type || "").toUpperCase()] || "" };
}
// Corner of the title screen: "Minecraft 1.20.1 \u00b7 Forge", or plain "Minecraft 1.20.1".
function mcLabel(st) {
  if (!st) return "";
  const n = mcNeeds(st);
  return "Minecraft" + (n.version ? " " + n.version : "") + (n.loader ? " \u00b7 " + n.loader : "");
}
// How to join, after "Open Minecraft Java Edition": the version, and the mod loader if there is one.
function mcStepNote(st) {
  const n = mcNeeds(st), v = n.version ? " " + n.version : "";
  if (n.loader) return v + " (this server uses " + n.loader + ": install " + n.loader + v + ", and ask the owner which mods you need)";
  return n.version ? ", version " + n.version : "";
}

// ---- The Google sign-in running out (about an hour)
const SIGNED_OUT_TEXT = "Signed out after an hour. Sign in again to get your tools back.";
// `was`: { staff, expired } after the previous status. Expired = this tab had the tools and the
// server now has no valid sign-in for it. That is "needed" in practice: the browser drops the
// sign-in cookie a few seconds before the token inside it would be judged "invalid". SIGN OUT
// resets `was` itself, so pressing it is not "expired"; nor is an account that isn't staff
// ("denied"): there is nothing to get back.
function signinWatch(was, st) {
  const si = st && st.signin, isStaff = !!st && (st.role === "owner" || st.role === "moderator");
  if (isStaff) return { staff: true, expired: false };
  if (was && was.staff && si && (si.state === "invalid" || si.state === "needed")) return { staff: true, expired: true };
  return { staff: false, expired: false };
}

// ---- Keyboard: which tab an arrow key goes to (-1: not a key the tab bar handles). Wraps round.
function nextTab(key, at, count) {
  if (count < 1 || at < 0) return -1;
  if (key === "ArrowRight") return (at + 1) % count;
  if (key === "ArrowLeft") return (at - 1 + count) % count;
  if (key === "Home") return 0;
  if (key === "End") return count - 1;
  return -1;
}

// ---- The page key, remembered on this device
// The key arrives in the link's fragment (#k=...). Once the server has answered for it, it is
// kept on this device, so opening the bare address later works too; it is then put back in the
// fragment (never a query string), so the address bar still holds a link that can be copied.
// Where it can come from, first match wins: the link itself; this tab (the way back from
// Google lands on the bare address); this device. The browser's parts are passed in:
//   env.link        the key in the address's fragment, or ""
//   env.tab         this tab's storage,   { get(name), set(name, value), del(name) }
//   env.device      this device's storage, the same shape
//   env.setFragment(text)   replace the address's fragment ("" removes it)
function keyKeeper(env) {
  const ok = (k) => (typeof k === "string" && k.length > 0 && k.length <= 256 ? k : "");
  const link = ok(env.link), tab = ok(env.tab.get("mc-k")), device = ok(env.device.get("mc-key"));
  const key = link || tab || device, from = link ? "link" : tab ? "tab" : device ? "device" : "";
  if (key && !link) env.setFragment("#k=" + encodeURIComponent(key));
  return {
    key, from,
    remembered: () => ok(env.device.get("mc-key")) !== "",
    // The server answered for this key: keep it on this device (not if this tab was told to forget it).
    accepted() { if (key && !env.tab.get("mc-forget") && env.device.get("mc-key") !== key) env.device.set("mc-key", key); },
    // The server doesn't know this key. Forget it wherever it was kept; a different key that
    // this device holds (the link was a wrong or old one) is left alone.
    rejected() {
      if (env.device.get("mc-key") === key) env.device.del("mc-key");
      env.tab.del("mc-k");
      if (key && !link) env.setFragment("");
    },
    // "Forget this link on this device": the open tab keeps working, nothing is kept for next time.
    forget() { env.device.del("mc-key"); env.tab.set("mc-forget", "1"); },
  };
}

// ---- Themed tooltip (controls.js): where it goes on the screen
// `a` is the box of the thing it describes, w/h the tooltip's size, vw/vh the window's, all in
// px. Above the thing and centred on it (or below, when `prefer` is "below": for a button with
// something worth reading just above it); the other side when there is no room; and never off
// an edge: pushed back inside sideways, so a button in a corner keeps its whole tooltip.
function placeTip(a, w, h, vw, vh, prefer) {
  const GAP = 10, EDGE = 6;   // EDGE leaves room for the tooltip's outline and hard shadow
  const above = a.top - GAP - h, below = a.bottom + GAP;
  const fitsAbove = above >= EDGE, fitsBelow = below + h <= vh - EDGE;
  const side = prefer === "below" && fitsBelow ? "below" : fitsAbove ? "above" : fitsBelow ? "below" : a.top >= vh - a.bottom ? "above" : "below";
  const clamp = (v, lo, hi) => Math.max(lo, Math.min(v, hi));   // too big to fit: starts at the near edge
  return { side,
    left: Math.round(clamp((a.left + a.right) / 2 - w / 2, EDGE, vw - EDGE - w)),
    top: Math.round(clamp(side === "above" ? above : below, EDGE, vh - EDGE - h)) };
}
