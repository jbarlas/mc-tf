"use strict";
// Moving about a map canvas: drag, wheel, pinch, the +/- buttons and the keyboard. One module, so
// every map on the site feels the same. The handling and its numbers are the seed viewer's
// (seed.js), taken as they are: the zoom is continuous (no steps, no easing), the wheel moves it
// by exp(-deltaY * 0.0022) with one event capped at 400 px, a pinch scales from where it began,
// and the spot under the pointer (or between the fingers) stays where it is.
//
// The two pure functions are tested with node (tests/test_mapui.py).

const MAPVIEW_WHEEL = 0.0022, MAPVIEW_WHEEL_MOST = 400, MAPVIEW_KEY_PAN = 48, MAPVIEW_DRAG = 4;

// The scale after one wheel event (deltaMode 1 counts lines, 2 pages).
function mapWheelScale(s, deltaY, deltaMode) {
  const px = deltaY * (deltaMode === 1 ? 33 : deltaMode === 2 ? 400 : 1);
  if (!Number.isFinite(px)) return s;
  return s * Math.exp(-Math.max(-MAPVIEW_WHEEL_MOST, Math.min(MAPVIEW_WHEEL_MOST, px)) * MAPVIEW_WHEEL);
}
// The +/- buttons and keys: the whole level (a power of two) next to the nearest one.
function mapZoomStep(s, dir) { return Math.pow(2, Math.round(Math.log2(s)) + dir); }

// mapView(canvas, o) wires a canvas up. `o.v` is the view, read and written here:
//   { cx, cz, s, W, H }   the block at the middle, screen pixels a block, the canvas size in CSS pixels
// o.min, o.max: the limits of s.  o.edge: how far from 0 the middle may go.
// o.changed(): the view moved (redraw).  o.hover(point or null): the block under the mouse.
// o.pick(px, py): a press that did not move.  o.key(e): another key; true if it was used.
// o.keys(on): the keyboard (true) or the pointer (false) is moving the map now.
// Returns { zoomTo(s, px, py), zoomStep(dir), moveTo(cx, cz) }.
function mapView(cv, o) {
  const v = o.v, clamp = (x, lo, hi) => Math.max(lo, Math.min(hi, x));
  const toWorld = (px, py) => [v.cx + (px - v.W / 2) / v.s, v.cz + (py - v.H / 2) / v.s];
  function moveTo(cx, cz) { v.cx = clamp(cx, -o.edge, o.edge); v.cz = clamp(cz, -o.edge, o.edge); }
  function zoomTo(s, px, py) {
    s = clamp(s, o.min, o.max); if (s === v.s) return;
    const w = toWorld(px, py);                                   // the spot under the pointer stays where it is
    v.s = s; moveTo(w[0] - (px - v.W / 2) / s, w[1] - (py - v.H / 2) / s);
    o.changed();
  }
  function zoomStep(dir) { zoomTo(mapZoomStep(v.s, dir), v.W / 2, v.H / 2); }

  // one finger or the mouse drags; two fingers pinch; a press that does not move is a click
  const down = new Map(); let drag = null, pinch = null;
  function pos(e) { const r = cv.getBoundingClientRect(); return [e.clientX - r.left, e.clientY - r.top]; }
  cv.addEventListener("pointerdown", (e) => {
    const p = pos(e); down.set(e.pointerId, p); o.keys(false);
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
      if (drag.moved) { moveTo(drag.cx - dx / v.s, drag.cz - dy / v.s); o.changed(); }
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
    const p = pos(e);
    zoomTo(mapWheelScale(v.s, e.deltaY, e.deltaMode), p[0], p[1]);
  }, { passive: false });
  cv.addEventListener("keydown", (e) => {
    const k = { ArrowLeft: [-1, 0], ArrowRight: [1, 0], ArrowUp: [0, -1], ArrowDown: [0, 1] }[e.key];
    if (e.altKey || e.ctrlKey || e.metaKey) return;
    if (k) { e.preventDefault(); o.keys(true); moveTo(v.cx + k[0] * MAPVIEW_KEY_PAN / v.s, v.cz + k[1] * MAPVIEW_KEY_PAN / v.s); o.changed(); }
    else if (e.key === "+" || e.key === "=") { e.preventDefault(); o.keys(true); zoomStep(1); }
    else if (e.key === "-" || e.key === "_") { e.preventDefault(); o.keys(true); zoomStep(-1); }
    else if (e.key === "Enter" || e.key === " ") { e.preventDefault(); o.keys(true); o.pick(v.W / 2, v.H / 2); }
    else if (o.key(e)) e.preventDefault();
  });
  cv.addEventListener("blur", () => o.keys(false));
  return { zoomTo, zoomStep, moveTo };
}
