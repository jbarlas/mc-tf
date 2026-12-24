"""Start page and budget kill switch for the on-demand Minecraft VM.

Two Cloud Functions (2nd gen, i.e. Cloud Run services) share this source:

* ``page``: HTTP. Serves the start page (static files in ./static) plus a JSON
  API. API callers prove who they are with the ``X-Key`` header, which the page
  reads from the URL *fragment* (``#k=...``). Fragments are never sent to the
  server, so the token does not appear in request logs.
  - START_TOKEN ("friend") may view status and start the current world, and
    switch worlds only if FRIENDS_CAN_SWITCH is on.
  - Either key *plus* a Google ID token for an account in MODERATOR_EMAILS is a
    moderator: the allowlist (not operators, not the owner's own entry),
    switching worlds, start and stop, logs and activity; never deleting or
    creating worlds, the budget, or roles.
  - OWNER_TOKEN *plus* a Google ID token for an account in OWNER_EMAILS (the
    ``X-Google-Token`` header) is the owner, who may also stop, start despite
    the budget lock, create, switch and delete worlds, and edit the allowlist
    and operators. Owner-only data (worlds, seeds, disk, players, budget,
    activity) is only ever returned to the owner. OWNER_TOKEN without a valid sign-in is
    treated exactly like START_TOKEN. caller_role() is the one place that
    decides the role; PERMS says what each role may do, and every action and
    owner/moderator field asks may()/denied() with the role it was given.
  - Either token can also open the web map (/map/, see "Web map" below).
* ``budget_stop``: Pub/Sub (billing budget notifications). Records the latest
  spend as VM labels. Once actual spend reaches the budget it stops the VM,
  closes the page to everyone (owner included) and labels the VM budget-locked;
  under budget it undoes both. Each step is attempted even if an earlier one
  fails.

World and player settings live in the VM's ``mc-config`` metadata key (JSON).
This function validates every change before writing it. The VM agent
(scripts/mc-agent.py) validates it again, then applies it: it switches worlds
(with an in-game chat countdown when players are online), updates the
allowlist and ops live through a fixed set of rcon-cli commands, and deletes
worlds. It reports progress back through guest attributes (``mc/state``).

* ``backup``: HTTP, IAM-authenticated (only Cloud Scheduler's and the page's
  service accounts may invoke it). Snapshots the world disk when the world
  changed, prunes old snapshots, and restores the disk from one. See
  "Backups" below and backup.tf.

The functions talk to the Compute Engine REST API with their own service
accounts, which hold narrow permissions on this one VM and its world disk
(see page.tf / budget.tf / backup.tf).
"""

import base64
import collections
import hashlib
import hmac
import json
import os
import re
import secrets
import socket
import struct
import threading
import time
from datetime import datetime
from urllib.parse import quote

import functions_framework
import google.auth
import requests
from google.auth import jwt as google_jwt
from google.auth.transport.requests import AuthorizedSession

import skin
import backups

PROJECT = os.environ["PROJECT"]
ZONE = os.environ["ZONE"]
INSTANCE = os.environ["INSTANCE"]
ZONE_URL = f"https://compute.googleapis.com/compute/v1/projects/{PROJECT}/zones/{ZONE}"
INSTANCE_URL = f"{ZONE_URL}/instances/{INSTANCE}"

LOCK_LABEL = "mc-budget-lock"
SPEND_LABEL = "mc-spend-cents"
SPEND_AT_LABEL = "mc-spend-at"

SPOT_SCHEDULING = {
    "provisioningModel": "SPOT",
    "preemptible": True,
    "automaticRestart": False,
    "onHostMaintenance": "TERMINATE",
    "instanceTerminationAction": "STOP",
}
STANDARD_SCHEDULING = {
    "provisioningModel": "STANDARD",
    "preemptible": False,
    "automaticRestart": True,
    "onHostMaintenance": "MIGRATE",
}

# Error codes Compute Engine uses when a zone has no capacity for the request.
CAPACITY_CODES = (
    "ZONE_RESOURCE_POOL_EXHAUSTED",
    "ZONE_RESOURCE_POOL_EXHAUSTED_WITH_DETAILS",
    "RESOURCE_POOL_EXHAUSTED",
    "STOCKOUT",
)

_session = None
_session_lock = threading.Lock()


class ComputeError(Exception):
    pass


class OpTimeout(ComputeError):
    """An operation was still running when its wait budget ran out."""


class NotFound(ComputeError):
    """HTTP 404 from the API (e.g. no guest attribute written yet)."""


def _authed():
    global _session
    with _session_lock:
        if _session is None:
            creds, _ = google.auth.default(
                scopes=["https://www.googleapis.com/auth/cloud-platform"]
            )
            _session = AuthorizedSession(creds)
        return _session


def _api(method, url, timeout=15, **kwargs):
    resp = _authed().request(method, url, timeout=timeout, **kwargs)
    if resp.status_code == 404:
        raise NotFound(f"{method} {url.rsplit('/', 1)[-1]}: HTTP 404")
    if resp.status_code >= 400:
        raise ComputeError(f"{method} {url.rsplit('/', 1)[-1]}: HTTP {resp.status_code}: {resp.text[:500]}")
    return resp.json()


def get_instance():
    return _api("GET", INSTANCE_URL)


def _op_errors(op):
    return (op.get("error") or {}).get("errors") or []


# Per-operation wait budgets (seconds). The longest chain is a world switch or
# create on a stopped VM: the backup first (PRE_BACKUP_TIMEOUT, 60 s), then
# setMetadata + setLabels + setScheduling + start + setScheduling + start
# = 45+45+45+75+45+75 = 330 s of waiting, plus at most 10 s of HTTP overshoot
# per wait and 15 s per request (4 gets + 6 posts)
# = 60 + 330 + 60 + 150 = 600 s worst case, page.tf's request timeout. In practice
# each step takes a few seconds. A wait that runs out raises OpTimeout; nothing
# carries on with a step still pending.
QUICK_OP = 45
START_OP = 75


def wait_op(op, timeout, what):
    """Poll a zonal operation until DONE; raise OpTimeout if it takes too long."""
    deadline = time.time() + timeout
    while op.get("status") != "DONE":
        if time.time() >= deadline:
            raise OpTimeout(f"{what} still {op.get('status')} after {timeout}s")
        time.sleep(2)
        op = _api("GET", f"{ZONE_URL}/operations/{op['name']}", timeout=10)
    return op


def run_op(method, suffix, body=None, timeout=QUICK_OP):
    op = _api(method, f"{INSTANCE_URL}/{suffix}", json=body)
    return wait_op(op, timeout, suffix)


def is_capacity_error(op):
    for err in _op_errors(op):
        code = err.get("code", "")
        msg = err.get("message", "").lower()
        if any(c in code for c in CAPACITY_CODES) or "enough resources" in msg:
            return True
    return False


def raise_on_error(op, what):
    errs = _op_errors(op)
    if errs:
        raise ComputeError(f"{what} failed: " + "; ".join(
            f"{e.get('code')}: {e.get('message')}" for e in errs))


def set_labels(inst, labels):
    op = run_op("POST", "setLabels", {
        "labels": labels,
        "labelFingerprint": inst["labelFingerprint"],
    })
    raise_on_error(op, "setLabels")


# --------------------------------------------------------------------------
# World / player settings (instance metadata "mc-config")
# --------------------------------------------------------------------------
# The same rules are enforced again on the VM by scripts/mc-agent.py; the
# tests in tests/ check that both agree.

# Used with fullmatch; \Z (not $) as well, since "$" would accept a trailing newline.
NAME_RE = re.compile(r"^[a-z0-9][a-z0-9-]{1,31}\Z")
SEED_RE = re.compile(r"^(-?[0-9]{1,19}|[A-Za-z0-9_-]{1,32})\Z")
USER_RE = re.compile(r"^[A-Za-z0-9_]{3,16}\Z")
MODES = ("survival", "creative", "adventure")
DIFFICULTIES = ("peaceful", "easy", "normal", "hard")
LEVEL_TYPES = ("normal", "flat", "amplified", "large_biomes")
# Top-level names under /data that belong to the server or mod loaders, never
# to a world. A world can't be created, switched to or deleted under them.
RESERVED = frozenset((
    "backups", "cache", "config", "crash-reports", "debug", "defaultconfigs", "kubejs",
    "libraries", "local", "logs", "mods", "plugins", "resourcepacks", "saves", "scripts",
    "shaderpacks", "versions",
))
MAX_WORLDS = 20
MAX_PLAYERS = 100
MAX_DELETE = 20
CONFIG_KEY = "mc-config"
DEFAULTS_KEY = "mc-defaults"
EXPORT_KEY = "mc-export"  # a request for the agent to zip the current world (see "Backups")


def valid_world_name(name):
    return isinstance(name, str) and bool(NAME_RE.fullmatch(name)) and name not in RESERVED


def clean_world(w):
    """Normalise one world's settings; None if anything is invalid."""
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
    """Terraform-written defaults (mc-defaults): the first world and the seed allowlist."""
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
    """The validated config: mc-config if present and valid, else built from defaults."""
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


def metadata_items(inst):
    return {i.get("key"): i.get("value") for i in (inst.get("metadata") or {}).get("items") or []}


def load_config(inst):
    items = metadata_items(inst)
    defaults = parse_defaults(items.get(DEFAULTS_KEY))
    return effective_config(items.get(CONFIG_KEY), defaults), defaults


def save_config(inst, cfg):
    """Write mc-config (rev+1). Keeps every other metadata item as it is.

    The metadata fingerprint makes this fail (rather than overwrite) if
    anything else changed the metadata since `inst` was read.
    """
    cfg = dict(cfg, rev=cfg["rev"] + 1)
    set_metadata_key(inst, CONFIG_KEY, json.dumps(cfg, separators=(",", ":"), sort_keys=True))
    return cfg


def set_metadata_key(inst, key, value):
    """Write one of the page's own metadata keys; every other item stays as it is."""
    assert key in (CONFIG_KEY, EXPORT_KEY)
    meta = inst.get("metadata") or {}
    items = [i for i in meta.get("items") or [] if i.get("key") != key]
    items.append({"key": key, "value": value})
    raise_on_error(run_op("POST", "setMetadata", {"fingerprint": meta.get("fingerprint"), "items": items}),
                   "setMetadata")


# --------------------------------------------------------------------------
# What the VM reports (guest attribute mc/state, written by mc-agent)
# --------------------------------------------------------------------------

PHASES = ("idle", "warn", "stopping", "starting", "error", "map")
# The agent reports problems as fixed codes; the owner sees only this text,
# never anything the VM wrote ({world} is the requested, validated world name).
AGENT_ERRORS = {
    "world_refused": "World {world} wasn't started: the server already has a folder with that name that "
                     "isn't a world (a mod's data, for example). Switch to another world or pick a new name.",
    "players_later": "Some player changes couldn't be applied live; they apply at the next start.",
    "apply_failed": "The server couldn't apply the last change. Details: journalctl -u mc-agent on the VM.",
}
STATE_FRESH = 300  # seconds; the agent reports at least every 60 s
# The agent's progress on a world .zip (mc-export). Fixed codes, like AGENT_ERRORS.
EXPORT_STATES = ("zipping", "uploading", "done", "failed", "no_space", "too_big")


def _int(v, lo=0, hi=2**53):
    return v if isinstance(v, int) and not isinstance(v, bool) and lo <= v <= hi else None


def clean_state(v):
    if not isinstance(v, dict):
        return None
    worlds = []
    for w in (v.get("worlds") if isinstance(v.get("worlds"), list) else [])[:50]:
        if isinstance(w, dict) and isinstance(w.get("name"), str) and NAME_RE.fullmatch(w["name"]):
            worlds.append({"name": w["name"], "mb": _int(w.get("mb")), "played": _int(w.get("played"))})
    others = [n for n in (v.get("others") if isinstance(v.get("others"), list) else [])[:200]
              if isinstance(n, str) and NAME_RE.fullmatch(n)]
    disk = v.get("disk") if isinstance(v.get("disk"), dict) else {}
    world = v.get("world")
    error = v.get("error") if v.get("error") in AGENT_ERRORS else ""
    exp = v.get("export") if isinstance(v.get("export"), dict) else {}
    return {
        "export": {"id": exp["id"], "state": exp["state"]}
        if isinstance(exp.get("id"), str) and backups.EXPORT_ID_RE.fullmatch(exp["id"])
        and exp.get("state") in EXPORT_STATES else None,
        # Folders on the world disk that aren't worlds (a new world can't take their name).
        "others": others,
        # One of AGENT_ERRORS' codes (or ""); mapped to fixed text in describe().
        "error": error,
        "at": _int(v.get("at")) or 0,
        "rev": _int(v.get("rev")),
        "world": world if isinstance(world, str) and NAME_RE.fullmatch(world) else None,
        "phase": v.get("phase") if v.get("phase") in PHASES else "idle",
        "seconds": _int(v.get("seconds"), 0, 60) or 0,
        "worlds": worlds,
        "disk": {"used_mb": _int(disk.get("used_mb")) or 0, "total_mb": _int(disk.get("total_mb"))}
        if _int(disk.get("total_mb")) else None,
    }


# --------------------------------------------------------------------------
# Usage stats (guest attribute mc/stats, written by mc-agent from the server log)
# --------------------------------------------------------------------------
# The VM is not trusted with what the page shows: every name must fullmatch
# USER_RE, everything else is a bounded integer, and the sizes are capped.

DAY_RE = re.compile(r"^[0-9]{4}-[0-9]{2}-[0-9]{2}\Z")
MAX_STAT_PLAYERS = 50
MAX_ONLINE = 40
SPARK_DAYS = 14
MAX_GUEST_VALUE = 32768


def _names(v, limit):
    out, seen = [], set()
    for n in (v if isinstance(v, list) else [])[:limit]:
        if isinstance(n, str) and USER_RE.fullmatch(n) and n.lower() not in seen:
            seen.add(n.lower())
            out.append(n)
    return out


def clean_stats(v):
    if not isinstance(v, dict) or v.get("v") != 1 or not _int(v.get("at"), 1, 2**40):
        return None
    players, seen = [], set()
    for p in (v.get("players") if isinstance(v.get("players"), list) else [])[:MAX_STAT_PLAYERS]:
        name = p.get("name") if isinstance(p, dict) else None
        if not isinstance(name, str) or not USER_RE.fullmatch(name) or name.lower() in seen:
            continue
        seen.add(name.lower())
        players.append({"name": name, "online": p.get("online") is True,
                        "last": _int(p.get("last"), 0, 2**40) or 0,
                        "week": _int(p.get("week"), 0, 7 * 86400) or 0,
                        "total": _int(p.get("total"), 0, 10**10) or 0,
                        "sessions": _int(p.get("sessions"), 0, 10**10) or 0})
    spark = [_int(n, 0, 10**6) or 0 for n in (v.get("spark") if isinstance(v.get("spark"), list) else [])[:SPARK_DAYS]]
    day = v.get("day")
    return {
        "at": v["at"],
        "day": day if isinstance(day, str) and DAY_RE.fullmatch(day) else None,
        "online": _names(v.get("online"), MAX_ONLINE),
        "players": players,
        "month_seconds": _int(v.get("month_seconds"), 0, 32 * 86400) or 0,
        "spark": [0] * (SPARK_DAYS - len(spark)) + spark,
    }


