#!/usr/bin/env python3
"""mc-agent: applies the start page's world and player settings on the VM.

Installed to /usr/local/sbin/mc-agent by the startup script and run as root.

  mc-agent render   Called by the startup script before `docker compose up`:
                    finishes pending world deletions (the server is not running
                    yet) and writes /mnt/world/world.env for the chosen world.
  mc-agent run      The systemd service. Long-polls the metadata server; when
                    `mc-config` changes it validates it again and applies it:
                      * players: whitelist add/remove and op/deop, live
                      * world switch: a 30 s chat countdown if anyone is
                        online, then save & stop, then restart on the new world
                      * deletions of worlds that aren't in use
                    It reports what it is doing in guest attribute mc/state,
                    which the start page reads. While players are online it
                    also leaves a change marker for the world being played.
                    It also follows the server log for "joined/left the game"
                    lines, keeps a small ledger of play time on the world disk
                    (mc-stats.json) and reports a bounded summary in guest
                    attribute mc/stats.
                    For the owner's read-only log viewer it also publishes the
                    last ~500 lines of the server log and its own recent
                    events in guest attribute mclog/tail (cleaned, capped).
  mc-agent map      Called by mc-autooff after the server has stopped and
                    before the VM powers off: renders the web map (BlueMap CLI)
                    for worlds with a change marker and uploads the result to
                    the private map bucket. Time-boxed; see "web map" below.

Security notes
  * mc-config is written by the start page's service account (setMetadata) and
    read here over the link-local metadata server. Everything in it is
    re-validated with the same rules as functions/main.py; the tests in tests/
    check that both sets of rules agree. Invalid entries are dropped.
  * The only commands run are fixed argument lists (no shell): docker compose
    stop/up, and `docker exec mc rcon-cli` with one of say / whitelist add /
    whitelist remove / op / deop. Names in those commands have already passed
    the strict regexes below, so they can't carry spaces, quotes or slashes.
  * The map step adds three fixed docker commands (rm -f / run / kill of the
    container named mc-map), one fixed `iptables -C` (is the rule that keeps
    containers away from the metadata server in place? no rule, no render)
    and HTTPS calls to GitHub (the pinned BlueMap CLI,
    checked against its SHA-256) and to Cloud Storage (the map bucket only).
    The CLI runs as the world's unprivileged user in a read-only container
    with no capabilities and the world mounted read-only.
  * Backups: the agent keeps a change marker (the time it last saw a player
    online, a join in the server log, or a world switch) and reports it in
    guest attribute mc/backup; the backup function snapshots the disk only when
    it moved. An operator typing exactly `!backup` in chat asks for one (at
    most once per 10 minutes); the agent answers with fixed messages. For a
    world download it zips the current world and uploads it to the one signed
    URL the page put in `mc-export` (checked to be a storage.googleapis.com
    exports/ object). None of this uses a service account on the VM.
  * Deletion only removes a direct child of /mnt/world/data that is a real
    directory (not a symlink) holding level.dat, plus its _nether/_the_end
    siblings, and never the current world or the one being switched to.
  * Usage stats: the server log is written by the container, so it is treated
    as untrusted. Only whole lines that fullmatch JOIN_RE count, and the only
    thing taken from a line is the player name (USER_RE) and "joined"/"left".
    Times are this agent's own clock. The ledger and the summary have fixed
    size limits; the page validates the summary again.
  * Log viewer: lines leave the VM only as text that has had escape sequences
    and control characters removed and IP addresses replaced with [ip], cut to
    MAX_LOG_TEXT characters, and at most MAX_LOG_DOC bytes in total. The page
    cleans it the same way again and shows it as plain text. This channel is
    one way: nothing in it is ever run, here or on the page.
"""

import concurrent.futures
import gzip
import hashlib
import json
import os
import re
import http.client
import shutil
import stat
import subprocess
import sys
import threading
import time
import zipfile
import urllib.error
import urllib.parse
import urllib.request
import zlib
from datetime import datetime

MNT = "/mnt/world"
DATA = MNT + "/data"
COMPOSE = MNT + "/compose.yml"
WORLD_ENV = MNT + "/world.env"
RUN_DIR = "/run/mc-agent"
APPLIED = RUN_DIR + "/applied.json"
MARKER = ".mc-agent-world"           # in a world folder the agent created
BUSY = "/run/mc-agent.busy"         # mc-autooff holds off while this is fresh
ARMED = "/run/mc-autooff.armed"     # startup script finished this boot
STATE_DIR = MNT + "/mc-agent"       # the agent's own notes, kept across boots
# Change marker: an empty file per world, written while players are online on
# it. Whatever consumes it (the map render) removes it once it has caught up.
CHANGED_DIR = STATE_DIR + "/changed"
MD = "http://metadata.google.internal/computeMetadata/v1/instance"
HDR = {"Metadata-Flavor": "Google"}
REPORT_EVERY = 60
STATS = MNT + "/mc-stats.json"     # the ledger: on the world disk, outside the container's /data
SERVER_LOG = DATA + "/logs/latest.log"
STATS_EVERY = 20                    # seconds between looks at the server log
COUNTDOWN = (30, 20, 10, 5, 4, 3, 2, 1)
# Problems are reported to the page as one of these fixed codes (the page shows
# its own text for each); details go to the journal (journalctl -u mc-agent).
ERROR_CODES = ("world_refused", "players_later", "apply_failed")
# ---- backups ----
CHG_FILE = MNT + "/.mc-backup-marker"   # the change marker; on the world disk, so it is restored with it
EXPORT_DIR = MNT + "/.mc-exports"       # the .zip while it is built and uploaded
EXPORT_LAST = MNT + "/.mc-export-last"  # id of the last export handled (never repeated)
CHAT_COOLDOWN = 600                     # one !backup per 10 minutes
SAY_BACKUP_OK = "Backup requested. A snapshot of the world is taken within 5 minutes."
SAY_BACKUP_WAIT = "A backup was already requested in the last 10 minutes. Try again later."
EXPORT_STATES = ("zipping", "uploading", "done", "failed", "no_space", "too_big")
EXPORT_ID_RE = re.compile(r"^[a-f0-9]{16}\Z")
# The only place a world .zip may be uploaded: an exports/ object on Cloud Storage, by signed URL.
EXPORT_URL_RE = re.compile(r"^https://storage\.googleapis\.com(/[a-z0-9][a-z0-9._-]{1,61}[a-z0-9]/exports/"
                           r"[a-z0-9-]{1,80}\.zip\?[A-Za-z0-9%&=._~-]{1,3000})\Z")
EXPORT_SPARE = 200_000_000              # free bytes to leave on the world disk
# A chat line in the server log (logs/latest.log), matched whole. Vanilla: "[12:00:00] [Server
# thread/INFO]: ..."; Forge, Fabric and NeoForge add a date and/or a logger name; Paper writes
# "[12:00:00 INFO]: ...". The name is the sender Minecraft itself wrote. (Joins and leaves are
# recognised by JOIN_RE below, shared with the usage stats; either moves the change marker.)
LOG_HEAD = (r"^(?:\[[^\]\n]{1,40}\] \[Server thread/INFO\](?: \[[^\]\n]{1,120}\])?"
            r"|\[[0-9]{2}:[0-9]{2}:[0-9]{2} INFO\]): ")
CHAT_BACKUP_RE = re.compile(LOG_HEAD + r"(?:\[Not Secure\] )?<([A-Za-z0-9_]{3,16})> !backup\Z")

# ---- validation (keep identical to functions/main.py) -----------------------
# Used with fullmatch; \Z (not $) as well, since "$" would accept a trailing newline.
NAME_RE = re.compile(r"^[a-z0-9][a-z0-9-]{1,31}\Z")
SEED_RE = re.compile(r"^(-?[0-9]{1,19}|[A-Za-z0-9_-]{1,32})\Z")
USER_RE = re.compile(r"^[A-Za-z0-9_]{3,16}\Z")
MODES = ("survival", "creative", "adventure")
DIFFICULTIES = ("peaceful", "easy", "normal", "hard")
LEVEL_TYPES = ("normal", "flat", "amplified", "large_biomes")
RESERVED = frozenset((
    "backups", "cache", "config", "crash-reports", "debug", "defaultconfigs", "kubejs",
    "libraries", "local", "logs", "mods", "plugins", "resourcepacks", "saves", "scripts",
    "shaderpacks", "versions",
))
MAX_WORLDS = 20
MAX_PLAYERS = 100
MAX_DELETE = 20


def valid_world_name(name):
    return isinstance(name, str) and bool(NAME_RE.fullmatch(name)) and name not in RESERVED


def clean_world(w):
    if not isinstance(w, dict):
        return None
    seed = w.get("seed", "")
    mode = w.get("mode", "survival")
    diff = w.get("difficulty", "normal")
    ltype = w.get("level_type", "normal")
    hard = w.get("hardcore", False)
    created = w.get("created", 0)
    if not isinstance(seed, str) or (seed and not SEED_RE.fullmatch(seed)):
        return None
    if mode not in MODES or diff not in DIFFICULTIES or ltype not in LEVEL_TYPES:
        return None
    if not isinstance(hard, bool) or not isinstance(created, int) or isinstance(created, bool):
        return None
    return {"seed": seed, "mode": mode, "difficulty": "hard" if hard else diff,
            "level_type": ltype, "hardcore": hard, "created": created}


def clean_players(players):
    out, seen = [], set()
    if not isinstance(players, list):
        return out
    for p in players[:MAX_PLAYERS]:
        if not isinstance(p, dict):
            continue
        name, op = p.get("name"), p.get("op", False)
        if isinstance(name, str) and USER_RE.fullmatch(name) and isinstance(op, bool) and name.lower() not in seen:
            seen.add(name.lower())
            out.append({"name": name, "op": op})
    return out


def parse_defaults(raw):
    try:
        d = json.loads(raw) if raw else {}
    except ValueError:
        d = {}
    if not isinstance(d, dict):
        d = {}
    world = d.get("world") if valid_world_name(d.get("world")) else "world"
    diff = d.get("difficulty") if d.get("difficulty") in DIFFICULTIES else "normal"
    return {"world": world, "difficulty": diff, "players": clean_players(d.get("players"))}


