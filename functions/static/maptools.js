"use strict";
// World map: its words and small decisions, kept apart from the screen (map.js) so the tests can
// run them with node (tests/test_mapui.py). Nothing here touches the page or the network.
// The icons are our own 7x7 bitmaps. No Mojang asset is involved anywhere on the map.

// Screen pixels a block: from 8 blocks a pixel out to 16 pixels a block in (drawn crisp, never blurred).
const MAP_TILE = 512, MAP_MIN_S = 0.125, MAP_MAX_S = 16;
const MAP_DIMS = ["over", "nether", "end"];
const MAP_DIM_NAME = { over: "Overworld", nether: "Nether", end: "The End" };
const MAP_DIM_SHORT = { over: "Over", nether: "Nether", end: "End" };
// Unexplored land (no chunk in the save, so nothing was drawn): a dark fog, two tones and a speck.
const MAP_FOG = { over: ["#151826", "#1b1f30", "#262b40"], nether: ["#1a0c0c", "#221010", "#301818"], end: ["#0b0a14", "#110f1d", "#1c1930"] };
// The group the design keeps for stage 2, shown closed and locked: nothing in it exists yet, and
// nothing about it is asked of the server.
const MAP_LOCKED = { id: "spoil", title: "Spoilers", state: "off for this world",
  note: "Switched off for this world. Spoilers would show what nobody has found yet: places not visited, and caves no one has entered. Nobody is sent any of it." };
// group: real = read from the save or reported by the server; tool = drawn by the page.
// perm: the server sends the data only to who may see it (PERMS in main.py); this just hides the row.
// "waypoints": places saved with !save in the game, and pins dropped on this page by the owner or
// a moderator (GET /api/map/waypoints; the contract is at the top of functions/waypoints.py).
// Stage 2 adds a "spoil" group here (unvisited caves, and what is worked out from the seed).
// It is not built: nothing on this map comes from a seed.
const MAP_LAYERS = [
  { id: "terrain", group: "real", label: "Terrain", col: "#6fa544", dims: MAP_DIMS },
  { id: "players", group: "real", label: "Players", col: "#ffd36b", dims: MAP_DIMS, live: true, perm: "map.positions" },
  { id: "spawn", group: "real", label: "World spawn", col: "#ff6b5e", dims: ["over"] },
  { id: "portals", group: "real", label: "Portals built", col: "#c58bff", dims: ["over", "nether"] },
  { id: "waypoints", group: "real", label: "Waypoints", col: "#ff9be0", dims: MAP_DIMS },
  { id: "beds", group: "real", label: "Beds", col: "#ff9c8f", dims: ["over"], perm: "map.beds" },
  { id: "grid", group: "tool", label: "Chunk grid", col: "#cfcfcf", dims: MAP_DIMS },
];
const MAP_GROUPS = [["real", "Explored"], ["tool", "Tools"]];
// What is on when the map opens: only what people have already seen for themselves, and the
// places they chose to share.
const MAP_DEFAULT_ON = ["terrain", "players", "spawn", "portals", "waypoints"];
// The layers a device that remembered its choices before waypoints existed had been offered.
const MAP_LAYERS_BEFORE = ["terrain", "players", "spawn", "portals", "beds", "grid"];
const MAP_ICON = {
  portals: [".#####.", ".#...#.", ".#...#.", ".#...#.", ".#...#.", ".#...#.", ".#####."],
  spawn: ["...#...", "...#...", "...#...", "###.###", "...#...", "...#...", "...#..."],
  beds: [".......", "#......", "##.....", "#######", "#######", "#.....#", "#.....#"],
  terrain: [".......", "...#...", "..###..", ".##.##.", "##...##", "#######", "#######"],
  grid: ["..#..#.", "#######", "..#..#.", "..#..#.", "#######", "..#..#.", "..#..#."],
  waypoints: [".#####.", ".#####.", ".#####.", ".#.....", ".#.....", ".#.....", "###...."],
  players: [".#####.", ".#####.", ".#.#.#.", ".#####.", ".##.##.", ".#####.", "......."],
};
const MAP_COMPASS = ["N", "NE", "E", "SE", "S", "SW", "W", "NW"];

