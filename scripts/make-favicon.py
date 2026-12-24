#!/usr/bin/env python3
"""Draw the start page's icon: our own pixel grass block, seen from 3/4 above.

Original art made here from code (no textures or third-party images), so it
stays reproducible: tests/test_static.py re-runs this and checks the files in
functions/static/ match byte for byte. Standard library only.

    python3 scripts/make-favicon.py [out_dir]   # default: functions/static

Writes favicon.svg, favicon-online.svg (same block plus a green status dot,
which the page swaps in while the server is ready), favicon-32.png and
apple-touch-icon.png (180x180 on an opaque sky background; iOS adds the
rounded corners).
"""

import os
import struct
import sys
import zlib

N = 32  # design grid: 32x32 pixels, drawn as 2x2 "texels" for a 16-texel look
SKY = (0x7e, 0xb6, 0xf0)
DOT = ((0x3f, 0xd1, 0x3a), (0x10, 0x3a, 0x0e))  # fill, ring

# Palettes (light to dark) for the three faces.
GRASS_TOP = [(0x8a, 0xd0, 0x4a), (0x79, 0xc0, 0x3f), (0x6b, 0xb0, 0x36), (0x5c, 0x9e, 0x2e)]
GRASS_SIDE = [(0x6f, 0xb5, 0x38), (0x60, 0xa2, 0x30), (0x52, 0x8e, 0x29)]
DIRT = [(0x9a, 0x6b, 0x45), (0x86, 0x5b, 0x3a), (0x74, 0x4e, 0x32), (0x63, 0x42, 0x2a)]
SHADE = {"top": 1.0, "left": 0.86, "right": 0.66}


def noise(x, y, salt):
    """Deterministic per-texel noise in [0, 1)."""
    h = (x * 374761393 + y * 668265263 + salt * 2147483647) & 0xFFFFFFFF
    h = ((h ^ (h >> 13)) * 1274126177) & 0xFFFFFFFF
    return ((h ^ (h >> 16)) & 0xFFFF) / 65536.0


def pick(pal, v):
    return pal[min(int(v * len(pal)), len(pal) - 1)]


def shade(c, f):
    return tuple(max(0, min(255, round(ch * f))) for ch in c)


def face_at(x, y):
    """Which face pixel (x, y) belongs to, or None (transparent).

    The block is the hexagon (16,0) (32,8) (32,24) (16,32) (0,24) (0,8): a top
    rhombus down to y = 16 - |dx|/2, then the left and right faces down to
    y = 32 - |dx|/2, where dx is the distance from the centre column.
    """
    px, py = x + 0.5, y + 0.5
    adx = abs(px - 16)
    if py < adx / 2 or py > 32 - adx / 2:
        return None
    if py <= 16 - adx / 2:
        return "top"
    return "left" if px < 16 else "right"


def pixels():
    """The 32x32 block as rows of RGBA tuples."""
    grid = []
    for y in range(N):
        row = []
        for x in range(N):
            f = face_at(x, y)
            if f is None:
                row.append((0, 0, 0, 0))
                continue
            tx, ty = x // 2, y // 2
            v = noise(tx, ty, 1 if f == "top" else 2)
            if f == "top":
                c = pick(GRASS_TOP, v)
            else:
                # Depth below the face's top edge, in texels; grass hangs over
                # the dirt with a ragged edge.
                dx = abs(x + 0.5 - 16)
                edge = 8 + (16 - dx) / 2
                depth = (y + 0.5 - edge) / 2
                fringe = 1.5 + (2 if noise(tx, 0, 3) > 0.55 else 0) + (1 if noise(tx, 1, 4) > 0.8 else 0)
                c = pick(GRASS_SIDE, v) if depth < fringe else pick(DIRT, v)
            c = shade(c, SHADE[f])
            # A darker 1px rim on the outer silhouette and the two front edges reads better at 16px.
            if f != "top" and abs(x + 0.5 - 16) < 1:
                c = shade(c, 0.8)
            row.append(c + (255,))
        grid.append(row)
    return grid


def outline(grid):
    """Add a 1px dark outline around the silhouette (inside the 32 grid)."""
    out = [list(r) for r in grid]
    for y in range(N):
        for x in range(N):
            if grid[y][x][3]:
                continue
            near = [(x + a, y + b) for a, b in ((1, 0), (-1, 0), (0, 1), (0, -1))]
            if any(0 <= i < N and 0 <= j < N and grid[j][i][3] for i, j in near):
                out[y][x] = (0x24, 0x1a, 0x10, 255)
    return out


def png(grid, scale=1, bg=None, pad=0):
    size = len(grid) * scale + 2 * pad
    rows = []
    for Y in range(size):
        row = bytearray([0])
        for X in range(size):
            gx, gy = (X - pad) // scale, (Y - pad) // scale
            c = grid[gy][gx] if 0 <= X - pad < len(grid) * scale and 0 <= Y - pad < len(grid) * scale else (0, 0, 0, 0)
            if bg and c[3] == 0:
                c = bg + (255,)
            row += bytes(c)
        rows.append(bytes(row))

    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", size, size, 8, 6, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(b"".join(rows), 9)) + chunk(b"IEND", b""))


def svg(grid, dot=False):
    """Pixel-exact SVG: one rect per horizontal run of equal colour. No script, no style."""
    parts = []
    for y, row in enumerate(grid):
        x = 0
        while x < N:
            c = row[x]
            run = 1
            while x + run < N and row[x + run] == c:
                run += 1
            if c[3]:
                parts.append(f'<rect x="{x}" y="{y}" width="{run}" height="1" fill="#{c[0]:02x}{c[1]:02x}{c[2]:02x}"/>')
            x += run
    if dot:
        parts.append('<circle cx="27" cy="27" r="4.5" fill="#{:02x}{:02x}{:02x}" stroke="#{:02x}{:02x}{:02x}" '
                     'stroke-width="1.5"/>'.format(*DOT[0], *DOT[1]))
    return ('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 32 32" width="32" height="32" '
            'shape-rendering="crispEdges">' + "".join(parts) + "</svg>\n")


def build(out):
    grid = outline(pixels())
    files = {
        "favicon.svg": svg(grid).encode(),
        "favicon-online.svg": svg(grid, dot=True).encode(),
        "favicon-32.png": png(grid),
        "apple-touch-icon.png": png(grid, scale=5, bg=SKY, pad=10),
    }
    for name, data in files.items():
        with open(os.path.join(out, name), "wb") as f:
            f.write(data)
    return files


if __name__ == "__main__":
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    build(sys.argv[1] if len(sys.argv) > 1 else os.path.join(here, "functions", "static"))
