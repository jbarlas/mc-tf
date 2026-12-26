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

// ---- waypoint presets (Server settings > Worlds; the rules are the server's: functions/waypoints.py)
// A preset is [word, icon, display, name]: a word players add to !save (+home) that fills in the
// icon and the display of a new waypoint, and its name if none was typed.
const PRESET_MAX = 12, PRESET_OWNED = "{player}'s ";
const PRESET_START = [["home", "home", "prominent", "{player}'s home"], ["base", "base", "normal", "base"], ["portal", "portal", "normal", "portal"],
  ["farm", "farm", "normal", "farm"], ["mine", "mine", "normal", "mine"], ["village", "village", "normal", "village"], ["loot", "loot", "normal", "loot"]];
// What is wrong with a list of presets, in the owner's words ("" if nothing). The server decides;
// this only answers before the round trip.
// Server settings > Map: the one line under each switch.
// seed: "yes" if the server has this world's seed to give, "no" if not yet (it is read at the
// next map update, and only the current world's is given out), "" while that is not known.
function mapSpoilSay(on, seed) {
  if (!on) return "The map shows only what players have explored.";
  if (seed === "no") return "Allowed. Predictions appear after the next map update.";
  if (seed === "yes") return "Allowed. Everyone with the link can get this world's seed. Predicted layers are not on the map yet.";
  return "Allowed.";
}
// names: whether friends are shown who is online at all (show_online_names_to_friends).
function mapPosSay(on, names) {
  if (!names) return "Friends are not shown who is online (show_online_names_to_friends is off), so they see no players on the map" + (on ? " even with this on." : ".");
  return on ? "Friends see where online players are." : "Friends see no players on the map.";
}
function presetProblem(list, icons) {
  if (list.length > PRESET_MAX) return "At most " + PRESET_MAX + " presets.";
  const seen = new Set();
  for (const [word, icon, display, name] of list) {
    if (!/^[a-z0-9]{1,12}$/.test(word)) return (word ? '"' + word + '": a' : "A") + " word is 1 to 12 small letters or numbers.";
    if (word === "big" || word === "normal") return "+" + word + " already sets the display. Pick another word.";
    if (seen.has(word)) return "There are two presets with the word " + word + ".";
    seen.add(word);
    if ((icons && !icons.includes(icon)) || (display !== "normal" && display !== "prominent")) return "+" + word + ": pick one of the icons, and Normal or Prominent.";
    const rest = (name.startsWith(PRESET_OWNED) ? name.slice(PRESET_OWNED.length) : name).replace(/ +/g, " ").trim();
    if (!rest || rest.length > 20 || !/^[A-Za-z0-9 _'\-]+$/.test(rest)) return "+" + word + ": a name is 1 to 20 letters, numbers, spaces, - _ or ', and may start with {player}'s.";
  }
  return "";
}
// A preset's name as the server keeps it (runs of spaces become one).
function presetName(name) {
  const owned = name.startsWith(PRESET_OWNED);
  return (owned ? PRESET_OWNED : "") + (owned ? name.slice(PRESET_OWNED.length) : name).replace(/ +/g, " ").trim();
}
// What a player gets from one, as a line: `!save +home` makes "mossy_fox's home": home icon, prominent.
function presetTry(p, player) {
  return "!save +" + p[0] + ' makes "' + presetName(p[3]).replace("{player}", player) + '": ' + p[1] + " icon, " + p[2] + ".";
}

// The small line under a world's name. `detail`: this visitor sees seeds and sizes (the owner).
function worldMeta(w, detail, known, now) {
  const parts = detail
    ? [w.mode + (w.hardcore ? ", hardcore" : ""), w.difficulty, fmtAgo(w.played, known, now), fmtSize(w.mb), w.seed ? "seed " + w.seed : "",
       // A world's name is its display name; folders are the server's business. The one exception:
       // a folder found on the disk has no other name yet, so the owner sees which one it is.
       w.found_on_disk ? "folder " + w.name : ""]
    : [fmtAgo(w.played, known, now)];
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
function playButton(title, isCurrent, isRunning, isQueued) {
  const name = String(title).toUpperCase();   // the button is all capitals, the world's name included
  if (isQueued && isRunning) return { text: name + " IS BEING MADE", off: true };   // asked for while the server was off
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
function zipLine(title) { return "A .zip of " + (title || "the world") + " as it is right now (not a backup). It is made on the server."; }
// Why the download can't be asked for right now ("" when it can). With the server off it CAN:
// the request is queued and the server is started for it (zipOff says when that is the case).
function zipWhy(st) {
  if (!st) return "Waiting for the server's status.";
  if (st.restoring) return "A backup is being restored. Try again when that is done.";
  if (["STOPPING", "SUSPENDING", "SUSPENDED"].includes(st.status)) return "The server is stopping. Try again in a minute.";
  return "";
}
function zipOff(st) { return !!st && st.status === "TERMINATED"; }

// ---- Asked for while the server is off: it is started, and the request runs when it is up
const OFF_ASK = {
  create: "The server is off. Start it and create the world when it's ready?",
  zip: "The server is off. Start it and zip the world when it's ready?",
};
const STOPPING_ASK = "The server is stopping. Create the world as soon as it has stopped? (Keep this page open until then.)";
// One line for each thing that is waiting: [text, can it still be cancelled, the cancel button's word].
// q: {title, state} from the status ("waiting" | "running" | "failed"), or state "stopping" for
// the one the page itself holds until the server has stopped.
// q.cancel: may this person take it back (whoever asked for it, or the owner).
function queuedLine(kind, q) {
  const name = "\u201c" + q.title + "\u201d", line = queuedText(kind, q, name);
  return q.cancel === false ? [line[0], false, ""] : line;
}
function queuedText(kind, q, name) {
  // Taken out by the server before it ran: whoever asked for it lost their role first.
  if (q.state === "dropped") return ["Dropped: " + (kind === "create" ? "create world " : "download of ") + name + " \u2014 " + (q.why || "its author is no longer a moderator") + ".", false, ""];
  if (kind === "create") {
    if (q.state === "stopping") return ["Queued: create world " + name + " \u2014 sent as soon as the server has stopped. Keep this page open.", true, "CANCEL"];
    if (q.state === "failed") return ["Couldn't create " + name + ": the server already has a folder under its name that this page didn't make. Remove it here and make it again under a different name.", true, "REMOVE"];
    if (q.state === "running") return ["Creating world " + name + " now.", false, ""];
    return ["Queued: create world " + name + " \u2014 runs when the server is up.", true, "CANCEL"];
  }
  if (q.state === "running") return ["The download of " + name + " is about to start.", false, ""];
  return ["Queued: download of " + name + " \u2014 runs when the server is up.", true, "CANCEL"];
}

// ---- Names: a world's display name is what people know it by, so each world needs its own
// Compared like the server does (title_key in main.py): compatibility forms folded together
// (fullwidth letters, ligatures), case ignored, trimmed, inner spaces as one.
const nameKey = (t) => String(t).normalize("NFKC").toLowerCase().normalize("NFKC").trim().replace(/\s+/g, " ");
const sameName = (a, b) => nameKey(a) === nameKey(b);
// Is `title` the name of a world in `worlds` (each {name, title}), other than the one in folder `but`?
function nameTaken(worlds, title, but) { return (worlds || []).some((w) => w.name !== but && sameName(w.title || "", title)); }
const NAME_TAKEN = "Another world is already called that. Pick a different name.";
// Typed to confirm a delete or a restore: the world's name, capitals aside.
function typedName(typed, title) { return !!title && sameName(typed, title); }

// ---- Drafts: what was being typed in a Server settings form, kept in this browser until it is saved
// Under a key per form and per person (`who`: the server's opaque id for the signed-in account).
// Only what the form holds: names and settings, nothing secret.
const DRAFT_DAYS = 30;
const DRAFT_FIELDS = {
  create: { title: 64, seed: 32, mode: 16, difficulty: 16, level_type: 16, hardcore: true },
  rename: { name: 32, title: 64 },
  player: { name: 16 },
};
function draftKey(who, form) { return "mc-draft:" + who + ":" + form; }
// What was stored, checked like anything else read from storage: the known fields, of the
// right kind and length, and not older than DRAFT_DAYS. null if there is nothing worth restoring.
function cleanDraft(form, v, now) {
  const fields = DRAFT_FIELDS[form];
  if (!fields || !v || typeof v !== "object" || typeof v.at !== "number" || !(now - v.at < DRAFT_DAYS * 86400000) || v.at > now + 60000) return null;
  const out = {};
  for (const k of Object.keys(fields)) {
    if (fields[k] === true) { if (v[k] === true) out[k] = true; }
    else if (typeof v[k] === "string" && v[k] && v[k].length <= fields[k]) out[k] = v[k];
  }
  return Object.keys(out).length ? out : null;
}
// Is there anything in a new-world draft beyond the form's own defaults?
function draftWorthKeeping(form, d) {
  if (form === "create") return !!(d.title || d.seed || d.hardcore || (d.mode && d.mode !== "survival") || (d.difficulty && d.difficulty !== "normal") || (d.level_type && d.level_type !== "normal"));
  if (form === "rename") return !!(d.name && d.title);
  return !!d.name;
}

// ---- New world
// `profile` is the server's own type and version, e.g. "Forge 1.20.1" (every world uses it).
function newWorldLine(profile) { return "New worlds use this server's Minecraft" + (profile ? ": " + profile + "." : "."); }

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
