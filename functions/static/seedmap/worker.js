/* The prediction engine in a background worker, so a big map never freezes the page.
 *
 * The page (client.js) sends { id, op, args } and gets back { id, ok, result } or { id, ok: false,
 * error }. The first message must be "init" with two addresses, both on this origin under
 * /static/seedmap/: engine.js and cubiomes.wasm. Loading those two files is the only time this
 * worker touches the network; every later answer is computed here from the message alone.
 */
"use strict";

let engine = null;

function own(address) {
  const u = new URL(String(address), self.location.href);
  if (u.origin !== self.location.origin || u.pathname.indexOf("/static/seedmap/") !== 0) throw new Error("not one of the page's own files");
  return u.href;
}

async function init(a) {
  if (engine) return true;
  importScripts(own(a.engine));
  const res = await fetch(own(a.wasm), { credentials: "omit", redirect: "error" });
  if (!res.ok) throw new Error("the engine file could not be loaded");
  engine = await self.SeedEngine.create(await res.arrayBuffer());
  return true;
}

const OPS = {
  biomes: function (a) { return engine.biomes(a); },
  slime: function (a) { return engine.slime(a); },
  strongholds: function (a) { return engine.strongholds(a); },
  biomeTable: function (a) { return engine.biomeTable(a.version); },
  spawn: function (a) { return engine.spawn(a); },
  endGateways: function (a) { return engine.endGateways(a); },
  nearestStructure: function (a) { return engine.nearestStructure(a); },
  nearestBiome: function (a) { return engine.nearestBiome(a); },
  // Several kinds for one rectangle in one message: { kind: Int32Array [x, z, ...] }.
  structures: function (a) {
    if (!Array.isArray(a.kinds) || a.kinds.length > 32) throw new RangeError("bad kinds");
    const out = {};
    for (let i = 0; i < a.kinds.length; i++) {
      out[a.kinds[i]] = engine.structures({ seed: a.seed, version: a.version, kind: a.kinds[i], x0: a.x0, z0: a.z0, x1: a.x1, z1: a.z1 });
    }
    return out;
  }
};

function buffers(v) {
  if (ArrayBuffer.isView(v)) return [v.buffer];
  const list = [];
  if (v && typeof v === "object" && !Array.isArray(v)) for (const k in v) if (ArrayBuffer.isView(v[k])) list.push(v[k].buffer);
  return list;
}

self.onmessage = async function (e) {
  const m = e.data;
  if (!m || typeof m.id !== "number" || typeof m.op !== "string") return;
  try {
    let result;
    if (m.op === "init") result = await init(m.args || {});
    else if (!engine) throw new Error("not started");
    else if (!Object.prototype.hasOwnProperty.call(OPS, m.op)) throw new Error("unknown request");
    else result = OPS[m.op](m.args || {});
    self.postMessage({ id: m.id, ok: true, result: result }, buffers(result));
  } catch (err) {
    self.postMessage({ id: m.id, ok: false, error: String((err && err.message) || err).slice(0, 200) });
  }
};
