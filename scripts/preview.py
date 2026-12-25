#!/usr/bin/env python3
"""Click through the page on this machine, with the cloud faked.

    python3 scripts/preview.py [port]      (default 8803)
    open http://localhost:8803/__preview   (the switches: who you are, what the server is doing)

It serves the real page (functions/main.py and functions/static) the way the unit tests do
(tests/helpers.py): every Google call is stubbed, the settings live in memory, and a small
pretend VM starts, makes queued worlds and zips when asked. Nothing leaves this machine, there
are no secrets and no real data: the page key is the tests' "friend-token" and the accounts are
example.com addresses. It listens on localhost only. The static files are read once: restart it
after editing them.

What is faked, and how it differs from the real thing:
  - who you are: picked on /__preview (friend, moderator, owner), not by Google sign-in;
  - the VM: START takes about 8 seconds, then Minecraft "answers"; STOP takes about 5;
  - a .zip download ends at a storage.googleapis.com link that doesn't exist;
  - backups: a fixed list; BACK UP NOW and RESTORE answer "ok" and change nothing.
"""
import html
import json
import os
import sys
import threading
import time
from datetime import datetime, timezone
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "tests"))
sys.path.insert(0, os.path.join(ROOT, "design", "v2-character"))
import helpers  # noqa: E402
from helpers import FakeCompute, FakeRequest, id_token, load_main  # noqa: E402
import dev_server  # noqa: E402  (made-up skins and a fake Mojang)

PORT = int(sys.argv[1]) if len(sys.argv) > 1 else 8803
KEY = helpers.PAGE_KEY
START_SECONDS, STOP_SECONDS, ZIP_SECONDS = 8, 5, 6

MOD2 = "mod2@example.com"
main = load_main(MODERATOR_EMAILS=helpers.MOD_EMAIL + "," + MOD2, OWNER_MINECRAFT_NAME="OwnerName",
                 BACKUP_URL="http://backup.invalid", EXPORT_BUCKET="preview", PAGE_SA="preview@example.iam.gserviceaccount.com",
                 PAGE_HOSTS=f"localhost:{PORT},127.0.0.1:{PORT}")
main.skin._default_fetch = dev_server.fake_fetch
main.skin.IP_RATE_PER_MIN = main.skin.IP_LOOKUPS_PER_MIN = 100000
main.dns_tick = lambda target: None
main.kick_backup = lambda: None
main.mojang_lookup = lambda name: None if name.lower().startswith("nobody") else name
main.sign_blob = lambda payload: b"preview"
main.START_COOLDOWN = 0

NOW = int(time.time())
W = {"seed": "", "mode": "survival", "difficulty": "hard", "level_type": "normal", "hardcore": False, "created": 0}
WORLDS = {"world": W, "creative-build": dict(W, mode="creative", difficulty="peaceful", seed="-4172144997902289642"),
          "hardcore-2026": dict(W, hardcore=True, seed="glacier", title="Ice Run")}
PLAYERS = [{"name": "OwnerName", "op": True}, {"name": "BlockFan_42", "op": False}, {"name": "pixel_pal", "op": False}]
BACKUPS = [{"name": "mc-world-20261224-090000-hourly", "at": NOW - 3600, "reason": "hourly", "world": "world", "mb": 2210, "live": True, "ready": True},
           {"name": "mc-world-20261223-231500-shutdown", "at": NOW - 40000, "reason": "shutdown", "world": "world", "mb": 2190, "live": False, "ready": True}]

S = {"who": "owner", "online": 0, "since": 0.0, "made": {"world": 1840, "creative-build": 312, "hardcore-2026": 96},
     "zip": None, "copied": False}   # copied: a folder "copied in by hand" takes the next new world's name
LOCK = threading.Lock()
fake = None


def reset(status="TERMINATED"):
    global fake
    items = [{"key": "mc-defaults", "value": json.dumps({"world": "world", "difficulty": "hard", "players": []})},
             {"key": "mc-config", "value": json.dumps({"v": 1, "rev": 1, "world": "world", "worlds": WORLDS, "players": PLAYERS, "delete": []})}]
    fake = FakeCompute(main, status=status, items=items)
    fake.inst["lastStopTimestamp"] = "2020-01-02T00:00:00+00:00"   # its last run ended long ago
    main._api = fake
    main._guest_cache[:] = [0.0, None]
    main._world_report[0] = None
    main._export_starts.clear()
    S.update(since=time.time(), zip=None, made={"world": 1840, "creative-build": 312, "hardcore-2026": 96})
    if status == "RUNNING":
        fake.inst["lastStartTimestamp"] = datetime.fromtimestamp(time.time() - 600, timezone.utc).isoformat()


