"""Start page and budget kill switch for the on-demand Minecraft VM.

Two Cloud Functions (2nd gen, i.e. Cloud Run services) share this source:

* ``page``: HTTP. Serves the start page (static files in ./static) plus a JSON
  API. API callers prove who they are with the ``X-Key`` header, which the page
  reads from the URL *fragment* (``#k=...``). Fragments are never sent to the
  server, so the token does not appear in request logs.
  - START_TOKEN is the page key: without it nothing answers. It says nothing
    about rank. With it and nothing else the caller is a friend, who may view
    status and start the current world, and switch worlds only if
    FRIENDS_CAN_SWITCH is on.
  - The role comes from the Google account the caller is signed in with (the
    page's own signed session in the one cookie, "__session", see signin_finish
    and read_session), checked on every request against the current lists:
    an account in OWNER_EMAILS is the owner, one in MODERATOR_EMAILS is a
    moderator, any other account (or none) is a friend. There is one link for
    everybody and no owner key.
  - A moderator: the allowlist (not operators, not the owner's own entry),
    switching worlds, start and stop, logs and activity; never deleting or
    creating worlds, the budget, or roles. The owner: everything. Owner-only
    data (worlds, seeds, disk, players, budget, activity) is only ever returned
    to the owner. caller_role() is the one place that
    decides the role; PERMS says what each role may do, and every action and
    owner/moderator field asks may()/denied() with the role it was given.
* ``budget_stop``: Pub/Sub (billing budget notifications). Records the latest
  spend as VM labels. Once actual spend reaches the budget it stops the VM,
  closes the page to everyone (owner included) and labels the VM budget-locked;
  under budget it undoes both. Each step is attempted even if an earlier one
  fails.

World and player settings are recorded in the state bucket (``settings.json``, see
functions/state.py and state.tf); the VM's ``mc-config`` metadata key carries an exact copy
to the VM. This function validates every change before writing it. The VM agent
(scripts/mc-agent.py) validates it again, then applies it: it switches worlds
(with an in-game chat countdown when players are online), updates the
allowlist and ops live through a fixed set of rcon-cli commands, and deletes
worlds. It reports progress back through guest attributes (``mc/state``).

* ``backup``: HTTP, IAM-authenticated (only Cloud Scheduler's and the page's
  service accounts may invoke it). Snapshots the world disk when the world
  changed, prunes old snapshots, and restores the disk from one. See
  "Backups" below and backup.tf.

The world map ("World map" below, functions/maps.py, scripts/mc-map/mc-map.py): the VM draws tiles
after a session and uploads them with a signed policy; the page serves them, behind the key,
from the private bucket. Player positions ride in the status.

The functions talk to the Compute Engine REST API with their own service
accounts, which hold narrow permissions on this one VM and its world disk
(see page.tf / budget.tf / backup.tf).
"""

import base64
import collections
import hashlib
import hmac
import math
import json
import os
import re
import secrets
import socket
import struct
import threading
import time
import zlib
import traceback
import unicodedata
from datetime import datetime
from urllib.parse import parse_qs, quote, urlencode

import functions_framework
import google.auth
import requests
from google.auth import jwt as google_jwt
from google.auth.transport.requests import AuthorizedSession

import skin
import backups
import maps
import state
import chat
import waypoints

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
    """The one session that carries this function's own credentials."""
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
MAP_KEY = "mc-map"        # the signed upload policy for the map tiles (see "World map")
STOP_KEY = "mc-stop"      # "stop the server": Stop pressed; the agent stops it, draws the map, then switches the VM off
STOP_GIVE_UP = 45         # seconds: a second Stop after this long without the server going down stops the VM itself
STOP_WINDOW = 300         # seconds a stop request counts (the agent ignores older ones too)
WAKE_KEY = "mc-wake"      # "start the server again": Start pressed while the VM is on but the server has stopped


def valid_world_name(name):
    return isinstance(name, str) and bool(NAME_RE.fullmatch(name)) and name not in RESERVED


# A world's display name ("title"): free text shown on the page and in the switch countdown,
# separate from its folder (which never changes). 1-32 characters after trimming; letters,
# digits, marks, punctuation, symbols (emoji) and plain spaces. No control or format characters
# (the zero-width joiner inside emoji excepted), no line breaks, no "\u00a7" (Minecraft's
# formatting code), no private-use or unassigned characters. The page only ever shows it with
# textContent.
MAX_TITLE = 32
_TITLE_OK = frozenset(("L", "M", "N", "P", "S"))
# Letters and symbols that draw nothing (Hangul fillers, braille blank, Khmer inherent vowels):
# refused, so a name can't look empty. (Zero-width spaces are format characters, refused above.)
_TITLE_BLANK = frozenset("\u115f\u1160\u17b4\u17b5\u2800\u3164\uffa0")


def clean_title(t):
    """The normalised display name, or None if it isn't acceptable."""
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
    """A folder name made presentable: "my-world" -> "My World"."""
    return " ".join(p[:1].upper() + p[1:] for p in name.split("-") if p) or name


def world_title(cfg, name):
    return (cfg["worlds"].get(name) or {}).get("title") or default_title(name)


def clean_world(w):
    """Normalise one world's settings; None if anything is invalid (a bad title is only dropped)."""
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
    # The world's waypoint presets (waypoints.py), if its owner changed them. A list that isn't
    # valid is only dropped: the world then has the ones every world starts with.
    presets = waypoints.clean_presets(w.get("presets")) if "presets" in w else None
    if presets is not None:
        out["presets"] = presets
    # "Allow spoilers on the map" (Server settings > Map; map.spoilers.set). Kept only while it is
    # on: a new, adopted or migrated world has no such key, which is off. Anything but true is off.
    if w.get("map_spoilers") is True:
        out["map_spoilers"] = True
    # "new": made on the page under a folder name the page chose, without the VM's word that
    # the name is free. The VM then only ever uses a folder it made itself for this world
    # (mc-agent.py, usable_target): a folder someone copied in by hand is never taken over.
    if w.get("new") is True:
        out["new"] = True
        # "prev": the world that was current before, to go back to if the creation is cancelled.
        if valid_world_name(w.get("prev")):
            out["prev"] = w["prev"]
        # "by": who asked for it (author_id: an id, not an address). Only they or the
        # owner may cancel it, and it is dropped if they lose their role before the VM makes it.
        if isinstance(w.get("by"), str) and ACCOUNT_ID_RE.fullmatch(w["by"]):
            out["by"] = w["by"]
    # All three are taken off again once the VM reports the folder as one it made (settle_queue).
    return out


ACCOUNT_ID_RE = re.compile(r"[0-9a-f]{16}")


def title_key(title):
    """Display names are compared like this: compatibility forms folded together (NFKC: fullwidth
    letters, ligatures...), case ignored, trimmed, inner spaces as one. Two names that differ only
    in those ways would look the same in the list."""
    fold = unicodedata.normalize("NFKC", unicodedata.normalize("NFKC", str(title)).casefold())
    return " ".join(fold.split())


def title_taken(cfg, title, but=None):
    """Is `title` already the display name of a world (other than the folder `but`)?"""
    key = title_key(title)
    return any(title_key(world_title(cfg, n)) == key for n in cfg["worlds"] if n != but)


def typed_title(typed, title):
    """Did the person type this world's name (to confirm a delete or a restore)? Compared like
    names are (title_key); anything with a control character in it (a line break...) is not it."""
    return (isinstance(typed, str) and not any(unicodedata.category(c)[0] == "C" for c in typed)
            and title_key(typed) == title_key(title))


TITLE_TAKEN = "Another world is already called that. Pick a different name."


def world_folder(title, now, taken, rand=None):
    """The folder for a new world called `title`: the date, the name in plain letters and a few
    random characters, e.g. 2026-12-24-spring-build-a3f9. Nobody types or sees it on the page.

    The random part is what makes it a folder nobody else has: with the server off the page
    can't see the disk, and the same name on the same day must not land on a folder an earlier
    world left behind. None if no free name is found."""
    plain = unicodedata.normalize("NFKD", title).encode("ascii", "ignore").decode().lower()
    slug = re.sub(r"[^a-z0-9]+", "-", plain).strip("-") or "world"
    day = time.strftime("%Y-%m-%d", time.gmtime(now))
    for _ in range(20):
        tail = (rand or secrets.token_hex)(2)
        name = f"{day}-{slug[:32 - len(day) - len(tail) - 2].strip('-') or 'world'}-{tail}"
        if valid_world_name(name) and name not in taken:
            return name
    return None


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


# "Show player positions to friends" (Server settings > Map) is a value in the settings
# ("positions_to_friends"), there once the owner has set it. The Terraform value
# (show_positions_to_friends) only fills it in until then: once saved, the saved value is the
# only one used.
POSITIONS_FIRST = os.environ.get("SHOW_POSITIONS_TO_FRIENDS", "false").lower() == "true"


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
    if isinstance(c.get("positions_to_friends"), bool):
        cfg["positions_to_friends"] = c["positions_to_friends"]
    if isinstance(c.get("delete"), list):
        cfg["delete"] = [n for n in c["delete"][:MAX_DELETE]
                         if valid_world_name(n) and n != cfg["world"] and n not in cfg["worlds"]]
    return cfg


def metadata_items(inst):
    return {i.get("key"): i.get("value") for i in (inst.get("metadata") or {}).get("items") or []}


def load_config(inst):
    """The settings: the record (settings.json) when there is a state bucket. If the record
    can't be read, the copy in metadata, to show; nothing is written from that (save_config
    and sync_config read the record again)."""
    items = metadata_items(inst)
    defaults = parse_defaults(items.get(DEFAULTS_KEY))
    if STATE_BUCKET:
        try:
            return settings_record(items, defaults)[0], defaults
        except SettingsUnavailable as exc:
            _note_unavailable(exc)
    return effective_config(items.get(CONFIG_KEY), defaults), defaults


def save_config(inst, cfg):
    """Save cfg (rev+1): to the record, then a copy to mc-config for the VM agent.

    The record's generation makes this fail (SettingsConflict, nothing written) if the
    settings changed since they were read. Once the record is written the change is made:
    if the copy to the VM can't be written now, the next status check writes it (sync_config).
    With no state bucket, mc-config is the record and its metadata fingerprint does that job.
    """
    cfg = dict(cfg, rev=cfg["rev"] + 1)
    if STATE_BUCKET:
        items = metadata_items(inst)
        _, gen = _settings_for_write(items, cfg["rev"] - 1)
        push_config(inst, cfg, _put_settings(cfg, gen))
        return cfg
    set_metadata_key(inst, CONFIG_KEY, config_json(cfg))
    return cfg


def set_metadata_key(inst, key, value):
    """Write one of the page's own metadata keys (value None: remove it); every other item stays as it is."""
    assert key in (CONFIG_KEY, EXPORT_KEY, ROLES_KEY, MAP_KEY, WAKE_KEY, STOP_KEY, waypoints.SYNC_KEY)
    meta = inst.get("metadata") or {}
    items = [i for i in meta.get("items") or [] if i.get("key") != key]
    if value is not None:
        items.append({"key": key, "value": value})
    raise_on_error(run_op("POST", "setMetadata", {"fingerprint": meta.get("fingerprint"), "items": items}),
                   "setMetadata")


# ---- The record of the settings (state bucket) -------------------------------------
# settings.json is the system of record; mc-config in metadata is a copy for the VM agent,
# which has no credentials and reads metadata as before. Precedence, whatever happened to the
# VM: the record wins. The metadata (or the tfvars defaults behind it) is read only to make
# the record the first time, when there is none (migration), and never written over it.
STATE_BUCKET = os.environ.get("STATE_BUCKET", "")   # empty: mc-config is the record (the tests' default)
SETTINGS_OBJECT = "settings.json"
ROLES_OBJECT = "roles.json"
STATE_CACHE_SECONDS = 10      # how stale the settings a status poll shows can be (writes check the generation)
PUSH_TRIES = 3
UNAVAILABLE_LOG_SECONDS = 300
_unavailable_logged = [0.0]


class SettingsConflict(ComputeError):
    """The saved settings (or moderators) changed since they were read: nothing was written."""


class SettingsUnavailable(ComputeError):
    """The saved settings (or moderators) couldn't be read or written."""


def _gcs_request(method, url, **kw):
    return _authed().request(method, url, timeout=15, **kw)


_store = state.Store(STATE_BUCKET, lambda *a, **k: _gcs_request(*a, **k))
_settings = state.Record(_store, SETTINGS_OBJECT, STATE_CACHE_SECONDS)


def config_json(cfg):
    return json.dumps(cfg, separators=(",", ":"), sort_keys=True)


def _note_unavailable(exc):
    if time.time() - _unavailable_logged[0] > UNAVAILABLE_LOG_SECONDS:
        _unavailable_logged[0] = time.time()
        log_event("error", f"settings: couldn't read the saved settings ({exc}); showing the VM's copy, changes wait")


def parse_record(text, defaults):
    """settings.json, validated like mc-config. None if it isn't a settings document: it is then
    never replaced by defaults (that would let removed players back in)."""
    try:
        c = json.loads(text)
    except ValueError:
        return None
    if (not isinstance(c, dict) or c.get("v") != 1 or not isinstance(c.get("players"), list)
            or not isinstance(c.get("worlds"), dict) or not c["worlds"]):
        return None
    return effective_config(text, defaults)


def settings_record(items, defaults, fresh=False):
    """(cfg, generation) of settings.json. Made on the first read, when there is none: from
    mc-config (the page wrote it, so it is trusted), or from the defaults if that is missing
    too. `items`: the instance's metadata. Raises SettingsUnavailable."""
    try:
        text, gen = _settings.get(fresh)
        if text is None:
            cfg = effective_config(items.get(CONFIG_KEY), defaults)
            try:
                gen = _settings.put(cfg, 0)
            except state.Conflict:   # made meanwhile: use that one
                text, gen = _settings.get(fresh=True)
            else:
                log_event("info", "settings: saved them in the state bucket for the first time")
                return cfg, gen
    except state.Unavailable as exc:
        raise SettingsUnavailable(f"settings.json: {exc}") from None
    cfg = parse_record(text, defaults) if text is not None else None
    if cfg is None:
        raise SettingsUnavailable("settings.json: not a settings document")
    return cfg, gen


def _settings_for_write(items, rev):
    """(cfg, generation) of the record, which must be at `rev` (what the change was made from)."""
    cfg, gen = settings_record(items, parse_defaults(items.get(DEFAULTS_KEY)))
    if cfg["rev"] != rev:
        _settings.forget()
        raise SettingsConflict(f"settings.json is at rev {cfg['rev']}, the change was made from rev {rev}")
    return cfg, gen


def _put_settings(cfg, gen):
    try:
        return _settings.put(cfg, gen)
    except state.Conflict:
        raise SettingsConflict("settings.json changed since it was read") from None
    except state.Unavailable as exc:
        raise SettingsUnavailable(f"settings.json: {exc}") from None


def push_config(inst, cfg, gen, must=False):
    """Copy cfg into mc-config for the VM agent, stamped with the generation of the record it
    came from ("gen": both validators drop keys they don't know, and only the page reads it, to
    tell its own copies from ones older page code wrote). A failed write (usually the
    fingerprint: some other metadata changed meanwhile) is tried again on a fresh read; it is
    only a copy, so writing it again is always safe. Returns the instance as it now is.
    must=False: never raises (the next status check copies it); must=True: raises if it
    couldn't be written."""
    last = None
    for _ in range(PUSH_TRIES):
        try:
            if last is not None:
                inst = get_instance()
                # Another copy of the page may have saved (and pushed) a newer version meanwhile
                # (a deploy overlap): never put an older one back over it; push the newest.
                items = metadata_items(inst)
                cfg, gen = settings_record(items, parse_defaults(items.get(DEFAULTS_KEY)), fresh=True)
            if same_copy(metadata_items(inst).get(CONFIG_KEY), cfg):
                return inst
            set_metadata_key(inst, CONFIG_KEY, config_json(dict(cfg, gen=gen)))
            return get_instance()
        except ComputeError as exc:
            last = exc
    if must:
        raise last
    log_event("error", f"settings: saved, but couldn't copy them to the VM yet ({last}); the next status check tries again")
    return inst


def _meta_doc(raw):
    """mc-config as the VM has it, if it is a settings document at all (v 1, a whole rev)."""
    try:
        c = json.loads(raw) if raw else None
    except ValueError:
        return None
    if not isinstance(c, dict) or c.get("v") != 1:
        return None
    rev = c.get("rev")
    return c if isinstance(rev, int) and not isinstance(rev, bool) and rev >= 0 else None


def same_copy(raw, cfg):
    """Does `raw` (mc-config as the VM has it) hold the same settings as cfg (the stamp aside)?"""
    c = _meta_doc(raw)
    return c is not None and {k: v for k, v in c.items() if k != "gen"} == cfg


def config_drift(inst, cfg):
    """Does the VM's metadata need sync_config: mc-config isn't a copy of the record, or the
    moderators are still there from before the record."""
    items = metadata_items(inst)
    return bool(STATE_BUCKET) and (not same_copy(items.get(CONFIG_KEY), cfg) or ROLES_KEY in items)


def sync_config(inst, must=False):
    """Make mc-config a copy of the record again: after the VM was replaced or its metadata
    reset (it then holds no mc-config, or the defaults), after a copy that failed, or after
    settings.json was rolled back to an earlier version. The record wins, with one exception:
    a copy older page code wrote after the record's version (no stamp, a rev at least the
    record's: a downgrade, or the old revision for a moment during a deploy) is newer than
    the record, so the record takes it. Also takes the moderators out of metadata once
    roles.json holds them. Caller holds _action_lock.
    must=True (just before a start): raises if the VM would otherwise boot on anything but
    the record; if the record can't be read but the VM holds a copy, it boots on that copy.
    Returns the instance as it now is."""
    if not STATE_BUCKET:
        return inst
    items = metadata_items(inst)
    raw = items.get(CONFIG_KEY)
    defaults = parse_defaults(items.get(DEFAULTS_KEY))
    try:
        cfg, gen = settings_record(items, defaults, fresh=True)
    except SettingsUnavailable as exc:
        if must and _meta_doc(raw) is None:
            raise
        if must:
            log_event("warn", f"settings: couldn't read the saved settings ({exc}); starting on the VM's copy")
        return inst
    if ROLES_KEY in items:
        try:
            roles_text(inst)   # roles.json exists from here on (made from mc-roles first if need be)
            inst = _drop_metadata_roles(get_instance())
        except ComputeError as exc:
            log_event("warn", f"moderators: couldn't move the old list yet ({type(exc).__name__})")
    if same_copy(metadata_items(inst).get(CONFIG_KEY), cfg):
        return inst
    meta = _meta_doc(raw)
    if meta is not None and meta["rev"] >= cfg["rev"]:
        if "gen" not in meta:
            older = effective_config(raw, defaults)
            if older == cfg:     # the same settings, only written differently (by older code)
                return inst
            # Older page code changed the settings after the record's version: keep that change.
            new, why = dict(older, rev=meta["rev"]), "kept changes an older version of the page made"
        else:
            # The record went back (a rollback): a rev the agent hasn't seen yet, or it would keep what it has.
            # Its delete queue is dropped, as a disk restore drops it: an old version may still list a
            # world that has since come back (restored), and the agent deletes what is listed at start.
            new, why = (dict(cfg, rev=meta["rev"] + 1, delete=[]),
                        "the saved settings went back to an earlier version (pending deletions dropped); the VM gets that version")
        try:
            gen = _put_settings(new, gen)
        except ComputeError:
            if must:
                raise
            return inst
        cfg = new
        log_event("warn", "settings: " + why)
    elif raw is None:
        log_event("warn", "settings: the VM had no copy of the settings (replaced or reset); restored from the saved ones")
    return push_config(inst, cfg, gen, must=must)


# --------------------------------------------------------------------------
# What the VM reports (guest attribute mc/state, written by mc-agent)
# --------------------------------------------------------------------------

