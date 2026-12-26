"use strict";
// What the two maps share: the world map (map.js) and the seed viewer (seed.js). Both load this
// file and nothing else in common, so each thing here is written once and the two cannot drift:
//
//   1. moving about a map canvas: drag, wheel, pinch, the +/- buttons and the keyboard (mapView);
//   2. the Layers panel: its groups and rows (mapMenuBuild);
//   3. the markers: an icon in a solid or a dashed frame, the cross, and which marker a press hit;
//   4. the tools: Go to (a typed X and Z), Find nearest (the search, its words, where the map
//      looks afterwards) and the distance sign's numbers.
//
// A screen passes in its own layer list and its own data. Nothing here asks a server for
// anything, keeps anything on the device or reads the address: the seed viewer runs this file
// and must stay unable to (tests/test_seedmap.py reads it for that). What a device remembers of
// the world map's ticks is in maptools.js (mapPrefs), which the seed viewer does not load.
//
// Moving about: the handling and its numbers began in the seed viewer and are as they were there:
// what the wheel and the trackpad ask for is added up (a little per notch or per swipe) and paid
// out a few percent a frame, about the pointer, so the map glides and never jumps; a pinch scales
// from where it began; the buttons and keys go one whole level.
//
// The pure functions are tested with node (tests/test_mapui.py, tests/test_mapshared.py).

const MAPVIEW_KEY_PAN = 48, MAPVIEW_DRAG = 4;
const MAPVIEW_ASK = 0.0016, MAPVIEW_ASK_PINCH = 0.008, MAPVIEW_ASK_MOST = 0.2;   // per wheel event (natural log of the scale)
const MAPVIEW_OWED_MOST = 0.7, MAPVIEW_FRAME = 0.07, MAPVIEW_DONE = 0.002;       // 0.7 is one level (ln 2); a frame pays 7 % at most

// What one wheel event asks for, as a change of ln(scale). A trackpad pinch arrives as a wheel with
// Ctrl held and small numbers; a wheel notch is about 100. (deltaMode 1 counts lines, 2 pages.)
function mapWheelAsk(deltaY, deltaMode, ctrlKey) {
  const px = -deltaY * (deltaMode === 1 ? 33 : deltaMode === 2 ? 400 : 1) * (ctrlKey ? MAPVIEW_ASK_PINCH : MAPVIEW_ASK);
  return Number.isFinite(px) ? Math.max(-MAPVIEW_ASK_MOST, Math.min(MAPVIEW_ASK_MOST, px)) : 0;
}
// What is owed after another ask (never more than a level).
function mapGlideOwed(left, ask) { return Math.max(-MAPVIEW_OWED_MOST, Math.min(MAPVIEW_OWED_MOST, left + ask)); }
// One frame of the glide: [the step paid now, what is still owed].
function mapGlideStep(left) {
  const step = Math.max(-MAPVIEW_FRAME, Math.min(MAPVIEW_FRAME, left));
  return [step, Math.abs(left - step) < MAPVIEW_DONE ? 0 : left - step];
}
// The +/- buttons and keys: one level, to the next whole one (never a level and a half from in between).
function mapZoomStep(s, dir) { const l = Math.log2(s); return Math.pow(2, dir > 0 ? Math.floor(l + 0.01) + 1 : Math.ceil(l - 0.01) - 1); }