# Compute Engine allows only ~10 guest-attribute reads per minute per VM, and
# every open page polls status. One cached read of the whole mc/ namespace
# (state and stats together) serves all viewers (the function runs as a single
# instance), so reads stay at <= 6 a minute.
GUEST_CACHE_SECONDS = 10
_guest_cache = [0.0, None]
_guest_lock = threading.Lock()
# The last valid stats report. Guest attributes go away when the VM stops, so
# this is what the owner's Activity tab shows while the server is off (until
# this function instance is recycled).
_stats_cache = [None]


def _guest_json(items, key, clean, limit=MAX_GUEST_VALUE):
    raw = items.get(key)
    if not isinstance(raw, str) or len(raw) > limit:
        return None
    try:
        return clean(json.loads(raw))
    except (ValueError, RecursionError):
        return None


def _read_guest(with_logs=False):
    """(state, stats, logs) from one API call; Nones if the VM hasn't reported.

    With an empty queryPath the API returns every namespace, so the log tail
    (mclog/) rides along with the same call while the owner's viewer is open.
    (The parameter must be present: checked against the live API, a request
    with no queryPath at all returns no items.)
    """
    try:
        r = _api("GET", f"{INSTANCE_URL}/getGuestAttributes?queryPath=" + ("" if with_logs else "mc%2F"), timeout=8)
    except NotFound:
        return None, None, None
    except ComputeError as exc:
        log_event("warn", f"guest attributes: {exc}")
        return None, None, None
    found = (r.get("queryValue") or {}).get("items") if isinstance(r, dict) else None
    items = {(i.get("namespace"), i.get("key")): i.get("value") for i in (found if isinstance(found, list) else [])
             if isinstance(i, dict)}
    return (_guest_json(items, ("mc", "state"), clean_state), _guest_json(items, ("mc", "stats"), clean_stats),
            _guest_json(items, ("mclog", "tail"), clean_logs, MAX_GUEST_LOG) if with_logs else None)


def read_guest_key(key, clean):
    """One guest attribute (mc/<key>), cleaned; None if it isn't there or isn't valid."""
    try:
        r = _api("GET", f"{INSTANCE_URL}/getGuestAttributes?variableKey=mc%2F{key}", timeout=8)
        raw = r.get("variableValue")
        return clean(json.loads(raw)) if isinstance(raw, str) and len(raw) <= MAX_GUEST_VALUE else None
    except (NotFound, ValueError, RecursionError):
        return None
    except ComputeError as exc:
        print(f"guest attributes: {exc}")
        return None


def guest_state():
    with _guest_lock:
        if time.time() - _guest_cache[0] < GUEST_CACHE_SECONDS:
            return _guest_cache[1]
        with_logs = time.time() - _logs_cache[0] < LOGS_WANTED_SECONDS
        state, stats, logs = _read_guest(with_logs)
        _guest_cache[:] = [time.time(), state]
        if stats:
            _stats_cache[0] = stats
        if logs:
            _logs_cache[1] = logs
        return _guest_cache[1]


def guest_stats():
    """The last stats report seen (possibly from before the VM stopped), or None."""
    with _guest_lock:
        return _stats_cache[0]


# --------------------------------------------------------------------------
# Log viewer (owner only, read only)
# --------------------------------------------------------------------------
# The agent publishes the tail of the server log and its own events in guest
# attribute mclog/tail. The VM is not trusted with what the page shows: the
# value is size-capped before parsing, every row must be [source, level, text]
# with a known source and level, and the text is cleaned again here (escape
# sequences and control characters removed, IPs redacted, length capped). The
# page renders it with textContent. There is no way to send anything back.
# Keep clean_text identical to scripts/mc-agent.py (a test compares them).

ANSI_RE = re.compile(r"\x1b(?:\[[0-?]*[ -/]*[@-~]|\][^\x07\x1b]*(?:\x07|\x1b\\)?|[@-Z\\-_])")
CTRL_RE = re.compile("[\x00-\x1f\x7f-\x9f\u061c\u200b-\u200f\u2028-\u202e\u2060-\u2069\ufeff\ufff9-\ufffb]")
IP_PEER_RE = re.compile(r"/\[[0-9A-Fa-f:.%]{2,60}\](?::[0-9]{1,5})?|/(?=[0-9A-Fa-f.%]*:)[0-9A-Fa-f:.%]{2,59}[0-9A-Fa-f]")
IP4_RE = re.compile(r"(?<![0-9.])(?:[0-9]{1,3}\.){3}[0-9]{1,3}(?![0-9])")
IP6_RE = re.compile(r"(?<![0-9A-Za-z:])(?:(?:[0-9A-Fa-f]{1,4}:){4,7}[0-9A-Fa-f]{1,4}"
                    r"|(?:[0-9A-Fa-f]{1,4}(?::[0-9A-Fa-f]{1,4}){0,6})?::(?:[0-9A-Fa-f]{1,4}(?::[0-9A-Fa-f]{1,4}){0,6})?)")
IP_RUN_RE = re.compile(r"\[ip\](?:[:.]{0,2}\[ip\])+")  # the two halves of one mapped address
LOG_LEVELS = ("info", "warn", "error")
LOG_SOURCES = ("mc", "agent")
MAX_LOG_TEXT = 300
MAX_LOG_ROWS = 700
MAX_LOG_CHARS = 200_000
MAX_GUEST_LOG = 262144       # the most a guest attribute value can hold
LOGS_WANTED_SECONDS = 60     # how long after the owner's last look the log tail keeps being read
PAGE_EVENTS = 50
# [time of the owner's last look, last valid log tail]. Like the stats, the
# tail is kept after the VM stops, until this function instance is recycled.
_logs_cache = [0.0, None]
# This function's own recent warnings and errors (in memory only), shown in
# the viewer as source "page". Reading them back from Cloud Logging would need
# a project-level logging role; this needs none.
_events = collections.deque(maxlen=PAGE_EVENTS)


def clean_text(s):
    """Plain, single-line text: no escape sequences or control characters, IPs redacted, capped."""
    s = ANSI_RE.sub("", s.replace("\t", " "))
    s = CTRL_RE.sub("", s)[:MAX_LOG_TEXT * 4]
    # IPv4 before IPv6, so an IPv4-mapped address (::ffff:203.0.113.9) is caught whole.
    s = IP6_RE.sub("[ip]", IP4_RE.sub("[ip]", IP_PEER_RE.sub("/[ip]", s)))
    s = IP_RUN_RE.sub("[ip]", s)
    return s if len(s) <= MAX_LOG_TEXT else s[:MAX_LOG_TEXT - 1] + "\u2026"


def log_event(level, msg):
    """Log a problem (Cloud Logging, as before) and keep it for the owner's log viewer."""
    print(msg)
    _events.append(["page", level if level in LOG_LEVELS else "error",
                    clean_text(time.strftime("[%H:%M:%S] ", time.gmtime()) + str(msg))])


def clean_logs(v):
    if not isinstance(v, dict) or v.get("v") != 1 or not _int(v.get("at"), 1, 2**40):
        return None
    rows, chars = [], 0
    lines = v.get("lines") if isinstance(v.get("lines"), list) else []
    for row in lines[-MAX_LOG_ROWS:]:
        if not (isinstance(row, list) and len(row) == 3 and row[0] in LOG_SOURCES and row[1] in LOG_LEVELS
                and isinstance(row[2], str)):
            continue
        text = clean_text(row[2])
        if not text.strip():
            continue
        chars += len(text)
        if chars > MAX_LOG_CHARS:
            break
        rows.append([row[0], row[1], text])
    return {"at": v["at"], "lines": rows}


def logs_view(role):
    no = denied(role, "logs", "read the logs")
    if no:
        return no
    inst = get_instance()
    running = inst.get("status") == "RUNNING"
    with _guest_lock:
        _logs_cache[0] = time.time()  # the next guest read (at most one per 10 s) brings the log tail too
    if running:
        guest_state()
    with _guest_lock:
        logs = _logs_cache[1]
    live = bool(logs and running and time.time() - logs["at"] < STATE_FRESH
                and logs["at"] >= _parse_ts(inst.get("lastStartTimestamp")))
    return 200, {"at": logs["at"] if logs else None, "live": live, "running": running,
                 "lines": (logs["lines"] if logs else []) + list(_events)}


# --------------------------------------------------------------------------
# Minecraft status ping ("Server List Ping"): READY means the server answers
# --------------------------------------------------------------------------

_ping_cache = {}
_ping_lock = threading.Lock()


def _varint(n):
    n &= 0xFFFFFFFF
    out = b""
    while True:
        b = n & 0x7F
        n >>= 7
        out += struct.pack("B", b | (0x80 if n else 0))
        if not n:
            return out


def _read_exact(sock, n):
    buf = b""
    while len(buf) < n:
        chunk = sock.recv(n - len(buf))
        if not chunk:
            raise ConnectionError("closed")
        buf += chunk
    return buf


def _read_varint(read):
    val = 0
    for i in range(5):
        b = read(1)[0]
        val |= (b & 0x7F) << (7 * i)
        if not b & 0x80:
            return val
    raise ValueError("varint too long")


def mc_ping(host, port, timeout=2.0):
    """Return {"online", "max", "version"} or None if the server doesn't answer."""
    try:
        with socket.create_connection((host, port), timeout=timeout) as s:
            s.settimeout(timeout)
            h = host.encode()
            hs = b"\x00" + _varint(767) + _varint(len(h)) + h + struct.pack(">H", port) + _varint(1)
            s.sendall(_varint(len(hs)) + hs + _varint(1) + b"\x00")
            length = _read_varint(lambda n: _read_exact(s, n))
            if not 0 < length <= 65536:
                return None
            payload = _read_exact(s, length)
        pos = [0]

        def take(n):
            b = payload[pos[0]:pos[0] + n]
            pos[0] += n
            if len(b) < n:
                raise ValueError("short packet")
            return b
        if _read_varint(take) != 0:
            return None
        data = json.loads(take(_read_varint(take)).decode("utf-8", "replace"))
        players = data.get("players") or {}
        version = (data.get("version") or {}).get("name")
        return {
            "online": _int(players.get("online"), 0, 100000),
            "max": _int(players.get("max"), 0, 100000),
            "version": version[:40] if isinstance(version, str) else None,
        }
    except (OSError, ValueError, AttributeError, IndexError, TypeError):
        return None


def ping_cached(host, port):
    key = (host, port)
    with _ping_lock:
        hit = _ping_cache.get(key)
        if hit and time.time() - hit[0] < 4:
            return hit[1]
    result = mc_ping(host, port)
    with _ping_lock:
        _ping_cache.clear()
        _ping_cache[key] = (time.time(), result)
    return result


# --------------------------------------------------------------------------
# Start page
# --------------------------------------------------------------------------

START_TOKEN = os.environ.get("START_TOKEN", "")
OWNER_TOKEN = os.environ.get("OWNER_TOKEN", "")
WANT_SPOT = os.environ.get("SPOT", "true").lower() == "true"
MC_PORT = int(os.environ.get("MC_PORT", "25565"))
START_COOLDOWN = int(os.environ.get("START_COOLDOWN_SECONDS", "300"))
MAX_STARTS_PER_HOUR = int(os.environ.get("MAX_STARTS_PER_HOUR", "4"))
FRIENDS_CAN_SWITCH = os.environ.get("FRIENDS_CAN_SWITCH", "false").lower() == "true"
SHOW_ONLINE_NAMES = os.environ.get("SHOW_ONLINE_NAMES_TO_FRIENDS", "true").lower() == "true"
PROFILE = " ".join(x for x in (os.environ.get("MC_TYPE", "").title(), os.environ.get("MC_VERSION", "")) if x)
AUTOSTOP_MINUTES = int(os.environ.get("AUTOSTOP_MINUTES", "15"))
BUDGET_AMOUNT = float(os.environ.get("BUDGET_AMOUNT", "0") or 0)
BUDGET_CURRENCY = os.environ.get("BUDGET_CURRENCY", "USD")

# In-memory start log. max_instance_count = 1, so this is global while the
# instance is warm, but it resets when the function scales to zero. The
# cooldown below uses the VM's own lastStartTimestamp, which survives that.
_starts = []
_starts_lock = threading.Lock()
# Serialises every action (start/stop/settings writes) so two clicks cannot race.
_action_lock = threading.Lock()

RUNNING_STATES = {"PROVISIONING", "STAGING", "RUNNING", "REPAIRING"}
BUSY_STATES = {"STOPPING", "SUSPENDING", "SUSPENDED"}


def _key_role(key):
    """Which link's key this is. NOT the caller's role: see caller_role()."""
    if not isinstance(key, str) or not key or len(key) > 256:  # cheap reject before any comparison
        return None
    key = key.encode()
    if OWNER_TOKEN and hmac.compare_digest(key, OWNER_TOKEN.encode()):
        return "owner"
    if START_TOKEN and hmac.compare_digest(key, START_TOKEN.encode()):
        return "friend"
    return None


# ---- Google sign-in for the owner and moderators --------------------------------
# A key alone is a friend. The owner is the owner key plus a Google ID token
# (from Google Identity Services on the page) for an account in OWNER_EMAILS.
# A moderator is either key plus a token for an account in MODERATOR_EMAILS.
# If sign-in isn't configured, nobody is the owner or a moderator.

GOOGLE_CLIENT_ID = os.environ.get("GOOGLE_CLIENT_ID", "").strip()
OWNER_EMAILS = frozenset(e.strip().lower() for e in os.environ.get("OWNER_EMAILS", "").split(",") if e.strip())
CLIENT_ID_RE = re.compile(r"[0-9]{6,30}-[a-z0-9]{16,64}\.apps\.googleusercontent\.com\Z")
SIGNIN_READY = bool(CLIENT_ID_RE.fullmatch(GOOGLE_CLIENT_ID)) and bool(OWNER_EMAILS)
# Moderators exist only on top of a working owner sign-in. An address in both lists is an owner.
MODERATOR_EMAILS = frozenset(
    e.strip().lower() for e in os.environ.get("MODERATOR_EMAILS", "").split(",") if e.strip()
) - OWNER_EMAILS if SIGNIN_READY else frozenset()
# A compact JWT: three base64url parts. Google's ID tokens are about 1.2 kB.
ID_TOKEN_RE = re.compile(r"[A-Za-z0-9_-]{1,512}\.[A-Za-z0-9_-]{1,3072}\.[A-Za-z0-9_-]{1,512}\Z")
GOOGLE_CERTS_URL = "https://www.googleapis.com/oauth2/v1/certs"  # x509 PEM by key id
GOOGLE_ISSUERS = ("accounts.google.com", "https://accounts.google.com")
CERTS_MAX_AGE = 3600     # Google rotates signing keys every few days
CERTS_MIN_REFETCH = 300  # at most one fetch per 5 min, whatever tokens arrive
CLOCK_SKEW = 10

