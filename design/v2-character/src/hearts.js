"use strict";
// Heart particles for a tap on the dog: a short burst of small, crisp pixel
// hearts that pop out around the dog's head, rise a little and fade out over
// about a second. Our own sprite, drawn in code.
//
// SHARED LOOK: this file is self-contained (no globals used, nothing but
// these five names defined) so the v2 prototype can copy it verbatim and the
// hearts stay identical on both pages. Change the sprite or timing here, and
// copy it over there.

// 7x6 sprite. "#" body, "+" highlight, "=" shade, "." transparent.
const HEART_SPRITE = [
  ".##.##.",
  "#+#####",
  "#######",
  ".####=.",
  "..#==..",
  "...=...",
];
const HEART_COLORS = { "#": "#e5374c", "+": "#ffb3bd", "=": "#a3192e" };

// Burst timing, in seconds and sprite pixels (= scene pixels).
const HEART_BURST = {
  count: 5,       // hearts per tap
  stagger: 0.24,  // spawn times are spread over this long
  life: 1.0,      // each heart's lifetime
  hold: 0.55,     // fully opaque until this point, then a linear fade to 0 at `life`
  rise: 7,        // pixels risen over its life (ease-out)
  spreadX: 14,    // spawn offset left/right of the anchor (+/-): one heart width per slot
  spreadY: 10,    // spawn offset above the anchor (0..-spreadY), alternate slots higher
};

// New hearts around (x, y), the top of the dog's head in scene coordinates.
// rnd: a function returning [0, 1), e.g. Math.random (tests pass a seeded one).
function heartBurst(x, y, rnd) {
  const B = HEART_BURST, out = [];
  for (let i = 0; i < B.count; i++) {
    // Even slots across the spread (slightly jittered) and alternating
    // heights, so the hearts read as separate sprites, never a band.
    const slot = B.count > 1 ? i / (B.count - 1) : 0.5;
    out.push({
      x: Math.round(x - B.spreadX + slot * 2 * B.spreadX + (rnd() - 0.5) * 2),
      y: Math.round(y - (i % 2) * B.spreadY * 0.45 - rnd() * B.spreadY * 0.55),
      t: -rnd() * B.stagger,  // negative: not born yet
    });
  }
  return out;
}

// Advance by dt seconds; drop hearts that have finished.
function stepHearts(list, dt) {
  return list.filter((h) => (h.t += dt) < HEART_BURST.life);
}

// Draw at integer pixels (crisp). ox: horizontal scroll to subtract (camera x).
function drawHearts(g, list, ox) {
  const B = HEART_BURST;
  for (const h of list) {
    if (h.t < 0) continue;
    const k = Math.min(h.t / B.life, 1);
    const alpha = h.t <= B.hold ? 1 : Math.max(0, 1 - (h.t - B.hold) / (B.life - B.hold));
    const x0 = Math.round(h.x - (ox || 0) - 3), y0 = Math.round(h.y - (1 - (1 - k) * (1 - k)) * B.rise - 6);
    g.globalAlpha = alpha;
    HEART_SPRITE.forEach((row, j) => {
      for (let i = 0; i < row.length; i++) {
        const c = HEART_COLORS[row[i]];
        if (c) { g.fillStyle = c; g.fillRect(x0 + i, y0 + j, 1, 1); }
      }
    });
  }
  g.globalAlpha = 1;
}