def meta(key):
    return next((i["value"] for i in fake.inst["metadata"]["items"] if i["key"] == key), None)


def tick():
    """The pretend VM: one step, taken before every request."""
    st, now = fake.inst["status"], time.time()
    if st != S.get("was"):
        S.update(was=st, since=now)
        if st == "PROVISIONING":
            fake.inst["lastStartTimestamp"] = datetime.fromtimestamp(now, timezone.utc).isoformat()
    if st == "PROVISIONING" and now - S["since"] > START_SECONDS:
        fake.inst["status"] = "RUNNING"
    if st == "STOPPING" and now - S["since"] > STOP_SECONDS:
        fake.inst["status"] = "TERMINATED"
        fake.inst["lastStopTimestamp"] = datetime.fromtimestamp(now, timezone.utc).isoformat()
    if fake.inst["status"] != "RUNNING":
        fake.guest = None
        S["zip"] = None
        main._guest_cache[:] = [0.0, None]
        return
    # The agent: applies the settings (makes a new world's folder, unless one it didn't make is there),
    # removes deleted worlds, and runs a queued zip once.
    cfg = json.loads(meta("mc-config"))
    for n in cfg.get("delete", []):
        S["made"].pop(n, None)
    world, error = cfg["world"], ""
    if world not in S["made"]:
        if S["copied"] and cfg["worlds"][world].get("new"):
            S["made"][world] = -900          # somebody's folder: not the agent's
        else:
            S["made"][world] = 3
    if S["made"][world] < 0 and cfg["worlds"][world].get("new"):
        world, error = S.get("ran", "world"), "world_refused"
    S["ran"] = world
    exp = None
    try:
        req = json.loads(meta("mc-export") or "null")
    except ValueError:
        req = None
    if req and req.get("url"):
        if not S["zip"] or S["zip"][0] != req["id"]:
            S["zip"] = (req["id"], now)
        exp = {"id": req["id"], "state": "zipping" if now - S["zip"][1] < ZIP_SECONDS else "done"}
    fake.guest = {"v": 1, "at": int(now), "rev": cfg["rev"], "world": world, "phase": "error" if error else "idle", "error": error,
                  "worlds": [{"name": n, "mb": abs(mb), "played": NOW - 3600, "made": mb > 0} for n, mb in S["made"].items()],
                  "others": [], "disk": {"used_mb": 6100, "total_mb": 20000}, "export": exp}
    main._guest_cache[:] = [0.0, None]


main.ping_cached = lambda host, port: ({"online": S["online"], "max": 10, "version": "1.20.1"}
                                       if fake.inst["status"] == "RUNNING" and time.time() - S["since"] > 2 else None)
main.call_backup = lambda action, timeout=30, **args: ({"ok": True, "backups": BACKUPS, "restore": None} if action == "list"
                                                       else {"ok": True, "skipped": False, "name": BACKUPS[0]["name"]})

TOKENS = {"owner": lambda: id_token(), "moderator": lambda: id_token(email=helpers.MOD_EMAIL),
          "moderator2": lambda: id_token(email=MOD2)}


def switches():
    """The /__preview page: plain links, served only by this script."""
    def row(label, name, options):
        links = " ".join(f'<a href="/__preview?{name}={v}"{" class=on" if on else ""}>{html.escape(text)}</a>' for v, text, on in options)
        return f"<p><b>{label}</b> {links}</p>"
    st = fake.inst["status"]
    body = [
        "<h1>Preview switches</h1>",
        f'<p><a href="/#k={KEY}"><b>Open the page</b></a> (in this tab or another; the switches apply at its next status check, within 10 seconds, or on reload)</p>',
        row("I am:", "who", [(w, t, S["who"] == w) for w, t in (("friend", "friend"), ("moderator", "moderator"),
                                                                 ("moderator2", "a second moderator"), ("owner", "owner"))]),
        row("Server:", "server", [("off", "off", st == "TERMINATED"), ("on", "on (ready)", st == "RUNNING"), ("stopping", "stopping", st == "STOPPING")])
        + f"<p>now: {html.escape(st)}. START on the page takes about {START_SECONDS} s here.</p>",
        row("Players online:", "online", [(str(n), str(n), S["online"] == n) for n in (0, 2)]),
        row("Next new world's folder was copied in by hand:", "copied", [("0", "no", not S["copied"]), ("1", "yes (the server refuses it)", S["copied"])]),
        row("Budget stop:", "budget", [("0", "off", fake.inst["labels"].get("mc-budget-lock") != "true"), ("1", "on", fake.inst["labels"].get("mc-budget-lock") == "true")]),
        '<p><a href="/__preview?cold=1">The page function restarts</a> (it forgets what it kept in memory; the settings stay). '
        '<a href="/__preview?unseen=1">The VM ran and stopped with no page open</a> (server off; nobody saw what it did)</p>',
        '<p><a href="/__preview?reset=1">Reset everything</a> (settings back to three worlds, server off)</p>',
        "<p>Nothing here is real: no Google calls, no secrets, made-up names. Sign-in is replaced by the switch above.</p>",
    ]
    css = "body{font:15px/1.6 system-ui;max-width:46em;margin:2em auto;padding:0 1em}a{margin-right:.6em}a.on{font-weight:700;text-decoration:none;color:#000;background:#ffe9a8;padding:0 .3em}"
    return f"<!doctype html><meta charset=utf-8><title>Preview switches</title><style>{css}</style>" + "".join(body)