// mapView(canvas, o) wires a canvas up. `o.v` is the view, read and written here:
//   { cx, cz, s, W, H }   the block at the middle, screen pixels a block, the canvas size in CSS pixels
// o.min, o.max: the limits of s.  o.edge: how far from 0 the middle may go.
// o.changed(zoomed): the view moved (redraw); `zoomed` when the scale changed.
// o.hover(point or null): the block under the mouse.  o.pick(px, py): a press that did not move.
// o.keys(on, left): the keyboard (true) or the pointer (false) is moving the map now; `left`
//   when it is because the canvas lost the keyboard.
// o.key(e): any other key (after o.keys(true)); true if it was used (its default is then prevented).
// Returns { zoomTo(s, px, py), zoomStep(dir), moveTo(cx, cz), stop() }; stop() ends a wheel glide
// (call it when the view is changed from outside, such as on another dimension).
function mapView(cv, o) {
  const v = o.v, clamp = (x, lo, hi) => Math.max(lo, Math.min(hi, x));
  const toWorld = (px, py) => [v.cx + (px - v.W / 2) / v.s, v.cz + (py - v.H / 2) / v.s];
  function moveTo(cx, cz) { v.cx = clamp(cx, -o.edge, o.edge); v.cz = clamp(cz, -o.edge, o.edge); }
  function zoomTo(s, px, py) {
    s = clamp(s, o.min, o.max); if (s === v.s) return;
    const w = toWorld(px, py);                                   // the spot under the pointer stays where it is
    v.s = s; moveTo(w[0] - (px - v.W / 2) / s, w[1] - (py - v.H / 2) / s);
    o.changed(true);
  }
  function zoomStep(dir) { stop(); zoomTo(mapZoomStep(v.s, dir), v.W / 2, v.H / 2); }
  const glide = { left: 0, px: 0, py: 0, frame: 0 };
  const still = window.matchMedia ? window.matchMedia("(prefers-reduced-motion: reduce)") : { matches: false };
  function stop() { glide.left = 0; }        // a press, a pinch, a button or another dimension ends a glide
  function wheelZoom(e, px, py) {
    const ask = mapWheelAsk(e.deltaY, e.deltaMode, e.ctrlKey);
    if (still.matches) { stop(); zoomTo(v.s * Math.exp(ask), px, py); return; }   // asked for less motion: the same step, at once
    glide.left = mapGlideOwed(glide.left, ask); glide.px = px; glide.py = py;
    if (!glide.frame) glide.frame = requestAnimationFrame(glideOn);
  }
  function glideOn() {
    glide.frame = 0;
    const g = mapGlideStep(glide.left), before = v.s;
    glide.left = g[1];
    zoomTo(v.s * Math.exp(g[0]), glide.px, glide.py);
    if (v.s === before) glide.left = 0;                                                // at the end of the range
    if (glide.left) glide.frame = requestAnimationFrame(glideOn);
  }

  // one finger or the mouse drags; two fingers pinch; a press that does not move is a click
  const down = new Map(); let drag = null, pinch = null;
  function pos(e) { const r = cv.getBoundingClientRect(); return [e.clientX - r.left, e.clientY - r.top]; }
  cv.addEventListener("pointerdown", (e) => {
    const p = pos(e); down.set(e.pointerId, p); o.keys(false); stop();
    try { cv.setPointerCapture(e.pointerId); } catch (_) { /* a pointer that is already gone */ }
    if (down.size === 1) drag = { x: p[0], y: p[1], cx: v.cx, cz: v.cz, moved: false };
    else if (down.size === 2) { const q = Array.from(down.values()); pinch = { d: Math.hypot(q[0][0] - q[1][0], q[0][1] - q[1][1]) || 1, s: v.s }; if (drag) drag.moved = true; }
  });
  cv.addEventListener("pointermove", (e) => {
    const p = pos(e);
    if (down.has(e.pointerId)) down.set(e.pointerId, p);
    if (pinch && down.size >= 2) {
      const q = Array.from(down.values());
      zoomTo(pinch.s * Math.hypot(q[0][0] - q[1][0], q[0][1] - q[1][1]) / pinch.d, (q[0][0] + q[1][0]) / 2, (q[0][1] + q[1][1]) / 2);
    } else if (drag && down.size === 1) {
      const dx = p[0] - drag.x, dy = p[1] - drag.y;
      if (Math.abs(dx) + Math.abs(dy) > MAPVIEW_DRAG) drag.moved = true;
      if (drag.moved) { moveTo(drag.cx - dx / v.s, drag.cz - dy / v.s); o.changed(false); }
    } else if (e.pointerType === "mouse") { const w = toWorld(p[0], p[1]); o.keys(false); o.hover({ x: Math.round(w[0]), z: Math.round(w[1]) }); }
  });
  function up(e) {
    const was = drag, pinched = !!pinch;
    down.delete(e.pointerId);
    if (down.size < 2) pinch = null;
    if (down.size === 1) { const q = Array.from(down.values())[0]; drag = { x: q[0], y: q[1], cx: v.cx, cz: v.cz, moved: true }; return; }   // one finger left: carry on dragging
    drag = null;
    if (e.type !== "pointerup" || !was || was.moved || pinched) return;
    const p = pos(e); o.pick(p[0], p[1]);
  }
  cv.addEventListener("pointerup", up); cv.addEventListener("pointercancel", up);
  cv.addEventListener("pointerleave", () => o.hover(null));
  cv.addEventListener("wheel", (e) => {
    e.preventDefault();
    const p = pos(e); wheelZoom(e, p[0], p[1]);
  }, { passive: false });
  cv.addEventListener("keydown", (e) => {
    const k = { ArrowLeft: [-1, 0], ArrowRight: [1, 0], ArrowUp: [0, -1], ArrowDown: [0, 1] }[e.key];
    if (e.altKey || e.ctrlKey || e.metaKey) return;
    o.keys(true);
    if (k) { e.preventDefault(); moveTo(v.cx + k[0] * MAPVIEW_KEY_PAN / v.s, v.cz + k[1] * MAPVIEW_KEY_PAN / v.s); o.changed(false); }
    else if (e.key === "+" || e.key === "=") { e.preventDefault(); zoomStep(1); }
    else if (e.key === "-" || e.key === "_") { e.preventDefault(); zoomStep(-1); }
    else if (e.key === "Enter" || e.key === " ") { e.preventDefault(); o.pick(v.W / 2, v.H / 2); }
    else if (o.key(e)) e.preventDefault();
  });
  cv.addEventListener("blur", () => o.keys(false, true));
  return { zoomTo, zoomStep, moveTo, stop };
}

