#!/usr/bin/env python3
"""Local preview server for the v2 prototype. Nothing here is deployed.

Serves dist/index.html and /api/skin, always through the real handler (functions/skin.py).

Default: a MOCK upstream. No request leaves this machine; the "Mojang" answers (in Mojang's real
format) and the skins below are made up and painted in code.

    python3 build.py && python3 dev_server.py [port]

Demo names: BlockFan_42 (frog), pixel_pal (robot), RetroRita (old 64x32 format),
Lefty_Lou (different left and right sides), MossyMiner (on the list, no skin of
their own). Any other name gets the same generic "not found".

Your real skin: REAL_SKINS=1 uses the real upstream (api.mojang.com, sessionserver.mojang.com,
textures.minecraft.net), exactly as production would, and only for the names in ALLOW:

    python3 build.py && REAL_SKINS=1 ALLOW=YourName,AFriend python3 dev_server.py

Then open the page, SCENE..., type your username under YOUR CHARACTER and press USE (or add
?me=YourName to the address). Skins are held in memory only; nothing is written to disk.
"""
import base64, json, os, struct, sys, zlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "..", "functions"))
import skin  # noqa: E402


class Canvas:
    def __init__(self, h):
        self.h, self.px, self.seed = h, bytearray(64 * h * 4), 7

    def rnd(self):
        self.seed = (self.seed * 1103515245 + 12345) & 0x7FFFFFFF
        return self.seed / 0x7FFFFFFF

    def face(self, x, y, w, h, col, noise=0.06):
        for j in range(h):
            for i in range(w):
                if 0 <= y + j < self.h:
                    f = 1 - noise + self.rnd() * noise * 2
                    o = ((y + j) * 64 + x + i) * 4
                    self.px[o:o + 4] = bytes(max(0, min(255, round(c * f))) for c in col) + b"\xff"

    def box(self, x, y, w, h, d, col, top=None):   # cuboid net: top, bottom / right, front, left, back
        s = lambda c, f: tuple(v * f for v in c)
        self.face(x + d, y, w, d, top or col); self.face(x + d + w, y, w, d, s(col, .8))
        self.face(x, y + d, d, h, s(col, .92)); self.face(x + d, y + d, w, h, col)
        self.face(x + d + w, y + d, d, h, s(col, .92)); self.face(x + d + w + d, y + d, w, h, s(col, .85))

    def png(self):
        raw = b"".join(b"\x00" + bytes(self.px[r * 256:(r + 1) * 256]) for r in range(self.h))
        chunk = lambda t, d: struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d))
        return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", 64, self.h, 8, 6, 0, 0, 0))
                + chunk(b"IDAT", zlib.compress(raw, 9)) + chunk(b"IEND", b""))


def base(h, head, top, body, arm, leg, arm2=None, leg2=None):
    c = Canvas(h)
    c.box(0, 0, 8, 8, 8, head, top); c.box(16, 16, 8, 12, 4, body); c.box(40, 16, 4, 12, 4, arm); c.box(0, 16, 4, 12, 4, leg)
    if h == 64:
        c.box(32, 48, 4, 12, 4, arm2 or arm); c.box(16, 48, 4, 12, 4, leg2 or leg)
    return c


