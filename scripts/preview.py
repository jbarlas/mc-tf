#!/usr/bin/env python3
"""Click through the page on this machine, with the cloud faked.

    python3 scripts/preview.py [port] [--map DIR | --sample]     (default port 8803)
    open http://localhost:8803/__preview   (the switches: who you are, what the server is doing)

It serves the real page (functions/main.py and functions/static) the way the unit tests do
(tests/helpers.py): every Google call is stubbed, the settings live in memory, and a small
pretend VM starts, makes queued worlds and zips when asked. Nothing leaves this machine, there
are no secrets and no real data: the page key is the tests' "friend-token" and the accounts are
example.com addresses. It listens on localhost only. The static files are read once: restart it
after editing them.

What is faked, and how it differs from the real thing:
  - who you are: picked on /__preview (friend, moderator, owner), not by Google sign-in;
  - the VM: START takes about 8 seconds, then Minecraft "answers"; STOP SERVER has the server
    down after about 5 (the title says the map is drawn), and the VM off about 12 later;
  - a .zip download ends at a storage.googleapis.com link that doesn't exist;
  - backups: a fixed list; BACK UP NOW and RESTORE answer "ok" and change nothing;
  - the web chat: a pretend database, pretend players and a pretend push channel (scripts/preview_chat.py);
  - the world map: made up (a few flat-colour tiles, a spawn, portals, players' beds and other beds), or a folder that
    scripts/mc-map/mc-map.py rendered (--map DIR), or (--sample) the made-up world of
    tests/sampleworld.py, a village among hills, woods and water, built and drawn with the real
    renderer when this starts (about 15 seconds; needs numpy, as the renderer does). Only the
    last two have the textured zoom: zoom in past 5 pixels a block. With two players online,
    their places are made up too. "resting" is the server stopped by itself while the VM draws the map;
  - waypoints: made up (a world full of them: every icon, prominent and normal ones, two homes
    of one player, names put together from the maker, two stored the old way, and pins, in all
    three dimensions). The owner and a moderator can drop and remove pins and change any
    waypoint's icon and display; what they change lasts until "Reset everything" or until this
    stops. A pin gets its Y from made-up heights (none in the Nether, none on the fog). The
    owner edits a world's presets in Server settings > Map. A world's seed (made up) is "read" only
    when "A map update happens" is pressed while that world is the current one and allows
    spoilers, as the VM does at its next pass; switching spoilers off deletes it, as the page
    does. "Player names to friends: hidden" is the
    show_online_names_to_friends setting turned off: a friend then sees the waypoints without
    who saved them, in one colour.
"""
import copy
import html
import json
import os
import struct
import sys
import threading
import time
import zlib
from datetime import datetime, timezone
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, unquote, urlparse

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "tests"))
sys.path.insert(0, os.path.join(ROOT, "design", "v2-character"))
import helpers  # noqa: E402
from helpers import FakeCompute, FakeRequest, load_main  # noqa: E402
import dev_server  # noqa: E402  (made-up skins and a fake Mojang)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import preview_chat  # noqa: E402  (the web chat: pretend Firestore, agent and push channel)

PORT = int(sys.argv[1]) if len(sys.argv) > 1 and sys.argv[1].isdigit() else 8803
MAP_DIR = sys.argv[sys.argv.index("--map") + 1] if "--map" in sys.argv[:-1] else None   # a rendered map; else an invented one


def sample_map():
    """The made-up world of tests/sampleworld.py, drawn by the real renderer: the folder of its map."""
    import importlib.util
    import tempfile
    import sampleworld
    try:
        spec = importlib.util.spec_from_file_location("mc_map", os.path.join(ROOT, "scripts", "mc-map", "mc-map.py"))
        renderer = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(renderer)
    except ImportError as exc:
        sys.exit(f"--sample draws the map with the real renderer, which needs numpy ({exc}): run this with a Python that has it")
    work = tempfile.mkdtemp(prefix="mc-preview-map.")
    print("building the sample world and drawing its map...", flush=True)
    sampleworld.make(os.path.join(work, "data"))
    renderer.render(os.path.join(work, "data"), "world", os.path.join(work, "out"), log=lambda *a: None)
    return os.path.join(work, "out")


if "--sample" in sys.argv:
    MAP_DIR = sample_map()
KEY = helpers.PAGE_KEY
START_SECONDS, STOP_SECONDS, ZIP_SECONDS = 8, 5, 6

