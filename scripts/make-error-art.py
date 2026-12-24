#!/usr/bin/env python3
"""Draw the puzzled dog for the error pages (404, 405, 500): functions/static/dog-puzzled.svg.

Original pixel art made here from code, in the colours of the page's own dog (character.js,
DOGC): no textures, no third-party images. The picture is the grid below, one letter per
pixel; the file is plain <rect>s, so it is inert (tests/test_errors.py checks that, and that
the committed file matches this script). Standard library only.

    python3 scripts/make-error-art.py            # write the file
    python3 scripts/make-error-art.py --check    # fail if the committed file is out of date
"""

import os
import sys

OUT = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "functions", "static", "dog-puzzled.svg")

COLOURS = {
    "t": "#c98a45",  # tan coat
    "T": "#a86c32",  # coat, shaded
    "e": "#6e4420",  # ears
    "k": "#1b1410",  # eyes
    "w": "#f3ede2",  # muzzle, chest, paws
    "W": "#d9d1c3",  # white, shaded
    "n": "#2b1b14",  # nose
    "r": "#c8302c",  # collar
    "g": "#f2c94c",  # tag, and the question mark
}

# Sitting, seen from the front, in the proportions of the page's own beagle (character.js): a
# big round head with drooping ears, a small body, short legs, a short tail with a white tip.
# "." is see-through. The picture is put together from parts, each (x, y, rows); the head's
# rows step sideways towards the top, which tips it to one side: that is the "puzzled".
HEAD = (2, 3, [
    (2, "....tttttttt...."),
    (2, "...tttttttttt..."),
    (2, "..tttttwwttttt.."),
    (1, ".eetttttwwttttee"),
    (1, "eeetwkttwwtwktee"),
    (1, "eeetkkttwwtkktee"),
    (0, "eeettwwwwwwtteee"),
    (0, "ee.ttwwnnwwtt.ee"),
    (0, "e..ttwWwwWwtt..e"),
    (0, "....ttwwwwtt...."),
])
BODY = (5, 13, [
    ".rrrrrrrr.....",
    "ttrrggrrtt....",
    "ttwwggwwtt..w.",
    "tTwwwwwwTt..t.",
    "tTwwttwwTt.tt.",
    "TTwwttwwTTtt..",
    "TwwwttwwwT....",
])
MARK = (19, 0, [
    ".ggg.",
    "g...g",
    "....g",
    "...g.",
    "..g..",
    ".....",
    "..g..",
])
WIDTH, HEIGHT = 24, 20


def rows():
    grid = [["."] * WIDTH for _ in range(HEIGHT)]

    def put(x, y, line):
        for i, ch in enumerate(line):
            if ch != ".":
                grid[y][x + i] = ch
    x, y, lines = BODY
    for j, line in enumerate(lines):
        put(x, y + j, line)
    x, y, lines = HEAD
    for j, (shift, line) in enumerate(lines):
        put(x + shift, y + j, line)
    x, y, lines = MARK
    for j, line in enumerate(lines):
        put(x, y + j, line)
    return ["".join(r) for r in grid], WIDTH


def svg():
    grid, width = rows()
    out = [f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width} {len(grid)}" shape-rendering="crispEdges">']
    for y, line in enumerate(grid):
        x = 0
        while x < width:
            ch = line[x]
            run = 1
            while x + run < width and line[x + run] == ch:
                run += 1
            if ch != ".":
                out.append(f'<rect x="{x}" y="{y}" width="{run}" height="1" fill="{COLOURS[ch]}"/>')
            x += run
    out.append("</svg>")
    return "\n".join(out) + "\n"


def main(argv):
    text = svg()
    if "--check" in argv:
        with open(OUT, encoding="utf-8") as f:
            if f.read() != text:
                print("functions/static/dog-puzzled.svg is out of date: run scripts/make-error-art.py", file=sys.stderr)
                return 1
        return 0
    with open(OUT, "w", encoding="utf-8") as f:
        f.write(text)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