def frog():
    c = base(64, (88, 168, 72), (88, 168, 72), (232, 188, 52), (232, 188, 52), (60, 110, 70))
    for x, y in ((9, 9), (13, 9)):                         # big eyes, on the front face only
        c.face(x, y, 2, 2, (250, 250, 250), 0); c.face(x + (1 if x in (13, 5) else 0), y + 1, 1, 1, (21, 21, 21), 0)
    c.face(10, 13, 4, 1, (62, 122, 50), 0)
    for x in range(32, 64):                                 # striped beanie on the hat layer
        for y in range(8, 11):
            c.face(x, y, 1, 1, (200, 50, 58) if (y + x // 2) % 2 else (242, 242, 242), 0)
    c.face(40, 0, 8, 8, (200, 50, 58))
    for x, y in ((0, 29), (16, 61)): c.face(x, y, 16, 3, (92, 62, 40))
    for x, y in ((40, 29), (32, 61)): c.face(x, y, 16, 3, (88, 168, 72))
    return c.png()


def robot():
    c = base(64, (150, 156, 166), (170, 176, 186), (214, 120, 48), (130, 136, 146), (96, 70, 120))
    for x in (9, 1, 17): c.face(x, 10, 6, 2, (90, 230, 210), 0)
    c.face(10, 13, 4, 1, (85, 85, 85), 0); c.face(20, 22, 8, 4, (60, 64, 72)); c.face(22, 23, 1, 1, (240, 80, 60), 0)
    return c.png()


def retro():   # the old 64x32 format: no left-limb area, hat layer present
    c = base(32, (236, 188, 150), (120, 60, 140), (70, 110, 190), (70, 110, 190), (60, 60, 70))
    c.face(10, 11, 1, 1, (30, 30, 60), 0); c.face(13, 11, 1, 1, (30, 30, 60), 0)
    for x in range(32, 64): c.face(x, 8, 1, 3, (120, 60, 140))
    c.face(40, 0, 8, 8, (120, 60, 140))
    return c.png()


def lefty():   # right side red, left side blue: proves each side is drawn from its own part of the skin
    red, blue = (200, 60, 50), (50, 90, 200)
    c = base(64, (228, 180, 140), (90, 60, 40), (240, 240, 240), red, red, blue, blue)
    c.face(16, 20, 4, 12, red); c.face(28, 20, 4, 12, blue)
    c.face(0, 8, 8, 8, (228, 180, 140)); c.face(5, 11, 2, 1, red, 0)        # right side of the head: red mark
    c.face(16, 8, 8, 8, (228, 180, 140)); c.face(17, 11, 2, 1, blue, 0)     # left side: blue mark
    c.face(9, 11, 2, 1, (30, 30, 30), 0); c.face(13, 11, 2, 1, (30, 30, 30), 0)
    return c.png()


SKINS = {"blockfan_42": frog(), "pixel_pal": robot(), "retrorita": retro(), "lefty_lou": lefty(), "mossyminer": None}
ALLOWLIST = ["BlockFan_42", "pixel_pal", "RetroRita", "Lefty_Lou", "MossyMiner", "NotARealAccount_1"]
IDS = {n: f"{i + 1:032x}" for i, n in enumerate(SKINS)}


def fake_fetch(url, timeout, max_bytes):
    """Stands in for Mojang: answers in Mojang's format from the tables above; never touches the network."""
    pretty = lambda o: json.dumps(o, indent=2, separators=(",", " : ")).encode()
    u = urlparse(url)
    if u.hostname == "api.mojang.com":
        name = u.path.rsplit("/", 1)[1].lower()
        if name not in IDS:
            return 404, pretty({"path": u.path, "errorMessage": "Couldn't find any profile with name " + name})
        return 200, pretty({"id": IDS[name], "name": next(n for n in ALLOWLIST if n.lower() == name)})
    if u.hostname == "sessionserver.mojang.com":
        name = next(n for n, i in IDS.items() if i == u.path.rsplit("/", 1)[1])
        tex = {"timestamp": 1700000000000, "profileId": IDS[name], "profileName": name,
               "textures": {"SKIN": {"url": "http://textures.minecraft.net/texture/" + IDS[name] * 2}} if SKINS[name] else {}}
        return 200, pretty({"id": IDS[name], "name": name, "properties": [{"name": "textures", "value": base64.b64encode(pretty(tex)).decode()}], "profileActions": []})
    if u.hostname == "textures.minecraft.net" and u.scheme == "https":
        name = next(n for n, i in IDS.items() if i * 2 == u.path.rsplit("/", 1)[1])
        return 200, SKINS[name]
    return 599, b""


REAL = bool(os.environ.get("REAL_SKINS"))
if REAL:   # the real upstream, still only for the names given
    ALLOWLIST = [n for n in os.environ.get("ALLOW", "").replace(" ", "").split(",") if n]


ASKED = []   # mock mode only: the names the page asked about, so tests can check it asks for nothing else


class Handler(BaseHTTPRequestHandler):
    def reply(self, status, headers, body):
        self.send_response(status)
        for k, v in headers.items():
            self.send_header(k, str(v))
        if "Content-Length" not in headers:
            self.send_header("Content-Length", str(len(body)))
        self.end_headers(); self.wfile.write(body)

    def do_GET(self):
        u = urlparse(self.path)
        if u.path in ("/", "/index.html"):
            self.reply(200, {"Content-Type": "text/html; charset=utf-8", "Cache-Control": "no-store"}, open(os.path.join(HERE, "dist", "index.html"), "rb").read())
        elif u.path == "/__asked" and not REAL:
            self.reply(200, {"Content-Type": "application/json", "Cache-Control": "no-store"}, json.dumps(ASKED).encode())
        else:
            self.reply(404, {"Content-Type": "text/plain"}, b"not found\n")

    def do_POST(self):   # the same shape as the live route: POST /api/skin {"name": ...}
        n = int(self.headers.get("Content-Length") or 0)
        if urlparse(self.path).path != "/api/skin" or n > 4096:
            return self.reply(404, {"Content-Type": "text/plain"}, b"not found\n")
        try:
            name = json.loads(self.rfile.read(n) or b"{}").get("name")
        except (ValueError, AttributeError):
            return self.reply(400, {"Content-Type": "text/plain"}, b"bad request\n")
        if not REAL:
            ASKED.append(name)
        self.reply(*skin.handle_skin(name, self.client_address[0], ALLOWLIST, fetch=None if REAL else fake_fetch))

    def log_message(self, *a):
        pass


if __name__ == "__main__":
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 8765
    if os.environ.get("MOCK_FAST"):
        skin.IP_RATE_PER_MIN = 100000   # test runs fire many requests from one address
    if REAL and not ALLOWLIST:
        sys.exit("REAL_SKINS=1 needs ALLOW=Name1,Name2 (the usernames whose skins may be fetched)")
    print(f"http://127.0.0.1:{port}/  (" + ("REAL skins from Mojang for: " + ", ".join(ALLOWLIST) if REAL else "mock /api/skin, nothing leaves this machine") + ")")
    ThreadingHTTPServer(("127.0.0.1", port), Handler).serve_forever()