MOD2 = "mod2@example.com"
main = load_main(MODERATOR_EMAILS=helpers.MOD_EMAIL + "," + MOD2, OWNER_MINECRAFT_NAME="OwnerName",
                 BACKUP_URL="http://backup.invalid", EXPORT_BUCKET="preview", PAGE_SA="preview@example.iam.gserviceaccount.com",
                 PAGE_HOSTS=f"localhost:{PORT},127.0.0.1:{PORT}", SESSION_KEY_SECRET="preview",
                 STATE_BUCKET="preview-state",   # the settings record, in the tests' fake bucket (reset() empties it)
                 SHOW_POSITIONS_TO_FRIENDS=os.environ.get("SHOW_POSITIONS_TO_FRIENDS", "false"),
                 MAP_LIVE_MINUTES=os.environ.get("MAP_LIVE_MINUTES", "5"), **preview_chat.env())
main.skin._default_fetch = dev_server.fake_fetch
main.skin.IP_RATE_PER_MIN = main.skin.IP_LOOKUPS_PER_MIN = 100000
main.dns_tick = lambda target: None
main.kick_backup = lambda: None
main.mojang_lookup = lambda name: None if name.lower().startswith("nobody") else name
main.sign_blob = lambda payload: b"preview"
main.START_COOLDOWN = 0
main._fetch_session_key = lambda: b"preview-session-key-not-a-secret-0123456789"   # the 24-hour session, signed as in the cloud

NOW = int(time.time())
W = {"seed": "", "mode": "survival", "difficulty": "hard", "level_type": "normal", "hardcore": False, "created": 0}
WORLDS = {"world": W, "creative-build": dict(W, mode="creative", difficulty="peaceful", seed="-4172144997902289642"),
          "hardcore-2026": dict(W, hardcore=True, seed="glacier", title="Ice Run")}
PLAYERS = [{"name": "OwnerName", "op": True}, {"name": "BlockFan_42", "op": False}, {"name": "pixel_pal", "op": False}]
BACKUPS = [{"name": "mc-world-20261224-090000-hourly", "at": NOW - 3600, "reason": "hourly", "world": "world", "mb": 2210, "live": True, "ready": True},
           {"name": "mc-world-20261223-231500-shutdown", "at": NOW - 40000, "reason": "shutdown", "world": "world", "mb": 2190, "live": False, "ready": True}]

POSITIONS = [{"name": "OwnerName", "dim": "over", "x": 40, "y": 70, "z": -60},
             {"name": "BlockFan_42", "dim": "nether", "x": 20, "y": 60, "z": 30}]
S = {"who": "owner", "rest": False, "nomap": False, "online": 0, "since": 0.0, "made": {"world": 1840, "creative-build": 312, "hardcore-2026": 96},
     "zip": None, "copied": False}   # copied: a folder "copied in by hand" takes the next new world's name
LOCK = threading.Lock()
fake = None
STORED = {}      # the waypoint documents of the bucket: {object name: document}


