#!/usr/bin/env python3
"""A local preview of the start page, for clicking through a change before it merges.

    python3 scripts/preview.py            # then open http://localhost:8802/_preview

It serves the real page (functions/main.py and functions/static) with everything behind it
faked by the test helpers (tests/helpers.py): no Google module, no credentials, no network, no
real world, names or data. It listens on localhost only.

Direct links (role and state chosen, key included):
    http://localhost:8802/_preview?role=owner&state=on&go=1      (role: friend, moderator, owner;
                                                                  state: off, on, resting)

http://localhost:8802/_preview is a small control page: pick who you are (friend, moderator,
owner) and what the server is doing (off, on, resting = stopped by itself while the VM draws
the map), then open the page. The choice is kept by this process, not by the browser, so a
reload shows it. Pressing START SERVER while "off" turns the fake server "on" a few seconds
later.

The world map is made up here (a few flat-colour tiles, a spawn, two portals, two beds), or
comes from a folder that scripts/mc-map/mc-map.py rendered:  --map DIR
"""
import argparse
import html
import http.server
import json
import os
import struct
import sys
import time
import urllib.parse
import zlib

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "tests"))
import helpers  # noqa: E402  (the same fakes the unit tests use)

ROLES = ("friend", "moderator", "owner")
STATES = ("off", "on", "resting")
TITLE = "Our Server"      # the lettering on the title screen (a world's title); invented
PLAYERS = [{"name": "OwnerName", "dim": "over", "x": 40, "y": 70, "z": -60},
           {"name": "Friend_1", "dim": "nether", "x": 20, "y": 60, "z": 30}]


def _png(colour_at):
    """A 512x512 RGBA tile of 16x16-block squares; colour_at(i, j) -> (r, g, b, a) for square i, j."""
    rows = []
    for j in range(32):
        row = b"\x00" + b"".join(bytes(colour_at(i, j)) * 16 for i in range(32))
        rows.append(row * 16)

    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", 512, 512, 8, 6, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(b"".join(rows), 6)) + chunk(b"IEND", b""))