_certs = {"at": 0.0, "tried": 0.0, "certs": None}
_certs_lock = threading.Lock()


def _fetch_google_certs():
    r = requests.get(GOOGLE_CERTS_URL, timeout=5, allow_redirects=False)
    if r.status_code != 200:
        raise ValueError(f"HTTP {r.status_code}")
    certs = r.json()
    if not isinstance(certs, dict) or not certs or len(certs) > 16 or not all(
            isinstance(k, str) and isinstance(v, str) and len(v) < 8192 for k, v in certs.items()):
        raise ValueError("unexpected certificate list")
    return certs


def google_certs(refresh=False):
    """Google's signing certificates, cached. None if they were never fetched.

    `refresh` asks for newer ones (a token named a key we don't have); that is
    still limited to one fetch per CERTS_MIN_REFETCH.
    """
    with _certs_lock:
        now = time.time()
        stale = refresh or _certs["certs"] is None or now - _certs["at"] >= CERTS_MAX_AGE
        if stale and now - _certs["tried"] >= (CERTS_MIN_REFETCH if _certs["certs"] else 30):
            _certs["tried"] = now
            try:
                _certs.update(certs=_fetch_google_certs(), at=now)
            except (requests.RequestException, ValueError) as exc:
                print(f"google certs: {exc}")  # keep the old ones: they only ever verify Google's signatures
        return _certs["certs"]


def _verified_claims(token, certs):
    """The token's claims if Google signed it for this page and it hasn't expired, else None."""
    try:
        if google_jwt.decode_header(token).get("alg") != "RS256":
            return None
        # Checks the RS256 signature against the certificate for the token's key id, exp/iat and aud.
        claims = google_jwt.decode(token, certs=certs, audience=GOOGLE_CLIENT_ID, clock_skew_in_seconds=CLOCK_SKEW)
    except Exception:  # noqa: BLE001 - malformed, bad signature, unknown key, expired, wrong audience
        return None
    return claims if isinstance(claims, dict) else None


def google_account(token):
    """Whose current Google sign-in is this ID token? Returns (state, e-mail).

    The e-mail (lower case) is given only with state "ok". States are fixed:

    ok       a valid token for this page, for a Google account with a verified e-mail
    off      sign-in isn't configured (no client ID or no owner e-mails)
    needed   no token sent
    invalid  not a valid, unexpired Google ID token for this page (sign in again)
    denied   a valid token, but without a verified e-mail address
    error    Google's certificates couldn't be fetched

    Whether that account is anybody here is caller_role()'s business.
    """
    if not SIGNIN_READY:
        return "off", None
    if not token:
        return "needed", None
    if not isinstance(token, str) or len(token) > 4096 or not ID_TOKEN_RE.fullmatch(token):
        return "invalid", None
    certs = google_certs()
    if certs is None:
        return "error", None
    claims = _verified_claims(token, certs)
    if claims is None:
        newer = google_certs(refresh=True)  # Google may have rotated to a key we haven't seen
        if newer is not certs:
            claims = _verified_claims(token, newer)
    if claims is None:
        return "invalid", None
    # Don't rely on the library alone for the claims that matter.
    exp = claims.get("exp")
    if claims.get("aud") != GOOGLE_CLIENT_ID or claims.get("iss") not in GOOGLE_ISSUERS:
        return "invalid", None
    if not isinstance(exp, (int, float)) or isinstance(exp, bool) or exp + CLOCK_SKEW <= time.time():
        return "invalid", None
    email = claims.get("email")
    if claims.get("email_verified") is not True or not isinstance(email, str) or not email:
        return "denied", None
    return "ok", email.lower()


def caller_role(request):
    """THE authorisation check: (role, sign-in) for a request.

    role is one of None (no valid key), "friend", "moderator", "owner":

    owner      the owner key AND a valid Google sign-in by an account in OWNER_EMAILS
    moderator  either key AND a valid Google sign-in by an account in MODERATOR_EMAILS
               (an owner account with only the friend key is a moderator too:
               the owner key is still what makes an owner)
    friend     a valid key and nothing more; that includes the owner key alone

    What a role may do is PERMS, below; nothing else decides it.

    sign-in is what the page is told about signing in: {"state", "prompt"}.
    state is google_account()'s, plus "denied" for an account that is nobody
    here. prompt says whether the page should ask straight away (owner link)
    or only when the visitor asks to sign in (friend link). It is None when
    this link is not offered sign-in at all: the friend key while there are no
    moderators. Then a token is never even looked at.
    """
    key = _key_role(request.headers.get("X-Key"))
    if key is None:
        return None, None
    if key == "friend" and not MODERATOR_EMAILS:
        return "friend", None
    state, email = google_account(request.headers.get("X-Google-Token"))
    role = "friend"
    if state == "ok":
        if key == "owner" and email in OWNER_EMAILS:
            role = "owner"
        elif email in MODERATOR_EMAILS or email in OWNER_EMAILS:
            role = "moderator"
        else:
            state = "denied"
    return role, {"state": state, "prompt": key == "owner"}


# ---- What each role may do -------------------------------------------------------
# The one table. A permission that isn't listed here is refused for everyone
# (may() raises, so a typo can't open anything), and a role that isn't listed
# for a permission doesn't have it. The page gets the caller's own list
# ("can" in the status) only to hide what wouldn't work; the server never trusts it.
_ALL, _STAFF, _OWNER = ("friend", "moderator", "owner"), ("moderator", "owner"), ("owner",)
PERMS = {
    "start": _ALL,                  # start the current world (friends: rate limited)
    "start.unlimited": _STAFF,      # no start cooldown / hourly cap
    "stop": _STAFF,
    "world.switch": _STAFF,         # friends too if FRIENDS_CAN_SWITCH (see may())
    "world.adopt": _OWNER,          # switch to a folder found on disk that isn't in the settings yet
    "world.create": _OWNER,
    "world.delete": _OWNER,
    "worlds.detail": _OWNER,        # seeds, sizes, disk use
    "players": _STAFF,              # see the allowlist; add players, remove ordinary players
    "players.ops": _OWNER,          # make or unmake operators, remove an operator or the owner's own entry
    "online.names": _STAFF,         # friends too if SHOW_ONLINE_NAMES
    "logs": _STAFF,
    "activity": _STAFF,
    "budget.view": _OWNER,
    "budget.override": _OWNER,      # start despite the budget lock
    "roles.view": _OWNER,           # the moderator list (changed only in terraform.tfvars)
    "dns.error": _OWNER,            # why the fixed name (DuckDNS) couldn't be updated
    # Backups: moderators may look at the list and take one now, nothing more.
    "backup.list": _STAFF,
    "backup.now": _STAFF,
    "backup.restore": _OWNER,
    "backup.export": _OWNER,        # zip a world and download it
    # Web map: anyone with a link may open the current world's map.
    "map": _ALL,
    "map.all": _OWNER,              # every world's map (friends too if FRIENDS_CAN_SWITCH; see map_allowed())
}


def may(role, perm):
    """May `role` do `perm`? Unknown permissions raise; unknown roles may do nothing."""
    allowed = PERMS[perm]
    if perm == "world.switch" and FRIENDS_CAN_SWITCH:
        allowed = _ALL
    return role in allowed


def denied(role, perm, what):
    """None if `role` may do `perm`, else the 403 (code, body) to answer with."""
    if may(role, perm):
        return None
    who = "the owner" if PERMS[perm] == _OWNER else "the owner or a moderator"
    return 403, {"error": f"Only {who} can {what}."}


def permissions(role):
    return sorted(p for p in PERMS if may(role, p))


# The owner's own Minecraft account (terraform: owner_minecraft_name). An
# operator has full control in the game (it can op others, turn the allowlist
# off, stop the server), so only the owner hands that out, and nobody but the
# owner can take the owner, or any operator, off the list.
OWNER_MC_NAME = os.environ.get("OWNER_MINECRAFT_NAME", "").strip().lower()
if not USER_RE.fullmatch(OWNER_MC_NAME):
    OWNER_MC_NAME = ""


def player_protected(role, player):
    """True if `role` may not remove or change this allowlist entry."""
    if may(role, "players.ops"):
        return False
    return bool(player.get("op")) or (bool(OWNER_MC_NAME) and player["name"].lower() == OWNER_MC_NAME)


def _parse_ts(ts):
    try:
        return datetime.fromisoformat(ts).timestamp()
    except (TypeError, ValueError):
        return 0.0


def nat_ip(inst):
    for nic in inst.get("networkInterfaces", []):
        for ac in nic.get("accessConfigs", []):
            if ac.get("natIP"):
                return ac["natIP"]
    return None


def _label_int(labels, key):
    v = labels.get(key, "")
    return int(v) if v.isdigit() and len(v) <= 15 else None


# --------------------------------------------------------------------------
# Fixed server name (DuckDNS): <name>.duckdns.org for each of DUCKDNS_DOMAINS -> the VM's current IP
# --------------------------------------------------------------------------
# All configured names are updated in one request; the first is the one the
# page shows. The VM gets a new ephemeral IP every start; when it stops, the
# names are cleared so they never point at an IP Google may hand to someone else.
#
# Tries run INSIDE a status request (GET /api/status), so they always get CPU
# (Cloud Run throttles CPU between requests). At most one try per request, with
# short timeouts, and only when one is due: the backoff and pauses are tracked
# by time across the page's polls. Starting the server never waits for any of it.
#
# The token is read from Secret Manager at runtime (the owner adds its value by
# hand) and never logged: DuckDNS only takes it in the query string, so neither
# the request URL nor DuckDNS's reply is ever printed, and errors are masked.

DUCKDNS_DOMAINS = [d for d in os.environ.get("DUCKDNS_DOMAINS", "").split(",") if d][:5]
DUCKDNS_SECRET = os.environ.get("DUCKDNS_SECRET", "")
DUCKDNS_URL = "https://www.duckdns.org/update"
DUCKDNS_NAME_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\Z")
DUCKDNS_TOKEN_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\Z")
DUCKDNS_TIMEOUT = (3, 3)                 # connect, read (seconds): a status poll waits at most this
DUCKDNS_BACKOFF = (2, 4, 8, 16, 32)      # seconds before the 2nd..6th try of one update
DUCKDNS_COOLDOWN = 300                   # then (DuckDNS down) try again every 5 min
DUCKDNS_PAUSE = {"ko": 600, "bad_token": 600, "no_token": 60, "token_unreadable": 60}
DUCKDNS_TOKEN_TTL = 600                  # re-read the secret this often (picks up a rotation)
CLEARED = ""                             # target meaning "no IP" (VM stopped)
DNS_ERRORS = {
    "no_token": "The DuckDNS token isn't set yet: add it to Secret Manager (README, Fixed server name).",
    "token_unreadable": "Couldn't read the DuckDNS token from Secret Manager (disabled version, or missing access).",
    "bad_token": "The DuckDNS token in Secret Manager doesn't look like a DuckDNS token.",
    "ko": "DuckDNS refused the update (KO): check duckdns_domains (the token must own every name) and the token.",
    "unreachable": "Couldn't reach DuckDNS; the name may still point at an old address. Retrying.",
}
# done: the target DuckDNS last confirmed (an IP, CLEARED, or None = unknown).
# ever_ok: an update has worked since this instance started (the name is usable).
_dns = {"done": None, "want": None, "tries": 0, "next_at": 0.0, "error": None, "ever_ok": False}
_dns_lock = threading.Lock()      # guards _dns
_dns_attempt = threading.Lock()   # one try at a time (requests run concurrently)
_dns_token = [0.0, None]          # only touched while holding _dns_attempt


def dns_enabled():
    return bool(DUCKDNS_DOMAINS and all(DUCKDNS_NAME_RE.match(d) for d in DUCKDNS_DOMAINS) and DUCKDNS_SECRET)


def mask(text, token):
    """Remove the token (and any token= query value) from text before it is logged."""
    text = str(text)
    if token:
        text = text.replace(token, "***")
    return re.sub(r"token=[^&\s'\"]+", "token=***", text)


class TokenUnreadable(Exception):
    pass


def duckdns_token():
    """The token from Secret Manager (cached), None if there's no version yet.

    Raises TokenUnreadable for other Secret Manager errors (e.g. the latest
    version is disabled: HTTP 400, or access not granted yet: HTTP 403).
    """
    if time.time() - _dns_token[0] < DUCKDNS_TOKEN_TTL and _dns_token[1]:
        return _dns_token[1]
    url = (f"https://secretmanager.googleapis.com/v1/projects/{PROJECT}/secrets/"
           f"{DUCKDNS_SECRET}/versions/latest:access")
    try:
        data = _api("GET", url, timeout=5)["payload"]["data"]
    except NotFound:
        return None
    except ComputeError as exc:
        raise TokenUnreadable(str(exc)[:200]) from None
    token = base64.b64decode(data).decode("utf-8", "replace").strip()
    _dns_token[:] = [time.time(), token]
    return token


def duckdns_update(ip):
    """One request: point every name at ip, or clear them if ip is CLEARED.

    Returns None on success, else a DNS_ERRORS key. Never raises.
    """
    token = None
    try:
        token = duckdns_token()
        if not token:
            return "no_token"
        if not DUCKDNS_TOKEN_RE.match(token):
            return "bad_token"
        params = {"domains": ",".join(DUCKDNS_DOMAINS), "token": token}
        params.update({"ip": ip} if ip else {"clear": "true"})
        r = requests.get(DUCKDNS_URL, params=params, timeout=DUCKDNS_TIMEOUT, allow_redirects=False,
                         headers={"User-Agent": "mc-start-page"})
        body = r.text.strip()[:16]
        if r.status_code == 200 and body.startswith("OK"):
            return None
        # Never log the reply itself: only its status and whether it was KO.
        print(f"duckdns: HTTP {r.status_code}, {'KO' if body.startswith('KO') else 'unexpected reply'}")
        return "ko" if body.startswith("KO") else "unreachable"
    except TokenUnreadable as exc:
        print(f"duckdns: can't read the token secret: {mask(exc, token)}")
        return "token_unreadable"
    except Exception as exc:  # noqa: BLE001 - masked, never raised into a request
        print(f"duckdns: {type(exc).__name__}: {mask(exc, token)}")
        return "unreachable"


