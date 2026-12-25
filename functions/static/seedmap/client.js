/* The page's side of the prediction engine: a few workers (worker.js), a queue in front of
 * them, and one promise per question. A screen that wants predictions uses only this:
 *
 *   const map = SeedMap.connect({ worker, engine, wasm });   // three addresses under /static/seedmap/
 *   await map.ready;
 *   const ids = await map.biomes({ seed, version, dim, scale, x, z, w, h });            // Uint8Array
 *   const found = await map.structures({ seed, version, kinds: ["village"], x0, z0, x1, z1 });   // { village: Int32Array }
 *   const sh = await map.strongholds({ seed, version, count: 3 });                      // Int32Array [x, z, ...]
 *   const sl = await map.slime({ seed, version, cx, cz, w, h });                        // Uint8Array of 0 / 1
 *   const table = await map.biomeTable({ version });                                    // [{ id, key, name, color }]
 *   map.cancel();    // forget everything still waiting (the seed changed)
 *   map.close();
 *
 * Each question may carry { priority, ticket } as a second argument. Lower priorities are answered
 * first. A question dropped by cancel() rejects with an error whose `cancelled` is true; if it
 * carried a ticket (any object of the caller's), ticket.cancelled is true by the time cancel()
 * returns, so the caller can tell at once what will never be answered and ask again.
 * Questions a worker has already started are not dropped: they are answered as usual.
 *
 * The seed is whatever the caller passes (a BigInt, see SeedEngine.parseSeed). This file never
 * asks the server for one and makes no request of its own: the workers load their two files
 * once, and after that everything is computed in the browser.
 */
(function (root) {
  "use strict";

  function Cancelled() { const e = new Error("cancelled"); e.cancelled = true; return e; }

  function connect(opts) {
    const cores = (root.navigator && root.navigator.hardwareConcurrency) || 2;
    const count = Math.max(1, Math.min(opts.workers || 4, cores - 1, 4));
    const waiting = [];              // { op, args, priority, order, resolve, reject, pin, ticket }
    const workers = [];
    let nextId = 1, order = 0, closed = false;

    function spawn(index) {
      const w = { index: index, worker: new Worker(opts.worker), busy: null, up: false, dead: false, pending: {} };
      w.worker.onmessage = function (e) {
        const m = e.data, job = m && w.pending[m.id];
        if (!job) return;
        delete w.pending[m.id];
        if (w.busy === job) w.busy = null;
        if (m.ok) job.resolve(m.result); else job.reject(new Error(m.error || "failed"));
        pump();
      };
      w.worker.onerror = function () {
        w.dead = true;
        const err = new Error("the engine could not start");
        Object.keys(w.pending).forEach(function (id) { w.pending[id].reject(err); });
        w.pending = {}; w.busy = null;
        pump();
      };
      w.start = send(w, { op: "init", args: { engine: opts.engine, wasm: opts.wasm } }).then(function () { w.up = true; pump(); });
      return w;
    }
    function send(w, job) {
      return new Promise(function (resolve, reject) {
        const id = nextId++;
        w.pending[id] = { resolve: resolve, reject: reject };
        if (job.op !== "init") w.busy = w.pending[id];
        w.worker.postMessage({ id: id, op: job.op, args: job.args });
      });
    }
    function pump() {
      if (closed) return;
      const alive = workers.filter(function (w) { return !w.dead; });
      if (!alive.length) { const err = new Error("the engine could not start"); waiting.splice(0).forEach(function (j) { if (j.ticket) j.ticket.cancelled = true; j.reject(err); }); return; }
      for (let i = 0; i < alive.length; i++) {
        const w = alive[i];
        if (!w.up || w.busy) continue;
        let best = -1;
        for (let k = 0; k < waiting.length; k++) {
          const j = waiting[k];
          if (j.pin && alive[0] !== w) continue;      // work that builds on earlier work stays with one worker
          if (best < 0 || j.priority < waiting[best].priority || (j.priority === waiting[best].priority && j.order < waiting[best].order)) best = k;
        }
        if (best < 0) continue;
        const job = waiting.splice(best, 1)[0];
        send(w, job).then(job.resolve, job.reject);
      }
    }
    function ask(op, args, o, pin) {
      if (closed) return Promise.reject(Cancelled());
      return new Promise(function (resolve, reject) {
        waiting.push({ op: op, args: args, priority: (o && o.priority) || 0, order: order++, resolve: resolve, reject: reject, pin: !!pin, ticket: (o && o.ticket) || null });
        pump();
      });
    }

    function drop() { waiting.splice(0).forEach(function (j) { if (j.ticket) j.ticket.cancelled = true; j.reject(Cancelled()); }); }

    for (let i = 0; i < count; i++) workers.push(spawn(i));
    // Ready as soon as one worker is; the rest join when they are up.
    const ready = new Promise(function (resolve, reject) {
      let failed = 0;
      workers.forEach(function (w) { w.start.then(resolve, function (err) { w.dead = true; if (++failed === workers.length) reject(err); pump(); }); });
    });

    return {
      ready: ready,
      workers: count,
      biomes: function (a, o) { return ask("biomes", a, o); },
      structures: function (a, o) { return ask("structures", a, o); },
      slime: function (a, o) { return ask("slime", a, o); },
      strongholds: function (a, o) { return ask("strongholds", a, o, true); },   // one worker keeps the ones already found
      biomeTable: function (a, o) { return ask("biomeTable", a, o); },
      spawn: function (a, o) { return ask("spawn", a, o); },
      endGateways: function (a, o) { return ask("endGateways", a, o); },
      nearestStructure: function (a, o) { return ask("nearestStructure", a, o, a && a.kind === "stronghold"); },
      nearestBiome: function (a, o) { return ask("nearestBiome", a, o); },
      waiting: function () { return waiting.length + workers.filter(function (w) { return w.busy; }).length; },
      cancel: drop,
      close: function () {
        closed = true;
        drop();
        workers.forEach(function (w) { w.worker.terminate(); });
      }
    };
  }

  root.SeedMap = { connect: connect };
})(typeof self !== "undefined" ? self : this);