def invented_map():
    """{object name under maptiles/<world>/: bytes}: a made-up map, enough to try every control."""
    def land(tx, tz, dim):
        def colour(i, j):
            x, z = tx * 32 + i, tz * 32 + j
            h = (x * 73856093 ^ z * 19349663 ^ (x // 5) * 83492791 ^ (z // 7) * 2654435761) & 0xFFFF
            if dim == "nether":
                return (217, 112, 42, 255) if h % 9 == 0 else (110 - h % 12, 42, 42, 255)
            if dim == "end":
                return (219, 222, 158, 255) if x * x + z * z < 500 else (0, 0, 0, 0)
            if (x - 6) ** 2 + (z + 9) ** 2 < 60 or h % 31 == 0:
                return (52, 84, 171, 255)
            if x * x + z * z > 2300:
                return (0, 0, 0, 0)                  # not explored: nothing drawn
            return (95 + h % 22, 150 + h % 25, 62, 255)
        return _png(colour)
    files, index = {}, {}
    for dim in ("over", "nether", "end"):
        index[dim] = {"at": int(time.time()) - 7200, "tiles": {str(lv): {} for lv in range(4)}}
        for tx in (-1, 0):
            for tz in (-1, 0):
                data = land(tx, tz, dim)
                files[f"{dim}/0/{tx}_{tz}.png"] = data
                index[dim]["tiles"]["0"][f"{tx}_{tz}"] = zlib.crc32(data)
    files["map.json"] = json.dumps({"v": 1, "at": int(time.time()) - 7200, "left": 0, "dims": index}).encode()
    files["markers.json"] = json.dumps({
        "v": 1, "at": int(time.time()) - 7200, "spawn": {"x": 8, "y": 64, "z": -24},
        "over": {"portals": [[100, 64, 200], [-300, 70, 40]], "beds": [[104, 64, 201], [-60, 66, 90]]},
        "nether": {"portals": [[12, 41, 25]], "beds": []}, "end": {"portals": [], "beds": []}}).encode()
    return files


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--port", type=int, default=8802)
    ap.add_argument("--map", metavar="DIR", help="a folder rendered by scripts/mc-map/mc-map.py (default: an invented map)")
    opt = ap.parse_args()
    hosts = [f"localhost:{opt.port}", f"127.0.0.1:{opt.port}"]
    page = helpers.load_main(EXPORT_BUCKET="preview-exports", PAGE_SA="page@preview.invalid",
                             MODERATOR_EMAILS=helpers.MOD_EMAIL, PAGE_HOSTS=",".join(hosts),
                             SHOW_POSITIONS_TO_FRIENDS=os.environ.get("SHOW_POSITIONS_TO_FRIENDS", "false"))
    page.time.sleep = time.sleep
    fake = helpers.FakeCompute(page, status="TERMINATED")
    page._api = fake
    cfg, _ = page.load_config(fake.inst)                   # give the one world a neutral title
    cfg["worlds"] = dict(cfg.get("worlds") or {}, world=dict((cfg.get("worlds") or {}).get("world") or {}, title=TITLE))
    page.save_config(fake.inst, cfg)
    invented = None if opt.map else invented_map()
    view = {"role": "friend", "state": "on", "started": 0.0}

    def bucket(name, limit):
        rel = name[len("maptiles/world/"):] if name.startswith("maptiles/world/") else None
        if rel is None or ".." in rel:
            return None
        if invented is not None:
            return invented.get(rel)
        try:
            with open(os.path.join(opt.map, rel), "rb") as f:
                return f.read(limit + 1)
        except OSError:
            return None
    page._gcs_bytes = bucket

    def settle():
        """Make the fake VM match the chosen state (and finish a start that was asked for)."""
        now = int(time.time())
        if fake.inst["status"] in ("PROVISIONING", "STAGING") and view["state"] == "off":
            view["started"] = view["started"] or time.time()
            if time.time() - view["started"] > 6:
                view.update(state="on", started=0.0)
        if view["state"] == "off":
            if fake.inst["status"] not in ("PROVISIONING", "STAGING"):
                fake.inst["status"] = "TERMINATED"
            fake.guest = None
            return
        fake.inst["status"] = "RUNNING"
        fake.inst["lastStartTimestamp"] = "2024-01-01T00:00:00+00:00"
        resting = view["state"] == "resting"
        fake.guest = {"v": 1, "at": now, "world": "world", "phase": {"name": "idle", "at": now}, "down": resting,
                      "map": {"state": "drawing", "at": now} if resting else None}

    def control():
        def row(kind, values):
            return " ".join(f'<a href="/_preview?{kind}={v}">{"<b>[" + v + "]</b>" if view[kind] == v else v}</a>' for v in values)

        def direct():
            return "".join(f"<li>{r}: " + " ".join(f'<a href="/_preview?role={r}&state={s}&go=1">{s}</a>' for s in STATES) + "</li>" for r in ROLES)
        return ("<!DOCTYPE html><meta charset=utf-8><title>Preview</title><body style='font:16px/1.8 sans-serif;margin:2em'>"
                "<h1>Local preview</h1><p>Everything behind the page is fake. Nothing leaves this computer.</p>"
                f"<p>Who you are: {row('role', ROLES)}</p><p>The server is: {row('state', STATES)}</p>"
                f"<p><a href='/#k={html.escape(helpers.PAGE_KEY)}'><b>Open the page</b></a> (reload it after changing a choice)</p>"
                f"<p>Or straight to the page as:</p><ul>{direct()}</ul>"
                "<p>The page needs its key: use these links, not the bare address.</p>"
                "<p>off: the VM is stopped (START SERVER works and turns it on after a few seconds).<br>"
                "on: running, two invented players online.<br>"
                "resting: the server stopped by itself and the VM is drawing the map.</p></body>").encode()

    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def go(self):
            url = urllib.parse.urlsplit(self.path)
            args = dict(urllib.parse.parse_qsl(url.query))
            if url.path == "/_preview":
                if args.get("role") in ROLES:
                    view["role"] = args["role"]
                if args.get("state") in STATES:
                    view.update(state=args["state"], started=0.0)
                    fake.inst["status"] = "TERMINATED"
                    page._guest_cache[0] = 0.0     # the page reads the fake VM's report again at once
                seen = {"Set-Cookie": "mcpreview=1; Path=/; SameSite=Lax", "Cache-Control": "no-store"}
                body, code, headers = control(), 200, {"Content-Type": "text/html; charset=utf-8", **seen}
                if "go" in args:      # straight to the page, key included (the key is only ever in the fragment)
                    body, code, headers = b"", 302, {"Location": "/#k=" + helpers.PAGE_KEY, **seen}
            elif url.path == "/" and "mcpreview=1" not in self.headers.get("Cookie", ""):
                # A browser that hasn't seen the control page yet: the bare address has no key in it
                # (the page would say NO KEY), so start there. Its links carry the key.
                body, code, headers = b"", 302, {"Location": "/_preview", "Cache-Control": "no-store"}
            else:
                settle()
                raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                email = {"owner": helpers.OWNER_EMAIL, "moderator": helpers.MOD_EMAIL}.get(view["role"])
                req = helpers.FakeRequest(self.command, url.path, raw=raw, headers=dict(self.headers.items()), args=args,
                                          gtoken=helpers.id_token(email=email) if email else None,
                                          host=self.headers.get("Host", hosts[0]))
                out = page.page(req)
                body, code, headers = (tuple(out) + (200, {}))[:3] if isinstance(out, tuple) else (out, 200, {})
                if url.path == "/api/status" and code == 200 and view["state"] == "on":
                    # No Minecraft server answers here: say what a running one would.
                    j = json.loads(body)
                    j.update(status="RUNNING", ready=True, online=2, max=10, online_players=[p["name"] for p in PLAYERS])
                    if "map.positions" in j.get("can", []):
                        j["positions"] = PLAYERS
                    body = json.dumps(j)
            body = body.encode() if isinstance(body, str) else body
            self.send_response(code)
            for k, v in (headers or {}).items():
                self.send_header(k, v)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)
        do_GET = do_POST = do_HEAD = go

    print(f"Preview: http://localhost:{opt.port}/_preview   (Ctrl-C stops it)", flush=True)
    http.server.ThreadingHTTPServer(("127.0.0.1", opt.port), Handler).serve_forever()


if __name__ == "__main__":
    main()