PHASES = ("idle", "warn", "stopping", "starting", "error")
# The agent reports problems as fixed codes; the owner sees only this text,
# never anything the VM wrote ({world} is the requested, validated world name).
AGENT_ERRORS = {
    "world_refused": "{world} wasn't started: the server already has a folder under that world's name that "
                     "this page didn't make (a mod's data, or a world copied in by hand). Switch to another world, "
                     "or make the new one again under a different name.",
    "players_later": "Some player changes couldn't be applied live; they apply at the next start.",
    "apply_failed": "The server couldn't apply the last change.",
}
# Where to look is for the owner, who can get onto the VM and into the cloud project.
# A moderator can do nothing with "journalctl": they are told to tell the owner.
OWNER_DETAILS = {
    "apply_failed": "Details: journalctl -u mc-agent on the VM.",
    "backup_failed": "Check the mc-backup function's logs.",
}


def with_detail(text, code, role):
    """`text`, plus where the owner can look (or, for anyone else, 'Tell the owner.')."""
    if code not in OWNER_DETAILS:
        return text
    return f"{text} {OWNER_DETAILS[code] if may(role, 'errors.detail') else 'Tell the owner.'}"
STATE_FRESH = 300  # seconds; the agent reports at least every 60 s
# The agent's progress on a world .zip (mc-export). Fixed codes, like AGENT_ERRORS.
EXPORT_STATES = ("zipping", "uploading", "done", "failed", "no_space", "too_big")
# The agent's progress on the map after the server stopped. Fixed codes.
MAP_STATES = ("drawing", "uploading", "done", "kept", "failed", "stopped")


def _int(v, lo=0, hi=2**53):
    return v if isinstance(v, int) and not isinstance(v, bool) and lo <= v <= hi else None