def dns_tick(target):
    """Make one DuckDNS try now if one is due for target (an IP, or CLEARED). Never raises.

    Called from GET /api/status only. Returns quickly when nothing is due; a
    try costs at most DUCKDNS_TIMEOUT (plus a cached secret read).
    """
    if not dns_enabled() or target is None:
        return
    now = time.time()
    with _dns_lock:
        if _dns["done"] == target:
            return
        if _dns["want"] != target:   # new IP, or a stop: start a fresh round
            _dns.update(want=target, tries=0, next_at=0.0)
        if now < _dns["next_at"]:
            return
    if not _dns_attempt.acquire(blocking=False):
        return                       # another request is trying right now
    try:
        err = duckdns_update(target)
    finally:
        _dns_attempt.release()
    with _dns_lock:
        if _dns["want"] != target:
            return                   # superseded while we were trying
        if err is None:
            _dns.update(done=target, error=None, tries=0, next_at=0.0)
            if target != CLEARED:
                _dns["ever_ok"] = True
            print("duckdns: name updated" if target != CLEARED else "duckdns: name cleared (server stopped)")
            return
        _dns["error"] = err
        if err in DUCKDNS_PAUSE:
            delay = DUCKDNS_PAUSE[err]
        elif _dns["tries"] < len(DUCKDNS_BACKOFF):
            delay = DUCKDNS_BACKOFF[_dns["tries"]]
        else:
            delay = DUCKDNS_COOLDOWN  # DuckDNS keeps failing: back off for a while
        _dns["tries"] += 1
        _dns["next_at"] = time.time() + delay


def fixed_name():
    if not dns_enabled():
        return None
    host = f"{DUCKDNS_DOMAINS[0]}.duckdns.org"  # the first name is the one shown
    return host if MC_PORT == 25565 else f"{host}:{MC_PORT}"


def dns_target(status, ip):
    """What DuckDNS should hold for this VM state: its IP, CLEARED, or None (leave it)."""
    if status == "RUNNING" and ip:
        return ip
    if status in ("TERMINATED", "STOPPING", "SUSPENDED"):
        return CLEARED
    return None  # starting up: no IP yet


def describe(inst, role, gs=None, cfg=None, dns=False):
    """Status for the page. Owner-only fields are added for the owner only.

    dns=True (GET /api/status only): also make a due DuckDNS try.
    """
    status = inst.get("status", "UNKNOWN")
    ip = nat_ip(inst)
    running = status == "RUNNING"
    address = ip_address = None
    if running and ip:
        address = ip_address = ip if MC_PORT == 25565 else f"{ip}:{MC_PORT}"
    if dns:
        dns_tick(dns_target(status, ip))
    fixed = fixed_name()
    with _dns_lock:
        name_ok = bool(fixed and running and ip and _dns["done"] == ip)
        # Tell people to save the name only once it has actually worked.
        name_usable = bool(fixed and (name_ok or (not running and _dns["ever_ok"])))
        dns_error = _dns["error"] if running else None  # nothing is retrying while it's off
    if name_ok:
        address = fixed  # the fixed name, once DuckDNS points it at this start's IP
    labels = inst.get("labels") or {}
    if cfg is None:
        cfg, _ = load_config(inst)
    if gs is None and running:
        gs = guest_state()
    # fresh: the VM agent has reported since this boot (and recently).
    fresh = bool(gs and running and time.time() - gs["at"] < STATE_FRESH
                 and gs["at"] >= _parse_ts(inst.get("lastStartTimestamp")))
    ping = ping_cached(ip, MC_PORT) if running and ip else None
    phase = None
    if fresh and gs["phase"] != "idle":
        phase = {"name": gs["phase"], "seconds": gs["seconds"] if gs["phase"] == "warn" else None}
    out = {
        "status": status,
        # What to copy: the fixed name when it points at this start's IP, else the IP.
        "address": address,
        "ip_address": ip_address,
        "fixed_name": fixed if name_usable else None,
        "spot": (inst.get("scheduling") or {}).get("provisioningModel") == "SPOT",
        "budget_locked": labels.get(LOCK_LABEL) == "true",
        "started": inst.get("lastStartTimestamp") if status in RUNNING_STATES else None,
        "role": role,
        "world": cfg["world"],
        "ready": bool(ping) and not (phase and phase["name"] in ("warn", "stopping")),
        "online": ping["online"] if ping else None,
        "max": ping["max"] if ping else None,
        "version": f"Minecraft {ping['version']}" if ping and ping.get("version") else None,
        "profile": PROFILE,
        "autostop_minutes": AUTOSTOP_MINUTES,
        "phase": phase,
        # The agent's report: has it picked up the latest settings, and which
        # world is actually running? (None until it reports after a boot.)
        "agent": fresh,
        "pending": bool(fresh and (gs["rev"] or 0) < cfg["rev"]),
        "running_world": gs["world"] if fresh else None,
        "friends_can_switch": FRIENDS_CAN_SWITCH,
        # None = the map is off; {"updated": None} = not rendered yet.
        "map": map_status(cfg, role),
    }
    # Who is online, for the heads on the title screen: names only, and only
    # while the server answers and the VM's report is from this boot and recent.
    stats = guest_stats()
    live = bool(stats and running and time.time() - stats["at"] < STATE_FRESH
                and stats["at"] >= _parse_ts(inst.get("lastStartTimestamp")))
    # Only names on the allowlist are shown (whatever the VM says), and friends
    # get them only if SHOW_ONLINE_NAMES is on; otherwise they see just the count.
    allowed = {p["name"].lower() for p in cfg["players"]}
    names = [n for n in stats["online"] if n.lower() in allowed] if live and ping and ping["online"] else []
    out["online_players"] = names if may(role, "online.names") or SHOW_ONLINE_NAMES else []
    out["can"] = permissions(role)
    on_disk = {w["name"]: w for w in (gs["worlds"] if gs else [])}
    if may(role, "worlds.detail"):
        worlds = []
        for name, w in cfg["worlds"].items():
            d = on_disk.get(name, {})
            worlds.append({"name": name, **{k: w[k] for k in ("seed", "mode", "difficulty", "level_type", "hardcore")},
                           "mb": d.get("mb"), "played": d.get("played")})
        for name, d in on_disk.items():
            if name not in cfg["worlds"] and name not in cfg["delete"]:
                worlds.append({"name": name, "seed": "", "mode": "survival", "difficulty": "normal",
                               "level_type": "normal", "hardcore": False, "mb": d["mb"], "played": d["played"],
                               "found_on_disk": True})
        out.update({"worlds": worlds, "disk": gs["disk"] if gs else None})
    elif may(role, "world.switch"):
        out["worlds"] = [{"name": n, "played": on_disk.get(n, {}).get("played")} for n in cfg["worlds"]]
    if may(role, "players"):
        # "protected": this caller can't remove or change the entry (an operator, or the owner's own).
        out["players"] = [dict(p, protected=True) if player_protected(role, p) else p for p in cfg["players"]]
        # Shown to whoever can act on it (switch worlds, change players).
        out["agent_error"] = AGENT_ERRORS[gs["error"]].format(world=cfg["world"]) if fresh and gs["error"] else None
    if may(role, "budget.view"):
        spent, spent_at = _label_int(labels, SPEND_LABEL), _label_int(labels, SPEND_AT_LABEL)
        out["budget"] = {"amount": BUDGET_AMOUNT, "currency": BUDGET_CURRENCY,
                         "spent_cents": spent if spent_at else None, "at": spent_at,
                         "locked": out["budget_locked"]}
    if may(role, "activity"):
        # Play time and history. "online" is only claimed while live.
        out["activity"] = {"at": stats["at"], "day": stats["day"], "live": live,
                           "players": [dict(p, online=p["online"] and live) for p in stats["players"]],
                           "month_seconds": stats["month_seconds"], "spark": stats["spark"]} if stats else None
    if may(role, "backup.list"):
        out["backups"] = bool(BACKUP_URL)  # is the backups feature installed?
    if may(role, "backup.export"):
        out["export"] = gs["export"] if fresh else None  # progress of a world .zip
    if may(role, "dns.error"):
        out["dns_error"] = DNS_ERRORS[dns_error] if fixed and dns_error else None
    if may(role, "roles.view"):
        # Read-only: roles change only in terraform.tfvars. Owner addresses are never sent.
        out["moderators"] = sorted(MODERATOR_EMAILS)
    return out


def world_disk_attached(inst):
    return any(d.get("deviceName") == WORLD_DEVICE for d in inst.get("disks") or [])


def restore_in_progress(inst):
    """Must the VM stay off because a restore is running? Nobody may start it then (owner included).

    The page labels the VM when the owner asks for a restore; that alone blocks every start,
    from the request until the restore is over. While the label is there, each start attempt
    asks the backup function whether the restore is still pending, and takes the label off once
    it isn't. If the backup function can't be reached, the answer stays "yes". The detached-disk
    check covers a restore the page doesn't know about.
    """
    if not world_disk_attached(inst):
        return True
    labels = inst.get("labels") or {}
    if RESTORE_LABEL not in labels:
        return False
    try:
        state = _clean_backup_list(call_backup("list", timeout=20))["restore"]
    except BackupError as exc:
        print(f"restore check: {exc}")
        return True
    if state and state["state"] == "pending":
        return True
    set_labels(inst, {k: v for k, v in labels.items() if k != RESTORE_LABEL})
    inst["labels"] = {k: v for k, v in labels.items() if k != RESTORE_LABEL}
    inst["labelFingerprint"] = get_instance().get("labelFingerprint")
    return False


def check_rate_limit(inst):
    since_start = time.time() - _parse_ts(inst.get("lastStartTimestamp"))
    if since_start < START_COOLDOWN:
        wait = int(START_COOLDOWN - since_start) + 1
        return f"The server was started moments ago. Try again in {wait}s."
    with _starts_lock:
        now = time.time()
        _starts[:] = [t for t in _starts if now - t < 3600]
        if len(_starts) >= MAX_STARTS_PER_HOUR:
            return "Too many starts this hour. Try again later."
        _starts.append(now)
    return None


def start_checks(inst, role):
    """May `role` start the stopped VM now? Returns an error (code, body) or None."""
    if restore_in_progress(inst):
        return 409, {"error": "A backup is being restored, so the server can't be started yet. "
                              "Try again in a few minutes."}
    locked = (inst.get("labels") or {}).get(LOCK_LABEL) == "true"
    if locked and not may(role, "budget.override"):
        return 403, {"error": "Monthly budget reached; the owner has to start it."}
    if not may(role, "start.unlimited"):
        limited = check_rate_limit(inst)
        if limited:
            return 429, {"error": limited}
    return None


def do_start(inst, role):
    """Start the stopped VM (checks already passed). Caller holds _action_lock."""
    if (inst.get("labels") or {}).get(LOCK_LABEL) == "true":  # owner override
        labels = dict(inst.get("labels") or {})
        labels.pop(LOCK_LABEL, None)
        set_labels(inst, labels)

    extra = ""
    current_spot = (inst.get("scheduling") or {}).get("provisioningModel") == "SPOT"
    if current_spot != WANT_SPOT:
        raise_on_error(
            run_op("POST", "setScheduling", SPOT_SCHEDULING if WANT_SPOT else STANDARD_SCHEDULING),
            "setScheduling")

    op = run_op("POST", "start", timeout=START_OP)
    if WANT_SPOT and is_capacity_error(op):
        # No Spot capacity right now: run this session as a standard VM.
        # The next start switches back to Spot.
        raise_on_error(run_op("POST", "setScheduling", STANDARD_SCHEDULING), "setScheduling")
        op = run_op("POST", "start", timeout=START_OP)
        extra = " Spot capacity was unavailable, so this session runs as a standard VM (costs more per hour)."
    raise_on_error(op, "start")
    return extra


def start_vm(role):
    with _action_lock:
        inst = get_instance()
        status = inst.get("status")
        if status in RUNNING_STATES:
            return 200, {"message": "Already running.", **describe(inst, role)}
        if status in BUSY_STATES:
            return 409, {"error": f"Server is {status.lower()}; try again in a minute."}
        err = start_checks(inst, role)
        if err:
            return err
        note = do_start(inst, role)
        return 200, {"message": "Starting. Minecraft is usually ready 2-5 minutes after the VM is up." + note,
                     **describe(get_instance(), role)}


def stop_vm(role):
    with _action_lock:
        inst = get_instance()
        if inst.get("status") in ("TERMINATED", "STOPPING"):
            return 200, {"message": "Already stopped.", **describe(inst, role)}
        kick_backup()  # let the backup function note the latest change marker before it's gone
        # Don't wait: a graceful stop (world save) takes up to ~90 s.
        _api("POST", f"{INSTANCE_URL}/stop")
        return 200, {"message": "Stopping (the world is saved first).", **describe(get_instance(), role)}


def _prune_deletes(cfg, gs):
    """Drop finished deletions: once the VM reports its worlds, a name it no longer has is done."""
    if not gs:
        return cfg
    on_disk = {w["name"] for w in gs["worlds"]}
    return dict(cfg, delete=[n for n in cfg["delete"] if n in on_disk])


def _known_worlds(cfg, gs):
    disk = {w["name"] for w in (gs["worlds"] if gs else [])}
    return (set(cfg["worlds"]) | disk) - set(cfg["delete"])


def _bad(msg, code=400):
    return code, {"error": msg}


def apply_world_change(inst, role, cfg, message):
    """Save cfg (with the new current world) and start the VM if it's off. Caller holds the lock."""
    status = inst.get("status")
    if status in BUSY_STATES:
        return _bad(f"Server is {status.lower()}; try again in a minute.", 409)
    stopped = status not in RUNNING_STATES
    if stopped:
        err = start_checks(inst, role)
        if err:
            return err
    elif not may(role, "start.unlimited"):
        # A switch restarts the server for everyone: friends share the start limit.
        limited = check_rate_limit(inst)
        if limited:
            return _bad(limited, 429)
    message += pre_backup("pre-switch")  # never blocks a switch: it destroys nothing
    cfg = save_config(inst, cfg)
    if stopped:
        message += " Starting the server." + do_start(get_instance(), role)
    return 200, {"message": message, **describe(get_instance(), role, cfg=cfg)}


def world_switch(role, body):
    name = body.get("name")
    no = denied(role, "world.switch", "switch worlds")
    if no:
        return no
    if not valid_world_name(name):
        return _bad("That's not a valid world name.")
    with _action_lock:
        inst = get_instance()
        cfg, defaults = load_config(inst)
        gs = guest_state() if inst.get("status") == "RUNNING" else None
        if name not in _known_worlds(cfg, gs) or (not may(role, "world.adopt") and name not in cfg["worlds"]):
            return _bad("There's no world with that name.", 404)
        if name == cfg["world"]:
            if inst.get("status") in RUNNING_STATES:
                return 200, {"message": f"Already playing {name}.", **describe(inst, role, gs=gs, cfg=cfg)}
            if inst.get("status") in BUSY_STATES:
                return _bad(f"Server is {inst.get('status').lower()}; try again in a minute.", 409)
            err = start_checks(inst, role)
            if err:
                return err
            note = do_start(inst, role)
            return 200, {"message": "Starting." + note, **describe(get_instance(), role)}
        worlds = dict(cfg["worlds"])
        if name not in worlds:  # found on disk (e.g. copied in by hand): adopt with defaults
            worlds[name] = {"seed": "", "mode": "survival", "difficulty": defaults["difficulty"],
                            "level_type": "normal", "hardcore": False, "created": 0}
        return apply_world_change(inst, role, _prune_deletes(dict(cfg, world=name, worlds=worlds), gs),
                                  f"Switching to {name}.")