def effective_config(raw, defaults):
    base_world = {"seed": "", "mode": "survival", "difficulty": defaults["difficulty"],
                  "level_type": "normal", "hardcore": False, "created": 0}
    cfg = {"v": 1, "rev": 0, "world": defaults["world"],
           "worlds": {defaults["world"]: dict(base_world)},
           "players": list(defaults["players"]), "delete": []}
    try:
        c = json.loads(raw) if raw else None
    except ValueError:
        c = None
    if not isinstance(c, dict) or c.get("v") != 1:
        return cfg
    rev = c.get("rev")
    if isinstance(rev, int) and not isinstance(rev, bool) and rev >= 0:
        cfg["rev"] = rev
    worlds = {}
    if isinstance(c.get("worlds"), dict):
        for name, w in list(c["worlds"].items())[:MAX_WORLDS]:
            cw = clean_world(w)
            if valid_world_name(name) and cw:
                worlds[name] = cw
    if worlds:
        cfg["worlds"] = worlds
    world = c.get("world")
    if valid_world_name(world) and world in cfg["worlds"]:
        cfg["world"] = world
    elif cfg["world"] not in cfg["worlds"]:
        cfg["world"] = sorted(cfg["worlds"])[0]
    if "players" in c:
        cfg["players"] = clean_players(c.get("players"))
    if isinstance(c.get("delete"), list):
        cfg["delete"] = [n for n in c["delete"][:MAX_DELETE]
                         if valid_world_name(n) and n != cfg["world"] and n not in cfg["worlds"]]
    return cfg


# ---- world.env ---------------------------------------------------------------
LEVEL_TYPE_IDS = {"normal": "minecraft:normal", "flat": "minecraft:flat",
                  "amplified": "minecraft:amplified", "large_biomes": "minecraft:large_biomes"}


def render_env(world, w, players):
    """The managed container settings. Every value has passed validation above."""
    lines = [
        f"LEVEL={world}",
        f"MODE={w['mode']}",
        f"DIFFICULTY={'hard' if w['hardcore'] else w['difficulty']}",
        f"HARDCORE={'TRUE' if w['hardcore'] else 'FALSE'}",
        f"LEVEL_TYPE={LEVEL_TYPE_IDS[w['level_type']]}",
        f"WHITELIST={','.join(p['name'] for p in players)}",
        f"OPS={','.join(p['name'] for p in players if p['op'])}",
    ]
    if w["seed"]:
        lines.append(f"SEED={w['seed']}")
    return "# Written by mc-agent from the start page's settings. Do not edit.\n" + "\n".join(lines) + "\n"


def write_atomic(path, text, mode=0o644):
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        f.write(text)
        f.flush()
        os.fsync(f.fileno())  # a sudden power-off (Spot) must not leave an empty file behind the rename
    os.chmod(tmp, mode)
    os.replace(tmp, path)


# ---- the world folders -------------------------------------------------------

def world_dir_state(name, data=None):
    """'missing', 'world' (real dir with level.dat) or 'other' (anything else)."""
    data = data or DATA
    path = os.path.join(data, name)
    if not os.path.lexists(path):
        return "missing"
    if os.path.islink(path) or not os.path.isdir(path):
        return "other"
    return "world" if os.path.isfile(os.path.join(path, "level.dat")) else "other"


def usable_target(name, data=None):
    """May the server run on this world? New (missing) or an existing world.

    A folder without level.dat is only used if the agent created it for a new
    world (MARKER inside: its first start was interrupted). Anything else, such
    as a mod's data folder, is never turned into a world, so a later delete
    can't remove someone else's files.
    """
    data = data or DATA
    if not valid_world_name(name):
        return False
    state = world_dir_state(name, data)
    if state in ("missing", "world"):
        return True
    path = os.path.join(data, name)
    return (not os.path.islink(path) and os.path.isdir(path)
            and os.path.isfile(os.path.join(path, MARKER)))


def prepare_world_dir(name, data=None):
    """Create a new world's folder with MARKER, owned like /data (the server's user)."""
    data = data or DATA
    path = os.path.join(data, name)
    if os.path.lexists(path):
        return
    st = os.stat(data)
    os.mkdir(path, 0o755)
    open(os.path.join(path, MARKER), "w").close()
    for p in (path, os.path.join(path, MARKER)):
        os.chown(p, st.st_uid, st.st_gid)


def delete_world(name, protected, data=None):
    """Remove one world (and its dimension folders). Returns True if it's gone."""
    data = data or DATA
    if not valid_world_name(name) or name in protected:
        return False
    state = world_dir_state(name, data)
    if state == "missing":
        return True
    if state != "world" and not usable_target(name, data):  # a world the agent made but never started is fine
        log(f"not deleting {name}: not a world folder")
        return False
    for n in (name, name + "_nether", name + "_the_end"):
        p = os.path.join(data, n)
        if os.path.isdir(p) and not os.path.islink(p) and os.path.dirname(os.path.realpath(p)) == os.path.realpath(data):
            shutil.rmtree(p)
            log(f"deleted {n}")
    forget_world(name)
    return True


def dir_mb(path):
    return tree_bytes(path) // 1_000_000


def tree_bytes(path):
    total = 0
    for root, dirs, files in os.walk(path):
        dirs[:] = [d for d in dirs if not os.path.islink(os.path.join(root, d))]
        for f in files:
            try:
                total += os.lstat(os.path.join(root, f)).st_size
            except OSError:
                pass
    return total


def scan_others(data=None):
    """Names a new world can't take: entries under /data that aren't worlds."""
    data = data or DATA
    try:
        names = sorted(os.listdir(data))
    except OSError:
        return []
    return [n for n in names if valid_world_name(n) and world_dir_state(n, data) == "other"
            and not usable_target(n, data)][:200]


def scan_worlds(data=None):
    data = data or DATA
    out = []
    try:
        names = sorted(os.listdir(data))
    except OSError:
        return out
    for n in names:
        if valid_world_name(n) and world_dir_state(n, data) == "world":
            p = os.path.join(data, n)
            try:
                played = int(os.stat(os.path.join(p, "level.dat")).st_mtime)
            except OSError:
                played = None
            out.append({"name": n, "mb": dir_mb(p) + sum(dir_mb(os.path.join(data, n + s))
                                                          for s in ("_nether", "_the_end")
                                                          if os.path.isdir(os.path.join(data, n + s))),
                        "played": played})
            if len(out) >= 50:
                break
    return out


# ---- metadata server -----------------------------------------------------------

def log(msg):
    print(f"mc-agent: {msg}", flush=True)
    # Also kept (this boot only) for the owner's log viewer.
    try:
        path = os.path.join(RUN_DIR, "events.log")
        os.makedirs(RUN_DIR, exist_ok=True)
        if os.path.exists(path) and os.path.getsize(path) > 64_000:
            with open(path) as f:
                keep = f.read()[-32_000:]
            write_atomic(path, keep[keep.find("\n") + 1:], 0o600)
        with open(path, "a") as f:
            f.write(f"{int(time.time())} {' '.join(str(msg).split())[:1000]}\n")
        os.chmod(path, 0o600)
    except OSError:
        pass


def get_attributes(etag=None, wait=55):
    """Instance attributes as a dict, and the etag. Long-polls when etag is given."""
    url = MD + "/attributes/?recursive=true"
    if etag:
        url += f"&wait_for_change=true&timeout_sec={wait}&last_etag={etag}"
    req = urllib.request.Request(url, headers=HDR)
    with urllib.request.urlopen(req, timeout=wait + 10) as r:
        body = r.read(1_000_000)
        return json.loads(body), r.headers.get("ETag")


_scan = [0.0, [], []]  # time, worlds, others: walking big worlds is slow, so at most once a minute


_report_lock = threading.RLock()
_last_report = [None]  # (applied, phase, seconds, error) of the newest report


def report(applied, phase="idle", seconds=0, error=None, rescan=True):
    """Write mc/state. error is one of ERROR_CODES (anything else is sent as apply_failed)."""
    with _report_lock:  # the export thread reports too (report_again)
        _last_report[0] = (applied, phase, seconds, error)
        _report(applied, phase, seconds, error, rescan)


def report_again():
    """Send the newest report once more (same phase), e.g. with new .zip progress in it."""
    with _report_lock:
        if _last_report[0]:
            _report(*_last_report[0], rescan=False)