// ---- 2. the Layers panel
function mapEl(tag, cls, text) { const e = document.createElement(tag); if (cls) e.className = cls; if (text != null) e.textContent = text; return e; }
// mapMenuBuild(box, o) fills `box` with the menu: for each group that has a layer here, its
// heading (a button: a twisty, the title, a tally) and, if the group is open, a row for each layer
// (a button: a tick box, the layer's icon, its label, a count). The screen says what there is and
// finishes each piece, so its own words, state and presses stay with it:
//   o.groups: [[id, title], ...] in order.  o.layers: [{id, group, label, ...}] offered right now.
//   o.open(gid), o.on(layerId): is that group open, is that layer ticked.
//   o.tally(n, open): the heading's last words, for n layers ticked.
//   o.icon(layer): the element that is the layer's icon.
//   o.head(head, gid, open): finish a heading.  o.headCls(gid): a class of its own, if any.
//   o.row(row, layer, label, count, rows): finish a row (it is already in `rows`, so whatever
//     belongs under it can be added there).
//   o.wrap: the rows of a group go in one .mm-rows box.  o.tick: the tick box's tag ("span").
//   o.after(gid): after an open group's rows.
function mapMenuBuild(box, o) {
  box.textContent = "";
  o.groups.forEach(([gid, title]) => {
    const mine = o.layers.filter((l) => l.group === gid); if (!mine.length) return;
    const open = !!o.open(gid), cls = o.headCls ? o.headCls(gid) : "";
    const head = mapEl("button", "mm-gh" + (cls ? " " + cls : "")); head.type = "button"; head.dataset.group = gid;
    head.append(mapEl("span", "mm-tw", open ? "v" : ">"), mapEl("span", "", title), mapEl("span", "mm-gn", o.tally(mine.filter((l) => o.on(l.id)).length, open)));
    o.head(head, gid, open);
    box.append(head);
    if (!open) return;
    const rows = o.wrap ? mapEl("div", "mm-rows") : box;
    mine.forEach((l) => {
      const row = mapEl("button", "mm-row"), label = mapEl("span", "mm-rl", l.label), count = mapEl("span", "mm-rn");
      row.type = "button"; row.dataset.layer = l.id;
      row.append(mapEl(o.tick || "span", "mm-box"), o.icon(l), label, count);
      rows.append(row);
      o.row(row, l, label, count, rows);
    });
    if (o.wrap) box.append(rows);
    if (o.after) o.after(gid);
  });
}

// ---- 3. the markers
// An icon is a 7x7 picture of our own ("#" is a cell that is filled), px pixels a cell, drawn in
// whatever colour is set.
function mapIconBits(c, rows, x, y, px) {
  if (rows) rows.forEach((row, j) => { for (let i = 0; i < 7; i++) if (row[i] === "#") c.fillRect(x + i * px, y + j * px, px, px); });
}
// Solid: something real, read from the world. The picture in a black box with a frame of its
// colour, `t` pixels thick; (x, y) is the box's corner and the box is 9 cells wide.
function mapIconSolid(c, rows, col, px, x, y, t) {
  const size = 7 * px + 2 * px;
  c.fillStyle = "#000"; c.fillRect(x, y, size, size);
  c.fillStyle = col; c.fillRect(x, y, size, t); c.fillRect(x, y + size - t, size, t); c.fillRect(x, y, t, size); c.fillRect(x + size - t, y, t, size);
  mapIconBits(c, rows, x + px, y + px, px);
}
// Dashed: something predicted, not seen. The picture on a dim box with an open, dashed frame of
// its colour; (x, y) is the middle and the box is 11 cells wide.
function mapIconDashed(c, rows, x, y, px, col) {
  const s = px * 7, pad = px * 2, x0 = Math.round(x - s / 2), y0 = Math.round(y - s / 2), L = s + pad * 2;
  c.fillStyle = "rgba(10,10,14,.62)"; c.fillRect(x0 - pad, y0 - pad, L, L);
  c.fillStyle = col;
  for (let i = 0; i < L; i += px * 2) {
    c.fillRect(x0 - pad + i, y0 - pad, px, px); c.fillRect(x0 - pad + i, y0 + s + pad - px, px, px);
    c.fillRect(x0 - pad, y0 - pad + i, px, px); c.fillRect(x0 + s + pad - px, y0 - pad + i, px, px);
  }
  mapIconBits(c, rows, x0, y0, px);
}
// A yellow cross with a black edge, `arm` pixels each way: the middle of the map while the
// keyboard moves it (8), a point that was picked (7).
function mapCross(c, x, y, arm) {
  c.fillStyle = "#000"; c.fillRect(x - arm, y - 2, 2 * arm, 4); c.fillRect(x - 2, y - arm, 4, 2 * arm);
  c.fillStyle = "#ffffa0"; c.fillRect(x - arm + 1, y - 1, 2 * arm - 2, 2); c.fillRect(x - 1, y - arm + 1, 2, 2 * arm - 2);
}
// Which marker a press hit: the one nearest (px, py) on the screen and within `reach` pixels of
// it, as {m, d}, or null. `at(m)` is where a marker is on the screen, [x, y]. Of two as near, the
// first in the list. `open`: one exactly `reach` away is too far.
function mapMarkHit(marks, at, px, py, reach, open) {
  let best = null;
  marks.forEach((m) => {
    const q = at(m), d = Math.hypot(q[0] - px, q[1] - py);
    if ((open ? d < reach : d <= reach) && (!best || d < best.d)) best = { m, d };
  });
  return best;
}