// Which level of tiles to draw at `s` screen pixels a block: the most detailed one that is not
// finer than the screen (level 0 is one pixel a block; each level above halves it).
function mapLevel(s, levels) { let l = 0; while (l < levels && s * (2 << l) <= 1.0001) l++; return l; }
// The tiles of a level that a view touches: {x0, x1, z0, z1, size} (size: blocks along a tile).
function mapTilesInView(cx, cz, s, w, h, level) {
  const size = MAP_TILE << level;
  return { size, x0: Math.floor((cx - w / 2 / s) / size), x1: Math.floor((cx + w / 2 / s) / size),
           z0: Math.floor((cz - h / 2 / s) / size), z1: Math.floor((cz + h / 2 / s) / size) };
}
function mapBearing(dx, dz) { return MAP_COMPASS[(Math.round(Math.atan2(dx, -dz) / (Math.PI / 4)) + 8) % 8]; }
function mapFmt(n) { return Math.round(n).toLocaleString("en-US"); }
// A place seen from another dimension: the Nether is the Overworld divided by 8. null: no way across.
// `exact`: not rounded down to a whole block (for measuring; a block shown to someone is whole).
function mapConvert(p, from, to, exact) {
  if (from === to) return { x: p.x, z: p.z };
  if (from === "over" && to === "nether") return exact ? { x: p.x / 8, z: p.z / 8 } : { x: Math.floor(p.x / 8), z: Math.floor(p.z / 8) };
  if (from === "nether" && to === "over") return { x: p.x * 8, z: p.z * 8 };
  return null;
}
// The distance sign: its three lines for a start and an end in the dimension being looked at.
function mapMeasure(o, t, dim) {
  const d = Math.hypot(t.x - o.x, t.z - o.z);
  // Under half a block there is no direction to give.
  return { title: d < 0.5 ? "Right here" : mapFmt(d) + " blocks " + mapBearing(t.x - o.x, t.z - o.z), route: o.name + " to " + t.name,
           other: dim === "over" ? mapFmt(d / 8) + " blocks through the Nether" : dim === "nether" ? mapFmt(d * 8) + " blocks in the Overworld" : "" };
}
// Layers offered in a dimension to someone with these permissions (`can` answers for one).
function mapLayersFor(dim, can) { return MAP_LAYERS.filter((l) => l.dims.includes(dim) && (!l.perm || can(l.perm))); }
// "Measure from": the players the visitor is shown, world spawn, a clicked point. Only starts
// that have a place in `dim` (the End and the other two share no coordinates), so whichever is
// chosen, a click measures.
function mapOrigins(players, dim, hasSpawn) {
  const out = players.filter((p) => mapConvert(p, p.dim, dim)).map((p) => ({ id: "p:" + p.name, label: p.name + (p.dim !== dim ? " (in " + MAP_DIM_NAME[p.dim] + ")" : "") }));
  if (hasSpawn && dim !== "end") out.push({ id: "spawn", label: "World spawn" });
  out.push({ id: "point", label: "A point I click" });
  return out;
}
// Where measuring starts, in `dim`: {x, z, name}, or null if that start has no place there.
function mapOriginPos(origin, dim, players, spawn, point) {
  if (origin === "point") return point ? { x: point.x, z: point.z, name: "Clicked point" } : null;
  if (origin === "spawn") {
    const c = spawn && mapConvert(spawn, "over", dim, true);
    return c ? { x: c.x, z: c.z, name: dim === "over" ? "World spawn" : "Spawn (÷8)" } : null;
  }
  const p = players.find((q) => "p:" + q.name === origin);
  const c = p && mapConvert(p, p.dim, dim, true);
  if (!c) return null;
  return { x: c.x, z: c.z, name: p.name + (p.dim === dim ? "" : p.dim === "over" ? " (÷8)" : " (×8)") };
}
function mapAgo(seconds) {
  if (!(seconds >= 0)) return "";
  if (seconds < 90) return "just now";
  if (seconds < 3600 * 1.5) return Math.round(seconds / 60) + " min ago";
  if (seconds < 86400 * 1.5) return Math.round(seconds / 3600) + " h ago";
  return Math.round(seconds / 86400) + " days ago";
}
function mapStamp(at, now, live) {
  if (!at) return "";
  return "Terrain as of " + mapAgo(now - at) + (live ? " · players live" : "");
}
// What this device remembered (menu open or closed, which layers are ticked, which groups are
// folded). Read back as untrusted: only known ids and booleans survive. `known` is the layers
// the device had been offered when it saved: one added since starts as its default says.
function mapPrefs(raw, phone) {
  let p = null; try { p = JSON.parse(raw || "null"); } catch (e) { p = null; }
  const ids = MAP_LAYERS.map((l) => l.id), ok = p && typeof p === "object" && !Array.isArray(p);
  const known = ok && Array.isArray(p.known) ? p.known : MAP_LAYERS_BEFORE;
  const on = ok && Array.isArray(p.on) ? p.on.filter((id) => ids.includes(id)).concat(MAP_DEFAULT_ON.filter((id) => !known.includes(id))) : MAP_DEFAULT_ON.slice();
  const g = ok && p.groups && typeof p.groups === "object" ? p.groups : {};
  return { menu: ok && typeof p.menu === "boolean" ? p.menu : !phone, on: Array.from(new Set(on)),
           groups: { real: g.real !== false, tool: g.tool !== false } };
}
// Where the map looks first in a dimension: world spawn, else the middle of what has been drawn.
function mapCenter(map, dim) {
  const c = map && map.spawn && mapConvert(map.spawn, "over", dim);
  const tiles = map && map.dims && map.dims[dim] ? Object.keys(map.dims[dim].tiles["0"] || {}) : [];
  if (c && (dim !== "end")) return c;
  if (!tiles.length) return { x: 0, z: 0 };
  let x0 = Infinity, x1 = -Infinity, z0 = Infinity, z1 = -Infinity;
  tiles.forEach((k) => { const [x, z] = k.split("_").map(Number); x0 = Math.min(x0, x); x1 = Math.max(x1, x); z0 = Math.min(z0, z); z1 = Math.max(z1, z); });
  return { x: (x0 + x1 + 1) * MAP_TILE / 2, z: (z0 + z1 + 1) * MAP_TILE / 2 };
}
// The markers of a dimension that are switched on: [{layer, x, z, name, id}].
function mapMarkers(map, dim, on, players, waypoints) {
  const out = [], m = (map && map.markers && map.markers[dim]) || {};
  if (on.has("spawn") && dim === "over" && map && map.spawn) out.push({ layer: "spawn", x: map.spawn.x, z: map.spawn.z, name: "World spawn", id: "spawn" });
  if (on.has("portals")) (m.portals || []).forEach((p) => out.push({ layer: "portals", x: p[0], z: p[2], name: "Portal at " + p[0] + ", " + p[2], id: "portal" + p.join("_") }));
  if (on.has("beds")) (m.beds || []).forEach((p) => out.push({ layer: "beds", x: p[0], z: p[2], name: "Bed", id: "bed" + p.join("_") }));
  if (on.has("waypoints")) (waypoints || []).filter((w) => w.dim === dim).forEach((w) => {
    const m = { layer: "waypoints", x: w.x, z: w.z, name: w.name, id: "w:" + w.id };
    if (w.col) { m.col = w.col; m.by = w.by; }           // whose it is: mapWithMakers
    out.push(m);
  });
  if (on.has("players")) players.filter((p) => p.dim === dim).forEach((p) => out.push({ layer: "players", x: p.x, z: p.z, name: p.name, id: "p:" + p.name }));
  return out;
}
// Why there is nothing to show, in the visitor's words.
// `live`: minutes between updates while the server runs (0: the map is drawn only when it stops).
function mapEmptyText(why, job, dim, hasDim, live) {
  if (why === "off") return "The map isn't set up on this server.";
  if (why === "none") return job === "drawing" || job === "uploading" ? "The first map is being drawn now. Give it a few minutes."
    : live > 0 ? "No map yet. The first one appears about 5 to 10 minutes after someone joins the server, then it updates every "
      + (live === 1 ? "minute" : live + " minutes") + " while the server is on."
    : "No map yet. It is drawn each time the server stops, by itself or with Stop server.";
  if (why === "error") return "The map couldn't be loaded. Try again in a minute.";
  if (!hasDim) return "Nobody has been to " + (dim === "end" ? "the End" : "the " + MAP_DIM_NAME[dim]) + " yet.";
  return "";
}

