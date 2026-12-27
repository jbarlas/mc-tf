/* The seed viewer screen (/seed): type any seed, pick a version, see what vanilla world generation
 * would make of it. Layout and behaviour follow design/map-layers (the "s" variant of the map).
 *
 * Everything drawn here is computed in this browser by the engine in /static/seedmap (client.js
 * talks to it): biomes, structures, the spawn point, go to, find nearest and biome highlight.
 * This screen calls no API, stores nothing and puts nothing in the address: the
 * server's own seed never comes near it, and a seed typed here never leaves the tab.
 * All text is set with textContent; no markup is ever built from a string.
 *
 * The Layers panel, the dashed icons, the hit test, go to, the search and the distance numbers are
 * mapview.js, shared with the world map. The predicted layers, their icons, and what the engine
 * has worked out so far are mappred.js, which the world map uses too for a world whose owner
 * allows spoilers; this file hands it the seed typed here.
 */
(function () {
  "use strict";

  const $ = function (id) { return document.getElementById(id); };
  const E = window.SeedEngine, root = $("seedView"), cv = $("map"), g = cv.getContext("2d");
  const PHONE = window.matchMedia("(max-width: 640px)");
  const CLICK = window.matchMedia("(pointer: coarse)").matches ? "Tap" : "Click";

  // ---------- what can be shown ----------
  const DIMS = ["over", "nether", "end"];
  const VOID = { over: "#12141d", nether: "#170a0a", end: "#07060d" };
  // The predicted layers and their icons are mappred.js; the chunk grid is this screen's own tool.
  const LAYERS = MAP_PRED_LAYERS.concat([{ id: "grid", group: "tool", label: "Chunk grid", col: "#cfcfcf", dims: DIMS }]);
  const LAYER = {}; LAYERS.forEach(function (l) { LAYER[l.id] = l; });
  const GROUPS = [["pred", "Predicted from this seed"], ["ocean", "Ocean"], ["under", "Underground"], ["tool", "Tools"]];
  const ICON = Object.assign({ grid: ["..#..#.", "#######", "..#..#.", "..#..#.", "#######", "..#..#.", "..#..#."] }, MAP_PRED_ICON);

  // ---------- sizes ----------
  const MIN_S = 1 / 16, MAX_S = 4;   // screen pixels per block
  const EDGE = 29990000;             // how far the view may go: just inside the world border

  // ---------- state ----------
  const S = {
    text: "", seed: null, version: "1.20.1", dim: "over",
    cx: 0, cz: 0, s: PHONE.matches ? 0.25 : 0.5, W: 0, H: 0,
    on: new Set(["biomes", "spawn", "village", "stronghold", "temple", "monument", "outpost", "rportal", "fortress", "bastion", "endcity", "ship"]),
    open: { pred: true, ocean: false, under: false, tool: true }, menu: !PHONE.matches,
    origin: "zero", point: null, target: null, hover: null,
    measure: false,                // the Measure button is pressed: only then does a press on the map measure
    engine: "loading"              // loading, ready, failed
  };
  let map = null;                    // the engine's client, once it has been asked for
  let frame = 0, planning = 0, shownMarks = [];

  function clamp(v, lo, hi) { return Math.max(lo, Math.min(hi, v)); }
  const el = mapEl;
  function versionCode() { for (let i = 0; i < E.VERSIONS.length; i++) if (E.VERSIONS[i].id === S.version) return E.VERSIONS[i].code; return 0; }
  function layersHere() { return P.layers().concat(LAYER.grid); }
  function shown(id) { return S.on.has(id) && layersHere().some(function (l) { return l.id === id; }); }
  function toScreen(x, z) { return [S.W / 2 + (x - S.cx) * S.s, S.H / 2 + (z - S.cz) * S.s]; }
  function toWorld(px, py) { return [S.cx + (px - S.W / 2) / S.s, S.cz + (py - S.H / 2) / S.s]; }

  // ---------- our own stone for the buttons (the same idea as the start page's) ----------
  function hash2(x, z, seed) {
    let h = (x * 374761393 + z * 668265263 + seed * 1442695041) | 0;
    h = Math.imul(h ^ (h >>> 13), 1274126177); h ^= h >>> 16;
    return (h >>> 0) / 4294967296;
  }
  function stone() {
    const c = document.createElement("canvas"); c.width = c.height = 16;
    const x2 = c.getContext("2d"), pal = ["#7d7d7d", "#747474", "#868686", "#6b6b6b", "#8f8f8f"];
    for (let y = 0; y < 16; y++) for (let x = 0; x < 16; x++) { x2.fillStyle = pal[Math.floor(hash2(x, y, 35) * 5)]; x2.fillRect(x, y, 1, 1); }
    for (let k = 0; k < 5; k++) {
      let x = Math.floor(hash2(k, 1, 9) * 16), y = Math.floor(hash2(k, 2, 9) * 16);
      for (let n = 0; n < 4; n++) { x2.fillStyle = "#58585c"; x2.fillRect(x % 16, y % 16, 1, 1); x2.fillStyle = "#969696"; x2.fillRect(x % 16, (y + 15) % 16, 1, 1); x++; if (hash2(k, n, 4) < 0.4) y++; }
    }
    document.documentElement.style.setProperty("--tex-stone", "url(" + c.toDataURL() + ")");
  }

  // A predicted place: an open, dashed frame in the layer's colour around its icon (mapview.js).
  function drawIcon(ctx, id, x, y, px, col) { mapIconDashed(ctx, ICON[id], x, y, px, col); }
  function iconEl(id) {
    const c = el("canvas", "ic"); c.width = c.height = 22;
    drawIcon(c.getContext("2d"), id, 11, 11, 2, LAYER[id].col); return c;
  }

  // ---------- the engine: what it has worked out is kept in mappred.js ----------
  const P = mapPredicted({
    engine: E, v: S, on: function (id) { return S.on.has(id); },
    changed: function () { invalidate(); },
    failed: function () { S.engine = "failed"; invalidate(); },
    table: function () { buildFinders(); replan(); }
  });
  function plan() {
    planning = 0;
    if (S.engine !== "ready") return;
    if (P.plan()) root.dataset.busy = map.waiting() ? "1" : "0";
  }
  function replan() { if (!planning) planning = requestAnimationFrame(plan); invalidate(); }

  /* A new seed or version: nothing kept from the old one may be drawn again. */
  function newWorld() {
    S.target = null; stopFinding();
    S.seed = E.parseSeed(S.text);
    P.setWorld(S.seed, S.version);
    const asNumber = S.seed !== null && String(S.seed) !== S.text.trim();
    $("seedNumber").hidden = !asNumber; $("seedNumberText").textContent = asNumber ? String(S.seed) : "";
    // The stamp names the seed as it was typed: nobody can take this map for the server's world.
    $("stamp").textContent = S.seed === null ? "Seed map \u00b7 not your world" : "Seed map \u00b7 " + S.text.trim() + " \u00b7 not your world";
    buildGroups(); buildFinders();
    if (S.engine === "ready") P.loadTable();
    invalidate();
  }

  // ---------- markers ----------
  function originPos() {
    if (S.origin === "point") return S.point ? { x: S.point.x, z: S.point.z, name: S.point.name || "Clicked point" } : null;
    return { x: 0, z: 0, name: "X 0, Z 0" };
  }
  // ---------- drawing ----------
  function invalidate() { if (!frame) frame = requestAnimationFrame(draw); }
  function draw() {
    frame = 0;
    const dpr = Math.min(2, window.devicePixelRatio || 1), W = cv.clientWidth, H = cv.clientHeight;
    if (!W || !H) return;
    if (cv.width !== Math.round(W * dpr) || cv.height !== Math.round(H * dpr)) { cv.width = Math.round(W * dpr); cv.height = Math.round(H * dpr); }
    if (W !== S.W || H !== S.H) { S.W = W; S.H = H; replan(); }
    g.setTransform(dpr, 0, 0, dpr, 0, 0); g.imageSmoothingEnabled = false;
    g.fillStyle = VOID[S.dim]; g.fillRect(0, 0, W, H);
    const s = S.s, w0 = toWorld(0, 0), w1 = toWorld(W, H), live = S.seed !== null && S.engine === "ready";

    if (live && shown("biomes")) P.drawBiomes(g);
    if (live && shown("slime") && s >= 1) P.drawSlime(g);
    if (shown("grid")) {
      const step = s >= 1 ? 16 : 512; g.fillStyle = s >= 1 ? "rgba(255,255,255,.16)" : "rgba(255,255,255,.28)";
      for (let x = Math.ceil(w0[0] / step) * step; x <= w1[0]; x += step) g.fillRect(Math.round(toScreen(x, 0)[0]), 0, 1, H);
      for (let z = Math.ceil(w0[1] / step) * step; z <= w1[1]; z += step) g.fillRect(0, Math.round(toScreen(0, z)[1]), W, 1);
    }

    // the measuring line, under the markers
    const o = originPos(), marks = live ? P.markers() : [], t = S.target;
    shownMarks = marks;
    let tp = null;
    if (t && (t.found || marks.some(function (m) { return m.id === t.id; }))) tp = t;
    else if (S.origin !== "point" && S.point) tp = { x: S.point.x, z: S.point.z, name: S.point.name || "Clicked point" };
    // A marker that was only picked (Measure is off) is named, not measured to. What Go to and
    // Find nearest answer with is measured either way: they were asked for.
    const measured = !!tp && !tp.look;
    if (o && measured) {
      const a = toScreen(o.x, o.z), b = toScreen(tp.x, tp.z), far = Math.hypot(b[0] - a[0], b[1] - a[1]);
      // only the dots that are on the screen: the other end can be a long way off
      const n = Math.max(2, Math.floor(far / 8));
      for (let i = 0; i <= n; i++) {
        const x = a[0] + (b[0] - a[0]) * i / n, y = a[1] + (b[1] - a[1]) * i / n;
        if (x < -4 || y < -4 || x > W + 4 || y > H + 4) continue;
        g.fillStyle = "#000"; g.fillRect(Math.round(x) - 2, Math.round(y) - 2, 5, 5); g.fillStyle = "#ffffa0"; g.fillRect(Math.round(x) - 1, Math.round(y) - 1, 3, 3);
      }
    }
    if (S.point) {
      const p = toScreen(S.point.x, S.point.z);
      mapCross(g, p[0], p[1], 7);
    }
    const px = PHONE.matches || s < 0.5 ? 1 : 2, counts = {};
    marks.forEach(function (m) {
      const p = toScreen(m.x, m.z);
      if (p[0] >= 0 && p[1] >= 0 && p[0] <= W && p[1] <= H) counts[m.layer] = (counts[m.layer] || 0) + 1;
      drawIcon(g, m.layer, p[0], p[1], px, LAYER[m.layer].col);
      if (tp && tp.id === m.id) { g.strokeStyle = "#ffffa0"; g.lineWidth = 2; const q = px * 7 / 2 + px * 2 + 3; g.strokeRect(p[0] - q, p[1] - q, q * 2, q * 2); }
    });

    if (tp && tp.found && !marks.some(function (m) { return m.id === tp.id; })) {     // what Find found, when no marker stands there
      const p = toScreen(tp.x, tp.z);
      g.strokeStyle = "#000"; g.lineWidth = 4; g.strokeRect(p[0] - 9, p[1] - 9, 18, 18);
      g.strokeStyle = "#ffffa0"; g.lineWidth = 2; g.strokeRect(p[0] - 9, p[1] - 9, 18, 18);
    }
    if (S.keys) mapCross(g, W / 2, H / 2, 8);     // moved by keyboard: mark the middle, which is what Enter measures to

    // ----- the words around the map -----
    const at = S.hover || (S.keys ? null : S.point) || { x: Math.round(S.cx), z: Math.round(S.cz) };
    const coords = $("coords"); coords.textContent = "";
    coords.appendChild(el("b", "", "X " + Math.round(at.x) + " · Z " + Math.round(at.z)));
    const biome = live && shown("biomes") ? P.biomeAt(at.x, at.z) : "";
    if (biome) coords.appendChild(el("span", "", biome));
    if (S.dim === "over") coords.appendChild(el("span", "wide", "Nether " + Math.floor(at.x / 8) + ", " + Math.floor(at.z / 8)));
    else if (S.dim === "nether") coords.appendChild(el("span", "wide", "Overworld " + at.x * 8 + ", " + at.z * 8));
    coords.appendChild(el("span", "wide", "chunk " + Math.floor(at.x / 16) + ", " + Math.floor(at.z / 16)));

    const ms = $("measure"), lines = [];
    const far = layersHere().filter(function (l) { return S.on.has(l.id) && !P.near(l); })[0];
    if (S.engine === "failed") lines.push(["span", "The map engine could not start in this browser."]);
    else if (S.engine === "loading") lines.push(["span", "Loading the map engine..."]);
    else if (S.flash) lines.push(["span", S.flash]);
    else if (S.seed === null) lines.push(["span", "Type a seed to see its map."]);
    else if (o && measured) {
      const m = mapDistance(o, tp, S.dim);                  // the sign's numbers (mapview.js)
      lines.push(["b", m.title]);
      lines.push(["span", o.name + " to " + tp.name + " at " + tp.x + ", " + tp.z, tp.layer ? "predicted" : ""]);
      if (m.other) lines.push(["span", m.other]);
    }
    else if (tp && tp.look) lines.push(["span", tp.name + " at " + tp.x + ", " + tp.z, "predicted"]);
    else if (far) lines.push(["span", "Zoom in to see " + far.label.toLowerCase() + "."]);
    else if (S.measure) lines.push(["span", mapMeasureHint(CLICK === "Tap", o ? o.name : "")]);
    else lines.push(["span", CLICK + " a marker to name it. Press Measure to measure."]);
    const sig = JSON.stringify(lines);
    if (ms.dataset.sig !== sig) {           // only when the words change, so a screen reader is not told the same thing twice
      ms.dataset.sig = sig; ms.textContent = "";
      lines.forEach(function (l) {
        const e = el(l[0], "", l[1]);
        if (l[2]) { e.appendChild(document.createTextNode(" ")); e.appendChild(el("em", "chip pred", l[2])); }
        ms.appendChild(e);
      });
    }

    let total = 0;
    layersHere().forEach(function (l) {
      if (S.on.has(l.id)) total++;
      const n = root.querySelector('[data-count="' + l.id + '"]');
      if (n) { const text = counts[l.id] ? String(counts[l.id]) : ""; if (n.textContent !== text) n.textContent = text; }
    });
    if ($("menuCount").textContent !== String(total)) $("menuCount").textContent = String(total);
    root.dataset.engine = S.engine;
    root.dataset.busy = map && map.waiting() ? "1" : "0";
  }

  // ---------- the layer menu ----------
  /* The groups and rows are the shared panel (mapview.js, mapMenuBuild); the presses are heard in bind(). */
  function buildGroups() {
    mapMenuBuild($("groups"), {
      groups: GROUPS, layers: layersHere(), tick: "i",
      open: function (gid) { return S.open[gid]; }, on: function (id) { return S.on.has(id); },
      tally: function (n, open) { return open ? "" : n + " on"; },
      headCls: function (gid) { return gid === "tool" ? "tool" : "pred"; },
      icon: function (l) { return iconEl(l.id); },
      head: function (gh, gid, open) { gh.setAttribute("aria-expanded", open ? "true" : "false"); gh.firstChild.setAttribute("aria-hidden", "true"); },
      row: function (row, l, label, n) {
        row.setAttribute("role", "switch"); row.setAttribute("aria-checked", S.on.has(l.id) ? "true" : "false");
        n.dataset.count = l.id;                              // draw() writes how many are in view
      }
    });
  }
  function syncChrome() {
    root.classList.toggle("menu-open", S.menu);
    $("menuBtn").setAttribute("aria-expanded", S.menu ? "true" : "false");
    root.querySelectorAll("[data-dim]").forEach(function (b) { b.setAttribute("aria-pressed", b.dataset.dim === S.dim ? "true" : "false"); });
    $("zoomIn").disabled = S.s >= MAX_S; $("zoomOut").disabled = S.s <= MIN_S;
    $("measBtn").setAttribute("aria-pressed", S.measure ? "true" : "false");
  }

  // ---------- moving about ----------
  function moveTo(cx, cz) { S.cx = clamp(cx, -EDGE, EDGE); S.cz = clamp(cz, -EDGE, EDGE); }
  /* Drag, wheel, pinch, the buttons and the keys are mapview.js, shared with the world map so the
     two always feel the same. Wired up in wire(), once the canvas is there. */
  let view = null;
  function zoomStep(dir) { view.zoomStep(dir); }
  function setDim(dim) {
    if (view) view.stop();
    if (dim === S.dim || DIMS.indexOf(dim) < 0) return;
    stopFinding();
    // the same place on the other side of a portal; the End starts at its middle
    if (S.dim === "over" && dim === "nether") moveTo(S.cx / 8, S.cz / 8);
    else if (S.dim === "nether" && dim === "over") moveTo(S.cx * 8, S.cz * 8);
    else moveTo(0, 0);
    S.dim = dim; S.s = dim === "nether" ? (PHONE.matches ? 0.5 : 1) : (PHONE.matches ? 0.25 : 0.5);
    S.point = null; S.target = null; S.hover = null; S.measure = false;      // another dimension ends a measurement
    P.setHi(null);
    buildGroups(); buildFinders(); syncChrome(); replan();
  }

  // ---------- go to, find nearest, pick out a biome ----------
  let finding = 0;                   // goes up with every search and never back: only the latest one's answer is used
  /* A search under way is for the map that is being left: its answer must not be shown, and its
     "Looking for..." must not be left standing. */
  function stopFinding() {
    finding++;
    if (root.dataset.finding === "1") { root.dataset.finding = "0"; clearTimeout(flashTimer); S.flash = ""; invalidate(); }
  }
  function option(sel, value, text) { const o = el("option", "", text); o.value = value; sel.appendChild(o); return o; }
  /* The two lists follow the dimension and version: only what can be found there is offered. */
  function buildFinders() {
    const find = $("findSel"), hi = $("hiSel"), was = find.value, bs = P.biomesHere().slice().sort(function (p, q) { return p.name < q.name ? -1 : 1; });
    find.textContent = ""; hi.textContent = "";
    const sg = el("optgroup"); sg.label = "Structures";
    Object.keys(E.KINDS).forEach(function (k) {
      const since = E.KINDS[k].since;
      if (E.KINDS[k].dim === S.dim && (!since || versionCode() >= since)) option(sg, "s:" + k, E.KINDS[k].name);
    });
    if (S.dim === "over") option(sg, "s:stronghold", "Stronghold");
    find.appendChild(sg);
    const bg = el("optgroup"); bg.label = "Biomes";
    option(hi, "", "None");
    bs.forEach(function (b) { option(bg, "b:" + b.id, b.name); option(hi, String(b.id), b.name); });
    if (bs.length) find.appendChild(bg);
    if (Array.from(find.options).some(function (o) { return o.value === was; })) find.value = was;
    if (P.hi() !== null && !bs.some(function (b) { return b.id === P.hi(); })) P.setHi(null);
    hi.value = P.hi() === null ? "" : String(P.hi());
  }
  /* X and Z as typed, or null: whole numbers inside the world, nothing else. */
  function typedPoint() {
    return mapTypedPoint($("goX").value, $("goZ").value, EDGE);
  }
  function goTo() {
    const p = typedPoint();
    if (!p) { flash(MAP_GO_RULE); return; }
    if (view) view.stop(); moveTo(p.x, p.z);
    S.point = { x: p.x, z: p.z, name: mapPointName(p) }; if (S.origin !== "point") S.target = null;
    replan();
  }
  function findNearest() {
    const pick = $("findSel").value, typed = typedPoint();
    if (S.engine !== "ready" || S.seed === null || !pick) return;
    if (!typed && ($("goX").value.trim() || $("goZ").value.trim())) { flash(MAP_GO_RULE); return; }
    const from = typed || { x: Math.round(S.cx), z: Math.round(S.cz) }, me = ++finding, w = P.token(), names = P.names();
    const kind = pick.slice(0, 2) === "s:" ? pick.slice(2) : null, biome = kind ? null : parseInt(pick.slice(2), 10);
    const what = kind ? (kind === "stronghold" ? "Stronghold" : E.KINDS[kind].name) : (names && names[biome]) || "Biome";
    root.dataset.finding = "1"; flash(MAP_FIND.looking(what), true);
    // mapview.js asks, and asks again if a move of the map pushed the question out of the queue
    mapSearch(function () {
      return kind ? P.ask("nearestStructure", { kind: kind, x: from.x, z: from.z }, -1) : P.ask("nearestBiome", { dim: S.dim, biome: biome, x: from.x, z: from.z }, -1);
    }, function () { return me === finding && w === P.token(); }, function (xz) {
      root.dataset.finding = "0";
      if (!xz.length) { flash(MAP_FIND.none(what)); return; }
      const l = kind ? P.layerOf(kind) : LAYER.biomes;
      if (l && !S.on.has(l.id)) { S.on.add(l.id); buildGroups(); }
      S.origin = "point"; $("fromSel").value = "point";
      S.point = { x: from.x, z: from.z, name: mapPointName(from) };
      S.target = { found: true, layer: l ? l.id : "biomes", x: xz[0], z: xz[1], name: what, id: kind === "stronghold" ? "sh" + xz[0] + "_" + xz[1] : kind ? kind + xz[0] + "_" + xz[1] : "biome" };
      S.flash = ""; if (view) view.stop();
      if (PHONE.matches) S.menu = false;                       // the menu is a sheet over the map there: out of the way of what was found
      if (l && l.minS && S.s < l.minS) S.s = l.minS;
      // both ends on screen when they fit, else the find in the middle
      const c = mapFindCentre(from, { x: xz[0], z: xz[1] }, S.s, S.W, S.H);
      moveTo(c.x, c.z);
      syncChrome(); replan();
    }, function () { root.dataset.finding = "0"; flash(MAP_FIND.failed); });
  }

  // ---------- measuring: a click, a tap, or the keyboard ----------
  function pickAt(px, py) {
    const hit = mapMarkHit(shownMarks, function (m) { return toScreen(m.x, m.z); }, px, py, 16, true);
    if (!S.measure) {               // not measuring: a press picks the marker under it, or lets go of the one picked
      if (hit) S.target = looked(hit.m); else if (S.target && S.target.look) S.target = null;
      invalidate(); return;
    }
    if (hit) S.target = hit.m;
    else { const w = toWorld(px, py); S.point = { x: Math.round(w[0]), z: Math.round(w[1]) }; if (S.origin !== "point") S.target = null; }
    invalidate();
  }
  function looked(m) { return { layer: m.layer, x: m.x, z: m.z, name: m.name, id: m.id, look: true }; }
  /* Measuring is a mode: on with the button, off with the button again, Escape or another dimension.
     It starts with nothing measured and ends with nothing left of it. */
  function setMeasure(want) { S.measure = want; S.point = null; S.target = null; syncChrome(); invalidate(); }
  /* The markers in view, nearest the middle first; each press of M goes to the next one (and
     measures to it while measuring). */
  function stepMarker(dir) {
    const list = shownMarks.map(function (m) { const q = toScreen(m.x, m.z); return { m: m, x: q[0], y: q[1], d: Math.hypot(q[0] - S.W / 2, q[1] - S.H / 2) }; })
      .filter(function (e) { return e.x >= 0 && e.y >= 0 && e.x <= S.W && e.y <= S.H; })
      .sort(function (a, b) { return a.d - b.d || (a.m.id < b.m.id ? -1 : 1); });
    if (!list.length) { flash("No markers in view."); return; }
    let i = -1;
    if (S.target) list.forEach(function (e, n) { if (e.m.id === S.target.id) i = n; });
    const next = list[(i + dir + list.length + (i < 0 && dir < 0 ? 1 : 0)) % list.length].m;
    S.target = S.measure ? next : looked(next);
    invalidate();
  }
  let flashTimer = 0;
  function flash(words, stay) { clearTimeout(flashTimer); S.flash = words; if (!stay) flashTimer = setTimeout(function () { S.flash = ""; invalidate(); }, 2600); invalidate(); }

  /* A seed can arrive in the address, after the "#" (browsers never send that part to a server):
     /seed#seed=<seed>&v=<version>. It is read once, put in the box, and taken out of the address
     again, so the address never shows a seed that is no longer the one on screen. */
  function readLink() {
    const hash = window.location.hash;
    if (!hash || hash.length < 2) return false;
    let seed = null, version = null;
    hash.slice(1).split("&").forEach(function (part) {
      const i = part.indexOf("="), key = i < 0 ? part : part.slice(0, i);
      let value = "";
      try { value = decodeURIComponent(i < 0 ? "" : part.slice(i + 1)); } catch (_) { return; }
      if (key === "seed") seed = value.slice(0, 32); else if (key === "v") version = value;
    });
    try { window.history.replaceState(null, "", window.location.pathname); } catch (_) { /* the address just keeps it */ }
    if (version !== null && E.VERSIONS.some(function (x) { return x.id === version; })) { S.version = version; $("verSel").value = version; }
    if (seed !== null) { S.text = seed; $("seedIn").value = seed; }
    return seed !== null || version !== null;
  }
  function copyLink() {
    if (S.seed === null) { flash("Type a seed first."); return; }
    const link = window.location.origin + "/seed#seed=" + encodeURIComponent(S.text) + "&v=" + encodeURIComponent(S.version);
    const failed = function () { flash("This browser would not copy the link."); };
    try { navigator.clipboard.writeText(link).then(function () { flash("Link to this seed copied."); }, failed); } catch (_) { failed(); }
  }

  function bind() {
    let seedTimer = 0;
    $("copyLink").addEventListener("click", copyLink);
    window.addEventListener("hashchange", function () { if (readLink()) newWorld(); });
    $("seedIn").addEventListener("input", function () {
      clearTimeout(seedTimer);
      const text = $("seedIn").value;
      seedTimer = setTimeout(function () { if (text !== S.text) { S.text = text; newWorld(); } }, 180);   // not on every key of a long word
    });
    $("verSel").addEventListener("change", function () {
      const v = $("verSel").value;
      if (E.VERSIONS.some(function (x) { return x.id === v; }) && v !== S.version) { S.version = v; newWorld(); }
    });
    $("goBtn").addEventListener("click", goTo);
    $("findBtn").addEventListener("click", findNearest);
    [$("goX"), $("goZ")].forEach(function (box) { box.addEventListener("keyup", function (e) { if (e.key === "Enter") goTo(); }); });   // the map's own keys are mapview.js
    $("hiSel").addEventListener("change", function () {
      const v = $("hiSel").value, id = v === "" ? null : parseInt(v, 10);
      const hi = id !== null && P.biomesHere().some(function (b) { return b.id === id; }) ? id : null;
      if (hi !== null && !S.on.has("biomes")) { S.on.add("biomes"); buildGroups(); replan(); }
      P.setHi(hi); invalidate();
    });
    $("fromSel").addEventListener("change", function () { S.origin = $("fromSel").value === "point" ? "point" : "zero"; invalidate(); });
    $("menuBtn").addEventListener("click", function () { S.menu = !S.menu; syncChrome(); invalidate(); });
    $("measBtn").addEventListener("click", function () { setMeasure(!S.measure); });
    // Escape ends measuring wherever on the page the keyboard is, except in a box being typed in
    // or a dropdown (there it belongs to the box). On the map itself it is mapview.js's key.
    document.addEventListener("keyup", function (e) {
      if (e.key !== "Escape" || !S.measure || (e.target.closest && e.target.closest("input, select, textarea, .tsel"))) return;
      setMeasure(false);
    });
    $("zoomIn").addEventListener("click", function () { zoomStep(1); });
    $("zoomOut").addEventListener("click", function () { zoomStep(-1); });
    root.addEventListener("click", function (e) {
      const b = e.target.closest("button"); if (!b || b.disabled) return;
      if (b.dataset.dim) setDim(b.dataset.dim);
      else if (b.dataset.layer && LAYER[b.dataset.layer]) {
        const id = b.dataset.layer; if (S.on.has(id)) S.on.delete(id); else S.on.add(id);
        b.setAttribute("aria-checked", S.on.has(id) ? "true" : "false"); replan();
      }
      else if (b.dataset.group && Object.prototype.hasOwnProperty.call(S.open, b.dataset.group)) {
        S.open[b.dataset.group] = !S.open[b.dataset.group]; buildGroups(); invalidate();
        const again = root.querySelector('[data-group="' + b.dataset.group + '"]'); if (again) again.focus();
      }
    });

    // one finger or the mouse drags; two fingers pinch; a press that does not move is a click (mapview.js)
    view = mapView(cv, {
      v: S, min: MIN_S, max: MAX_S, edge: EDGE,
      changed: function (zoomed) { if (zoomed) syncChrome(); replan(); },
      hover: function (p) { S.hover = p; invalidate(); },
      pick: pickAt,
      keys: function (on, left) { S.keys = on; if (on) S.hover = null; if (left) invalidate(); },
      key: function (e) {
        if (e.key === "m" || e.key === "M") { stepMarker(e.shiftKey ? -1 : 1); return true; }
        if (e.key === "Escape") { S.point = null; S.target = null; S.measure = false; syncChrome(); }
        invalidate(); return false;
      },
    });
    if (window.ResizeObserver) new ResizeObserver(invalidate).observe(cv); else window.addEventListener("resize", invalidate);
  }

  function start() {
    stone();
    E.VERSIONS.forEach(function (v) { const o = el("option", "", v.id); o.value = v.id; $("verSel").appendChild(o); });
    $("verSel").value = S.version; $("seedIn").value = S.text; $("fromSel").value = S.origin;
    if (typeof themeControls === "function") themeControls(document);   // controls.js: the page's own dropdown, not the browser's
    readLink();
    if (PHONE.matches && E.parseSeed(S.text) === null) S.menu = true;      // a phone keeps the seed box in the menu: with no seed yet, the menu is where to begin
    bind(); syncChrome(); newWorld();
    try {
      map = window.SeedMap.connect({ worker: $("seedmapWorker").href, engine: $("seedmapEngine").href, wasm: $("seedmapWasm").href });
      P.connect(map);
      map.ready.then(function () { S.engine = "ready"; newWorld(); }, function () { S.engine = "failed"; invalidate(); });
    } catch (_) { S.engine = "failed"; }
    invalidate();
  }
  start();
})();
