#!/usr/bin/env python3
"""Pack the texture pack's block textures into one image for the world map's closest zooms:
functions/static/textures/detail.png, which also says what is where in it.

    python3 scripts/make-detail-sheet.py            # fetch the pack at its pinned commit, rebuild the file
    python3 scripts/make-detail-sheet.py --check    # rebuild in memory; fail unless it is the committed file
    python3 scripts/make-detail-sheet.py --src DIR  # use a checkout of the pack that is already on disk

The pack is Pixel Perfection (by XSSheep, CC BY-SA 4.0), the one the start page already uses and
credits: functions/static/textures/CREDITS.md. It is fetched from its public repository by commit
hash, and git checks what it downloads against that hash, so the source cannot change under us.
Nothing of Mojang's is read: not the game's jar, not its textures, not a list of its blocks.

What goes in the sheet: every 16-pixel-wide picture in the pack's block folder that can be the
top of a block or a small thing seen from above (LEAVE_OUT below names the rest: sides, bottoms,
fronts, overlays, numbered variants and the like). A taller picture is an animation: its first
16x16 frame is taken. Pixels are copied as they are; nothing is redrawn.

The list is a chunk of the PNG's own after the pixels (mcTx; browsers skip it, the page reads
the file as bytes), so the picture and its list are one file and cannot disagree. It is JSON:
{"v", "commit", "tile", "cols", "names": [picture names in sheet order, left to right then
down], "clear": [places of the pictures that have see-through pixels], "tint": {name: [r, g, b],
the mean colour of a picture the page recolours with the block's own map colour (grass, leaves,
water: the pack draws them in one fixed shade)}}. The page turns a block's name into a
picture's name by rules of its own (functions/static/mapdetail.js).

Standard library only (and git, to fetch). The output is byte-for-byte reproducible.
"""
import importlib.util
import json
import os
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import zlib

REPO = "https://github.com/Athemis/PixelPerfectionCE.git"
COMMIT = "28e38cab7c1f03f86364ef704f705bebcc13cb3d"      # the commit CREDITS.md names
FOLDER = "assets/minecraft/textures/block"
TS, COLS = 16, 32
CHUNK = b"mcTx"
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEST = os.path.join(ROOT, "functions", "static", "textures")

# Not the top of anything: other faces, overlays, glowing layers, the pack's numbered variants
# and its leftovers from older versions of the game.
LEAVE_OUT = re.compile(
    r"^(destroy_stage_|debug|empty_armor_slot_|structure_block|fence_|reeds|item_?frame|betterleaves|fail_|"
    r"(chain_|repeating_)?command_block|grass_block_snow$|grass_block_top_extra|grass_topextra|portal$|trapdoor$|"
    r"waterlily_flowers$|lily_pad_flowers$|sugar_cane_extra$|water_flow$|lava_flow$|water_overlay$|magma2$|sea_lantern2$|"
    r"mushroom_block_inside$|tripwire$|rail_golden_powered$|chiseld_)"
    r"|(_side\w*|_bottom\d*|_front\w*|_back\w*|_inner|_inside|_outside|_overlay|_conditional|_mirror|_pot|_e|xyz|-\d)$")
NUMBERED = re.compile(r"\d$")
NUMBER_OK = re.compile(r"(_stage\d|_0)$")           # growth stages, and the first frame of fire and frosted ice
# Recoloured by the page with the block's own map colour: what the game tints by biome, the
# pack draws in one shade.
TINTED = re.compile(r"^(grass_block_top|grass|fern|tall_grass_top|large_fern_top|vine|lily_pad|water_still|sugar_cane|"
                  r"(attached_)?(melon|pumpkin)_stem|\w+_leaves)$")


def _sheet_tools():
    spec = importlib.util.spec_from_file_location("texture_sheet", os.path.join(ROOT, "scripts", "make-texture-sheet.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def wanted(name):
    return not LEAVE_OUT.search(name) and (not NUMBERED.search(name) or bool(NUMBER_OK.search(name)))


def fetch(work):
    """The pack's block folder at COMMIT, in a new folder under `work`. git checks the commit's hash."""
    repo = os.path.join(work, "pack")
    os.makedirs(repo)
    env = dict(os.environ, GIT_TERMINAL_PROMPT="0")
    for args in (["init", "-q"], ["fetch", "-q", "--depth", "1", REPO, COMMIT], ["checkout", "-q", "FETCH_HEAD", "--", FOLDER]):
        subprocess.run(["git", "-C", repo, *args], check=True, env=env)
    got = subprocess.run(["git", "-C", repo, "rev-parse", "FETCH_HEAD"], check=True, capture_output=True, text=True, env=env).stdout.strip()
    assert got == COMMIT, got
    return os.path.join(repo, FOLDER)


def build(src):
    """detail.png, as bytes, from the pack's block folder."""
    tools = _sheet_tools()
    tiles = []
    for fname in sorted(os.listdir(src)):
        name, ext = os.path.splitext(fname)
        if ext != ".png" or not re.fullmatch(r"[a-z0-9_]+", name) or not wanted(name):
            continue
        with open(os.path.join(src, fname), "rb") as f:
            try:
                w, h, rows = tools.decode(f.read())
            except AssertionError:
                continue                                     # a kind of PNG the small reader does not read: left out
        if w != TS or h < TS:
            continue
        tiles.append((name, rows[:TS]))
    out = [bytearray(COLS * TS * 4) for _ in range(-(-len(tiles) // COLS) * TS)]
    clear, tint = [], {}
    for i, (name, rows) in enumerate(tiles):
        col, row = i % COLS, i // COLS
        px = [tuple(r[x * 4:x * 4 + 4]) for r in rows for x in range(TS)]
        for y in range(TS):
            out[row * TS + y][col * TS * 4:(col + 1) * TS * 4] = rows[y]
        solid = [p for p in px if p[3] > 0]
        if any(p[3] < 255 for p in px):
            clear.append(i)
        if TINTED.match(name) and solid:
            tint[name] = [round(sum(p[c] for p in solid) / len(solid)) for c in range(3)]
    doc = {"v": 1, "commit": COMMIT, "tile": TS, "cols": COLS, "names": [n for n, _ in tiles], "clear": clear, "tint": tint}
    png = tools.encode(COLS * TS, out)
    body = json.dumps(doc, separators=(",", ":"), sort_keys=True).encode("ascii")
    end = png[-12:]                                          # the IEND chunk: the list goes just before it
    return png[:-12] + struct.pack(">I", len(body)) + CHUNK + body + struct.pack(">I", zlib.crc32(CHUNK + body)) + end


def main(argv):
    check = "--check" in argv
    src = argv[argv.index("--src") + 1] if "--src" in argv[:-1] else None
    work = tempfile.mkdtemp(prefix="detail-sheet.")
    try:
        png = build(src or fetch(work))
    finally:
        shutil.rmtree(work, ignore_errors=True)
    for name, data in (("detail.png", png),):
        path = os.path.join(DEST, name)
        if check:
            with open(path, "rb") as f:
                if f.read() != data:
                    sys.exit(f"{name} is not what this script builds from the pack at {COMMIT}: run scripts/make-detail-sheet.py")
        else:
            with open(path, "wb") as f:
                f.write(data)
            print("wrote", os.path.relpath(path, ROOT), len(data), "bytes", file=sys.stderr)
    if check:
        print("detail.png is what the pack at", COMMIT, "gives", file=sys.stderr)


if __name__ == "__main__":
    main(sys.argv)