def invented_waypoints():
    """{object name in the bucket: document}: what the page reads for the world's waypoints."""
    at = int(time.time()) - 86400
    def g(n, name, by, dim, x, y, z, icon="pin", display="normal", auto=0):
        return [f"g{n + 256:08x}", name, by, dim, x, y, z, at + n * 60, icon, display, auto, 0]
    game = [
        ["g0000000a", "cow pen", "BlockFan_42", "overworld", -180, 71, 140, at],                 # stored before icons: a pin, normal
        ["g0000000c", "Bob's-place_2 by a lake", "BlockFan_42", "overworld", -40, 63, -150, at + 120],
        g(1, "home", "BlockFan_42", "overworld", 306, 71, -252, "home", "prominent", 1),         # !save +home: "BlockFan_42's home"
        g(2, "Beach house", "BlockFan_42", "overworld", -330, 63, -60, "home", "prominent"),     # a second home
        g(3, "home", "pixel_pal", "overworld", -262, 68, 216, "home", "prominent", 1),
        g(4, "Guest hut", "pixel_pal", "overworld", -200, 66, 300, "home"),
        g(5, "home", "OwnerName", "overworld", -96, 64, -330, "home", "prominent", 1),
        g(6, "Nether hub", "OwnerName", "overworld", 262, 70, -300, "portal", "prominent"),
        g(7, "the big oak", "OwnerName", "overworld", 260, 64, -200, "tree"),
        g(8, "Wheat", "BlockFan_42", "overworld", 410, 65, -112, "farm"),
        g(9, "farm", "pixel_pal", "overworld", 380, 64, -60, "farm"),
        g(10, "Deep slate", "OwnerName", "overworld", 150, -20, 96, "mine"),
        g(11, "mine", "BlockFan_42", "overworld", 96, 12, 180, "mine"),
        g(12, "village", "pixel_pal", "overworld", -312, 70, -168, "village"),
        g(13, "loot", "BlockFan_42", "overworld", 230, 40, 260, "loot"),
        g(14, "Shipwreck", "pixel_pal", "overworld", 120, 58, -140, "loot"),
        g(15, "base", "OwnerName", "overworld", 330, 72, -230, "base"),
        g(16, "Lookout", "BlockFan_42", "overworld", -60, 110, 60, "star", "prominent"),
        g(17, "Pond", "pixel_pal", "overworld", 40, 62, 260, "fish"),
        g(18, "First diamonds", "OwnerName", "overworld", -150, -52, -40, "gem"),
        g(19, "Where I fell", "pixel_pal", "overworld", 200, 30, 20, "skull"),
        g(20, "Dog park", "BlockFan_42", "overworld", -20, 66, -260, "heart"),
        g(21, "pin", "pixel_pal", "overworld", 356, 70, -270, "pin", "normal", 1),               # a bare !save: "pixel_pal's pin"
        g(22, "Storage", "OwnerName", "overworld", 300, 70, -216, "loot"),
        g(23, "Sugar cane", "BlockFan_42", "overworld", 350, 63, -180, "farm"),
        g(24, "blaze farm", "BlockFan_42", "the_nether", 30, 70, -40, "farm", "prominent"),
        g(25, "portal", "OwnerName", "the_nether", 33, 70, -37, "portal"),
        g(26, "Fortress", "pixel_pal", "the_nether", -120, 64, 90, "skull"),
        g(27, "End gate", "OwnerName", "the_end", 100, 75, 0, "portal"),
    ]
    return {
        "maps/world/waypoints-game.json": {"v": 1, "world": "world", "at": at + 3600, "list": game},
        "maps/world/waypoints-page.json": {"v": 1, "world": "world", "gone": {}, "pins": [
            ["p0000000a", "meeting spot", "owner", "overworld", 60, None, 120, at + 240],        # stored before icons
            ["p0000000c", "Town hall", "owner", "overworld", 20, 71, -40, at + 250, "village", "prominent"],
            ["p0000000b", "way home", "moderator", "the_end", 90, None, -30, at + 300, "star", "normal"]]},
    }


def cloud(method, url, timeout=15, **kw):
    """The fake cloud, plus the waypoint documents (maps/<world>/waypoints-*.json, kept in STORED)."""
    if "//storage.googleapis.com/" in url:
        if method == "POST" and str((kw.get("params") or {}).get("name", "")).startswith("maps/"):
            STORED[kw["params"]["name"]] = json.loads(kw["data"])
            return {}
        name = unquote(url.rsplit("/o/", 1)[-1])
        if method == "GET" and name.startswith("maps/"):
            if name not in STORED:
                raise main.NotFound(name)
            return copy.deepcopy(STORED[name])
    return fake(method, url, timeout=timeout, **kw)


def _png(colour_at, up=False):
    """A 512x512 RGBA tile of 16x16-block squares; colour_at(i, j) -> (r, g, b, a) for square i, j.
    up: written the way the renderer writes (PNG filter "up" on every row after the first), which
    is the only way a heights tile is read (functions/maps.py, height_at)."""
    rows, last = [], None
    for j in range(32):
        line = b"".join(bytes(colour_at(i, j)) * 16 for i in range(32))
        if up:
            first = b"\x02" + bytes((a - b) & 255 for a, b in zip(line, last)) if last else b"\x00" + line
            rows.append(first + (b"\x02" + bytes(len(line))) * 15)
        else:
            rows.append((b"\x00" + line) * 16)
        last = line

    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", 512, 512, 8, 6, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(b"".join(rows), 6)) + chunk(b"IEND", b""))


