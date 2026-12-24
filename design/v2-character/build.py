#!/usr/bin/env python3
"""Build the v2 prototype into one self-contained file: dist/index.html.

Inlines the font (Press Start 2P, OFL) and the Pixel Perfection textures (CC BY-SA 4.0) as data: URLs.
Open it directly for a quick look (skins fall back to the explorer), or run dev_server.py to get the
mock /api/skin as well.
"""
import base64, glob, json, os
os.chdir(os.path.dirname(os.path.abspath(__file__)))
STATIC = "../../functions/static"   # the font and textures are the ones the live page serves
read = lambda p: open(p, encoding="utf-8").read()
font = base64.b64encode(open(STATIC + "/ps2p.ttf", "rb").read()).decode()
tex = {os.path.basename(f)[:-4]: "data:image/png;base64," + base64.b64encode(open(f, "rb").read()).decode()
       for f in sorted(glob.glob(STATIC + "/textures/*.png"))}
# For this one-file local preview only. The live page (functions/main.py) serves its scripts and styles as
# separate files under script-src 'self'; this policy, which allows inline script and style, must not be copied there.
CSP = ("default-src 'none'; img-src data:; font-src data:; style-src 'unsafe-inline'; script-src 'unsafe-inline'; "
       "connect-src 'self'; base-uri 'none'; form-action 'none'")
MOCK_CSS = """
.mock { position: fixed; right: 8px; top: 8px; z-index: 40; max-width: calc(100vw - 16px); font: 12px/1.4 system-ui, sans-serif; color: #fff; }
.mock summary { cursor: pointer; float: right; background: rgba(0,0,0,.7); padding: 6px 10px; border-radius: 6px; list-style: none; }
.mock .panel { clear: both; margin-top: 6px; background: rgba(0,0,0,.78); padding: 10px; border-radius: 8px; display: grid; gap: 8px; max-height: 60vh; overflow: auto; width: 360px; max-width: 100%; }
.mock .row { display: flex; flex-wrap: wrap; gap: 4px; align-items: center; }
.mock .row b { width: 62px; font-weight: 600; opacity: .8; }
.mock button { font: inherit; padding: 4px 8px; border-radius: 4px; border: 1px solid #666; background: #222; color: #fff; cursor: pointer; }
.mock button[aria-pressed="true"] { background: #3d7a2a; border-color: #6c6; }
.mock .notes { font-size: 11px; opacity: .85; margin: 0; padding-left: 16px; }
"""
js = "\n".join(read("src/" + f) for f in ["ui.js", "core.js", "pack.js", "hearts.js", "actors.js", "game.js", "title.js"])
html = f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">
<meta name="referrer" content="no-referrer">
<meta name="robots" content="noindex,nofollow">
<meta http-equiv="Content-Security-Policy" content="{CSP}">
<title>Server start page: v2 character prototype</title>
<style>
{read("src/styles.css").replace("__FONT__", font)}{MOCK_CSS}</style>
</head>
<body>
{read("src/body.html")}
<script>
// Pixel Perfection textures by XSSheep (CC BY-SA 4.0), inlined unmodified from functions/static/textures/
const TEXTURE_FILES = {json.dumps(tex)};
{js}
init();
</script>
</body>
</html>
"""
os.makedirs("dist", exist_ok=True)
open("dist/index.html", "w", encoding="utf-8").write(html)
print("dist/index.html", len(html), "bytes")
