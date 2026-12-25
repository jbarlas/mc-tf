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
// Stage 2 hooks (not built): a "waypoints" layer (read-only in the browser for friends; Drop pin
// and Remove for the owner and moderators), the per-world "Allow spoilers on the map" setting
// with its Spoilers group, and the seed viewer. Nothing here asks for, holds or draws from a seed.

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
  const tiles = new Map(), waiting = [];                       // key -> {bmp, state}
  const land = document.createElement("canvas"), lg = land.getContext("2d");   // the explored land of this frame
  const fogs = {};                                             // dimension -> the fog pattern
  let keys = false, spoilOpen = false;                         // keys: the keyboard is moving the map (the middle is marked)
  let fetching = 0, shownFor = "";

  function readPrefs() { let raw = null; try { raw = localStorage.getItem("mc-map"); } catch (e) { /* private mode */ } return mapPrefs(raw, PHONE_MAP.matches); }
  function savePrefs() { try { localStorage.setItem("mc-map", JSON.stringify({ menu: prefs.menu, on: Array.from(on), groups: prefs.groups })); } catch (e) { /* private mode */ } }
  const isOpen = () => $("mapScreen").classList.contains("on");
  const players = () => (st && Array.isArray(st.positions) && can("map.positions") ? st.positions : []);
  const layers = () => mapLayersFor(dim, can);
  const markers = () => mapMarkers(map, dim, new Set(layers().filter((l) => on.has(l.id)).map((l) => l.id)), players());
  const el = (tag, cls, text) => { const e = document.createElement(tag); if (cls) e.className = cls; if (text != null) e.textContent = text; return e; };

  // ---- icons: our own 7x7 bitmaps in a solid frame (solid = real, read from the world)
  function drawIcon(c, id, col, px, x, y) {
    const rows = MAP_ICON[id], size = 7 * px + 2 * px;
    c.fillStyle = "#000"; c.fillRect(x, y, size, size);
    c.fillStyle = col; c.fillRect(x, y, size, px); c.fillRect(x, y + size - px, size, px); c.fillRect(x, y, px, size); c.fillRect(x + size - px, y, px, size);
    rows.forEach((row, j) => { for (let i = 0; i < 7; i++) if (row[i] === "#") c.fillRect(x + (i + 1) * px, y + (j + 1) * px, px, px); });
  }
  function iconCanvas(l) { const c = el("canvas"); c.width = c.height = 11; c.getContext("2d").imageSmoothingEnabled = false; drawIcon(c.getContext("2d"), l.id, l.col, 1, 1, 1); return c; }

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
    if (l.id === "players") return players().filter((p) => p.dim === dim).length;
    return null;
  }
  // The menu is rebuilt only when what it shows has changed (each status poll asks), and a row
  // that had the keyboard's focus has it again afterwards.
  let menuSig = null;
  function paintMenu() {
    const all = layers(), box = $("mmGroups");
    $("mmCount").textContent = String(all.filter((l) => on.has(l.id)).length);
    paintFrom();
    const sig = JSON.stringify([dim, spoilOpen, MAP_GROUPS.map(([gid]) => prefs.groups[gid] !== false), all.map((l) => [l.id, on.has(l.id), count(l)])]);
    if (sig === menuSig) return;
    menuSig = sig;
    const had = box.contains(document.activeElement) ? document.activeElement : null;
    const again = had && (had.dataset.layer ? '[data-layer="' + had.dataset.layer + '"]' : '[data-group="' + had.dataset.group + '"]');
    build(all, box);
    const back = again && box.querySelector(again); if (back) back.focus({ preventScroll: true });
  }
  function build(all, box) {
    box.textContent = "";
    MAP_GROUPS.forEach(([gid, title]) => {
      const mine = all.filter((l) => l.group === gid); if (!mine.length) return;
      const open = prefs.groups[gid] !== false;
      const head = el("button", "mm-gh"); head.type = "button"; head.setAttribute("aria-expanded", open ? "true" : "false");
      head.append(el("span", "mm-tw", open ? "v" : ">"), el("span", "", title), el("span", "mm-gn", mine.filter((l) => on.has(l.id)).length + " on"));
      head.onclick = () => { prefs.groups[gid] = !open; savePrefs(); paintMenu(); };
      head.dataset.group = gid; box.append(head);
      if (!open) return;
      const rows = el("div", "mm-rows");
      mine.forEach((l) => {
        const row = el("button", "mm-row"); row.type = "button"; row.setAttribute("role", "switch"); row.dataset.layer = l.id;
        row.setAttribute("aria-checked", on.has(l.id) ? "true" : "false");
        const label = el("span", "mm-rl", l.label);
        if (l.live) label.append(el("small", "", "live"));
        if (l.perm === "map.beds") label.append(el("small", "", "owner and moderators only"));
        const n = count(l);
        row.append(el("span", "mm-box"), iconCanvas(l), label, el("span", "mm-rn", n == null ? "" : String(n)));
        row.onclick = () => { if (on.has(l.id)) on.delete(l.id); else on.add(l.id); savePrefs(); paintMenu(); draw(); };
        rows.append(row);
      });
      box.append(rows);
      if (gid === "real") {                 // the one thing on the map that is not a layer: what blank means
        const key = el("p", "mm-legend"); key.append(fogSwatch(), el("span", "", "Unexplored: nobody has been there"));
        box.append(key);
        // Stage 2's group, closed and locked (design: layout A). A placeholder: it holds nothing.
        const lock = el("button", "mm-gh spoil"); lock.type = "button"; lock.dataset.group = MAP_LOCKED.id;
        lock.setAttribute("aria-expanded", spoilOpen ? "true" : "false");
        lock.append(el("span", "mm-tw", spoilOpen ? "v" : ">"), el("span", "", MAP_LOCKED.title), el("span", "mm-gn", MAP_LOCKED.state));
        lock.onclick = () => { spoilOpen = !spoilOpen; paintMenu(); };
        box.append(lock);
        if (spoilOpen) box.append(el("p", "mm-note spoil", MAP_LOCKED.note));
      }
    });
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
    dim = d; target = null; point = null; hover = null; if (view) view.stop();
    if (!placed[d]) { const c = mapCenter(map, d); cx = c.x; cz = c.z; s = 1; remember(); }
    else { cx = placed[d].cx; cz = placed[d].cz; s = placed[d].s; }
    paintDims(); paintMenu(); chrome(); draw();
  }
  const remember = () => { placed[dim] = { cx, cz, s }; };

  // ---- tiles
  function tile(level, x, z) {
    const ver = map.dims[dim].tiles[String(level)][x + "_" + z];
    if (ver === undefined) return null;
    const key = world + "/" + dim + "/" + level + "/" + x + "_" + z + "/" + ver;
    let t = tiles.get(key);
    if (!t) {
      t = { bmp: null, state: "wait", url: "/api/map/tile?d=" + dim + "&l=" + level + "&x=" + x + "&z=" + z + "&v=" + ver };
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
        .then((bmp) => { t.bmp = bmp; t.state = "ok"; draw(); })
        .catch(() => { t.state = "bad"; t.retry = Date.now() + 20000; })
        .finally(() => { fetching--; pump(); });
    }
    if (tiles.size > 400) {              // keep what was drawn most recently
      Array.from(tiles.entries()).sort((a, b) => (a[1].used || 0) - (b[1].used || 0)).slice(0, tiles.size - 300).forEach(([k, t]) => {
        if (t.state === "ok" || t.state === "bad") { if (t.bmp && t.bmp.close) t.bmp.close(); tiles.delete(k); }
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
    const empty = mapEmptyText(map ? "" : why, st && st.map && st.map.job, dim, has);
    setText($("mmEmpty"), empty); setCls($("mmEmpty"), "hide", !empty);
    if (has && on.has("terrain")) {
      const level = mapLevel(s, map.levels);
      // Coarser tiles first, so there is something under a tile that is still loading.
      for (let l = map.levels; l >= level; l--) {
        if (l !== level && l !== Math.min(map.levels, level + 2)) continue;
        const v = mapTilesInView(cx, cz, s, W, H, l);
        if ((v.x1 - v.x0 + 1) * (v.z1 - v.z0 + 1) > 400) continue;
        for (let tz = v.z0; tz <= v.z1; tz++) for (let tx = v.x0; tx <= v.x1; tx++) {
          const t = tile(l, tx, tz);
          if (t && t.state === "bad" && Date.now() > t.retry) { t.state = "wait"; waiting.push(t); pump(); }
          if (!t || !t.bmp) continue;
          const x0 = sx(tx * v.size), z0 = sz(tz * v.size);
          lg.drawImage(t.bmp, x0, z0, sx((tx + 1) * v.size) - x0, sz((tz + 1) * v.size) - z0);
        }
      }
      // One picture of the land, with a soft dark edge where it meets the fog.
      g.save(); g.setTransform(1, 0, 0, 1, 0, 0); g.shadowColor = "rgba(0,0,0,.85)"; g.shadowBlur = 14 * dpr;
      g.drawImage(land, 0, 0); g.restore();
    }
    if (on.has("grid")) paintGrid();
    const o = mapOriginPos(origin, dim, players(), map && map.spawn, point);
    if (o && target) {
      g.strokeStyle = "#000"; g.lineWidth = 4; g.setLineDash([]); g.beginPath(); g.moveTo(sx(o.x), sz(o.z)); g.lineTo(sx(target.x), sz(target.z)); g.stroke();
      g.strokeStyle = "#ffffa0"; g.lineWidth = 2; g.setLineDash([6, 6]); g.beginPath(); g.moveTo(sx(o.x), sz(o.z)); g.lineTo(sx(target.x), sz(target.z)); g.stroke(); g.setLineDash([]);
    }
    markers().forEach((m) => paintMarker(m, target && target.id === m.id));
    [origin === "point" && point, target && target.id === "pt" && target].forEach((p) => {
      if (!p) return;
      const x = sx(p.x), z = sz(p.z); g.fillStyle = "#000"; g.fillRect(x - 5, z - 5, 10, 10); g.fillStyle = "#ffffa0"; g.fillRect(x - 3, z - 3, 6, 6);
    });
    if (keys) {       // moved by keyboard: mark the middle, which is what Enter measures to
      g.fillStyle = "#000"; g.fillRect(W / 2 - 8, H / 2 - 2, 16, 4); g.fillRect(W / 2 - 2, H / 2 - 8, 4, 16);
      g.fillStyle = "#ffffa0"; g.fillRect(W / 2 - 7, H / 2 - 1, 14, 2); g.fillRect(W / 2 - 1, H / 2 - 7, 2, 14);
    }
    paintSign(o);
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
  function paintMarker(m, picked) {
    const x = sx(m.x), z = sz(m.z);
    if (x < -40 || z < -40 || x > W + 40 || z > H + 40) return;
    if (m.layer === "players") {
      let h = heads.get(m.name); if (!h) { h = headFor(m.name); heads.set(m.name, h); }
      g.fillStyle = "#000"; g.fillRect(x - 11, z - 11, 22, 22); g.fillStyle = picked ? "#ffffa0" : "#ffd36b"; g.fillRect(x - 10, z - 10, 20, 20);
      g.drawImage(h, x - 8, z - 8, 16, 16);
      g.font = "8px " + PIX; g.textAlign = "center"; g.textBaseline = "top";
      const w = Math.ceil(g.measureText(m.name).width) + 8;
      g.fillStyle = "rgba(0,0,0,.72)"; g.fillRect(x - w / 2, z + 14, w, 14); g.fillStyle = "#fff"; g.fillText(m.name, x, z + 17);
      return;
    }
    const l = MAP_LAYERS.find((q) => q.id === m.layer);
    if (picked) { g.fillStyle = "#ffffa0"; g.fillRect(x - 11, z - 11, 22, 22); }
    drawIcon(g, l.id, l.col, 2, x - 9, z - 9);
  }
  function paintSign(o) {
    const show = !!(o && target);
    setCls($("mmMeasure"), "hide", !show);
    if (!show) return;
    const m = mapMeasure(o, target, dim);
    setText($("mmMTitle"), m.title); setText($("mmMRoute"), m.route); setText($("mmMOther"), m.other);
  }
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
    v: V, min: MAP_MIN_S, max: MAP_MAX_S, edge: 30000000,
    changed() { remember(); chrome(); draw(); },
    hover(p) { hover = p; paintCoords(); },
    pick(px, pz) { click({ px, pz }); },
    keys(on) { if (keys !== on) { keys = on; if (on) hover = null; draw(); } },
    // Escape puts the distance sign away first; with nothing measured it closes the map (app.js).
    key(e) { if (e.key !== "Escape" || !(target || point)) return false; target = null; point = null; e.stopPropagation(); draw(); return true; },
  });
  // A click measures: to the marker under it, else to that point. With "A point I click" chosen,
  // the first click is where measuring starts.
  function click(q) {
    if (PHONE_MAP.matches && prefs.menu) { setMenu(false); return; }   // a tap beside the sheet closes it
    if (!map) return;
    const near = markers().map((m) => ({ m, d: Math.hypot(sx(m.x) - q.px, sz(m.z) - q.pz) })).filter((c) => c.d <= 16).sort((a, b) => a.d - b.d)[0];
    const b = near ? { x: near.m.x, z: near.m.z, name: near.m.name, id: near.m.id } : Object.assign(blockAt(q), { name: "Clicked point", id: "pt" });
    if (origin === "point" && !point) { point = { x: b.x, z: b.z }; draw(); return; }
    if (target && target.id === b.id && b.id !== "pt") target = null;   // the same marker again: put the sign away
    else if (near && "p:" + near.m.name === origin) target = null;         // measuring from someone to themselves says nothing
    else target = b;
    draw();
  }
  // A marker being measured to is followed: a player who has walked on, or gone (then the sign goes too).
  function follow() {
    if (!target || target.id === "pt") return;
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

  // ---- loading
  let again = false;      // something changed while an answer was on its way: ask once more after it
  async function load() {
    if (loading) { again = true; return; } loading = true;
    try {
      const a = await call("GET", "/api/map");
      if (a.world !== world) { tiles.forEach((t) => t.bmp && t.bmp.close && t.bmp.close()); tiles.clear(); waiting.length = 0; placed = {}; target = null; point = null; world = a.world; }
      map = a.map; why = a.why || ""; loadedAt = Date.now();
      if (map && !map.dims[dim]) dim = MAP_DIMS.find((d) => map.dims[d]) || "over";
      if (!placed[dim]) setDim(dim); else { paintDims(); paintMenu(); draw(); }
    } catch (e) { if (!map) { why = "error"; draw(); } }
    loading = false;
    if (again) { again = false; if (isOpen()) load(); }
  }
  function phone() { mm.classList.toggle("is-phone", PHONE_MAP.matches); paintDims(); resize(); }
  PHONE_MAP.addEventListener("change", phone);
  new ResizeObserver(() => { if (isOpen()) resize(); }).observe($("mmMap"));
  $("mapBtn").onclick = () => {
    openScreen("mapScreen"); phone(); setMenu(prefs.menu); paintMenu(); load();
    (PHONE_MAP.matches ? $("mmMenuBtn") : canvas).focus({ preventScroll: true });
  };
  // Each status poll: players have moved; a map job that just ended (or a world switch, or a
  // minute gone by) means the details are worth asking for again.
  document.addEventListener("mcstatus", () => {
    if (!isOpen() || !st) return;
    const job = (st.map && st.map.job) || "", sig = st.world + "|" + job;
    if (sig !== shownFor || Date.now() - loadedAt > 60000) { shownFor = sig; load(); }
    follow(); paintMenu(); draw();
  });
})();
