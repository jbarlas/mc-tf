"use strict";
// World map: its words and small decisions, kept apart from the screen (map.js) so the tests can
// run them with node (tests/test_mapui.py). Nothing here touches the page or the network.
// What the seed viewer has too (the Layers panel, icons, the hit test, the distance numbers) is in
// mapview.js, which loads after this file; functions here call it only when they run.
// The icons are our own 7x7 bitmaps. No Mojang asset is involved anywhere on the map.

// Screen pixels a block: from 8 blocks a pixel out to 64 pixels a block in (drawn crisp, never blurred).
// From 5 pixels a block the blocks' textures fade in, and from 8 they are the map (mapdetail.js).
const MAP_TILE = 512, MAP_MIN_S = 0.125, MAP_MAX_S = 64;
const MAP_DIMS = ["over", "nether", "end"];
const MAP_DIM_NAME = { over: "Overworld", nether: "Nether", end: "The End" };
const MAP_DIM_SHORT = { over: "Over", nether: "Nether", end: "End" };
// Unexplored land (no chunk in the save, so nothing was drawn): a dark fog, two tones and a speck.
const MAP_FOG = { over: ["#151826", "#1b1f30", "#262b40"], nether: ["#1a0c0c", "#221010", "#301818"], end: ["#0b0a14", "#110f1d", "#1c1930"] };
// group: real = read from the save or reported by the server; tool = drawn by the page.
// perm: the server sends the data only to who may see it (PERMS in main.py); this just hides the row.
// "waypoints": places saved with !save in the game, and pins dropped on this page by the owner or
// a moderator (GET /api/map/waypoints; the contract is at the top of functions/waypoints.py).
// Each has an icon (MAP_WP_ICONS) and a display (prominent or normal) of its own.
// Nothing in this list comes from a seed. For a world whose owner allows spoilers the screen adds
// a Predicted group (MAP_GROUPS_PRED, the layers of mappred.js); for any other world that group is
// not there at all: no group stands for something that is switched off.
const MAP_LAYERS = [
  { id: "terrain", group: "real", label: "Terrain", col: "#6fa544", dims: MAP_DIMS },
  { id: "players", group: "real", label: "Players", col: "#ffd36b", dims: MAP_DIMS, live: true, perm: "map.positions" },
  { id: "spawn", group: "real", label: "World spawn", col: "#ff6b5e", dims: ["over"] },
  { id: "portals", group: "real", label: "Portals built", col: "#c58bff", dims: ["over", "nether"] },
  { id: "waypoints", group: "real", label: "Waypoints", col: "#ff9be0", dims: MAP_DIMS },
  { id: "beds", group: "real", label: "Beds", col: "#ff9c8f", dims: ["over"], perm: "map.beds" },
  { id: "allbeds", group: "real", label: "All beds", col: "#d9a79f", dims: ["over"], perm: "map.beds", dot: true },
  { id: "grid", group: "tool", label: "Chunk grid", col: "#cfcfcf", dims: MAP_DIMS },
];
const MAP_GROUPS = [["real", "Explored"], ["tool", "Tools"]];
const MAP_GROUPS_PRED = [["real", "Explored"], ["pred", "Predicted"], ["tool", "Tools"]];
// "beds": where each player respawns, with their name. "allbeds": every other bed in the world
// (villages, other structures, spares), small unnamed dots; off until someone ticks it.
// What is on when the map opens: only what people have already seen for themselves, and the
// places they chose to share; for the owner and moderators, also players' own beds.
const MAP_DEFAULT_ON = ["terrain", "players", "spawn", "portals", "waypoints", "beds"];
// The layers a device that remembered its choices before waypoints existed had been offered.
const MAP_LAYERS_BEFORE = ["terrain", "players", "spawn", "portals", "beds", "grid"];
const MAP_ICON = {
  portals: [".#####.", ".#...#.", ".#...#.", ".#...#.", ".#...#.", ".#...#.", ".#####."],
  spawn: ["...#...", "...#...", "...#...", "###.###", "...#...", "...#...", "...#..."],
  beds: [".......", "#......", "##.....", "#######", "#######", "#.....#", "#.....#"],
  allbeds: [".......", ".......", "..###..", "..###..", "..###..", ".......", "......."],
  terrain: [".......", "...#...", "..###..", ".##.##.", "##...##", "#######", "#######"],
  grid: ["..#..#.", "#######", "..#..#.", "..#..#.", "#######", "..#..#.", "..#..#."],
  waypoints: [".#####.", ".#####.", ".#####.", ".#.....", ".#.....", ".#.....", "###...."],
  players: [".#####.", ".#####.", ".#.#.#.", ".#####.", ".##.##.", ".#####.", "......."],
};
// A waypoint's icon: one of these 14, drawn for this project, 7 by 7 like the rest (the same
// names as ICONS in functions/waypoints.py; the tests compare them). "pin" is the layer's flag.
const MAP_WP_ICONS = {
  pin: MAP_ICON.waypoints,
  home: ["...#...", "..###..", ".#####.", "#######", ".#####.", ".##.##.", ".##.##."],
  base: ["#.#.#.#", "#######", ".#####.", ".##.##.", ".##.##.", ".#####.", "#######"],
  portal: [".#####.", ".#...#.", ".#.#.#.", ".#...#.", ".#.#.#.", ".#...#.", ".#####."],
  farm: ["..#.#..", ".#.#.#.", "..#.#..", ".#.#.#.", "...#...", "...#...", "#######"],
  mine: [".####..", "#...##.", "....###", "...#.#.", "..#....", ".#.....", "#......"],
  village: [".#...#.", "###.###", "###.###", "#.#.#.#", "#.#.#.#", ".......", "#######"],
  loot: [".......", ".#####.", "#######", "###.###", "#######", "#######", "......."],
  star: ["...#...", "...#...", "#######", ".#####.", "..###..", ".##.##.", ".#...#."],
  heart: [".#...#.", "###.###", "#######", "#######", ".#####.", "..###..", "...#..."],
  skull: [".#####.", "#######", "#..#..#", "#######", ".##.##.", ".#####.", ".#.#.#."],
  tree: ["..###..", ".#####.", "#######", ".#####.", "...#...", "...#...", "..###.."],
  fish: [".......", "#..###.", "##.#.##", "#######", "##.####", "#..###.", "......."],
  gem: [".......", ".#####.", "##.#.##", ".#####.", "..###..", "...#...", "......."],
};
const MAP_WP_ICON_IDS = Object.keys(MAP_WP_ICONS);
const MAP_WP_DISPLAYS = [["normal", "Normal"], ["prominent", "Prominent (big)"]];