def world_create(role, body):
    no = denied(role, "world.create", "create worlds")
    if no:
        return no
    name = body.get("name")
    if not valid_world_name(name):
        return _bad("World names are 2-32 lowercase letters, digits and dashes, and can't be a reserved folder name.")
    w = clean_world({"seed": body.get("seed", ""), "mode": body.get("mode"), "difficulty": body.get("difficulty"),
                     "level_type": body.get("level_type"), "hardcore": body.get("hardcore", False),
                     "created": int(time.time())})
    if not w:
        return _bad("Check the seed (a number, or up to 32 letters, digits, - and _), mode, difficulty and type.")
    with _action_lock:
        inst = get_instance()
        cfg, _ = load_config(inst)
        gs = guest_state() if inst.get("status") == "RUNNING" else None
        cfg = _prune_deletes(cfg, gs)
        if name in _known_worlds(cfg, gs) or name in cfg["delete"]:
            return _bad("A world with that name already exists (or is still being deleted).", 409)
        if gs and name in gs["others"]:
            return _bad("The server already has a folder with that name. Pick another name.", 409)
        if len(cfg["worlds"]) >= MAX_WORLDS:
            return _bad(f"That's the maximum of {MAX_WORLDS} worlds. Delete one first.", 409)
        worlds = dict(cfg["worlds"], **{name: w})
        return apply_world_change(inst, role, _prune_deletes(dict(cfg, world=name, worlds=worlds), gs),
                                  f"Creating {name}.")


def world_delete(role, body):
    no = denied(role, "world.delete", "delete worlds")
    if no:
        return no
    name = body.get("name")
    if not valid_world_name(name) or body.get("confirm") != name:
        return _bad("Type the world's name exactly to confirm.")
    with _action_lock:
        inst = get_instance()
        cfg, _ = load_config(inst)
        gs = guest_state() if inst.get("status") == "RUNNING" else None
        if name == cfg["world"]:
            return _bad("That's the current world. Switch to another one first.", 409)
        if name not in _known_worlds(cfg, gs):
            return _bad("There's no world with that name.", 404)
        cfg = _prune_deletes(cfg, gs)
        if len(cfg["delete"]) >= MAX_DELETE:
            return _bad("Too many deletions are still pending. Start the server so they finish, then try again.", 409)
        try:
            note = pre_backup("pre-delete", strict=True)
        except BackupError as exc:
            print(f"backup before delete: {exc}")
            return _bad("Couldn't back the world disk up first, so nothing was deleted. Try again in a minute.", 502)
        worlds = {k: v for k, v in cfg["worlds"].items() if k != name}
        cfg = save_config(inst, dict(cfg, worlds=worlds, delete=cfg["delete"] + [name]))
        when = "now" if inst.get("status") == "RUNNING" else "the next time the server starts"
        return 200, {"message": f"Deleted {name}. Its files are removed {when}." + note,
                     **describe(get_instance(), role, gs=gs, cfg=cfg)}


def mojang_lookup(name):
    """Canonical name if the Minecraft account exists, None if it doesn't. Raises if unreachable."""
    r = requests.get(f"https://api.mojang.com/users/profiles/minecraft/{name}", timeout=4,
                     headers={"User-Agent": "mc-start-page"}, allow_redirects=False)
    if r.status_code in (204, 404):
        return None
    r.raise_for_status()
    found = r.json().get("name")
    return found if isinstance(found, str) and USER_RE.fullmatch(found) else name


def players_change(role, body):
    no = denied(role, "players", "change the player list")
    if no:
        return no
    action, name = body.get("action"), body.get("name")
    if action not in ("add", "remove", "op", "deop"):
        return _bad("Unknown action.")
    if action in ("op", "deop"):
        no = denied(role, "players.ops", "change operators")
        if no:
            return no
    if not isinstance(name, str) or not USER_RE.fullmatch(name):
        return _bad("Usernames are 3-16 letters, digits or _.")
    unchecked = ""
    if action == "add" and body.get("verify") is True:
        try:
            canonical = mojang_lookup(name)
        except (requests.RequestException, ValueError) as exc:
            log_event("warn", f"mojang lookup: {exc}")
            canonical, unchecked = name, " (Couldn't reach Mojang to check the name.)"
        if canonical is None:
            return _bad("Mojang has no account with that name.", 404)
        name = canonical
    with _action_lock:
        inst = get_instance()
        cfg, _ = load_config(inst)
        players = [dict(p) for p in cfg["players"]]
        match = next((p for p in players if p["name"].lower() == name.lower()), None)
        if action == "add":
            if match:
                return _bad("Already on the list.", 409)
            if len(players) >= MAX_PLAYERS:
                return _bad(f"The list is full ({MAX_PLAYERS} players).", 409)
            players.append({"name": name, "op": False})
            msg = f"Added {name}."
        elif not match:
            return _bad("That player isn't on the list.", 404)
        elif player_protected(role, match):
            return _bad("Only the owner can remove an operator or the owner's own player.", 403)
        elif action == "remove":
            players.remove(match)
            msg = f"Removed {match['name']}."
        else:
            match["op"] = action == "op"
            msg = f"Made {match['name']} an operator." if match["op"] else f"Removed operator from {match['name']}."
        cfg = save_config(inst, dict(cfg, players=players))
        live = " Applied live." if inst.get("status") == "RUNNING" else " Applies at the next start."
        return 200, {"message": msg + live + unchecked, **describe(get_instance(), role, cfg=cfg)}


# --------------------------------------------------------------------------
# Backups (page side)
# --------------------------------------------------------------------------
# The page holds no snapshot or disk permissions. It asks the backup function
# (below; its own service account) over an IAM-authenticated call, and shows
# only fixed text for whatever comes back. The world .zip is different: the
# agent on the VM zips the running world and uploads it with a signed URL the
# page makes for one object in the private exports bucket.

BACKUP_URL = os.environ.get("BACKUP_URL", "")        # empty: backups are off (the tests' default)
EXPORT_BUCKET = os.environ.get("EXPORT_BUCKET", "")
PAGE_SA = os.environ.get("PAGE_SA", "")
EXPORT_MAX_BYTES = int(os.environ.get("EXPORT_MAX_GB", "20")) * 1_000_000_000
# The agent's upload link. It is readable by anything that can read the VM's metadata (the
# server process and its mods, project viewers), so it is kept narrow: one object name, create
# only (a second upload to that name is refused: this identity can't overwrite), a signed size
# limit, 30 minutes, and the page takes it out of the metadata once the .zip is fetched. All it
# allows is uploading a different .zip for the owner to download, by something that could
# already put anything it likes in the world.
EXPORT_PUT_SECONDS = 1800
EXPORT_GET_SECONDS = 600    # the owner's download link
EXPORT_MAX_AGE = 86400      # no download link for a .zip older than this (the bucket deletes it within a day more)
RESTORE_LABEL = "mc-restore"  # on the VM while a restore runs: the time it was asked for
PRE_BACKUP_TIMEOUT = 60
WORLD_DEVICE = "world"      # device name of the world disk on the VM (vm.tf)
METADATA_IDENTITY = ("http://metadata.google.internal/computeMetadata/v1/instance/service-accounts/default/"
                     "identity")
# What the backup function may answer, and what the owner is told.
BACKUP_ERRORS = {
    "busy": "The backup service is busy (a restore or another backup is running). Try again in a minute.",
    "too_soon": "A backup was taken less than a minute ago.",
    "too_many": "There are too many backups. Old ones are removed automatically; try again later.",
    "restore_running": "A restore is still running. Wait for it to finish.",
    "no_such_backup": "That backup no longer exists.",
    "not_ready": "That backup isn't finished yet. Try again in a minute.",
    "no_disk": "The world disk is missing (a restore may be running).",
    "failed": "The backup service couldn't do that; check the mc-backup function's logs.",
}
EXPORT_TEXT = {
    "failed": "Zipping the world failed. Details: journalctl -u mc-agent on the VM.",
    "no_space": "Not enough free space on the world disk to zip the world. Grow world_disk_gb.",
    "too_big": "The world is larger than the download limit (export_max_gb).",
}


class BackupError(ComputeError):
    """The backup function couldn't be reached or refused. `.code` is one of BACKUP_ERRORS."""

    def __init__(self, msg, code="failed"):
        super().__init__(msg)
        self.code = code if code in BACKUP_ERRORS else "failed"


_id_token = [0.0, ""]
_id_token_lock = threading.Lock()


def backup_id_token():
    """An ID token for this function's own service account, for the backup function only."""
    with _id_token_lock:
        if time.time() - _id_token[0] > 1800:
            r = requests.get(METADATA_IDENTITY, params={"audience": BACKUP_URL},
                             headers={"Metadata-Flavor": "Google"}, timeout=5)
            r.raise_for_status()
            _id_token[:] = [time.time(), r.text.strip()]
        return _id_token[1]


def call_backup(action, timeout=30, **args):
    """Ask the backup function. Returns its answer (a dict with ok true) or raises BackupError."""
    if not BACKUP_URL:
        raise BackupError("backups are not configured")
    try:
        r = requests.post(BACKUP_URL, json={"action": action, **args}, timeout=(5, timeout),
                          headers={"Authorization": f"Bearer {backup_id_token()}"})
        data = r.json() if r.status_code == 200 else None
    except (requests.RequestException, ValueError) as exc:
        raise BackupError(f"backup {action}: {exc}") from exc
    if not isinstance(data, dict):
        raise BackupError(f"backup {action}: HTTP {r.status_code}")
    if data.get("ok") is not True:
        raise BackupError(f"backup {action}: {str(data.get('error'))[:40]}", data.get("error"))
    return data


def kick_backup():
    """Best effort: have the backup function run its checks now, without waiting for the answer.
    (Cloud Scheduler runs the same checks every few minutes anyway.)"""
    if not BACKUP_URL:
        return
    try:
        call_backup("tick", timeout=1.5)
    except BackupError:
        pass


def pre_backup(reason, strict=False):
    """The automatic backup before a world switch or delete. Returns a note for the owner.

    The backup function skips it if nothing changed since the last backup. With
    strict, a failure raises BackupError (so nothing is deleted without one).
    """
    if not BACKUP_URL:
        return ""
    try:
        res = call_backup("snapshot", timeout=PRE_BACKUP_TIMEOUT, reason=reason)
    except BackupError as exc:
        if strict:
            raise
        print(f"backup ({reason}): {exc}")
        return " (The backup before it failed; see the mc-backup logs.)"
    _backup_cache[0] = 0.0
    return "" if res.get("skipped") is True else " A backup was taken first."


def _clean_backup_list(data):
    """Re-validate the backup function's list before any of it reaches the browser."""
    out = []
    items = data.get("backups") if isinstance(data.get("backups"), list) else []
    for b in items[:backups.MAX_BACKUPS + 100]:
        if not (isinstance(b, dict) and isinstance(b.get("name"), str) and backups.SNAP_RE.fullmatch(b["name"])
                and b.get("reason") in backups.REASONS):
            continue
        w = b.get("world")
        out.append({"name": b["name"], "at": _int(b.get("at")) or 0, "reason": b["reason"],
                    "world": w if isinstance(w, str) and NAME_RE.fullmatch(w) else None,
                    "mb": _int(b.get("mb")), "live": b.get("live") is True, "ready": b.get("ready") is True})
    r = data.get("restore") if isinstance(data.get("restore"), dict) else {}
    restore = None
    if r.get("state") in backups.RESTORE_STATES and isinstance(r.get("from"), str) \
            and backups.SNAP_RE.fullmatch(r["from"]):
        restore = {"state": r["state"], "from": r["from"], "at": _int(r.get("at")) or 0}
    return {"backups": sorted(out, key=lambda b: b["at"], reverse=True), "restore": restore}


BACKUP_CACHE_SECONDS = 15
_backup_cache = [0.0, None]
_backup_cache_lock = threading.Lock()


def _backup_fail(exc):
    print(f"backup: {exc}")
    return (409 if exc.code != "failed" else 502), {"error": BACKUP_ERRORS[exc.code]}


def backups_list(role):
    no = denied(role, "backup.list", "see the backups")
    if no:
        return no
    with _backup_cache_lock:
        if _backup_cache[1] is None or time.time() - _backup_cache[0] >= BACKUP_CACHE_SECONDS:
            try:
                _backup_cache[:] = [time.time(), _clean_backup_list(call_backup("list", timeout=20))]
            except BackupError as exc:
                return _backup_fail(exc)
        return 200, dict(_backup_cache[1])  # a copy: page() adds to what it sends


def backup_now(role, body):
    no = denied(role, "backup.now", "take a backup")
    if no:
        return no
    try:
        res = call_backup("snapshot", reason="manual")
    except BackupError as exc:
        return _backup_fail(exc)
    _backup_cache[0] = 0.0
    name = res.get("name")
    ok = isinstance(name, str) and backups.SNAP_RE.fullmatch(name)
    return 200, {"message": "Backup started" + (f": {name}." if ok else ".") + " It appears in the list in a moment."}


def backup_restore(role, body):
    no = denied(role, "backup.restore", "restore a backup")
    if no:
        return no
    name = body.get("name")
    if not isinstance(name, str) or not backups.SNAP_RE.fullmatch(name):
        return _bad("Pick a backup from the list.")
    with _action_lock:
        inst = get_instance()
        cfg, _ = load_config(inst)
        if body.get("confirm") != cfg["world"]:
            return _bad("Type the current world's name exactly to confirm.")
        try:
            if cfg["delete"]:
                # Pending deletions would remove those worlds again from the restored disk.
                save_config(inst, dict(cfg, delete=[]))
            # From here on nobody can start the VM (see restore_in_progress): labelled BEFORE
            # the restore is asked for, so there is no moment when a start could slip in.
            set_labels(inst, dict(inst.get("labels") or {}, **{RESTORE_LABEL: str(int(time.time()))}))
            call_backup("restore", name=name)
        except BackupError as exc:
            # Not started (or unknown): the label stays, and the next start attempt checks with
            # the backup function and removes it if no restore is pending.
            return _backup_fail(exc)
    _backup_cache[0] = 0.0
    kick_backup()
    return 200, {"message": "Restoring. The server is stopped, the current disk is backed up first, then the "
                            "world disk is replaced. This takes a few minutes; then press Start."}


def sign_blob(payload):
    """RSA-SHA256 signature by this function's own service account (IAM signBlob; no key file anywhere)."""
    r = _api("POST", f"https://iamcredentials.googleapis.com/v1/projects/-/serviceAccounts/{PAGE_SA}:signBlob",
             json={"payload": base64.b64encode(payload).decode()})
    return base64.b64decode(r["signedBlob"])