// ---- 4. the tools
const MAP_COMPASS = ["N", "NE", "E", "SE", "S", "SW", "W", "NW"];
function mapBearing(dx, dz) { return MAP_COMPASS[(Math.round(Math.atan2(dx, -dz) / (Math.PI / 4)) + 8) % 8]; }
function mapFmt(n) { return Math.round(n).toLocaleString("en-US"); }
// The distance sign's numbers, from o to t in the dimension being looked at: how far and which
// way, and the same walk on the other side of a portal ("" in the End, which has none).
function mapDistance(o, t, dim) {
  const d = Math.hypot(t.x - o.x, t.z - o.z);
  return { d, title: mapFmt(d) + " blocks " + mapBearing(t.x - o.x, t.z - o.z),
           other: dim === "over" ? mapFmt(d / 8) + " blocks through the Nether" : dim === "nether" ? mapFmt(d * 8) + " blocks in the Overworld" : "" };
}
// Measuring is a mode, switched on with the Measure button: until then a press on the map only
// picks a marker. The hint while it is on and nothing is measured yet. `from`: the name of the
// start, or "" when the start is a point still to be picked (two presses).
function mapMeasureHint(touch, from) {
  return (touch ? "Tap" : "Click") + (from ? " a place to measure from " + from : " two points") + " \u00b7 " + (touch ? "Measure again" : "Esc") + " to finish";
}
// Go to: X and Z as typed, or null. Whole numbers and nothing else, kept within `edge` of 0.
const MAP_GO_RULE = "Type whole numbers for X and Z.";
function mapTypedPoint(xText, zText, edge) {
  const x = String(xText).trim(), z = String(zText).trim(), lim = (n) => Math.max(-edge, Math.min(edge, n));
  if (!/^[+-]?\d{1,8}$/.test(x) || !/^[+-]?\d{1,8}$/.test(z)) return null;
  return { x: lim(parseInt(x, 10)), z: lim(parseInt(z, 10)) };
}
function mapPointName(p) { return "X " + p.x + ", Z " + p.z; }
// Find nearest: what it says while it looks and when it comes back with nothing.
const MAP_FIND = {
  looking: (what) => "Looking for the nearest " + what.toLowerCase() + "...",
  none: (what) => "No " + what.toLowerCase() + " within reach of there.",
  failed: "That search did not work.",
};
// Where the map looks once something is found: between the two ends when both fit on the screen
// (with room for the bars and the sign), else at what was found.
function mapFindCentre(from, to, s, w, h) {
  const dx = Math.abs(to.x - from.x), dz = Math.abs(to.z - from.z);
  return dx * s < w - 120 && dz * s < h - 160 ? { x: (to.x + from.x) / 2, z: (to.z + from.z) / 2 } : { x: to.x, z: to.z };
}
// One search. `ask()` returns a promise; one that fails with {cancelled: true} was pushed out of
// the queue (by a move of the map) and is asked again. `live()` says whether the answer is still
// wanted: a later search, or another map, and it is dropped without a word.
function mapSearch(ask, live, found, failed) {
  (function go() {
    ask().then((r) => { if (live()) found(r); }, (err) => {
      if (!live()) return;
      if (err && err.cancelled) { setTimeout(go, 30); return; }
      failed();
    });
  })();
}