// Which level of tiles to draw at `s` screen pixels a block: the most detailed one that is not
// finer than the screen (level 0 is one pixel a block; each level above halves it).
function mapLevel(s, levels) { let l = 0; while (l < levels && s * (2 << l) <= 1.0001) l++; return l; }
// The tiles of a level that a view touches: {x0, x1, z0, z1, size} (size: blocks along a tile).
function mapTilesInView(cx, cz, s, w, h, level) {
  const size = MAP_TILE << level;
  return { size, x0: Math.floor((cx - w / 2 / s) / size), x1: Math.floor((cx + w / 2 / s) / size),
           z0: Math.floor((cz - h / 2 / s) / size), z1: Math.floor((cz + h / 2 / s) / size) };
}
// A place seen from another dimension: the Nether is the Overworld divided by 8. null: no way across.
// `exact`: not rounded down to a whole block (for measuring; a block shown to someone is whole).
function mapConvert(p, from, to, exact) {
  if (from === to) return { x: p.x, z: p.z };
  if (from === "over" && to === "nether") return exact ? { x: p.x / 8, z: p.z / 8 } : { x: Math.floor(p.x / 8), z: Math.floor(p.z / 8) };
  if (from === "nether" && to === "over") return { x: p.x * 8, z: p.z * 8 };
  return null;
}
// The sign while only the start of a measurement is set ("A point I click"): it says what the
// next click does, and carries the button that clears it.
function mapMeasureStart(touch) { return { title: "Start set", route: (touch ? "Tap" : "Click") + " where to measure to", other: (touch ? "Tap" : "Click") + " the start again to take it away" }; }
// A click at screen distance `d` from the start point (or the clicked end point) takes it away,
// unless a marker is nearer the click (`markerD`: its distance, or null).
function mapHitsPoint(d, markerD) { return d <= 12 && (markerD == null || markerD > d); }
// The distance sign: its three lines for a start and an end in the dimension being looked at.
function mapMeasure(o, t, dim) {
  const m = mapDistance(o, t, dim);      // mapview.js: the numbers, the same on the seed viewer
  // Under half a block there is no direction to give.
  return { title: m.d < 0.5 ? "Right here" : m.title, route: o.name + " to " + t.name, other: m.other };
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
  // Waypoints: "Prominent only", and the icons switched off (names of icons, nothing about anyone).
  const off = ok && Array.isArray(p.icons) ? MAP_WP_ICON_IDS.filter((i) => p.icons.includes(i)) : [];
  // Predicted layers ticked (names of layers; which of them exist is decided when they are used,
  // mappred.js) and "Also over explored land". Nothing of a world or its seed is ever kept.
  const pred = ok && Array.isArray(p.pred) ? p.pred.filter((id) => typeof id === "string" && /^[a-z]{1,16}$/.test(id)).slice(0, 40) : [];
  return { menu: ok && typeof p.menu === "boolean" ? p.menu : !phone, on: Array.from(new Set(on)),
           groups: { real: g.real !== false, pred: g.pred !== false, tool: g.tool !== false, icon: g.icon !== false, maker: g.maker !== false }, prom: !!(ok && p.prom === true), icons: off,
           pred: Array.from(new Set(pred)), predOver: !!(ok && p.predOver === true) };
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
// A player's bed: "<name>'s bed" (the name as the server sent it: a Minecraft name, or null if
// the server doesn't know whose it is).
function mapBedName(name) { return typeof name === "string" && /^[A-Za-z0-9_]{1,16}$/.test(name) ? name + "'s bed" : "A player's bed"; }
// The markers of a dimension that are switched on: [{layer, x, z, name, id}].
function mapMarkers(map, dim, on, players, waypoints) {
  const out = [], m = (map && map.markers && map.markers[dim]) || {};
  if (on.has("spawn") && dim === "over" && map && map.spawn) out.push({ layer: "spawn", x: map.spawn.x, z: map.spawn.z, name: "World spawn", id: "spawn" });
  if (on.has("portals")) (m.portals || []).forEach((p) => out.push({ layer: "portals", x: p[0], z: p[2], name: "Portal at " + p[0] + ", " + p[2], id: "portal" + p.join("_") }));
  if (on.has("beds")) (m.beds || []).forEach((p) => out.push({ layer: "beds", x: p[0], z: p[2], name: mapBedName(p[3]), id: "bed" + p.join("_") }));
  if (on.has("allbeds")) (m.allbeds || []).forEach((p) => out.push({ layer: "allbeds", x: p[0], z: p[2], name: "Bed at " + p[0] + ", " + p[2], id: "abed" + p.join("_") }));
  if (on.has("waypoints")) (waypoints || []).filter((w) => w.dim === dim).forEach((w) => {
    const m = { layer: "waypoints", x: w.x, z: w.z, name: w.name, id: "w:" + w.id, icon: w.icon, display: w.display };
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
    : live > 0 ? "No map yet. The first one appears about 2 to 4 minutes after someone joins the server, then it updates every "
      + (live === 1 ? "minute" : live + " minutes") + " while the server is on."
    : "No map yet. It is drawn each time the server stops, by itself or with Stop server.";
  if (why === "error") return "The map couldn't be loaded. Try again in a minute.";
  if (!hasDim) return "Nobody has been to " + (dim === "end" ? "the End" : "the " + MAP_DIM_NAME[dim]) + " yet.";
  return "";
}

// ---- tools: Go to and Find nearest (the typed point, the search's own words and where the map
// looks afterwards are mapview.js, shared with the seed viewer)
// How far from 0 the map goes: just past the world border.
const MAP_EDGE = 30000000;
// What Find nearest can look for: real things, each a layer this visitor is offered. Nothing
// here is worked out from a seed; where there is a Predicted group the screen adds its kinds
// after these, each marked "(predicted)" (mapPredFindKinds).
const MAP_FIND_KINDS = { players: "Player", spawn: "World spawn", portals: "Portal built", waypoints: "Waypoint", beds: "Player's bed", allbeds: "Other bed" };
const MAP_FIND_HINT = "Measured from \u201cMeasure from\u201d above, or from the middle of the map.";
const MAP_FIND_NONE = "None of those in this dimension.";
const MAP_MIDDLE = "the middle of the map";
// The kinds for the layers offered here (mapLayersFor): [{id, label}]. A layer someone may not
// see (players without map.positions, either kind of bed for a friend) is not in `layers`, so neither is its kind.
function mapFindKinds(layers) { return layers.filter((l) => MAP_FIND_KINDS[l.id]).map((l) => ({ id: l.id, label: MAP_FIND_KINDS[l.id] })); }
// The marker nearest to `o`, as {m, d}, or null. One standing on `o` itself (within half a block)
// is not an answer: from a player, the nearest player is somebody else.
function mapNearestOf(marks, o) {
  let best = null;
  marks.forEach((m) => { const d = Math.hypot(m.x - o.x, m.z - o.z); if (d > 0.5 && (!best || d < best.d)) best = { m, d }; });
  return best;
}
// What Find nearest says of what it found, `d` blocks from the start `o`.
function mapFoundText(m, o, d) {
  return m.name + ": " + mapFmt(d) + " blocks " + mapBearing(m.x - o.x, m.z - o.z) + " of " + o.name + ", at X " + m.x + ", Z " + m.z + ".";
}
// Go to: the typed X and Z as {p, clamped} (clamped: it was past the edge of the map and was
// brought back to it), or null if they are not whole numbers.
function mapGoTo(xText, zText) {
  const raw = mapTypedPoint(xText, zText, Infinity), p = mapTypedPoint(xText, zText, MAP_EDGE);
  return p ? { p, clamped: raw.x !== p.x || raw.z !== p.z } : null;
}
function mapGoText(go) { return "At X " + go.p.x + ", Z " + go.p.z + (go.clamped ? ". The map ends there." : "."); }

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
               icon: typeof w.icon === "string" && MAP_WP_ICON_IDS.includes(w.icon) ? w.icon : "pin", display: w.display === "prominent" ? "prominent" : "normal",
               via: w.via === "game" ? "game" : "page", role: MAP_STAFF_NAME[w.role] ? w.role : null, dim: MAP_WP_DIM[w.dim],
               x: w.x, y: whole(w.y, 1e5) ? w.y : null, surface: w.ysrc === "surface", z: w.z,
               removable: w.removable === true, editable: w.editable === true });
  });
  return out;
}
// The longest name the server takes (its "limits" say; 24 unless it says otherwise).
function mapNameMax(answer) {
  const n = answer && answer.limits && answer.limits.name_max;
  return Number.isInteger(n) && n >= 1 && n <= 64 ? n : 24;
}
// ---- icon and display
function mapCap(t) { return t.charAt(0).toUpperCase() + t.slice(1); }
// How a waypoint is drawn at `s` screen pixels a block: 0 a dot in its colour, 1 a small icon,
// 2 an icon and its name, 3 a large icon and its name. Prominent is 3 at every zoom. A normal one
// is a dot from far away (more than 1 block a pixel), an icon at 1 block a pixel, and named closer
// than that, or when it is pointed at or picked.
function mapWpLevel(display, s, picked) {
  if (display === "prominent") return 3;
  if (picked) return 2;
  return s < 1 ? 0 : s < 2 ? 1 : 2;
}
// What has room on the map. `list` is in the order of who goes first, each {icon: [x, y, w, h],
// dot: the smaller box it may be drawn as instead (or null), names: the places its name may go,
// the best first (may be empty), keep: true for the one pointed at or picked, last: its name is
// placed after everyone else's (players)}. An icon that would lie over one before it becomes its
// dot, if it has one. A name takes the first of its places that lies over no icon but its own
// and no name already placed, and is left out if there is none. One with `keep` is never made a
// dot and always has its first place. Returns {small, name: the place's index or -1} for each.
function mapDeclutter(list) {
  const hit = (a, b) => a[0] < b[0] + b[2] && b[0] < a[0] + a[2] && a[1] < b[1] + b[3] && b[1] < a[1] + a[3];
  const icons = [], names = [];
  const out = list.map((q) => {
    const small = !!q.dot && !q.keep && icons.some((t) => hit(t, q.icon));
    icons.push(small ? q.dot : q.icon);
    return { small, name: -1 };
  });
  const place = (q, i) => {
    if (out[i].small || !q.names || !q.names.length) return;
    let at = q.names.findIndex((n) => !icons.some((t, k) => k !== i && hit(t, n)) && !names.some((t) => hit(t, n)));
    if (at < 0 && q.keep) at = 0;
    if (at >= 0) { out[i].name = at; names.push(q.names[at]); }
  };
  list.forEach((q, i) => { if (!q.last) place(q, i); });
  list.forEach((q, i) => { if (q.last) place(q, i); });
  return out;
}
// The viewer's own filters (Layers menu): a waypoint shows when it passes all three.
// f: {prom: only prominent ones, icons: Set of icons switched off, makers: Set of maker keys switched off}.
function mapWpSeen(w, f) { return !(f.prom && w.display !== "prominent") && !f.icons.has(w.icon) && !f.makers.has(w.maker); }
// "By icon": the icons in use in `dim` (and any switched off, so they can be switched back on),
// in the set's order: [{icon, label, n}]. It doubles as the key to the icons.
function mapIconsInUse(wps, dim, off) {
  return MAP_WP_ICON_IDS.map((icon) => ({ icon, label: mapCap(icon), n: wps.filter((w) => w.dim === dim && w.icon === icon).length }))
    .filter((r) => r.n > 0 || off.has(r.icon));
}
// A card's line under the name: "Home icon · prominent".
function mapWaypointLooks(w) { return mapCap(w.icon) + " icon \u00b7 " + w.display; }
// The line of a new pin's form: where it goes, and the y the server would give it (`y`: a whole
// number, null for none, undefined while it is being asked for).
function mapPinWhere(x, z, y, dimName) {
  return "X " + x + " \u00b7 " + (y === undefined ? "Y \u2026" : y === null ? "no Y here" : "Y " + y + " (surface)") + " \u00b7 Z " + z + " \u00b7 " + dimName;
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
// Who made a waypoint, as its card says it. For a pin the server sends the owner's Minecraft
// name or the one linked to the moderator who dropped it in `by` (else "the owner" / "a moderator"),
// so the owner's pins and their own saves in the game are one player in By player.
function mapWaypointBy(w) {
  const how = w.via === "game" ? "saved in the game" : "pinned on the page";
  return w.by ? "by " + w.by + " \u00b7 " + how : how.charAt(0).toUpperCase() + how.slice(1);
}
// What a new pin will be shown as: `linked` is the server's pin_as (the caller's Minecraft name,
// or the role's words when none is linked); the role's words if it sent none.
function mapPinAs(role, linked) { return linked || MAP_STAFF_NAME[role] || ""; }
function mapWaypointWhere(w) { return "X " + w.x + " \u00b7 " + (w.y == null ? "Y not recorded" : "Y " + w.y + (w.surface ? " (surface)" : "")) + " \u00b7 Z " + w.z; }
// For someone who may not change it: who can.
function mapWaypointNote(w) {
  return "Read-only here. " + (w.via === "game" ? (w.by || "Whoever saved it") + " changes it in the game (!wp, !unsave); the" : "The") + " owner or a moderator can change or remove it on this page.";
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

// ---- predicted (only for a world whose owner allows spoilers: the server says so, map.js)
// Everything predicted says so: a marker's name, a kind in Find nearest, what Find nearest answers.
const MAP_PRED_TAG = " (predicted)";
const MAP_PRED_NOTE = "Nobody has been to these. Dashed frames, not confirmed.";
const MAP_PRED_FOUND = " Predicted, not confirmed.";
const MAP_PRED_STATE = { loading: "Working out the predictions...", failed: "The predictions could not be worked out in this browser." };
// The kinds of structure Find nearest can look for in `dim`, from the engine's own list (`kinds`:
// SeedEngine.KINDS; `code`: the engine's number for the version, 121 for 1.21): [{id, kind, label}].
function mapPredFindKinds(kinds, dim, code) {
  const out = Object.keys(kinds).filter((k) => kinds[k].dim === dim && (!kinds[k].since || code >= kinds[k].since))
    .map((k) => ({ id: "pk:" + k, kind: k, label: kinds[k].name + MAP_PRED_TAG }));
  if (dim === "over") out.push({ id: "pk:stronghold", kind: "stronghold", label: "Stronghold" + MAP_PRED_TAG });
  return out;
}
// A seed as the server sends it (text: a browser's numbers stop at 2^53): the same text if it is
// a 64-bit whole number, else null.
function mapPredSeed(text) {
  if (typeof text !== "string" || !/^-?\d{1,19}$/.test(text)) return null;
  const n = BigInt(text);
  return n >= -(1n << 63n) && n < (1n << 63n) ? text : null;
}
// The line under the group when the rules used are not the game's own version's.
function mapPredRules(game, rules) { return game === rules ? "" : "Worked out by the rules of " + rules + ", the nearest this page has to " + game + "."; }