def parse_export(raw):
    """The page's own record of the last .zip request (metadata mc-export), re-validated."""
    try:
        e = json.loads(raw) if raw else None
    except ValueError:
        return None
    if not isinstance(e, dict) or e.get("v") != 1:
        return None
    if not (isinstance(e.get("id"), str) and backups.EXPORT_ID_RE.fullmatch(e["id"])
            and isinstance(e.get("object"), str) and backups.OBJECT_RE.fullmatch(e["object"])
            and valid_world_name(e.get("world")) and _int(e.get("at")) is not None):
        return None
    return {"id": e["id"], "object": e["object"], "world": e["world"], "at": e["at"]}


def export_start(role, body):
    no = denied(role, "backup.export", "download the world")
    if no:
        return no
    if not (EXPORT_BUCKET and PAGE_SA):
        return _bad("World downloads aren't set up.", 409)
    with _action_lock:
        inst = get_instance()
        gs = guest_state() if inst.get("status") == "RUNNING" else None
        fresh = bool(gs and time.time() - gs["at"] < STATE_FRESH
                     and gs["at"] >= _parse_ts(inst.get("lastStartTimestamp")))
        if not fresh or not gs["world"]:
            return _bad("Start the server first (and wait until it's ready): the world is zipped on the server.", 409)
        last = parse_export(metadata_items(inst).get(EXPORT_KEY))
        if last and gs["export"] and gs["export"]["id"] == last["id"] and gs["export"]["state"] in ("zipping", "uploading"):
            return _bad("A download is already being prepared.", 409)
        now = int(time.time())
        export_id = secrets.token_hex(8)
        obj = backups.export_object(gs["world"], export_id, now)
        limit = f"0,{EXPORT_MAX_BYTES}"
        url = backups.signed_url(sign_blob, PAGE_SA, EXPORT_BUCKET, obj, "PUT", EXPORT_PUT_SECONDS, now,
                                 headers={"x-goog-content-length-range": limit})
        set_metadata_key(inst, EXPORT_KEY, json.dumps(
            {"v": 1, "id": export_id, "world": gs["world"], "object": obj, "at": now, "url": url,
             "max_bytes": EXPORT_MAX_BYTES}, separators=(",", ":"), sort_keys=True))
    return 200, {"message": f"Zipping {gs['world']} on the server. The download starts when it's ready.",
                 "export": {"id": export_id, "state": "zipping"}}


def export_download(role, body):
    no = denied(role, "backup.export", "download the world")
    if no:
        return no
    inst = get_instance()
    exp = parse_export(metadata_items(inst).get(EXPORT_KEY))
    if not exp or body.get("id") != exp["id"] or time.time() - exp["at"] > EXPORT_MAX_AGE:
        return _bad("That download has expired. Start a new one.", 404)
    try:  # is the .zip there yet? (also: zips are deleted after 24 hours)
        _api("GET", f"https://storage.googleapis.com/storage/v1/b/{EXPORT_BUCKET}/o/"
                    + quote(exp["object"], safe=""))
    except NotFound:
        return _bad("The .zip isn't there (not uploaded yet, or deleted after 24 hours).", 404)
    name = exp["object"].rsplit("/", 1)[-1]
    url = backups.signed_url(sign_blob, PAGE_SA, EXPORT_BUCKET, exp["object"], "GET", EXPORT_GET_SECONDS, time.time(),
                             query={"response-content-disposition": f'attachment; filename="{name}"'})
    try:  # the upload link has done its job: take it out of the VM's metadata
        if '"url"' in (metadata_items(inst).get(EXPORT_KEY) or ""):
            with _action_lock:
                set_metadata_key(inst, EXPORT_KEY, json.dumps(dict(exp, v=1), separators=(",", ":"), sort_keys=True))
    except ComputeError as exc:
        print(f"export: upload link not removed: {exc}")
    return 200, {"url": url, "name": name, "minutes": EXPORT_GET_SECONDS // 60}


# --------------------------------------------------------------------------
# Web map (BlueMap)
# --------------------------------------------------------------------------
# The VM renders the map and uploads it to a private bucket (scripts/mc-agent.py).
# This function serves it under /map/, so it works while the VM is off.
#
# * The viewer's code (functions/map/, vendored from the pinned BlueMap release)
#   comes from this function's own source. The bucket is written by the VM and
#   is treated like everything else the VM says: only expected object names are
#   read, they are sent with fixed content types (JSON, PNG, binary; never
#   script, style or HTML), each map's settings are rebuilt from validated
#   numbers, and marker/player files are never read at all.
# * BlueMap's loaders can't send the X-Key header, so /map/ uses a cookie
#   instead: POST /api/map/session (with X-Key) returns a signed, expiring
#   session cookie limited to Path=/map. It is HttpOnly, Secure and
#   SameSite=Strict, holds no key, and only ever unlocks GET /map/*.

MAP_BUCKET = os.environ.get("MAP_BUCKET", "")
if not re.fullmatch(r"[a-z0-9][a-z0-9_-]{1,61}[a-z0-9]", MAP_BUCKET):
    MAP_BUCKET = ""
GCS_OBJECTS = f"https://storage.googleapis.com/storage/v1/b/{MAP_BUCKET}/o"
MAP_COOKIE = "__Secure-mc-map"
MAP_SESSION_SECONDS = 12 * 3600
MAX_MAP_OBJECT = 24 * 1024 * 1024   # Cloud Run caps a response at 32 MB
MAX_MAPS = 3 * MAX_WORLDS
MAP_INDEX_SECONDS = 60

# Map ids are written by the agent: the world's name, plus a suffix for the
# nether and the end ("_" can't appear in a world name).
MAP_ID_RE = re.compile(r"^([a-z0-9][a-z0-9-]{1,31})(_nether|_end)?\Z")
MAP_LABELS = {None: "", "_nether": " (Nether)", "_end": " (The End)"}
MAP_ORDER = {None: 0, "_nether": 1, "_end": 2}
_TILE = r"x-?[0-9](?:/[0-9]){0,8}/z-?[0-9](?:/[0-9]){0,8}"
MAP_DATA_RE = re.compile(
    r"^maps/([a-z0-9][a-z0-9-]{1,31}(?:_nether|_end)?)/"
    r"(settings\.json|textures\.json|live/markers\.json|live/players\.json"
    r"|tiles/0/" + _TILE + r"\.prbm|tiles/[1-9]/" + _TILE + r"\.png)\Z")
SESSION_RE = re.compile(r"^v1\.(o|f)\.([0-9]{10})\.([a-z0-9][a-z0-9-]{1,31})\.([0-9a-f]{64})\Z")

MAP_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "map")
MAP_APP_TYPES = {
    ".js": "text/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".png": "image/png",
    ".svg": "image/svg+xml",
    ".ttf": "font/ttf",
    ".conf": "text/plain; charset=utf-8",
}


def _load_map_app():
    """The vendored viewer (assets/ and lang/), read once at import: exact-path lookups only."""
    files = {}
    for sub in ("assets", "lang"):
        for root, _, names in os.walk(os.path.join(MAP_DIR, sub)):
            for n in names:
                ext = os.path.splitext(n)[1].lower()
                if ext in MAP_APP_TYPES:
                    full = os.path.join(root, n)
                    with open(full, "rb") as f:
                        files[os.path.relpath(full, MAP_DIR).replace(os.sep, "/")] = (f.read(), MAP_APP_TYPES[ext])
    for n in ("shell.js", "shell.css"):  # ours: see the comments in each
        with open(os.path.join(MAP_DIR, n), "rb") as f:
            files[n] = (f.read(), MAP_APP_TYPES[os.path.splitext(n)[1]])
    return files


MAP_APP = _load_map_app()
with open(os.path.join(MAP_DIR, "index.html"), "rb") as _f:
    MAP_HTML = _f.read()
with open(os.path.join(MAP_DIR, "VERSION")) as _f:
    MAP_APP_VERSION = _f.read().strip()


# ---- map session (cookie) -----------------------------------------------------

def _session_mac(kind, body):
    # Keyed with the token behind that kind of session: rotating a key ends its sessions.
    token = OWNER_TOKEN if kind == "o" else START_TOKEN
    key = hmac.new(token.encode(), b"mc-map-session-v1", hashlib.sha256).digest()
    return hmac.new(key, body.encode(), hashlib.sha256).hexdigest()


def make_session(role, world):
    """A signed session: its kind, until when, and the world that was current.

    The kind is "o" (every world's map) for whoever may("map.all"), which
    PERMS gives the owner: the owner key and a Google sign-in, as decided by
    caller_role(). Everyone else, the owner key alone and moderators included,
    gets "f": the map of the world that is current.
    """
    kind = "o" if may(role, "map.all") else "f"
    body = f"v1.{kind}.{int(time.time()) + MAP_SESSION_SECONDS}.{world}"
    return f"{body}.{_session_mac(kind, body)}"


def read_session(value):
    """(kind, world) for a valid, unexpired session cookie; else None."""
    if not isinstance(value, str) or not 0 < len(value) <= 160:
        return None
    m = SESSION_RE.fullmatch(value)
    if not m:
        return None
    kind = m.group(1)
    if not (OWNER_TOKEN and SIGNIN_READY if kind == "o" else START_TOKEN):
        return None
    if not hmac.compare_digest(_session_mac(kind, value.rsplit(".", 1)[0]), m.group(4)):
        return None
    if int(m.group(2)) <= time.time():
        return None
    return kind, m.group(3)


def map_allowed(sess, map_id):
    """An "o" session sees every world's map. The others see the map of the world that was
    current, or all of them if friends may switch worlds."""
    m = MAP_ID_RE.fullmatch(map_id)
    if not m:
        return False
    kind, world = sess
    return kind == "o" or FRIENDS_CAN_SWITCH or m.group(1) == world


# ---- the bucket -----------------------------------------------------------------

def gcs_read(name):
    """One object's bytes, exactly as stored. NotFound if the bucket doesn't have it."""
    url = f"{GCS_OBJECTS}/{quote(name, safe='')}?alt=media"
    resp = _authed().request("GET", url, timeout=20, stream=True, headers={"Accept-Encoding": "identity"})
    try:
        if resp.status_code == 404:
            raise NotFound("map object: HTTP 404")
        if resp.status_code >= 400:
            raise ComputeError(f"map object: HTTP {resp.status_code}")
        length = resp.headers.get("Content-Length", "")
        if length.isdigit() and int(length) > MAX_MAP_OBJECT:
            raise ComputeError("map object: too large")
        body = resp.raw.read(MAX_MAP_OBJECT + 1, decode_content=False)
        if len(body) > MAX_MAP_OBJECT:
            raise ComputeError("map object: too large")
        return body
    finally:
        resp.close()


_map_index = [0.0, {}]
_map_index_lock = threading.Lock()


def _read_map_index():
    """{map id: when it was last uploaded} for every map in the bucket."""
    out, page = {}, None
    for _ in range(5):
        params = {"matchGlob": "maps/*/settings.json", "maxResults": "500",
                  "fields": "items(name,updated),nextPageToken"}
        if page:
            params["pageToken"] = page
        j = _api("GET", GCS_OBJECTS, timeout=6, params=params)
        for it in j.get("items") or []:
            name = it.get("name") if isinstance(it, dict) else None
            m = re.fullmatch(r"maps/([a-z0-9_-]{1,40})/settings\.json", name) if isinstance(name, str) else None
            if m and MAP_ID_RE.fullmatch(m.group(1)) and len(out) < MAX_MAPS:
                out[m.group(1)] = int(_parse_ts(it.get("updated")))
        page = j.get("nextPageToken")
        if not isinstance(page, str) or not page:
            break
    return out


def map_index():
    """Cached for a minute: every open page asks through /api/status.

    The map must never get in the start page's way. One caller at a time
    refreshes the list, without holding the lock while Cloud Storage answers
    (the others use the last list meanwhile), and whatever goes wrong there
    (an error status, a timeout, a dropped connection, a reply that isn't
    JSON) only means the last list is kept for another minute.
    """
    if not MAP_BUCKET:
        return {}
    with _map_index_lock:
        if time.time() - _map_index[0] < MAP_INDEX_SECONDS:
            return _map_index[1]
        _map_index[0] = time.time()  # this caller refreshes; nobody else for a minute
    try:
        fresh = _read_map_index()
    except Exception as exc:  # noqa: BLE001 - see above
        print(f"map index: {type(exc).__name__}: {exc}")
        return _map_index[1]
    _map_index[1] = fresh
    return fresh


# ---- what the viewer is told ------------------------------------------------------

def _num(v, lo, hi):
    return isinstance(v, (int, float)) and not isinstance(v, bool) and lo <= v <= hi


def _vec(v, n, lo, hi, whole=False):
    return (isinstance(v, list) and len(v) == n and all(_num(x, lo, hi) for x in v)
            and (not whole or all(isinstance(x, int) for x in v)))


def clean_map_settings(raw, map_id):
    """A map's settings.json, rebuilt from validated numbers. The name is ours, not the VM's."""
    m = MAP_ID_RE.fullmatch(map_id)
    try:
        s = json.loads(raw)
    except ValueError:
        return None
    if not m or not isinstance(s, dict):
        return None
    hi, lo = s.get("hires"), s.get("lowres")
    if not isinstance(hi, dict) or not isinstance(lo, dict):
        return None
    ok = (_vec(hi.get("tileSize"), 2, 1, 1024, True) and _vec(hi.get("scale"), 2, 0.001, 1000)
          and _vec(hi.get("translate"), 2, -1e6, 1e6)
          and _vec(lo.get("tileSize"), 2, 1, 4096, True)
          and _int(lo.get("lodFactor"), 1, 100) and _int(lo.get("lodCount"), 1, 9)
          and _vec(s.get("startPos"), 2, -3e7, 3e7)
          and _vec(s.get("skyColor"), 4, 0, 1) and _vec(s.get("voidColor"), 4, 0, 1)
          and _num(s.get("ambientLight"), 0, 1) and _num(s.get("skyLight"), 0, 1)
          and all(isinstance(s.get(k), bool) for k in ("perspectiveView", "flatView", "freeFlightView")))
    if not ok:
        return None
    return {
        "name": m.group(1) + MAP_LABELS[m.group(2)],
        "sorting": MAP_ORDER[m.group(2)],
        "hires": {k: hi[k] for k in ("tileSize", "scale", "translate")},
        "lowres": {k: lo[k] for k in ("tileSize", "lodFactor", "lodCount")},
        **{k: s[k] for k in ("startPos", "skyColor", "voidColor", "ambientLight", "skyLight",
                             "perspectiveView", "flatView", "freeFlightView")},
    }


def viewer_settings(sess):
    """BlueMap's root settings.json: fixed options and the maps this session may open."""
    _, world = sess
    ids = [i for i in map_index() if map_allowed(sess, i)]
    # The world that was current when the map was opened comes first (BlueMap opens the first map).
    ids.sort(key=lambda i: (MAP_ID_RE.fullmatch(i).group(1) != world, i))
    return {
        "version": MAP_APP_VERSION, "useCookies": True, "defaultToFlatView": False, "resolutionDefault": 1,
        "minZoomDistance": 5, "maxZoomDistance": 100000,
        "hiresSliderMax": 500, "hiresSliderDefault": 100, "hiresSliderMin": 0,
        "lowresSliderMax": 7000, "lowresSliderDefault": 2000, "lowresSliderMin": 500,
        "mapDataRoot": "maps", "liveDataRoot": "maps", "clientDecompression": False,
        "maps": ids, "scripts": [], "styles": [],
    }


