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
    "s": "#2a2420",  # saddle
}

# Sitting, seen from the front, head tipped to one side (one ear up, one down), a question
# mark over it. "." is see-through.
ART = """
................gggg..
...............gg..gg.
...........ee......gg.
...tttttttteee....gg..
..ettttttttttee..gg...
.eetttttttttte...gg...
.eetkkttttkktt........
eeetkkttttkktt...gg...
ee.ttwwwwwwtTt...gg...
e..ttwwnnwwtT.........
...TtwwwwwwTT.........
....rrrrrrrr..........
...ttrrggrrtt.........
..tttwwggwwttt........
..ttswwwwwwstt........
..tsswwwwwwsst....tt..
..tsswwwwwwsst...tt...
..ttwwWttWwwtt..tt....
..twwwWttWwwwtttt.....
..wwwwW..Wwwww........
"""


def rows():
    lines = [line for line in ART.strip("\n").split("\n")]
    width = max(len(line) for line in lines)
    return [line.ljust(width, ".") for line in lines], width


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
