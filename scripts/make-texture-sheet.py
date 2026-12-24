#!/usr/bin/env python3
"""Pack the block textures into one image, functions/static/textures/sheet.png.

The page then needs one request for its scene textures instead of nineteen.
The tiles are copied pixel for pixel (Pixel Perfection by XSSheep, CC BY-SA 4.0:
see functions/static/textures/CREDITS.md); nothing is redrawn. Standard library
only, and the output is byte-for-byte reproducible (tests/test_static.py).

Layout, 16 px tiles: TILES in order, 16 per row, then the 16 water frames as
the last row. scene.js has the same TILES list.

    python3 scripts/make-texture-sheet.py
"""
import os
import struct
import sys
import zlib

TS, COLS = 16, 16
TILES = ["grass_block_side", "grass_block_snow", "dirt", "stone", "coal_ore", "iron_ore", "oak_log", "oak_leaves",
         "sand", "farmland", "grass", "dandelion", "poppy", "oxeye_daisy", "wheat_stage5", "wheat_stage6",
         "wheat_stage7", "oak_planks"]
STRIP, FRAMES = "water_still", 16
HERE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "functions", "static", "textures")


def decode(data):
    """A PNG as (width, height, rows of RGBA bytearrays). Non-interlaced; palette, RGB or RGBA."""
    assert data[:8] == b"\x89PNG\r\n\x1a\n"
    pos, idat, plte, trns, ihdr = 8, b"", b"", None, None
    while pos < len(data):
        (n,) = struct.unpack(">I", data[pos:pos + 4])
        kind, body = data[pos + 4:pos + 8], data[pos + 8:pos + 8 + n]
        if kind == b"IHDR":
            ihdr = struct.unpack(">IIBBBBB", body)
        elif kind == b"PLTE":
            plte = body
        elif kind == b"tRNS":
            trns = body
        elif kind == b"IDAT":
            idat += body
        pos += 12 + n
    w, h, depth, ctype, _, _, interlace = ihdr
    assert interlace == 0 and ctype in (2, 3, 6) and (ctype == 3 or depth == 8), (ctype, depth)
    channels = {2: 3, 3: 1, 6: 4}[ctype]
    bpp = max(1, channels * depth // 8)
    stride = (w * channels * depth + 7) // 8
    raw, prev, rows = zlib.decompress(idat), bytearray(stride), []
    for y in range(h):
        f, line = raw[y * (stride + 1)], bytearray(raw[y * (stride + 1) + 1:(y + 1) * (stride + 1)])
        for x in range(stride):
            a = line[x - bpp] if x >= bpp else 0
            b, c = prev[x], (prev[x - bpp] if x >= bpp else 0)
            if f == 1:
                line[x] = (line[x] + a) & 255
            elif f == 2:
                line[x] = (line[x] + b) & 255
            elif f == 3:
                line[x] = (line[x] + ((a + b) >> 1)) & 255
            elif f == 4:
                p = a + b - c
                pa, pb, pc = abs(p - a), abs(p - b), abs(p - c)
                line[x] = (line[x] + (a if pa <= pb and pa <= pc else b if pb <= pc else c)) & 255
        prev = line
        out = bytearray()
        for x in range(w):
            if ctype == 3:
                i = (line[x * depth // 8] >> (8 - depth - (x * depth) % 8)) & ((1 << depth) - 1)
                out += plte[i * 3:i * 3 + 3] + bytes([trns[i] if trns and i < len(trns) else 255])
            elif ctype == 2:
                px = line[x * 3:x * 3 + 3]
                out += px + bytes([0 if trns and px == bytes(trns[1::2]) else 255])
            else:
                out += line[x * 4:x * 4 + 4]
        rows.append(out)
    return w, h, rows


def encode(w, rows):
    def chunk(kind, body):
        return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body))
    raw = b"".join(b"\x00" + bytes(r) for r in rows)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, len(rows), 8, 6, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw, 9)) + chunk(b"IEND", b""))


def build(src=HERE):
    def load(name):
        with open(os.path.join(src, name + ".png"), "rb") as f:
            return decode(f.read())
    tile_rows = -(-len(TILES) // COLS)
    rows = [bytearray(COLS * TS * 4) for _ in range((tile_rows + 1) * TS)]

    def put(tile, col, row):
        for y in range(TS):
            rows[row * TS + y][col * TS * 4:(col + 1) * TS * 4] = tile[y]
    for i, name in enumerate(TILES):
        w, h, px = load(name)
        assert (w, h) == (TS, TS), name
        put(px, i % COLS, i // COLS)
    w, h, px = load(STRIP)
    assert w == TS and h >= FRAMES * TS, STRIP
    for i in range(FRAMES):
        put(px[i * TS:(i + 1) * TS], i, tile_rows)
    return encode(COLS * TS, rows)


if __name__ == "__main__":
    out = os.path.join(HERE, "sheet.png")
    with open(out, "wb") as f:
        f.write(build())
    print("wrote", os.path.normpath(out), file=sys.stderr)
