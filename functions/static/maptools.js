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
// Stage 2 adds a "spoil" group here (unvisited caves, and what is worked out from the seed) and a
// "waypoints" layer in "real". Neither is built: nothing on this map comes from a seed.
const MAP_LAYERS = [
  { id: "terrain", group: "real", label: "Terrain", col: "#6fa544", dims: MAP_DIMS },
  { id: "players", group: "real", label: "Players", col: "#ffd36b", dims: MAP_DIMS, live: true, perm: "map.positions" },
  { id: "spawn", group: "real", label: "World spawn", col: "#ff6b5e", dims: ["over"] },
  { id: "portals", group: "real", label: "Portals built", col: "#c58bff", dims: ["over", "nether"] },
  { id: "beds", group: "real", label: "Beds", col: "#ff9c8f", dims: ["over"], perm: "map.beds" },
  { id: "grid", group: "tool", label: "Chunk grid", col: "#cfcfcf", dims: MAP_DIMS },
];
const MAP_GROUPS = [["real", "Explored"], ["tool", "Tools"]];
// What is on when the map opens: only what people have already seen for themselves.
const MAP_DEFAULT_ON = ["terrain", "players", "spawn", "portals"];
const MAP_ICON = {
  portals: [".#####.", ".#...#.", ".#...#.", ".#...#.", ".#...#.", ".#...#.", ".#####."],
  spawn: ["...#...", "...#...", "...#...", "###.###", "...#...", "...#...", "...#..."],
  beds: [".......", "#......", "##.....", "#######", "#######", "#.....#", "#.....#"],
  terrain: [".......", "...#...", "..###..", ".##.##.", "##...##", "#######", "#######"],
  grid: ["..#..#.", "#######", "..#..#.", "..#..#.", "#######", "..#..#.", "..#..#."],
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
// folded). Read back as untrusted: only known ids and booleans survive.
function mapPrefs(raw, phone) {
  let p = null; try { p = JSON.parse(raw || "null"); } catch (e) { p = null; }
  const ids = MAP_LAYERS.map((l) => l.id), ok = p && typeof p === "object" && !Array.isArray(p);
  const on = ok && Array.isArray(p.on) ? p.on.filter((id) => ids.includes(id)) : MAP_DEFAULT_ON.slice();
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
function mapMarkers(map, dim, on, players) {
  const out = [], m = (map && map.markers && map.markers[dim]) || {};
  if (on.has("spawn") && dim === "over" && map && map.spawn) out.push({ layer: "spawn", x: map.spawn.x, z: map.spawn.z, name: "World spawn", id: "spawn" });
  if (on.has("portals")) (m.portals || []).forEach((p) => out.push({ layer: "portals", x: p[0], z: p[2], name: "Portal at " + p[0] + ", " + p[2], id: "portal" + p.join("_") }));
  if (on.has("beds")) (m.beds || []).forEach((p) => out.push({ layer: "beds", x: p[0], z: p[2], name: "Bed", id: "bed" + p.join("_") }));
  if (on.has("players")) players.filter((p) => p.dim === dim).forEach((p) => out.push({ layer: "players", x: p.x, z: p.z, name: p.name, id: "p:" + p.name }));
  return out;
}
// Why there is nothing to show, in the visitor's words.
function mapEmptyText(why, job, dim, hasDim) {
  if (why === "off") return "The map isn't set up on this server.";
  if (why === "none") return job === "drawing" || job === "uploading" ? "The first map is being drawn now. Give it a few minutes."
    : "No map yet. It is drawn each time the server goes back to sleep by itself.";
  if (why === "error") return "The map couldn't be loaded. Try again in a minute.";
  if (!hasDim) return "Nobody has been to " + (dim === "end" ? "the End" : "the " + MAP_DIM_NAME[dim]) + " yet.";
  return "";
}
