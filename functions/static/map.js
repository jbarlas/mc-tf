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
  let origin = null, point = null, target = null, hover = null;
  let W = 0, H = 0, dpr = 1, queued = false;
  const tiles = new Map(), waiting = [];                       // key -> {bmp, state}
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
  function paintMenu() {
    const all = layers(), box = $("mmGroups");
    $("mmCount").textContent = String(all.filter((l) => on.has(l.id)).length);
    box.textContent = "";
    MAP_GROUPS.forEach(([gid, title]) => {
      const mine = all.filter((l) => l.group === gid); if (!mine.length) return;
      const open = prefs.groups[gid] !== false;
      const head = el("button", "mm-gh"); head.type = "button"; head.setAttribute("aria-expanded", open ? "true" : "false");
      head.append(el("span", "mm-tw", open ? "v" : ">"), el("span", "", title), el("span", "mm-gn", mine.filter((l) => on.has(l.id)).length + " on"));
      head.onclick = () => { prefs.groups[gid] = !open; savePrefs(); paintMenu(); box.querySelector('[data-group="' + gid + '"]').focus({ preventScroll: true }); };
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
        row.onclick = () => { if (on.has(l.id)) on.delete(l.id); else on.add(l.id); savePrefs(); paintMenu(); box.querySelector('[data-layer="' + l.id + '"]').focus({ preventScroll: true }); draw(); };
        rows.append(row);
      });
      box.append(rows);
    });
    paintFrom();
  }
  function paintFrom() {
    const sel = $("mmFrom"), list = mapOrigins(players(), dim, !!(map && map.spawn));
    const sig = list.map((o) => o.id + "\n" + o.label).join("\n");
    if (!list.some((o) => o.id === origin)) origin = list[0].id;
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
    dim = d; target = null; point = null; hover = null;
    if (!placed[d]) { const c = mapCenter(map, d); cx = c.x; cz = c.z; s = 1; remember(); }
    else { cx = placed[d].cx; cz = placed[d].cz; s = placed[d].s; }
    paintDims(); paintMenu(); draw();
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
    g.fillStyle = MAP_VOID[dim]; g.fillRect(0, 0, W, H);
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
          g.drawImage(t.bmp, x0, z0, sx((tx + 1) * v.size) - x0, sz((tz + 1) * v.size) - z0);
        }
      }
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

  // ---- moving about
  const at = (e) => { const r = canvas.getBoundingClientRect(); return { px: e.clientX - r.left, pz: e.clientY - r.top }; };
  const blockAt = (q) => ({ x: Math.floor(cx + (q.px - W / 2) / s), z: Math.floor(cz + (q.pz - H / 2) / s) });
  function zoom(f, q) {
    const ns = mapClampScale(s * f); if (ns === s) return;
    if (q) { const wx = cx + (q.px - W / 2) / s, wz = cz + (q.pz - H / 2) / s; cx = wx - (q.px - W / 2) / ns; cz = wz - (q.pz - H / 2) / ns; }
    s = ns; remember(); draw();
  }
  const fingers = new Map(); let drag = null, pinch = 0;
  canvas.addEventListener("pointerdown", (e) => {
    canvas.setPointerCapture(e.pointerId); fingers.set(e.pointerId, at(e));
    if (fingers.size === 1) drag = { x: e.clientX, y: e.clientY, cx, cz, moved: false };
    else { drag = null; const [a, b] = Array.from(fingers.values()); pinch = Math.hypot(a.px - b.px, a.pz - b.pz); }
  });
  canvas.addEventListener("pointermove", (e) => {
    const q = at(e);
    if (fingers.has(e.pointerId)) fingers.set(e.pointerId, q);
    if (fingers.size === 2) {
      const [a, b] = Array.from(fingers.values()), d = Math.hypot(a.px - b.px, a.pz - b.pz);
      if (pinch > 0 && d > 0 && Math.abs(d / pinch - 1) > 0.02) { zoom(d / pinch, { px: (a.px + b.px) / 2, pz: (a.pz + b.pz) / 2 }); pinch = d; }
      return;
    }
    if (drag) {
      const dx = e.clientX - drag.x, dy = e.clientY - drag.y;
      if (drag.moved || Math.hypot(dx, dy) > 4) { drag.moved = true; cx = drag.cx - dx / s; cz = drag.cz - dy / s; remember(); draw(); }
    }
    if (e.pointerType === "mouse") { hover = blockAt(q); paintCoords(); }
  });
  const lift = (e) => {
    const was = drag; fingers.delete(e.pointerId); drag = null; pinch = 0;
    if (e.type === "pointerup" && was && !was.moved && fingers.size === 0) click(at(e));
  };
  canvas.addEventListener("pointerup", lift); canvas.addEventListener("pointercancel", lift);
  canvas.addEventListener("pointerleave", () => { hover = null; paintCoords(); });
  canvas.addEventListener("wheel", (e) => { e.preventDefault(); zoom(e.deltaY < 0 ? 2 : 0.5, at(e)); }, { passive: false });
  canvas.addEventListener("keydown", (e) => {
    const step = 64 / s, move = { ArrowLeft: [-step, 0], ArrowRight: [step, 0], ArrowUp: [0, -step], ArrowDown: [0, step] }[e.key];
    if (move) { cx += move[0]; cz += move[1]; remember(); draw(); e.preventDefault(); }
    else if (e.key === "+" || e.key === "=") zoom(2);
    else if (e.key === "-" || e.key === "_") zoom(0.5);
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
  $("mmFrom").onchange = () => { origin = $("mmFrom").value; point = null; if (origin === "point") target = null; draw(); };
  $("mmIn").onclick = () => zoom(2); $("mmOut").onclick = () => zoom(0.5);
  $("mmMenuBtn").onclick = () => setMenu(!prefs.menu);
  $("mmDone").onclick = closeScreen;

  // ---- loading
  async function load() {
    if (loading) return; loading = true;
    try {
      const a = await call("GET", "/api/map");
      if (a.world !== world) { tiles.forEach((t) => t.bmp && t.bmp.close && t.bmp.close()); tiles.clear(); waiting.length = 0; placed = {}; target = null; point = null; world = a.world; }
      map = a.map; why = a.why || ""; loadedAt = Date.now();
      if (map && !map.dims[dim]) dim = MAP_DIMS.find((d) => map.dims[d]) || "over";
      if (!placed[dim]) setDim(dim); else { paintDims(); paintMenu(); draw(); }
    } catch (e) { if (!map) { why = "error"; draw(); } }
    loading = false;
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
    paintMenu(); draw();
  });
})();
