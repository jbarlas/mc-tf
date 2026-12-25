"use strict";
// Moving about a map canvas: drag, wheel, pinch, the +/- buttons and the keyboard. One module, used
// by the world map (map.js) and the seed viewer (seed.js), so both feel the same. The handling and
// its numbers began in the seed viewer and are as they were there: what the wheel and the trackpad
// ask for is added up (a little per notch or per swipe) and paid out a few percent a frame, about
// the pointer, so the map glides and never jumps; a pinch scales from where it began; the buttons
// and keys go one whole level.
//
// The pure functions are tested with node (tests/test_mapui.py).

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
