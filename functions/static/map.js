"use strict";
// The world map screen (design: layout A). The words and small decisions are in maptools.js.
//
// What it shows comes from GET /api/map (which tiles exist, world spawn, portals; beds only for
// the owner and moderators) and from the status the page already polls (st.positions: where the
// online players are, only if this visitor may see that). Tiles are PNGs behind the key: they are
// fetched with the X-Key header and drawn on a canvas (the page's CSP allows no blob: images).
//
// Everything from the server is treated as data: names and numbers reach the screen through
// textContent or canvas text, never as HTML.
//
// Waypoints (GET /api/map/waypoints, the contract is at the top of functions/waypoints.py): each
// has an icon and a display of its own. A prominent one is a large icon with its name at every
// zoom; a normal one is a dot from far away, an icon closer, and named close up (mapWpLevel).
// A card opens when one is clicked. Friends only read them: the Drop pin button, the Remove
// button and the Icon and Display boxes are built here, and only for someone the server says may
// use them (it checks again on every change). A world has its own waypoints.
//
// The Layers panel, the icons' frames, the hit test and moving about are mapview.js, shared with
// the seed viewer.
//
// Predicted (the last part of this file): for a world whose owner allows spoilers, and only
// then, GET /api/map says so and the menu gets a Predicted group, every layer unticked until this
// device ticks one. The code that predicts (mappred.js, /static/seedmap) is loaded only then.
// The world's seed is asked for (GET /api/map/seed, the one request that carries it) only when a
// Predicted layer is ticked or Find nearest is asked for a predicted kind; it is held in memory
// here and nowhere else: not in the address, not on the device, not in any other request. For
// any other world none of this exists on the page: no group, no line about one, no request.
// No setting is shown or changed here: the map's settings are in Server settings > Map (app.js),
// for the owner.