def clean_state(v):
    if not isinstance(v, dict):
        return None
    worlds = []
    for w in (v.get("worlds") if isinstance(v.get("worlds"), list) else [])[:50]:
        if isinstance(w, dict) and isinstance(w.get("name"), str) and NAME_RE.fullmatch(w["name"]):
            worlds.append({"name": w["name"], "mb": _int(w.get("mb")), "played": _int(w.get("played")),
                           "made": w.get("made") is True})   # the agent made this folder (for a new world)
    others = [n for n in (v.get("others") if isinstance(v.get("others"), list) else [])[:200]
              if isinstance(n, str) and NAME_RE.fullmatch(n)]
    disk = v.get("disk") if isinstance(v.get("disk"), dict) else {}
    world = v.get("world")
    error = v.get("error") if v.get("error") in AGENT_ERRORS else ""
    exp = v.get("export") if isinstance(v.get("export"), dict) else {}
    mp = v.get("map") if isinstance(v.get("map"), dict) else {}
    return {
        # The server has stopped by itself and the VM is still on (drawing the map, or about to
        # switch itself off). Start then wakes the server instead of the VM.
        "down": v.get("down") is True,
        "map": {"state": mp["state"], "at": _int(mp.get("at")) or 0} if mp.get("state") in MAP_STATES else None,
        # When the map in the bucket last changed this session (a live pass uploaded tiles).
        "mapv": _int(v.get("mapv"), 1, 2**40) or 0,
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


MAX_POSITIONS = 40
POS_DIMS = ("over", "nether", "end")
WORLD_LIMIT = 30_000_000


def clean_positions(v):
    """Guest attribute mc/pos: where the online players are. Names by USER_RE, a dimension from
    the fixed three, whole numbers inside the world's limits; anything else is dropped."""
    if not isinstance(v, dict) or v.get("v") != 1 or not _int(v.get("at"), 1, 2**40):
        return None
    players, seen = [], set()
    for p in (v.get("players") if isinstance(v.get("players"), list) else [])[:MAX_POSITIONS]:
        name = p.get("name") if isinstance(p, dict) else None
        if not isinstance(name, str) or not USER_RE.fullmatch(name) or name.lower() in seen or p.get("dim") not in POS_DIMS:
            continue
        x, y, z = (_int(p.get(k), -lim, lim) for k, lim in (("x", WORLD_LIMIT), ("y", 4096), ("z", WORLD_LIMIT)))
        if None in (x, y, z):
            continue
        seen.add(name.lower())
        players.append({"name": name, "dim": p["dim"], "x": x, "y": y, "z": z})
    return {"at": v["at"], "players": players}


_pos_cache = [None]    # the last valid mc/pos seen (read along with mc/state)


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
# The last report that listed the worlds (sizes, last played, disk use), kept
# the same way and for the same reason: while the server is off the Worlds tab
# shows it with its time ("as of ...") instead of "never played".
_world_report = [None]


# Start-up progress (guest attribute mc/boot, written by mc-agent): fixed
# milestone codes, a percentage and seconds. Everything else is dropped.
BOOT_STAGES = ("script", "disk", "install", "docker", "settings", "pull", "pulled", "up",
               "java", "mods", "server", "level", "spawn", "done")
MAX_BOOT_SECONDS = 86400


def clean_boot(v):
    if not isinstance(v, dict) or v.get("stage") not in BOOT_STAGES:
        return None
    at, start = _int(v.get("at")), _int(v.get("start"))
    if at is None or start is None or start > at:
        return None

    def seconds(d):
        return {k: n for k, n in (d.items() if isinstance(d, dict) else ())
                if k in BOOT_STAGES and _int(n, 0, MAX_BOOT_SECONDS) is not None}
    return {"at": at, "start": start, "stage": v["stage"], "pct": _int(v.get("pct"), 0, 100),
            "t": seconds(v.get("t")), "typ": seconds(v.get("typ")),
            "kind": "gen" if v.get("kind") == "gen" else "load", "n": _int(v.get("n"), 0, 100) or 0}


_boot_cache = [None]   # the last valid mc/boot seen (read along with mc/state)


def boot_view(inst, now=None):
    """Progress of the current start for the page, or None. Numbers and fixed codes only."""
    b, now = _boot_cache[0], now or time.time()
    # Only a report from this boot counts (guest attributes are emptied when the VM stops).
    if not b or b["start"] < _parse_ts(inst.get("lastStartTimestamp")) - 5 or now - b["at"] > 3600:
        return None
    return {"stage": b["stage"], "pct": b["pct"], "t": b["t"], "typ": b["typ"], "kind": b["kind"], "n": b["n"],
            "elapsed": max(0, int(now - b["start"]))}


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
        _guest_read[0] = "absent"
        return None, None, None
    except ComputeError as exc:
        _guest_read[0] = "failed"
        log_event("warn", f"guest attributes: {exc}")
        return None, None, None
    found = (r.get("queryValue") or {}).get("items") if isinstance(r, dict) else None
    items = {(i.get("namespace"), i.get("key")): i.get("value") for i in (found if isinstance(found, list) else [])
             if isinstance(i, dict)}
    _boot_cache[0] = _guest_json(items, ("mc", "boot"), clean_boot)
    _pos_cache[0] = _guest_json(items, ("mc", "pos"), clean_positions)
    WAYPOINTS.seen(items)   # mc/waypoints: the game's list for the map (functions/waypoints.py)
    state = _guest_json(items, ("mc", "state"), clean_state)
    # "absent" only when the answer was read and holds no report at all; one that is there
    # but can't be used counts as a failed read.
    _guest_read[0] = "ok" if state else "failed" if ("mc", "state") in items or not isinstance(found, list) else "absent"
    return (state, _guest_json(items, ("mc", "stats"), clean_stats),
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


# How the last look at the VM's report went: "ok", "absent" (read fine: the VM has written no
# report on this run), or "failed" (the read failed, or what came back couldn't be used). A
# missing report and a failed read both give no report; only the first says the agent hasn't spoken.
_guest_read = ["failed"]


def guest_state():
    with _guest_lock:
        if time.time() - _guest_cache[0] < GUEST_CACHE_SECONDS:
            return _guest_cache[1]
        with_logs = time.time() - _logs_cache[0] < LOGS_WANTED_SECONDS
        state, stats, logs = _read_guest(with_logs)
        _guest_cache[:] = [time.time(), state]
        if stats:
            _stats_cache[0] = stats
        if state and state["at"] and (state["worlds"] or state["disk"]):
            _world_report[0] = {"at": state["at"], "worlds": state["worlds"], "disk": state["disk"],
                                "others": state["others"]}
        if logs:
            _logs_cache[1] = logs
        return _guest_cache[1]


def last_world_report():
    """The last world report seen (possibly from before the VM stopped), or None."""
    with _guest_lock:
        return _world_report[0]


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


LAST_LOGS_CACHE_SECONDS = 30
_last_logs = {}  # before -> (time read, cleaned session or None)


def clean_session_logs(v):
    """One saved session from the backup function, cleaned again before it reaches a browser."""
    logs = clean_logs(v)
    start = _int(v.get("start"), 1, 2**40) if isinstance(v, dict) else None
    if not logs or not start or not logs["lines"]:
        return None
    return {"start": start, "at": logs["at"], "lines": logs["lines"]}


def last_session_logs(before=None):
    """The newest saved session (started before `before`, if given), or None. Never raises.

    The backup function saves the VM's log tail every minute while it runs (see save_logs),
    because guest attributes are gone once the VM stops."""
    if not BACKUP_URL:
        return None
    with _guest_lock:
        hit = _last_logs.get(before)
        if hit and time.time() - hit[0] < LAST_LOGS_CACHE_SECONDS:
            return hit[1]
    try:
        args = {"before": before} if before else {}
        found = clean_session_logs(call_backup("logs", timeout=15, **args).get("session"))
    except BackupError as exc:
        log_event("warn", f"saved logs: {exc}")
        return hit[1] if hit else None
    with _guest_lock:
        if len(_last_logs) > 8:
            _last_logs.clear()
        _last_logs[before] = (time.time(), found)
    return found


def kick_logs():
    """Best effort: have the backup function save the log tail now (a stop is coming)."""
    if not BACKUP_URL:
        return
    try:
        call_backup("savelogs", timeout=1.5)
    except BackupError:
        pass


def logs_view(role, previous=False):
    """The log viewer. `last` is a saved earlier session: the latest one while the server is
    off, or (previous=True) the one before the session that is running now."""
    no = denied(role, "logs", "read the logs")
    if no:
        return no
    inst = get_instance()
    running = inst.get("status") == "RUNNING"
    started = int(_parse_ts(inst.get("lastStartTimestamp")))
    last = None
    if previous and started and inst.get("status") != "TERMINATED":
        last = last_session_logs(started)
    elif not running:
        last = last_session_logs()
    with _guest_lock:
        _logs_cache[0] = time.time()  # the next guest read (at most one per 10 s) brings the log tail too
    if running:
        guest_state()
    with _guest_lock:
        logs = _logs_cache[1]
    live = bool(logs and running and time.time() - logs["at"] < STATE_FRESH
                and logs["at"] >= _parse_ts(inst.get("lastStartTimestamp")))
    if logs and logs["at"] < started:
        logs = None  # from before this boot: the saved sessions have it
    return 200, {"at": logs["at"] if logs else None, "live": live, "running": running, "last": last,
                 "started": started,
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
WANT_SPOT = os.environ.get("SPOT", "true").lower() == "true"
MC_PORT = int(os.environ.get("MC_PORT", "25565"))
START_COOLDOWN = int(os.environ.get("START_COOLDOWN_SECONDS", "300"))
MAX_STARTS_PER_HOUR = int(os.environ.get("MAX_STARTS_PER_HOUR", "4"))
FRIENDS_CAN_SWITCH = os.environ.get("FRIENDS_CAN_SWITCH", "false").lower() == "true"
SHOW_ONLINE_NAMES = os.environ.get("SHOW_ONLINE_NAMES_TO_FRIENDS", "true").lower() == "true"


def positions_to_friends(cfg):
    """The setting "Show player positions to friends": the saved value, or what Terraform says while none is saved."""
    return cfg.get("positions_to_friends", POSITIONS_FIRST) is True


def positions_shown(cfg):
    """Are friends sent where online players are? The setting, and only if they are shown the
    names too. Without the settings at hand: no."""
    return SHOW_ONLINE_NAMES and bool(cfg) and positions_to_friends(cfg)


PROFILE = " ".join(x for x in (os.environ.get("MC_TYPE", "").title(), os.environ.get("MC_VERSION", "")) if x)
# What a friend has to install, from the configuration (so it reads the same asleep or running):
# the server type (FORGE, VANILLA, ...) and the pinned version. Anything unexpected is sent as "".
MC_TYPE = os.environ.get("MC_TYPE", "").strip().upper()
MC_VERSION = os.environ.get("MC_VERSION", "").strip()
MC_NEEDS = {"type": MC_TYPE if re.fullmatch(r"[A-Z][A-Z0-9_]{0,19}", MC_TYPE) else "",
            "version": MC_VERSION if re.fullmatch(r"[0-9]{1,2}(\.[0-9]{1,3}){1,2}", MC_VERSION) else ""}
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


def key_ok(key):
    """Is this the page key? NOT the caller's role: see caller_role()."""
    if not isinstance(key, str) or not key or len(key) > 256:  # cheap reject before any comparison
        return False
    return bool(START_TOKEN) and hmac.compare_digest(key.encode(), START_TOKEN.encode())


# ---- Google sign-in for the owner and moderators --------------------------------
# The page key alone is a friend. Who is more than that is decided by the Google
# account they are signed in with: an ID token for an account in OWNER_EMAILS is
# the owner, one in MODERATOR_EMAILS a moderator. There is no owner key.
# If sign-in isn't configured, nobody is the owner or a moderator.

GOOGLE_CLIENT_ID = os.environ.get("GOOGLE_CLIENT_ID", "").strip()
OWNER_EMAILS = frozenset(e.strip().lower() for e in os.environ.get("OWNER_EMAILS", "").split(",") if e.strip())
CLIENT_ID_RE = re.compile(r"[0-9]{6,30}-[a-z0-9]{16,64}\.apps\.googleusercontent\.com\Z")
SIGNIN_READY = bool(CLIENT_ID_RE.fullmatch(GOOGLE_CLIENT_ID)) and bool(OWNER_EMAILS)
GMAIL_DOMAINS = ("gmail.com", "googlemail.com")


def email_key(email):
    """How two addresses are compared, everywhere a role is decided: lowercase, and for Gmail the
    dots and any +tag in the name don't count (Gmail delivers them all to the one account, and
    googlemail.com is gmail.com)."""
    email = email.lower()   # not trimmed: an address with spaces around it matches nothing
    name, at, domain = email.rpartition("@")
    if at and domain in GMAIL_DOMAINS:
        return name.split("+", 1)[0].replace(".", "") + "@gmail.com"
    return email


OWNER_KEYS = frozenset(email_key(e) for e in OWNER_EMAILS)
# Moderators exist only on top of a working owner sign-in. An address in both lists is an owner.
# MODERATOR_EMAILS (moderator_emails in terraform.tfvars) is the seed; the owner adds and removes
# more on the page (Server settings > Roles, stored in the mc-roles metadata key: see page_roles).
MODERATOR_EMAILS = frozenset(
    e for e in (e.strip().lower() for e in os.environ.get("MODERATOR_EMAILS", "").split(",") if e.strip())
    if email_key(e) not in OWNER_KEYS
) if SIGNIN_READY else frozenset()
SEED_KEYS = frozenset(email_key(e) for e in MODERATOR_EMAILS)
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


def google_account(token, nonce=None):
    """Whose current Google sign-in is this ID token? Returns (state, e-mail).
    (google_signin() is the same check that also returns the verified claims.)

    With `nonce` (only when a sign-in comes back from Google, see signin_finish),
    the token must also have been issued for that one sign-in attempt.

    The e-mail (lower case) is given only with state "ok". States are fixed:

    ok       a valid token for this page, for a Google account with a verified e-mail
    off      sign-in isn't configured (no client ID or no owner e-mails)
    needed   no token sent
    invalid  not a valid, unexpired Google ID token for this page (sign in again)
    denied   a valid token, but without a verified e-mail address
    error    Google's certificates couldn't be fetched

    Whether that account is anybody here is caller_role()'s business.
    """
    state, email, _ = google_signin(token, nonce)
    return state, email


def google_signin(token, nonce=None):
    """google_account(), plus the token's verified claims (None unless state is ok or denied)."""
    if not SIGNIN_READY:
        return "off", None, None
    if not token:
        return "needed", None, None
    if not isinstance(token, str) or len(token) > 4096 or not ID_TOKEN_RE.fullmatch(token):
        return "invalid", None, None
    certs = google_certs()
    if certs is None:
        return "error", None, None
    claims = _verified_claims(token, certs)
    if claims is None:
        newer = google_certs(refresh=True)  # Google may have rotated to a key we haven't seen
        if newer is not certs:
            claims = _verified_claims(token, newer)
    if claims is None:
        return "invalid", None, None
    # Don't rely on the library alone for the claims that matter.
    exp = claims.get("exp")
    if claims.get("aud") != GOOGLE_CLIENT_ID or claims.get("iss") not in GOOGLE_ISSUERS:
        return "invalid", None, None
    if not isinstance(exp, (int, float)) or isinstance(exp, bool) or exp + CLOCK_SKEW <= time.time():
        return "invalid", None, None
    if nonce is not None and not (isinstance(claims.get("nonce"), str)
                                  and hmac.compare_digest(claims["nonce"].encode(), nonce.encode())):
        return "invalid", None, None
    email = claims.get("email")
    if claims.get("email_verified") is not True or not isinstance(email, str) or not email:
        return "denied", None, claims
    return "ok", email.lower(), claims


# ---- Signing in: a plain redirect to Google and back (OpenID Connect) ---------------
# No script from Google runs on the page and nothing depends on pop-ups, frames
# or third-party cookies, so it works the same in every browser:
#
#   1. The page (which has the key) asks POST /api/signin/start. The answer is
#      Google's sign-in address; with it comes a cookie holding a fresh random
#      value. The address carries only hashes of that value (state and nonce).
#   2. The browser goes to Google. Google sends it back with a form POST to
#      /signin: the ID token and the state. Never in a URL.
#   3. signin_finish() accepts it only from the browser that started it (the
#      cookie matches the state), only if the token is valid for this page and
#      was issued for this attempt (the nonce), then gives the browser the
#      page's OWN session (make_session: the Google account id and e-mail,
#      signed with a key from Secret Manager, valid 24 hours) in a cookie the
#      page's scripts can't read, and sends the browser to the page.
#
# From then on that session travels in the cookie and read_session() checks its
# signature and expiry on every request; caller_role() then looks the e-mail up
# in the CURRENT owner and moderator lists, every time. The cookie alone does
# nothing: every API call still needs the key in a header, which another site
# can't send.
#
# ONE cookie, named "__session", does both jobs. Firebase Hosting (the optional
# web.app address, hosting.tf) forwards no other cookie to the page, whatever
# it is called, so there is no room for a second one. Its value says which it
# is: "f.<random>" while a sign-in is under way (10 minutes, SameSite=None so
# it comes back with Google's cross-site POST; worth nothing by itself), then
# "a.<signed session>" (24 hours, SameSite=Lax). Starting a sign-in therefore ends the
# session that was there. The name rules out the __Host- prefix the two old
# cookies had; what that prefix enforced is still true here, by other means:
# Secure, Path=/ and no Domain are set below, a.run.app and web.app are on the
# public suffix list (no other site under them can set a cookie for this one)
# and the whole .app domain is HTTPS-only in browsers (HSTS preload), so
# nothing can plant the cookie over plain HTTP either. A planted cookie could at
# worst sign a visitor in as the planter's own Google account: a friend.
GOOGLE_AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
SESSION_COOKIE = "__session"
FLOW_TAG, TOKEN_TAG, SESSION_TAG = "f.", "s.", "a."   # a sign-in attempt / a Google ID token / our own session
SESSION_SECONDS, FLOW_SECONDS = 86400, 600
# "s.<Google ID token>" is what this page set before it had its own sessions (and still sets,
# for an hour, if the session key can't be read). Such a cookie keeps working until the token
# expires, which Google makes at most an hour after the sign-in: nobody is signed out by an upgrade.
TOKEN_SECONDS = 3600
FLOW_RE = re.compile(r"[A-Za-z0-9_-]{43}\Z")
HOST_RE = re.compile(r"[a-z0-9]([a-z0-9.-]{0,251}[a-z0-9])?(:[0-9]{1,5})?\Z")
LOCAL_HOST_RE = re.compile(r"(localhost|127\.0\.0\.1)(:[0-9]{1,5})?\Z")
MAX_FORM = 8192

# The addresses this page answers on, and nothing else:
# - PAGE_HOSTS, from Terraform, exactly: the Firebase Hosting address (<site>.web.app), if
#   there is one, and the page's regional address (<service>-<project number>.<region>.run.app).
# - the run.app address Terraform prints, <service>-<hash>-<region code>.a.run.app. Terraform
#   can't hand that one to the function it belongs to (the hash is only known once the
#   function exists), so it is recognised by its exact shape and the service's own name,
#   which Cloud Run puts in K_SERVICE.
# - localhost, only when not on Cloud Run at all (the design server, design/v2-character).
PAGE_HOSTS = frozenset(h for h in (x.strip().lower() for x in os.environ.get("PAGE_HOSTS", "").split(","))
                       if h and len(h) <= 253 and HOST_RE.fullmatch(h))
_SERVICE = os.environ.get("K_SERVICE", "").strip().lower()
OWN_RUN_HOST_RE = (re.compile(re.escape(_SERVICE) + r"-[a-z0-9]{6,20}-[a-z]{2,4}\.a\.run\.app\Z")
                   if re.fullmatch(r"[a-z]([a-z0-9-]{0,61}[a-z0-9])?", _SERVICE) else None)


def page_host(request):
    """The address the browser reached this page on, if it is one of ours; else None.

    Behind Firebase Hosting the Host header is the run.app one and the address the browser
    used is in X-Forwarded-Host. Anyone can send that header straight to run.app, so it is
    only ever believed when it names an address on the list: a caller can pick which of our
    own addresses they claim to be on, nothing more. Nothing a browser sends on another
    site's behalf can carry it.
    """
    forwarded = request.headers.get("X-Forwarded-Host")
    host = forwarded if forwarded is not None else getattr(request, "host", "")
    host = host.strip().lower() if isinstance(host, str) else ""
    if not host or len(host) > 253 or not HOST_RE.fullmatch(host):
        return None
    if host in PAGE_HOSTS:
        return host
    if OWN_RUN_HOST_RE is not None:
        return host if OWN_RUN_HOST_RE.fullmatch(host) else None
    return host if not _SERVICE and LOCAL_HOST_RE.fullmatch(host) else None


def page_origin(request):
    host = page_host(request)
    if host is None:
        return None
    return ("http://" if LOCAL_HOST_RE.fullmatch(host) else "https://") + host


def _flow_hash(what, value, host):
    """state and nonce: hashes of the attempt's random value, tied to the address it began on."""
    return hashlib.sha256(f"mc-signin:{what}:{host}:{value}".encode()).hexdigest()


def _cookie(name, value, seconds, same_site):
    """A cookie for this host only, over TLS only, that scripts can't read. seconds=0 removes it."""
    return f"{name}={value}; Path=/; Max-Age={seconds}; Secure; HttpOnly; SameSite={same_site}"


def request_cookie(request, name):
    value = (getattr(request, "cookies", None) or {}).get(name)
    return value if isinstance(value, str) else None


def session_token(request):
    """The Google ID token this browser is signed in with, or None (also while a sign-in is under way)."""
    cookie = request_cookie(request, SESSION_COOKIE) or ""
    return cookie[len(TOKEN_TAG):] if cookie.startswith(TOKEN_TAG) else None


# ---- The page's own session: 24 hours, signed with a key from Secret Manager ----------
# Google's ID token is only valid for an hour, so after sign-in the page issues its own:
#
#   "a." + base64url(payload) + "." + base64url(HMAC-SHA256(key, SESSION_MAC_CONTEXT + payload part))
#   payload = {"v": 1, "sub": Google account id, "email": verified address or "",
#              "iat": issued at, "exp": iat + SESSION_SECONDS}   (compact JSON)
#
# Nothing in it is secret from the person it belongs to (it is their own account), and the
# cookie is HttpOnly anyway. It grants no role by itself: caller_role() looks the e-mail up in
# the current lists on every request, so removing a moderator takes effect at once. The server
# enforces the expiry (and that a session never claims to last longer than SESSION_SECONDS),
# whatever Max-Age the browser was given. The key (at least 32 random bytes) is the latest
# version of SESSION_KEY_SECRET; scripts/session-key.sh creates it and, run again, replaces it,
# which signs everybody out (ARCHITECTURE.md, "Signing everyone out"). The key and the cookie
# are never logged.
SESSION_VERSION = 1
SESSION_KEY_SECRET = os.environ.get("SESSION_KEY_SECRET", "")
SESSION_KEY_TTL = 300          # re-read the key this often (a rotation reaches a running instance)
SESSION_KEY_MIN_REFETCH = 30   # a signature that doesn't match re-reads it at most this often
SESSION_KEY_MAX_STALE = 900    # if it can't be re-read, the cached key is used this long at most
SESSION_KEY_MIN_BYTES = 32
SESSION_MAC_CONTEXT = b"mc-tf page session\x00"
SESSION_MAX = 1024
SESSION_RE = re.compile(r"[A-Za-z0-9_-]{16,900}\.[A-Za-z0-9_-]{43}\Z")
GOOGLE_SUB_RE = re.compile(r"[\x21-\x7e]{1,255}\Z")
_session_key = {"key": None, "at": 0.0, "tried": 0.0, "fetching": False}
_session_key_lock = threading.Lock()


def _b64url(data):
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _unb64url(text):
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def _fetch_session_key():
    """The latest version of the session key, or None if there is none yet (or it is too short).
    Raises ComputeError if Secret Manager can't be read. The value is never logged."""
    url = (f"https://secretmanager.googleapis.com/v1/projects/{PROJECT}/secrets/"
           f"{SESSION_KEY_SECRET}/versions/latest:access")
    try:
        data = _api("GET", url, timeout=5)["payload"]["data"]
    except NotFound:
        return None
    key = base64.b64decode(data)
    return key if len(key) >= SESSION_KEY_MIN_BYTES else None


def session_key(refresh=False):
    """The key sessions are signed with (cached), or None: none configured, none stored yet, or
    Secret Manager unreadable with nothing cached that is recent enough. `refresh` (a signature
    that didn't match, or a sign-in about to sign a new session: the key may have been rotated)
    re-reads it, at most once per SESSION_KEY_MIN_REFETCH.

    One read at a time, outside the lock: while it is out, other requests use what is cached.
    A read that fails keeps the cached key for at most SESSION_KEY_MAX_STALE after it was last
    read successfully; then sessions fail closed (a key disabled, destroyed or no longer
    readable stops being used within that time, not only when the instance restarts)."""
    if not SESSION_KEY_SECRET:
        return None
    with _session_key_lock:
        now, cached = time.time(), _session_key["key"]
        stale = cached is None or now - _session_key["at"] >= SESSION_KEY_TTL or refresh
        if (not stale or _session_key["fetching"]
                or now - _session_key["tried"] < SESSION_KEY_MIN_REFETCH):
            return cached if cached is None or now - _session_key["at"] < SESSION_KEY_MAX_STALE else None
        _session_key.update(tried=now, fetching=True)
    try:
        key, failed = _fetch_session_key(), None
    except Exception as exc:  # noqa: BLE001 - the type only, never a value
        key, failed = None, type(exc).__name__
    with _session_key_lock:
        _session_key["fetching"] = False
        if failed:
            print(f"session key: couldn't read it ({failed})")
            cached = _session_key["key"]
            if cached is not None and time.time() - _session_key["at"] < SESSION_KEY_MAX_STALE:
                return cached
            _session_key.update(key=None, at=0.0)
            return None
        if key is None and _session_key["key"] is not None:
            print("session key: no usable version (fewer than 32 bytes, or none); sessions are off")
        _session_key.update(key=key, at=now)
        return key


def _session_mac(key, payload_part):
    return hmac.new(key, SESSION_MAC_CONTEXT + payload_part.encode("ascii"), hashlib.sha256).digest()


def make_session(key, sub, email, now=None):
    """The cookie value for a verified Google sign-in (see the format above)."""
    now = int(time.time() if now is None else now)
    payload = {"v": SESSION_VERSION, "sub": sub, "email": email or "", "iat": now, "exp": now + SESSION_SECONDS}
    part = _b64url(json.dumps(payload, separators=(",", ":"), sort_keys=True).encode())
    return f"{SESSION_TAG}{part}.{_b64url(_session_mac(key, part))}"


def _session_payload(value, key):
    """The payload if `value` carries a valid signature by `key`, else None. Nothing is decoded
    before the signature is checked, and the check takes the same time wherever it differs. The
    signature is compared as text, so only its one canonical spelling is accepted."""
    part, _, mac = value[len(SESSION_TAG):].partition(".")
    if not hmac.compare_digest(_b64url(_session_mac(key, part)).encode("ascii"), mac.encode("ascii")):
        return None
    try:
        payload = json.loads(_unb64url(part))
    except ValueError:
        return None
    return payload if isinstance(payload, dict) else None


def read_session(value):
    """(state, e-mail) for one of our session cookies; the states are google_account()'s.

    ok       signed with the current key, not expired: the e-mail is the account's (lower case)
    denied   signed and current, but the Google account had no verified e-mail
    invalid  anything else: malformed, forged, signed with an older key, expired, too long-lived
    error    no key to check it with (Secret Manager unreadable, or the key was removed)
    """
    if not SIGNIN_READY:
        return "off", None
    if (not isinstance(value, str) or len(value) > SESSION_MAX or not value.startswith(SESSION_TAG)
            or not SESSION_RE.fullmatch(value[len(SESSION_TAG):])):
        return "invalid", None
    key = session_key()
    if key is None:
        return "error", None
    payload = _session_payload(value, key)
    if payload is None:
        newer = session_key(refresh=True)   # it may have been signed with a key rotated in since
        payload = _session_payload(value, newer) if newer is not None and newer != key else None
    if payload is None:
        return "invalid", None
    iat, exp, now = payload.get("iat"), payload.get("exp"), time.time()
    if (type(payload.get("v")) is not int or payload["v"] != SESSION_VERSION
            or not all(isinstance(t, int) and not isinstance(t, bool) for t in (iat, exp))
            or not iat - CLOCK_SKEW <= now < exp or exp - iat > SESSION_SECONDS
            or not isinstance(payload.get("sub"), str) or not GOOGLE_SUB_RE.fullmatch(payload["sub"])
            or not isinstance(payload.get("email"), str) or len(payload["email"]) > 254):
        return "invalid", None
    return ("ok", payload["email"].lower()) if payload["email"] else ("denied", None)


def session_account(request):
    """(state, e-mail) for the browser's sign-in: our own session, or an ID token from before it."""
    cookie = request_cookie(request, SESSION_COOKIE) or ""
    if cookie.startswith(SESSION_TAG):
        return read_session(cookie)
    return google_account(session_token(request))


def signin_redirect_uri(request):
    """Where Google sends the browser back: /signin at the address the page was reached on,
    which must be one of ours (page_host) and registered in the OAuth client (Google refuses
    anything else)."""
    origin = page_origin(request)
    return None if origin is None else origin + "/signin"


def same_origin(request):
    """False for a request a browser says another site made. Every API call needs the key in a
    header, which another site can't send; this is a second lock now that a cookie is involved.
    (No Origin header at all: not a cross-site browser request. Browsers always send it there.)"""
    origin = request.headers.get("Origin")
    if origin is None:
        return True
    own = page_origin(request)
    return own is not None and origin == own


def signin_start(request, signin):
    """POST /api/signin/start (the page key; sign-in must be configured): where to send the browser."""
    redirect_uri = signin_redirect_uri(request)
    if signin is None or not SIGNIN_READY or redirect_uri is None:
        return _json(409, {"error": "Google sign-in isn't set up."})
    if signin["state"] == "ok":
        # The attempt takes the session's place in the one cookie, so a sign-in that is started
        # and then abandoned would sign an owner or moderator out. The page never offers the
        # button to them; whoever wants another account signs out first.
        return _json(409, {"error": "You're already signed in. Sign out first to use another account."})
    flow, host = secrets.token_urlsafe(32), page_host(request)
    query = urlencode({
        "client_id": GOOGLE_CLIENT_ID, "response_type": "id_token", "response_mode": "form_post",
        "scope": "openid email", "redirect_uri": redirect_uri, "prompt": "select_account",
        "state": _flow_hash("state", flow, host), "nonce": _flow_hash("nonce", flow, host)})
    body, code, headers = _json(200, {"url": f"{GOOGLE_AUTH_URL}?{query}"})
    # SameSite=None: it has to come back with Google's cross-site POST. It is useless on its own.
    # It takes the place of whatever was in the one cookie: never a session that was worth
    # anything (refused above), at most an expired one or an account that is nobody here.
    headers["Set-Cookie"] = _cookie(SESSION_COOKIE, FLOW_TAG + flow, FLOW_SECONDS, "None")
    return body, code, headers


def signin_finish(request):
    """POST /signin: Google's answer (a form: id_token, state). No key here, the browser comes
    straight from Google. Whatever arrives, the browser is sent on to the page and the attempt
    is over; it is signed in only if this browser started the attempt (the cookie matches the
    state) and the token is good. So a sign-in that took too long, or a made-up request, just
    lands on the page, not signed in, and learns nothing.

    At most one Set-Cookie leaves here. A request that didn't bring an attempt gets none: so a
    form another site posts here can't sign anybody out (the session cookie is SameSite=Lax
    and doesn't even arrive with such a POST)."""
    if not SIGNIN_READY:
        return not_found()
    cookie, host = request_cookie(request, SESSION_COOKIE) or "", page_host(request)
    flow = cookie[len(FLOW_TAG):] if cookie.startswith(FLOW_TAG) else ""
    attempt = bool(FLOW_RE.fullmatch(flow)) and host is not None
    set_cookie = _cookie(SESSION_COOKIE, "", 0, "Lax") if cookie.startswith(FLOW_TAG) else None   # single use
    size = request.content_length
    result = "no attempt"
    # The body is read only when its declared size is known and small (no chunked or oversized uploads).
    if attempt and isinstance(size, int) and 0 < size <= MAX_FORM:
        raw = request.get_data(cache=False)[:MAX_FORM + 1]
        try:
            form = parse_qs(raw.decode("ascii"), strict_parsing=True, max_num_fields=8) if len(raw) <= MAX_FORM else {}
        except ValueError:
            form = {}
        state, token = (form.get("state") or [""])[0], (form.get("id_token") or [""])[0]
        if hmac.compare_digest(state.encode(), _flow_hash("state", flow, host).encode()):
            result, email, claims = google_signin(token, nonce=_flow_hash("nonce", flow, host))
            sub = claims.get("sub") if claims else None
            if result in ("ok", "denied") and isinstance(sub, str) and GOOGLE_SUB_RE.fullmatch(sub):
                # A real Google sign-in for this page; who that is, caller_role() says on every request.
                key = session_key(refresh=True)   # a key rotated in a moment ago signs it, not the old one
                if key is not None:
                    set_cookie = _cookie(SESSION_COOKIE, make_session(key, sub, email), SESSION_SECONDS, "Lax")
                else:   # no session key (yet): the Google token itself, for its hour, as before
                    set_cookie = _cookie(SESSION_COOKIE, TOKEN_TAG + token, TOKEN_SECONDS, "Lax")
                result = None
    if result is not None:
        signin_rejected(result)
    headers = [(k, v) for k, v in SECURITY_HEADERS.items()] + [("Location", "/")]
    if set_cookie:
        headers.append(("Set-Cookie", set_cookie))
    return "", 303, headers


_signin_rejects = {"count": 0, "said": 0.0}


def signin_rejected(result):
    """Count a sign-in answer that wasn't accepted. Anyone can cause these without a key (the
    attempt cookie and state are values the caller picks), so they never go into the owner's log
    viewer, where they could push real entries out, and Cloud Logging gets one line a minute at most."""
    with _signin_lock:
        _signin_rejects["count"] += 1
        now = time.time()
        if now - _signin_rejects["said"] < 60:
            return
        count, _signin_rejects["count"], _signin_rejects["said"] = _signin_rejects["count"], 0, now
    print(f"sign-in: {count} answer(s) not accepted in the last minute (latest: {result})")


_signin_lock = threading.Lock()


def not_found():
    """The 404 for an address a browser may be looking at (anything outside /api/): one fixed
    page, the same whatever the reason. A sign-in that took too long ends here, hence the button."""
    return NOT_FOUND_PAGE, 404, dict(ERROR_HEADERS)


def wrong_method():
    """The 405 for a public address (the page, the privacy note, a static file) asked for with
    anything but GET or HEAD. Those addresses are no secret, so saying they exist tells nobody anything;
    the API and the sign-in callback keep their plain 404 for a wrong method."""
    return WRONG_METHOD_PAGE, 405, {**ERROR_HEADERS, "Allow": "GET, HEAD"}


def signout():
    body, code, headers = _json(200, {"message": "Signed out."})
    headers["Set-Cookie"] = _cookie(SESSION_COOKIE, "", 0, "Lax")
    return body, code, headers


_caller = threading.local()   # this request's signed-in account (email_key), for per-account limits


def caller_account():
    """The signed-in account of the request being answered (set by caller_role), or None."""
    return getattr(_caller, "account", None)


def caller_role(request):
    """THE authorisation check: (role, sign-in) for a request.

    role is one of None (no valid page key), "friend", "moderator", "owner".
    The key only opens the page; the role is the Google account's:

    owner      signed in with an account in OWNER_EMAILS
    moderator  signed in with an account in MODERATOR_EMAILS, or one the owner added on the
               page (read again at least every ROLES_CACHE_SECONDS, so a removal is prompt)
    friend     the key and nothing more: not signed in, signed in as anyone
               else, or the sign-in ran out

    What a role may do is PERMS, below; nothing else decides it.

    sign-in is what the page is told about signing in: {"state"}, where state
    is google_account()'s, plus "denied" for an account that is nobody here.
    It is None when sign-in isn't configured: then nobody is offered it, and a
    token is never even looked at.
    """
    _caller.account = None
    if not key_ok(request.headers.get("X-Key")):
        return None, None
    if not SIGNIN_READY:
        return "friend", None
    state, email = session_account(request)
    role = "friend"
    if state == "ok":
        key = email_key(email)
        _caller.account = key
        if key in OWNER_KEYS:
            role = "owner"
        elif key in SEED_KEYS or key in page_moderator_keys():
            role = "moderator"
        else:
            state = "denied"
    return role, {"state": state}


# ---- Moderators the owner adds on the page -----------------------------------------
# Stored in roles.json in the state bucket (before that, the mc-roles metadata key, which is
# read once to make it and then removed: the VM never needs these addresses), as
# {"v": 1, "moderators": [addresses], "history": [{"at", "op": "add"|"remove", "email"}]}.
# Its own object, not part of settings.json: rolling the settings back never brings back a
# removed moderator. Without a state bucket (the tests' default) it is still mc-roles.
# Web chat (functions/chat.py) keeps two more things there: "names": {address: Minecraft name}, the
# name each moderator chats as, and "chat_off": true while the owner has sending from the page off.
# Merged with moderator_emails from terraform.tfvars: those stay until they are taken out there.
ROLES_KEY = "mc-roles"
MAX_MODERATORS = 20          # tfvars and page together
ROLE_HISTORY = 20            # changes kept for Activity
ROLES_CACHE_SECONDS = 5      # how stale the list a role check uses can be
EMAIL_RE = re.compile(r"[a-z0-9._%+-]{1,64}@[a-z0-9-]{1,63}(\.[a-z0-9-]{1,63}){0,8}\.[a-z]{2,24}\Z")
EMPTY_ROLES = {"moderators": [], "history": [], "names": {}, "chat_off": False}
# What the role check uses: [time, list]. The time is when the read that produced it STARTED
# (or, for the owner's own change, when the write finished): a read that started earlier can't
# replace it, so the cache never moves backwards (a status poll racing a removal can't bring the
# removed moderator back).
_roles_cache = [0.0, None]
_roles_lock = threading.Lock()
_roles_record = state.Record(_store, ROLES_OBJECT, ROLES_CACHE_SECONDS)


def clean_email(value):
    """A plain address, lowercased and trimmed, or None. Nothing else is ever stored or compared."""
    if not isinstance(value, str):
        return None
    email = value.strip().lower()
    return email if len(email) <= 254 and EMAIL_RE.fullmatch(email) and ".." not in email else None


def parse_roles(raw):
    """mc-roles, validated again on every read (anything odd is dropped, never trusted)."""
    try:
        r = json.loads(raw) if raw else None
    except ValueError:
        r = None
    if not isinstance(r, dict) or r.get("v") != 1:
        return {"moderators": [], "history": [], "names": {}, "chat_off": False}
    mods, seen = [], set()
    for e in r.get("moderators") if isinstance(r.get("moderators"), list) else []:
        e = clean_email(e)
        if e and email_key(e) not in seen and email_key(e) not in OWNER_KEYS and len(mods) < MAX_MODERATORS:
            seen.add(email_key(e))
            mods.append(e)
    history = []
    for h in r.get("history") if isinstance(r.get("history"), list) else []:
        if (isinstance(h, dict) and h.get("op") in ("add", "remove") and clean_email(h.get("email"))
                and _int(h.get("at"), 1, 2**40)):
            history.append({"at": h["at"], "op": h["op"], "email": clean_email(h["email"])})
    # A name only for somebody who is a moderator now (here or in terraform.tfvars): removing one drops theirs.
    names = chat.clean_names(r.get("names"), (seen | SEED_KEYS) - OWNER_KEYS, clean_email, email_key, USER_RE, OWNER_MC_NAME)
    return {"moderators": mods, "history": history[:ROLE_HISTORY], "names": names, "chat_off": r.get("chat_off") is True}


def roles_doc(roles):
    """The roles document as it is stored, from its parts (what parse_roles returns, changed).
    What is stored is what reads back: nothing invalid, and no name for somebody who isn't a
    moderator any more. The chat's two keys are there only when they say something, so a
    deployment without web chat stores exactly {"v", "moderators", "history"}."""
    r = parse_roles(json.dumps({**roles, "v": 1}))
    return {"v": 1, "moderators": r["moderators"], "history": r["history"],
            **({"names": r["names"]} if r["names"] else {}), **({"chat_off": True} if r["chat_off"] else {})}


def roles_text(inst=None, fresh=False):
    """(raw roles document, generation). roles.json, made on the first read from mc-roles (or
    empty); sync_config then takes mc-roles out of the metadata. No state bucket: mc-roles itself
    (generation None). A roles.json that isn't valid stays as it is and counts as nobody
    (parse_roles): it is never made again from mc-roles. Raises ComputeError."""
    if not STATE_BUCKET:
        return metadata_items(inst or get_instance()).get(ROLES_KEY), None
    try:
        text, gen = _roles_record.get(fresh)
        if text is not None:
            return text, gen
        inst = inst or get_instance()
        doc = roles_doc(parse_roles(metadata_items(inst).get(ROLES_KEY)))   # the chat's names and switch come along
        try:
            gen = _roles_record.put(doc, 0)
        except state.Conflict:   # made meanwhile
            text, gen = _roles_record.get(fresh=True)
            return text, gen
        # mc-roles itself comes off the VM in sync_config (the next status check), under _action_lock.
        print("roles: moved the moderator list into the state bucket")  # Cloud Logging; no address
        return config_json(doc), gen
    except state.Unavailable as exc:
        raise SettingsUnavailable(f"roles.json: {exc}") from None


def _drop_metadata_roles(inst):
    """Take mc-roles out of the VM's metadata (roles.json has them). Best effort: the page never
    reads it again, and sync_config tries again. Returns the instance as it now is."""
    if ROLES_KEY not in metadata_items(inst):
        return inst
    try:
        set_metadata_key(inst, ROLES_KEY, None)
        return get_instance()
    except ComputeError as exc:
        log_event("warn", f"moderators: couldn't take the old list out of the VM's metadata yet ({type(exc).__name__})")
        return inst


def save_roles(inst, doc, gen):
    if not STATE_BUCKET:
        set_metadata_key(inst, ROLES_KEY, config_json(doc))
        return
    try:
        _roles_record.put(doc, gen)
    except state.Conflict:
        raise SettingsConflict("roles.json changed since it was read") from None
    except state.Unavailable as exc:
        raise SettingsUnavailable(f"roles.json: {exc}") from None


def page_roles(inst=None):
    """The moderators added on the page.

    With `inst` (an instance read earlier, to show the list): parsed from it, and the cache is
    left alone. Without: the list the role check uses, read at most every ROLES_CACHE_SECONDS.
    If it can't be read, nobody added on the page is a moderator (fails closed)."""
    if inst is not None:
        try:
            return parse_roles(roles_text(inst)[0])
        except ComputeError as exc:
            log_event("error", f"moderator list: couldn't read it ({type(exc).__name__})")
            return EMPTY_ROLES
    with _roles_lock:
        if _roles_cache[1] is not None and time.time() - _roles_cache[0] < ROLES_CACHE_SECONDS:
            return _roles_cache[1]
    started = time.time()
    try:
        raw = roles_text(fresh=True)[0]
    except Exception as exc:  # noqa: BLE001 - a role check must never crash the request
        log_event("error", f"moderator list: couldn't read it ({type(exc).__name__}); page-added moderators are friends until it can be read")
        return EMPTY_ROLES
    roles = parse_roles(raw)
    with _roles_lock:
        if _roles_cache[1] is not None and _roles_cache[0] > started:
            return _roles_cache[1]   # the owner changed the list while this read was out: theirs is newer
        _roles_cache[:] = [started, roles]
        return roles


def remember_roles(roles):
    """After the owner's own change: the role check uses the new list from now on."""
    with _roles_lock:
        _roles_cache[:] = [time.time(), roles]


def change_roles(inst, roles, gen):
    """The one way a change to the roles document is saved (moderators here; the chat's names
    and switch in functions/chat.py): as roles_doc() shapes it, through save_roles (the record
    with its generation, or mc-roles when there is no state bucket), and the role check uses
    it from now on. `gen`: from the roles_text(fresh=True) the change was made from. Caller
    holds _action_lock. Raises SettingsConflict / SettingsUnavailable, nothing written."""
    doc = roles_doc(roles)
    save_roles(inst, doc, gen)
    remember_roles(parse_roles(json.dumps(doc)))


def page_moderator_keys():
    return {email_key(e) for e in page_roles()["moderators"]} if SIGNIN_READY else set()


def roles_change(role, body):
    """POST /api/roles {"action": "add"|"remove", "email"}: the owner adds or removes a moderator.

    Takes effect at once (the next role check reads the new list). Owners, and moderators set
    in terraform.tfvars, can't be changed here."""
    no = denied(role, "roles.manage", "change the moderators")
    if no:
        return no
    if not SIGNIN_READY:
        return _bad("Google sign-in isn't set up.", 409)
    if body.get("action") == "link":   # a moderator's Minecraft name, for web chat
        return CHAT.link(role, body)
    action, email = body.get("action"), clean_email(body.get("email"))
    if action not in ("add", "remove"):
        return _bad("Bad request.")
    if email is None:
        return _bad("That doesn't look like an e-mail address.")
    key = email_key(email)
    if key in OWNER_KEYS:
        return _bad("That's an owner's address. Owners are set only in terraform.tfvars.")
    if key in SEED_KEYS:
        return _bad("Already a moderator, set in terraform.tfvars." if action == "add" else
                    "This moderator is set in terraform.tfvars: take them out of moderator_emails there and apply.", 409)
    with _action_lock:
        inst = get_instance()
        raw, gen = roles_text(inst, fresh=True)
        roles = parse_roles(raw)
        mods = roles["moderators"]
        listed = [m for m in mods if email_key(m) == key]
        if action == "add":
            if listed:
                return 200, {"message": "Already a moderator.", **describe(inst, role)}
            if len(SEED_KEYS) + len(mods) >= MAX_MODERATORS:
                return _bad(f"That's the maximum of {MAX_MODERATORS} moderators. Remove one first.", 409)
            mods = mods + [email]
        else:
            if not listed:
                return _bad("That address isn't a moderator.", 404)
            email = listed[0]
            mods = [m for m in mods if email_key(m) != key]
        history = ([{"at": int(time.time()), "op": action, "email": email}] + roles["history"])[:ROLE_HISTORY]
        # dict(roles, ...): the chat's names and switch stay; a removed moderator's name goes (roles_doc).
        change_roles(inst, dict(roles, moderators=mods, history=history), gen)
        print(f"roles: the owner {'added' if action == 'add' else 'removed'} a moderator")  # Cloud Logging; no address
        done = f"{email} is now a moderator." if action == "add" else f"{email} is no longer a moderator."
        inst = get_instance()
        if action == "remove":
            try:   # what they had queued is dropped with the role (see settle_queue)
                inst = _settle_locked(inst)
            except Exception as exc:  # noqa: BLE001 -- the removal itself is done
                log_event("error", f"queue check: {exc}")
        return 200, {"message": done, **describe(inst, role)}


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
    "world.create": _STAFF,         # needs nothing owner-only: the form posts its own seed and settings
    "world.delete": _OWNER,
    "queue.cancel.any": _OWNER,     # cancel a queued new world or download someone else asked for
    "world.rename": _STAFF,         # change a world's display name (its folder never changes)
    "worlds.detail": _OWNER,        # seeds, sizes, disk use
    "players": _STAFF,              # see the allowlist; add players, remove ordinary players
    "players.ops": _OWNER,          # make or unmake operators, remove an operator or the owner's own entry
    "online.names": _STAFF,         # friends too if SHOW_ONLINE_NAMES
    "logs": _STAFF,
    "activity": _STAFF,
    "budget.view": _OWNER,
    "budget.override": _OWNER,      # start despite the budget lock
    "roles.view": _OWNER,           # the moderator list, and the record of changes to it
    "roles.manage": _OWNER,         # add or remove a moderator on the page (not one set in terraform.tfvars)
    "dns.error": _OWNER,            # why the fixed name (DuckDNS) couldn't be updated
    "errors.detail": _OWNER,        # cloud errors in technical words (function logs); others get FRIEND_ERROR
    # Backups: moderators may look at the list, take one now and download the current world.
    "backup.list": _STAFF,
    "backup.now": _STAFF,
    "backup.restore": _OWNER,
    "backup.export": _STAFF,        # zip the current world and download it
    # The world map (stage 1). Everything on it by default is something a player could already
    # know by having been there: explored terrain, world spawn, portals people built.
    "map.view": _ALL,               # the map of the current world
    "map.beds": _STAFF,             # beds point at people's bases: never sent to friends
    "map.positions": _STAFF,        # where online players are; friends too if the setting says so (positions_shown, may())
    # The map's settings (Server settings > Map). Never on the map itself.
    "map.spoilers.set": _OWNER,     # a world's "Allow spoilers on the map" (stored with the world; a new world starts off).
    #                                 While it is on, whoever has map.view may ask for that world's seed
    #                                 (map_seed: one endpoint, which checks the setting on every request).
    "map.positions.set": _OWNER,    # "Show player positions to friends", for every world
    # Waypoints on the map. Seeing them needs no line: whoever may open the page sees them.
    "waypoints.add": _STAFF,        # drop a pin on the page; friends add in the game with !save
    "waypoints.remove": _STAFF,     # remove any waypoint on the page (moderation)
    "waypoints.edit": _STAFF,       # change any waypoint's icon and display on the page; its maker does in the game with !wp
    "waypoints.presets.set": _OWNER,   # a world's presets: the +words players type with !save
    # Web chat (functions/chat.py).
    "chat.read": _STAFF,            # signed-in staff only, whatever SHOW_ONLINE_NAMES says: the link alone never shows chat
    "chat.send": _STAFF,            # and only with a Minecraft name linked to the account
    "chat.off": _OWNER,             # the switch that stops sending from the page for everyone
}


def may(role, perm, cfg=None):
    """May `role` do `perm`? Unknown permissions raise; unknown roles may do nothing. `cfg`: the
    settings, which one answer depends on (map.positions for a friend); without them it is no."""
    allowed = PERMS[perm]
    if (perm == "world.switch" and FRIENDS_CAN_SWITCH) or (perm == "map.positions" and positions_shown(cfg)):
        allowed = _ALL
    return role in allowed


def denied(role, perm, what):
    """None if `role` may do `perm`, else the 403 (code, body) to answer with."""
    if may(role, perm):
        return None
    who = "the owner" if PERMS[perm] == _OWNER else "the owner or a moderator"
    return 403, {"error": f"Only {who} can {what}."}


def account_id(key):
    """An opaque name for a signed-in account (`key`: its email_key): says nothing about the
    address and can't be turned back into it without the page key. The page keeps drafts under it."""
    return hmac.new(START_TOKEN.encode(), b"draft:" + key.lower().encode(), hashlib.sha256).hexdigest()[:16]


def author_id(key):
    """Who asked for a queued request, as stored with it in the VM's metadata (`key`: the
    account's email_key). A plain hash, not tied to the page key: rotating the start link must
    not orphan what is queued. (It is never sent to a browser; the metadata it sits in already
    holds the moderators' addresses.)"""
    return hashlib.sha256(b"mc-queue:" + key.lower().encode()).hexdigest()[:16]


def staff_ids():
    """The author_id of everyone who is an owner or a moderator right now."""
    return {author_id(k) for k in OWNER_KEYS | SEED_KEYS | page_moderator_keys()}


def caller_id():
    return author_id(caller_account()) if caller_account() else None


def may_cancel(role, by):
    """A queued request is taken back by whoever asked for it, or by the owner."""
    return may(role, "queue.cancel.any") or (by is not None and by == caller_id())


def permissions(role, cfg=None):
    return sorted(p for p in PERMS if may(role, p, cfg))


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
        name_usable = bool(fixed and (name_ok or _dns["ever_ok"]))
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
        "fixed_name_set": bool(fixed),   # configured (layout only); the name itself is sent once it works
        "spot": (inst.get("scheduling") or {}).get("provisioningModel") == "SPOT",
        "budget_locked": labels.get(LOCK_LABEL) == "true",
        "started": inst.get("lastStartTimestamp") if status in RUNNING_STATES else None,
        "role": role,
        "world": cfg["world"],
        "world_title": world_title(cfg, cfg["world"]),
        "ready": bool(ping) and not (phase and phase["name"] in ("warn", "stopping")),
        "online": ping["online"] if ping else None,
        "max": ping["max"] if ping else None,
        "version": f"Minecraft {ping['version']}" if ping and ping.get("version") else None,
        "profile": PROFILE,
        "mc": dict(MC_NEEDS),
        "autostop_minutes": AUTOSTOP_MINUTES,
        "phase": phase,
        # How far this start has got (fixed codes and seconds; the same for every role).
        "boot": boot_view(inst) if running else None,
        # The agent's report: has it picked up the latest settings, and which
        # world is actually running? (None until it reports after a boot.)
        "agent": fresh,
        "pending": bool(fresh and (gs["rev"] or 0) < cfg["rev"]),
        "running_world": gs["world"] if fresh else None,
        "running_world_title": world_title(cfg, gs["world"]) if fresh and gs["world"] else None,
        "friends_can_switch": FRIENDS_CAN_SWITCH,
        "restoring": restoring_now(inst, ask=dns),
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
    # The server stopped by itself and the VM is still on: the page offers Start (which wakes it).
    out["resting"] = bool(fresh and gs["down"] and not ping)
    # The map: is it set up, and is the VM drawing it right now? (Fixed codes; the same for everyone.)
    # Stop server was pressed and the VM's agent is stopping the game server (it has not gone down
    # yet): the page says so instead of READY.
    asked = metadata_items(inst)
    out["halting"] = bool(running and fresh and not gs["down"]
                          and 0 <= time.time() - parse_wake(asked.get(STOP_KEY)) < STOP_WINDOW
                          and parse_wake(asked.get(STOP_KEY)) > parse_wake(asked.get(WAKE_KEY)))
    if dns:
        map_tick(inst, asked, out["halting"])
    mapv = gs["mapv"] if fresh else 0
    if mapv:
        _map_live[0] = mapv          # map_docs reads the index again when this moves
    # v: changes when the map does (an open map page asks for the details again and fetches only
    # the tiles whose version moved). live: minutes between updates while the server runs; 0 = only
    # when it stops.
    out["map"] = {"on": map_ready(), "job": gs["map"]["state"] if fresh and gs["map"] else None,
                  "v": mapv, "live": MAP_LIVE_MINUTES}
    if may(role, "map.positions", cfg):
        # Where the online players are, for the map: only names on the allowlist that are shown
        # as online above, only while the report is from this boot and less than a minute old.
        pos = _pos_cache[0]
        shown = {n.lower() for n in names}
        out["positions"] = ([p for p in pos["players"] if p["name"].lower() in shown]
                            if pos and live and time.time() - pos["at"] < 90
                            and pos["at"] >= _parse_ts(inst.get("lastStartTimestamp")) else [])
    out["can"] = permissions(role, cfg)
    if may(role, "map.positions.set"):
        # For Server settings > Map. "names": whether friends are shown who is online at all
        # (show_online_names_to_friends); without that the switch changes nothing for them.
        out["friends_positions"] = {"on": positions_to_friends(cfg), "names": SHOW_ONLINE_NAMES}
    out["chat"] = CHAT.status(inst, role, cfg, page_roles(inst), tick=dns)   # None: web chat isn't set up
    # Sizes and last-played come from the VM. With no report from this boot, the last one
    # seen is shown with its time: only for those figures, never to list or act on a world.
    kept = None if gs else last_world_report()
    rep = gs or kept
    on_disk = {w["name"]: w for w in (rep["worlds"] if rep else [])}
    if may(role, "worlds.detail") or may(role, "world.switch"):
        out["worlds_report"] = {"at": rep["at"], "live": not kept} if rep and rep["at"] else None
    if may(role, "worlds.detail"):
        worlds = []
        for name, w in cfg["worlds"].items():
            d = on_disk.get(name, {})
            worlds.append({"name": name, "title": world_title(cfg, name),
                           **{k: w[k] for k in ("seed", "mode", "difficulty", "level_type", "hardcore")},
                           "presets": waypoints.presets_of(w), "presets_own": "presets" in w,
                           "map_spoilers": w.get("map_spoilers") is True,
                           "mb": d.get("mb"), "played": d.get("played")})
        for name, d in ({} if kept else on_disk).items():
            if name not in cfg["worlds"] and name not in cfg["delete"]:
                worlds.append({"name": name, "title": default_title(name), "seed": "", "mode": "survival", "difficulty": "normal",
                               "level_type": "normal", "hardcore": False, "mb": d["mb"], "played": d["played"],
                               "found_on_disk": True})
        out.update({"worlds": worlds, "disk": rep["disk"] if rep else None})
    elif may(role, "world.switch"):
        out["worlds"] = [{"name": n, "title": world_title(cfg, n), "played": on_disk.get(n, {}).get("played")}
                         for n in cfg["worlds"]]
    if may(role, "players"):
        # "protected": this caller can't remove or change the entry (an operator, or the owner's own).
        out["players"] = [dict(p, protected=True) if player_protected(role, p) else p for p in cfg["players"]]
        # Shown to whoever can act on it (switch worlds, change players).
        out["agent_error"] = (with_detail(AGENT_ERRORS[gs["error"]].format(world=world_title(cfg, cfg["world"])), gs["error"], role)
                              if fresh and gs["error"] else None)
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
    # What was asked for while the server was off and runs when it is up (one of each kind).
    queued = {}
    # "cancel": may this caller take it back (whoever asked, or the owner). Who asked is not sent.
    if may(role, "world.create"):
        q = world_queued(inst, cfg, gs)
        if q:
            queued["create"] = {"name": q["name"], "title": q["title"], "state": q["state"], "cancel": may_cancel(role, q["by"])}
    if may(role, "backup.export"):
        q = export_queued(inst, gs)
        if q:
            queued["export"] = {"id": q["id"], "title": world_title(cfg, q["world"]), "state": q["state"],
                                "cancel": may_cancel(role, q["by"])}
    if may(role, "world.create") or may(role, "backup.export"):
        dropped = [{"kind": d["kind"], "title": d["title"], "why": DROPPED_WHY} for d in _dropped
                   if time.time() - d["at"] < DROPPED_SHOWN_SECONDS]
        if dropped:
            queued["dropped"] = dropped
        out["queued"] = queued
    if may(role, "dns.error"):
        out["dns_error"] = DNS_ERRORS[dns_error] if fixed and dns_error else None
    if may(role, "roles.view"):
        # Owner addresses are never sent. "tfvars": set in terraform.tfvars (removed only there).
        added = page_roles(inst)
        out["moderators"] = ([{"email": e, "tfvars": True} for e in sorted(MODERATOR_EMAILS)]
                             + [{"email": e, "tfvars": False} for e in sorted(added["moderators"])
                                if email_key(e) not in SEED_KEYS])
        CHAT.moderators(out["moderators"], added, cfg)   # + "mc", "mc_ok": the name each chats as
        out["role_changes"] = added["history"]
        out["max_moderators"] = MAX_MODERATORS
    return out


def world_disk_attached(inst):
    return any(d.get("deviceName") == WORLD_DEVICE for d in inst.get("disks") or [])


def restore_in_progress(inst, timeout=20):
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
        state = _clean_backup_list(call_backup("list", timeout=timeout))["restore"]
    except BackupError as exc:
        print(f"restore check: {exc}")
        return True
    if state and state["state"] == "pending":
        return True
    # Over: take the label off. If that fails the restore is still over; the label is just tried
    # again next time (never a failed status poll or start because of it).
    try:
        set_labels(inst, {k: v for k, v in labels.items() if k != RESTORE_LABEL})
        inst["labels"] = {k: v for k, v in labels.items() if k != RESTORE_LABEL}
        inst["labelFingerprint"] = get_instance().get("labelFingerprint")
    except ComputeError as exc:
        log_event("error", f"restore label clean-up: {exc}")
    return False


def check_rate_limit(inst):
    """None, or (message, retry_at): why a start is refused now, and when it would be allowed
    (epoch seconds; the page shows it in the visitor's own time)."""
    now = time.time()
    since_start = now - _parse_ts(inst.get("lastStartTimestamp"))
    if since_start < START_COOLDOWN:
        wait = START_COOLDOWN - since_start
        minutes = max(1, math.ceil(wait / 60))
        return (f"The server was switched on a few minutes ago and has stopped again. You can start it "
                f"again in about {minutes} minute{'' if minutes == 1 else 's'}.", int(now + wait) + 1)
    with _starts_lock:
        _starts[:] = [t for t in _starts if now - t < 3600]
        if len(_starts) >= MAX_STARTS_PER_HOUR:
            at = int(min(_starts) + 3600) + 1
            return (f"The server has been started {len(_starts)} times in the last hour. "
                    f"Try again after {time.strftime('%H:%M', time.gmtime(at))} UTC.", at)
        _starts.append(now)
    return None


# What everyone but the owner is told when the cloud side fails: the technical wording (function
# logs) is for the person who runs the project.
FRIEND_ERROR = "Something went wrong on our side. Try again in a minute. If it keeps happening, tell the owner."

# The status says "restoring" while a backup is being put back. The VM's restore label is only
# taken off once someone asks (restore_in_progress), so the status asks too, at most this often.
RESTORE_RECHECK = 30
_restore_seen = {"at": 0.0, "pending": False}
_restore_check_lock = threading.Lock()   # one check at a time; concurrent polls use the last answer


def restoring_now(inst, ask=False):
    """Is a restore running? ask=True (the status poll) may ask the backup function, rate-limited."""
    if inst.get("status") != "TERMINATED":
        return False
    if not world_disk_attached(inst):
        return True
    if RESTORE_LABEL not in (inst.get("labels") or {}):
        return False
    if not ask:
        return True
    if time.time() - _restore_seen["at"] >= RESTORE_RECHECK and _restore_check_lock.acquire(blocking=False):
        try:
            if time.time() - _restore_seen["at"] >= RESTORE_RECHECK:   # not done meanwhile by another request
                _restore_seen.update(at=time.time(), pending=restore_in_progress(inst, timeout=5))
        except Exception as exc:  # noqa: BLE001 -- the status poll must answer whatever happens here
            log_event("error", f"restore check: {exc}")
        finally:
            _restore_check_lock.release()
    return _restore_seen["pending"]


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
            return 429, {"error": limited[0], "retry_at": limited[1]}
    return None


def do_start(inst, role):
    """Start the stopped VM (checks already passed). Caller holds _action_lock."""
    inst = sync_config(inst, must=True)   # never boots on anything but the saved settings (VM replaced, reset)
    if (inst.get("labels") or {}).get(LOCK_LABEL) == "true":  # owner override
        labels = dict(inst.get("labels") or {})
        labels.pop(LOCK_LABEL, None)
        set_labels(inst, labels)

    inst = hand_over_map_policy(inst)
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
            gs = guest_state() if status == "RUNNING" else None
            if guest_fresh(inst, gs) and gs["down"]:
                # The server stopped by itself and the VM hasn't switched off yet (it may be
                # drawing the map): ask the agent to start the server again. Never a wait.
                # The same gates as a start of the stopped VM: the budget lock, then the hourly cap.
                if (inst.get("labels") or {}).get(LOCK_LABEL) == "true" and not may(role, "budget.override"):
                    return 403, {"error": "Monthly budget reached; the owner has to start it."}
                now = int(time.time())
                if now - parse_wake(metadata_items(inst).get(WAKE_KEY)) > 30:   # else: already asked, a press changes nothing
                    if not may(role, "start.unlimited"):
                        limited = check_rate_limit(dict(inst, lastStartTimestamp=None))   # the hourly cap only
                        if limited:
                            return 429, {"error": limited[0], "retry_at": limited[1]}
                    set_metadata_key(inst, WAKE_KEY, json.dumps({"v": 1, "at": now}, separators=(",", ":")))
                return 200, {"message": "Starting the server again.", "waking": True, **describe(inst, role, gs=gs)}
            return 200, {"message": "Already running.", **describe(inst, role)}
        if status in BUSY_STATES:
            return 409, {"error": f"Server is {status.lower()}; try again in a minute."}
        err = start_checks(inst, role)
        if err:
            return err
        note = do_start(inst, role)
        return 200, {"message": "Starting. Minecraft is usually ready 2-5 minutes after the VM is up." + note,
                     **describe(get_instance(), role)}


STOP_AUTO = 180            # Stop was asked of the agent and the server is still up after this long: the VM is stopped
MAP_TICK_SECONDS = 600     # how often a status request looks at the upload policy of a running VM
_map_tick = [0.0]


def map_tick(inst, items, halting):
    """From GET /api/status, for a VM that is running. Two things nobody may have to press for:
    - Stop server was asked of the VM's agent and the game server is still up STOP_AUTO seconds
      later (the agent is gone, or could not do it): the VM is stopped as Stop used to do it.
    - The upload policy for the map is signed at Start and lasts two days. On a long session it
      is replaced when under half a day is left, so the map does not quietly stop updating.
    Never in the way of the status answer."""
    now = time.time()
    try:
        if halting and now - parse_wake(items.get(STOP_KEY)) > STOP_AUTO:
            if _action_lock.acquire(blocking=False):
                try:
                    log_event("warn", "stop: the server was not stopped by the VM's agent; stopping the VM")
                    kick_logs()
                    kick_backup()
                    _api("POST", f"{INSTANCE_URL}/stop")
                finally:
                    _action_lock.release()
            return
        if inst.get("status") == "RUNNING" and map_ready() and now - _map_tick[0] > MAP_TICK_SECONDS:
            _map_tick[0] = now
            hand_over_map_policy(inst, least=maps.POLICY_SECONDS / 4)
    except Exception as exc:  # noqa: BLE001
        log_event("warn", f"map tick: {type(exc).__name__}")


def stop_vm(role):
    with _action_lock:
        inst = get_instance()
        if inst.get("status") in ("TERMINATED", "STOPPING"):
            return 200, {"message": "Already stopped.", **describe(inst, role)}
        kick_logs()    # save the log tail: guest attributes don't survive a stop
        kick_backup()  # let the backup function note the latest change marker before it's gone
        # With the map on and the VM's agent answering, the agent is asked to stop the server: it
        # saves the world, draws the map (as after an idle stop) and then switches the VM off.
        # Start brings the server straight back meanwhile. If the server is already down (the map
        # is being drawn), or the agent has not acted on an earlier ask, the VM itself is stopped.
        gs = guest_state() if inst.get("status") == "RUNNING" else None
        if map_ready() and guest_fresh(inst, gs) and not gs["down"]:
            now = int(time.time())
            items = metadata_items(inst)
            asked = now - parse_wake(items.get(STOP_KEY))
            # (A request from before the last Start was answered by that start: it no longer counts.)
            if not 0 <= asked < STOP_WINDOW or parse_wake(items.get(STOP_KEY)) <= parse_wake(items.get(WAKE_KEY)):
                try:
                    set_metadata_key(inst, STOP_KEY, json.dumps({"v": 1, "at": now}, separators=(",", ":")))
                    inst, asked = get_instance(), 0
                except Exception as exc:  # noqa: BLE001 - Stop must stop: fall back to the VM itself
                    print(f"stop: could not ask the agent ({exc}); stopping the VM")
                    asked = STOP_GIVE_UP
            if asked < STOP_GIVE_UP:
                return 200, {"message": "Stopping: the world is saved and the map drawn, then the server switches off "
                                        "(a few minutes). Start brings it straight back.",
                             "stopping": True, **describe(inst, role, gs=gs)}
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
                if guest_fresh(inst, gs) and gs["down"]:   # the server has stopped itself: Start wakes it
                    return 200, {"message": f"{world_title(cfg, name)} is the current world. Press Start to play.",
                                 **describe(inst, role, gs=gs, cfg=cfg)}
                return 200, {"message": f"Already playing {world_title(cfg, name)}.", **describe(inst, role, gs=gs, cfg=cfg)}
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
                                  f"Switching to {world_title(cfg, name)}.")


def guest_fresh(inst, gs):
    """Is `gs` (the VM's report) current: recent, and from this boot of the server?"""
    return bool(inst.get("status") == "RUNNING" and gs and time.time() - gs["at"] < STATE_FRESH
                and gs["at"] >= _parse_ts(inst.get("lastStartTimestamp")))


def world_create(role, body):
    """Make a new world and switch to it (starting the server if it is off).

    The page sends the display name; the folder is chosen here (world_folder) and nobody types
    it. This works with the server off: the settings are the queue. They are saved, the VM is
    started, and its agent makes the world when it is up (once: the settings say what exists,
    so nothing runs twice). describe() reports it as "queued" until the VM has made it, and
    world_create_cancel takes it back before then.

    `name` (a folder name) is still accepted from other clients, with the old rule: without
    the VM's current report that the name is free, only the owner may use it."""
    no = denied(role, "world.create", "create worlds")
    if no:
        return no
    name, given = body.get("name"), body.get("name") is not None
    if given and not valid_world_name(name):
        return _bad("World names are 2-32 lowercase letters, digits and dashes, and can't be a reserved folder name.")
    title = body.get("title") if body.get("title") is not None else ""
    if not isinstance(title, str) or (title.strip() and not clean_title(title)):
        return _bad(TITLE_RULES)
    if not given and not clean_title(title):
        return _bad("Give the world a name.")
    w = clean_world({"seed": body.get("seed", ""), "mode": body.get("mode"), "difficulty": body.get("difficulty"),
                     "level_type": body.get("level_type"), "hardcore": body.get("hardcore", False),
                     "created": int(time.time()), "title": clean_title(title) or default_title(name)})
    if not w:
        return _bad("Check the seed (a number, or up to 32 letters, digits, - and _), mode, difficulty and type.")
    with _action_lock:
        inst = get_instance()
        cfg, _ = load_config(inst)
        gs = guest_state() if inst.get("status") == "RUNNING" else None
        fresh = guest_fresh(inst, gs)
        # A folder copied onto the disk by hand isn't in the settings, and only the VM's report
        # from this boot shows it. Creating a world with its name would use that folder, which
        # is adopting it (owner only). So for a name somebody chose, without a current report
        # only the owner may create. A name chosen here is marked "new" instead: the VM itself
        # refuses to use a folder it didn't make for it, so it needs no report and can be queued.
        if given and not may(role, "world.adopt") and not fresh:
            return _bad("Start the server first (and wait until it's ready): it checks that no folder "
                        "on its disk has that name before a new world can be made.", 409)
        cfg = _prune_deletes(cfg, gs)
        if title_taken(cfg, w["title"]):
            return _bad(TITLE_TAKEN, 409)
        if len(cfg["worlds"]) >= MAX_WORLDS:
            first = "Delete one first." if may(role, "world.delete") else "Ask the owner to delete one first."
            return _bad(f"That's the maximum of {MAX_WORLDS} worlds. {first}", 409)
        if not given:
            # Everything known to be on the disk: the settings, deletions not finished, and the
            # VM's last report (kept while it is off). What can't be known here, the VM checks.
            rep = gs or last_world_report() or {}
            taken = (set(cfg["worlds"]) | set(cfg["delete"]) | {x["name"] for x in rep.get("worlds") or []}
                     | set(rep.get("others") or []))
            name = world_folder(w["title"], time.time(), taken)
            if not name:
                return _bad("Couldn't make a folder for that name. Try a different name.", 409)
            w = dict(w, new=True, prev=cfg["world"], **({"by": caller_id()} if caller_id() else {}))
        if name in _known_worlds(cfg, gs) or name in cfg["delete"]:
            return _bad("A world with that name already exists (or is still being deleted).", 409)
        if gs and name in gs["others"]:
            return _bad("The server already has a folder with that name. Pick another name.", 409)
        worlds = dict(cfg["worlds"], **{name: w})
        code, out = apply_world_change(inst, role, _prune_deletes(dict(cfg, world=name, worlds=worlds), gs),
                                       f"Creating {w['title']}.")
        return code, (dict(out, created=name) if code == 200 else out)


def new_world_state(inst, cfg, gs, name):
    """What is KNOWN about the folder of a world made on the page (one still marked "new").

    "made"     the VM reports the folder as one its agent made
    "foreign"  the VM reports a world in that folder that its agent did not make
    "unmade"   there is certainly no such world yet: the VM is up and reports none, or its
               agent has not run since the world was asked for (off, or not booted yet)
    "starting" the VM came up moments ago for the first time since the world was asked for,
               and its agent has written no report on this run yet
    "unknown"  anything else: the VM has run and stopped since, its report couldn't be read,
               its agent is quiet... Nothing here saw what it did

    Only what survives a restart of this function is used: the VM's own report from this boot,
    and the instance's start/stop times against the world's "created". The report kept in
    memory from before the VM stopped is NOT: it is empty after every cold start, and "nothing
    seen" must never read as "not made" (a made world would look cancellable). The "new" mark
    itself is the durable record: settle_queue takes it off once the folder is reported made."""
    if guest_fresh(inst, gs):
        for x in gs["worlds"]:
            if x["name"] == name:
                return "made" if x["made"] else "foreign"
        return "unmade"
    # Everything below errs towards "unknown" (which allows nothing destructive): a time that
    # is missing or can't be read proves nothing, and neither does a VM whose agent has gone quiet.
    status, asked = inst.get("status"), cfg["worlds"][name]["created"]
    started, stopped = _parse_ts(inst.get("lastStartTimestamp")), _parse_ts(inst.get("lastStopTimestamp"))
    never_stopped = not inst.get("lastStopTimestamp")   # a VM that has only ever been started has none
    if not started or not asked or (not stopped and not never_stopped) or stopped >= asked or status in BUSY_STATES:
        return "unknown"
    if status == "TERMINATED":
        # Off, and both its last start and its last stop are from before the world was asked for.
        return "unmade" if started < asked and stopped else "unknown"
    # Up or coming up. Its first run since the world was asked for, and no word from its agent
    # on this run yet: still starting. If it was already running when the world was asked for,
    # or its agent has reported on this run and then gone quiet, what it did since isn't known.
    if status in ("PROVISIONING", "STAGING"):
        return "unmade"     # not booted yet on this run: its agent can't have done anything
    # "starting" takes all of: it started after the world was asked for, it has only just come
    # up, and the look at its report succeeded and found none. A read that failed, a report
    # that couldn't be used, or silence long after the start say nothing about the folder.
    if (started < asked or gs or _guest_read[0] != "absent" or status != "RUNNING"
            or time.time() - started >= FIRST_REPORT_SECONDS):
        return "unknown"
    return "starting"


FIRST_REPORT_SECONDS = 600   # the agent reports within a minute or two of the VM coming up


def world_queued(inst, cfg, gs):
    """The creation that hasn't happened on the VM yet, or None: {"name", "title", "state", "by"}.

    "waiting": the VM isn't up yet; "running": it is up and hasn't made the world yet; "failed":
    it refused (a folder it didn't make has that name) and runs another world. None once the
    folder is made, and also when it isn't known (new_world_state): then nothing is claimed
    and nothing can be cancelled."""
    name = cfg["world"]
    w = cfg["worlds"].get(name) or {}
    if not w.get("new"):
        return None
    known = new_world_state(inst, cfg, gs, name)
    if known in ("made", "unknown"):
        return None
    if guest_fresh(inst, gs):
        failed = gs["error"] == "world_refused" and (gs["rev"] or 0) >= cfg["rev"] and gs["world"] != name
        state = "failed" if failed else "running"
    else:
        state = "waiting"
    return {"name": name, "title": world_title(cfg, name), "state": state, "by": w.get("by"), "known": known}


def _unqueue_world(cfg, name, gs):
    """cfg without the queued world `name`, the world that was current before current again.
    None if there is no other world to go back to."""
    worlds = {k: v for k, v in cfg["worlds"].items() if k != name}
    prev = cfg["worlds"][name].get("prev")
    back = prev if prev in worlds else (gs["world"] if gs and gs["world"] in worlds else None) or (sorted(worlds)[0] if worlds else None)
    return dict(cfg, world=back, worlds=worlds) if back else None


def world_create_cancel(role, body):
    """Take back a creation the VM hasn't carried out: the world leaves the settings and the
    world that was current before is current again. Only whoever asked for it, or the owner.
    Nothing is stopped: if the server was started for it, it comes up with the earlier world
    (and turns itself off when nobody joins)."""
    no = denied(role, "world.create", "create worlds")
    if no:
        return no
    name = body.get("name")
    if not valid_world_name(name):
        return _bad("That's not a valid world name.")
    with _action_lock:
        inst = get_instance()
        cfg, _ = load_config(inst)
        gs = guest_state() if inst.get("status") == "RUNNING" else None
        q = world_queued(inst, cfg, gs)
        if (not q and name == cfg["world"] and cfg["worlds"][name].get("new")
                and new_world_state(inst, cfg, gs, name) == "unknown"):
            # Never dropped on a guess: it may have been made (and played) already.
            return _bad("Can't tell if this world was made yet. Try again when the server reports in.", 409)
        if not q or q["name"] != name:
            return _bad("That world isn't waiting to be made any more.", 409)
        if not may_cancel(role, q["by"]):
            return _bad("Only whoever asked for that world, or the owner, can cancel it.", 403)
        if q["state"] == "running" and (gs["world"] == name or gs["phase"] != "idle"):
            return _bad("The server is already making that world. Delete it afterwards if you don't want it.", 409)
        back = _unqueue_world(cfg, name, gs)
        if not back:
            return _bad("There's no other world to go back to.", 409)
        cfg = save_config(inst, back)
        said = "Removed" if q["state"] == "failed" else "Cancelled"
        return 200, {"message": f"{said}. {q['title']} won't be made.", **describe(get_instance(), role, gs=gs, cfg=cfg)}


# Requests dropped because whoever asked lost their role first: told to the owner and moderators
# for a while (kept in memory only; the event log has it too).
DROPPED_SHOWN_SECONDS = 1800
DROPPED_WHY = "its author is no longer a moderator"
_dropped = []


def _note_dropped(kind, title):
    _dropped[:] = [d for d in _dropped if time.time() - d["at"] < DROPPED_SHOWN_SECONDS][-9:]
    _dropped.append({"kind": kind, "title": title, "at": int(time.time())})
    log_event("warn", f"queued {'new world' if kind == 'create' else 'download'} dropped: {DROPPED_WHY}")


def settle_queue(inst):
    """Keep the queue honest; called with every status check and after a moderator is removed.

    1. A world the VM reports as made stops being "new": the mark (with "prev" and "by") comes
       off in the settings, so "made" is remembered wherever this function restarts.
    2. A request whose author is no longer an owner or a moderator is dropped before the VM
       gets to it: a queued world leaves the settings, a queued download loses its upload link.
    Returns the instance to describe (read again if something was written). Never raises: a
    status check must answer."""
    try:
        cfg, _ = load_config(inst)
        if config_drift(inst, cfg):   # the VM's copy isn't the record (VM replaced, a failed copy, a rollback)
            with _action_lock:
                inst = sync_config(get_instance())
            cfg, _ = load_config(inst)
        queued_zip = parse_export(metadata_items(inst).get(EXPORT_KEY))
        if not any(w.get("new") for w in cfg["worlds"].values()) and not (queued_zip and queued_zip["by"]):
            return inst
        with _action_lock:
            inst = get_instance()
            return _settle_locked(inst)
    except Exception as exc:  # noqa: BLE001
        log_event("error", f"queue check: {exc}")
        return inst


def _settle_locked(inst):
    cfg, _ = load_config(inst)
    gs = guest_state() if inst.get("status") == "RUNNING" else None
    staff, changed, before = None, False, cfg   # before: for the name of a world that is dropped here
    worlds = dict(cfg["worlds"])
    for name, w in cfg["worlds"].items():
        if w.get("new") and new_world_state(inst, cfg, gs, name) == "made":
            worlds[name] = {k: v for k, v in w.items() if k not in ("new", "prev", "by")}
            changed = True
    cfg = dict(cfg, worlds=worlds)
    q = world_queued(inst, cfg, gs)
    # Dropped only on positive proof that the VM hasn't made it ("unmade"): never while it is
    # merely thought to be starting, and never when the VM is already on it.
    if (q and q["by"] and q["known"] == "unmade" and q["state"] != "failed"
            and not (q["state"] == "running" and (gs["world"] == q["name"] or gs["phase"] != "idle"))):
        staff = staff_ids()
        if q["by"] not in staff:
            back = _unqueue_world(cfg, q["name"], gs)
            if back:
                cfg, changed = back, True
                _note_dropped("create", q["title"])
    if changed:
        save_config(inst, cfg)
        inst = get_instance()
    z = export_queued(inst, gs)
    if z and z["by"] and z["by"] not in (staff if staff is not None else staff_ids()):
        _strip_export(inst, z)
        _note_dropped("export", world_title(before, z["world"]))
        inst = get_instance()
    return inst


TITLE_RULES = ("Display names are 1-32 characters: letters, digits, spaces, punctuation and emoji "
               "(no line breaks, control characters or \u00a7).")


def world_rename(role, body):
    """Change a world's display name. Only the settings change: no restart, no folder rename.

    An empty title goes back to the default (the folder name, capitalised)."""
    no = denied(role, "world.rename", "rename worlds")
    if no:
        return no
    name, title = body.get("name"), body.get("title")
    if not valid_world_name(name):
        return _bad("That's not a valid world name.")
    if not isinstance(title, str) or (title.strip() and not clean_title(title)):
        return _bad(TITLE_RULES)
    with _action_lock:
        inst = get_instance()
        cfg, _ = load_config(inst)
        if name not in cfg["worlds"]:
            return _bad("There's no world with that name.", 404)
        w = {k: v for k, v in cfg["worlds"][name].items() if k != "title"}
        new = clean_title(title)
        if new:
            w["title"] = new
        if title_taken(cfg, new or default_title(name), but=name):
            return _bad(TITLE_TAKEN, 409)
        if w == cfg["worlds"][name]:
            return 200, {"message": "No change.", **describe(inst, role, cfg=cfg)}
        cfg = save_config(inst, dict(cfg, worlds=dict(cfg["worlds"], **{name: w})))
        return 200, {"message": f"Renamed to {world_title(cfg, name)}.", **describe(get_instance(), role, cfg=cfg)}


def world_presets(role, body):
    """Set a world's waypoint presets: the +words players type with !save (waypoints.py).
    {"name", "presets": [[word, icon, display, name]]}; "presets": null goes back to the ones
    every world starts with. Only the settings change: no restart, and no waypoint that exists
    is touched (a waypoint doesn't remember its preset)."""
    no = denied(role, "waypoints.presets.set", "change a world's waypoint presets")
    if no:
        return no
    name, presets = body.get("name"), body.get("presets")
    if not valid_world_name(name):
        return _bad("That's not a valid world name.")
    if "presets" not in body:
        return _bad(waypoints.PRESET_RULES)
    new = None if presets is None else waypoints.clean_presets(presets)
    if presets is not None and new is None:
        return _bad(waypoints.PRESET_RULES)
    with _action_lock:
        inst = get_instance()
        cfg, _ = load_config(inst)
        if name not in cfg["worlds"]:
            return _bad("There's no world with that name.", 404)
        w = {k: v for k, v in cfg["worlds"][name].items() if k != "presets"}
        if new is not None and new != [list(p) for p in waypoints.DEFAULT_PRESETS]:
            w["presets"] = new
        if w == cfg["worlds"][name]:
            return 200, {"message": "No change.", **describe(inst, role, cfg=cfg)}
        cfg = save_config(inst, dict(cfg, worlds=dict(cfg["worlds"], **{name: w})))
        return 200, {"message": "Presets saved. Waypoints that exist keep their icon and display.",
                     **describe(get_instance(), role, cfg=cfg)}


def world_spoilers(role, body):
    """Set a world's "Allow spoilers on the map": {"name", "on": true or false}. Only the setting
    changes: no restart. Switched off, the world's seed.json is deleted from the bucket at once
    (after the setting is saved, so it is not served in between; also when it was off already)."""
    no = denied(role, "map.spoilers.set", "change a world's map settings")
    if no:
        return no
    name, on = body.get("name"), body.get("on")
    if not valid_world_name(name):
        return _bad("That's not a valid world name.")
    if not isinstance(on, bool):
        return _bad("Say on or off.")
    with _action_lock:
        inst = get_instance()
        cfg, _ = load_config(inst)
        if name not in cfg["worlds"]:
            return _bad("There's no world with that name.", 404)
        w = {k: v for k, v in cfg["worlds"][name].items() if k != "map_spoilers"}
        if on:
            w["map_spoilers"] = True
        if w == cfg["worlds"][name]:
            if not on:
                forget_seed(name)
            return 200, {"message": "No change.", **describe(inst, role, cfg=cfg)}
        cfg = save_config(inst, dict(cfg, worlds=dict(cfg["worlds"], **{name: w})))
        if not on:
            forget_seed(name)
        log_event("info", f"map: spoilers {'allowed' if on else 'no longer allowed'} for the world {name}")
        return 200, {"message": f"Spoilers {'allowed' if on else 'off'} for {world_title(cfg, name)}.",
                     **describe(get_instance(), role, cfg=cfg)}


def map_positions_set(role, body):
    """Set "Show player positions to friends", for every world: {"on": true or false}."""
    no = denied(role, "map.positions.set", "change the map's settings")
    if no:
        return no
    on = body.get("on")
    if not isinstance(on, bool):
        return _bad("Say on or off.")
    with _action_lock:
        inst = get_instance()
        cfg, _ = load_config(inst)
        if cfg.get("positions_to_friends") is on:     # (not saved yet: saved now, even if it is what Terraform says)
            return 200, {"message": "No change.", **describe(inst, role, cfg=cfg)}
        cfg = save_config(inst, dict(cfg, positions_to_friends=on))
        log_event("info", f"map: player positions {'shown to' if on else 'hidden from'} friends")
        return 200, {"message": "Saved.", **describe(get_instance(), role, cfg=cfg)}


def world_delete(role, body):
    no = denied(role, "world.delete", "delete worlds")
    if no:
        return no
    name, confirm = body.get("name"), body.get("confirm")
    if not valid_world_name(name) or not isinstance(confirm, str):
        return _bad("Type the world's name exactly to confirm.")
    with _action_lock:
        inst = get_instance()
        cfg, _ = load_config(inst)
        gs = guest_state() if inst.get("status") == "RUNNING" else None
        if name not in _known_worlds(cfg, gs):
            return _bad("There's no world with that name.", 404)
        # The name people know a world by is its display name: that is what is typed to confirm.
        if not typed_title(confirm, world_title(cfg, name)):
            return _bad("Type the world's name exactly to confirm.")
        if name == cfg["world"]:
            return _bad("That's the current world. Switch to another one first.", 409)
        cfg = _prune_deletes(cfg, gs)
        # A world made on the page whose folder the VM hasn't reported as its own (still "new").
        # Its files are only ever deleted on positive knowledge; "not seen" is not "not there".
        if cfg["worlds"].get(name, {}).get("new"):
            known = new_world_state(inst, cfg, gs, name)
            if known in ("unknown", "starting"):
                # It may or may not be on the disk, as the page's own or as somebody's folder.
                return _bad("Start the server first (and wait until it's ready): it checks what is on its disk "
                            "under that world before anything is deleted.", 409)
            if known in ("unmade", "foreign"):
                # Never made, or the folder there isn't the page's: only the settings go, and
                # nothing on the disk is deleted under that name.
                title = world_title(cfg, name)
                cfg = save_config(inst, dict(cfg, worlds={k: v for k, v in cfg["worlds"].items() if k != name}))
                forget_seed(name)
                why = ("It was never started, so there were no files to delete." if known == "unmade" else
                       "The folder the server has under it wasn't made by this page, so it was left alone.")
                return 200, {"message": f"Removed {title}. {why}", **describe(get_instance(), role, gs=gs, cfg=cfg)}
        if len(cfg["delete"]) >= MAX_DELETE:
            return _bad("Too many deletions are still pending. Start the server so they finish, then try again.", 409)
        try:
            note = pre_backup("pre-delete", strict=True)
        except BackupError as exc:
            print(f"backup before delete: {exc}")
            return _bad("Couldn't back the world disk up first, so nothing was deleted. Try again in a minute.", 502)
        title = world_title(cfg, name)
        worlds = {k: v for k, v in cfg["worlds"].items() if k != name}
        cfg = save_config(inst, dict(cfg, worlds=worlds, delete=cfg["delete"] + [name]))
        forget_seed(name)      # a deleted world's seed is not kept (its settings, and so its permission, are gone)
        when = "now" if inst.get("status") == "RUNNING" else "the next time the server starts"
        return 200, {"message": f"Deleted {title}. Its files are removed {when}." + note,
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
# Zipping a whole world is heavy work on the VM: a few per hour for each signed-in account.
# Kept in memory: the page runs as one instance (max_instance_count = 1 in page.tf).
EXPORTS_PER_HOUR = 3
_export_starts = {}          # account key -> times of its recent export starts
_export_starts_lock = threading.Lock()
NO_ACCOUNT = "(no account)"  # only reachable without sign-in configured, where nobody may export anyway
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
    "failed": "The backup service couldn't do that.",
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


def _backup_fail(exc, role):
    print(f"backup: {exc}")
    text = BACKUP_ERRORS[exc.code]
    return (409 if exc.code != "failed" else 502), {"error": with_detail(text, "backup_failed", role) if exc.code == "failed" else text}


def backups_list(role):
    no = denied(role, "backup.list", "see the backups")
    if no:
        return no
    with _backup_cache_lock:
        if _backup_cache[1] is None or time.time() - _backup_cache[0] >= BACKUP_CACHE_SECONDS:
            try:
                _backup_cache[:] = [time.time(), _clean_backup_list(call_backup("list", timeout=20))]
            except BackupError as exc:
                return _backup_fail(exc, role)
        return 200, dict(_backup_cache[1])  # a copy: page() adds to what it sends


def backup_now(role, body):
    no = denied(role, "backup.now", "take a backup")
    if no:
        return no
    try:
        res = call_backup("snapshot", reason="manual")
    except BackupError as exc:
        return _backup_fail(exc, role)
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
        if not typed_title(body.get("confirm"), world_title(cfg, cfg["world"])):
            return _bad("Type the current world's name exactly to confirm.")
        try:
            if cfg["delete"]:
                # Pending deletions would remove those worlds again from the restored disk.
                save_config(inst, dict(cfg, delete=[]))
            # From here on nobody can start the VM (see restore_in_progress): labelled BEFORE
            # the restore is asked for, so there is no moment when a start could slip in.
            set_labels(inst, dict(inst.get("labels") or {}, **{RESTORE_LABEL: str(int(time.time()))}))
            _restore_seen.update(at=0.0, pending=True)   # the status says RESTORING from now on
            call_backup("restore", name=name)
        except BackupError as exc:
            # Not started (or unknown): the label stays, and the next start attempt checks with
            # the backup function and removes it if no restore is pending.
            return _backup_fail(exc, role)
    _backup_cache[0] = 0.0
    with _guest_lock:
        _world_report[0] = None  # the disk is being replaced: the kept sizes no longer describe it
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
    by = e.get("by") if isinstance(e.get("by"), str) and ACCOUNT_ID_RE.fullmatch(e["by"]) else None
    return {"id": e["id"], "object": e["object"], "world": e["world"], "at": e["at"], "by": by}


def export_rate_limited(now):
    """None, or the refusal for the account making this request (caller_account())."""
    who = caller_account() or NO_ACCOUNT
    with _export_starts_lock:
        recent = [t for t in _export_starts.get(who, []) if now - t < 3600]
        _export_starts[who] = recent
        if len(recent) >= EXPORTS_PER_HOUR:
            at = time.strftime("%H:%M", time.gmtime(min(recent) + 3600))
            return _bad(f"That's {EXPORTS_PER_HOUR} downloads in the last hour. Try again after {at} UTC.", 429)
    return None


def export_started(now):
    with _export_starts_lock:
        _export_starts.setdefault(caller_account() or NO_ACCOUNT, []).append(now)



def export_start(role, body):
    no = denied(role, "backup.export", "download the world")
    if no:
        return no
    limited = export_rate_limited(time.time())
    if limited:
        return limited
    if not (EXPORT_BUCKET and PAGE_SA):
        return _bad("World downloads aren't set up.", 409)
    with _action_lock:
        inst = get_instance()
        status = inst.get("status")
        gs = guest_state() if status == "RUNNING" else None
        up = guest_fresh(inst, gs) and bool(gs["world"])
        cfg, _ = load_config(inst)
        # The world is zipped on the VM. With the server off (or not up yet) the request is
        # queued: it is written where the VM's agent reads it, the VM is started, and the agent
        # runs it once Minecraft is up (once: it remembers the last request it handled). The
        # upload link in it works for EXPORT_PUT_SECONDS, which is also how long it stays queued.
        if not up:
            if status in BUSY_STATES:
                return _bad(f"Server is {status.lower()}; try again in a minute.", 409)
            if status not in RUNNING_STATES:
                err = start_checks(inst, role)   # a restore under way, the budget stop
                if err:
                    return err
        if not up and export_queued(inst, gs):
            return _bad("A download is already queued. It starts when the server is up.", 409)
        last = parse_export(metadata_items(inst).get(EXPORT_KEY))
        if up and last and gs["export"] and gs["export"]["id"] == last["id"] and gs["export"]["state"] in ("zipping", "uploading"):
            return _bad("A download is already being prepared.", 409)
        world = gs["world"] if up else cfg["world"]
        gs = dict(gs or {}, world=world)
        now = int(time.time())
        export_id = secrets.token_hex(8)
        obj = backups.export_object(gs["world"], export_id, now)
        limit = f"0,{EXPORT_MAX_BYTES}"
        url = backups.signed_url(sign_blob, PAGE_SA, EXPORT_BUCKET, obj, "PUT", EXPORT_PUT_SECONDS, now,
                                 headers={"x-goog-content-length-range": limit})
        set_metadata_key(inst, EXPORT_KEY, json.dumps(
            {"v": 1, "id": export_id, "world": gs["world"], "object": obj, "at": now, "url": url,
             "max_bytes": EXPORT_MAX_BYTES, **({"by": caller_id()} if caller_id() else {})},
            separators=(",", ":"), sort_keys=True))
        export_started(now)
        if not up:
            note = " Starting the server." + do_start(get_instance(), role) if status not in RUNNING_STATES else ""
            return 200, {"message": f"Queued: the download of {world_title(cfg, world)} starts when the server is up." + note,
                         "export": {"id": export_id, "state": "queued"}, "queued": True}
    return 200, {"message": f"Zipping {world_title(cfg, gs['world'])} on the server. The download starts when it's ready.",
                 "export": {"id": export_id, "state": "zipping"}}


def export_queued(inst, gs):
    """A .zip request the VM hasn't picked up yet (and whose upload link still works), or None."""
    raw = metadata_items(inst).get(EXPORT_KEY) or ""
    exp = parse_export(raw)
    if not exp or '"url"' not in raw or time.time() - exp["at"] >= EXPORT_PUT_SECONDS:
        return None
    fresh = guest_fresh(inst, gs)
    if fresh and gs["export"] and gs["export"]["id"] == exp["id"]:
        return None   # the agent has it: its progress is in the status as "export"
    return dict(exp, state="running" if fresh else "waiting")


def _strip_export(inst, q):
    """Rewrite the request without its upload link: the VM's agent then has nothing to run."""
    set_metadata_key(inst, EXPORT_KEY, json.dumps({"v": 1, "id": q["id"], "object": q["object"], "world": q["world"],
                                                   "at": q["at"]}, separators=(",", ":"), sort_keys=True))


def export_cancel(role, body):
    """Take back a queued .zip request: the upload link leaves the VM's metadata, so the agent
    has nothing to run. Only whoever asked for it, or the owner. Too late once the agent has
    started on it."""
    no = denied(role, "backup.export", "download the world")
    if no:
        return no
    with _action_lock:
        inst = get_instance()
        gs = guest_state() if inst.get("status") == "RUNNING" else None
        q = export_queued(inst, gs)
        if not q or body.get("id") != q["id"]:
            return _bad("That download isn't queued any more.", 409)
        if not may_cancel(role, q["by"]):
            return _bad("Only whoever asked for that download, or the owner, can cancel it.", 403)
        _strip_export(inst, q)
        if inst.get("status") == "RUNNING":
            # The agent may have picked it up between the look above and the write: say what happened.
            _guest_cache[:] = [0.0, None]
            now = guest_state()
            if guest_fresh(inst, now) and now["export"] and now["export"]["id"] == q["id"]:
                return _bad("Too late: the server had already started on that download.", 409)
    return 200, {"message": "Cancelled. Nothing will be zipped."}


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
# World map
# --------------------------------------------------------------------------
# The VM draws the map after a session (scripts/mc-map/mc-map.py) and uploads it to maptiles/<world>/ in
# the exports bucket with the policy below. The page reads it back with its own service account
# and serves it behind the key: GET /api/map (what exists, and the markers this caller may see)
# and GET /api/map/tile (one PNG). The rules are in maps.py.
#
# The upload policy is readable by anything that can read the VM's metadata (the server process
# and its mods, project viewers), like the export link above. All it allows is writing PNG and
# JSON objects in the started world's folder under maptiles/, each at most a megabyte, for two
# days: that world's map pictures and marker numbers. (A world switched to during the session is
# drawn but not uploaded until a session that starts on it.) It cannot read, list or delete, or touch exports/ or
# logs/. What comes back is checked before anyone is shown it.
#
# The seed has one way out, map_seed below (GET /api/map/seed), and only while the owner allows
# spoilers for the current world: the VM reads and uploads it only then, and it is deleted here
# when the setting is switched off. It is in no other answer: not the index, the markers, a tile
# or the status.

MAP_CACHE_SECONDS = 30          # how long the index and markers of a world are reused
MAP_TILE_CACHE_BYTES = 48_000_000
MAP_FETCHES_PER_MINUTE = 240    # bucket reads for tiles, all viewers together; status and Start never wait on these
_map_lock = threading.Lock()
_map_docs = {}                  # world -> (time, index, markers, the live version it was read at)
_map_live = [0]                 # the VM's last "the map changed" (status polls note it)
try:
    MAP_LIVE_MINUTES = max(0, min(60, int(os.environ.get("MAP_LIVE_MINUTES", "0") or 0)))
    MAP_LIVE_MINUTES = 2 if MAP_LIVE_MINUTES == 1 else MAP_LIVE_MINUTES     # as terraform and the agent have it
except ValueError:
    MAP_LIVE_MINUTES = 0
_map_tiles = collections.OrderedDict()   # (world, dim, level, x, z, version) -> bytes
_map_no_height = {}                      # a heights tile that wasn't there -> when it was looked for
_map_tile_bytes = [0]
_map_fetches = collections.deque()


def map_ready():
    return bool(EXPORT_BUCKET and PAGE_SA)


def parse_wake(raw):
    try:
        w = json.loads(raw) if raw else None
    except ValueError:
        return 0
    return (_int(w.get("at"), 1, 2**40) or 0) if isinstance(w, dict) and w.get("v") == 1 else 0


def hand_over_map_policy(inst, least=None):
    """Before a start: put a fresh upload policy in the VM's metadata. Returns the instance to go
    on with. A start never fails because of the map: any problem is logged and the start goes on.
    least: seconds the policy in place must still have for it to be kept (half its life at a
    start; map_tick asks for less while the VM runs)."""
    least = maps.POLICY_SECONDS / 2 if least is None else least
    if not map_ready():
        return inst
    try:
        world = load_config(inst)[0]["world"]   # the policy is for the world being started, and no other
        try:   # the one from an earlier start still has days left: nothing to do, and Start is that much quicker
            old = json.loads(metadata_items(inst).get(MAP_KEY) or "null")
            if (isinstance(old, dict) and old.get("v") == 2 and old.get("bucket") == EXPORT_BUCKET and old.get("world") == world
                    and (_int(old.get("exp"), 1, 2**40) or 0) - time.time() > least):
                return inst
        except ValueError:
            pass
        doc = maps.upload_policy(sign_blob, PAGE_SA, EXPORT_BUCKET, world, time.time())
        set_metadata_key(inst, MAP_KEY, json.dumps(doc, separators=(",", ":"), sort_keys=True))
        return get_instance()     # the metadata fingerprint moved
    except Exception as exc:  # noqa: BLE001 - never in the way of Start
        log_event("warn", f"map upload policy not handed over: {type(exc).__name__}")
        try:
            return get_instance()
        except ComputeError:
            return inst


def _gcs_bytes(name, limit):
    """An object of the exports bucket, or None if it isn't there or is larger than limit."""
    resp = _authed().request("GET", f"https://storage.googleapis.com/storage/v1/b/{EXPORT_BUCKET}/o/"
                                   f"{quote(name, safe='')}?alt=media", timeout=15, stream=True)
    try:
        if resp.status_code == 404:
            return None
        if resp.status_code >= 400:
            raise ComputeError(f"GET map object: HTTP {resp.status_code}")
        data = resp.raw.read(limit + 1, decode_content=True)
        return data if len(data) <= limit else None
    finally:
        resp.close()


def _gcs_delete(name):
    """Delete an object of the exports bucket. One that isn't there is fine."""
    resp = _authed().request("DELETE", f"https://storage.googleapis.com/storage/v1/b/{EXPORT_BUCKET}/o/"
                                      f"{quote(name, safe='')}", timeout=15)
    try:
        if resp.status_code >= 400 and resp.status_code != 404:
            raise ComputeError(f"DELETE map object: HTTP {resp.status_code}")
    finally:
        resp.close()


def _gcs_json(name):
    raw = _gcs_bytes(name, maps.MAX_JSON_BYTES)
    try:
        return json.loads(raw) if raw else None
    except (ValueError, RecursionError):
        return None


def _map_pair(world, live):
    """(index, markers) of one of a world's two sets (see maps.LIVE_FOLDER), cleaned and kept a
    little while; (None, None) if that set has no index."""
    slot = (world, "live") if live else world
    with _map_lock:
        kept = _map_docs.get(slot)
        if kept and time.time() - kept[0] < MAP_CACHE_SECONDS and kept[3] == _map_live[0]:
            return kept[1], kept[2]
        seen = _map_live[0]
    index = maps.clean_index(_gcs_json(maps.object_name(world, "map.json", live)))
    markers = maps.clean_markers(_gcs_json(maps.object_name(world, "markers.json", live))) if index else None
    with _map_lock:
        if len(_map_docs) > 40:
            _map_docs.clear()
        _map_docs[slot] = (time.time(), index, markers, seen)
    return index, markers


def map_docs(world):
    """(index, markers) of a world's map; (None, None) if there is no map yet. Whichever index
    is newer, the live passes' or the last session's (after a session its pass is), and likewise
    the markers. The same for everyone."""
    index, markers = _map_pair(world, False)
    lindex, lmarkers = _map_pair(world, True)
    if lindex and (not index or lindex["at"] > index["at"]):
        index = lindex
    if lmarkers and (not markers or lmarkers["at"] > markers["at"]):
        markers = lmarkers
    return index, markers


SEED_SWEEP_SECONDS = 600
_seed_swept = {}                # world -> when its seed.json was last deleted "in case" (see map_details)
_seed_there = {}                # world -> (when asked, the game version beside its seed or None); never the seed


def forget_seed(world):
    """Delete a world's seed.json from the bucket. Returns False if that could not be done (it is
    logged, never raised: the setting is what decides whether a seed is served, and map_details
    tries again)."""
    if not map_ready() or not valid_world_name(world):
        return True
    try:
        with _map_lock:
            _seed_there.pop(world, None)
        _gcs_delete(maps.seed_object(world))
        with _map_lock:
            if len(_seed_swept) > 40:
                _seed_swept.clear()
            _seed_swept[world] = time.time()
            _seed_there.pop(world, None)
        return True
    except Exception as exc:  # noqa: BLE001 - never in the way of the change that asked for it
        log_event("error", f"map: the seed file of the world {world} could not be deleted: {type(exc).__name__}")
        return False


def seed_world(inst):
    """The current world's folder name if its settings allow spoilers, else None. Read from the
    record now, not from the copy kept a few seconds (STATE_CACHE_SECONDS): "off" counts from
    the moment it is saved. If the record can't be read, the answer is no."""
    items = metadata_items(inst)
    defaults = parse_defaults(items.get(DEFAULTS_KEY))
    if STATE_BUCKET:
        try:
            cfg = settings_record(items, defaults, fresh=True)[0]
        except SettingsUnavailable as exc:
            _note_unavailable(exc)
            return None
    else:
        cfg = effective_config(items.get(CONFIG_KEY), defaults)
    return cfg["world"] if (cfg["worlds"].get(cfg["world"]) or {}).get("map_spoilers") is True else None


def seed_version(world):
    """The game version beside a world's seed if there is a seed to give (GET /api/map/seed would
    answer), else None. Only for a world whose settings allow spoilers: the caller checks. The
    file is read at most every MAP_CACHE_SECONDS, and all that is kept of it is the version."""
    with _map_lock:
        had = _seed_there.get(world)
        if had and time.time() - had[0] < MAP_CACHE_SECONDS:
            return had[1]
    try:
        raw = _gcs_bytes(maps.seed_object(world), maps.MAX_SEED_BYTES)
        doc = json.loads(raw) if raw else None
    except (ValueError, RecursionError):
        doc = None
    except Exception as exc:  # noqa: BLE001 - the map itself is still worth showing
        log_event("error", f"map: the seed file of the world {world} could not be read: {type(exc).__name__}")
        return None
    seed = maps.clean_seed(doc, world)
    version = seed["version"] if seed else None
    with _map_lock:
        if len(_seed_there) > 40:
            _seed_there.clear()
        _seed_there[world] = (time.time(), version)
    return version


def map_seed(role):
    """GET /api/map/seed: {"seed", "version"} of the current world, for whoever may see its map,
    and only while the owner allows spoilers for that world: the setting is read on every
    request, before the bucket is. 404 when it is off, and when there is no seed to give yet
    (the VM uploads it with the next map update). The seed is text: a 64-bit whole number.
    Nothing here is kept in memory, and the answer is never stored (Cache-Control: no-store)."""
    no = denied(role, "map.view", "see the map")
    if no:
        return no
    world = seed_world(get_instance())
    if not world or not map_ready():
        return 404, {"error": "Not found."}
    with _map_lock:               # a read of the bucket: counted with the tiles'
        now = time.time()
        while _map_fetches and now - _map_fetches[0] > 60:
            _map_fetches.popleft()
        if len(_map_fetches) >= MAP_FETCHES_PER_MINUTE:
            return 429, {"error": "The map is busy. Try again in a moment."}
        _map_fetches.append(now)
    raw = _gcs_bytes(maps.seed_object(world), maps.MAX_SEED_BYTES)
    try:
        doc = json.loads(raw) if raw else None
    except (ValueError, RecursionError):
        doc = None
    seed = maps.clean_seed(doc, world)
    if not seed:
        return 404, {"error": "Not found."}
    return 200, seed


def map_details(role):
    """GET /api/map: the map of the current world. Friends and staff alike see only that one."""
    no = denied(role, "map.view", "see the map")
    if no:
        return no
    cfg, _ = load_config(get_instance())
    world = cfg["world"]
    # A seed.json that should not be there (the VM sent it as spoilers were being switched off):
    # deleted when the map is next looked at, at most every SEED_SWEEP_SECONDS. It is never
    # served meanwhile: map_seed reads the setting first.
    if (map_ready() and cfg["worlds"].get(world, {}).get("map_spoilers") is not True
            and time.time() - _seed_swept.get(world, 0) > SEED_SWEEP_SECONDS):
        with _map_lock:
            _seed_swept[world] = time.time()
        forget_seed(world)
    out = {"world": world, "world_title": world_title(cfg, world), "map": None}
    if not map_ready():
        return 200, dict(out, why="off")
    # "predicted": the owner allows spoilers for this world and its seed has arrived, so the
    # Predicted group may be offered (the same for every role). It says which game version the
    # world is; the seed itself is only ever in GET /api/map/seed, asked when a layer is ticked.
    if cfg["worlds"].get(world, {}).get("map_spoilers") is True:
        version = seed_version(world)
        if version:
            out["predicted"] = {"version": version}
    index, markers = map_docs(world)
    if not index:
        return 200, dict(out, why="none")
    return 200, dict(out, map=maps.view(index, markers, may(role, "map.beds")))


def map_height(world, dim, x, z):
    """The y of the top block at (x, z), from the heights the renderer keeps beside each tile
    (maps.height_at), or None: no map, the Nether, or nothing drawn there. `dim` is the game's
    name. Only for a tile the cleaned index names, like map_tile. Raises ComputeError if the
    bucket can't be read."""
    d = maps.HEIGHT_DIMS.get(dim)
    if not d or not map_ready():
        return None
    index, _ = map_docs(world)
    tx, tz = x >> 9, z >> 9
    ver = ((index or {}).get("dims", {}).get(d, {}).get("tiles", {}).get("0", {})).get(f"{tx}_{tz}")
    if ver is None:
        return None
    key = (world, d, "h", tx, tz, ver)
    with _map_lock:
        data = _map_tiles.get(key)
        if data is not None:
            _map_tiles.move_to_end(key)
        elif time.time() - _map_no_height.get(key, 0) < MAP_CACHE_SECONDS:
            return None      # looked for a moment ago and not there (heights come with the tile's next drawing)
        else:                # a read of the bucket: counted with the tiles'
            now = time.time()
            while _map_fetches and now - _map_fetches[0] > 60:
                _map_fetches.popleft()
            if len(_map_fetches) >= MAP_FETCHES_PER_MINUTE:
                return None
            _map_fetches.append(now)
    if data is None:
        # From the set that holds this version of the tile, as map_tile: the live passes' if one
        # has redrawn the tile since the last session, else (or if it isn't there) the session's.
        # Heights have no version of their own in the index, so beside a live tile they may be a
        # pass older or newer than it: still the ground there, a moment apart.
        from_live = maps.tile_version(_map_pair(world, False)[0], d, 0, tx, tz) != ver
        data = _gcs_bytes(maps.height_object(world, d, tx, tz, True), maps.MAX_TILE_BYTES) if from_live else None
        if not maps.is_tile(data):
            data = _gcs_bytes(maps.height_object(world, d, tx, tz), maps.MAX_TILE_BYTES)
        if not maps.is_tile(data):
            with _map_lock:
                if len(_map_no_height) > 500:
                    _map_no_height.clear()
                _map_no_height[key] = time.time()
            return None
        with _map_lock:
            if key not in _map_tiles:
                _map_tiles[key] = data
                _map_tile_bytes[0] += len(data)
            while _map_tile_bytes[0] > MAP_TILE_CACHE_BYTES and _map_tiles:
                _map_tile_bytes[0] -= len(_map_tiles.popitem(last=False)[1])
    return maps.height_at(data, x & 511, z & 511)


def map_tile(role, args):
    """GET /api/map/tile?d=&l=&x=&z=&v=: (status, body, headers). Only a tile the cleaned index
    names is ever fetched, so a caller can't make the page read anything else from the bucket.
    l=b is the "which block" tile beside a level-0 one (maps.block_names): the same rules, and
    it is served only if its list of names is what the renderer may write."""
    if not may(role, "map.view") or not map_ready():
        return _json(404, {"error": "Not found."})
    req = maps.tile_request(args)
    if not req:
        return _json(400, {"error": "Bad request."})
    dim, level, x, z, asked = req
    world = load_config(get_instance())[0]["world"]
    index, _ = map_docs(world)
    ver = maps.tile_version(index, dim, level, x, z)
    if ver is None:
        return _json(404, {"error": "Not found."})
    # Which set holds this version of the tile: the last session's, unless a live pass has
    # redrawn the tile since.
    from_live = maps.tile_version(_map_pair(world, False)[0], dim, level, x, z) != ver
    key = (world, dim, level, x, z, ver)
    with _map_lock:
        data = _map_tiles.get(key)
        if data is not None:
            _map_tiles.move_to_end(key)
        else:
            now = time.time()
            while _map_fetches and now - _map_fetches[0] > 60:
                _map_fetches.popleft()
            if len(_map_fetches) >= MAP_FETCHES_PER_MINUTE:
                body, code, headers = _json(429, {"error": "The map is busy. Try again in a moment."})
                return body, code, {**headers, "Retry-After": "10"}
            _map_fetches.append(now)
    if data is None:
        which = level == maps.BLOCKS
        obj = (lambda live=False: maps.block_object(world, dim, x, z, live)) if which else (
            lambda live=False: maps.tile_object(world, dim, level, x, z, live))
        data = _gcs_bytes(obj(from_live), maps.MAX_TILE_BYTES)
        if from_live and (data is None or zlib.crc32(data) != ver):
            # A live tile is served only if it is the very version the index names (a tile's
            # version is the checksum of its bytes): the live folder is written while people
            # play, and index and tile are two uploads. Not there, or another version: the
            # session's tile, if that is the version. (A pass after a session that did not
            # finish uploading leaves tiles in the session's folder that its index does not
            # name yet, tiles going up first and the index last, and a live pass does not
            # upload those again.) Otherwise there is no such tile.
            data = _gcs_bytes(obj(), maps.MAX_TILE_BYTES)
            if data is not None and zlib.crc32(data) != ver:
                data = None
        if not (maps.is_block_tile(data) if which else maps.is_tile(data)):
            return _json(404, {"error": "Not found."})
        with _map_lock:
            if key not in _map_tiles:
                _map_tiles[key] = data
                _map_tile_bytes[0] += len(data)
            while _map_tile_bytes[0] > MAP_TILE_CACHE_BYTES and _map_tiles:
                _map_tile_bytes[0] -= len(_map_tiles.popitem(last=False)[1])
    # Asked for by its current version: this browser may keep it for good (a redrawn tile gets a
    # new version, so a new address). Never "public": tiles are behind the key.
    cache = "private, max-age=31536000, immutable" if asked == ver else NO_STORE
    return data, 200, {**SECURITY_HEADERS, "Content-Type": "image/png", "Cache-Control": cache}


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
    ".wasm": "application/wasm",   # the seed viewer's engine (static/seedmap, scripts/build-seedmap-wasm.sh)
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
STATIC_REF_RE = re.compile(rb"/static/[A-Za-z0-9_./-]+\.(?:js|css|png|svg|ttf)(?![A-Za-z0-9_?])")


def _version_assets(files):
    """Content-hash every static file and stamp the references between them.

    Returns (files, versions). A style sheet or script that names another static file
    (app.css: the font and two textures; scene.js: the texture sheet; title.js: the icons)
    gets that file's ?v=<hash> written in, and its own hash is taken AFTER that, so a changed
    texture changes the address of the style sheet that uses it. Only files that are not
    themselves rewritten can be referenced this way (images, the font); a reference from one
    script or style sheet to another is left alone, and tests/test_static.py fails if one appears.
    """
    def digest(body):
        return hashlib.sha256(body).hexdigest()[:10]
    text = (".js", ".css")
    versions = {p: digest(body) for p, (body, _) in files.items() if not p.endswith(text)}

    def stamp(m):
        path = m.group(0).decode()
        return m.group(0) + (b"?v=" + versions[path].encode() if path in versions else b"")
    out = dict(files)
    for p, (body, ctype) in files.items():
        if p.endswith(text):
            out[p] = (STATIC_REF_RE.sub(stamp, body), ctype)
    versions.update({p: digest(out[p][0]) for p in files if p.endswith(text)})
    return out, versions


STATIC, STATIC_VERSIONS = _version_assets(STATIC)


def _versioned(html):
    """Add ?v=<content hash> to every /static/ URL in the page, so a deploy is picked
    up at once: the page itself is never cached, while assets are kept for good under
    that address (see page()). Without this, a cached old app.js can run against the new page."""
    def ver(m):
        path = m.group(2).decode()
        if path not in STATIC_VERSIONS:
            return m.group(0)
        return m.group(1) + m.group(2) + b"?v=" + STATIC_VERSIONS[path].encode() + m.group(3)
    return re.sub(rb'((?:href|src)=")(/static/[^"?#]+)(")', ver, html)


with open(os.path.join(STATIC_DIR, "index.html"), "rb") as _f:
    INDEX_HTML = _versioned(_f.read())
# The privacy note (built from PRIVACY.md by scripts/make-privacy.py), public at /privacy so
# Google's consent screen can link to it on the page's own address. No key, no script.
with open(os.path.join(os.path.dirname(STATIC_DIR), "privacy.html"), "rb") as _f:
    PRIVACY_HTML = _versioned(_f.read())
# The seed viewer (/seed): any seed a visitor types, predicted in their own browser. Public like
# the page itself, and it calls no API: the server's seed is never sent to it.
with open(os.path.join(STATIC_DIR, "seed.html"), "rb") as _f:
    SEED_HTML = _versioned(_f.read())
# Caching. The page may sit behind Firebase Hosting's CDN (hosting.tf), which keeps a
# response for everyone only if it says "public". So exactly one kind of answer says that:
# a static file asked for by its current content hash, which is the same for every visitor
# and gets a new address when it changes. Everything else (the page, every API answer,
# every 404, the sign-in redirects) is "private, no-store": no shared cache may keep it and
# no browser does. A static file asked for without a hash is kept by the browser only.
STATIC_CACHE_FOREVER = "public, max-age=31536000, immutable"
STATIC_CACHE_UNVERSIONED = "private, max-age=3600"
NO_STORE = "private, no-store"

# Same-origin only. 'data:' images: the page draws its fallback textures on a
# canvas and uses them as CSS backgrounds. Google sign-in adds nothing here:
# it is a plain redirect to Google and back (signin_start), no script, frame
# or style of theirs is ever on the page.
CSP = ("default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
       "font-src 'self'; connect-src 'self'; base-uri 'none'; form-action 'none'; "
       "frame-ancestors 'none'")
SECURITY_HEADERS = {
    "Cache-Control": NO_STORE,
    "Referrer-Policy": "no-referrer",
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Cross-Origin-Resource-Policy": "same-origin",
    "Content-Security-Policy": CSP,
}
# The page opens no window and is opened by none it needs to talk to (sign-in is a redirect).
INDEX_HEADERS = {**SECURITY_HEADERS, "Content-Type": "text/html; charset=utf-8",
                 "Cross-Origin-Opener-Policy": "same-origin"}
PRIVACY_HEADERS = {**INDEX_HEADERS, "X-Robots-Tag": "noindex"}
ERROR_HEADERS = {**SECURITY_HEADERS, "Content-Type": "text/html; charset=utf-8"}
# The seed viewer's engine is WebAssembly, and compiling WebAssembly needs one more word in the
# policy. Only two answers carry it: the /seed page, and the worker script that does the compiling
# (a worker goes by the policy its own script arrived with; some browsers use the page's instead).
CSP_WASM = CSP.replace("script-src 'self'", "script-src 'self' 'wasm-unsafe-eval'")
SEED_HEADERS = {**INDEX_HEADERS, "Content-Security-Policy": CSP_WASM, "X-Robots-Tag": "noindex"}
WASM_WORKERS = frozenset({"/static/seedmap/worker.js"})


# The pictures of the dog for the error pages, one for each breed in the Scene settings
# (functions/static/dogs, made by scripts/make-error-dog.mjs): {address: breed}. All the same size.
ERROR_DOGS = {p: m.group(1) for p in STATIC for m in [re.fullmatch(r"/static/dogs/([a-z]{1,24})\.png", p)] if m}
DOG_SIZE = tuple(2 * n for n in struct.unpack(">II", STATIC["/static/dogs/beagle.png"][0][16:24]))   # shown at twice their size


def error_page(code, title, say):
    """One error page: the sign, the scene's own dog (a still of it, scripts/make-error-dog.mjs) and the way back. Fixed text only:
    nothing from the request (its address, its method, a header) and nothing about what went
    wrong is ever written into it. The button goes to the bare page address; the link's key is
    not in it (the page keeps a link that worked in the browser's own storage).

    The picture is the beagle. data-dogs lists every breed there is a picture of, with the
    version of its file; static/error.js (the pages' only script, same-origin, no inline code)
    swaps in the one this browser chose in the Scene settings, if it is on that list."""
    dogs = " ".join(f"{name}={STATIC_VERSIONS[path]}" for path, name in sorted(ERROR_DOGS.items()))
    return _versioned((
        '<!doctype html>\n<html lang="en"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">\n'
        '<meta name="robots" content="noindex,nofollow"><meta name="referrer" content="no-referrer">\n'
        f'<title>{title}</title>\n'
        '<link rel="icon" href="/static/favicon-32.png" sizes="32x32" type="image/png">'
        '<link rel="icon" href="/static/favicon.svg" type="image/svg+xml">\n'
        '<link rel="stylesheet" href="/static/error.css"><script src="/static/error.js" defer></script></head>\n'
        '<body><main class="oops">\n'
        f'<p class="pup"><img class="dog" src="/static/dogs/beagle.png" alt="" width="{DOG_SIZE[0]}" height="{DOG_SIZE[1]}" data-dogs="{dogs}">'
        '<span class="mark" aria-hidden="true">?</span></p>\n'
        f'<div class="plaque"><p class="code">{code}</p><h1>{title}</h1><p class="say">{say}</p></div>\n'
        '<a class="btn" href="/">BACK TO THE PAGE</a>\n'
        '</main></body></html>\n').encode())


# Built once, at import: answering with one can't fail, whatever else has.
NOT_FOUND_PAGE = error_page(404, "NOTHING HERE", "This address doesn't lead anywhere. The dog looked twice.")
WRONG_METHOD_PAGE = error_page(405, "WRONG WAY IN", "That isn't how this address is used. Head back and try from the page.")
SERVER_ERROR_PAGE = error_page(500, "SOMETHING BROKE", "It's not you, it's the server. Try again in a minute.")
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


# Waypoints (functions/waypoints.py): the game's list, the page's pins, and the three routes.
# The limits are settings (waypoints.tf: waypoints_per_player, waypoints_per_world).
WAYPOINTS = waypoints.Page(globals(), EXPORT_BUCKET, os.environ.get("WAYPOINTS_PER_PLAYER"),
                           os.environ.get("WAYPOINTS_PER_WORLD"))

ACTIONS = {
    "/api/world/switch": world_switch,
    "/api/world/create": world_create,
    "/api/world/create/cancel": world_create_cancel,
    "/api/world/delete": world_delete,
    "/api/world/rename": world_rename,
    "/api/world/presets": world_presets,
    "/api/world/spoilers": world_spoilers,
    "/api/map/positions": map_positions_set,
    "/api/players": players_change,
    "/api/backups/now": backup_now,
    "/api/backups/restore": backup_restore,
    "/api/backups/export": export_start,
    "/api/backups/export/cancel": export_cancel,
    "/api/backups/download": export_download,
    "/api/roles": roles_change,
    "/api/map/waypoints/add": WAYPOINTS.add,
    "/api/map/waypoints/remove": WAYPOINTS.remove,
    "/api/map/waypoints/edit": WAYPOINTS.edit,
}
ROUTES = ({("GET", "/api/status"), ("GET", "/api/logs"), ("GET", "/api/backups"),
           ("GET", "/api/map"), ("GET", "/api/map/tile"),
           ("POST", "/api/start"), ("POST", "/api/stop"), ("POST", "/api/skin"),
           ("POST", "/api/signin/start"), ("POST", "/api/signout")}
          | {("POST", p) for p in ACTIONS})
ROUTES |= {("GET", "/api/map/waypoints"), ("GET", "/api/map/height"), ("GET", "/api/map/seed")}
# Web chat (functions/chat.py). Without CHAT_DATABASE and CHAT_API_KEY it has no routes at all.
CHAT = chat.Page(globals(), os.environ.get("CHAT_DATABASE"), os.environ.get("CHAT_API_KEY"))
ACTIONS.update(CHAT.actions())
ROUTES |= CHAT.routes()


def client_ip(request):
    """The caller's address, for rate limiting. Google's front end appends the address it saw to
    X-Forwarded-For, so only the LAST entry can be trusted; everything before it is caller-supplied.

    This holds for the direct run.app address. Through Firebase Hosting (the web.app address)
    the last entry is the address of Hosting's CDN node, so visitors who share a node share one
    skin-lookup allowance. That is the price of not trusting anything a caller can write: there
    is no way to tell a real Hosting request from one sent straight to run.app with made-up
    headers, so counting back one hop would let anyone with the key pick their own bucket."""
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


def own_every_address():
    """Called once, while functions-framework is loading this file: make sure every address
    reaches page(), so every answer is ours (our headers, our caching, our error pages).

    The framework builds a Flask app, and Flask on its own serves the folder named "static"
    beside this file at /static/: those files would go out with none of our headers, and a
    missing one with the framework's bare 404. That route is the only one the app has while
    this file loads (the framework adds its catch-all afterwards), so the app gets a fresh,
    empty map here. The framework also answers /robots.txt and /favicon.ico itself, with a
    bare 404; for the page, that becomes our 404 page too.

    Returns whether anything was done (not under the unit tests: no Flask there)."""
    try:
        import flask
    except ImportError:
        return False
    if not flask.has_app_context():
        return False
    app = flask.current_app
    if [rule.endpoint for rule in app.url_map.iter_rules()] != ["static"]:
        return False   # not the app we know: leave it alone (tests/test_framework_real.py would say so)
    app.url_map = type(app.url_map)()
    app.view_functions.pop("static", None)
    app.static_folder = None
    if os.environ.get("FUNCTION_TARGET") == "page":
        app.register_error_handler(404, lambda exc: not_found())
    return True


own_every_address()


@functions_framework.http
def page(request):
    """Every answer leaves with the security headers, a failure included: without this an
    uncaught error would be the framework's bare 500, with no Cache-Control at all."""
    try:
        return _page(request)
    except Exception:  # noqa: BLE001 - whatever it was, the caller is told nothing about it
        traceback.print_exc()   # Cloud Logging
        if (getattr(request, "path", "") or "").startswith("/api/"):
            return _json(500, {"error": "Something went wrong on the server. Try again in a minute."})
        return SERVER_ERROR_PAGE, 500, dict(ERROR_HEADERS)


def _page(request):
    # Nothing here may live under /__/ : Firebase Hosting keeps that prefix for itself and never
    # passes it on (tests/test_hosting.py checks the routes and the static files).
    path = request.path.rstrip("/") or "/"
    # HEAD is answered like GET (same status and headers; the web server leaves the body off).
    get = request.method in ("GET", "HEAD")
    if get and path == "/":
        return INDEX_HTML, 200, {**INDEX_HEADERS, **CHAT.index_headers}
    if get and path == "/privacy":   # public: the same for everyone, no key
        return PRIVACY_HTML, 200, dict(PRIVACY_HEADERS)
    if get and path == "/seed":      # public: the same for everyone, no key, and it asks the server nothing
        return SEED_HTML, 200, dict(SEED_HEADERS)
    if get and request.path.startswith("/seed/"):
        # A seed put in the path, as people will try. Send the browser to the one page with the seed after
        # the "#", which browsers never send: the page reads it there. Nothing is looked up or kept here.
        typed = request.path[len("/seed/"):].rstrip("/")
        return "", 302, {**SEED_HEADERS, "Location": "/seed#seed=" + quote(typed, safe="") if 0 < len(typed) <= 64 else "/seed"}
    if get and path in STATIC:
        body, ctype = STATIC[path]
        # Public, token-free assets. Asked for by its current content hash (which is how the page
        # asks): keep it for good, a change gives it a new address. With another version (a page
        # from before a deploy): never kept, so an old address can't pin a new file. Without
        # one (an icon, a bookmark): a short cache in that browser only, never in a CDN.
        asked = request.args.get("v")
        cache = STATIC_CACHE_FOREVER if asked == STATIC_VERSIONS[path] else STATIC_CACHE_UNVERSIONED if asked is None else NO_STORE
        csp = {"Content-Security-Policy": CSP_WASM} if path in WASM_WORKERS else {}
        return body, 200, {**SECURITY_HEADERS, **csp, "Content-Type": ctype, "Cache-Control": cache}

    if path in ("/", "/privacy", "/seed") or path in STATIC:   # public addresses, but GET (or HEAD) only
        return wrong_method()

    # Unknown route, or no/wrong key: the same 404, so nothing is revealed.
    # (The route is checked first: nothing but a real route reads any header.)
    if (request.method, path) == ("POST", "/signin"):
        return signin_finish(request)
    if (request.method, path) not in ROUTES:
        return _json(404, {"error": "Not found."}) if path.startswith("/api/") else not_found()
    role, signin = caller_role(request)
    if role is None or not same_origin(request):
        return _json(404, {"error": "Not found."})
    if path == "/api/signin/start":
        return signin_start(request, signin)
    if path == "/api/signout":
        return signout()
    if path == "/api/skin":  # anyone with the key; answers with an image, not JSON
        return skin_response(request)
    if path == "/api/map/tile":  # an image too
        try:
            return map_tile(role, request.args)
        except ComputeError as exc:
            log_event("error", f"map tile: {exc}")
            return _json(502, {"error": FRIEND_ERROR})

    code, out = _dispatch(request, path, role)
    if signin is not None:
        # Lets the page offer (or re-offer) Google sign-in, whenever it is set up.
        out["signin"] = signin
        if caller_account() and path == "/api/status":
            # A name for "this signed-in person" that says nothing about them: the page keeps what
            # they were typing (drafts) under it, so two people on one browser don't see each other's.
            out["me"] = account_id(caller_account())
    return _json(code, out)


def _dispatch(request, path, role):
    try:
        if path == "/api/status":
            return 200, describe(settle_queue(get_instance()), role, dns=True)
        if path == "/api/logs":
            return logs_view(role, previous=request.args.get("prev") == "1")
        if path == "/api/backups":
            return backups_list(role)
        if path == "/api/map":
            return map_details(role)
        if path == "/api/map/seed":
            return map_seed(role)
        if path == "/api/map/waypoints":
            return WAYPOINTS.list(role, request.args.get("world"))
        if path == "/api/map/height":
            return WAYPOINTS.height(role, request.args)
        if request.method == "GET" and path.startswith("/api/chat"):
            return CHAT.get(request, path, role)
        if path == "/api/start":
            return denied(role, "start", "start the server") or start_vm(role)
        if path == "/api/stop":
            return denied(role, "stop", "stop the server") or stop_vm(role)
        body = _body(request)
        if body is None:
            return 400, {"error": "Bad request."}
        return ACTIONS[path](role, body)
    except OpTimeout as exc:
        log_event("error", f"operation timeout: {exc}")
        return 504, {"error": "Google Cloud is still working on it. Refresh in a minute." if may(role, "errors.detail") else FRIEND_ERROR}
    except SettingsConflict as exc:
        log_event("warn", f"settings: {exc}")
        return 409, {"error": "The settings changed somewhere else at the same moment, so nothing was changed. "
                              "Check them and try again."}
    except SettingsUnavailable as exc:
        log_event("error", f"settings: {exc}")
        return 503, {"error": "The saved settings can't be read right now, so nothing was changed. Try again in a minute."
                     if may(role, "errors.detail") else FRIEND_ERROR}
    except ComputeError as exc:
        log_event("error", f"compute error: {exc}")
        return 502, {"error": "Google Cloud refused the request; check the function logs." if may(role, "errors.detail") else FRIEND_ERROR}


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


# ---- The last sessions' logs ------------------------------------------------
# The log viewer reads the VM's guest attribute mclog/tail, which is gone once
# the VM stops. So this function (which may already read that VM's guest
# attributes) copies the tail, cleaned, into the private bucket once a minute
# while the VM runs or is stopping: one object per session, overwritten, so a
# crash loses a minute at most. The VM needs no credentials and isn't changed.
# logs/index.json names the sessions kept, so nothing needs list permission.

LOGS_BUCKET = os.environ.get("LOGS_BUCKET", "")
LOG_SESSIONS = 3
LOG_INDEX = "logs/index.json"
GCS_URL = "https://storage.googleapis.com"
_saved_log = [0, ""]  # [session, digest of its lines] as last written by this instance
_logs_mutex = threading.Lock()
_saved_waypoints = {}  # world -> digest of the game's waypoint list as last copied by this instance


def log_object(session):
    return f"logs/session-{int(session)}.json"


def gcs_get(name):
    """A JSON object from the logs bucket, or None if it isn't there or isn't JSON."""
    try:
        return _api("GET", f"{GCS_URL}/storage/v1/b/{LOGS_BUCKET}/o/{quote(name, safe='')}", params={"alt": "media"})
    except (NotFound, ValueError):
        return None


def gcs_put(name, doc):
    _api("POST", f"{GCS_URL}/upload/storage/v1/b/{LOGS_BUCKET}/o", params={"uploadType": "media", "name": name},
         data=json.dumps(doc, separators=(",", ":")).encode(), headers={"Content-Type": "application/json"})


def clean_log_index(v):
    items = v.get("sessions") if isinstance(v, dict) and isinstance(v.get("sessions"), list) else []
    return sorted({s for s in items if _int(s, 1, 2**40)}, reverse=True)[:LOG_SESSIONS + 2]


def read_guest_logs():
    try:
        r = _api("GET", f"{INSTANCE_URL}/getGuestAttributes?variableKey=mclog%2Ftail", timeout=8)
        raw = r.get("variableValue")
        return clean_logs(json.loads(raw)) if isinstance(raw, str) and len(raw) <= MAX_GUEST_LOG else None
    except (NotFound, ValueError, RecursionError):
        return None


def save_logs():
    """Copy the running VM's log tail to this session's object, if it changed."""
    if not LOGS_BUCKET:
        return {"ok": True, "saved": False}
    inst = get_instance()
    start = int(_parse_ts(inst.get("lastStartTimestamp")))
    if inst.get("status") not in ("RUNNING", "STOPPING") or start <= 0:
        return {"ok": True, "saved": False}
    try:   # the game's waypoints, for the map while the VM is off; never fails the log save
        waypoints.save_copy(globals(), _saved_waypoints, inst)
    except ComputeError as exc:
        print(f"waypoints: copy not saved: {exc}")
    logs = read_guest_logs()
    if not logs or not logs["lines"] or logs["at"] < start:  # nothing yet, or left over from before this boot
        return {"ok": True, "saved": False}
    digest = hashlib.sha256(json.dumps(logs["lines"]).encode()).hexdigest()
    if _saved_log == [start, digest]:
        return {"ok": True, "saved": False}
    gcs_put(log_object(start), {"v": 1, "start": start, "at": logs["at"], "lines": logs["lines"]})
    if _saved_log[0] != start:  # first save of this session by this instance: make sure it is listed
        index = clean_log_index(gcs_get(LOG_INDEX))
        if start not in index:
            index = sorted(index + [start], reverse=True)
            gcs_put(LOG_INDEX, {"v": 1, "sessions": index[:LOG_SESSIONS]})
            for old in index[LOG_SESSIONS:]:
                try:
                    _api("DELETE", f"{GCS_URL}/storage/v1/b/{LOGS_BUCKET}/o/{quote(log_object(old), safe='')}")
                except (ComputeError, ValueError) as exc:  # the 14-day lifecycle rule removes it anyway
                    print(f"logs: couldn't delete session {old}: {exc}")
    _saved_log[:] = [start, digest]
    return {"ok": True, "saved": True}


def saved_logs(before):
    """The newest saved session (started before `before`, if given), cleaned; None if there is none."""
    if not LOGS_BUCKET:
        return None
    for start in clean_log_index(gcs_get(LOG_INDEX)):
        if before and start >= before:
            continue
        logs = clean_logs(gcs_get(log_object(start)))
        if logs and logs["lines"]:
            return {"v": 1, "start": start, "at": logs["at"], "lines": logs["lines"]}
    return None


@functions_framework.http
def backup(request):
    """Only reachable with Cloud Run IAM (roles/run.invoker): Cloud Scheduler and the page."""
    body = _body(request) if request.method == "POST" else None
    action = body.get("action") if body else None
    if action not in ("tick", "list", "snapshot", "restore", "savelogs", "logs"):
        return _json(400, {"ok": False, "error": "failed"})
    now = int(time.time())
    try:
        if action == "savelogs":
            if not _logs_mutex.acquire(timeout=0):
                return _json(200, {"ok": True, "saved": False})
            try:
                return _json(200, save_logs())
            finally:
                _logs_mutex.release()
        if action == "logs":
            before = body.get("before")
            if before is not None and not _int(before, 1, 2**40):
                return _json(400, {"ok": False, "error": "failed"})
            return _json(200, {"ok": True, "session": saved_logs(before)})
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
        return _json(500 if action in ("tick", "savelogs") else 200, {"ok": False, "error": "failed"})