def invented_map():
    """{object name under maptiles/<world>/: bytes}: a made-up map, enough to try every control."""
    def land_colour(tx, tz, dim, scale=1):
        def colour(i, j):
            x, z = (tx * 32 + i) * scale, (tz * 32 + j) * scale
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
        return colour

    def land(tx, tz, dim):
        return _png(land_colour(tx, tz, dim))
    files, index = {}, {}
    for dim in ("over", "nether", "end"):
        index[dim] = {"at": int(time.time()) - 7200, "tiles": {str(lv): {} for lv in range(4)}}
        for tx in (-1, 0):
            for tz in (-1, 0):
                data = land(tx, tz, dim)
                files[f"{dim}/0/{tx}_{tz}.png"] = data
                if dim != "nether":      # the heights beside the tile: a pin's Y (functions/maps.py, height_at)
                    def height(i, j, tx=tx, tz=tz, colour=land_colour(tx, tz, dim)):
                        y = 2048 + 62 + ((tx * 32 + i) * 7 + (tz * 32 + j) * 13) % 12
                        return (y >> 8, y & 255, 0, 255) if colour(i, j)[3] else (0, 0, 0, 0)
                    files[f"{dim}/h/{tx}_{tz}.png"] = _png(height, up=True)
                for lv in (1, 2, 3):     # the zoomed-out levels: the same land, coarser
                    data = _png(land_colour(tx, tz, dim, 1 << lv))
                    files[f"{dim}/{lv}/{tx}_{tz}.png"] = data
                    index[dim]["tiles"][str(lv)][f"{tx}_{tz}"] = zlib.crc32(data)
                index[dim]["tiles"]["0"][f"{tx}_{tz}"] = zlib.crc32(data)
    files["map.json"] = json.dumps({"v": 1, "at": int(time.time()) - 7200, "left": 0, "dims": index}).encode()
    files["markers.json"] = json.dumps({
        "v": 1, "at": int(time.time()) - 7200, "spawn": {"x": 8, "y": 64, "z": -24},
        "over": {"portals": [[100, 64, 200], [-300, 70, 40]], "beds": [[104, 64, 201, "Alex"], [-230, 66, -160, "Sam"]],
                 "allbeds": [[150, 66, 120], [154, 66, 120], [158, 66, 124], [-20, 63, 260]]},
        "nether": {"portals": [[12, 41, 25]], "beds": []}, "end": {"portals": [], "beds": []}}).encode()
    return files


INVENTED = None if MAP_DIR else invented_map()


SEEDS = {}      # world -> its made-up seed.json, once "a map update" has read it (see flip)


def map_update():
    """What the VM does at its next pass: the current world's seed is read and uploaded only if
    its settings allow spoilers (made up here: a number from the world's name)."""
    cfg = main.load_config(main.get_instance())[0]
    world = cfg["world"]
    if cfg["worlds"].get(world, {}).get("map_spoilers") is True:
        seed = zlib.crc32(world.encode()) * 2_000_003 - 2**40
        SEEDS[world] = json.dumps({"v": 1, "world": world, "seed": str(seed), "version": "26.4.1"}).encode()
    else:
        SEEDS.pop(world, None)


def bucket_delete(name):
    if name.startswith("maptiles/") and name.endswith("/seed.json"):
        SEEDS.pop(name[len("maptiles/"):-len("/seed.json")], None)


def bucket(name, limit):
    """The map's files, as the page reads them from the bucket (the one world that has a map: "world")."""
    if name.startswith("maptiles/") and name.endswith("/seed.json"):
        return SEEDS.get(name[len("maptiles/"):-len("/seed.json")])
    rel = name[len("maptiles/world/"):] if name.startswith("maptiles/world/") else None
    if rel is None or ".." in rel or S["nomap"]:
        return None
    if INVENTED is not None:
        return INVENTED.get(rel)
    try:
        with open(os.path.join(MAP_DIR, rel), "rb") as f:
            return f.read(limit + 1)
    except OSError:
        return None


main._gcs_bytes = bucket
main._gcs_delete = bucket_delete