// ---- waypoints
// The server names dimensions as the game does; the map has its own three short ones.
const MAP_WP_DIM = { overworld: "over", the_nether: "nether", the_end: "end" };
const MAP_WP_SEND = { over: "overworld", nether: "the_nether", end: "the_end" };
const MAP_WP_NAME = /^[A-Za-z0-9 _'\-]+$/;
const MAP_STAFF_NAME = { owner: "the owner", moderator: "a moderator" };
// The answer of GET /api/map/waypoints, read as untrusted: only rows of the documented shape
// survive, in the map's own terms. `by` is null when this visitor may not see player names.
function mapWaypoints(answer) {
  const rows = answer && Array.isArray(answer.waypoints) ? answer.waypoints : [], out = [], ids = new Set();
  const whole = (n, most) => Number.isInteger(n) && Math.abs(n) <= most;
  rows.slice(0, 4000).forEach((w) => {
    if (!w || typeof w !== "object" || typeof w.id !== "string" || !/^[a-z0-9]{1,40}$/.test(w.id) || ids.has(w.id)) return;
    if (typeof w.name !== "string" || !w.name || w.name.length > 64 || !MAP_WP_DIM[w.dim] || !whole(w.x, 3e7) || !whole(w.z, 3e7)) return;
    ids.add(w.id);
    out.push({ id: w.id, name: w.name, by: typeof w.by === "string" && w.by && w.by.length <= 40 ? w.by : null,
               via: w.via === "game" ? "game" : "page", role: MAP_STAFF_NAME[w.role] ? w.role : null, dim: MAP_WP_DIM[w.dim],
               x: w.x, y: whole(w.y, 1e5) ? w.y : null, z: w.z, removable: w.removable === true });
  });
  return out;
}
// The longest name the server takes (its "limits" say; 24 unless it says otherwise).
function mapNameMax(answer) {
  const n = answer && answer.limits && answer.limits.name_max;
  return Number.isInteger(n) && n >= 1 && n <= 64 ? n : 24;
}
// ---- whose waypoints they are
// A player's flags have one colour, worked out from the name so it is the same on every device
// and every visit. Colour is never the only sign: the label and the "By player" list name them.
// Every colour here is light enough to read on the black of a flag and of a label (the tests
// measure it). Pins from the page, and every flag when names are not shown, keep the layer's own.
const MAP_WP_NEUTRAL = "#ff9be0";
const MAP_WP_COLOURS = ["#6fd3ff", "#7dffb0", "#ffb347", "#b9a4ff", "#e6e66a", "#ff8a7a", "#5fe0d0", "#d0d0d0"];
function mapMakerColour(name) {
  let h = 2166136261;
  for (const ch of String(name).toLowerCase()) { h ^= ch.codePointAt(0); h = Math.imul(h, 16777619); }
  return MAP_WP_COLOURS[(h >>> 0) % MAP_WP_COLOURS.length];
}
// False when the server left out who saved the game's waypoints (show_online_names_to_friends
// is off and this visitor is a friend): then nobody is told apart, by name or by colour.
function mapMakersNamed(wps) { return !wps.some((w) => w.via === "game" && !w.by); }
// Who a waypoint belongs to, as a key: a player ("n:" + name, whatever the case), or the role a
// pin was dropped under. Hook: a pin that carries a linked Minecraft name in `by` counts as that
// player's, with their colour.
function mapMakerOf(w) {
  if (w.by && !Object.values(MAP_STAFF_NAME).includes(w.by)) return "n:" + w.by.toLowerCase();
  return w.via === "page" ? "s:" + (w.role || "") : "";
}
// The list with each waypoint's `maker` key and `col`.
function mapWithMakers(wps) {
  const named = mapMakersNamed(wps);
  return wps.map((w) => { const maker = named ? mapMakerOf(w) : ""; return Object.assign({}, w, { maker, col: maker.startsWith("n:") ? mapMakerColour(w.by) : MAP_WP_NEUTRAL }); });
}
// The "By player" list: [{key, label, col, n}] (n: how many in `dim`), players by name, then the
// page's pins. Empty when names are not shown.
function mapMakers(wps, dim) {
  const seen = new Map();
  wps.forEach((w) => {
    if (!w.maker) return;
    if (!seen.has(w.maker)) seen.set(w.maker, { key: w.maker, label: w.by, col: w.col, n: 0 });
    if (w.dim === dim) seen.get(w.maker).n++;
  });
  return Array.from(seen.values()).sort((a, b) => (a.key[0] === b.key[0] ? a.key.localeCompare(b.key) : a.key[0] === "n" ? -1 : 1));
}
// A flag's label: the name, and (when asked for: under the pointer, or picked) whose it is.
function mapFlagLabel(m, whose) { return { name: m.name, by: whose && m.by ? " \u00b7 " + m.by : "" }; }
// Who made a waypoint, as its card says it. For a pin the server sends "the owner" or
// "a moderator" in `by`.
// Hook (the chat design): once a signed-in account is linked to a Minecraft name, the server
// sends that name in `by` for pins too and this line shows it with no change here.
function mapWaypointBy(w) {
  const how = w.via === "game" ? "saved in the game" : "pinned on the page";
  return w.by ? "by " + w.by + " \u00b7 " + how : how.charAt(0).toUpperCase() + how.slice(1);
}
// What a new pin will be shown as. Hook: `linked` is the Minecraft name linked to the account,
// once the server reports one; until then pins carry the role.
function mapPinAs(role, linked) { return linked || MAP_STAFF_NAME[role] || ""; }
function mapWaypointWhere(w) { return "X " + w.x + (w.y == null ? "" : " \u00b7 Y " + w.y) + " \u00b7 Z " + w.z; }
// For someone who may not remove it: who can.
function mapWaypointNote(w) {
  return "Read-only here. " + (w.via === "game" ? (w.by || "Whoever saved it") + " removes it in the game with !unsave; the" : "The") + " owner or a moderator can remove it on this page.";
}
// A pin's name as it will be saved (runs of spaces become one), or null if the server would
// refuse it. The server decides; this only answers before the round trip.
function mapPinName(text, max) {
  const name = String(text == null ? "" : text).replace(/ +/g, " ").trim();
  return name && name.length <= (max || 24) && MAP_WP_NAME.test(name) ? name : null;
}
function mapPinRule(max) { return "A name is 1 to " + (max || 24) + " letters, numbers, spaces, - _ or '."; }
// Where a card of bw x bh goes for a place at (px, pz) on a map of w x h: above the place, or
// under it when that would cover the distance sign; never off the map.
function mapPopPlace(px, pz, bw, bh, w, h, phone) {
  let top = pz - bh - 16; if (top < (phone ? 104 : 66)) top = pz + 34;
  return { left: Math.round(Math.max(4, Math.min(w - bw - 4, px - bw / 2))), top: Math.round(Math.max(4, Math.min(h - bh - 4, top))) };
}
