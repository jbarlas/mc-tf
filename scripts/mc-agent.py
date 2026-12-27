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
                    which the start page reads.
                    It also follows the server log for "joined/left the game"
                    lines, keeps a small ledger of play time on the world disk
                    (mc-stats.json) and reports a bounded summary in guest
                    attribute mc/stats.
                    For the owner's read-only log viewer it also publishes the
                    last ~500 lines of the server log and its own recent
                    events in guest attribute mclog/tail (cleaned, capped).
                    For the world map it asks the console where each online
                    player is (guest attribute mc/pos), and once the server has
                    stopped it draws the map (mc-map, in its own container) and
                    uploads the tiles with the upload policy the page signed.
                    For the page's world map it keeps the waypoints players
                    save in chat (!save, !home, !wp, !unsave, !waypoints),
                    one file per world on the world disk, and publishes the
                    current world's list in guest attribute mc/waypoints.
                    For the page's chat (only when metadata key mc-chat sets
                    it up) it copies chat, join, leave, death and advancement
                    lines to a Firestore database, and says the page's
                    messages in the game with `tellraw @a`.

Security notes
  * mc-config is written by the start page's service account (setMetadata) and
    read here over the link-local metadata server. Everything in it is
    re-validated with the same rules as functions/main.py; the tests in tests/
    check that both sets of rules agree. Invalid entries are dropped.
  * The only commands run are fixed argument lists (no shell): docker compose
    stop/up, and `docker exec mc rcon-cli` with one of say / whitelist add /
    whitelist remove / op / deop, and for waypoints `data get entity <name>
    Pos|Dimension` and `tellraw <name> <json>`. Names in those commands have
    already passed the strict regexes below, so they can't carry spaces, quotes
    or slashes; the tellraw text is encoded by json.dumps.
  * Waypoints: see "waypoints" below. A chat line is acted on only when the
    whole line is a player's chat line starting with one of the three commands;
    names are refused unless they are 1-24 plain characters; one command per
    player every 5 seconds; limits per player and per world.
  * Backups: the agent keeps a change marker (the time it last saw a player
    online, a join in the server log, or a world switch) and reports it in
    guest attribute mc/backup; the backup function snapshots the disk only when
    it moved. An operator typing exactly `!backup` in chat asks for one (at
    most once per 10 minutes); the agent answers with fixed messages. For a
    world download it zips the current world and uploads it to the one signed
    URL the page put in `mc-export` (checked to be a storage.googleapis.com
    exports/ object).
  * Web chat: see "web chat" below. The VM has a service account only for
    this (one Firestore database); its token comes from the metadata server
    and is kept in memory. The startup script lets containers use that
    address for DNS and nothing else, so the game and its mods can't take the
    token. Only whole log lines of five fixed kinds by allowlisted, online
    players leave the VM; a web message is checked again here and sent as
    plain text parts. RUN_DIR/chat.json notes the session (ids only, no
    chat) so an agent restart carries it on.
  * Deletion only removes a direct child of /mnt/world/data that is a real
    directory (not a symlink) holding level.dat, plus its _nether/_the_end
    siblings, and never the current world or the one being switched to.
  * Usage stats: the server log is written by the container, so it is treated
    as untrusted. Only whole lines that fullmatch JOIN_RE count, and the only
    thing taken from a line is the player name (USER_RE) and "joined"/"left".
    Times are this agent's own clock. The ledger and the summary have fixed
    size limits; the page validates the summary again.
  * World map: the save is read by mc-map inside a container with no network, no
    capabilities, a read-only root and read-only views of the current world's
    folders only, as the world's own unprivileged user; it can write to one
    folder (/mnt/world/maps/<world>). The agent uploads from that folder only
    files whose names match MAP_FILE_RE, opened without following links, capped
    in size, to the one bucket and prefix in the page's signed policy (mc-map).
    The page checks every tile and number again. Positions: the console's answer
    is matched whole against POS_RE / DIM_RE and only numbers and one of three
    fixed dimension names are passed on.
  * The seed: mc-map is told to read it (--seed) only while the settings (the
    copy in mc-config) say the owner allows spoilers for the world that is
    running; otherwise it is not read and seed.json is removed from the map
    folder. What is uploaded is built again here from a whole number and a
    version string of a fixed shape (clean_seed), to the same folder of the
    bucket as the map; the page serves it only while the setting is on, and
    deletes it when the setting is switched off. It is never logged.
  * Log viewer: lines leave the VM only as text that has had escape sequences
    and control characters removed and IP addresses replaced with [ip], cut to
    MAX_LOG_TEXT characters, and at most MAX_LOG_DOC bytes in total. The page
    cleans it the same way again and shows it as plain text. This channel is
    one way: nothing in it is ever run, here or on the page.
"""

import gzip
import hashlib
import json
import os
import re
import http.client
import shutil
import signal
import stat
import subprocess
import sys
import threading
import time
import unicodedata
import zipfile
import urllib.error
import urllib.request
import zlib

MNT = "/mnt/world"
DATA = MNT + "/data"
COMPOSE = MNT + "/compose.yml"
WORLD_ENV = MNT + "/world.env"
RUN_DIR = "/run/mc-agent"
APPLIED = RUN_DIR + "/applied.json"
MARKER = ".mc-agent-world"           # in a world folder the agent created
BUSY = "/run/mc-agent.busy"         # mc-autooff holds off while this is fresh
ARMED = "/run/mc-autooff.armed"     # startup script finished this boot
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


MAX_TITLE = 32
_TITLE_OK = frozenset(("L", "M", "N", "P", "S"))
# Letters and symbols that draw nothing (Hangul fillers, braille blank, Khmer inherent vowels):
# refused, so a name can't look empty. (Zero-width spaces are format characters, refused above.)
_TITLE_BLANK = frozenset("\u115f\u1160\u17b4\u17b5\u2800\u3164\uffa0")


def clean_title(t):
    if not isinstance(t, str) or len(t) > 4 * MAX_TITLE:
        return None
    t = unicodedata.normalize("NFC", t)
    out = []
    for ch in t:
        cat = unicodedata.category(ch)
        if cat == "Zs":
            ch = " "
        elif ch == "\u00a7" or ch in _TITLE_BLANK or (cat[0] not in _TITLE_OK and ch != "\u200d"):
            return None
        out.append(ch)
    t = re.sub(" {2,}", " ", "".join(out)).strip(" ")
    # At least one character that shows on its own (not only marks, joiners or variation selectors).
    if not any(unicodedata.category(ch)[0] in "LNPS" for ch in t):
        return None
    return t if 1 <= len(t) <= MAX_TITLE else None


def default_title(name):
    return " ".join(p[:1].upper() + p[1:] for p in name.split("-") if p) or name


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
    out = {"seed": seed, "mode": mode, "difficulty": "hard" if hard else diff,
           "level_type": ltype, "hardcore": hard, "created": created}
    title = clean_title(w.get("title"))
    if title:
        out["title"] = title
    if w.get("new") is True:   # made on the page without the VM's word that the folder name is free
        out["new"] = True
    if w.get("map_spoilers") is True:   # the owner allows spoilers on this world's map (see "the seed")
        out["map_spoilers"] = True
    presets = wp_clean_presets(w.get("presets")) if "presets" in w else None   # the world's +words for !save
    if presets is not None:
        out["presets"] = presets
    return out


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


def usable_target(name, data=None, new=False):
    """May the server run on this world? New (missing) or an existing world.

    A folder without level.dat is only used if the agent created it for a new
    world (MARKER inside: its first start was interrupted). Anything else, such
    as a mod's data folder, is never turned into a world, so a later delete
    can't remove someone else's files.

    new: the page made this world under a name it chose itself, without this VM's
    word that the name was free (the server was off). Then an existing folder is
    only used if the agent made it (MARKER): a world someone copied in by hand
    under the same name is never taken over. The page is told (world_refused).
    """
    data = data or DATA
    if not valid_world_name(name):
        return False
    state = world_dir_state(name, data)
    if state == "missing" or (state == "world" and not new):
        return True
    path = os.path.join(data, name)
    return (not os.path.islink(path) and os.path.isdir(path)
            and os.path.isfile(os.path.join(path, MARKER)))


def is_new(cfg, name):
    return bool((cfg["worlds"].get(name) or {}).get("new"))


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
                        "played": played,
                        "made": os.path.isfile(os.path.join(p, MARKER))})   # the agent made this folder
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
    state["down"] = bool(_mapjob["down_told"])   # the server has stopped; the VM is about to switch itself off
    if _map["state"]:
        state["map"] = dict(_map)
    if _live["v"]:
        state["mapv"] = _live["v"]               # when the map in the bucket last changed (open map pages look again)
    put_guest("state", state)


def put_guest(key, value, timeout=10):
    """Write guest attribute mc/<key>. Returns False if the metadata server didn't take it."""
    try:
        req = urllib.request.Request(MD + "/guest-attributes/mc/" + key, data=json.dumps(value).encode(),
                                     headers=HDR, method="PUT")
        urllib.request.urlopen(req, timeout=timeout).read()
        return True
    except (urllib.error.URLError, OSError) as exc:
        log(f"report failed: {exc}")
        return False


# ---- usage stats (server log -> ledger -> mc/stats) -----------------------------
# One whole log line, as vanilla / Fabric / Forge / NeoForge ("[..] [Server
# thread/INFO]: " with an optional logger name) or Paper ("[12:34:56 INFO]: ")
# write it. Chat can't produce this: chat lines put "<name>", "[name]" or "*"
# right after the colon. Used with fullmatch. Minecraft 26 writes "System chat: " before the
# server's own announcements; a player's line is still "<name> text", so chat can't make one.
JOIN_RE = re.compile(
    r"\[(?:[^\]\n]{1,40}\] \[Server thread/INFO\](?: \[[^\]\n]{1,120}\])?|[0-9]{2}:[0-9]{2}:[0-9]{2} INFO\])"
    r": (?:System chat: )?([A-Za-z0-9_]{3,16})(?: \(formerly known as [A-Za-z0-9_]{3,16}\))? (joined|left) the game")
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


# ---- start-up progress (startup script marks + server log -> mc/boot) -----------
# The start page shows how far a start has got and roughly how long is left.
# What it gets is one of the fixed codes below, a percentage, and seconds:
# nothing else from the log ever leaves the VM.
#   script .. up   set by the startup script with `mc-agent mark <code>`
#   java .. done   read from the server log by the running agent
BOOT_STAGES = ("script", "disk", "install", "docker", "settings", "pull", "pulled", "up",
               "java", "mods", "server", "level", "spawn", "done")
MARK_STAGES = BOOT_STAGES[:BOOT_STAGES.index("up") + 1]
BOOT_FILE = RUN_DIR + "/boot.json"   # this start's milestones (/run is empty at every boot)
BOOTS = MNT + "/mc-boots.json"       # how long earlier starts took, per world (on the world disk)
BOOT_KEEP = 5                        # starts remembered per world and kind
BOOT_EVERY = 5                       # seconds between looks at the log while starting
MARK_TIMEOUT = 3                     # a mark may hold the boot up this long at most (8 marks a boot)
BOOT_GIVE_UP = 1800                  # stop the quick looks after this long
BOOT_KINDS = ("load", "gen")         # an existing world, or one generated by this start
MAX_BOOT_SECONDS = 86400
MAX_BOOT_READ = 2_000_000
# A whole-line head as any thread writes it ("[12:00:00] [Worker-Main-1/INFO]: ", with a date
# and a logger name on Forge and Fabric; "[12:00:00 INFO]: " on Paper). The message must follow
# it directly, so chat ("<name> ...") can never look like one of these.
BOOT_HEAD = (r"^(?:\[[^\]\n]{1,40}\] \[[^\]\n]{1,80}/INFO\](?: \[[^\]\n]{1,120}\])?"
             r"|\[[0-9]{2}:[0-9]{2}:[0-9]{2} INFO\]): ")
BOOT_LINES = (
    ("mods", re.compile(BOOT_HEAD + r"(?:ModLauncher running|Forge mod loading|Loading [0-9]{1,4} mods"
                                    r"|Loading Minecraft [0-9A-Za-z.+-]{1,20} with Fabric Loader)")),
    ("server", re.compile(BOOT_HEAD + r"Starting minecraft server version ")),
    ("level", re.compile(BOOT_HEAD + r'Preparing level "')),
    ("spawn", re.compile(BOOT_HEAD + r"Preparing start region for dimension ")),
    ("spawn", re.compile(BOOT_HEAD + r"Preparing spawn area: ([0-9]{1,3})%")),
    ("done", re.compile(BOOT_HEAD + r'Done \([0-9.,]{1,12} ?s\)! For help, type "help"')),
)


def _secs(v):
    """A whole number of seconds in range, or None (unlike _nat, which turns junk into 0)."""
    return v if isinstance(v, int) and not isinstance(v, bool) and 0 <= v <= MAX_BOOT_SECONDS else None


def uptime():
    with open("/proc/uptime") as f:
        return float(f.read().split()[0])


def new_boot(start, since=None, world=None, kind="load"):
    return {"start": float(start), "since": float(start if since is None else since), "t": {}, "pct": None,
            "world": world, "kind": kind, "saved": False, "sent": 0.0}


def clean_boot(raw):
    """This start's milestones as read back from BOOT_FILE, or None."""
    if not isinstance(raw, dict) or not isinstance(raw.get("t"), dict):
        return None
    try:
        b = new_boot(float(raw["start"]), float(raw["since"]))
    except (KeyError, TypeError, ValueError):
        return None
    b["t"] = {k: v for k, v in raw["t"].items() if k in BOOT_STAGES and _secs(v) is not None}
    b["pct"] = raw.get("pct") if _secs(raw.get("pct")) is not None and raw["pct"] <= 100 else None
    b["world"] = raw.get("world") if valid_world_name(raw.get("world")) else None
    b["kind"] = raw.get("kind") if raw.get("kind") in BOOT_KINDS else "load"
    b["saved"] = raw.get("saved") is True
    return b


def load_boot(path=None):
    try:
        with open(path or BOOT_FILE) as f:
            return clean_boot(json.load(f))
    except (OSError, ValueError, RecursionError):
        return None


def save_boot(b, path=None):
    os.makedirs(RUN_DIR, exist_ok=True)
    write_atomic(path or BOOT_FILE, json.dumps({k: v for k, v in b.items() if k != "sent"}), 0o600)


def boot_stage(b):
    """The furthest milestone reached, or None."""
    reached = [s for s in BOOT_STAGES if s in b["t"]]
    return reached[-1] if reached else None


def boot_reach(b, stage, now):
    """Note when a milestone was first reached (seconds after the start began). True if it is new."""
    if stage not in BOOT_STAGES or stage in b["t"]:
        return False
    b["t"][stage] = min(MAX_BOOT_SECONDS, max(0, int(now - b["start"])))
    return True


def boot_scan(path, since, limit=MAX_BOOT_READ):
    """(milestones seen in the server log, spawn percentage or None).

    Only a log written since this start began counts: until the new server
    opens its own log, latest.log is still the previous run's.
    """
    fd = open_log(path)
    if fd is None:
        return set(), None
    with os.fdopen(fd, "rb") as f:
        st = os.fstat(f.fileno())
        if st.st_mtime < since or not st.st_size:
            return set(), None
        data = f.read(limit)
        if st.st_size > 2 * limit:      # a very long start: the end matters most
            f.seek(st.st_size - limit)
            data += b"\n" + f.read(limit)
        elif st.st_size > limit:
            data += f.read(limit)
    seen, pct = {"java"}, None
    for raw in data.split(b"\n"):
        if len(raw) > MAX_LOG_LINE or b"]: " not in raw:
            continue
        line = raw.decode("utf-8", "replace").rstrip("\r")
        for stage, rx in BOOT_LINES:
            m = rx.match(line)
            if m:
                seen.add(stage)
                if m.groups():
                    pct = max(pct or 0, min(100, int(m.group(1))))
                break
    return seen, (100 if "done" in seen else pct) if "spawn" in seen else None


def clean_boots(raw):
    """The record of earlier starts: {"last": world, "worlds": {world: {kind: [{stage: seconds}]}}}."""
    out = {"v": 1, "last": None, "worlds": {}}
    if not isinstance(raw, dict) or not isinstance(raw.get("worlds"), dict):
        return out
    for name, kinds in list(raw["worlds"].items())[:MAX_WORLDS * 2]:
        if not valid_world_name(name) or not isinstance(kinds, dict):
            continue
        w = {}
        for kind in BOOT_KINDS:
            runs = kinds.get(kind) if isinstance(kinds.get(kind), list) else []
            good = [{k: v for k, v in r.items() if k in BOOT_STAGES and _secs(v) is not None}
                    for r in runs[-BOOT_KEEP:] if isinstance(r, dict)]
            w[kind] = [r for r in good if r]
        out["worlds"][name] = w
    out["last"] = raw.get("last") if raw.get("last") in out["worlds"] else None
    return out


def load_boots(path=None):
    try:
        with open(path or BOOTS) as f:
            return clean_boots(json.load(f))
    except (OSError, ValueError, RecursionError):
        return clean_boots(None)


def boot_durations(b):
    """Seconds each reached milestone took, counted from the one before it."""
    out, prev = {}, 0
    for s in BOOT_STAGES:
        if s in b["t"]:
            out[s] = max(0, b["t"][s] - prev)
            prev = b["t"][s]
    return out


