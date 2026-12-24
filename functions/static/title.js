"use strict";
// Browser tab: "<World> · <status>" (plus "· Owner" for the signed-in owner) and an
// icon with a green dot while the server is ready. Built only from the world
// name, the server state and player counts: never the key or player names.

const RUNNING_STATES = ["PROVISIONING", "STAGING", "RUNNING", "REPAIRING"];

function tabStatus(st) {
  const phase = st.phase && st.phase.name;
  if (st.status === "TERMINATED") return st.budget_locked ? "Resting" : "Asleep";
  if (st.status === "STOPPING" || st.status === "SUSPENDING" || phase === "stopping") return "Saving\u2026";
  if (phase === "warn") return "Switching soon";
  if (st.running_world && st.world && st.running_world !== st.world && !st.agent_error) return "Switching\u2026";
  if (st.status === "RUNNING" && st.ready) {
    return Number.isInteger(st.online) && Number.isInteger(st.max) ? "Online " + st.online + "/" + st.max : "Online";
  }
  if (RUNNING_STATES.includes(st.status)) return "Starting\u2026";
  return "Offline";
}

function tabTitle(st) {
  if (!st) return "Minecraft server";
  const w = String(st.running_world || st.world || "server");
  const name = w.charAt(0).toUpperCase() + w.slice(1);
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