def _report(applied, phase, seconds, error, rescan):
    if error and error not in ERROR_CODES:
        error = "apply_failed"
    if phase == "idle" and map_busy():
        phase = "map"
    if rescan or time.time() - _scan[0] > REPORT_EVERY:
        _scan[:] = [time.time(), scan_worlds(), scan_others()]
    try:
        st = os.statvfs(MNT)
        disk = {"used_mb": (st.f_blocks - st.f_bfree) * st.f_frsize // 1_000_000,
                "total_mb": st.f_blocks * st.f_frsize // 1_000_000}
    except OSError:
        disk = None
    state = {"v": 1, "at": int(time.time()), "rev": applied.get("rev", 0), "world": applied.get("world"),
             "phase": phase, "seconds": seconds, "worlds": _scan[1], "others": _scan[2], "disk": disk,
             "error": error or ""}
    if _export["id"]:
        state["export"] = dict(_export)
    put_guest("state", state)


def put_guest(key, value):
    """Write guest attribute mc/<key>. Returns False if the metadata server didn't take it."""
    try:
        req = urllib.request.Request(MD + "/guest-attributes/mc/" + key, data=json.dumps(value).encode(),
                                     headers=HDR, method="PUT")
        urllib.request.urlopen(req, timeout=10).read()
        return True
    except (urllib.error.URLError, OSError) as exc:
        log(f"report failed: {exc}")
        return False


# ---- usage stats (server log -> ledger -> mc/stats) -----------------------------
# One whole log line, as vanilla / Fabric / Forge / NeoForge ("[..] [Server
# thread/INFO]: " with an optional logger name) or Paper ("[12:34:56 INFO]: ")
# write it. Chat can't produce this: chat lines put "<name>", "[name]" or "*"
# right after the colon. Used with fullmatch.
JOIN_RE = re.compile(
    r"\[(?:[^\]\n]{1,40}\] \[Server thread/INFO\](?: \[[^\]\n]{1,120}\])?|[0-9]{2}:[0-9]{2}:[0-9]{2} INFO\])"
    r": ([A-Za-z0-9_]{3,16})(?: \(formerly known as [A-Za-z0-9_]{3,16}\))? (joined|left) the game")
ROTATED_RE = re.compile(r"^[0-9]{4}-[0-9]{2}-[0-9]{2}-[0-9]{1,4}\.log\.gz\Z")  # what latest.log is rolled over to
RUN_RE = re.compile(r"^[0-9TZ:.+-]{10,40}\Z")  # docker's .State.StartedAt
MAX_ROTATED = 64_000_000   # bytes (compressed, and of old log skipped) we are willing to go through
DAY_RE = re.compile(r"^[0-9]{4}-[0-9]{2}-[0-9]{2}\Z")
MAX_STAT_PLAYERS = 200     # in the ledger
MAX_SUMMARY_PLAYERS = 50   # reported to the page
MAX_ONLINE = 40
MAX_SUMMARY_BYTES = 12000  # a guest attribute value may be far larger; the page reads it every 10 s
PLAYER_DAYS = 8            # per-player daily play time kept ("this week" = today and the 6 days before)
SERVER_DAYS = 45           # daily server time and session counts kept
SPARK_DAYS = 14
MAX_LOG_READ = 1_000_000   # bytes of log per look
MAX_LOG_LINE = 400
MAX_SECONDS = 10 ** 10


def _nat(v, hi=MAX_SECONDS):
    return v if isinstance(v, int) and not isinstance(v, bool) and 0 <= v <= hi else 0


def utc_day(ts):
    return time.strftime("%Y-%m-%d", time.gmtime(ts))


def last_days(now, n):
    """The n UTC days ending today, oldest first."""
    return [utc_day(now - 86400 * i) for i in range(n - 1, -1, -1)]


def new_ledger():
    return {"v": 1, "run": "", "log": {"ino": 0, "off": 0, "head": ""}, "open": {}, "players": {}, "days": {}}


def clean_ledger(raw):
    """The ledger as read from disk, re-validated (it is our own file, but never trusted blindly)."""
    led = new_ledger()
    if not isinstance(raw, dict) or raw.get("v") != 1:
        return led
    log = raw.get("log") if isinstance(raw.get("log"), dict) else {}
    head = log.get("head")
    led["log"] = {"ino": _nat(log.get("ino"), 2 ** 64), "off": _nat(log.get("off"), 2 ** 62),
                  "head": head if isinstance(head, str) and re.fullmatch(r"[0-9a-f]{16}", head) else ""}
    run = raw.get("run")
    led["run"] = run if isinstance(run, str) and RUN_RE.fullmatch(run) else ""
    players = raw.get("players") if isinstance(raw.get("players"), dict) else {}
    for key, p in list(players.items())[:MAX_STAT_PLAYERS]:
        if not isinstance(p, dict) or not isinstance(p.get("name"), str) or not USER_RE.fullmatch(p["name"]) \
                or key != p["name"].lower():
            continue
        days = p.get("days") if isinstance(p.get("days"), dict) else {}
        led["players"][key] = {
            "name": p["name"], "last": _nat(p.get("last")), "total": _nat(p.get("total")),
            "sessions": _nat(p.get("sessions")),
            "days": {d: _nat(v) for d, v in list(days.items())[:PLAYER_DAYS * 2]
                     if isinstance(d, str) and DAY_RE.fullmatch(d)}}
    days = raw.get("days") if isinstance(raw.get("days"), dict) else {}
    for d, v in list(days.items())[:SERVER_DAYS * 2]:
        if isinstance(d, str) and DAY_RE.fullmatch(d) and isinstance(v, dict):
            led["days"][d] = {"up": _nat(v.get("up")), "sessions": _nat(v.get("sessions"))}
    opened = raw.get("open") if isinstance(raw.get("open"), dict) else {}
    led["open"] = {k: _nat(v) for k, v in opened.items() if k in led["players"]}
    return led


def load_ledger(path=None):
    try:
        with open(path or STATS) as f:
            return clean_ledger(json.loads(f.read(4_000_000)))
    except (OSError, ValueError):
        return new_ledger()


def open_log(path, name=None):
    """A read-only fd for a regular file in the logs folder, or None.

    The container owns that folder, so neither the folder nor the file may be
    a symlink (each is opened with O_NOFOLLOW; the file relative to the folder).
    """
    folder, base = os.path.split(path)
    try:
        dfd = os.open(folder, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    except OSError:
        return None
    try:
        fd = os.open(name or base, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=dfd)
    except OSError:
        return None
    finally:
        os.close(dfd)
    if not stat.S_ISREG(os.fstat(fd).st_mode):
        os.close(fd)
        return None
    return fd


def _head(first):
    return hashlib.sha256(first).hexdigest()[:16] if first.endswith(b"\n") or len(first) == 512 else ""


def _events(data):
    out = []
    for line in data.split(b"\n"):
        if len(line) <= MAX_LOG_LINE:
            m = JOIN_RE.fullmatch(line.decode("utf-8", "replace").rstrip("\r"))
            if m:
                out.append((m.group(1), m.group(2)))
    return out


def read_rotated(path, old, limit=MAX_LOG_READ):
    """What was written to the previous latest.log after our last look, now that it has been rolled over.

    The server renames it to logs/<date>-<n>.log.gz (daily at midnight and at
    startup). The right file is the one whose first line we remember.
    """
    folder = os.path.dirname(path)
    try:
        names = sorted(n for n in os.listdir(folder) if ROTATED_RE.fullmatch(n))
    except OSError:
        return []
    found = []
    for n in names[-200:]:
        try:
            found.append((os.lstat(os.path.join(folder, n)).st_mtime, n))
        except OSError:
            pass
    for _, n in sorted(found, reverse=True)[:3]:
        fd = open_log(path, n)
        if fd is None:
            continue
        with os.fdopen(fd, "rb") as raw:
            if os.fstat(raw.fileno()).st_size > MAX_ROTATED or old["off"] > MAX_ROTATED:
                continue
            try:
                with gzip.GzipFile(fileobj=raw) as z:
                    if _head(z.readline(512)) != old["head"]:
                        continue
                    z.seek(0)
                    left = old["off"]
                    while left > 0:  # skip what we've already read (bounded by MAX_ROTATED)
                        got = len(z.read(min(left, 1_000_000)))
                        if not got:
                            return []
                        left -= got
                    return _events(z.read(limit))
            except (OSError, EOFError, zlib.error):
                continue
    return []


def read_log_events(led, path=None, limit=MAX_LOG_READ, rotated=True):
    """New (name, "joined"|"left") events since the last look.

    The position is kept in the ledger, so an agent restart doesn't count a
    session twice. When latest.log has been replaced (the server rolls it over
    every midnight as well as at startup), the rest of the old file is read
    first (unless rotated is False), then the new one from its start. Who is
    online is NOT decided here: see stats_tick.
    """
    path = path or SERVER_LOG
    fd = open_log(path)
    if fd is None:
        return []
    events = []
    with os.fdopen(fd, "rb") as f:
        st = os.fstat(f.fileno())
        head = _head(f.readline(512))
        log = led["log"]
        if not (head and head == log["head"] and st.st_ino == log["ino"] and st.st_size >= log["off"]):
            if rotated and log["head"] and (head != log["head"] or st.st_ino != log["ino"]):
                events = read_rotated(path, log)
            log = led["log"] = {"ino": st.st_ino, "off": 0, "head": head}
        if not head:
            return events
        f.seek(log["off"])
        chunk = f.read(limit)
    end = chunk.rfind(b"\n")
    if end < 0:
        if len(chunk) >= limit:  # one absurdly long line: step over it
            log["off"] += len(chunk)
        return events
    log["off"] += end + 1
    return events + _events(chunk[:end])


def _credit(led, key, day, secs, now):
    p = led["players"][key]
    secs = max(secs, -p["total"], -p["days"].get(day, 0))
    p["total"] += secs
    p["days"][day] = p["days"].get(day, 0) + secs
    p["last"] = int(now)


def stats_event(led, name, what, now, dt=0):
    """Apply one event. dt is the length of the interval it happened in: on
    average the player was online for half of it, so that is what they get."""
    if not USER_RE.fullmatch(name) or what not in ("joined", "left"):
        return
    key, day = name.lower(), utc_day(now)
    if what == "left":
        if led["open"].pop(key, None) is not None and key in led["players"]:
            _credit(led, key, day, -(dt - dt // 2), now)  # they were given the whole interval above
        return
    if key in led["open"]:
        return
    if key not in led["players"]:
        if len(led["players"]) >= MAX_STAT_PLAYERS:
            # Full: forget whoever has been away longest (never someone online).
            gone = sorted((p["last"], k) for k, p in led["players"].items() if k not in led["open"])
            if not gone:
                return
            del led["players"][gone[0][1]]
        led["players"][key] = {"name": name, "last": 0, "total": 0, "sessions": 0, "days": {}}
    p = led["players"][key]
    p["name"], p["sessions"] = name, p["sessions"] + 1
    led["open"][key] = int(now)
    _credit(led, key, day, dt // 2, now)
    led["days"].setdefault(day, {"up": 0, "sessions": 0})["sessions"] += 1


def stats_tick(led, now, dt, path=None, run=None):
    """Add dt seconds (since this process last looked) to the server and to everyone online, then read the log.

    Play time is added as it happens rather than at "left the game", so a
    crash or a Spot preemption can't lose or invent time.

    run says which server run this is: the container's start time, "" if the
    container isn't running, None if that couldn't be found out (then nothing
    is assumed). Sessions end on a "left" line or when the run changes; a new
    log file alone (the midnight rollover) ends nobody's session.
    Returns the events.
    """
    dt, day = max(0, min(int(dt), 3600)), utc_day(now)
    led["days"].setdefault(day, {"up": 0, "sessions": 0})["up"] += dt
    restarted = run is not None and run != led["run"]
    if restarted:
        led["open"].clear()
        led["run"] = run
    # After a restart the old file's leftovers belong to the previous run: skip them.
    events = read_log_events(led, path, rotated=not restarted)
    for key in list(led["open"]):
        if key not in led["players"]:
            del led["open"][key]
            continue
        _credit(led, key, day, dt, now)
    for name, what in events:
        stats_event(led, name, what, now, dt)
    keep = set(last_days(now, PLAYER_DAYS))
    for p in led["players"].values():
        p["days"] = {d: v for d, v in p["days"].items() if d in keep}
    keep = set(last_days(now, SERVER_DAYS))
    led["days"] = {d: v for d, v in led["days"].items() if d in keep}
    return events


def stats_summary(led, now):
    """What the page gets: bounded, and nothing in it but validated names and numbers."""
    day, week = utc_day(now), set(last_days(now, 7))
    players = [{"name": p["name"], "online": k in led["open"], "last": p["last"],
                "week": sum(v for d, v in p["days"].items() if d in week),
                "total": p["total"], "sessions": p["sessions"]}
               for k, p in led["players"].items()]
    players.sort(key=lambda p: (not p["online"], -p["last"], p["name"]))
    out = {"v": 1, "at": int(now), "day": day,
           "online": [p["name"] for p in players if p["online"]][:MAX_ONLINE],
           "players": players[:MAX_SUMMARY_PLAYERS],
           "month_seconds": sum(v["up"] for d, v in led["days"].items() if d[:7] == day[:7]),
           "spark": [led["days"].get(d, {}).get("sessions", 0) for d in last_days(now, SPARK_DAYS)]}
    while out["players"] and len(json.dumps(out, separators=(",", ":"))) > MAX_SUMMARY_BYTES:
        out["players"] = out["players"][:len(out["players"]) // 2]
    return out


_stats = {"led": None, "mono": None, "saved": 0.0, "sent": 0.0}
_joined = [False]


def stats_step():
    """One look at the log from the main loop. Never raises: stats must not get in the way of settings."""
    try:
        mono, now = int(time.monotonic()), time.time()
        if _stats["led"] is None:
            _stats["led"] = load_ledger()
        elif mono - _stats["mono"] < STATS_EVERY - 5:  # the loop also wakes for settings changes
            return
        led = _stats["led"]
        events = stats_tick(led, now, mono - _stats["mono"] if _stats["mono"] is not None else 0,
                            run=container_run())
        if any(what == "joined" for _, what in events):
            _joined[0] = True  # note_players() leaves the web map's change marker
        _stats["mono"] = mono
        if events or now - _stats["saved"] >= REPORT_EVERY:
            _stats["saved"] = now
            write_atomic(STATS, json.dumps(led, separators=(",", ":")), 0o600)
        if events or now - _stats["sent"] >= REPORT_EVERY:
            _stats["sent"] = now
            body = json.dumps(stats_summary(led, now), separators=(",", ":")).encode()
            req = urllib.request.Request(MD + "/guest-attributes/mc/stats", data=body, headers=HDR, method="PUT")
            urllib.request.urlopen(req, timeout=10).read()
    except Exception as exc:  # noqa: BLE001 - log and carry on
        log(f"stats: {exc}")


# ---- log viewer (server log tail + agent events -> mclog/tail) --------------------
# Keep clean_text identical to functions/main.py (a test compares them).
ANSI_RE = re.compile(r"\x1b(?:\[[0-?]*[ -/]*[@-~]|\][^\x07\x1b]*(?:\x07|\x1b\\)?|[@-Z\\-_])")
CTRL_RE = re.compile("[\x00-\x1f\x7f-\x9f\u061c\u200b-\u200f\u2028-\u202e\u2060-\u2069\ufeff\ufff9-\ufffb]")
# "/203.0.113.9:51234", "/[2001:db8::1]:51234", "/2001:db8:0:0:0:0:0:1:51234" (how the server writes peers)
IP_PEER_RE = re.compile(r"/\[[0-9A-Fa-f:.%]{2,60}\](?::[0-9]{1,5})?|/(?=[0-9A-Fa-f.%]*:)[0-9A-Fa-f:.%]{2,59}[0-9A-Fa-f]")
IP4_RE = re.compile(r"(?<![0-9.])(?:[0-9]{1,3}\.){3}[0-9]{1,3}(?![0-9])")
IP6_RE = re.compile(r"(?<![0-9A-Za-z:])(?:(?:[0-9A-Fa-f]{1,4}:){4,7}[0-9A-Fa-f]{1,4}"
                    r"|(?:[0-9A-Fa-f]{1,4}(?::[0-9A-Fa-f]{1,4}){0,6})?::(?:[0-9A-Fa-f]{1,4}(?::[0-9A-Fa-f]{1,4}){0,6})?)")
IP_RUN_RE = re.compile(r"\[ip\](?:[:.]{0,2}\[ip\])+")  # the two halves of one mapped address
LEVEL_RE = re.compile(r"[/ ](INFO|WARN|ERROR|FATAL)\]")
LOG_LEVELS = ("info", "warn", "error")
LOG_TAIL_LINES = 500
AGENT_EVENT_LINES = 100
MAX_LOG_TEXT = 300
MAX_LOG_DOC = 200_000      # bytes of JSON; a guest attribute value may be up to 256 KiB
TAIL_READ = 400_000        # bytes read from the end of the server log
LOG_EVERY = 20


def clean_text(s):
    """Plain, single-line text: no escape sequences or control characters, IPs redacted, capped."""
    s = ANSI_RE.sub("", s.replace("\t", " "))
    s = CTRL_RE.sub("", s)[:MAX_LOG_TEXT * 4]
    # IPv4 before IPv6, so an IPv4-mapped address (::ffff:203.0.113.9) is caught whole.
    s = IP6_RE.sub("[ip]", IP4_RE.sub("[ip]", IP_PEER_RE.sub("/[ip]", s)))
    s = IP_RUN_RE.sub("[ip]", s)
    return s if len(s) <= MAX_LOG_TEXT else s[:MAX_LOG_TEXT - 1] + "\u2026"


def tail_lines(path, n, limit=TAIL_READ):
    """The last n complete lines of a regular file (never through a symlinked file or folder), as text."""
    fd = open_log(path)
    if fd is None:
        return []
    with os.fdopen(fd, "rb") as f:
        start = max(0, os.fstat(f.fileno()).st_size - limit)
        f.seek(start)
        data = f.read(limit)
    end = data.rfind(b"\n")
    if end < 0:
        return []
    lines = data[:end].split(b"\n")
    if start:
        lines = lines[1:]  # probably cut in the middle
    return [ln.decode("utf-8", "replace") for ln in lines[-n:]]


def log_doc(now, log_path=None, events_path=None):
    """What the owner's log viewer gets: [source, level, text] rows, oldest first."""
    rows, level = [], "info"
    for raw in tail_lines(log_path or SERVER_LOG, LOG_TAIL_LINES):
        m = LEVEL_RE.search(raw[:160]) if raw.startswith("[") else None
        if m:  # other lines (stack traces) keep the level of the line they belong to
            level = {"INFO": "info", "WARN": "warn"}.get(m.group(1), "error")
        text = clean_text(raw.rstrip("\r"))
        if text.strip():
            rows.append(["mc", level, text])
    for raw in tail_lines(events_path or os.path.join(RUN_DIR, "events.log"), AGENT_EVENT_LINES):
        ts, _, msg = raw.partition(" ")
        if not ts.isdigit() or len(ts) > 12 or not msg.strip():
            continue
        low = msg.lower()
        lvl = "error" if "failed" in low or "error" in low else \
            "warn" if "refus" in low or "unavailable" in low or "not deleting" in low or "can't" in low else "info"
        rows.append(["agent", lvl, clean_text(time.strftime("[%H:%M:%S] ", time.gmtime(int(ts))) + msg)])
    size = sum(len(json.dumps(r, separators=(",", ":"))) + 1 for r in rows)
    while rows and size > MAX_LOG_DOC - 200:  # too big: the oldest rows go first
        size -= len(json.dumps(rows.pop(0), separators=(",", ":"))) + 1
    return {"v": 1, "at": int(now), "lines": rows}


_logs = {"mono": None, "sent": 0.0, "digest": ""}


def logs_step():
    """Publish the log tail when it changed (and at least every REPORT_EVERY s). Never raises."""
    try:
        mono, now = int(time.monotonic()), time.time()
        if _logs["mono"] is not None and mono - _logs["mono"] < LOG_EVERY - 5:
            return
        _logs["mono"] = mono
        doc = log_doc(now)
        digest = hashlib.sha256(json.dumps(doc["lines"]).encode()).hexdigest()
        if digest == _logs["digest"] and now - _logs["sent"] < REPORT_EVERY:
            return
        body = json.dumps(doc, separators=(",", ":")).encode()
        req = urllib.request.Request(MD + "/guest-attributes/mclog/tail", data=body, headers=HDR, method="PUT")
        urllib.request.urlopen(req, timeout=10).read()
        _logs["digest"], _logs["sent"] = digest, now
    except Exception as exc:  # noqa: BLE001 - print only: logging here would change the log being published
        print(f"mc-agent: logs: {exc}", flush=True)


# ---- the container ---------------------------------------------------------------

def run(args, timeout=120):
    """Run a fixed argument list (never through a shell)."""
    try:
        return subprocess.run(args, capture_output=True, text=True, timeout=timeout, check=False)
    except (OSError, subprocess.TimeoutExpired) as exc:
        log(f"{args[:3]}: {exc}")
        return None


def container_running():
    r = run(["docker", "inspect", "-f", "{{.State.Status}}", "mc"], 30)
    return bool(r and r.returncode == 0 and r.stdout.strip() == "running")


def online_players():
    """Players online, or None if the server didn't answer (then assume someone might be)."""
    r = run(["docker", "exec", "mc", "mc-monitor", "status", "--host", "localhost", "--port", "25565",
             "--timeout", "5s"], 30)
    m = re.search(r"\bonline=(\d+)", r.stdout) if r and r.returncode == 0 else None
    return int(m.group(1)) if m else None


def container_run():
    """The server container's start time if it is running, "" if it isn't, None if docker didn't answer."""
    r = run(["docker", "inspect", "-f", "{{.State.Status}} {{.State.StartedAt}}", "mc"], 30)
    if not r:
        return None
    if r.returncode != 0:
        return "" if "No such object" in (r.stderr or "") else None
    status, _, started = r.stdout.strip().partition(" ")
    if status != "running":
        return ""
    return started if RUN_RE.fullmatch(started) else None


RCON_ACTIONS = {"say", "whitelist add", "whitelist remove", "op", "deop"}
RCON_FIXED = ("save-off", "save-all flush", "save-on")  # no arguments


def rcon(action, arg):
    assert action in RCON_ACTIONS
    if action != "say":
        assert USER_RE.fullmatch(arg)
    r = run(["docker", "exec", "mc", "rcon-cli", *action.split(), arg], 30)
    return bool(r and r.returncode == 0)


def rcon_fixed(cmd):
    assert cmd in RCON_FIXED
    r = run(["docker", "exec", "mc", "rcon-cli", *cmd.split()], 120)
    return bool(r and r.returncode == 0)


def compose(*args, timeout=300):
    r = run(["docker", "compose", "-f", COMPOSE, *args], timeout)
    if not r or r.returncode != 0:
        raise RuntimeError(f"docker compose {args[0]} failed: {(r.stderr if r else '')[-200:]}")


# ---- backups: the change marker and !backup ---------------------------------------

def read_int_file(path):
    try:
        with open(path) as f:
            v = f.read(32).strip()
        return int(v) if v.isdigit() and len(v) <= 15 else 0
    except OSError:
        return 0


class BackupWatch:
    """Runs in its own thread: keeps the change marker and watches the server log.

    The marker (`chg`) is the unix time the world last changed as far as the
    agent can tell: a player was online at the minute's check, a player joined
    (server log), or the agent switched, created or deleted a world. The backup
    function snapshots only when it has moved. `req` is the time of the last
    accepted !backup from an operator. Both go out in guest attribute mc/backup.
    """

    def __init__(self, log_path=None, chg_file=None):
        self.lock = threading.Lock()
        self.log_path = log_path or SERVER_LOG
        self.chg_file = chg_file or CHG_FILE
        self.chg = read_int_file(self.chg_file)
        self.req = 0
        self.ops = frozenset()
        self.dirty = True
        self._seen_log = False
        self._ino, self._pos, self._buf, self._skip = None, 0, b"", False
        self._wait_reply = 0.0

    def set_ops(self, players):
        self.ops = frozenset(p["name"].lower() for p in players if p["op"])

    def mark_changed(self, now=None):
        with self.lock:
            self.chg = max(self.chg, int(now or time.time()))
            self.dirty = True
            chg = self.chg
        try:
            write_atomic(self.chg_file, f"{chg}\n", 0o600)
        except OSError as exc:
            log(f"change marker not saved: {exc}")

    def read_lines(self):
        """Complete lines added to the server log since the last call.

        Lines already there when the agent starts are never replayed (an old
        !backup must not fire again); a new log file is read from its start.
        """
        # The container owns the logs folder: open_log refuses symlinks (folder and file) and
        # anything that isn't a regular file (a FIFO would block), and never blocks.
        fd = open_log(self.log_path)
        if fd is None:
            self._seen_log, self._ino = True, None
            return []
        try:
            st = os.fstat(fd)
            if not self._seen_log:
                self._seen_log, self._ino, self._pos = True, st.st_ino, st.st_size
                return []
            if st.st_ino != self._ino or st.st_size < self._pos:
                self._ino, self._pos, self._buf, self._skip = st.st_ino, 0, b"", False
            if st.st_size == self._pos:
                return []
            data = os.pread(fd, 262144, self._pos)
        finally:
            os.close(fd)
        self._pos += len(data)
        *lines, rest = (self._buf + data).split(b"\n")
        if self._skip and lines:  # the tail of an over-long line: not a line of its own
            lines, self._skip = lines[1:], False
        if len(rest) > 4096 or (self._skip and not lines):
            rest, self._skip = b"", True
        self._buf = rest
        return [ln.decode("utf-8", "replace").rstrip("\r") for ln in lines if len(ln) <= 4096]

    def handle_line(self, line, now):
        if JOIN_RE.fullmatch(line):
            self.mark_changed(now)
            return
        m = CHAT_BACKUP_RE.fullmatch(line)
        if not m:
            return
        if m.group(1).lower() not in self.ops:
            log("!backup from a player who isn't an operator: ignored")
            return
        if now - self.req < CHAT_COOLDOWN:
            if now - self._wait_reply >= 60:
                self._wait_reply = now
                rcon("say", SAY_BACKUP_WAIT)
            return
        rcon_fixed("save-all flush")
        with self.lock:
            self.req = int(now)
        self.mark_changed(now)
        rcon("say", SAY_BACKUP_OK)
        log(f"backup requested in chat by operator {m.group(1)}")

    def publish(self, force=False):
        with self.lock:
            if not (self.dirty or force):
                return
            state = {"v": 1, "at": int(time.time()), "chg": self.chg, "req": self.req}
            self.dirty = False
        if not put_guest("backup", state):
            self.dirty = True

    def run(self):
        sampled = published = 0.0
        while True:
            now = time.time()
            try:
                for line in self.read_lines():
                    self.handle_line(line, now)
                if now - sampled >= 60:
                    sampled = now
                    if container_running() and (online_players() or 0) > 0:
                        self.mark_changed(now)
                force = now - published >= 60
                self.publish(force)
                if force:
                    published = now
            except Exception as exc:  # noqa: BLE001 - keep watching
                log(f"backup watch: {exc}")
            time.sleep(2)


WATCH = None  # the running BackupWatch (None in `render` and in tests)


def world_changed():
    if WATCH:
        WATCH.mark_changed()


# ---- backups: the world .zip -------------------------------------------------------

_export = {"id": None, "state": None}  # reported in mc/state
_switching = False  # switch_world holds BUSY too; an export finishing meanwhile must leave it


def parse_export(raw):
    """The page's request (metadata mc-export) for a .zip of the current world, re-validated."""
    try:
        e = json.loads(raw) if raw else None
    except ValueError:
        return None
    if not isinstance(e, dict) or e.get("v") != 1:
        return None
    eid, url, mx = e.get("id"), e.get("url"), e.get("max_bytes")
    if not (isinstance(eid, str) and EXPORT_ID_RE.fullmatch(eid) and valid_world_name(e.get("world"))
            and isinstance(url, str) and EXPORT_URL_RE.fullmatch(url) and f"-{eid}.zip?" in url
            and isinstance(mx, int) and not isinstance(mx, bool) and 0 < mx <= 10**12):
        return None
    return {"id": eid, "url": url, "max_bytes": mx, "world": e["world"]}


def world_dirs(world, data=None):
    """The world's folder and its dimension folders (real directories only)."""
    data = data or DATA
    paths = [os.path.join(data, n) for n in (world, world + "_nether", world + "_the_end")]
    return [p for p in paths if os.path.isdir(p) and not os.path.islink(p)]


def zip_world(world, dest, data=None, touch=lambda: None):
    data = data or DATA
    with zipfile.ZipFile(dest, "w", zipfile.ZIP_DEFLATED, compresslevel=1, allowZip64=True) as z:
        for top in world_dirs(world, data):
            for root, dirs, files in os.walk(top):
                dirs[:] = sorted(d for d in dirs if not os.path.islink(os.path.join(root, d)))
                for f in sorted(files):
                    p = os.path.join(root, f)
                    if f == "session.lock" or os.path.islink(p) or not os.path.isfile(p):
                        continue
                    try:
                        z.write(p, os.path.relpath(p, data))
                    except OSError as exc:
                        log(f"export: skipped a file ({exc})")
                touch()


def upload_zip(path, url, max_bytes, touch=lambda: None):
    """PUT the file to the signed URL (already checked against EXPORT_URL_RE)."""
    m = EXPORT_URL_RE.fullmatch(url)
    conn = http.client.HTTPSConnection("storage.googleapis.com", timeout=120)
    try:
        conn.putrequest("PUT", m.group(1))
        conn.putheader("Content-Length", str(os.path.getsize(path)))
        conn.putheader("Content-Type", "application/zip")
        conn.putheader("x-goog-content-length-range", f"0,{max_bytes}")
        conn.endheaders()
        with open(path, "rb") as f:
            for i, chunk in enumerate(iter(lambda: f.read(1 << 20), b"")):
                conn.send(chunk)
                if i % 64 == 0:
                    touch()
        r = conn.getresponse()
        r.read(2000)
        if r.status != 200:
            log(f"export: upload refused (HTTP {r.status})")
        return r.status == 200
    finally:
        conn.close()


def do_export(exp, applied, set_state):
    """Zip the current world and upload it. Returns the final state (one of EXPORT_STATES)."""
    world = exp["world"]
    if world != applied["world"] or world_dir_state(world) != "world":
        return "failed"

    def touch():  # holds mc-autooff off while this runs (see autooff.sh)
        open(BUSY, "w").close()
    try:
        need = sum(tree_bytes(p) for p in world_dirs(world))
        if need > exp["max_bytes"]:
            return "too_big"
        st = os.statvfs(MNT)
        if st.f_bavail * st.f_frsize < need + EXPORT_SPARE:
            return "no_space"
        shutil.rmtree(EXPORT_DIR, ignore_errors=True)
        os.makedirs(EXPORT_DIR, 0o700)
        dest = os.path.join(EXPORT_DIR, exp["id"] + ".zip")
        touch()
        set_state("zipping")
        live = container_running()
        if live:  # a consistent copy: flush, and hold autosave off while reading
            rcon_fixed("save-off")
            rcon_fixed("save-all flush")
        try:
            zip_world(world, dest, touch=touch)
        finally:
            if live:
                rcon_fixed("save-on")
        if os.path.getsize(dest) > exp["max_bytes"]:
            return "too_big"
        set_state("uploading")
        return "done" if upload_zip(dest, exp["url"], exp["max_bytes"], touch) else "failed"
    except (OSError, zipfile.BadZipFile, zipfile.LargeZipFile, http.client.HTTPException, ValueError) as exc:
        log(f"export failed: {exc}")
        return "failed"
    finally:
        shutil.rmtree(EXPORT_DIR, ignore_errors=True)
        if not _switching:
            try:
                os.remove(BUSY)
            except OSError:
                pass


def run_export(exp, applied):
    """The export thread: zipping and uploading a big world takes minutes, and settings
    changes, world switches and the usage stats must not wait for it."""
    def set_state(state):
        _export.update(id=exp["id"], state=state)
        report_again()
    log(f"export {exp['id']}: zipping {exp['world']}")
    try:
        final = do_export(exp, applied, set_state)
    except Exception as exc:  # noqa: BLE001 - always end in a final state
        log(f"export failed: {exc}")
        final = "failed"
    set_state(final)
    log(f"export {exp['id']}: {final}")


def read_last_export():
    try:
        with open(EXPORT_LAST) as f:
            v = f.read(32).strip()
        return v if EXPORT_ID_RE.fullmatch(v) else None
    except OSError:
        return None


# ---- applying ----------------------------------------------------------------------

def load_cfg(attrs):
    defaults = parse_defaults(attrs.get("mc-defaults"))
    return effective_config(attrs.get("mc-config"), defaults)


def load_applied():
    try:
        with open(APPLIED) as f:
            a = json.load(f)
        if isinstance(a, dict) and valid_world_name(a.get("world")):
            return {"rev": a.get("rev", 0) if isinstance(a.get("rev"), int) else 0, "world": a["world"],
                    "players": clean_players(a.get("players")),
                    "error": a.get("error") if a.get("error") in ERROR_CODES else None}
    except (OSError, ValueError):
        pass
    return None


def save_applied(applied):
    os.makedirs(RUN_DIR, exist_ok=True)
    write_atomic(APPLIED, json.dumps(applied), 0o600)


def choose_world(cfg, fallback):
    if usable_target(cfg["world"]):
        return cfg["world"]
    log(f"refusing world {cfg['world']!r}: its folder isn't a world")
    return fallback if fallback and usable_target(fallback) else None


def world_settings(cfg, name):
    return cfg["worlds"].get(name) or {"seed": "", "mode": "survival", "difficulty": "normal",
                                      "level_type": "normal", "hardcore": False, "created": 0}


def read_env(path=None):
    """LEVEL / WHITELIST / OPS from an existing world.env, re-validated."""
    vals = {}
    with open(path or WORLD_ENV) as f:
        for line in f:
            k, sep, v = line.rstrip("\n").partition("=")
            if sep:
                vals[k] = v
    world = vals.get("LEVEL")
    if not valid_world_name(world):
        raise ValueError("no valid LEVEL")
    ops = set(filter(None, vals.get("OPS", "").split(",")))
    players = clean_players([{"name": n, "op": n in ops} for n in vals.get("WHITELIST", "").split(",") if n])
    return world, players


def do_render(tries=10):
    """Before the server starts: deletions, then world.env.

    Fails closed: if the settings can't be read, the previous world.env (and
    its allowlist) is kept and nothing is deleted. The running agent applies
    the real settings as soon as metadata answers (rev -1 never matches).
    """
    os.makedirs(RUN_DIR, exist_ok=True)
    attrs = None
    for i in range(tries):
        try:
            attrs, _ = get_attributes()
            break
        except (urllib.error.URLError, OSError, ValueError) as exc:
            log(f"metadata unavailable ({exc}); retrying")
            time.sleep(3)
    if attrs is None:
        try:
            world, players = read_env()
        except (OSError, ValueError) as exc:
            # First boot and no settings: don't start a server with a guessed allowlist.
            raise SystemExit(f"mc-agent: no settings and no previous world.env ({exc})")
        save_applied({"rev": -1, "world": world, "players": players})
        log(f"keeping the previous world.env ({world})")
        return
    cfg = load_cfg(attrs)
    world = choose_world(cfg, None) or parse_defaults(attrs.get("mc-defaults"))["world"]
    # The requested world's folder isn't a world (e.g. a mod's folder): boot
    # the default instead and tell the page (via applied.json -> do_run).
    error = None if world == cfg["world"] else "world_refused"
    if not usable_target(world):
        raise SystemExit(f"mc-agent: world folder {world!r} isn't a world; not starting")
    for name in cfg["delete"]:
        delete_world(name, {world})
    prepare_world_dir(world)
    write_atomic(WORLD_ENV, render_env(world, world_settings(cfg, world), cfg["players"]))
    save_applied({"rev": cfg["rev"], "world": world, "players": cfg["players"], "error": error})
    log(f"rendered world.env for {world} (rev {cfg['rev']})" + (f"; refused {cfg['world']!r}" if error else ""))


def apply_players(old, new):
    """Live allowlist/ops changes through rcon. Returns True if all succeeded."""
    before = {p["name"].lower(): p for p in old}
    after = {p["name"].lower(): p for p in new}
    ok = True
    for k, p in after.items():
        if k not in before:
            ok &= rcon("whitelist add", p["name"])
        if p["op"] and not (before.get(k) or {}).get("op"):
            ok &= rcon("op", p["name"])
        if not p["op"] and (before.get(k) or {}).get("op"):
            ok &= rcon("deop", p["name"])
    for k, p in before.items():
        if k not in after:
            if p["op"]:
                ok &= rcon("deop", p["name"])
            ok &= rcon("whitelist remove", p["name"])
    return ok


def switch_world(applied, cfg, target):
    """Countdown (if players are online), save & stop, restart on target.

    Progress is reported with the new rev (picked up) and the old world (still
    running), so the page can show the countdown and knows when it's done.
    """
    global _switching
    picked = dict(applied, rev=cfg["rev"])
    _switching = True
    open(BUSY, "w").close()
    try:
        online = online_players() if container_running() else 0
        if online is None or online > 0:
            for i, n in enumerate(COUNTDOWN):
                report(picked, "warn", n, rescan=False)
                rcon("say", f"Switching to world {target} in {n} second{'s' if n != 1 else ''}")
                time.sleep(n - (COUNTDOWN[i + 1] if i + 1 < len(COUNTDOWN) else 0))
            rcon("say", "Saving the world. Rejoin in a few minutes!")
        report(picked, "stopping", rescan=False)
        stop_map_render()  # never two JVMs at once; the map catches up after the next session
        compose("stop", "-t", "60", timeout=120)
        prepare_world_dir(target)
        write_atomic(WORLD_ENV, render_env(target, world_settings(cfg, target), cfg["players"]))
        report(dict(picked, world=target), "starting", rescan=False)
        compose("up", "-d", "--force-recreate", timeout=600)
    finally:
        _switching = False
        try:
            os.remove(BUSY)
        except OSError:
            pass


def apply(cfg, applied):
    """Bring the server in line with cfg. Returns the new applied record."""
    target = choose_world(cfg, applied["world"]) or applied["world"]
    error = None
    if target != applied["world"]:
        log(f"switching {applied['world']} -> {target} (rev {cfg['rev']})")
        switch_world(applied, cfg, target)
        world_changed()
    else:
        if [p for p in cfg["players"]] != applied["players"]:
            write_atomic(WORLD_ENV, render_env(target, world_settings(cfg, target), cfg["players"]))
            if container_running() and not apply_players(applied["players"], cfg["players"]):
                error = "players_later"
    for name in cfg["delete"]:
        if world_dir_state(name) != "missing" and delete_world(name, {target, cfg["world"]}):
            world_changed()
    if target != cfg["world"]:
        log(f"world {cfg['world']!r} can't be used: its folder isn't a world")
        error = "world_refused"
    new = {"rev": cfg["rev"], "world": target, "players": cfg["players"], "error": error}
    save_applied(new)
    return new, error


def do_run():
    while not os.path.exists(ARMED):
        time.sleep(5)
    applied = load_applied()
    if applied is None:  # render didn't run this boot (shouldn't happen)
        do_render()
        applied = load_applied() or {"rev": 0, "world": "world", "players": []}
    etag, error = None, applied.get("error")  # e.g. a world refused at boot by render
    global WATCH
    WATCH = BackupWatch()
    WATCH.set_ops(applied["players"])
    threading.Thread(target=WATCH.run, name="backup-watch", daemon=True).start()
    if container_running():
        rcon_fixed("save-on")  # in case a previous agent died between save-off and save-on
    last_export, exporting = read_last_export(), None
    report(applied, "error" if error else "idle", error=error)
    last = time.time()
    while True:
        stats_step()
        logs_step()
        try:
            # A short long-poll, so the log is looked at every STATS_EVERY seconds.
            attrs, etag = get_attributes(etag, wait=STATS_EVERY)
        except (urllib.error.URLError, OSError, ValueError) as exc:
            log(f"metadata: {exc}")
            time.sleep(10)
            etag = None
            continue
        cfg = load_cfg(attrs)
        note_players(applied["world"])
        if cfg["rev"] != applied["rev"]:
            try:
                applied, error = apply(cfg, applied)
            except Exception as exc:  # noqa: BLE001 - report, keep running
                log(f"apply failed: {exc}")
                error = "apply_failed"
                applied = dict(applied, rev=cfg["rev"], error=error)
                report(applied, "error", error=error)
                last = time.time()
                continue
            WATCH.set_ops(applied["players"])
            report(applied, "error" if error else "idle", error=error)
            last = time.time()
        exp = parse_export(attrs.get("mc-export"))
        if exp and exp["id"] != last_export and not (exporting and exporting.is_alive()):
            last_export = exp["id"]  # one at a time; never the same one twice
            write_atomic(EXPORT_LAST, exp["id"] + "\n", 0o600)
            exporting = threading.Thread(target=run_export, args=(exp, dict(applied)), name="export", daemon=True)
            exporting.start()
        if time.time() - last >= REPORT_EVERY:
            report(applied, "error" if error else "idle", error=error)
            last = time.time()


# ---- web map (BlueMap CLI) ---------------------------------------------------------
# After a session in which players were online, and once the server has
# stopped, mc-autooff runs `mc-agent map` before powering the VM off:
#   1. worlds with a change marker are rendered with the BlueMap CLI. BlueMap
#      keeps its own render state, so only changed regions are redrawn and an
#      interrupted render carries on next time;
#   2. the result is copied to the private map bucket, which the start page
#      serves to anyone holding the friend or owner key.
# Everything is bounded by the time box in the mc-map metadata key (and
# mc-autooff kills this process if it overruns), so the VM always powers off.
#
# Layout (the parent is root's; BlueMap's user owns only data/ and web/):
#   /mnt/world/map/cli/     the pinned CLI jar (root's, mounted read-only)
#   /mnt/world/map/config/  generated on every run (root's, mounted read-only)
#   /mnt/world/map/data/    BlueMap's working files
#   /mnt/world/map/web/     BlueMap's output: maps/<map id>/...

MAP_DIR = MNT + "/map"
MAP_WEB = MAP_DIR + "/web"
MAP_BUSY = "/run/mc-map.busy"                 # a map update is running (shown on the page)
MAP_PENDING = STATE_DIR + "/map-upload-pending"   # the bucket may be behind /mnt/world/map/web
MAP_CONTAINER = "mc-map"
MAP_KEY = "mc-map"
RELEASES = "https://github.com/BlueMap-Minecraft/BlueMap/releases/download"
GCS = "https://storage.googleapis.com"
MAX_JAR = 50_000_000
MAX_MAP_FILE = 24 * 1024 * 1024    # the page refuses larger objects too
MAX_MAP_FILES = 400_000
MAP_MIN_FREE_MB = 2048             # the render is stopped before the world disk has less than this free
MAP_WATCH_EVERY = 5                # seconds between looks at the disk while BlueMap runs
MAP_SIZE_EVERY = 30                # seconds between measurements of the map's own size
MAP_ABORT = "/run/mc-map.abort"    # the server is starting again: stop rendering
GUARD_RULE = ["-p", "tcp", "-d", "169.254.169.254", "!", "--dport", "53", "-j", "REJECT"]
UPLOAD_THREADS = 8

BUCKET_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{1,61}[a-z0-9]\Z")
VERSION_RE = re.compile(r"^[0-9]{1,3}(\.[0-9]{1,3}){1,2}\Z")
SHA256_RE = re.compile(r"^[0-9a-f]{64}\Z")
# The Java image is always pinned by digest: a tag alone can change under us.
IMAGE_RE = re.compile(r"^[a-z0-9][a-z0-9._/-]{0,127}(:[A-Za-z0-9_][A-Za-z0-9._-]{0,127})?@sha256:[0-9a-f]{64}\Z")
# Map ids: the world's name for the overworld, plus a suffix for the other two.
# World names can't contain "_", so ids never collide.
TILE = r"x-?[0-9](?:/[0-9]){0,8}/z-?[0-9](?:/[0-9]){0,8}"
MAP_FILE_RE = re.compile(
    r"^maps/[a-z0-9][a-z0-9-]{1,31}(?:_nether|_end)?/"
    r"(?:settings\.json|textures\.json\.gz|tiles/0/" + TILE + r"\.prbm\.gz|tiles/[1-9]/" + TILE + r"\.png)\Z")
# (suffix, dimension, where its region files are: old layout, 26.1+ layout, extra map settings)
DIMENSIONS = (
    ("", "minecraft:overworld", ("region", "dimensions/minecraft/overworld/region"), ""),
    ("_nether", "minecraft:the_nether", ("DIM-1/region", "dimensions/minecraft/the_nether/region"),
     'sky-color: "#290000"\nvoid-color: "#150000"\nambient-light: 0.6\nremove-caves-below-y: -10000\n'
     "cave-detection-ocean-floor: 10000\n"
     "render-mask: [\n  {}\n  { subtract: true, min-y: 90, max-y: 127 }\n]\n"),   # no bedrock ceiling
    ("_end", "minecraft:the_end", ("DIM1/region", "dimensions/minecraft/the_end/region"),
     'sky-color: "#080010"\nvoid-color: "#080010"\nambient-light: 0.6\nremove-caves-below-y: -10000\n'
     "cave-detection-ocean-floor: 10000\n"),
)


def parse_map(raw):
    """The mc-map metadata key (written by terraform), validated. None = no map."""
    try:
        m = json.loads(raw) if raw else None
    except ValueError:
        return None
    if not isinstance(m, dict) or m.get("enabled") is not True:
        return None
    minutes, mc, max_gb = m.get("minutes"), m.get("mc_version", ""), m.get("max_gb")
    ok = (isinstance(m.get("bucket"), str) and BUCKET_RE.fullmatch(m["bucket"])
          and isinstance(m.get("version"), str) and VERSION_RE.fullmatch(m["version"])
          and isinstance(m.get("sha256"), str) and SHA256_RE.fullmatch(m["sha256"])
          and isinstance(m.get("image"), str) and IMAGE_RE.fullmatch(m["image"])
          and isinstance(minutes, int) and not isinstance(minutes, bool) and 3 <= minutes <= 60
          and isinstance(max_gb, int) and not isinstance(max_gb, bool) and 1 <= max_gb <= 500)
    if not ok:
        log("mc-map metadata is invalid: no map")
        return None
    return {"bucket": m["bucket"], "version": m["version"], "sha256": m["sha256"], "image": m["image"],
            "minutes": minutes, "max_gb": max_gb,
            # Only a plain release number is passed on; anything else (LATEST, a snapshot) lets BlueMap choose.
            "mc_version": mc if isinstance(mc, str) and VERSION_RE.fullmatch(mc) else ""}


# -- change marker --

def mark_changed(world, changed=None):
    changed = changed or CHANGED_DIR
    if not valid_world_name(world):
        return
    try:
        os.makedirs(changed, exist_ok=True)
        with open(os.path.join(changed, world), "w"):
            pass
    except OSError as exc:
        log(f"change marker: {exc}")


def changed_worlds(changed=None, data=None):
    """{world: marker mtime} for worlds that still exist. Markers of deleted worlds are dropped."""
    changed = changed or CHANGED_DIR
    out = {}
    try:
        names = sorted(os.listdir(changed))
    except OSError:
        return out
    for n in names:
        p = os.path.join(changed, n)
        if not valid_world_name(n) or os.path.islink(p) or not os.path.isfile(p):
            continue
        if world_dir_state(n, data) != "world":
            _unlink(p)
            continue
        out[n] = os.lstat(p).st_mtime_ns
    return out


def clear_changed(worlds, changed=None):
    """Remove markers that weren't touched again since changed_worlds() read them."""
    changed = changed or CHANGED_DIR
    for n, seen in worlds.items():
        p = os.path.join(changed, n)
        try:
            if os.lstat(p).st_mtime_ns == seen:
                os.remove(p)
        except OSError:
            pass


_noted = [0.0]


def note_players(world, every=30):
    """Called from the run loop: leave a change marker when someone joins (seen
    in the server log, so even a short visit counts) and while anyone is online."""
    if _joined[0]:
        _joined[0] = False
        mark_changed(world)
    if time.time() - _noted[0] < every:
        return
    _noted[0] = time.time()
    if container_running() and (online_players() or 0) > 0:
        mark_changed(world)


def forget_world(name):
    """A world was deleted: drop its marker and have the next map update remove its maps."""
    _unlink(os.path.join(CHANGED_DIR, name))
    if os.path.isdir(MAP_WEB):
        _touch(MAP_PENDING)


def map_busy(limit=7200):
    try:
        return time.time() - os.lstat(MAP_BUSY).st_mtime < limit
    except OSError:
        return False


def stop_map_render():
    """The server is about to start again: a render still running must not share the VM's memory with it."""
    if map_busy():
        log("map: stopping the render (the server is starting again)")
        _touch(MAP_ABORT)
        run(["docker", "kill", MAP_CONTAINER], 30)


def _unlink(path):
    try:
        os.remove(path)
    except OSError:
        pass


def _touch(path):
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w"):
            pass
    except OSError as exc:
        log(f"{path}: {exc}")


# -- rendering --

def world_maps(world, data=None):
    """[(map id, dimension, extra settings)] for the dimensions that have region files."""
    data = data or DATA
    out = []
    for suffix, dim, folders, extra in DIMENSIONS:
        for folder in folders:
            try:
                if any(f.endswith(".mca") for f in os.listdir(os.path.join(data, world, folder))):
                    out.append((world + suffix, dim, extra))
                    break
            except OSError:
                pass
    return out


def map_conf(world, dim, sorting, extra):
    """One BlueMap map config. `world` has passed valid_world_name; the rest are constants."""
    return (f'world: "/data/{world}"\ndimension: "{dim}"\nname: "{world}"\nsorting: {sorting}\n'
            f'storage: "file"\n{extra}')


def write_map_config(maps, config=None):
    """Regenerate BlueMap's config folder for this run: only the maps to render."""
    config = config or MAP_DIR + "/config"
    if os.path.islink(config):
        os.remove(config)
    shutil.rmtree(config, ignore_errors=True)
    for sub in ("maps", "storages", "packs"):
        os.makedirs(os.path.join(config, sub))
    files = {
        # accept-download: BlueMap fetches the Minecraft client jar from Mojang
        # for its block models and textures (see README > Web map).
        "core.conf": 'accept-download: true\ndata: "/map/data"\nrender-thread-count: 0\n'
                     "scan-for-mod-resources: false\nmetrics: false\n",
        # The viewer is served by the start page, not generated here.
        "webapp.conf": 'enabled: false\nwebroot: "/map/web"\n',
        "webserver.conf": 'enabled: false\nwebroot: "/map/web"\n',
        "storages/file.conf": 'storage-type: file\nroot: "/map/web/maps"\ncompression: gzip\n',
    }
    for i, (world, map_id, dim, extra) in enumerate(maps):
        files[f"maps/{map_id}.conf"] = map_conf(world, dim, i, extra)
    for rel, text in files.items():
        write_atomic(os.path.join(config, rel), text)


def sha256_file(path):
    h = hashlib.sha256()
    try:
        with open(path, "rb") as f:
            for chunk in iter(lambda: f.read(1 << 20), b""):
                h.update(chunk)
    except OSError:
        return None
    return h.hexdigest()


def ensure_cli(m, cli=None):
    """Path of the BlueMap CLI jar with the pinned SHA-256 (downloaded if needed), or None."""
    cli = cli or MAP_DIR + "/cli"
    path = os.path.join(cli, f"bluemap-{m['version']}-cli.jar")
    if sha256_file(path) == m["sha256"]:
        return path
    url = f"{RELEASES}/v{m['version']}/bluemap-{m['version']}-cli.jar"
    try:
        os.makedirs(cli, exist_ok=True)
        with urllib.request.urlopen(url, timeout=60) as r:
            body = r.read(MAX_JAR + 1)
    except (urllib.error.URLError, OSError, ValueError) as exc:
        log(f"map: downloading the BlueMap CLI failed: {exc}")
        return None
    if len(body) > MAX_JAR or hashlib.sha256(body).hexdigest() != m["sha256"]:
        log("map: the downloaded BlueMap CLI doesn't match the pinned SHA-256; not using it")
        return None
    for old in os.listdir(cli):
        _unlink(os.path.join(cli, old))
    tmp = path + ".tmp"
    with open(tmp, "wb") as f:
        f.write(body)
    os.chmod(tmp, 0o644)
    os.replace(tmp, path)
    log(f"map: downloaded BlueMap CLI {m['version']}")
    return path


def map_user(data=None):
    """uid:gid BlueMap runs as: the owner of /data (the server's user), never root."""
    st = os.stat(data or DATA)
    return (st.st_uid or 1000), (st.st_gid or 1000)


def map_heap_mb():
    try:
        total = os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES") // (1 << 20)
    except (ValueError, OSError):
        total = 2048
    return max(512, min(4096, total // 2))


def map_docker_args(m, jar, uid, gid, heap_mb):
    """The one `docker run` for a render. Every variable part has been validated."""
    args = ["docker", "run", "--rm", "--name", MAP_CONTAINER, "--user", f"{uid}:{gid}",
            "--cap-drop", "ALL", "--security-opt", "no-new-privileges", "--read-only", "--tmpfs", "/tmp",
            "--memory", f"{heap_mb + 1024}m", "--pids-limit", "1024",
            "--entrypoint", "java",
            "-v", DATA + ":/data:ro", "-v", jar + ":/bluemap-cli.jar:ro",
            "-v", MAP_DIR + "/config:/map/config:ro",
            "-v", MAP_DIR + "/data:/map/data", "-v", MAP_WEB + ":/map/web",
            m["image"], f"-Xmx{heap_mb}m", "-jar", "/bluemap-cli.jar", "-c", "/map/config"]
    if m["mc_version"]:
        args += ["-v", m["mc_version"]]
    return args + ["-r"]


def free_mb(path=None):
    """Free space on the world disk in MB, or None if it can't be read."""
    try:
        st = os.statvfs(path or MNT)
        return st.f_bavail * st.f_frsize // 1_000_000
    except OSError:
        return None


def tree_mb(path=None):
    """Size of everything the map keeps on the world disk, in MB (what the files occupy; symlinks not followed)."""
    total = 0
    for root, _dirs, files in os.walk(path or MAP_DIR):
        for f in files:
            try:
                total += os.lstat(os.path.join(root, f)).st_blocks * 512
            except OSError:
                pass
    return total // 1_000_000


def disk_guard(max_gb, map_dir=None, mnt=None):
    """A check to call while BlueMap runs: None, or why the render must stop now.

    The map lives on the same disk as the worlds, so it has a budget
    (map_max_gb) and must always leave MAP_MIN_FREE_MB free. Free space is
    read on every call; the map's own size (a walk over its files) at most
    every MAP_SIZE_EVERY seconds.
    """
    sized = [0.0]

    def check():
        free = free_mb(mnt)
        if free is not None and free < MAP_MIN_FREE_MB:
            return f"only {free} MB free on the world disk"
        if time.time() - sized[0] >= MAP_SIZE_EVERY:
            size = tree_mb(map_dir)
            sized[0] = time.time()
            if size > max_gb * 1000:
                return f"the map takes {size} MB, over its {max_gb} GB limit (map_max_gb)"
        return None
    return check


def run_render(args, seconds, guard):
    """Run BlueMap. (exit code, last output, why it was stopped or None). Never through a shell."""
    try:
        proc = subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    except OSError as exc:
        return None, "", str(exc)
    until, why, out = time.time() + seconds, None, ""
    while True:
        try:
            out, _ = proc.communicate(timeout=MAP_WATCH_EVERY)
            break
        except subprocess.TimeoutExpired:
            if os.path.exists(MAP_ABORT):
                why = "the server is starting again"
            elif time.time() >= until:
                why = "the time limit"
            else:
                why = guard()
            if why:
                run(["docker", "kill", MAP_CONTAINER], 30)
                proc.kill()
                out, _ = proc.communicate()
                break
    return proc.returncode, (out or "")[-600:], why


def guard_ok():
    """Containers are barred from the metadata server (startup script). No rule, no render:
    BlueMap must never be able to fetch the VM's token."""
    r = run(["iptables", "-w", "5", "-C", "DOCKER-USER"] + GUARD_RULE, 30)
    return bool(r and r.returncode == 0)


def render_maps(m, worlds, until):
    """Render every dimension of `worlds`. True only if BlueMap finished cleanly in time."""
    maps = [(w, map_id, dim, extra) for w in worlds for map_id, dim, extra in world_maps(w)]
    if not maps:
        return True
    guard = disk_guard(m["max_gb"])
    why = guard()
    if why:
        log(f"map: not rendering: {why}")
        return False
    if not guard_ok():
        log("map: not rendering: the rule that keeps containers away from the metadata server is missing")
        return False
    jar = ensure_cli(m)
    if not jar:
        return False
    uid, gid = map_user()
    write_map_config(maps)
    for d in (MAP_DIR + "/data", MAP_WEB):
        if os.path.islink(d):
            os.remove(d)
        os.makedirs(d, exist_ok=True)
        os.chown(d, uid, gid)
    run(["docker", "rm", "-f", MAP_CONTAINER], 60)
    left = until - time.time()
    if left < 30:
        log("map: no time left to render")
        return False
    log(f"map: rendering {', '.join(i for _, i, _, _ in maps)} (at most {int(left)}s)")
    code, out, why = run_render(map_docker_args(m, jar, uid, gid, map_heap_mb()), left, guard)
    if why:  # stopped by us (or docker missing): make sure nothing keeps running
        run(["docker", "rm", "-f", MAP_CONTAINER], 30)
        log(f"map: render stopped: {why}; it carries on after the next session")
        return False
    if code != 0:
        log(f"map: BlueMap exited with {code}: {out}")
        return False
    log("map: render finished")
    return True


# -- the bucket --

def _is_real_dir(path):
    try:
        return stat.S_ISDIR(os.lstat(path).st_mode)
    except OSError:
        return False


def prune_maps(web=None, data=None):
    """Remove rendered maps whose world no longer exists (the upload then removes them from the bucket)."""
    web = web or MAP_WEB
    maps = os.path.join(web, "maps")
    if not _is_real_dir(web) or not _is_real_dir(maps):
        return
    for n in sorted(os.listdir(maps)):
        p = os.path.join(maps, n)
        world = re.sub(r"(_nether|_end)\Z", "", n)
        if valid_world_name(world) and world_dir_state(world, data) == "world":
            continue
        if _is_real_dir(p):
            shutil.rmtree(p, ignore_errors=True)
            log(f"map: removed the map {n!r} (no such world)")
        else:
            _unlink(p)


def local_map_files(web=None):
    """{object name: (path, size, mtime)} for BlueMap's output. Only expected names; no symlinks."""
    web = web or MAP_WEB
    out = {}
    if not _is_real_dir(web) or not _is_real_dir(os.path.join(web, "maps")):
        return out
    for root, dirs, files in os.walk(os.path.join(web, "maps")):
        dirs[:] = sorted(d for d in dirs if d not in ("rstate", "live") and _is_real_dir(os.path.join(root, d)))
        for f in files:
            path = os.path.join(root, f)
            name = os.path.relpath(path, web).replace(os.sep, "/")
            try:
                st = os.lstat(path)
            except OSError:
                continue
            if MAP_FILE_RE.fullmatch(name) and stat.S_ISREG(st.st_mode) and 0 < st.st_size <= MAX_MAP_FILE:
                out[name] = (path, st.st_size, st.st_mtime)
                if len(out) >= MAX_MAP_FILES:
                    return out
    return out


def _rfc3339(ts):
    try:
        return datetime.fromisoformat(ts.replace("Z", "+00:00")).timestamp()
    except (AttributeError, ValueError):
        return 0.0


def sync_plan(local, remote):
    """What to upload and what to delete so the bucket matches `local`.

    remote: {name: (size, updated)}. A file is uploaded if the bucket doesn't
    have it, its size differs, or it changed after the bucket's copy was
    written. settings.json goes last: it is what makes a map show up on the page.
    """
    up = [n for n, (_, size, mtime) in local.items()
          if n not in remote or remote[n][0] != size or mtime > remote[n][1]]
    up.sort(key=lambda n: (n.endswith("/settings.json"), n))
    return up, sorted(n for n in remote if n not in local)


class Bucket:
    """The few Cloud Storage calls the upload needs, as the VM's service account."""

    def __init__(self, bucket):
        self.bucket = bucket
        self._token, self._at, self._lock = None, 0.0, threading.Lock()

    def token(self):
        with self._lock:
            if not self._token or time.time() - self._at > 300:
                req = urllib.request.Request(MD + "/service-accounts/default/token", headers=HDR)
                with urllib.request.urlopen(req, timeout=10) as r:
                    self._token = json.loads(r.read(100_000))["access_token"]
                self._at = time.time()
            return self._token

    def _call(self, method, url, data=None, timeout=60):
        headers = {"Authorization": "Bearer " + self.token()}
        if data is not None:
            headers["Content-Type"] = "application/octet-stream"
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.read(10_000_000)

    def list(self):
        out, page = {}, ""
        while True:
            q = {"prefix": "maps/", "maxResults": "1000", "fields": "items(name,size,updated),nextPageToken"}
            if page:
                q["pageToken"] = page
            j = json.loads(self._call("GET", f"{GCS}/storage/v1/b/{self.bucket}/o?" + urllib.parse.urlencode(q)))
            for it in j.get("items") or []:
                if isinstance(it.get("name"), str):
                    size = it.get("size")
                    out[it["name"]] = (int(size) if isinstance(size, str) and size.isdigit() else -1,
                                       _rfc3339(it.get("updated")))
            page = j.get("nextPageToken")
            if not page or len(out) > 2 * MAX_MAP_FILES:
                return out

    def upload(self, name, path):
        # Not through a symlink, whatever happened to the path since it was listed.
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
        with os.fdopen(fd, "rb") as f:
            if not stat.S_ISREG(os.fstat(f.fileno()).st_mode):
                raise OSError("not a regular file")
            data = f.read(MAX_MAP_FILE + 1)
        if len(data) > MAX_MAP_FILE:
            raise OSError("file grew past the size limit")
        q = urllib.parse.urlencode({"uploadType": "media", "name": name})
        self._call("POST", f"{GCS}/upload/storage/v1/b/{self.bucket}/o?{q}", data=data)

    def delete(self, name):
        try:
            self._call("DELETE", f"{GCS}/storage/v1/b/{self.bucket}/o/{urllib.parse.quote(name, safe='')}")
        except urllib.error.HTTPError as exc:
            if exc.code != 404:
                raise


def sync_bucket(bucket, deadline, web=None):
    """Make the bucket match BlueMap's output. True if it finished; False if time ran out or a call failed."""
    local = local_map_files(web)
    try:
        up, gone = sync_plan(local, bucket.list())
    except (urllib.error.URLError, OSError, ValueError, KeyError) as exc:
        log(f"map: listing the bucket failed: {exc}")
        return False
    failed = []

    def each(fn, names):
        def one(n):
            for attempt in (1, 2):  # one retry: a dropped connection shouldn't cost a whole session
                if time.time() >= deadline:
                    return False
                try:
                    fn(n)
                    return True
                except (urllib.error.URLError, OSError, ValueError, KeyError) as exc:
                    if attempt == 2:
                        failed.append(f"{n}: {exc}")
            return False
        with concurrent.futures.ThreadPoolExecutor(UPLOAD_THREADS) as pool:
            return all(list(pool.map(one, names)))

    # settings.json files (sorted last) only once every tile before them is up.
    tiles = [n for n in up if not n.endswith("/settings.json")]
    ok = each(lambda n: bucket.upload(n, local[n][0]), tiles)
    ok = ok and each(lambda n: bucket.upload(n, local[n][0]), [n for n in up if n.endswith("/settings.json")])
    ok = ok and each(bucket.delete, gone)
    if failed:
        log(f"map: {len(failed)} bucket calls failed, e.g. {failed[0][:300]}")
    log(f"map: bucket {'up to date' if ok else 'not finished'} ({len(up)} to upload, {len(gone)} to remove)")
    return ok


def do_map():
    """Render changed worlds and upload the result, inside the time box. Never raises."""
    start = time.time()
    attrs = None
    for _ in range(3):
        try:
            attrs, _etag = get_attributes()
            break
        except (urllib.error.URLError, OSError, ValueError) as exc:
            log(f"metadata unavailable ({exc}); retrying")
            time.sleep(3)
    m = parse_map((attrs or {}).get(MAP_KEY))
    if not m:
        return
    worlds = changed_worlds()
    if not worlds and not os.path.exists(MAP_PENDING):
        log("map: no world changed since the last update")
        return
    # mc-autooff kills this process at minutes*60; stop a little earlier ourselves.
    deadline = start + m["minutes"] * 60 - 30
    upload_time = min(180, m["minutes"] * 60 // 3)
    if container_running():
        log("map: the server is running; not rendering now")
        return
    applied = load_applied()
    _unlink(MAP_ABORT)
    _touch(MAP_BUSY)
    try:
        if applied:
            report(applied, "map", rescan=False)
        _touch(MAP_PENDING)
        rendered = render_maps(m, sorted(worlds), deadline - upload_time) if worlds else True
        prune_maps()
        if sync_bucket(Bucket(m["bucket"]), deadline):
            _unlink(MAP_PENDING)
            if rendered:
                clear_changed(worlds)
    except Exception as exc:  # noqa: BLE001 - the VM must still power off
        log(f"map: failed: {exc}")
    finally:
        _unlink(MAP_BUSY)
        _unlink(MAP_ABORT)
    log(f"map: done in {int(time.time() - start)}s")


if __name__ == "__main__":
    mode = sys.argv[1] if len(sys.argv) > 1 else ""
    if mode == "render":
        do_render()
    elif mode == "run":
        do_run()
    elif mode == "map":
        do_map()
    else:
        sys.exit("usage: mc-agent render|run|map")