(() => {
  const mm = $("mm"), canvas = $("mmCanvas"), g = canvas.getContext("2d");
  const PHONE_MAP = matchMedia("(max-width: 700px)");
  const PIX = getComputedStyle(document.documentElement).getPropertyValue("--pix").trim() || "monospace";
  let prefs = readPrefs();
  const on = new Set(prefs.on);
  let map = null, why = "", world = null, loadedAt = 0, loading = false;
  let dim = "over", s = 1, cx = 0, cz = 0, placed = {};      // placed: dimensions already centred
  let view = null;                                             // the shared pan and zoom (mapview.js), wired below
  let origin = null, chose = false, point = null, target = null, hover = null;
  let W = 0, H = 0, dpr = 1, queued = false;
  const shown = new Map();                                     // a tile's place -> the version of it last loaded
  const tiles = new Map(), waiting = [];                       // key -> {bmp, state}
  const land = document.createElement("canvas"), lg = land.getContext("2d");   // the explored land of this frame
  const fogs = {};                                             // dimension -> the fog pattern
  // The textures of the closest zooms (mapdetail.js); null where the browser cannot read their files.
  const bytes = (url, head) => fetch(url, head).then((r) => { if (!r.ok) throw new Error(String(r.status)); return r.arrayBuffer(); });
  const detail = mapDetailLayer({ get: (url) => bytes(url, { headers: { "X-Key": KEY } }), sheet: (url) => bytes(url), redraw: () => draw() });
  let keys = false;                                            // keys: the keyboard is moving the map (the middle is marked)
  // measuring: the Measure button is pressed. Only then does a press on the map measure; without
  // it a press picks a marker (`target` is then just the one picked) and nothing else.
  // went: where Go to last went, marked with a cross.
  let measuring = false, went = null;
  let fetching = 0, shownFor = "", toldText = "";               // toldText: what Go to or Find nearest last said
  // Waypoints: the list as the server last gave it; `pop` is the marker whose card is open;
  // `pin` is a pin being dropped ({stage: "place"}, then {stage: "name", x, z}).
  let wps = [], makersOff = new Set(), over = null, wpMax = 24, wpAdd = false, wpAs = "", wpAsk = 0, pop = null, pin = null, sure = null, busy = false, popSig = "", saidTimer = 0;
  // The viewer's own filters: "Prominent only" and the icons switched off are kept on this device;
  // the players switched off only for this visit (names are not left in a browser's storage).
  const iconsOff = new Set(prefs.icons);
  const filt = () => ({ prom: prefs.prom, icons: iconsOff, makers: makersOff });
  const seen = (w) => mapWpSeen(w, filt());
  // Predicted: the layers this device ticked (none at first), and everything else about them at
  // the end of this file.
  const pon = new Set(prefs.pred);

  function readPrefs() { let raw = null; try { raw = localStorage.getItem("mc-map"); } catch (e) { /* private mode */ } return mapPrefs(raw, PHONE_MAP.matches); }
  function savePrefs() { try { localStorage.setItem("mc-map", JSON.stringify({ menu: prefs.menu, on: Array.from(on), groups: prefs.groups, known: MAP_LAYERS.map((l) => l.id), prom: prefs.prom, icons: Array.from(iconsOff), pred: Array.from(pon), predOver: prefs.predOver })); } catch (e) { /* private mode */ } }
  const isOpen = () => $("mapScreen").classList.contains("on");
  const players = () => (st && Array.isArray(st.positions) && can("map.positions") ? st.positions : []);
  const layers = () => mapLayersFor(dim, can);
  const markers = () => { const real = mapMarkers(map, dim, new Set(layers().filter((l) => on.has(l.id)).map((l) => l.id)), players(), wps.filter(seen)); return predLive() ? real.concat(predMarks()) : real; };
  const el = (tag, cls, text) => { const e = document.createElement(tag); if (cls) e.className = cls; if (text != null) e.textContent = text; return e; };

  // ---- icons: our own 7x7 bitmaps in a solid frame (solid = real, read from the world)
  // id: a layer's, or "wp:" and one of a waypoint's 14.
  // An icon: its 7x7 picture in a dark box with a frame of its colour. The frame is as thick as
  // a cell, or `thin` pixels (a waypoint's: thin, so the picture is what is seen), and a thin
  // one has a one-pixel dark edge outside it so it reads on any land.
  function drawIcon(c, id, col, px, x, y, thin) {
    const rows = id.startsWith("wp:") ? MAP_WP_ICONS[id.slice(3)] : MAP_ICON[id], size = 7 * px + 2 * px;
    if (thin) { c.fillStyle = "rgba(0,0,0,.85)"; c.fillRect(x - 1, y - 1, size + 2, size + 2); }
    mapIconSolid(c, rows, col, px, x, y, thin || px);       // mapview.js: the solid frame of something real
  }
  // An icon for a list or a card. A waypoint's is drawn as on the map: two pixels a cell in a
  // one-pixel frame, so the picture is what is seen (at one pixel a cell the frame and the
  // picture touch and it reads as a block of colour).
  function iconCanvas(l) {
    const c = el("canvas"), wp = l.id.startsWith("wp:"); c.width = c.height = wp ? 22 : 11; c.getContext("2d").imageSmoothingEnabled = false;
    if (wp) drawIcon(c.getContext("2d"), l.id, l.col, 2, 2, 2, 1); else drawIcon(c.getContext("2d"), l.id, l.col, 1, 1, 1);
    return c;
  }
  // A square of a maker's colour: what a normal waypoint is from far away.
  function dotCanvas(col) { const c = el("canvas"), d = c.getContext("2d"); c.width = c.height = 11; d.fillStyle = "#000"; d.fillRect(2, 2, 7, 7); d.fillStyle = col; d.fillRect(3, 3, 5, 5); return c; }

  // ---- fog: unexplored land, a dark speckled pattern that moves with the map
  function fogTile(d) {
    const c = el("canvas"), f = c.getContext("2d"), [base, tone, speck] = MAP_FOG[d]; c.width = c.height = 32;
    f.fillStyle = base; f.fillRect(0, 0, 32, 32);
    f.fillStyle = tone; [[0, 0], [16, 8], [8, 16], [24, 24]].forEach(([x, y]) => f.fillRect(x, y, 8, 8));
    f.fillStyle = speck; [[5, 3], [21, 11], [12, 21], [28, 29], [2, 26]].forEach(([x, y]) => f.fillRect(x, y, 2, 2));
    return c;
  }
  function fogSwatch() { const c = el("canvas", "mm-fog"); c.width = c.height = 16; c.getContext("2d").drawImage(fogTile(dim), 0, 0); return c; }

  // ---- the menu
  function setMenu(open) {
    prefs.menu = open; savePrefs();
    mm.classList.toggle("menu-open", open);
    $("mmMenuBtn").setAttribute("aria-expanded", open ? "true" : "false");   // looks pressed while open (app.css)
    resize();
  }
  function count(l) {
    const m = (map && map.markers && map.markers[dim]) || {};
    if (l.id === "portals") return (m.portals || []).length;
    if (l.id === "beds") return (m.beds || []).length;
    if (l.id === "allbeds") return (m.allbeds || []).length;
    if (l.id === "waypoints") return wps.filter((w) => w.dim === dim).length;
    if (l.id === "players") return players().filter((p) => p.dim === dim).length;
    return null;
  }
  // The menu is rebuilt only when what it shows has changed (each status poll asks), and a row
  // that had the keyboard's focus has it again afterwards.
  let menuSig = null;
  function paintMenu() {
    const all = layers(), box = $("mmGroups");
    const pl = predLayers();
    $("mmCount").textContent = String(all.filter((l) => on.has(l.id)).length + pl.filter((l) => pon.has(l.id)).length);
    paintFrom(); paintTools();
    const sig = JSON.stringify([dim, MAP_GROUPS.map(([gid]) => prefs.groups[gid] !== false), all.map((l) => [l.id, on.has(l.id), count(l)]),
                                mapMakers(wps, dim).map((m) => [m.key, m.n, makersOff.has(m.key)]),
                                prefs.prom, prefs.groups.icon, prefs.groups.maker, wps.filter((w) => w.dim === dim && w.display === "prominent").length,
                                mapIconsInUse(wps, dim, iconsOff).map((r) => [r.icon, r.n, iconsOff.has(r.icon)]),
                                pl.length ? predMenuSig(pl) : 0]);
    if (sig === menuSig) return;
    menuSig = sig;
    const had = box.contains(document.activeElement) ? document.activeElement : null;
    const again = had && (had.dataset.maker ? '[data-maker="' + had.dataset.maker + '"]' : had.dataset.wicon ? '[data-wicon="' + had.dataset.wicon + '"]' : had.dataset.prom ? "[data-prom]" : had.dataset.pred ? '[data-pred="' + had.dataset.pred + '"]' : had.dataset.sub ? '[data-sub="' + had.dataset.sub + '"]' : had.dataset.layer ? '[data-layer="' + had.dataset.layer + '"]' : '[data-group="' + had.dataset.group + '"]');
    build(all, box, pl);
    const back = again && box.querySelector(again); if (back) back.focus({ preventScroll: true });
  }
  // The groups and rows are the shared panel (mapview.js, mapMenuBuild); what is said in them and
  // what a press does is this screen's.
  function build(all, box, pl) {
    mapMenuBuild(box, {
      // The Predicted group is there only when there are predicted layers to offer (predLayers).
      groups: pl.length ? MAP_GROUPS_PRED : MAP_GROUPS, layers: all.concat(pl.map((l) => ({ id: "p-" + l.id, group: "pred", label: l.label, pred: l }))), wrap: true,
      icon: (l) => (l.pred ? predIcon(l.pred) : iconCanvas(l)),
      open: (gid) => prefs.groups[gid] !== false, on: (id) => (id.startsWith("p-") ? pon.has(id.slice(2)) : on.has(id)), tally: (n) => n + " on",
      head(head, gid, open) {
        head.setAttribute("aria-expanded", open ? "true" : "false");
        head.onclick = () => { prefs.groups[gid] = !open; savePrefs(); paintMenu(); };
      },
      row(row, l, label, num, rows) {
        row.setAttribute("role", "switch");
        if (l.pred) { predRow(row, l.pred, rows); return; }
        row.setAttribute("aria-checked", on.has(l.id) ? "true" : "false");
        if (l.live) label.append(el("small", "", "live"));
        if (l.perm === "map.beds") label.append(el("small", "", "owner and moderators only"));
        const n = count(l);
        num.textContent = n == null ? "" : String(n);
        row.onclick = () => { if (on.has(l.id)) on.delete(l.id); else on.add(l.id); savePrefs(); paintMenu(); draw(); };
        if (l.id === "waypoints" && on.has("waypoints")) paintMakers(rows);
      },
      after(gid) {
        if (gid === "pred") predFoot(box);
        if (gid !== "real") return;         // the one thing on the map that is not a layer: what blank means
        const key = el("p", "mm-legend"); key.append(fogSwatch(), el("span", "", "Unexplored: nobody has been there"));
        box.append(key);
      },
    });
  }
  // Under Waypoints, the viewer's own filters: Prominent only, By icon (the icons in use here,
  // which is also the key to them) and By player (each with the colour of their waypoints; not
  // there when names are not shown). A waypoint shows when it passes all three.
  function paintMakers(rows) {
    const here = wps.filter((w) => w.dim === dim); if (!wps.length || (!here.length && !prefs.prom && !iconsOff.size)) return;
    const box = el("div", "mm-makers"); box.setAttribute("role", "group"); box.setAttribute("aria-label", "Which waypoints show");
    const sw = (key, val, isOn, pic, text, n, flip) => {
      const row = el("button", "mm-row mm-maker"); row.type = "button"; row.setAttribute("role", "switch"); row.dataset[key] = val;
      row.setAttribute("aria-checked", isOn ? "true" : "false");
      row.append(el("span", "mm-box"), pic, el("span", "mm-rl", text), el("span", "mm-rn", String(n)));
      row.onclick = () => { flip(); paintMenu(); draw(); };       // paintMenu puts the focus back on the row it rebuilt
      box.append(row);
    };
    sw("prom", "1", prefs.prom, iconCanvas({ id: "wp:star", col: "#f2ead8" }), "Prominent only", here.filter((w) => w.display === "prominent").length,
       () => { prefs.prom = !prefs.prom; savePrefs(); });
    // The two lists fold, like the groups above them (and stay folded on this device).
    const head = (key, text, n) => {
      const open = prefs.groups[key] !== false, h = el("button", "mm-mh"); h.type = "button"; h.dataset.sub = key; h.setAttribute("aria-expanded", open ? "true" : "false");
      h.append(el("span", "mm-tw", open ? "v" : ">"), el("span", "", text), el("span", "mm-gn", n ? n + " off" : ""));
      h.onclick = () => { prefs.groups[key] = !open; savePrefs(); paintMenu(); };
      box.append(h); return open;
    };
    const icons = mapIconsInUse(wps, dim, iconsOff);
    if (icons.length && head("icon", "By icon", icons.filter((r) => iconsOff.has(r.icon)).length)) icons.forEach((r) => sw("wicon", r.icon, !iconsOff.has(r.icon), iconCanvas({ id: "wp:" + r.icon, col: "#f2ead8" }), r.label, r.n,
      () => { if (iconsOff.has(r.icon)) iconsOff.delete(r.icon); else iconsOff.add(r.icon); savePrefs(); }));
    const list = mapMakers(wps, dim);
    if (list.length && head("maker", "By player", list.filter((mk) => makersOff.has(mk.key)).length)) list.forEach((mk, i) => sw("maker", String(i), !makersOff.has(mk.key), dotCanvas(mk.col), mk.label, mk.n,
      () => { if (makersOff.has(mk.key)) makersOff.delete(mk.key); else makersOff.add(mk.key); }));
    rows.append(box);
  }
  function paintFrom() {
    const sel = $("mmFrom"), list = mapOrigins(players(), dim, !!(map && map.spawn));
    const sig = list.map((o) => o.id + "\n" + o.label).join("\n");
    // Until the visitor chooses, it is the first start there is (before the map has loaded that is
    // only "A point I click"; once it has, a player or the spawn).
    if (!chose || !list.some((o) => o.id === origin)) { if (origin !== list[0].id) { point = null; } origin = list[0].id; }
    if (sel.dataset.sig !== sig) {
      sel.textContent = "";
      list.forEach((o) => { const opt = el("option", "", o.label); opt.value = o.id; sel.append(opt); });
      sel.dataset.sig = sig;
    }
    sel.value = origin;
  }
  // ---- tools: Go to and Find nearest, under the Tools group (index.html has the boxes). Only
  // real things: what this visitor is already shown. The words and the search are maptools.js.
  function paintTools() {
    setCls($("mmTools"), "hide", !map || prefs.groups.tool === false);
    const sel = $("mmFindSel"), list = mapFindKinds(layers()).concat(predKinds()), sig = list.map((k) => k.id).join(" ");
    if (sel.dataset.sig !== sig) {
      const was = sel.value; sel.textContent = "";
      list.forEach((k) => { const opt = el("option", "", k.label); opt.value = k.id; sel.append(opt); });
      sel.dataset.sig = sig; if (list.some((k) => k.id === was)) sel.value = was;
    }
    setDis($("mmFindBtn"), !list.length);
    setText($("mmFound"), toldText || MAP_FIND_HINT);
  }
  // An answer is in the menu; on a phone the menu is a sheet over the map, so it is put away
  // and the answer is said over the map instead.
  function told(text, answer) {
    toldText = text; setText($("mmFound"), text);
    if (answer && PHONE_MAP.matches && prefs.menu) { setMenu(false); said(text); }
  }
  function goTo() {
    const go = map && mapGoTo($("mmGoX").value, $("mmGoZ").value);
    if (!map) return;
    if (!go) { told(MAP_GO_RULE); return; }
    if (view) view.stop();
    cx = go.p.x; cz = go.p.z; remember(); pop = null; sure = null;
    // The place is marked with a cross. While measuring it is also measured: as the start when
    // measuring is from a clicked point, else as where to.
    went = { x: cx, z: cz };
    if (!measuring) target = null;
    else if (origin === "point") { point = { x: cx, z: cz }; target = null; }
    else target = { x: cx, z: cz, name: mapPointName(go.p), id: "pt" };
    told(mapGoText(go), true); chrome(); draw();
  }
  function findNearest() {
    const kind = $("mmFindSel").value;
    if (map && kind.startsWith("pk:")) { predFind(kind.slice(3)); return; }
    finding++;                                                  // a predicted search still under way is no longer wanted
    if (!map || !mapFindKinds(layers()).some((k) => k.id === kind)) return;
    const o = mapOriginPos(origin, dim, players(), map.spawn, point) || { x: Math.round(cx), z: Math.round(cz), name: MAP_MIDDLE };
    const hit = mapNearestOf(mapMarkers(map, dim, new Set([kind]), players(), wps.filter(seen)), o);
    if (!hit) { told(MAP_FIND_NONE); return; }
    if (!on.has(kind)) { on.add(kind); savePrefs(); }          // its layer comes on: the answer never points at nothing
    const m = hit.m;
    target = { x: m.x, z: m.z, name: m.name, id: m.id }; pop = kind === "waypoints" ? m.id : null; pin = null; sure = null;
    if (view) view.stop();
    const c = mapFindCentre(o, m, s, W, H); cx = c.x; cz = c.z; remember();
    told(mapFoundText(m, o, hit.d), true); paintMenu(); chrome(); draw();
  }
  $("mmGoBtn").onclick = goTo; $("mmFindBtn").onclick = findNearest;
  [$("mmGoX"), $("mmGoZ")].forEach((box) => box.addEventListener("keydown", (e) => { if (e.key === "Enter") { e.preventDefault(); goTo(); } }));
  function paintDims() {
    const box = $("mmDims");
    if (!box.children.length) MAP_DIMS.forEach((d) => {
      const b = el("button", "btn mm-btn"); b.type = "button"; b.setAttribute("role", "tab"); b.dataset.dim = d;
      b.onclick = () => setDim(d); box.append(b);
    });
    Array.from(box.children).forEach((b) => {
      b.textContent = PHONE_MAP.matches ? MAP_DIM_SHORT[b.dataset.dim] : MAP_DIM_NAME[b.dataset.dim];
      b.setAttribute("aria-selected", b.dataset.dim === dim ? "true" : "false");
    });
  }
  function setDim(d) {
    dim = d; target = null; point = null; hover = null; pop = null; pin = null; if (view) view.stop();
    toldText = ""; went = null; measuring = false;           // another dimension ends a measurement
    if (!placed[d]) { const c = mapCenter(map, d); cx = c.x; cz = c.z; s = 1; remember(); }
    else { cx = placed[d].cx; cz = placed[d].cz; s = placed[d].s; }
    finding++; paintDims(); paintMenu(); predWant(); chrome(); draw();
  }
  const remember = () => { placed[dim] = { cx, cz, s }; };

  // ---- tiles
  function tile(level, x, z) {
    const ver = map.dims[dim].tiles[String(level)][x + "_" + z];
    if (ver === undefined) return null;
    const base = world + "/" + dim + "/" + level + "/" + x + "_" + z, key = base + "/" + ver;
    let t = tiles.get(key);
    if (!t) {
      t = { bmp: null, state: "wait", base, url: "/api/map/tile?d=" + dim + "&l=" + level + "&x=" + x + "&z=" + z + "&v=" + ver };
      tiles.set(key, t); waiting.push(t); pump();
    }
    t.used = Date.now();
    return t;
  }
  function pump() {
    while (fetching < 6 && waiting.length) {
      const t = waiting.pop();           // newest first: what is on screen now
      fetching++; t.state = "load";
      fetch(t.url, { headers: { "X-Key": KEY } })
        .then((r) => { if (!r.ok) throw new Error(String(r.status)); return r.blob(); })
        .then((b) => createImageBitmap(b))
        .then((bmp) => { t.bmp = bmp; t.state = "ok"; shown.set(t.base, t); draw(); })
        .catch(() => { t.state = "bad"; t.retry = Date.now() + 20000; })
        .finally(() => { fetching--; pump(); });
    }
    if (tiles.size > 400) {              // keep what was drawn most recently
      Array.from(tiles.entries()).sort((a, b) => (a[1].used || 0) - (b[1].used || 0)).slice(0, tiles.size - 300).forEach(([k, t]) => {
        if (t.state === "ok" || t.state === "bad") { if (t.bmp && t.bmp.close) t.bmp.close(); tiles.delete(k); if (shown.get(t.base) === t) shown.delete(t.base); }
      });
    }
  }

  // ---- drawing
  const sx = (x) => Math.round((x - cx) * s + W / 2), sz = (z) => Math.round((z - cz) * s + H / 2);
  function resize() {
    const r = $("mmMap").getBoundingClientRect(); dpr = Math.max(1, Math.min(3, window.devicePixelRatio || 1));
    W = Math.max(1, Math.round(r.width)); H = Math.max(1, Math.round(r.height));
    if (canvas.width !== W * dpr || canvas.height !== H * dpr) { canvas.width = W * dpr; canvas.height = H * dpr; }
    draw();
  }
  function draw() { if (queued || !isOpen()) return; queued = true; requestAnimationFrame(() => { queued = false; paint(); }); }
  function paint() {
    g.setTransform(dpr, 0, 0, dpr, 0, 0); g.imageSmoothingEnabled = false;
    // Everything starts as fog (unexplored); the land people have been to is drawn over it.
    if (!fogs[dim]) fogs[dim] = g.createPattern(fogTile(dim), "repeat");
    const fx = ((-cx * s + W / 2) % 32 + 32) % 32, fz = ((-cz * s + H / 2) % 32 + 32) % 32;
    g.save(); g.translate(fx - 32, fz - 32); g.fillStyle = fogs[dim]; g.fillRect(0, 0, W + 64, H + 64); g.restore();
    if (land.width !== canvas.width || land.height !== canvas.height) { land.width = canvas.width; land.height = canvas.height; }
    lg.setTransform(dpr, 0, 0, dpr, 0, 0); lg.imageSmoothingEnabled = false; lg.clearRect(0, 0, W, H);
    const has = !!(map && map.dims[dim]);
    const empty = mapEmptyText(map ? "" : why, st && st.map && st.map.job, dim, has, st && st.map && st.map.live);
    setText($("mmEmpty"), empty); setCls($("mmEmpty"), "hide", !empty);
    // Predicted biomes go where nobody has been: under the explored land, cut to its shape (so
    // the land's tiles are needed even with Terrain unticked), or, if this device asked for it,
    // at half strength over everything.
    const pb = predLive() && pon.has("biomes"), terrain = has && on.has("terrain");
    predPlanFor();
    if (terrain || (has && pb && !prefs.predOver)) {
      const level = mapLevel(s, map.levels);
      // Coarser tiles first, so there is something under a tile that is still loading.
      for (let l = map.levels; l >= level; l--) {
        if (l !== level && l !== Math.min(map.levels, level + 2)) continue;
        const v = mapTilesInView(cx, cz, s, W, H, l);
        if ((v.x1 - v.x0 + 1) * (v.z1 - v.z0 + 1) > 400) continue;
        for (let tz = v.z0; tz <= v.z1; tz++) for (let tx = v.x0; tx <= v.x1; tx++) {
          const t = tile(l, tx, tz);
          if (t && t.state === "bad" && Date.now() > t.retry) { t.state = "wait"; waiting.push(t); pump(); }
          // A tile whose new version is still on its way: the one that was there stays until it arrives.
          const had = t && !t.bmp ? shown.get(t.base) : null, b = t && t.bmp ? t.bmp : had && had.bmp;
          if (had) had.used = Date.now();
          if (!b) continue;
          const x0 = sx(tx * v.size), z0 = sz(tz * v.size);
          lg.drawImage(b, x0, z0, sx((tx + 1) * v.size) - x0, sz((tz + 1) * v.size) - z0);
        }
      }
      // Zoomed right in: the blocks' textures over the colour map, for what is on screen.
      const fade = mapDetailFade(s), blocks = map.dims[dim].blocks;
      if (terrain && fade > 0 && detail && blocks) detail.paint(lg, { world, dim, blocks, cx, cz, s, W, H, fade, sx, sz });
      if (pb && !prefs.predOver) paintPred(land, 0.85);
      // One picture of the land, with a soft dark edge where it meets the fog.
      if (terrain) {
        g.save(); g.setTransform(1, 0, 0, 1, 0, 0); g.shadowColor = "rgba(0,0,0,.85)"; g.shadowBlur = 14 * dpr;
        g.drawImage(land, 0, 0); g.restore();
      }
    } else if (pb && !prefs.predOver) paintPred(null, 0.85);
    if (pb && prefs.predOver) paintPred(null, 0.5);
    if (predLive() && pon.has("slime") && dim === "over" && s >= 1) P.drawSlime(g);
    if (on.has("grid")) paintGrid();
    const o = mapOriginPos(origin, dim, players(), map && map.spawn, point);
    if (measuring && o && target) {
      g.strokeStyle = "#000"; g.lineWidth = 4; g.setLineDash([]); g.beginPath(); g.moveTo(sx(o.x), sz(o.z)); g.lineTo(sx(target.x), sz(target.z)); g.stroke();
      g.strokeStyle = "#ffffa0"; g.lineWidth = 2; g.setLineDash([6, 6]); g.beginPath(); g.moveTo(sx(o.x), sz(o.z)); g.lineTo(sx(target.x), sz(target.z)); g.stroke(); g.setLineDash([]);
    }
    const all = markers(), top = all.find((m) => m.id === over);        // the one under the pointer is drawn last, over its neighbours
    const big = (m) => (m.layer === "waypoints" && m.display === "prominent" ? 1 : 0);
    all.sort((a, b) => big(a) - big(b));                                 // a prominent one and its name go over the small ones
    // What has room (mapDeclutter). Icons, in this order: the one pointed at or picked, the
    // prominent waypoints, players and the map's own markers, then the other waypoints (one whose
    // icon would lie over another is drawn as a dot). Then the names, in the same order with the
    // players' last: a name never lies over an icon or another name. It moves, or is left out.
    const first = (m) => (m === top || (target && target.id === m.id) ? 0 : big(m) ? 1 : m.layer !== "waypoints" ? 2 : 3);
    const marks = all.map((m) => ({ m, box: markBoxes(m, target && target.id === m.id) })).filter((q) => q.box);
    marks.sort((a, b) => first(a.m) - first(b.m));
    const room = mapDeclutter(marks.map((q) => ({ icon: q.box.icon, dot: q.box.dot, names: q.box.names, keep: first(q.m) === 0, last: q.m.layer === "players" })));
    spots = new Map(marks.map((q, i) => [q.m.id, { small: room[i].small, name: room[i].name < 0 ? null : q.box.names[room[i].name] }]));
    all.forEach((m) => { if (m !== top) paintMarker(m, target && target.id === m.id); });
    if (top) paintMarker(top, target && target.id === top.id);
    if (target && target.pred && !all.some((m) => m.id === target.id)) {     // what Find nearest found, until its marker is worked out
      const x = sx(target.x), z = sz(target.z);
      g.strokeStyle = "#000"; g.lineWidth = 4; g.strokeRect(x - 9, z - 9, 18, 18); g.strokeStyle = "#ffffa0"; g.lineWidth = 2; g.strokeRect(x - 9, z - 9, 18, 18);
    }
    if (went) mapCross(g, sx(went.x), sz(went.z), 7);                  // where Go to went
    [measuring && origin === "point" && point, measuring && target && target.id === "pt" && target].forEach((p) => {
      if (!p) return;
      const x = sx(p.x), z = sz(p.z); g.fillStyle = "#000"; g.fillRect(x - 5, z - 5, 10, 10); g.fillStyle = "#ffffa0"; g.fillRect(x - 3, z - 3, 6, 6);
    });
    if (keys) mapCross(g, W / 2, H / 2, 8);       // moved by keyboard: mark the middle, which is what Enter measures to
    if (pin && pin.stage === "name") drawIcon(g, "wp:" + pin.icon, "#ffffa0", 2, sx(pin.x) - 9, sz(pin.z) - 9, 1);   // where the new pin will be
    paintSign(o); paintMode(o);
    paintPin(); paintPop();
    const d = map && map.dims[dim];
    const stamp = d ? mapStamp(d.at, Date.now() / 1000, on.has("players") && players().length > 0) : "";
    setText($("mmStamp"), stamp); setCls($("mmStamp"), "hide", !stamp);
    paintCoords();
  }
  function paintGrid() {
    const step = s >= 0.5 ? 16 : 512;      // chunks close up, regions (512 blocks) from far away
    g.fillStyle = "rgba(255,255,255,.22)";
    const x0 = Math.floor((cx - W / 2 / s) / step) * step, z0 = Math.floor((cz - H / 2 / s) / step) * step;
    for (let x = x0; sx(x) <= W; x += step) g.fillRect(sx(x), 0, 1, H);
    for (let z = z0; sz(z) <= H; z += step) g.fillRect(0, sz(z), W, 1);
  }
  const heads = new Map();
  let spots = new Map();     // marker id -> {small: its icon is drawn as a dot, name: where its name goes or null}
  // How a waypoint is drawn here: its level, and how large its icon is.
  function wpLook(m, picked) {
    const x = sx(m.x), z = sz(m.z), near = picked || over === m.id, lv = mapWpLevel(m.display, s, near);
    const px = lv === 3 && !PHONE_MAP.matches ? 3 : 2, half = lv === 0 ? 4 : Math.ceil(px * 4.5);
    return { x, z, near, lv, px, half };
  }
  function wpName(m, k) {
    const t = mapFlagLabel(m, k.near);
    g.font = "8px " + PIX; const wn = Math.ceil(g.measureText(t.name).width);
    g.font = "7px " + PIX; const wb = t.by ? Math.ceil(g.measureText(t.by).width) : 0;
    return { t, wn, w: wn + wb + 8 };
  }
  // The room a marker takes: its icon's box, the dot it may become (a normal waypoint), and the
  // places its name may go, the best first. [x, y, w, h] each; null if it is off the screen.
  function markBoxes(m, picked) {
    const x = sx(m.x), z = sz(m.z);
    if (x < -40 || z < -40 || x > W + 40 || z > H + 40) return null;
    if (m.layer === "players") {
      g.font = "8px " + PIX; const w = Math.ceil(g.measureText(m.name).width) + 8, x0 = Math.round(x - w / 2);
      return { icon: [x - 11, z - 11, 22, 22], dot: null, names: [[x0, z + 14, w, 14], [x0, z - 28, w, 14], [x + 14, z - 7, w, 14], [x - 14 - w, z - 7, w, 14]] };
    }
    if (m.pred) {                           // a predicted place: its dashed icon, and its name once it is picked
      const h = Math.ceil(predPx() * 5.5), icon = [x - h, z - h, 2 * h, 2 * h];
      if (!picked) return { icon, dot: null, names: [] };
      g.font = "8px " + PIX; const w = Math.ceil(g.measureText(m.name).width) + 8, x0 = Math.round(x - w / 2);
      return { icon, dot: null, names: [[x0, z + h + 4, w, 14], [x0, z - h - 18, w, 14], [x + h + 4, z - 7, w, 14], [x - h - 4 - w, z - 7, w, 14]] };
    }
    if (m.layer === "allbeds") return { icon: [x - 4, z - 4, 8, 8], dot: null, names: [] };
    if (m.layer === "beds") {               // a player's bed: its icon and "<name>'s bed"
      g.font = "8px " + PIX; const w = Math.ceil(g.measureText(m.name).width) + 8, x0 = Math.round(x - w / 2);
      return { icon: [x - 9, z - 9, 18, 18], dot: null, names: [[x0, z + 12, w, 14], [x0, z - 26, w, 14], [x + 12, z - 7, w, 14], [x - 12 - w, z - 7, w, 14]] };
    }
    if (m.layer !== "waypoints") return { icon: [x - 9, z - 9, 18, 18], dot: null, names: [] };
    const k = wpLook(m, picked), h = k.half, dot = [x - 4, z - 4, 8, 8];
    if (k.lv === 0) return { icon: dot, dot: null, names: [] };
    const icon = [x - h - 1, z - h - 1, 2 * h + 2, 2 * h + 2];
    if (k.lv < 2) return { icon, dot, names: [] };
    const w = wpName(m, k).w, x0 = Math.round(x - w / 2);
    return { icon, dot: k.lv === 2 && !k.near ? dot : null, names: [[x0, z + h + 4, w, 14], [x0, z - h - 18, w, 14], [x + h + 4, z - 7, w, 14], [x - h - 4 - w, z - 7, w, 14]] };
  }
  function paintMarker(m, picked) {
    const x = sx(m.x), z = sz(m.z), at = spots.get(m.id);
    if (!at) return;
    if (m.layer === "players") {
      let h = heads.get(m.name); if (!h) { h = headFor(m.name); heads.set(m.name, h); }
      g.fillStyle = "#000"; g.fillRect(x - 11, z - 11, 22, 22); g.fillStyle = picked ? "#ffffa0" : "#ffd36b"; g.fillRect(x - 10, z - 10, 20, 20);
      g.drawImage(h, x - 8, z - 8, 16, 16);
      if (!at.name) return;
      g.font = "8px " + PIX; g.textAlign = "left"; g.textBaseline = "top";
      g.fillStyle = "rgba(0,0,0,.72)"; g.fillRect(at.name[0], at.name[1], at.name[2], 14); g.fillStyle = "#fff"; g.fillText(m.name, at.name[0] + 4, at.name[1] + 3);
      return;
    }
    if (m.pred) {                          // predicted, not seen: a dashed, open frame (mapview.js), never a solid one
      const h = Math.ceil(predPx() * 5.5);
      mapIconDashed(g, MAP_PRED_ICON[m.pl], x, z, predPx(), m.col);
      if (picked) { g.strokeStyle = "#ffffa0"; g.lineWidth = 2; g.strokeRect(x - h - 2, z - h - 2, 2 * h + 4, 2 * h + 4); }
      if (at.name) {
        g.font = "8px " + PIX; g.textAlign = "left"; g.textBaseline = "top";
        g.fillStyle = "rgba(0,0,0,.72)"; g.fillRect(at.name[0], at.name[1], at.name[2], 14); g.fillStyle = "#fff"; g.fillText(m.name, at.name[0] + 4, at.name[1] + 3);
      }
      return;
    }
    const l = MAP_LAYERS.find((q) => q.id === m.layer);
    if (l.dot) {                           // one of all the other beds: a small dot, no name
      g.fillStyle = "rgba(0,0,0,.85)"; g.fillRect(x - 3, z - 3, 6, 6); g.fillStyle = picked ? "#ffffa0" : l.col; g.fillRect(x - 2, z - 2, 4, 4);
      return;
    }
    if (m.layer !== "waypoints") {
      if (picked) { g.fillStyle = "#ffffa0"; g.fillRect(x - 11, z - 11, 22, 22); }
      drawIcon(g, l.id, l.col, 2, x - 9, z - 9);
      if (m.layer === "beds" && at.name) {
        g.font = "8px " + PIX; g.textAlign = "left"; g.textBaseline = "top";
        g.fillStyle = "rgba(0,0,0,.72)"; g.fillRect(at.name[0], at.name[1], at.name[2], 14); g.fillStyle = "#fff"; g.fillText(m.name, at.name[0] + 4, at.name[1] + 3);
      }
      return;
    }
    // A waypoint: a dot, an icon, an icon and its name, or (prominent) a large icon and its name.
    const k = wpLook(m, picked), { lv, px, half } = k, col = m.col || l.col;
    if (lv === 0 || at.small) { g.fillStyle = "rgba(0,0,0,.85)"; g.fillRect(x - 4, z - 4, 8, 8); g.fillStyle = col; g.fillRect(x - 3, z - 3, 6, 6); return; }
    if (picked) { g.fillStyle = "#ffffa0"; g.fillRect(x - half - 3, z - half - 3, 2 * half + 6, 2 * half + 6); }
    drawIcon(g, "wp:" + m.icon, col, px, x - half, z - half, 1);
    if (!at.name) return;
    // The name; under the pointer or picked, also whose it is, smaller and dimmer.
    g.textAlign = "left"; g.textBaseline = "top";
    const { t, wn } = wpName(m, k), [x0, y0, w] = at.name;
    g.fillStyle = t.by ? "rgba(0,0,0,.88)" : "rgba(0,0,0,.72)"; g.fillRect(x0, y0, w, 14);
    g.font = "8px " + PIX; g.fillStyle = "#fff"; g.fillText(t.name, x0 + 4, y0 + 3);
    if (t.by) { g.font = "7px " + PIX; g.fillStyle = "#c9c2b0"; g.fillText(t.by, x0 + 4 + wn, y0 + 4); }
  }

  // ---- waypoints: the card, and (owner and moderators) Drop pin and Remove
  const popWaypoint = () => (pop && on.has("waypoints") ? wps.find((w) => "w:" + w.id === pop && w.dim === dim && seen(w)) : null);
  const canPin = () => !!map && wpAdd && can("waypoints.add");
  // A short word from the map, just above the lowest lines on its left (the terrain stamp, else
  // the coordinates): never over them, nor over Drop pin, which sits lower on the right.
  function said(text) {
    const box = $("mmSaid"); setText(box, text || ""); setCls(box, "hide", !text);
    if (text) {
      const area = box.offsetParent, under = [$("mmStamp"), $("mmCoords")].find((e) => e && !e.classList.contains("hide") && e.offsetHeight);
      if (area && under) box.style.bottom = Math.round(area.clientHeight - under.offsetTop + 6) + "px";
    }
    clearTimeout(saidTimer); if (text) saidTimer = setTimeout(() => said(""), 5000);
  }
  function takeWaypoints(a) {
    wpAsk++;                                  // an answer asked for before this one is out of date
    wps = mapWithMakers(mapWaypoints(a)); wpMax = mapNameMax(a); wpAdd = !!(a && a.can && a.can.add === true); wpAs = a && typeof a.pin_as === "string" && a.pin_as.length <= 40 ? a.pin_as : "";
    if (target && String(target.id).startsWith("w:") && !wps.some((w) => "w:" + w.id === target.id)) target = null;
    if (pop && !wps.some((w) => "w:" + w.id === pop)) pop = null;
  }
  async function loadWaypoints() {
    const mine = ++wpAsk, forWorld = world;
    try {
      const a = await call("GET", "/api/map/waypoints");
      if (mine !== wpAsk || a.world !== world || forWorld !== world) return;
      takeWaypoints(a); paintMenu(); draw();
    } catch (e) { /* the map still works; the next minute asks again */ }
  }
  // The Drop pin button exists only while this visitor may drop one.
  function paintPin() {
    const box = $("mmPin"), may = canPin();
    if (!may) pin = null;
    if (may !== !!box.firstChild) {
      box.textContent = "";
      if (may) {
        const b = el("button", "btn mm-btn mm-pinbtn", "Drop pin"); b.type = "button"; b.id = "mmPinBtn";
        b.onclick = () => {
          if (!pin) canvas.focus({ preventScroll: true });          // arrows and Enter now go to the map
          pin = pin ? null : { stage: "place" }; pop = null; sure = null;
          if (pin && measuring) { measuring = false; target = null; point = null; }      // one thing at a time: a press now places the pin
          if (pin && !on.has("waypoints")) { on.add("waypoints"); savePrefs(); paintMenu(); }   // a pin nobody could see: the layer comes back on
          draw();
        };
        const hint = el("div", "mm-pinhint hide"); hint.id = "mmPinHint"; hint.setAttribute("role", "status");
        const no = el("button", "btn mm-btn", "Cancel"); no.type = "button"; no.onclick = () => { pin = null; draw(); b.focus({ preventScroll: true }); };
        const words = el("b", "", ""); words.id = "mmPinWords"; hint.append(words, no);
        box.append(b, hint);
      }
    }
    const placing = !!(pin && pin.stage === "place");
    setCls(mm, "can-pin", may); setCls(mm, "pinning", placing);
    if (!may) return;
    $("mmPinBtn").setAttribute("aria-pressed", pin ? "true" : "false");
    setCls($("mmPinHint"), "hide", !placing);
    setText($("mmPinWords"), PHONE_MAP.matches ? "Tap where the pin goes" : "Click where the pin goes, or press Enter for the middle of the map");
  }
  // The card over a waypoint, or the form for a new pin. Rebuilt only when what it says changes,
  // so a name being typed and the focus stay put while the map redraws.
  function paintPop() {
    const box = $("mmPop"), naming = pin && pin.stage === "name", w = naming ? null : popWaypoint();
    if (!w && pop && !(pin && pin.stage === "place")) pop = null;
    const mayRemove = !!w && w.removable && can("waypoints.remove");
    const mayEdit = !!w && w.editable && can("waypoints.edit");
    const sig = naming ? "pin|" + pin.x + "|" + pin.z + "|" + (st && st.role) + "|" + wpAs : w ? JSON.stringify([w, mayRemove, mayEdit, sure === w.id]) : "";
    if (sig !== popSig) {
      const had = box.contains(document.activeElement) && document.activeElement.id;     // a box just changed keeps the keyboard
      popSig = sig; box.textContent = "";
      if (naming) buildPinForm(box); else if (w) buildCard(box, w, mayRemove, mayEdit);
      setCls(box, "hide", !sig);
      if (naming) $("mmPinName").focus({ preventScroll: true });
      else if (had && $(had)) $(had).focus({ preventScroll: true });
    }
    if (naming) setText($("mmPinWhere"), mapPinWhere(pin.x, pin.z, pin.y, MAP_DIM_NAME[dim]));
    const a = naming ? pin : w; if (!a) return;
    // The web chat's bar can stand over the bottom of the map (a wide window): the card stays above it.
    const bar = document.body.classList.contains("has-chat") && $("chatBar"), mr = canvas.getBoundingClientRect();
    const br = bar && bar.offsetHeight ? bar.getBoundingClientRect() : null;
    const under = br && br.top < mr.bottom && br.bottom > mr.top ? Math.max(0, Math.round(mr.bottom - br.top) + 4) : 0;
    const p = mapPopPlace(sx(a.x), sz(a.z), box.offsetWidth, box.offsetHeight, W, H - under, PHONE_MAP.matches);
    box.style.left = p.left + "px"; box.style.top = p.top + "px";     // two whole numbers of pixels, nothing from the server
  }
  function popError(text) { const err = $("mmPopErr"); if (!err) return; setText(err, text); setCls(err, "hide", !text); draw(); }
  // The two boxes that set a waypoint's icon and display: on a card (staff) and in the pin form.
  function looksBoxes(box, icon, display, changed) {
    const mk = (id, label, opts, cur) => {
      const lab = el("label", "", label); lab.htmlFor = id;
      const sel = el("select", "inp"); sel.id = id;
      opts.forEach(([v, text]) => { const o = el("option", "", text); o.value = v; sel.append(o); });
      sel.value = cur; sel.onchange = () => changed(sel);
      box.append(lab, sel);
      // The page's own dropdown (controls.js). It says "change" once, for a choice made: stepping
      // through the list with the arrow keys saves nothing.
      if (typeof themeSelect === "function") themeSelect(sel);
    };
    mk("mmWpIcon", "Icon", MAP_WP_ICON_IDS.map((i) => [i, mapCap(i)]), icon);
    mk("mmWpDisplay", "Display", MAP_WP_DISPLAYS, display);
  }
  function buildCard(box, w, mayRemove, mayEdit) {
    box.setAttribute("aria-label", "Waypoint");
    const looks = el("p", "mm-popmeta mm-poplooks"); looks.append(iconCanvas({ id: "wp:" + w.icon, col: w.col }), el("strong", "", mapWaypointLooks(w)));
    box.append(el("b", "", w.name), looks, el("p", "mm-popmeta", mapWaypointBy(w)), el("p", "mm-popmeta", mapWaypointWhere(w)));
    if (mayEdit) { nameBox(box, w); looksBoxes(box, w.icon, w.display, (sel) => editWaypoint(w, sel)); }
    if (!mayRemove && !mayEdit) box.append(el("p", "mm-popmeta", mapWaypointNote(w)));
    const err = el("p", "mm-err hide"); err.id = "mmPopErr"; err.setAttribute("role", "alert"); box.append(err);
    const row = el("div", "mm-poprow");
    if (mayRemove) {       // two presses: it goes for everyone, and a waypoint from the game can't be put back here
      const del = el("button", "btn mm-btn" + (sure === w.id ? " stop" : ""), sure === w.id ? "Remove for everyone?" : "Remove"); del.type = "button"; del.id = "mmPopRemove";
      del.onclick = () => { if (sure === w.id) removeWaypoint(w, del); else { sure = w.id; paintPop(); $("mmPopRemove").focus({ preventScroll: true }); } };
      row.append(del);
    }
    // Measuring from this place: the mode comes on with the start already set here.
    const from = el("button", "btn mm-btn", "Measure from here"); from.type = "button"; from.id = "mmPopMeasure";
    from.onclick = () => measureFrom(w);
    row.append(from);
    const close = el("button", "btn mm-btn", "Close"); close.type = "button"; close.id = "mmPopClose";
    close.onclick = () => { pop = null; sure = null; draw(); canvas.focus({ preventScroll: true }); };
    row.append(close); box.append(row);
  }
  // A waypoint's name on its card (staff): what it is called for everyone, its icon and display kept.
  function nameBox(box, w) {
    const lab = el("label", "", "Name"); lab.htmlFor = "mmWpName";
    const inp = el("input", "inp"); inp.id = "mmWpName"; inp.type = "text"; inp.maxLength = wpMax; inp.autocomplete = "off"; inp.spellcheck = false;
    inp.value = w.name; inp.setAttribute("aria-describedby", "mmPopErr");
    const go = el("button", "btn mm-btn", "Rename"); go.type = "button"; go.id = "mmWpRename";
    go.onclick = () => renameWaypoint(w);
    inp.addEventListener("keydown", (e) => { if (e.key === "Enter") { e.preventDefault(); renameWaypoint(w); } });
    const row = el("div", "mm-namerow"); row.append(inp, go);
    box.append(lab, row);
  }
  async function renameWaypoint(w) {
    if (busy) return;
    const name = mapPinName($("mmWpName").value, wpMax);
    if (!name) { popError(mapPinRule(wpMax)); $("mmWpName").focus({ preventScroll: true }); return; }
    if (name === w.name) { popError(""); said("No change."); return; }
    busy = true; $("mmWpRename").disabled = true;
    try {
      const a = await sendEdit(w, { name });
      if (a.world !== world) { busy = false; load(); return; }
      takeWaypoints(a); said(typeof a.message === "string" ? a.message : "Renamed."); paintMenu();
      popSig = ""; paintPop(); if ($("mmWpRename")) $("mmWpRename").focus({ preventScroll: true });
    } catch (e) {
      if ($("mmWpRename")) $("mmWpRename").disabled = false;
      popError(errText(e)); if ($("mmWpName")) $("mmWpName").focus({ preventScroll: true });
      if (e.status === 404) { said(errText(e)); loadWaypoints(); canvas.focus({ preventScroll: true }); }
    }
    busy = false; draw();
  }
  function buildPinForm(box) {
    box.setAttribute("aria-label", "New pin");
    const lab = el("label", "", "Name"); lab.htmlFor = "mmPinName";
    const inp = el("input", "inp"); inp.id = "mmPinName"; inp.type = "text"; inp.maxLength = wpMax; inp.autocomplete = "off"; inp.spellcheck = false;
    inp.setAttribute("aria-describedby", "mmPopErr");
    inp.addEventListener("keydown", (e) => { if (e.key === "Enter") { e.preventDefault(); savePin(); } });
    const as = el("p", "mm-popmeta", "Shown to everyone as "); as.append(el("strong", "", mapPinAs(st && st.role, wpAs)));
    const err = el("p", "mm-err hide"); err.id = "mmPopErr"; err.setAttribute("role", "alert");
    const save = el("button", "btn mm-btn", "Save pin"); save.type = "button"; save.id = "mmPinSave"; save.onclick = savePin;
    const no = el("button", "btn mm-btn", "Cancel"); no.type = "button"; no.onclick = () => { pin = null; draw(); canvas.focus({ preventScroll: true }); };
    const row = el("div", "mm-poprow"); row.append(save, no);
    const where = el("p", "mm-popmeta"); where.id = "mmPinWhere";       // its words (and the y, once the server has said) are set by paintPop
    box.append(el("b", "", "New pin"), lab, inp);
    looksBoxes(box, pin.icon, pin.display, (sel) => { if (sel.id === "mmWpIcon") pin.icon = sel.value; else pin.display = sel.value; draw(); });
    box.append(where, as, err, row);
  }
  // What y a pin here would get: the server reads it from the drawn map (the page never sends one).
  async function askPinY(mine) {
    let y = null;
    try { const a = await call("GET", "/api/map/height?dim=" + MAP_WP_SEND[dim] + "&x=" + mine.x + "&z=" + mine.z + "&world=" + encodeURIComponent(world)); if (Number.isInteger(a.y)) y = a.y; } catch (e) { /* no y: the pin is still a pin */ }
    if (pin === mine) { pin.y = y; draw(); }
  }
  // One change to a waypoint: its name, its icon or its display (whatever isn't sent stays).
  function sendEdit(w, change) { return call("POST", "/api/map/waypoints/edit", Object.assign({ id: w.id, world }, change)); }
  async function editWaypoint(w, sel) {
    if (busy) { sel.value = sel.id === "mmWpIcon" ? w.icon : w.display; return; }
    busy = true; sel.disabled = true;
    try {
      const a = await sendEdit(w, sel.id === "mmWpIcon" ? { icon: sel.value } : { display: sel.value });
      if (a.world !== world) { busy = false; load(); return; }
      takeWaypoints(a); sel.disabled = false; said(typeof a.message === "string" ? a.message : "Changed."); paintMenu();
      const now = wps.find((q) => q.id === w.id); if (now && !seen(now)) { iconsOff.delete(now.icon); if (now.display !== "prominent") prefs.prom = false; savePrefs(); paintMenu(); }   // one just changed is never hidden by a filter
    } catch (e) {
      sel.disabled = false; sel.value = sel.id === "mmWpIcon" ? w.icon : w.display; popError(errText(e));
      if (e.status === 404) { said(errText(e)); loadWaypoints(); canvas.focus({ preventScroll: true }); }
    }
    busy = false; draw();
  }
  async function savePin() {
    if (busy || !pin || pin.stage !== "name") return;
    const name = mapPinName($("mmPinName").value, wpMax);
    if (!name) { popError(mapPinRule(wpMax)); $("mmPinName").focus({ preventScroll: true }); return; }
    busy = true; $("mmPinSave").disabled = true;
    try {
      const a = await call("POST", "/api/map/waypoints/add", { name, dim: MAP_WP_SEND[dim], x: pin.x, z: pin.z, icon: pin.icon, display: pin.display, world });
      if (a.world !== world) { pin = null; busy = false; said("The world changed while that was saving. Look at the map again."); load(); return; }
      takeWaypoints(a); pin = null;
      const mine = a.waypoint && wps.find((w) => w.id === a.waypoint.id);
      if (mine) { makersOff.delete(mine.maker); iconsOff.delete(mine.icon); if (mine.display !== "prominent") prefs.prom = false; savePrefs(); }    // a pin just dropped is never hidden
      const made = a.waypoint && markers().find((m) => m.id === "w:" + a.waypoint.id);
      if (made) { pop = made.id; target = { x: made.x, z: made.z, name: made.name, id: made.id }; }
      said(typeof a.message === "string" ? a.message : "Saved."); paintMenu();
      paintPop(); ($("mmPopClose") || canvas).focus({ preventScroll: true });     // the focus stays in the map: Escape closes the card, not the map
    } catch (e) {
      if ($("mmPinSave")) $("mmPinSave").disabled = false;
      popError(errText(e)); if ($("mmPinName")) $("mmPinName").focus({ preventScroll: true });
    }
    busy = false; draw();
  }
  async function removeWaypoint(w, button) {
    if (busy) return;
    busy = true; button.disabled = true;
    try {
      const a = await call("POST", "/api/map/waypoints/remove", { id: w.id, world });
      if (a.world !== world) { busy = false; load(); return; }
      takeWaypoints(a); sure = null; said(typeof a.message === "string" ? a.message : "Removed."); paintMenu(); canvas.focus({ preventScroll: true });
    } catch (e) {
      sure = null; popSig = ""; paintPop(); popError(errText(e));
      if (e.status === 404) { said(errText(e)); loadWaypoints(); canvas.focus({ preventScroll: true }); }     // someone else already removed it: say so, the card goes with the flag
    }
    busy = false; draw();
  }
  function paintSign(o) {
    const start = measuring && origin === "point" && !!point && !target, show = (measuring && !!(o && target)) || start;
    setCls($("mmMeasure"), "hide", !show);
    if (!show) return;
    const m = start ? mapMeasureStart(PHONE_MAP.matches) : mapMeasure(o, target, dim);
    setText($("mmMTitle"), m.title); setText($("mmMRoute"), m.route); setText($("mmMOther"), m.other);
  }
  // The Measure button, and its hint while it is on and nothing is measured yet (then the sign
  // takes over). The button is pressed in while measuring, like Layers while the menu is open.
  function paintMode(o) {
    $("mmMeasBtn").setAttribute("aria-pressed", measuring ? "true" : "false");
    setDis($("mmMeasBtn"), !map);
    setCls(mm, "measuring", measuring);
    const hint = measuring && $("mmMeasure").classList.contains("hide") && !(pin && pin.stage === "place");
    setCls($("mmMeasHint"), "hide", !hint);
    if (hint) setText($("mmMeasWords"), mapMeasureHint(PHONE_MAP.matches, o ? o.name : ""));
  }
  // Measuring starts with nothing measured and ends with nothing left of it. Ways out: the button
  // again, Escape, the X on the sign, another dimension.
  function setMeasure(want) {
    measuring = want && !!map; target = null; point = null;
    if (measuring) { pin = null; pop = null; sure = null; }
    draw();
  }
  function measureFrom(w) {
    setMeasure(true); chose = true; origin = "point"; paintFrom(); point = { x: w.x, z: w.z };
    draw(); canvas.focus({ preventScroll: true });
  }
  $("mmMeasBtn").onclick = () => setMeasure(!measuring);
  function paintCoords() {
    const p = hover || { x: Math.round(cx), z: Math.round(cz) }, box = $("mmCoords");
    const parts = ["X " + p.x + "  Z " + p.z];
    const other = dim === "over" ? mapConvert(p, "over", "nether") : dim === "nether" ? mapConvert(p, "nether", "over") : null;
    if (other) parts.push((dim === "over" ? "Nether " : "Overworld ") + other.x + ", " + other.z);
    parts.push("Chunk " + Math.floor(p.x / 16) + ", " + Math.floor(p.z / 16));
    const sig = parts.join("|"); if (box.dataset.sig === sig) return;
    box.dataset.sig = sig; box.textContent = "";
    parts.forEach((t, i) => box.append(i ? el("span", "", t) : document.createTextNode(t)));
  }

  // ---- moving about: the shared handling (mapview.js), the same as the seed viewer's
  const V = { get cx() { return cx; }, set cx(x) { cx = x; }, get cz() { return cz; }, set cz(z) { cz = z; },
              get s() { return s; }, set s(n) { s = n; }, get W() { return W; }, get H() { return H; } };
  const blockAt = (q) => ({ x: Math.floor(cx + (q.px - W / 2) / s), z: Math.floor(cz + (q.pz - H / 2) / s) });
  function chrome() { setDis($("mmIn"), s >= MAP_MAX_S); setDis($("mmOut"), s <= MAP_MIN_S); }
  view = mapView(canvas, {
    v: V, min: MAP_MIN_S, max: MAP_MAX_S, edge: MAP_EDGE,
    changed() { remember(); chrome(); draw(); },
    hover(p) {
      hover = p; paintCoords();
      // the flag under the pointer: its label then also says whose it is
      const near = p ? mapMarkHit(markers().filter((m) => m.layer === "waypoints"), (m) => [(m.x - p.x) * s, (m.z - p.z) * s], 0, 0, 16) : null;
      const now = near ? near.m.id : null; if (now !== over) { over = now; draw(); }
    },
    pick(px, pz) { click({ px, pz }); },
    keys(on) { if (keys !== on) { keys = on; if (on) hover = null; draw(); } },
    // Escape ends measuring first; when not measuring it closes the map (app.js).
    key(e) { if (e.key !== "Escape" || !measuring) return false; e.stopPropagation(); setMeasure(false); return true; },
  });
  // A click picks the marker under it. While measuring (the Measure button) it measures: to the
  // marker under it, else to that point; with "A point I click" chosen, the first click is where
  // measuring starts.
  function click(q) {
    if (PHONE_MAP.matches && prefs.menu) { setMenu(false); return; }   // a tap beside the sheet closes it
    if (!map) return;
    if (pin) {                        // dropping a pin: this click is where it goes; then it waits for its name
      if (pin.stage === "place") { const b = blockAt(q); pin = { stage: "name", x: b.x, z: b.z, icon: "pin", display: "normal", y: undefined }; askPinY(pin); draw(); }
      return;
    }
    sure = null;
    const near = mapMarkHit(markers(), (m) => [sx(m.x), sz(m.z)], q.px, q.pz, 16);     // the marker under the press (mapview.js)
    if (!measuring) {                 // not measuring: a press picks the marker under it (a flag's card opens), or lets go of the one picked
      target = near ? { x: near.m.x, z: near.m.z, name: near.m.name, id: near.m.id, pred: !!near.m.pred } : null;
      pop = near && near.m.layer === "waypoints" ? near.m.id : null;
      draw(); return;
    }
    const hits = (p) => !!p && mapHitsPoint(Math.hypot(sx(p.x) - q.px, sz(p.z) - q.pz), near ? near.d : null);
    // The start point again takes the measurement away; the clicked end point again, just the end.
    if (origin === "point" && hits(point)) { clearMeasure(); return; }
    if (target && target.id === "pt" && hits(target)) { target = null; draw(); return; }
    const b = near ? { x: near.m.x, z: near.m.z, name: near.m.name, id: near.m.id, pred: !!near.m.pred } : Object.assign(blockAt(q), { name: "Clicked point", id: "pt" });
    const flag = !!near && near.m.layer === "waypoints";               // a flag always opens its card
    if (origin === "point" && !point && !flag) { point = { x: b.x, z: b.z }; draw(); return; }
    if (target && target.id === b.id && b.id !== "pt" && !(flag && pop !== b.id)) target = null;   // the same marker again: put the sign away (a flag whose card was closed opens it again)
    else if (near && "p:" + near.m.name === origin) target = null;         // measuring from someone to themselves says nothing
    else target = b;
    pop = flag && target && target.id === near.m.id ? near.m.id : null;
    draw();
  }
  // The start point clicked again takes the measurement away and measuring goes on; the X on the
  // sign and Escape end measuring (setMeasure).
  function clearMeasure() { target = null; point = null; draw(); }
  $("mmMClear").onclick = () => { setMeasure(false); canvas.focus({ preventScroll: true }); };
  // Escape while measuring ends it, wherever in the map the focus is; a card, a pin being
  // dropped, the phone's sheet or an open dropdown goes first.
  mm.addEventListener("keydown", (e) => {
    if (e.key !== "Escape" || pin || pop || !measuring || (PHONE_MAP.matches && prefs.menu) || (e.target.closest && e.target.closest(".tsel.open"))) return;
    e.stopPropagation(); setMeasure(false);
  }, true);
  // Escape puts away a pin being dropped or an open card (and the sign to it) first; only then
  // does it leave the map.
  mm.addEventListener("keydown", (e) => {
    if (e.key !== "Escape" || !(pin || pop)) return;
    if (pop && target && target.id === pop) target = null;
    e.stopPropagation(); pin = null; pop = null; sure = null; draw(); canvas.focus({ preventScroll: true });
  }, true);
  // A marker being measured to is followed: a player who has walked on, or gone (then the sign goes too).
  function follow() {
    if (!target || target.id === "pt" || target.pred) return;     // a predicted place does not move, and its marker may not be worked out yet
    const m = markers().find((k) => k.id === target.id);
    if (m) { target.x = m.x; target.z = m.z; } else target = null;
  }
  // On a phone, Escape puts the layers sheet away before it closes the map (app.js closes screens).
  document.addEventListener("keydown", (e) => {
    if (e.key !== "Escape" || !isOpen() || !PHONE_MAP.matches || !prefs.menu) return;
    e.stopPropagation(); setMenu(false); $("mmMenuBtn").focus({ preventScroll: true });
  }, true);
  $("mmFrom").onchange = () => { chose = true; origin = $("mmFrom").value; point = null; if (origin === "point") target = null; draw(); };
  $("mmIn").onclick = () => view.zoomStep(1); $("mmOut").onclick = () => view.zoomStep(-1);
  $("mmMenuBtn").onclick = () => setMenu(!prefs.menu);
  $("mmDone").onclick = closeScreen;

  // ---- predicted: the Predicted group (see the top of this file). mappred.js keeps what the
  // engine has worked out and is shared with the seed viewer; asking the server for the seed,
  // what this device remembers and what is drawn over the real map are here.
  // predInfo: what GET /api/map last said of this world, {version}, or null (then there is no
  //   group). predVer: the engine's version that stands for that game version.
  // P: this world's predictions (mapPredicted), there as soon as the group is; conn: the engine,
  //   started with the first tick. predSeed: the seed, as text. predState: "" (not asked for),
  //   "loading", "ready" or "failed". predNo: when the server last refused the seed.
  let predInfo = null, predVer = null, predCode = 0, P = null, conn = null, predSeed = null, predState = "", predNo = 0;
  let predScripts = null, predStarting = null, predPlan = 0, predSig = "", predShown = "", finding = 0, hatch = null;
  const predCv = document.createElement("canvas"), pg = predCv.getContext("2d");
  const PV = { get dim() { return dim; }, get cx() { return cx; }, get cz() { return cz; }, get s() { return s; }, get W() { return W; }, get H() { return H; } };
  const predOn = () => !!(P && map && predInfo && Date.now() - predNo > 60000);
  const predLive = () => predOn() && predState === "ready";
  function predLayers() { return predOn() ? P.layers() : []; }
  const predPx = () => (PHONE_MAP.matches || s < 0.5 ? 1 : 2);
  function predKinds() { return predOn() ? mapPredFindKinds(SeedEngine.KINDS, dim, predCode) : []; }
  function predMarks() {
    return P.markers().map((m) => ({ layer: "pred", pl: m.layer, col: MAP_PRED_LAYERS.find((l) => l.id === m.layer).col, x: m.x, z: m.z, name: m.name + MAP_PRED_TAG, id: "P:" + m.id, pred: true }));
  }
  // The three scripts, loaded once, when the server first says a world has predictions to offer.
  function predLoad() {
    if (predScripts) return;
    const one = (id) => new Promise((ok, no) => { const sc = document.createElement("script"); sc.src = $(id).href; sc.onload = ok; sc.onerror = no; document.head.append(sc); });
    predScripts = Promise.all([one("mmPredScript"), one("mmPredEngine"), one("mmPredClient")]);
    predScripts.then(() => predTake(predInfo), () => { predScripts = null; });      // not loaded: the next answer tries again
  }
  // Everything predicted goes: the engine is stopped and the seed forgotten.
  function predDrop() {
    if (conn) conn.close();
    conn = null; P = null; predSeed = null; predState = ""; predShown = ""; predStarting = null; predSig = ""; finding++;
    if (target && target.pred) target = null;
  }
  // What GET /api/map said: {version} for a world that has predictions to offer, else nothing.
  function predTake(info) {
    predInfo = info && typeof info === "object" && typeof info.version === "string" && info.version.length <= 32 ? { version: info.version } : null;
    if (!predInfo) { predDrop(); predVer = null; return; }
    if (typeof mapPredicted !== "function" || !window.SeedEngine || !window.SeedMap) { predLoad(); return; }
    const ver = mapPredVersion(predInfo.version, SeedEngine.VERSIONS);
    if (!ver) { predDrop(); predVer = null; return; }          // a game the engine has no rules for: no group
    if (!P || ver !== predVer) {
      predDrop(); predVer = ver; predCode = SeedEngine.VERSIONS.find((x) => x.id === ver).code;
      P = mapPredicted({ engine: SeedEngine, v: PV, on: (id) => pon.has(id), without: ["spawn"],     // the real spawn is on the map already
                         changed: () => draw(),
                         failed: () => { predState = "failed"; paintMenu(); draw(); },
                         table: () => { predSig = ""; paintMenu(); draw(); } });
      P.setWorld(null, ver);
    }
    paintMenu(); predWant(); draw();
  }
  // The seed: GET /api/map/seed, the only request that carries it. null: the server will not give
  // it (spoilers were switched off, or the world changed); the group then goes for a minute, until
  // GET /api/map has had time to say the same.
  async function predAskSeed() {
    const forWorld = world;
    try {
      const a = await call("GET", "/api/map/seed"), text = mapPredSeed(a && a.seed);
      return forWorld === world && text ? text : null;
    } catch (e) {
      if (e.status !== 404 && e.status !== 403) throw e;
      predNo = Date.now(); predDrop(); paintMenu(); draw();
      return null;
    }
  }
  // The seed and the engine, asked for only here: when a Predicted layer is ticked, or Find
  // nearest is asked for a predicted kind. True once the predictions can be worked out.
  function predStart() {
    if (!predOn()) return Promise.resolve(false);
    if (predStarting) return predStarting;
    const mine = P;
    if (predState !== "ready") { predState = "loading"; paintMenu(); }
    const run = (async () => {
      try {
        const text = await predAskSeed();
        if (P !== mine || text === null) return false;
        if (!conn) { conn = SeedMap.connect({ worker: $("mmPredWorker").href, engine: $("mmPredEngine").href, wasm: $("mmPredWasm").href }); P.connect(conn); }
        await conn.ready;
        if (P !== mine) return false;
        if (text !== predSeed || predState !== "ready") { predSeed = text; P.setWorld(BigInt(text), predVer); P.loadTable(); }
        predState = "ready";
        return true;
      } catch (e) {
        if (P === mine) predState = "failed";
        return false;
      } finally {
        if (predStarting === run) predStarting = null;
        if (P === mine) { predSig = ""; paintMenu(); draw(); }
      }
    })();
    predStarting = run;
    return run;
  }
  // A Predicted layer of this dimension is ticked and nothing has been asked for yet: now it is.
  function predWant() {
    if (!isOpen() || !predOn()) return;
    if (predState === "" && P.layers().some((l) => pon.has(l.id))) predStart();
  }
  // Ask the engine for what this view still lacks, once per view (not once per answer: asking
  // again drops what is waiting).
  function predPlanFor() {
    if (!predLive()) return;
    const sig = [dim, cx, cz, s, W, H, Array.from(pon).join(" ")].join("|");
    if (sig === predSig) return;
    predSig = sig;
    if (!predPlan) predPlan = requestAnimationFrame(() => { predPlan = 0; if (predLive() && isOpen()) P.plan(); });
  }
  // Predicted biomes: flat, dimmed and hatched, so they never pass for land someone has seen.
  // `mask`: the explored land of this frame, which is cut out of them (or null: over everything).
  function paintPred(mask, strength) {
    if (predCv.width !== canvas.width || predCv.height !== canvas.height) { predCv.width = canvas.width; predCv.height = canvas.height; }
    pg.setTransform(dpr, 0, 0, dpr, 0, 0); pg.imageSmoothingEnabled = false; pg.globalCompositeOperation = "source-over"; pg.clearRect(0, 0, W, H);
    P.drawBiomes(pg);
    if (!hatch) {
      const c = el("canvas"), h = c.getContext("2d"); c.width = c.height = 4;
      h.fillStyle = "rgba(0,0,0,.34)"; h.fillRect(0, 0, 4, 4); h.fillStyle = "rgba(0,0,0,.4)"; for (let i = 0; i < 4; i++) h.fillRect(i, 3 - i, 1, 1);
      hatch = pg.createPattern(c, "repeat");
    }
    pg.globalCompositeOperation = "source-atop"; pg.fillStyle = hatch; pg.fillRect(0, 0, W, H);
    if (mask) { pg.globalCompositeOperation = "destination-out"; pg.setTransform(1, 0, 0, 1, 0, 0); pg.drawImage(mask, 0, 0); }
    pg.globalCompositeOperation = "source-over";
    g.save(); g.setTransform(1, 0, 0, 1, 0, 0); g.globalAlpha = strength; g.drawImage(predCv, 0, 0); g.restore();
  }
  // ---- predicted: the menu
  function predIcon(l) { const c = el("canvas"); c.width = c.height = 22; mapIconDashed(c.getContext("2d"), MAP_PRED_ICON[l.id], 11, 11, 2, l.col); return c; }
  const predFar = () => { const l = predLive() && P.layers().find((q) => pon.has(q.id) && !P.near(q)); return l ? "Zoom in to see " + l.label.toLowerCase() + "." : ""; };
  function predMenuSig(pl) {
    return [pl.map((l) => [l.id, pon.has(l.id)]), predState, predInfo.version, predVer, prefs.predOver, predShown, P.hi(), P.biomesHere().length, predFar()];
  }
  function predRow(row, l, rows) {
    row.setAttribute("aria-checked", pon.has(l.id) ? "true" : "false");
    row.onclick = () => {
      if (pon.has(l.id)) pon.delete(l.id); else pon.add(l.id);
      savePrefs(); if (predState === "failed") predState = "";       // a tick is also "try again"
      paintMenu(); predWant(); draw();
    };
    if (l.id === "biomes" && pon.has("biomes")) predBiomeSubs(rows);
  }
  // Under Biomes while it is ticked: lay them over explored land too, and pick one biome out.
  function predBiomeSubs(rows) {
    const box = el("div", "mm-makers"); box.setAttribute("role", "group"); box.setAttribute("aria-label", "How predicted biomes are drawn");
    const over = el("button", "mm-row mm-maker"); over.type = "button"; over.setAttribute("role", "switch"); over.dataset.pred = "over";
    over.setAttribute("aria-checked", prefs.predOver ? "true" : "false");
    over.append(el("span", "mm-box"), predIcon(MAP_PRED_LAYERS[0]), el("span", "mm-rl", "Also over explored land"), el("span", "mm-rn", ""));
    over.onclick = () => { prefs.predOver = !prefs.predOver; savePrefs(); paintMenu(); draw(); };
    box.append(over);
    const list = predLive() ? P.biomesHere().slice().sort((a, b) => (a.name < b.name ? -1 : 1)) : [];
    if (list.length) {
      const wrap = el("div", "mm-findrow one"), lab = el("label", "", "Highlight biome"), sel = el("select", "inp"); lab.htmlFor = sel.id = "mmPredHi";
      [{ id: "", name: "None" }].concat(list).forEach((b) => { const opt = el("option", "", b.name); opt.value = String(b.id); sel.append(opt); });
      sel.value = P.hi() === null ? "" : String(P.hi());
      sel.onchange = () => { const id = sel.value === "" ? null : parseInt(sel.value, 10); P.setHi(id !== null && list.some((b) => b.id === id) ? id : null); paintMenu(); draw(); };
      wrap.append(lab, sel); box.append(wrap);
      if (typeof themeSelect === "function") themeSelect(sel);
    }
    rows.append(box);
  }
  // Under the group's rows: what these are, how the engine is doing, and the seed on request.
  function predFoot(box) {
    box.append(el("p", "mm-note", MAP_PRED_NOTE));
    const state = MAP_PRED_STATE[predState] || predFar(), rules = mapPredRules(predInfo.version, predVer);
    if (state) { const line = el("p", "mm-note mm-found", state); line.id = "mmPredState"; line.setAttribute("role", "status"); box.append(line); }
    if (rules) box.append(el("p", "mm-note", rules));
    if (predShown) {
      const line = el("p", "mm-note mm-predseed", "This world's seed: "); line.id = "mmPredSeed"; line.append(el("strong", "", predShown));
      const hide = el("button", "btn mm-btn", "Hide"); hide.type = "button"; hide.dataset.pred = "hide"; hide.onclick = () => { predShown = ""; paintMenu(); };
      box.append(line, hide);
    } else {
      const show = el("button", "btn mm-btn", "Show this world's seed"); show.type = "button"; show.dataset.pred = "seed";
      show.onclick = async () => {
        const mine = P; show.disabled = true;
        try { const text = predSeed || await predAskSeed(); if (P === mine && text) predShown = text; } catch (e) { said(errText(e)); }
        show.disabled = false; paintMenu();
      };
      box.append(show);
    }
    const credit = el("p", "mm-note", "Worked out in your browser by cubiomes (Cubitect, "), licence = el("a", "", "MIT licence");
    licence.href = "/static/seedmap/LICENSE-cubiomes.txt"; licence.target = "_blank"; licence.rel = "noopener noreferrer"; credit.append(licence, ").");
    box.append(credit);
  }
  // ---- predicted: Find nearest for a kind marked "(predicted)". The seed and the engine are
  // asked for if they are not there yet; the answer says it is a prediction.
  async function predFind(kind) {
    const k = predKinds().find((q) => q.kind === kind); if (!k) return;
    const what = k.label.slice(0, -MAP_PRED_TAG.length), me = ++finding, forDim = dim;
    const o = mapOriginPos(origin, dim, players(), map.spawn, point) || { x: Math.round(cx), z: Math.round(cz), name: MAP_MIDDLE };
    told(MAP_FIND.looking(what));
    const ready = predState === "ready" || await predStart();
    if (me !== finding) return;
    if (!ready || !predLive()) { told(MAP_FIND.failed); return; }
    const mine = P, live = () => me === finding && P === mine && dim === forDim && predLive();
    mapSearch(() => P.ask("nearestStructure", { kind, x: Math.round(o.x), z: Math.round(o.z) }, -1), live, (xz) => {
      if (!xz.length) { told(MAP_FIND.none(what)); return; }
      const l = P.layerOf(kind), m = { x: xz[0], z: xz[1], name: k.label, id: "P:" + (kind === "stronghold" ? "sh" : kind) + xz[0] + "_" + xz[1] };
      if (l && !pon.has(l.id)) { pon.add(l.id); savePrefs(); }     // its layer comes on: the answer never points at nothing
      target = { x: m.x, z: m.z, name: m.name, id: m.id, pred: true }; pop = null; pin = null; sure = null;
      if (view) view.stop();
      if (l && l.minS && s < l.minS) s = l.minS;                    // close enough for that layer to be drawn
      const c = mapFindCentre(o, m, s, W, H); cx = c.x; cz = c.z; remember();
      told(mapFoundText(m, o, Math.hypot(m.x - o.x, m.z - o.z)) + MAP_PRED_FOUND, true); paintMenu(); chrome(); draw();
    }, () => told(MAP_FIND.failed));
  }

  // ---- loading
  let again = false;      // something changed while an answer was on its way: ask once more after it
  async function load() {
    if (loading) { again = true; return; } loading = true;
    try {
      const a = await call("GET", "/api/map");
      if (a.world !== world) { tiles.forEach((t) => t.bmp && t.bmp.close && t.bmp.close()); tiles.clear(); shown.clear(); waiting.length = 0; if (detail) detail.clear(); placed = {}; target = null; point = null; pop = null; pin = null; wps = []; makersOff.clear(); over = null; wpAdd = false; world = a.world; toldText = ""; went = null; predInfo = null; predDrop(); }
      map = a.map; why = a.why || ""; loadedAt = Date.now();
      predTake(a.predicted);
      if (map && !map.dims[dim]) dim = MAP_DIMS.find((d) => map.dims[d]) || "over";
      if (!placed[dim]) setDim(dim); else { paintDims(); paintMenu(); draw(); }
      loadWaypoints();
    } catch (e) { if (!map) { why = "error"; draw(); } }
    loading = false;
    if (again) { again = false; if (isOpen()) load(); }
  }
  function phone() { mm.classList.toggle("is-phone", PHONE_MAP.matches); paintDims(); resize(); }
  PHONE_MAP.addEventListener("change", phone);
  new ResizeObserver(() => { if (isOpen()) resize(); }).observe($("mmMap"));
  $("mapBtn").onclick = () => {
    measuring = false; target = null; point = null;        // each visit to the map starts with Measure off
    openScreen("mapScreen"); phone(); setMenu(prefs.menu); paintMenu(); load();
    if (predState === "ready") predStart();                // the seed is asked for again: a world made anew under the same name has another
    (PHONE_MAP.matches ? $("mmMenuBtn") : canvas).focus({ preventScroll: true });
  };
  // Each status poll: players have moved; a map job that just ended (or a world switch, or a
  // minute gone by) means the details are worth asking for again.
  document.addEventListener("mcstatus", () => {
    if (!isOpen() || !st) return;
    // v moves when the VM has uploaded new tiles (every few minutes while people play).
    const job = (st.map && st.map.job) || "", sig = st.world + "|" + job + "|" + ((st.map && st.map.v) || 0);
    if (sig !== shownFor || Date.now() - loadedAt > 60000) { shownFor = sig; load(); }
    follow(); paintMenu(); draw();
  });
})();
