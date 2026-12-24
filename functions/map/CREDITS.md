# Map viewer

The files in `assets/` and `lang/` are the web app of **BlueMap** by Blue (Lukas Rieger) and contributors.

- Source: https://github.com/BlueMap-Minecraft/BlueMap, release v5.31, `bluemap-5.31-webapp.zip` (SHA-256 `c4af454d429fec1acd881d9c4ce5222c16c723735c7d4a901359ffdd0a9586a1`)
- License: MIT. The full text is in `LICENSE-BlueMap.txt`. The bundled script also contains three.js, Vue and other MIT-licensed libraries; their notices are inside the bundle.
- The files are byte-for-byte copies; `SHA256SUMS` lists them. `scripts/vendor-bluemap.py` reproduces them from the release and `--check` verifies them.

Left out of the copy:
- `assets/steve.png`, a Minecraft player skin. This repository carries no Mojang assets. It is only the fallback head for live player markers, which this map doesn't show.
- BlueMap's `index.html` (replaced by our own `index.html`, which has no inline script), `sql.php`, the source map and the web manifest.

Everything else under `/map/` is this project's: `index.html`, `shell.js` and `shell.css` here, and the settings and map data the start page function serves (see `functions/main.py`, "Web map").

The map tiles themselves are not in this repository. BlueMap renders them on the server from the world, using block models and textures from the Minecraft client jar it downloads from Mojang; they stay in a private bucket and are shown only to people holding the friend or owner link.