def record_boot(b, path=None):
    """Remember how long this finished start took, for the next estimate."""
    world = b["world"]
    # Not a start we watched from the beginning (e.g. the agent was restarted much later).
    if not valid_world_name(world) or b["t"].get("done", MAX_BOOT_SECONDS) > 2 * BOOT_GIVE_UP:
        return
    boots = load_boots(path)
    w = boots["worlds"].setdefault(world, {k: [] for k in BOOT_KINDS})
    w[b["kind"]] = (w[b["kind"]] + [boot_durations(b)])[-BOOT_KEEP:]
    boots["last"] = world
    while len(boots["worlds"]) > MAX_WORLDS * 2:
        del boots["worlds"][next(k for k in boots["worlds"] if k != world)]
    write_atomic(path or BOOTS, json.dumps(boots, separators=(",", ":")), 0o600)


def boot_typical(b, boots):
    """({stage: usual seconds}, how many starts of this world and kind that is based on)."""
    world = b["world"] or boots["last"]
    own = (boots["worlds"].get(world) or {}).get(b["kind"]) or []
    runs = own
    if not runs and b["kind"] == "load":   # a world never started before: other worlds load much alike
        runs = [r for w in boots["worlds"].values() for r in w["load"]][-BOOT_KEEP:]
    typ = {}
    for s in BOOT_STAGES:
        vals = sorted(r[s] for r in runs if s in r)
        if vals:
            typ[s] = vals[len(vals) // 2] if len(vals) % 2 else (vals[len(vals) // 2 - 1] + vals[len(vals) // 2]) // 2
    return typ, len(own)


def boot_doc(b, now, boots=None):
    typ, n = boot_typical(b, boots if boots is not None else load_boots())
    return {"v": 1, "at": int(now), "start": int(b["start"]), "stage": boot_stage(b), "pct": b["pct"],
            "t": dict(b["t"]), "kind": b["kind"], "typ": typ, "n": n}


def do_mark(stage):
    """`mc-agent mark <code>`: the startup script reached a milestone. Never fails the boot."""
    if stage not in MARK_STAGES:
        sys.exit("usage: mc-agent mark " + "|".join(MARK_STAGES))
    try:
        now = time.time()
        b = load_boot() or new_boot(now - uptime())
        if stage == "settings":   # render has just chosen the world
            applied = load_applied()
            if applied:
                b["world"] = applied["world"]
                b["kind"] = "load" if world_dir_state(applied["world"]) == "world" else "gen"
        boot_reach(b, stage, now)
        save_boot(b)
        put_guest("boot", boot_doc(b, now), timeout=MARK_TIMEOUT)
    except Exception as exc:  # noqa: BLE001 - progress must never stop a start
        log(f"mark {stage}: {exc}")


_boot = {"b": None, "mono": None}


def boot_restart(world, kind, since):
    """The container was recreated (a world switch): a new start, counted from now."""
    try:
        now = time.time()
        b = new_boot(now, since, world, kind if kind in BOOT_KINDS else "load")
        b["t"]["up"] = 0
        _boot.update(b=b, mono=None)
        save_boot(b)
        b["sent"] = now
        put_guest("boot", boot_doc(b, now))
    except Exception as exc:  # noqa: BLE001
        log(f"boot: {exc}")


def boot_step(applied=None):
    """One look at how far the start has got. True while it is still worth looking often. Never raises."""
    try:
        now, mono = time.time(), time.monotonic()
        b = _boot["b"]
        if b is None:
            b = _boot["b"] = load_boot() or new_boot(now - uptime())
        if b["saved"]:
            return False
        if _boot["mono"] is not None and mono - _boot["mono"] < BOOT_EVERY - 1:
            return True
        _boot["mono"] = mono
        if b["world"] is None and applied:
            b["world"] = applied.get("world")
        before = (dict(b["t"]), b["pct"])
        boot_reach(b, "up", now)   # the agent only runs once the container is up
        seen, pct = boot_scan(SERVER_LOG, b["since"])
        for s in BOOT_STAGES:
            if s in seen:
                boot_reach(b, s, now)
        if pct is not None:
            b["pct"] = max(b["pct"] or 0, pct)
        if "done" in b["t"]:
            record_boot(b)
            b["saved"] = True
        if (b["t"], b["pct"]) != before or b["saved"] or now - b["sent"] >= REPORT_EVERY:
            save_boot(b)
            b["sent"] = now
            put_guest("boot", boot_doc(b, now))
        return not b["saved"] and now - b["start"] < BOOT_GIVE_UP
    except Exception as exc:  # noqa: BLE001 - log and carry on
        log(f"boot: {exc}")
        return False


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


# The status ping's player count, taken each minute by BackupWatch: n, when, and how many in a
# row counted more players than the log's ledger has names. Names come only from join lines; the
# count still works if a new Minecraft words those differently.
_ping = {"n": 0, "at": 0.0, "odd": 0, "said": float("-inf")}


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


class LogTail:
    """Follows the server log: each call gives the complete lines added since the one before."""

    def __init__(self, log_path=None):
        self.log_path = log_path or SERVER_LOG
        self._seen_log = False
        self._ino, self._pos, self._buf, self._skip = None, 0, b"", False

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


class BackupWatch(LogTail):
    """Runs in its own thread: keeps the change marker and watches the server log.

    The marker (`chg`) is the unix time the world last changed as far as the
    agent can tell: a player was online at the minute's check, a player joined
    (server log), or the agent switched, created or deleted a world. The backup
    function snapshots only when it has moved. `req` is the time of the last
    accepted !backup from an operator. Both go out in guest attribute mc/backup.
    """

    def __init__(self, log_path=None, chg_file=None):
        LogTail.__init__(self, log_path)
        self.lock = threading.Lock()
        self.chg_file = chg_file or CHG_FILE
        self.chg = read_int_file(self.chg_file)
        self.req = 0
        self.ops = frozenset()
        self.dirty = True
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

    def handle_line(self, line, now):
        if WAYPOINTS:
            WAYPOINTS.handle_line(line, now)   # !save, !unsave, !waypoints (never raises)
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
                    n = (online_players() or 0) if container_running() else 0
                    _ping.update(n=n, at=now, odd=_ping["odd"] + 1 if n > len(online_names()) else 0)
                    if n > 0:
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


# ---- waypoints: !save, !unsave and !waypoints in chat --------------------------------
# A waypoint is a named place a player marked for the page's world map. This agent is the only
# writer of the game's list: one file per world on the world disk, outside the container's /data
# (the container can't touch it, and a disk backup or restore carries it with the world). The
# list goes out in guest attribute mc/waypoints; the page cleans it again before showing it, and
# the backup function copies it into the bucket for when the VM is off. The page's own pins are
# the page's; all the agent hears of them (metadata key mc-waypoints, written by the page) is
# which game waypoints a moderator removed there and how many pins count toward the world limit.
#
# Chat is untrusted. A line counts only if the whole line is a chat line by a player, written by
# the game itself: the vanilla line (no logger name) or Forge's with exactly the server's own
# logger (WP_LOG_HEAD). A line from any other logger never counts, so a mod that copies text into
# the log under its own name (a chat bridge, say) can't speak for a player. The sender must also
# be on the page's allowlist, and for !unsave the server must confirm they are online. The name
# is the one the server wrote between < and >: a mod or team setting that makes the server write
# display names there breaks the commands (the name no longer matches) rather than opening them. A name is refused, never repaired, unless it is 1-24
# characters of letters, digits, space, - _ and ' : nothing that means anything to JSON, the
# console or a web page. The only commands sent are `data get entity <name> Pos|Dimension` and
# `tellraw <name> <json>`, with a name that fullmatches USER_RE and JSON made by json.dumps.
# Options (+home, +star, +big) are whole words of small letters and digits, looked up in the
# world's presets, the fixed icon names and the two displays; one that is none of those saves
# nothing and is answered with the valid ones.
# One command a player every WP_COOLDOWN seconds; faster ones are dropped without an answer, so
# nobody can make the agent flood the chat. Keep the rules identical to functions/waypoints.py.
WAYPOINT_DIR = MNT + "/mc-waypoints"
WP_NAME_RE = re.compile(r"[A-Za-z0-9 _'\-]{1,24}\Z")
WP_ID_RE = re.compile(r"[gp][0-9a-f]{8}\Z")
WP_DIMS = {"overworld": "the Overworld", "the_nether": "the Nether", "the_end": "the End"}
WP_MAX_XZ = 30_000_000
WP_MIN_Y, WP_MAX_Y = -2048, 4096
WP_PER_PLAYER, WP_PER_WORLD = 100, 1000             # the defaults; the settings arrive in mc-waypoint-limits
WP_HARD_PER_PLAYER, WP_HARD_PER_WORLD = 1000, 1500   # the published list must fit WP_MAX_DOC
WP_MAX_GONE = 200
WP_MAX_DOC = 262144        # bytes: the most a guest attribute value can hold
WP_COOLDOWN = 5
WP_REPLY = 400             # characters of an answer (an RCON command is short): room for every option a world can have
WP_RULES = "A name is 1 to 24 letters, numbers, spaces, - _ or '."
# Icon and display: every waypoint has one of each. A preset is a word of the world (+home) that
# fills them in when a waypoint is made, and names it if no name was typed; the waypoint doesn't
# remember its preset. The presets arrive with the world's settings (only the owner edits them).
WP_ICONS = ("pin", "home", "base", "portal", "farm", "mine", "village", "loot",
            "star", "heart", "skull", "tree", "fish", "gem")
WP_DISPLAYS = ("normal", "prominent")
WP_DISPLAY_WORDS = {"big": "prominent", "normal": "normal"}
WP_WORD_RE = re.compile(r"[a-z0-9]{1,12}\Z")
WP_MAX_PRESETS = 12
WP_OWNED = "{player}'s "
WP_PRESET_NAME_MAX = 20
WP_DEFAULT_PRESETS = (("home", "home", "prominent", "{player}'s home"), ("base", "base", "normal", "base"),
                      ("portal", "portal", "normal", "portal"), ("farm", "farm", "normal", "farm"),
                      ("mine", "mine", "normal", "mine"), ("village", "village", "normal", "village"),
                      ("loot", "loot", "normal", "loot"))
WP_LOG_HEAD = (r"^\[[0-9A-Za-z:. ]{8,40}\] \[Server thread/INFO\]"
               r"(?: \[net\.minecraft\.server\.MinecraftServer/\])?: ")
CHAT_WP_RE = re.compile(WP_LOG_HEAD + r"(?:\[Not Secure\] )?<([A-Za-z0-9_]{3,16})> !(save|unsave|waypoints|home|wp)(?: (.*))?\Z")
_WP_NUM = r"(-?[0-9]{1,9}(?:\.[0-9]{1,20})?(?:E-?[0-9]{1,3})?)d"
WP_POS_RE = re.compile(r"([A-Za-z0-9_]{3,16}) has the following entity data: \[" + ", ".join([_WP_NUM] * 3) + r"\]\Z")
WP_DIM_RE = re.compile(r'([A-Za-z0-9_]{3,16}) has the following entity data: "([a-z0-9_.-]{1,64}:[a-z0-9_./-]{1,64})"\Z')


def _wp_int(v, lo, hi):
    return v if isinstance(v, int) and not isinstance(v, bool) and lo <= v <= hi else None


def wp_limit(raw, default, hard):
    try:
        n = default if isinstance(raw, (bool, float)) else int(raw)
    except (TypeError, ValueError):
        return default
    return n if 1 <= n <= hard else default


def wp_clean_name(text):
    """The name with runs of spaces made one, or None. Refused, never repaired, otherwise
    (a tab or a line break is not a space)."""
    if not isinstance(text, str) or len(text) > 200:
        return None
    text = " ".join(part for part in text.split(" ") if part)
    return text if WP_NAME_RE.fullmatch(text) else None


def wp_clean_place(dim, x, y, z):
    ok = (dim in WP_DIMS and _wp_int(x, -WP_MAX_XZ, WP_MAX_XZ) is not None
          and _wp_int(z, -WP_MAX_XZ, WP_MAX_XZ) is not None and _wp_int(y, WP_MIN_Y, WP_MAX_Y) is not None)
    return (dim, x, y, z) if ok else None


def wp_clean_preset_name(text):
    """A preset's default name as (name, owned), or None. owned: it started with "{player}'s "."""
    if not isinstance(text, str) or len(text) > 200:
        return None
    owned = text.startswith(WP_OWNED)
    name = wp_clean_name(text[len(WP_OWNED):] if owned else text)
    return (name, owned) if name and len(name) <= WP_PRESET_NAME_MAX else None


def wp_clean_presets(v):
    """A world's presets, [[word, icon, display, name]], or None if anything about them is wrong."""
    if not isinstance(v, (list, tuple)) or len(v) > WP_MAX_PRESETS:
        return None
    out, seen = [], set()
    for p in v:
        if not isinstance(p, (list, tuple)) or len(p) != 4 or not all(isinstance(f, str) for f in p):
            return None
        word, icon, display, name = p
        got = wp_clean_preset_name(name)
        if (not WP_WORD_RE.fullmatch(word) or word in WP_DISPLAY_WORDS or word in seen
                or icon not in WP_ICONS or display not in WP_DISPLAYS or not got):
            return None
        seen.add(word)
        out.append([word, icon, display, (WP_OWNED if got[1] else "") + got[0]])
    return out


def wp_presets_of(settings):
    own = wp_clean_presets(settings.get("presets")) if isinstance(settings, dict) and "presets" in settings else None
    return own if own is not None else [list(p) for p in WP_DEFAULT_PRESETS]


def wp_shown(row):
    """A row's name as people see it: one saved without a name carries its maker's."""
    return f"{row[2]}'s {row[1]}" if row[10] else row[1]


def wp_split(arg):
    """What was typed after the command: (name words joined, [option words, lower case]), or None
    if an option isn't a word. The name is plain words; anything starting with + is an option,
    anywhere in the line. A name can't contain a +, so nothing needs quotes. Only a space
    separates words (a tab is not a space: the name check refuses it)."""
    words, options = [], []
    for part in (arg or "").split(" "):
        if part.startswith("+"):
            word = part[1:].lower()
            if not WP_WORD_RE.fullmatch(word):
                return None
            options.append(word)
        elif part:
            words.append(part)
    return " ".join(words), options


def wp_options(options, presets):
    """What a line's options make: {"icon", "display", "name"} (each None if no option set it),
    or the first word that is no option here. A preset is looked up first, then an icon's name,
    then a display; later options win."""
    out = {"icon": None, "display": None, "name": None}
    by_word = {p[0]: p for p in presets}
    for word in options:
        if word in by_word:
            _, out["icon"], out["display"], out["name"] = by_word[word]
        elif word in WP_ICONS:
            out["icon"], out["name"] = word, WP_OWNED + word
        elif word in WP_DISPLAY_WORDS:
            out["display"] = WP_DISPLAY_WORDS[word]
        else:
            return word
    return out


def wp_apply_changes(rows, changes):
    """The rows with the page's changes [id, icon, display, when(, name)] written in: each one newer
    than the row's last. A new name drops `auto`. One that its player already uses for another
    waypoint (they saved one by that name in the game meanwhile) is left out, and the rest of the
    change still taken, so the page stops waiting for it.
    Taken in the order they were made (their times): a chain of renames (one waypoint renamed away
    from a name, another then given it) lands whatever order the rows are in."""
    out = list(rows)
    at = {r[0]: i for i, r in enumerate(out)}
    for c in sorted(changes, key=lambda c: (c[3], c[0])):
        i = at.get(c[0])
        r = out[i] if i is not None else None
        if r is None or c[3] <= r[11]:
            continue
        name, auto = r[1], r[10]
        if len(c) > 4 and not any(o is not r and o[2].lower() == r[2].lower() and o[1].lower() == c[4].lower() for o in out):
            name, auto = c[4], 0
        out[i] = [r[0], name] + r[2:8] + [c[1], c[2], auto, c[3]]
    return out


def wp_option_list(presets):
    """The options a world has, for an answer in chat."""
    words = [p[0] for p in presets]
    parts = ["Presets: " + " ".join("+" + w for w in words) + "."] if words else []
    icons = [i for i in WP_ICONS if i not in words]
    if icons:
        parts.append("Icons: " + " ".join("+" + i for i in icons) + ".")
    return " ".join(parts + ["Display: +big +normal."])


def wp_looks(icon, display):
    """ "(home, big)" for an answer; nothing for the plain pin."""
    bits = ([icon] if icon != "pin" or display == "prominent" else []) + (["big"] if display == "prominent" else [])
    return f" ({', '.join(bits)})" if bits else ""


def clean_waypoints(v, most=WP_HARD_PER_WORLD):
    """The rows of a stored list, [id, name, player, dim, x, y, z, at, icon, display, auto, edited]
    each (auto: 1 if saved without a name, see wp_shown; edited: the time of the last change from
    the page written into it); None if it isn't one. A row of the first eight, as stored before
    icons, becomes a pin icon shown normal."""
    if not isinstance(v, dict) or v.get("v") != 1 or not isinstance(v.get("list"), list):
        return None
    rows, ids, names = [], set(), set()
    for row in v["list"][:most * 2]:
        if not isinstance(row, list) or len(row) not in (8, 12) or len(rows) >= most:
            continue
        wid, name, by, dim, x, y, z, made = row[:8]
        icon, display, auto, edited = row[8:] or ["pin", "normal", 0, 0]
        if not (isinstance(wid, str) and WP_ID_RE.fullmatch(wid) and wid[0] == "g" and wid not in ids
                and isinstance(name, str) and wp_clean_name(name) == name
                and isinstance(by, str) and USER_RE.fullmatch(by)
                and wp_clean_place(dim, x, y, z) and _wp_int(made, 1, 2**40) is not None
                and isinstance(icon, str) and icon in WP_ICONS and isinstance(display, str) and display in WP_DISPLAYS
                and _wp_int(auto, 0, 1) is not None and _wp_int(edited, 0, 2**40) is not None):
            continue
        key = (by.lower(), name.lower())
        if key in names:
            continue
        ids.add(wid)
        names.add(key)
        rows.append([wid, name, by, dim, x, y, z, made, icon, display, auto, edited])
    return rows


def parse_waypoint_sync(raw):
    """Metadata mc-waypoints from the page: {world: {"gone": [ids], "pins": n, "since": t,
    "set": [[id, icon, display, when(, name)]]}}, where `since` is the `created` time of the world
    the entry was written for and `set` the changes made on the page: icon and display, and a new
    name when it renames. Never raises."""
    try:
        v = json.loads(raw) if isinstance(raw, str) and len(raw) <= WP_MAX_DOC else None
    except (ValueError, RecursionError):
        return {}
    worlds = v.get("worlds") if isinstance(v, dict) and v.get("v") == 1 else None
    out = {}
    for world, e in list(worlds.items())[:50] if isinstance(worlds, dict) else ():
        if not (valid_world_name(world) and isinstance(e, dict)):
            continue
        gone = [g for g in (e.get("gone") if isinstance(e.get("gone"), list) else [])[:WP_MAX_GONE]
                if isinstance(g, str) and WP_ID_RE.fullmatch(g) and g[0] == "g"]
        sets, seen = [], set()
        for c in (e.get("set") if isinstance(e.get("set"), list) else [])[:WP_MAX_GONE]:
            if (isinstance(c, list) and len(c) in (4, 5) and isinstance(c[0], str) and WP_ID_RE.fullmatch(c[0]) and c[0][0] == "g"
                    and isinstance(c[1], str) and c[1] in WP_ICONS and isinstance(c[2], str) and c[2] in WP_DISPLAYS
                    and _wp_int(c[3], 1, 2**40) is not None and c[0] not in seen
                    and (len(c) == 4 or (isinstance(c[4], str) and wp_clean_name(c[4]) == c[4]))):
                seen.add(c[0])
                sets.append(c)
        out[world] = {"gone": gone, "pins": _wp_int(e.get("pins"), 0, WP_HARD_PER_WORLD) or 0,
                      "since": _wp_int(e.get("since"), 0, 2**40) or 0, "set": sets}
    return out


def parse_waypoint_limits(raw):
    """Metadata mc-waypoint-limits (terraform): (per player, per world)."""
    try:
        v = json.loads(raw) if isinstance(raw, str) and len(raw) <= 1000 else None
    except (ValueError, RecursionError):
        v = None
    v = v if isinstance(v, dict) else {}
    return (wp_limit(v.get("per_player"), WP_PER_PLAYER, WP_HARD_PER_PLAYER),
            wp_limit(v.get("per_world"), WP_PER_WORLD, WP_HARD_PER_WORLD))


def rcon_ask(player, what):
    """`data get entity <player> Pos|Dimension`: what the server answered, or None."""
    assert USER_RE.fullmatch(player) and what in ("Pos", "Dimension")
    r = run(["docker", "exec", "mc", "rcon-cli", "data", "get", "entity", player, what], 15)
    return ANSI_RE.sub("", r.stdout).strip() if r and r.returncode == 0 else None


def player_place(player):
    """(dim, x, y, z) of an online player in whole blocks; "other" in a dimension the map doesn't
    have; None if the server didn't say. The answers are matched whole, like everything else
    the container writes."""
    pos = WP_POS_RE.fullmatch(rcon_ask(player, "Pos") or "")
    dim = WP_DIM_RE.fullmatch(rcon_ask(player, "Dimension") or "") if pos else None
    if not dim or pos.group(1).lower() != player.lower() or dim.group(1).lower() != player.lower():
        return None
    ns, _, where = dim.group(2).partition(":")
    if ns != "minecraft" or where not in WP_DIMS:
        return "other"
    try:
        x, y, z = (float(pos.group(i)) for i in (2, 3, 4))
    except ValueError:
        return None
    if not all(abs(n) <= WP_MAX_XZ for n in (x, y, z)):
        return None
    return wp_clean_place(where, int(x // 1), int(y // 1), int(z // 1))   # // 1: the block, also below zero


def tell(player, text):
    """One yellow line to that player alone."""
    assert USER_RE.fullmatch(player)
    msg = json.dumps({"text": "[Map] " + text[:WP_REPLY], "color": "yellow"})   # ASCII only, quotes escaped
    r = run(["docker", "exec", "mc", "rcon-cli", "tellraw", player, msg], 15)
    return bool(r and r.returncode == 0)


class WaypointBook:
    """The current world's waypoints saved in the game. Chat lines come from the backup watch's
    thread (BackupWatch.handle_line), the page's side from the main loop (sync)."""

    def __init__(self, folder=None):
        self.lock = threading.RLock()
        self.folder = folder or WAYPOINT_DIR
        self.world, self.created, self.rows = None, 0, []
        self.per_player, self.per_world, self.pins = WP_PER_PLAYER, WP_PER_WORLD, 0
        self.presets = [list(p) for p in WP_DEFAULT_PRESETS]
        self.dirty, self.published = True, 0.0
        self.allowed = frozenset()   # the allowlist (lower case): nobody else's line counts
        self._last = {}   # player -> when their last command was taken

    def path(self):
        return os.path.join(self.folder, self.world + ".json")

    def open_world(self, world, created=0):
        """Switch to `world`'s list. Rows from before `created` belonged to a deleted world of the
        same name: a new world starts empty."""
        with self.lock:
            if (world, created) == (self.world, self.created):
                return
            self.world, self.created, self.rows, self.dirty = world, created, [], True
            try:
                with open(self.path()) as f:
                    text = f.read(WP_MAX_DOC * 2)
                stored = json.loads(text)
                rows = clean_waypoints(stored)
                self.keep_cut(text, stored, rows)
            except (OSError, ValueError, RecursionError):
                rows = None
            self.rows = [r for r in rows or [] if r[7] >= created]

    def keep_cut(self, text, stored, rows):
        """A list from before the limit came down to WP_HARD_PER_WORLD can hold more rows than
        are read now, and the next save writes only those read. Say so in the log, and keep the
        file as it was beside it (once), so the owner can get the rest back."""
        had = len(stored["list"]) if rows is not None else 0
        if had <= WP_HARD_PER_WORLD:
            return
        kept = self.path() + ".over-limit"
        try:
            if not os.path.exists(kept):
                write_atomic(kept, text, 0o600)
            log(f"waypoints: {self.world} holds {had} waypoints, more than the most a world can have ({WP_HARD_PER_WORLD}): "
                f"the first {len(rows)} are kept, and the whole list as it was is in {kept}")
        except OSError as exc:
            log(f"waypoints: {self.world} holds {had} waypoints, more than the most a world can have ({WP_HARD_PER_WORLD}), "
                f"and the list as it was could not be kept aside: {exc}")

    def doc(self, now=None):
        return {"v": 1, "world": self.world, "at": int(now or time.time()), "list": self.rows}

    def save(self):
        try:
            os.makedirs(self.folder, mode=0o700, exist_ok=True)
            write_atomic(self.path(), json.dumps(self.doc(), separators=(",", ":")), 0o600)
            self.dirty = True
            return True
        except OSError as exc:
            log(f"waypoints not saved: {exc}")
            return False

    def publish(self, force=False):
        with self.lock:
            now = time.time()
            if self.world is None or not (self.dirty or force or now - self.published >= 60):
                return
            doc = self.doc(now)
            if len(json.dumps(doc)) > WP_MAX_DOC:
                log("waypoints: the list is too big to publish")
                self.dirty, self.published = False, now
                return
            self.dirty, self.published = False, now
            if not put_guest("waypoints", doc):   # under the lock: the two threads can't publish out of order
                self.dirty = True

    def sync(self, attrs, cfg, applied):
        """From the main loop: the limits, the current world, and what the page removed."""
        world = applied.get("world")
        if not valid_world_name(world):
            return
        with self.lock:
            self.allowed = frozenset(p["name"].lower() for p in applied.get("players") or [])
            self.per_player, self.per_world = parse_waypoint_limits(attrs.get("mc-waypoint-limits"))
            settings = world_settings(cfg, world)
            created = settings["created"]
            self.presets = wp_presets_of(settings)
            self.open_world(world, created)
            page = parse_waypoint_sync(attrs.get("mc-waypoints")).get(world)
            if not page or page["since"] != created:   # none, or written for an earlier world of this name
                page = {"gone": [], "pins": 0, "set": []}
            self.pins = page["pins"]
            gone = set(page["gone"])
            # A change made on the page: taken once (the row keeps its time), so what the maker
            # does afterwards with !wp is not undone by the same change again.
            rows = wp_apply_changes([r for r in self.rows if r[0] not in gone], page["set"])
            if rows != self.rows:
                before, self.rows = self.rows, rows
                if self.save():
                    log(f"waypoints: {len(before) - len(rows)} removed and "
                        f"{sum(1 for r in rows if r not in before)} changed on the page")
                else:
                    self.rows = before
        self.publish()

    def handle_line(self, line, now):
        m = CHAT_WP_RE.fullmatch(line)
        if not m or self.world is None:
            return
        try:
            self.command(m.group(1), m.group(2), m.group(3), now)
        except Exception as exc:  # noqa: BLE001 - one bad command must not stop the log watch
            log(f"waypoints: {exc}")

    def command(self, player, cmd, arg, now):
        if cmd == "waypoints" and arg is not None:
            return   # "!waypoints something" isn't the command
        who = player.lower()
        if who not in self.allowed:
            return   # not on the page's allowlist: no answer, nothing done
        if now - self._last.get(who, 0) < WP_COOLDOWN:
            return
        if len(self._last) > 500:
            self._last.clear()
        self._last[who] = now
        with self.lock:
            presets = self.presets
        if cmd == "waypoints":
            with self.lock:
                mine = sorted((f"{wp_shown(r)} [{r[8]}]" for r in self.rows if r[2].lower() == who), key=str.lower)
                total = f"{len(self.rows) + self.pins} on this world."
            if not mine:
                return tell(player, f"You have none yet. Save one with !save <name>. {total}")
            shown, text = 0, ""
            while shown < len(mine) and len(text) + len(mine[shown]) < 220:
                text += (", " if shown else "") + mine[shown]
                shown += 1
            more = f" and {len(mine) - shown} more" if shown < len(mine) else ""
            return tell(player, f"Yours: {text}{more}. {total}")
        if cmd == "wp" and not (arg or "").strip(" "):
            return tell(player, "Change one of yours with !wp <name> +option, or rename it with !wp <name> = <new name>. "
                                + wp_option_list(presets))
        no = "Not saved. " if cmd in ("save", "home") else "Not changed. " if cmd == "wp" else ""
        # "!wp <name> = <new name>": a name can't hold an =, so the first one splits the two.
        # Options may stand on either side of it.
        rename, also = None, []
        if cmd == "wp" and "=" in (arg or ""):
            arg, after = arg.split("=", 1)
            more = wp_split(after)
            if more is not None and not more[0]:
                return tell(player, "Not changed. Rename one with !wp <name> = <new name>.")
            if more is not None:
                rename, also = wp_clean_name(more[0]), more[1]
                if not rename:
                    return tell(player, no + WP_RULES)
            else:
                arg += " +"          # a bad option after the =: answered below like one before it
        split = wp_split(arg)
        if split is not None and also:
            split = (split[0], split[1] + also)
        if split is not None and cmd == "unsave" and split[1]:
            return tell(player, "Not removed. !unsave takes only the name: !unsave <name>.")
        if split is None:
            return tell(player, no + ("An option is + and a word, like +home. " + wp_option_list(presets)
                                      if cmd != "unsave" else WP_RULES))
        typed, options = split
        if cmd == "home":           # a shortcut for !save ... +home; what was typed comes after it, so it wins
            options = ["home"] + options
        name = wp_clean_name(typed) if typed else None
        if typed and not name or (not typed and cmd == "unsave"):
            return tell(player, no + WP_RULES)
        made = wp_options(options, presets)
        if isinstance(made, str):
            return tell(player, f"{no}There is no +{made}. {wp_option_list(presets)}")
        if cmd in ("unsave", "wp"):
            if not name:
                return tell(player, "Not changed. Say which one: !wp <name> +option.")
            here = WP_DIM_RE.fullmatch(rcon_ask(player, "Dimension") or "")
            if not here or here.group(1).lower() != who:
                return log(f"waypoints: !{cmd} by a player the server doesn't have online: ignored")
            with self.lock:
                before = self.rows
                row = self.find(who, name)
                if not row:
                    return tell(player, f'You have no waypoint called "{name}".')
                if cmd == "unsave":
                    self.rows = [r for r in before if r is not row]
                    done = f'Removed "{wp_shown(row)}".'
                else:
                    icon, display = made["icon"] or row[8], made["display"] or row[9]
                    if not options and not rename:
                        return tell(player, f'"{wp_shown(row)}" has the {row[8]} icon and is shown '
                                            f'{"big" if row[9] == "prominent" else "normal"}. Change it with !wp <name> +option, '
                                            f'or rename it with !wp <name> = <new name>.')
                    name, auto = row[1], row[10]
                    if rename:
                        have = next((r for r in before if r is not row and r[2].lower() == who and r[1].lower() == rename.lower()), None)
                        if have:
                            return tell(player, f'Not changed. You already have "{wp_shown(have)}".')
                        name, auto = rename, 0
                    # Stamped like a change from the page: one made there before this, and not
                    # written yet, no longer applies (the last change wins).
                    stamp = max(int(time.time()), row[11] + 1)
                    self.rows = [[r[0], name] + r[2:8] + [icon, display, auto, stamp] if r is row else r for r in before]
                    now = [row[0], name] + row[2:8] + [icon, display, auto, stamp]
                    shown = "big" if display == "prominent" else "normal"
                    done = (f'"{wp_shown(row)}" is now "{wp_shown(now)}"' + (f", with the {icon} icon, shown {shown}." if options else ".")
                            if rename else f'"{wp_shown(row)}" now has the {icon} icon and is shown {shown}.')
                if not self.save():
                    self.rows = before
                    return tell(player, ("Not removed" if cmd == "unsave" else "Not changed") + ": something went wrong. Try again.")
            self.publish()
            return tell(player, done)
        icon, display = made["icon"] or "pin", made["display"] or "normal"
        # No name typed: the preset's, or "<player>'s pin". One that starts with the player is
        # stored as its plain part and marked (auto), and put together when it is shown.
        auto = 0
        if not name:
            template = made["name"] or WP_OWNED + "pin"
            auto = 1 if template.startswith(WP_OWNED) else 0
            base = template[len(WP_OWNED):] if auto else template
            with self.lock:
                name = self.free_name(who, base)
            if not name:
                return tell(player, f'Not saved. You already have "{base}" many times over. Give this one a name.')
        refusal = self.refusal(who, name)
        if refusal:
            return tell(player, refusal)
        place = player_place(player)   # two console questions: not under the lock
        if place == "other":
            return tell(player, "Not saved. Waypoints work in the Overworld, the Nether and the End.")
        if not place:
            return tell(player, "Not saved. The server didn't say where you are. Try again.")
        dim, x, y, z = place
        with self.lock:
            refusal = self.refusal(who, name)
            if refusal:
                return tell(player, refusal)
            used = {r[0] for r in self.rows}
            wid = next(i for i in iter(lambda: "g" + os.urandom(4).hex(), None) if i not in used)
            row = [wid, name, player, dim, x, y, z, int(time.time()), icon, display, auto, 0]
            self.rows = self.rows + [row]
            if not self.save():
                self.rows = self.rows[:-1]
                return tell(player, "Not saved: something went wrong. Try again.")
            count = sum(1 for r in self.rows if r[2].lower() == who)
        self.publish()
        return tell(player, f'Saved "{wp_shown(row)}"{wp_looks(icon, display)} at {x}, {y}, {z} in {WP_DIMS[dim]}. '
                            f'{count} of {self.per_player}.')

    def find(self, who, name):
        """`who`'s row called `name`, whatever its capitals: as stored, else as shown
        ("mossy_fox's home" for one saved without a name)."""
        mine = [r for r in self.rows if r[2].lower() == who]
        return (next((r for r in mine if r[1].lower() == name.lower()), None)
                or next((r for r in mine if wp_shown(r).lower() == name.lower()), None))

    def free_name(self, who, base):
        """`base`, or "base 2", "base 3"... : the first `who` doesn't have. None if there is none."""
        taken = {r[1].lower() for r in self.rows if r[2].lower() == who}
        for n in range(1, 1000):
            name = base if n == 1 else f"{base} {n}"
            if name.lower() not in taken:
                return name if WP_NAME_RE.fullmatch(name) else None
        return None

    def refusal(self, who, name):
        """Why `who` can't save `name` now, or None."""
        with self.lock:
            mine = [r for r in self.rows if r[2].lower() == who]
            have = next((r for r in mine if r[1].lower() == name.lower()), None)
            if have:
                return f'Not saved. You already have "{wp_shown(have)}". Remove it first with !unsave.'
            if len(mine) >= self.per_player:
                return f"Not saved. You have {len(mine)} waypoints, the most a player can have. Remove one with !unsave."
            if len(self.rows) + self.pins >= self.per_world:
                return f"Not saved. This world has {self.per_world} waypoints, the most it can have."
        return None


WAYPOINTS = None  # the running WaypointBook (None in `render` and in tests)


# ---- web chat: the game's chat on the page, and the page's messages in the game ------
# The page shows the current session's chat and lets the owner and moderators answer. The two
# sides meet in a small Firestore database of their own (contract: meta/current,
# sessions/{sid}/lines, sessions/{sid}/out). This agent is the only writer of lines; the page
# function is the only writer of out; browsers only read.
#
# Switched on by metadata key `mc-chat` = {"v":1,"project":"..","database":".."}. Without it
# nothing here runs: no thread, no token, no request (the VM may have no service account).
# The access token is the VM's own, from the metadata server; nothing else is stored.
#
# What goes out is decided line by line, whole lines only (fullmatch), on the strict head the
# waypoints use (WP_LOG_HEAD: the server thread, the game's own logger or none). Five kinds
# belong to a player: chat, join, leave, death, advancement. A sixth, "sys", is what the server
# itself announces (/say, /me, command feedback: see CHAT_SYS_RE) and is shown with no name.
# Everything else in the log (errors, warnings, other threads and loggers, a mod's lines that
# look like chat) matches nothing and is dropped. For the five, the name must be on
# the allowlist; having seen that player's join is not required (a join can be missed, and a
# line from someone not known to be in counts them in: see ChatRelay.take). A death counts only
# if its wording is one of the game's own (CHAT_DEATHS). Text is cleaned and capped; a line that
# isn't chat and has an address in it is dropped whatever else it says.
#
# What comes in (an out document) is checked again here: 16 hex id, an allowlisted name, 1-100
# characters on one line, recent. It is sent with `tellraw @a` as two plain text parts made by
# json.dumps: no click or hover events, no selectors, nothing the text could turn into. At most
# CHAT_SENDS a minute whatever the page asks for (a backstop: the page function's own limit
# is lower and is the one people meet), and never the same id twice: the ids handled in the
# last CHAT_DONE_KEEP seconds are remembered, also across an agent restart.
#
# The relay reads the log itself (its own LogTail and thread), so nothing slow that the backup
# watch does (console questions, the once-a-minute checks) holds a chat line up.
#
# A session lasts as long as the server run. So that restarting the agent in the middle of a
# game doesn't empty the page's chat, the session is noted in RUN_DIR/chat.json (gone at every
# boot): the same container run and the same session still named in the database means carry
# on where it was. Lines logged while the agent was down are not caught up on.
CHAT_PROJECT_RE = re.compile(r"[a-z][a-z0-9-]{4,28}[a-z0-9]\Z")
CHAT_DB_RE = re.compile(r"[a-z][a-z0-9-]{2,61}[a-z0-9]\Z")
CHAT_SID_RE = re.compile(r"[a-z0-9]{8,32}\Z")
CHAT_OUT_ID_RE = re.compile(r"[0-9a-f]{16}\Z")
CHAT_DOC_RE = re.compile(r"[A-Za-z0-9_-]{1,64}\Z")   # a document id we are willing to put in a delete
CHAT_KINDS = ("chat", "join", "leave", "death", "adv", "web", "sys")
CHAT_KEEP = 200            # lines in the database, and the most waiting to be written
CHAT_TEXT = 256
CHAT_OUT_TEXT = 100
CHAT_MAX_LINE = 700        # a log line longer than this is no chat line (chat itself stops at 256)
CHAT_BATCH = 50            # lines in one commit when they bunch up
CHAT_POLL, CHAT_POLL_IDLE = 1, 5      # seconds between looks at `out`: someone online / nobody
CHAT_RUN_EVERY = 5         # seconds between looks at the container
CHAT_OUT_BATCH = 10
# Seconds: how old, and how far ahead, an out message may be when it is about to be said. The
# page tells its writer "not sent" after 30 s, and that must be true: the age is measured right
# before the console command, which itself gets CHAT_SAY_TIMEOUT, and 12 + 10 is well under 30.
CHAT_OUT_OLD, CHAT_OUT_EARLY = 12, 120
CHAT_SAY_TIMEOUT = 10
CHAT_DONE_KEEP = 150       # seconds an out id is remembered after it was said or dropped
CHAT_DONE_MOST = 500       # ... and how many at most
# Web messages sent into the game per rolling minute. The page function allows 30 a minute for
# the whole page; its minute and this one don't start together, so this is set higher: nothing
# the page let through honestly is dropped here, and a flood past the page still stops.
CHAT_SENDS = 40
CHAT_SYS_MOST = 20         # "sys" lines shown per rolling minute (a command block can announce without end)
CHAT_HTTP = 5              # seconds, every request
CHAT_TOKEN_BACKOFF = 30
CHAT_STOP_SECONDS = 8      # what a SIGTERM gets to clean up
CHAT_LOOK = 0.5            # seconds between the relay's looks at the server log
_CHAT_NAME = r"([A-Za-z0-9_]{3,16})"
# Who or what did it, and with what: a mob's or player's name, and an item as the game writes
# it. Letters, digits, space, - _ and ' only: no dot or colon, so never an address.
_CHAT_E = r"[A-Za-z0-9_][A-Za-z0-9_' -]{0,39}"
_CHAT_I = r"\[[A-Za-z0-9_' -]{1,40}\]"
# The game's own death sentences (what follows the name). Nothing else is a death.
CHAT_DEATHS = (
    r"was slain by {E}(?: using {I})?",
    r"was shot by {E}(?: using {I})?",
    r"was shot by a skull from {E}(?: using {I})?",
    r"was fireballed by {E}(?: using {I})?",
    r"was pummeled by {E}(?: using {I})?",
    r"was impaled by {E}(?: with {I})?",
    r"was smashed by {E}(?: with {I})?",
    r"was killed by {E} using (?:magic|{I})",
    r"was killed by magic(?: whilst trying to escape {E})?",
    r"was killed by even more magic",
    r"was killed(?: whilst fighting {E})?",
    r"was killed(?: by {I})? whilst trying to hurt {E}",
    r"was killed by \[Intentional Game Design\]",
    r"blew up",
    r"was blown up by {E}(?: using {I})?",
    r"hit the ground too hard(?: whilst trying to escape {E})?",
    r"fell from a high place",
    r"fell off a ladder",
    r"fell off some (?:twisting |weeping )?vines",
    r"fell off scaffolding",
    r"fell while climbing",
    r"was doomed to fall(?: by {E}(?: using {I})?)?",
    r"fell too far and was finished by {E}(?: using {I})?",
    r"fell out of the world",
    r"didn't want to live in the same world as {E}",
    r"left the confines of this world(?: whilst fighting {E})?",
    r"drowned(?: whilst trying to escape {E})?",
    r"died from dehydration(?: whilst trying to escape {E})?",
    r"died(?: because of {E})?",
    r"experienced kinetic energy(?: whilst trying to escape {E})?",
    r"went up in flames",
    r"walked into fire whilst fighting {E}",
    r"burned to death",
    r"was burned to a crisp whilst fighting {E}(?: wielding {I})?",
    r"tried to swim in lava(?: to escape {E})?",
    r"discovered the floor was lava",
    r"walked into the danger zone due to {E}",
    r"suffocated in a wall(?: whilst fighting {E})?",
    r"was squished too much",
    r"was squashed by {E}",
    r"was squashed by a falling (?:anvil|block)(?: whilst fighting {E})?",
    r"was skewered by a falling stalactite(?: whilst fighting {E})?",
    r"was impaled on a stalagmite(?: whilst fighting {E})?",
    r"starved to death(?: whilst fighting {E})?",
    r"was pricked to death",
    r"walked into a cactus whilst trying to escape {E}",
    r"was poked to death by a sweet berry bush(?: whilst trying to escape {E})?",
    r"was stung to death(?: by {E}(?: using {I})?)?",
    r"froze to death",
    r"was frozen to death by {E}",
    r"was struck by lightning(?: whilst fighting {E})?",
    r"withered away(?: whilst fighting {E})?",
    r"went off with a bang(?: whilst fighting {E}| due to a firework fired from {I} by {E})?",
    r"was roasted in dragon's breath(?: by {E})?",
    r"was obliterated by a sonically-charged shriek(?: whilst trying to escape {E}(?: wielding {I})?)?",
)
# All used with fullmatch on one log line.
CHAT_SAID_RE = re.compile(WP_LOG_HEAD + r"(?:\[Not Secure\] )?<" + _CHAT_NAME + r"> (.*)\Z")
# Minecraft 26 puts "System chat: " before the server's own announcements (1.20 doesn't). Never
# allowed on what a player says: that is always "<name> text", so typing it stays their chat.
_CHAT_SYS = r"(?:System chat: )?"
CHAT_CAME_RE = re.compile(WP_LOG_HEAD + _CHAT_SYS + _CHAT_NAME + r"(?: \(formerly known as [A-Za-z0-9_]{3,16}\))?"
                          r" (joined|left) the game\Z")
CHAT_ADV_RE = re.compile(WP_LOG_HEAD + _CHAT_SYS + _CHAT_NAME + r" (has (?:made the advancement|completed the challenge"
                         r"|reached the goal) \[[^\[\]]{1,80}\])\Z")
CHAT_DEATH_RE = re.compile(WP_LOG_HEAD + _CHAT_SYS + _CHAT_NAME + " ("
                           + "|".join(d.replace("{E}", _CHAT_E).replace("{I}", _CHAT_I) for d in CHAT_DEATHS)
                           + r")\Z")
# What the server itself says, shown as kind "sys" with no name: never a player's line, whatever
# it contains. On Minecraft 26 that is everything after "System chat: " that isn't one of the
# kinds above (/say, /me, an operator's command feedback, any other announcement; "<name> hi"
# after the prefix too: a player's own chat never has it). Before 26 nothing marks the server's
# announcements, so only the forms /say and /me are known to write: "[Server] text", "[Name]
# text" ("[Rcon] text" over rcon) and "* Name text", each perhaps after "[Not Secure] ".
CHAT_SYS_RE = re.compile(WP_LOG_HEAD + r"(?:System chat: (.*)|(?:\[Not Secure\] )?"
                         r"((?:\[[A-Za-z0-9_]{3,16}\]|\* [A-Za-z0-9_]{3,16}) .*))\Z")
_CHAT_BREAKS = "\n\r\x0b\x0c\x85\u2028\u2029"


def parse_chat(raw):
    """Metadata key mc-chat: (project, database), or None when the chat isn't set up."""
    try:
        v = json.loads(raw) if isinstance(raw, str) and len(raw) <= 400 else None
    except (ValueError, RecursionError):
        return None
    if not isinstance(v, dict) or type(v.get("v")) is not int or v["v"] != 1:
        return None
    project, database = v.get("project"), v.get("database")
    if not (isinstance(project, str) and CHAT_PROJECT_RE.fullmatch(project)
            and isinstance(database, str) and CHAT_DB_RE.fullmatch(database)):
        return None
    return project, database


def chat_clean(s, cap=None):
    """Chat text as plain text on one line: no escape sequences, control or direction characters.
    Unlike clean_text it leaves addresses alone: what a player typed is theirs to show."""
    s = CTRL_RE.sub("", ANSI_RE.sub("", s.replace("\t", " "))).strip()
    return s if cap is None else s[:cap]


def chat_parse(line):
    """(kind, name, text) if this whole log line is one of the kinds the page may show: the
    five that belong to a player, or ("sys", "", text) for what the server itself announced."""
    if len(line) > CHAT_MAX_LINE:
        return None
    m = CHAT_SAID_RE.fullmatch(line)
    if m:
        text = chat_clean(m.group(2), CHAT_TEXT)
        return ("chat", m.group(1), text) if text else None
    m = CHAT_CAME_RE.fullmatch(line)
    if m:
        return ("join" if m.group(2) == "joined" else "leave", m.group(1), "")
    m = CHAT_ADV_RE.fullmatch(line)
    kind = "adv"
    if not m:
        m, kind = CHAT_DEATH_RE.fullmatch(line), "death"
    if not m:
        m = CHAT_SYS_RE.fullmatch(line)
        raw = (m.group(1) if m.group(1) is not None else m.group(2)) if m else ""
        # Not shown: "[Rcon: ...]" is housekeeping (the agent's own save-all, a backup, a stop),
        # and "[web] ..." would be the echo of what the relay itself sent.
        if raw.startswith(("[Rcon: ", "[web] ")):
            return None
        # Addresses go, as in the log viewer: only a player's own chat may carry one.
        text = IP6_RE.sub("[ip]", IP4_RE.sub("[ip]", IP_PEER_RE.sub("/[ip]", chat_clean(raw))))
        text = IP_RUN_RE.sub("[ip]", text)[:CHAT_TEXT].strip()
        return ("sys", "", text) if text else None
    text = chat_clean(m.group(2), CHAT_TEXT)
    # Only a player's own chat may carry something that looks like an address.
    if not text or text != m.group(2) or IP4_RE.search(text) or IP6_RE.search(text) or IP_PEER_RE.search(text):
        return None
    return kind, m.group(1), text


def chat_out_valid(oid, f, allowed, now):
    """An out document's (name, text) if it may be said in the game, else None. `allowed` maps
    lower-case names to the allowlist's spelling. The page function checked all of this; the
    game is told nothing on its word alone."""
    if not (isinstance(oid, str) and CHAT_OUT_ID_RE.fullmatch(oid)) or f.get("id") != oid:
        return None
    name, text, t = f.get("name"), f.get("text"), f.get("t")
    who = allowed.get(name.lower()) if isinstance(name, str) and USER_RE.fullmatch(name) else None
    if not who or type(t) is not int or not isinstance(text, str) or len(text) > CHAT_OUT_TEXT * 4:
        return None
    if not (now - CHAT_OUT_OLD) * 1000 <= t <= (now + CHAT_OUT_EARLY) * 1000:
        return None
    if any(ch in text for ch in _CHAT_BREAKS):
        return None
    text = chat_clean(text.replace("\u00a7", ""))   # no section sign: the game reads it as a colour code
    return (who, text) if 1 <= len(text) <= CHAT_OUT_TEXT else None


TIMED_OUT = object()   # run_maybe: the command was started and not heard from in time


def run_maybe(args, timeout):
    """Like run(), but tells apart a command that never started (None) from one that started
    and didn't finish in time (TIMED_OUT): the second may well have done what it was for."""
    try:
        return subprocess.run(args, capture_output=True, text=True, timeout=timeout, check=False)
    except subprocess.TimeoutExpired:
        log(f"{args[:5]}: no answer in {timeout} s")
        return TIMED_OUT
    except OSError as exc:
        log(f"{args[:3]}: {exc}")
        return None


def system_stopping():
    """True when the whole VM is going down (not just this agent being restarted)."""
    r = run(["systemctl", "is-system-running"], 2)
    return bool(r) and r.stdout.strip() == "stopping"


def chat_say(who, text):
    """A web message to everyone in the game: two plain text parts, nothing else. "yes" if the
    server took it, "no" if it certainly didn't (not running, not ready), "unknown" if the
    command was sent and no answer came: players may have seen it."""
    assert USER_RE.fullmatch(who) and 1 <= len(text) <= CHAT_OUT_TEXT
    msg = json.dumps([{"text": f"[web] {who}: ", "color": "aqua"}, {"text": text, "color": "white"}])
    r = run_maybe(["docker", "exec", "mc", "rcon-cli", "tellraw", "@a", msg], CHAT_SAY_TIMEOUT)   # one argument, like tell()
    if r is TIMED_OUT:
        return "unknown"
    return "yes" if r and r.returncode == 0 else "no"


def chat_seed(run):
    """Who was online already, lower case, when the relay first meets a server run: what the
    play-time ledger has open, if it is about this same run (it survives an agent restart)."""
    led = _stats["led"]
    if not led or not run or led.get("run") != run:
        return set()
    return {k for k in list(led["open"]) if USER_RE.fullmatch(k)}


def fs_fields(d):
    """Firestore's REST encoding: whole numbers and strings; a dict is passed as it is (fs_time)."""
    return {k: v if isinstance(v, dict) else {"integerValue": str(v)} if type(v) is int else {"stringValue": str(v)}
            for k, v in d.items()}


def fs_time(seconds):
    return {"timestampValue": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(seconds))}


def fs_plain(fields):
    """The strings and whole numbers of a Firestore document; anything else is left out."""
    out = {}
    for k, v in (fields.items() if isinstance(fields, dict) else ()):
        if not isinstance(v, dict):
            continue
        if isinstance(v.get("stringValue"), str):
            out[k] = v["stringValue"]
        elif type(v.get("integerValue")) in (str, int) and re.fullmatch(r"-?[0-9]{1,18}", str(v["integerValue"])):
            out[k] = int(v["integerValue"])   # REST sends whole numbers as strings
    return out


class ChatDown(Exception):
    """The database (or the token for it) can't be had right now. Carries no message text."""


class ChatStore:
    """Just enough of Firestore's REST API: commit, runQuery and get, with the VM's own token.
    Every failure becomes ChatDown and one short log line per kind of failure (never a token,
    never a message)."""

    def __init__(self, project, database):
        self.root = f"projects/{project}/databases/{database}/documents"
        self.url = "https://firestore.googleapis.com/v1/" + self.root
        self.deadline = None      # set while the agent is stopping: no request may run past it
        self._token, self._token_until, self._token_retry = None, 0.0, 0.0
        self._said = None

    def doc(self, path):
        return self.root + "/" + path

    def down(self, kind):
        if kind != self._said:   # once per kind of trouble, again after it has worked in between
            self._said = kind
            log(f"chat: {kind}")
        return ChatDown(kind)

    def _left(self):
        left = CHAT_HTTP if self.deadline is None else min(CHAT_HTTP, self.deadline - time.monotonic())
        if left < 0.2:
            raise ChatDown("out of time")
        return left

    def token(self):
        now = time.monotonic()
        if self._token and now < self._token_until:
            return self._token
        self._token = None
        if now < self._token_retry:
            raise ChatDown("no access token")
        try:
            req = urllib.request.Request(MD + "/service-accounts/default/token", headers=HDR)
            with urllib.request.urlopen(req, timeout=self._left()) as r:
                d = json.loads(r.read(20000))
            token, life = d["access_token"], d["expires_in"]
            if not (isinstance(token, str) and re.fullmatch(r"[A-Za-z0-9._~+/=-]{20,4096}", token)
                    and type(life) in (int, float) and life > 0):
                raise ValueError("token")
        except urllib.error.HTTPError as exc:
            kind = f"no access token (the metadata server answered {exc.code})"
        except (urllib.error.URLError, OSError, ValueError, KeyError, TypeError, http.client.HTTPException) as exc:
            kind = f"no access token ({type(exc).__name__})"
        else:
            self._token, self._token_until = token, now + max(0, life - 60)
            return token
        self._token_retry = now + CHAT_TOKEN_BACKOFF
        raise self.down(kind)

    def _call(self, method, url, body=None):
        token = self.token()
        req = urllib.request.Request(url, data=None if body is None else json.dumps(body).encode(), method=method,
                                     headers={"Authorization": "Bearer " + token, "Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=self._left()) as r:
                out = json.loads(r.read(4_000_000) or b"null")
        except urllib.error.HTTPError as exc:
            if exc.code == 404 and method == "GET":
                self._said = None
                return None
            if exc.code == 401:
                self._token = None
            raise self.down(f"the database answered {exc.code}")
        except (urllib.error.URLError, OSError, ValueError, http.client.HTTPException) as exc:
            raise self.down(f"the database can't be reached ({type(exc).__name__})")
        self._said = None
        return out

    def commit(self, writes):
        """All of `writes` or none: {"update": {"name", "fields"}} and {"delete": name}."""
        self._call("POST", self.url + ":commit", {"writes": writes})

    def run_query(self, parent, collection, order=None, limit=CHAT_OUT_BATCH, names_only=False, desc=False):
        """Documents of one collection under `parent` ("" = the top), as Firestore returns them."""
        q = {"from": [{"collectionId": collection}], "limit": limit}
        if order:
            q["orderBy"] = [{"field": {"fieldPath": order}, "direction": "DESCENDING" if desc else "ASCENDING"}]
        if names_only:
            q["select"] = {"fields": [{"fieldPath": "__name__"}]}
        rows = self._call("POST", self.url + ("/" + parent if parent else "") + ":runQuery", {"structuredQuery": q})
        return [r["document"] for r in rows if isinstance(r, dict) and isinstance(r.get("document"), dict)] \
            if isinstance(rows, list) else []

    def get(self, path):
        """One document's plain fields, or None if there is no such document."""
        d = self._call("GET", self.url + "/" + path)
        return fs_plain(d.get("fields")) if isinstance(d, dict) else None


class ChatRelay:
    """The game's chat to the page and the page's messages to the game.

    Its own three threads, started the first time the chat is on: one reads the server log
    (read_log: decides and queues, never waits), one writes queued lines to the database in
    order (write_step), and one follows the server run, keeps the session, fetches and sends
    the page's messages and tells joiners (step). The main loop only says what the settings
    are (sync).
    """

    def __init__(self, make_store=None, threads=True, log_path=None):
        self.lock = threading.RLock()
        self._cv = threading.Condition(self.lock)
        self._io = threading.Lock()        # held while a session starts or ends, and by each commit of lines
        self._wake, self._pause = threading.Event(), threading.Event()
        self.make_store, self.threads, self._started = make_store or ChatStore, threads, False
        self.log_path, self._tail = log_path, None
        self._want = None                  # (project, database) the settings ask for; None = off
        self.cfg, self.store = None, None  # what the relay's thread is working with
        self.allowed = {}                  # the allowlist: lower case -> its own spelling
        self.online = set()                # lower case: who has a line since their last leave
        self.run, self._checked = None, None   # the server run last seen (container start time, "" = stopped)
        self.sid, self.n = None, 0         # this run's session and the last line number written
        self.queue = []                    # lines waiting for the writer, oldest first
        self._ending = None                # (store, sid, n) of a session still to be taken out of the database
        self._done = {}                    # out ids handled (said or dropped) -> when; kept CHAT_DONE_KEEP s
        self._pending = set()              # ... whose line (and delete) is still in the queue
        self._sends = []                   # times of the last sends, for the cap
        self._sys = []                     # times of the last "sys" lines shown, for theirs
        self._noted = {}                   # what was last logged when (one line a minute per kind)
        self._closing = False
        self.sent, self._said = 0, (0, float("-inf"))   # lines written, and (how many, when) last logged

    @property
    def enabled(self):
        return self._want is not None

    # -- from the main loop --

    def set_players(self, players):
        allowed = {p["name"].lower(): p["name"] for p in players or [] if USER_RE.fullmatch(p["name"])}
        with self.lock:
            self.allowed = allowed

    def sync(self, attrs, players):
        """Every turn of the main loop: the allowlist, and whether the chat is set up. Never raises."""
        try:
            self.set_players(players)
            want = None if self._closing else parse_chat(attrs.get("mc-chat"))
            if want != self._want:
                log("chat: " + ("on" if want else "off"))
                self._want = want
                self._wake.set()
            if want and not self._started:
                self._started = True
                if self.threads:
                    self.start()
        except Exception as exc:  # noqa: BLE001 - the chat never stops the settings loop
            log(f"chat: {type(exc).__name__}")

    def start(self):
        """The first time the chat is on: the three threads, and a tidy end on SIGTERM."""
        try:
            signal.signal(signal.SIGTERM, self.on_signal)
            signal.signal(signal.SIGINT, self.on_signal)
        except (ValueError, OSError) as exc:   # not the main thread: carry on without
            log(f"chat: no stop handler ({type(exc).__name__})")
        threading.Thread(target=self.run_log, name="chat-log", daemon=True).start()
        threading.Thread(target=self.run_writer, name="chat-writer", daemon=True).start()
        threading.Thread(target=self.run_relay, name="chat-relay", daemon=True).start()

    def on_signal(self, signum, frame):
        """SIGTERM or SIGINT, in the main thread. The clean-up is done right here rather than
        handed to another thread and waited for: the main thread may have been stopped while it
        held this relay's lock (re-entrant, so it is no obstacle here; it would be one there).
        close() keeps to its time limit, then the agent exits."""
        if self._closing:
            return
        self.close()
        sys.exit(0)

    def close(self, limit=CHAT_STOP_SECONDS):
        """The agent is stopping. If the VM is going down, end the session (the page must not
        show a chat nobody is behind); if only the agent is, e.g. a restart, leave the session
        as it is for the next agent to pick up. `limit` seconds at most. Never raises."""
        try:
            self._closing, self._want = True, None
            deadline = time.monotonic() + limit
            for store in {self.store, (self._ending or (None,))[0]} - {None}:
                store.deadline = deadline   # no request runs past it, however many there are
            if system_stopping():
                self._end(wait=limit / 4)
            elif self.sid:
                with self.lock:
                    self._save()
                log("chat: the agent is stopping, the server is not: the session is kept")
        except Exception as exc:  # noqa: BLE001
            log(f"chat: stop: {type(exc).__name__}")

    # -- the log thread --

    def run_log(self):
        while True:
            wait = CHAT_LOOK
            try:
                self.read_log()
            except Exception as exc:  # noqa: BLE001 - keep reading
                log(f"chat: log: {type(exc).__name__}")
                wait = 5
            self._pause.wait(wait)   # never set: a sleep

    def read_log(self, now=None):
        """One look at the server log. Lines from before the chat was on (or from while it was
        off) are never shown: the reader starts at the end of the log each time it is switched on."""
        if self._want is None:
            self._tail = None
            return
        if self._tail is None:
            self._tail = LogTail(self.log_path)
        for line in self._tail.read_lines():
            self.handle_line(line, time.time() if now is None else now)

    def handle_line(self, line, now):
        """One new log line. Never raises and never waits for the network or the console."""
        try:
            if self._want is None:
                return
            got = chat_parse(line)
            if got:
                self.take(*got, now)
        except Exception as exc:  # noqa: BLE001 - never the line itself in the log
            log(f"chat: line: {type(exc).__name__}")

    def take(self, kind, name, text, now):
        """Queue one recognised line. The whole-line pattern and the allowlist say it is real,
        not having seen the join: that can be missed (a late start, a new wording), so a line
        from someone not known to be in counts them in. What isn't shown is logged."""
        why, shown = None, False
        with self.lock:
            who = self.allowed.get(name.lower())
            if kind == "sys":
                # Nobody's line: no allowlist to ask, nobody counted in. Capped.
                self._sys = [t for t in self._sys if 0 <= now - t < 60]
                if len(self._sys) >= CHAT_SYS_MOST:
                    why = f"a server announcement was not shown: over the limit of {CHAT_SYS_MOST} a minute"
                else:
                    self._sys.append(now)
                    shown = self._push({"k": "sys", "who": "", "text": text, "t": int(now * 1000)})
                    if not shown:
                        why = "a line was not shown: no chat session with the database yet"
            elif not who:
                why = "a line from a player not on the allowlist was not shown"
            else:
                key = who.lower()
                if kind == "leave":
                    self.online.discard(key)
                else:
                    if kind != "join" and key not in self.online:
                        why = "a line from a player the agent has not seen join: shown"
                    self.online.add(key)
                shown = self._push({"k": kind, "who": who, "text": text, "t": int(now * 1000)})
                if not shown:
                    why = "a line was not shown: no chat session with the database yet"
        if why:
            self._note(why)   # never the name or the text
        if who and kind != "leave":
            self._wake.set()   # someone is in: ask the page for messages now, not CHAT_POLL_IDLE from now
        return shown

    def _push(self, item, sid=None):
        """Queue a line for the writer (under the lock). False without a session, or not `sid`'s."""
        if self.sid is None or (sid is not None and sid != self.sid):
            return False
        self.queue.append(item)
        while len(self.queue) > CHAT_KEEP:   # the database is away: the oldest go, as they would there
            self._pending.discard(self.queue.pop(0).get("id"))
        self._cv.notify_all()
        return True

    def _note(self, text):
        """An agent-event line for the owner, at most one a minute per kind (never message text)."""
        now = time.monotonic()
        if now - self._noted.get(text, float("-inf")) >= 60:
            self._noted[text] = now
            log("chat: " + text)

    # -- the session's note on disk (see "web chat" above) --

    def _save(self):
        """(under the lock) Note the session for an agent that starts after this one."""
        if self.sid is None or self.cfg is None:
            return
        try:
            os.makedirs(RUN_DIR, exist_ok=True)
            write_atomic(os.path.join(RUN_DIR, "chat.json"), json.dumps(
                {"v": 1, "db": list(self.cfg), "run": self.run, "sid": self.sid, "n": self.n,
                 "done": [[k, int(t)] for k, t in self._done.items()]}), 0o600)
        except OSError as exc:
            self._note(f"session not noted ({type(exc).__name__})")

    def _saved(self):
        """The note, if every part of it is what this agent would have written for this database."""
        try:
            with open(os.path.join(RUN_DIR, "chat.json")) as f:
                v = json.loads(f.read(100000))
        except (OSError, ValueError, RecursionError):
            return None
        if not isinstance(v, dict) or type(v.get("v")) is not int or v["v"] != 1 or v.get("db") != list(self.cfg or ()):
            return None
        run, sid, n, done = v.get("run"), v.get("sid"), v.get("n"), v.get("done")
        if not (isinstance(done, list) and len(done) <= CHAT_DONE_MOST
                and all(isinstance(d, list) and len(d) == 2 and isinstance(d[0], str) and CHAT_OUT_ID_RE.fullmatch(d[0])
                        and type(d[1]) is int and 0 <= d[1] < 10 ** 11 for d in done)):
            return None
        if not (isinstance(run, str) and RUN_RE.fullmatch(run) and isinstance(sid, str) and CHAT_SID_RE.fullmatch(sid)
                and type(n) is int and 0 <= n < 10 ** 9):
            return None
        return {"run": run, "sid": sid, "n": n, "done": {k: t for k, t in done}}

    def _forget(self):
        try:
            os.remove(os.path.join(RUN_DIR, "chat.json"))
        except OSError:
            pass

    # -- the writer thread --

    def run_writer(self):
        wait = 0
        while True:
            with self._cv:
                if not self.queue:
                    self._cv.wait(5)
            try:
                ok = self.write_step()
            except Exception as exc:  # noqa: BLE001
                ok = False
                log(f"chat: writer: {type(exc).__name__}")
            wait = 0 if ok else min(30, max(1, wait * 2))
            if wait:
                self._pause.wait(wait)

    def write_step(self):
        """Write the oldest waiting lines (up to CHAT_BATCH) in one commit. Line n goes in with
        the delete of line n - CHAT_KEEP, and a web line with the delete of its out document.
        False if the database didn't take them (they stay queued)."""
        with self._io:
            with self.lock:
                sid, store, n, batch = self.sid, self.store, self.n, self.queue[:CHAT_BATCH]
            if sid is None or not batch:
                return True
            writes = []
            for it in batch:
                n += 1
                line = {"n": n, "t": it["t"], "k": it["k"], "who": it["who"], "text": it["text"],
                        "expireAt": fs_time(it["t"] // 1000 + 86400)}
                if it["k"] == "web":
                    line["id"] = it["id"]
                writes.append({"update": {"name": store.doc(f"sessions/{sid}/lines/{n:010d}"), "fields": fs_fields(line)}})
                if n > CHAT_KEEP:
                    writes.append({"delete": store.doc(f"sessions/{sid}/lines/{n - CHAT_KEEP:010d}")})
                if it.get("out"):
                    writes.append({"delete": it["out"]})
            try:
                store.commit(writes)
            except ChatDown:
                return False
            with self.lock:
                self.n = n
                self.sent += len(batch)
                done = {id(it) for it in batch}
                self.queue = [it for it in self.queue if id(it) not in done]
                self._pending.difference_update(it.get("id") for it in batch)
                self._save()
            self.tally()
            return True

    def tally(self):
        """For the journal: lines written since this agent started, when changed, once a minute."""
        with self.lock:
            now = time.monotonic()
            if self.sent == self._said[0] or now - self._said[1] < 60:
                return
            self._said = (self.sent, now)
        log(f"chat: {self.sent} lines relayed")

    # -- the relay's own thread --

    def run_relay(self):
        while True:
            try:
                wait = self.step()
            except Exception as exc:  # noqa: BLE001
                log(f"chat: {type(exc).__name__}")
                wait = CHAT_POLL_IDLE
            self._wake.wait(wait)
            self._wake.clear()

    def step(self, now=None):
        """One turn; returns the seconds to wait before the next. `now` is for tests: left out,
        the clock is read where it is used, since asking docker can take a while."""
        if self._closing:
            return CHAT_POLL_IDLE   # whatever is left is close()'s to decide
        want = self._want
        if want != self.cfg:   # switched on, off, or pointed at another database
            self._end()
            self.cfg, self.store = want, (self.make_store(*want) if want else None)
            self.run, self._checked = None, None
        if self.cfg is None:
            return CHAT_POLL_IDLE
        mono = time.monotonic()
        if self._checked is None or mono - self._checked >= CHAT_RUN_EVERY:
            self._checked = mono
            self.look(container_run())
        if self.sid is not None:
            self.poll(time.time if now is None else now)
        self.tally()
        return CHAT_POLL if self.sid is not None and self.online else CHAT_POLL_IDLE

    def look(self, run):
        """Follow the server run: a new start time is a new session, a stopped container ends it."""
        if run is None:
            return   # docker didn't say: assume nothing
        if run != self.run:
            seed = chat_seed(run)
            with self.lock:
                # The first run this relay meets may have players in it already; a later one starts empty.
                self.online = (self.online | seed) if self.run is None and run else seed
            self.run = run
            self._end()
        with self._io:
            if self._finish() and run and self.sid is None and not self._closing:
                self._begin()

    def _begin(self):
        """A session for this server run (with _io held). If an agent before this one left a
        note about this same run and the database still names its session, that session goes
        on; otherwise whatever session is there is cleared out and a new one is named."""
        store = self.store
        try:
            old = (store.get("meta/current") or {}).get("sid")
            note = self._saved()
            if note and note["run"] == self.run and note["sid"] == old:
                # The note may be a commit behind: the newest line in the database decides too.
                top = store.run_query(f"sessions/{old}", "lines", order="n", limit=1, names_only=True, desc=True)
                last = top[0]["name"].rsplit("/", 1)[-1] if top and isinstance(top[0].get("name"), str) else ""
                n = max(note["n"], int(last) if re.fullmatch(r"[0-9]{10}", last) else 0)
                sid, done, how = old, note["done"], "resumed"
            else:
                if isinstance(old, str) and CHAT_SID_RE.fullmatch(old):
                    self.wipe(store, old)
                sid, n, done, how = os.urandom(8).hex(), 0, None, "started"
                store.commit([{"update": {"name": store.doc("meta/current"),
                                          "fields": fs_fields({"sid": sid, "at": int(time.time())})}}])
        except ChatDown:
            return False   # tried again at the next look
        with self.lock:
            self.sid, self.n, self.queue = sid, n, []
            if done is not None:   # what the agent before this one said or dropped just now
                self._done = dict(done, **self._done)
            self._pending.clear()
            self._save()
        log(f"chat: session {how}")
        return True

    def _end(self, wait=10):
        """Stop the session here at once, then take it out of the database (tried again later if
        that fails; the page function also clears a session whose VM is gone)."""
        got = self._io.acquire(timeout=wait)   # let a commit in flight finish first, if it will
        try:
            with self.lock:
                if self.sid:
                    self._ending = (self.store, self.sid, self.n)
                    self._forget()
                self.sid, self.queue = None, []
                self._pending.clear()
            return self._finish()
        finally:
            if got:
                self._io.release()

    def _finish(self):
        """Take an ended session out of the database. True when nothing is left to do."""
        if not self._ending:
            return True
        store, sid, n = self._ending
        try:
            # First, in one commit: no session any more, and the lines we know we wrote.
            writes = [{"update": {"name": store.doc("meta/current"),
                                  "fields": fs_fields({"sid": "", "at": int(time.time())})}}]
            writes += [{"delete": store.doc(f"sessions/{sid}/lines/{i:010d}")}
                       for i in range(max(1, n - CHAT_KEEP + 1), n + 1)]
            store.commit(writes)
            self.wipe(store, sid)   # then whatever else is there (out messages nobody fetched)
        except ChatDown:
            return False
        self._ending = None
        log("chat: session ended")
        return True

    def wipe(self, store, sid):
        """Delete every line and out document of a session, a page of names at a time."""
        for coll in ("lines", "out"):
            prefix = store.doc(f"sessions/{sid}/{coll}/")
            for _ in range(20):
                docs = store.run_query(f"sessions/{sid}", coll, limit=CHAT_KEEP, names_only=True)
                names = [d["name"] for d in docs if isinstance(d.get("name"), str) and d["name"].startswith(prefix)
                         and CHAT_DOC_RE.fullmatch(d["name"][len(prefix):])]
                if not names:
                    break
                store.commit([{"delete": name} for name in names])
                if len(docs) < CHAT_KEEP:
                    break

    def poll(self, clock):
        """Fetch the page's waiting messages, oldest first, and deal with each. `clock` is
        time.time (or, in tests, a fixed time): it is read again for every message."""
        store, sid = self.store, self.sid
        try:
            docs = store.run_query(f"sessions/{sid}", "out", order="t", limit=CHAT_OUT_BATCH)
        except ChatDown:
            return
        for d in docs:
            self.out_one(store, sid, d, clock)

    def out_one(self, store, sid, d, clock):
        """Say one out message in the game, or throw it away. Either way its document goes:
        with the web line in one commit when it was (or may have been) said, on its own when
        it certainly wasn't."""
        name, prefix = d.get("name"), store.doc(f"sessions/{sid}/out/")
        if not isinstance(name, str) or not name.startswith(prefix) or not CHAT_DOC_RE.fullmatch(name[len(prefix):]):
            return   # not a name to put in a delete; the session's end (or its expiry) takes it
        oid = name[len(prefix):]
        capped = False
        # The time is taken here, right before the message is (or isn't) said: the ones before it
        # in this batch may each have kept the console busy for seconds.
        now = clock() if callable(clock) else clock
        with self.lock:
            if oid in self._pending:
                return   # said already; its line and its delete are waiting for the writer
            self._done = {k: t for k, t in self._done.items() if now - t < CHAT_DONE_KEEP}
            # An id handled already is never said again: the page may write the same one twice
            # (a browser that didn't hear the answer asks again with the same id).
            msg = None if oid in self._done else chat_out_valid(oid, fs_plain(d.get("fields")), self.allowed, now)
            if msg:
                self._sends = [t for t in self._sends if now - t < 60]
                if len(self._sends) >= CHAT_SENDS:
                    msg, capped = None, True   # over the cap: dropped, not kept for later
                else:
                    self._sends.append(now)
            if CHAT_OUT_ID_RE.fullmatch(oid) and oid not in self._done:
                while len(self._done) >= CHAT_DONE_MOST:
                    del self._done[next(iter(self._done))]   # the oldest
                self._done[oid] = now   # before it is said: never twice, whatever happens next
                self._save()
        said = chat_say(*msg) if msg else "no"
        if capped:
            self._note(f"a web message was not sent: over the limit of {CHAT_SENDS} a minute")
        elif msg and said == "no":
            self._note("a web message was not sent: the server did not take it")
        elif said == "unknown":
            # Players may have seen it: a line that says so beats a "not sent" that may be untrue.
            self._note("the server did not answer a web message in time: it is shown as sent")
        if said != "no":
            with self.lock:
                if self._push({"k": "web", "who": msg[0], "text": msg[1], "t": int(now * 1000), "id": oid,
                               "out": name}, sid):
                    self._pending.add(oid)
                    return
        try:
            store.commit([{"delete": name}])
        except ChatDown:
            pass   # still there at the next look, and dropped then


CHAT = None  # the running ChatRelay (None in `render`, `mark` and in tests)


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


# ---- the world map ---------------------------------------------------------------------
# After the server has stopped by itself (nobody online), and before mc-autooff powers the VM
# off, the agent draws the map of the current world and uploads what changed. It holds the VM
# on with the BUSY file meanwhile, for MAP_TOTAL seconds at most. A Stop from the page or a Spot
# preemption leaves no time for this (the shutdown script has 30-90 s): the map is then simply
# drawn after the next session, from the same change records.
# Start is never blocked by it: the page asks with mc-wake, and the agent drops the map job and
# starts the server again.

MAPS = MNT + "/maps"                       # <world>/ : tiles, markers.json, map.json (written by mc-map)
MAP_SCRIPT = "/usr/local/sbin/mc-map"      # scripts/mc-map/mc-map.py, installed by the startup script
MAP_BUILD = "/usr/local/share/mc-map"      # its Dockerfile and pinned requirements
MAP_KEY = "mc-map"                         # metadata: the page's signed upload policy
WAKE_KEY = "mc-wake"                       # metadata: "start the server again" (while the VM is still on)
MAP_DRAW_SECONDS = 420
MAP_UPLOAD_SECONDS = 240
MAP_TOTAL = 780                            # the most one map job may hold the VM on (build + draw + upload)
MAP_FILE_MAX = 1_000_000                   # bytes of one file; the policy's own limit is checked by Cloud Storage
MAP_JOB_FILES = 3000                       # the most one session uploads: files, and bytes in all
MAP_JOB_BYTES = 150_000_000
MAP_TYPES = {"png": "image/png", "json": "application/json"}
STOP_KEY = "mc-stop"                       # metadata: "stop the server" (Stop server on the page; the map is drawn, then the VM goes off)
STOP_FRESH = 300                           # a stop request older than this is ignored
WAKE_FRESH = 900                           # a wake request older than this is ignored
MAP_STATES = ("drawing", "uploading", "done", "kept", "failed", "stopped")
MAP_DIMS = ("over", "nether", "end")
MAP_FILE_RE = re.compile(r"^(?:(?:over|nether|end)/[0-3]/-?[0-9]{1,6}_-?[0-9]{1,6}\.png"
                         r"|(?:over|end)/h/-?[0-9]{1,6}_-?[0-9]{1,6}\.png"
                         r"|(?:over|nether|end)/b/-?[0-9]{1,6}_-?[0-9]{1,6}\.png|markers\.json|map\.json)\Z")
# ---- the seed ---------------------------------------------------------------------------
# Read (by mc-map) and uploaded only while the settings allow spoilers for the running world.
SEED_NAME = "seed.json"
SEED_MAX = 4096                            # bytes of seed.json; a real one is under a hundred
SEED_VERSION_RE = re.compile(r"^[0-9A-Za-z][0-9A-Za-z._ -]{0,31}\Z")
SEED_TEXT_RE = re.compile(r"^(?:0|-?[1-9][0-9]{0,18})\Z")
_seed = {"world": None}                    # the world whose seed may be read now (None: no world's)


def seed_allowed(world):
    return bool(world) and _seed["world"] == world


def seed_sync(cfg, applied):
    """From the settings loop, every look: note whether the running world allows spoilers, and
    if it does not, take a seed.json from an earlier pass out of its map folder at once."""
    world = applied.get("world")
    w = cfg["worlds"].get(world) if isinstance(world, str) else None
    on = bool(w) and w.get("map_spoilers") is True and NAME_RE.fullmatch(world) is not None
    _seed["world"] = world if on else None
    if not on and isinstance(world, str) and NAME_RE.fullmatch(world):
        forget_seed(world)


def forget_seed(world):
    path = os.path.join(MAPS, world, SEED_NAME)
    try:
        if os.path.lexists(path):
            os.remove(path)
    except OSError as exc:
        log(f"map: the seed file could not be removed: {exc}")


def clean_seed(raw, world):
    """seed.json as it is uploaded, built again from what mc-map wrote: this world's name, a
    64-bit whole number as text and the game's version (or ""). None if it is anything else."""
    try:
        d = json.loads(raw)
    except (ValueError, RecursionError, TypeError):
        return None
    if not isinstance(d, dict) or d.get("v") != 1 or d.get("world") != world:
        return None
    seed, version = d.get("seed"), d.get("version")
    if not isinstance(seed, str) or not SEED_TEXT_RE.fullmatch(seed) or not -2**63 <= int(seed) < 2**63:
        return None
    version = version if isinstance(version, str) and SEED_VERSION_RE.fullmatch(version) else ""
    return json.dumps({"v": 1, "world": world, "seed": seed, "version": version}, separators=(",", ":")).encode()
MAP_TILE_NAME_RE = re.compile(r"^-?[0-9]{1,6}_-?[0-9]{1,6}\.png\Z")
MAP_BUCKET_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{1,61}[a-z0-9]\Z")
MAP_FIELDS = {
    "policy": re.compile(r"^[A-Za-z0-9+/=]{20,6000}\Z"),
    "x-goog-algorithm": re.compile(r"^GOOG4-RSA-SHA256\Z"),
    "x-goog-credential": re.compile(r"^[A-Za-z0-9@._-]{3,200}/[0-9]{8}/auto/storage/goog4_request\Z"),
    "x-goog-date": re.compile(r"^[0-9]{8}T[0-9]{6}Z\Z"),
    "x-goog-signature": re.compile(r"^[a-f0-9]{64,2048}\Z"),
}
_map = {"state": None, "at": 0}            # reported in mc/state
# ---- the map while the game runs -----------------------------------------------------------
# Every few minutes, while someone is or has just been playing, the region files that changed
# are drawn again and their tiles uploaded, so an open map follows along. It must never be felt
# in the game:
#   - nothing is asked of the server (no "save-all flush": that holds the game's main thread
#     until every chunk is on disk). The game saves by itself; the renderer reads what is there
#     and leaves a file alone that is still being written (mc-map.py, `live`);
#   - one pass at a time, never beside the full pass, an export or a world switch (BUSY);
#   - the renderer runs at the lowest priority there is, held to half a processor and 384 MB,
#     for at most MAP_LIVE_SECONDS, reading at most MAP_LIVE_REGIONS region files;
#   - no pass while the server says it can't keep up, or with more players online than the limit.
# How often, and that limit, come from terraform (metadata mc-map-live); 0 minutes switches it off.
MAP_LIVE_KEY = "mc-map-live"
MAP_LIVE_SECONDS = 45                      # drawing; the container is ended 30 s after that at the latest
MAP_LIVE_UPLOAD_SECONDS = 60
MAP_LIVE_REGIONS = 24                      # region files read in one pass (the rest: next pass)
MAP_LIVE_SETTLE = 0                        # seconds a region file must have been left alone: none. The game writes the
                                           # files people are playing in every few seconds (measured: a change is on disk
                                           # in 1 to 8 s), so any wait would leave those regions undrawn for good. What
                                           # a half-written chunk meets instead is mc-map's checks (see render, `live`).
MAP_LIVE_REGION_BYTES = 64_000_000         # a larger region file waits for the full pass
MAP_LIVE_CPUS = "0.5"
MAP_LIVE_MEMORY = "384m"
MAP_LIVE_FOLDER = "live/"            # under maptiles/<world>/: what the live passes upload (see _upload_map)
MAP_LIVE_FREE = 512_000_000          # no pass with less memory than this to spare on the VM
MAP_LIVE_PASS_BYTES = 256_000_000    # region files read from the disk in one pass, at most
MAP_LIVE_FILES = 20000                     # the most the live passes of one boot upload: files, and bytes in all
MAP_LIVE_BYTES = 1_000_000_000
MAP_LAG_SECONDS = 600                      # "Can't keep up!" in the server's log this recently: no pass
MAP_LAG_WORDS = "Can't keep up!"
MAP_LAG_SETTLE = 60                        # ...unless it was said this soon after "Done": every start says it once
# The server's own "ready" line, in the three shapes the log has:
#   vanilla  [16:40:52] [Server thread/INFO]: Done (21.508s)! For help, type "help"
#   Forge    [16:40:52] [Server thread/INFO] [minecraft/DedicatedServer]: Done (21.508s)! ...
#   Paper    [16:40:52 INFO]: Done (21.508s)! ...
# Never a player's line: theirs has "<name> " (or "[Not Secure] <name> ") after the colon.
MAP_DONE_RE = re.compile(r"\[(\d\d):(\d\d):(\d\d)(?: [A-Z]+\]|\] \[[^\]]*\](?: \[[^\]]*\])?): Done \(")
MAP_LAG_AT_RE = re.compile(r"\[(\d\d):(\d\d):(\d\d)(?: [A-Z]+)?\] ?")
_live = {"thread": None, "stop": None, "began": 0.0, "last": 0.0, "seen": False, "v": 0, "files": 0, "bytes": 0, "why": "",
         "near": []}


def parse_live(raw):
    """(minutes between passes, most players online) from metadata mc-map-live; (0, 0) = off."""
    try:
        v = json.loads(raw) if isinstance(raw, str) and raw else None
    except ValueError:
        return 0, 0
    if not isinstance(v, dict) or v.get("v") != 1:
        return 0, 0
    minutes, most = v.get("minutes"), v.get("max_players")
    ok = lambda n: isinstance(n, int) and not isinstance(n, bool)   # noqa: E731
    if not ok(minutes) or not ok(most) or minutes <= 0:
        return 0, 0
    return min(max(minutes, 2), 60), min(max(most, 1), 100)


def has_map(world):
    """Has a tile of this world ever been uploaded (by a live pass or the one after a session)?"""
    return any(isinstance(k, str) and k.endswith(".png")
               for live in (False, True) for k in upload_record(world, live)[1])


_lag_said = [None]   # the "Done" time whose start-up complaints were last said to be ignored


def server_lagging():
    """True if the server said it can't keep up in the last MAP_LAG_SECONDS (or docker gave no
    answer: then the pass waits too).

    Not counted: what it said while starting. Every start has the line once, as the world loads
    (live, 26.4.1: "Running 2185ms or 43 ticks behind" right at "Done"), and counting it kept
    the map from being drawn for the first ten minutes of every session. So a complaint from
    before the newest "Done" line, or up to MAP_LAG_SETTLE seconds after it, is left out (said
    once in the agent's log). One after that counts as before, and so does one whose time can't
    be read or that has no "Done" line in the same ten minutes."""
    r = run(["docker", "logs", "--since", f"{MAP_LAG_SECONDS}s", "--tail", "400", "mc"], 30)
    if not r or r.returncode != 0:
        return True
    lines = ((r.stdout or "") + "\n" + (r.stderr or "")).splitlines()
    if not any(MAP_LAG_WORDS in line for line in lines):
        return False
    clock = lambda m: int(m.group(1)) * 3600 + int(m.group(2)) * 60 + int(m.group(3))   # noqa: E731
    done = None
    for line in lines:   # the two streams are not in one order: the times say which came first
        m = MAP_DONE_RE.match(line)
        if m and (done is None or (clock(m) - done) % 86400 < 43200):
            done = clock(m)
    start = 0
    for line in lines:
        if MAP_LAG_WORDS not in line:
            continue
        m = MAP_LAG_AT_RE.match(line)
        after = (clock(m) - done) % 86400 if m and done is not None else None
        if after is None or MAP_LAG_SETTLE < after < 43200:
            return True
        start += 1
    if _lag_said[0] != done:
        _lag_said[0] = done
        log(f"live map: {start} \"{MAP_LAG_WORDS}\" from the server's start not counted "
            f"(before \"Done\" or within {MAP_LAG_SETTLE} s of it)")
    return False


def stop_live():
    """End a live pass. Does not wait for it: the settings loop goes on, and what must not run
    beside it (the full pass, another upload) waits by itself (run_map, _upload_lock)."""
    th = _live["thread"]
    if th and th.is_alive():
        _live["stop"].set()
        run(["docker", "kill", "mc-map"], 30)


def mem_available():
    """Bytes the VM could still hand out without swapping or killing (MemAvailable), or None."""
    try:
        with open("/proc/meminfo") as f:
            for line in f:
                if line.startswith("MemAvailable:"):
                    return int(line.split()[1]) * 1024
    except (OSError, ValueError, IndexError):
        pass
    return None


def run_live(world, policy, stop):
    """One live pass: draw what changed, upload it, say so. It holds nothing and ends quietly."""
    try:
        out = os.path.join(MAPS, world)
        if not draw_map(world, out, stop, MAP_LIVE_SECONDS, live=True) or stop.is_set():
            return
        count = {"files": 0, "bytes": 0}
        upload_map(world, policy, out, stop, MAP_LIVE_UPLOAD_SECONDS, count=count,
                   most=(MAP_LIVE_FILES - _live["files"], MAP_LIVE_BYTES - _live["bytes"]), live=True)
        _live["files"] += count["files"]
        _live["bytes"] += count["bytes"]
        if count["files"]:
            _live["v"] = int(time.time())
            report_again()
    except Exception as exc:  # noqa: BLE001 - a pass that fails is only a pass missed
        log(f"live map failed: {exc}")


def live_step(applied, attrs, now, starting=False):
    """One look from the main loop while the server container runs. Starts a pass if it is time
    and nothing speaks against it; returns why not otherwise ("" when a pass was started)."""
    minutes, most = parse_live(attrs.get(MAP_LIVE_KEY))
    th = _live["thread"]
    if th and th.is_alive():
        if now - _live["began"] > MAP_LIVE_SECONDS + MAP_LIVE_UPLOAD_SECONDS + 60:
            stop_live()
        return "running"
    names = online_names()
    # The larger of the two counts: the log may have missed some joins, or all of them.
    pinged = _ping["n"] if now - _ping["at"] < 180 else 0
    count = max(len(names), pinged)
    if count:
        _live["seen"] = True
    if not minutes:
        return "off"
    if starting or _switching or os.path.exists(BUSY):
        return "busy"
    # Until this world has a map at all, look every two minutes: the first thing the game saves shows soon.
    first_map = not has_map(applied["world"])
    if now - _live["last"] < (min(minutes, 2) if first_map else minutes) * 60:
        return "wait"
    _live["last"] = now
    world = applied["world"]

    def skip(why):
        if why != _live["why"]:
            log(f"live map: no pass ({why})")
        _live["why"] = why
        return why
    if not _live["seen"]:
        return skip("nobody")        # nobody has played since the last pass: nothing has changed
    if count > most:
        return skip("players")
    if _live["files"] >= MAP_LIVE_FILES or _live["bytes"] >= MAP_LIVE_BYTES:
        return skip("limit")
    policy = parse_map_policy(attrs.get(MAP_KEY), now)
    if not policy or policy["world"] != world or not NAME_RE.fullmatch(world) or world_dir_state(world) != "world":
        return skip("policy")
    if server_lagging():
        return skip("lag")
    # The game has the VM's memory nearly to itself. A pass uses 70 to 150 MB (MAP_LIVE_MEMORY at
    # the very most); it only starts with MAP_LIVE_FREE to spare, and is the first thing ended
    # if memory runs out. Said every time, with the figure: it is what tells the owner to give
    # the game a smaller heap or the VM more memory.
    free = mem_available()
    if free is None or free < MAP_LIVE_FREE:
        _live["why"] = "memory"
        log("live map: no pass (memory: " + ("unknown" if free is None else f"{free // 1_000_000} MB") +
            f" available, {MAP_LIVE_FREE // 1_000_000} MB needed)")
        return "memory"
    if not map_image(build=False):
        return skip("image")         # built before the server starts, or by the pass after it stops: never beside the game
    if pinged > len(names) and _ping["odd"] > 1 and now - _ping["said"] >= 600:
        _ping["said"] = now
        log(f"map: the server reports {pinged} players but the log shows " +
            ("fewer" if names else "none joining") + ": drawing anyway")
    _live.update(seen=bool(count), why="", began=now, stop=threading.Event())
    _live["thread"] = threading.Thread(target=run_live, args=(world, policy, _live["stop"]), name="live-map", daemon=True)
    _live["thread"].start()
    return ""


_mapjob = {"thread": None, "stop": None, "began": 0.0, "down": 0.0, "down_told": False, "done": False, "wake": None,
           "halt": None, "off": False}


def parse_map_policy(raw, now=None):
    """The page's upload policy (metadata mc-map), re-validated: one bucket on Cloud Storage, one
    world's folder under maptiles/, and for each kind of file (png, json) exactly the form fields
    a V4 POST policy needs. Returns {"bucket", "world", "png": {...}, "json": {...}} or None."""
    try:
        p = json.loads(raw) if isinstance(raw, str) and raw else None
    except ValueError:
        return None
    if not isinstance(p, dict) or p.get("v") != 2:
        return None
    bucket, world, exp = p.get("bucket"), p.get("world"), p.get("exp")
    if not (isinstance(bucket, str) and MAP_BUCKET_RE.fullmatch(bucket)
            and isinstance(world, str) and NAME_RE.fullmatch(world) and p.get("prefix") == f"maptiles/{world}/"
            and isinstance(exp, int) and not isinstance(exp, bool)):
        return None
    out = {"bucket": bucket, "world": world}
    for kind, ctype in MAP_TYPES.items():
        k = p.get(kind)
        fields, mx = (k.get("fields"), k.get("max_bytes")) if isinstance(k, dict) else (None, None)
        if not (isinstance(k, dict) and k.get("type") == ctype
                and isinstance(fields, dict) and set(fields) == set(MAP_FIELDS)
                and all(isinstance(v, str) and MAP_FIELDS[f].fullmatch(v) for f, v in fields.items())
                and isinstance(mx, int) and not isinstance(mx, bool) and 0 < mx <= MAP_FILE_MAX):
            return None
        out[kind] = {"type": ctype, "fields": dict(fields), "max_bytes": mx}
    if exp - (now or time.time()) < 60:
        return None
    return out


def parse_wake(raw):
    try:
        w = json.loads(raw) if raw else None
    except ValueError:
        return 0
    at = w.get("at") if isinstance(w, dict) and w.get("v") == 1 else None
    return at if isinstance(at, int) and not isinstance(at, bool) and 0 < at < 2**40 else 0


def read_small(path, limit):
    """A regular file's bytes (never through a symlink, never more than limit), or None."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError:
        return None
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_size > limit or st.st_size == 0:
            return None
        data = b"".join(iter(lambda: os.read(fd, 1 << 20), b""))
        return data if 0 < len(data) <= limit else None
    except OSError:
        return None
    finally:
        os.close(fd)


def map_files(out):
    """Names (relative to out) of what may be uploaded: tiles (and the heights kept beside the
    Overworld's and the End's, in h/, and the "which block" tiles of all three, in b/), then
    markers.json, then map.json last, so the index never names a tile that isn't there yet.
    Only real folders are entered."""
    names = []
    for dim in MAP_DIMS:
        for level in "0123hb" if dim != "nether" else "0123b":
            folder = os.path.join(out, dim, level)
            if os.path.islink(os.path.join(out, dim)) or os.path.islink(folder) or not os.path.isdir(folder):
                continue
            try:
                found = sorted(n for n in os.listdir(folder) if MAP_TILE_NAME_RE.fullmatch(n))
            except OSError:
                continue
            names += [f"{dim}/{level}/{n}" for n in found[:20000]]
    return names + ["markers.json", "map.json"]


def post_body(fields, key, ctype, data, boundary):
    """multipart/form-data for a Cloud Storage POST upload: key, its type, the signed fields, then the file."""
    parts = []
    for k, v in [("key", key), ("Content-Type", ctype)] + sorted(fields.items()):
        parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode())
    parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="f"\r\n'
                 f"Content-Type: {ctype}\r\n\r\n".encode() + data + f"\r\n--{boundary}--\r\n".encode())
    return b"".join(parts)


_upload_lock = threading.Lock()      # one upload at a time: a live pass's last file and the full pass never interleave


def upload_map(world, policy, out, stop, seconds=MAP_UPLOAD_SECONDS, connect=None, count=None, most=None, live=False):
    with _upload_lock:
        return _upload_map(world, policy, out, stop, seconds, connect, count, most, live)


def upload_record(world, live=False):
    """(path, what it holds) of the record of what has been uploaded: {file name: crc}. Beside,
    not inside, the folder mc-map writes."""
    path = os.path.join(MAPS, (".live-uploaded-" if live else ".uploaded-") + world + ".json")
    try:
        with open(path) as f:
            sent = json.load(f)
        return path, sent if isinstance(sent, dict) else {}
    except (OSError, ValueError):
        return path, {}


def _upload_map(world, policy, out, stop, seconds, connect, count, most, live=False):
    """Upload the files that changed since they were last uploaded. Returns True if all of them
    went up (False: out of time, stopped, or Cloud Storage refused one). count: a dict whose
    "files" and "bytes" are added to. most: (files, bytes) this call may send, instead of a job's.

    live: a pass beside the running game. Its files go to maptiles/<world>/live/, never over the
    set the pass after a session uploads (maptiles/<world>/): a pass cut short while people play
    cannot spoil the map that is there, and the page serves the newer of the two. A file that is
    the same as the one in the session's set is not uploaded again."""
    record_path, sent = upload_record(world, live)
    settled = upload_record(world)[1] if live else {}
    folder = MAP_LIVE_FOLDER if live else ""
    connect = connect or (lambda: http.client.HTTPSConnection("storage.googleapis.com", timeout=60))
    if policy["world"] != world:      # the policy is for one world's folder: this one waits for its own
        return False
    deadline, conn, ok, n, total = time.monotonic() + seconds, None, True, 0, 0
    most_files, most_bytes = most if most else (MAP_JOB_FILES, MAP_JOB_BYTES)
    try:
        # The seed first, and only while the settings allow it (looked at again now, not when
        # the pass began). One place for both kinds of pass (maptiles/<world>/seed.json), and
        # sent every pass: the page deletes it when spoilers are switched off, so "sent before"
        # says nothing. It is not counted: it does not make the map newer. If it does not go
        # up, the map still does.
        if not seed_allowed(world):
            forget_seed(world)
        elif not stop.is_set():
            raw = read_small(os.path.join(out, SEED_NAME), SEED_MAX)
            data = clean_seed(raw, world) if raw else None
            if data:
                kind = policy["json"]
                boundary = "mcmap" + os.urandom(12).hex()
                body = post_body(kind["fields"], f"maptiles/{world}/{SEED_NAME}", kind["type"], data, boundary)
                try:
                    conn = connect()
                    conn.request("POST", "/" + policy["bucket"] + "/", body=body,
                                 headers={"Content-Type": "multipart/form-data; boundary=" + boundary})
                    r = conn.getresponse()
                    r.read(4000)
                    if r.status not in (200, 201, 204):
                        log(f"map upload: the seed file was refused (HTTP {r.status})")
                except (OSError, http.client.HTTPException) as exc:
                    log(f"map upload: {exc}")
                    try:
                        conn.close()
                    except Exception:  # noqa: BLE001
                        pass
                    conn = None
        for name in map_files(out):
            if stop.is_set() or time.monotonic() > deadline:
                ok = False
                break
            assert MAP_FILE_RE.fullmatch(name)
            kind = policy["png" if name.endswith(".png") else "json"]
            data = read_small(os.path.join(out, name), kind["max_bytes"])
            if data is None:
                continue
            crc = zlib.crc32(data)
            if sent.get(name) == crc or (live and settled.get(name) == crc):
                continue
            if n >= most_files or total + len(data) > most_bytes:   # the rest goes up after a later session
                log("map upload: this session's limit reached")
                ok = False
                break
            boundary = "mcmap" + os.urandom(12).hex()
            body = post_body(kind["fields"], f"maptiles/{world}/{folder}{name}", kind["type"], data, boundary)
            status = None
            for attempt in (0, 1):   # one more try on a new connection (an idle one may have been closed)
                try:
                    conn = conn or connect()
                    conn.request("POST", "/" + policy["bucket"] + "/", body=body,
                                 headers={"Content-Type": "multipart/form-data; boundary=" + boundary})
                    r = conn.getresponse()
                    r.read(4000)
                    status = r.status
                    break
                except (OSError, http.client.HTTPException) as exc:
                    log(f"map upload: {exc}")
                    try:
                        conn.close()
                    except Exception:  # noqa: BLE001
                        pass
                    conn = None
            if status not in (200, 201, 204):
                log(f"map upload refused (HTTP {status})")
                ok = False
                break
            sent[name] = crc
            n += 1
            total += len(data)
    finally:
        if conn:
            conn.close()
        try:
            write_atomic(record_path, json.dumps(sent, separators=(",", ":")), 0o600)
        except OSError as exc:
            log(f"map upload record not saved: {exc}")
    if count is not None:
        count["files"] += n
        count["bytes"] += total
    if n or not ok:
        log(f"map: uploaded {n} file(s)" + ("" if ok else "; the rest goes up next time"))
    return ok


def map_image(build=True):
    """The mc-map image's tag, building it first if this exact Dockerfile hasn't been built yet
    (build=False: None then; a live pass never builds beside the game)."""
    h = hashlib.sha256()
    for n in ("Dockerfile", "requirements.txt"):
        with open(os.path.join(MAP_BUILD, n), "rb") as f:
            h.update(f.read())
    tag = "mc-map:" + h.hexdigest()[:16]
    r = run(["docker", "image", "inspect", "-f", "{{.Id}}", tag], 30)
    if r and r.returncode == 0:
        return tag
    if not build:
        return None
    log("map: building the renderer image (first time, or it changed)")
    r = run(["docker", "build", "-q", "-t", tag, MAP_BUILD], 300)
    return tag if r and r.returncode == 0 else None


def draw_map(world, out, stop, seconds=MAP_DRAW_SECONDS, live=False):
    """Run mc-map in its container. Returns True if it finished by itself with exit code 0.
    live: beside the running game (see "the map while the game runs"): little memory, half a
    processor at the lowest weight, and mc-map's own live rules."""
    tag = map_image(build=not live)
    if not tag or stop.is_set():
        return False
    dirs = world_dirs(world)
    if not dirs:
        return False
    st = os.lstat(dirs[0])
    uid, gid = (st.st_uid, st.st_gid) if st.st_uid else (1000, 1000)   # never root, even for a root-owned world
    os.makedirs(MAPS, mode=0o755, exist_ok=True)
    if os.path.islink(out):
        return False
    os.makedirs(out, mode=0o755, exist_ok=True)
    os.chown(out, uid, gid)
    run(["docker", "rm", "-f", "mc-map"], 30)
    args = ["docker", "run", "--rm", "--name", "mc-map", "--network", "none", "--read-only", "--cap-drop", "ALL",
            "--security-opt", "no-new-privileges", "--pids-limit", "64", "--user", f"{uid}:{gid}",
            # (live: if the VM does run out of memory, this container is what the kernel ends, not the game)
            *(["--memory", MAP_LIVE_MEMORY, "--memory-swap", MAP_LIVE_MEMORY, "--oom-score-adj", "1000",
               "--cpus", MAP_LIVE_CPUS, "--cpu-shares", "2"]
              if live else ["--memory", "3g"]),
            "--tmpfs", "/tmp:size=16m", "-v", f"{out}:/out", "-v", f"{MAP_SCRIPT}:/mc-map.py:ro"]
    for d in dirs:
        args += ["-v", f"{d}:/data/{os.path.basename(d)}:ro"]
    cache = os.path.join(DATA, "usercache.json")     # who is who, for the names on players' beds
    if os.path.isfile(cache) and not os.path.islink(cache):
        args += ["-v", f"{cache}:/data/usercache.json:ro"]
    args += [tag, "python", "-I", "/mc-map.py", "render", "--data", "/data", "--world", world, "--out", "/out",
             "--seconds", str(seconds)]
    if seed_allowed(world):
        args += ["--seed"]       # the settings allow spoilers for this world: without this the seed is not read
    if live:
        args += ["--live", "--settle", str(MAP_LIVE_SETTLE), "--regions", str(MAP_LIVE_REGIONS),
                 "--max-bytes", str(MAP_LIVE_REGION_BYTES), "--pass-bytes", str(MAP_LIVE_PASS_BYTES)]
        near = ";".join(f"{d}:{int(x)}:{int(z)}" for d, x, z in _live["near"] if d in MAP_DIMS)
        if near:
            args += ["--near", near]         # where the players are: those regions first
    backstop = 30 if live else 120
    try:
        proc = subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    except OSError as exc:
        log(f"map: {exc}")
        return False
    limit = time.monotonic() + seconds + backstop     # mc-map stops by itself at `seconds`; this is the backstop
    while proc.poll() is None:
        if stop.is_set() or time.monotonic() > limit:
            run(["docker", "kill", "mc-map"], 30)
            try:
                proc.wait(30)
            except subprocess.TimeoutExpired:
                proc.kill()
            return False
        time.sleep(1)
    lines = (proc.stdout.read(4000) or "").strip().splitlines() if proc.stdout else []
    tail = clean_text(lines[-1] if lines else "")
    if not live or proc.returncode != 0 or '"drawn": 0' not in tail:      # a live pass with nothing new says nothing
        log(f"map: mc-map exit {proc.returncode}: {tail}")
    return proc.returncode == 0


def run_map(world, policy, stop):
    """The map thread: draw, then upload. Always ends in a final state and lets go of the VM."""
    def set_state(state):
        _map.update(state=state, at=int(time.time()))
        report_again()
    final = "failed"
    try:
        if world_dir_state(world) != "world" or not NAME_RE.fullmatch(world):
            return
        out = os.path.join(MAPS, world)
        set_state("drawing")
        live = _live["thread"]           # a live pass told to stop: its container is gone, an upload may be finishing
        while live and live.is_alive() and not stop.is_set():
            live.join(2)
        drawn = draw_map(world, out, stop)
        if stop.is_set():
            final = "stopped"
        elif not drawn:
            final = "failed"
        elif not policy or policy["world"] != world:
            final = "kept"       # drawn, but there is no (valid) upload policy for this world: it goes up after a later session
        else:
            set_state("uploading")
            final = "done" if upload_map(world, policy, out, stop) else "stopped" if stop.is_set() else "kept"
    except Exception as exc:  # noqa: BLE001 - always end in a final state
        log(f"map failed: {exc}")
    finally:
        set_state(final)
        log(f"map of {world}: {final}")
        if not _switching and not stop.is_set():
            try:
                os.remove(BUSY)
            except OSError:
                pass


def container_status():
    """docker's word for the server container ("running", "exited", ...), or None if it didn't answer."""
    r = run(["docker", "inspect", "-f", "{{.State.Status}}", "mc"], 30)
    return r.stdout.strip() if r and r.returncode == 0 else None


def stop_map_job():
    """Before the game server is started: a map job still at work is ended (the renderer may use
    3 GB, and the two together are more than the VM has). The map is drawn after the next stop."""
    stop_live()
    th = _mapjob["thread"]
    if th and th.is_alive():
        log("stopping the map job: the server is starting")
        _mapjob["stop"].set()
        run(["docker", "kill", "mc-map"], 30)
        th.join(60)


def wake_server(applied):
    """Start was pressed while the server was stopped and the VM still on: start the server again."""
    log("start asked for while the server was stopped: starting it again")
    open(BUSY, "w").close()
    try:
        stop_map_job()
        stopped = time.time()
        compose("up", "-d", timeout=600)
        boot_restart(applied["world"], "load", stopped)
        _mapjob.update(down=0.0, down_told=False, done=False)
    finally:
        try:
            os.remove(BUSY)
        except OSError:
            pass


def stop_server(applied):
    """Stop server was pressed on the page: stop the game server (the world is saved by its own
    shutdown) and leave the VM on. The looks that follow find it stopped and draw the map, as
    after an idle stop; then the VM is switched off (map_step). Start brings it back at any point."""
    log("stop asked for on the page: stopping the server; the map is drawn before the VM goes off")
    stop_live()
    open(BUSY, "w").close()
    try:
        report(applied, "stopping", rescan=False)
        if online_names() or _ping["n"]:
            rcon("say", "The server is stopping.")
        compose("stop", "-t", "60", timeout=120)
        _mapjob["off"] = True
    finally:
        try:
            os.remove(BUSY)
        except OSError:
            pass


def map_step(applied, attrs, now=None, starting=False):
    """One look from the main loop. Returns True if what mc/state says has changed (report now)."""
    now = now or time.time()
    wake = parse_wake(attrs.get(WAKE_KEY))
    halt = parse_wake(attrs.get(STOP_KEY))
    first = _mapjob["wake"] is None  # the first look only notes it: a request from before this boot is stale
    # (The page's clock may run a little ahead of this one: up to two minutes "from the future" counts.)
    woke = not first and wake != _mapjob["wake"] and -120 <= now - wake < WAKE_FRESH
    th = _mapjob["thread"]
    alive = bool(th and th.is_alive())
    status = container_status()
    halted = not first and halt != _mapjob["halt"] and -120 <= now - halt < STOP_FRESH
    if first or status is not None:  # docker gave no answer: keep the request for the next look
        _mapjob["wake"] = wake
    # A stop request counts as seen once it has been acted on, or there is nothing to act on (the
    # server is down already, or a newer Start answers it). Until then every look sees it again.
    if first or status == "exited" or halt <= wake:
        _mapjob["halt"] = halt
    if status != "exited" or _switching or not os.path.exists(ARMED):
        told = False
        if status == "running" and (_mapjob["down"] or _mapjob["down_told"] or _mapjob["done"]):
            told = _mapjob["down_told"]
            _mapjob.update(down=0.0, down_told=False, done=False, off=False)
            if not (halted and halt > wake):     # (a stop asked for at this very look is not lost)
                return told
        if status == "running" and not _switching and os.path.exists(ARMED):
            if halted and halt > wake:
                _mapjob["halt"] = halt
                stop_server(applied)
                return True
            live_step(applied, attrs, now, starting)
        return False
    if woke and wake >= halt:
        _mapjob["off"] = False
        wake_server(applied)
        return True
    if alive:
        if now - _mapjob["began"] < MAP_TOTAL:
            open(BUSY, "w").close()
        else:
            # Out of time: stop the job and let go of the VM now. (The job's own ending leaves
            # the busy file alone once it has been told to stop, so it must go here; left behind
            # it would hold the auto-off for its whole limit.)
            _mapjob["stop"].set()
            try:
                os.remove(BUSY)
            except OSError:
                pass
        return False
    if not _mapjob["down"]:         # seen stopped once: act at the next look (not while docker restarts it)
        _mapjob["down"] = now
        return False
    if _mapjob["done"]:
        if _mapjob["off"]:          # Stop server was pressed and the map job has ended: nothing left to wait for
            _mapjob["off"] = False
            log("the server was stopped from the page and the map is done: powering off")
            run(["systemctl", "poweroff"], 60)
        return False
    stop_live()
    _mapjob.update(done=True, down_told=True, began=now, stop=threading.Event())
    open(BUSY, "w").close()
    policy = parse_map_policy(attrs.get(MAP_KEY), now)
    _mapjob["thread"] = threading.Thread(target=run_map, args=(applied["world"], policy, _mapjob["stop"]),
                                         name="map", daemon=True)
    _mapjob["thread"].start()
    return True


# ---- where the players are (console -> mc/pos) --------------------------------------------
# For the map's player markers. Two fixed console queries for each player online, every
# POS_EVERY seconds, in a thread of their own so the settings loop never waits for them. The
# answers are matched whole; what is passed on is the name we asked about, three whole numbers
# and one of three dimension names. A player in any other dimension is left out.

POS_EVERY = 20
MAX_POS_PLAYERS = 20
POS_RE = re.compile(r"^([A-Za-z0-9_]{3,16}) has the following entity data: "
                    r"\[(-?[0-9]{1,9}(?:\.[0-9]{1,24})?)d, (-?[0-9]{1,9}(?:\.[0-9]{1,24})?)d, "
                    r"(-?[0-9]{1,9}(?:\.[0-9]{1,24})?)d\]\Z")   # (10 million and beyond prints as 1.0E7d: left out)
DIM_RE = re.compile(r'^([A-Za-z0-9_]{3,16}) has the following entity data: "minecraft:(overworld|the_nether|the_end)"\Z')
POS_DIMS = {"overworld": "over", "the_nether": "nether", "the_end": "end"}


def console_query(name, what):
    """`data get entity <name> Pos|Dimension` through rcon-cli: the answer as one clean line, or ""."""
    assert USER_RE.fullmatch(name) and what in ("Pos", "Dimension")
    r = run(["docker", "exec", "mc", "rcon-cli", "data", "get", "entity", name, what], 15)
    if not r or r.returncode != 0:
        return ""
    return CTRL_RE.sub("", ANSI_RE.sub("", r.stdout[:400])).strip()


def player_position(name, query=None):
    """{"name", "dim", "x", "y", "z"} for an online player, or None."""
    query = query or console_query
    pos, dim = POS_RE.fullmatch(query(name, "Pos")), DIM_RE.fullmatch(query(name, "Dimension"))
    if not pos or not dim or pos.group(1) != name or dim.group(1) != name:
        return None
    x, y, z = (int(float(pos.group(i)) // 1) for i in (2, 3, 4))   # the block stood in: -30.25 is block -31
    if abs(x) > 30_000_000 or abs(z) > 30_000_000 or abs(y) > 4096:
        return None
    return {"name": name, "dim": POS_DIMS[dim.group(2)], "x": x, "y": y, "z": z}


def online_names():
    led = _stats["led"]
    try:
        return [led["players"][k]["name"] for k in list(led["open"]) if k in led["players"]][:MAX_POS_PLAYERS] if led else []
    except (KeyError, RuntimeError):
        return []


def positions_doc(names, now, query=None):
    players = [p for p in (player_position(n, query) for n in names if USER_RE.fullmatch(n)) if p]
    return {"v": 1, "at": int(now), "players": players}


def positions_loop():
    empty_sent = False
    while True:
        try:
            names = online_names()
            if names and container_running():
                doc = positions_doc(names, time.time())
                _live["near"] = [(p["dim"], p["x"], p["z"]) for p in doc["players"]][:16]   # drawn first (live passes)
                put_guest("pos", doc)
                empty_sent = False
            elif not empty_sent:
                empty_sent = put_guest("pos", {"v": 1, "at": int(time.time()), "players": []})
        except Exception as exc:  # noqa: BLE001 - keep going
            log(f"positions: {exc}")
        time.sleep(POS_EVERY)


# ---- applying ----------------------------------------------------------------------

def load_cfg(attrs):
    defaults = parse_defaults(attrs.get("mc-defaults"))
    return effective_config(attrs.get("mc-config"), defaults)


# Set by Terraform (vm.tf) once the start page keeps its settings record in Cloud Storage: the
# page always puts mc-config here before it starts the VM, so a boot without one is a VM that
# something else started (a replaced VM Terraform booted, a start in the console). The seeds in
# mc-defaults may then be out of date (players the owner removed), so the server waits for the
# page's settings instead, and the VM switches itself off if they don't come.
RECORD_KEY = "mc-settings-record"
SETTINGS_WAIT = 1200   # seconds: then power off (nobody started this boot from the page)


def record_required(attrs):
    return attrs.get(RECORD_KEY) == "required"


def has_config(attrs):
    """Is there an mc-config document (whatever is in it gets validated by effective_config)?"""
    try:
        c = json.loads(attrs.get("mc-config") or "")
    except ValueError:
        return False
    return isinstance(c, dict) and c.get("v") == 1


def wait_for_config(attrs, etag, wait=None):
    """With the record required and no mc-config: long-poll metadata until the page pushes it
    (opening the page, or pressing Start, does). Returns the attributes. Powers off if it never comes."""
    log("no settings from the start page yet (mc-config); waiting for them instead of using the defaults")
    deadline = time.monotonic() + (SETTINGS_WAIT if wait is None else wait)
    while not has_config(attrs):
        left = deadline - time.monotonic()
        if left <= 0:
            log("no settings from the start page: not starting the server; powering off")
            run(["systemctl", "poweroff"], 60)
            raise SystemExit("mc-agent: no settings from the start page")
        try:
            attrs, etag = get_attributes(etag, wait=int(min(55, max(1, left))))
        except (urllib.error.URLError, OSError, ValueError) as exc:
            log(f"metadata unavailable ({exc}); retrying")
            etag = None
            time.sleep(5)
    log("settings from the start page arrived")
    return attrs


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
    if usable_target(cfg["world"], new=is_new(cfg, cfg["world"])):
        return cfg["world"]
    log(f"refusing world {cfg['world']!r}: its folder isn't a world, or isn't one the agent made")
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
    attrs = etag = None
    for i in range(tries):
        try:
            attrs, etag = get_attributes()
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
    if record_required(attrs) and not has_config(attrs):
        attrs = wait_for_config(attrs, etag)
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


def chat_title(cfg, name):
    """The world's display name for a chat line: validated already (no control characters, no
    section sign); this makes sure again, since `say` would turn a "\u00a7" into a colour code. "@" goes
    too: `say` expands target selectors (@a, @p, @e...) into player names."""
    t = (cfg["worlds"].get(name) or {}).get("title") or default_title(name)
    t = "".join("" if ch in "\u00a7@" else " " if unicodedata.category(ch)[0] in "CZ" and ch != "\u200d" else ch
                for ch in t)
    return " ".join(t.split()) or name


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
        title = chat_title(cfg, target)
        if online is None or online > 0:
            for i, n in enumerate(COUNTDOWN):
                report(picked, "warn", n, rescan=False)
                rcon("say", f"Switching to {title} in {n} second{'s' if n != 1 else ''}")
                time.sleep(n - (COUNTDOWN[i + 1] if i + 1 < len(COUNTDOWN) else 0))
            rcon("say", "Saving the world. Rejoin in a few minutes!")
        report(picked, "stopping", rescan=False)
        compose("stop", "-t", "60", timeout=120)
        stop_map_job()            # the server may have been resting, with the old world's map being drawn
        stopped = time.time()
        kind = "load" if world_dir_state(target) == "world" else "gen"
        prepare_world_dir(target)
        write_atomic(WORLD_ENV, render_env(target, world_settings(cfg, target), cfg["players"]))
        report(dict(picked, world=target), "starting", rescan=False)
        compose("up", "-d", "--force-recreate", timeout=600)
        boot_restart(target, kind, stopped)   # progress of the new world's start, for the page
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
    global WATCH, WAYPOINTS, CHAT
    WAYPOINTS = WaypointBook()
    WATCH = BackupWatch()
    WATCH.set_ops(applied["players"])
    CHAT = ChatRelay()   # does nothing (no thread, no request) until metadata key mc-chat sets it up
    CHAT.set_players(applied["players"])
    threading.Thread(target=WATCH.run, name="backup-watch", daemon=True).start()
    threading.Thread(target=positions_loop, name="positions", daemon=True).start()
    if container_running():
        rcon_fixed("save-on")  # in case a previous agent died between save-off and save-on
    last_export, exporting = read_last_export(), None
    report(applied, "error" if error else "idle", error=error)
    last = time.time()
    while True:
        starting = boot_step(applied)
        stats_step()
        logs_step()
        try:
            # A short long-poll, so the log is looked at every STATS_EVERY seconds
            # (every BOOT_EVERY while the server is still starting).
            attrs, etag = get_attributes(etag, wait=BOOT_EVERY if starting else STATS_EVERY)
        except (urllib.error.URLError, OSError, ValueError) as exc:
            log(f"metadata: {exc}")
            time.sleep(10)
            etag = None
            continue
        cfg = load_cfg(attrs)
        seed_sync(cfg, applied)
        try:
            if map_step(applied, attrs, starting=starting):
                report(applied, "error" if error else "idle", error=error, rescan=False)
        except Exception as exc:  # noqa: BLE001 - the map must never get in the way of settings
            log(f"map: {exc}")
        # With the record required, a missing mc-config is never "go back to the defaults": keep what runs.
        held = record_required(attrs) and not has_config(attrs)
        if cfg["rev"] != applied["rev"] and not held:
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
        try:
            if not held:
                WAYPOINTS.sync(attrs, cfg, applied)
        except Exception as exc:  # noqa: BLE001 - the map's waypoints never stop the settings loop
            log(f"waypoints: {exc}")
        CHAT.sync(attrs, applied["players"])   # the allowlist, and mc-chat coming or going (never raises)
        exp = parse_export(attrs.get("mc-export"))
        # Not while Minecraft is still starting: a request made with the server off waits for it.
        if exp and exp["id"] != last_export and not starting and not (exporting and exporting.is_alive()):
            last_export = exp["id"]  # one at a time; never the same one twice
            write_atomic(EXPORT_LAST, exp["id"] + "\n", 0o600)
            exporting = threading.Thread(target=run_export, args=(exp, dict(applied)), name="export", daemon=True)
            exporting.start()
        if time.time() - last >= REPORT_EVERY:
            report(applied, "error" if error else "idle", error=error)
            last = time.time()


if __name__ == "__main__":
    mode = sys.argv[1] if len(sys.argv) > 1 else ""
    if mode == "render":
        do_render()
    elif mode == "map-image":        # the startup script, before the game server starts
        sys.exit(0 if map_image() else 1)
    elif mode == "run":
        do_run()
    elif mode == "mark" and len(sys.argv) == 3:
        do_mark(sys.argv[2])
    else:
        sys.exit("usage: mc-agent render|run|mark <stage>")