def reset(status="TERMINATED"):
    global fake
    items = [{"key": "mc-defaults", "value": json.dumps({"world": "world", "difficulty": "hard", "players": []})},
             {"key": "mc-config", "value": json.dumps({"v": 1, "rev": 1, "world": "world", "worlds": WORLDS, "players": PLAYERS, "delete": []})},
             preview_chat.roles_item()]
    fake = FakeCompute(main, status=status, items=items, firestore=preview_chat.attach(helpers, main))
    fake.inst["lastStopTimestamp"] = "2020-01-02T00:00:00+00:00"   # its last run ended long ago
    main._api = cloud
    # The settings record: made from the mc-config above on the first read, as on a real upgrade.
    main._gcs_request = helpers.FakeGCS("preview-state")
    main._settings.forget()
    main._roles_record.forget()
    main._roles_cache[:] = [0.0, None]
    STORED.clear()
    STORED.update(invented_waypoints())
    for kept in (main.WAYPOINTS._page, main.WAYPOINTS._copy, main.WAYPOINTS._changes, main.WAYPOINTS._caught_up):
        kept.clear()
    main.SHOW_ONLINE_NAMES = True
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
    # The agent, asked to stop the server (Stop server with the map on): the server is down a few
    # seconds later, the "map is drawn", then the VM is off.
    try:
        halt = (json.loads(meta("mc-stop") or "null") or {}).get("at", 0)
    except ValueError:
        halt = 0
    try:
        wake = (json.loads(meta("mc-wake") or "null") or {}).get("at", 0)
    except ValueError:
        wake = 0
    if wake and wake != S.get("woke"):        # START while the server rests: it is back at once
        S.update(woke=wake, rest=False, halt_at=0, since=now - 600)
    if halt and halt != S.get("halted") and now - halt > 5:
        S.update(halted=halt, rest=True, halt_at=now)
    if S["rest"] and S.get("halt_at") and now - S["halt_at"] > 12:
        S.update(rest=False, halt_at=0)
        fake.inst["status"] = "TERMINATED"
        fake.inst["lastStopTimestamp"] = datetime.fromtimestamp(now, timezone.utc).isoformat()
        fake.guest = None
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
                  "others": [], "disk": {"used_mb": 6100, "total_mb": 20000}, "export": exp,
                  "down": S["rest"], "map": {"state": "drawing", "at": int(now)} if S["rest"] else None}
    main._guest_cache[:] = [0.0, None]


main.ping_cached = lambda host, port: ({"online": S["online"], "max": 10, "version": "1.20.1"}
                                       if fake.inst["status"] == "RUNNING" and not S["rest"] and time.time() - S["since"] > 2 else None)
main.call_backup = lambda action, timeout=30, **args: ({"ok": True, "backups": BACKUPS, "restore": None} if action == "list"
                                                       else {"ok": True, "skipped": False, "name": BACKUPS[0]["name"]})

ACCOUNTS = {"owner": helpers.OWNER_EMAIL, "moderator": helpers.MOD_EMAIL, "moderator2": MOD2}


def switches():
    """The /__preview page: plain links, served only by this script."""
    def row(label, name, options):
        links = " ".join(f'<a href="/__preview?{name}={v}"{" class=on" if on else ""}>{html.escape(text)}</a>' for v, text, on in options)
        return f"<p><b>{label}</b> {links}</p>"
    st = fake.inst["status"]
    body = [
        "<h1>Preview switches</h1>",
        f'<p><a href="/#k={KEY}"><b>Open the page</b></a> (in this tab or another; the switches apply at its next status check, within 10 seconds, or on reload)</p>',
        '<p><b>Dropdowns:</b> on the page, the sun button (DOG) and, as owner or moderator, SERVER SETTINGS then NEW WORLD '
        '(game mode, difficulty, world type); and on <a href="/seed">the seed viewer</a> (Version; Measure from, under Layers).</p>',
        row("I am:", "who", [(w, t, S["who"] == w) for w, t in (("friend", "friend"), ("moderator", "moderator"),
                                                                 ("moderator2", "a second moderator"), ("owner", "owner"))]),
        row("Server:", "server", [("off", "off", st == "TERMINATED"), ("on", "on (ready)", st == "RUNNING" and not S["rest"]),
                                  ("resting", "resting (stopped by itself; the VM draws the map)", st == "RUNNING" and S["rest"]),
                                  ("stopping", "stopping", st == "STOPPING")])
        + f"<p>now: {html.escape(st)}. START on the page takes about {START_SECONDS} s here.</p>",
        row("Players online:", "online", [(str(n), str(n), S["online"] == n) for n in (0, 2)]),
        row("Player names to friends:", "names", [("shown", "shown", main.SHOW_ONLINE_NAMES), ("hidden", "hidden (waypoints then say nobody's name)", not main.SHOW_ONLINE_NAMES)]),
        row("Next new world's folder was copied in by hand:", "copied", [("0", "no", not S["copied"]), ("1", "yes (the server refuses it)", S["copied"])]),
        row("World map:", "nomap", [("0", "drawn", not S["nomap"]), ("1", "none yet (a new world)", S["nomap"])]),
        '<p><b>The seed:</b> <a href="/__preview?mapupdate=1">A map update happens</a> (the VM reads the current world\'s seed '
        f'if its owner allows spoilers; has now: {html.escape(", ".join(sorted(SEEDS)) or "no world\'s")})</p>',
        row("Budget stop:", "budget", [("0", "off", fake.inst["labels"].get("mc-budget-lock") != "true"), ("1", "on", fake.inst["labels"].get("mc-budget-lock") == "true")]),
        '<p><a href="/__preview?cold=1">The page function restarts</a> (it forgets what it kept in memory; the settings stay). '
        '<a href="/__preview?unseen=1">The VM ran and stopped with no page open</a> (server off; nobody saw what it did)</p>',
        *preview_chat.switches(row),
        '<p><a href="/__preview?reset=1">Reset everything</a> (settings back to three worlds, server off)</p>',
        "<p>Nothing here is real: no Google calls, no secrets, made-up names. Sign-in is replaced by the switch above.</p>",
    ]
    css = "body{font:15px/1.6 system-ui;max-width:46em;margin:2em auto;padding:0 1em}a{margin-right:.6em}a.on{font-weight:700;text-decoration:none;color:#000;background:#ffe9a8;padding:0 .3em}"
    return f"<!doctype html><meta charset=utf-8><title>Preview switches</title><style>{css}</style>" + "".join(body)


