"use strict";
// Browser tab: "<World> · <status>" (plus "· Owner" for the signed-in owner) and an
// icon with a green dot while the server is ready. Built only from the world's
// display name, the server state and player counts: never the key or player names.

const RUNNING_STATES = ["PROVISIONING", "STAGING", "RUNNING", "REPAIRING"];

// Where a stop has got, from the status (and, for the moment between the click and the server's
// answer, from this page having just asked): null when nothing is stopping, else
//   "asking"  Stop server was pressed on this page; the server hasn't answered yet
//   "saving"  the VM's agent is saving the world and stopping the game server (halting)
//   "map"     the game server is down and the VM is still on, drawing the map (resting);
//             Start brings the game straight back
//   "off"     the VM itself is switching off (with no map, the world is saved in this step)
// A budget stop that leaves the VM drawing the map keeps its own words (RESTING), not these.
function stopPhase(st, asked) {
  if (!st) return asked ? "asking" : null;
  if (st.status === "TERMINATED") return null;
  if (st.status === "STOPPING" || st.status === "SUSPENDING") return "off";
  if (st.resting) return st.budget_locked ? null : "map";
  if (st.status === "RUNNING" && st.halting) return "saving";
  return asked ? "asking" : null;
}

// A failed POST /api/stop that may still have stopped the server: Google Cloud took too long (504,
// the page's OpTimeout) or no answer came back at all (no status: the connection dropped). Anything
// else (a refusal with a status) means it didn't stop.
function stopUnsure(e) {
  const code = e && e.status;
  return !code || code === 504;
}

// A plain start already under way when this page sees it: begun before a reload, in another tab or
// on another device, or by the game's own wake. The loading screen (the dirt one) follows it then,
// as it does a start pressed here. Not a world switch, a stop, the map being drawn or a restore.
function startUnderWay(st) {
  if (!st || st.restoring || st.agent_error) return false;
  if (st.status === "PROVISIONING" || st.status === "STAGING") return true;
  const phase = st.phase && st.phase.name;
  return st.status === "RUNNING" && !st.ready && !st.resting && !st.halting && !st.pending
    && !["warn", "stopping", "error"].includes(phase)
    && !(st.running_world && st.world && st.running_world !== st.world);
}

function tabStatus(st) {
  const phase = st.phase && st.phase.name;
  if (st.status === "TERMINATED" || (st.resting && st.budget_locked)) return st.budget_locked ? "Resting" : "Asleep";
  if (stopPhase(st, false)) return "Stopping\u2026";
  if (phase === "stopping") return "Saving\u2026";
  if (phase === "warn") return "Switching soon";
  if (st.running_world && st.world && st.running_world !== st.world && !st.agent_error) return "Switching\u2026";
  if (st.status === "RUNNING" && st.ready) {
    return Number.isInteger(st.online) && Number.isInteger(st.max) ? "Online " + st.online + "/" + st.max : "Online";
  }
  if (RUNNING_STATES.includes(st.status)) return "Starting\u2026";
  return "Offline";
}

// A world's display name. The server sends one for every world (world_title,
// running_world_title, worlds[].title); a folder name without one, e.g. from an older
// server, is made presentable the same way the server does it: "my-world" -> "My World".
function defaultTitle(folder) {
  const f = String(folder || "");
  return f.split("-").filter(Boolean).map((p) => p.charAt(0).toUpperCase() + p.slice(1)).join(" ") || f;
}
function worldTitle(st, folder) {
  if (!st || !folder) return defaultTitle(folder);
  if (folder === st.running_world && typeof st.running_world_title === "string" && st.running_world_title) return st.running_world_title;
  if (folder === st.world && typeof st.world_title === "string" && st.world_title) return st.world_title;
  const w = Array.isArray(st.worlds) ? st.worlds.find((x) => x && x.name === folder) : null;
  return (w && typeof w.title === "string" && w.title) || defaultTitle(folder);
}
// The title for the screen and the tab: the world that is running, else the current one.
function shownTitle(st) {
  return st ? worldTitle(st, st.running_world || st.world) : "";
}
// What may be remembered and drawn before the server answers (localStorage is this
// origin's, but it is still checked like any input): short, no control characters.
function okTitle(t) {
  return typeof t === "string" && t.length > 0 && t.length <= 128 && !/[\u0000-\u001f\u007f-\u009f\u2028\u2029]/.test(t);
}

function tabTitle(st) {
  if (!st) return "Minecraft server";
  const name = shownTitle(st) || "Server";
  return name + " \u00b7 " + tabStatus(st) + (st.role === "owner" ? " \u00b7 Owner" : st.role === "moderator" ? " \u00b7 Moderator" : "");
}

function tabOnline(st) {
  return !!st && tabStatus(st).startsWith("Online");
}

function setTab(st) {
  const title = tabTitle(st);
  if (document.title !== title) document.title = title;
  const icon = document.getElementById("iconSvg");
  const href = tabOnline(st) ? "/static/favicon-online.svg" : "/static/favicon.svg";
  if (icon && icon.getAttribute("href") !== href) icon.setAttribute("href", href);
}

// The raw IP to show as a fallback under the fixed name (DuckDNS), or "" when
// the address shown already is the IP. ipFallbackRow: keep the row's space
// whenever a fixed name is in use, so it never makes the layout jump.
function ipFallback(st) {
  return st && st.fixed_name && st.address && st.ip_address && st.ip_address !== st.address ? String(st.ip_address) : "";
}

function ipFallbackRow(st) {
  return !!(st && st.fixed_name);
}