def map_status(cfg, role):
    """For /api/status: is there a map of the current world, and how old is it?"""
    if not MAP_BUCKET:
        return None
    index = map_index()
    return {"updated": index.get(cfg["world"])}


def map_session(role):
    if not MAP_BUCKET:
        return _bad("The map is turned off.", 404)
    no = denied(role, "map", "open the map")
    if no:
        return no
    cfg, _ = load_config(get_instance())
    # page() turns this into the session cookie; `world` is the current world, which both roles already see.
    return 200, {"ok": True, "seconds": MAP_SESSION_SECONDS, "world": cfg["world"]}


# Map data is private to the session and changes only when the VM uploads.
MAP_DATA_CACHE = "private, max-age=120"
MAP_APP_CACHE = "private, max-age=86400"
# Everything under /map/ gets the strictest policy: this origin only, whether or
# not owner sign-in has added Google's sources to the start page's own policy.
MAP_CSP = ("default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' data:; font-src 'self'; "
           "connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'")


def _map_reply(body, ctype, cache="no-store", code=200, **extra):
    return body, code, {**SECURITY_HEADERS, "Content-Security-Policy": MAP_CSP, "Content-Type": ctype,
                        "Cache-Control": cache, **extra}


# One map tab asks for up to 16 tiles at once, and each is a Cloud Storage read.
# The page has room for PAGE_CONCURRENCY requests (page.tf); the map may use at
# most MAP_MAX_READS of them, so status polls and Start always get through. Past
# that a tile is refused at once (503) rather than queued.
MAP_MAX_READS = 18
_map_reads = threading.BoundedSemaphore(MAP_MAX_READS)


def serve_map(request):
    """GET /map/...: the viewer and its data, for a valid map session only. Never raises:
    a problem with the map is an error for that one map request, not for the page."""
    try:
        return _serve_map(request)
    except Exception as exc:  # noqa: BLE001 - see above
        print(f"map: {type(exc).__name__}: {exc}")
        return _json(502, {"error": "The map isn't available right now."})


def _serve_map(request):
    sess = read_session(request.cookies.get(MAP_COOKIE)) if MAP_BUCKET else None
    path = request.path
    # No session, or anything that isn't an expected path: the same 404 as everywhere else.
    if sess is None or request.method != "GET" or not path.startswith("/map"):
        return _json(404, {"error": "Not found."})
    if path == "/map":  # BlueMap's relative URLs need the trailing slash
        return _map_reply(b"", "text/plain; charset=utf-8", code=308, Location="/map/")
    rel = path[len("/map/"):]
    if rel == "":
        return _map_reply(MAP_HTML, "text/html; charset=utf-8")
    if rel in MAP_APP:
        body, ctype = MAP_APP[rel]
        return _map_reply(body, ctype, MAP_APP_CACHE)
    if rel == "settings.json":
        return _map_reply(json.dumps(viewer_settings(sess)), "application/json")
    m = MAP_DATA_RE.fullmatch(rel)
    if not m or not map_allowed(sess, m.group(1)):
        return _json(404, {"error": "Not found."})
    map_id, what = m.group(1), m.group(2)
    if what.startswith("live/"):
        # Markers and players would be VM-written HTML and names: always empty.
        return _map_reply(b"{}", "application/json", MAP_DATA_CACHE)
    if not _map_reads.acquire(blocking=False):
        out, code, headers = _json(503, {"error": "The map is busy. Try again in a moment."})
        return out, code, {**headers, "Retry-After": "2"}
    try:
        if what == "settings.json":
            settings = clean_map_settings(gcs_read(f"maps/{map_id}/settings.json"), map_id)
            if settings is None:
                return _json(404, {"error": "Not found."})
            return _map_reply(json.dumps(settings), "application/json")
        if what == "textures.json":
            return _map_reply(gcs_read(f"maps/{map_id}/textures.json.gz"), "application/json", MAP_DATA_CACHE,
                              **{"Content-Encoding": "gzip"})
        if what.endswith(".prbm"):
            return _map_reply(gcs_read(f"maps/{map_id}/{what}.gz"), "application/octet-stream", MAP_DATA_CACHE,
                              **{"Content-Encoding": "gzip"})
        return _map_reply(gcs_read(f"maps/{map_id}/{what}"), "image/png", MAP_DATA_CACHE)
    except NotFound:
        # Most of the world has no tile; BlueMap's own server answers 204 for those too.
        if what.startswith("tiles/"):
            return _map_reply(b"", "application/octet-stream", MAP_DATA_CACHE, code=204)
        return _json(404, {"error": "Not found."})
    finally:
        _map_reads.release()


# ---- HTTP plumbing -----------------------------------------------------------

STATIC_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static")
STATIC_TYPES = {
    ".js": "text/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".png": "image/png",
    ".svg": "image/svg+xml",
    ".ttf": "font/ttf",
    ".txt": "text/plain; charset=utf-8",
    ".md": "text/plain; charset=utf-8",
}


def _load_static():
    """Every servable file, read once at import: exact-path lookups, no filesystem access per request."""
    files = {}
    for root, _, names in os.walk(STATIC_DIR):
        for n in names:
            ext = os.path.splitext(n)[1].lower()
            if ext not in STATIC_TYPES:
                continue
            full = os.path.join(root, n)
            rel = os.path.relpath(full, STATIC_DIR).replace(os.sep, "/")
            with open(full, "rb") as f:
                files["/static/" + rel] = (f.read(), STATIC_TYPES[ext])
    return files


STATIC = _load_static()
with open(os.path.join(STATIC_DIR, "index.html"), "rb") as _f:
    INDEX_HTML = _f.read()

# Same-origin only. 'data:' images: the page draws its fallback textures on a
# canvas and uses them as CSS backgrounds.
# With owner sign-in configured, exactly the four sources Google documents for
# Google Identity Services are added (its script, button frame, style sheet
# and endpoints); still no inline script or style, and nothing else. (Google's
# script tries two inline styles for a placeholder button. They stay blocked:
# app.css hides the placeholder, and the real button is Google's own frame.)
_GSI = "https://accounts.google.com/gsi/"
CSP = ("default-src 'none'; script-src 'self'{script}; style-src 'self'{style}; img-src 'self' data:; "
       "font-src 'self'; connect-src 'self'{gsi}; {frame}base-uri 'none'; form-action 'none'; "
       "frame-ancestors 'none'").format(
    script=f" {_GSI}client" if SIGNIN_READY else "", style=f" {_GSI}style" if SIGNIN_READY else "",
    gsi=f" {_GSI}" if SIGNIN_READY else "", frame=f"frame-src {_GSI}; " if SIGNIN_READY else "")
SECURITY_HEADERS = {
    "Cache-Control": "no-store",
    "Referrer-Policy": "no-referrer",
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Cross-Origin-Resource-Policy": "same-origin",
    "Content-Security-Policy": CSP,
}
# The page itself, when sign-in is on. Google's button needs to see which site
# it is on (origin only: never the path, and the key is in the fragment, which
# is never part of a referrer) and its pop-up must be able to answer the page.
INDEX_HEADERS = {**SECURITY_HEADERS, "Content-Type": "text/html; charset=utf-8"}
if SIGNIN_READY:
    INDEX_HEADERS.update({"Referrer-Policy": "strict-origin-when-cross-origin",
                          "Cross-Origin-Opener-Policy": "same-origin-allow-popups"})
MAX_BODY = 4096


def _json(code, body):
    return json.dumps(body), code, {**SECURITY_HEADERS, "Content-Type": "application/json"}


def _body(request):
    if (request.content_length or 0) > MAX_BODY:
        return None
    raw = request.get_data(cache=False)[:MAX_BODY + 1]
    if len(raw) > MAX_BODY:
        return None
    try:
        data = json.loads(raw or b"{}")
    except ValueError:
        return None
    return data if isinstance(data, dict) else None


ACTIONS = {
    "/api/world/switch": world_switch,
    "/api/world/create": world_create,
    "/api/world/delete": world_delete,
    "/api/players": players_change,
    "/api/backups/now": backup_now,
    "/api/backups/restore": backup_restore,
    "/api/backups/export": export_start,
    "/api/backups/download": export_download,
}
ROUTES = ({("GET", "/api/status"), ("GET", "/api/logs"), ("GET", "/api/backups"),
           ("POST", "/api/start"), ("POST", "/api/stop"), ("POST", "/api/skin"),
           ("POST", "/api/map/session")}
          | {("POST", p) for p in ACTIONS})


def client_ip(request):
    """The caller's address, for rate limiting. Google's front end appends the address it saw to
    X-Forwarded-For, so only the LAST entry can be trusted; everything before it is caller-supplied.

    This holds for the direct run.app address. If the page is ever put behind an external load
    balancer, the last entry becomes the balancer's address and this must count back one more hop."""
    last = (request.headers.get("X-Forwarded-For") or "").rsplit(",", 1)[-1].strip()
    return last or getattr(request, "remote_addr", None) or "?"


def skin_response(request):
    """POST /api/skin {"name": ...}: that player's skin as a PNG, for the page's character.

    Reached only with a valid page key (friend or owner), as decided by caller_role() in page().
    The name travels in the body, never in the URL, so it stays out of request logs. It answers for any real account, not just players on
    the allowlist, so an answer says nothing about who is on the list. skin.py does the rest:
    rate limits, fixed upstream hosts, strict image checks, one identical response for every miss.
    """
    body = _body(request)
    if body is None:
        return _json(400, {"error": "Bad request."})
    status, headers, png = skin.handle_skin(body.get("name"), client_ip(request), None)
    return png, status, {**SECURITY_HEADERS, **headers}


@functions_framework.http
def page(request):
    path = request.path.rstrip("/") or "/"
    if request.method == "GET" and path == "/":
        return INDEX_HTML, 200, dict(INDEX_HEADERS)
    if request.method == "GET" and path in STATIC:
        body, ctype = STATIC[path]
        # Public, token-free assets; short cache so a deploy shows up quickly.
        return body, 200, {**SECURITY_HEADERS, "Content-Type": ctype, "Cache-Control": "public, max-age=3600"}

    if request.path == "/map" or request.path.startswith("/map/"):
        return serve_map(request)  # its own check: a map session cookie, not the key

    # Unknown route, or no/wrong key: the same 404, so nothing is revealed.
    # (The route is checked first: nothing but a real route reads any header.)
    if (request.method, path) not in ROUTES:
        return _json(404, {"error": "Not found."})
    role, signin = caller_role(request)
    if role is None:
        return _json(404, {"error": "Not found."})
    if path == "/api/skin":  # any valid key (friend or owner); answers with an image, not JSON
        return skin_response(request)

    code, out = _dispatch(request, path, role)
    if signin is not None:
        # Lets the page offer (or re-offer) Google sign-in: always on the owner
        # link, and on the friend link only while there are moderators. The
        # client ID is public.
        out["signin"] = {**signin, "client_id": GOOGLE_CLIENT_ID if SIGNIN_READY else None}
    reply = _json(code, out)
    if path == "/api/map/session" and code == 200:
        reply[2]["Set-Cookie"] = (f"{MAP_COOKIE}={make_session(role, out['world'])}; Max-Age={MAP_SESSION_SECONDS}; "
                                  "Path=/map; Secure; HttpOnly; SameSite=Strict")
    return reply


def _dispatch(request, path, role):
    try:
        if path == "/api/status":
            return 200, describe(get_instance(), role, dns=True)
        if path == "/api/logs":
            return logs_view(role)
        if path == "/api/backups":
            return backups_list(role)
        if path == "/api/start":
            return denied(role, "start", "start the server") or start_vm(role)
        if path == "/api/stop":
            return denied(role, "stop", "stop the server") or stop_vm(role)
        if path == "/api/map/session":
            return map_session(role)
        body = _body(request)
        if body is None:
            return 400, {"error": "Bad request."}
        return ACTIONS[path](role, body)
    except OpTimeout as exc:
        log_event("error", f"operation timeout: {exc}")
        return 504, {"error": "Google Cloud is still working on it. Refresh in a minute."}
    except ComputeError as exc:
        log_event("error", f"compute error: {exc}")
        return 502, {"error": "Google Cloud refused the request; check the function logs."}


# --------------------------------------------------------------------------
# Budget kill switch
# --------------------------------------------------------------------------

REGION = os.environ.get("REGION", "")
PAGE_SERVICE = os.environ.get("PAGE_SERVICE", "")
PUBLIC_MEMBER = "allUsers"
INVOKER_ROLE = "roles/run.invoker"


def set_page_public(public):
    """Add or remove the page's public invoker binding. Returns True if changed.

    With it removed, Cloud Run rejects anonymous requests at its front end, so
    they no longer reach (or bill) the container.
    """
    if not (REGION and PAGE_SERVICE):
        return False
    url = f"https://run.googleapis.com/v2/projects/{PROJECT}/locations/{REGION}/services/{PAGE_SERVICE}"
    policy = _api("GET", f"{url}:getIamPolicy")
    bindings = policy.setdefault("bindings", [])
    binding = next((b for b in bindings if b.get("role") == INVOKER_ROLE and not b.get("condition")), None)
    members = set(binding.get("members", [])) if binding else set()
    if (PUBLIC_MEMBER in members) == public:
        return False
    if public:
        members.add(PUBLIC_MEMBER)
    else:
        members.discard(PUBLIC_MEMBER)
    if binding is None:
        binding = {"role": INVOKER_ROLE}
        bindings.append(binding)
    binding["members"] = sorted(members)
    policy["bindings"] = [b for b in bindings if b.get("members")]
    _api("POST", f"{url}:setIamPolicy", json={"policy": policy})
    return True


def budget_labels(labels, cost, over, now):
    """Labels after a notification: the latest spend (for the owner's budget panel) and the lock."""
    out = {k: v for k, v in labels.items() if k != LOCK_LABEL}
    out[SPEND_LABEL] = str(max(0, int(round(cost * 100))))
    out[SPEND_AT_LABEL] = str(int(now))
    if over:
        out[LOCK_LABEL] = "true"
    return out


