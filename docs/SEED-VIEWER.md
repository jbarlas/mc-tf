# Seed map

The page has two maps, and these are their two names. The **World map** shows this server's
world: what players have explored, and, for a world whose owner allows spoilers, a Predicted
group ([ARCHITECTURE.md](ARCHITECTURE.md#predicted)). The **Seed map** (`/seed`, once called the
seed viewer; the file names keep that word) is a screen of its own for any other seed: type one,
pick a game version, and see the biomes and structures vanilla world generation would make of it.

- **The doors.** The Seed map is reached from the small **Seed map** link in the corner of the
  title screen and from the **Seed map** button at the foot of the World map's Layers menu. Its
  own **World map** button goes back (`/#map`: the main page opens its map once it knows the
  visitor may see it, and takes `#map` out of the address). All three are plain links with fixed
  addresses. None carries a seed: the Seed map opens on an empty box, also when it is opened from
  a world whose predictions are on screen, and a seed typed into it does not come back.
- **The seed box.** The seed and the version are the first thing in the Layers menu (on a phone
  the menu is a sheet, open at first while the box is empty). The World map has no seed box and
  no version picker, so a typed seed can never be drawn over explored land.
- **The stamp** in the corner of the map reads "Seed map · <the seed as typed> · not your world".

## What it does and does not touch

- **Everything is computed in the visitor's browser.** The page loads its own files once (the
  screen, three small scripts and one WebAssembly file). After that it makes no request at all:
  typing a seed, moving the map and switching layers send nothing anywhere.