def flip(q):
    if "reset" in q:
        S.update(who="owner", rest=False, nomap=False, online=0, copied=False)
        SEEDS.clear()
        main._seed_there.clear()
        reset()
    if "mapupdate" in q:
        map_update()
        main._seed_there.clear()      # the page looks again at once (it would within half a minute)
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
        S.update(rest=v == "resting", halt_at=0)
        if v == "resting":
            v = "on"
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
    if q.get("names", [""])[0] in ("shown", "hidden"):
        main.SHOW_ONLINE_NAMES = q["names"][0] == "shown"
    preview_chat.flip(q)
    if "online" in q:
        S["online"] = 2 if q["online"][0] == "2" else 0
    if "nomap" in q:
        S["nomap"] = q["nomap"][0] == "1"
        main._map_docs.clear()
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
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass    # the browser went away first (a test closes its page mid-request): nobody to tell

    def answer(self, method):
        n = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(n) if n else b""
        u = urlparse(self.path)
        if u.path == "/__preview/chat/stream":
            return preview_chat.stream(self, LOCK)
        if u.path == "/static/chat-push.js":   # the pretend push channel, in place of the Firebase one
            return self.send(200, preview_chat.FAKE_PUSH_JS, [("Content-Type", "text/javascript; charset=utf-8"), ("Cache-Control", "no-store")])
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
            if S["who"] in ACCOUNTS:   # stands in for Google sign-in: the session the page itself would issue
                cookies["__session"] = main.make_session(main.session_key(), "1", ACCOUNTS[S["who"]])
            else:
                cookies.pop("__session", None)
            fwd = {"X-Forwarded-For": "127.0.0.1"}
            if self.headers.get("Origin"):
                fwd["Origin"] = self.headers["Origin"]
            req = FakeRequest(method, u.path, self.headers.get("X-Key"), raw=raw, headers=fwd, host=self.headers.get("Host") or "",
                              cookies=cookies, args={k: v[0] for k, v in parse_qs(u.query).items()})
            body, status, headers = main.page(req)
            if u.path == "/api/status" and status == 200 and S["online"] and not S["rest"] and fake.inst["status"] == "RUNNING":
                # No game server answers here: the names and (for who may see them) the places a running one would give.
                j = json.loads(body)
                if j.get("ready"):
                    j["online_players"] = [p["name"] for p in POSITIONS] if main.SHOW_ONLINE_NAMES or "online.names" in j.get("can", []) else []
                    if "map.positions" in j.get("can", []):
                        j["positions"] = POSITIONS
                    body = json.dumps(j)
            tick()   # notes a start or stop the request just asked for
            lost = preview_chat.lose_reply(method, u.path, status)
        if lost:   # the switch "its answer is lost": the message was taken; the browser gets a dead connection
            self.close_connection = True
            return
        self.send(status, body, headers.items() if isinstance(headers, dict) else headers)

    def do_GET(self):
        self.answer("GET")

    def do_POST(self):
        self.answer("POST")

    def log_message(self, *a):
        pass


if __name__ == "__main__":
    reset()
    # Resting (the game server has stopped, the VM draws the map): no session, as on the real VM.
    preview_chat.run(LOCK, lambda: fake.inst["status"] == "RUNNING" and not S["rest"] and time.time() - S["since"] > 2)
    print(f"preview: http://localhost:{PORT}/__preview  (the page itself: http://localhost:{PORT}/#k={KEY})", flush=True)
    ThreadingHTTPServer(("127.0.0.1", PORT), Handler).serve_forever()