@functions_framework.cloud_event
def budget_stop(cloud_event):
    """Handle a billing budget notification (sent several times a day)."""
    raw = base64.b64decode(cloud_event.data["message"]["data"])
    note = json.loads(raw)
    cost = float(note.get("costAmount", 0))
    budget = float(note.get("budgetAmount", 0))
    print(f"budget notification: cost {cost} of {budget} {note.get('currencyCode', '')}")
    if budget <= 0:
        return

    failures = []
    try:
        inst = get_instance()
    except Exception as exc:  # noqa: BLE001 - still try the other steps
        failures.append("read VM")
        print(f"budget step 'read VM' failed: {exc}")
        inst = {}  # stop() then requests a stop anyway; the label step will fail and be logged
    labels = dict(inst.get("labels") or {})
    over = cost >= budget

    def step(name, fn):
        # One failing step must not skip the rest (there are no retries).
        try:
            fn()
        except Exception as exc:  # noqa: BLE001 - log and continue
            failures.append(name)
            print(f"budget step '{name}' failed: {exc}")

    def relabel():
        new = budget_labels(labels, cost, over, time.time())
        set_labels(inst, new)
        if (labels.get(LOCK_LABEL) == "true") != over:
            print("budget reached: VM locked" if over else "under budget: VM lock cleared")

    def reopen():
        if set_page_public(True):
            print("under budget: start page reopened")

    def stop():
        if inst.get("status") not in ("TERMINATED", "STOPPING"):
            _api("POST", f"{INSTANCE_URL}/stop")
            print("budget reached: VM stop requested")

    def close():
        if set_page_public(False):
            print("budget reached: start page closed to everyone")

    if not over:
        # Under budget again: a new month started, or the budget was raised.
        step("labels", relabel)
        step("reopen page", reopen)
    else:
        # Most important first: stop the VM, then close the page (caps what
        # anonymous traffic can cost), then label the lock and spend.
        step("stop VM", stop)
        step("close page", close)
        step("labels", relabel)

    if failures:
        # Surface it as an error in the logs; the next notification retries.
        raise RuntimeError(f"budget_stop: failed steps: {', '.join(failures)}")


# --------------------------------------------------------------------------
# Backup function
# --------------------------------------------------------------------------
# One IAM-authenticated HTTP function with its own service account (backup.tf).
# Cloud Scheduler posts {"action": "tick"} every few minutes; the page posts
# "list", "snapshot" and "restore" for the owner. Rules live in backups.py.
#
# tick, while the VM runs: read the agent's change marker (guest attribute
#   mc/backup), remember it as a label on the world disk (guest attributes
#   vanish at shutdown), and snapshot if the world changed and the last backup
#   is at least BACKUP_INTERVAL old, or an operator typed !backup.
# tick, while the VM is off: one exact "shutdown" snapshot if anything changed
#   since the last one taken while off. Then prune by the retention rules.
# restore: recorded as labels on the chosen snapshot, then carried out step by
#   step by ticks (so a timeout or crash resumes): stop the VM, snapshot the
#   current disk, and only once that snapshot is READY detach and delete the
#   disk, recreate it under the same name from the chosen snapshot, and attach it.

DISK = os.environ.get("DISK", "")
DISK_TYPE = os.environ.get("DISK_TYPE", "pd-balanced")
DISK_GB = int(os.environ.get("DISK_GB", "20"))
DISK_URL = f"{ZONE_URL}/disks/{DISK}"
DISK_SUFFIX = f"/zones/{ZONE}/disks/{DISK}"
SNAPSHOTS_URL = f"https://compute.googleapis.com/compute/v1/projects/{PROJECT}/global/snapshots"
BACKUP_INTERVAL = int(os.environ.get("BACKUP_INTERVAL_MINUTES", "60")) * 60
KEEP_HOURS = int(os.environ.get("BACKUP_KEEP_HOURS", "48"))
KEEP_DAYS = int(os.environ.get("BACKUP_KEEP_DAYS", "14"))
KEEP_WEEKS = int(os.environ.get("BACKUP_KEEP_WEEKS", "8"))
CHAT_COOLDOWN = 600
MANUAL_COOLDOWN = 60
RESTORE_GIVE_UP = 2 * 3600  # a restore that hasn't touched the disk by then is dropped
TICK_BUDGET = 420           # seconds a tick may spend advancing a restore
SNAPSHOT_FIELDS = ("items(name,labels,labelFingerprint,sourceDisk,creationTimestamp,status,storageBytes,"
                   "diskSizeGb,selfLink),nextPageToken")
_backup_mutex = threading.Lock()


def list_backups():
    """Every backup of the world disk. (All of the project's snapshots are listed and the
    ones that aren't ours are dropped here, rather than trusting a server-side filter.)"""
    out, token = [], None
    for _ in range(10):
        params = {"maxResults": "500", "fields": SNAPSHOT_FIELDS}
        if token:
            params["pageToken"] = token
        r = _api("GET", SNAPSHOTS_URL, params=params)
        out += [s for s in (backups.clean_snapshot(i, DISK_SUFFIX) for i in r.get("items") or []) if s]
        token = r.get("nextPageToken")
        if not token:
            break
    return out


def get_backup(name):
    assert backups.SNAP_RE.fullmatch(name)
    try:
        return backups.clean_snapshot(_api("GET", f"{SNAPSHOTS_URL}/{name}"), DISK_SUFFIX)
    except NotFound:
        return None


def get_disk():
    try:
        return _api("GET", DISK_URL)
    except NotFound:
        return None


def fresh_marker(inst):
    """The agent's change marker, if the VM is running and the agent reported since this boot."""
    if inst.get("status") != "RUNNING":
        return None
    m = read_guest_key("backup", backups.clean_marker)
    if m and time.time() - m["at"] < STATE_FRESH and m["at"] >= _parse_ts(inst.get("lastStartTimestamp")):
        return m
    return None


def seen_chg(disk):
    return backups.label_int(disk.get("labels") or {}, backups.SEEN_LABEL)


def remember_chg(disk, chg):
    """Record the newest change marker on the disk (not waited for; the next tick repeats it if lost)."""
    labels = dict(disk.get("labels") or {}, **{backups.SEEN_LABEL: str(chg)})
    _api("POST", f"{DISK_URL}/setLabels", json={"labels": labels, "labelFingerprint": disk.get("labelFingerprint")})


def create_backup(reason, chg, live, world, now, wait=0):
    """Start a snapshot of the world disk. With wait, hold on (up to that many seconds) until
    its contents are fixed (status UPLOADING or READY), so what follows can't be in it."""
    name = backups.snap_name(reason, now)
    labels = {backups.KIND_LABEL: backups.KIND, backups.REASON_LABEL: reason, backups.CHG_LABEL: str(chg),
              backups.LIVE_LABEL: "1" if live else "0"}
    if valid_world_name(world):
        labels[backups.WORLD_LABEL] = world
    _api("POST", f"{DISK_URL}/createSnapshot",
         json={"name": name, "labels": labels, "description": f"Minecraft world backup ({reason})"})
    print(f"backup: started {name} (chg {chg}, {'live' if live else 'offline'})")
    deadline = time.time() + wait
    while wait and time.time() < deadline:
        try:
            if _api("GET", f"{SNAPSHOTS_URL}/{name}", params={"fields": "status"}).get("status") in ("UPLOADING", "READY"):
                break
        except NotFound:
            pass
        time.sleep(2)
    return name


def label_backup(name, **changes):
    raw = _api("GET", f"{SNAPSHOTS_URL}/{name}", params={"fields": "labels,labelFingerprint"})
    labels = dict(raw.get("labels") or {}, **changes)
    _api("POST", f"{SNAPSHOTS_URL}/{name}/setLabels",
         json={"labels": labels, "labelFingerprint": raw.get("labelFingerprint")})


def pending_restore(snaps):
    p = [s for s in snaps if s["restore"] == "pending"]
    return max(p, key=lambda s: s["restore_at"]) if p else None


def restore_info(snaps):
    r = [s for s in snaps if s["restore"]]
    if not r:
        return None
    s = max(r, key=lambda s: s["restore_at"])
    return {"state": s["restore"], "from": s["name"], "at": s["restore_at"]}


def zone_op(method, url, what, timeout=120, **kw):
    raise_on_error(wait_op(_api(method, url, **kw), timeout, what), what)


def restore_step(target, snaps):
    """Do the next step of a restore from `target`. Returns "wait", "done" or "failed".

    Every step looks at what is really there, so it can be repeated after a
    crash. The old disk is deleted only when the VM is off, the disk is
    detached, and the backup of it taken for this restore is READY.
    """
    pre_name = backups.pre_restore_name(target["restore_at"])
    inst, disk = get_instance(), get_disk()
    attached = world_disk_attached(inst)
    # Is the disk already the restored one? (Made from the chosen snapshot, after the request.)
    if disk is not None and str(disk.get("sourceSnapshot", "")).endswith("/global/snapshots/" + target["name"]) \
            and _parse_ts(disk.get("creationTimestamp")) >= target["restore_at"] - 60:
        if not attached:
            zone_op("POST", f"{INSTANCE_URL}/attachDisk", "attachDisk",
                    json={"source": DISK_URL, "deviceName": WORLD_DEVICE, "mode": "READ_WRITE", "autoDelete": False})
            return "wait"
        label_backup(target["name"], **{backups.RESTORE_LABEL: "done"})
        print(f"restore: done ({target['name']})")
        return "done"
    if disk is None:
        zone_op("POST", f"{ZONE_URL}/disks", "create disk", timeout=240, json={
            "name": DISK, "sourceSnapshot": target["url"], "type": f"{ZONE_URL}/diskTypes/{DISK_TYPE}",
            "sizeGb": str(max(DISK_GB, target["disk_gb"] or 0))})
        print(f"restore: world disk recreated from {target['name']}")
        return "wait"
    # The disk is still the old one.
    if time.time() - target["restore_at"] > RESTORE_GIVE_UP:
        label_backup(target["name"], **{backups.RESTORE_LABEL: "failed"})
        print(f"restore: gave up on {target['name']} (not started within {RESTORE_GIVE_UP}s)")
        return "failed"
    if inst.get("status") != "TERMINATED":
        if inst.get("status") == "RUNNING":
            _api("POST", f"{INSTANCE_URL}/stop")
        return "wait"
    pre = get_backup(pre_name)
    if pre is None:
        create_backup("pre-restore", seen_chg(disk), False, load_config(inst)[0]["world"], target["restore_at"])
        return "wait"
    if not pre["ready"]:
        return "wait"
    if attached:
        zone_op("POST", f"{INSTANCE_URL}/detachDisk", "detachDisk", params={"deviceName": WORLD_DEVICE})
        return "wait"
    zone_op("DELETE", DISK_URL, "delete disk")
    print(f"restore: old world disk deleted (its backup: {pre_name})")
    return "wait"


def advance_restore(target, snaps, deadline):
    while True:
        state = restore_step(target, snaps)
        if state != "wait" or time.time() >= deadline:
            return state
        time.sleep(5)


def backup_tick(now):
    snaps = list_backups()
    target = pending_restore(snaps)
    if target:
        return {"ok": True, "restore": advance_restore(target, snaps, now + TICK_BUDGET)}
    inst, disk = get_instance(), get_disk()
    if disk is None:
        return {"ok": False, "error": "no_disk"}
    status, seen = inst.get("status"), seen_chg(disk)
    marker = fresh_marker(inst)
    if marker and marker["chg"] > seen:
        remember_chg(disk, marker["chg"])
        seen = marker["chg"]
    took = None
    if status in ("RUNNING", "TERMINATED") and len(snaps) < backups.MAX_BACKUPS:
        live = status == "RUNNING"
        reason = backups.due(now, live, marker, seen, snaps, BACKUP_INTERVAL, CHAT_COOLDOWN)
        if reason:
            took = create_backup(reason, marker["chg"] if live else seen, live, load_config(inst)[0]["world"], now)
    deleted = []
    for name in backups.prune(snaps, now, KEEP_HOURS, KEEP_DAYS, KEEP_WEEKS):
        try:
            _api("DELETE", f"{SNAPSHOTS_URL}/{name}")
            deleted.append(name)
        except ComputeError as exc:
            print(f"backup: couldn't delete {name}: {exc}")
    if deleted:
        print(f"backup: pruned {', '.join(deleted)}")
    return {"ok": True, "took": took, "deleted": deleted}


def backup_snapshot(reason, now):
    """A backup the page asked for: manual, or the automatic one before a switch or delete."""
    snaps = list_backups()
    if pending_restore(snaps):
        return {"ok": False, "error": "restore_running"}
    inst, disk = get_instance(), get_disk()
    if disk is None:
        return {"ok": False, "error": "no_disk"}
    live = inst.get("status") != "TERMINATED"
    marker = fresh_marker(inst)
    chg = max(seen_chg(disk), marker["chg"] if marker else 0)
    if reason == "manual" and now - max((s["at"] for s in snaps), default=0) < MANUAL_COOLDOWN:
        return {"ok": False, "error": "too_soon"}
    if not backups.worth_taking(reason, chg, live, snaps):
        return {"ok": True, "skipped": True}
    if len(snaps) >= backups.MAX_BACKUPS:
        return {"ok": False, "error": "too_many"}
    if chg > seen_chg(disk):
        remember_chg(disk, chg)
    name = create_backup(reason, chg, live, load_config(inst)[0]["world"], now, wait=0 if reason == "manual" else 40)
    return {"ok": True, "name": name}


def backup_restore_request(name, now):
    """Record the restore on the chosen snapshot and ask the VM to stop. Ticks do the rest."""
    snaps = list_backups()
    if pending_restore(snaps):
        return {"ok": False, "error": "restore_running"}
    target = next((s for s in snaps if s["name"] == name), None)
    if target is None:
        return {"ok": False, "error": "no_such_backup"}
    if not target["ready"]:
        return {"ok": False, "error": "not_ready"}
    label_backup(name, **{backups.RESTORE_LABEL: "pending", backups.RESTORE_AT_LABEL: str(int(now))})
    print(f"restore: requested from {name}")
    if get_instance().get("status") == "RUNNING":
        _api("POST", f"{INSTANCE_URL}/stop")
    return {"ok": True}


@functions_framework.http
def backup(request):
    """Only reachable with Cloud Run IAM (roles/run.invoker): Cloud Scheduler and the page."""
    body = _body(request) if request.method == "POST" else None
    action = body.get("action") if body else None
    if action not in ("tick", "list", "snapshot", "restore"):
        return _json(400, {"ok": False, "error": "failed"})
    now = int(time.time())
    try:
        if action == "list":
            snaps = list_backups()
            return _json(200, {"ok": True, "backups": [backups.public(s) for s in snaps],
                               "restore": restore_info(snaps)})
        reason, name = body.get("reason"), body.get("name")
        if action == "snapshot" and reason not in backups.PAGE_REASONS:
            return _json(400, {"ok": False, "error": "failed"})
        if action == "restore" and not (isinstance(name, str) and backups.SNAP_RE.fullmatch(name)):
            return _json(400, {"ok": False, "error": "failed"})
        # One change at a time. A tick that finds another running just leaves.
        if not _backup_mutex.acquire(timeout=0 if action == "tick" else 20):
            return _json(200, {"ok": False, "error": "busy"})
        try:
            if action == "tick":
                return _json(200, backup_tick(now))
            if action == "snapshot":
                return _json(200, backup_snapshot(reason, now))
            return _json(200, backup_restore_request(name, now))
        finally:
            _backup_mutex.release()
    except ComputeError as exc:
        print(f"backup {action} failed: {exc}")
        # 500 for the scheduler (so a failing tick shows up as a failed job run).
        return _json(500 if action == "tick" else 200, {"ok": False, "error": "failed"})