- **It never sees the server's seed.** The page is a fixed file, the same for every visitor, and it
  calls no API. The one endpoint that gives out a seed (`GET /api/map/seed`, for the World map,
  only for a world whose owner allows spoilers; see [ARCHITECTURE.md](ARCHITECTURE.md#the-seed))
  is never called from this page, and it takes nothing in. A seed typed into the box stays in the
  tab: it is not stored, not put in the address and not sent to the server.
- **The World map uses the same engine**, for its Predicted group
  ([ARCHITECTURE.md](ARCHITECTURE.md#predicted)). What the two share is
  `functions/static/mappred.js` (the layers, their icons, what the engine has worked out) and
  the engine itself; that file asks no server for anything and does not know where a seed came
  from. The Seed map is handed the seed typed into it, the World map the one the server gave.
- **A seed can be shared in a link, after the `#`.** `/seed#seed=<seed>&v=<version>` opens the
  viewer on that seed. Browsers never send the part after `#` to a server, so the server and its
  request log do not see it. The screen reads it once and takes it out of the address again; the
  **Copy link** button makes such a link. This was chosen over keeping the seed in the tab's
  storage because a link can be passed on and storage cannot, and it keeps "nothing stored" true.
- **`/seed/<seed>` works too, with one caveat.** People will type a seed into the path. The server
  answers with a redirect to `/seed#seed=<seed>` and keeps nothing, but a path is part of the
  request, so that one request (and the platform's request log) does contain what was typed. Links
  made by the screen never use this form.
- **It is public**, like the title page and the privacy note: no key is needed to open it, because
  nothing about this server's world is involved.
- **It shows vanilla rules only.** Mods and datapacks that change world generation are not
  modelled, and the screen says so.

## How accurate it is

| Layer | Accuracy |
|---|---|
| Slime chunks | Exact. They depend only on the seed and the chunk. |
| Strongholds | Close. |
| Biomes | As cubiomes computes them for the version picked, sampled above the ground (cave biomes never show). |
| Villages, temples, monuments, mansions, ruined portals, ancient cities, fortresses, bastions, end cities | Where the game would *try* to place one, kept only if the biome fits. The engine knows little about terrain, so some of them will not be there in a real world. |

| Pillager outposts, shipwrecks, ocean ruins, trail ruins, trial chambers, End ships | The same: an attempt whose biome fits. |
| Buried treasure, mineshafts, desert wells, amethyst geodes, End gateways | Looser: rolled chunk by chunk, and the game may still fail to place one. |
| World spawn | An estimate; the real spot can be some blocks off. |

Versions offered: 1.21.4, 1.20.1 (the server's), 1.19.4 and 1.18.2. Words typed as a seed are
turned into a number the way the game does it (a whole number is used as it is; anything else is
hashed like a Java string).

The chunk-by-chunk kinds (buried treasure, mineshafts, desert wells, amethyst geodes, End
gateways) are the loosest: the game rolls for them in every chunk and then may still fail to place
one, which is not modelled. Trail ruins exist from 1.20 and trial chambers from 1.21. The world
spawn point is the engine's estimate; the game then looks for grass nearby, so the real spot can be
some blocks off. The twenty End gateways round the main island are shown in the order dragon kills
make them, each with its exit. End ships are the End cities that have one, at the ship itself.

What the screen adds on top: **Go to** coordinates, **Find nearest** structure or biome (from the
typed X and Z, or the middle of the view; the answer goes on the distance sign with its bearing),
and **Highlight biome**, which dims every other biome. A click on a marker only names it; to
measure by clicking, press **Measure** first (again, or Escape, to finish), as on the world map. What is not built yet is listed in
[ROADMAP.md](ROADMAP.md).

## The engine: cubiomes, built to WebAssembly here

Predictions come from **cubiomes** by Cubitect, <https://github.com/Cubitect/cubiomes>, MIT licence
(the licence text ships with the page: `functions/static/seedmap/LICENSE-cubiomes.txt`). The pinned
commit is `e61f90580cbdd883214a8054670dacae655e59c0`.

`functions/static/seedmap/cubiomes.wasm` is a build product. It is never downloaded: it is only
ever the output of `scripts/build-seedmap-wasm.sh`, which

1. fetches cubiomes by that commit hash (git checks the download against the hash),
2. adds this repo's own wrapper, `scripts/seedmap/seedmap.c`,
3. compiles both with Emscripten's official compiler image, pinned by digest, with the network
   switched off.

The build is reproducible: the same sources give the same bytes, on Intel and on ARM.
`scripts/build-seedmap-wasm.sh --check` rebuilds and fails unless the result is byte for byte the
committed file; CI runs that on every pull request (`.github/workflows/seedmap.yml`).

To move to a newer cubiomes or compiler: change the pins at the top of the script, run it, run
`scripts/seedmap/make-golden.sh` (reference answers from a native build of the same source), run
the tests, and commit the new `.wasm`, `SHA256SUMS` and `tests/seedmap_golden.json` together.

## The pieces, and how another screen reuses them

| File | What it is |
|---|---|
| `functions/static/seedmap/cubiomes.wasm` | cubiomes plus `seedmap.c`, twelve exported functions |
| `functions/static/seedmap/engine.js` | The only code that talks to the module. Pure computation, no requests. Runs in a worker, on a page, or under node |
| `functions/static/seedmap/worker.js` | The engine in a background worker |
| `functions/static/seedmap/client.js` | The page's side: a few workers, a queue, one promise per question |
| `functions/static/seed.html`, `seed.css`, `seed.js` | The Seed map screen |

Another screen (the planned "spoilers" layers on the real map) needs only `client.js`:

```js
const map = SeedMap.connect({ worker, engine, wasm });   // the three addresses under /static/seedmap/
await map.ready;
await map.biomes({ seed, version: "1.20.1", dim: "over", scale: 4, x, z, w, h });      // Uint8Array of biome ids
await map.structures({ seed, version, kinds: ["village"], x0, z0, x1, z1 });            // { village: Int32Array [x, z, ...] }
await map.strongholds({ seed, version, count: 3 });                                    // Int32Array [x, z, ...]
await map.slime({ seed, version, cx, cz, w, h });                                      // Uint8Array of 0 / 1
await map.biomeTable({ version });                                                     // [{ id, key, name, color, dim, surface }]
await map.spawn({ seed, version });                                                    // Int32Array [x, z]
await map.endGateways({ seed, version });                                              // Int32Array [x, z, exitX, exitZ, ...] x 20
await map.nearestStructure({ seed, version, kind: "mansion", x, z });                  // Int32Array [x, z], or empty
await map.nearestBiome({ seed, version, dim: "over", biome: id, x, z });               // Int32Array [x, z], or empty
```

`SeedEngine.KINDS` lists every structure kind with its dimension, the first version that has it
(`since`), and `each: "chunk"` for the kinds decided chunk by chunk: ask for those in small
rectangles (the viewer uses 1,024 blocks), there are many of them.

A question dropped by `map.cancel()` rejects with `error.cancelled === true`. Pass
`{ ticket: anyObject }` as the second argument and `ticket.cancelled` is already `true` when
`cancel()` returns, so a screen can forget what will never be answered and ask again at once.

`seed` is a BigInt (`SeedEngine.parseSeed(text)` turns typed text into one). Every call names its
seed and version, so nothing depends on call order. The engine takes whatever seed it is handed:
where that seed comes from is the calling screen's business, and the Seed map only ever hands
it what the visitor typed.

## Content policy

Compiling WebAssembly needs `'wasm-unsafe-eval'` in the page's `script-src`. Exactly two answers
carry it: the `/seed` page and `/static/seedmap/worker.js` (a worker goes by the policy its own
script arrived with; some browsers use the page's instead, so both have it). Every other address,
the title page included, keeps the policy it had. Nothing else was loosened: no inline code, no
`eval`, no outside host.

## Tests

- `tests/test_seedmap.py` (runs with the other unit tests): the WebAssembly build against a native
  build of the same source on about 500 questions; slime chunks and typed seeds against the game's
  rules worked out again in Python; refused arguments; checksums and pins; the page's headers; and
  that no script on the screen can call an API or store anything.
- `tests/browser/seed.mjs` (headless Chrome, `tests/browser/seed_server.py` running): the screen
  end to end under the real content policy, including that typing seeds makes no request, that a
  slow device changing the view in a hurry still ends with a complete map, keyboard-only measuring,
  links, the phone layout, and the title page's corner link at four widths.

The same test server is the local preview: `python3 tests/browser/seed_server.py 8801` (add
`running` for a running server), then <http://localhost:8801/seed>. It holds no secret and no real
data, and listens on this machine only.