def flip(q):
    if "reset" in q:
        S.update(who="owner", online=0, copied=False)
        reset()
    if "cold" in q or "unseen" in q:
        main._world_report[0] = None
        main._dropped.clear()
        main._guest_cache[:] = [0.0, None]
    if "unseen" in q:
        fake.inst["status"] = "TERMINATED"
        fake.inst["lastStartTimestamp"] = datetime.fromtimestamp(time.time() + 1, timezone.utc).isoformat()
        fake.inst["lastStopTimestamp"] = datetime.fromtimestamp(time.time() + 2, timezone.utc).isoformat()
        S.update(was="TERMINATED", since=time.time())
    if q.get("who", [""])[0] in ("friend", "moderator", "moderator2", "owner"):
        S["who"] = q["who"][0]
    if "server" in q:
        v = q["server"][0]
        if v == "off":
            if fake.inst["status"] != "TERMINATED":
                fake.inst["lastStopTimestamp"] = datetime.fromtimestamp(time.time(), timezone.utc).isoformat()
            fake.inst["status"] = "TERMINATED"
        elif v == "stopping":
            fake.inst["status"] = "STOPPING"
            S.update(was="STOPPING", since=time.time() + 3600)   # stays stopping until switched
        elif v == "on":
            fake.inst["status"] = "RUNNING"
            fake.inst["lastStartTimestamp"] = datetime.fromtimestamp(time.time() - 600, timezone.utc).isoformat()
            S.update(was="RUNNING", since=time.time() - 600)
    if "online" in q:
        S["online"] = 2 if q["online"][0] == "2" else 0
    if "copied" in q:
        S["copied"] = q["copied"][0] == "1"
    if "budget" in q:
        if q["budget"][0] == "1":
            fake.inst["labels"]["mc-budget-lock"] = "true"
        else:
            fake.inst["labels"].pop("mc-budget-lock", None)


class Handler(BaseHTTPRequestHandler):
    def send(self, status, body, headers):
        body = body.encode() if isinstance(body, str) else body
        self.send_response(status)
        for k, v in headers:
            if k.lower() != "content-length":
                self.send_header(k, str(v))
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def answer(self, method):
        n = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(n) if n else b""
        u = urlparse(self.path)
        with LOCK:
            if u.path == "/__preview":
                q = parse_qs(u.query)
                if q:
                    flip(q)
                    return self.send(303, "", [("Location", "/__preview")])
                tick()
                return self.send(200, switches(), [("Content-Type", "text/html; charset=utf-8"), ("Cache-Control", "no-store")])
            tick()
            cookies = {k: v.value for k, v in SimpleCookie(self.headers.get("Cookie", "")).items()}
            if S["who"] in TOKENS:
                cookies["__session"] = "s." + TOKENS[S["who"]]()   # stands in for Google sign-in
            else:
                cookies.pop("__session", None)
            fwd = {"X-Forwarded-For": "127.0.0.1"}
            if self.headers.get("Origin"):
                fwd["Origin"] = self.headers["Origin"]
            req = FakeRequest(method, u.path, self.headers.get("X-Key"), raw=raw, headers=fwd, host=self.headers.get("Host") or "",
                              cookies=cookies, args={k: v[0] for k, v in parse_qs(u.query).items()})
            body, status, headers = main.page(req)
            tick()   # notes a start or stop the request just asked for
        self.send(status, body, headers.items() if isinstance(headers, dict) else headers)

    def do_GET(self):
        self.answer("GET")

    def do_POST(self):
        self.answer("POST")

    def log_message(self, *a):
        pass


if __name__ == "__main__":
    reset()
    print(f"preview: http://localhost:{PORT}/__preview  (the page itself: http://localhost:{PORT}/#k={KEY})", flush=True)
    ThreadingHTTPServer(("127.0.0.1", PORT), Handler).serve_forever()
